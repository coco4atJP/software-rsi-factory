#!/usr/bin/python3
"""Request one replacement of the Factory's pure scheduling function."""
from http.client import HTTPException
import json
import sys
from urllib.parse import urlsplit

from model_http import config, decode, fetch_completion, plain_completion, read_bounded

PROMPT = """Redesign the pure Rust function in current using the observed failure signal.
Lower score is preferred. For kind 0 score one developer slot given its success and failure counts.
For kind 1 prioritize a rotating test given age in observations and last pass/failure as 0 or 1.
For kind 2 prioritize equally urgent issues given seconds waiting and aggregate histories.
Preserve the exact signature. Return one JSON object with key source, only the complete Rust
function (ASCII, 4096 bytes maximum). You may use if else, let, i32 arithmetic, comparisons,
min, max, signum, saturating_abs/add/sub/mul and temporary variables x y z weight penalty
reward priority. Prefer saturating operations to overflow. No comments, strings, macros,
attributes, imports, commands, other functions, loops or new types. Never access external state."""


def main():
    status = 20
    try:
        d = decode(read_bounded(sys.stdin.buffer, 16384))
        if (not isinstance(d, dict) or set(d) != {"role", "current", "trigger", "stats"}
                or d["role"] != "factory-source" or d["trigger"] not in ("probe", "test", "review")
                or not isinstance(d["current"], str) or not d["current"].isascii()
                or not 1 <= len(d["current"]) <= 4096
                or set(d["stats"]) != {"attempts", "merges", "findings", "pending", "failures", "revisions"}
                or any(type(n) is not int or n < 0 for n in d["stats"].values())):
            return 22
        url, headers, model, provider = config()
        if provider is not None or not urlsplit(url).path.endswith("/chat/completions"):
            return 20
        payload = {
            "model": model, "stream": False, "max_tokens": 1536,
            "messages": [{"role": "system", "content": PROMPT},
                         {"role": "user", "content": json.dumps(d, separators=(",", ":"))}],
        }
        status = 21
        raw = fetch_completion(url, headers, payload, timeout=45)
        status = 22
        answer = decode(plain_completion(raw))
        if (not isinstance(answer, dict) or set(answer) != {"source"}
                or not isinstance(answer["source"], str) or not answer["source"].isascii()
                or not 1 <= len(answer["source"]) <= 4096 or answer["source"] == d["current"]):
            return 22
        print(json.dumps(answer))
        return 0
    except (ValueError, TypeError, KeyError, OSError, AttributeError, HTTPException, RecursionError):
        return status


if __name__ == "__main__":
    sys.exit(main())
