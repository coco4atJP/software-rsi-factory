#!/usr/bin/python3
"""One bounded Decision Model question at a runtime-selected checkpoint."""
from http.client import HTTPException
import json
import sys

from issue_decision_model import parse_answer
from model_http import config, decode, fetch_json, read_bounded

BOUNDS = {"point": 3, "attempt": 8, "prior": 3, "bytes": 65536}
CHOICES = {
    "yes": "Evidence of repeated failures, unusual size, or uncertainty warrants attention.",
    "no": "A routine case for its checkpoint with no indication of extra risk.",
}
QUESTIONS = {"attention": {
    "type": "choice",
    "instructions": (
        "Does this work item merit extra scrutiny? Point 0 is routing before a proposal, "
        "1 a proposed diff, 2 an independently verified diff, 3 a file scan. Bytes is "
        "input length. Attempt counts trials (zero for a scan). Prior 0 means no failure, "
        "1 rejected review, 2 failed tests, 3 another error. This is advice only."
    ),
    "criteria": CHOICES,
}}


def payload(data, model, provider):
    if (not isinstance(data, dict) or set(data) != set(BOUNDS) | {"role"}
            or data["role"] != "runtime-decision"
            or any(type(data[k]) is not int or not 0 <= data[k] <= hi for k, hi in BOUNDS.items())):
        raise ValueError("invalid runtime request")
    state = {k: data[k] for k in BOUNDS}
    if provider == "liquid":
        return {"model": model, "state": state, "questions": QUESTIONS}
    if provider == "gemini":
        text = "\n".join(f"{k}: {v}" for k, v in state.items())
        return {"model": model, "input": text, "questions": QUESTIONS}
    raise ValueError("expected decision provider")


def parse(raw):
    response = decode(raw)
    if not isinstance(response, dict) or not set(response) <= {"answers", "model", "usage"}:
        raise ValueError("invalid response")
    answers = response["answers"]
    if not isinstance(answers, dict) or set(answers) != {"attention"}:
        raise ValueError("unexpected answers")
    choice = parse_answer(answers["attention"], CHOICES)
    if choice not in CHOICES:
        raise ValueError("uncertain advice")
    return {"attention": choice == "yes"}


def main():
    status = 20
    try:
        url, headers, model, provider = config()
        request = payload(decode(read_bounded(sys.stdin.buffer, 4096)), model, provider)
        status = 21
        raw = fetch_json(url, headers, request, timeout=4)
        status = 22
        print(json.dumps(parse(raw), separators=(",", ":")))
    except (ValueError, KeyError, TypeError, OSError, RecursionError, HTTPException):
        return status
    return 0


if __name__ == "__main__":
    sys.exit(main())
