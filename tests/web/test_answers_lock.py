"""The profile form edits the answers bank under answers.LOCK, from its read to its write."""
from __future__ import annotations

from tests.apply.test_answers_concurrency import held_elsewhere
from tests.web.helpers import WebBase


class ProfileAnswersLock(WebBase):
    def test_the_profile_form_holds_the_lock_from_read_to_write(self):
        seen = []
        load, save = self.apply.load_answers, self.apply.save_answers
        self.apply.load_answers = lambda: (seen.append(("load", held_elsewhere())), load())[1]
        self.apply.save_answers = lambda a: (seen.append(("save", held_elsewhere())), save(a))
        self.post("/profile", {"yoe": "2", "ans_present": "1", "ans_first_name": "Test"})
        saves = [i for i, s in enumerate(seen) if s[0] == "save"]
        self.assertEqual(len(saves), 1, seen)
        self.assertEqual(seen[saves[0] - 1:saves[0] + 1], [("load", True), ("save", True)])
        self.assertEqual(self.apply.answers["first_name"], "Test")
        self.assertFalse(held_elsewhere())
