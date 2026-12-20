import asyncio

import pytest
from textual.widgets import Static

from kube_advisor.diagnostics import Diagnostics
from kube_advisor.snapshot import demo_snapshot
from kube_advisor.tui import Advisor


@pytest.mark.parametrize("size", [(120, 35), (80, 24)])
def test_navigation(size):
    async def scenario():
        app = Advisor(Diagnostics(demo_snapshot))
        async with app.run_test(size=size) as pilot:
            await app.workers.wait_for_complete()
            await pilot.pause()
            assert app.selected.name == "nginx-deployment-75c4d6"
            await pilot.press("A")
            await app.workers.wait_for_complete()
            report = app.query_one("#report", Static)
            assert "manifest unknown" in str(report.content)
            if size[0] < 105:
                assert app.focused is app.table
                await pilot.press("enter")
                assert app.focused.id == "detail"
            await pilot.press("escape", "down", "a")
            await app.workers.wait_for_complete()
            assert "OOMKilled" in str(report.content)
            assert "manifest unknown" not in str(report.content)
            await pilot.press("escape", "r")
            await app.workers.wait_for_complete()
            assert app.table.option_count == 5
            await pilot.press("q")

    asyncio.run(scenario())


def test_slow_analysis_cannot_replace_new_selection():
    from threading import Event

    class Delayed(Diagnostics):
        started, finish = Event(), Event()

        def analyze(self, snapshot, target):
            self.started.set()
            assert self.finish.wait(timeout=3)
            return super().analyze(snapshot, target)

    async def scenario():
        service = Delayed(demo_snapshot)
        app = Advisor(service)
        async with app.run_test(size=(120, 35)) as pilot:
            await app.workers.wait_for_complete()
            await pilot.pause()
            await pilot.press("a")
            assert await asyncio.to_thread(service.started.wait, 1)
            await pilot.press("down")
            service.finish.set()
            await app.workers.wait_for_complete()
            assert app.selected.name == "payments"
            assert "manifest unknown" not in str(app.query_one("#report", Static).content)

    asyncio.run(scenario())


def test_repeated_analysis_rejected_while_worker_is_busy():
    from threading import Event

    class Counting(Diagnostics):
        started, release = Event(), Event()
        calls = 0

        def analyze(self, snapshot, target):
            self.calls += 1
            self.started.set()
            assert self.release.wait(3)
            return super().analyze(snapshot, target)

    async def scenario():
        service = Counting(demo_snapshot)
        app = Advisor(service)
        async with app.run_test(size=(120, 35)) as pilot:
            await app.workers.wait_for_complete()
            await pilot.pause()
            app.action_analyze()
            assert await asyncio.to_thread(service.started.wait, 1)
            for _ in range(5):
                app.action_analyze()
            service.release.set()
            await app.workers.wait_for_complete()
            assert service.calls == 1

    asyncio.run(scenario())
