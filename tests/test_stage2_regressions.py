import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from pydantic import ValidationError

from kube_advisor import inference, rag
from kube_advisor.diagnostics import diagnose
from kube_advisor.models import LIVE, Snapshot, Target
from kube_advisor.snapshot import demo_snapshot, excerpt


def test_snapshot_identity_and_validation():
    snaps = [demo_snapshot(n) for n in (None, "default", "staging")]
    assert len({s.snapshot_id for s in snaps}) == 3
    for values in ({"mode": "unknown"}, {"observed_at": datetime(2026, 1, 1)}):
        with pytest.raises(ValidationError):
            Snapshot.model_validate({**snaps[0].model_dump(), **values})
    assert excerpt("clientSecret=synthetic") == excerpt("accessToken=synthetic") == "[скрыто]"


def test_normal_event_cannot_override_warning():
    snap = demo_snapshot().model_copy(update={"mode": LIVE})
    pod = snap.pods[0]
    pod.containers[0].reason = "BackOff"
    warning = snap.events[0]
    snap.events.insert(0, warning.model_copy(update={"type": "Normal", "reason": "Scheduled"}))
    report = diagnose(snap, Target(namespace=pod.namespace, name=pod.name))
    assert rag.retrieval_query(snap, report) == warning.message


def test_blank_context_cli_has_no_traceback():
    proc = subprocess.run(
        [sys.executable, "-m", "kube_advisor", "diagnose", "pod", "web-ready", "--context", ""],
        check=False,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 2 and "Traceback" not in proc.stderr


def test_generation_serialized_and_model_loaded_once(monkeypatch, tmp_path):
    monkeypatch.setattr(inference, "GPU_LOCK_PATH", tmp_path / "gpu.lock")
    tokenizer, model, inputs = MagicMock(), MagicMock(), MagicMock()
    inputs.input_ids.shape = (1, 2)
    tokenizer.return_value.input_ids.shape = inputs.input_ids.shape
    tokenizer.return_value.to.return_value = inputs
    tokenizer.decode.return_value = "ok"
    active, peak = 0, 0
    gate = threading.Lock()

    def generate(**kwargs):
        nonlocal active, peak
        with gate:
            active += 1
            peak = max(active, peak)
        time.sleep(0.01)
        with gate:
            active -= 1
        output = MagicMock()
        output.__getitem__.return_value.numel.return_value = 2
        return output

    model.generate.side_effect = generate
    factory = MagicMock()
    factory.from_pretrained.return_value.eval.return_value = model
    tokens = MagicMock()
    tokens.from_pretrained.return_value = tokenizer
    cuda = MagicMock()
    cuda.memory_allocated.return_value = cuda.max_memory_allocated.return_value = 0
    torch = SimpleNamespace(
        OutOfMemoryError=MemoryError,
        inference_mode=nullcontext,
        bfloat16=object(),
        cuda=cuda,
    )
    monkeypatch.setitem(sys.modules, "torch", torch)
    monkeypatch.setitem(
        sys.modules, "transformers", SimpleNamespace(AutoTokenizer=tokens, AutoModelForCausalLM=factory)
    )
    inference._qwen.cache_clear()
    try:
        with ThreadPoolExecutor(max_workers=4) as pool:
            assert list(pool.map(lambda _: rag.generate("s", "q"), range(4))) == ["ok"] * 4
        assert peak == factory.from_pretrained.call_count == tokens.from_pretrained.call_count == 1
    finally:
        inference._qwen.cache_clear()
