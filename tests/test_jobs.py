import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from pamqp.commands import Basic

from kube_advisor.api import demo_app
from kube_advisor.broker import AsyncProducer, BrokerUnavailable, drain, handle_delivery, serve
from kube_advisor.diagnostics import diagnose
from kube_advisor.job_api import install_jobs
from kube_advisor.jobs import JobInput, Jobs, Record, process_job
from kube_advisor.models import DEMO, Target
from kube_advisor.snapshot import demo_snapshot

TARGET = Target(namespace="default", name="web-ready")


class MemoryJournal:
    """Test double с критической секцией, общей для конкурирующих доставок."""

    def __init__(self):
        self.rows = {}
        self.mutex = threading.RLock()

    def get(self, key):
        with self.mutex:
            return self.rows[key].model_copy(deep=True) if key in self.rows else None

    def reserve(self, request, snapshot):
        with self.mutex:
            return self.rows.setdefault(
                request.request_id, Record(request=request, snapshot=snapshot)
            ).model_copy(deep=True)

    def queued(self, key):
        with self.mutex:
            if self.rows[key].state == "pending":
                self.rows[key].state = "queued"

    @contextmanager
    def lock(self, key):
        with self.mutex:
            record = self.rows.get(key)

            def start():
                record.attempts += 1
                record.state = "running"

            def finish(state, report=None):
                record.state, record.report = state, report

            yield SimpleNamespace(record=record, start=start, finish=finish)


class Transport:
    def __init__(self):
        self.messages = []
        self.exchange = AsyncMock()
        self.exchange.publish.side_effect = self.capture
        self.channel = AsyncMock()
        self.channel.get_exchange.return_value = self.exchange
        self.conn = AsyncMock()
        self.conn.__aenter__.return_value = self.conn
        self.conn.channel.return_value = self.channel
        self.connect = AsyncMock(return_value=self.conn)

    def capture(self, message, **kwargs):
        assert kwargs["mandatory"] and kwargs["routing_key"] == "audit.requests"
        assert message.delivery_mode == 2 and message.message_id == message.correlation_id
        delivery = SimpleNamespace(
            body=message.body,
            message_id=message.message_id,
            correlation_id=message.correlation_id,
            ack=AsyncMock(),
            nack=AsyncMock(),
        )
        self.messages.append(delivery)
        return Basic.Ack()


def setup():
    store, wire = MemoryJournal(), Transport()
    jobs = Jobs(store, AsyncProducer(wire.connect, 0), demo_snapshot, DEMO, "demo")
    return store, wire, jobs, JobInput(request_id=uuid4(), target=TARGET)


def test_endpoint_to_delivery_to_result():
    from fastapi.testclient import TestClient

    store, wire, jobs, body = setup()
    app = demo_app()
    install_jobs(app, jobs)
    client = TestClient(app)
    url = "/api/v1/jobs"
    payload = body.model_dump(mode="json")
    assert client.post(url, json=payload).json()["state"] == "queued"
    assert client.post(url, json=payload).status_code == 202
    assert len(wire.messages) == 1
    delivery = wire.messages[0]
    delivery.ack.side_effect = lambda: store.rows[body.request_id].state == "completed" or pytest.fail()
    asyncio.run(handle_delivery(delivery, store, diagnose))
    result = client.get(url + "/" + str(body.request_id)).json()
    assert result["correlation_id"] == str(body.request_id)
    assert result["report"]["snapshot_id"] == result["snapshot_id"]
    assert result["report"]["mode"] == DEMO and result["attempts"] == 1
    assert (
        client.post(url, json={**payload, "target": {"name": "other", "namespace": "default"}}).status_code
        == 409
    )
    assert client.get(url + "/" + str(uuid4())).status_code == 404


def test_simultaneous_submissions_and_redelivery():
    store, _, jobs, body = setup()

    async def submit():
        await asyncio.gather(*(jobs.submit(body) for _ in range(6)))

    asyncio.run(submit())
    request = store.get(body.request_id).request
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: process_job(store, request, diagnose), range(8)))
    assert results == ["ack"] * 8 and len(store.rows) == 1 and store.get(body.request_id).attempts == 1


def test_ambiguous_confirm_can_resubmit_same_job():
    store, wire, jobs, body = setup()
    wire.exchange.publish.side_effect = TimeoutError("synthetic")
    with pytest.raises(BrokerUnavailable):
        asyncio.run(jobs.submit(body))
    assert store.get(body.request_id).state == "pending" and wire.connect.await_count == 3
    jobs.source = pytest.fail
    wire.exchange.publish.side_effect = wire.capture
    assert asyncio.run(jobs.submit(body)).state == "queued"
    assert wire.messages[0].message_id == str(body.request_id)


def test_retry_and_dead_letter():
    store, wire, jobs, body = setup()
    asyncio.run(jobs.submit(body))
    msg = wire.messages[0]

    def fail(*args):
        raise RuntimeError("synthetic")

    for _ in range(4):
        asyncio.run(handle_delivery(msg, store, fail))
    assert [call.kwargs["requeue"] for call in msg.nack.await_args_list] == [True, True, False, False]
    assert store.get(body.request_id).state == "failed" and store.get(body.request_id).attempts == 3
    msg.ack.assert_not_awaited()


def test_bad_message_never_runs_diagnostics():
    store, wire, jobs, body = setup()
    asyncio.run(jobs.submit(body))
    msg = wire.messages[0]
    msg.correlation_id = str(uuid4())
    asyncio.run(handle_delivery(msg, store, pytest.fail))
    msg.nack.assert_awaited_once_with(requeue=False)
    assert store.get(body.request_id).attempts == 0


def test_stop_waits_for_current_delivery():
    async def scenario():
        stop, started, release = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def deliveries():
            yield 1
            pytest.fail("new delivery after stop")

        async def handle(_):
            started.set()
            await release.wait()

        task = asyncio.create_task(drain(deliveries(), handle, stop))
        await asyncio.wait_for(started.wait(), 2)
        stop.set()
        assert not task.done()
        release.set()
        await asyncio.wait_for(task, 2)

    asyncio.run(scenario())


def test_consumer_unavailable_and_idle_shutdown():
    async def scenario():
        connect = AsyncMock(side_effect=OSError())
        with pytest.raises(BrokerUnavailable):
            await serve(MemoryJournal(), diagnose, asyncio.Event(), connect, delay=0)
        assert connect.await_count == 3
        started, stop = asyncio.Event(), asyncio.Event()

        async def deliveries():
            started.set()
            await asyncio.Future()
            yield None

        task = asyncio.create_task(drain(deliveries(), pytest.fail, stop))
        await asyncio.wait_for(started.wait(), 2)
        stop.set()
        await asyncio.wait_for(task, 2)

    asyncio.run(scenario())


def test_same_cluster_namespaces_do_not_share_job_results():
    from kube_advisor.diagnostics import MissingResource
    from kube_advisor.jobs import OutsideNamespace

    store, _, default, body = setup()
    default.namespace = "default"
    staging = Jobs(store, default.producer, demo_snapshot, DEMO, "demo", "staging")
    asyncio.run(default.submit(body))
    with pytest.raises(OutsideNamespace):
        asyncio.run(staging.submit(body))
    with pytest.raises(MissingResource):
        asyncio.run(staging.result(body.request_id))


def test_busy_job_requeues_without_spending_attempt(monkeypatch):
    from kube_advisor.jobs import JobBusy

    store, wire, jobs, body = setup()
    asyncio.run(jobs.submit(body))

    def busy(key):
        raise JobBusy()

    monkeypatch.setattr(store, "lock", busy)
    asyncio.run(handle_delivery(wire.messages[0], store, pytest.fail))
    wire.messages[0].nack.assert_awaited_once_with(requeue=True)
    assert store.get(body.request_id).attempts == 0


def test_storage_failure_before_ack(monkeypatch):
    store, wire, jobs, body = setup()
    asyncio.run(jobs.submit(body))
    lock = store.lock

    @contextmanager
    def failing(key):
        def fail(*_):
            raise OSError()

        with lock(key) as job:
            job.finish = fail
            yield job

    monkeypatch.setattr(store, "lock", failing)
    with pytest.raises(OSError):
        asyncio.run(handle_delivery(wire.messages[0], store, diagnose))
    wire.messages[0].ack.assert_not_awaited()
    wire.messages[0].nack.assert_not_awaited()
