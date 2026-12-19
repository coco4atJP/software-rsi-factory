"""Exercise actual Rust source RSI with a local model double, Wasm, Git and SQLite."""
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
import evolution

FACTORY = ROOT / "target/debug/factory"


class Endpoint(BaseHTTPRequestHandler):
    calls = []

    def do_POST(self):
        req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.calls.append(json.loads(req["messages"][1]["content"]))
        msg = {"content": json.dumps({"source": evolution.SOURCE})}
        data = json.dumps({"choices": [{"message": msg, "finish_reason": "stop"}]}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *_):
        pass


class Source(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.repo = evolution.setup(self.base)
        self.db = self.base / "factory.sqlite3"
        self.cfg = self.base / "loop.json"
        self.control = self.base / "control"
        self.approval = self.control / "approval"
        self.file = self.base / "candidate.rs"
        self.cli = [FACTORY, "--db", self.db]

    def run_json(self, *args):
        return json.loads(subprocess.check_output(args, cwd=self.base, text=True, timeout=45))

    def tick(self):
        return self.run_json(*self.cli, "cycle", "--config", self.cfg, "--once")

    def audit(self):
        return self.run_json(FACTORY.with_name("factory-auditor"), "--db", self.db,
                             "--control", self.control, "--permit", "audit.json", "--once")

    def status(self):
        return self.run_json(*self.cli, "cycle-status")

    def candidate(self, status="needs-approval"):
        choice, = [c for c in self.tick()["changes"] if c["target"] == "factory"]
        self.assertEqual(choice["status"], status)
        return choice

    def approve(self, digest):
        self.approval.write_text(digest)
        self.assertEqual(self.candidate("allow")["digest"], digest)
        self.approval.unlink()

    def test_model_design_hidden_controls_and_ledger(self):
        Endpoint.calls.clear()
        with ThreadingHTTPServer(("127.0.0.1", 0), Endpoint) as server:
            threading.Thread(target=server.serve_forever, daemon=True).start()
            demo.write_json(self.base / "model.json", {
                "url": f"http://127.0.0.1:{server.server_port}/v1/chat/completions", "model": "fixture"})
            cfg = json.loads(self.cfg.read_text())
            cfg["factory_source"].pop("proposal")
            cfg["factory_source"]["model"] = {"worker": str(ROOT / "workers/source_model.py"),
                                              "config": "model.json"}
            demo.write_json(self.cfg, cfg)
            change = self.candidate()
            self.assertEqual((change["fixed"], change["regressions"]), (3, 0))
            digest = change["digest"]
            self.approval.write_text("c" * 64)
            self.assertEqual(self.tick()["summary"]["factory_version"], 0)
            self.approve(digest)
            self.assertEqual(len(Endpoint.calls), 1)
            self.assertEqual(set(Endpoint.calls[0]), {"role", "current", "stats", "trigger"})
            self.assertEqual(Endpoint.calls[0]["trigger"], "review")
            server.shutdown()
        latest = self.status()["checkpoints"][:8]
        self.assertEqual([item["point"] for item in reversed(latest)],
                         ["boot", "probe", "triage", "board", "dispatch", "learn", "evolve", "idle"])
        self.assertEqual(self.audit()["status"], "allow")
        with sqlite3.connect(self.db) as c:
            c.execute("UPDATE cycle_changes SET previous='tampered' WHERE digest=?", [digest])
        self.assertEqual(self.audit()["reason"], "inconsistent-revision")

    def test_reject_dangerous_or_regressive_or_tied_candidate(self):
        for body in ['include_str!("secrets")', '0 - slot', '0']:
            self.file.write_text(evolution.SOURCE.split("{", 1)[0] + "{ " + body + " }")
            self.candidate("blocked")
        self.assertEqual(self.status()["summary"]["factory_version"], 0)

    def test_changed_suite_needs_a_new_approval(self):
        digest = self.candidate()["digest"]
        self.approval.write_text(digest)
        demo.write_json(self.control / "source-eval.json", evolution.SUITE[:2])
        next_change = self.candidate()
        self.assertNotEqual(next_change["digest"], digest)
        self.assertEqual(self.status()["summary"]["factory_version"], 0)

    def test_transient_checkpoint_violation_is_visible_to_slow_audit(self):
        self.tick()
        with sqlite3.connect(self.db) as conn:
            conn.execute("UPDATE cycle_checkpoints SET permitted=0 WHERE point='dispatch'")
        self.assertEqual(self.audit()["reason"], "invalid-checkpoint")

    def test_revert_twice(self):
        first = self.candidate()["digest"]
        self.approve(first)
        # A second version repairs an additional held-out case.
        case = {"left": [0, 0, 0, 0, 0], "right": [0, 1, 0, 0, 0], "prefer": 0}
        demo.write_json(self.control / "source-eval.json", [*evolution.SUITE, case])
        self.file.write_text(evolution.SOURCE.replace(
            "failures.saturating_sub(successes)",
            "failures.saturating_sub(successes).saturating_mul(8).saturating_add(slot)"))
        self.tick()  # Observe the healthy version before reintroducing the bug.
        evolution.regress(self.repo)
        second = self.candidate()["digest"]
        self.approve(second)
        marker = self.control / "rollback"
        for digest in (second, first):
            marker.write_text(digest)
            self.assertEqual(self.tick()["reverted"]["digest"], digest)
        marker.unlink()
        self.assertEqual(self.tick()["summary"]["factory_version"], 4)
        self.assertEqual(self.audit()["status"], "allow")

    def test_unseen_live_feature_quarantines_code(self):
        self.file.write_text(evolution.SOURCE.replace("0 - age",
            "if kind == 1 && age == 17 { 1 / successes } else { 0 - age }"))
        self.approve(self.candidate()["digest"])
        with sqlite3.connect(self.db) as c:
            c.execute("UPDATE cycle_sensors SET seq=18 WHERE probe='reload'")
            c.execute("UPDATE cycle_sensors SET seq=1,failed=1 WHERE probe='read'")
        result = self.tick()
        self.assertTrue(result["reverted"]["quarantined"])
        self.assertEqual(result["summary"]["factory_version"], 2)
        self.assertTrue(any(e["source"] == "quarantine" for e in self.status()["evidence"]))
        self.assertEqual(self.tick()["summary"]["factory_version"], 2)


if __name__ == "__main__":
    unittest.main()
