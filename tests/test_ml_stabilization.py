import asyncio
import json
import os
import subprocess
import sys
from contextlib import nullcontext
from threading import Event
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest

from kube_advisor import doctor, inference, knowledge, ml_doctor, rag
from kube_advisor.diagnostics import Diagnostics, diagnose
from kube_advisor.ml_errors import MLFailure, phase
from kube_advisor.models import LIVE, REPLAY, Document, Target
from kube_advisor.snapshot import ReplayError, demo_snapshot, replay_snapshot

TARGET = Target(namespace="default", name="nginx-deployment-75c4d6")
DOC = Document(
    title="Kubernetes Images", source_url=rag.URLS[0], chunk_index=21, similarity=0.7, content="Images"
)


def test_replay_preserves_identity_and_redacts_saved_snapshot(tmp_path):
    snap = demo_snapshot()
    snap.mode = LIVE
    snap.errors = {
        "token": "sensitive-marker",
        "pods": "token=sensitive-marker",
        "events": "postgresql://sensitive-marker/db",
    }
    path = tmp_path / "snapshot.json"
    path.write_text(snap.model_dump_json())
    restored = replay_snapshot("default", path)
    assert restored.snapshot_id == snap.snapshot_id and restored.observed_at == snap.observed_at
    assert restored.mode == REPLAY and restored.replay_source == "file:snapshot.json"
    assert "sensitive-marker" not in restored.model_dump_json()
    assert {p.namespace for p in restored.pods} == {"default"}
    path.write_text('{"snapshot_id":"sensitive-marker"}')
    with pytest.raises(ReplayError) as error:
        replay_snapshot(path=path)
    assert "sensitive-marker" not in str(error.value)


def test_cli_replay_without_cluster_or_messaging():
    env = {k: v for k, v in os.environ.items() if not k.startswith("KUBE_ADVISOR_")}
    prefix = """import runpy,sys
for module in ('kubernetes','aio_pika','torch'):
    sys.modules[module]=None
sys.argv=['kube-advisor','diagnose','pod','nginx-deployment-75c4d6','-n','default','--replay']
"""

    def run(extra):
        result = subprocess.run(
            [
                sys.executable,
                "-c",
                prefix + extra + "\nrunpy.run_module('kube_advisor',run_name='__main__')",
            ],
            check=False,
            env=env,
            text=True,
            capture_output=True,
        )
        return result.returncode, json.loads(result.stdout)

    code, result = run("")
    assert code == 0 and result["replay_source"] == "demo.json" and result["mode"] == REPLAY
    code, result = run("sys.argv.extend(['--rag','--top-k','1'])")
    assert code != 0 and result["ml_error"]["code"] == "rag_dsn"
    assert result["generation"] == "rules" and result["observations"]


@pytest.mark.parametrize(
    "raw",
    [
        "Образ не найден",
        "[DOC-1]",
        "См. [DOC-1] и [DOC-2]",
        "См. DOC-1 и [DOC-1]",
        "Текст [DOC-1] [D\u200bOC-9]",
        "См. [DOC-1] h\u200bttps://host.invalid",
        "См. [DOC-1] host.invalid",
        "Команда kubectl [DOC-1]",
        "token=sensitive [DOC-1]",
    ],
)
def test_grounded_rejection(raw):
    assert rag.grounded_response(raw, [DOC]) is None


def test_report_keeps_actual_documents_facts_and_separate_commands():
    snap = replay_snapshot()
    rules = diagnose(snap, TARGET)
    failure = Diagnostics(lambda: snap, rag.RagPipeline(lambda *_: [DOC], lambda *_: "[DOC-7]")).analyze(
        snap, TARGET
    )
    assert failure.ml_error.code == "validation" and failure.sources == [DOC]
    success = Diagnostics(
        lambda: snap,
        rag.RagPipeline(
            lambda *_: [DOC],
            lambda *_: json.dumps({"hypothesis": "Гипотеза [OBS-1]", "basis": "Images [DOC-1]"}),
        ),
    ).analyze(snap, TARGET)
    assert success.commands == failure.commands == rules.commands
    assert success.observations == failure.observations == rules.observations
    assert success.response_kind == "hypothesis" and success.generation == "rag-qwen"
    assert success.metrics.retrieval_time_sec is not None and success.metrics.generated_tokens is None


@pytest.mark.parametrize(
    ("st", "detail", "expected"),
    [
        ("28P01", "sensitive", "authentication"),
        (None, "password authentication failed: sensitive", "authentication"),
        ("42P01", "sensitive", "schema"),
        ("42501", "sensitive", "permission"),
        ("22000", "different vector dimensions", "dimension"),
        (None, "connection refused: sensitive", "database"),
        (None, "vector type not found", "vector"),
    ],
)
def test_db_error_classification(st, detail, expected):
    err = RuntimeError(detail)
    err.sqlstate = st
    assert knowledge.db_failure(err) == expected


@pytest.mark.parametrize(
    ("probes", "expected"),
    [({"rag"}, "sources"), ({"inference"}, "generated_nonempty"), ({"rag", "inference"}, "report")],
)
def test_doctor_ml_variants(probes, expected, monkeypatch, capsys):
    monkeypatch.setattr(ml_doctor, "inventory", lambda: {"eligible": 10, "dimensions": [384]})
    monkeypatch.setattr(
        ml_doctor, "retrieve", lambda query, k: [DOC] if (query, k) == ("ImagePullBackOff", 1) else []
    )
    monkeypatch.setattr(ml_doctor, "generate", lambda *_: "Тестовый ответ")
    monkeypatch.setattr(
        ml_doctor,
        "RagPipeline",
        lambda: rag.RagPipeline(
            lambda *_: [DOC],
            lambda *_: json.dumps({"hypothesis": "Вероятная причина [OBS-1]", "basis": "Images [DOC-1]"}),
        ),
    )
    assert doctor.run(probes) == 0
    result = json.loads(capsys.readouterr().out)["ml"]
    assert result["ok"] and result[expected]
    if "report" in result:
        assert result["report"]["mode"] == REPLAY and result["report"]["sources"][0]["chunk_index"] == 21


def test_doctor_failed_probe_is_json(monkeypatch, capsys):
    monkeypatch.setattr(ml_doctor, "inventory", lambda: {"eligible": 1, "dimensions": [512]})
    assert doctor.run({"rag", "inference"}) != 0
    ml = json.loads(capsys.readouterr().out)["ml"]
    assert ml["catalog"]["dimensions"] == [512] and ml["error"]["code"] == "dimension" and not ml["ok"]


def test_missing_torch_is_actionable(monkeypatch, capsys):
    monkeypatch.setitem(sys.modules, "torch", None)
    assert doctor.run({"inference"}) != 0
    assert json.loads(capsys.readouterr().out)["ml"]["error"]["code"] == "dependency"


def test_interprocess_gpu_lease(monkeypatch, tmp_path):
    lock = tmp_path / "test.lock"
    monkeypatch.setattr(inference, "GPU_LOCK_PATH", lock)
    probe = "import sys\nfrom kube_advisor import inference\ninference.GPU_LOCK_PATH=sys.argv[1]\nfrom kube_advisor.inference import gpu_lease\nfrom kube_advisor.ml_errors import MLFailure\ntry: h=gpu_lease()\nexcept MLFailure as e: print(e.issue.code); raise SystemExit(3)"
    with inference.gpu_lease():
        blocked = subprocess.run(
            [sys.executable, "-c", probe, str(lock)], check=False, text=True, capture_output=True
        )
        assert blocked.returncode == 3 and blocked.stdout.strip() == "gpu_busy"
    subprocess.run([sys.executable, "-c", probe, str(lock)], check=True)


@pytest.mark.parametrize(
    ("problem", "code"),
    [
        ("no_cuda", "cuda"),
        ("weights", "weights"),
        ("tokenizer", "tokenization"),
        ("oom", "oom"),
        ("generate", "generation"),
    ],
)
def test_gpu_errors_are_safe_and_release_partial_load(monkeypatch, tmp_path, problem, code):
    monkeypatch.setattr(inference, "GPU_LOCK_PATH", tmp_path / "gpu.lock")

    class OOM(RuntimeError):
        pass

    cuda = MagicMock()
    cuda.is_available.return_value = problem != "no_cuda"
    torch = SimpleNamespace(cuda=cuda, bfloat16="BF16", inference_mode=nullcontext, OutOfMemoryError=OOM)
    tokens, factory = Mock(), Mock()
    if problem in ("weights", "tokenizer"):
        tokens.from_pretrained.side_effect = (OSError if problem == "weights" else ValueError)("private-dsn")
    elif problem == "oom":
        factory.from_pretrained.side_effect = OOM("secret")
    elif problem == "generate":
        factory.from_pretrained.return_value.eval.return_value.generate.side_effect = RuntimeError("secret")
        inputs = MagicMock()
        inputs.input_ids.shape = (1, 3)
        tokens.from_pretrained.return_value.return_value.input_ids.shape = inputs.input_ids.shape
        tokens.from_pretrained.return_value.return_value.to.return_value = inputs
    monkeypatch.setitem(sys.modules, "torch", torch)
    monkeypatch.setitem(
        sys.modules, "transformers", SimpleNamespace(AutoTokenizer=tokens, AutoModelForCausalLM=factory)
    )
    inference._qwen.cache_clear()
    try:
        metrics = rag.MLMetrics()
        with pytest.raises(MLFailure) as err:
            inference.generate("s", "q", metrics)
        if problem == "no_cuda":
            assert metrics.model_load_time_sec is None
        elif problem == "weights":
            assert metrics.model_load_time_sec > 0
        assert err.value.issue.code == code
        assert "secret" not in str(err.value) and "private-dsn" not in str(err.value)
        if problem == "oom":
            cuda.empty_cache.assert_called_once()
        if problem != "generate":
            assert inference._qwen.cache_info().currsize == 0
            with inference.gpu_lease():
                pass
    finally:
        inference._qwen.cache_clear()


def test_headless_replay_ml_progress_and_sources():
    from textual.widgets import Static

    from kube_advisor.tui import Advisor

    entered, resume = Event(), Event()

    def search(*_):
        phase("Загрузка E5 на CPU…")
        entered.set()
        assert resume.wait(3)
        return [DOC]

    async def scenario():
        app = Advisor(
            Diagnostics(
                replay_snapshot,
                rag.RagPipeline(
                    search,
                    lambda *_: json.dumps({"hypothesis": "Гипотеза [OBS-1]", "basis": "Images [DOC-1]"}),
                ),
            )
        )
        async with app.run_test(size=(120, 35)) as pilot:
            await app.workers.wait_for_complete()
            await pilot.pause()
            assert "REPLAY" in str(app.query_one("#brand", Static).content)
            app.action_analyze()
            assert await asyncio.to_thread(entered.wait, 1)
            await pilot.pause()
            assert "Загрузка E5" in str(app.query_one("#report", Static).content)
            resume.set()
            await app.workers.wait_for_complete()
            content = str(app.query_one("#report", Static).content)
            assert "similarity 0.7000" in content and "Время анализа" in content and "[DOC-1]" in content

    asyncio.run(scenario())


@pytest.mark.parametrize("mode", ["vector", "schema", "ok"])
def test_inventory_is_read_only_on_rag_dsn(monkeypatch, mode):
    from contextlib import nullcontext

    import psycopg

    monkeypatch.setenv("KUBE_ADVISOR_JOB_DSN", "jobs-synthetic")
    monkeypatch.setenv("KUBE_ADVISOR_RAG_DSN", "rag-synthetic")
    conn = Mock()
    results = [
        ("1.0" if mode != "vector" else None, "rag.documents" if mode != "schema" else None, "rag.chunks"),
        (5,),
        (172, 172, 172, 172, 172, [384]),
    ]
    conn.execute.side_effect = [Mock(fetchone=Mock(return_value=r)) for r in results]
    connect = Mock(return_value=nullcontext(conn))
    monkeypatch.setattr(psycopg, "connect", connect)
    if mode == "ok":
        info = knowledge.inventory()
        assert (
            info["documents"] == 5
            and info["chunks"] == 172
            and info["eligible"] == 172
            and info["dimensions"] == [384]
        )
        sql, params = conn.execute.call_args.args
        assert "vector_dims" in sql and set(knowledge.URLS) == set(params[-1])
    else:
        with pytest.raises(MLFailure) as error:
            knowledge.inventory()
        assert error.value.issue.code == mode
    assert connect.call_args.args == ("rag-synthetic",)
    assert "default_transaction_read_only=on" in connect.call_args.kwargs["options"]
    assert all(call.args[0].strip().startswith("SELECT") for call in conn.execute.call_args_list)
