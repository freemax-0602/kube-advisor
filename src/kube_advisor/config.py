"""Нечувствительная валидация выбранного источника. Значения параметров не включаются в ошибки."""

from urllib.parse import urlsplit


def validate_url(url: str) -> None:
    try:
        address = urlsplit(url)
        if (
            address.scheme == "amqps"
            and address.hostname
            and address.path.strip("/")
            and address.port != 0
            and not address.query
            and not address.fragment
        ):
            return
    except ValueError:
        pass
    raise ValueError("Нужен AMQPS URL с vhost и без query-параметров.")


def validate_source(context: str, namespace: str) -> None:
    from pydantic import TypeAdapter

    from .models import Label
    from .snapshot import excerpt

    if not context.strip() or excerpt(context) != context or context == "[скрыто]":
        raise ValueError("Требуется явное безопасное имя Kubernetes context.")
    TypeAdapter(Label).validate_python(namespace)
