"""Recruitee against what real pages showed on 2026-12-28 (GET only, sanitised): an offer from the public offers list
(fixtures/html/recruitee_offer.json), its server rendered apply page (fixtures/html/recruitee_apply.html) and the posting page a
custom-domain careers site redirects /c/new to (fixtures/html/recruitee_custom_domain.html). The parser and verdict tests always
run; the filler tests drive a real local browser and run only with JOBWATCH_BROWSER=1.
"""
from __future__ import annotations

import json
import unittest
from unittest import mock

from jobwatch.apply import forms, resolver, runner
from jobwatch.models import Job
from tests.apply._common import HomeTestCase
from tests.apply.fakes import HTML_DIR
from tests.apply.test_browser import ENABLED
from tests.apply.test_vendor_workable import LocalPages, _Pages

RECRUITEE_JOB = Job(source="recruitee", company="Acme Corp", token="acme", id="4000101", title="Software Engineer",
                    url="https://acme.recruitee.com/o/software-engineer",
                    apply_url="https://acme.recruitee.com/o/software-engineer/c/new")
RULES = [{"match": "right to live and work in the uk", "answer": "Yes"}, {"match": "commutable distance", "answer": "No"}]
# The page names its open questions by ids that are not the offers-list ids (5000101...): the filler finds them by label/legend.
PAGE_IDS = {"Do you have the right to live and work in the UK?": "7900101",
            "Do you live within a commutable distance of our office in Springfield?": "7900102",
            "How long is your notice period?": "7900103", "What is your salary expectation?": "7900104"}


def real_offer():
    return json.loads((HTML_DIR / "recruitee_offer.json").read_text(encoding="utf-8"))


class RecruiteeRealJsonTests(HomeTestCase):
    def plan(self, offer=None):
        with mock.patch.object(resolver, "read_form", return_value=forms.parse_recruitee(offer or real_offer(), "4000101")):
            return resolver.build_plan(RECRUITEE_JOB, self.answers(rules=RULES))

    def test_the_form_records_the_pages_hcaptcha(self):
        self.assertEqual(forms.parse_recruitee(real_offer(), "4000101").meta["captcha"], "hcaptcha-invisible")
        self.assertEqual(self.plan().captcha, "hcaptcha-invisible")

    def test_open_questions_are_found_by_label_not_by_the_lists_ids(self):
        form = forms.parse_recruitee(real_offer(), "4000101")
        api_ids = {str(q["id"]) for q in real_offer()["offers"][0]["open_questions"]}
        self.assertFalse(api_ids & set(PAGE_IDS.values()))
        opens = [q for q in form if q.label in PAGE_IDS]
        self.assertEqual(len(opens), 4)
        self.assertTrue(all(q.name == "" for q in opens))
        self.assertEqual({q.label: q.widget for q in opens if q.kind == "bool"},
                         {k: "group" for k in list(PAGE_IDS)[:2]})

    def test_strict_captcha_leaves_recruitee_for_a_person(self):
        plan = self.plan()
        self.assertEqual(plan.missing, [])
        self.assertEqual(runner.preflight(RECRUITEE_JOB, plan), ("auto", ""))     # an invisible CAPTCHA alone does not block
        with mock.patch.object(resolver, "read_form", return_value=forms.parse_recruitee(real_offer(), "4000101")), \
                mock.patch.object(runner, "_load_playwright", side_effect=AssertionError("no browser")):
            status, note = runner.run_apply(RECRUITEE_JOB, self.answers(rules=RULES), auto_submit=True, unattended=True,
                                            strict_captcha=True)
        self.assertEqual(status, "NEEDS_HUMAN")
        self.assertIn("hcaptcha-invisible", note)
        self.assertTrue(note.endswith("[captcha]"))

    def test_the_send_button_is_the_only_fallback_submit(self):
        ok = runner.SUBMIT_WORD_RE.fullmatch
        for text in ("Send", "Submit", "Apply", "Apply now", "Send application"):
            self.assertTrue(ok(text), text)
        for text in ("Cancel", "Back", "Save", "Save draft", "Share this job", "Apply with Indeed", "Send me job alerts", "Subscribe"):
            self.assertFalse(ok(text), text)


@unittest.skipUnless(ENABLED, "set JOBWATCH_BROWSER=1 and install playwright to run real-browser tests")
class RecruiteeRealDomTests(LocalPages):
    def plan(self, offer=None, page="recruitee_apply.html"):
        self.patches(page, forms.parse_recruitee(offer or real_offer(), "4000101"))
        return resolver.build_plan(RECRUITEE_JOB, self.answers(rules=RULES))

    def test_every_planned_field_is_filled_and_read_back(self):
        plan = self.plan()
        self.assertEqual(len(plan.fills), 8)
        page = self.browser()
        page.goto(self.url("recruitee_apply.html"))
        self.assertEqual(runner._fill_all(page, plan.fills, lambda *a: None, strict=True), [])
        values = {f.label: f.value for f in plan.fills}
        self.assertEqual(page.input_value('[name="candidate.name"]'), "Test User")
        self.assertEqual(page.input_value('[name="candidate.email"]'), "test@example.com")
        self.assertEqual(page.input_value('[name="candidate.phone"]'), "+911234567890")
        self.assertEqual(page.evaluate("document.querySelector('[name=\"candidate.cv\"]').files[0].name"), "resume.pdf")
        self.assertEqual(page.evaluate("document.querySelector('[name=\"candidate.photo\"]').files.length"), 0)
        q = "candidate.openQuestionAnswers.%s.%s"
        self.assertTrue(page.is_checked(f'[name="{q % ("7900101", "flag")}"][value="true"]'))
        self.assertTrue(page.is_checked(f'[name="{q % ("7900102", "flag")}"][value="false"]'))
        self.assertEqual(page.input_value(f'[name="{q % ("7900103", "content")}"]'), values["How long is your notice period?"])
        self.assertEqual(page.input_value(f'[name="{q % ("7900104", "content")}"]'), values["What is your salary expectation?"])
        self.assertEqual(runner._empty_required(page, plan.fills), [])
        self.assertEqual(runner._empty_required(page, [], before_submit=True), [])
        self.assertEqual(self.settle_hits(page), [])

    def test_assisted_run_never_clicks_send(self):
        self.plan()
        status, _ = runner.run_apply(RECRUITEE_JOB, self.answers(rules=RULES), auto_submit=False, headless=True)
        self.assertEqual(status, "FILLED")
        self.assertEqual(_Pages.hits, [])

    def test_auto_submit_clicks_send_once(self):
        self.plan()
        status = runner.run_apply(RECRUITEE_JOB, self.answers(rules=RULES), auto_submit=True, headless=True)
        self.assertEqual(status, ("SUBMITTED", "auto-submitted"))
        self.assertEqual(_Pages.hits, ["/__submitted"])

    def test_a_save_button_after_send_is_never_taken_for_submit(self):
        self.plan()
        page = self.browser()
        page.goto(self.url("recruitee_apply.html"))
        page.evaluate("""() => { const b = document.createElement('button'); b.type = 'submit'; b.textContent = 'Save draft';
            document.getElementById('offer-application-form').appendChild(b); }""")
        btn = runner._submit_button(page)
        self.assertEqual(btn.get_attribute("data-testid"), "submit-application-form-button")

    def test_a_required_question_the_plan_missed_stops_the_run(self):
        offer = real_offer()
        offer["offers"][0]["open_questions"] = offer["offers"][0]["open_questions"][:3]      # salary question unknown to the plan
        self.plan(offer)
        status, note = runner.run_apply(RECRUITEE_JOB, self.answers(rules=RULES), auto_submit=True, headless=True)
        self.assertEqual(status, "NEEDS_HUMAN")
        self.assertIn("What is your salary expectation?", note)
        self.assertEqual(_Pages.hits, [])

    def test_a_custom_domain_posting_page_is_left_for_a_person_without_a_click(self):
        self.plan(page="recruitee_custom_domain.html")
        with mock.patch.object(runner, "_open_application", side_effect=AssertionError("must not look for an Apply button")):
            status, note = runner.run_apply(RECRUITEE_JOB, self.answers(rules=RULES), auto_submit=True, headless=True)
        self.assertEqual(status, "NEEDS_HUMAN")
        self.assertIn("the company's own site hosts this application, open it yourself", note)
        self.assertIn("recruitee_custom_domain.html", note)
        self.assertEqual(_Pages.hits, [])


if __name__ == "__main__":
    unittest.main()
