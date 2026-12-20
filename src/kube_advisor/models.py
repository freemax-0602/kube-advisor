"""Публичные контракты снимка и диагностики."""

from datetime import UTC
from typing import Annotated, Literal
from uuid import uuid4

from pydantic import AfterValidator, AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints

DEMO = "DEMO · тестовые данные · без LLM"
LIVE = "LIVE · Kubernetes API"
REPLAY = "REPLAY · сохранённый снимок"
Mode = Literal["REPLAY · сохранённый снимок", "DEMO · тестовые данные · без LLM", "LIVE · Kubernetes API"]
Timestamp = Annotated[AwareDatetime, AfterValidator(lambda value: value.astimezone(UTC))]
Name = Annotated[
    str,
    StringConstraints(
        pattern=r"^[a-z0-9]([-a-z0-9]*[a-z0-9])?(\.[a-z0-9]([-a-z0-9]*[a-z0-9])?)*$", max_length=253
    ),
]
Label = Annotated[str, StringConstraints(pattern=r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?$", max_length=63)]


class Target(BaseModel):
    model_config = ConfigDict(extra="forbid")
    namespace: Label
    name: Name
    container: Label | None = None


class Container(BaseModel):
    name: Label
    image: str | None = None
    state: str | None = None
    reason: str | None = None
    message: str | None = None
    ready: bool | None = None
    restarts: int | None = Field(default=None, ge=0)
    previous_reason: str | None = None
    previous_exit_code: int | None = None


class Resource(BaseModel):
    name: Name
    uid: str | None = None


class Pod(Resource):
    namespace: Label
    phase: str | None = None
    ready: str | None = None
    containers: list[Container]


class Event(BaseModel):
    timestamp: str | None = None
    name: str | None = None
    kind: str
    namespace: str | None
    target: str
    uid: str | None
    path: str | None
    reason: str | None
    message: str | None
    type: str | None


class Node(Resource):
    ready: str | None
    reason: str | None
    message: str | None
    heartbeat: str | None


class Snapshot(BaseModel):
    schema_version: Literal["1"] = "1"
    snapshot_id: str = Field(default_factory=lambda: str(uuid4()))
    observed_at: Timestamp
    cluster_id: str
    mode: Mode
    replay_source: str | None = Field(default=None, max_length=140)
    pods: list[Pod]
    events: list[Event]
    nodes: list[Node]
    errors: dict[str, str]


class Fact(BaseModel):
    source: str
    value: str
    container: str | None = None


class Document(BaseModel):
    version: str | None = None
    title: str
    source_url: str
    chunk_index: int
    content: str
    similarity: float = Field(allow_inf_nan=False)


class MLMetrics(BaseModel):
    model_cache_hit: bool | None = None
    embedding_cache_hit: bool | None = None
    embedding_load_time_sec: float | None = None
    inference_device: str | None = None
    embedding_device: str | None = None
    input_tokens: int | None = None
    generated_tokens: int | None = None
    total_tokens: int | None = None
    model_load_time_sec: float | None = None
    retrieval_time_sec: float | None = None
    generation_time_sec: float | None = None
    pipeline_time_sec: float | None = None
    tokens_per_second: float | None = None
    peak_vram_gib: float | None = None
    extra_vram_mib: float | None = None
    ended_with_eos: bool | None = None
    truncated: bool | None = None


ValidationCode = Literal[
    "invalid_json",
    "invalid_schema",
    "empty_response",
    "forbidden_content",
    "missing_observation_reference",
    "invalid_document_reference_format",
    "unexpected_reference_marker",
    "unknown_observation",
    "unknown_document",
    "quote_mismatch",
    "unsupported_claim",
    "cross_target_reference",
]


class MLIssue(BaseModel):
    code: str
    message: str
    detail_code: ValidationCode | None = None


class Report(BaseModel):
    schema_version: Literal["1"] = "1"
    snapshot_id: str
    observed_at: Timestamp
    mode: Mode
    replay_source: str | None = Field(default=None, max_length=140)
    object: Target
    uid: str | None
    generation: str = "rules"
    model: str | None = None
    observations: list[Fact] = Field(default_factory=list)
    hypotheses: list[str] = Field(default_factory=list)
    missing: list[str] = Field(default_factory=list)
    commands: list[str] = Field(default_factory=list)
    recommendations: list[str] = Field(default_factory=list)
    sources: list[Document] = Field(default_factory=list)
    response_kind: Literal["hypothesis"] | None = None
    response: str | None = None
    ml_error: MLIssue | None = None
    metrics: MLMetrics | None = None


class NodeReport(BaseModel):
    snapshot_id: str
    observed_at: Timestamp
    mode: Mode
    replay_source: str | None = Field(default=None, max_length=140)
    generation: str = "rules"
    node: Node
    status: str
    events: list[Event]
    commands: list[str]
    missing: list[str]
