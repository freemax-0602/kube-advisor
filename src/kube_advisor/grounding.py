"""Resolve model selections exclusively against the evidence sent in this request."""

import json
import re
import unicodedata
from typing import NoReturn

from pydantic import BaseModel, ConfigDict, Field, PositiveInt, ValidationError

from .diagnostics import container_events, linked_events
from .ml_errors import MLFailure
from .models import Document, Fact, Snapshot, Target, ValidationCode
from .snapshot import excerpt

# Keep the Stage 5 restrictions for externally supplied prose and for published quotations.
FORBIDDEN = re.compile(
    r"(?:[a-z][a-z0-9+.-]*://|www\.|\]\s*\(|\b[\w-]+\.(?:[^\W\d_]{2,63}|xn--[\w-]+)\b|"
    r"\b(?:\d{1,3}\.){3}\d{1,3}\b|(?:mailto|file|data|javascript):|(?:^|\s)//|https?:|\x60{3}|\bkubectl\b)",
    re.IGNORECASE,
)
MARKER = re.compile(r"\[(?:DOC|OBS)\b|\b(?:DOC|OBS)(?:[-\s#]|\d)", re.IGNORECASE)
MARKDOWN = re.compile(
    r"\x60|\*\*|__|\*[^*]+\*|(?<!\w)_[^_]+_(?!\w)|~~|(?:^|\n)\s*(?:#{1,6}\s|[-*+]\s|>\s)|!\["
)
WORD = re.compile(r"[^\W\d_]{2,}")
QUOTES = {'"': '"', "'": "'", "«": "»", "“": "”"}


def reject(reason: ValidationCode) -> NoReturn:
    raise MLFailure("validation", detail_code=reason) from None


class Selection(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    hypothesis: str
    observation_ids: list[PositiveInt] = Field(max_length=32)
    document_id: PositiveInt
    passage_id: PositiveInt


# Position within the outer tuple is document_id - 1; passage IDs restart at 1 for each document.
Passages = tuple[tuple[str, ...], ...]


def safe_text(text: str) -> bool:
    normalized = unicodedata.normalize("NFKC", text)
    return (
        "[скрыто]" not in normalized
        and excerpt(normalized, len(normalized)) == normalized
        and not FORBIDDEN.search(normalized)
    )


def citation_passages(sources: list[Document]) -> Passages:
    """Keep exact, displayable substrings of retrieved chunks; never modify their storage."""
    catalog = []
    for doc in sources:
        remaining = min(1800, 3200 // len(sources))
        options = []
        for segment in re.split(r"(?<=[.!?])\s+|[\r\n]+", doc.content):
            sentence = segment.strip()
            if not WORD.search(sentence) or not safe_text(sentence) or MARKER.search(sentence):
                continue
            if len(sentence) > remaining:
                # Prefer complete sentences. For a long first sentence use an exact word-boundary excerpt.
                if options:
                    continue
                cut = sentence.rfind(" ", 0, remaining + 1)
                if cut <= 0:
                    continue
                sentence = sentence[:cut]
            options.append(sentence)
            remaining -= len(sentence)
            if len(options) == 6 or remaining < 2:
                break
        catalog.append(tuple(options))
    return tuple(catalog)


def unique_fields(pairs: list[tuple]) -> dict:
    obj = dict(pairs)
    if len(pairs) != len(obj):
        reject("invalid_schema")
    return obj


def unquote(text: str) -> str:
    if len(text) >= 2 and QUOTES.get(text[0]) == text[-1]:
        return text[1:-1].strip()
    return text


def legacy_selection(obj: dict, passages: Passages) -> dict:
    """Map an older adapter's exact quotation to the same catalogue as numeric selections."""
    hypothesis, basis = obj["hypothesis"], obj["basis"]
    if not isinstance(hypothesis, str) or not isinstance(basis, str):
        reject("invalid_schema")
    refs = re.findall(r"\[OBS-([1-9][0-9]*)\]", hypothesis)
    if not refs:
        reject("missing_observation_reference")
    claim = re.sub(r"\[OBS-[1-9][0-9]*\]", "", hypothesis).strip()
    # Tolerate punctuation around a reference and a pair of quotes around the whole basis or passage.
    basis = unquote(basis.strip().rstrip(".,;:!?").rstrip())
    match = re.fullmatch(r"(.+?)\s*\[DOC-([1-9][0-9]*)\][.,;:!?]?", basis, flags=re.DOTALL)
    if not match:
        reject("invalid_document_reference_format")
    quote = unquote(match[1].strip())
    if MARKER.search(claim) or MARKER.search(quote):
        reject("unexpected_reference_marker")
    if not safe_text(quote):
        reject("forbidden_content")
    # IDs larger than any issued catalogue cannot designate a valid entry.
    doc_id = bounded_id(match[2], len(passages), "unknown_document")
    available = passages[doc_id - 1]
    if quote not in available:
        reject("quote_mismatch")
    return {
        "hypothesis": claim,
        "observation_ids": [bounded_id(i, 32, "unknown_observation") for i in refs],
        "document_id": doc_id,
        "passage_id": available.index(quote) + 1,
    }


def bounded_id(digits: str, maximum: int, reason: ValidationCode) -> int:
    if len(digits) > len(str(maximum)):
        reject(reason)
    value = int(digits)
    if value > maximum:
        reject(reason)
    return value


def parse_selection(raw: str, passages: Passages) -> Selection:
    if not isinstance(raw, str):
        reject("invalid_schema")
    if not raw.strip():
        reject("empty_response")
    if len(raw) > 5000:
        reject("invalid_schema")
    if raw.lstrip().startswith("\x60\x60\x60"):
        reject("forbidden_content")
    try:
        obj = json.loads(raw, object_pairs_hook=unique_fields)
    except (ValueError, RecursionError):
        reject("invalid_json")
    if not isinstance(obj, dict):
        reject("invalid_schema")
    if set(obj) == {"hypothesis", "basis"}:
        obj = legacy_selection(obj, passages)
    if "observation_ids" not in obj or obj["observation_ids"] == []:
        reject("missing_observation_reference")
    if "document_id" not in obj or "passage_id" not in obj:
        reject("invalid_document_reference_format")
    try:
        selection = Selection.model_validate(obj)
    except ValidationError:
        # Pydantic errors contain input values. Expose only the public reason.
        selection = None
    if selection is None:
        reject("invalid_schema")
    if len(set(selection.observation_ids)) != len(selection.observation_ids):
        reject("invalid_schema")
    return selection


def mentions(label: str, claim: str) -> bool:
    return bool(re.search(r"(?<![\w./-])" + re.escape(label) + r"(?![\w-]|\.\w)", claim, re.IGNORECASE))


def check_target(claim: str, facts: list[Fact], snapshot: Snapshot, target: Target) -> None:
    pod = next((p for p in snapshot.pods if (p.namespace, p.name) == (target.namespace, target.name)), None)
    if not pod:
        reject("cross_target_reference")
    containers = {c.name for c in pod.containers}
    named = {name for name in containers if mentions(name, claim)}
    pod_names = {p.name for p in snapshot.pods}
    namespaces = {p.namespace for p in snapshot.pods}
    # Parse only Kubernetes-shaped paths anchored by a known resource or an explicit resource label.
    label = r"[a-z0-9](?:[-a-z0-9.]*[a-z0-9])?"
    for match in re.finditer(rf"(?<![\w./-])({label})/({label})(?:/({label}))?(?![\w/-]|\.\w)", claim):
        first, second, third = match.groups()
        pod_label = re.search(r"(?i:\bpod)\s*[:=]?\s+[«'\"]?$", claim[: match.start()])
        if first in namespaces or third or second in pod_names or pod_label:
            if (first, second) != (pod.namespace, pod.name):
                reject("cross_target_reference")
            if third:
                named.add(third)
        elif first in pod_names:
            if first != pod.name:
                reject("cross_target_reference")
            named.add(second)
    for ns in re.findall(
        rf"(?i:\bnamespace|пространств\w*\s+им[её]н)\b(?:\s*[:=]\s*|\s+)[«'\"]?({label})\b", claim
    ):
        if ns != pod.namespace:
            reject("cross_target_reference")
    for kind, name in re.findall(
        rf"(?i:\b(контейнер\w*|container|pod))\b(?:\s*[:=]\s*|\s+)[«'\"]?({label})(?![\w/-]|\.\w)", claim
    ):
        if name in {"is", "was", "may", "has", "in", "with"}:
            continue
        if kind.casefold() == "pod":
            if name != pod.name:
                reject("cross_target_reference")
        else:
            named.add(name)
    if named - containers:
        reject("cross_target_reference")
    if len(named) > 1:
        reject("cross_target_reference")
    if target.container and named - {target.container}:
        reject("cross_target_reference")
    scope = target.container or next(iter(named), None)
    known_events = {e.name for e in snapshot.events if e.name}
    event_names = {name for name in known_events if mentions(name, claim)}
    event_names.update(
        re.findall(
            rf"(?i:\bevent/|\b(?:event|событие|события|событии)\s+[«'\"]?)({label})(?![\w/-]|\.\w)", claim
        )
    )
    if event_names - known_events:
        reject("unsupported_claim")
    if event_names:
        events = linked_events(snapshot, pod)
        if scope:
            container = next((c for c in pod.containers if c.name == scope), None)
            events = container_events(pod, container, events) if container else []
        if event_names - {e.name for e in events}:
            reject("cross_target_reference")
        if any("Event/" + name not in {f.source for f in facts} for name in event_names):
            reject("unsupported_claim")
    if scope:
        for fact in facts:
            if fact.container and fact.container != scope:
                reject("cross_target_reference")
            if not fact.container and fact.source.startswith("Event/"):
                reject("cross_target_reference")


def check_claim(claim: str, facts: list[Fact], snapshot: Snapshot | None, target: Target | None) -> None:
    if snapshot is not None and target is not None:
        check_target(claim, facts, snapshot, target)
    cited = " ".join(f.source + " " + f.value[:512] for f in facts).casefold()
    if re.search(
        r"документаци|согласно документ|documentation|according to (?:the )?docs?", claim, re.IGNORECASE
    ):
        reject("unsupported_claim")
    leak = r"утечк\w*\s+памяти|memory leak"
    if re.search(leak, claim, re.IGNORECASE) and not re.search(leak, cited):
        reject("unsupported_claim")
    if re.search(r"\bOOMKilled\b", claim, re.IGNORECASE) and not any(
        f.source in ("Pod/container.previous_reason", "Pod/container.reason") and f.value == "OOMKilled"
        for f in facts
    ):
        reject("unsupported_claim")
    codes = re.findall(
        r"(?:код(?:ом)?(?:\s+(?:предыдущего|завершения|выхода)){0,3}|exit[_ ]?code)\s*[:=]?\s*(\d+)\b",
        claim,
        re.IGNORECASE,
    )
    if set(codes) - {f.value for f in facts if f.source == "Pod/container.previous_exit_code"}:
        reject("unsupported_claim")
    for anchor in re.findall(
        r"manifest unknown|OOMKilled|ImagePullBackOff|ErrImagePull|CrashLoopBackOff|\b\d+\b",
        claim,
        re.IGNORECASE,
    ):
        if not re.search(r"(?<!\w)" + re.escape(anchor.casefold()) + r"(?!\w)", cited):
            reject("unsupported_claim")


def validate_response(
    raw: str,
    passages: Passages,
    observations: list[Fact],
    *,
    snapshot: Snapshot | None = None,
    target: Target | None = None,
    insufficient_data: bool = False,
) -> str:
    answer = parse_selection(raw, passages)
    claim = unicodedata.normalize("NFKC", answer.hypothesis).strip()
    if not claim:
        reject("empty_response")
    if MARKER.search(claim):
        reject("unexpected_reference_marker")
    if any(not ch.isprintable() and ch not in "\r\n" for ch in claim):
        reject("forbidden_content")
    if MARKDOWN.search(claim):
        reject("forbidden_content")
    # Paragraphs are permitted as plain prose; controls and markup are not.
    claim = " ".join(claim.splitlines())
    if not safe_text(claim):
        reject("forbidden_content")
    if not WORD.search(claim):
        reject("unsupported_claim")
    if max(answer.observation_ids) > len(observations):
        reject("unknown_observation")
    if answer.document_id > len(passages):
        reject("unknown_document")
    options = passages[answer.document_id - 1]
    if answer.passage_id > len(options):
        reject("quote_mismatch")
    facts = [observations[i - 1] for i in answer.observation_ids]
    check_claim(claim, facts, snapshot, target)
    if insufficient_data and not re.search(
        r"неизвестн|неясн|недостаточ|недоста[её]т|не установлена|не определена|данных мало",
        claim,
        re.IGNORECASE,
    ):
        reject("unsupported_claim")
    references = " ".join(f"[OBS-{i}]" for i in answer.observation_ids)
    quote = options[answer.passage_id - 1]
    return f"{claim} {references}\nДокументация: {quote} [DOC-{answer.document_id}]"
