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

    def cand(self, label="Preferred shift", answer="Day", options=("Day", "Evening"), pending=True):
        c = {"match": answers.label_regex(label), "answer": answer, "kind": "select", "options": answers.option_key(options),
             "label": label, "company": "Acme Corp", "learned": "2026-12-13"}
        return dict(c, pending=True) if pending else c

    def test_a_learned_plain_answer_is_remembered_at_once_and_a_correction_waits(self):
        self.assertEqual(answers.add_pending([self.cand(pending=False), self.cand(pending=False)]), 1)
        a = answers.load_answers()
        self.assertEqual([(r["answer"], r["label"], r["learned"]) for r in a["rules"]], [("Day", "Preferred shift", "2026-12-13")])
        self.assertEqual(a["pending_rules"], [])
        self.assertEqual(answers.add_pending([self.cand(answer="Evening")]), 1)
        a = answers.load_answers()
        self.assertEqual([r["answer"] for r in a["rules"]], ["Day"])
        self.assertEqual([c["answer"] for c in a["pending_rules"]], ["Evening"])
        self.assertNotIn("pending", a["pending_rules"][0])
        self.assertTrue(answers.resolve_pending(0, True))
        self.assertEqual([r["answer"] for r in answers.load_answers()["rules"]], ["Evening"])

    def test_delete_rule_needs_the_same_pattern_at_that_place(self):
        answers.add_rule("shift", "Day")
        answers.add_rule("travel", "Yes")
        self.assertFalse(answers.delete_rule(0, "travel"))
        self.assertFalse(answers.delete_rule(7, "shift"))
        self.assertTrue(answers.delete_rule(1, "travel"))
        self.assertEqual([r["match"] for r in answers.load_answers()["rules"]], ["shift"])

    def test_pending_is_queued_deduplicated_and_not_a_rule(self):
        self.assertEqual(answers.add_pending([self.cand(), self.cand()]), 1)
        self.assertEqual(answers.add_pending([self.cand()]), 0)
        a = answers.load_answers()
        self.assertEqual(len(a["pending_rules"]), 1)
        self.assertEqual(a["rules"], [])

    def test_approve_makes_a_rule_with_its_options_and_discard_drops_it(self):
        answers.add_pending([self.cand(), self.cand("Other question", "x", ("x", "y"))])
        self.assertTrue(answers.resolve_pending(0, True))
        a = answers.load_answers()
        self.assertEqual([r["answer"] for r in a["rules"]], ["Day"])
        self.assertEqual(a["rules"][0]["options"], ["day", "evening"])
        self.assertTrue(answers.resolve_pending(0, False))
        a = answers.load_answers()
        self.assertEqual(a["pending_rules"], [])
        self.assertEqual(len(a["rules"]), 1)
        self.assertFalse(answers.resolve_pending(5, True))

    def test_pending_is_capped(self):
        answers.add_pending([self.cand(f"Question {i}") for i in range(answers.MAX_PENDING + 20)])
        self.assertEqual(len(answers.load_answers()["pending_rules"]), answers.MAX_PENDING)

    def test_learned_rules_are_capped_oldest_first_and_saved_rules_are_never_dropped(self):
        answers.add_rule("shift", "Day")
        cap = answers.MAX_LEARNED
        answers.add_pending([self.cand(f"Question {i}", pending=False) for i in range(cap)])
        answers.add_rule("travel", "Yes")
        self.assertEqual(answers.add_pending([self.cand(f"Later {i}", pending=False) for i in range(5)]), 5)
        rules = answers.load_answers()["rules"]
        learned = [r["label"] for r in rules if r.get("learned")]
        self.assertEqual(len(learned), cap)
        self.assertEqual(learned[:2], ["Question 5", "Question 6"])
        self.assertEqual(learned[-1], "Later 4")
        self.assertEqual([r["match"] for r in rules if not r.get("learned")], ["shift", "travel"])

    def test_a_rule_for_other_choices_is_kept_apart(self):
        answers.add_rule("shift", "Day", "select", options=["Day", "Evening"])
        answers.add_rule("shift", "Night", "select", options=["Night", "Day"])
        self.assertEqual(len(answers.load_answers()["rules"]), 2)


if __name__ == "__main__":
    unittest.main()
