"""Exercise actual TUI, pipeline and in-process caches with offline backend doubles."""

import asyncio
import json
import sys
from contextlib import nullcontext
from threading import Lock
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

from kube_advisor import inference, rag
from kube_advisor.diagnostics import Diagnostics
from kube_advisor.snapshot import replay_snapshot
from kube_advisor.tui import Advisor


def test_ten_analyses_reuse_both_loaders(monkeypatch, tmp_path):
    encoder_factory = Mock()
    encoder = encoder_factory.return_value
    encoder.device = "cpu"
    encoder.encode.return_value = SimpleNamespace(shape=(384,))
    monkeypatch.setitem(
        sys.modules, "sentence_transformers", SimpleNamespace(SentenceTransformer=encoder_factory)
    )
    conn = Mock()
    conn.execute.return_value.fetchall.return_value = [
        ("Fixture", rag.URLS[0], 1, "Check the image path.", 0.5)
    ]
    monkeypatch.setattr(rag, "connection", lambda _: nullcontext(conn))
    monkeypatch.setenv("KUBE_ADVISOR_RAG_DSN", "test-only")
    monkeypatch.setitem(sys.modules, "pgvector.psycopg", SimpleNamespace(register_vector=Mock()))
    tokenizer_factory, model_factory = MagicMock(), MagicMock()
    tokenizer = tokenizer_factory.from_pretrained.return_value
    model = model_factory.from_pretrained.return_value.eval.return_value
    model.device = "cuda:0"
    model.generation_config.eos_token_id = 3
    tokenizer.return_value.input_ids.shape = (1, 10)
    tokenizer.return_value.to.return_value = {}
    tokenizer.decode.return_value = json.dumps(
        {
            "hypothesis": "Причина пока неизвестна. Сверьте состояние Pod",
            "observation_ids": [1],
            "document_id": 1,
            "passage_id": 1,
        }
    )
    active = peak = 0
    lock = Lock()

    def generate(**kwargs):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(active, peak)
        try:
            output = MagicMock()
            ids = output.__getitem__.return_value
            ids.numel.return_value = 4
            ids.__getitem__.return_value.item.return_value = 3
            return output
        finally:
            with lock:
                active -= 1

    model.generate.side_effect = generate
    monkeypatch.setitem(
        sys.modules,
        "transformers",
        SimpleNamespace(AutoTokenizer=tokenizer_factory, AutoModelForCausalLM=model_factory),
    )
    cuda = Mock()
    cuda.memory_allocated.return_value = cuda.max_memory_allocated.return_value = 2**30
    monkeypatch.setitem(
        sys.modules,
        "torch",
        SimpleNamespace(
            cuda=cuda, OutOfMemoryError=MemoryError, inference_mode=nullcontext, bfloat16=object()
        ),
    )
    monkeypatch.setattr(inference, "GPU_LOCK_PATH", tmp_path / "test.lock")

    async def scenario():
        app = Advisor(Diagnostics(replay_snapshot, rag.RagPipeline()))
        async with app.run_test(size=(160, 50)) as pilot:
            await app.workers.wait_for_complete()
            encoder_factory.assert_not_called()
            model_factory.from_pretrained.assert_not_called()
            for i in range(10):
                if i in (2, 4, 6, 8):
                    await pilot.press("down")
                await pilot.press("a")
                await app.workers.wait_for_complete()
                run = app.results[app.identity(app.selected_row())]
                assert run.number == i + 1 and run.report.response and not run.error
                assert run.report.object == app.selected
                m = run.report.metrics
                assert m.model_cache_hit == m.embedding_cache_hit == bool(i)
                assert "Модель уже в памяти" in str(app.query_one("#engine").content)
                assert m.inference_device == "cuda:0" and m.embedding_device == "cpu"
                assert m.ended_with_eos and not m.truncated and m.generated_tokens == 4
                if i:
                    assert m.model_load_time_sec == m.embedding_load_time_sec == 0
                else:
                    assert m.model_load_time_sec > 0 and m.embedding_load_time_sec > 0
                assert not app.current and not list(app.workers)
            assert len(app.results) == 5 and peak == 1

    rag._encoder.cache_clear()
    inference._qwen.cache_clear()
    try:
        asyncio.run(scenario())
        assert model.generate.call_count == encoder.encode.call_count == 10
        assert (
            encoder_factory.call_count
            == tokenizer_factory.from_pretrained.call_count
            == model_factory.from_pretrained.call_count
            == 1
        )
    finally:
        rag._encoder.cache_clear()
        inference._qwen.cache_clear()
