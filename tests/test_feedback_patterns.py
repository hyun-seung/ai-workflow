import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from feedback_patterns import patterns, repeated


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
