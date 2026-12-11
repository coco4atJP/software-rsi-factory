import unittest
from contextlib import closing

from factory.core import FIXTURES, connect
from factory.feedback import accept, load_manifest
from factory.inbox import setup, sync_issues


class FeedbackTest(unittest.TestCase):
    def test_one_report_creates_one_triage_item_and_replay_is_safe(self):
        manifest = load_manifest(FIXTURES / "feedback.toml")
        payload = {"id": "63d62230-4cd4-4c73-a0d0-d526365e2990", "port": "save", "reason": "save-failed"}
        with closing(connect(":memory:")) as db:
            setup(db)
            self.assertFalse(accept(db, manifest, payload)["duplicate"])
            self.assertTrue(accept(db, manifest, payload)["duplicate"])
            self.assertEqual(db.execute("SELECT port FROM feedback_receipts").fetchall(), [("save",)])
            self.assertEqual(sync_issues(db), 1)
            self.assertEqual(sync_issues(db), 0)
            self.assertEqual(db.execute("SELECT area,code,state,evidence FROM factory_issues").fetchall(),
                             [("editor", "save-failed", "needs-triage", 1)])
            for invalid in ({**payload, "message": "unexpected"}, {**payload, "reason": "export-failed"},
                            {**payload, "reason": "draft-lost"}):
                with self.assertRaises(ValueError):
                    accept(db, manifest, invalid)
            with self.assertRaises(ValueError):
                accept(db, {**manifest, "product": "other-app"}, payload)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM events").fetchone()[0], 1)
