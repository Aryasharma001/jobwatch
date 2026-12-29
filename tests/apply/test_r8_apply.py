"""Confirmation review 7 (signed-in sites), its findings as permanent tests: apply/generic.py, apply/runner.py and
apply/siteflows.py on fakes and on the r8_*.html fixtures (sanitised copies of the review's pages). The decisions of
2026-12-29 (docs/SESSIONS.md, "Decisions made while fixing confirmation review 7"):

N1 a verification link, confirming the number and a "Confirm your email" heading are soft words: they never make a verification
step of a box with the application's final control, checkboxes or job-alert words. N3 the bare name of a code step ("security
code", "verification code") and the security words ("unusual activity", "too many requests") are read only where a site shows a
check (title, headings, alerts, dialogs, field labels, a short page without the job's title), never from a posting's
description. N4 a same-site request to a telemetry-looking address may have sent a step (never "nothing sent"). N2 a page names
another job only when its address names a different job id. N5 "validate your number", "call you with a code" and "make sure
this number is yours" are verification words.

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

EMAIL = [("text", "Email email")]
MOBILE = [("text", "Mobile number mobile tel")]
CONTACT = EMAIL + [("text", "Phone phone")]
UPDATES_BOX = [("checkbox", "Text me updates about my application")]
CONSENT = [("checkbox", "I agree to receive e-mails from Acme Corp")]
TITLES = ("Backend Engineer",)


class _Notices:
    """A page stand-in for runner._check_text: its notices (title, headings, alerts, dialogs, field labels) are `notices`."""

    def __init__(self, notices=()):
        self.notices = list(notices)

    def evaluate(self, js):
        return list(self.notices) if js == runner._CHECK_TEXT_JS else False


class VerificationShape(FakeCase):
    def setUp(self):
        super().setUp()
        self.shape = generic._verify_shape

    def test_n1_an_application_s_last_step_is_no_verification_step(self):
        for text, fields in (("Step 2 of 2: contact details. After you submit we will email you a confirmation link.", CONTACT),
                             ("Step 2 of 2: contact details. You will get a link to confirm your application by e-mail.",
                              CONTACT),
                             ("Step 2 of 2. Please confirm your phone number so the recruiter can reach you. Text me updates "
                              "about my application", CONTACT + UPDATES_BOX)):
            with self.subTest(text=text):
                self.assertFalse(self.shape([], text, ["Submit application"], fields))

    def test_n1_a_newsletter_box_that_sends_a_link_is_no_verification_step(self):
        self.assertFalse(self.shape(["Never miss a role"], "Leave your email for new roles and updates. We will send you a link "
                                    "to confirm your subscription. I agree to receive e-mails from Acme Corp",
                                    ["Keep me posted"], EMAIL + CONSENT))
        self.assertFalse(self.shape(["Never miss a role"], "We will send you a link to confirm your subscription.",
                                    ["Keep me posted"], EMAIL))

    def test_n1_the_soft_words_still_make_a_verification_step_of_a_box_of_their_own(self):
        self.assertTrue(self.shape(["Confirm your email"], "We will send you a link to confirm your email address.",
                                   ["Continue"], EMAIL))
        self.assertTrue(self.shape(["Your email"], "We will email you a verification link.", ["Continue"], EMAIL))
        # with a checkbox, alert words or the final control the soft words do not count
        self.assertFalse(self.shape(["Your email"], "We will email you a verification link.", ["Continue"], EMAIL + CONSENT))
        self.assertFalse(self.shape(["Your email"], "We will email you a verification link and job updates.", ["Continue"],
                                    EMAIL))
        self.assertFalse(self.shape(["Your email"], "We will email you a verification link.", ["Submit application"], EMAIL))

    def test_n1_a_code_still_counts_beside_the_final_control(self):
        self.assertTrue(self.shape([], "We will text you a code to verify your number.", ["Submit application"], CONTACT))
        self.assertFalse(self.shape([], "We will e-mail you a copy of your application.", ["Submit application"], CONTACT))

    def test_n5_more_ways_to_say_it(self):
        for text in ("Validate your mobile number. We will send you an SMS. Get job updates on WhatsApp too.",
                     "Thank you for your interest. We will call you with a code.",
                     "We will text you to make sure this number is yours. Get updates on your application.",
                     "We will send an SMS to this number to check it is yours. You also get application updates."):
            with self.subTest(text=text):
                self.assertTrue(self.shape([], text, ["Continue"], MOBILE))


class CodeAndSecurityWords(FakeCase):
    DESCRIPTION = ("Backend Engineer - Acme jobs Backend Engineer Acme Corp, Bengaluru. About the role You will own OTP and "
                   "verification code delivery and the verification code infrastructure. Conduct security code reviews. "
                   "Build systems that detect unusual activity in payments and shed load when there are too many requests.")

    def test_n3_a_posting_s_description_is_no_check(self):
        page = _Notices(["Backend Engineer - Acme jobs", "Backend Engineer", "About the role"])
        self.assertIsNone(runner._gate(page, self.DESCRIPTION, TITLES))
        self.assertIsNone(generic._blocked(page, self.DESCRIPTION, TITLES))
        long_page = self.DESCRIPTION + " Lorem ipsum." * 200 + " A security code step"
        self.assertIsNone(runner._gate(_Notices(["About the role"]), long_page))       # long, no titles: notices only

    def test_n3_a_check_page_or_a_code_field_still_is_one(self):
        self.assertEqual(runner._gate(_Notices(), "Verify it's you. Verification code", TITLES), "code")
        self.assertEqual(runner._gate(_Notices(["Security code"]), self.DESCRIPTION + " Lorem." * 400 + " Security code",
                                      TITLES), "code")
        for words in (" Enter the 8-character code sent to your email.", " We've sent a security code to t***@example.com.",
                      " Enter the verification code we sent you."):
            with self.subTest(words=words):      # round 9: a line a press brought (the description was there before)
                self.assertEqual(runner._gate(_Notices(), self.DESCRIPTION + "\n" + words, TITLES, before=self.DESCRIPTION),
                                 "code")
        self.assertEqual(generic._blocked(_Notices(["Unusual activity detected"]), self.DESCRIPTION + " Unusual activity "
                                          "detected", TITLES), ("NEEDS_HUMAN", generic.SECURITY_NOTE))
        self.assertEqual(generic._blocked(_Notices(), "429 Too Many Requests. Try again later.", TITLES),
                         ("NEEDS_HUMAN", generic.SECURITY_NOTE))

    def test_n3_a_heading_about_security_code_reviews_is_no_code_step(self):
        page = _Notices(["Security code reviews"])
        self.assertIsNone(runner._gate(page, self.DESCRIPTION + " Security code reviews", TITLES))

    def test_n3_the_notices_never_count_a_part_with_the_job_s_title(self):
        page = _Notices(["Security Code Analyst - Acme jobs"])
        # the job's own page (it shows the title): neither the page nor a notice holding the title counts (round 9: a page that
        # does not show the job's title counts whole)
        self.assertEqual(runner._check_text(page, "Security Code Analyst " + "x" * 2000, ("Security Code Analyst",)), "")


class StepRequests(FakeCase):
    def test_n4_a_step_filed_at_a_telemetry_looking_address_of_the_site_was_maybe_sent(self):
        for to in ("http://local/__api/applicant-tracking/application", "http://local/trackApplication"):
            with self.subTest(to=to):
                self.records.clear()
                self.page = _Sends("r6_spa_question.html", self.clock)
                self.page.sends, self.page.to = ("next-1",), to
                status, note = _apply(self)
                self.assertEqual(status, "NEEDS_HUMAN")
                self.assertIn(generic.STEP_KEPT, note)
                self.assertNotIn("nothing_sent", self.kinds())

    def test_n4_such_a_request_never_confirms_anything(self):
        watch = runner._Watch(lambda addr: True, "")
        watch.current = types.SimpleNamespace(on=lambda *a: None)
        watch.arm("https://careers.acme.example/jobs/1")
        watch._request(types.SimpleNamespace(method="POST", url="https://careers.acme.example/api/analytics/collect",
                                             resource_type="fetch"))
        self.assertEqual((watch.posts, watch.maybe, watch.sent()), ([], [], False))    # analytics of the site itself (N-E)
        watch._request(types.SimpleNamespace(method="POST", url="https://careers.acme.example/api/applicant-tracking/application",
                                             resource_type="fetch"))
        self.assertEqual((watch.posts, len(watch.maybe), watch.sent()), ([], 1, True))
        self.assertFalse(watch.after_request({}))
        watch._request(types.SimpleNamespace(method="POST", url="https://www.google-analytics.com/g/collect",
                                             resource_type="fetch"))
        self.assertEqual(len(watch.maybe), 1)                                   # another site: not even maybe


class AnotherJob(unittest.TestCase):
    START = "https://careers.acme.example/jobs/90001-backend-engineer"

    def test_n2_only_a_different_job_id_names_another_job(self):
        own = siteflows.own_keys({"url": self.START}, self.START, "acme")
        for url, other in (("https://careers.acme.example/jobs/thank-you", False),
                           ("https://careers.acme.example/jobs/apply?jobId=90001", False),
                           ("https://careers.acme.example/jobs/90001-backend-engineer/apply", False),
                           ("https://careers.acme.example/confirmation", False),
                           ("https://careers.acme.example/jobs/90002-data-engineer", True),
                           ("https://careers.acme.example/jobs/apply?jobId=90002", True),
                           ("https://careers.acme.example/jobs/application/submitted", False),
                           ("https://careers.acme.example/jobs/data-engineer-globex", True)):          # no id: another job
            with self.subTest(url=url):
                self.assertEqual(siteflows.names_other_job(url, self.START, "acme", own), other)


    def test_n2_on_a_site_without_job_numbers_another_job_s_page_still_is_another_job(self):
        start = "https://careers.acme.example/jobs/backend-engineer-acme"
        own = siteflows.own_keys({"url": start}, start, "acme")
        self.assertTrue(siteflows.names_other_job("https://careers.acme.example/jobs/data-engineer-globex", start, "acme", own))
        self.assertFalse(siteflows.names_other_job(start + "/apply", start, "acme", own))
        self.assertFalse(siteflows.names_other_job("https://careers.acme.example/jobs/thanks", start, "acme", own))


# --------------------------------------------------------------------------------------------------- the real browser
class Browser(BrowserBase):
    ROUTES = {"/jobs/9401-backend-engineer": "r8_final_link.html", "/jobs/9402-backend-engineer": "r8_final_link2.html",
              "/jobs/9403-backend-engineer": "r8_final_box.html", "/jobs/9404-backend-engineer": "r8_desc_code.html",
              "/jobs/9405-backend-engineer": "r8_desc_unusual.html", "/jobs/9406-backend-engineer": "r8_double_ats.html"}

    def flow_with(self, path):
        page = self.open(path)
        return siteflows.run(page, dict(JOB, url=page.url, apply_url="", title="Backend Engineer"), self.answers(), site=SITE,
                             auto_submit=True, on_event=self.on_event, on_record=self.on_record, should_stop=None)

    def test_n1_an_ordinary_last_step_is_submitted(self):
        for path in ("/jobs/9401-backend-engineer", "/jobs/9402-backend-engineer", "/jobs/9403-backend-engineer"):
            with self.subTest(path=path):
                got = self.flow_with(path)
                self.assertEqual(got.status, "SUBMITTED", got.note)
                self.assertEqual(self.posted(), ["/__api/apply"])

    def test_n3_a_description_about_codes_or_unusual_activity_does_not_pause_the_site(self):
        for path in ("/jobs/9404-backend-engineer", "/jobs/9405-backend-engineer"):
            with self.subTest(path=path):
                got = self.flow_with(path)
                self.assertEqual(got.status, "SUBMITTED", got.note)
                self.assertFalse(got.pause)
                self.assertEqual(self.posted(), ["/__api/apply"])

    def test_n4_a_step_filed_at_an_applicant_tracking_address_was_sent(self):
        got = self.flow_with("/jobs/9406-backend-engineer")
        self.assertEqual(got.status, "NEEDS_HUMAN")
        self.assertIn(generic.STEP_KEPT, got.note)
        self.assertEqual(self.posted(), ["/__api/applicant-tracking/application"])
        self.assertNotIn("nothing_sent", self.kinds())


if __name__ == "__main__":
    unittest.main()
