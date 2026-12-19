#!/usr/bin/python3
"""Ask a System One endpoint typed triage questions without tools or generated text."""
import json
import math
import sys

from model_http import config, decode, fetch_json, read_bounded

SYMPTOMS = {"request-timeout", "save-failed", "navigation-failed", "visual-mismatch", "slow-response"}
RECURRENCE = {"single", "several", "many"}
QUESTIONS = {
    "difficulty": ("small", "medium", "large", "unknown"),
    "threat": ("low", "medium", "high", "unknown"),
    "importance": ("low", "medium", "high", "unknown"),
}
QUESTION_SPECS = {
    "difficulty": {
        "type": "choice",
        "instructions": "How much work is fixing this issue likely to take?",
        "criteria": {
            "small": "A localized fix, likely hours of work.",
            "medium": "A contained change across a few components, likely days of work.",
            "large": "A broad or architectural change, likely weeks of work.",
            "unknown": "The evidence is insufficient to estimate the effort.",
        },
    },
    "threat": {
        "type": "choice",
        "instructions": "How severe is the harm or risk if this issue is left unfixed?",
        "criteria": {
            "low": "Minor inconvenience with no data loss or security impact.",
            "medium": "Noticeable disruption, degraded function, or limited data risk.",
            "high": "Data loss, security exposure, or major service disruption.",
            "unknown": "The evidence is insufficient to estimate the severity.",
        },
    },
    "importance": {
        "type": "choice",
        "instructions": "How important is fixing this issue relative to other work?",
        "criteria": {
            "low": "Cosmetic or rare; can wait indefinitely.",
            "medium": "Affects regular use and should be scheduled.",
            "high": "Blocks core workflows or many users; fix soon.",
            "unknown": "The evidence is insufficient to estimate the importance.",
        },
    },
}
REQUEST_KEYS = {"role", "area", "code", "symptom", "detail", "recurrence", "count"}
CONFIDENCE_THRESHOLD = 0.5


def bounded_text(value, limit, empty_ok=False):
    if not isinstance(value, str) or (not empty_ok and not value) or len(value) > limit:
        raise ValueError("invalid text field")
    return value


def validate_request(request):
    if not isinstance(request, dict) or set(request) != REQUEST_KEYS:
        raise ValueError("invalid request shape")
    if request["role"] != "issue-triage-v1":
        raise ValueError("invalid role")
    bounded_text(request["area"], 64)
    bounded_text(request["code"], 64)
    if bounded_text(request["symptom"], 64) not in SYMPTOMS:
        raise ValueError("invalid symptom")
    bounded_text(request["detail"], 1024, empty_ok=True)
    if bounded_text(request["recurrence"], 64) not in RECURRENCE:
        raise ValueError("invalid recurrence")
    count = request["count"]
    if isinstance(count, bool) or not isinstance(count, int) or not 1 <= count <= 100000:
        raise ValueError("invalid count")
    return request


def payload(request, model, provider):
    state = {
        "area": request["area"],
        "code": request["code"],
        "symptom": request["symptom"],
        "detail": request["detail"],
        "recurrence": request["recurrence"],
        "count": request["count"],
    }
    if provider == "gemini":
        # Gemini Decision takes the situation as `input` text, not `state`.
        text = "\n".join(f"{key}: {value}" for key, value in state.items())
        return {"model": model, "input": text, "questions": QUESTION_SPECS}
    return {"model": model, "state": state, "questions": QUESTION_SPECS}


def parse_answer(answer, options):
    if (not isinstance(answer, dict)
            or not set(answer) <= {"type", "choice", "confidence", "probabilities"}
            or "choice" not in answer or answer.get("type", "choice") != "choice"):
        raise ValueError("invalid answer shape")
    choice = answer["choice"]
    if not isinstance(choice, str) or choice not in options:
        raise ValueError("invalid choice")
    if "confidence" in answer:
        confidence = answer["confidence"]
        if (isinstance(confidence, bool) or not isinstance(confidence, (int, float))
                or not math.isfinite(confidence) or not 0 <= confidence <= 1):
            raise ValueError("invalid confidence")
        if confidence < CONFIDENCE_THRESHOLD:
            choice = "unknown"
    if "probabilities" in answer:
        probabilities = answer["probabilities"]
        if not isinstance(probabilities, dict):
            raise ValueError("invalid probabilities")
        for key, value in probabilities.items():
            if (key not in options or isinstance(value, bool)
                    or not isinstance(value, (int, float))
                    or not math.isfinite(value) or not 0 <= value <= 1):
                raise ValueError("invalid probability")
    return choice


def parse_response(raw):
    response = decode(raw)
    if not isinstance(response, dict):
        raise ValueError("invalid response")
    if "answers" not in response or not set(response) <= {"model", "answers", "usage"}:
        raise ValueError("invalid response shape")
    answers = response["answers"]
    if not isinstance(answers, dict) or set(answers) != set(QUESTIONS):
        raise ValueError("invalid answers")
    return {name: parse_answer(answers[name], options) for name, options in QUESTIONS.items()}


def main():
    try:
        url, headers, model, provider = config()
        request = validate_request(decode(read_bounded(sys.stdin.buffer, 4096)))
    except (ValueError, OSError, KeyError, TypeError):
        return 20
    try:
        raw = fetch_json(url, headers, payload(request, model, provider), timeout=4)
    except (ValueError, OSError, KeyError, TypeError):
        return 21
    try:
        result = parse_response(raw)
        print(json.dumps({"source": "model", **result}, separators=(",", ":")))
    except (ValueError, KeyError, TypeError):
        return 22
    return 0


if __name__ == "__main__":
    sys.exit(main())
