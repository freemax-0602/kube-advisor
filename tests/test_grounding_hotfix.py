"""Offline checks of the model contract, real report boundaries and public error surfaces."""

import asyncio
import json
import sys

import pytest

from kube_advisor import __main__, doctor, ml_doctor, rag
from kube_advisor.diagnostics import Diagnostics, diagnose
from kube_advisor.grounding import citation_passages, validate_response
from kube_advisor.ml_errors import MLFailure
from kube_advisor.models import Document, Fact, Target
from kube_advisor.snapshot import replay_snapshot
from kube_advisor.tui import Advisor

DOC = Document(
    title="Images",
    content="Check the image. Compare the tag!",
    source_url=rag.URLS[0],
    similarity=0.7,
    chunk_index=19,
)
FACT = Fact(source="Pod/status.phase", value="Pending")
ANSWER = {"hypothesis": "Причина пока неизвестна.", "observation_ids": [1], "document_id": 1, "passage_id": 2}
NGINX = Target(namespace="default", name="nginx-deployment-75c4d6", container="nginx")


def encoded(**updates):
    return json.dumps(ANSWER | updates, ensure_ascii=False)


def checked(raw):
    return validate_response(raw, citation_passages([DOC]), [FACT])


@pytest.mark.parametrize(
    ("raw", "reason"),
    [
        ("   ", "empty_response"),
        (encoded(hypothesis=""), "empty_response"),
        ("{", "invalid_json"),
        ("[]", "invalid_schema"),
        (json.dumps(encoded()), "invalid_schema"),
        (encoded(hypothesis=["x"]), "invalid_schema"),
        (encoded(document_id=True), "invalid_schema"),
        (encoded(observation_ids=["1"]), "invalid_schema"),
        (encoded(passage_id=1.0), "invalid_schema"),
        ('{"hypothesis":"a", "hypothesis":"b"}', "invalid_schema"),
        (encoded(observation_ids=[]), "missing_observation_reference"),
        (
            json.dumps({k: v for k, v in ANSWER.items() if k != "observation_ids"}),
            "missing_observation_reference",
        ),
        (
            json.dumps({k: v for k, v in ANSWER.items() if k != "passage_id"}),
            "invalid_document_reference_format",
        ),
        (encoded(hypothesis="Проверить [OBS-1]."), "unexpected_reference_marker"),
        (encoded(hypothesis="Проверить [DOC-1]."), "unexpected_reference_marker"),
        (encoded(observation_ids=[42]), "unknown_observation"),
        (encoded(document_id=2), "unknown_document"),
        (encoded(passage_id=3), "quote_mismatch"),
        (encoded(hypothesis="**Причина** неизвестна."), "forbidden_content"),
        ("\x60\x60\x60json\n" + encoded() + "\n\x60\x60\x60", "forbidden_content"),
        (encoded(hypothesis="token=not-a-real-secret"), "forbidden_content"),
        (encoded(hypothesis="Используйте https://host.invalid"), "forbidden_content"),
        (encoded(hypothesis="Ранее был OOMKilled."), "unsupported_claim"),
        (encoded(quote="The registry returned manifest unknown."), "invalid_schema"),
        (
            json.dumps({"hypothesis": "Причина [OBS-1]", "basis": "Invented quotation [DOC-1]."}),
            "quote_mismatch",
        ),
        (
            json.dumps({"hypothesis": "Причина", "basis": "Check the image. [DOC-1]"}),
            "missing_observation_reference",
        ),
        (
            json.dumps({"hypothesis": "Причина [OBS-1]", "basis": "Check the image. DOC-1"}),
            "invalid_document_reference_format",
        ),
        (
            json.dumps({"hypothesis": "Причина [OBS-1] [DOC-1]", "basis": "Check the image. [DOC-1]"}),
            "unexpected_reference_marker",
        ),
    ],
)
def test_distinct_safe_rejections(raw, reason):
    with pytest.raises(MLFailure) as error:
        checked(raw)
    assert error.value.issue.code == "validation"
    assert error.value.issue.detail_code == reason
    assert "not-a-real-secret" not in str(error.value)


@pytest.mark.parametrize(
    "basis", ["«Compare the tag!» [DOC-1].", '"Compare the tag! [DOC-1]"', "Compare the tag! [DOC-1],"]
)
def test_legacy_punctuation_only_selects_an_exact_issued_passage(basis):
    result = checked(json.dumps({"hypothesis": "Причина пока неизвестна [OBS-1].", "basis": basis}))
    assert result.endswith("Документация: Compare the tag! [DOC-1]")
    assert result.count("[OBS-1]") == 1


def test_numeric_selection_uses_current_document_and_original_punctuation():
    second = DOC.model_copy(update={"content": "Known caveat. Keep the exact “tag”!"})
    catalog = citation_passages([DOC, second])
    raw = json.dumps(
        ANSWER | {"hypothesis": "Проверьте «тег».\nПричина пока неизвестна.", "document_id": 2},
        indent=2,
        ensure_ascii=False,
    )
    assert (
        validate_response(raw, catalog, [FACT])
        == "Проверьте «тег». Причина пока неизвестна. [OBS-1]\nДокументация: Keep the exact “tag”! [DOC-2]"
    )


def test_prompt_advertises_only_current_ids_and_safe_passages():
    docs = [DOC.model_copy(update={"content": "token=not-a-real-secret"}), DOC]

    def infer(system, user):
        payload = json.loads(user)
        assert "недоверенные" in system and "100–200" in system
        assert '"document_id": 2' in system
        documents = payload["documentation"]
        assert documents == [
            {
                "document_id": 2,
                "title": "Images",
                "passages": [
                    {"passage_id": 1, "text": "Check the image."},
                    {"passage_id": 2, "text": "Compare the tag!"},
                ],
            }
        ]
        assert "not-a-real-secret" not in user
        obs = next(f for f in payload["observations"] if f["source"] == "Event/nginx-pull.01")
        return encoded(
            hypothesis="В ответе registry есть manifest unknown.", observation_ids=[obs["id"]], document_id=2
        )

    snap = replay_snapshot()
    report = Diagnostics(lambda: snap, rag.RagPipeline(lambda *_: docs, infer)).analyze(snap, NGINX)
    assert report.generation == "rag-qwen" and report.response.endswith("Compare the tag! [DOC-2]")


@pytest.mark.parametrize(
    ("name", "container", "claim", "fact_source", "fact_value", "reason"),
    [
        (
            "payments",
            None,
            "Контейнер payments/web завершился с OOMKilled.",
            "previous_reason",
            "OOMKilled",
            "cross_target_reference",
        ),
        (
            "payments",
            "worker",
            "В default/payments/web был CrashLoopBackOff.",
            "reason",
            "CrashLoopBackOff",
            "cross_target_reference",
        ),
        (
            "payments",
            None,
            "В payments/observer-new был OOMKilled.",
            "previous_reason",
            "OOMKilled",
            "cross_target_reference",
        ),
        ("payments", "worker", "Контейнер worker завершился с кодом 137.", "previous_exit_code", "137", None),
        ("payments", None, "Контейнер worker завершился с OOMKilled.", "previous_reason", "OOMKilled", None),
        ("payments", None, "Проверьте контейнер web.", "status.phase", "Running", None),
        ("payments", "web", "Признак OOMKilled.", "state", "running", "unsupported_claim"),
        (
            "nginx-deployment-75c4d6",
            "nginx",
            "Источник staging/nginx-deployment-75c4d6 сообщил manifest unknown.",
            "nginx-pull.01",
            "manifest unknown",
            "cross_target_reference",
        ),
    ],
)
def test_observation_is_scoped_to_target(name, container, claim, fact_source, fact_value, reason):
    target = Target(namespace="default", name=name, container=container)
    snap = replay_snapshot()
    report = diagnose(snap, target)
    obs = next(
        i
        for i, f in enumerate(report.observations, 1)
        if f.source.endswith(fact_source) and fact_value in f.value
    )
    raw = encoded(hypothesis=claim, observation_ids=[obs])
    pipeline = rag.RagPipeline(lambda *_: [DOC], lambda *_: raw)
    pipeline(snap, report)
    if reason:
        assert report.ml_error.detail_code == reason and report.response is None
    else:
        assert report.ml_error is None and claim in report.response


@pytest.mark.parametrize(
    ("event_container", "reason"),
    [("worker", None), ("web", "cross_target_reference"), (None, "cross_target_reference")],
)
def test_pod_wide_event_must_belong_to_named_container(event_container, reason):
    snap = replay_snapshot()
    pod = next(p for p in snap.pods if p.name == "payments")
    event = snap.events[0].model_copy(
        update={
            "name": "local-warning",
            "target": pod.name,
            "uid": pod.uid,
            "path": f"spec.containers{{{event_container}}}" if event_container else None,
            "message": "A local warning",
        }
    )
    snap.events.append(event)
    target = Target(name="payments", namespace="default")
    report = diagnose(snap, target)
    index, fact = next(
        (i, f) for i, f in enumerate(report.observations, 1) if f.source == "Event/local-warning"
    )
    assert fact.container == event_container
    result = Diagnostics(
        lambda: snap,
        rag.RagPipeline(
            lambda *_: [DOC],
            lambda *_: encoded(
                hypothesis="Проверьте событие local-warning у контейнера worker.", observation_ids=[index]
            ),
        ),
    ).analyze(snap, target)
    assert (result.ml_error.detail_code if result.ml_error else None) == reason


def test_insufficient_data_and_retry_on_same_report():
    snap = replay_snapshot()
    target = NGINX.model_copy(update={"namespace": "staging"})
    report = diagnose(snap, target)

    def infer(system, user):
        assert json.loads(user)["insufficient_data"]
        return next(answers)

    answers = iter(
        (encoded(hypothesis="Обнаружен manifest unknown."), encoded(hypothesis="Причина пока неизвестна."))
    )
    pipeline = rag.RagPipeline(lambda *_: [DOC], infer)
    pipeline(snap, report)
    assert report.ml_error.detail_code == "unsupported_claim" and report.response is None
    failed_message = report.ml_error.message
    pipeline(snap, report)
    assert not report.ml_error and report.response and failed_message not in report.missing
    assert report.sources == [DOC] and report.generation == "rag-qwen"
    report.observations.clear()
    pipeline(snap, report)
    assert report.ml_error.detail_code == "missing_observation_reference" and report.response is None


def test_public_error_surfaces(monkeypatch, capsys):
    secret = "marker-for-rejected-inference"
    pipeline = rag.RagPipeline(lambda *_: [DOC], lambda *_: encoded(hypothesis="token=" + secret))
    monkeypatch.setattr(rag, "RagPipeline", lambda **_: pipeline)
    monkeypatch.setattr(ml_doctor, "RagPipeline", lambda: pipeline)
    monkeypatch.setattr(ml_doctor, "inventory", lambda: {"eligible": 1, "dimensions": [384]})
    monkeypatch.setattr(
        sys,
        "argv",
        ["kube-advisor", "diagnose", "pod", NGINX.name, "--container", "nginx", "--replay", "--rag"],
    )
    assert __main__.main() == 2
    cli = capsys.readouterr()
    assert secret not in (cli.out + cli.err)
    report = json.loads(cli.out)
    assert report["ml_error"]["detail_code"] == "forbidden_content" and report["response"] is None
    assert doctor.run({"rag", "inference"}) != 0
    output = capsys.readouterr()
    assert secret not in (output.out + output.err)
    ml = json.loads(output.out)["ml"]
    assert (
        not ml["ok"]
        and ml["error"] == report["ml_error"]
        and ml["report"]["sources"]
        and ml["report"]["observations"]
    )
    assert ml["report"]["metrics"]["retrieval_time_sec"] is not None
    monkeypatch.setattr(ml_doctor, "generate", lambda *_: secret)
    inference_only = ml_doctor.check_ml({"inference"})
    assert inference_only["ok"] and secret not in json.dumps(inference_only)

    async def tui():
        app = Advisor(Diagnostics(replay_snapshot, pipeline))
        async with app.run_test(size=(120, 35)) as pilot:
            await app.workers.wait_for_complete()
            await pilot.press("a")
            await app.workers.wait_for_complete()
            content = str(app.query_one("#report").content)
            assert "forbidden_content" in content and secret not in content
            assert app.current is None and app.focused.id == "pods"

    asyncio.run(tui())


@pytest.mark.parametrize(
    ("claim", "reason"),
    [
        ("Контейнер ghost в CrashLoopBackOff.", "cross_target_reference"),
        ("Pod web-ready в CrashLoopBackOff.", "cross_target_reference"),
        ("Pod ghost/payments в CrashLoopBackOff.", "cross_target_reference"),
        ("Pod ghost/absent-pod в CrashLoopBackOff.", "cross_target_reference"),
        ("Проверьте состояние containerd.", None),
        ("Проверьте лимиты CPU/RAM.", None),
        ("Сверьте тег/путь образа.", None),
        ("Проверьте\u000bсостояние.", "forbidden_content"),
    ],
)
def test_explicit_resource_names_and_ordinary_prose(claim, reason):
    snap = replay_snapshot()
    target = Target(name="payments", namespace="default", container="worker")
    report = diagnose(snap, target)
    reason_id = next(i for i, f in enumerate(report.observations, 1) if f.value == "CrashLoopBackOff")
    pipeline = rag.RagPipeline(
        lambda *_: [DOC], lambda *_: encoded(hypothesis=claim, observation_ids=[reason_id])
    )
    pipeline(snap, report)
    assert (report.ml_error.detail_code if report.ml_error else None) == reason


def test_many_sentences_are_bounded_and_omitted_ids_cannot_be_selected():
    docs = [DOC.model_copy(update={"content": "Go. " * 450}) for _ in range(5)]
    passages = citation_passages(docs)
    assert all(1 <= len(options) <= 6 for options in passages)
    assert sum(len(text) for options in passages for text in options) <= 3200
    with pytest.raises(MLFailure) as error:
        validate_response(encoded(document_id=5, passage_id=7), passages, [FACT])
    assert error.value.issue.detail_code == "quote_mismatch"
    long_text = "original " * 180
    excerpts = citation_passages([DOC.model_copy(update={"content": long_text}) for _ in range(5)])
    assert all(len(p) == 1 and p[0] in long_text for p in excerpts)
    assert sum(len(p[0]) for p in excerpts) <= 3200


@pytest.mark.parametrize(
    "claim",
    ["Event/fake-pull.01 сообщил manifest unknown.", "Событие fake-pull.01 сообщило manifest unknown."],
)
def test_invented_event_cannot_borrow_real_observation(claim):
    snap = replay_snapshot()
    report = diagnose(snap, NGINX)
    i = next(i for i, f in enumerate(report.observations, 1) if f.source == "Event/nginx-pull.01")
    rag.RagPipeline(lambda *_: [DOC], lambda *_: encoded(hypothesis=claim, observation_ids=[i]))(snap, report)
    assert report.ml_error.detail_code == "unsupported_claim" and report.response is None
