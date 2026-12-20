import asyncio
import json
from threading import Event

import pytest

from kube_advisor.diagnostics import Diagnostics, diagnose, linked_events
from kube_advisor.ml_errors import MLFailure
from kube_advisor.models import Document, Target
from kube_advisor.rag import RagPipeline, grounded_response
from kube_advisor.snapshot import replay_snapshot
from kube_advisor.tui import Advisor
from kube_advisor.tui_views import plain, response_text

DOC = Document(
    title="Fixture",
    source_url="https://example.invalid/docs",
    content="Check the image path.",
    chunk_index=0,
    similarity=0.6,
)


@pytest.mark.parametrize("size", [(80, 24), (120, 35), (160, 50)])
def test_keyboard_workspace(size):
    async def scenario():
        app = Advisor(Diagnostics(replay_snapshot))
        async with app.run_test(size=size) as pilot:
            await app.workers.wait_for_complete()
            await pilot.pause()
            assert app.focused.id == "pods"
            for word in ("qra", "ajk15"):
                await pilot.press("slash", *word)
                assert app.query_one("#entry").value == word
                await pilot.press("enter", "A")
                assert app.selected is None and app.run_count == 0
                await pilot.press("escape")
            await pilot.press("slash", *"payments", "enter")
            assert len(app.visible_rows["pods"]) == 2
            await pilot.press("j")
            target = app.selected
            assert target.container == "web"
            await pilot.press("enter", "right_square_bracket", "f", "question_mark")
            assert app.help_open and app.expanded and app.focused.id == "help"
            await pilot.press("escape")
            assert not app.help_open and app.expanded and app.focused.id == "detail"
            await pilot.resize_terminal(180, 49)
            assert app.selected == target and app.tab_index == 1
            assert app.expanded and not app.query_one("#left").display
            await pilot.press("escape", "escape")
            assert app.focused.id == "pods" and app.selected == target
            assert app.filters["pods"] == "payments"
            assert app.query_one("#right").display
            await pilot.resize_terminal(80, 24)
            assert not app.query_one("#right").display and not app.query_one("#detail-frame").display
            await pilot.resize_terminal(120, 35)
            assert not app.query_one("#right").display and app.query_one("#detail-frame").display
            await pilot.press("escape")
            assert len(app.visible_rows["pods"]) == 5
            await pilot.press("tab", "shift+tab")
            assert app.focused.id == "pods" and app.selected == target
            for name in ("nodes", "incidents", "pods", "events"):
                await pilot.press("colon", *name, "enter")
                assert app.focused.id == name
            await pilot.press("colon", *"help", "enter")
            assert app.help_open
            await pilot.press("escape", "colon", *"other", "enter")
            assert "Неизвестная команда" in str(app.query_one("#status").content)
            await pilot.press("2", "a", "enter")
            assert app.run_count == 0 and "A недоступна для Node" in str(app.query_one("#report").content)
            await pilot.press("1", "home", "3", "a", "enter")
            assert app.run_count == 0 and "nginx-pull.01" in str(app.query_one("#report").content)
            await pilot.press("enter")
            assert app.panel == "pods" and app.selected.namespace == "default"
            await pilot.press("5", "enter", "escape")
            assert app.focused.id == "incidents" and not app.current
            await pilot.press("q")

    asyncio.run(scenario())


@pytest.mark.parametrize("code", ["database", "oom", "generation", "validation"])
def test_retry_after_ml_error(code):
    async def scenario():
        attempts = 0

        def search(*_):
            if code == "database" and not attempts:
                raise MLFailure(code)
            return [DOC]

        def infer(*_):
            if not attempts:
                if code == "validation":
                    return "unreferenced"
                raise MLFailure(code)
            return json.dumps(
                {
                    "hypothesis": "Проверьте состояние Pod",
                    "observation_ids": [1],
                    "document_id": 1,
                    "passage_id": 1,
                }
            )

        app = Advisor(Diagnostics(replay_snapshot, RagPipeline(search, infer)))
        async with app.run_test(size=(120, 35)) as pilot:
            await app.workers.wait_for_complete()
            await pilot.press("A")
            await app.workers.wait_for_complete()
            failed = next(iter(app.results.values()))
            assert (
                failed.report.ml_error.code == code and failed.report.commands and failed.report.observations
            )
            assert "Ошибка" in str(app.query_one("#report").content)
            attempts += 1
            await pilot.press("enter", "a")
            await app.workers.wait_for_complete()
            retry = next(iter(app.results.values()))
            assert retry.number == 2 and retry.report.response and not retry.error
            assert not app.current and app.focused.id == "detail"
            revision = app.revision
            await pilot.press("escape", "r")
            await app.workers.wait_for_complete()
            assert not app.results and app.revision == revision + 1

    asyncio.run(scenario())


@pytest.mark.parametrize("quit_while_busy", [False, True])
def test_cancel_observer_does_not_release_running_thread(quit_while_busy):
    entered, release = Event(), Event()

    def delayed(snap, report):
        entered.set()
        assert release.wait(8)

    async def scenario():
        app = Advisor(Diagnostics(replay_snapshot, delayed))
        async with app.run_test() as pilot:
            await app.workers.wait_for_complete()
            await pilot.press("a")
            assert await asyncio.to_thread(entered.wait, 2)
            run = app.current
            try:
                run.observer.cancel()
                await pilot.press("a", "r")
                assert app.current is run and app.run_count == 1 and app.revision == 1
                if quit_while_busy:
                    await pilot.press("Q")
                    assert app.closing and app.is_running
            finally:
                release.set()
            async with asyncio.timeout(3):
                while app.current:
                    await asyncio.sleep(0.01)
            assert run.discarded and run.report is None
            if not quit_while_busy:
                await pilot.press("a")
                await app.workers.wait_for_complete()
                assert app.run_count == 2 and not app.current

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("hypothesis", "basis"),
    [
        ("Проверить [OBS-99]", "Check [DOC-1]"),
        ("Проверить [OBS-1]", "Check [DOC-2]"),
        ("Проверить [DOC-1]", "Check [OBS-1]"),
        ("Проверить [OBS-1]", "manifest unknown [DOC-1]"),
        ("OOMKilled 137 [OBS-1]", "Check [DOC-1]"),
        ("См. host.invalid [OBS-1]", "Check [DOC-1]"),
        ("Проверить [OBS-1] [DOC-2]", "Check [DOC-1]"),
        ("[OBS-1]", "Check [DOC-1]"),
        ("Обнаружена утечка памяти [OBS-1]", "Check [DOC-1]"),
        ("Документация подтверждает состояние Pod [OBS-1]", "Check [DOC-1]"),
        ("token=synthetic [OBS-1]", "Check [DOC-1]"),
    ],
)
def test_reject_invalid_claim_with_parseable_json(hypothesis, basis):
    snap = replay_snapshot()
    report = diagnose(snap, Target(namespace="staging", name="nginx-deployment-75c4d6"))
    assert (
        grounded_response(json.dumps({"hypothesis": hypothesis, "basis": basis}), [DOC], report.observations)
        is None
    )


@pytest.mark.parametrize("duplicate", ["pod", "container"])
def test_replay_rejects_ambiguous_target(tmp_path, duplicate):
    from kube_advisor.snapshot import ReplayError

    snap = replay_snapshot()
    pod = snap.pods[0]
    if duplicate == "pod":
        snap.pods.append(pod.model_copy(update={"uid": "different"}))
    else:
        pod.containers.append(pod.containers[0])
    path = tmp_path / "snapshot.json"
    path.write_text(snap.model_dump_json())
    with pytest.raises(ReplayError, match="неоднозначная"):
        replay_snapshot(path=path)


def test_missing_uid_and_literal_presentation():
    snap = replay_snapshot()
    pod = snap.pods[0]
    pod.uid = snap.events[0].uid = None
    assert not linked_events(snap, pod)
    report = diagnose(snap, Target(namespace=pod.namespace, name=pod.name))
    assert not any(f.source.startswith("Event/") for f in report.observations)
    assert plain("a\033[31m[b]x\033[0m") == "a[b]x"
    assert (
        response_text("**Образ** [DOC-1]\n[OBS-1] registry:v2 [x]")
        == "Образ [DOC-1]\n[OBS-1] registry:v2 [x]"
    )


@pytest.mark.parametrize(
    ("claim", "field", "value"),
    [
        ("Контейнер payments/web в CrashLoopBackOff", "reason", "CrashLoopBackOff"),
        ("Ошибка default/payments/web", "reason", "CrashLoopBackOff"),
        ("Контейнер web в CrashLoopBackOff", "reason", "CrashLoopBackOff"),
        ("Код предыдущего завершения 137", "restarts", "137"),
        ("Код завершения 13", "previous_exit_code", "137"),
        ("OOMKilled", "message", "OOMKilled"),
        ("Установлена утечка памяти", "previous_reason", "OOMKilled"),
        ("Прочитали manifest unknown", "message", "x" * 520 + " manifest unknown"),
    ],
)
def test_claim_is_bound_to_selected_container_and_prompt_excerpt(claim, field, value):
    from kube_advisor.models import Fact

    snap = replay_snapshot()
    target = Target(namespace="default", name="payments", container="worker")
    raw = json.dumps({"hypothesis": claim + " [OBS-1]", "basis": "Check [DOC-1]"})
    assert (
        grounded_response(
            raw,
            [DOC],
            [Fact(source="Pod/container." + field, value=value, container="worker")],
            snapshot=snap,
            target=target,
        )
        is None
    )


def test_failed_refresh_clears_cluster_and_event_anchor_refreshes():
    snap = replay_snapshot()
    calls = 0

    def source():
        nonlocal calls
        calls += 1
        if calls > 2:
            raise OSError("sensitive-marker")
        return snap

    async def scenario():
        app = Advisor(Diagnostics(source))
        async with app.run_test(size=(160, 50)) as pilot:
            await app.workers.wait_for_complete()
            await pilot.press("3", "r")
            await app.workers.wait_for_complete()
            assert app.selected_row().ref.name == "nginx-pull.01"
            await pilot.press("r")
            await app.workers.wait_for_complete()
            assert app.snapshot is None and "недоступен" in str(app.query_one("#cluster").content)
            assert not app.results and not app.catalog["pods"] and not app.visible_rows["events"]
            assert "sensitive-marker" not in str(app.query_one("#status").content)

    asyncio.run(scenario())


def test_new_run_withholds_previous_answer_and_metrics():
    from kube_advisor.models import MLMetrics

    entered, release = Event(), Event()
    calls = 0

    def enrich(snap, report):
        nonlocal calls
        calls += 1
        if calls == 2:
            entered.set()
            assert release.wait(5)
        report.response = f"completed-run-{calls}"
        report.metrics = MLMetrics(generated_tokens=87)

    async def scenario():
        app = Advisor(Diagnostics(replay_snapshot, enrich))
        async with app.run_test(size=(160, 50)) as pilot:
            await app.workers.wait_for_complete()
            await pilot.press("a")
            await app.workers.wait_for_complete()
            assert "completed-run-1" in str(app.query_one("#report").content)
            await pilot.press("a")
            assert await asyncio.to_thread(entered.wait, 1)
            try:
                assert "completed-run-1" not in str(app.query_one("#report").content)
                await pilot.press("left_square_bracket")
                assert "87" not in str(app.query_one("#report").content)
            finally:
                release.set()
            await app.workers.wait_for_complete()
            assert app.results[app.identity(app.selected_row())].report.response == "completed-run-2"

    asyncio.run(scenario())
