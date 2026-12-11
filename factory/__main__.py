import argparse
import json
import sys
import time
from contextlib import closing
from tempfile import TemporaryDirectory
from pathlib import Path

from .board import import_harness, read_board
from .swarm import plan
from .dreaming import run_dream
from .core import FIXTURES, collect, connect, evaluate, report, transition


def demo():
    with TemporaryDirectory() as root, closing(connect(Path(root) / "demo.sqlite3")) as db:
        with (FIXTURES / "example.jsonl").open(encoding="utf-8") as feed:
            collected = collect(db, feed)
        before = report(db)
        result = evaluate(db)
        change = transition(db, "promote", approved=True)
        after = report(db)
        rollback = transition(db, "rollback")
        return {"collection": collected, "before": before, "evaluation": result, "promotion": change,
                "after": after, "rollback": rollback, "restored": report(db)}


def main():
    parser = argparse.ArgumentParser(description="Local Software RSI Factory")
    parser.add_argument("--db", default="factory.sqlite3")
    subs = parser.add_subparsers(dest="command", required=True)
    for command in ("demo", "collect", "report", "evaluate", "rollback"):
        subs.add_parser(command)
    dream = subs.add_parser("dream")
    dream.add_argument("--limit", type=int, choices=(1, 2, 3), default=3)
    subs.add_parser("promote").add_argument("--approve", action="store_true")
    swarm = subs.add_parser("swarm-plan")
    swarm.add_argument("--harness", type=Path, required=True)
    swarm.add_argument("--repo", type=Path, required=True)
    swarm.add_argument("--task", required=True)
    sync = subs.add_parser("swarm-import")
    sync.add_argument("log", type=Path)
    sync.add_argument("--run")
    board = subs.add_parser("board")
    board.add_argument("--run")
    board.add_argument("--after", type=int, default=0)
    board.add_argument("--follow", action="store_true")
    board.add_argument("--source-log", type=Path)
    runtime = subs.add_parser("serve", help="observe local runs continuously")
    runtime.add_argument("--runs", type=Path, required=True)
    runtime.add_argument("--poll-seconds", type=int, default=2)
    runtime.add_argument("--dream-interval", type=int, default=0, metavar="SECONDS")
    dash = subs.add_parser("dashboard", help="serve the private read-only dashboard")
    dash.add_argument("--port", type=int, default=8787)
    feedback = subs.add_parser("feedback", help="ingest one structured user report on stdin")
    feedback.add_argument("--manifest", type=Path, required=True)
    preview = subs.add_parser("feedback-demo", help="run a local example product")
    preview.add_argument("--port", type=int, default=8790)
    subs.add_parser("issues", help="list local Factory issues")
    args = parser.parse_args()
    try:
        if args.command == "serve":
            from .runtime import serve
            serve(args.db, args.runs, args.poll_seconds, args.dream_interval)
            return
        if args.command == "dashboard":
            from .dashboard import serve
            serve(args.db, args.port)
            return
        if args.command == "feedback-demo":
            from .feedback_demo import serve
            serve(args.db, args.port)
            return
        if args.command == "demo":
            value = demo()
        else:
            with closing(connect(args.db)) as db:
                if args.command == "collect":
                    value = collect(db, iter(lambda: sys.stdin.readline(1025), ""))
                elif args.command == "feedback":
                    from .feedback import accept, load_manifest
                    raw = sys.stdin.buffer.read(1025)
                    if len(raw) > 1024:
                        raise ValueError("feedback report exceeds size limit")
                    try:
                        payload = json.loads(raw)
                    except (ValueError, RecursionError):
                        raise ValueError("invalid feedback JSON") from None
                    value = accept(db, load_manifest(args.manifest), payload)
                elif args.command == "issues":
                    from .inbox import setup
                    setup(db)
                    value = [dict(zip(("id", "kind", "area", "code", "state", "evidence"), row))
                             for row in db.execute(
                                 "SELECT id,kind,area,code,state,evidence FROM factory_issues "
                                 "WHERE state != 'inactive' ORDER BY updated_at DESC,id LIMIT 100"
                             )]
                elif args.command == "dream":
                    value = run_dream(db, limit=args.limit)
                elif args.command == "swarm-plan":
                    value = plan(db, harness=args.harness, workspace=args.repo, task=args.task)
                elif args.command == "swarm-import":
                    value = import_harness(db, args.log, run=args.run)
                elif args.command == "board":
                    after = args.after
                    board_run = args.run if args.run is not None else (
                        args.source_log.parent.name if args.source_log is not None else None
                    )
                    while True:
                        if args.source_log is not None:
                            if args.source_log.exists() or not args.follow:
                                import_harness(db, args.source_log, run=board_run)
                        value = read_board(db, run=board_run, after=after)
                        if not args.follow:
                            break
                        for event in value:
                            print(json.dumps(event, ensure_ascii=False), flush=True)
                            after = event["seq"]
                        if len(value) < 200:
                            time.sleep(1)
                elif args.command == "report":
                    value = report(db)
                elif args.command == "evaluate":
                    value = evaluate(db)
                else:
                    value = transition(db, args.command, approved=getattr(args, "approve", False))
        print(json.dumps(value, ensure_ascii=False, indent=2))
    except KeyboardInterrupt:
        return
    except (ValueError, OSError) as exc:
        parser.exit(2, f"error: {exc}\n")


if __name__ == "__main__":
    main()
