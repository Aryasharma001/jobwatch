"""Freshteam: reading the posting page's field list (JSON in the submit button's onclick), the apply address (the posting page with
`#applicant-form`, which makes the page show its form), the assist-only verdict, the resume uploaded first, and (with
JOBWATCH_BROWSER=1) filling the recorded page in a real browser. Fixtures: freshteam_apply_get.html (the application block of the raw
answer) and freshteam_form.html (the page with its form shown), both recorded from a real Freshteam posting with neutral data."""
from __future__ import annotations

import html as H
import json
import re
import unittest
from unittest import mock

from jobwatch.apply import forms, resolver, runner
from jobwatch.models import Job
from tests.apply._common import HomeTestCase
from tests.apply._vendor import ENABLED, LocalPages, page_html

LINK = "https://acme.freshteam.com/jobs/TESTJOB0001/software-engineer"
JOB = Job(source="freshteam", company="Acme Corp", token="acme", id="TESTJOB0001", title="Software Engineer", location="Pune, India",
          url=LINK, apply_url=LINK)
L = "applicant[lead_attributes[%s]]"


def questions(page="freshteam_apply_get.html"):
    return forms.parse_freshteam(page_html(page))


def with_fields(change) -> str:
    """The raw page with its embedded field list changed by `change(list)`."""
    page = page_html("freshteam_apply_get.html")
    m = re.search(r"(onclick=\"return validateform\(event,)([^\"]*)(\)\")", page)
    defs = json.loads(H.unescape(m.group(2)))
    change(defs)
    return page[:m.start(2)] + H.escape(json.dumps(defs), quote=True) + page[m.end(2):]


class ParseTests(unittest.TestCase):
    def test_the_embedded_field_list_gives_labels_and_required(self):
        got = [(q.label, q.required, q.kind, q.name) for q in questions()]
        self.assertEqual(got, [
            ("Resume", True, "file", "uploadFile"),
            ("First Name", True, "text", L % "first_name"),
            ("Middle Name", False, "text", L % "middle_name"),
            ("Last Name", True, "text", L % "last_name"),
            ("Email", True, "text", L % "email"),
            ("Mobile", False, "text", L % "mobile"),
            ("Phone", False, "text", L % "phone"),
            ("Social Network and Web Links: Hyperlink", False, "text", "applicant[lead_attributes][profile_links][][url]"),
        ])
        self.assertEqual(questions().meta["captcha"], "recaptcha-checkbox")

    def test_no_control_carries_a_required_attribute_so_the_list_decides(self):
        tag = re.search(r"<input[^>]*name=\"applicant\[lead_attributes\[first_name\]\]\"[^>]*>", page_html("freshteam_form.html")).group(0)
        self.assertNotIn("required", tag)
        made_optional = with_fields(lambda d: d[0]["field_options"].update(required_in_external_form=False))
        self.assertFalse(next(q for q in forms.parse_freshteam(made_optional) if q.name == L % "first_name").required)

    def test_the_names_are_the_ones_the_shown_form_uses(self):
        page = page_html("freshteam_form.html")
        for q in questions():
            self.assertTrue('name="%s"' % q.name in page or 'id="%s"' % q.name in page, q.name)

    def test_hidden_tokens_and_the_captcha_answer_are_never_questions(self):
        names = {q.name for q in questions()}
        for never in ("authenticity_token", "g-recaptcha-response", "applicant[lead_id]", L % "source_id", L % "city",
                      "applicant[original_source]", "utf8"):
            self.assertNotIn(never, names)

    def test_click_added_rows_and_unseen_fields_go_to_the_person_when_required(self):
        def change(d):
            for f in d:
                if f["name"] == "employer":
                    f["field_options"]["required_in_external_form"] = True
            d.append({"name": "cf_notice_period", "column_name": "cf_notice_period", "label": "Notice period", "field_type": 1,
                      "position": 14, "field_options": {"required_in_external_form": True}})
        by = {q.label: q for q in forms.parse_freshteam(with_fields(change))}
        self.assertEqual((by["Employer"].kind, by["Employer"].required), ("other", True))
        self.assertEqual((by["Notice period"].kind, by["Notice period"].name), ("other", ""))
        self.assertNotIn("Education", by)

    def test_an_optional_resume_follows_the_page_switch(self):
        page = page_html("freshteam_apply_get.html").replace('value="true" id="required_resume"', 'value="false" id="required_resume"')
        self.assertFalse(forms.parse_freshteam(page)[0].required)

    def test_a_page_without_the_form_raises(self):
        for html in ("", "<html><body>Sorry, this job is no longer open.</body></html>"):
            with self.subTest(html=html[:20]), self.assertRaises(RuntimeError):
                forms.parse_freshteam(html)


class AddressTests(unittest.TestCase):
    def test_apply_url_is_the_posting_page_showing_its_form(self):
        self.assertEqual(forms.apply_url(JOB), LINK + "#applicant-form")
        self.assertEqual(forms.apply_url({"source": "freshteam", "token": "acme", "job_id": "TESTJOB0001",
                                          "url": "https://acme.freshteam.com/jobs/TESTJOB0001"}),
                         "https://acme.freshteam.com/jobs/TESTJOB0001#applicant-form")

    def test_no_address_is_guessed(self):
        for url in ("", "https://careers.acme.example/jobs/TESTJOB0001/x", "https://acme.freshteam.com/jobs",
                    "https://acme.freshteam.com/jobs/TESTJOB0002/other"):
            with self.subTest(url=url):
                self.assertEqual(forms.apply_url({"source": "freshteam", "token": "acme", "job_id": "TESTJOB0001", "url": url}), "")

    def test_read_form_gets_the_posting_page_once_without_the_fragment(self):
        with mock.patch.object(forms.net, "http_get", return_value=page_html("freshteam_apply_get.html")) as g:
            qs = forms.read_form(JOB)
        self.assertEqual(g.call_args_list, [mock.call(LINK)])
        self.assertEqual(len(qs), 8)


class VerdictTests(HomeTestCase):
    def test_freshteam_is_assist_only_because_of_the_recaptcha_checkbox(self):
        verdict, why = runner.preflight(JOB)
        self.assertEqual(verdict, "assist")
        self.assertIn("reCAPTCHA checkbox", why)
        plan = resolver.build_plan(JOB, self.answers(), questions())
        self.assertTrue(plan.ready, plan.missing)
        verdict, why = runner.preflight(JOB, plan)
        self.assertEqual(verdict, "assist")
        self.assertIn("you tick it and click Submit", why)

    def test_the_resume_is_the_first_field_filled(self):
        plan = resolver.build_plan(JOB, self.answers(), questions())
        order = []
        with mock.patch.object(runner, "fill_one", side_effect=lambda page, f, *a: order.append(f.name) or ""):
            runner._fill_all(mock.MagicMock(), list(reversed(plan.fills)), lambda *a: None)
        self.assertEqual(order[0], "uploadFile")


@unittest.skipUnless(ENABLED, "set JOBWATCH_BROWSER=1 and install playwright to run real-browser tests")
class RealBrowserTests(LocalPages):
    page = "freshteam_form.html"

    def test_the_planned_fields_fill_and_tokens_and_captcha_stay_untouched(self):
        plan = resolver.build_plan(JOB, self.answers(), questions())
        with self.browser_page(self.page) as p:
            sent = []
            p.on("request", lambda r: sent.append(r.method) if r.method != "GET" else None)
            self.assertEqual(runner._fill_all(p, plan.fills, lambda *a: None), [])
            self.assertEqual(p.input_value('[name="%s"]' % (L % "first_name")), "Test")
            self.assertEqual(p.input_value('[name="%s"]' % (L % "last_name")), "User")
            self.assertEqual(p.input_value('[name="%s"]' % (L % "email")), "test@example.com")
            self.assertEqual(p.evaluate("document.getElementById('uploadFile').files[0].name"), "resume.pdf")
            self.assertEqual(p.input_value("#g-recaptcha-response"), "")
            self.assertEqual(p.input_value('[name="authenticity_token"]'), "TESTTOKEN")
            self.assertEqual(p.input_value('[name="%s"]' % (L % "source_id")), "1000000001")
            self.assertEqual(sent, [])

    def test_auto_submit_still_only_fills_and_never_clicks_submit(self):
        self.patches(self.page, questions())
        status, note = runner.run_apply(JOB, self.answers(), auto_submit=True, headless=True)
        self.assertEqual(status, "FILLED")
        self.assertIn("visible CAPTCHA checkbox (recaptcha)", note)


if __name__ == "__main__":
    unittest.main()
