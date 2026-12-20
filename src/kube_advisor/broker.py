"""Асинхронный AMQPS транспорт для существующей топологии Pilot."""

import asyncio
import os
import signal
import ssl
from collections.abc import Awaitable, Callable
from contextlib import suppress
from functools import partial

from .config import validate_url
from .jobs import JobBusy, Journal, process_job
from .messaging import EXCHANGE, ROUTING_KEY, AuditRequest, InvalidDelivery, decode


class BrokerUnavailable(RuntimeError):
    pass


async def connect_url(url: str, ca: str | None):
    import aio_pika

    validate_url(url)
    context = ssl.create_default_context(cafile=ca)
    return await aio_pika.connect(url, ssl_context=context, timeout=5)


async def connection_from_env():
    return await connect_url(
        os.environ.get("KUBE_ADVISOR_AMQP_URL", ""), os.environ.get("KUBE_ADVISOR_AMQP_CA") or None
    )


class AsyncProducer:
    def __init__(self, connect: Callable = connection_from_env, delay: float = 0.5):
        self.connect = connect
        self.delay = delay

    async def send(self, request: AuditRequest) -> None:
        from aio_pika import DeliveryMode, Message
        from aiormq.exceptions import AMQPError
        from pamqp.commands import Basic

        key = str(request.request_id)
        message = Message(
            request.model_dump_json().encode(),
            message_id=key,
            correlation_id=key,
            content_type="application/json",
            delivery_mode=DeliveryMode.PERSISTENT,
        )
        for attempt in range(3):
            try:
                async with asyncio.timeout(12):
                    async with await self.connect() as conn:
                        channel = await conn.channel(publisher_confirms=True, on_return_raises=True)
                        exchange = await channel.get_exchange(EXCHANGE, ensure=False)
                        confirm = await exchange.publish(
                            message, routing_key=ROUTING_KEY, mandatory=True, timeout=5
                        )
                        if not isinstance(confirm, Basic.Ack):
                            raise BrokerUnavailable("Нет положительного confirm.")
                return
            except (AMQPError, OSError, RuntimeError):
                if attempt == 2:
                    raise BrokerUnavailable(
                        "Публикация не подтверждена. Повторите тот же request_id."
                    ) from None
                await asyncio.sleep(self.delay * 2**attempt)


async def handle_delivery(message, journal: Journal, analyze: Callable) -> None:
    try:
        request = decode(message.body, message.message_id)
        if message.correlation_id is not None and message.correlation_id != message.message_id:
            raise InvalidDelivery("Несогласованный correlation_id.")
        outcome = await asyncio.to_thread(process_job, journal, request, analyze)
    except JobBusy:
        await asyncio.sleep(0.5)
        outcome = "retry"
    except InvalidDelivery:
        outcome = "dead"
    if outcome == "ack":
        await message.ack()
    else:
        await message.nack(requeue=outcome == "retry")


async def drain(iterator, handle: Callable[..., Awaitable], stop: asyncio.Event) -> None:
    """При остановке заканчиваем текущую доставку и освобождаем pending __anext__."""
    stopping = asyncio.create_task(stop.wait())
    try:
        while not stop.is_set():
            pending = asyncio.create_task(anext(iterator))
            try:
                done, _ = await asyncio.wait((stopping, pending), return_when=asyncio.FIRST_COMPLETED)
                if pending in done:
                    await handle(pending.result())
            finally:
                if not pending.done():
                    pending.cancel()
                    with suppress(asyncio.CancelledError):
                        await pending
    finally:
        stopping.cancel()
        with suppress(asyncio.CancelledError):
            await stopping


async def serve(
    journal: Journal,
    analyze: Callable,
    stop: asyncio.Event,
    connect: Callable = connection_from_env,
    delay: float = 1.0,
) -> None:
    from aiormq.exceptions import AMQPError
    from psycopg import Error as DatabaseError

    for attempt in range(3):
        if stop.is_set():
            return
        try:
            async with await connect() as conn:
                channel = await conn.channel(publisher_confirms=False)
                await channel.set_qos(prefetch_count=1)
                queue = await channel.get_queue(ROUTING_KEY, ensure=False)
                async with queue.iterator() as iterator:
                    await drain(iterator, partial(handle_delivery, journal=journal, analyze=analyze), stop)
            return
        except (AMQPError, OSError, DatabaseError, StopAsyncIteration, RuntimeError):
            if stop.is_set():
                return
            if attempt == 2:
                raise BrokerUnavailable(
                    "Consumer остановлен после трёх ошибок транспорта или журнала."
                ) from None
            try:
                await asyncio.wait_for(stop.wait(), timeout=delay * 2**attempt)
            except TimeoutError:
                pass


async def run_consumer(use_rag: bool) -> None:
    from .diagnostics import diagnose
    from .journal import PostgresJournal
    from .models import LIVE
    from .rag import RagPipeline

    journal = PostgresJournal(os.environ.get("KUBE_ADVISOR_JOB_DSN", ""))
    validate_url(os.environ.get("KUBE_ADVISOR_AMQP_URL", ""))
    enrich = RagPipeline() if use_rag else None

    def analyze(snapshot, target):
        report = diagnose(snapshot, target)
        if enrich is not None and snapshot.mode == LIVE:
            enrich(snapshot, report)
        return report

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    try:
        await serve(journal, analyze, stop)
    finally:
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.remove_signal_handler(sig)
