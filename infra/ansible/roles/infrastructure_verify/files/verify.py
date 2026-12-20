"""Read container state without emitting docker inspect credentials."""
import json
import subprocess
import sys
from pathlib import Path

import psycopg2


def docker(*args):
    return subprocess.check_output(["docker", *args], text=True, timeout=60).strip()


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def verify(cfg):
    project, root = cfg["project"], Path(cfg["root"])
    for name, limits in cfg["limits"].items():
        cid = docker("compose", "--project-directory", str(root), "-p", project, "ps", "-q", name)
        item, = json.loads(docker("inspect", cid))
        host = item["HostConfig"]
        require(item["State"]["Health"]["Status"] == "healthy", f"{name} not healthy")
        require(host["Memory"] == limits["mib"] * 1024**2, f"{name} memory limit")
        require(host["NanoCpus"] == round(limits["cpus"] * 1e9), f"{name} CPU limit")
        require(not host["Privileged"] and "ALL" in host["CapDrop"], f"{name} capabilities")
        require(item["Config"]["Labels"].get("io.kubesentinel.owner") == project, "ownership")
        require(all(m["Destination"] != "/var/run/docker.sock" for m in item["Mounts"]), "socket mount")
        target = "/var/lib/rabbitmq" if name == "rabbitmq" else "/var/lib/postgresql/data"
        require(any(m.get("Name") == f"{project}_{name}_data" and m["Destination"] == target
                    for m in item["Mounts"]), f"{name} data volume")
        expected = {"5432/tcp": "127.0.0.1"} if name == "postgresql" else {
            "5671/tcp": cfg["ip"], "15672/tcp": "127.0.0.1"}
        require(set(host["PortBindings"]) == set(expected), "unexpected published ports")
        for port, addr in expected.items():
            require(host["PortBindings"][port] == [{"HostIp": addr, "HostPort": port.split("/")[0]}],
                    "unexpected published interface")
        if name == "rabbitmq":
            require(item["Config"]["Hostname"] == "rabbitmq", "broker hostname")
            require(docker("exec", cid, "rabbitmq-diagnostics", "-q", "server_version") == cfg["versions"][name],
                    "broker version")
            docker("exec", cid, "rabbitmq-diagnostics", "-q", "check_local_alarms")
            docker("exec", cid, "rabbitmq-diagnostics", "-q", "check_port_connectivity")
    with psycopg2.connect(host=cfg["ip"], hostaddr="127.0.0.1", dbname=cfg["database"], user=cfg["app"],
                          password=cfg["password"], sslmode="verify-full", connect_timeout=10,
                          sslrootcert=cfg["ca"]) as conn, conn.cursor() as cur:
        cur.execute("""SELECT current_database(), current_setting('server_version_num')::int,
                    (SELECT extversion FROM pg_extension WHERE extname='vector'),
                    rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls
                    FROM pg_roles WHERE rolname=current_user""")
        database, version, extension, elevated = cur.fetchone()
        major, patch = map(int, cfg["versions"]["postgresql"].split("."))
        cur.execute("""SELECT has_database_privilege(current_user,current_database(),'CREATE')
                           OR has_schema_privilege(current_user,'app','CREATE')
                           OR has_schema_privilege(current_user,'public','CREATE')
                           OR EXISTS(SELECT FROM pg_auth_members WHERE member=current_user::regrole)""")
        require(cur.fetchone() == (False,), "unexpected runtime grants")
        require((database, version, extension, elevated) ==
                (cfg["database"], major * 10000 + patch, cfg["versions"]["vector"], False), "PostgreSQL runtime contract")
    print("healthy: containers, resources, storage, ports, broker alarms, PostgreSQL runtime identity and vector")


if __name__ == "__main__":
    verify(json.load(sys.stdin))
