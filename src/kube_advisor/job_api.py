"""Очередь доступна только в явно выбранных ASGI factories."""

import os
from functools import partial
from uuid import UUID

from fastapi import FastAPI, HTTPException

from .api import create_app
from .broker import AsyncProducer
from .collector import live_snapshot
from .config import validate_source, validate_url
from .diagnostics import Diagnostics, MissingResource
from .jobs import Conflict, JobInput, Jobs, OutsideNamespace, Result
from .journal import PostgresJournal
from .models import DEMO, LIVE
from .snapshot import demo_snapshot


def install_jobs(app: FastAPI, jobs: Jobs) -> None:
    from psycopg import Error as DatabaseError

    @app.post("/api/v1/jobs", status_code=202)
    async def submit(body: JobInput) -> Result:
        try:
            return await jobs.submit(body)
        except OutsideNamespace as exc:
            raise HTTPException(422, str(exc)) from None
        except Conflict as exc:
            raise HTTPException(409, str(exc)) from None
        except (DatabaseError, RuntimeError, OSError, ValueError, ImportError):
            raise HTTPException(503, "Постановка не подтверждена. Повторите прежний request_id.") from None

    @app.get("/api/v1/jobs/{request_id}")
    async def result(request_id: UUID) -> Result:
        try:
            return await jobs.result(request_id)
        except MissingResource:
            raise HTTPException(404, "Задание отсутствует.") from None
        except (DatabaseError, RuntimeError, OSError, ValueError, ImportError):
            raise HTTPException(503, "Хранилище результата недоступно.") from None


def _application(live: bool, queued: bool) -> FastAPI:
    mode, context, source = DEMO, "demo", demo_snapshot
    namespace = None
    if live:
        context = os.environ.get("KUBE_ADVISOR_CONTEXT", "")
        mode = LIVE
        namespace = os.environ.get("KUBE_ADVISOR_NAMESPACE") or "default"
        validate_source(context, namespace)
        source = partial(live_snapshot, context=context, namespace=namespace)
    app = create_app(Diagnostics(source), mode=mode)
    if queued:
        validate_url(os.environ.get("KUBE_ADVISOR_AMQP_URL", ""))
        journal = PostgresJournal(os.environ.get("KUBE_ADVISOR_JOB_DSN", ""))
        install_jobs(app, Jobs(journal, AsyncProducer(), source, mode, context, namespace))
    return app


def live_app() -> FastAPI:
    return _application(True, False)


def queued_demo_app() -> FastAPI:
    return _application(False, True)


def queued_live_app() -> FastAPI:
    return _application(True, True)
