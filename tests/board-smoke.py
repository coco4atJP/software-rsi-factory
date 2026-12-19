"""Real board CLI, controller, independent monitor, workers, SQLite and Git."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "examples/closed-loop"))
import demo

FACTORY = ROOT / "target/debug/factory"


class Board(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="factory-board-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.repo = demo.setup(self.root)
        self.control = self.root / "control"
        self.db = self.root / "factory.sqlite3"
        self.cfg = self.root / "loop.json"
        self.config = json.loads(self.cfg.read_text())
        self.config["manual_claims"] = True
        demo.write_json(self.cfg, self.config)
        self.base = self.head()

    def head(self):
        return demo.git(self.repo, "rev-parse", demo.BRANCH)

    def cli(self, *args, ok=True, data=None):
        result = subprocess.run(
            [FACTORY, "--db", self.db, *args], cwd=self.root, capture_output=True,
            timeout=45, input=data, text=True,
        )
        if ok is None:
            return result.returncode
        self.assertEqual(result.returncode == 0, ok, result.stderr)
        return json.loads(result.stdout) if ok else result.stderr

    def board(self, action="list", ticket=None, persona=None, **kw):
        args = ["board", "--config", self.cfg, action]
        if ticket:
            args += ["--ticket", ticket, "--persona", persona]
        return self.cli(*args, **kw)

    def tick(self, **kw):
        return self.cli("cycle", "--config", self.cfg, "--once", **kw)

    def current(self):
        tickets = self.board()["tickets"]
        item, = [t for t in tickets if t["state"] in {"open", "claimed", "waiting"}]
        return item

    def test_policy_only_change_reposts_same_evidence_and_requires_fresh_approval(self):
        (self.control / "policy.toml").write_text("auto_product = false\n")
        self.tick()
        seen = set()
        for policy in ("timeout-alias-v2", "exact-v1", None):
            ticket = self.current()["ticket"]
            self.assertNotIn(ticket, seen)
            seen.add(ticket)
            self.board("claim", ticket, "storage")
            receipt = self.tick()["delivery"]["receipt"]
            self.assertEqual(receipt["status"], "needs-approval")
            self.assertEqual(self.head(), self.base)
            (self.control / "approval").write_text(receipt["digest"])
            if policy:
                with sqlite3.connect(self.db) as c:
                    c.execute("UPDATE config SET policy=? WHERE slot=1", (policy,))
                self.tick()
                self.tick()
                self.assertEqual(self.board()["open"], 1)
                self.assertEqual(self.board()["waiting"], 0)
        self.assertEqual(self.tick()["delivery"]["state"], "merged")

    def test_audit_during_proposal_sees_the_committed_attempt(self):
        self.config.pop("manual_claims")
        self.config["routes"][0]["personas"] = ["storage"]
        self.config["watch"] = {"permit": "permit.json", "heartbeat": "pulse.json"}
        demo.write_json(self.cfg, self.config)
        self.assertEqual(self.tick()["summary"]["state"], "paused")
        worker = self.root / "propose.py"
        lines = worker.read_text().splitlines(keepends=True)
        lines.insert(1, """
import pathlib, time
here = pathlib.Path(__file__).parent
(here / "ready").touch()
for _ in range(600):
    if (here / "go").exists():
        break
    time.sleep(0.02)
else:
    raise TimeoutError("test barrier")
""")
        worker.write_text("".join(lines))

        def renew(count):
            lease = json.loads(subprocess.check_output([
                FACTORY.with_name("factory-auditor"), "--db", self.db, "--control", self.control,
                "--permit", self.root / "audit.json", "--once"], timeout=10))
            self.assertEqual(lease["stats"]["attempts"], count)
            permit = json.loads(subprocess.check_output([
                FACTORY.with_name("factory-monitor"), "watch", "--control", self.control,
                "--audit-permit", self.root / "audit.json", "--heartbeat", self.root / "pulse.json",
                "--permit", self.root / "permit.json", "--once"], timeout=10))
            self.assertEqual(permit["status"], "allow", permit)

        renew(0)
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(self.tick)
            try:
                for _ in range(400):
                    if (self.root / "ready").exists():
                        break
                    time.sleep(0.02)
                self.assertTrue((self.root / "ready").exists())
                renew(1)
            finally:
                (self.root / "go").touch()
            result = pending.result(timeout=15)
        self.assertEqual(result["delivery"]["state"], "merged")
        self.assertEqual(result["summary"]["attempts"], 1)

    def test_lease_race_and_approval_binds_claimed_persona(self):
        self.assertEqual(self.board()["tickets"], [])
        (self.control / "policy.toml").write_text("auto_product = false\n")
        result = self.tick()
        self.assertIsNone(result["delivery"])
        self.assertEqual(result["summary"]["pending"], 1)
        card = self.current()
        self.assertEqual(card["eligible"], ["frontend", "storage"])
        ticket = card["ticket"]
        self.board("claim", ticket, "reviewer", ok=False)
        (self.control / "pause").touch()
        self.board("claim", ticket, "frontend", ok=False)
        (self.control / "pause").unlink()
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda who: self.board("claim", ticket, who, ok=None),
                                    card["eligible"]))
        self.assertEqual(results.count(0), 1)
        winner = self.current()["owner"]
        loser = next(who for who in card["eligible"] if who != winner)
        self.board("release", ticket, loser, ok=False)
        self.board("release", ticket, winner)
        self.board("claim", ticket, "frontend")
        with sqlite3.connect(self.db) as c:
            c.execute("UPDATE cycle_board SET expires_at=1 WHERE ticket=?", (ticket,))
        self.assertEqual(self.current()["state"], "open")
        claimed = self.board("claim", ticket, "storage")
        self.assertEqual(claimed["claimed"], 1)
        self.assertTrue(any(e["event"] == "expired" for e in claimed["events"]))
        delivery = self.tick()["delivery"]
        self.assertEqual(delivery["persona"], "storage")
        receipt = delivery["receipt"]
        self.assertEqual(receipt["status"], "needs-approval")
        self.assertEqual(self.current()["state"], "waiting")
        self.assertEqual(self.head(), self.base)
        self.board("release", ticket, "storage", ok=False)
        self.board("claim", ticket, "frontend", ok=False)
        (self.control / "approval").write_text(receipt["digest"])
        approved = self.tick()
        self.assertEqual(approved["delivery"]["persona"], "storage")
        self.assertEqual(approved["summary"]["attempts"], 1)
        self.assertEqual(self.head(), receipt["head"])
        self.assertEqual(self.board()["waiting"], 0)

    def test_new_same_kind_evidence_retires_a_waiting_approval(self):
        (self.control / "policy.toml").write_text("auto_product = false\n")
        self.config["probes"] = []
        demo.write_json(self.cfg, self.config)
        for event in ("first", "later"):
            self.cli("collect", data=json.dumps({"event_id": event, "area": "editor",
                     "code": "draft-lost", "source": "human"}) + "\n")
            self.assertIsNone(self.tick()["delivery"])
            if event == "later":
                self.assertEqual(self.board()["waiting"], 0)
                self.assertEqual(self.cli("cycle-status")["jobs"][0]["state"], "superseded")
                self.tick()  # Post work for the new evidence set.
            self.board("claim", self.current()["ticket"], "storage")
            receipt = self.tick()["delivery"]["receipt"]
            self.assertEqual(receipt["status"], "needs-approval")
            self.assertEqual(self.head(), self.base)
            if event == "first":
                (self.control / "approval").write_text(receipt["digest"])
            else:
                self.assertNotEqual(receipt["digest"], (self.control / "approval").read_text())

    def test_review_handoff_fresh_ticket_and_automatic_test_department(self):
        self.tick()
        ticket = self.current()["ticket"]
        self.board("claim", ticket, "frontend")
        result = self.tick()
        self.assertEqual(result["delivery"]["state"], "review-rejected")
        retry = self.current()
        self.assertNotEqual(ticket, retry["ticket"])
        self.assertEqual(retry["eligible"], ["storage"])
        self.assertEqual(retry["attempt"], 2)
        self.board("claim", ticket, "storage", ok=False)
        self.board("claim", retry["ticket"], "frontend", ok=False)
        self.assertIsNone(self.tick()["delivery"])
        self.board("claim", retry["ticket"], "storage")
        self.assertEqual(self.tick()["delivery"]["state"], "merged")
        self.assertNotEqual(self.head(), self.base)
        board = self.cli("cycle-status")["board"]
        self.assertEqual(board["open"], 0)
        self.assertEqual(board["claimed"], 0)
        self.assertEqual({e["department"] for e in board["events"]},
                         {"testing", "engineering", "feedback"})
        self.assertTrue(any(e["event"] == "handoff" and e["detail"]["source"] == "review"
                            and e["detail"]["signal"] == "draft-overwrite" for e in board["events"]))
        self.assertTrue(any(e["event"] == "finished" and e["department"] == "testing"
                            and e["detail"]["outcome"] == "finding" for e in board["events"]))
        self.assertTrue(any(e["event"] == "finished" and e["department"] == "feedback"
                            and e["detail"]["changes"] > 0 for e in board["events"]))

    def test_report_between_attempts_is_consumed_once_and_recurrence_is_new(self):
        self.config.pop("manual_claims")
        demo.write_json(self.cfg, self.config)
        first = self.tick()["delivery"]
        self.assertEqual(first["state"], "review-rejected")
        self.cli("collect", data=json.dumps({"event_id": "late-human", "area": "editor",
                 "code": "draft-lost", "source": "human"}) + "\n")
        second = self.tick()["delivery"]
        self.assertEqual((second["job"], second["state"]), (first["job"], "merged"))
        for _ in range(2):
            idle = self.tick()
            self.assertIsNone(idle["delivery"])
            self.assertEqual(idle["summary"]["attempts"], 2)
            self.assertEqual(idle["summary"]["pending"], 0)
        self.assertEqual(len(self.cli("cycle-status")["jobs"]), 1)
        fixed = self.head()
        regressed = demo.git(self.repo, "commit-tree", "main^{tree}", "-p", fixed,
                             "-m", "A separate recurrence of the same symptom")
        demo.git(self.repo, "update-ref", "refs/heads/" + demo.BRANCH, regressed, fixed)
        again = self.tick()
        self.assertEqual(again["delivery"]["state"], "merged")
        self.assertNotEqual(again["delivery"]["job"], first["job"])
        self.assertEqual(again["summary"]["attempts"], 3)
        self.assertEqual(again["summary"]["merges"], 2)

    def test_stale_offer_and_topology_change_revoke_claims(self):
        self.tick()
        ticket = self.current()["ticket"]
        self.board("claim", ticket, "storage")
        self.config["routes"][0]["personas"] = ["frontend"]
        demo.write_json(self.cfg, self.config)
        self.assertIsNone(self.tick()["delivery"])
        self.assertEqual(self.current()["eligible"], ["frontend"])
        self.assertEqual(self.board()["claimed"], 0)
        self.board("claim", ticket, "frontend")
        self.cli("collect", data=json.dumps({"event_id": "new-evidence", "area": "editor",
                 "code": "draft-lost", "source": "human"}) + "\n")
        self.assertIsNone(self.tick()["delivery"])
        self.assertNotEqual(self.current()["ticket"], ticket)
        self.assertEqual(self.board()["claimed"], 0)
        self.assertEqual(self.head(), self.base)

    def picker(self, script):
        self.config.pop("manual_claims", None)
        self.config["board_worker"] = "pick.py"
        demo.write_json(self.cfg, self.config)
        worker = self.root / "pick.py"
        worker.write_text(
            "#!/usr/bin/env python3\nimport json, sys, subprocess\n"
            "req = json.load(sys.stdin)\nassert req['role'] == 'pick-ticket'\n"
            "offers = req['offers']\n"
            "assert all(set(o) == {'ticket','area','code','attempt','priority','eligible'} for o in offers)\n"
            + script + "\n"
        )
        worker.chmod(0o700)

    def test_picker_can_select_an_issue_and_abstain_but_not_invent_work(self):
        self.config["probes"] = []
        self.config["routes"].append(dict(self.config["routes"][0], code="draft-empty"))
        for code in ("draft-lost", "draft-empty"):
            self.cli("collect", data=json.dumps({"event_id": code, "area": "editor",
                     "code": code, "source": "human"}) + "\n")
        self.picker('print("null")')
        self.assertIsNone(self.tick()["delivery"])
        self.assertEqual(self.board()["open"], 2)
        for choice in ('{"ticket":"absent","persona":"storage"}',
                       '{"ticket":offers[0]["ticket"],"persona":"reviewer"}'):
            self.picker("print(json.dumps(" + choice + "))")
            self.assertIn("unoffered", self.tick(ok=False))
            self.assertEqual(self.head(), self.base)
        self.picker("""assert len(offers)==2
card=next(o for o in offers if o["code"]=="draft-empty")
print(json.dumps({"ticket":card["ticket"],"persona":"storage"}))""")
        picked = self.tick()
        self.assertEqual(picked["delivery"]["persona"], "storage")
        self.assertEqual(picked["delivery"]["state"], "merged")
        self.assertEqual(self.current()["code"], "draft-lost")
        self.assertEqual(self.cli("cycle-status")["jobs"][0]["code"], "draft-empty")

    def test_racing_claim_wins_over_picker_without_locking_database(self):
        cmd = list(map(str, (FACTORY, "--db", self.db, "board", "--config", self.cfg,
                            "claim", "--persona", "storage", "--ticket")))
        self.picker(f"""ticket=offers[0]["ticket"]
subprocess.run({cmd!r}+[ticket],stdout=subprocess.DEVNULL,check=True,timeout=8)
print(json.dumps({{"ticket":ticket,"persona":"frontend"}}))""")
        self.assertIsNone(self.tick()["delivery"])
        self.assertEqual(self.current()["owner"], "storage")
        self.assertEqual(self.tick()["delivery"]["persona"], "storage")
        self.assertEqual(self.cli("cycle-status")["summary"]["attempts"], 1)


if __name__ == "__main__":
    unittest.main()
