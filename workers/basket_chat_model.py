#!/usr/bin/python3
"""Tool-free OpenAI-compatible inference for explicit prompts and fixed basket proposals."""
import json
import sys

from basket_solver import RULES, witness
from model_http import config, decode, fetch_completion, plain_completion, read_bounded


def payload(data, model):
    if set(data) == {"role", "prompt"} and data["role"] == "prompt":
        prompt = data["prompt"]
        if not isinstance(prompt, str) or not prompt.strip() or len(prompt.encode()) > 512:
            raise ValueError("invalid operator prompt")
        return {
            "model": model,
            "stream": False,
            "max_tokens": 128,
            "messages": [{"role": "user", "content": prompt}],
        }, None
    if set(data) != {"role", "reproduction", "failed", "attempted"} or data["role"] != "proposer":
        raise ValueError("only sample proposals are supported")
    witness(data["reproduction"])
    for item in data["failed"]:
        witness(item)
    choices = [rule for rule in RULES if rule not in data["attempted"]]
    if not choices:
        raise ValueError("no untried candidate")
    task = {
        "allowed_rules": choices,
        "witness": data["reproduction"],
        "independent_failures_so_far": data["failed"],
    }
    return {
        "model": model,
        "stream": False,
        "max_tokens": 256,
        "messages": [
            {"role": "system", "content": 'Select a rule for a sample basket counter. '
             'Return only one JSON object {"rule":"<allowed rule>"} with no Markdown. '
             'Each rule subtracts one, two, or the removed quantity from total, clamped to zero. '
             'Choose the most general rule that matches the evidence.'},
            {"role": "user", "content": json.dumps(task, separators=(",", ":"))},
        ],
    }, choices


def result(plain, choices):
    if choices is None:
        if not isinstance(plain, str) or not plain.strip() or len(plain.encode()) > 512:
            raise ValueError("invalid model text")
        return {"text": plain}
    obj = decode(plain)
    if not isinstance(obj, dict) or set(obj) != {"rule"} or obj["rule"] not in choices:
        raise ValueError("invalid rule")
    return obj


def main():
    try:
        url, headers, model, _provider = config()
    except (ValueError, OSError, KeyError, TypeError):
        return 20
    try:
        req, choices = payload(decode(read_bounded(sys.stdin.buffer, 4096)), model)
        raw = fetch_completion(url, headers, req, timeout=110)
    except (ValueError, OSError, KeyError, TypeError):
        return 21
    try:
        print(json.dumps({"source": "model", **result(plain_completion(raw), choices)}, separators=(",", ":")))
    except (ValueError, KeyError, TypeError):
        return 22
    return 0


if __name__ == "__main__":
    sys.exit(main())
