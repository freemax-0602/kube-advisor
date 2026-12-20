"""Provision and verify only the databases belonging to this stand."""

import asyncio
import json
import re
import ssl
import time
from pathlib import Path
from uuid import UUID

import httpx
import psycopg
from errors import StandError
from psycopg import sql
from psycopg.conninfo import make_conninfo
from psycopg.types.json import Jsonb

from kube_advisor.diagnostics import diagnose
from kube_advisor.messaging import AuditRequest
from kube_advisor.models import Target
from kube_advisor.snapshot import demo_snapshot

HERE = Path(__file__).resolve().parent
DATABASE = "kube_advisor_test"
VHOST = "diagnostic-test-local"
SEED = UUID("00000000-0000-4000-8000-000000000003")


def management_error(exc):
    if isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code
        suffix = " Check administrator credentials and permissions." if code in (401, 403) else ""
        return StandError(f"RabbitMQ Management HTTP {code}.{suffix}")
    cause = exc
    while cause is not None:
        if isinstance(cause, ssl.SSLError) or "certificate verify failed" in str(cause).lower():
            return StandError(
                "RabbitMQ Management TLS verification failed. Check the CA and server certificate."
            )
        cause = cause.__cause__
    return StandError("RabbitMQ Management HTTPS unavailable. Check the endpoint and service health.")


class Services:
    def __init__(self, runtime, ports):
        self.runtime = runtime
        self.ports = ports
        self.ca = str(runtime / "ca.crt")

    def password(self, role):
        return (self.runtime / role).read_text().strip()

    def dsn(self, admin=False):
        return make_conninfo(
            host="127.0.0.1",
            hostaddr="127.0.0.1",
            port=self.ports["IT_PG_PORT"],
            dbname=DATABASE,
            user="stand_owner" if admin else "stand_job",
            sslmode="verify-full",
            sslrootcert=self.ca,
            connect_timeout=5,
            password=self.password("postgres/password" if admin else "job"),
        )

    def test_environment(self):
        def url(role):
            return (
                f"amqps://stand_{role}:{self.password(role)}@127.0.0.1:{self.ports['IT_AMQPS_PORT']}/{VHOST}"
            )

        return {
            "KUBE_ADVISOR_TEST_JOB_DSN": self.dsn(),
            "KUBE_ADVISOR_TEST_PRODUCER_URL": url("producer"),
            "KUBE_ADVISOR_TEST_CONSUMER_URL": url("consumer"),
            "KUBE_ADVISOR_TEST_AMQP_CA": self.ca,
            "KUBE_ADVISOR_STAND_INSTANCE": self.password("instance"),
        }

    def verify_database(self, conn, expected_user):
        identity = conn.execute(
            "SELECT current_database(), current_user, current_setting('cluster_name'), "
            "current_setting('server_version_num')::int / 10000, ssl "
            "FROM pg_stat_ssl WHERE pid=pg_backend_pid()"
        ).fetchone()
        if identity != (DATABASE, expected_user, self.password("instance"), 19, True):
            raise StandError("Unexpected PostgreSQL identity, version or TLS state.")

    def init_database(self):
        with psycopg.connect(self.dsn(admin=True)) as conn:
            self.verify_database(conn, "stand_owner")
            conn.execute("CREATE EXTENSION IF NOT EXISTS vector")
            conn.execute("CREATE SCHEMA IF NOT EXISTS app")
            if conn.execute("SELECT to_regclass('app.diagnostic_jobs')").fetchone()[0] is None:
                migration = HERE.parents[1] / "migrations/001_diagnostic_jobs.sql"
                conn.execute(migration.read_text())
            if conn.execute("SELECT 1 FROM pg_roles WHERE rolname='stand_job'").fetchone() is None:
                conn.execute(
                    sql.SQL("CREATE ROLE stand_job LOGIN PASSWORD {}").format(
                        sql.Literal(self.password("job"))
                    )
                )
            conn.execute("REVOKE ALL ON DATABASE kube_advisor_test FROM PUBLIC")
            conn.execute("GRANT CONNECT ON DATABASE kube_advisor_test TO stand_job")
            conn.execute("GRANT USAGE ON SCHEMA app TO stand_job")
            conn.execute(
                "GRANT SELECT, INSERT, UPDATE(state,attempts,report) ON app.diagnostic_jobs TO stand_job"
            )
            snap = demo_snapshot()
            target = Target(namespace="default", name="web-ready")
            req = AuditRequest(
                schema_version="1", request_id=SEED, snapshot_id=snap.snapshot_id, target=target
            )
            report = diagnose(snap, target)
            conn.execute(
                "INSERT INTO app.diagnostic_jobs(request_id,request,snapshot,state,attempts,report) "
                "VALUES (%s,%s,%s,'completed',1,%s) ON CONFLICT (request_id) DO NOTHING",
                (SEED, *(Jsonb(obj.model_dump(mode="json")) for obj in (req, snap, report))),
            )

    def management_options(self):
        return {
            "base_url": f"https://127.0.0.1:{self.ports['IT_MANAGEMENT_PORT']}/api/",
            "auth": ("stand_admin", self.password("rabbitmq/password")),
            "verify": ssl.create_default_context(cafile=self.ca),
            "trust_env": False,
        }

    def management(self, path, data=None, method="GET"):
        try:
            with httpx.Client(**self.management_options(), timeout=8) as client:
                response = client.request(method, path, json=data)
                response.raise_for_status()
                return response.json() if response.content else None
        except httpx.HTTPError as exc:
            raise management_error(exc) from None

    def init_broker(self):
        # Same generated users, same local vhost. RabbitMQ merges durable definitions.
        for role in ("producer", "consumer"):
            self.management(f"users/stand_{role}", {"password": self.password(role), "tags": ""}, "PUT")
        self.management("definitions", json.loads((HERE / "topology.json").read_text()), "POST")

    def check(self):
        with psycopg.connect(self.dsn()) as conn:
            self.verify_database(conn, "stand_job")
            version = conn.execute("SELECT extversion FROM pg_extension WHERE extname='vector'").fetchone()
            stored = conn.execute(
                "SELECT state, report->'object'->>'name' FROM app.diagnostic_jobs WHERE request_id=%s",
                (SEED,),
            ).fetchone()
            if version != ("1.0.0",) or stored != ("completed", "web-ready"):
                raise StandError("Unexpected pgvector version or missing synthetic seed.")
        topology = json.loads((HERE / "topology.json").read_text())
        for perm in topology["permissions"]:
            found = self.management(f"permissions/{VHOST}/{perm['user']}")
            if not all(found.get(k) == v for k, v in perm.items()):
                raise StandError("Unexpected test role permissions.")
        policies = {}
        for binding in topology["bindings"]:
            exchange, queue = binding["source"], binding["destination"]
            q = self.management(f"queues/{VHOST}/{queue}")
            ex = self.management(f"exchanges/{VHOST}/{exchange}")
            links = self.management(f"bindings/{VHOST}/e/{exchange}/q/{queue}")
            if (
                not q["durable"]
                or q["type"] != "classic"
                or not ex["durable"]
                or ex["type"] != "direct"
                or not any(b["routing_key"] == binding["routing_key"] for b in links)
            ):
                raise StandError("Unexpected queue, exchange or binding.")
            expected = next(p for p in topology["policies"] if re.fullmatch(p["pattern"], queue))
            policies[queue] = expected
        self.check_policies(policies)

    def check_policies(self, policies):
        async def verify():
            async with httpx.AsyncClient(**self.management_options()) as client:

                async def read(path, *, timeout):
                    response = await client.get(path, timeout=timeout)
                    response.raise_for_status()
                    return response.json()

                try:
                    await self.wait_policies(policies, read)
                except httpx.HTTPError as exc:
                    raise management_error(exc) from None

        asyncio.run(verify())

    @staticmethod
    async def wait_policies(policies, read, pause=asyncio.sleep):
        deadline = time.monotonic() + 15
        pending = dict(policies)
        reason = "assignment pending"

        async def fetch(path):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError
            async with asyncio.timeout(remaining):
                return await read(path, timeout=min(8, remaining))

        while pending:
            for queue, expected in list(pending.items()):
                name = expected["name"]
                try:
                    definition = await fetch(f"policies/{VHOST}/{name}")
                    if not all(definition.get(k) == v for k, v in expected.items()):
                        raise StandError(f"Incorrect definition of policy {name} for {queue}.")
                    info = await fetch(f"queues/{VHOST}/{queue}")
                    assigned = info.get("policy")
                    effective = info.get("effective_policy_definition")
                    if assigned not in (None, "", name):
                        raise StandError(f"Unexpected policy assigned to {queue}, expected {name}.")
                    if effective and effective != expected["definition"]:
                        raise StandError(f"Incorrect effective policy for {queue}, expected {name}.")
                    if assigned == name and effective == expected["definition"]:
                        if time.monotonic() <= deadline:
                            del pending[queue]
                        continue
                    reason = "assignment or effective definition pending"
                except httpx.HTTPStatusError as exc:
                    if exc.response.status_code not in (404, 503):
                        raise
                    reason = f"Management HTTP {exc.response.status_code}"
                except (TimeoutError, httpx.TimeoutException):
                    reason = "Management request timed out"
            if pending:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    targets = ", ".join(f"{q} ({p['name']})" for q, p in pending.items())
                    raise StandError(f"RabbitMQ policies not ready after 15 seconds: {targets}; {reason}.")
                await pause(min(1, remaining))
