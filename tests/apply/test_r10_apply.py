"""Confirmation review 9 (signed-in sites), its findings as permanent tests: apply/runner.py, apply/generic.py and
apply/siteflows.py on fakes and on the r10_*.html fixtures (sanitised copies of the review's pages). The decisions of
2026-12-29 (docs/SESSIONS.md, "Decisions made while fixing confirmation review 9"):

R9-1 after a press (and on a page a press or the job page led to) the code and security words count only in the lines it
brought and in the page's notices, never in the site's chrome that was there before. R9-2 a stored title with extras ("(Remote)",
"Senior") still matches the page's title. R9-3 only alert regions are read up to 1,000 characters; status and live regions are
parts like headings. R9-4 a job number followed by thank_you, applied or similar is still that job's id. P3-2 "a code was sent
to +1 555 0100" and "the OTP code" are code words.

The fake tests always run; the real-browser ones need JOBWATCH_BROWSER=1 (pages on 127.0.0.1, every other request aborted
inside the browser)."""
from __future__ import annotations

import unittest

from jobwatch.apply import generic, runner, siteflows
from tests.apply.test_generic_scan import JOB, FakeCase
from tests.apply.test_r5_apply import BrowserBase
from tests.apply.test_signed_safe_apply import SITE

TITLES = ("Backend Engineer",)
CHROME = "\n".join(f"Software jobs in city number {i}" for i in range(80))
FOOTER = "Fraud alert: Acme jobs never asks you for money and never asks for your verification code by phone or chat."


class _Notices:
    def __init__(self, notices=()):
        self.notices = list(notices)

    def evaluate(self, js):
        return list(self.notices) if js == runner._CHECK_TEXT_JS else False


class AfterAPress(FakeCase):
    def test_r9_1_the_site_s_chrome_is_never_read_as_a_check_after_a_press(self):
        job_page = "Backend Engineer - Acme jobs\n" + CHROME + "\nBackend Engineer\nApply\n" + FOOTER
        step_page = "Acme jobs\n" + CHROME + "\nStep 1 of 2: your contact details\nEmail\nPhone\nNext\n" + FOOTER
        self.assertIsNone(runner._gate(_Notices(), step_page, TITLES, before=job_page))
        self.assertIsNone(generic._blocked(_Notices(), step_page, TITLES, job_page))
        # before any press a page without the job's title is still read whole (a check page in site chrome)
        self.assertEqual(runner._gate(_Notices(), step_page, TITLES), "code")
        # and what a press brings still counts
        code_page = step_page + "\nEnter the verification code we sent to your email"
        self.assertEqual(runner._gate(_Notices(), code_page, TITLES, before=job_page), "code")
        guard = "We pause accounts that show unusual activity."                # security words in the chrome too
        self.assertIsNone(generic._blocked(_Notices(), step_page + "\n" + guard, TITLES, job_page + "\n" + guard))
        busy = step_page + "\nToo many requests. Please try again later."
        self.assertEqual(generic._blocked(_Notices(), busy, TITLES, job_page), ("NEEDS_HUMAN", generic.SECURITY_NOTE))


class Titles(unittest.TestCase):
    def test_r9_2_a_stored_title_with_extras_still_matches_the_page(self):
        self.assertIn("backend engineer", runner._title_forms(("Backend Engineer (Remote)",)))
        self.assertIn("senior engineer", runner._title_forms(("Senior Engineer - Payments, Bengaluru",)))
        self.assertTrue(siteflows._near_title("Senior Backend Engineer", "Backend Engineer"))
        self.assertTrue(siteflows._near_title("Backend Engineer", "Backend Engineer (Remote)"))
        self.assertFalse(siteflows._near_title("Backend Engineer", "Oops!"))
        self.assertFalse(siteflows._near_title("Backend Engineer", "Data Engineer"))


class LiveRegions(FakeCase):
    def test_r9_3_a_status_or_live_region_is_read_like_a_heading(self):
        para = ("Our fraud team builds systems that flag unusual activity in payments. " * 6).strip()
        self.assertGreater(len(para), runner._CHECK_PART_MAX)
        posting = "Backend Engineer - Acme jobs\nBackend Engineer\n" + para
        self.assertIsNone(generic._blocked(_Notices([["part", para]]), posting, TITLES))
        self.assertIn('[role="status"]', runner._CHECK_TEXT_JS.split("const sel", 1)[1])        # status regions are parts


class ThankYouOfAnotherJob(unittest.TestCase):
    def test_r9_4_a_job_number_before_thank_you_is_that_job_s_id(self):
        start = "https://careers.acme.example/jobs/90001-backend-engineer"
        own = siteflows.own_keys({"url": start}, start, "acme")
        for url, other in (("https://careers.acme.example/jobs/91234/thank_you", True),
                           ("https://careers.acme.example/jobs/91234/applied", True),
                           ("https://careers.acme.example/jobs/90001/thank_you", False)):
            with self.subTest(url=url):
                self.assertEqual(siteflows.names_other_job(url, start, "acme", own), other)


class MoreCodeWords(unittest.TestCase):
    def test_p3_2_codes_sent_to_a_number_or_an_address_and_otp_codes(self):
        for words in ("A code was sent to +1 555 0100", "A code was sent to t***@example.com", "Enter the OTP code"):
            with self.subTest(words=words):
                self.assertTrue(runner.CODE_RE.search(runner.BENIGN_CODE_RE.sub(" ", words)))
        self.assertFalse(runner.CODE_RE.search("Every line of code sent to production is reviewed"))


# --------------------------------------------------------------------------------------------------- the real browser
class Browser(BrowserBase):
    ROUTES = {"/jobs/9601-backend-engineer": "r10_footer_job_steps.html",
              "/jobs/9601-backend-engineer/apply": "r10_footer_step_page.html",
              "/jobs/9602-backend-engineer": "r10_live_desc.html", "/jobs/9603-backend-engineer": "r10_title_code.html"}

    def flow_with(self, path, title="Backend Engineer"):
        page = self.open(path)
        return siteflows.run(page, dict(JOB, url=page.url, apply_url="", title=title), self.answers(), site=SITE,
                             auto_submit=True, on_event=self.on_event, on_record=self.on_record, should_stop=None)

    def test_r9_1_a_form_page_without_the_job_s_title_and_a_fraud_footer_is_submitted(self):
        got = self.flow_with("/jobs/9601-backend-engineer")
        self.assertEqual(got.status, "SUBMITTED", got.note)
        self.assertFalse(got.pause)
        self.assertEqual(self.posted(), ["/__api/apply"])

    def test_r9_3_a_description_in_a_live_region_is_applied_to(self):
        got = self.flow_with("/jobs/9602-backend-engineer")
        self.assertEqual(got.status, "SUBMITTED", got.note)
        self.assertFalse(got.pause)

    def test_r9_2_a_stored_title_with_a_word_more_than_the_page_s_is_applied_to(self):
        got = self.flow_with("/jobs/9603-backend-engineer", title="Senior Backend Engineer")
        self.assertEqual(got.status, "SUBMITTED", got.note)
        self.assertFalse(got.pause)


if __name__ == "__main__":
    unittest.main()
