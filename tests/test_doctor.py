import json
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock

from kube_advisor import doctor


def test_offline_doctor(monkeypatch, capsys, tmp_path):
    monkeypatch.setenv("KUBE_ADVISOR_AMQP_URL", "amqps://test:synthetic-private-marker@example.invalid/test")
    monkeypatch.setenv("HF_HUB_CACHE", str(tmp_path))
    for name in ("postgres", "rabbitmq", "kubernetes"):
        monkeypatch.setattr(doctor, name, Mock(side_effect=AssertionError))
    monkeypatch.setattr(doctor, "gpu", lambda: {"cuda": False, "vram_gib": None})
    assert doctor.run(set()) == 0
    output = capsys.readouterr().out
    assert "synthetic-private-marker" not in output and json.loads(output)["connections"] == {}
    for name in ("postgres", "rabbitmq", "kubernetes"):
        getattr(doctor, name).assert_not_called()


def test_explicit_probe_error_is_redacted(monkeypatch, capsys, tmp_path):
    monkeypatch.setenv("HF_HUB_CACHE", str(tmp_path))
    monkeypatch.setattr(doctor, "postgres", Mock(side_effect=RuntimeError("sensitive")))
    assert doctor.run({"postgres"}) == 1
    output = capsys.readouterr().out
    assert "sensitive" not in output and json.loads(output)["connections"] == {"postgres": "unavailable"}


def test_cache_requires_all_shards(monkeypatch, tmp_path):
    monkeypatch.setenv("HF_HUB_CACHE", str(tmp_path))
    repo = tmp_path / ("models--" + doctor.MODEL.replace("/", "--"))
    rev = "0" * 40
    (repo / "refs").mkdir(parents=True)
    (repo / "refs/main").write_text(rev)
    snapshot = repo / "snapshots" / rev
    snapshot.mkdir(parents=True)
    for name in ("config.json", "tokenizer.json"):
        (snapshot / name).write_text("{}")
    (snapshot / "model.safetensors.index.json").write_text('{"weight_map":{"layer":"piece.safetensors"}}')
    assert not doctor.cached(doctor.MODEL)
    (snapshot / "piece.safetensors").touch()
    assert doctor.cached(doctor.MODEL)


def test_gpu_report(monkeypatch):
    cuda = SimpleNamespace(
        is_available=lambda: True,
        is_bf16_supported=lambda: True,
        get_device_properties=lambda index: SimpleNamespace(total_memory=12 * 2**30),
    )
    monkeypatch.setitem(sys.modules, "torch", SimpleNamespace(cuda=cuda))
    assert doctor.gpu() == {"cuda": True, "bf16": True, "vram_gib": 12.0}


def test_demo_cli_without_ml_packages():
    source = """import sys, runpy
for name in ('torch', 'transformers', 'sentence_transformers', 'kubernetes', 'aio_pika'):
    sys.modules[name] = None
sys.argv = ['kube-advisor', 'diagnose', 'pod', 'web-ready', '--demo']
runpy.run_module('kube_advisor', run_name='__main__')
"""
    result = subprocess.run([sys.executable, "-c", source], text=True, capture_output=True, check=True)
    assert json.loads(result.stdout)["generation"] == "rules"


def test_invalid_config_does_not_echo_dsn_or_connect(monkeypatch, capsys):
    monkeypatch.setenv("KUBE_ADVISOR_AMQP_URL", "invalid:synthetic-sensitive")
    monkeypatch.setenv("KUBE_ADVISOR_JOB_DSN", "invalid synthetic-sensitive")
    assert doctor.run(set()) == 1
    text = capsys.readouterr().out
    assert "synthetic-sensitive" not in text
    data = json.loads(text)
    assert data["connections"] == {} and data["configuration"]["KUBE_ADVISOR_JOB_DSN"] == "invalid"
