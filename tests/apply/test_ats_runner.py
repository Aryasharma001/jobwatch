"""Round 3a runner behaviour: Lever / Recruitee / Workable fill paths, preflight, CAPTCHA etiquette and submit verification.

Against the strict fake Playwright (fakes.py) and fixture pages recorded from real public apply pages. NOT a real browser.
"""
from __future__ import annotations

import unittest
from unittest import mock

from jobwatch.apply import forms, resolver, runner
from jobwatch.apply.forms import Question, parse_lever, parse_recruitee
from jobwatch.apply.resolver import Fill, Plan
from jobwatch.models import Job
from tests.apply._common import HomeTestCase, load_fixture
from tests.apply.fakes import FakePage, Node
from tests.apply.test_adapters import CARD, CARD2, LEVER_HTML
from tests.apply.test_runner import ASHBY_JOB, ActionTimeoutTests, RunnerBase, gh_questions

LEVER_JOB = Job(source="lever", company="Acme Corp", token="acme", id="11111111-aaaa", title="Backend Engineer",
                url="https://jobs.lever.co/acme/11111111-aaaa", apply_url="https://jobs.lever.co/acme/11111111-aaaa/apply",
                location="Bengaluru, India")   # a question naming no country is answered only for a job in the profile country
RECRUITEE_JOB = Job(source="recruitee", company="Acme Corp", token="acme", id="4000001", title="Backend Engineer",
                    url="https://acme.recruitee.com/o/backend-engineer", apply_url="https://acme.recruitee.com/o/backend-engineer/c/new")
WORKABLE_JOB = Job(source="workable", company="Acme Corp", token="acme", id="ABC123", title="Backend Engineer",
                   url="https://apply.workable.com/acme/j/ABC123/")


def by_name(page: FakePage, name: str, value=None) -> Node:
    hits = [n for n in page.root.walk() if n.attrs.get("name") == name and (value is None or n.attrs.get("value") == value)]
    assert len(hits) == 1, (name, value, len(hits))
    return hits[0]


class LeverRunTests(RunnerBase):
    html = "lever_form.html"
    job = LEVER_JOB

    def setUp(self):
        super().setUp()
        self.questions = parse_lever(LEVER_HTML)
        self.rules = []

    def prep(self, **kw):
        kw.setdefault("current_company", "Example Labs")
        self.prepare(**kw)
        self.page.url = LEVER_JOB.apply_url

    def test_fills_every_lever_control_and_auto_submits(self):
        self.prep()
        self.assertEqual(self.run_it(auto_submit=True), ("SUBMITTED", "auto-submitted"))
        p = self.page
        self.assertEqual(by_name(p, "name").value, "Test User")
        self.assertEqual(by_name(p, "email").value, "test@example.com")
        self.assertEqual(by_name(p, "phone").value, "+911234567890")
        self.assertEqual(by_name(p, "location").value, "Bengaluru, Karnataka, India")      # chosen from the suggestions
        self.assertTrue(p.by_id("selected-location").value)                              # ...which is what Lever submits
        self.assertEqual(by_name(p, "org").value, "Example Labs")
        self.assertEqual(by_name(p, "urls[LinkedIn]").value, "https://example.com/in/test")
        self.assertEqual(by_name(p, "resume").files, ["resume.pdf"])
        self.assertEqual(by_name(p, CARD + "[field0]").value, "1800000")
        self.assertEqual(by_name(p, CARD + "[field1]").selected, ["20 - 25 LPA"])
        self.assertEqual(by_name(p, CARD + "[field2]").selected, ["15 - 30 days"])
        self.assertTrue(by_name(p, CARD2 + "[field0]", "Yes").checked)
        self.assertFalse(by_name(p, CARD2 + "[field0]", "No").checked)
        self.assertTrue(by_name(p, CARD2 + "[field1]", "No, I do not need sponsorship").checked)
        self.assertFalse(by_name(p, "consent[marketing]", "1").checked)                  # marketing opt-in never ticked
        self.assertEqual(by_name(p, CARD.replace("0001]", "0003]") + "[field0]").value, "")   # optional essay left blank
        self.assertEqual(p.submits, 1)
        self.assertFalse(any("CAPTCHA" in m for _, m in self.events))                      # invisible hCaptcha: no stop

    def test_lever_confirmation_url_is_success(self):
        self.prep(outcome="thanks")
        self.assertEqual(self.run_it(auto_submit=True), ("SUBMITTED", "auto-submitted"))
        self.assertTrue(self.page.url.endswith("/thanks"))

    def test_form_gone_without_confirmation_is_unconfirmed(self):
        self.prep(outcome="vanish")
        status, note = self.run_it(auto_submit=True)
        self.assertEqual(status, "UNCONFIRMED")
        self.assertIn("no confirmation", note)
        self.assertIn("screenshot", note)
        self.assertEqual(self.page.submits, 1)
        self.assertIn("alert", self.levels())

    def test_visible_challenge_after_submit_waits_for_the_human(self):
        self.prep(outcome="captcha")
        self.clock.at(200, lambda: (self.page.hide("captcha-frame"), self.page.reveal("result")))
        self.assertEqual(self.run_it(auto_submit=True)[0], "SUBMITTED")
        self.assertTrue(any("CAPTCHA" in m for lv, m in self.events if lv == "alert"))
        self.assertEqual(self.page.submits, 1)

    def test_location_without_a_matching_suggestion_needs_the_human(self):
        self.prep(city="Atlantis", willing_to_relocate=True)
        status, note = self.run_it(auto_submit=True)
        self.assertEqual(status, "NEEDS_HUMAN")
        self.assertIn("Current location", note)
        self.assertEqual(self.page.submits, 0)

    def test_plain_typing_in_lever_location_is_cleared_and_caught(self):
        qs = [Question(q.label, q.required, q.kind, q.name, q.options, q.ftype, "" if q.widget == "lever-location" else q.widget)
              for q in parse_lever(LEVER_HTML)]
        self.questions = qs
        self.prep()
        status, note = self.run_it(auto_submit=True)
        self.assertEqual(status, "NEEDS_HUMAN")                                            # Lever clears it on blur
        self.assertIn("Current location", note)
        self.assertEqual(self.page.submits, 0)

    def test_required_control_missing_from_the_plan_blocks_submit(self):
        self.questions = [q for q in parse_lever(LEVER_HTML) if q.label != "Current CTC"]
        self.prep()
        status, note = self.run_it(auto_submit=True)
        self.assertEqual(status, "NEEDS_HUMAN")
        self.assertIn("required, not in the plan", note)
        self.assertEqual(self.page.submits, 0)

    def test_assisted_mode_never_submits(self):
        self.prep()
        status, _ = self.run_it(auto_submit=False, headless=True)
        self.assertEqual(status, "FILLED")
        self.assertEqual(self.page.submits, 0)


class RecruiteeRunTests(RunnerBase):
    html = "recruitee_form.html"
    job = RECRUITEE_JOB

    def setUp(self):
        super().setUp()
        self.questions = parse_recruitee(load_fixture("recruitee_offers.json"), "4000001")
        self.rules = []

    def test_fills_fieldset_groups_text_and_agreement_then_submits(self):
        self.prepare()
        self.assertEqual(self.run_it(auto_submit=True), ("SUBMITTED", "auto-submitted"))
        p = self.page
        self.assertEqual(by_name(p, "candidate.name").value, "Test User")
        self.assertEqual(by_name(p, "candidate.email").value, "test@example.com")
        self.assertEqual(by_name(p, "candidate.phone").value, "+911234567890")
        self.assertEqual(by_name(p, "candidate.cv").files, ["resume.pdf"])
        self.assertEqual(by_name(p, "candidate.coverLetterFile").files, [])
        self.assertTrue(by_name(p, "candidate.openQuestionAnswers.7900001.flag", "true").checked)
        self.assertFalse(by_name(p, "candidate.openQuestionAnswers.7900001.flag", "false").checked)
        self.assertEqual(by_name(p, "candidate.openQuestionAnswers.7900002.content").value, "LinkedIn")
        self.assertTrue(by_name(p, "candidate.openQuestionAnswers.7900003.content", "Up to 30 days").checked)
        self.assertEqual(by_name(p, "candidate.openQuestionAnswers.7900004.content").value, "Bengaluru")
        self.assertTrue(by_name(p, "candidate.openQuestionAnswers.7900005.flag", "true").checked)
        self.assertTrue(by_name(p, "candidate.agreements.0.consent").checked)               # consent is on in the answers
        self.assertEqual(p.submits, 1)

    def test_agreement_without_consent_blocks_submit(self):
        self.prepare(consent=False)
        status, note = self.run_it(auto_submit=True)
        self.assertEqual(status, "NEEDS_HUMAN")
        self.assertIn("required box not answered", note)
        self.assertFalse(by_name(self.page, "candidate.agreements.0.consent").checked)
        self.assertEqual(self.page.submits, 0)

    def test_no_answer_for_a_yes_no_group_never_submits(self):
        self.prepare(authorized_to_work=None)
        status, note = self.run_it(auto_submit=True)
        self.assertEqual(status, "NEEDS_HUMAN")
        self.assertIn("legally authorized", note)
        self.assertEqual(self.pw.chromium.launches, [])

    def test_vanished_form_is_unconfirmed(self):
        self.prepare(outcome="vanish")
        self.assertEqual(self.run_it(auto_submit=True)[0], "UNCONFIRMED")


class WorkableRunTests(RunnerBase):
    job = WORKABLE_JOB

    def test_workable_is_filled_but_never_auto_submitted(self):
        self.prepare()
        status, note = self.run_it(auto_submit=True, headless=True)
        self.assertEqual(status, "FILLED")
        self.assertIn("not verified", note)
        self.assertEqual(self.page.submits, 0)


class CaptchaEtiquetteTests(RunnerBase):
    def test_invisible_captcha_iframe_does_not_block(self):
        self.prepare()
        form = self.page.by_id("application-form")
        form.children.append(Node("iframe", {"src": "https://newassets.hcaptcha.com/captcha/v1/x/hcaptcha.html#frame=checkbox-invisible",
                                             "width": "0", "height": "0"}, form))
        self.assertEqual(self.run_it(auto_submit=True), ("SUBMITTED", "auto-submitted"))
        self.assertFalse(any("CAPTCHA" in m for _, m in self.events))

    def test_solved_widget_is_not_a_challenge(self):
        self.prepare()
        self.page.reveal("captcha-frame")
        form = self.page.by_id("application-form")
        tok = Node("input", {"type": "hidden", "name": "h-captcha-response"}, form)
        tok.value = "solved-token"
        form.children.append(tok)
        self.assertEqual(self.run_it(auto_submit=True), ("SUBMITTED", "auto-submitted"))

    def test_verify_you_are_human_text_waits(self):
        self.prepare()
        self.page.by_id("errors").children = ["Please verify you are human to continue."]
        self.page.reveal("errors")
        self.clock.at(60, lambda: self.page.hide("errors"))
        status, _ = self.run_it(auto_submit=False, headless=False)
        self.assertEqual(status, "FILLED")
        self.assertTrue(any("CAPTCHA" in m for lv, m in self.events if lv == "alert"))


class StartPageWordingTests(RunnerBase):
    def test_confirmation_words_already_on_the_form_page_prove_nothing(self):
        self.prepare(outcome="vanish")
        intro = Node("p", {}, self.page.root)
        intro.children = ["Thank you for applying to Acme Corp: we have received your application only after you press Submit."]
        self.page.root.children.insert(0, intro)
        self.assertEqual(self.run_it(auto_submit=True)[0], "UNCONFIRMED")


class PreflightTests(HomeTestCase):
    def job(self, **kw):
        d = dict(source="greenhouse", company="Acme Corp", token="acme", id="1", title="Backend Engineer")
        d.update(kw)
        return Job(**d)

    def test_user_info_in_a_url_does_not_hide_the_host(self):
        for url, word in (("https://x@icims.com/jobs/1", "iCIMS"), ("https://u:p@www.linkedin.com/jobs/1", "never automated"),
                          ("https://user@acme.wd3.myworkdayjobs.com/x", "Workday"), ("https://ICIMS.com./jobs/1", "iCIMS")):
            v, why = runner.preflight(self.job(url=url))
            self.assertEqual(v, "alert", url)
            self.assertIn(word, why, url)
        self.assertEqual(runner.preflight(self.job(url="https://boards.greenhouse.io/acme/jobs/1"))[0], "auto")
        self.assertEqual(runner.preflight(self.job(url="https://example.com/?next=icims.com"))[0], "auto")

    def test_alert_sources_and_hosts(self):
        v, why = runner.preflight(self.job(source="smartrecruiters", url="https://jobs.smartrecruiters.com/Acme/1"))
        self.assertEqual(v, "alert")
        self.assertIn("DataDome", why)
        self.assertIn("https://jobs.smartrecruiters.com/Acme/1", why)
        self.assertIn("Workday", runner.preflight(self.job(source="ashby", apply_url="https://acme.wd3.myworkdayjobs.com/x"))[1])
        self.assertIn("never automated", runner.preflight(self.job(url="https://www.linkedin.com/jobs/view/1"))[1])
        self.assertIn("reCAPTCHA", runner.preflight(self.job(source="jazzhr", url="https://acme.applytojob.com/apply/x"))[1])
        v, why = runner.preflight(self.job(source="remoteok", url="https://example.com/job"))
        self.assertEqual(v, "alert")
        self.assertIn("auto-apply supports", why)

    def test_before_and_after_reading_the_form(self):
        self.assertEqual(runner.preflight(self.job(source="lever")), ("auto", ""))
        self.assertEqual(runner.preflight(self.job(source="workable"))[0], "assist")
        missing = Plan(missing=[Question("Why Acme Corp?", True, "textarea")], why={"Why Acme Corp?": "essay / free text (never invented)"})
        v, why = runner.preflight(self.job(), missing)
        self.assertEqual(v, "assist")
        self.assertIn("essay", why)
        self.assertIn("Why Acme Corp?", why)
        self.assertEqual(runner.preflight(self.job(), Plan(captcha="recaptcha-checkbox"))[0], "assist")
        self.assertEqual(runner.preflight(self.job(), Plan(captcha="hcaptcha-invisible")), ("auto", ""))

    def test_run_apply_alert_never_reads_the_form_or_opens_a_browser(self):
        with mock.patch.object(resolver, "read_form", side_effect=AssertionError("must not read")), \
                mock.patch.object(runner, "_load_playwright", side_effect=AssertionError("must not launch")):
            status, note = runner.run_apply(self.job(source="smartrecruiters", url="https://jobs.smartrecruiters.com/Acme/1"),
                                            self.answers(), auto_submit=True)
        self.assertEqual(status, "SKIPPED")
        self.assertIn("https://jobs.smartrecruiters.com/Acme/1", note)

    def test_missing_note_names_the_categories(self):
        with mock.patch.object(resolver, "read_form", return_value=[Question("Why Acme Corp?", True, "textarea")]):
            status, note = runner.run_apply(self.job(), self.answers(), auto_submit=True)
        self.assertEqual(status, "NEEDS_HUMAN")
        self.assertIn("essay", note)


class VisibleCheckboxAssistTests(RunnerBase):
    def test_visible_captcha_checkbox_form_is_filled_not_submitted(self):
        self.prepare()
        form = forms.Form(gh_questions(), meta={"captcha": "recaptcha-checkbox"})
        with mock.patch.object(resolver, "read_form", return_value=form):
            status, note = self.run_it(auto_submit=True, headless=True)
        self.assertEqual(status, "FILLED")
        self.assertIn("CAPTCHA checkbox", note)
        self.assertEqual(self.page.submits, 0)


class VerifySubmittedTests(unittest.TestCase):
    def test_patterns(self):
        v = runner.verify_submitted
        self.assertTrue(v("Backend Engineer Application submitted! Return to the main page", "https://jobs.lever.co/acme/1/thanks", "lever"))
        self.assertTrue(v("", "https://jobs.lever.co/acme/1/thanks", "lever"))
        self.assertTrue(v("", "https://job-boards.greenhouse.io/acme/jobs/1/confirmation", "greenhouse"))
        self.assertTrue(v("Thank you for applying! Your application has been sent.", "https://acme.recruitee.com/o/x/c/new", "recruitee"))
        self.assertTrue(v("We have received your application.", "", ""))
        self.assertFalse(v("Thank you for your interest in Acme Corp. Apply below.", "https://jobs.lever.co/acme/1/apply", "lever"))
        self.assertFalse(v("Submit application", "https://thank-you.example.com/apply", ""))     # host name is not a path
        self.assertFalse(v("", "https://jobs.lever.co/acme/1/apply", "lever"))
        self.assertFalse(v("", "https://acme.recruitee.com/o/customer-success-manager", "recruitee"))


class FillPathTests(HomeTestCase):
    def setUp(self):
        super().setUp()
        self.page = FakePage("lever_form.html")
        from tests.apply.fakes import FakeClock
        p = mock.patch.object(runner, "time", FakeClock())
        p.start()
        self.addCleanup(p.stop)

    def test_choice_value_not_on_the_page_fails(self):
        f = Fill(label="x", kind="select", name=CARD2 + "[field0]", value="Maybe", option="Maybe", widget="radio")
        with self.assertRaisesRegex(runner.FillError, "not found"):
            runner.fill_one(self.page, f)

    def test_group_question_not_on_the_page_fails(self):
        f = Fill(label="Nothing like this?", kind="bool", name="", value=True, widget="group")
        with self.assertRaisesRegex(runner.FillError, "not found"):
            runner.fill_one(self.page, f)

    def test_upload_by_name_when_id_differs(self):
        runner.fill_one(self.page, Fill(label="Resume/CV", kind="file", name="resume", value=str(self.resume)))
        self.assertEqual(self.page.by_id("resume-upload-input").files, ["resume.pdf"])


def add_required(page: FakePage, html_id: str, label: str, typ: str = "text", hidden: bool = False, disabled: bool = False) -> Node:
    """A required control the form description did not list (a conditional question), wrapped so it can be revealed later."""
    form = next(n for n in page.root.walk() if n.tag == "form")
    wrap = Node("div", {"hidden": ""} if hidden else {}, form)
    form.children.append(wrap)
    lab = Node("label", {"for": html_id}, wrap)
    lab.children = [label]
    attrs = {"id": html_id, "name": html_id, "type": typ, "required": ""}
    if disabled:
        attrs["disabled"] = ""
    wrap.children += [lab, Node("input", attrs, wrap)]
    return wrap


class _BeforeSubmitScan:
    """Right before Submit, for every vendor: a required, visible, enabled control left empty stops the run."""

    def start(self, **kw):
        self.prepare(**kw)

    def test_a_required_field_that_appears_after_an_answer_stops_before_submit(self):
        self.start()
        wrap = add_required(self.page, "late_detail", "Late detail", hidden=True)
        real = self.page._set_focus

        def focus(n):
            real(n)
            wrap.attrs.pop("hidden", None)

        self.page._set_focus = focus
        status, note = self.run_it(auto_submit=True)
        self.assertEqual(status, "NEEDS_HUMAN")
        self.assertIn("Late detail", note)
        self.assertEqual(self.page.submits, 0)

    def test_an_unticked_required_consent_is_never_ticked_and_stops_before_submit(self):
        self.start()
        add_required(self.page, "late_terms", "I attest that the statements above are complete", typ="checkbox")
        status, _note = self.run_it(auto_submit=True)
        self.assertEqual(status, "NEEDS_HUMAN")
        self.assertFalse(self.page.by_id("late_terms").checked)
        self.assertEqual(self.page.submits, 0)


class _HiddenOrDisabledIgnored:
    def test_a_hidden_or_disabled_required_field_does_not_block(self):
        self.start()
        add_required(self.page, "never_shown", "Never shown", hidden=True)
        add_required(self.page, "switched_off", "Switched off", disabled=True)
        self.assertEqual(self.run_it(auto_submit=True), ("SUBMITTED", "auto-submitted"))


class GreenhouseBeforeSubmitTests(_BeforeSubmitScan, _HiddenOrDisabledIgnored, RunnerBase):
    pass


class AshbyBeforeSubmitTests(_BeforeSubmitScan, _HiddenOrDisabledIgnored, RunnerBase):
    html = "ashby_form.html"
    job = ASHBY_JOB


class LeverBeforeSubmitTests(_BeforeSubmitScan, RunnerBase):
    html = "lever_form.html"
    job = LEVER_JOB

    def setUp(self):
        super().setUp()
        self.questions, self.rules = parse_lever(LEVER_HTML), []

    start = LeverRunTests.prep


class RecruiteeBeforeSubmitTests(_BeforeSubmitScan, RunnerBase):
    html = "recruitee_form.html"
    job = RECRUITEE_JOB

    def setUp(self):
        super().setUp()
        self.questions, self.rules = parse_recruitee(load_fixture("recruitee_offers.json"), "4000001"), []


class LeverActionTimeoutTests(RunnerBase):
    html = "lever_form.html"
    job = LEVER_JOB
    ACTIONS = ActionTimeoutTests.ACTIONS
    record_timeouts = ActionTimeoutTests.record_timeouts
    start = LeverRunTests.prep

    def setUp(self):
        super().setUp()
        self.questions, self.rules = parse_lever(LEVER_HTML), []

    def test_every_locator_action_and_required_scan_read_gets_the_short_timeout(self):
        self.start()
        seen = self.record_timeouts()
        with mock.patch.object(runner, "ACTION_TIMEOUT_MS", 1234):
            self.assertEqual(self.run_it(auto_submit=True), ("SUBMITTED", "auto-submitted"))
        self.assertIn("input_value", {name for name, _t in seen})
        self.assertEqual([(name, t) for name, t in seen if t != 1234], [])


if __name__ == "__main__":
    unittest.main()
