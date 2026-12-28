"""JazzHR: reading the form that sits on the applytojob.com posting page (htmlform), the apply address, the assist-only verdict, and
(with JOBWATCH_BROWSER=1) filling the recorded page in a real browser. Fixture: jazzhr_form.html, recorded from a real JazzHR posting
page with neutral data (its raw answer already holds the whole form)."""
from __future__ import annotations

import re
import unittest
from unittest import mock

from jobwatch.apply import forms, resolver, runner
from jobwatch.models import Job
from tests.apply._common import HomeTestCase
from tests.apply._vendor import ENABLED, LocalPages, page_html

LINK = "https://acme.applytojob.com/apply/TESTJOB001/Software-Engineer"
JOB = Job(source="jazzhr", company="Acme Corp", token="acme", id="TESTJOB001", title="Software Engineer", location="Springfield, ST",
          url=LINK, apply_url=LINK)
Q = "resumator-questionnaire-q%d"
YEARS = "How many years of professional software engineering experience do you have?"
ESSAY = "Briefly describe a service or feature you personally built and shipped, and what your specific contribution was"
STATUS = "What is your current U.S. work authorization status?"
RULES = [{"match": "^address$", "answer": "1 Example Street"}, {"match": "city and state of residence", "answer": "Bengaluru, Karnataka"},
         {"match": "python, go or java", "answer": "Yes"}, {"match": "react and typescript", "answer": "Yes"},
         {"match": "docker and kubernetes", "answer": "Yes"}, {"match": "ci/cd pipelines", "answer": "Yes"},
         {"match": "linux environment", "answer": "Yes"}, {"match": "public trust or security clearance", "answer": "No"},
         {"match": "air-gapped environments", "answer": "No"}, {"match": "machine learning or ai experience", "answer": "No"}]


def questions():
    return forms.parse_jazzhr(page_html("jazzhr_form.html"))


def for_the_browser():
    """The form as read, minus what the person answers here: the checkbox row, the essay and the work-authorisation status."""
    form = questions()
    form[:] = [q for q in form if q.label not in (YEARS, ESSAY, STATUS)]
    return form


class ParseTests(unittest.TestCase):
    def test_standard_fields_and_questions_with_required_from_the_asterisk(self):
        got = [(q.label, q.required, q.kind, q.name) for q in questions()]
        self.assertEqual(got[:13], [
            ("First Name", True, "text", "resumator-firstname-value"),
            ("Last Name", True, "text", "resumator-lastname-value"),
            ("Email Address", True, "text", "resumator-email-value"),
            ("Phone", True, "text", "resumator-phone-value"),
            ("Address", True, "text", "resumator-address-value"),
            ("City", False, "text", "resumator-city-value"),
            ("State/Province", False, "text", "resumator-state-value"),
            ("Postal", False, "text", "resumator-postal-value"),
            ("Resume", True, "file", "resumator-resume-value"),
            ("LinkedIn Profile URL:", True, "text", "resumator-linkedin-value"),
            ("Desired salary", True, "text", "resumator-salary-value"),
            ("Please provide your city and state of residence", True, "text", Q % 3094604),
            ("Do you have professional, internship or project experience building software in Python, Go or Java?", True, "select",
             Q % 3094608),
        ])
        self.assertEqual(len(questions()), 23)
        self.assertTrue(all(q.required for q in questions()[8:]))
        self.assertEqual(questions().meta["captcha"], "recaptcha-checkbox")

    def test_no_control_carries_a_required_attribute(self):
        form = re.search(r"<form[^>]*form_submit_new_resume.*?</form>", page_html("jazzhr_form.html"), re.S).group(0)
        self.assertNotRegex(form, r"<(input|select|textarea)\b[^>]*\brequired\b")
        self.assertEqual(form.count('class="asterisk"'), 21)                     # 20 questions plus the Human Check
        self.assertEqual(sum(q.required for q in questions()), 20)

    def test_the_no_answer_entry_is_never_an_option(self):
        by = {q.label: q for q in questions()}
        self.assertEqual(by["Are you comfortable working day to day in a Linux environment?"].options, ["Yes", "No"])
        self.assertNotIn("-- No answer --", by[STATUS].options)
        self.assertIn("U.S. Citizen", by[STATUS].options)

    def test_a_checkbox_row_question_goes_to_the_person(self):
        q = next(q for q in questions() if q.label == YEARS)
        self.assertEqual((q.kind, q.required, q.name), ("other", True, Q % 3094610))
        names = {q.name for q in questions()}
        self.assertFalse(any(n.startswith("resumator-checkbox-") for n in names), names)

    def test_hidden_fields_the_paste_box_and_the_captcha_are_never_questions(self):
        names = {q.name for q in questions()}
        for never in ("dv_deputy", "form_id", "resumator-subdomain-value", "resumator-job-value", "resumator-sfdc-id", "uploaded-file",
                      "resumator-resumetext-value", "resumator-xml-value", "g-recaptcha-response", "MAX_FILE_SIZE"):
            self.assertNotIn(never, names)

    def test_a_page_without_the_form_raises(self):
        for html in ("", "<html><body><h2>Current Openings</h2></body></html>"):
            with self.subTest(html=html[:20]), self.assertRaises(RuntimeError):
                forms.parse_jazzhr(html)


class AddressTests(unittest.TestCase):
    def test_apply_url_is_the_posting_page(self):
        self.assertEqual(forms.apply_url(JOB), LINK)
        self.assertEqual(forms.apply_url({"source": "jazzhr", "token": "acme", "job_id": "TESTJOB001", "url": LINK + "/"}), LINK)

    def test_no_address_is_guessed(self):
        for url in ("", "https://acme.applytojob.com/apply", "https://acme.applytojob.com/apply/TESTJOB001",
                    "https://careers.acme.example/apply/TESTJOB001/Software-Engineer",
                    "https://acme.applytojob.com/apply/TESTJOB002/Other"):
            with self.subTest(url=url):
                self.assertEqual(forms.apply_url({"source": "jazzhr", "token": "acme", "job_id": "TESTJOB001", "url": url}), "")

    def test_read_form_gets_the_posting_page_once(self):
        with mock.patch.object(forms.net, "http_get", return_value=page_html("jazzhr_form.html")) as g:
            qs = forms.read_form(JOB)
        self.assertEqual(g.call_args_list, [mock.call(LINK)])
        self.assertEqual(len(qs), 23)


class VerdictTests(HomeTestCase):
    def test_jazzhr_is_assist_only_because_of_the_recaptcha_checkbox(self):
        verdict, why = runner.preflight(JOB)
        self.assertEqual(verdict, "assist")
        self.assertIn("reCAPTCHA", why)
        self.assertIn("asterisk", why)
        self.assertNotIn("jazzhr", runner.REQUIRED_SCAN_SOURCES)

    def test_required_questions_nobody_can_answer_stop_before_any_browser(self):
        with mock.patch.object(resolver, "read_form", return_value=questions()), \
                mock.patch.object(runner, "_load_playwright", side_effect=AssertionError("must not launch")):
            status, note = runner.run_apply(JOB, self.answers(rules=RULES), auto_submit=True)
        self.assertEqual(status, "NEEDS_HUMAN")
        self.assertIn(YEARS[:50], note)


@unittest.skipUnless(ENABLED, "set JOBWATCH_BROWSER=1 and install playwright to run real-browser tests")
class RealBrowserTests(LocalPages):
    page = "jazzhr_form.html"

    def test_the_planned_fields_fill_and_hidden_fields_and_captcha_stay_untouched(self):
        plan = resolver.build_plan(JOB, self.answers(rules=RULES), for_the_browser())
        self.assertTrue(plan.ready, plan.missing)
        with self.browser_page(self.page) as p:
            sent = []
            p.on("request", lambda r: sent.append(r.method) if r.method != "GET" else None)
            self.assertEqual(runner._fill_all(p, plan.fills, lambda *a: None), [])
            self.assertEqual(p.input_value("#resumator-firstname-value"), "Test")
            self.assertEqual(p.input_value("#resumator-email-value"), "test@example.com")
            self.assertEqual(p.input_value("#resumator-address-value"), "1 Example Street")
            self.assertEqual(p.evaluate("document.getElementById('resumator-resume-value').files[0].name"), "resume.pdf")
            self.assertEqual(p.input_value("#" + Q % 3094616), "Yes")
            self.assertEqual(p.input_value("#" + Q % 3094620), "No")
            self.assertEqual(p.input_value("#" + Q % 3099397), "resumator_no_selection")     # work authorisation: left as is
            self.assertEqual(p.locator(".resumator-questionnaire-checkbox:checked").count(), 0)
            self.assertEqual(p.input_value("#g-recaptcha-response"), "")
            self.assertEqual(p.input_value("#dv_deputy"), "")
            self.assertEqual(p.input_value("#resumator-job-value"), "TESTJOB001")
            self.assertEqual(sent, [])

    def test_auto_submit_still_only_fills_and_never_clicks_submit(self):
        self.patches(self.page, for_the_browser())
        status, note = runner.run_apply(JOB, self.answers(rules=RULES), auto_submit=True, headless=True)
        self.assertEqual(status, "FILLED")
        self.assertIn("visible CAPTCHA checkbox (recaptcha)", note)


if __name__ == "__main__":
    unittest.main()
