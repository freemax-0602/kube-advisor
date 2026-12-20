"""Однократный ограниченный сбор через CoreV1Api. Импорт SDK только в live-режиме."""

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from pydantic import TypeAdapter

from .config import validate_source
from .models import LIVE, Label, Snapshot
from .snapshot import excerpt, normalize


def collect(api: Any, serialize: Callable, namespace: str, context: str) -> Snapshot:
    TypeAdapter(Label).validate_python(namespace)
    data = {}
    errors = {}
    for kind, read, args in (
        ("pods", api.list_namespaced_pod, {"namespace": namespace}),
        ("events", api.list_namespaced_event, {"namespace": namespace}),
        ("nodes", api.list_node, {}),
    ):
        try:
            page = read(**args, limit=500, _request_timeout=(3, 8))
            data[kind] = [serialize(item) for item in page.items]
            if getattr(page.metadata, "_continue", None):
                errors[kind] = "Достигнут лимит выборки (500). Список неполон."
        except Exception as exc:  # noqa: BLE001 — isolated per resource, redact third-party SDK errors
            status = getattr(exc, "status", None)
            errors[kind] = f"HTTP {status}" if isinstance(status, int) else "Ошибка чтения или timeout."
    return normalize(
        data, mode=LIVE, cluster_id=excerpt(context) or "live", observed_at=datetime.now(UTC), errors=errors
    )


def live_snapshot(*, namespace: str, context: str) -> Snapshot:
    validate_source(context, namespace)
    try:
        from kubernetes import client, config

        with config.new_client_from_config(context=context, persist_config=False) as connection:
            return collect(
                client.CoreV1Api(connection), connection.sanitize_for_serialization, namespace, context
            )
    except Exception:  # noqa: BLE001 — kubeconfig loaders and credential plugins have unrelated error types
        raise RuntimeError("Kubernetes недоступен. Проверьте установку SDK и выбранный context.") from None
