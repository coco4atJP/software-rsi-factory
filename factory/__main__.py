import argparse
import json
import sys
from contextlib import closing
from tempfile import TemporaryDirectory
from pathlib import Path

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
    args = parser.parse_args()
    try:
        if args.command == "demo":
            value = demo()
        else:
            with closing(connect(args.db)) as db:
                if args.command == "collect":
                    value = collect(db, iter(lambda: sys.stdin.readline(1025), ""))
                elif args.command == "dream":
                    value = run_dream(db, limit=args.limit)
                elif args.command == "report":
                    value = report(db)
                elif args.command == "evaluate":
                    value = evaluate(db)
                else:
                    value = transition(db, args.command, approved=getattr(args, "approve", False))
        print(json.dumps(value, ensure_ascii=False, indent=2))
    except ValueError as exc:
        parser.exit(2, f"error: {exc}\n")


if __name__ == "__main__":
    main()
