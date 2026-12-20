"""Предлагаемый контракт Pilot для существующей топологии audit.requests."""

from collections.abc import Callable
from typing import Annotated, Any, Literal, Protocol
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .models import Report, Target

EXCHANGE = "audit.requests.exchange"
ROUTING_KEY = "audit.requests"


class AuditRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    schema_version: Literal["1"]
    request_id: UUID = Field(default_factory=uuid4)
    snapshot_id: Annotated[str, Field(min_length=1, max_length=128)]
    target: Target


class InvalidDelivery(ValueError):
    pass


def publish(channel: Any, request: AuditRequest) -> None:
    """Открытый BlockingChannel передаёт вызывающая сторона. Ошибка confirm видна издателю."""
    from pika import BasicProperties

    channel.confirm_delivery()
    channel.basic_publish(
        exchange=EXCHANGE,
        routing_key=ROUTING_KEY,
        mandatory=True,
        body=request.model_dump_json().encode("utf-8"),
        properties=BasicProperties(
            content_type="application/json",
            delivery_mode=2,
            message_id=str(request.request_id),
            correlation_id=str(request.request_id),
        ),
    )


class AuditStore(Protocol):
    def process_once(self, request: AuditRequest, run: Callable[[AuditRequest], Report]) -> None:
        """Атомарно зафиксировать результат для request_id или распознать повтор."""


def consume(
    body: bytes,
    message_id: str,
    store: AuditStore,
    run: Callable[[AuditRequest], Report],
    ack: Callable[[], None],
) -> None:
    request = decode(body, message_id)
    store.process_once(request, run)
    ack()


def decode(body: bytes, message_id: str | None) -> AuditRequest:
    if len(body) > 4096:
        raise InvalidDelivery("Сообщение превышает лимит.")
    try:
        request = AuditRequest.model_validate_json(body)
    except ValidationError:
        raise InvalidDelivery("Некорректный AuditRequest.") from None
    if message_id != str(request.request_id):
        raise InvalidDelivery("Несогласованный message_id.")
    return request
