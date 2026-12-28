"""Personio: reading the server-rendered `/job/<id>/apply` form (htmlform), the apply address, the assist-only verdict, and (with
JOBWATCH_BROWSER=1) filling the recorded page in a real browser. Fixtures: personio_apply_get.html (the <form> of the raw answer and
the Turnstile container after it) and personio_form.html (the page after its scripts ran), both recorded from a real Personio apply
page with neutral data."""
from __future__ import annotations

import re
import unittest
from unittest import mock

from jobwatch.apply import forms, resolver, runner
from jobwatch.models import Job
from tests.apply._common import HomeTestCase
from tests.apply._vendor import ENABLED, LocalPages, page_html

JOB = Job(source="personio", company="Acme Corp", token="acme", id="4000001", title="Software Engineer", location="Berlin",
          url="https://acme.jobs.personio.de/job/4000001", apply_url="https://acme.jobs.personio.de/job/4000001")
APPLY = "https://acme.jobs.personio.de/job/4000001/apply?display=en"
RIGHT = "Do you currently have the legal right to work in the country where this job is located?"
SUPPORT = ("Will you now or in the future require our support with your work authorization in the country where this job is "
           "located?")
RULES = [{"match": "preferred work location", "answer": "Remote"}]


def questions(page="personio_apply_get.html"):
    return forms.parse_personio(page_html(page))


def without_work_authorisation():
    """The form as read, minus the two work-authorisation selects: the resolver leaves those to the person on this form."""
    form = questions()
    form[:] = [q for q in form if q.label not in (RIGHT, SUPPORT)]
    return form


class ParseTests(unittest.TestCase):
    def test_questions_labels_kinds_and_required_from_the_page_markers(self):
        got = [(q.label, q.required, q.kind, q.name, q.widget) for q in questions()]
        self.assertEqual(got, [
            ("First name", True, "text", "field-first_name", ""),
            ("Last name", True, "text", "field-last_name", ""),
            ("Email", True, "text", "field-email", ""),
            ("Phone", False, "text", "field-application.phone", ""),
            ("LinkedIn Profile", True, "text", "field-linkedin_link", ""),
            ("Personal Website / Portfolio", False, "text", "field-personal_website_portfolio", ""),
            ("Current Location (City, Country)", False, "text", "field-current_location_city_country", ""),
            ("Preferred Work Location", True, "multiselect", "preferred_work_location", "group"),
            (RIGHT, True, "select", "field-do_you_currently_have_the_legal_right_to_work_in_the_country_where_this_job_is_located", ""),
            (SUPPORT, True, "select", "field-will_you_now_or_in_the_future_require_our_support_with_your_work_authorization_in_the_"
                                      "country_where_this_job_is_located", ""),
            ("How did you hear about this job?", True, "multiselect", "how_did_you_hear_about_this_job", "group"),
            ("Expected salary", False, "other", "field-application.expected_salary", ""),
            ("What is your earliest possible start date?", False, "text", "field-what_is_your_earliest_possible_start_date", ""),
            ("Upload CV", True, "file", "doc-input-cv", ""),
        ])
        by = {q.label: q for q in questions()}
        self.assertEqual(by["Preferred Work Location"].options, ["Amsterdam", "Berlin", "Dublin", "London", "Madrid", "Munich", "Remote"])
        self.assertEqual(by[RIGHT].options, ["Yes", "No"])                         # "Please select" is not an answer
        self.assertEqual(len(by["How did you hear about this job?"].options), 12)
        self.assertEqual(questions().meta["captcha"], "turnstile-invisible")

    def test_no_control_carries_a_required_attribute_so_the_markers_decide(self):
        html = page_html("personio_apply_get.html")
        form = html[html.index("<form"):html.index("</form>")]
        self.assertIsNone(re.search(r"<(input|select|textarea)\b[^>]*\b(required|aria-required)\b", form))
        self.assertEqual(sum(q.required for q in questions()), 9)

    def test_the_raw_answer_and_the_rendered_page_read_the_same(self):
        self.assertEqual(questions(), questions("personio_form.html"))

    def test_the_amount_with_currency_and_period_is_left_to_the_person(self):
        q = next(q for q in questions() if q.label == "Expected salary")
        self.assertEqual(q.kind, "other")
        self.assertFalse(any(x.label in ("Amount", "Currency", "Payment period") for x in questions()))

    def test_the_turnstile_token_and_the_language_switch_are_never_questions(self):
        names = {q.name for q in questions("personio_form.html")}
        self.assertNotIn("cf-turnstile-response", names)
        self.assertIn('name="cf-turnstile-response"', page_html("personio_form.html"))

    def test_a_page_without_the_form_raises(self):
        with self.assertRaises(RuntimeError):
            forms.parse_personio("<html><body><h1>Job not found</h1></body></html>")


class AddressTests(unittest.TestCase):
    def test_apply_url_is_built_from_the_board_and_the_job_id(self):
        self.assertEqual(forms.apply_url(JOB), APPLY)
        self.assertEqual(forms.apply_url({"source": "personio", "token": "acme", "id": 3, "job_id": "4000001",
                                          "url": "https://acme.jobs.personio.de/job/4000001?display=en"}), APPLY)

    def test_no_address_is_guessed_without_the_id_or_the_verified_board_host(self):
        for job_id, url in (("4000001", ""), ("4000001", "https://acme.jobs.personio.com/job/4000001"),
                            ("4000001", "https://careers.acme.example/job/4000001"), ("", "https://acme.jobs.personio.de/job/"),
                            ("abc", "https://acme.jobs.personio.de/job/abc")):
            with self.subTest(job_id=job_id, url=url):
                self.assertEqual(forms.apply_url({"source": "personio", "token": "acme", "job_id": job_id, "url": url}), "")

    def test_read_form_gets_the_apply_page_once(self):
        with mock.patch.object(forms.net, "http_get", return_value=page_html("personio_apply_get.html")) as g, \
                mock.patch.object(forms.net, "post_json", side_effect=AssertionError("never POST")):
            qs = forms.read_form(JOB)
        self.assertEqual(g.call_args_list, [mock.call(APPLY)])
        self.assertEqual(len(qs), 14)

    def test_a_row_without_the_board_is_unavailable_with_a_plain_reason_and_no_request(self):
        row = {"source": "personio", "token": "acme", "job_id": "4000001", "url": "https://acme.jobs.personio.com/job/4000001"}
        with mock.patch.object(forms.net, "http_get", side_effect=AssertionError("no network")), self.assertRaises(RuntimeError) as cm:
            forms.read_form(row)
        self.assertIn("jobs.personio.de", str(cm.exception))

    def test_a_410_on_the_apply_page_means_the_posting_is_gone(self):
        with mock.patch.object(forms.net, "http_get", side_effect=forms.net.HttpError(410, "https://example.com/x")), \
                self.assertRaises(forms.PostingGone):
            forms.read_form(JOB)


class VerdictTests(HomeTestCase):
    def test_personio_is_assist_only_because_of_the_turnstile_check(self):
        verdict, why = runner.preflight(JOB)
        self.assertEqual(verdict, "assist")
        self.assertIn("Turnstile", why)
        self.assertNotIn("personio", runner.REQUIRED_SCAN_SOURCES)

    def test_unattended_never_opens_a_browser(self):
        with mock.patch.object(resolver, "read_form", return_value=without_work_authorisation()), \
                mock.patch.object(runner, "_load_playwright", side_effect=AssertionError("must not launch")):
            status, note = runner.run_apply(JOB, self.answers(rules=RULES), auto_submit=True, unattended=True)
        self.assertEqual(status, "NEEDS_HUMAN")
        self.assertIn("Turnstile", note)

    def test_unanswered_required_questions_stop_before_any_browser(self):
        with mock.patch.object(resolver, "read_form", return_value=questions()), \
                mock.patch.object(runner, "_load_playwright", side_effect=AssertionError("must not launch")):
            status, note = runner.run_apply(JOB, self.answers(), auto_submit=True)
        self.assertEqual(status, "NEEDS_HUMAN")
        for label in ("Preferred Work Location", RIGHT[:50], SUPPORT[:50]):
            self.assertIn(label, note)


@unittest.skipUnless(ENABLED, "set JOBWATCH_BROWSER=1 and install playwright to run real-browser tests")
class RealBrowserTests(LocalPages):
    page = "personio_form.html"

    def test_the_planned_fields_fill_and_read_back_and_legal_answers_stay_blank(self):
        plan = resolver.build_plan(JOB, self.answers(rules=RULES), questions())
        self.assertEqual(sorted(q.label for q in plan.missing), sorted([RIGHT, SUPPORT]))
        with self.browser_page(self.page) as p:
            self.assertEqual(runner._fill_all(p, plan.fills, lambda *a: None), [])
            self.assertEqual(p.input_value("#field-first_name"), "Test")
            self.assertEqual(p.input_value("#field-last_name"), "User")
            self.assertEqual(p.input_value("#field-email"), "test@example.com")
            self.assertEqual(p.input_value('[id="field-linkedin_link"]'), "https://example.com/in/test")
            self.assertTrue(p.is_checked("#field-preferred_work_location-opt_remote"))
            self.assertEqual(p.locator('[name="preferred_work_location"]:checked').count(), 1)
            heard = plan.fills[[f.name for f in plan.fills].index("how_did_you_hear_about_this_job")].options
            self.assertEqual(p.locator('[name="how_did_you_hear_about_this_job"]:checked').count(), len(heard))
            self.assertEqual(p.input_value('[name="%s"]' % RIGHT.lower().rstrip("?").replace(" ", "_")), "")
            self.assertEqual(p.input_value('[id="field-application.expected_salary"]'), "")      # left to the person
            self.assertEqual(p.evaluate("document.querySelector('#doc-input-cv').files[0].name"), "resume.pdf")
            self.assertTrue(p.is_disabled("button[type=submit]"))
            self.assertEqual(p.input_value('[name="cf-turnstile-response"]'), "")
            self.assertEqual(p.evaluate("window.__submits || 0"), 0)

    def test_auto_submit_still_only_fills_and_never_clicks_submit(self):
        self.patches(self.page, without_work_authorisation())
        status, note = runner.run_apply(JOB, self.answers(rules=RULES), auto_submit=True, headless=True)
        self.assertEqual(status, "FILLED")
        self.assertIn("Turnstile", note)


if __name__ == "__main__":
    unittest.main()
