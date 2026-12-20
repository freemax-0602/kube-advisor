"""Инвентаризация окружения. Подключения активируются только отдельными флагами."""

import asyncio
import json
import os
import re
import sys
from importlib import metadata
from pathlib import Path

from .model_ids import EMBEDDING, MODEL

GROUPS = {
    "demo": ["pydantic", "textual", "fastapi", "uvicorn"],
    "cluster": ["kubernetes"],
    "messaging": ["aio-pika", "psycopg", "pika"],
    "ml": ["torch", "transformers", "sentence-transformers", "pgvector", "psycopg", "accelerate"],
}
PARAMETERS = (
    "KUBE_ADVISOR_CONTEXT",
    "KUBE_ADVISOR_NAMESPACE",
    "KUBE_ADVISOR_JOB_DSN",
    "KUBE_ADVISOR_RAG_DSN",
    "KUBE_ADVISOR_AMQP_URL",
    "KUBE_ADVISOR_AMQP_CA",
)


def cached(model: str) -> bool:
    """Проверяем наличие файлов main и шардов индекса, без чтения весов."""
    default = Path(os.getenv("XDG_CACHE_HOME", Path.home() / ".cache")) / "huggingface"
    hub = Path(
        os.getenv("HF_HUB_CACHE")
        or os.getenv("HUGGINGFACE_HUB_CACHE")
        or (Path(os.getenv("HF_HOME") or default) / "hub")
    )
    repo = hub / ("models--" + model.replace("/", "--"))
    try:
        revision = (repo / "refs/main").read_text().strip()
        if not re.fullmatch("[a-fA-F0-9]{40,64}", revision):
            return False
        folder = repo / "snapshots" / revision
        if not (folder / "config.json").is_file() or not any(
            (folder / f).is_file() for f in ("tokenizer.json", "sentencepiece.bpe.model", "tokenizer.model")
        ):
            return False
        if any((folder / f).is_file() for f in ("model.safetensors", "pytorch_model.bin")):
            return True
        index = folder / "model.safetensors.index.json"
        if index.stat().st_size > 4_000_000:
            return False
        shards = set(json.loads(index.read_text())["weight_map"].values())
        return bool(shards) and all(
            isinstance(s, str) and re.fullmatch(r"[\w.-]+\.safetensors", s) and (folder / s).is_file()
            for s in shards
        )
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return False


def gpu() -> dict:
    try:
        import torch

        available = torch.cuda.is_available()
        return {
            "cuda": available,
            "vram_gib": round(torch.cuda.get_device_properties(0).total_memory / 2**30, 2)
            if available
            else None,
            "bf16": torch.cuda.is_bf16_supported() if available else False,
        }
    except (ImportError, OSError, RuntimeError, AttributeError):
        return {"cuda": None, "vram_gib": None, "bf16": None}


def postgres() -> bool:
    import psycopg

    dsns = [os.environ.get(key) for key in ("KUBE_ADVISOR_JOB_DSN", "KUBE_ADVISOR_RAG_DSN")]
    configured = [dsn for dsn in dsns if dsn]
    for dsn in configured:
        with psycopg.connect(
            dsn, connect_timeout=4, options="-c default_transaction_read_only=on -c statement_timeout=4000"
        ) as conn:
            conn.execute("SELECT 1").fetchone()
    return bool(configured)


def kubernetes() -> bool:
    from .collector import live_snapshot

    snap = live_snapshot(
        namespace=os.getenv("KUBE_ADVISOR_NAMESPACE") or "default",
        context=os.getenv("KUBE_ADVISOR_CONTEXT") or "",
    )
    return not snap.errors


async def rabbitmq() -> bool:
    from .broker import connection_from_env

    async with asyncio.timeout(8):
        async with await connection_from_env():
            return True


def configuration() -> dict[str, str]:
    from .config import validate_source, validate_url

    def dsn(value):
        from psycopg.conninfo import conninfo_to_dict

        if not conninfo_to_dict(value):
            raise ValueError("Пустая конфигурация PostgreSQL.")

    rules = {
        "KUBE_ADVISOR_AMQP_URL": validate_url,
        "KUBE_ADVISOR_JOB_DSN": dsn,
        "KUBE_ADVISOR_RAG_DSN": dsn,
        "KUBE_ADVISOR_CONTEXT": lambda v: validate_source(v, "default"),
        "KUBE_ADVISOR_NAMESPACE": lambda v: validate_source("check", v),
    }
    result = {}
    for name, validate in rules.items():
        value = os.getenv(name)
        if not value:
            result[name] = "unset"
            continue
        try:
            validate(value)
            result[name] = "valid"
        except ImportError:
            result[name] = "validator unavailable"
        except Exception:  # noqa: BLE001 — conninfo & Pydantic errors can contain raw credentials
            result[name] = "invalid"
    return result


def run(probes: set[str]) -> int:
    versions = {}
    for group, packages in GROUPS.items():
        versions[group] = {}
        for package in packages:
            try:
                version = metadata.version(package)
            except metadata.PackageNotFoundError:
                version = None
            versions[group][package] = version
    results = {}
    for name, check in (
        ("postgres", postgres),
        ("kubernetes", kubernetes),
        ("rabbitmq", lambda: asyncio.run(rabbitmq())),
    ):
        if name in probes:
            try:
                results[name] = "ok" if check() else "unavailable"
            except Exception:  # noqa: BLE001 — optional SDK probes must redact every upstream error
                results[name] = "unavailable"
    data = {
        "python": sys.version.split()[0],
        "python_supported": sys.version_info >= (3, 12),
        "dependencies": versions,
        "gpu": gpu(),
        "cached_main": {m: cached(m) for m in (MODEL, EMBEDDING)},
        "configured": {key: bool(os.environ.get(key)) for key in PARAMETERS},
        "configuration": configuration(),
        "connections": results,
    }
    if requested := probes & {"rag", "inference"}:
        from .ml_doctor import check_ml

        data["ml"] = check_ml(requested)
    print(json.dumps(data, ensure_ascii=False, indent=2))
    return int(
        not data.get("ml", {}).get("ok", True)
        or not data["python_supported"]
        or not all(versions["demo"].values())
        or "unavailable" in results.values()
        or "invalid" in data["configuration"].values()
    )
