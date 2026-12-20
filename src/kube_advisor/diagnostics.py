"""Чистые обработчики фактического состояния. Команды предназначены для оператора."""

import re
from collections.abc import Callable
from shlex import quote

from .models import LIVE, Container, Event, Fact, Node, NodeReport, Pod, Report, Resource, Snapshot, Target


class MissingResource(LookupError):
    pass


class PartialSnapshot(RuntimeError):
    pass


def linked_events(snapshot: Snapshot, resource: Resource) -> list[Event]:
    if not resource.uid:
        return []
    kind = "Pod" if isinstance(resource, Pod) else "Node"
    namespace = getattr(resource, "namespace", None)
    return [
        event
        for event in snapshot.events
        if event.kind == kind
        and event.namespace == namespace
        and event.target == resource.name
        and event.uid == resource.uid
    ]


def container_events(pod: Pod, c: Container, events: list[Event]) -> list[Event]:
    paths = {f"spec.{group}{{{c.name}}}" for group in ("containers", "initContainers", "ephemeralContainers")}
    unique_image = c.image and sum(other.image == c.image for other in pod.containers) == 1
    matches = []
    for event in events:
        if event.path:
            if event.path in paths:
                matches.append(event)
        elif len(pod.containers) == 1 or unique_image and f'"{c.image}"' in (event.message or ""):
            matches.append(event)
    return matches


def kubectl(snap: Snapshot) -> str:
    if snap.mode == LIVE:
        return f"kubectl --context={quote(snap.cluster_id)}"
    return "kubectl"


def problem(c: Container) -> bool:
    return (
        c.state == "waiting"
        or c.state == "terminated"
        and c.reason != "Completed"
        or c.state == "running"
        and c.ready is False
    )


def node_summary(node: Node) -> str:
    ready = {"True": "Ready", "False": "NotReady", "Unknown": "Ready=Unknown"}
    return " · ".join(
        filter(
            None,
            [node.name, ready.get(node.ready, "Ready не указан"), node.reason, node.message, node.heartbeat],
        )
    )


def diagnose_node(snap: Snapshot, name: str) -> NodeReport:
    node = next((n for n in snap.nodes if n.name == name), None)
    if node is None:
        if "nodes" in snap.errors:
            raise PartialSnapshot("Список Node неполон.")
        raise MissingResource("Node отсутствует в снимке.")
    missing = [f"{key} — {msg}" for key, msg in snap.errors.items()]
    if node.ready is None:
        missing.append("Условие Ready отсутствует.")
    return NodeReport(
        snapshot_id=snap.snapshot_id,
        observed_at=snap.observed_at,
        mode=snap.mode,
        replay_source=snap.replay_source,
        node=node,
        status=node_summary(node),
        events=linked_events(snap, node),
        commands=[f"{kubectl(snap)} describe node {node.name}"],
        missing=missing,
    )


def cluster_summary(snap: Snapshot) -> dict[str, int]:
    pods = {
        (p.namespace, p.name, p.uid)
        for p in snap.pods
        if p.phase == "Failed"
        or p.ready == "False"
        and p.phase != "Succeeded"
        or any(problem(c) for c in p.containers)
    }
    nodes = {(n.name, n.uid) for n in snap.nodes if n.ready in ("Unknown", "False")}
    return {
        "pods": len(pods),
        "nodes": len(nodes),
        "affected": len(pods) + len(nodes),
        "warning_events": sum(e.type == "Warning" for e in snap.events),
    }


_IMAGE_REFERENCE = re.compile(r"""\bimage\s+["']([^"']+)["']""", re.IGNORECASE)


def current_image_message(message: str, image: str | None) -> bool:
    references = _IMAGE_REFERENCE.findall(message)
    return not references or all(ref == image for ref in references)


def inspect_container(report: Report, c: Container, events: list[Event]) -> None:
    current = c.model_dump(exclude_none=True, exclude={"name"})
    for key, value in current.items():
        report.observations.append(Fact(container=c.name, source=f"Pod/container.{key}", value=str(value)))
    messages = [c.message or "", *(event.message or "" for event in events)]
    label = f"{c.name} — "
    if c.reason in ("ImagePullBackOff", "ErrImagePull"):
        if any("manifest unknown" in msg.lower() and current_image_message(msg, c.image) for msg in messages):
            report.hypotheses.append(label + "вероятно, отсутствует тег или неверно указан путь к образу.")
            report.recommendations.append(label + "сверьте имя репозитория и тег с опубликованным образом.")
        else:
            report.missing.append(
                label + "точная причина ошибки загрузки образа неизвестна. Нужен ответ registry."
            )
    elif c.reason == "CrashLoopBackOff":
        report.hypotheses.append(label + "контейнер повторно завершается после запуска.")
        report.recommendations.append(label + "сопоставьте причину предыдущего завершения с логами.")
    if c.previous_reason == "OOMKilled" or c.reason == "OOMKilled":
        report.recommendations.append(label + "сверьте лимит памяти и потребление в момент завершения.")
    if c.state is None:
        report.missing.append(label + "нет состояния контейнера.")


def diagnostic_commands(snapshot: Snapshot, pod: Pod, containers: list[Container]) -> list[str]:
    """Construct only read-only commands from validated resource names; never parse model text."""
    prefix = kubectl(snapshot)
    selector = f"involvedObject.kind=Pod,involvedObject.name={pod.name}"
    if pod.uid and re.fullmatch("[a-zA-Z0-9-]+", pod.uid):
        selector += f",involvedObject.uid={pod.uid}"
    commands = [
        f"{prefix} describe pod -n {pod.namespace} {pod.name}",
        f"{prefix} get events -n {pod.namespace} --field-selector {selector}",
    ]
    for c in containers:
        if (c.restarts or 0) > 0 or c.previous_reason or c.previous_exit_code is not None:
            commands.append(f"{prefix} logs -n {pod.namespace} {pod.name} -c {c.name} --previous")
    return commands


def diagnose(snapshot: Snapshot, target: Target) -> Report:
    pod = next((p for p in snapshot.pods if (p.namespace, p.name) == (target.namespace, target.name)), None)
    if pod is None:
        if "pods" in snapshot.errors:
            raise PartialSnapshot("Список Pod неполон.")
        raise MissingResource("Pod отсутствует в снимке.")
    selected = [c for c in pod.containers if target.container is None or target.container == c.name]
    if target.container and not selected:
        raise MissingResource("Контейнер отсутствует в снимке.")
    report = Report(
        snapshot_id=snapshot.snapshot_id,
        observed_at=snapshot.observed_at,
        mode=snapshot.mode,
        replay_source=snapshot.replay_source,
        object=target,
        uid=pod.uid,
    )
    report.missing.extend(f"{key} — {msg}" for key, msg in snapshot.errors.items())
    for key, value in (("status.phase", pod.phase), ("status.conditions[Ready]", pod.ready)):
        if value:
            report.observations.append(Fact(source=f"Pod/{key}", value=value))
    report.commands = diagnostic_commands(snapshot, pod, selected)
    if not pod.uid:
        report.missing.append("UID Pod отсутствует. Принадлежность событий подтвердить нельзя.")
    events = linked_events(snapshot, pod)
    if target.container:
        events = container_events(pod, selected[0], events)
    for event in events:
        value = " · ".join(filter(None, [event.reason, event.message]))
        if value:
            owners = [c.name for c in selected if container_events(pod, c, [event])]
            report.observations.append(
                Fact(
                    source=f"Event/{event.name or '—'}",
                    value=value,
                    container=owners[0] if len(owners) == 1 else None,
                )
            )
    for c in selected:
        inspect_container(report, c, container_events(pod, c, events))
    if not selected:
        report.missing.append("Нет сведений о контейнерах Pod.")
    return report


class Diagnostics:
    def __init__(self, source: Callable[[], Snapshot], enrich: Callable | None = None):
        self.source = source
        self.enrich = enrich

    def analyze(self, snapshot: Snapshot, target: Target) -> Report:
        report = diagnose(snapshot, target)
        if self.enrich:
            self.enrich(snapshot, report)
        return report
