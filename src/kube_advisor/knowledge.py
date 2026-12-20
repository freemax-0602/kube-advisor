"""Read-only access to the notebook's pgvector schema."""

import os
from contextlib import contextmanager

from .ml_errors import MLFailure
from .model_ids import EMBEDDING

VERSION = "1.31"
_PATHS = (
    "concepts/containers/images.md",
    "concepts/workloads/pods/pod-lifecycle.md",
    "concepts/configuration/manage-resources-containers.md",
    "concepts/architecture/nodes.md",
    "tasks/debug/debug-application/debug-running-pod.md",
)
URLS = [
    f"https://raw.githubusercontent.com/kubernetes/website/release-{VERSION}/content/en/docs/{p}"
    for p in _PATHS
]


def db_failure(exc):
    state = exc.sqlstate or ""
    detail = str(exc).lower()  # Only classify locally. Never publish libpq messages.
    if state.startswith("28") or any(
        s in detail
        for s in (
            "password authentication",
            "no password supplied",
            "authentication failed",
            "no pg_hba.conf",
        )
    ):
        return "authentication"
    if state == "42501":
        return "permission"
    if state in ("42P01", "3F000", "42703"):
        return "schema"
    if "dimension" in detail and state.startswith("22"):
        return "dimension"
    if state in ("42704", "42883") or "vector type not found" in detail:
        return "vector"
    return "database"


def rag_dsn() -> str:
    dsn = os.getenv("KUBE_ADVISOR_RAG_DSN")
    if not dsn:
        raise MLFailure("rag_dsn")
    return dsn


@contextmanager
def connection(dsn: str):
    try:
        import psycopg
    except ImportError:
        raise MLFailure("dependency") from None
    try:
        with psycopg.connect(
            dsn, connect_timeout=4, options="-c default_transaction_read_only=on -c statement_timeout=5000"
        ) as conn:
            yield conn
    except psycopg.Error as exc:
        raise MLFailure(db_failure(exc)) from None


def inventory() -> dict:
    with connection(rag_dsn()) as conn:
        version, documents, chunks = conn.execute(
            "SELECT (SELECT extversion FROM pg_extension WHERE extname='vector'), "
            "to_regclass('rag.documents')::text, to_regclass('rag.chunks')::text"
        ).fetchone()
        if not version:
            raise MLFailure("vector")
        if not (documents and chunks):
            raise MLFailure("schema")
        (docs,) = conn.execute("SELECT count(*) FROM rag.documents").fetchone()
        counts = conn.execute(
            """
            SELECT count(*), count(*) FILTER (WHERE c.embedding_model=%s),
              count(*) FILTER (WHERE d.metadata->>'version'=%s),
              count(*) FILTER (WHERE d.source_url=ANY(%s)),
              count(*) FILTER (WHERE matches AND c.embedding IS NOT NULL),
              array_agg(DISTINCT vector_dims(c.embedding)) FILTER (WHERE matches AND c.embedding IS NOT NULL)
            FROM rag.chunks c LEFT JOIN rag.documents d ON d.id=c.document_id
            CROSS JOIN LATERAL (SELECT c.embedding_model=%s AND d.metadata->>'version'=%s
                AND d.source_url=ANY(%s) AS matches) f
        """,
            (EMBEDDING, VERSION, URLS, EMBEDDING, VERSION, URLS),
        ).fetchone()
    return {
        "vector_version": version,
        "tables": [documents, chunks],
        "documents": docs,
        "chunks": counts[0],
        "model_matches": counts[1],
        "version_matches": counts[2],
        "url_matches": counts[3],
        "eligible": counts[4],
        "dimensions": counts[5] or [],
        "embedding_model": EMBEDDING,
        "documentation_version": VERSION,
    }
