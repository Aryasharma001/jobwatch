"""Teamtailor: reading the server-rendered `<job link>/applications/new` form (htmlform), the apply address, the assist-only verdict,
and (with JOBWATCH_BROWSER=1) filling the recorded page in a real browser. Fixtures: teamtailor_apply_get.html (the <form> of the
raw answer, before any script ran) and teamtailor_form.html (the page after its scripts ran), both recorded from a real Teamtailor
application page with neutral data."""
from __future__ import annotations

import re
import unittest
from unittest import mock

from jobwatch.apply import forms, resolver, runner
from jobwatch.models import Job
from tests.apply._common import HomeTestCase
from tests.apply._vendor import ENABLED, LocalPages, page_html

LINK = "https://acme.teamtailor.com/jobs/1234567-software-engineer"
JOB = Job(source="teamtailor", company="Acme Corp", token="acme", id=LINK, title="Software Engineer", location="Berlin, Germany",
          url=LINK, apply_url=LINK)
Q = "candidate[answers_attributes][%d]"
TELEMETRY = ("authenticity_token", "verify_token", "device_signals", "ctoken", "form_metrics[pastes]", "form_metrics[keystrokes]",
             "form_metrics[pointer]", "city", "candidate[referrer]", "candidate[linkedin_uid]", "candidate[linkedin_url]",
             "candidate[linkedin_profile]", "candidate[social_image_url]")
AUTH = "Are you authorized to work in the country listed?"
RULES = [{"match": "years of b2b saas", "answer": "4"}, {"match": "startup or fast paced", "answer": "Yes"}]


def questions(page="teamtailor_apply_get.html"):
    return forms.parse_teamtailor(page_html(page))


def without_work_authorisation():
    """The form as read, minus the work-authorisation question: the resolver leaves that one to the person on this form."""
    form = questions()
    form[:] = [q for q in form if q.label != AUTH]
    return form


class ParseTests(unittest.TestCase):
    def test_questions_labels_kinds_and_required_from_the_page_markers(self):
        got = [(q.label, q.required, q.kind, q.name, q.widget) for q in questions()]
        self.assertEqual(got, [
            ("How many years of B2B SaaS Experience do you have?", True, "text", "candidate_answers_attributes_0_number", ""),
            (AUTH, True, "bool", Q % 1 + "[boolean]", "group"),
            ("Do you have experience working at a startup or fast paced working environment?", True, "bool", Q % 2 + "[boolean]", "group"),
            ("What are your salary expectation for the role?", True, "text", "candidate_answers_attributes_3_text", ""),
            ("Please indicate the languages you speak fluently?", False, "other", Q % 4 + "[choices][]", ""),
            ("First name", True, "text", "candidate_first_name", ""),
            ("Last name", True, "text", "candidate_last_name", ""),
            ("Email", True, "text", "candidate_email", ""),
            ("Phone", True, "text", "candidate_phone", ""),
            ("Upload CV", True, "file", "candidate_resume_remote_url", ""),
            ("By submitting this application, I confirm that I have read the Privacy Policy and I understand that Acme Corp will "
             "process my personal data as described in it.", True, "checkbox", "candidate_consent_given", ""),
        ])
        self.assertEqual(questions()[1].options, ["Yes", "No"])
        self.assertEqual(questions()[5].hints, {"autocomplete": "given-name"})
        self.assertEqual(questions().meta["captcha"], "")

    def test_required_is_read_from_the_asterisk_because_the_page_has_no_required_attribute(self):
        html = page_html("teamtailor_apply_get.html")
        tag = re.search(r"<input[^>]*id=\"candidate_first_name\"[^>]*>", html).group(0)
        self.assertNotIn("required", tag)
        self.assertNotIn("aria-required", tag)
        self.assertTrue(next(q for q in questions() if q.name == "candidate_first_name").required)

    def test_the_raw_answer_and_the_rendered_page_read_the_same(self):
        raw = page_html("teamtailor_apply_get.html")
        self.assertNotIn('type="file"', raw)                          # the CV input only exists once the page's script ran
        self.assertRegex(raw, r"style=\"display: none;\"")            # and the consent block is still hidden by an inline style
        self.assertEqual(questions(), questions("teamtailor_form.html"))

    def test_behaviour_telemetry_and_tokens_are_never_questions(self):
        names = {q.name for q in questions()} | {q.name for q in questions("teamtailor_form.html")}
        for never in TELEMETRY:
            self.assertNotIn(never, names)
        self.assertFalse(any("question_id" in n or "job_id" in n or "iti-" in n for n in names), names)

    def test_optional_future_jobs_and_sms_consents_are_left_out(self):
        names = {q.name for q in questions()}
        for name in ("candidate_consent_given_future_jobs", "candidate[consent_given_future_jobs]", "candidate_consent_given_sms",
                     "candidate[consent_given_sms]"):
            self.assertNotIn(name, names)

    def test_a_page_without_the_form_raises(self):
        for html in ("", "<html><body><turbo-frame id=\"application_form\">Loading application form</turbo-frame></body></html>"):
            with self.subTest(html=html[:30]), self.assertRaises(RuntimeError):
                forms.parse_teamtailor(html)


class AddressTests(unittest.TestCase):
    def test_apply_url_is_the_job_link_plus_applications_new(self):
        self.assertEqual(forms.apply_url(JOB), LINK + "/applications/new")
        self.assertEqual(forms.apply_url({"source": "teamtailor", "token": "acme", "job_id": LINK, "url": LINK + "/"}),
                         LINK + "/applications/new")
        self.assertEqual(forms.apply_url({"source": "teamtailor", "job_id": "x", "url": LINK + "/applications/new"}),
                         LINK + "/applications/new")

    def test_no_address_is_guessed_for_other_links(self):
        for url in ("", "https://careers.acme.example/jobs/1234567-software-engineer", "https://acme.teamtailor.com/",
                    "https://acme.teamtailor.com/jobs", "https://acme.teamtailor.com/en/jobs/1234567-x", "not a url"):
            with self.subTest(url=url):
                self.assertEqual(forms.apply_url({"source": "teamtailor", "token": "acme", "job_id": "1", "url": url}), "")

    def test_read_form_gets_the_form_page_once(self):
        with mock.patch.object(forms.net, "http_get", return_value=page_html("teamtailor_apply_get.html")) as g, \
                mock.patch.object(forms.net, "post_json", side_effect=AssertionError("never POST")):
            qs = forms.read_form(JOB)
        self.assertEqual(g.call_args_list, [mock.call(LINK + "/applications/new")])
        self.assertEqual(len(qs), 11)

    def test_a_row_on_a_custom_domain_is_unavailable_with_a_plain_reason_and_no_request(self):
        row = {"source": "teamtailor", "token": "acme", "job_id": "1", "url": "https://careers.acme.example/jobs/1-x"}
        with mock.patch.object(forms.net, "http_get", side_effect=AssertionError("no network")), self.assertRaises(RuntimeError) as cm:
            forms.read_form(row)
        self.assertIn("teamtailor.com career site", str(cm.exception))

    def test_a_404_on_the_form_page_means_the_posting_is_gone(self):
        with mock.patch.object(forms.net, "http_get", side_effect=forms.net.HttpError(404, "https://example.com/x")), \
                self.assertRaises(forms.PostingGone):
            forms.read_form(JOB)


class VerdictTests(HomeTestCase):
    def test_teamtailor_is_assist_only_because_of_the_hidden_signals(self):
        verdict, why = runner.preflight(JOB)
        self.assertEqual(verdict, "assist")
        self.assertIn("signals", why)
        self.assertNotIn("teamtailor", runner.REQUIRED_SCAN_SOURCES)

    def test_unattended_never_opens_a_browser(self):
        with mock.patch.object(resolver, "read_form", return_value=without_work_authorisation()), \
                mock.patch.object(runner, "_load_playwright", side_effect=AssertionError("must not launch")):
            status, note = runner.run_apply(JOB, self.answers(rules=RULES), auto_submit=True, unattended=True)
        self.assertEqual(status, "NEEDS_HUMAN")
        self.assertIn("signals", note)

    def test_an_unanswered_required_question_stops_before_any_browser(self):
        with mock.patch.object(resolver, "read_form", return_value=questions()), \
                mock.patch.object(runner, "_load_playwright", side_effect=AssertionError("must not launch")):
            status, note = runner.run_apply(JOB, self.answers(rules=RULES), auto_submit=True)
        self.assertEqual(status, "NEEDS_HUMAN")
        self.assertIn(AUTH, note)

    def test_the_privacy_confirmation_follows_the_consent_setting_only(self):
        on = resolver.build_plan(JOB, self.answers(rules=RULES), without_work_authorisation())
        self.assertIn("candidate_consent_given", {f.name for f in on.fills})
        off = resolver.build_plan(JOB, self.answers(rules=RULES, consent=False), without_work_authorisation())
        self.assertNotIn("candidate_consent_given", {f.name for f in off.fills})
        self.assertIn("candidate_consent_given", {q.name for q in off.missing})


@unittest.skipUnless(ENABLED, "set JOBWATCH_BROWSER=1 and install playwright to run real-browser tests")
class RealBrowserTests(LocalPages):
    page = "teamtailor_form.html"

    def telemetry(self, p):
        got = {n: p.evaluate("n => { const e = document.querySelector(`[name=\"${n}\"]`); return e ? e.value : null; }", n)
               for n in TELEMETRY}
        self.assertEqual(sum(v is not None for v in got.values()), len(TELEMETRY) - 1)     # the page's script removed `city`
        return got

    def test_the_planned_fields_fill_and_read_back_without_touching_the_cookie_bar_or_telemetry(self):
        plan = resolver.build_plan(JOB, self.answers(rules=RULES), questions())
        self.assertEqual([q.label for q in plan.missing], [AUTH])
        with self.browser_page(self.page) as p:
            before = self.telemetry(p)
            self.assertTrue(p.is_visible('dialog[data-controller="common--cookies--alert"]'))
            self.assertEqual(runner._fill_all(p, plan.fills, lambda *a: None), [])
            self.assertEqual(p.input_value("#candidate_answers_attributes_0_number"), "4")
            self.assertTrue(p.is_checked('[name="%s[boolean]"][value="true"]' % (Q % 2)))
            self.assertFalse(p.is_checked('[name="%s[boolean]"][value="true"]' % (Q % 1)))   # left for the person
            self.assertFalse(p.is_checked('[name="%s[boolean]"][value="false"]' % (Q % 1)))
            self.assertEqual(p.input_value("#candidate_first_name"), "Test")
            self.assertEqual(p.input_value("#candidate_last_name"), "User")
            self.assertEqual(p.input_value("#candidate_email"), "test@example.com")
            self.assertEqual(p.input_value("#candidate_phone"), "+911234567890")
            self.assertEqual(p.evaluate("document.querySelector('input[type=file]#candidate_resume_remote_url').files[0].name"),
                             "resume.pdf")
            self.assertTrue(p.is_checked("#candidate_consent_given"))                            # consent setting is on
            self.assertFalse(p.is_checked("#candidate_consent_given_future_jobs"))
            self.assertFalse(p.is_checked("#candidate_consent_given_sms"))
            self.assertEqual(self.telemetry(p), before)                                         # never written by jobwatch
            self.assertTrue(p.is_visible('dialog[data-controller="common--cookies--alert"]'))   # never clicked away
            self.assertEqual(p.evaluate("window.__submits || 0"), 0)

    def test_auto_submit_still_only_fills_and_never_clicks_submit(self):
        self.patches(self.page, without_work_authorisation())
        status, note = runner.run_apply(JOB, self.answers(rules=RULES), auto_submit=True, headless=True)
        self.assertEqual(status, "FILLED")
        self.assertIn("signals", note)


if __name__ == "__main__":
    unittest.main()
