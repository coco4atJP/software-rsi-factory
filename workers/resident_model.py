#!/usr/bin/env python3
"""Opt-in, request-isolated JSONL proposal worker. Never store chat transcripts."""
import argparse
import json
from pathlib import Path
import sys
from delivery_model import FOCUS, decode, process


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--focus", choices=sorted(FOCUS))
    args = parser.parse_args()
    config = args.config.resolve(strict=True)
    while True:
        raw = sys.stdin.buffer.readline((1 << 20) + 130)
        if not raw:
            return 0
        if not raw.endswith(b"\n"):
            return 22
        try:
            msg = decode(raw)
            if set(msg) != {"nonce", "request"} or len(msg["nonce"]) != 36:
                return 22
            status, answer = process(msg["request"], "propose", config, args.focus)
            out = {"nonce": msg["nonce"], "status": status}
            if status == 0:
                out["patch"] = answer["patch"]
            print(json.dumps(out, ensure_ascii=False, separators=(",", ":")), flush=True)
        except (TypeError, ValueError, KeyError, RecursionError):
            return 22


if __name__ == "__main__":
    sys.exit(main())
