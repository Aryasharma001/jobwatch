"""Confirmation review 8 (signed-in sites), its findings as permanent tests: apply/runner.py, apply/generic.py and
apply/siteflows.py on fakes and on the r9_*.html fixtures (sanitised copies of the review's pages). The decisions of
2026-12-29 (docs/SESSIONS.md, "Decisions made while fixing confirmation review 8"):

N-A a code step's own words are read only after ordinary codes are taken out (ZIP, postal, country, referral and the like), with
only code words between "enter" and "code", and "a code sent" only to you or your e-mail or phone. N-B alert, status and live
regions are read up to 1,000 characters, and with the job's title known a page that does not show it counts whole (a rate-limit
page inside site chrome). N-C a number in a job's path is its id only when only the job's own pages follow it, so a company
number shared by two jobs never makes them one. N-E a telemetry-looking address of the site counts as a possible step only when
its path names the application.

The fake tests always run; the real-browser ones need JOBWATCH_BROWSER=1 (pages on 127.0.0.1, every other request aborted
inside the browser)."""
from __future__ import annotations

import types
import unittest

from jobwatch.apply import generic, runner, siteflows
from tests.apply.test_generic_scan import JOB, FakeCase
from tests.apply.test_r5_apply import BrowserBase
from tests.apply.test_signed_safe_apply import SITE

TITLES = ("Backend Engineer",)
POSTING = "Backend Engineer - Acme jobs Backend Engineer Acme Corp, Bengaluru. About the role Python and Go. "


class _Notices:
    def __init__(self, notices=()):
        self.notices = list(notices)

    def evaluate(self, js):
        return list(self.notices) if js == runner._CHECK_TEXT_JS else False


class CodeWords(FakeCase):
    def test_n_a_ordinary_codes_and_code_that_ships_are_no_code_step(self):
        for words in ("Enter your ZIP code", "Enter the country code too", "Please enter your postal code",
                      "Enter a referral code (optional)", "Every line of code sent to production is reviewed.",
                      "We sent the code to production twice a day.", "Enter the promo code"):
            with self.subTest(words=words):
                self.assertIsNone(runner._gate(_Notices(), POSTING + words, TITLES))
                # also as a line a press brought, and on a page that does not show the job
                self.assertIsNone(runner._gate(_Notices(), POSTING + "\n" + words, TITLES, before=POSTING))
                self.assertIsNone(runner._gate(_Notices(), "Acme jobs\n" + words, TITLES))

    def test_n_a_a_code_step_s_own_words_still_are_one(self):
        for words in ("Enter the code", "Enter the 6-digit verification code", "Enter the 8-character code sent to your email",
                      "A code was sent to your email.", "We've sent a security code to t***@example.com.",
                      "Enter the verification code we sent you.", "A code was sent.", "Enter the code we texted you"):
            with self.subTest(words=words):
                # a line the press brought (after Submit, Apply or a step), on the job's own page
                self.assertEqual(runner._gate(_Notices(), POSTING + "\n" + words, TITLES, before=POSTING), "code")
                # a page that does not show the job (the site's own code page)
                self.assertEqual(runner._gate(_Notices(), "Acme jobs\nCheck your email\n" + words, TITLES), "code")

    def test_n_a_a_description_that_speaks_like_a_code_step_is_none(self):
        posting = POSTING + "\nUsers enter the verification code we text them."
        self.assertIsNone(runner._gate(_Notices(["Backend Engineer"]), posting, TITLES))               # before any press
        self.assertIsNone(runner._gate(_Notices(["Backend Engineer"]), posting + "\nThanks", TITLES, before=posting))


class SecurityWords(FakeCase):
    def test_n_b_a_long_alert_region_is_read(self):
        alert = "We noticed unusual activity from your network. " + "Please wait a while before you try again. " * 8
        self.assertGreater(len(alert), runner._CHECK_PART_MAX)
        page = _Notices([["alert", alert]])
        self.assertEqual(generic._blocked(page, POSTING + alert, TITLES), ("NEEDS_HUMAN", generic.SECURITY_NOTE))
        self.assertIsNone(generic._blocked(_Notices([["part", alert]]), POSTING + alert, TITLES))   # a long dialog part: no

    def test_n_b_a_page_that_does_not_show_the_job_counts_whole_whatever_its_chrome(self):
        chrome = " ".join(f"Browse jobs in city number {i}" for i in range(120))
        page_text = "Acme jobs " + chrome + " Oops! Too many requests. Please try again in a few minutes."
        self.assertGreater(len(page_text), runner.CHECK_PAGE_MAX)
        self.assertEqual(generic._blocked(_Notices(["Acme jobs", "Oops!"]), page_text, TITLES),
                         ("NEEDS_HUMAN", generic.SECURITY_NOTE))
        # the job's own page with the same words in its description: no check
        self.assertIsNone(generic._blocked(_Notices(["Backend Engineer"]), POSTING + chrome + " too many requests", TITLES))


class AnotherJobUnderOneCompanyNumber(unittest.TestCase):
    START = "https://careers.acme.example/company/55555/jobs/backend-engineer"

    def test_n_c_a_shared_company_number_never_makes_two_jobs_one(self):
        own = siteflows.own_keys({"url": self.START}, self.START, "acme")
        for url, other in (("https://careers.acme.example/company/55555/jobs/data-engineer", True),
                           ("https://careers.acme.example/company/55555/jobs/backend-engineer/apply", False),
                           ("https://careers.acme.example/company/55555/thanks", False),
                           ("https://careers.acme.example/company/55555/jobs/thank-you", False)):
            with self.subTest(url=url):
                self.assertEqual(siteflows.names_other_job(url, self.START, "acme", own), other)

    def test_n_c_a_job_number_followed_by_its_own_pages_still_is_its_id(self):
        start = "https://careers.acme.example/jobs/90001/details"
        own = siteflows.own_keys({"url": start}, start, "acme")
        self.assertFalse(siteflows.names_other_job("https://careers.acme.example/jobs/apply?jobId=90001", start, "acme", own))
        self.assertTrue(siteflows.names_other_job("https://careers.acme.example/jobs/90002/details", start, "acme", own))


class SiteAnalytics(unittest.TestCase):
    def test_n_e_the_site_s_own_analytics_is_never_a_possible_step(self):
        watch = runner._Watch(lambda addr: True, "")
        watch.current = types.SimpleNamespace(on=lambda *a: None)
        watch.arm("https://careers.acme.example/jobs/1")
        for url in ("https://careers.acme.example/api/analytics/collect", "https://careers.acme.example/v1/track",
                    "https://careers.acme.example/g/collect"):
            watch._request(types.SimpleNamespace(method="POST", url=url, resource_type="fetch"))
        self.assertFalse(watch.sent())
        watch._request(types.SimpleNamespace(method="POST", url="https://careers.acme.example/candidate/track",
                                             resource_type="fetch"))
        self.assertTrue(watch.sent())


# --------------------------------------------------------------------------------------------------- the real browser
class Browser(BrowserBase):
    ROUTES = {"/jobs/9501-backend-engineer": "r9_desc_codesent.html", "/jobs/9502-backend-engineer": "r9_form_country.html",
              "/jobs/9503-backend-engineer": "r9_long_alert.html", "/jobs/9504-backend-engineer": "r9_ratelimit_chrome.html"}

    def flow_with(self, path):
        page = self.open(path)
        return siteflows.run(page, dict(JOB, url=page.url, apply_url="", title="Backend Engineer"), self.answers(), site=SITE,
                             auto_submit=True, on_event=self.on_event, on_record=self.on_record, should_stop=None)

    def test_n_a_code_that_ships_and_a_country_code_hint_are_applied_to(self):
        for path in ("/jobs/9501-backend-engineer", "/jobs/9502-backend-engineer"):
            with self.subTest(path=path):
                got = self.flow_with(path)
                self.assertEqual(got.status, "SUBMITTED", got.note)
                self.assertFalse(got.pause)
                self.assertEqual(self.posted(), ["/__api/apply"])

    def test_n_b_a_long_alert_and_a_rate_limit_page_in_chrome_pause_the_site(self):
        for path in ("/jobs/9503-backend-engineer", "/jobs/9504-backend-engineer"):
            with self.subTest(path=path):
                got = self.flow_with(path)
                self.assertEqual((got.status, got.note, got.pause), ("NEEDS_HUMAN", generic.SECURITY_NOTE, True))
                self.assertEqual(self.posted(), [])


if __name__ == "__main__":
    unittest.main()
