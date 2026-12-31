import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from feedback_patterns import patterns, preparation_note, record_outcome, repeated


class PatternTests(unittest.TestCase):
    def setUp(self):
        self.rule = dict(role="backend", key="naming", project="private-project",
                         note="Private preference", refs=["private-ref"])

    def test_one_request_and_its_change_are_not_two_requests(self):
        rule = dict(self.rule, refs=["one", "one"], evidence={"change_sha256": "a" * 64})
        rule["prior_examples"] = [dict(evidence=rule["evidence"])]
        self.assertFalse(repeated(rule))
        self.assertEqual(patterns([rule]), [])
        rule["prior_examples"].append(dict(evidence={"change_sha256": "b" * 64}))
        self.assertEqual(patterns([rule])[0]["decision"], "repeat")

    def test_distinct_references_and_no_private_details_in_summary(self):
        row = dict(self.rule, refs=["private-ref", "second", "second"], example={"after": "private-example"})
        result = patterns([row])
        self.assertEqual(result, [dict(role="backend", key="naming", projects=1, references=2,
                                       repeated_rules=1, decision="repeat")])
        self.assertNotIn("private", json.dumps(result).lower())

    def test_shared_direction_requires_different_origins_and_separate_review(self):
        other = dict(self.rule, project="second-project")
        self.assertEqual(patterns([self.rule, other]), [])
        other["refs"] = ["second-ref"]
        self.assertEqual(patterns([self.rule, other])[0]["decision"], "review_shared")
        other["note"] = "Different conditions"
        self.assertEqual(patterns([self.rule, other])[0]["decision"], "check_difference")
        self.assertEqual(self.rule["project"], "private-project")

    def test_neither_roles_nor_topics_nor_general_rules_are_merged(self):
        rows = [self.rule, dict(self.rule, role="frontend", refs=["second"]),
                dict(self.rule, key="layout", refs=["third"]),
                dict(self.rule, project="*", refs=["a", "b"]),
                dict(self.rule, project="other", note="", refs=["a", "b"]),
                dict(self.rule, project="other", refs=[])]
        self.assertEqual(patterns(rows), [])


class OutcomeTests(unittest.TestCase):
    def setUp(self):
        self.case = dict(before="nested", after="early return", check="skip writes?")
        self.rule = dict(role="backend", key="flow", project="local", note="Check order",
                         example=self.case, refs=["first", "second"],
                         evidence=dict(change_sha256="a" * 64, observed_sha256="b" * 64,
                                       whole_revision_accepted=None))
        self.data = dict(version="v1", change_sha256="a" * 64, observed_sha256="b" * 64,
                         source_sha256="c" * 64, outcome="accepted", user_confirmed=True)

    def test_repeat_is_not_acceptance_and_source_stays_private(self):
        note = preparation_note(self.rule)
        self.assertTrue(note["repeated"])
        self.assertNotIn("outcome", note)
        record_outcome(self.rule, self.data, version="v1")
        self.assertEqual(preparation_note(self.rule), dict(note, outcome="accepted"))
        self.assertIsNone(self.rule["evidence"]["whole_revision_accepted"])
        self.assertEqual(patterns([self.rule])[0]["references"], 2)
        for choice in ("accepted", "defect"):
            with self.assertRaises(ValueError):
                record_outcome(self.rule, dict(self.data, outcome=choice), version="v1")
        self.assertEqual(preparation_note(self.rule)["outcome"], "accepted")

    def test_returned_example_is_withheld_without_losing_the_direction(self):
        for reason in ("defect", "recurrence", "omission"):
            rule = dict(self.rule, evidence=self.rule["evidence"].copy())
            record_outcome(rule, dict(self.data, outcome=reason), version="v1")
            self.assertEqual(preparation_note(rule), dict(role="backend", note="Check order",
                                                        repeated=True, outcome=reason))
            self.assertEqual(rule["example"], self.case)
            self.assertEqual(preparation_note(dict(rule, project="*")), dict(role="backend", note="Check order"))

    def test_late_decision_stays_with_the_reviewed_artifact(self):
        earlier = dict(example=self.case, evidence=self.rule["evidence"])
        self.rule.update(example=dict(self.case, after="other"), prior_examples=[earlier],
                         evidence=dict(change_sha256="d"*64, observed_sha256="e"*64))
        record_outcome(self.rule, self.data, version="v1")
        self.assertEqual(earlier["evidence"]["decision"]["outcome"], "accepted")
        self.assertNotIn("outcome", preparation_note(self.rule))
        self.assertEqual(preparation_note(self.rule)["example"]["after"], "other")

    def test_wrong_binding_or_implicit_acceptance_cannot_write(self):
        for change in (dict(user_confirmed=1), dict(version="v0"), dict(outcome="pushed"),
                       dict(outcome="preference"), dict(change_sha256="d"*64), dict(observed_sha256="e"*64),
                       dict(source_sha256="text"), dict(message="raw")):
            with self.subTest(change=change), self.assertRaises(ValueError):
                record_outcome(self.rule, dict(self.data, **change), version="v1")
        for rule in (dict(self.rule, project="*"), dict(self.rule, refs=[]),
                     dict(self.rule, prior_examples=[self.rule.copy()])):
            with self.assertRaises(ValueError):
                record_outcome(rule, self.data, version="v1")
        self.assertNotIn("decision", self.rule["evidence"])
