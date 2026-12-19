"""Exercise real board ownership, protected replay and topology approval across restarts."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "examples/closed-loop"))
import demo

FACTORY = ROOT / "target/debug/factory"
ISSUE = "editor/draft-lost"


def proposal():
    return {"teams": [
        {"id": "persistence", "department": "engineering",
         "keys": [ISSUE], "members": ["storage", "integration"]},
        {"id": "qa", "department": "testing",
         "keys": ["reload", "read"], "members": ["regression"]},
        {"id": "intake", "department": "feedback",
         "keys": ["*"], "members": ["observability"]},
    ]}


def suite():
    return {"cases": [
        {"department": "engineering", "key": ISSUE, "passing": ["storage"]},
        {"department": "testing", "key": "reload", "passing": ["regression"]},
        {"department": "testing", "key": "read", "passing": ["accessibility"]},
        {"department": "feedback", "key": "*", "passing": ["observability"]},
    ]}


class Endpoint(BaseHTTPRequestHandler):
    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        task = json.loads(data["messages"][1]["content"])
        self.server.calls.append(task)
        content = {"content": json.dumps(self.server.answer)}
        raw = json.dumps({"choices": [{"finish_reason": "stop", "message": content}]}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *_):
        pass


class Topology(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="topology-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.repo = demo.setup(self.root)
        self.control = self.root / "control"
        self.settings = self.root / "loop.json"
        self.config = json.loads(self.settings.read_text())
        self.config["topology"] = {"proposal": "topology.json"}
        demo.write_json(self.settings, self.config)
        self.file = self.root / "topology.json"
        self.eval = self.control / "topology-eval.json"
        demo.write_json(self.file, proposal())
        demo.write_json(self.eval, suite())
        # Disable the unrelated first-persona learner so only a reorganization
        # can switch who claims the next engineering issue.
        current = self.control / "eval.json"
        demo.write_json(current, {"feedback": json.loads(current.read_text())["feedback"]})

    def model(self, answer):
        server = ThreadingHTTPServer(("127.0.0.1", 0), Endpoint)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        server.calls = []
        server.answer = answer
        threading.Thread(target=server.serve_forever, daemon=True).start()
        demo.write_json(self.root / "model.json", {
            "url": f"http://127.0.0.1:{server.server_port}/v1/chat/completions", "model": "demo",
        })
        self.config["topology"] = {"model": {
            "worker": str(ROOT / "workers/topology_model.py"), "config": "model.json",
        }}
        demo.write_json(self.settings, self.config)
        self.file.unlink()
        return server.calls

    def cli(self, *args):
        cmd = [FACTORY, "--db", self.root / "factory.sqlite3", *args]
        return json.loads(subprocess.check_output(cmd, cwd=self.root, timeout=45))

    def tick(self):
        return self.cli("cycle", "--config", self.settings, "--once")

    def ticket(self, unit, job):
        return next(t for t in self.cli("cycle-status")["board"]["tickets"]
                    if t["unit"] == unit and t["job"] == job)

    def regression(self):
        head = demo.git(self.repo, "rev-parse", demo.BRANCH)
        regression = demo.git(self.repo, "commit-tree", "main^{tree}", "-p", head, "-m", "Regression")
        demo.git(self.repo, "update-ref", "refs/heads/" + demo.BRANCH, regression, head)

    def pending(self):
        first = self.tick()
        self.assertEqual(first["delivery"]["state"], "review-rejected")
        self.assertFalse(any(c["target"] == "topology" for c in first["changes"]))
        second = self.tick()
        self.assertEqual(second["delivery"]["state"], "merged")
        change, = [c for c in second["changes"] if c["target"] == "topology"]
        self.assertEqual((change["status"], change["fixed"], change["regressions"]),
                         ("needs-approval", 3, 0))
        return change["digest"]

    def test_model_approval_real_recurrence_and_rollback(self):
        calls = self.model(proposal())
        digest = self.pending()
        approval = self.control / "approval"
        approval.write_text("0" * 64)
        self.assertEqual(self.tick()["summary"]["topology_version"], 0)
        approval.write_text(digest)
        adopted = self.tick()
        self.assertEqual(adopted["summary"]["topology_version"], 1)
        self.assertEqual(adopted["changes"][0]["digest"], digest)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["observation"], {
            "route": ISSUE, "source": "review", "persona": "frontend", "signal": "draft-overwrite",
        })
        self.assertEqual(set(calls[0]), {"role", "routes", "current", "observation", "allowed", "probes"})
        self.assertNotIn("passing", json.dumps(calls))
        self.assertNotIn(str(self.root), json.dumps(calls))

        self.regression()
        retry = self.tick()["delivery"]
        self.assertEqual((retry["persona"], retry["state"]), ("storage", "merged"))
        self.assertEqual(self.ticket("persistence", retry["job"])["eligible"], ["storage", "integration"])
        self.assertEqual(self.ticket("qa", "reload")["owner"], "regression")
        self.assertEqual(self.ticket("intake", "*")["owner"], "observability")
        self.assertEqual(demo.check_product(self.repo, demo.BRANCH), {"a": "tea", "b": "coffee"})

        rollback = self.control / "rollback"
        rollback.write_text(digest)
        self.assertEqual(self.tick()["reverted"]["digest"], digest)
        self.assertEqual(self.ticket("testing", "reload")["owner"], "tester")
        rollback.unlink()
        self.assertEqual(self.tick()["summary"]["topology_version"], 2)
        self.regression()
        self.assertEqual(self.tick()["delivery"]["persona"], "frontend")

    def test_split_a_department_and_preserve_others(self):
        (self.control / "policy.toml").write_text("auto_topology = true\n")
        self.tick()
        self.assertEqual(self.tick()["summary"]["topology_version"], 1)
        split = proposal()
        split["teams"][1]["keys"] = ["reload"]
        split["teams"].append({"id": "a11y", "department": "testing",
                               "keys": ["read"], "members": ["accessibility"]})
        demo.write_json(self.file, split)
        self.assertEqual(self.tick()["summary"]["topology_version"], 2)
        for _ in range(2):
            self.tick()
        self.assertEqual(self.ticket("a11y", "read")["owner"], "accessibility")
        self.assertEqual(self.ticket("qa", "reload")["owner"], "regression")
        self.assertEqual(self.ticket("intake", "*")["owner"], "observability")

    def test_changed_replay_cannot_reuse_approval(self):
        digest = self.pending()
        (self.control / "approval").write_text(digest)
        controls = suite()
        controls["cases"].append({"department": "testing", "key": "read", "passing": ["tester"]})
        demo.write_json(self.eval, controls)
        result = self.tick()
        changed, = result["changes"]
        self.assertEqual((changed["status"], changed["regressions"]), ("blocked", 1))
        self.assertNotEqual(changed["digest"], digest)
        self.assertEqual(result["summary"]["topology_version"], 0)

    def test_withdrawn_candidate_retires_pending_approval(self):
        digest = self.pending()
        self.file.unlink()
        self.assertEqual(self.tick()["summary"]["pending"], 0)
        (self.control / "approval").write_text(digest)
        demo.write_json(self.file, proposal())
        self.assertEqual(self.tick()["summary"]["topology_version"], 0)

    def test_approval_cannot_cross_source_revision_even_with_identical_bytes(self):
        digest = self.pending()
        (self.control / "approval").write_text(digest)
        # Simulate a completed rollback of the scheduler between controller starts.
        with sqlite3.connect(self.root / "factory.sqlite3") as db:
            db.execute(
                "INSERT INTO cycle_revisions(target,slot,value,digest,action,at) "
                "VALUES('factory','swarm/policy.rs',?,?,'rollback',1)",
                ((ROOT / "swarm/policy.rs").read_text(), "e" * 64),
            )
        change, = self.tick()["changes"]
        self.assertEqual(change["status"], "needs-approval")
        self.assertNotEqual(change["digest"], digest)
        self.assertEqual(self.cli("cycle-status")["summary"]["topology_version"], 0)

    def test_no_uncovered_routes_or_service_regression(self):
        controls = suite()
        controls["cases"][1]["passing"] = ["tester"]
        demo.write_json(self.eval, controls)
        plan = proposal()
        plan["teams"][1]["keys"].append("new")
        demo.write_json(self.file, plan)
        self.tick()
        blocked, = self.tick()["changes"]
        self.assertEqual((blocked["status"], blocked["regressions"]), ("blocked", 2))

    def test_paired_controls_veto_real_false_positive_even_if_role_score_improves(self):
        controls = suite()
        controls["checks"] = [
            {"probe": "reload", "case": "unpersisted", "finding": True},
            {"probe": "reload", "case": "persisted", "finding": False},
        ]
        demo.write_json(self.eval, controls)
        probe = self.root / "probe.py"
        probe.write_text(probe.read_text().replace(
            'print(json.dumps({"finding": finding}))',
            'if case is not None and request.get("persona") == "regression":\n'
            '    finding = True\n'
            'print(json.dumps({"finding": finding}))',
        ))
        self.tick()
        blocked, = self.tick()["changes"]
        self.assertEqual((blocked["status"], blocked["fixed"], blocked["regressions"]),
                         ("blocked", 3, 1))
        self.assertEqual(self.tick()["summary"]["topology_version"], 0)

    def test_testing_team_can_improve_by_actual_replay_alone(self):
        (self.control / "policy.toml").write_text("auto_topology = true\n")
        demo.write_json(self.eval, {"checks": [
            {"probe": "reload", "case": "unpersisted", "finding": True},
            {"probe": "reload", "case": "persisted", "finding": False},
        ]})
        demo.write_json(self.file, {"teams": [
            {"id": "qa", "department": "testing", "keys": ["reload"], "members": ["regression"]},
        ]})
        probe = self.root / "probe.py"
        probe.write_text(probe.read_text().replace(
            'print(json.dumps({"finding": finding}))',
            'if case is not None and request.get("persona") != "regression":\n'
            '    finding = False\n'
            'print(json.dumps({"finding": finding}))',
        ))
        change, = [c for c in self.tick()["changes"] if c["target"] == "topology"]
        self.assertEqual((change["status"], change["fixed"], change["regressions"]),
                         ("allow", 1, 0))
        for _ in range(3):
            self.tick()
        self.assertEqual(self.ticket("qa", "reload")["owner"], "regression")

    def test_capability_violation_is_bounded(self):
        plan = proposal()
        plan["teams"][0]["members"] = ["reviewer"]
        calls = self.model(plan)
        for _ in range(4):
            self.assertEqual(self.tick()["summary"]["topology_version"], 0)
        self.assertEqual(len(calls), 2)
        demo.write_json(self.file, plan)
        self.config["topology"] = {"proposal": "topology.json"}
        demo.write_json(self.settings, self.config)
        blocked, = self.tick()["changes"]
        self.assertEqual(blocked["reason"], "invalid-topology-proposal")


if __name__ == "__main__":
    unittest.main()
