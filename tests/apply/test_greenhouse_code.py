"""Greenhouse's emailed security-code step, on a fixture with the step's real DOM and strings (Greenhouse's own job-board front
end, 2026-12: fieldset#email-verification inside #application-form, eight #security-input boxes, its legend and label, and its
reCAPTCHA rejection line). After jobwatch's Submit the step means nothing was sent (GH_CODE_NOTE / GH_CAPTCHA_NOTE). With
code_wait the window stays open for the person: their code and Submit application with a confirmation is SUBMITTED, their
request with none is UNCONFIRMED, nothing from them is not sent again. An unattended run holds a window only with the one slot
and never headless. jobwatch never types into the code boxes."""
from __future__ import annotations

import dataclasses

from jobwatch.apply import runner
from tests.apply.fakes import FakePage
from tests.apply.test_runner import RunnerBase


class GreenhouseCodeBase(RunnerBase):
    html = "greenhouse_code_form.html"

    def go(self, **kw):
        records = []
        kw.setdefault("auto_submit", True)
        got = runner.run_apply(self.job, self.ans, on_event=lambda lvl, msg: self.events.append((lvl, msg)),
                               on_record=lambda kind, data: records.append(kind), **kw)
        return got, records

    def person_enters_the_code(self, confirmed=True):
        def act():
            for i in range(8):
                self.page.by_id("security-input-%d" % i).value = "aB3dE5gH"[i]
            self.page._form().attrs["data-outcome"] = "redirect" if confirmed else "code"
            self.page.click_submit()
        return act

    def boxes(self):
        return "".join(self.page.by_id("security-input-%d" % i).value for i in range(8))


class NotSentTests(GreenhouseCodeBase):
    def test_the_code_step_after_our_submit_is_not_sent(self):
        self.prepare()
        (status, note), records = self.go(unattended=True, headless=True)
        self.assertEqual((status, note), ("NEEDS_HUMAN", runner.GH_CODE_NOTE))
        self.assertEqual(self.page.submits, 1)
        self.assertIn("submitting", records)
        self.assertNotIn("waiting", records)
        self.assertEqual(self.boxes(), "")                       # never typed into

    def test_the_recaptcha_rejection_is_not_sent_either(self):
        self.prepare(outcome="reveal:recaptcha-error")
        (status, note), _r = self.go(unattended=True, headless=True)
        self.assertEqual((status, note), ("NEEDS_HUMAN", runner.GH_CAPTCHA_NOTE))
        self.assertIsNotNone(runner.CHALLENGE_RE.search("Please complete the reCAPTCHA and resubmit your application."))

    def test_another_vendor_or_an_unclear_step_is_judged_as_before(self):
        self.prepare()
        old = FakePage("greenhouse_form.html", self.clock, "code")               # another wording, outside the form
        old.click_submit()
        self.assertEqual(runner.gh_step(old, self.job), "")
        self.page.click_submit()
        self.assertEqual(runner.gh_step(self.page, self.job), "code")
        self.assertEqual(runner.gh_step(self.page, dataclasses.replace(self.job, source="lever")), "")     # not Greenhouse

    def test_a_confirmation_is_never_the_code_step(self):
        self.prepare(outcome="redirect")
        (status, _note), _r = self.go(unattended=True, headless=True)
        self.assertEqual(status, "SUBMITTED")


class PersonTypesTheCodeTests(GreenhouseCodeBase):
    def test_their_code_and_submit_with_a_confirmation_is_submitted(self):
        self.prepare()
        self.clock.at(200, self.person_enters_the_code())
        (status, note), records = self.go(code_wait=True)
        self.assertEqual((status, note), ("SUBMITTED", "submitted by you"))
        self.assertEqual(self.page.submits, 2)                   # jobwatch's first press, then the person's
        self.assertIn("waiting", records)
        self.assertTrue(any("Greenhouse emailed you a code for" in m for _l, m in self.events))

    def test_the_step_still_showing_at_the_end_is_not_sent(self):
        self.prepare()
        (status, note), _r = self.go(code_wait=True)
        self.assertEqual((status, note), ("NEEDS_HUMAN", runner.GH_CODE_NOTE))
        self.assertEqual(self.page.submits, 1)

    def test_their_request_with_no_confirmation_is_unconfirmed(self):
        self.prepare()
        self.clock.at(200, self.person_enters_the_code(confirmed=False))
        (status, note), _r = self.go(code_wait=True)
        self.assertEqual((status, note), ("UNCONFIRMED", runner.BY_YOU_SENT_NOTE))


class AwakeHoldTests(GreenhouseCodeBase):
    def test_an_unattended_run_holds_its_window_with_the_slot(self):
        self.prepare()
        self.clock.at(200, self.person_enters_the_code())
        (status, _note), records = self.go(unattended=True, headless=False, code_wait=True)
        self.assertEqual(status, "SUBMITTED")
        self.assertIn("waiting", records)
        self.assertFalse(runner._GH_HOLD.locked())               # the slot is free again

    def test_a_second_code_step_closes_at_once_while_one_window_is_held(self):
        self.prepare()
        self.assertTrue(runner._GH_HOLD.acquire(blocking=False))
        try:
            (status, note), records = self.go(unattended=True, headless=False, code_wait=True)
        finally:
            runner._GH_HOLD.release()
        self.assertEqual((status, note, "waiting" in records), ("NEEDS_HUMAN", runner.GH_CODE_NOTE, False))

    def test_a_headless_run_never_holds(self):
        self.prepare()
        (status, note), records = self.go(unattended=True, headless=True, code_wait=True)
        self.assertEqual((status, note, "waiting" in records), ("NEEDS_HUMAN", runner.GH_CODE_NOTE, False))
