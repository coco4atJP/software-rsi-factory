import io
import json
import unittest

from factory.__main__ import demo
from factory.core import BASELINE, CANDIDATE, collect, comparison, connect, current, report, transition


def feed(*events):
    return io.StringIO("\n".join(json.dumps(event) for event in events))


def event(event_id, code="save-failed", source="runtime"):
    return {"event_id": event_id, "source": source, "area": "editor", "code": code}


class FactoryTest(unittest.TestCase):
    def setUp(self):
        self.db = connect(":memory:")
        self.addCleanup(self.db.close)

    def test_idempotent_collection_and_collision(self):
        self.assertEqual(collect(self.db, feed(event("evt-1"), event("evt-1"))),
                         {"added": 1, "duplicates": 1})
        with self.assertRaisesRegex(ValueError, "event ID reused"):
            collect(self.db, feed(event("evt-1", "load-failed")))
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM events").fetchone(), (1,))

    def test_privacy_schema_rejects_extra_fields_without_echo(self):
        with self.assertRaisesRegex(ValueError, "^line 1: invalid event schema$"):
            collect(self.db, feed(dict(event("evt-1"), text="private note")))
        self.assertEqual(report(self.db)["product_candidates"], [])

    def test_interaction_signal_is_not_a_product_bug_or_factory_proposal(self):
        collect(self.db, feed(event("evt-1", "repeated-press", "interaction"),
                              event("evt-2", "blocked-action", "interaction"),
                              event("evt-3", "repeated-press", "interaction")))
        result = report(self.db)
        self.assertEqual(result["interaction_signals"][0]["count"], 2)
        self.assertFalse(result["product_candidates"])
        self.assertFalse(result["factory_proposals"])

    def test_promotion_needs_both_authorization_and_observation(self):
        with self.assertRaisesRegex(ValueError, "--approve"):
            transition(self.db, "promote")
        with self.assertRaisesRegex(ValueError, "no observed proposal"):
            transition(self.db, "promote", approved=True)
        self.assertEqual(current(self.db), BASELINE)
        self.assertFalse(report(self.db)["decisions"])

    def test_tradeoff_rejected_even_when_a_case_improves(self):
        pair = {"left": ["editor", "request-timeout"], "right": ["editor", "network-timeout"]}
        raw = json.dumps([dict(pair, name="fix", same=True),
                          dict(pair, name="negative-control", same=False)]).encode()
        result = comparison(BASELINE, CANDIDATE, raw)
        self.assertEqual(result["fixed"], ["fix"])
        self.assertEqual(result["regressions"], ["negative-control"])
        self.assertFalse(result["eligible"])

    def test_demo_promotes_and_restores_with_audit(self):
        result = demo()
        self.assertEqual(result["before"]["product_candidates"][0]["count"], 2)
        self.assertEqual(result["after"]["product_candidates"][0]["count"], 3)
        self.assertEqual(result["restored"]["product_candidates"], result["before"]["product_candidates"])
        self.assertEqual([row["action"] for row in result["restored"]["decisions"]],
                         ["promote", "rollback"])
        self.assertEqual(result["after"]["policy"], CANDIDATE)

    def test_repeated_promote_does_not_create_audit_entry(self):
        collect(self.db, feed(event("evt-1", "request-timeout"), event("evt-2", "network-timeout")))
        transition(self.db, "promote", approved=True)
        with self.assertRaises(ValueError):
            transition(self.db, "promote", approved=True)
        self.assertEqual(len(report(self.db)["decisions"]), 1)


    def test_classifier_handoff_and_distinct_release_gate(self):
        from factory.lanes import Decision, merge_ready, release_ready

        class FakeModel:
            def classify(self, **_):
                return Decision("small", "low", "high", "Reproduced data-entry block.", "test-model")

        collect(self.db, feed(event("evt-1"), event("evt-2")))
        self.assertEqual(report(self.db)["product_candidates"][0]["queue"], "needs-triage")
        candidate = report(self.db, FakeModel())["product_candidates"][0]
        self.assertEqual(candidate["queue"], "prioritized-backlog")
        self.assertEqual(candidate["decision"]["classifier"], "test-model")
        kwargs = dict(queue=candidate["queue"], reviewed_head="a",
                      required_checks_green=True, authorized=True)
        self.assertFalse(merge_ready(checked_head="b", **kwargs))
        self.assertTrue(merge_ready(checked_head="a", **kwargs))
        release = dict(source_revision="a", artifact_revision="a", merged=True,
                       smoke_passed=True, rollback_ref="previous")
        self.assertFalse(release_ready(authorized=False, **release))
        self.assertTrue(release_ready(authorized=True, **release))
