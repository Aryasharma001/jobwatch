"""Profile, Facts about me: one titled section (index entry, anchor #facts) holds every work authorisation, pay, notice,
relocation, age, employer and consent answer, each field once in the profile form; it saves through the same POST /profile, and a
notice period typed in weeks or months is kept in days."""
from __future__ import annotations

import re
from unittest import mock

from jobwatch import engine
from jobwatch.web import app as webapp
from jobwatch.web.views._profile_fields import FACT_KEYS

from tests.web.helpers import WebBase
from tests.web.pages.pagekit import assert_ledger_page


class FactsSectionTest(WebBase):
    def setUp(self):
        super().setUp()
        p = mock.patch.object(webapp, "domain_taxonomy", lambda: ((), {}))
        p.start()
        self.addCleanup(p.stop)
        r = mock.patch.object(engine, "rescore_async")
        r.start()
        self.addCleanup(r.stop)

    def form(self, body):
        return body.split('action="/profile"', 1)[1].split("</form>", 1)[0]

    def test_one_titled_section_holds_every_fact_once(self):
        body = self.get("/profile")[2]
        assert_ledger_page(self, body)
        self.assertIn('href="#facts"', body)
        facts = re.search(r'<fieldset class="fieldset" id="facts">(.*?)</fieldset>\s*<fieldset class="fieldset" id="answers">',
                          body, re.S)
        self.assertIsNotNone(facts)
        self.assertIn("Facts about me", facts.group(1))
        self.assertIn("go only into the forms you fill with Assisted apply", facts.group(1))
        self.assertIn("decline to self-identify", facts.group(1))
        form = self.form(body)
        for key in sorted(FACT_KEYS) + ["consent", "preferred_work_mode"]:
            with self.subTest(key=key):
                self.assertIn('name="ans_%s"' % key, facts.group(1))
                if key != "preferred_work_mode":
                    self.assertEqual(form.count('name="ans_%s"' % key), 1)
        for key in ("first_name", "email", "phone", "linkedin", "city", "university"):
            self.assertNotIn('name="ans_%s"' % key, facts.group(1))
            self.assertIn('name="ans_%s"' % key, form)

    def test_facts_save_and_show_again(self):
        s, _h, _ = self.post("/profile", {"yoe": "4", "ans_present": "1", "ans_country": "India", "ans_notice_days": "2 months",
                                          "ans_current_ctc": "18 LPA", "ans_expected_ctc": "24 LPA", "ans_min_pay": "INR 1800000",
                                          "ans_authorized_to_work": "yes", "ans_needs_sponsorship": "no",
                                          "ans_willing_to_relocate": "yes", "ans_work_authorised_in": "India"})
        self.assertEqual(s, 303)
        a = self.apply.answers
        self.assertEqual((a["notice_days"], a["current_ctc"], a["expected_ctc"], a["min_pay"], a["authorized_to_work"],
                          a["needs_sponsorship"], a["willing_to_relocate"], a["work_authorised_in"]),
                         ("60", "18 LPA", "24 LPA", "INR 1800000", True, False, True, "India"))
        self.assertEqual(self.page_flash(), "Saved.")
        body = self.get("/profile")[2]
        self.assertRegex(body, r'name="ans_notice_days"[^>]*value="60"|value="60"[^>]*name="ans_notice_days"')
        self.assertIn('value="18 LPA"', body)

    def test_weeks_immediate_and_an_unreadable_notice(self):
        for typed, kept in (("8 weeks", "56"), ("Immediate", "0"), ("90", "90")):
            self.post("/profile", {"yoe": "4", "ans_present": "1", "ans_notice_days": typed})
            self.assertEqual(self.apply.answers["notice_days"], kept, typed)
        self.post("/profile", {"yoe": "4", "ans_present": "1", "ans_notice_days": "30-60 days"})
        self.assertEqual(self.apply.answers["notice_days"], "30-60 days")
        self.assertIn("write it as 60 days, 8 weeks or 2 months", self.page_flash())
