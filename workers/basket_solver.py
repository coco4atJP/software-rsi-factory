#!/usr/bin/python3
"""Tool-free symbolic worker for the sample basket.

Find a rule in a fixed grammar that satisfies the supplied witnesses, ordered
by complexity. Independent controls belong only to the Rust verifier.
"""
import json
import sys

RULES = {
    "subtract-one": lambda n, _r: max(n - 1, 0),
    "subtract-two": lambda n, _r: max(n - 2, 0),
    "subtract-removed": lambda n, r: max(n - r, 0),
}


def witness(item):
    if not isinstance(item, dict) or set(item) != {"total", "removed", "expected"}:
        raise ValueError("invalid witness")
    fields = tuple(item[k] for k in ("total", "removed", "expected"))
    if any(type(n) is not int or not 0 <= n <= 2**32 - 1 for n in fields):
        raise ValueError("invalid witness")
    return fields


def work(data):
    if data.get("role") == "reproducer" and set(data) == {"role", "report"}:
        total, _, expected = witness(data["report"])
        return {"confirmed": total != expected}
    if data.get("role") != "proposer" or set(data) != {"role", "reproduction", "failed", "attempted"}:
        raise ValueError("invalid request")
    cases = [witness(data["reproduction"]), *map(witness, data["failed"])]
    for rule, evaluate in RULES.items():
        if rule not in data["attempted"] and all(evaluate(n, r) == e for n, r, e in cases):
            return {"rule": rule}
    raise ValueError("no consistent rule")


if __name__ == "__main__":
    print(json.dumps(work(json.loads(sys.stdin.buffer.read(4096))), separators=(",", ":")))
