"""The profile form and the command-line setup edit the answers bank under answers.LOCK, from its read to its write."""
from __future__ import annotations

import builtins
import contextlib
import io
from unittest import mock

from jobwatch import cli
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


class SetupCliAnswersLock(WebBase):
    def test_setup_cli_asks_first_then_reads_and_writes_the_bank_under_the_lock(self):
        seen = []
        typed = iter(["Engineer", "4", "Acme Corp", "backend", "Pune", "y", "off",
                      "Test", "User", "test@example.com", "+91 90000 00000", "Pune", ""])

        def ask(prompt=""):
            seen.append(("ask", held_elsewhere()))
            return next(typed)
        load, save = self.apply.load_answers, self.apply.save_answers
        self.apply.load_answers = lambda: (seen.append(("load", held_elsewhere())), load())[1]
        self.apply.save_answers = lambda a: (seen.append(("save", held_elsewhere())), save(a))
        with mock.patch.object(builtins, "input", ask), contextlib.redirect_stdout(io.StringIO()):
            cli.setup_cli()
        self.assertEqual(seen[-2:], [("load", True), ("save", True)])
        self.assertNotIn(("ask", True), seen)
        self.assertEqual((self.apply.answers["first_name"], self.apply.answers["email"]), ("Test", "test@example.com"))
