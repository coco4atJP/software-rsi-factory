"""Exercise graph generation, compilation and real Pi control flow offline."""
from copy import deepcopy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import runpy
import shutil
import sys
import tempfile
import threading

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "workers"))
import pi_architecture as arch
import pi_harness as harness
from runtime_pi import propose


def refused(fn, *args):
    try:
        fn(*args)
    except ValueError:
        return
    raise AssertionError("unsafe session graph accepted")


def edit(before, after="60", path="unit.js"):
    return {"path": path, "before": before, "after": after}


def envelope(*edits):
    return json.dumps({"edits": edits})


FILES = {"unit.js": "const units = 100;\nconst percent = 100;\n"}
GOOD = envelope(edit("units = 100", "units = 60"))
STALE = envelope(edit("9000"))
AMBIGUOUS = envelope(edit("100"))
OVERLAP = envelope(edit("units = 100"), edit("ts = 1"))
NO_CHANGE = envelope(edit("units = 100", "units = 100"))
OUTSIDE = envelope(edit("x", path="private"))
DUPLICATE = '{"edits":[],"edits":' + STALE.split(":", 1)[1]
for raw, expected in [
        (GOOD, None), (STALE, "stale-context"), (AMBIGUOUS, "ambiguous-context"),
        (OVERLAP, "overlap"), (NO_CHANGE, "no-change"), (OUTSIDE, None), (DUPLICATE, None),
        ("not edits", None), (envelope(), "empty-edits"),
        (envelope(edit("stale"), edit("x", path="elsewhere")), None)]:
    assert arch.detect(raw.encode(), FILES) == expected

first = arch.candidates(None, ["stale-context"])[0]
second = arch.candidates(first, ["ambiguous-context"])[0]
deeper = arch.candidates(first, ["stale-context"])[0]
assert arch.extra_turns(first) == arch.extra_turns(second) == 1
assert arch.extra_turns(deeper) == 2
assert any(n["op"] == "critic" for n in deeper["nodes"].values())
assert not arch.candidates(None, ["stale-context"], max_extra_turns=0)
assert arch.candidates(first, ["stale-context"], max_extra_turns=1)[0] != first
assert arch.candidates(first, ["ambiguous-context"]) == arch.candidates(first, ["ambiguous-context"])
all_graphs = arch.candidates(None, sorted(arch.SIGNALS), limit=8)
assert len(all_graphs) >= 5
for graph in all_graphs:
    assert 0 <= arch.extra_turns(graph) <= 2
    assert arch.synthesize(graph) == arch.synthesize(json.loads(json.dumps(graph, sort_keys=True)))

for change in [
    {"op": "propose", "next": "initial"}, {"op": "propose", "next": "missing"},
    {"op": "emit"}, {"op": "unwrap", "formats": ["invalid"], "next": "done"},
    {"op": "tool", "next": "done"}, {"op": "grant", "next": "done"},
    {"op": "propose", "next": "done", "prompt": "untrusted"},
    {"op": "branch", "if": "stale-context", "yes": "done", "no": "initial"},
    {"op": "propose", "next": "x;process.exit()"},
]:
    bad = deepcopy(arch.SEED)
    bad["nodes"]["initial"] = change
    refused(arch.synthesize, bad)

for bad_path in [
    ["propose", "propose"], ["propose", "plan"], ["plan", "plan", "propose"],
    ["propose", "critic"], ["propose", "restore"], ["plan", "propose", "critic", "replan"],
    ["propose", "replan", "replan", "replan"],
]:
    nodes = {f"s{i}": {"op": op, "next": f"s{i+1}"} for i, op in enumerate(bad_path)}
    nodes[f"s{len(bad_path)}"] = {"op": "emit"}
    refused(arch.synthesize, {"entry": "s0", "nodes": nodes})

bad = deepcopy(arch.SEED)
bad["nodes"]["unreachable"] = {"op": "emit"}
refused(arch.synthesize, bad)

# A second, different graph authored by the external planner. Preserve the
# first valid draft if an alternative is structurally inapplicable.
alternative = {"entry": "a", "nodes": {
    "a": {"op": "propose", "next": "b"},
    "b": {"op": "branch", "if": "applicable", "yes": "save", "no": "done"},
    "save": {"op": "save", "next": "retry"},
    "retry": {"op": "replan", "strategy": "alternative", "next": "choose"},
    "choose": {"op": "branch", "if": "applicable", "yes": "done", "no": "old"},
    "old": {"op": "restore", "next": "done"},
    "done": {"op": "emit"},
}}
bad = deepcopy(alternative)
bad["nodes"]["b"]["no"] = "old"
refused(arch.synthesize, bad)  # restore must be valid on BOTH incoming paths


class Planner(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        example = json.loads(payload["messages"][1]["content"])
        assert example == {"graph": arch.SEED, "signals": ["stale-context"], "max_extra_turns": 2}
        reply = {"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(self.server.graph)}}]}
        self.send_response(200)
        self.end_headers()
        self.wfile.write(json.dumps(reply).encode())


with tempfile.TemporaryDirectory() as tmp, ThreadingHTTPServer(("127.0.0.1", 0), Planner) as planner:
    path = Path(tmp) / "planner.json"
    path.write_text(json.dumps({"model": "fixture", "url":
                    f"http://127.0.0.1:{planner.server_port}/v1/chat/completions"}))
    threading.Thread(target=planner.serve_forever, daemon=True).start()
    planner.graph = alternative
    assert arch.model_graph(path, None, ["stale-context"]) == alternative
    planner.graph = bad
    refused(arch.model_graph, path, None, ["stale-context"])
    planner.shutdown()

ops = runpy.run_path(str(ROOT / "scripts/harness-rsi.py"))
pi = Path(os.environ.get("FACTORY_TEST_PI", ROOT / "runtime/pi/node_modules/.bin/pi")).resolve(strict=True)
node = Path(shutil.which("node")).resolve()
_, module = harness.stock(pi)
refused(arch.modified, module + b" ", first)


class Replay(ops["Replay"]):
    def do_POST(self):
        self.server.reply = self.server.sequence[self.server.turns]
        self.server.repair = None
        super().do_POST()


with tempfile.TemporaryDirectory() as tmp, ThreadingHTTPServer(("127.0.0.1", 0), Replay) as server:
    root = Path(tmp)
    (root / "models.json").write_text(json.dumps({"providers": {"local": {
        "baseUrl": f"http://127.0.0.1:{server.server_port}/v1", "api": "openai-completions",
        "apiKey": "synthetic", "models": [{"id": "probe", "contextWindow": 8192, "maxTokens": 1024}],
    }}}))
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def exercise(graph, sequence, result, previous=None):
        with tempfile.TemporaryDirectory() as work:
            cli = harness.stage(pi, Path(work), graph)
            task = {"files": FILES}
            if previous:
                task["previous"] = previous
            server.sequence, server.turns = sequence, 0
            raw = propose(cli, node, root, "local/probe", {"expected": "Convert hours", "task": task}, timeout=15)
            assert raw.decode().strip() == result and server.turns == len(sequence), (raw, server.turns)
            assert 1 <= server.turns <= arch.extra_turns(graph) + 1

    exercise(first, [GOOD], GOOD)
    exercise(first, [STALE, GOOD], GOOD)
    exercise(first, [DUPLICATE], DUPLICATE)
    exercise(first, [OUTSIDE], OUTSIDE)
    exercise(second, [AMBIGUOUS, GOOD], GOOD)
    exercise(second, [STALE, GOOD], GOOD)
    exercise(deeper, [STALE, "use the original source", GOOD], GOOD)
    exercise(alternative, [GOOD, STALE], GOOD)
    retry = next(g for g in all_graphs if g["nodes"][g["entry"]].get("if") == "retry")
    exercise(retry, [GOOD], GOOD)
    exercise(retry, ["draft plan", GOOD], GOOD, previous="test-failed")
    exercise(retry, ["draft plan", OVERLAP, GOOD], GOOD, previous="review-rejected")
    exercise(retry, [NO_CHANGE, GOOD], GOOD)
    exercise(retry, ["~~~json\n" + GOOD + "\n~~~"], GOOD)
    exercise(retry, [envelope(), "```json\n" + GOOD + "\n```"], GOOD)
    server.shutdown()
assert harness.stock(pi)[1] == module
print("Pi session graphs: scoped observations, bounded structural rewrites, planner validation, "
      "14 real CLI runs with fixed model replies and unchanged stock passed")
