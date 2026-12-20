"""PostgreSQL-журнал Pilot. DDL выполняется отдельно от приложения."""

from contextlib import contextmanager
from uuid import UUID

from .jobs import JobBusy, Record, State
from .messaging import AuditRequest
from .models import Report, Snapshot

_COLUMNS = "request, snapshot, state, attempts, report"


def _read(connection, key: UUID) -> Record | None:
    row = connection.execute(
        "SELECT " + _COLUMNS + " FROM app.diagnostic_jobs WHERE request_id=%s", (key,)
    ).fetchone()
    if row is None:
        return None
    request, snapshot, state, attempts, report = row
    return Record(request=request, snapshot=snapshot, state=state, attempts=attempts, report=report)


class PostgresJob:
    def __init__(self, connection, key: UUID):
        self.connection = connection
        self.key = key
        self.record = _read(connection, key)

    def start(self) -> None:
        self.connection.execute(
            "UPDATE app.diagnostic_jobs SET state='running', attempts=attempts+1 WHERE request_id=%s",
            (self.key,),
        )

    def finish(self, state: State, report: Report | None = None) -> None:
        from psycopg.types.json import Jsonb

        value = Jsonb(report.model_dump(mode="json")) if report is not None else None
        self.connection.execute(
            "UPDATE app.diagnostic_jobs SET state=%s, report=%s WHERE request_id=%s", (state, value, self.key)
        )


class PostgresJournal:
    def __init__(self, dsn: str):
        if not dsn:
            raise ValueError("Не задан KUBE_ADVISOR_JOB_DSN.")
        self._dsn = dsn

    def connect(self):
        import psycopg

        return psycopg.connect(
            self._dsn, autocommit=True, connect_timeout=4, options="-c statement_timeout=8000"
        )

    def get(self, key: UUID) -> Record | None:
        with self.connect() as conn:
            return _read(conn, key)

    def reserve(self, request: AuditRequest, snapshot: Snapshot) -> Record:
        from psycopg.types.json import Jsonb

        with self.connect() as conn:
            conn.execute(
                "INSERT INTO app.diagnostic_jobs(request_id, request, snapshot) VALUES(%s,%s,%s) "
                "ON CONFLICT (request_id) DO NOTHING",
                (
                    request.request_id,
                    Jsonb(request.model_dump(mode="json")),
                    Jsonb(snapshot.model_dump(mode="json")),
                ),
            )
            row = _read(conn, request.request_id)
            if row is None:
                raise RuntimeError("Задание недоступно после записи.")
            return row

    def queued(self, key: UUID) -> None:
        with self.connect() as conn:
            conn.execute(
                "UPDATE app.diagnostic_jobs SET state='queued' WHERE request_id=%s AND state='pending'",
                (key,),
            )

    @contextmanager
    def lock(self, key: UUID):
        # Сессионная блокировка переживает autocommit и освобождается при закрытии соединения.
        with self.connect() as conn:
            (acquired,) = conn.execute(
                "SELECT pg_try_advisory_lock(%s::bigint)", (int.from_bytes(key.bytes[:8], signed=True),)
            ).fetchone()
            if not acquired:
                raise JobBusy("Запрос уже обрабатывается.")
            yield PostgresJob(conn, key)
