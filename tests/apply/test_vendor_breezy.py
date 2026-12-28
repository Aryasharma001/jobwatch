"""Breezy: reading the form from the raw apply page (script#portal-data), the apply address, the assist-only verdict, and (with
JOBWATCH_BROWSER=1) filling the recorded page in a real browser. Fixtures: breezy_apply_get.html (the raw answer: an empty shell
plus the JSON) and breezy_form.html (the page after it rendered), both recorded from a real Breezy apply page with neutral data."""
from __future__ import annotations

import json
import re
import unittest
from unittest import mock

from jobwatch.apply import forms, resolver, runner
from jobwatch.models import Job
from tests.apply._common import HomeTestCase
from tests.apply._vendor import ENABLED, LocalPages, page_html

SECTION = "section_1700000000001_question_"
JOB = Job(source="breezy", company="Acme Corp", token="acme", id="0c0000000001", title="Software Engineer", location="Berlin, Germany",
          url="https://acme.breezy.hr/p/0c0000000001-software-engineer",
          apply_url="https://acme.breezy.hr/p/0c0000000001-software-engineer")
# The job is in Germany and the profile in India: "Do you require visa sponsorship?" is the person's own saved answer here.
RULES = [{"match": "live near one of our offices", "answer": "Yes"}, {"match": "require visa sponsorship", "answer": "No"}]


def questions():
    return forms.parse_breezy(page_html("breezy_apply_get.html"))


def with_form_setting(**settings) -> str:
    html = page_html("breezy_apply_get.html")
    m = re.search(r"(<script id=\"portal-data\" type=\"application/json\">)(.*?)(</script>)", html, re.S)
    d = json.loads(m.group(2))
    d["data"]["position"]["application_form"].update(settings)
    return html[:m.start(2)] + json.dumps(d).replace("</", "<\\/") + html[m.end(2):]


class ParseTests(unittest.TestCase):
    def test_the_raw_page_has_no_form_only_the_json(self):
        html = page_html("breezy_apply_get.html")
        self.assertNotIn("<input", html)
        self.assertIn('id="portal-data"', html)

    def test_standard_fields_and_questions(self):
        got = [(q.label, q.required, q.kind, q.name, q.widget, q.options) for q in questions()]
        self.assertEqual(got, [
            ("Full Name", True, "text", "cName", "", []),
            ("Email Address", True, "text", "cEmail", "", []),
            ("Phone Number", False, "text", "cPhoneNumber", "", []),
            ("Resume", False, "file", "cResume", "", []),
            ("Experience Summary", False, "textarea", "cSummary", "", []),
            ("Cover Letter", False, "textarea", "cCoverLetter", "", []),
            ("Which location are you applying for", False, "select", "cLocation", "", ["Carlsbad, CA", "New York, NY", "Marietta, GA"]),
            ("Do you require visa sponsorship?", True, "select", SECTION + "0", "radio", ["Yes", "No"]),
            ("Do you live near one of our offices?", True, "select", SECTION + "1", "radio", ["Yes", "No"]),
            ("LinkedIn", True, "text", SECTION + "2", "", []),
            ("Github", False, "text", SECTION + "3", "", []),
            ("Personal Website", False, "text", SECTION + "4", "", []),
        ])
        self.assertEqual(questions().meta["captcha"], "")

    def test_the_question_names_are_the_ones_the_rendered_page_uses(self):
        page = page_html("breezy_form.html")
        for q in questions():
            if q.name.startswith(SECTION) or q.name in ("cName", "cEmail", "cPhoneNumber", "cSummary", "cCoverLetter", "cLocation", "cResume"):
                self.assertIn('name="%s"' % q.name, page, q.name)

    def test_the_required_flags_match_what_the_rendered_page_shows(self):
        page = page_html("breezy_form.html")
        for q in questions():
            if q.kind in ("text", "select") and q.name != "cLocation":
                tag = re.search(r"<input[^>]*name=\"%s\"[^>]*>" % re.escape(q.name), page).group(0)
                self.assertEqual(" required=" in tag, q.required, q.name)

    def test_honeypot_token_and_sms_opt_in_are_never_questions(self):
        names = {q.name for q in questions()}
        labels = " ".join(q.label.lower() for q in questions())
        for never in ("hp_7f2b", "form_token", "smsConsent", "questions", "questionnaireVersion"):
            self.assertNotIn(never, names)
        self.assertNotIn("text messages", labels)
        self.assertIn('id="hp_7f2b"', page_html("breezy_form.html"))       # the trap is on the page the browser fills

    def test_hidden_fields_stay_out_and_required_sub_forms_go_to_the_person(self):
        qs = forms.parse_breezy(with_form_setting(work_history="required", education="optional", address="hidden", headline="required"))
        by = {q.label: q for q in qs}
        self.assertEqual((by["Work History"].kind, by["Work History"].required), ("other", True))
        self.assertEqual((by["Headline"].kind, by["Headline"].required), ("other", True))
        self.assertNotIn("Education", by)
        self.assertNotIn("Address", by)
        qs = forms.parse_breezy(with_form_setting(resume="required", phone_number="hidden"))
        self.assertTrue(next(q for q in qs if q.name == "cResume").required)
        self.assertNotIn("cPhoneNumber", {q.name for q in qs})

    def test_a_page_without_the_json_raises(self):
        for html in ("", "<html><body><div id=\"react-root\"></div></body></html>",
                     '<script id="portal-data" type="application/json">{not json</script>',
                     '<script id="portal-data" type="application/json">{"data": {"position": {}}}</script>'):
            with self.subTest(html=html[:40]), self.assertRaises(RuntimeError) as cm:
                forms.parse_breezy(html)
            self.assertNotIsInstance(cm.exception, forms.PostingGone)


class AddressTests(unittest.TestCase):
    def test_apply_url_is_the_posting_address_plus_apply(self):
        self.assertEqual(forms.apply_url(JOB), "https://acme.breezy.hr/p/0c0000000001-software-engineer/apply")
        row = {"source": "breezy", "token": "acme", "id": 9, "job_id": "0c0000000001",
               "url": "https://acme.breezy.hr/p/0c0000000001-software-engineer/apply/"}
        self.assertEqual(forms.apply_url(row), "https://acme.breezy.hr/p/0c0000000001-software-engineer/apply")

    def test_no_address_is_guessed_when_the_row_lacks_the_posting_link(self):
        for url in ("", "https://careers.acme.example/p/0c0000000001-software-engineer", "https://acme.breezy.hr/",
                    "https://acme.breezy.hr/p/0d0000000002-other-job", "not a url"):
            with self.subTest(url=url):
                self.assertEqual(forms.apply_url({"source": "breezy", "token": "acme", "job_id": "0c0000000001", "url": url}), "")

    def test_read_form_gets_the_apply_page_once(self):
        with mock.patch.object(forms.net, "http_get", return_value=page_html("breezy_apply_get.html")) as g, \
                mock.patch.object(forms.net, "get_json", side_effect=AssertionError("no JSON endpoint")), \
                mock.patch.object(forms.net, "post_json", side_effect=AssertionError("never POST")):
            qs = forms.read_form(JOB)
        self.assertEqual(g.call_args_list, [mock.call("https://acme.breezy.hr/p/0c0000000001-software-engineer/apply")])
        self.assertEqual(qs[0].name, "cName")

    def test_a_row_without_the_posting_link_is_unavailable_with_a_plain_reason_and_no_request(self):
        row = {"source": "breezy", "token": "acme", "job_id": "0c0000000001", "url": ""}
        with mock.patch.object(forms.net, "http_get", side_effect=AssertionError("no network")):
            with self.assertRaises(RuntimeError) as cm:
                forms.read_form(row)
        self.assertIn("no posting address", str(cm.exception))

    def test_a_404_or_410_on_the_apply_page_means_the_posting_is_gone(self):
        for status in (404, 410):
            with self.subTest(status=status), mock.patch.object(forms.net, "http_get",
                                                                side_effect=forms.net.HttpError(status, "https://example.com/x")):
                with self.assertRaises(forms.PostingGone):
                    forms.read_form(JOB)
        with mock.patch.object(forms.net, "http_get", side_effect=forms.net.HttpError(503, "https://example.com/x")):
            with self.assertRaises(forms.net.HttpError) as cm:
                forms.read_form(JOB)
        self.assertNotIsInstance(cm.exception, forms.PostingGone)


class VerdictTests(HomeTestCase):
    def test_breezy_is_assist_only_with_a_plain_reason(self):
        verdict, why = runner.preflight(JOB)
        self.assertEqual(verdict, "assist")
        self.assertIn("confirmation page", why)
        self.assertEqual(runner.preflight(JOB, resolver.build_plan(JOB, self.answers(rules=RULES), questions()))[0], "assist")
        self.assertIn("breezy", runner.REQUIRED_SCAN_SOURCES)

    def test_unattended_never_opens_a_browser(self):
        with mock.patch.object(resolver, "read_form", return_value=questions()), \
                mock.patch.object(runner, "_load_playwright", side_effect=AssertionError("must not launch")):
            status, note = runner.run_apply(JOB, self.answers(rules=RULES), auto_submit=True, unattended=True)
        self.assertEqual(status, "NEEDS_HUMAN")
        self.assertIn("confirmation page", note)

    def test_an_unanswered_required_question_stops_before_any_browser(self):
        with mock.patch.object(resolver, "read_form", return_value=questions()), \
                mock.patch.object(runner, "_load_playwright", side_effect=AssertionError("must not launch")):
            status, note = runner.run_apply(JOB, self.answers(), auto_submit=True)
        self.assertEqual(status, "NEEDS_HUMAN")
        self.assertIn("Do you live near one of our offices?", note)


@unittest.skipUnless(ENABLED, "set JOBWATCH_BROWSER=1 and install playwright to run real-browser tests")
class RealBrowserTests(LocalPages):
    page = "breezy_form.html"

    def test_the_planned_fields_fill_and_read_back(self):
        plan = resolver.build_plan(JOB, self.answers(rules=RULES), questions())
        self.assertTrue(plan.ready, plan.missing)
        with self.browser_page(self.page) as p:
            self.assertEqual(runner._fill_all(p, plan.fills, lambda *a: None), [])
            self.assertEqual(runner._empty_required(p, plan.fills), [])
            self.assertEqual(p.input_value('[name="cName"]'), "Test User")
            self.assertEqual(p.input_value('[name="cEmail"]'), "test@example.com")
            self.assertEqual(p.input_value('[name="cPhoneNumber"]'), "+911234567890")
            self.assertEqual(p.input_value('[name="%s2"]' % SECTION), "https://example.com/in/test")
            self.assertTrue(p.is_checked('input[name="%s0"][value="No"]' % SECTION))
            self.assertTrue(p.is_checked('input[name="%s1"][value="Yes"]' % SECTION))
            self.assertEqual(p.evaluate("document.querySelector('#main-attachment').files[0].name"), "resume.pdf")
            self.assertEqual(p.input_value("#hp_7f2b"), "")                      # the honeypot is never touched
            self.assertEqual(p.input_value("#form_token"), "TOKEN")
            self.assertFalse(p.is_checked('[name="smsConsent"]'))
            self.assertEqual(p.evaluate("window.__submits || 0"), 0)

    def test_auto_submit_still_only_fills_and_never_clicks_submit(self):
        self.patches(self.page, questions())
        status, note = runner.run_apply(JOB, self.answers(rules=RULES), auto_submit=True, headless=True)
        self.assertEqual(status, "FILLED")
        self.assertIn("confirmation page", note)

    def test_a_required_control_missing_from_the_plan_stops_the_run(self):
        self.patches(self.page, [q for q in questions() if q.label != "LinkedIn"])
        status, note = runner.run_apply(JOB, self.answers(rules=RULES), auto_submit=True, headless=True)
        self.assertEqual(status, "NEEDS_HUMAN")
        self.assertIn("required, not in the plan", note)

    def test_nothing_on_the_page_is_submitted_by_the_fill(self):
        plan = resolver.build_plan(JOB, self.answers(rules=RULES), questions())
        with self.browser_page(self.page) as p:
            runner._fill_all(p, plan.fills, lambda *a: None)
            self.assertEqual(p.evaluate("window.__submits || 0"), 0)
            self.assertFalse(p.is_visible(".confirmation-container"))


class NoSubmitClickWhenAssistTests(HomeTestCase):
    def test_assist_turns_auto_submit_off_before_the_browser(self):
        seen = {}

        def fake(job, plan, sp, auto_submit, *a, **kw):
            seen["auto_submit"] = auto_submit
            return "FILLED", "filled"
        with mock.patch.object(resolver, "read_form", return_value=questions()), \
                mock.patch.object(runner, "_load_playwright", return_value=object()), \
                mock.patch.object(runner, "_run_in_browser", side_effect=fake):
            runner.run_apply(JOB, self.answers(rules=RULES), auto_submit=True)
        self.assertIs(seen["auto_submit"], False)


if __name__ == "__main__":
    unittest.main()
