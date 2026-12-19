"""Run every sweep in a new process against a disposable product and durable ledger."""
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "examples/closed-loop"))
import demo
import evolution

FACTORY = ROOT / "target/debug/factory"


class Recurrence(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="factory-recurrence-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.product = demo.setup(self.root)
        self.db = self.root / "factory.sqlite3"
        self.loop = self.root / "loop.json"
        self.config = json.loads(self.loop.read_text())

    def tick(self):
        demo.write_json(self.loop, self.config)
        return json.loads(subprocess.check_output(
            [FACTORY, "--db", self.db, "cycle", "--config", self.loop, "--once"],
            cwd=self.root, timeout=45))

    def initial_fix(self):
        self.assertEqual(self.tick()["delivery"]["state"], "review-rejected")
        done = self.tick()
        self.assertEqual(done["delivery"]["state"], "merged")
        self.assertEqual(demo.check_product(self.product, demo.BRANCH), {"a": "tea", "b": "coffee"})
        return done

    def test_recurrence_before_any_healthy_sample(self):
        self.initial_fix()
        evolution.regress(self.product)
        result = self.tick()
        self.assertEqual(result["summary"]["merges"], 2)
        self.assertEqual(result["delivery"]["persona"], "storage")
        self.assertEqual(demo.check_product(self.product, demo.BRANCH), {"a": "tea", "b": "coffee"})
        self.assertIsNone(self.tick()["delivery"])
        with sqlite3.connect(self.db) as db:
            self.assertEqual(db.execute(
                "SELECT COUNT(*) FROM events WHERE source='agent-tester' AND code='draft-lost'"
            ).fetchone()[0], 2)

    def test_unresolved_failure_stays_deduplicated(self):
        policy = self.root / "control/policy.toml"
        policy.write_text("auto_swarm = false\n")
        self.initial_fix()
        evolution.regress(self.product)
        policy.write_text("max_attempts = 1\n")
        self.assertEqual(self.tick()["delivery"]["state"], "review-rejected")
        for _ in range(3):
            result = self.tick()
            self.assertIsNone(result["delivery"])
            self.assertEqual(result["summary"]["attempts"], 3)
        with sqlite3.connect(self.db) as db:
            self.assertEqual(db.execute(
                "SELECT COUNT(*) FROM cycle_evidence WHERE source='probe'"
            ).fetchone()[0], 2)

    def test_swarm_rollback_restores_live_ranking(self):
        result = self.initial_fix()
        digest = next(c["digest"] for c in result["changes"] if c["target"] == "swarm")
        marker = self.root / "control/rollback"
        marker.write_text(digest)
        self.assertEqual(self.tick()["reverted"]["digest"], digest)
        marker.unlink()
        self.config["routes"][0]["personas"] = ["storage", "frontend"]
        evolution.regress(self.product)
        result = self.tick()
        self.assertEqual(result["delivery"]["persona"], "storage")
        self.assertEqual(result["summary"]["swarm_version"], 2)

    def test_promotion_requires_additional_coverage(self):
        probes = self.config["probes"]
        self.config["probes"] = probes[:1]
        result = self.tick()
        self.assertEqual(result["summary"]["feedback_version"], 0)
        self.assertEqual(result["changes"], [])
        self.assertNotEqual(result["summary"]["state"], "blocked")
        # Introducing competition for the rotating slot changes the comparison.
        self.config["probes"] = probes
        self.assertEqual(self.tick()["summary"]["feedback_version"], 1)

    def monitor(self, mode):
        script = self.root / "monitor.py"
        script.write_text("""#!/usr/bin/env python3
import json, sys
from pathlib import Path
request = json.load(sys.stdin)
choice = Path(__file__).with_suffix('.mode').read_text() if request['target'] == 'feedback' else 'clear'
if choice == 'offline':
    sys.exit(21)
print(json.dumps(dict(decision=choice)))
""")
        script.chmod(0o700)
        model = self.root / "model.json"
        demo.write_json(model, {})
        self.config["monitor_model"] = dict(worker=str(script), config=str(model))
        flag = script.with_suffix(".mode")
        flag.write_text(mode)
        return flag

    def retry_monitor(self, flag):
        flag.write_text("clear")
        # Simulate elapsed cooldown without a wall clock wait.
        with sqlite3.connect(self.db) as db:
            db.execute("UPDATE cycle_changes SET at=at-60 WHERE target='feedback'")
        return self.tick()

    def test_feedback_monitor_recovers_without_new_event(self):
        flag = self.monitor("offline")
        change, = self.tick()["changes"]
        self.assertEqual(change["reason"], "model-unavailable")
        result = self.retry_monitor(flag)
        promoted = next(c for c in result["changes"] if c["target"] == "feedback")
        self.assertEqual(promoted["digest"], change["digest"])
        self.assertEqual(promoted["status"], "allow")

    def test_feedback_monitor_veto_is_final(self):
        flag = self.monitor("block")
        change, = self.tick()["changes"]
        self.assertEqual(change["reason"], "model-veto")
        result = self.retry_monitor(flag)
        self.assertEqual(result["summary"]["feedback_version"], 0)

    def test_pending_feedback_still_requires_regular_approval_after_outage(self):
        flag = self.monitor("clear")
        control = self.root / "control"
        (control / "policy.toml").write_text("auto_feedback = false\n")
        candidate, = self.tick()["changes"]
        digest = candidate["digest"]
        self.assertEqual(candidate["status"], "needs-approval")
        approval = control / "approval"
        approval.write_text(digest)
        flag.write_text("offline")
        change = next(c for c in self.tick()["changes"] if c["target"] == "feedback")
        self.assertEqual(change["reason"], "model-unavailable")
        self.assertEqual(change["status"], "needs-approval")
        approval.rename(self.root / "old")
        (control / "policy.toml").write_text("auto_feedback = true\n")
        self.assertEqual(self.retry_monitor(flag)["summary"]["feedback_version"], 0)
        approval.symlink_to(self.root / "old")
        self.assertEqual(self.tick()["summary"]["feedback_version"], 0)
        approval.unlink()
        approval.write_text(digest + " " * 4096)
        self.assertEqual(self.tick()["summary"]["feedback_version"], 0)
        approval.write_text(digest)
        self.assertEqual(self.tick()["summary"]["feedback_version"], 1)


if __name__ == "__main__":
    unittest.main()
