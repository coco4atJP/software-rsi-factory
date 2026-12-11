import json
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from factory.core import collect, connect
from factory.dashboard import render, snapshot
from factory.runtime import Runtime


class VMRuntimeTest(unittest.TestCase):
    def test_observe_restart_and_separate_dashboard(self):
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            db_path = root / "factory.db"
            run = root / "runs" / "sample"
            run.mkdir(parents=True)
            log = run / "board.jsonl"
            line = json.dumps({"event": "run_start", "ts": "2026-12-11T00:00:00Z",
                               "task": "never-copy"})
            log.write_text(line, encoding="utf-8")
            self.assertIsNone(snapshot(db_path)["heartbeat"])
            self.assertFalse(db_path.exists())
            with closing(connect(db_path)) as db:
                runtime = Runtime(db, run.parent, 60)
                for event_id, source in (("review-1", "review"), ("runtime-1", "runtime"),
                                         ("press-1", "interaction"), ("press-2", "interaction")):
                    collect(db, [json.dumps({"event_id": event_id, "source": source,
                                            "area": "editor", "code": "repeated-press"})])
                runtime.tick(1000)
                self.assertEqual(snapshot(db_path)["issues"], {"investigate": 1, "needs-triage": 1})
                self.assertFalse(snapshot(db_path)["events"])
                log.write_text(line + "\n", encoding="utf-8")
                runtime.tick(1010)
            broken = run.parent / "broken"
            broken.mkdir()
            (broken / "board.jsonl").write_text("bad\n", encoding="utf-8")
            with closing(connect(db_path)) as db:
                runtime = Runtime(db, run.parent, 60)
                runtime.tick(1020)
                state = snapshot(db_path)
                self.assertEqual(state["last_dream"], 1000)
                self.assertEqual(state["heartbeat"], 1020)
                self.assertEqual(state["import_errors"], 1)
                self.assertEqual(len(state["events"]), 1)
                self.assertEqual(state["issues"], {"investigate": 1, "needs-triage": 1})
                self.assertNotIn("never-copy", render(state, 1021))
                runtime.tick(1060)
                self.assertEqual(snapshot(db_path)["last_dream"], 1060)


if __name__ == "__main__":
    unittest.main()
