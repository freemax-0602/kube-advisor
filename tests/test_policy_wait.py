import asyncio

import httpx
import pytest


@pytest.fixture
def probe(monkeypatch):
    from pathlib import Path
    from types import SimpleNamespace

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "deploy/integration"))
    import services

    clock = SimpleNamespace(now=0.0)
    monkeypatch.setattr(
        services,
        "time",
        SimpleNamespace(monotonic=lambda: clock.now, sleep=lambda s: setattr(clock, "now", clock.now + s)),
    )
    return services.Services(Path("."), {}), clock


POLICY = {"name": "test", "definition": {"overflow": "reject-publish"}}


@pytest.mark.parametrize("late", [True, False])
def test_policy_wait_shares_deadline(probe, late):
    service, clock = probe
    deadlines = []

    async def get(path, *, timeout):
        deadlines.append((clock.now, timeout))
        clock.now += min(timeout, 0.65)
        if path.startswith("policies/"):
            return POLICY
        if late or clock.now < 4:
            return {"policy": None}
        return {"policy": "test", "effective_policy_definition": POLICY["definition"]}

    async def pause(delay):
        clock.now += delay

    check = service.wait_policies({"primary": POLICY, "secondary": POLICY}, get, pause)
    if late:
        from errors import StandError

        with pytest.raises(StandError, match="15 seconds.*primary"):
            asyncio.run(check)
        assert clock.now == 15
    else:
        asyncio.run(check)
    assert all(0 < t <= min(8, 15 - now) for now, t in deadlines)


@pytest.mark.parametrize(
    "error",
    [
        httpx.HTTPStatusError(
            "denied", request=httpx.Request("GET", "https://localhost"), response=httpx.Response(401)
        ),
        httpx.ConnectError("TLS"),
        {"name": "wrong"},
    ],
)
def test_permanent_failure_not_retried(probe, error):
    from errors import StandError

    service, clock = probe

    async def get(path, *, timeout):
        if isinstance(error, Exception):
            raise error
        return error

    with pytest.raises((StandError, httpx.HTTPError)):
        asyncio.run(service.wait_policies({"primary": POLICY}, get))
    assert clock.now == 0


@pytest.mark.parametrize("changed", ["assignment", "effective"])
def test_wrong_queue_configuration_is_permanent(probe, changed):
    from errors import StandError

    service, clock = probe

    async def get(path, *, timeout):
        if path.startswith("policies/"):
            return POLICY
        return {
            "policy": "other" if changed == "assignment" else POLICY["name"],
            "effective_policy_definition": {"overflow": "drop-head"}
            if changed == "effective"
            else POLICY["definition"],
        }

    with pytest.raises(StandError):
        asyncio.run(service.wait_policies({"primary": POLICY}, get))
    assert clock.now == 0


def test_pending_http_404_then_applied(probe):
    service, clock = probe

    async def get(path, *, timeout):
        if clock.now == 0:
            raise httpx.HTTPStatusError(
                "not visible", request=httpx.Request("GET", "https://localhost"), response=httpx.Response(404)
            )
        return (
            POLICY
            if path.startswith("policies/")
            else {"policy": "test", "effective_policy_definition": POLICY["definition"]}
        )

    async def pause(delay):
        clock.now += delay

    asyncio.run(service.wait_policies({"primary": POLICY}, get, pause))
    assert clock.now == 1


def test_management_error_does_not_echo_credentials(probe):
    import ssl

    from services import management_error

    denied = httpx.HTTPStatusError(
        "private-marker", request=httpx.Request("GET", "https://localhost"), response=httpx.Response(403)
    )
    assert "HTTP 403" in str(management_error(denied)) and "private-marker" not in str(
        management_error(denied)
    )
    failed = httpx.ConnectError("private-marker")
    failed.__cause__ = ssl.SSLCertVerificationError("private-marker")
    assert "TLS" in str(management_error(failed)) and "private-marker" not in str(management_error(failed))


def test_management_paths_with_http_adapter(probe, monkeypatch):
    service, _ = probe
    requests = []

    def respond(request):
        requests.append((request.method, request.url.path))
        if request.method in ("PUT", "POST"):
            return httpx.Response(204)
        data = (
            POLICY
            if "/policies/" in request.url.path
            else {"policy": "test", "effective_policy_definition": POLICY["definition"]}
        )
        return httpx.Response(200, json=data)

    monkeypatch.setattr(service, "password", lambda _: "synthetic")
    monkeypatch.setattr(
        service,
        "management_options",
        lambda: {"base_url": "https://stand.invalid/api/", "transport": httpx.MockTransport(respond)},
    )
    service.init_broker()
    service.check_policies({"primary": POLICY})
    assert requests == [
        ("PUT", "/api/users/stand_producer"),
        ("PUT", "/api/users/stand_consumer"),
        ("POST", "/api/definitions"),
        ("GET", "/api/policies/diagnostic-test-local/test"),
        ("GET", "/api/queues/diagnostic-test-local/primary"),
    ]
