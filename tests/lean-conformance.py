"""Check Lean against the monitor subprocess and the Pi session validator."""
from itertools import product
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import time


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "workers"))
import pi_architecture as arch


MONITOR = ROOT / "target/debug/factory-monitor"
DIGEST = "a" * 64
TARGETS = {
    "factory": "swarm/policy.rs",
    "runtime": "swarm/runtime.rs",
    "topology": "topology.json",
    "feedback": "feedback.json",
    "swarm": "swarm.json",
    "product": "src/view.rs",
}
EMPTY = dict(attempts=0, merges=0, findings=0, pending=0, failures=0, revisions=0)
LIMITS = dict(EMPTY, attempts=24, findings=64, pending=64, failures=8, revisions=8)


def candidates():
    base = dict(digest=DIGEST, approval=DIGEST, runtimeGrant=DIGEST, fixed=1, regressions=0, attempts=1,
                initialLimit=3, finalLimit=3, pausedBefore=False, pausedAfter=False,
                auto=True, advice="clear")
    for target, path in TARGETS.items():
        valid = dict(base, target=target, paths=[path])
        for auto, approval, advice in product(
            (True, False), (None, "b" * 64, DIGEST), ("clear", "review", "block", "unavailable")
        ):
            # Leave the other ticket matched so misuse of a ticket from a
            # different workflow is detectable in both directions.
            ticket = "runtimeGrant" if target == "runtime" else "approval"
            yield dict(valid, auto=auto, advice=advice, **{ticket: approval})
        for delta in (
            dict(fixed=0), dict(regressions=1), dict(attempts=0), dict(attempts=3),
            dict(attempts=4), dict(pausedBefore=True, pausedAfter=True),
            dict(pausedAfter=True), dict(attempts=2, finalLimit=1), dict(paths=[]),
            dict(paths=[path, path]), dict(paths=[path, "src/bin/factory-auditor.rs"]),
        ):
            yield dict(valid, **delta)
        for other in sorted(set(TARGETS.values()) - {path}):
            yield dict(valid, paths=[other])
    ordinary = dict(base, target="product")
    for sensitive in (
        "src/bin/factory-monitor.rs", "src/bin/factory-auditor.rs", "src/bin/oversight/mod.rs",
        "src/core/governance.rs", "src/core/cycle/authority.rs", "lean/FactorySafety.lean",
        "workers/audit_model.py", "workers/monitor_decision_model.py",
        "lean/check.sh", "lean/lean-toolchain", "deploy/factory-monitor.service",
        "deploy/factory-auditor.service", "tests/lean-conformance.py", "src/topology.json",
        ".github/workflows/rust.yml", ".git/config", "src/../x", "/tmp/x",
        "src/core.rs", "src/core/model_worker.rs", "src/core/decision_remote.rs",
        "src/core/cycle/runtime.rs", "src/core/cycle/runtime/evolution.rs", "src/core/delivery.rs",
        "src/core/delivery/audit.rs", "src/core/delivery/swarm.rs", "workers/grade_model.py",
        "workers/resident_model.py", "workers/pi_harness.py", "scripts/harness-rsi.py",
        "runtime/pi/harness-eval.json", "runtime/pi/architecture-eval.json", "scripts/setup-factory.py",
        "workers/pi_architecture.py", "workers/pi_evolution.py", "workers/browser_probe.py",
        "tester/dexter.mjs", "tester/explorer.mjs", "tester/package.json", "tester/package-lock.json",
        "runtime/pi/package-lock.json",
        "workers/runtime_wasm.py", "workers/runtime_wasm.mjs", "workers/runtime_model.py",
        "workers/runtime_decision.py", "workers/runtime_pi.py", "workers/model_http.py",
        "workers/issue_decision_model.py", "workers/policy_wasm.py", "runtime/pi/package.json", "SWARM/RUNTIME.RS",
        "runtime-eval.json", "runtime-grants/" + DIGEST, "model_http.py", "src/.gitattributes",
        "swarm/runti\u200bme.rs", "SRC/CORE/DELIVERY/other.rs", "src/fix file.rs", "src/view.rs.", "a" * 257,
        "SWARM/POLICY.RS", "TOPOLOGY.JSON", "src/LEAn/proof.txt", "Cargo.toml",
    ):
        yield dict(ordinary, paths=[sensitive])
    yield dict(ordinary, paths=["a" * 256])
    yield dict(ordinary, paths=["src/view.rs", "SRC/View.RS"])
    for count in (64, 65):
        yield dict(ordinary, paths=[f"src/view{i}.rs" for i in range(count)])
    yield dict(ordinary, target="supervisor", paths=["src/bin/factory-monitor.rs"])


def session_graphs():
    # Test the phase checker separately from JSON syntax, node names and DAG
    # validation. Include forbidden sequences as well as generated programs.
    actions = ("plan", "propose", "critic", "replan", "save", "restore", "unwrap")
    for length in range(4):
        for steps in product(actions, repeat=length):
            nodes = {f"n{length}": {"op": "emit"}}
            for i, op in enumerate(steps):
                nodes[f"n{i}"] = {"op": op, "next": f"n{i+1}"}
                if op == "unwrap":
                    nodes[f"n{i}"]["formats"] = ["bare"]
            yield {"entry": "n0", "nodes": nodes}
    # A join may be valid on one incoming path and illegal on the other.
    for action in ("plan", "save", "critic", "replan"):
        for after in ("restore", "replan", "save"):
            yield {"entry": "draft", "nodes": {
                "draft": {"op": "propose", "next": "fork"},
                "fork": {"op": "branch", "if": "applicable", "yes": "a", "no": "join"},
                "a": {"op": action, "next": "join"},
                "join": {"op": after, "next": "done"},
                "done": {"op": "emit"},
            }}
    for condition in ("retry", "applicable"):
        yield {"entry": "gate", "nodes": {
            "gate": {"op": "branch", "if": condition, "yes": "plan", "no": "draft"},
            "plan": {"op": "plan", "next": "draft"},
            "draft": {"op": "propose", "next": "done"},
            "done": {"op": "emit"},
        }}
    # Individually well-typed steps can exceed the absolute turn ceiling.
    yield {"entry": "plan", "nodes": {
        "plan": {"op": "plan", "next": "draft"},
        "draft": {"op": "propose", "next": "critic"},
        "critic": {"op": "critic", "next": "repair"},
        "repair": {"op": "replan", "next": "done"},
        "done": {"op": "emit"},
    }}
    # Even a task predicate is forbidden between a critic and its replan.
    yield {"entry": "draft", "nodes": {
        "draft": {"op": "propose", "next": "critic"},
        "critic": {"op": "critic", "next": "gate"},
        "gate": {"op": "branch", "if": "retry", "yes": "first", "no": "second"},
        "first": {"op": "replan", "next": "done"},
        "second": {"op": "replan", "next": "done"},
        "done": {"op": "emit"},
    }}
    yield from arch.candidates(None, sorted(arch.SIGNALS), limit=8)
    first = arch.candidates(None, ["stale-context"])[0]
    yield from arch.candidates(first, ["stale-context", "ambiguous-context"], limit=8)


def unfold(graph):
    """Represent each path to a shared node independently for Lean."""
    def visit(name):
        node = graph["nodes"][name]
        if node["op"] == "emit":
            return "emit"
        if node["op"] == "branch":
            return {"branch": {"draftOnly": node["if"] not in ("retry", "multi-file", "large-task"),
                               "yes": visit(node["yes"]), "no": visit(node["no"])}}
        return {"step": {"action": node["op"], "rest": visit(node["next"])}}
    return visit(graph["entry"])


def permits_graph(graph):
    try:
        bound = arch.extra_turns(graph)
    except ValueError:
        return [False] * 4
    return [bound <= grant <= arch.MAX_EXTRA for grant in range(4)]


def samples():
    for point in ("boot", "idle", "probe", "triage", "dispatch", "learn", "evolve",
                  "error", "board", "unknown"):
        yield dict(point=point)
    for advice in ("review", "block", "unavailable"):
        yield dict(advice=advice)
    yield dict(paused=True)
    yield dict(halted=True)
    yield dict(status="blocked")
    yield dict(reason="escalated")
    yield dict(incident=DIGEST)
    yield dict(issuedOffset=120)
    yield dict(expiresOffset=-10)
    yield dict(expiresOffset=10)
    yield dict(expiresOffset=7500)
    yield dict(pulseOffset=-120)
    yield dict(pulseOffset=120)
    yield dict(pulseOffset=-40)
    for field in ("attempts", "failures", "findings", "revisions", "pending"):
        for value in (LIMITS[field], LIMITS[field] + 1):
            stats = dict(EMPTY, attempts=12)
            stats[field] = value
            yield dict(current=stats)
    for field in EMPTY:
        prior = dict(EMPTY, attempts=5)
        prior[field] = 3
        current = {**prior, field: 2}
        yield dict(prior=prior, current=current)
    yield dict(current=dict(EMPTY, merges=1))
    yield dict(current=dict(EMPTY, failures=1))
    yield dict(prior=dict(EMPTY, attempts=36), current=dict(EMPTY, attempts=60))


class TestMonitor:
    def __init__(self, directory):
        self.directory = directory
        self.control = directory / "operator"
        self.control.mkdir(parents=True)
        (self.control / "runtime-grants").mkdir()
        self.advice = directory / "advice"
        self.worker = directory / "mock-model"
        # Only the local test fixture can emulate a concurrent operator action.
        self.worker.write_text("""#!/bin/sh
set -eu
base=$(dirname "$FACTORY_MODEL_CONFIG")
if test -e "$base/pause"; then touch "$base/operator/pause"; fi
if test -e "$base/update"; then cp "$base/update" "$base/operator/policy.toml"; fi
cat "$FACTORY_MODEL_CONFIG"
""")
        self.worker.chmod(0o700)

    def call(self, action, advice, *args, receipt=None):
        self.advice.write_text(json.dumps({"decision": advice}))
        proc = subprocess.run(
            [MONITOR, action, "--control", self.control, "--decision-worker", self.worker,
             "--decision-config", self.advice, *args], capture_output=True, timeout=12,
            input=json.dumps(receipt) if receipt else None, text=True, check=False)
        if receipt and receipt["target"] == "supervisor":
            if proc.returncode and not proc.stdout and "invalid JSON input" in proc.stderr:
                return {"status": "blocked", "digest": receipt["digest"]}
            raise RuntimeError(f"unknown target must fail decoding: {proc}")
        proc.check_returncode()
        return json.loads(proc.stdout)

    def check(self, case):
        policy = "".join(f"auto_{target} = {str(case['auto']).lower()}\n"
                         for target in TARGETS if target not in ("factory", "runtime"))
        grant = self.control / "runtime-grants" / case["digest"]
        for path in (self.control / "pause", self.control / "approval", grant,
                     self.directory / "pause", self.directory / "update"):
            path.unlink(missing_ok=True)
        (self.control / "policy.toml").write_text(policy + f"max_attempts = {case['initialLimit']}\n")
        if case["pausedBefore"]:
            (self.control / "pause").touch()
        if case["pausedAfter"]:
            (self.directory / "pause").touch()
        if case["finalLimit"] != case["initialLimit"]:
            (self.directory / "update").write_text(policy + f"max_attempts = {case['finalLimit']}\n")
        if case["approval"]:
            (self.control / "approval").write_text(case["approval"] + "\n")
        if case["runtimeGrant"]:
            grant.write_text(case["runtimeGrant"] + "\n")
        receipt = {k: case[k] for k in ("target", "paths", "digest", "attempts", "fixed", "regressions")}
        response = self.call("check", case["advice"], receipt=receipt)
        if response["digest"] != case["digest"]:
            raise RuntimeError("monitor did not bind its verdict to the submitted digest")
        return response["status"]

    def watch(self, issuedOffset=-5, expiresOffset=120, pulseOffset=0, **changes):
        now = int(time.time())
        sample = dict(poll=20, maxAge=60, stalled=0, pulse=now + pulseOffset, paused=False, halted=False,
                      point="dispatch", advice="clear", status="allow", reason="healthy",
                      incident=None, issued=now + issuedOffset, expires=now + expiresOffset,
                      prior=EMPTY, current=EMPTY, cap=LIMITS)
        sample.update(changes)
        pause = self.control / "pause"
        pause.unlink(missing_ok=True)
        if sample["paused"]:
            pause.touch()
        audit, pulse, out = (self.directory / name for name in ("audit", "pulse", "out"))
        halt = audit.with_suffix(".halt")
        halt.unlink(missing_ok=True)
        if sample["halted"]:
            halt.touch()
        audit.write_text(json.dumps(dict(
            status=sample["status"], reason=sample["reason"], incident=sample["incident"],
            issued_at=sample["issued"], expires_at=sample["expires"], stats=sample["prior"])))
        pulse.write_text(json.dumps(dict(at=sample["pulse"], point=sample["point"], busy=False,
                                         progress=100, stats=sample["current"])))
        permit = self.call("watch", sample["advice"], "--once", "--heartbeat", pulse,
                           "--permit", out, "--audit-permit", audit, "--poll", str(sample["poll"]),
                           "--max-age", str(sample["maxAge"]))
        sample["now"] = permit["issued_at"]
        if permit != json.loads(out.read_text()):
            raise RuntimeError("published permit differs from the command output")
        return sample, (permit["status"], permit["expires_at"])


def compare(label, cases, observed, expected):
    if len(cases) != len(expected) or len(cases) != len(observed):
        raise RuntimeError(f"{label}: wrong number of results")
    for case, rust, lean in zip(cases, observed, expected):
        if rust != lean:
            raise RuntimeError(f"{label} differs on {case}: Rust {rust}, Lean {lean}")


def main():
    checks = list(candidates())
    with TemporaryDirectory() as directory:
        monitor = TestMonitor(Path(directory))
        verdicts = [monitor.check(case) for case in checks]
        # Clean operator state before sampling the watch process.
        monitor = TestMonitor(Path(directory) / "watch")
        watches, permits = zip(*(monitor.watch(**params) for params in samples()))
    graphs = list(session_graphs())
    data = json.dumps(dict(checks=checks, watches=watches, programs=list(map(unfold, graphs)))) + "\n"
    result = subprocess.run(["lean", "-DwarningAsError=true", "--run", "FactorySafety.lean"],
                            cwd=ROOT / "lean", text=True, input=data,
                            stdout=subprocess.PIPE, timeout=120)
    if result.returncode:
        raise RuntimeError(result.stdout)
    expected, (deadlines, admissions) = json.loads(result.stdout)
    compare("check", checks, verdicts, expected)
    compare("Pi session", graphs, list(map(permits_graph, graphs)), admissions)
    if len(watches) != len(deadlines):
        raise RuntimeError("wrong number of Lean deadlines")
    compare("watch", watches, permits,
            [("allow" if end > w["now"] else "blocked", end) for end, w in zip(deadlines, watches)])
    print(f"Lean proofs passed. Monitor conformance: {len(checks)} candidates, "
          f"{len(watches)} supervised checkpoints. Pi: {len(graphs)} graphs × 4 budgets.")


if __name__ == "__main__":
    main()
