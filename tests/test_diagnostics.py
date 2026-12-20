import json
import subprocess
import sys

import pytest

from kube_advisor.diagnostics import cluster_summary, diagnose, linked_events, node_summary
from kube_advisor.models import DEMO, Target
from kube_advisor.snapshot import demo_snapshot, excerpt

NGINX = "nginx-deployment-75c4d6"


def target(name=NGINX, namespace="default", container=None):
    return Target(name=name, namespace=namespace, container=container)


def test_cli():
    cmd = [sys.executable, "-m", "kube_advisor", "diagnose", "pod", NGINX, "-n", "default"]
    assert subprocess.run(cmd, check=False, capture_output=True).returncode
    run = subprocess.run([*cmd, "--demo", "--output", "json"], check=True, capture_output=True)
    report = json.loads(run.stdout)
    assert report["mode"] == DEMO
    assert report["hypotheses"] and report["generation"] == "rules"
    assert 'Failed to pull image "nginx:invalid-tag": manifest unknown' in next(
        f["value"] for f in report["observations"] if f["source"].startswith("Event/")
    )


@pytest.mark.parametrize("change", ["namespace", "uid", "kind", "message", "empty"])
def test_pull_needs_own_evidence(change):
    snap = demo_snapshot()
    if change == "empty":
        snap.events.clear()
    else:
        setattr(
            snap.events[0],
            change,
            {"namespace": "staging", "uid": "old", "kind": "Node", "message": None}[change],
        )
    report = diagnose(snap, target())
    assert not report.hypotheses and report.missing


def test_container_scope_and_history():
    snap = demo_snapshot()
    report = diagnose(snap, target("payments", container="worker"))
    assert "OOMKilled" in [f.value for f in report.observations if "previous" in f.source]
    assert any("--previous" in cmd for cmd in report.commands)
    snap.pods[2].containers[1].previous_reason = None
    assert "OOM" not in diagnose(snap, target("payments")).model_dump_json()
    healthy = diagnose(snap, target("payments", container="web"))
    assert not healthy.hypotheses and not any("--previous" in cmd for cmd in healthy.commands)
    assert "CrashLoop" not in healthy.model_dump_json()


def test_node_and_resource_counts():
    snap = demo_snapshot()
    assert "NotReady" in node_summary(snap.nodes[0])
    assert "Ready=Unknown" in node_summary(snap.nodes[1])
    assert "Heartbeat unavailable" in node_summary(snap.nodes[1])
    assert linked_events(snap, snap.pods[1]) == []
    assert cluster_summary(snap) == {"pods": 3, "nodes": 2, "affected": 5, "warning_events": 1}
    healthy = diagnose(snap, target("web-ready"))
    assert not healthy.hypotheses and not healthy.missing


def test_sanitize():
    assert excerpt("Authorization: Bearer dummy") == "[скрыто]"
    assert excerpt("\x1b[31mтекст\x1b[0m") == "текст"
    assert len(excerpt("x" * 700)) == 512


def test_warning_after_recovery_and_command_context():
    from kube_advisor.diagnostics import diagnose_node
    from kube_advisor.models import LIVE

    snap = demo_snapshot()
    snap.mode = LIVE
    snap.cluster_id = "pilot west"
    event = snap.events[0]
    recovered = snap.pods[-1]
    event.target, event.uid = recovered.name, recovered.uid
    assert cluster_summary(snap)["affected"] == 5
    report = diagnose(snap, target("web-ready"))
    assert not report.hypotheses
    assert all(cmd.startswith("kubectl --context='pilot west' ") for cmd in report.commands)
    assert diagnose_node(snap, "worker-01").commands == [
        "kubectl --context='pilot west' describe node worker-01"
    ]


@pytest.mark.parametrize("key", ["access_token", "client_secret", "DB_PASSWORD", "api-key"])
def test_event_credentials_do_not_reach_reports(key):
    from kube_advisor.snapshot import event_from

    snap = demo_snapshot()
    event = event_from(
        {
            "involvedObject": {"kind": "Pod", "name": NGINX, "namespace": "default", "uid": snap.pods[0].uid},
            "message": f"{key}=synthetic-private-value",
        }
    )
    snap.events = [event]
    assert "synthetic-private-value" not in diagnose(snap, target()).model_dump_json()


def test_old_image_event_remains_visible_without_explaining_new_image():
    snap = demo_snapshot()
    snap.events[0].message = 'Failed to pull image "nginx:old": manifest unknown'
    report = diagnose(snap, target())
    assert not report.hypotheses and report.missing
    assert any("nginx:old" in f.value for f in report.observations)


def test_multi_container_event_attribution():
    snap = demo_snapshot()
    pod = snap.pods[2]
    worker, web = pod.containers[1], pod.containers[0]
    for c in (worker, web):
        c.reason = "ImagePullBackOff"
        c.state = "waiting"
        c.image = "nginx:shared"
    event = snap.events[0]
    event.target, event.uid, event.path = pod.name, pod.uid, None
    event.message = 'Failed to pull image "nginx:shared": manifest unknown'
    assert not diagnose(snap, target(pod.name)).hypotheses
    event.path = "spec.containers{worker}"
    assert diagnose(snap, target(pod.name, container="worker")).hypotheses
    assert not diagnose(snap, target(pod.name, container="web")).hypotheses
