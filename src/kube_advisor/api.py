"""ASGI factories. Выбор demo явный, получение данных происходит по запросу."""

from datetime import datetime
from importlib.resources import files

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel

from .diagnostics import Diagnostics, MissingResource, PartialSnapshot
from .models import DEMO, Pod, Report, Snapshot, Target
from .snapshot import demo_snapshot


class BodyLimit:
    """Ограничиваем JSON до парсинга, в том числе при chunked transfer."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] != "POST":
            return await self.app(scope, receive, send)
        size = 0

        async def bounded():
            nonlocal size
            message = await receive()
            size += len(message.get("body", b""))
            if size > 4096:
                raise HTTPException(413, "Запрос превышает 4096 байт.")
            return message

        return await self.app(scope, bounded, send)


class PodList(BaseModel):
    mode: str
    observed_at: datetime
    snapshot_id: str
    pods: list[Pod]
    errors: dict[str, str]


def create_app(service: Diagnostics | None = None, *, mode: str = "источник не выбран") -> FastAPI:
    app = FastAPI(title="Kube-Advisor", version="0.1.0")

    app.add_middleware(BodyLimit)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, exc: RequestValidationError) -> JSONResponse:
        return JSONResponse(status_code=422, content={"detail": "Некорректные параметры запроса."})

    def snapshot() -> Snapshot:
        if service is None:
            raise HTTPException(503, "Источник не выбран.")
        try:
            return service.source()
        except (OSError, RuntimeError, ValueError, ImportError):
            raise HTTPException(503, "Источник недоступен.") from None

    @app.get("/", response_class=HTMLResponse, include_in_schema=False)
    def index() -> str:
        return files(__package__).joinpath("index.html").read_text(encoding="utf-8")

    @app.get("/health")
    def health() -> dict:
        return {"status": "ok", "mode": mode}

    @app.get("/ready")
    def ready() -> dict:
        snap = snapshot()
        if snap.errors:
            raise HTTPException(503, "Снимок неполон.")
        return {"status": "ready", "mode": snap.mode}

    @app.get("/api/v1/pods")
    def pods(namespace: str | None = None) -> PodList:
        snap = snapshot()
        return PodList(
            mode=snap.mode,
            observed_at=snap.observed_at,
            snapshot_id=snap.snapshot_id,
            errors=snap.errors,
            pods=[p for p in snap.pods if namespace is None or p.namespace == namespace],
        )

    @app.post("/api/v1/diagnostics/pod")
    def analyze(target: Target) -> Report:
        snap = snapshot()
        try:
            return service.analyze(snap, target)
        except MissingResource as exc:
            raise HTTPException(404, str(exc)) from None
        except PartialSnapshot as exc:
            raise HTTPException(503, str(exc)) from None

    return app


def demo_app() -> FastAPI:
    return create_app(Diagnostics(demo_snapshot), mode=DEMO)
