"""Идемпотентная постановка диагностики и протокол сохранения результата."""

import asyncio
from collections.abc import Callable
from contextlib import AbstractContextManager
from typing import Literal, Protocol
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from .diagnostics import MissingResource
from .messaging import AuditRequest, InvalidDelivery
from .models import Mode, Report, Snapshot, Target

State = Literal["pending", "queued", "running", "completed", "failed"]
Outcome = Literal["ack", "retry", "dead"]
MAX_ATTEMPTS = 3


class JobInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    target: Target


class Result(BaseModel):
    request_id: UUID
    correlation_id: UUID
    snapshot_id: str
    target: Target
    mode: Mode
    state: State
    attempts: int
    report: Report | None = None


class Record(BaseModel):
    request: AuditRequest
    snapshot: Snapshot
    state: State = "pending"
    attempts: int = 0
    report: Report | None = None

    def result(self) -> Result:
        return Result(
            request_id=self.request.request_id,
            correlation_id=self.request.request_id,
            snapshot_id=self.request.snapshot_id,
            target=self.request.target,
            mode=self.snapshot.mode,
            state=self.state,
            attempts=self.attempts,
            report=self.report,
        )


class LockedJob(Protocol):
    record: Record | None

    def start(self) -> None: ...
    def finish(self, state: State, report: Report | None = None) -> None: ...


class Journal(Protocol):
    def get(self, key: UUID) -> Record | None: ...
    def reserve(self, request: AuditRequest, snapshot: Snapshot) -> Record: ...
    def queued(self, key: UUID) -> None: ...
    def lock(self, key: UUID) -> AbstractContextManager[LockedJob]: ...


class Producer(Protocol):
    async def send(self, request: AuditRequest) -> None: ...


class JobBusy(RuntimeError):
    """Другой consumer уже обрабатывает этот ID."""


class Conflict(ValueError):
    pass


class OutsideNamespace(ValueError):
    pass


class Jobs:
    def __init__(
        self,
        journal: Journal,
        producer: Producer,
        source: Callable[[], Snapshot],
        mode: Mode,
        cluster_id: str,
        namespace: str | None = None,
    ):
        self.journal = journal
        self.producer = producer
        self.source = source
        self.mode = mode
        self.cluster_id = cluster_id
        self.namespace = namespace

    def matches_source(self, row: Record) -> bool:
        return (row.snapshot.mode, row.snapshot.cluster_id) == (self.mode, self.cluster_id) and (
            self.namespace is None or row.request.target.namespace == self.namespace
        )

    async def submit(self, body: JobInput) -> Result:
        if self.namespace is not None and body.target.namespace != self.namespace:
            raise OutsideNamespace("Namespace находится вне области API.")
        row = await asyncio.to_thread(self.journal.get, body.request_id)
        if row is None:
            snap = await asyncio.to_thread(self.source)
            if (snap.mode, snap.cluster_id) != (self.mode, self.cluster_id):
                raise RuntimeError("Источник вернул другой режим или кластер.")
            request = AuditRequest(
                schema_version="1",
                request_id=body.request_id,
                snapshot_id=snap.snapshot_id,
                target=body.target,
            )
            row = await asyncio.to_thread(self.journal.reserve, request, snap)
        if not self.matches_source(row) or row.request.target != body.target:
            raise Conflict("ID уже связан с другим запросом.")
        if row.state == "pending":
            await self.producer.send(row.request)
            await asyncio.to_thread(self.journal.queued, body.request_id)
            return await self.result(body.request_id)
        return row.result()

    async def result(self, key: UUID) -> Result:
        row = await asyncio.to_thread(self.journal.get, key)
        if row is None or not self.matches_source(row):
            raise MissingResource("Задание отсутствует.")
        return row.result()


def process_job(
    journal: Journal, request: AuditRequest, analyze: Callable[[Snapshot, Target], Report]
) -> Outcome:
    """Под блокировкой конкретного ID фиксируем попытку до вызова диагностики."""
    with journal.lock(request.request_id) as job:
        row = job.record
        if row is None or row.request != request or row.snapshot.snapshot_id != request.snapshot_id:
            raise InvalidDelivery("Сообщение не соответствует сохранённому заданию.")
        if row.state == "completed":
            return "ack"
        if row.state == "failed" or row.attempts >= MAX_ATTEMPTS:
            job.finish("failed")
            return "dead"
        attempt = row.attempts + 1
        job.start()
        try:
            report = analyze(row.snapshot, request.target)
        except MissingResource:
            job.finish("failed")
            return "dead"
        except Exception:  # noqa: BLE001 — worker records terminal failure or bounded retry for any callback error
            if attempt < MAX_ATTEMPTS:
                job.finish("queued")
                return "retry"
            job.finish("failed")
            return "dead"
        job.finish("completed", report)
        return "ack"
