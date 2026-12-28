"""Jobvite: reading the first step of `/job/<id>/apply` from `preloadedData.applyFields`, the apply address, the assist-only verdict,
the resume uploaded first, and (with JOBWATCH_BROWSER=1) filling the recorded page in a real browser. Fixtures: jobvite_apply_get.html
(the raw answer before AngularJS ran, with its page data) and jobvite_form.html (step 1 as rendered), both recorded from a real Jobvite
application page with neutral data."""
from __future__ import annotations

import re
import unittest
from unittest import mock

from jobwatch.apply import forms, resolver, runner
from jobwatch.models import Job
from tests.apply._common import HomeTestCase
from tests.apply._vendor import ENABLED, LocalPages, page_html

LINK = "https://jobs.jobvite.com/acme/job/TESTJOB1"
JOB = Job(source="jobvite", company="Acme Corp", token="acme", id="TESTJOB1", title="Software Engineer", location="Bengaluru, India",
          url=LINK, apply_url=LINK)   # a known job country: a no-country sponsorship question is answered only then
AUTH = "Are you legally authorized to work in the United States?"
STATE = "Current State"
RULES = [{"match": "current state", "answer": "NJ"}]


def questions(page="jobvite_apply_get.html"):
    return forms.parse_jobvite(page_html(page))


def for_the_browser():
    """The form as read, minus the work-authorisation radio the resolver leaves to the person here."""
    form = questions()
    form[:] = [q for q in form if q.label != AUTH]
    return form


class ParseTests(unittest.TestCase):
    def test_step_one_from_the_page_data(self):
        got = [(q.label, q.required, q.kind, q.name, q.widget) for q in questions()]
        self.assertEqual(got, [
            ("Resume", True, "file", "file-input-0", ""),
            ("First Name", True, "text", "input-yqG9ZfwY", ""),
            ("Last Name", True, "text", "input-ypG9ZfwX", ""),
            ("Email", True, "text", "input-yrG9ZfwZ", ""),
            ("Phone", False, "text", "input-yoG9ZfwW", ""),
            (AUTH, True, "select", "yvON2fwS", "radio"),
            ("Will you now or in the future require visa sponsorship?", True, "select", "ywON2fwT", "radio"),
            ("This role is hybrid and requires working onsite 2 days per week in Springfield, NJ. Are you able and willing to meet "
             "this requirement?", True, "select", "yxON2fwU", "radio"),
            ("Current City", True, "text", "input-yyON2fwV", ""),
            (STATE, True, "select", "input-yzON2fwW", ""),
            ("What are your base salary expectations for this role?", True, "text", "input-yAON2fwX", ""),
            ("If referred by a Acme Corp employee, please provide their full name and explain how you know them.", False, "text",
             "input-yZE42fwt", ""),
        ])
        by = {q.label: q for q in questions()}
        self.assertEqual(by[AUTH].options, ["Yes", "No"])
        self.assertEqual(by[STATE].options, ["NJ", "PA", "NY", "DE"])
        self.assertEqual(by["First Name"].hints, {"autocomplete": "given-name"})

    def test_the_raw_page_has_no_controls_and_the_rendered_page_uses_the_same_names(self):
        raw, page = page_html("jobvite_apply_get.html"), page_html("jobvite_form.html")
        self.assertNotIn('name="input-yqG9ZfwY"', raw)
        for q in questions():
            self.assertTrue('name="%s"' % q.name in page or 'id="%s"' % q.name in page, q.name)
        for q in questions():
            if q.widget == "radio":
                for o in q.options:
                    self.assertRegex(page, r'name="%s"[^>]*value="%s"' % (q.name, o))

    def test_later_steps_are_not_read(self):
        raw = page_html("jobvite_apply_get.html")
        labels = " ".join(q.label.lower() for q in questions())
        for later in ("preScreeningFormFields", "ofccpFields", "current primary residence", "Voluntary Self Identification"):
            self.assertIn(later, raw)
        for never in ("primary residence", "self identification", "veteran", "disability", "for any employer"):
            self.assertNotIn(never, labels)

    def test_a_required_field_of_an_unseen_type_goes_to_the_person(self):
        page = page_html("jobvite_apply_get.html").replace('"fieldType":"Phone"', '"fieldType":"Date"') \
            .replace('"fieldType":"Date","length":100,"multiSelect":false,"name":"Phone","objectType":"Candidate","required":false',
                     '"fieldType":"Date","length":100,"multiSelect":false,"name":"Phone","objectType":"Candidate","required":true')
        q = next(q for q in forms.parse_jobvite(page) if q.label == "Phone")
        self.assertEqual((q.kind, q.required, q.name), ("other", True, ""))

    def test_a_page_without_the_page_data_raises(self):
        for html in ("", "<html><body>This job is no longer available.</body></html>",
                     "<script>angular.module('preloadedData', []).constant('preloadedData', { applyFields: [{oops</script>"):
            with self.subTest(html=html[:20]), self.assertRaises(RuntimeError):
                forms.parse_jobvite(html)


class AddressTests(unittest.TestCase):
    def test_apply_url_is_the_posting_plus_apply(self):
        self.assertEqual(forms.apply_url(JOB), LINK + "/apply")
        self.assertEqual(forms.apply_url({"source": "jobvite", "token": "acme", "job_id": "TESTJOB1", "url": LINK + "/apply/"}),
                         LINK + "/apply")

    def test_no_address_is_guessed(self):
        for url in ("", "https://careers.acme.example/acme/job/TESTJOB1", "https://jobs.jobvite.com/acme/jobs",
                    "https://jobs.jobvite.com/acme/job/TESTJOB2", "https://acme.jobvite.com/acme/job/TESTJOB1"):
            with self.subTest(url=url):
                self.assertEqual(forms.apply_url({"source": "jobvite", "token": "acme", "job_id": "TESTJOB1", "url": url}), "")

    def test_read_form_gets_the_apply_page_once(self):
        with mock.patch.object(forms.net, "http_get", return_value=page_html("jobvite_apply_get.html")) as g, \
                mock.patch.object(forms.net, "post_json", side_effect=AssertionError("never POST")):
            qs = forms.read_form(JOB)
        self.assertEqual(g.call_args_list, [mock.call(LINK + "/apply")])
        self.assertEqual(len(qs), 12)


class VerdictTests(HomeTestCase):
    def test_jobvite_is_assist_only_until_its_later_steps_are_seen(self):
        verdict, why = runner.preflight(JOB)
        self.assertEqual(verdict, "assist")
        self.assertIn("later steps", why)
        self.assertIn("first step", why)

    def test_work_authorisation_and_pay_follow_the_profile_only(self):
        plan = resolver.build_plan(JOB, self.answers(rules=RULES), questions())
        self.assertIn(AUTH, [q.label for q in plan.missing])
        plan = resolver.build_plan(JOB, self.answers(rules=RULES, expected_ctc=""), for_the_browser())
        self.assertIn("What are your base salary expectations for this role?", [q.label for q in plan.missing])

    def test_the_resume_is_the_first_field_filled(self):
        plan = resolver.build_plan(JOB, self.answers(rules=RULES), for_the_browser())
        order = []
        with mock.patch.object(runner, "fill_one", side_effect=lambda page, f, *a: order.append(f.name) or ""):
            runner._fill_all(mock.MagicMock(), list(reversed(plan.fills)), lambda *a: None)
        self.assertEqual(order[0], "file-input-0")


@unittest.skipUnless(ENABLED, "set JOBWATCH_BROWSER=1 and install playwright to run real-browser tests")
class RealBrowserTests(LocalPages):
    page = "jobvite_form.html"

    def test_step_one_fills_and_reads_back_and_nothing_is_sent(self):
        plan = resolver.build_plan(JOB, self.answers(rules=RULES), for_the_browser())
        self.assertTrue(plan.ready, plan.missing)
        with self.browser_page(self.page) as p:
            sent = []
            p.on("request", lambda r: sent.append(r.method) if r.method != "GET" else None)
            self.assertEqual(runner._fill_all(p, plan.fills, lambda *a: None), [])
            self.assertEqual(p.evaluate("document.getElementById('file-input-0').files[0].name"), "resume.pdf")
            self.assertEqual(p.input_value('[name="input-yqG9ZfwY"]'), "Test")
            self.assertEqual(p.input_value('[name="input-yrG9ZfwZ"]'), "test@example.com")
            self.assertTrue(p.is_checked('[name="ywON2fwT"][value="No"]'))
            self.assertTrue(p.is_checked('[name="yxON2fwU"][value="Yes"]'))
            self.assertEqual(p.locator('[name="yvON2fwS"]:checked').count(), 0)        # work authorisation stays for the person
            self.assertEqual(p.evaluate("document.getElementById('jv-field-yzON2fwW').selectedOptions[0].label"), "NJ")
            self.assertFalse(p.is_visible('button[type="submit"][aria-label="Send Application"]'))
            self.assertEqual(sent, [])

    def test_auto_submit_still_only_fills_and_never_clicks_submit(self):
        self.patches(self.page, for_the_browser())
        status, note = runner.run_apply(JOB, self.answers(rules=RULES), auto_submit=True, headless=True)
        self.assertEqual(status, "FILLED")
        self.assertIn("later steps", note)


if __name__ == "__main__":
    unittest.main()
