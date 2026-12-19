#!/usr/bin/python3
"""Use an operator-owned loopback llama-server for the tool-free basket pilot."""
import json
import sys
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from basket_solver import RULES, witness, work


class NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        raise ValueError("model server redirected the request")


def infer(data):
    role = data.get("role")
    if role == "reproducer" and set(data) == {"role", "report"}:
        return work(data)
    elif role == "proposer" and set(data) == {"role", "reproduction", "failed", "attempted"}:
        witness(data["reproduction"])
        for case in data["failed"]:
            witness(case)
        ask = (
            "Select a basket rule consistent with all witnesses. A general rule is total minus removed, saturating at zero. "
            "subtract-one subtracts one; subtract-two subtracts two; subtract-removed subtracts removed."
        )
        options = [dict(rule=r) for r in RULES if r not in data["attempted"]]
    else:
        raise ValueError("invalid worker request")
    if not options:
        raise ValueError("no untried rule")
    outputs = [json.dumps(v, separators=(",", ":")) for v in options]
    grammar = "root ::= " + " | ".join(json.dumps(v) for v in outputs)
    prompt = (
        "<|im_start|>system\nYou are a worker on a toy basket calculator. Answer with JSON only.<|im_end|>\n"
        f"<|im_start|>user\n{ask}\nData: {json.dumps(data)}<|im_end|>\n<|im_start|>assistant\n"
    )
    raw = json.dumps(dict(prompt=prompt, grammar=grammar, n_predict=40, temperature=0, stream=False))
    request = Request("http://127.0.0.1:18091/completion", data=raw.encode(),
                      headers={"Content-Type": "application/json"})
    with build_opener(ProxyHandler({}), NoRedirects()).open(request, timeout=35) as response:
        body = response.read(8193)
    if len(body) > 8192:
        raise ValueError("oversize model response")
    value = json.loads(json.loads(body)["content"].strip())
    if value not in options:
        raise ValueError("model returned an invalid choice")
    return value


if __name__ == "__main__":
    print(json.dumps(infer(json.loads(sys.stdin.buffer.read(4096))), separators=(",", ":")))
