import argparse
import sys
from functools import partial
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser(prog="kube-advisor")
    actions = parser.add_subparsers(dest="action", required=True)
    doctor = actions.add_parser("doctor")
    for probe in ("kubernetes", "postgres", "rabbitmq"):
        doctor.add_argument("--check-" + probe, action="store_true")
    for name in ("rag", "inference", "json"):
        doctor.add_argument("--" + name, action="store_true")
    consumer = actions.add_parser("consumer")
    consumer.add_argument("--rag", action="store_true", help="RAG для сохранённых LIVE-снимков")
    kinds = actions.add_parser("diagnose").add_subparsers(dest="kind", required=True)
    pod = kinds.add_parser("pod")
    node = kinds.add_parser("node")
    node.add_argument("name")
    node.add_argument("--output", choices=["json"], default="json")
    pod.add_argument("name")
    pod.add_argument("--container")
    pod.add_argument("--output", choices=["json"], default="json")
    tui = actions.add_parser("tui")
    for cmd in (pod, node, tui):
        cmd.add_argument("-n", "--namespace", default=None if cmd is tui else "default")
        source = cmd.add_mutually_exclusive_group(required=True)
        source.add_argument("--replay", action="store_true", help="Диагностика локального снимка")
        cmd.add_argument("--snapshot", type=Path, help="Файл нормализованного Snapshot v1 для REPLAY")
        source.add_argument("--demo", action="store_true")
        source.add_argument("--context", help="Явный live context из kubeconfig")
        cmd.add_argument("--rag", action="store_true", help="Локальная Qwen и PostgreSQL для LIVE или REPLAY")
        cmd.add_argument("--top-k", type=int, choices=range(1, 6))
    args = parser.parse_args()
    if args.action == "doctor":
        from .doctor import run

        return run(
            {name for name in ("kubernetes", "postgres", "rabbitmq") if getattr(args, "check_" + name)}
            | {name for name in ("rag", "inference") if getattr(args, name)}
        )
    if args.action == "consumer":
        import asyncio

        from .broker import run_consumer

        try:
            asyncio.run(run_consumer(args.rag))
        except (ValueError, RuntimeError, ImportError):
            print("Consumer недоступен. Проверьте messaging extra, AMQPS и PostgreSQL.", file=sys.stderr)
            return 2
        return 0
    from .diagnostics import Diagnostics, MissingResource, diagnose_node
    from .models import Target
    from .snapshot import ReplayError, demo_snapshot, replay_snapshot

    if args.snapshot and not args.replay:
        parser.error("--snapshot требует --replay.")
    if (args.demo and args.rag) or (args.top_k and not args.rag):
        parser.error("--rag требует --context или --replay, --top-k требует --rag.")
    if args.rag and getattr(args, "kind", None) == "node":
        parser.error("--rag доступен для диагностики Pod.")
    if args.demo:
        source = partial(demo_snapshot, args.namespace)
    elif args.replay:
        source = partial(replay_snapshot, args.namespace, args.snapshot)
    else:
        from .collector import live_snapshot

        source = partial(live_snapshot, namespace=args.namespace or "default", context=args.context)
    enrich = None
    if args.rag:
        from .rag import RagPipeline

        enrich = RagPipeline(top_k=args.top_k or 1)
    service = Diagnostics(source, enrich)
    try:
        if args.action == "tui":
            from .tui import Advisor

            Advisor(service, namespace=args.namespace or ("default" if args.context else None)).run()
        elif args.kind == "node":
            print(diagnose_node(service.source(), args.name).model_dump_json(indent=2))
        else:
            target = Target(name=args.name, namespace=args.namespace, container=args.container)
            report = service.analyze(service.source(), target)
            print(report.model_dump_json(indent=2))
            if report.ml_error:
                return 2
    except ReplayError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except (MissingResource, RuntimeError, ValueError) as exc:
        print(exc if not isinstance(exc, ValueError) else "Недопустимое имя ресурса.", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
