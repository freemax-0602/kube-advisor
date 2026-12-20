import asyncio
from threading import Event

import pytest

from kube_advisor.diagnostics import Diagnostics
from kube_advisor.snapshot import replay_snapshot
from kube_advisor.tui import Advisor


@pytest.mark.parametrize("size", [(80, 24), (120, 35), (160, 50)])
def test_long_result_does_not_steal_focus_or_queue_repeats(size):
    async def exercise():
        started, release = Event(), Event()
        calls = []

        def enrich(snapshot, report):
            calls.append(report.object)
            started.set()
            assert release.wait(5)
            report.response = "Длинный ответ [DOC-1]. " * 120

        app = Advisor(Diagnostics(replay_snapshot, enrich))
        async with app.run_test(size=size) as pilot:
            await app.workers.wait_for_complete()
            await pilot.pause()
            first = app.selected
            assert app.focused.id == "pods"
            await pilot.press("a")
            assert await asyncio.to_thread(started.wait, 1)
            try:
                await pilot.press("a", "A")
            finally:
                release.set()
            await app.workers.wait_for_complete()
            assert calls == [first]
            assert app.focused.id == "pods"
            await pilot.press("enter", "right_square_bracket", "right_square_bracket", "end")
            await pilot.pause(0.25)
            assert app.focused.id == "detail" and app.focused.scroll_y > 0
            assert (
                app.selected == first and app.results[app.identity(app.selected_row())].report.object == first
            )
            await pilot.press("escape", "down", "A")
            await app.workers.wait_for_complete()
            assert app.selected.name == "payments" and app.selected.container == "worker"
            assert calls == [first, app.selected]
            assert app.focused.id == "pods"
            await pilot.press("A")
            await app.workers.wait_for_complete()
            assert calls[-2:] == [app.selected, app.selected]

    asyncio.run(exercise())
