from types import SimpleNamespace

import pytest

from kube_advisor.collector import collect, live_snapshot
from kube_advisor.diagnostics import PartialSnapshot, diagnose_node
from kube_advisor.models import LIVE


class Forbidden(Exception):
    status = 403


class Core:
    def __init__(self):
        self.calls = []

    def list_namespaced_pod(self, **kwargs):
        self.calls.append(("pods", kwargs))
        item = {"metadata": {"name": "web", "namespace": "pilot"}, "status": {}}
        return SimpleNamespace(items=[item], metadata=SimpleNamespace(_continue="more"))

    def list_namespaced_event(self, **kwargs):
        self.calls.append(("events", kwargs))
        raise TimeoutError()

    def list_node(self, **kwargs):
        self.calls.append(("nodes", kwargs))
        raise Forbidden()


def test_partial_collector():
    core = Core()
    snap = collect(core, lambda obj: obj, "pilot", "test-context")
    assert snap.mode == LIVE and snap.cluster_id == "test-context"
    assert len(snap.pods) == 1 and snap.pods[0].phase is None
    assert "500" in snap.errors["pods"] and snap.errors["nodes"] == "HTTP 403"
    assert "timeout" in snap.errors["events"]
    assert "namespace" not in core.calls[-1][1]
    assert all(kw["namespace"] == "pilot" for _, kw in core.calls[:2])
    assert all(kw["_request_timeout"] == (3, 8) for _, kw in core.calls)
    with pytest.raises(PartialSnapshot):
        diagnose_node(snap, "worker-01")


def test_context_required_before_config():
    with pytest.raises(ValueError):
        live_snapshot(namespace="default", context="")
