"""Operate the dedicated stand through the local WSL Docker socket."""

import argparse
import fcntl
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from urllib.error import URLError

import psycopg
from errors import StandError
from material import prepare
from services import HERE, VHOST, Services

PROJECT = "kube-advisor-integration"
LABEL = "io.kube-advisor.integration.instance"
RUNTIME = HERE / ".runtime"
ROOT = HERE.parents[1]
PORTS = {"IT_PG_PORT", "IT_AMQPS_PORT", "IT_MANAGEMENT_PORT"}


def read_ports(path):
    ports = {}
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        key, sep, value = line.partition("=")
        if not sep or key not in PORTS or key in ports or not re.fullmatch("[1-9][0-9]{0,4}", value):
            raise StandError("Invalid port assignment in integration configuration.")
        port = int(value)
        if not 1024 <= port <= 65535 or port == 15432 or port in ports.values():
            raise StandError("Ports must be distinct, unprivileged and different from 15432.")
        ports[key] = port
    if ports.keys() != PORTS:
        raise StandError("Configure all three integration ports.")
    return ports


class Stack:
    def __init__(self, config, ports, instance):
        self.instance = instance
        self.ports = ports
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(("COMPOSE_", "DOCKER_", "IT_"))}
        self.env.update({k: str(v) for k, v in ports.items()}, IT_INSTANCE=instance or "uninitialized")
        self.compose = [
            "compose",
            "--project-name",
            PROJECT,
            "--env-file",
            str(config),
            "-f",
            str(HERE / "compose.yaml"),
        ]

    def docker(self, *args, capture=True):
        cmd = ["docker", "--host", "unix:///var/run/docker.sock", *args]
        return subprocess.run(
            cmd, env=self.env, check=True, stdout=subprocess.PIPE if capture else None, text=True
        ).stdout

    def dc(self, *args, capture=True):
        return self.docker(*self.compose, *args, capture=capture)

    def check_ownership(self):
        expected = {
            ("volume", PROJECT + "_pg19"),
            ("volume", PROJECT + "_broker"),
            ("network", PROJECT + "_integration"),
        }
        for kind in ("volume", "network"):
            names = self.docker(kind, "ls", "--format", "{{.Name}}").splitlines()
            for name in names:
                if (kind, name) in expected:
                    self.check_label(kind, name, ".Labels")
        for cid in self.docker(
            "ps", "-aq", "--filter", f"label=com.docker.compose.project={PROJECT}"
        ).splitlines():
            self.check_label("container", cid, ".Config.Labels")

    def check_label(self, kind, name, field):
        label = self.docker(
            kind, "inspect", "--format", "{{index " + field + ' "' + LABEL + '"}}', name
        ).strip()
        if not self.instance or label != self.instance:
            raise StandError(f"Ownership mismatch for {kind} {name}. Restore the matching stand material.")

    def check_ports(self):
        for service, target, key in (
            ("postgres", "5432", "IT_PG_PORT"),
            ("rabbitmq", "5671", "IT_AMQPS_PORT"),
            ("rabbitmq", "15671", "IT_MANAGEMENT_PORT"),
        ):
            if self.dc("port", service, target).strip() != f"127.0.0.1:{self.ports[key]}":
                raise StandError(f"Unexpected published port for {service}/{target}.")

    def check_idle(self):
        output = self.dc(
            "exec",
            "-T",
            "--user",
            "rabbitmq",
            "rabbitmq",
            "rabbitmqctl",
            "list_queues",
            "-p",
            VHOST,
            "name",
            "messages_ready",
            "messages_unacknowledged",
            "consumers",
            "--formatter",
            "json",
            "--silent",
        )
        queues = json.loads(output)
        if {q["name"] for q in queues} != {"audit.requests", "audit.requests.dlq"} or any(
            int(q[k]) for q in queues for k in ("messages_ready", "messages_unacknowledged", "consumers")
        ):
            raise StandError(
                "Expected two empty queues without consumers. Inspect the stand; data was preserved."
            )


def require_wsl():
    release = Path("/proc/sys/kernel/osrelease")
    if not release.is_file() or "microsoft" not in release.read_text().lower():
        raise StandError("Run the stand in WSL2 using the local Docker socket.")


def run(action):
    require_wsl()
    config = HERE / ".env.integration"
    if not config.exists():
        config = HERE / ".env.integration.example"
    ports = read_ports(config)
    instance = (RUNTIME / "instance").read_text().strip() if (RUNTIME / "instance").is_file() else None
    if instance is not None and not re.fullmatch("[0-9a-f]{32}", instance):
        raise StandError("Invalid instance marker.")
    stack = Stack(config, ports, instance)
    stack.check_ownership()
    if action == "up":
        prepare(RUNTIME)
        stack = Stack(config, ports, (RUNTIME / "instance").read_text().strip())
        stack.dc("up", "--detach", "--wait", "--wait-timeout", "180", capture=False)
        stack.check_ports()
        return
    if not instance:
        raise StandError("Stand material is absent; use make integration-up for a new stand.")
    if action == "down":
        stack.dc("down", capture=False)
        return
    if action == "logs":
        stack.dc("logs", "--tail", "100", capture=False)
        return
    stack.check_ports()
    services = Services(RUNTIME, ports)
    if action == "init":
        services.init_database()
        services.init_broker()
    services.check()
    stack.check_idle()
    if action == "test":
        env = {k: v for k, v in os.environ.items() if not k.startswith(("KUBE_ADVISOR_", "PG", "PYTEST_"))}
        env.update(services.test_environment(), PYTEST_DISABLE_PLUGIN_AUTOLOAD="1")
        subprocess.run(
            [
                sys.executable,
                "-m",
                "pytest",
                "-q",
                "tests/integration/test_rabbitmq_postgres.py",
                "tests/integration/test_local_stand.py",
                "--run-live-integration",
            ],
            cwd=ROOT,
            env=env,
            check=True,
        )
        # A delivery without ack would have returned to the queue on channel close.
        stack.check_idle()
    print(f"integration-{action}: OK")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("up", "init", "check", "test", "logs", "down"))
    args = parser.parse_args()
    try:
        with (HERE / ".stand.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            run(args.action)
    except BlockingIOError:
        sys.exit("Another stand command is running.")
    except StandError as exc:
        sys.exit(str(exc))
    except (ValueError, OSError, URLError, psycopg.Error, subprocess.CalledProcessError) as exc:
        sys.exit(f"Stand operation failed ({type(exc).__name__}). See docs/local-integration-stand.md.")


if __name__ == "__main__":
    main()
