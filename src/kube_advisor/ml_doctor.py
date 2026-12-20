"""Explicit ML probes. Uses the same SQL, model and report paths as the CLI."""

from time import perf_counter

from .diagnostics import diagnose
from .inference import generate
from .knowledge import inventory
from .ml_errors import MLFailure
from .models import MLMetrics, Target
from .rag import RagPipeline, retrieve
from .snapshot import excerpt, replay_snapshot


def check_ml(probes: set[str]) -> dict:
    output = {"ok": False}
    try:
        if "rag" in probes:
            catalog = inventory()
            output["catalog"] = catalog
            if not catalog["eligible"]:
                raise MLFailure("filters")
            if catalog["dimensions"] != [384]:
                raise MLFailure("dimension")
            if "inference" in probes:
                snap = replay_snapshot()
                report = diagnose(snap, Target(namespace="default", name="nginx-deployment-75c4d6"))
                RagPipeline()(snap, report)
                output["report"] = report.model_dump(mode="json")
                if report.ml_error:
                    output["error"] = report.ml_error.model_dump()
                    return output
            else:
                start = perf_counter()
                docs = retrieve("ImagePullBackOff", 1)
                output.update(
                    query="ImagePullBackOff",
                    retrieval_time_sec=perf_counter() - start,
                    sources=[doc.model_dump(exclude={"content"}) for doc in docs],
                )
                if not docs:
                    raise MLFailure("empty")
        else:
            metrics = MLMetrics()
            output["metrics"] = metrics
            start = perf_counter()
            try:
                answer = generate("Ответь кратко по-русски.", "Что означает ImagePullBackOff?", metrics)
                if not answer.strip():
                    raise MLFailure("generation")
                output["response"] = excerpt(answer, 5000)
            finally:
                metrics.pipeline_time_sec = perf_counter() - start
                output["metrics"] = metrics.model_dump()
        output["ok"] = True
    except MLFailure as exc:
        output["error"] = exc.issue.model_dump()
    return output
