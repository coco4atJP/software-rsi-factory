import json
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from factory.board import import_harness, read_board
from factory.core import connect
from factory.swarm import plan

AT = "2026-12-11T12:00:00Z"


class BoardTest(unittest.TestCase):
    def test_growing_log_idempotence_and_privacy(self):
        with tempfile.TemporaryDirectory() as tmp, closing(connect(":memory:")) as db:
            path = Path(tmp, "board.jsonl")
            first = json.dumps(dict(ts=AT, event="run_start", task="not copied"))
            second = json.dumps(dict(ts=AT, event="lane_done", lane="tests", elapsed_s=1.2,
                                     status="success", detail="not copied"))
            path.write_text(first + "\n" + second)
            self.assertEqual(import_harness(db, path, run="run-1")["imported"], 1)
            path.write_text(first + "\n" + second + "\n")
            self.assertEqual(import_harness(db, path, run="run-1")["imported"], 1)
            self.assertEqual(import_harness(db, path, run="run-1")["imported"], 0)
            events = read_board(db, run="run-1")
            self.assertNotIn("not copied", str(events))
            self.assertEqual(events[1]["elapsed_s"], 1.2)
            self.assertEqual(read_board(db, after=events[0]["seq"]), events[1:])
            self.assertEqual(read_board(db, run="not-this-run"), [])

    def test_conflicting_replay_rolls_back(self):
        with tempfile.TemporaryDirectory() as tmp, closing(connect(":memory:")) as db:
            path = Path(tmp, "board.jsonl")
            path.write_text(json.dumps(dict(ts=AT, event="run_end", status="success")) + "\n")
            import_harness(db, path, run="test")
            path.write_text(json.dumps(dict(ts=AT, event="run_end", status="failed")) + "\n")
            with self.assertRaisesRegex(ValueError, "source changed"):
                import_harness(db, path, run="test")
            self.assertEqual(read_board(db)[0]["status"], "success")

    def test_plan_passes_only_readonly_dry_run_flags_and_saves_safe_preflight(self):
        with tempfile.TemporaryDirectory() as tmp, closing(connect(":memory:")) as db:
            path = Path(tmp, "swarm-run.mjs")
            path.write_text("""
            import assert from "node:assert/strict";
            assert.deepEqual(process.argv.slice(2).filter(a => a.startsWith("--")),
              ["--dir", "--task", "--permissions", "--dry-run", "--json"]);
            assert.equal(process.argv.at(-3), "readonly");
            console.log(JSON.stringify({dry_run:true, permissions:"readonly", preflight:[
              {role:"worker", harness:"agy", ok:false, detail:"not copied"}
            ]}));
            """)
            result = plan(db, harness=path, workspace=Path(tmp), task="unit test")
            self.assertFalse(result["seats_ready"])
            events = read_board(db, run=result["run"])
            self.assertEqual([e["event"] for e in events], ["run_start", "plan", "preflight", "run_end"])
            self.assertNotIn("not copied", str(events))
            self.assertEqual(events[-1]["status"], "missing-seats")

    def test_failed_plan_records_failure(self):
        with tempfile.TemporaryDirectory() as tmp, closing(connect(":memory:")) as db:
            path = Path(tmp, "swarm-run.mjs")
            path.write_text('console.log("{}")')
            with self.assertRaisesRegex(ValueError, "dry run failed"):
                plan(db, harness=path, workspace=Path(tmp), task="unit test")
            self.assertEqual(read_board(db)[-1]["status"], "failed")
