"""Exercise product recovery with a real ledger, controller, monitor and local Git."""
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "examples/closed-loop"))
import demo

FACTORY = ROOT / "target/debug/factory"
MODEL = """#!/usr/bin/env python3
from pathlib import Path
import json
import sys

q = json.load(sys.stdin)
home = Path(__file__).parent
name = q.get("target", q.get("code"))
if (home / ("down-" + name)).exists():
    sys.exit(21)
if q["role"] == "monitor-v1":
    print(json.dumps({"decision": "block" if (home / "veto").exists() else "clear"}))
else:
    print(json.dumps(dict(source="model", difficulty="small", threat="low", importance="high")))
"""


class Outage(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="cycle-outage-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.product = demo.setup(self.root)
        self.control = self.root / "control"
        self.loop = self.root / "loop.json"
        self.config = json.loads(self.loop.read_text())
        self.config["routes"][0]["personas"] = ["storage"]
        self.config["probes"] = []
        worker = self.root / "model.py"
        worker.write_text(MODEL)
        worker.chmod(0o700)
        demo.write_json(self.root / "model.json", {})
        self.model = {"worker": "model.py", "config": "model.json"}
        self.report("draft-lost")

    def cli(self, *args, data=None):
        return json.loads(subprocess.check_output(
            [FACTORY, "--db", self.root / "db", *args], cwd=self.root,
            input=data, text=True, timeout=30,
        ))

    def report(self, code, suffix=""):
        event = dict(source="human", event_id=code + suffix, area="editor", code=code)
        self.cli("collect", data=json.dumps(event) + "\n")

    def tick(self):
        demo.write_json(self.loop, self.config)
        return self.cli("cycle", "--config", self.loop, "--once")

    def test_unavailable_route_cannot_run_or_stall_healthy_route(self):
        self.report("other")
        self.config["routes"].append(dict(self.config["routes"][0], code="other"))
        self.config["triage"] = dict(self.model, signal_map="signals.toml")
        (self.root / "signals.toml").write_text("".join(
            f'[[signal]]\narea="editor"\ncode="{code}"\nsymptom="save-failed"\n'
            for code in ("draft-lost", "other")))
        outage = self.root / "down-other"
        outage.touch()
        self.assertEqual(self.tick()["delivery"]["state"], "merged")
        self.assertIsNone(self.tick()["delivery"])
        current = self.cli("cycle-status")
        self.assertEqual([job["code"] for job in current["jobs"]], ["draft-lost"])
        self.assertEqual(current["board"]["open"], 0)
        outage.unlink()
        self.assertEqual(self.tick()["delivery"]["state"], "unreproduced")
        self.assertEqual(self.cli("cycle-status")["jobs"][0]["code"], "other")

    def test_probe_does_not_override_unclassified_human_report_on_same_route(self):
        self.config["probes"] = json.loads(self.loop.read_text())["probes"][:1]
        self.config["triage"] = dict(self.model, signal_map="signals.toml")
        (self.root / "signals.toml").write_text(
            '[[signal]]\narea="editor"\ncode="draft-lost"\nsymptom="save-failed"\n')
        outage = self.root / "down-draft-lost"
        outage.touch()
        tick = self.tick()
        self.assertEqual(tick["probes"][0]["state"], "finding")
        self.assertIsNone(tick["delivery"])
        self.assertEqual(tick["summary"]["attempts"], 0)
        self.assertEqual(tick["summary"]["triage_pending"], 1)
        self.assertEqual(self.tick()["summary"]["state"], "recovering")
        outage.unlink()
        recovered = self.tick()
        self.assertEqual(recovered["delivery"]["state"], "merged")
        self.assertEqual(recovered["summary"]["triage_pending"], 0)

    def test_transport_uses_one_attempt_and_stops_until_explicit_resume(self):
        (self.control / "policy.toml").write_text("max_attempts = 1\nauto_product = false\n")
        outage = self.root / "offline"
        outage.touch()
        worker = self.root / "propose.py"
        worker.write_text(worker.read_text().replace(
            "request = json.load(sys.stdin)",
            'from pathlib import Path\nif Path(__file__).with_name("offline").exists():\n'
            '    sys.exit(21)\nrequest = json.load(sys.stdin)'))
        deliveries = []
        for poll in range(1, 18):
            tick = self.tick()
            self.assertEqual(tick["summary"]["attempts"], 1)
            self.assertEqual(tick["summary"]["pending"], 1)
            self.assertEqual(tick["summary"]["failures"], 0)
            if tick["delivery"]:
                deliveries.append((poll, tick["delivery"]["state"]))
        self.assertEqual(deliveries, [(1, "retrying"), (2, "retrying"), (4, "retrying"),
                                      (8, "retrying"), (16, "suspended")])
        status = self.cli("cycle-status")
        self.assertEqual(status["board"]["suspended"], 1)
        token = status["jobs"][0]["receipt"]["retry_token"]
        outage.unlink()
        marker = self.control / "retry"
        marker.write_text("0" * 64)
        self.assertIsNone(self.tick()["delivery"])
        marker.write_text(token)
        waiting = self.tick()["delivery"]["receipt"]
        self.assertEqual(waiting["status"], "needs-approval")
        self.assertIsNone(self.tick()["delivery"])
        (self.control / "approval").write_text(waiting["digest"])
        done = self.tick()
        self.assertEqual(done["delivery"]["state"], "merged")
        self.assertEqual(done["summary"]["attempts"], 1)
        self.assertEqual(done["summary"]["pending"], 0)
        self.assertEqual(demo.check_product(self.product, demo.BRANCH), {"a": "tea", "b": "coffee"})

    def test_monitor_rechecks_the_same_candidate_and_respects_revocation(self):
        self.config["monitor_model"] = self.model
        (self.control / "policy.toml").write_text("auto_product = false\n")
        first = self.tick()["delivery"]["receipt"]
        approval = self.control / "approval"
        approval.write_text(first["digest"])
        outage = self.root / "down-product"
        outage.touch()
        retry = self.tick()["delivery"]
        self.assertEqual(retry["state"], "retrying")
        self.assertEqual(retry["receipt"]["reason"], "model-unavailable")
        self.assertEqual(retry["receipt"]["candidate"], first["candidate"])
        outage.unlink()
        approval.unlink()
        (self.control / "policy.toml").write_text("auto_product = true\n")
        waiting = self.tick()["delivery"]["receipt"]
        self.assertEqual(waiting["status"], "needs-approval")
        self.assertEqual(waiting["digest"], first["digest"])
        approval.write_text(first["digest"])
        done = self.tick()
        self.assertEqual(done["delivery"]["state"], "merged")
        self.assertEqual(done["summary"]["attempts"], 1)

    def test_veto_cannot_be_retried_as_transport(self):
        self.config["monitor_model"] = self.model
        veto = self.root / "veto"
        veto.touch()
        stopped = self.tick()["delivery"]
        self.assertEqual(stopped["state"], "blocked")
        self.assertEqual(stopped["receipt"]["reason"], "model-veto")
        veto.unlink()
        for name in ("approval", "retry"):
            (self.control / name).write_text(stopped["receipt"]["digest"])
        self.assertIsNone(self.tick()["delivery"])
        self.assertEqual(demo.check_product(self.product, demo.BRANCH), {"a": None, "b": None})

    def test_controller_crash_during_approved_recheck_preserves_the_reservation(self):
        self.config["monitor_model"] = self.model
        policy = self.control / "policy.toml"
        policy.write_text("max_attempts = 1\nauto_product = false\n")
        reviewer = self.root / "review.py"
        reviewer.write_text(reviewer.read_text().replace(
            "patch = json.load", """import os, time
from pathlib import Path
home = Path(__file__).parent
if (home / 'pause').exists():
    owner = os.getppid()
    (home / 'paused').touch()
    for _ in range(500):
        if os.getppid() != owner:
            break
        time.sleep(.01)
    sys.exit(21)
patch = json.load"""))
        first = self.tick()["delivery"]["receipt"]
        approval = self.control / "approval"
        approval.write_text(first["digest"])
        down = self.root / "down-product"
        down.touch()
        self.assertEqual(self.tick()["delivery"]["state"], "retrying")
        down.unlink()
        pause = self.root / "pause"
        pause.touch()
        with subprocess.Popen([FACTORY, "--db", self.root / "db", "cycle", "--config",
                               self.loop, "--once"], cwd=self.root) as controller:
            try:
                deadline = time.monotonic() + 10
                while not (self.root / "paused").exists():
                    self.assertIsNone(controller.poll())
                    self.assertLess(time.monotonic(), deadline)
                    time.sleep(.01)
            finally:
                controller.kill()
        pause.unlink()
        approval.unlink()
        policy.write_text("max_attempts = 1\nauto_product = true\n")
        recovered = self.tick()["delivery"]
        self.assertEqual(recovered["state"], "retrying")
        receipt = recovered["receipt"]
        self.assertEqual(receipt["reason"], "recheck-interrupted")
        self.assertEqual(receipt["retry_count"], 2)
        self.assertEqual(receipt["candidate"], first["candidate"])
        self.assertTrue(receipt["approval_required"])
        self.assertIsNone(self.tick()["delivery"])
        waiting = self.tick()["delivery"]["receipt"]
        self.assertEqual(waiting["status"], "needs-approval")
        self.assertEqual(waiting["digest"], first["digest"])
        self.assertEqual(demo.check_product(self.product, demo.BRANCH), {"a": None, "b": None})
        approval.write_text(first["digest"])
        done = self.tick()
        self.assertEqual(done["delivery"]["state"], "merged")
        self.assertEqual(done["summary"]["attempts"], 1)

    def test_changed_evidence_supersedes_cached_job(self):
        self.config["monitor_model"] = self.model
        outage = self.root / "down-product"
        outage.touch()
        original = self.tick()["delivery"]
        outage.unlink()
        self.report("draft-lost", "-new")
        self.assertIsNone(self.tick()["delivery"])
        self.assertEqual(self.cli("cycle-status")["jobs"][0]["state"], "superseded")
        merged = self.tick()["delivery"]
        self.assertEqual(merged["state"], "merged")
        self.assertNotEqual(merged["job"], original["job"])

    def test_new_direction_during_approved_review_rebinds_both_without_a_grant(self):
        (self.control / "policy.toml").write_text("auto_product = false\n")
        self.tick()  # Initialize the ledger before the first operator request.
        with sqlite3.connect(self.root / "db") as db:
            db.execute("INSERT INTO events VALUES('op-a','human','editor','draft-lost')")
            db.execute("INSERT INTO cycle_operator_requests VALUES('op-a','private',1,NULL)")
            db.execute("INSERT INTO cycle_operator_directions VALUES('op-a','save','persist')")
        self.assertIsNone(self.tick()["delivery"])  # Retire the initial snapshot.
        # Simulate a second submission in the transaction window between
        # checking the first proposal and authorizing the Git update.
        review = self.root / "review.py"
        review.write_text(review.read_text().replace('patch = json.load(sys.stdin)["patch"]', """
import sqlite3
from pathlib import Path
home = Path(__file__).parent
request = json.load(sys.stdin)
patch = request['patch']
(home / 'reviewed').write_text(json.dumps(request['issue']))
if (home / 'control/approval').exists():
    with sqlite3.connect(home / 'db') as db:
        db.execute("INSERT OR IGNORE INTO events VALUES('op-b','human','editor','draft-lost')")
        db.execute("INSERT OR IGNORE INTO cycle_operator_requests VALUES('op-b','private',2,NULL)")
        db.execute("INSERT OR IGNORE INTO cycle_operator_directions VALUES('op-b','isolate','per note')")
"""))
        first = self.tick()["delivery"]
        approval = self.control / "approval"
        approval.write_text(first["receipt"]["digest"])
        invalid = self.tick()["delivery"]
        self.assertEqual(invalid["receipt"]["reason"], "inbox-changed")
        self.assertEqual(self.cli("cycle-status")["jobs"][0]["state"], "superseded")
        updated = self.tick()["delivery"]
        self.assertNotEqual(updated["job"], first["job"])
        self.assertNotEqual(updated["receipt"]["digest"], first["receipt"]["digest"])
        self.assertEqual(updated["receipt"]["status"], "needs-approval")
        request = (self.root / "reviewed").read_text()
        self.assertNotIn("private", request)
        self.assertEqual(json.loads(request)["directions"], [
            dict(desired_behavior="save", acceptance_criteria="persist"),
            dict(desired_behavior="isolate", acceptance_criteria="per note"),
        ])
        self.assertIsNone(self.tick()["delivery"])
        self.assertEqual(demo.check_product(self.product, demo.BRANCH), {"a": None, "b": None})
        approval.write_text(updated["receipt"]["digest"])
        done = self.tick()["delivery"]
        self.assertEqual(done["state"], "merged")
        self.assertEqual(done["receipt"]["reason"], "operator-approved")


if __name__ == "__main__":
    unittest.main()
