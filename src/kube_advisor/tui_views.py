"""Read-only presentation of normalized resources. All external strings stay literal."""

import re
from dataclasses import dataclass

from rich.text import Text

from .diagnostics import container_events, linked_events, problem
from .models import LIVE, Container, Event, Node, Pod, Report, Snapshot, Target
from .snapshot import excerpt

CYAN = "#6DE1E6"
GREEN = "#74E0B3"
AMBER = "#FFCA80"
RED = "#FF879E"
VIOLET = "#BFAFFF"
BLUE = "#91BBFF"
MUTED = "#A2B1CA"
WHITE = "#E3EBF8"
TABS = ("Сводка", "Факты", "Qwen", "Команды", "Источники", "Метрики")
PANELS = {
    "pods": "Pods",
    "nodes": "Nodes",
    "events": "Events",
    "detail": "Диагностика",
    "incidents": "Инциденты",
}


def plain(value) -> str:
    return excerpt(str(value), max(1, len(str(value)))) if value not in (None, "") else "—"


def elide(value, width):
    if len(value) <= width:
        return value
    tail = max(4, width // 3)
    return value[: max(1, width - tail - 1)] + "…" + value[-tail:]


@dataclass(frozen=True)
class Ref:
    kind: str
    namespace: str
    name: str
    uid: str | None
    container: str | None = None

    @property
    def label(self):
        return (f"{self.namespace}/" if self.namespace else "") + self.name

    def target(self):
        return Target(namespace=self.namespace, name=self.name, container=self.container)


@dataclass
class Row:
    ref: Ref
    resource: Pod | Node | Event
    state: str
    risk: bool
    container: Container | None = None

    def matches(self, query):
        fields = (
            self.ref.label,
            self.ref.container,
            self.state,
            getattr(self.resource, "reason", None),
            getattr(self.resource, "message", None),
        )
        return query.casefold() in " ".join(str(x) for x in fields if x).casefold()

    def prompt(self, panel, width):
        r = self.ref
        color = RED if self.state in ("CrashLoopBackOff", "Ready=False") else AMBER if self.risk else GREEN
        if panel == "incidents":
            return Text.assemble(
                ("! " + plain(self.state), "bold " + color),
                "\n  ",
                (plain(r.label), ""),
                (" · " + plain(r.container), MUTED) if r.container else "",
            )
        if r.kind == "Node":
            return Text.assemble(
                (elide(plain(r.name), max(10, width - 18)), WHITE), "   ", (self.state, color)
            )
        if r.kind == "Event":
            return Text.assemble(
                (plain(self.resource.type), "bold " + color),
                " / ",
                (plain(self.state), color),
                "\n",
                plain(r.name) + (" · " + plain(self.resource.timestamp) if self.resource.timestamp else ""),
            )
        return Text.assemble(
            (elide(plain(r.label), max(15, width - 4)), WHITE),
            "\n  ",
            (plain(r.container), MUTED),
            "  ",
            (plain(self.state), color),
            ("  ↻ " + plain(self.container.restarts if self.container else None), MUTED),
        )


def resources(snap: Snapshot):
    pods = []
    for p in snap.pods:
        for c in p.containers or [None]:
            state = (c.reason or c.state) if c else p.phase
            pods.append(
                Row(
                    Ref("Pod", p.namespace, p.name, p.uid, c.name if c else None),
                    p,
                    state or "—",
                    problem(c) if c else p.phase == "Failed",
                    c,
                )
            )
    pods.sort(key=lambda r: (not r.risk, r.ref.namespace, r.ref.name, r.ref.container or ""))
    nodes = [
        Row(Ref("Node", "", n.name, n.uid), n, "Ready=" + plain(n.ready), n.ready in ("False", "Unknown"))
        for n in snap.nodes
    ]
    incidents = [r for r in [*pods, *nodes] if r.risk]
    for p in snap.pods:
        if p.phase == "Failed" or (p.ready == "False" and p.phase != "Succeeded"):
            linked = [r for r in pods if r.resource is p]
            if linked and not any(r.risk for r in linked):
                incidents.append(
                    Row(
                        Ref("Pod", p.namespace, p.name, p.uid),
                        p,
                        p.phase if p.phase == "Failed" else "Ready=False",
                        True,
                    )
                )
    return {"pods": pods, "nodes": nodes, "incidents": incidents}


def event_rows(snap, row):
    if row is None or row.ref.kind == "Event" or not row.ref.uid:
        return []
    events = linked_events(snap, row.resource)
    if row.container:
        events = container_events(row.resource, row.container, events)
    return [
        Row(
            Ref("Event", e.namespace or "", e.name or e.reason or "Event", e.uid, row.ref.container),
            e,
            e.reason or "—",
            e.type == "Warning",
        )
        for e in events
    ]


def heading(text, title, color=BLUE):
    if text.plain:
        text.append("\n\n")
    text.append(title, "bold " + color)
    text.append("\n")


def response_text(value):
    if plain(value) == "[скрыто]":
        return "[скрыто]"
    return "\n".join(
        re.sub(r"\*\*(.+?)\*\*", r"\1", plain(line)) if line else "" for line in value.splitlines()
    )


def facts(report):
    return [(i, f) for i, f in enumerate(report.observations, 1)]


def fact_line(text, i, f):
    text.append(f"[OBS-{i}] ", VIOLET)
    text.append(plain(f.source), "bold")
    text.append("  " + plain(f.value))


def band(text, title, lines, width, color, background):
    """Use a literal text band. Long values wrap in the report viewport."""
    if text.plain:
        text.append("\n\n")
    for i, value in enumerate([title, *lines]):
        line = Text("▏ " + value, ("bold " + color if i == 0 else WHITE) + " on " + background)
        line.pad_right(max(0, width - line.cell_len))
        if i:
            text.append("\n")
        text.append(line)


def report_body(report: Report, row: Row, tab: str, finished: bool, width: int = 0) -> Text:
    text = Text()
    c = row.container
    if tab == "Факты":
        for i, f in facts(report):
            if text.plain:
                text.append("\n\n")
            fact_line(text, i, f)
        if report.missing:
            heading(text, "Недостающие данные", AMBER)
            text.append("\n".join(map(plain, report.missing)))
    elif tab == "Qwen":
        heading(text, "Гипотеза Qwen", VIOLET)
        text.append(
            response_text(report.response)
            if report.response
            else (plain(report.ml_error.message) if report.ml_error else "Ответ модели отсутствует.")
        )
        heading(text, "Вывод правил")
        text.append("\n".join(map(plain, report.hypotheses)) or "Причина пока неизвестна.")
        if report.missing:
            heading(text, "Неопределённость", AMBER)
            text.append("\n".join(map(plain, report.missing)))
    elif tab == "Команды":
        heading(
            text, "Проверки оператора" if report.mode == LIVE else "Примеры для снимка · только чтение", GREEN
        )
        text.append("\n\n".join(plain(s) for s in report.commands))
    elif tab == "Источники":
        for i, d in enumerate(report.sources, 1):
            heading(text, f"[DOC-{i}] {plain(d.title)}", VIOLET)
            text.append(
                f"Версия {plain(d.version)}  ·  фрагмент {d.chunk_index}  ·  similarity {d.similarity:.4f}\n"
            )
            text.append(plain(d.content) + "\n\n")
            text.append(plain(d.source_url), CYAN)
        if not report.sources:
            text.append("Нет полученных фрагментов документации.")
    elif tab == "Метрики":
        from .models import MLMetrics

        for key in MLMetrics.model_fields:
            value = getattr(report.metrics, key, None)
            text.append(key.ljust(24), MUTED)
            text.append((f"{value:.4f}" if isinstance(value, float) else plain(value)) + "\n", GREEN)
    else:
        band(
            text,
            ("!  " if row.risk else "•  ") + plain(row.state),
            [plain(c.name) + " · " + plain(c.image) + " · " + plain(c.state)] if c else [],
            width,
            RED if row.risk else GREEN,
            "#302131" if row.risk else "#17322F",
        )
        heading(text, "Факты из снимка")
        prioritized = sorted(
            facts(report),
            key=lambda item: (
                0
                if item[1].source.startswith("Event/")
                else 1
                if item[1].source.endswith(("previous_reason", "previous_exit_code", "reason"))
                else 2
            ),
        )
        for i, f in prioritized[:3]:
            fact_line(text, i, f)
            text.append("\n")
        basis = ""
        if report.response:
            hypothesis, _, basis = response_text(report.response).partition("\nДокументация: ")
            heading(text, "Гипотеза Qwen", VIOLET)
            text.append(hypothesis[:480])
        checks = [plain(s) for s in report.recommendations[:2]] or [
            "Проверьте факты и события объекта."
            if row.risk
            else "Текущих признаков сбоя в выбранной строке нет."
        ]
        band(text, "Что проверить", checks, width, GREEN, "#163133")
        heading(text, "Вывод правил")
        text.append(
            "\n".join(map(plain, report.hypotheses))
            or ("Причина пока неизвестна." if row.risk else "Объект не отмечен как проблемный.")
        )
        missing = [item for item in report.missing if not report.ml_error or item != report.ml_error.message]
        if missing:
            text.append("\n" + plain(missing[0]), AMBER)
        if report.ml_error:
            heading(text, "Ошибка ML · " + report.ml_error.code, RED)
            text.append(plain(report.ml_error.message))
        heading(text, "Команды проверки" + (" · примеры для снимка" if report.mode != LIVE else ""))
        for s in report.commands[:2]:
            text.append("$ ", GREEN)
            text.append(plain(s) + "\n")
        if basis:
            heading(text, "Основание из документации", VIOLET)
            text.append(basis[:360])
        if report.sources:
            heading(text, "Источники RAG", VIOLET)
            for i, d in enumerate(report.sources, 1):
                text.append(
                    f"[DOC-{i}] {plain(d.title)} · фрагмент {d.chunk_index} · similarity {d.similarity:.4f}\n"
                )
        if not finished:
            text.append("\nA — запустить анализ выбранного объекта.", MUTED)
    return text


def object_body(row):
    if row is None:
        return Text("В этой выборке нет объектов.")
    text = Text()
    heading(text, "Факты из снимка")
    for k, v in row.resource.model_dump(exclude_none=True).items():
        text.append(k + "   ", MUTED)
        text.append(plain(v) + "\n")
    text.append("\nA недоступна для " + row.ref.kind + ".", AMBER)
    if row.ref.kind == "Event":
        text.append(" Enter в деталях — связанный ресурс.")
    return text
