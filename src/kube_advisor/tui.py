"""Textual workspace for one source and one active diagnostic run."""

import asyncio
import logging
import os
from dataclasses import dataclass, field
from time import perf_counter
from typing import ClassVar

from rich.text import Text
from textual import events, on, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.widgets import Input, OptionList, Static
from textual.worker import Worker, WorkerState

from .diagnostics import Diagnostics, cluster_summary, diagnose
from .ml_errors import progress
from .models import Pod, Report, Snapshot
from .snapshot import ReplayError
from .tui_views import (
    AMBER,
    BLUE,
    CYAN,
    GREEN,
    MUTED,
    PANELS,
    RED,
    TABS,
    VIOLET,
    Ref,
    Row,
    event_rows,
    object_body,
    plain,
    report_body,
    resources,
)

log = logging.getLogger(__name__)
LISTS = ("pods", "nodes", "events", "incidents")


@dataclass(frozen=True)
class Identity:
    revision: int
    mode: str
    source: str
    cluster: str
    snapshot: str
    ref: Ref


@dataclass
class Run:
    number: int
    key: Identity
    started: float = field(default_factory=perf_counter)
    stage: str = "Снимок"
    message: str = "Анализ…"
    elapsed: float | None = None
    report: Report | None = None
    error: str | None = None
    discarded: bool = False
    observer: Worker | None = None


class Advisor(App):
    TITLE = "Kube-Advisor"
    CSS_PATH = "advisor.tcss"
    BINDINGS: ClassVar = [
        Binding(key, action, show=False, priority=True)
        for key, action in (
            ("1", "panel('pods')"),
            ("2", "panel('nodes')"),
            ("3", "panel('events')"),
            ("4", "panel('detail')"),
            ("5", "panel('incidents')"),
            ("tab", "cycle(1)"),
            ("shift+tab", "cycle(-1)"),
            ("a,A", "analyze"),
            ("r,R", "refresh_snapshot"),
            ("f,F", "expand"),
            ("escape", "back"),
            ("q,Q", "safe_quit"),
            ("question_mark", "help"),
            ("slash", "input('filter')"),
            ("colon", "input('command')"),
            ("left_square_bracket", "tab(-1)"),
            ("right_square_bracket", "tab(1)"),
            ("j", "step(1)"),
            ("k", "step(-1)"),
        )
    ]

    def __init__(self, service: Diagnostics, namespace: str | None = None):
        super().__init__()
        self.service, self.namespace = service, namespace
        self.snapshot: Snapshot | None = None
        self.revision = 0
        self.panel = self.origin = "pods"
        self.catalog: dict[str, list[Row]] = {p: [] for p in LISTS}
        self.visible_rows: dict[str, list[Row]] = {p: [] for p in LISTS}
        self.filters = dict.fromkeys(LISTS, "")
        self.list_widths = dict.fromkeys(LISTS, 0)
        self.detail_width = 0
        self.event_anchor: Row | None = None
        self.tab_index = 0
        self.expanded = self.help_open = self.closing = self.refreshing = False
        self.entry_mode = ""
        self.notice = ""
        self.run_count = 0
        self.current: Run | None = None
        self.results: dict[Identity, Run] = {}
        self.ml_resident = False
        self.trace_enabled = os.getenv("KUBE_ADVISOR_TUI_TRACE") == "1"

    def compose(self) -> ComposeResult:
        with Horizontal(id="head"):
            for name in ("brand", "meta", "keys", "engine"):
                yield Static("", id=name, markup=False)
        with Horizontal(id="body"):
            with Vertical(id="left"):
                for name in LISTS[:3]:
                    with Vertical(id=name + "-frame", classes="frame"):
                        if name != "events":
                            yield Static(
                                "NAMESPACE / POD  ·  СОСТОЯНИЕ / ↻"
                                if name == "pods"
                                else "ИМЯ УЗЛА       READY",
                                classes="caption",
                                markup=False,
                            )
                        yield OptionList(id=name, markup=False)
                        if name == "pods":
                            yield Static("", id="filter-count", classes="caption", markup=False)
                        if name == "events":
                            yield Static("", id="event-note", markup=False)
            with Vertical(id="detail-frame", classes="frame"):
                yield Static("", id="tabs", markup=False)
                yield Static("", id="object", markup=False)
                yield Static("", id="subtitle", markup=False)
                with VerticalScroll(id="detail", can_focus=True):
                    yield Static("", id="report", markup=False)
            with Vertical(id="right"):
                yield Static("", id="cluster", classes="frame", markup=False)
                with Vertical(id="incidents-frame", classes="frame"):
                    yield OptionList(id="incidents", markup=False)
                yield Static("", id="stages", classes="frame", markup=False)
        with VerticalScroll(id="help", classes="frame", can_focus=True):
            yield Static("", id="help-text", markup=False)
        yield Static("", id="status", markup=False)
        yield Input(id="entry", select_on_focus=False)
        yield Static("", id="hints", markup=False)

    def on_mount(self):
        self.query_one("#cluster").border_title = "Состояние кластера"
        self.query_one("#stages").border_title = "Этапы анализа"
        self.set_interval(0.5, self.tick_analysis)
        self.arrange()
        self.table.focus()
        self.action_refresh_snapshot()

    def trace(self, transition):
        if self.trace_enabled:
            log.warning(
                "TUI transition=%s panel=%s focus=%s run=%s busy=%s analyze_enabled=%s",
                transition,
                self.panel,
                getattr(self.focused, "id", None),
                self.run_count,
                self.current is not None,
                bool(self.selected and not self.current and not self.closing),
            )

    def check_action(self, action, parameters):
        if self.entry_mode:
            return action == "back" if action != "quit" else False
        if self.help_open:
            return action in ("back", "help", "safe_quit", "step")
        return True

    @property
    def table(self):
        return self.query_one("#pods", OptionList)

    def selected_row(self, panel=None):
        p = panel or self.origin
        i = self.query_one("#" + p, OptionList).highlighted
        rows = self.visible_rows[p]
        return rows[i] if i is not None and 0 <= i < len(rows) else None

    @property
    def selected(self):
        row = self.selected_row()
        return row.ref.target() if row and row.ref.kind == "Pod" else None

    @property
    def analyzing(self):
        return self.current is not None

    def identity(self, row):
        s = self.snapshot
        return Identity(
            self.revision, s.mode, s.replay_source or s.cluster_id, s.cluster_id, s.snapshot_id, row.ref
        )

    def put(self, name, value):
        self.query_one("#" + name, Static).update(Text(value) if isinstance(value, str) else value)

    def arrange(self):
        if not self.is_mounted or not self.query("#pods-frame"):
            return
        compact = self.size.width < 100
        wide = self.size.width >= 155 and self.size.height >= 38
        single = compact or self.expanded
        self.screen.set_class(compact, "compact")
        self.screen.set_class(not wide and not compact, "medium")
        self.screen.set_class(self.expanded, "expanded")
        display = {p: (p == self.panel if single else (wide or p != "incidents")) for p in PANELS}
        if not single and not wide and self.panel == "incidents":
            display.update(pods=False, nodes=False, events=False, incidents=True)
        self.query_one("#left").display = any(display[p] for p in LISTS[:3])
        self.query_one("#right").display = display["incidents"]
        for p in PANELS:
            frame = self.query_one("#" + p + "-frame")
            frame.display = display[p]
            frame.set_class(self.panel == p, "active")
        for p in ("cluster", "stages"):
            self.query_one("#" + p).display = wide and not single
        self.query_one("#body").display = not self.help_open
        self.query_one("#help").display = self.help_open
        self.call_after_refresh(self.resize_lists)

    def resize_lists(self):
        for panel in LISTS:
            widget = self.query_one("#" + panel, OptionList)
            width = widget.size.width
            if width > 0 and width != self.list_widths[panel]:
                self.list_widths[panel] = width
                for i, row in enumerate(self.visible_rows[panel]):
                    widget.replace_option_prompt_at_index(i, row.prompt(panel, width))
        if (
            self.snapshot
            and self.query_one("#detail-frame").display
            and self.query_one("#detail").size.width != self.detail_width
        ):
            self.draw_detail()

    def on_resize(self):
        # App processes Resize after subclass handlers; use the settled terminal size.
        self.call_after_refresh(self.reflow)

    def reflow(self):
        self.arrange()
        if self.snapshot:
            self.header()
            self.footer()

    def action_panel(self, name):
        previous = self.selected_row()
        self.panel = name
        if name != "detail":
            self.origin = name
        self.notice = ""
        self.arrange()
        self.query_one("#" + name).focus()
        self.update_selection(reset=self.selected_row() is not previous)
        self.trace("panel")

    def on_descendant_focus(self, event: events.DescendantFocus):
        name = event.widget.id
        if event.widget is not self.focused or not self.query("#pods"):
            return
        if name in PANELS and name != self.panel and not self.entry_mode and not self.help_open:
            self.action_panel(name)

    def action_cycle(self, direction):
        names = list(PANELS)
        self.action_panel(names[(names.index(self.panel) + direction) % len(names)])

    def action_step(self, direction):
        widget = self.focused
        if isinstance(widget, OptionList):
            (widget.action_cursor_down if direction > 0 else widget.action_cursor_up)()
        elif isinstance(widget, VerticalScroll):
            (widget.action_scroll_down if direction > 0 else widget.action_scroll_up)()

    def action_expand(self):
        self.expanded = not self.expanded
        self.arrange()
        self.footer()

    def action_tab(self, direction):
        self.tab_index = (self.tab_index + direction) % len(TABS)
        self.action_panel("detail")
        self.draw_detail(reset=True)

    def action_help(self):
        if self.help_open:
            self.action_back()
            return
        self.help_open = True
        self.arrange()
        self.query_one("#help").border_title = "Справка · " + PANELS[self.panel]
        self.put(
            "help-text",
            "1 Pods    2 Nodes    3 Events    4 Диагностика    5 Инциденты\n\n"
            "↑ ↓ / k j    выбор строки или прокрутка\nEnter        детали объекта\n"
            "[ ]          вкладки отчёта\nTab / Shift+Tab   следующая / предыдущая панель\n"
            "PgUp / PgDn / Home / End    прокрутка активной панели\n\n"
            "A   анализ Pod или повторный запуск\nR   перечитать источник\n"
            "/   фильтр активного списка\n:   pods, nodes, events, incidents, help\n"
            "F   развернуть панель\nEsc   назад на один уровень\nQ   штатный выход",
        )
        self.query_one("#help").focus()
        self.footer()

    def action_input(self, mode):
        if mode == "filter" and self.panel == "detail":
            self.notice = "Для фильтра выберите список (1, 2, 3 или 5)."
            self.footer()
            return
        entry = self.query_one("#entry", Input)
        self.entry_mode = mode
        entry.value = self.filters[self.panel] if mode == "filter" else ""
        entry.placeholder = (
            "Фильтр списка · Enter применить"
            if mode == "filter"
            else ":pods  :nodes  :events  :incidents  :help"
        )
        entry.display = True
        self.query_one("#status").display = False
        entry.focus()
        self.footer()

    def close_input(self):
        self.entry_mode = ""
        self.query_one("#entry").display = False
        self.query_one("#status").display = True
        self.query_one("#" + self.panel).focus()

    @on(Input.Submitted)
    def submitted(self, event):
        value = event.value.strip()
        mode = self.entry_mode
        self.close_input()
        if mode == "filter":
            self.filters[self.panel] = value
            self.fill(self.panel)
            self.update_selection(reset=True)
        elif value.lstrip(":") in LISTS:
            self.action_panel(value.lstrip(":"))
        elif value.lstrip(":") == "help":
            self.action_help()
        else:
            self.notice = "Неизвестная команда. Доступны pods, nodes, events, incidents, help."
            self.footer()

    def action_back(self):
        if self.entry_mode:
            self.close_input()
        elif self.help_open:
            self.help_open = False
            self.arrange()
            self.query_one("#" + self.panel).focus()
        elif self.expanded:
            self.action_expand()
        elif self.panel == "detail":
            self.action_panel(self.origin)
        elif self.filters[self.panel]:
            self.filters[self.panel] = ""
            self.fill(self.panel)
            self.update_selection(reset=True)
        self.footer()

    def fill(self, panel, preferred=None):
        widget = self.query_one("#" + panel, OptionList)
        old = self.selected_row(panel)
        preferred = preferred or (old.ref if old else None)
        rows = [r for r in self.catalog[panel] if r.matches(self.filters[panel])]
        self.visible_rows[panel] = rows
        width = widget.size.width or max(18, self.size.width // 4 - 5)
        self.list_widths[panel] = width
        with widget.prevent(OptionList.OptionHighlighted):
            widget.clear_options()
            widget.add_options(r.prompt(panel, width) for r in rows)
            widget.highlighted = next(
                (i for i, r in enumerate(rows) if r.ref == preferred), 0 if rows else None
            )

    @on(OptionList.OptionHighlighted)
    def highlight(self, event):
        if event.option_list.id != self.origin or event.option_index != event.option_list.highlighted:
            return
        if event.option is not event.option_list.get_option_at_index(event.option_index):
            return
        self.notice = ""
        self.update_selection(reset=True)

    @on(OptionList.OptionSelected)
    def open_row(self, event):
        if event.option_list.id != self.panel or not self.selected_row():
            return
        if self.panel == "incidents":
            row = self.selected_row()
            p = "pods" if row.ref.kind == "Pod" else "nodes"
            widget = self.query_one("#" + p, OptionList)
            related = next(
                (
                    r
                    for r in self.catalog[p]
                    if r.resource is row.resource
                    and (row.ref.container is None or row.ref.container == r.ref.container)
                ),
                None,
            )
            if related and related not in self.visible_rows[p]:
                self.filters[p] = ""
                self.fill(p, related.ref)
            index = self.visible_rows[p].index(related) if related in self.visible_rows[p] else None
            if index is not None:
                widget.highlighted = index
        self.action_panel("detail")
        self.query_one("#detail", VerticalScroll).scroll_home(animate=False)

    def on_key(self, event):
        if (
            event.key == "enter"
            and self.panel == "detail"
            and self.origin == "events"
            and not (self.entry_mode or self.help_open)
            and self.event_anchor
        ):
            p = "pods" if self.event_anchor.ref.kind == "Pod" else "nodes"
            self.fill(p, self.event_anchor.ref)
            self.action_panel(p)
            event.stop()

    def update_selection(self, reset):
        row = self.selected_row()
        if self.origin != "events" and self.event_anchor is not row:
            self.event_anchor = row
            self.catalog["events"] = event_rows(self.snapshot, row) if self.snapshot else []
            self.fill("events")
        if reset:
            self.tab_index = 0
        self.titles()
        self.draw_detail(reset)
        self.footer()

    def titles(self):
        for n, (p, label) in enumerate(PANELS.items(), 1):
            count = "" if p == "detail" else f" ({len(self.visible_rows[p])})"
            if p == "pods":
                count = f" ({len({(r.ref.namespace, r.ref.name, r.ref.uid) for r in self.visible_rows[p]})})"
            self.query_one("#" + p + "-frame").border_title = (
                ("▶ " if self.panel == p else "") + f"[{n}] {label}" + count
            )
        rows = self.visible_rows["pods"]
        self.put(
            "filter-count",
            f"Фильтр: {plain(self.filters['pods'] or 'все')}  ·  {len(rows)}/{len(self.catalog['pods'])} строк",
        )
        er = self.selected_row("events")
        note = plain(er.resource.message) if er else "Связанных событий нет."
        if self.event_anchor and not self.event_anchor.ref.uid:
            note = "UID объекта отсутствует. Связь с событиями неизвестна."
        if self.snapshot and "events" in self.snapshot.errors:
            note = "Список событий неполон. " + note
        self.put("event-note", note)
        self.query_one("#events-frame").border_subtitle = (
            ("UID " + plain(self.event_anchor.ref.uid)).replace("[", r"\[") if self.event_anchor else ""
        )

    def header(self):
        s = self.snapshot
        mode = s.mode.split(" ·")[0] if s else "Снимок"
        source = plain(s.replay_source or s.cluster_id) if s else "загрузка…"
        ns = self.namespace or "все"
        counts = cluster_summary(s) if s else None
        self.put(
            "brand",
            Text.assemble(
                ("KUBE-ADVISOR", "bold " + CYAN),
                "\n",
                (mode + " · " + source, VIOLET),
                "\n",
                (
                    (s.observed_at.strftime("%d.%m.%Y %H:%M %Z") if s else "—")
                    + (
                        (" · RAG" if getattr(self.service, "enrich", None) else " · Rules")
                        if self.size.width < 100
                        else ""
                    ),
                    MUTED,
                ),
            ),
        )
        target = self.selected_row() if s else None
        self.put(
            "meta",
            Text.assemble(
                ("Namespace   ", MUTED),
                plain(ns),
                "\n",
                ("Доступ      ", MUTED),
                ("только чтение", GREEN),
                "\n",
                (
                    plain(target.ref.label)
                    if target and self.size.width < 100
                    else f"Pod с проблемами {counts['pods']} · Warn {counts['warning_events']}"
                    if counts
                    else "—",
                    AMBER,
                ),
            ),
        )
        self.put(
            "keys",
            Text.assemble(
                ("[1–3] ", CYAN),
                "Ресурсы     ",
                ("[4] ", CYAN),
                "Диагностика\n",
                ("[5] ", CYAN),
                "Инциденты   ",
                ("[?] ", CYAN),
                "Помощь\n",
                ("[/] ", CYAN),
                "Фильтр      ",
                ("[:] ", CYAN),
                "Перейти",
            ),
        )
        if 100 <= self.size.width < 155:
            self.put(
                "keys",
                Text(
                    "[1–3] Ресурсы   [4] Отчёт\n[5] Инциденты   [?] Помощь\n[/] Фильтр      [:] Перейти", CYAN
                ),
            )
        enrich = getattr(self.service, "enrich", None)
        engine = getattr(enrich, "display_name", "RAG + Qwen") if enrich else "Rules"
        self.put(
            "engine",
            Text.assemble(
                (engine, "bold " + VIOLET),
                f"  ·  Top-{enrich.top_k}" if hasattr(enrich, "top_k") else "",
                "\n",
                (
                    "Модель уже в памяти"
                    if self.ml_resident
                    else getattr(enrich, "model_label", "Qwen3-4B-Instruct-2507")
                )
                if enrich
                else "Диагностика по правилам",
                "\n",
                ("F  Развернуть панель", MUTED),
            ),
        )
        if not s:
            self.put("cluster", "Снимок недоступен.")
        if s:
            affected = counts["affected"]
            self.put(
                "cluster",
                Text.assemble(
                    ("! Есть проблемы" if affected else "Сводка снимка", AMBER if affected else GREEN),
                    "  ·  " + ("неполный снимок" if s.errors else "снимок") + "\n\n",
                    ("Node Ready         Pod с проблемами\n", MUTED),
                    (
                        f"{sum(n.ready == 'True' for n in s.nodes)} / {len(s.nodes)}                {counts['pods']} / {len({(p.namespace, p.name, p.uid) for p in s.pods})}",
                        AMBER,
                    ),
                    "\n\n",
                    ("Warning Events     ", MUTED),
                    str(counts["warning_events"]),
                    "\n",
                    ("Namespace          ", MUTED),
                    str(len({p.namespace for p in s.pods})),
                ),
            )

    def draw_detail(self, reset=False):
        self.detail_width = self.query_one("#detail").size.width
        row = self.selected_row()
        run = self.results.get(self.identity(row)) if row and self.snapshot else None
        active = self.current if row and self.current and self.current.key == self.identity(row) else None
        if active:
            run = None
        tabs = Text()
        for i, title in enumerate(TABS):
            tabs.append(title, "bold underline " + CYAN if i == self.tab_index else MUTED)
            tabs.append("  ")
        self.put("tabs", tabs)
        self.put(
            "object",
            Text.assemble(
                (plain(row.ref.label), BLUE),
                ("  ›  " + plain(row.ref.container), CYAN) if row and row.ref.container else "",
            )
            if row
            else "Объект не выбран",
        )
        subtitle = ""
        if row and isinstance(row.resource, Pod):
            subtitle = f"{plain(row.resource.phase)}  ·  Ready={plain(row.resource.ready)}  ·  {row.state}  ·  ↻ {plain(row.container.restarts if row.container else None)}"
        self.put("subtitle", subtitle)
        if row and row.ref.kind == "Pod":
            report = run.report if run and run.report else diagnose(self.snapshot, row.ref.target())
            width = max(0, self.detail_width - 1)
            body = report_body(report, row, TABS[self.tab_index], bool(run), width)
            if run and run.elapsed is not None:
                body.append(f"\n\nВремя анализа: {run.elapsed:.3f} с", MUTED)
        else:
            body = object_body(row)
        if active:
            body = Text.assemble((active.message + "\n\n", CYAN), body)
        if run and run.error and (not run.report or not run.report.ml_error or self.tab_index != 0):
            body = Text.assemble((run.error + "\n\n", RED), body)
        self.put("report", body)
        self.query_one("#detail-frame").border_subtitle = (
            "Анализ…"
            if active
            else "Ошибка анализа"
            if run and run.error
            else "✓ Анализ завершён"
            if run
            else ""
        )
        if reset:
            self.query_one("#detail", VerticalScroll).scroll_home(animate=False)
        self.draw_stages(active or run)
        if self.snapshot and self.size.width < 100:
            self.header()

    def draw_stages(self, run):
        text = Text()
        use_ml = bool(getattr(self.service, "enrich", None))
        report = run.report if run else None
        for step in ("Снимок", "Поиск RAG", "Генерация", "Отчёт"):
            status = "ожидание"
            if step == "Снимок":
                status = "готов" if self.snapshot else "ожидание"
            elif step in ("Поиск RAG", "Генерация") and not use_ml:
                status = "пропуск"
            elif run:
                if step == "Отчёт" and run.elapsed is not None:
                    status = "ошибка" if run.error else "готов"
                elif (
                    step == "Поиск RAG"
                    and (report and report.sources or run.stage in ("Генерация", "Отчёт") and use_ml)
                    or (
                        step == "Генерация"
                        and (
                            run.stage == "Отчёт"
                            and use_ml
                            or report
                            and report.metrics
                            and report.metrics.generated_tokens is not None
                        )
                    )
                ):
                    status = "готов"
                elif run.error:
                    status = "ошибка" if step == run.stage else "пропуск"
                elif run.elapsed is None and step == run.stage:
                    status = "в работе"
                elif report and report.generation == "rag-qwen":
                    status = "готов"
            style = {"готов": GREEN, "в работе": CYAN, "ошибка": RED}.get(status, MUTED)
            text.append(
                {"готов": "✓ ", "в работе": "› ", "ошибка": "! ", "пропуск": "– "}.get(status, "· "), style
            )
            text.append(f"{step:<12}", MUTED)
            text.append(status + "\n", style)
        if run:
            duration = run.elapsed if run.elapsed is not None else perf_counter() - run.started
            text.append(f"\nЗапуск #{run.number} · {duration:.2f} с", CYAN)
            if report and report.sources:
                source = report.sources[0]
                text.append("\nИсточник  " + plain(source.title), VIOLET)
                text.append("\nВерсия    " + plain(source.version), MUTED)
        self.put("stages", text)

    def footer(self):
        if not self.query("#status"):
            return
        row = self.selected_row()
        action = "A Анализ" if self.selected else "Просмотр фактов"
        if row and self.snapshot and self.identity(row) in self.results:
            action = "A Повторить анализ"
        message = self.notice or action
        if self.current and not self.notice:
            run = self.current
            message = f"{run.message} · {perf_counter() - run.started:.1f} с"
            if not row or row.ref != run.key.ref:
                message += " · " + run.key.ref.label + " / " + (run.key.ref.container or "Pod")
        extra = (
            f" · фильтр {self.filters[self.origin]} · {len(self.visible_rows[self.origin])} совп."
            if self.filters[self.origin]
            else ""
        )
        self.put(
            "status",
            Text.assemble(
                ("▶ " + PANELS[self.panel] + "   ", GREEN),
                (
                    plain(row.ref.label) + (f" · {plain(row.ref.container)}" if row.ref.container else "")
                    if row
                    else "Пустой список",
                    BLUE,
                ),
                "    ",
                (plain(message), CYAN),
                extra,
            ),
        )
        hints = (
            "Enter применить   Esc отменить"
            if self.entry_mode
            else "Esc закрыть справку   ↑↓ прокрутка"
            if self.help_open
            else "↑↓ выбор  Enter детали  Tab панель  A анализ  Esc назад  /  :  [ ]  F  ?  Q"
            if self.size.width < 100
            else "↑↓ выбор  Enter детали  Tab панель  [ ] вкладки  A анализ  R обновить  Esc назад  / фильтр  : команды  F развернуть  ? помощь  Q выход"
        )
        if self.panel == "detail" and not self.entry_mode and not self.help_open:
            hints = "↑↓ PgUp/PgDn прокрутка  [ ] вкладки  A анализ  Esc к списку  F  ?  Q"
        elif 100 <= self.size.width < 155 and not self.entry_mode and not self.help_open:
            hints = "↑↓ выбор  Enter детали  Tab панель  [ ] вкладки  A анализ  R обновить  Esc назад  / фильтр  :  F  ?  Q"
        self.put("hints", hints)

    def action_refresh_snapshot(self):
        if self.current:
            self.notice = "Обновление доступно после завершения анализа."
            self.footer()
            return
        if self.refreshing or self.closing:
            return
        self.refreshing = True
        self.notice = "Чтение снимка…"
        self.footer()
        self.load_snapshot()

    @work(group="snapshot")
    async def load_snapshot(self):
        try:
            snap = await asyncio.to_thread(self.service.source)
        except (RuntimeError, OSError, LookupError, ValueError, ImportError) as exc:
            self.notice = (
                str(exc)
                if isinstance(exc, ReplayError)
                else "Источник недоступен. Проверьте выбранный источник и права чтения."
            )
            self.snapshot = None
            snap = None
        finally:
            self.refreshing = False
        self.snapshot = snap
        self.revision += 1
        self.results.clear()
        previous_anchor = self.event_anchor
        self.event_anchor = None
        self.catalog = resources(snap) if snap else {p: [] for p in LISTS}
        self.catalog["events"] = []
        if snap and self.origin == "events" and previous_anchor:
            self.event_anchor = next(
                (
                    r
                    for p in ("pods", "nodes", "incidents")
                    for r in self.catalog[p]
                    if r.ref == previous_anchor.ref
                ),
                None,
            )
            self.catalog["events"] = event_rows(snap, self.event_anchor)
        for p in LISTS:
            self.fill(p)
        if snap:
            self.notice = ""
        self.header()
        self.update_selection(reset=True)
        self.arrange()
        self.trace("source-loaded" if snap else "source-error")
        if self.closing:
            self.exit()

    def action_analyze(self):
        row = self.selected_row()
        if self.current:
            self.trace("busy-repeat")
            self.notice = "Анализ уже выполняется"
            self.footer()
            return
        if self.closing or self.refreshing or not row or row.ref.kind != "Pod":
            self.notice = "A доступна для выбранного Pod после чтения снимка."
            self.footer()
            return
        self.run_count += 1
        self.notice = ""
        self.tab_index = 0
        run = Run(self.run_count, self.identity(row))
        self.current = run
        if not getattr(self.service, "enrich", None):
            run.stage = "Отчёт"
        self.draw_detail(reset=True)
        self.footer()
        loop = asyncio.get_running_loop()

        def work_item():
            token = progress.set(lambda msg: loop.call_soon_threadsafe(self.show_phase, run, msg))
            try:
                return self.service.analyze(snap, row.ref.target())
            finally:
                progress.reset(token)

        snap = self.snapshot
        task = asyncio.create_task(asyncio.to_thread(work_item))
        task.add_done_callback(lambda done: self.finish(run, done))
        run.observer = self.observe(task)
        self.trace("start")

    @work(group="analysis", exit_on_error=False)
    async def observe(self, task):
        # Cancelling Textual's observer cannot stop an already running GPU call.
        await asyncio.shield(task)

    def on_worker_state_changed(self, event):
        run = self.current
        if run and event.worker is run.observer and event.state == WorkerState.CANCELLED:
            run.discarded = True
            self.trace("observer-cancelled")

    def show_phase(self, run, message):
        if self.current is not run or self.closing:
            return
        if message == "Проверка ответа…":
            run.stage = "Отчёт"
        elif any(v in message for v in ("E5", "базе знаний")):
            run.stage = "Поиск RAG"
        else:
            run.stage = "Генерация"
        run.message = plain(message)
        row = self.selected_row()
        if row and self.identity(row) == run.key:
            self.draw_detail()
        self.footer()

    def finish(self, run, task):
        if self.current is not run:
            return
        try:
            report = task.result()
            if (
                report.object != run.key.ref.target()
                or report.uid != run.key.ref.uid
                or report.snapshot_id != run.key.snapshot
            ):
                raise ValueError("report identity")
            run.report = report
            if report.ml_error:
                run.error = report.ml_error.message
            if report.metrics and report.metrics.inference_device:
                self.ml_resident = True
        except asyncio.CancelledError:
            run.discarded = True
        except Exception:  # noqa: BLE001 — adapter failures must release ownership and redact payloads.
            run.error = "Анализ завершился ошибкой. Факты доступны, A — повторить."
        finally:
            run.elapsed = perf_counter() - run.started
            self.current = None
        if run.observer and run.observer.is_cancelled:
            run.discarded = True
        if run.discarded:
            run.error = "Анализ отменён."
        if self.snapshot and self.revision == run.key.revision:
            if run.discarded:
                run.report = None
            self.results[run.key] = run
        if self.closing:
            self.exit()
            return
        if not self.is_running:
            return
        row = self.selected_row()
        self.notice = ""
        if row and self.identity(row) == run.key:
            self.draw_detail(reset=False)
        self.header()
        self.footer()
        self.trace("finish")

    def tick_analysis(self):
        if self.current and not self.closing:
            row = self.selected_row()
            if row and self.identity(row) == self.current.key:
                self.draw_stages(self.current)
            self.footer()

    def action_safe_quit(self):
        if self.current or self.refreshing:
            self.closing = True
            self.notice = "Выход после завершения текущей операции…"
            self.footer()
            return
        self.exit()
