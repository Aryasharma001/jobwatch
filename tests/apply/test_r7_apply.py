"""Confirmation review 6 (signed-in sites), the applier's findings as permanent tests: apply/generic.py and apply/runner.py on
the r7_*.html fixtures (sanitised copies of the review's pages). The decisions of 2026-12-29 (docs/SESSIONS.md, "Decisions made
while fixing confirmation review 6"):

P1-1 job-alert words in a box's text no longer veto a verification step that names a code, a verification link or verifying
the number or email. P1-2 after a one-click press a CAPTCHA is read before the verification step (the site pauses). P2-1 an
e-mail confirmation-link box is a verification step. P2-4 such a box may hold consent checkboxes. P2-2 telemetry words are read
from a request's host and path, never its query.

The fake tests always run; the real-browser ones need JOBWATCH_BROWSER=1 (pages on 127.0.0.1, every other request aborted
inside the browser)."""
from __future__ import annotations

import types
import unittest

from jobwatch.apply import generic, runner, siteflows
from tests.apply.test_generic_scan import JOB, FakeCase
from tests.apply.test_r5_apply import BrowserBase, _apply
from tests.apply.test_r6_apply import _Sends
from tests.apply.test_signed_safe_apply import SITE

MOBILE = [("text", "Mobile number mobile tel")]
EMAIL = [("text", "Email email")]
CONSENT = [("checkbox", "I agree to receive text messages from Acme Corp sms")]


class VerificationShape(FakeCase):
    def setUp(self):
        super().setUp()
        self.shape = generic._verify_shape

    def test_p1_1_alert_words_in_the_text_do_not_hide_a_code(self):
        for text in ("We send application updates by SMS. We will text you a 6-digit code to confirm your number.",
                     "Thank you for your interest in Acme Corp. We will text you a 6-digit code.",
                     "Get updates on your application: enter the verification code we sent you.",
                     "Subscribe to updates later. First verify your phone number."):
            with self.subTest(text=text):
                self.assertTrue(self.shape(["Confirm your mobile number"], text, ["Continue"], MOBILE))

    def test_job_alert_boxes_stay_no_verification_step(self):
        self.assertFalse(self.shape(["Get job alerts"], "We will text you a code", ["Subscribe"], MOBILE))
        self.assertFalse(self.shape(["Join our talent pool"], "Verify your email to join", ["Join"], EMAIL))
        self.assertFalse(self.shape([], "We will text you updates by SMS", ["Next"], MOBILE))
        self.assertFalse(self.shape([], "Get job alerts by text message", ["Subscribe"], MOBILE))

    def test_p2_1_an_email_confirmation_link_is_a_verification_step(self):
        self.assertTrue(self.shape(["Confirm your email"], "We will send you a link to confirm your email address.",
                                   ["Continue"], EMAIL))
        self.assertTrue(self.shape(["Your email"], "We will email you a verification link.", ["Continue"], EMAIL))
        self.assertTrue(self.shape([], "Check that it is right: we send a link to verify it.", ["Next"], EMAIL))
        self.assertTrue(self.shape(["Confirm your email address"], "Enter it below.", ["Continue"], EMAIL))
        # ordinary contact steps keep going
        self.assertFalse(self.shape([], "You will receive a confirmation email once you apply.", ["Next"],
                                    EMAIL + [("text", "Phone phone")]))
        self.assertFalse(self.shape([], "Please confirm your email address", ["Next"],
                                    [("text", "Email"), ("text", "Confirm email")]))
        self.assertFalse(self.shape([], "We will e-mail you a copy of your application.", ["Next"], EMAIL))

    def test_p2_4_consent_checkboxes_beside_a_code(self):
        self.assertTrue(self.shape(["Verify your phone number"], "We will text you a code to confirm your number.", ["Continue"],
                                   MOBILE + CONSENT))
        # without the strong words a checkbox keeps the box an ordinary step
        self.assertFalse(self.shape([], "Step 1: contact details. We text interview reminders by SMS.", ["Next"],
                                    MOBILE + CONSENT))
        self.assertFalse(self.shape(["Verify your phone number"], "We will text you a code.", ["Continue"],
                                    MOBILE + [("text", "First name"), ("text", "Last name"), ("text", "City")] + CONSENT))


class Telemetry(FakeCase):
    def test_p2_2_telemetry_is_read_from_the_host_and_path_never_the_query(self):
        for url in ("https://www.google-analytics.com/g/collect?v=2", "https://api.segment.io/v1/t",
                    "https://careers.acme.example/api/v1/track", "https://careers.acme.example/trackEvent",
                    "https://o1.ingest.sentry.io/api/2/envelope/", "https://careers.acme.example/recaptcha/api2/reload"):
            self.assertTrue(runner._telemetry(url), url)
        for url in ("https://careers.acme.example/__api/application?src=tracking", "https://careers.acme.example/api/apply",
                    "https://careers.acme.example/collections/apply", "https://careers.acme.example/apply/statement#track"):
            self.assertFalse(runner._telemetry(url), url)

    def test_p2_2_a_step_filed_at_a_tracking_query_keeps_the_step(self):
        self.page = _Sends("r6_spa_question.html", self.clock)
        self.page.sends, self.page.to = ("next-1",), "http://local/__api/application?src=tracking"
        status, note = _apply(self)
        self.assertEqual(status, "NEEDS_HUMAN")
        self.assertIn(generic.STEP_KEPT, note)
        self.assertEqual(self.kinds(), ["submitting", "answers"])               # no "nothing_sent": the step was sent
        req = types.SimpleNamespace(method="POST", url="http://local/__api/application?src=tracking", resource_type="fetch")
        self.assertTrue(runner._form_post(req, "http://local/apply"))


# --------------------------------------------------------------------------------------------------- the real browser
class Browser(BrowserBase):
    ROUTES = {"/jobs/9301-backend-engineer": "r7_phone_updates.html", "/jobs/9302-backend-engineer": "r7_vcaptcha.html",
              "/jobs/9303-backend-engineer": "r7_vfn_link.html", "/jobs/9304-backend-engineer": "r7_vfn_check.html",
              "/jobs/9305-backend-engineer": "r7_phone_interest.html", "/jobs/9306-backend-engineer": "r7_double_track.html"}

    def flow_with(self, path):
        page = self.open(path)
        return siteflows.run(page, dict(JOB, url=page.url, apply_url="", title="Backend Engineer"), self.answers(), site=SITE,
                             auto_submit=True, on_event=self.on_event, on_record=self.on_record, should_stop=None)

    def test_p1_1_p2_1_p2_4_verification_boxes_after_apply_are_the_owner_s(self):
        for path, field in (("/jobs/9301-backend-engineer", "#mobile"), ("/jobs/9303-backend-engineer", "#em"),
                            ("/jobs/9304-backend-engineer", "#mobile"), ("/jobs/9305-backend-engineer", "#mobile")):
            with self.subTest(path=path):
                got = self.flow_with(path)
                self.assertEqual(got, ("NEEDS_HUMAN", generic.VERIFY_NOTE.format(button="Continue"), "", False, False))
                self.assertEqual((self.page.input_value(field), self.posted(), self.kinds()),
                                 ("", [], ["submitting", "nothing_sent"]))

    def test_p1_2_a_captcha_inside_a_verification_box_is_a_check(self):
        got = self.flow_with("/jobs/9302-backend-engineer")
        self.assertFalse(generic.is_verify_note(got.note), got.note)
        self.assertTrue(got.note.endswith("[captcha]") or runner.CAPTCHA_PAGE_NOTE[len("missing: "):] in got.note, got.note)
        self.assertEqual((self.page.input_value("#mobile"), self.posted()), ("", []))

    def test_p2_2_a_step_filed_at_a_tracking_query_was_sent(self):
        got = self.flow_with("/jobs/9306-backend-engineer")
        self.assertEqual(got.status, "NEEDS_HUMAN")
        self.assertIn(generic.STEP_KEPT, got.note)
        self.assertEqual(self.posted(), ["/__api/application?src=tracking"])
        self.assertNotIn("nothing_sent", self.kinds())


if __name__ == "__main__":
    unittest.main()
