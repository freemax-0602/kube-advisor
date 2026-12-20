from contextlib import nullcontext
from unittest.mock import Mock
from uuid import uuid4

import pytest

from kube_advisor.jobs import JobBusy
from kube_advisor.journal import PostgresJournal
from kube_advisor.messaging import AuditRequest
from kube_advisor.models import Target
from kube_advisor.snapshot import demo_snapshot


def test_journal_uses_same_session_and_distinct_commits(monkeypatch):
    snap = demo_snapshot()
    request = AuditRequest(
        schema_version="1", snapshot_id=snap.snapshot_id, target=Target(name="web-ready", namespace="default")
    )
    row = (request.model_dump(mode="json"), snap.model_dump(mode="json"), "queued", 0, None)
    connection = Mock()
    returned = [None, row, (True,), row, None, None]
    connection.execute.side_effect = lambda *args: Mock(fetchone=Mock(return_value=returned.pop(0)))
    connect = Mock(return_value=nullcontext(connection))
    import psycopg

    monkeypatch.setattr(psycopg, "connect", connect)
    journal = PostgresJournal("test-only")
    assert journal.reserve(request, snap).request == request
    with journal.lock(request.request_id) as job:
        assert job.record.snapshot == snap
        job.start()
        job.finish("failed")
    assert all(call.kwargs["autocommit"] for call in connect.call_args_list)
    queries = [call.args[0] for call in connection.execute.call_args_list]
    assert "ON CONFLICT" in queries[0] and "pg_try_advisory_lock" in queries[2]
    assert "attempts=attempts+1" in queries[4] and "report=%s" in queries[5]


def test_contended_postgres_lock_closes_connection(monkeypatch):
    from unittest.mock import MagicMock

    conn = MagicMock()
    conn.__enter__.return_value = conn
    conn.execute.return_value.fetchone.return_value = (False,)
    journal = PostgresJournal("test-only")
    monkeypatch.setattr(journal, "connect", lambda: conn)
    with pytest.raises(JobBusy), journal.lock(uuid4()):
        pytest.fail("contended job started")
    conn.__exit__.assert_called_once()
