from __future__ import annotations

import json
import re
import unittest

from jobwatch import paths
from jobwatch.apply import answers
from tests.apply._common import HomeTestCase


class AnswersTests(HomeTestCase):
    def test_defaults_are_safe(self):
        a = answers.default_answers()
        self.assertEqual(a["rules"], [])
        self.assertIsNone(a["authorized_to_work"])     # unknown, never silently "no"
        self.assertFalse(a["consent"])
        self.assertEqual(a["resume_path"], "")

    def test_load_missing_file_gives_defaults(self):
        self.assertEqual(answers.load_answers(), answers.default_answers())

    def test_save_load_roundtrip_and_merge_with_defaults(self):
        paths.answers_path().write_text(json.dumps({"first_name": "Test", "rules": [{"match": "x", "answer": "y"}]}))
        a = answers.load_answers()
        self.assertEqual(a["first_name"], "Test")
        self.assertIn("graduation_year", a)             # key missing from the saved file is filled from defaults
        a["city"] = "Pune"
        answers.save_answers(a)
        self.assertEqual(answers.load_answers()["city"], "Pune")
        self.assertFalse(list(self.home.glob("*.tmp")))

    def test_corrupt_file_gives_defaults(self):
        paths.answers_path().write_text("{not json")
        self.assertEqual(answers.load_answers(), answers.default_answers())

    def test_add_rule_replaces_same_pattern(self):
        answers.add_rule(r"visa", True)
        answers.add_rule(r"visa", False)
        answers.add_rule(r"gaming", "__skip__", kind_hint="text")
        rules = answers.load_answers()["rules"]
        self.assertEqual([r["match"] for r in rules], ["visa", "gaming"])
        self.assertIs(rules[0]["answer"], False)
        self.assertEqual(rules[1]["kind"], "text")

    def test_add_rule_rejects_bad_regex(self):
        with self.assertRaises(re.error):
            answers.add_rule("(unclosed", "x")
        self.assertEqual(answers.load_answers()["rules"], [])


if __name__ == "__main__":
    unittest.main()
