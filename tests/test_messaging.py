from types import SimpleNamespace

import pytest

from kube_advisor.messaging import AuditRequest, InvalidDelivery, consume, publish
from kube_advisor.models import Target


def request():
    return AuditRequest(
        schema_version="1", snapshot_id="fixture-v1", target=Target(name="web-ready", namespace="default")
    )


class Store:
    def __init__(self):
        self.saved = {}

    def process_once(self, job, run):
        if job.request_id in self.saved:
            if self.saved[job.request_id] != job:
                raise InvalidDelivery("ID collision")
        else:
            run(job)
            self.saved[job.request_id] = job


def test_publish_and_redelivery():
    calls = []
    channel = SimpleNamespace(
        confirm_delivery=lambda: calls.append("confirm"), basic_publish=lambda **args: calls.append(args)
    )
    job = request()
    publish(channel, job)
    confirm, delivery = calls
    assert confirm == "confirm"
    assert delivery["mandatory"] and delivery["properties"].delivery_mode == 2
    assert delivery["exchange"] == "audit.requests.exchange" and delivery["routing_key"] == "audit.requests"
    actions = []
    store = Store()
    for _ in range(2):
        consume(
            delivery["body"],
            delivery["properties"].message_id,
            store,
            actions.append,
            lambda: actions.append("ack"),
        )
    assert actions == [job, "ack", "ack"]


def test_error_before_ack():
    job = request()

    def run(_):
        raise RuntimeError("storage unavailable")

    with pytest.raises(RuntimeError):
        consume(job.model_dump_json().encode(), str(job.request_id), Store(), run, pytest.fail)


@pytest.mark.parametrize("body", [b"{}", b" ", b"x" * 4097])
def test_invalid_message(body):
    with pytest.raises(InvalidDelivery):
        consume(body, "", Store(), pytest.fail, pytest.fail)
