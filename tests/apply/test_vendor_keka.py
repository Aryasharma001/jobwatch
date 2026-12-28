"""Keka: reading the server-rendered `/careers/applyjob/<id>` page together with its `/careers/<id>/2/applicationform` field list, the
apply address, the assist-only verdict, the resume uploaded before anything is typed, and (with JOBWATCH_BROWSER=1) filling the
recorded page in a real browser. Fixtures: keka_form.html (the apply page) and keka_applicationform.json (its field list), both
recorded from a real Keka careers page with neutral data."""
from __future__ import annotations

import json
import unittest
from unittest import mock

from jobwatch.apply import forms, resolver, runner
from jobwatch.models import Job
from tests.apply._common import HomeTestCase
from tests.apply._vendor import ENABLED, LocalPages, page_html

LINK = "https://acme.keka.com/careers/jobdetails/10001"
JOB = Job(source="keka", company="Acme Corp", token="acme", id="10001", title="Software Engineer", location="Pune, India",
          url=LINK, apply_url=LINK)
APPLY = "https://acme.keka.com/careers/applyjob/10001"
FIELDS = "https://acme.keka.com/careers/10001/2/applicationform"
RULES = [{"match": "experience", "answer": "4"}]


def fields():
    return json.loads(page_html("keka_applicationform.json"))


def questions():
    return forms.parse_keka(page_html("keka_form.html"), fields())


class ParseTests(unittest.TestCase):
    def test_the_field_list_orders_and_labels_and_the_page_gives_the_controls(self):
        got = [(q.label, q.required, q.kind, q.name) for q in questions()]
        self.assertEqual(got, [
            ("First Name", True, "text", "firstName"),
            ("Last Name", True, "text", "lastName"),
            ("Email", True, "text", "email"),
            ("Mobile Phone", True, "text", "mobilePhone.number"),
            ("Middle Name", False, "text", "middleName"),
            ("Experience", True, "text", "workExperience"),
            ("Current Location", True, "text", "currentLocation"),
            ("Gender", False, "select", "gender"),
            ("score", False, "text", "00000000-0000-4000-8000-000000000001"),
            ("Resume/CV", True, "file", "resume-upload"),
        ])
        self.assertEqual(next(q for q in questions() if q.name == "gender").options[:2], ["Male", "Female"])

    def test_required_is_either_the_page_or_the_field_list(self):
        listed = {f["identifier"]: f["required"] for f in fields()}
        self.assertFalse(listed["currentLocation"])                         # the list says optional, the page marks it required
        self.assertTrue(next(q for q in questions() if q.name == "currentLocation").required)
        changed = [dict(f, required=True) if f["identifier"] == "middleName" else f for f in fields()]
        q = next(q for q in forms.parse_keka(page_html("keka_form.html"), changed) if q.name == "middleName")
        self.assertTrue(q.required)

    def test_captcha_terms_and_consent_are_never_questions(self):
        names = {q.name for q in questions()}
        for never in ("captcha", "termsCheckbox", "candidateConsent", "mobilePhone.countryCode", "resume.fileName"):
            self.assertNotIn(never, names)
        for marker in ('id="imgCaptcha"', 'id="captcha"', 'id="termsCheckbox"', 'id="candidateConsent"'):
            self.assertIn(marker, page_html("keka_form.html"))

    def test_sub_forms_go_to_the_person_when_required(self):
        changed = [dict(f, required=True) if f["identifier"] in ("educationDetails", "skills") else f for f in fields()]
        by = {q.ftype: q for q in forms.parse_keka(page_html("keka_form.html"), changed)}
        for ident in ("educationDetails", "skills"):
            self.assertEqual((by[ident].kind, by[ident].required, by[ident].name), ("other", True, ""), ident)
        self.assertNotIn("educationDetails", {q.ftype for q in questions()})

    def test_a_page_or_list_without_the_form_raises(self):
        for html, data in (("", fields()), ("<html><body>Job not found</body></html>", fields()),
                           (page_html("keka_form.html"), {"error": "x"})):
            with self.subTest(html=html[:20]), self.assertRaises(RuntimeError) as cm:
                forms.parse_keka(html, data)
            self.assertNotIsInstance(cm.exception, forms.PostingGone)


class AddressTests(unittest.TestCase):
    def test_apply_url_is_the_applyjob_page(self):
        self.assertEqual(forms.apply_url(JOB), APPLY)
        self.assertEqual(forms.apply_url({"source": "keka", "token": "acme", "job_id": "10001", "url": APPLY}), APPLY)

    def test_no_address_is_guessed(self):
        for url, jid in (("", "10001"), ("https://careers.acme.example/careers/jobdetails/10001", "10001"),
                         ("https://acme.keka.com/careers/", "10001"), (LINK, "10002"),
                         ("https://acme.keka.com/careers/unit1/applyjob/10001", "10001")):
            with self.subTest(url=url):
                self.assertEqual(forms.apply_url({"source": "keka", "token": "acme", "job_id": jid, "url": url}), "")

    def test_read_form_gets_the_page_and_the_field_list_once_each(self):
        with mock.patch.object(forms.net, "http_get", return_value=page_html("keka_form.html")) as g, \
                mock.patch.object(forms.net, "get_json", return_value=fields()) as j, \
                mock.patch.object(forms.net, "post_json", side_effect=AssertionError("never POST")):
            qs = forms.read_form(JOB)
        self.assertEqual(g.call_args_list, [mock.call(APPLY)])
        self.assertEqual(j.call_args_list, [mock.call(FIELDS)])
        self.assertEqual(len(qs), 10)

    def test_a_404_means_the_posting_is_gone(self):
        with mock.patch.object(forms.net, "http_get", side_effect=forms.net.HttpError(404, APPLY)), \
                self.assertRaises(forms.PostingGone):
            forms.read_form(JOB)


class VerdictTests(HomeTestCase):
    def test_keka_is_assist_only_because_of_the_captcha_and_the_consent_boxes(self):
        verdict, why = runner.preflight(JOB)
        self.assertEqual(verdict, "assist")
        self.assertIn("CAPTCHA", why)
        self.assertIn("consent boxes", why)
        self.assertNotIn("keka", runner._ALERT_SOURCES)

    def test_the_resume_is_uploaded_before_anything_is_typed(self):
        plan = resolver.build_plan(JOB, self.answers(rules=RULES), questions())
        self.assertTrue(plan.ready, plan.missing)
        self.assertEqual(plan.fills[-1].kind, "file")                        # the field list names the resume last
        order = []
        with mock.patch.object(runner, "fill_one", side_effect=lambda page, f, *a: order.append(f.kind) or ""):
            runner._fill_all(mock.MagicMock(), plan.fills, lambda *a: None)
        self.assertEqual(order[0], "file")
        self.assertEqual(order.count("file"), 1)

    def test_unattended_never_opens_a_browser(self):
        with mock.patch.object(resolver, "read_form", return_value=questions()), \
                mock.patch.object(runner, "_load_playwright", side_effect=AssertionError("must not launch")):
            status, note = runner.run_apply(JOB, self.answers(rules=RULES), auto_submit=True, unattended=True)
        self.assertEqual(status, "NEEDS_HUMAN")
        self.assertIn("CAPTCHA", note)


@unittest.skipUnless(ENABLED, "set JOBWATCH_BROWSER=1 and install playwright to run real-browser tests")
class RealBrowserTests(LocalPages):
    page = "keka_form.html"

    def test_the_planned_fields_fill_and_the_captcha_and_boxes_stay_untouched(self):
        plan = resolver.build_plan(JOB, self.answers(rules=RULES), questions())
        with self.browser_page(self.page) as p:
            sent = []
            p.on("request", lambda r: sent.append(r.method) if r.method != "GET" else None)
            self.assertEqual(runner._fill_all(p, plan.fills, lambda *a: None), [])
            self.assertEqual(p.input_value("#firstName"), "Test")
            self.assertEqual(p.input_value("#email"), "test@example.com")
            self.assertEqual(p.input_value('[id="mobilePhone.number"]'), "+911234567890")
            self.assertEqual(p.input_value("#workExperience"), "4")
            self.assertEqual(p.input_value("#currentLocation"), "Bengaluru")
            self.assertEqual(p.evaluate("document.getElementById('resume-upload').files[0].name"), "resume.pdf")
            self.assertEqual(p.input_value("#captcha"), "")
            self.assertFalse(p.is_checked("#termsCheckbox"))
            self.assertFalse(p.is_checked("#candidateConsent"))
            self.assertTrue(p.is_disabled("#jobApplicationSubmitButton"))
            self.assertEqual(sent, [])

    def test_auto_submit_still_only_fills_and_never_clicks_submit(self):
        self.patches(self.page, questions())
        status, note = runner.run_apply(JOB, self.answers(rules=RULES), auto_submit=True, headless=True)
        self.assertEqual(status, "FILLED")
        self.assertIn("CAPTCHA", note)


if __name__ == "__main__":
    unittest.main()
