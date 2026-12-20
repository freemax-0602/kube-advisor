"""Извлекаем только диагностические поля Kubernetes API."""

import json
import re
import unicodedata
from datetime import datetime
from importlib.resources import files
from pathlib import Path

from .models import DEMO, REPLAY, Container, Event, Node, Pod, Snapshot

_ESCAPE = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\|$)|\x1b\[[0-?]*[ -/]*[@-~]")
_SENSITIVE = re.compile(
    r"(?i)\b(?:bearer\s+|basic\s+|eyJ[\w-]+\.|(?:[\w.-]*[-_.])?(?:accessToken|refreshToken|clientSecret|password|passwd|token|secret|api[-_]?key|"
    r"authorization|credential|cookie)[\"']?\s*[:=]|[a-z]+://[^\s/@]+:[^\s/@]+@)"
    r"|(?i:\b(?:postgres(?:ql)?|amqps?)://|\b(?:host|hostaddr|dbname)\s*=\s*\S+\s+(?:host|hostaddr|dbname|port|user)\s*=)"
    r"|-----BEGIN [A-Z ]*PRIVATE KEY-----"
)


def excerpt(value: object, limit: int = 512) -> str | None:
    if not isinstance(value, str) or not value:
        return None
    plain = _ESCAPE.sub("", value)
    plain = "".join(ch if ch.isprintable() else " " for ch in plain if unicodedata.category(ch) != "Cf")
    if _SENSITIVE.search(plain):
        return "[скрыто]"
    return plain[:limit]


def condition(obj: dict, kind: str) -> dict:
    return next((c for c in (obj.get("status") or {}).get("conditions") or [] if c.get("type") == kind), {})


def pod_from(obj: dict) -> Pod:
    meta = obj["metadata"]
    spec = obj.get("spec") or {}
    status = obj.get("status") or {}
    containers = []
    for field, statuses in (
        ("initContainers", "initContainerStatuses"),
        ("containers", "containerStatuses"),
        ("ephemeralContainers", "ephemeralContainerStatuses"),
    ):
        images = {c["name"]: c.get("image") for c in spec.get(field, [])}
        by_name = {c["name"]: c for c in status.get(statuses, [])}
        for name in dict.fromkeys([*images, *by_name]):
            current = by_name.get(name, {})
            states = current.get("state") or {}
            state = next(
                (key for key in ("waiting", "terminated", "running") if states.get(key) is not None), None
            )
            details = states.get(state) or {}
            previous = (current.get("lastState") or {}).get("terminated") or {}
            containers.append(
                Container(
                    name=name,
                    image=excerpt(images.get(name) or current.get("image")),
                    state=state,
                    reason=excerpt(details.get("reason")),
                    message=excerpt(details.get("message")),
                    ready=current.get("ready"),
                    restarts=current.get("restartCount"),
                    previous_reason=excerpt(previous.get("reason")),
                    previous_exit_code=previous.get("exitCode"),
                )
            )
    return Pod(
        name=meta["name"],
        uid=excerpt(meta.get("uid")),
        namespace=meta["namespace"],
        phase=excerpt(status.get("phase")),
        ready=excerpt(condition(obj, "Ready").get("status")),
        containers=containers,
    )


def event_from(obj: dict) -> Event:
    ref = obj["involvedObject"]
    meta = obj.get("metadata") or {}
    namespace = ref.get("namespace")
    if ref["kind"] == "Pod" and meta.get("namespace", namespace) != namespace:
        raise ValueError("Event namespace")
    return Event(
        timestamp=excerpt(obj.get("eventTime") or obj.get("lastTimestamp") or meta.get("creationTimestamp")),
        name=excerpt(meta.get("name")),
        kind=ref["kind"],
        namespace=namespace,
        target=ref["name"],
        uid=excerpt(ref.get("uid")),
        path=excerpt(ref.get("fieldPath")),
        reason=excerpt(obj.get("reason")),
        message=excerpt(obj.get("message")),
        type=excerpt(obj.get("type")),
    )


def node_from(obj: dict) -> Node:
    meta = obj["metadata"]
    ready = condition(obj, "Ready")
    return Node(
        name=meta["name"],
        uid=excerpt(meta.get("uid")),
        ready=excerpt(ready.get("status")),
        reason=excerpt(ready.get("reason")),
        message=excerpt(ready.get("message")),
        heartbeat=excerpt(ready.get("lastHeartbeatTime")),
    )


def normalize(
    data: dict,
    *,
    mode: str,
    cluster_id: str,
    observed_at: datetime,
    errors: dict[str, str] | None = None,
    **identity: str,
) -> Snapshot:
    errors = dict(errors or {})
    parsed = {}
    for field, parse in (("pods", pod_from), ("events", event_from), ("nodes", node_from)):
        items = []
        if field not in data:
            errors.setdefault(field, "Список ресурсов недоступен.")
        for obj in data.get(field, []):
            try:
                items.append(parse(obj))
            except (KeyError, TypeError, ValueError, AttributeError):
                errors[field] = "Часть объектов пропущена из-за неполных полей."
        parsed[field] = items
    return Snapshot(
        **parsed, errors=errors, mode=mode, cluster_id=cluster_id, observed_at=observed_at, **identity
    )


def demo_snapshot(namespace: str | None = None) -> Snapshot:
    data = json.loads(files(__package__).joinpath("demo.json").read_text(encoding="utf-8"))
    if namespace is not None:
        data["pods"] = [p for p in data["pods"] if p["metadata"]["namespace"] == namespace]
        data["events"] = [e for e in data["events"] if e["metadata"]["namespace"] == namespace]
    return normalize(
        data,
        mode=DEMO,
        cluster_id="demo",
        snapshot_id=f"fixture-v1:{namespace}" if namespace else "fixture-v1",
        observed_at=datetime.fromisoformat(data["observed_at"]),
    )


class ReplayError(ValueError):
    pass


def replay_snapshot(namespace: str | None = None, path: Path | None = None) -> Snapshot:
    """Reload an exported, normalized Snapshot or the built-in fixture without Kubernetes."""
    if path is None:
        return demo_snapshot(namespace).model_copy(update={"mode": REPLAY, "replay_source": "demo.json"})

    def redact(value):
        if isinstance(value, str):
            return excerpt(value, 2048) if value else value
        if isinstance(value, list):
            return [redact(item) for item in value]
        if isinstance(value, dict):
            return {redact(k): redact(v) for k, v in value.items()}
        return value

    limit = 8 * 1024 * 1024
    try:
        if not path.is_file():
            raise ReplayError
        with path.open("rb") as stream:
            data = stream.read(limit + 1)
        if len(data) > limit:
            raise ReplayError
        raw = json.loads(data)
        if not isinstance(raw, dict) or not raw.get("snapshot_id"):
            raise ReplayError
        if isinstance(raw.get("errors"), dict):
            known = {"pods", "events", "nodes"}
            errors = raw["errors"]
            raw["errors"] = {k: v for k, v in errors.items() if k in known}
            if errors.keys() - known:
                raw["errors"]["other"] = "Дополнительная ошибка сбора в исходном снимке."
        snap = Snapshot.model_validate(redact(raw))
    except (OSError, ValueError, TypeError, RecursionError):
        raise ReplayError("REPLAY: нужен доступный JSON Snapshot v1 до 8 MiB с идентификатором.") from None
    if namespace is not None:
        snap.pods = [p for p in snap.pods if p.namespace == namespace]
        snap.events = [e for e in snap.events if e.namespace in (None, namespace)]
    if len({(p.namespace, p.name) for p in snap.pods}) != len(snap.pods) or any(
        len({c.name for c in p.containers}) != len(p.containers) for p in snap.pods
    ):
        raise ReplayError("В снимке неоднозначная цель: повторяются имена Pod или контейнеров.")
    snap.mode, snap.replay_source = REPLAY, f"file:{excerpt(path.name, 128) or 'Snapshot'}"
    return snap
