#!/usr/bin/python3 -I
"""Aggregate-only monitor advice. The Rust gate decides scope and authorization."""
import json
from pathlib import Path
import sys

# -I ignores user packages, PYTHONPATH and the worker's current directory.
sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))

from issue_decision_model import parse_answer
from model_http import config, decode, fetch_json, read_bounded

TARGETS = ("feedback", "swarm", "product", "topology", "factory", "runtime")
FIELDS = {"fixed", "regressions", "attempts", "path_count"}
CHOICES = {
    "clear": "No additional risk is apparent from these counts.",
    "review": "The change appears broad, required many attempts, or evidence is uncertain.",
    "block": "The evidence shows a regression or an unsafe pattern.",
}
QUESTION = {
    "decision": {
        "type": "choice",
        "instructions": "Assess a verified Factory candidate for extra intervention. "
                        "You cannot approve a change. Use review when in doubt.",
        "criteria": CHOICES,
    }
}


def payload(request, model, provider):
    if isinstance(request, dict) and request.get("role") == "watch-v1":
        if set(request) != {"role", "point", "stats"} or request["point"] not in (
            "boot", "idle", "probe", "triage", "dispatch", "learn", "evolve", "board"
        ):
            raise ValueError("invalid checkpoint")
        stats = request["stats"]
        if (not isinstance(stats, dict)
                or set(stats) != {"attempts", "failures", "merges", "findings", "pending", "revisions"}
                or any(type(v) is not int or not 0 <= v < 2**64 for v in stats.values())):
            raise ValueError("invalid counters")
        questions = {"decision": {**QUESTION["decision"], "instructions":
            "Monitor this Factory checkpoint and cumulative counts. Flag unusual failure ratios, "
            "feedback amplification or revision churn. Review and block both pause dispatch."}}
        return provider_payload(request, provider, model, questions)
    return candidate(request, model, provider)


def candidate(request, model, provider):
    if not isinstance(request, dict) or set(request) != FIELDS | {"role", "target"}:
        raise ValueError("invalid request shape")
    if request["role"] != "monitor-v1" or request["target"] not in TARGETS:
        raise ValueError("invalid monitor target")
    if any(type(request[k]) is not int or not 0 <= request[k] < 2**32 for k in FIELDS):
        raise ValueError("invalid evidence count")
    return provider_payload(request, provider, model, QUESTION)


def provider_payload(request, provider, model, questions):
    if provider == "gemini":
        text = "\n".join(f"{key}: {value}" for key, value in request.items())
        return {"model": model, "input": text, "questions": questions}
    if provider == "liquid":
        return {"model": model, "state": request, "questions": questions}
    raise ValueError("specify a Decision provider")


def parse(raw):
    obj = decode(raw)
    if not isinstance(obj, dict) or not set(obj) <= {"model", "answers", "usage"}:
        raise ValueError("invalid response shape")
    answers = obj["answers"]
    if not isinstance(answers, dict) or set(answers) != {"decision"}:
        raise ValueError("invalid answer keys")
    answer = parse_answer(answers["decision"], CHOICES)
    # A low-confidence veto still fails closed, even with operator consent.
    if answers["decision"]["choice"] == "block":
        return {"decision": "block"}
    return {"decision": "review" if answer == "unknown" else answer}


def main():
    try:
        url, headers, model, provider = config()
        request = payload(decode(read_bounded(sys.stdin.buffer, 4096)), model, provider)
    except (ValueError, OSError, KeyError, TypeError):
        return 20
    try:
        raw = fetch_json(url, headers, request, timeout=4)
    except (ValueError, OSError, KeyError, TypeError):
        return 21
    try:
        print(json.dumps(parse(raw), separators=(",", ":")))
    except (ValueError, KeyError, TypeError):
        return 22
    return 0


if __name__ == "__main__":
    sys.exit(main())
