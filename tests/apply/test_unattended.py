"""run_apply(unattended=True): Auto mode's background runs never wait for a human, never touch a CAPTCHA, use a throwaway
browser profile per run and only click Submit when everything is answered and filled. Strict fake Playwright (see fakes.py),
NOT a real browser; nothing is submitted anywhere."""
from __future__ import annotations

import os
import unittest
from unittest import mock

from jobwatch import paths
from jobwatch.apply import resolver, runner
from jobwatch.models import Job
from tests.apply.test_runner import RunnerBase


class FormWithMeta(list):
    """What forms.read_form returns: the questions, plus page facts such as the embedded CAPTCHA."""

    def __init__(self, items, captcha=""):
        super().__init__(items)
        self.meta = {"captcha": captcha}


class UnattendedRunTests(RunnerBase):
    def prepare(self, outcome=None, captcha=None, **kw):
        super().prepare(outcome, **kw)
        if captcha is not None:
            p = mock.patch.object(resolver, "read_form", return_value=FormWithMeta(self.questions, captcha))
            p.start()
            self.addCleanup(p.stop)
        self.dirs = []
        chromium = self.pw.chromium
        real_launch = chromium.launch_persistent_context

        def launch(user_data_dir, **kw):
            self.dirs.append((user_data_dir, os.path.isdir(user_data_dir)))
            return real_launch(user_data_dir, **kw)
        chromium.launch_persistent_context = launch

    def run_it(self, auto_submit=True, headless=True, strict=False, unattended=True):
        return runner.run_apply(self.job, self.ans, auto_submit=auto_submit, headless=headless, unattended=unattended,
                                strict_captcha=strict, on_event=lambda lvl, msg: self.events.append((lvl, msg)))

    def assert_throwaway_profile_removed(self):
        self.assertTrue(self.dirs)
        for d, existed in self.dirs:
            self.assertTrue(existed, d)                                       # created before the browser started
            self.assertNotEqual(d, str(paths.browser_profile_dir()))          # never the shared persistent profile
            self.assertIn("jobwatch-run-", os.path.basename(d))
            self.assertFalse(os.path.exists(d), d)                            # and removed afterwards

    def test_everything_known_is_submitted_in_a_throwaway_headless_profile(self):
        self.prepare()
        self.assertEqual(self.run_it(), ("SUBMITTED", "auto-submitted"))
        self.assertEqual(self.page.submits, 1)
        self.assertTrue(self.pw.chromium.launches[0][2]["headless"])
        self.assert_throwaway_profile_removed()
        self.assertNotIn("alert", self.levels())                              # nobody is called for a clean run

    def test_each_run_gets_its_own_profile_dir(self):
        self.prepare()
        self.run_it()
        self.page.by_id("result").attrs["hidden"] = ""
        self.run_it()
        self.assertEqual(len(self.dirs), 2)
        self.assertNotEqual(self.dirs[0][0], self.dirs[1][0])
        self.assert_throwaway_profile_removed()

    def test_profile_dir_removed_after_an_error_and_without_a_browser(self):
        self.prepare()
        with mock.patch.object(runner, "_fill_all", side_effect=RuntimeError("boom")):
            self.assertEqual(self.run_it()[0], "ERROR")
        self.assert_throwaway_profile_removed()
        self.prepare(fail_channels=("msedge", "chrome", None))
        self.assertEqual(self.run_it()[0], "NO_BROWSER")
        self.assert_throwaway_profile_removed()

    def test_visible_window_option_still_never_waits(self):
        self.prepare()
        self.page.refuse_fill.add("first_name")
        status, _ = self.run_it(headless=False)
        self.assertEqual(status, "NEEDS_HUMAN")
        self.assertFalse(self.pw.chromium.launches[0][2]["headless"])
        self.assertLess(self.clock.now, runner.SUBMIT_WAIT_S)

    def test_captcha_page_is_needs_human_at_once_and_never_touched(self):
        self.prepare()
        self.page.reveal("captcha-frame")
        status, note = self.run_it(headless=False)
        self.assertEqual(status, "NEEDS_HUMAN")
        self.assertTrue(note.startswith("missing: ") and note.endswith("[captcha]"), note)
        self.assertLess(self.clock.now, 60)                                   # no human window
        self.assertEqual(self.page.submits, 0)
        self.assertNotIn("captcha-frame", self.page.clicks)
        self.assertEqual(self.page.by_id("first_name").value, "")             # nothing filled behind a challenge
        self.assert_throwaway_profile_removed()

    def test_captcha_that_appears_while_filling_blocks_submit(self):
        self.prepare()
        real = runner._fill_all

        def fill_then_challenge(page, fills, on_event, **kw):
            failed = real(page, fills, on_event, **kw)
            self.page.reveal("captcha-frame")
            return failed
        with mock.patch.object(runner, "_fill_all", fill_then_challenge):
            status, note = self.run_it()
        self.assertEqual((status, self.page.submits), ("NEEDS_HUMAN", 0))
        self.assertTrue(note.endswith("[captcha]"))
        self.assertNotIn("captcha-frame", self.page.clicks)

    def test_unfilled_field_is_needs_human_at_once(self):
        self.prepare()
        self.page.refuse_fill.add("first_name")
        status, note = self.run_it()
        self.assertEqual(status, "NEEDS_HUMAN")
        self.assertTrue(note.startswith("missing: First Name"), note)
        self.assertTrue(note.endswith("[unfilled field]"), note)
        self.assertEqual(self.page.submits, 0)
        self.assertLess(self.clock.now, runner.SUBMIT_WAIT_S)

    def test_missing_answer_never_opens_a_browser(self):
        self.prepare(consent=False)
        status, note = self.run_it()
        self.assertEqual(status, "NEEDS_HUMAN")
        self.assertTrue(note.startswith("missing: Privacy Notice"))
        self.assertEqual(self.pw.chromium.launches, [])

    def test_code_step_after_submit_stops_without_a_second_click(self):
        self.prepare(outcome="code")
        status, note = self.run_it()
        self.assertEqual(status, "NEEDS_HUMAN")
        self.assertTrue(note.endswith("[code]") and "security code" in note, note)
        self.assertNotIn("captcha", note.lower())
        self.assertEqual(self.page.submits, 1)
        self.assertLess(self.clock.now, runner.SUBMIT_WAIT_S)
        self.assert_throwaway_profile_removed()

    def test_challenge_after_submit_stops_and_is_never_touched(self):
        self.prepare(outcome="captcha")
        status, note = self.run_it()
        self.assertEqual(status, "NEEDS_HUMAN")
        self.assertTrue(note.endswith("[captcha]"), note)
        self.assertEqual(self.page.submits, 1)
        self.assertNotIn("captcha-frame", self.page.clicks)
        self.assertLess(self.clock.now, runner.SUBMIT_WAIT_S)

    def test_visible_captcha_checkbox_opens_no_browser(self):
        self.prepare(captcha="recaptcha-checkbox")
        status, note = self.run_it()
        self.assertEqual(status, "NEEDS_HUMAN")
        self.assertTrue(note.startswith("missing: the form has a visible CAPTCHA checkbox"), note)
        self.assertTrue(note.endswith("[captcha]"))
        self.assertEqual(self.pw.chromium.launches, [])

    def test_assist_only_source_opens_no_browser(self):
        self.job = Job(source="workable", company="Acme Corp", token="acme", id="W1", title="Backend Engineer")
        self.prepare()
        status, note = self.run_it()
        self.assertEqual(status, "NEEDS_HUMAN")
        self.assertTrue(note.startswith("missing: Workable") and note.endswith("[needs review]"), note)
        self.assertEqual(self.pw.chromium.launches, [])

    def test_invisible_captcha_does_not_block_by_default(self):
        self.prepare(captcha="hcaptcha-invisible")
        self.assertEqual(self.run_it(), ("SUBMITTED", "auto-submitted"))

    def test_strict_captcha_blocks_any_embedded_captcha(self):
        self.prepare(captcha="hcaptcha-invisible")
        status, note = self.run_it(strict=True)
        self.assertEqual(status, "NEEDS_HUMAN")
        self.assertTrue(note.startswith("missing: the form embeds a CAPTCHA (hcaptcha-invisible)") and note.endswith("[captcha]"))
        self.assertEqual(self.pw.chromium.launches, [])

    def test_strict_captcha_in_the_visible_flow_fills_but_never_submits(self):
        self.prepare(captcha="turnstile-invisible")
        status, note = self.run_it(strict=True, unattended=False, headless=True)
        self.assertEqual(status, "FILLED")
        self.assertIn("strict CAPTCHA", note)
        self.assertEqual(self.page.submits, 0)

    def test_unattended_without_auto_submit_fills_and_returns(self):
        self.prepare()
        status, _ = self.run_it(auto_submit=False)
        self.assertEqual((status, self.page.submits), ("FILLED", 0))
        self.assertLess(self.clock.now, runner.SUBMIT_WAIT_S)

    def test_visible_flow_still_uses_the_shared_profile(self):
        self.prepare()
        self.assertEqual(self.run_it(unattended=False, headless=False)[0], "SUBMITTED")
        self.assertEqual(self.dirs[0][0], str(paths.browser_profile_dir()))
        self.assertTrue(os.path.isdir(self.dirs[0][0]))


if __name__ == "__main__":
    unittest.main()
