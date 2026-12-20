"""Offline checks for stand isolation, command generation and local test certificates."""

import json
import subprocess
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parents[1] / "deploy/integration"


@pytest.fixture
def stand(monkeypatch):
    monkeypatch.syspath_prepend(str(HERE))
    import stand

    return stand


@pytest.mark.parametrize("override", ["15432", "15671", "0", "65536", "15433 # value", "$(invalid)"])
def test_port_guards(stand, tmp_path, override):
    conf = tmp_path / "ports"
    conf.write_text((HERE / ".env.integration.example").read_text().replace("15433", override))
    with pytest.raises(stand.StandError):
        stand.read_ports(conf)


def test_volume_ownership_blocks_mutation(stand, monkeypatch):
    ports = stand.read_ports(HERE / ".env.integration.example")
    stack = stand.Stack(HERE / ".env.integration.example", ports, "local-instance")
    calls = []

    def docker(*args):
        calls.append(args[:2])
        return stand.PROJECT + "_pg19\n" if args[:2] == ("volume", "ls") else "foreign\n"

    monkeypatch.setattr(stack, "docker", docker)
    with pytest.raises(stand.StandError, match="Ownership mismatch"):
        stack.check_ownership()
    assert calls == [("volume", "ls"), ("volume", "inspect")]


def test_queue_guard_refuses_unacked_messages(stand, monkeypatch):
    ports = stand.read_ports(HERE / ".env.integration.example")
    stack = stand.Stack(HERE / ".env.integration.example", ports, "test")
    queues = [
        {"name": name, "messages_ready": 0, "messages_unacknowledged": 0, "consumers": 0}
        for name in ["audit.requests", "audit.requests.dlq"]
    ]
    monkeypatch.setattr(stack, "dc", lambda *args: json.dumps(queues))
    stack.check_idle()
    queues[0]["messages_unacknowledged"] = 1
    with pytest.raises(stand.StandError, match="empty queues"):
        stack.check_idle()


def test_material_is_stable_and_private(stand, tmp_path):
    runtime = tmp_path / "test-stand"
    stand.prepare(runtime)
    instance = (runtime / "instance").read_text()
    fingerprints = {}
    for service in ("postgres", "rabbitmq"):
        cert = runtime / service / "server.crt"
        subprocess.run(
            [
                "openssl",
                "verify",
                "-purpose",
                "sslserver",
                "-CAfile",
                str(runtime / "ca.crt"),
                str(cert),
            ],
            capture_output=True,
            check=True,
        )
        details = subprocess.check_output(["openssl", "x509", "-in", str(cert), "-noout", "-text"], text=True)
        assert "IP Address:127.0.0.1" in details and f"DNS:{service}" in details
        fingerprints[service] = cert.read_bytes()
        assert (runtime / service / "server.key").stat().st_mode & 0o077 == 0
    assert fingerprints["postgres"] != fingerprints["rabbitmq"]
    stand.prepare(runtime)
    assert instance == (runtime / "instance").read_text()
    assert not list(runtime.rglob("ca.key"))
    assert fingerprints["rabbitmq"] == (runtime / "rabbitmq/server.crt").read_bytes()


def test_down_preserves_volumes(stand, tmp_path, monkeypatch):
    (tmp_path / "instance").write_text("1" * 32)
    monkeypatch.setattr(stand, "RUNTIME", tmp_path)
    (tmp_path / ".env.integration.example").write_bytes((HERE / ".env.integration.example").read_bytes())
    monkeypatch.setattr(stand, "HERE", tmp_path)
    monkeypatch.setattr(stand, "require_wsl", lambda: None)
    calls = []

    def docker(stack, *args, capture=True):
        calls.append(args)
        return ""

    monkeypatch.setattr(stand.Stack, "docker", docker)
    stand.run("down")
    assert [args[:2] for args in calls[:-1]] == [("volume", "ls"), ("network", "ls"), ("ps", "-aq")]
    expected = stand.Stack(stand.HERE / ".env.integration.example", {}, "1" * 32).compose
    assert calls[-1] == (*expected, "down")


def test_invalid_instance_blocks_docker(stand, tmp_path, monkeypatch):
    (tmp_path / "instance").write_text("")
    monkeypatch.setattr(stand, "RUNTIME", tmp_path)
    monkeypatch.setattr(stand, "require_wsl", lambda: None)
    monkeypatch.setattr(stand.Stack, "docker", lambda *args: pytest.fail("unexpected Docker command"))
    with pytest.raises(stand.StandError, match="Invalid instance marker"):
        stand.run("up")
