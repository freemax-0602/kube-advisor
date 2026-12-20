"""Только для специально подготовленных оператором изолированных vhost и БД."""

import asyncio
import os
from urllib.parse import unquote, urlsplit
from uuid import uuid4

import pytest


def isolated_config(sender, reader, dsn):
    from psycopg import Error
    from psycopg.conninfo import conninfo_to_dict

    try:
        urls = [urlsplit(url) for url in (sender, reader)]
        test_db = conninfo_to_dict(dsn).get("dbname", "").endswith("_test")
        test_scope = all(
            u.scheme == "amqps" and unquote(u.path).lstrip("/").startswith("diagnostic-test-") for u in urls
        ) and (urls[0].hostname, urls[0].port, urls[0].path) == (urls[1].hostname, urls[1].port, urls[1].path)
    except (ValueError, Error):
        return False
    return test_db and test_scope


def test_invalid_isolation_config_stops_before_connect():
    assert not isolated_config("", "", "synthetic-private-fragment")


def test_real_queue_result_and_dlq(pytestconfig):
    if not pytestconfig.getoption("--run-live-integration"):
        pytest.skip("requires --run-live-integration and dedicated test services")

    from functools import partial

    from kube_advisor.broker import AsyncProducer, connect_url, serve
    from kube_advisor.diagnostics import diagnose
    from kube_advisor.jobs import JobInput, Jobs
    from kube_advisor.journal import PostgresJournal
    from kube_advisor.models import DEMO, Target
    from kube_advisor.snapshot import demo_snapshot

    sender = os.environ.get("KUBE_ADVISOR_TEST_PRODUCER_URL", "")
    reader = os.environ.get("KUBE_ADVISOR_TEST_CONSUMER_URL", "")
    dsn = os.environ.get("KUBE_ADVISOR_TEST_JOB_DSN", "")
    if not isolated_config(sender, reader, dsn):
        pytest.fail("Required: a dedicated diagnostic-test-* vhost and *_test database", pytrace=False)

    async def scenario():
        ca = os.environ.get("KUBE_ADVISOR_TEST_AMQP_CA") or None
        store = PostgresJournal(dsn)
        producer = AsyncProducer(partial(connect_url, sender, ca))
        connect = partial(connect_url, reader, ca)
        jobs = Jobs(store, producer, demo_snapshot, DEMO, "demo")
        body = JobInput(request_id=uuid4(), target=Target(namespace="default", name="web-ready"))
        result = await jobs.submit(body)
        request = (await asyncio.to_thread(store.get, result.request_id)).request
        await producer.send(request)
        # Неизвестный ID проходит в DLQ после обоих сообщений исходного задания.
        unknown = request.model_copy(update={"request_id": uuid4()})
        await producer.send(unknown)
        stop = asyncio.Event()
        task = asyncio.create_task(serve(store, diagnose, stop, connect))
        try:
            async with await connect() as connection:
                channel = await connection.channel()
                dlq = await channel.get_queue("audit.requests.dlq", ensure=False)
                async with asyncio.timeout(30):
                    async with dlq.iterator() as iterator:
                        msg = await anext(iterator)
                        if msg.message_id != str(unknown.request_id):
                            await msg.nack(requeue=True)
                            pytest.fail("Test DLQ contains unrelated data")
                        await msg.ack()
            result = await jobs.result(body.request_id)
            assert result.state == "completed" and result.attempts == 1
            assert result.report.object == body.target and result.mode == DEMO
        finally:
            stop.set()
            await asyncio.wait_for(task, 15)

    asyncio.run(scenario())
