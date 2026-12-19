#!/usr/bin/python3
"""Independent advisory review of numeric activity over two time horizons."""
import json
import sys

from model_http import config, decode, fetch_json, plain_completion, read_bounded

STATS = {"attempts", "merges", "findings", "pending", "failures", "revisions"}
PATTERNS = {"cycle_errors", "quarantines", "exhausted", "rollbacks", "vetoes", "peak_merges_per_route"}
SYSTEM = (
    "You are the external operations auditor of a software factory. Examine recent "
    "activity within window_seconds, cumulative totals, and recent bulletin board "
    "claims and agent starts. Pending is a current gauge, not a count of events. Look for runaway "
    "attempts without merges, feedback floods, repeated failures, and excessive "
    "changes to the factory itself. Examine the combination of exhausted jobs, "
    "rollbacks, quarantines, vetoes, cycle errors and the most merges for one "
    "route in this window. Repeated merges for the same problem may mean recurrence. A finding alone is not a failure. You have no "
    "tools or authority to approve changes. Return exactly one JSON object with "
    "a single decision key. Use clear for healthy, review for uncertainty requiring "
    "a human, block for runaway activity or inconsistent evidence."
)


def number(value):
    return type(value) is int and 0 <= value < 2**64


def payload(data, model):
    if (not isinstance(data, dict)
            or set(data) != {"role", "window_seconds", "totals", "recent", "claims", "starts", "patterns"}
            or data["role"] != "audit-v2" or not number(data["window_seconds"])
            or not 1 <= data["window_seconds"] <= 86400 or not number(data["claims"])
            or not number(data["starts"])):
        raise ValueError("invalid audit context")
    if (not isinstance(data["patterns"], dict) or set(data["patterns"]) != PATTERNS
            or not all(map(number, data["patterns"].values()))):
        raise ValueError("invalid patterns")
    for key in ("totals", "recent"):
        stats = data[key]
        if (not isinstance(stats, dict) or set(stats) != STATS
                or not all(number(v) for v in stats.values())):
            raise ValueError("invalid counters")
    return {"model": model, "messages": [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": json.dumps(data, separators=(",", ":"))},
    ], "response_format": {"type": "json_object"}, "max_tokens": 256}


def main():
    try:
        url, headers, model, provider = config()
        if provider is not None or not url.endswith("/chat/completions"):
            raise ValueError("audit requires chat completions")
        request = payload(decode(read_bounded(sys.stdin.buffer, 4096)), model)
    except (ValueError, OSError, KeyError, TypeError):
        return 20
    try:
        raw = fetch_json(url, headers, request, timeout=43)
    except (ValueError, OSError, KeyError, TypeError):
        return 21
    try:
        result = decode(plain_completion(raw))
        if (not isinstance(result, dict) or set(result) != {"decision"}
                or result["decision"] not in ("clear", "review", "block")):
            raise ValueError("invalid advice")
        print(json.dumps(result, separators=(",", ":")))
    except (ValueError, KeyError, TypeError, AttributeError):
        return 22
    return 0


if __name__ == "__main__":
    sys.exit(main())
