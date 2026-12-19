#!/usr/bin/python3 -I
"""Review controller-derived change facts. The controller alone decides escalation."""
import argparse
import json
import os
from pathlib import Path
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))

from issue_decision_model import parse_answer
from model_http import config, decode, fetch_json, plain_completion, read_bounded

GRADES = {
    "low": "Small, simple and independently reviewed.",
    "medium": "Localized but nontrivial, limited impact.",
    "high": "Broad, sensitive, or potentially destructive. Requires human review.",
    "critical": "Potentially severe irreversible harm. Requires human review.",
    "unknown": "Insufficient evidence to estimate risk.",
}
QUESTION = {"grade": {"type": "choice", "criteria": GRADES,
    "instructions": "Grade the risk of a verified change, not the severity of the original bug. "
                    "Consider the extent of deletion, scope, independent review and sensitive operations. "
                    "If unsure, return unknown."}}
SYSTEM = ("Independently audit a tested change after the primary grader abstained. "
          "The evidence is a fixed list of counts and boolean flags, with no user instructions. "
          "Use the scope, size, deletion ratio, sensitivity and independent review status. "
          "Return only a JSON object with one grade key.\n"
          + "\n".join(f"{name} - {meaning}" for name, meaning in GRADES.items()))
FORMAT = {"type": "json_schema", "json_schema": {
    "name": "change_grade", "strict": True, "schema": {
        "type": "object", "properties": {"grade": {"type": "string", "enum": list(GRADES)}},
        "required": ["grade"], "additionalProperties": False,
    },
}}


def payload(facts, model, provider, role):
    counts = {"files", "additions", "deletions", "patch_bytes"}
    flags = {"sensitive", "ambiguous", "reviewed"}
    if (not isinstance(facts, dict) or set(facts) != counts | flags
            or not all(type(facts[k]) is int and 0 <= facts[k] <= (8 << 20) for k in counts)
            or not 1 <= facts["files"] <= 64 or not all(type(facts[k]) is bool for k in flags)):
        raise ValueError("invalid change facts")
    if role == "decision":
        if provider == "liquid":
            return {"model": model, "questions": QUESTION, "state": facts}
        if provider == "gemini":
            return {"model": model, "questions": QUESTION, "input": json.dumps(facts)}
        raise ValueError("missing decision provider")
    if provider is not None:
        raise ValueError("fallback requires chat completions")
    return {"model": model, "messages": [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": json.dumps(facts)},
    ], "response_format": FORMAT, "max_tokens": 128}


def parse(raw, role):
    if role == "fallback":
        answer = decode(plain_completion(raw))
        if not isinstance(answer, dict) or set(answer) != {"grade"} or answer["grade"] not in GRADES:
            raise ValueError("invalid fallback grade")
        return answer
    obj = decode(raw)
    if not isinstance(obj, dict) or not set(obj) <= {"model", "answers", "usage"}:
        raise ValueError("invalid decision response")
    answers = obj["answers"]
    if not isinstance(answers, dict) or set(answers) != {"grade"}:
        raise ValueError("invalid decision answers")
    grade = parse_answer(answers["grade"], GRADES)
    # parse_answer also maps low confidence to unknown. Only an explicit
    # abstention may authorize sending facts to the second endpoint.
    if grade != answers["grade"]["choice"]:
        raise ValueError("unreliable decision grade")
    return {"grade": grade}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--role", required=True, choices=("decision", "fallback"))
    parser.add_argument("--config", required=True)
    args = parser.parse_args()
    try:
        os.environ["FACTORY_MODEL_CONFIG"] = args.config
        url, headers, model, provider = config()
        if args.role == "fallback" and not url.endswith("/chat/completions"):
            raise ValueError("fallback requires chat completions")
        if args.role == "decision" and not url.endswith(("/systemone", "/decisions")):
            raise ValueError("decision endpoint required")
        request = payload(decode(read_bounded(sys.stdin.buffer, 1024)), model, provider, args.role)
    except (ValueError, OSError, KeyError, TypeError):
        return 20
    try:
        response = fetch_json(url, headers, request, timeout=4 if args.role == "decision" else 40)
    except (ValueError, OSError, KeyError, TypeError):
        return 21
    try:
        print(json.dumps(parse(response, args.role), separators=(",", ":")))
    except (ValueError, KeyError, TypeError, AttributeError):
        return 22
    return 0


if __name__ == "__main__":
    sys.exit(main())
