"""Exercise only uniquely named Pilot resources; optional owner-approved restart."""
from contextlib import closing
import json
import ssl
import subprocess
import sys
import time
import uuid

import pika
import psycopg2
from psycopg2 import sql

from broker import Management, encoded


def restart(cfg, service):
    command = ["docker", "compose", "--project-directory", cfg["root"], "-p", cfg["project"]]
    cid = subprocess.check_output([*command, "ps", "-q", service], text=True, timeout=15).strip()
    if not cid:
        raise ValueError("Expected a running container for the restart test")
    subprocess.run([*command, "restart", service], check=True, timeout=150)
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        status = subprocess.check_output(["docker", "inspect", "--format", "{{.State.Health.Status}}", cid],
                                         text=True, timeout=10).strip()
        if status == "healthy":
            return
        time.sleep(2)
    raise TimeoutError(f"{service} failed its post-restart healthcheck")


def postgres(cfg, name):
    def connect():
        return psycopg2.connect(host=cfg["ip"], hostaddr="127.0.0.1", user=cfg["migrator"],
                                password=cfg["pg_password"], dbname=cfg["database"],
                                sslmode="verify-full", sslrootcert=cfg["pg_ca"], connect_timeout=8)

    temporary = not cfg["restart"]
    ident = sql.Identifier(name) if temporary else sql.Identifier("app", name)
    owned = False
    try:
        with closing(connect()) as conn, conn, conn.cursor() as cur:
            cur.execute(sql.SQL("SET ROLE {}").format(sql.Identifier(cfg["owner"])))
            cur.execute(sql.SQL("CREATE {} TABLE {} (id integer PRIMARY KEY, v vector(3))").format(
                sql.SQL("TEMP" if temporary else ""), ident))
            cur.execute(sql.SQL("INSERT INTO {} VALUES (1,'[1,0,0]'),(2,'[0,1,0]')").format(ident))
            for op in ("<=>", "<->", "<#>"):
                cur.execute(sql.SQL("SELECT id FROM {} ORDER BY v {} '[1,0,0]'").format(ident, sql.SQL(op)))
                if cur.fetchall() != [(1,), (2,)]:
                    raise ValueError("Unexpected nearest-neighbour ordering")
            cur.execute(sql.SQL("CREATE INDEX ON {} USING hnsw (v vector_cosine_ops)").format(ident))
            cur.execute(sql.SQL("CREATE INDEX ON {} USING ivfflat (v vector_l2_ops) WITH (lists=1)").format(ident))
        owned = True
        if not temporary:
            restart(cfg, "postgresql")
            with closing(connect()) as conn, conn, conn.cursor() as cur:
                cur.execute(sql.SQL("SET ROLE {}").format(sql.Identifier(cfg["owner"])))
                cur.execute(sql.SQL("SELECT count(*) FROM {}").format(ident))
                if cur.fetchone() != (2,):
                    raise ValueError("Persistence check failed")
    finally:
        if owned and not temporary:
            with closing(connect()) as conn, conn, conn.cursor() as cur:
                cur.execute(sql.SQL("SET ROLE {}").format(sql.Identifier(cfg["owner"])))
                cur.execute(sql.SQL("DROP TABLE {}").format(ident))


def broker(cfg, name):
    api = Management(cfg["admin"], cfg["rmq_password"])
    tls = ssl.create_default_context(cafile=cfg["rmq_ca"])

    def connect(vhost, user, password):
        return pika.BlockingConnection(pika.ConnectionParameters(
            host=cfg["ip"], port=5671, virtual_host=vhost,
            credentials=pika.PlainCredentials(user, password),
            ssl_options=pika.SSLOptions(tls, cfg["ip"]), socket_timeout=8,
            stack_timeout=15, blocked_connection_timeout=10))

    def receive(channel, queue):
        for _ in range(50):
            method, properties, body = channel.basic_get(queue, auto_ack=False)
            if method:
                if body != name.encode() or properties.delivery_mode != 2:
                    raise ValueError("Unexpected test message")
                return method.delivery_tag
            time.sleep(0.1)
        raise ValueError("Test message delivery timed out")

    with closing(connect(cfg["vhost"], cfg["publisher"], cfg["publisher_password"])):
        pass
    vh = encoded(name)
    if api.request("GET", "vhosts/" + vh) is not None:
        raise ValueError("Smoke vhost already exists")
    api.request("PUT", "vhosts/" + vh, {})
    try:
        api.request("PUT", "permissions/" + vh + "/" + encoded(cfg["admin"]),
                    {"configure": ".*", "write": ".*", "read": ".*"})
        with closing(connect(name, cfg["admin"], cfg["rmq_password"])) as conn:
            ch = conn.channel()
            ch.exchange_declare("smoke.dlx", "direct", durable=True)
            ch.queue_declare("dead", durable=True)
            ch.queue_bind("dead", "smoke.dlx", "dead")
            ch.queue_declare("work", durable=True, arguments={
                "x-dead-letter-exchange": "smoke.dlx", "x-dead-letter-routing-key": "dead"})
            ch.confirm_delivery()
            ch.basic_publish("", "work", name.encode(), pika.BasicProperties(delivery_mode=2), mandatory=True)
        if cfg["restart"]:
            restart(cfg, "rabbitmq")
        with closing(connect(name, cfg["admin"], cfg["rmq_password"])) as conn:
            ch = conn.channel()
            ch.basic_nack(receive(ch, "work"), requeue=False)
            ch.basic_ack(receive(ch, "dead"))
    finally:
        api.request("DELETE", "vhosts/" + vh)


if __name__ == "__main__":
    settings = json.load(sys.stdin)
    identity = "ks_smoke_" + uuid.UUID(settings["identity"]).hex
    print("Isolated test identity:", identity, flush=True)
    postgres(settings, identity)
    broker(settings, identity)
