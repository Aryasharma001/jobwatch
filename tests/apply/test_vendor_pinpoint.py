"""Pinpoint: reading the `/applications/new` page (server-rendered inputs plus the JSON props of its React fields), the apply address,
the assist-only verdict, and (with JOBWATCH_BROWSER=1) filling the recorded page in a real browser. Fixtures: pinpoint_apply_get.html
(the form of the raw answer, before any script ran) and pinpoint_form.html (the page after React rendered), both recorded from a real
Pinpoint application page with neutral data."""
from __future__ import annotations

import unittest
from unittest import mock

from jobwatch.apply import forms, resolver, runner
from jobwatch.models import Job
from tests.apply._common import HomeTestCase
from tests.apply._vendor import ENABLED, LocalPages, page_html

UUID = "00000000-0000-4000-8000-000000000001"
LINK = f"https://acme.pinpointhq.com/en/postings/{UUID}"
JOB = Job(source="pinpoint", company="Acme Corp", token="acme", id=UUID, title="Software Engineer", location="Springfield, UK",
          url=LINK, apply_url=LINK)
A = "application_form[application][answers_attributes][%d][boolean_answer]"
UK = "Are you permanently based in the UK?"
SPONSOR = ("Do you currently need, or will you require in the future, Acme Corp to sponsor your work authorization in the country "
           "of employment?")
BEFORE = "Have you previously worked for Acme Corp (including any of its portfolios) or Globex?"
RULES = [{"match": "address line 1", "answer": "1 Example Street"}, {"match": "town", "answer": "Springfield"},
         {"match": "postcode", "answer": "AB1 2CD"}, {"match": "permanently based in the uk", "answer": "No"},
         {"match": "previously worked for acme corp", "answer": "No"}]


def questions(page="pinpoint_apply_get.html"):
    return forms.parse_pinpoint(page_html(page))


def for_the_browser():
    """The form as read, minus the sponsorship question (the resolver leaves it to the person) and Country (a React select that
    only works with the page's own scripts, which the recorded page does not carry)."""
    form = questions()
    form[:] = [q for q in form if q.label not in (SPONSOR, "Country")]
    return form


class ParseTests(unittest.TestCase):
    def test_questions_in_page_order_with_kinds_names_and_required(self):
        got = [(q.label, q.required, q.kind, q.name, q.widget) for q in questions()]
        self.assertEqual(got, [
            ("First Name", True, "text", "application_form_application_first_name", ""),
            ("Last Name", True, "text", "application_form_application_last_name", ""),
            ("Email Address", True, "text", "application_form_application_email", ""),
            ("Phone", True, "text", "application_form_application_phone", ""),
            ("LinkedIn URL", False, "text", "application_form_application_linkedin_url", ""),
            ("Country", True, "select", "application_form[application][country]", ""),
            ("Address Line 1", True, "text", "application_form[application][address1]", ""),
            ("Address Line 2", False, "text", "application_form[application][address2]", ""),
            ("Town", True, "text", "application_form[application][town]", ""),
            ("Postcode", True, "text", "application_form[application][postcode]", ""),
            ("Résumé / CV", True, "file", "application_form[application][cv]", ""),
            ("Personal Summary This section is optional. Use it to tell us a little more about yourself.", False, "textarea",
             "personal-summary", ""),
            (UK, True, "select", A % 0, "radio"),
            (SPONSOR, True, "select", A % 1, "radio"),
            (BEFORE, True, "select", A % 2, "radio"),
            ("This role is hybrid, with 2 to 3 days a week in the Springfield area. Do you currently live within about an hour's "
             "commute of Springfield, or are you willing to relocate?", False, "textarea",
             "application_form_application_answers_attributes_3_text_answer", ""),
        ])
        by = {q.label: q for q in questions()}
        self.assertEqual(by[UK].options, ["true", "false"])
        self.assertIn("India", by["Country"].options)
        self.assertEqual(questions().meta["captcha"], "")

    def test_the_names_are_the_ones_the_rendered_page_uses(self):
        page = page_html("pinpoint_form.html")
        for q in questions():
            self.assertTrue('name="%s"' % q.name in page or 'id="%s"' % q.name in page, q.name)
        for i in range(3):
            self.assertIn('name="%s" required="" tabindex="0" type="radio" value="true"' % (A % i), page)

    def test_the_consent_box_and_the_diversity_selects_are_never_questions(self):
        names = {q.name for q in questions()} | {q.name for q in forms.parse_pinpoint(page_html("pinpoint_form.html"))}
        labels = " ".join(q.label.lower() for q in questions())
        self.assertNotIn("application_process_information", names)
        self.assertNotIn("application[process_information]", names)
        self.assertNotIn("process your personal information", labels)
        for never in ("gender", "ethnic", "religion", "marital", "age bracket", "disability", "veteran", "pronoun"):
            self.assertNotIn(never, labels)
        self.assertFalse(any("authenticity_token" in n or "question_id" in n or "phone_iso2" in n for n in names), names)

    def test_a_required_question_of_an_unseen_kind_goes_to_the_person(self):
        html = page_html("pinpoint_apply_get.html").replace("Shared::Form::Questions::Longtext", "Shared::Form::Questions::Date") \
            .replace('"required": false}', '"required": true}')
        q = next(q for q in forms.parse_pinpoint(html) if q.label.startswith("This role is hybrid"))
        self.assertEqual((q.kind, q.required, q.name), ("other", True, ""))

    def test_a_page_without_the_form_raises(self):
        for html in ("", "<html><body><h1>Careers at Acme Corp</h1></body></html>"):
            with self.subTest(html=html[:30]), self.assertRaises(RuntimeError) as cm:
                forms.parse_pinpoint(html)
            self.assertNotIsInstance(cm.exception, forms.PostingGone)


class AddressTests(unittest.TestCase):
    def test_apply_url_is_the_posting_apply_now_address(self):
        self.assertEqual(forms.apply_url(JOB), LINK + "/applications/new")
        for url in (f"https://acme.pinpointhq.com/postings/{UUID}", LINK + "/applications/new", LINK + "/"):
            with self.subTest(url=url):
                self.assertEqual(forms.apply_url({"source": "pinpoint", "token": "acme", "job_id": UUID, "url": url}),
                                 LINK + "/applications/new")

    def test_no_address_is_guessed_when_the_row_lacks_the_posting_link(self):
        for url in ("", "https://careers.acme.example/en/postings/" + UUID, "https://acme.pinpointhq.com/",
                    "https://acme.pinpointhq.com/en/postings/00000000-0000-4000-8000-000000000002", "not a url"):
            with self.subTest(url=url):
                self.assertEqual(forms.apply_url({"source": "pinpoint", "token": "acme", "job_id": UUID, "url": url}), "")

    def test_read_form_gets_the_application_page_once(self):
        with mock.patch.object(forms.net, "http_get", return_value=page_html("pinpoint_apply_get.html")) as g, \
                mock.patch.object(forms.net, "post_json", side_effect=AssertionError("never POST")):
            qs = forms.read_form(JOB)
        self.assertEqual(g.call_args_list, [mock.call(LINK + "/applications/new")])
        self.assertEqual(len(qs), 16)

    def test_a_404_on_the_application_page_means_the_posting_is_gone(self):
        with mock.patch.object(forms.net, "http_get", side_effect=forms.net.HttpError(404, "https://example.com/x")), \
                self.assertRaises(forms.PostingGone):
            forms.read_form(JOB)
        row = {"source": "pinpoint", "token": "acme", "job_id": UUID, "url": ""}
        with mock.patch.object(forms.net, "http_get", side_effect=AssertionError("no network")), self.assertRaises(RuntimeError) as cm:
            forms.read_form(row)
        self.assertIn("pinpointhq.com board", str(cm.exception))


class VerdictTests(HomeTestCase):
    def test_pinpoint_is_assist_only_because_of_the_consent_box(self):
        verdict, why = runner.preflight(JOB)
        self.assertEqual(verdict, "assist")
        self.assertIn("consent box that jobwatch never ticks", why)
        self.assertNotIn("pinpoint", runner.REQUIRED_SCAN_SOURCES)     # its required-box sweep could tick the consent

    def test_yes_no_radios_are_answered_by_their_true_false_values(self):
        plan = resolver.build_plan(JOB, self.answers(rules=RULES), questions())
        by = {f.name: f for f in plan.fills}
        self.assertEqual((by[A % 0].option or by[A % 0].value), "false")
        self.assertEqual((by[A % 2].option or by[A % 2].value), "false")
        self.assertIn(SPONSOR, [q.label for q in plan.missing])

    def test_unattended_never_opens_a_browser(self):
        with mock.patch.object(resolver, "read_form", return_value=for_the_browser()), \
                mock.patch.object(runner, "_load_playwright", side_effect=AssertionError("must not launch")):
            status, note = runner.run_apply(JOB, self.answers(rules=RULES), auto_submit=True, unattended=True)
        self.assertEqual(status, "NEEDS_HUMAN")
        self.assertIn("consent box", note)


@unittest.skipUnless(ENABLED, "set JOBWATCH_BROWSER=1 and install playwright to run real-browser tests")
class RealBrowserTests(LocalPages):
    page = "pinpoint_form.html"

    def test_the_planned_fields_fill_and_read_back_and_the_consent_stays_unticked(self):
        plan = resolver.build_plan(JOB, self.answers(rules=RULES), for_the_browser())
        self.assertTrue(plan.ready, plan.missing)
        with self.browser_page(self.page) as p:
            sent = []
            p.on("request", lambda r: sent.append(r.method) if r.method != "GET" else None)
            self.assertEqual(runner._fill_all(p, plan.fills, lambda *a: None), [])
            self.assertEqual(p.input_value("#application_form_application_first_name"), "Test")
            self.assertEqual(p.input_value("#application_form_application_email"), "test@example.com")
            self.assertEqual(p.input_value("#application_form_application_phone"), "+911234567890")
            self.assertEqual(p.input_value("#address1"), "1 Example Street")
            self.assertEqual(p.input_value("#postcode"), "AB1 2CD")
            self.assertTrue(p.is_checked("#application_form_application_answers_attributes_0_boolean_answer_false"))
            self.assertTrue(p.is_checked("#application_form_application_answers_attributes_2_boolean_answer_false"))
            self.assertFalse(p.is_checked("#application_form_application_answers_attributes_1_boolean_answer_true"))
            self.assertFalse(p.is_checked("#application_form_application_answers_attributes_1_boolean_answer_false"))
            self.assertEqual(p.evaluate("document.getElementById('application_form[application][cv]').files[0].name"), "resume.pdf")
            self.assertFalse(p.is_checked("#application_process_information"))
            self.assertEqual(p.input_value('[name="authenticity_token"]'), "TESTTOKEN")
            self.assertEqual(sent, [])

    def test_auto_submit_still_only_fills_and_never_clicks_submit(self):
        self.patches(self.page, for_the_browser())
        status, note = runner.run_apply(JOB, self.answers(rules=RULES), auto_submit=True, headless=True)
        self.assertEqual(status, "FILLED")
        self.assertIn("consent box", note)


if __name__ == "__main__":
    unittest.main()
