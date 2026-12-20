"""Opt-in HTTP round trip using the stand's TLS endpoints and a separate Consumer process."""

import asyncio
import os
import sys
from uuid import uuid4

import pytest


def test_http_job_on_local_stand(pytestconfig, monkeypatch):
    if not pytestconfig.getoption("--run-live-integration") or not os.getenv("KUBE_ADVISOR_STAND_INSTANCE"):
        pytest.skip("requires make integration-test on the dedicated local stand")

    from urllib.parse import urlsplit

    import httpx
    import psycopg
    from psycopg.conninfo import conninfo_to_dict

    from kube_advisor.broker import connect_url
    from kube_advisor.job_api import queued_demo_app
    from kube_advisor.journal import PostgresJournal
    from kube_advisor.messaging import ROUTING_KEY
    from kube_advisor.models import DEMO

    dsn = os.environ["KUBE_ADVISOR_TEST_JOB_DSN"]
    sender = os.environ["KUBE_ADVISOR_TEST_PRODUCER_URL"]
    reader = os.environ["KUBE_ADVISOR_TEST_CONSUMER_URL"]
    ca = os.environ["KUBE_ADVISOR_TEST_AMQP_CA"]
    config = conninfo_to_dict(dsn)
    if (
        config["host"] != "127.0.0.1"
        or config.get("hostaddr") != "127.0.0.1"
        or config["dbname"] != "kube_advisor_test"
        or config["user"] != "stand_job"
        or config["port"] == "15432"
        or config["sslmode"] != "verify-full"
        or config["sslrootcert"] != ca
    ):
        pytest.fail("Wrong local database configuration", pytrace=False)
    for url, user in ((sender, "stand_producer"), (reader, "stand_consumer")):
        address = urlsplit(url)
        if (
            address.hostname != "127.0.0.1"
            or address.scheme != "amqps"
            or address.username != user
            or address.path != "/diagnostic-test-local"
        ):
            pytest.fail("Wrong local RabbitMQ configuration", pytrace=False)
    with psycopg.connect(dsn) as conn:
        assert conn.execute("SHOW cluster_name").fetchone() == (os.environ["KUBE_ADVISOR_STAND_INSTANCE"],)

    monkeypatch.setenv("KUBE_ADVISOR_JOB_DSN", dsn)
    monkeypatch.setenv("KUBE_ADVISOR_AMQP_URL", sender)
    monkeypatch.setenv("KUBE_ADVISOR_AMQP_CA", ca)

    async def exercise():
        key = uuid4()
        target = {"namespace": "default", "name": "nginx-deployment-75c4d6"}
        transport = httpx.ASGITransport(app=queued_demo_app())
        async with httpx.AsyncClient(transport=transport, base_url="http://stand.test") as api:
            response = await api.post("/api/v1/jobs", json={"request_id": str(key), "target": target})
            assert response.status_code == 202
            assert response.json()["request_id"] == str(key) and response.json()["state"] == "queued"
            row = await asyncio.to_thread(PostgresJournal(dsn).get, key)
            assert row is not None and row.state == "queued" and row.attempts == 0
            assert row.request.request_id == key and row.request.snapshot_id == row.snapshot.snapshot_id
            assert any(
                p.name == target["name"] and p.namespace == target["namespace"] for p in row.snapshot.pods
            )
            async with await connect_url(reader, ca) as connection:
                channel = await connection.channel()
                queue = await channel.declare_queue(ROUTING_KEY, passive=True, timeout=5)
                assert queue.declaration_result.message_count == 1
                assert queue.declaration_result.consumer_count == 0
            worker = await asyncio.create_subprocess_exec(
                sys.executable,
                "-m",
                "kube_advisor",
                "consumer",
                env={**os.environ, "KUBE_ADVISOR_AMQP_URL": reader},
            )
            try:
                async with asyncio.timeout(40):
                    while True:
                        assert worker.returncode is None
                        result = await api.get(f"/api/v1/jobs/{key}")
                        assert result.status_code == 200
                        job = result.json()
                        if job["state"] in ("completed", "failed"):
                            break
                        await asyncio.sleep(0.2)
                assert job["state"] == "completed" and job["attempts"] == 1
                assert job["correlation_id"] == str(key)
                report = job["report"]
                assert report["mode"] == DEMO and report["snapshot_id"] == row.snapshot.snapshot_id
                assert report["generation"] == "rules" and report["hypotheses"]
                assert report["object"]["name"] == target["name"]
            finally:
                if worker.returncode is None:
                    worker.terminate()
                try:
                    await asyncio.wait_for(worker.wait(), 15)
                except TimeoutError:
                    worker.kill()
                    await worker.wait()
                    raise
            assert worker.returncode == 0

    asyncio.run(exercise())
