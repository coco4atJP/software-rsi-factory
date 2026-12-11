import unittest
from contextlib import closing

from factory.core import BASELINE, CANDIDATE, connect, current, report
from factory.dreaming import run_dream


class DreamingTest(unittest.TestCase):
    def test_synthetic_candidate_is_isolated_and_deduplicated(self):
        with closing(connect(":memory:")) as db:
            result = run_dream(db)
            self.assertEqual(result["policy"], BASELINE)
            self.assertEqual(result["new_local_candidates"], 1)
            self.assertFalse(result["results"][0]["passed"])
            self.assertTrue(all(p["source"] == "synthetic" for p in result["results"]))
            self.assertFalse(report(db)["product_candidates"])
            self.assertFalse(report(db)["factory_proposals"])
            self.assertEqual(run_dream(db)["new_local_candidates"], 0)
            self.assertEqual(current(db), BASELINE)

    def test_candidate_rule_passes_and_small_budget_works(self):
        with closing(connect(":memory:")) as db, db:
            self.assertEqual(len(run_dream(db, limit=1)["results"]), 1)
            db.execute("UPDATE config SET policy = ? WHERE slot = 1", (CANDIDATE,))
            db.commit()
            result = run_dream(db)
            self.assertTrue(all(p["passed"] for p in result["results"]))
            self.assertEqual(result["new_local_candidates"], 0)
            self.assertGreaterEqual(result["duration_ms"], 0)
            with self.assertRaises(ValueError):
                run_dream(db, limit=999)
