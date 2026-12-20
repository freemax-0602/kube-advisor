"""Терминальный интерфейс одного снимка. Сетевой ввод выполняется вне event loop."""

import asyncio
from time import perf_counter
from typing import ClassVar

from rich.text import Text
from textual import on, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, VerticalScroll
from textual.widgets import DataTable, Footer, Static

from .diagnostics import Diagnostics, cluster_summary, problem
from .ml_errors import progress
from .models import Report, Snapshot, Target
from .snapshot import ReplayError


def report_text(report: Report) -> str:
    obj = report.object
    lines = [
        f"{obj.namespace}/{obj.name} · {obj.container or 'все контейнеры'}",
        "RAG + Qwen" if report.generation == "rag-qwen" else "Rules",
    ]
    if report.ml_error:
        lines.append(f"RAG + Qwen недоступен [{report.ml_error.code}]. Показаны наблюдения и правила.")
    metrics = report.metrics
    if metrics is not None:
        if metrics.model_load_time_sec is not None:
            lines.append(
                f"Загрузка Qwen: {metrics.model_load_time_sec:.3f} с"
                if metrics.model_load_time_sec
                else "Qwen в кеше процесса"
            )
        if metrics.retrieval_time_sec is not None:
            lines.append(f"Retrieval: {metrics.retrieval_time_sec:.3f} с")
        if metrics.generation_time_sec is not None:
            lines.append(f"Генерация: {metrics.generation_time_sec:.3f} с")
    sections = [
        ("Наблюдения", [f"{f.source}  {f.value}" for f in report.observations]),
        ("Вероятная причина", report.hypotheses),
        ("Недостающие данные", report.missing),
        ("Команды проверки", report.commands),
        ("Рекомендации", report.recommendations),
        (
            "Документация",
            [
                f"[DOC-{i}] {d.title} · chunk {d.chunk_index} · similarity {d.similarity:.4f} · {d.source_url}"
                for i, d in enumerate(report.sources, 1)
            ],
        ),
        ("Гипотеза модели", [report.response] if report.response else []),
    ]
    for heading, values in sections:
        if values:
            lines.extend(["", heading, *values])
    return "\n".join(lines)


class Advisor(App):
    TITLE = "Kube-Advisor"
    CSS = """
    Screen { background: #10191e; }
    #title { background: #193b43; color: #e5fbf3; padding: 0 1; height: auto; }
    #summary { color: #b7d5ce; padding: 0 1; height: auto; max-height: 5; }
    #body { height: 1fr; }
    DataTable { width: 62%; height: 1fr; }
    #detail { width: 1fr; padding: 0 1; border-left: solid #377a79; }
    .narrow DataTable, .narrow #detail { width: 100%; }
    .narrow #detail, .details DataTable { display: none; }
    .narrow.details #detail { display: block; }
    Footer { background: #193b43; }
    """
    BINDINGS: ClassVar = [
        Binding("a,A", "analyze", "Анализ", key_display="A"),
        Binding("r,R", "refresh_snapshot", "Обновить", key_display="R"),
        Binding("escape", "back", "К списку", key_display="Esc"),
        Binding("tab", "focus_next", "Фокус", key_display="Tab"),
        Binding("q,Q", "quit", "Выход", key_display="Q"),
    ]

    def __init__(self, service: Diagnostics):
        super().__init__()
        self.service = service
        self.snapshot: Snapshot | None = None
        self.targets: list[Target] = []
        self.revision = 0
        self.pending_analysis: tuple[Snapshot, Target, int] | None = None
        self.analyzing = False
        self.refreshing = False

    def compose(self) -> ComposeResult:
        yield Static("Kube-Advisor", id="title", markup=False)
        yield Static("", id="summary", markup=False)
        with Horizontal(id="body"):
            yield DataTable(id="pods", cursor_type="row", zebra_stripes=True)
            with VerticalScroll(id="detail", can_focus=True):
                yield Static("Выберите Pod и нажмите A.", id="report", markup=False)
        yield Footer()

    def on_mount(self) -> None:
        self.table.add_columns("Namespace", "Pod", "Контейнер", "Состояние", "↻")
        self.table.focus()
        self.action_refresh_snapshot()

    @property
    def table(self) -> DataTable:
        return self.query_one(DataTable)

    @property
    def selected(self) -> Target | None:
        index = self.table.cursor_row
        return self.targets[index] if 0 <= index < len(self.targets) else None

    def show_report(self, message: str, style: str = "") -> None:
        self.query_one("#report", Static).update(Text(message, style=style))
        self.query_one("#detail", VerticalScroll).scroll_home(animate=False)

    def on_resize(self) -> None:
        self.screen.set_class(self.size.width < 105, "narrow")
        if self.size.width >= 105:
            self.screen.remove_class("details")

    def action_back(self) -> None:
        self.screen.remove_class("details")
        self.table.focus()

    @on(DataTable.RowHighlighted)
    def selection_changed(self) -> None:
        self.revision += 1
        self.show_report("Выберите Pod и нажмите A." if self.targets else "Список пуст.")

    def action_refresh_snapshot(self) -> None:
        if self.refreshing:
            return
        self.refreshing = True
        self.pending_analysis = None
        self.revision += 1
        self.snapshot = None
        self.targets.clear()
        self.table.clear()
        self.action_back()
        self.query_one("#title", Static).update("Kube-Advisor · обновление снимка…")
        self.query_one("#summary", Static).update("")
        self.load_snapshot()

    @work(exclusive=True, group="snapshot")
    async def load_snapshot(self) -> None:
        try:
            snap = await asyncio.to_thread(self.service.source)
        except (RuntimeError, OSError, LookupError, ValueError, ImportError) as exc:
            self.query_one("#title", Static).update("Kube-Advisor · ошибка источника")
            self.show_report(
                str(exc)
                if isinstance(exc, ReplayError)
                else "Источник недоступен. Для LIVE проверьте SDK, kubeconfig, context и права list. R — повторить."
            )
            return
        finally:
            self.refreshing = False
        self.snapshot = snap
        engine = "RAG + Qwen" if getattr(self.service, "enrich", None) else "Rules"
        origin = snap.replay_source or snap.cluster_id
        self.query_one("#title", Static).update(
            Text(f"Kube-Advisor  │  {snap.mode} · {origin}  │  {engine}  │  {snap.observed_at.isoformat()}")
        )
        summary = cluster_summary(snap)
        nodes = "  /  ".join(f"{n.name} Ready={n.ready or '—'}" for n in snap.nodes[:3]) or "нет данных"
        errors = "  ".join(f"{k}: {v}" for k, v in snap.errors.items())
        node_line = f"{errors}\nNodes: {nodes}" if errors else f"Nodes: {nodes}"
        self.query_one("#summary", Static).update(
            Text(
                f"Затронуто ресурсов: {summary['affected']} (Pod {summary['pods']}, Node {summary['nodes']})"
                f"  │  Warning Events: {summary['warning_events']}\n{node_line}"
            )
        )
        rows = []
        for pod in snap.pods:
            for c in pod.containers or [None]:
                target = Target(namespace=pod.namespace, name=pod.name, container=c.name if c else None)
                rows.append(
                    (
                        0 if c and problem(c) else 1,
                        target,
                        (c.reason or c.state) if c else pod.phase,
                        c.restarts if c else None,
                    )
                )
        for priority, target, state, restarts in sorted(
            rows, key=lambda row: (row[0], row[1].namespace, row[1].name, row[1].container or "")
        ):
            self.targets.append(target)
            self.table.add_row(
                *(
                    Text(str(x), style="bold yellow" if column == 3 and priority == 0 else "")
                    for column, x in enumerate(
                        [
                            target.namespace,
                            target.name,
                            target.container or "—",
                            state or "—",
                            restarts if restarts is not None else "—",
                        ]
                    )
                )
            )
        self.show_report("Выберите Pod и нажмите A." if rows else "Список Pod пуст или недоступен.")

    def action_analyze(self) -> None:
        target = self.selected
        if self.snapshot is None or target is None:
            return
        self.revision += 1
        if self.size.width < 105:
            self.screen.add_class("details")
            self.query_one("#detail").focus()
        self.show_report(f"{target.namespace}/{target.name} · анализ…")
        self.pending_analysis = (self.snapshot, target, self.revision)
        if not self.analyzing:
            self.analyzing = True
            self.run_analysis()

    @work(group="analysis")
    async def run_analysis(self) -> None:
        # asyncio.to_thread нельзя отменить после старта вызова модели.
        # Сохраняем в очереди только последнюю выбранную строку.
        try:
            while self.pending_analysis is not None:
                snapshot, target, revision = self.pending_analysis
                self.pending_analysis = None
                if revision != self.revision:
                    continue

                def display_phase(message, expected=revision):
                    if expected == self.revision:
                        self.show_report(message)

                loop = asyncio.get_running_loop()
                token = progress.set(
                    lambda message, callback=display_phase, event_loop=loop: event_loop.call_soon_threadsafe(
                        callback, message
                    )
                )
                start = perf_counter()
                try:
                    report = await asyncio.to_thread(self.service.analyze, snapshot, target)
                    style = "yellow" if report.ml_error else ""
                    result = f"{report_text(report)}\n\nВремя анализа: {perf_counter() - start:.3f} с"
                except (RuntimeError, OSError, LookupError, ValueError, ImportError):
                    style = "yellow"
                    result = "Ошибка диагностики. A — повторить."
                finally:
                    progress.reset(token)
                if revision == self.revision and self.selected == target and snapshot is self.snapshot:
                    self.show_report(result, style)
        finally:
            self.analyzing = False
