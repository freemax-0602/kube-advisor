from fastapi.testclient import TestClient

from kube_advisor.api import create_app, demo_app
from kube_advisor.models import DEMO


def test_demo_endpoints():
    client = TestClient(demo_app())
    assert client.get("/health").json()["mode"] == DEMO
    assert client.get("/ready").status_code == 200
    pods = client.get("/api/v1/pods", params={"namespace": "staging"}).json()
    assert len(pods["pods"]) == 1 and pods["mode"] == DEMO
    url = "/api/v1/diagnostics/pod"
    target = {"name": "nginx-deployment-75c4d6", "namespace": "default"}
    assert client.post(url, json=target).json()["hypotheses"]
    assert client.post(url, json={**target, "name": "other"}).status_code == 404
    assert client.post(url, json={**target, "container": "other"}).status_code == 404
    assert client.post(url, json={"name": "$shell"}).status_code == 422


def test_no_implicit_source():
    client = TestClient(create_app())
    assert client.get("/ready").status_code == 503
    assert client.get("/api/v1/pods").status_code == 503


def test_web_entry():
    client = TestClient(demo_app())
    page = client.get("/")
    assert page.status_code == 200 and "text/html" in page.headers["content-type"]
    assert "/api/v1/pods" in page.text and "/api/v1/diagnostics/pod" in page.text
    assert "observed_at" in client.get("/api/v1/pods").json()


def test_missing_source_does_not_return_demo_or_raw_errors():
    from kube_advisor.diagnostics import Diagnostics

    def failed():
        raise TimeoutError("sensitive upstream details")

    client = TestClient(create_app(Diagnostics(failed)))
    response = client.get("/api/v1/pods")
    assert response.status_code == 503 and "sensitive" not in response.text
    invalid = client.post("/api/v1/diagnostics/pod", json={"namespace": "default", "name": "token=private"})
    assert invalid.status_code == 422 and "private" not in invalid.text


def test_oversized_json_is_rejected():
    response = TestClient(demo_app()).post(
        "/api/v1/diagnostics/pod", content=b" " * 4097 + b"{}", headers={"content-type": "application/json"}
    )
    assert response.status_code == 413
