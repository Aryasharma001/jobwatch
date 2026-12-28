"""run_apply / fill_one against a strict fake of Playwright's sync API driven by the real HTML fixtures (see fakes.py).

NOT a real browser. The identical scenarios against Chrome are in test_browser.py (JOBWATCH_BROWSER=1).
"""
from __future__ import annotations

import os
import unittest
from unittest import mock

from jobwatch import paths
from jobwatch.apply import resolver, runner
from jobwatch.apply.forms import Question
from jobwatch.apply.resolver import Fill
from jobwatch.models import Job
from tests.apply._common import HomeTestCase
from tests.apply.fakes import FakeClock, FakeLocator, FakePage, FakePlaywright, PWTimeout, StrictModeViolation

SUCCESS_WORDS = r"(?i)thank you|application|submitted|received"
YN = ["Yes", "No"]
JOB = Job(source="greenhouse", company="Acme Corp", token="acme", id="4000001", title="Software Engineer, Platform",
          location="Bengaluru, India")
ASHBY_JOB = Job(source="ashby", company="Acme Corp", token="acme", id="u-1", title="Backend Engineer",
                location="Bengaluru, India")   # its sponsorship question names no country: the job is in the profile country
WORKED = ["I am currently employed by Acme Corp", "I was previously employed by Acme Corp",
          "I have never been employed by Acme Corp, nor have I performed services for Acme Corp as a contractor"]


def gh_questions():
    return [
        Question("First Name", True, "text", "first_name"), Question("Last Name", True, "text", "last_name"),
        Question("Email", True, "text", "email"), Question("Phone", True, "text", "phone"),
        Question("Location (City)", True, "text", "job_application[location]"),
        Question("Resume/CV", True, "file", "resume"), Question("Cover Letter", False, "file", "cover_letter"),
        Question("LinkedIn Profile", False, "text", "question_9000001"),
        Question("Do you currently or have you previously worked for Acme Corp?", True, "select", "question_9000003", WORKED),
        Question("Privacy Notice", True, "select", "question_9000004", ["I acknowledge that I have read the Privacy Notice"]),
        Question("Do you have more than 3+ years of experience?", True, "select", "question_9000005", YN),
        Question("Are you subject to any of the following sanctions or restrictions?", True, "multiselect", "question_9000008[]",
                 ["I am a sanctioned individual", "I am a restricted party", "None of the above"]),
        Question("What do you identify as?", True, "select", "question_9000009", ["Man", "Woman", "Non-binary", "Prefer not to say"]),
        Question("Achievements you are proud of", True, "textarea", "question_9000010"),
        Question("University", True, "text", "question_9000016"),
    ]


def ashby_questions():
    u = "22222222-aaaa-bbbb-cccc-0000000000"
    return [
        Question("Name", True, "text", "_systemfield_name"), Question("Email", True, "text", "_systemfield_email"),
        Question("Phone", False, "text", "11111111-aaaa-bbbb-cccc-000000000001"),
        Question("Location", True, "text", "_systemfield_location"), Question("Resume", True, "file", "_systemfield_resume"),
        Question("LinkedIn", False, "text", "11111111-aaaa-bbbb-cccc-000000000002"),
        Question("Are you legally authorized to work in India?", True, "bool", u + "01"),
        Question("Will you now or in the future require sponsorship for employment visa status?", True, "bool", u + "02"),
        Question("Do you have 3+ years of experience with distributed systems?", True, "bool", u + "03"),
        Question("Notice period", True, "select", u + "04", ["Immediately", "15 days", "1 month", "2 months", "3 months or more"]),
        Question("Gender", False, "select", "33333333-aaaa-bbbb-cccc-000000000001", ["Male", "Female", "Decline to self-identify"]),
        Question("Why do you want to work at Acme Corp?", True, "textarea", u + "05"),
    ]


class RunnerBase(HomeTestCase):
    html = "greenhouse_form.html"
    job = JOB

    def setUp(self):
        super().setUp()
        self.events = []
        self.clock = FakeClock()
        self.questions = gh_questions() if self.html.startswith("green") else ashby_questions()
        self.rules = [{"match": "achievements", "answer": "Shipped a payments migration."},
                      {"match": "why do you want", "answer": "I like the product."}]

    def prepare(self, outcome=None, fail_channels=(), questions=None, extra_rules=(), **answer_over):
        self.page = FakePage(self.html, self.clock, outcome)
        self.pw = FakePlaywright(self.page, fail_channels)
        self.ans = self.answers(rules=self.rules + list(extra_rules), **answer_over)
        qs = questions if questions is not None else self.questions
        for patcher in (mock.patch.object(runner, "_load_playwright", return_value=self.pw),
                        mock.patch.object(runner, "apply_url", return_value="http://local/job"),
                        mock.patch.object(runner, "time", self.clock),
                        mock.patch.object(resolver, "read_form", return_value=qs)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_it(self, auto_submit=False, headless=False):
        return runner.run_apply(self.job, self.ans, auto_submit=auto_submit, headless=headless,
                                on_event=lambda lvl, msg: self.events.append((lvl, msg)))

    def levels(self):
        return [lv for lv, _ in self.events]


class GreenhouseRunTests(RunnerBase):
    def assert_form_filled(self):
        p = self.page
        self.assertEqual(p.by_id("first_name").value, "Test")
        self.assertEqual(p.by_id("last_name").value, "User")
        self.assertEqual(p.by_id("email").value, "test@example.com")
        self.assertEqual(p.by_id("phone").value, "+911234567890")
        self.assertEqual(p.by_id("candidate-location").value, "Bengaluru, Karnataka, India")
        self.assertEqual(p.by_id("resume").files, ["resume.pdf"])
        self.assertEqual(p.by_id("cover_letter").files, [])                      # no cover letter in the answers: left alone
        self.assertEqual(p.by_id("question_9000001").value, "https://example.com/in/test")
        self.assertTrue(p.shown_value("question_9000003").startswith("I have never been employed by Acme Corp"))
        self.assertEqual(p.shown_value("question_9000004"), "I acknowledge that I have read the Privacy Notice")
        self.assertEqual(p.shown_value("question_9000005"), "Yes")
        self.assertEqual(p.shown_value("question_9000008"), "None of the above")
        self.assertEqual(p.shown_value("question_9000009"), "Prefer not to say")
        self.assertEqual(p.by_id("question_9000010").value, "Shipped a payments migration.")
        self.assertEqual(p.by_id("question_9000016").value, "Example University")

    def test_assisted_mode_fills_then_waits_for_the_human_to_submit(self):
        self.prepare()
        self.clock.at(120, lambda: self.page.click_submit())
        status, note = self.run_it(auto_submit=False)
        self.assertEqual((status, note), ("SUBMITTED", "submitted by you"))
        self.assert_form_filled()
        self.assertEqual(self.page.submits, 1)                                   # the human's click, not ours
        self.assertIn("alert", self.levels())                                    # "READY" alert fired
        self.assertTrue(self.pw.chromium.context.closed)
        self.assertTrue(self.page.screenshots)

    def run_recorded(self, **kw):
        got = []
        status = runner.run_apply(self.job, self.ans, on_event=lambda lvl, msg: self.events.append((lvl, msg)),
                                  on_record=lambda kind, data: got.append((kind, data)), **kw)
        return status, got

    def test_the_application_log_feed_gets_the_address_the_answers_and_the_confirmation(self):
        self.prepare()
        status, got = self.run_recorded(auto_submit=True)
        self.assertEqual(status, ("SUBMITTED", "auto-submitted"))
        self.assertEqual([k for k, _ in got], ["opened", "answers", "submitting", "confirmation"])
        self.assertEqual(got[0][1], {"url": "http://local/job"})
        rows = {r["label"]: r for r in got[1][1]}
        self.assertEqual((rows["First Name"]["answer"], rows["First Name"]["filled"], rows["First Name"]["verified"]), ("Test", True, True))
        self.assertTrue(rows["Resume/CV"]["answer"].endswith("resume.pdf"))
        self.assertNotIn("/", rows["Resume/CV"]["answer"])
        self.assertTrue(rows["What do you identify as?"]["sensitive"])
        self.assertEqual(rows["What do you identify as?"]["answer"], "")
        self.assertEqual(got[2][1], {"url": "http://local/job"})
        proof = got[3][1]
        self.assertRegex(proof["text"], SUCCESS_WORDS)
        self.assertTrue(proof["url"])

    def test_nothing_is_confirmed_when_the_form_is_only_filled(self):
        self.prepare()
        status, got = self.run_recorded(auto_submit=False)
        self.assertEqual(status[0], "FILLED")
        self.assertEqual([k for k, _ in got], ["opened", "answers"])

    def test_a_broken_feed_never_breaks_the_run(self):
        self.prepare()

        def boom(kind, data):
            if kind != "submitting":
                raise RuntimeError("log is down")
        self.assertEqual(runner.run_apply(self.job, self.ans, auto_submit=True, on_event=lambda *a: None, on_record=boom),
                         ("SUBMITTED", "auto-submitted"))

    def test_a_feed_that_cannot_store_the_submitting_mark_stops_before_submit(self):
        self.prepare()

        def boom(kind, data):
            raise RuntimeError("log is down")
        status, _note = runner.run_apply(self.job, self.ans, auto_submit=True, on_event=lambda *a: None, on_record=boom)
        self.assertEqual((status, self.page.submits), ("NEEDS_HUMAN", 0))

    def covered_submit(self, error):
        real = FakeLocator.click

        def click(loc, **kw):
            n = loc._one()
            if n.tag == "button" and runner.SUBMIT_RE.search(n.text()):
                raise error
            return real(loc, **kw)
        p = mock.patch.object(FakeLocator, "click", click)
        p.start()
        self.addCleanup(p.stop)

    def test_a_submit_button_that_cannot_be_clicked_goes_to_needs_you_and_says_nothing_was_sent(self):
        self.prepare()
        self.covered_submit(PWTimeout("element is covered by another element"))
        status, got = self.run_recorded(auto_submit=True)
        self.assertEqual(status, ("NEEDS_HUMAN", runner.SUBMIT_NOT_CLICKED_NOTE))
        self.assertIn("Submit could not be clicked: finish it yourself", status[1])
        self.assertEqual(self.page.submits, 0)
        self.assertIn("submitting", [k for k, _ in got])

    def test_any_other_click_error_is_judged_like_a_timeout_never_a_retryable_error(self):
        self.prepare()
        self.covered_submit(RuntimeError("Error: element is not attached to the DOM"))
        status, _got = self.run_recorded(auto_submit=True)
        self.assertEqual(status, ("NEEDS_HUMAN", runner.SUBMIT_NOT_CLICKED_NOTE))
        self.assertEqual(self.page.submits, 0)

    def test_a_stop_set_during_the_last_check_is_never_submitted(self):
        self.prepare()
        stop = []

        def pre_submit(text):
            stop.append(True)
            return None
        got = []
        status = runner.run_apply(self.job, self.ans, auto_submit=True, on_event=lambda *a: None, should_stop=lambda: bool(stop),
                                  on_record=lambda kind, data: got.append(kind), pre_submit=pre_submit)
        self.assertEqual(status, ("ERROR", runner.STOPPED_NOTE))
        self.assertEqual(self.page.submits, 0)
        self.assertNotIn("submitting", got)

    def test_assisted_mode_never_clicks_submit_itself(self):
        self.prepare()
        status, note = self.run_it(auto_submit=False)
        self.assertEqual(status, "FILLED")
        self.assertEqual(self.page.submits, 0)
        self.assertTrue(self.clock.now >= runner.HUMAN_WAIT_S)                   # waited the full human window
        self.assert_form_filled()

    def test_auto_submit_when_everything_is_known(self):
        self.prepare()
        self.assertEqual(self.run_it(auto_submit=True), ("SUBMITTED", "auto-submitted"))
        self.assertEqual(self.page.submits, 1)
        self.assert_form_filled()

    def test_missing_answers_never_open_the_browser_or_submit(self):
        self.prepare(consent=False)                                              # Privacy Notice becomes unanswerable
        status, note = self.run_it(auto_submit=True)
        self.assertEqual(status, "NEEDS_HUMAN")
        self.assertIn("Privacy Notice", note)
        self.assertEqual(self.pw.chromium.launches, [])
        self.assertEqual(self.page.submits, 0)
        self.assertEqual(self.levels(), ["alert"])

    def test_failed_field_blocks_auto_submit_and_asks_the_human(self):
        self.prepare()
        self.page.refuse_fill.add("first_name")                                  # the framework wipes whatever we type
        status, note = self.run_it(auto_submit=True)
        self.assertEqual(status, "NEEDS_HUMAN")
        self.assertIn("First Name", note)
        self.assertEqual(self.page.submits, 0)
        alerts = [m for lv, m in self.events if lv == "alert"]
        self.assertTrue(alerts and "need you" in alerts[0])

    def test_human_finishes_a_failed_field_and_submits(self):
        self.prepare()
        self.page.refuse_fill.add("first_name")

        def human():
            self.page.by_id("first_name").value = "Test"
            self.page.click_submit()
        self.clock.at(200, human)
        self.assertEqual(self.run_it(auto_submit=True), ("SUBMITTED", "finished by hand"))
        self.assertEqual(self.page.submits, 1)

    def test_field_missing_from_the_page_is_a_failure_not_a_skip(self):
        qs = gh_questions() + [Question("Extra reference code", True, "text", "question_does_not_exist")]
        self.prepare(questions=qs, extra_rules=[{"match": "extra reference", "answer": "x"}])
        status, note = self.run_it(auto_submit=True)
        self.assertEqual(status, "NEEDS_HUMAN")
        self.assertIn("field not found", note)
        self.assertEqual(self.page.submits, 0)

    def test_security_code_step_alerts_and_waits_for_the_human(self):
        self.prepare(outcome="code")
        self.clock.at(300, lambda: (self.page.hide("code-step"), self.page.reveal("result")))
        status, note = self.run_it(auto_submit=True)
        self.assertEqual((status, note), ("SUBMITTED", "auto-submitted"))
        self.assertTrue(any("security code" in m for lv, m in self.events if lv == "alert"))
        self.assertEqual(self.page.submits, 1)                                   # we never clicked a second time

    def test_security_code_never_completed_is_needs_human(self):
        self.prepare(outcome="code")
        status, note = self.run_it(auto_submit=True)
        self.assertEqual(status, "NEEDS_HUMAN")
        self.assertGreaterEqual(self.clock.now, runner.HUMAN_WAIT_S)             # waited the human window, not just 90s

    def test_captcha_after_submit_is_never_bypassed(self):
        self.prepare(outcome="captcha")
        self.clock.at(200, lambda: (self.page.hide("captcha-frame"), self.page.reveal("result")))
        status, _ = self.run_it(auto_submit=True)
        self.assertEqual(status, "SUBMITTED")
        self.assertTrue(any("CAPTCHA" in m for lv, m in self.events if lv == "alert"))

    def test_captcha_on_load_waits_for_the_human(self):
        self.prepare()
        self.page.reveal("captcha-frame")
        self.clock.at(100, lambda: self.page.hide("captcha-frame"))
        status, _ = self.run_it(auto_submit=False)
        self.assertEqual(status, "FILLED")
        self.assertTrue(any("CAPTCHA" in m for lv, m in self.events if lv == "alert"))
        self.assert_form_filled()

    def test_captcha_on_load_headless_is_needs_human(self):
        self.prepare()
        self.page.reveal("captcha-frame")
        status, note = self.run_it(auto_submit=True, headless=True)
        self.assertEqual(status, "NEEDS_HUMAN")
        self.assertEqual(self.page.submits, 0)

    def test_captcha_never_solved_before_filling(self):
        self.prepare()
        self.page.reveal("captcha-frame")
        status, note = self.run_it(auto_submit=True)
        self.assertEqual(status, "NEEDS_HUMAN")
        self.assertEqual(self.page.submits, 0)
        self.assertEqual(self.page.by_id("first_name").value, "")                # did not fill behind a challenge

    def test_submit_without_confirmation_is_not_reported_as_submitted(self):
        self.prepare(outcome="errors")
        status, note = self.run_it(auto_submit=True)
        self.assertEqual(status, "NEEDS_HUMAN")
        self.assertIn("not confirmed", note)

    def test_success_detected_from_redirect_url(self):
        self.prepare(outcome="redirect")
        self.assertEqual(self.run_it(auto_submit=True)[0], "SUBMITTED")

    def test_already_applied_page(self):
        self.prepare()
        self.page.by_id("result").children = ["You've already applied to this job."]
        self.page.reveal("result")
        self.assertEqual(self.run_it(auto_submit=True)[0], "SKIPPED")
        self.assertEqual(self.page.submits, 0)

    def test_closed_posting_without_a_form(self):
        self.prepare()
        for n in self.page.root.find(lambda n: n.tag in ("form", "input", "textarea")):
            n.tag = "div"
        status, note = self.run_it(auto_submit=True)
        self.assertEqual(status, "ERROR")
        self.assertIn("did not load", note)

    def test_user_closes_the_window_while_we_wait(self):
        self.prepare()
        self.clock.at(50, lambda: setattr(self.page, "closed", True))
        status, _ = self.run_it(auto_submit=False)
        self.assertEqual(status, "FILLED")

    def test_unexpected_exception_is_an_error_and_the_browser_is_closed(self):
        self.prepare()
        with mock.patch.object(runner, "_fill_all", side_effect=RuntimeError("boom")):
            status, note = self.run_it(auto_submit=True)
        self.assertEqual(status, "ERROR")
        self.assertIn("boom", note)
        self.assertTrue(self.pw.chromium.context.closed)
        self.assertEqual(self.page.submits, 0)


class BrowserLaunchTests(RunnerBase):
    def setUp(self):
        super().setUp()
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("JOBWATCH_CHROMIUM", None)

    def test_a_named_chromium_is_tried_first_and_a_missing_one_is_ignored(self):
        self.prepare()
        exe = self.home / "chromium-own"
        exe.write_bytes(b"")
        os.environ["JOBWATCH_CHROMIUM"] = str(exe)
        self.run_it(auto_submit=True)
        first = self.pw.chromium.launches[0][2]
        self.assertEqual(first.get("executable_path"), str(exe))
        self.assertNotIn("channel", first)
        os.environ["JOBWATCH_CHROMIUM"] = str(self.home / "not-there")
        self.prepare()
        self.run_it(auto_submit=True)
        self.assertEqual([ch for _, ch, _ in self.pw.chromium.launches], ["chrome"])

    def test_playwright_missing_is_no_browser_with_install_hint(self):
        self.prepare()
        with mock.patch.object(runner, "_load_playwright", return_value=None):
            status, note = self.run_it(auto_submit=True)
        self.assertEqual(status, "NO_BROWSER")
        self.assertIn("pip install playwright", note)
        self.assertEqual(self.levels(), ["warn"])

    def test_real_import_without_playwright_returns_none(self):
        try:
            import playwright  # noqa: F401
            self.skipTest("playwright is installed here")
        except ImportError:
            self.assertIsNone(runner._load_playwright())

    def test_channel_order_chrome_then_chromium_and_persistent_profile(self):
        self.prepare(fail_channels=("chrome",))
        self.assertEqual(self.run_it(auto_submit=True)[0], "SUBMITTED")
        launches = self.pw.chromium.launches
        self.assertEqual([ch for _, ch, _ in launches], ["chrome", None])
        self.assertEqual(launches[0][0], str(paths.browser_profile_dir()))
        self.assertNotIn("channel", launches[1][2])                              # bundled Chromium: no channel kwarg
        self.assertFalse(launches[0][2]["headless"])

    def test_chrome_is_used_when_present(self):
        self.prepare()
        self.run_it(auto_submit=True)
        self.assertEqual([ch for _, ch, _ in self.pw.chromium.launches], ["chrome"])

    def test_no_browser_can_start(self):
        self.prepare(fail_channels=("chrome", None))
        status, note = self.run_it(auto_submit=True)
        self.assertEqual(status, "NO_BROWSER")
        self.assertIn("playwright install chromium", note)
        self.assertNotIn("Edge", note)
        self.assertEqual(self.page.submits, 0)

    def test_edge_is_never_requested_even_when_chrome_and_chromium_fail(self):
        self.prepare(fail_channels=("msedge", "chrome", None))
        self.assertEqual(self.run_it(auto_submit=True)[0], "NO_BROWSER")
        self.assertNotIn("msedge", [ch for _, ch, _ in self.pw.chromium.launches])
        self.assertEqual([ch for _, ch, _ in self.pw.chromium.launches], ["chrome", None])

    def test_non_applyable_source_is_skipped_without_network(self):
        self.job = Job(source="remoteok", company="Acme Corp", token="acme", id="1", title="x", url="https://example.com/job")
        self.prepare()
        with mock.patch.object(resolver, "read_form", side_effect=AssertionError("must not read a form")):
            status, note = self.run_it()
        self.assertEqual(status, "SKIPPED")
        self.assertIn("https://example.com/job", note)

    def test_unreadable_form_is_an_error(self):
        self.prepare()
        with mock.patch.object(resolver, "read_form", side_effect=RuntimeError("Ashby returned no form")):
            status, note = self.run_it()
        self.assertEqual(status, "ERROR")
        self.assertIn("no form", note)
        self.assertEqual(self.pw.chromium.launches, [])

    def test_screenshot_path_is_stable_and_in_the_screenshots_dir(self):
        a, b = runner.screenshot_path(JOB), runner.screenshot_path({"source": "greenhouse", "token": "acme", "job_id": "4000001"})
        self.assertEqual(a, b)
        self.assertTrue(a.startswith(str(paths.screenshots_dir())))


class AshbyRunTests(RunnerBase):
    html = "ashby_form.html"
    job = ASHBY_JOB

    def test_fills_ashby_form_and_auto_submits(self):
        self.prepare()
        self.assertEqual(self.run_it(auto_submit=True), ("SUBMITTED", "auto-submitted"))
        p = self.page
        self.assertEqual(p.by_id("_systemfield_name").value, "Test User")
        self.assertEqual(p.by_id("_systemfield_email").value, "test@example.com")
        self.assertEqual(p.by_id("_systemfield_location").value, "Bengaluru, Karnataka, India")
        self.assertEqual(p.by_id("_systemfield_resume").files, ["resume.pdf"])
        self.assertEqual(p.active_buttons("22222222-aaaa-bbbb-cccc-000000000001"), ["Yes"])      # authorized
        self.assertEqual(p.active_buttons("22222222-aaaa-bbbb-cccc-000000000002"), ["No"])       # sponsorship
        self.assertEqual(p.active_buttons("22222222-aaaa-bbbb-cccc-000000000003"), ["Yes"])      # 3+ yrs, yoe 4
        self.assertEqual(p.shown_value("22222222-aaaa-bbbb-cccc-000000000004"), "1 month")
        self.assertEqual(p.shown_value("33333333-aaaa-bbbb-cccc-000000000001"), "Decline to self-identify")
        self.assertEqual(p.by_id("22222222-aaaa-bbbb-cccc-000000000005").value, "I like the product.")

    def test_unanswerable_required_textarea_stops_everything(self):
        self.prepare()
        self.ans["rules"] = []
        status, note = self.run_it(auto_submit=True)
        self.assertEqual(status, "NEEDS_HUMAN")
        self.assertIn("Why do you want", note)
        self.assertEqual(self.page.submits, 0)

    def test_negative_answers_click_no(self):
        self.prepare(yoe=2, authorized_to_work=False, skill_years="distributed systems: 2")   # the declared years, not the total
        self.run_it(auto_submit=True)
        self.assertEqual(self.page.active_buttons("22222222-aaaa-bbbb-cccc-000000000001"), ["No"])
        self.assertEqual(self.page.active_buttons("22222222-aaaa-bbbb-cccc-000000000003"), ["No"])


class FillOneTests(HomeTestCase):
    """Field-level behaviour (each helper path) against the fixture pages."""

    def setUp(self):
        super().setUp()
        self.clock = FakeClock()
        self.page = FakePage("greenhouse_form.html", self.clock)
        p = mock.patch.object(runner, "time", self.clock)
        p.start()
        self.addCleanup(p.stop)

    def fill(self, **kw):
        base = dict(label="x", kind="text", name="", value="", how="t", required=True)
        base.update(kw)
        return runner.fill_one(self.page, Fill(**base))

    def test_text_by_id_name_and_label(self):
        self.fill(label="First Name", name="first_name", value="Test")
        self.assertEqual(self.page.by_id("first_name").value, "Test")
        self.fill(label="Last Name", name="job_application[last]", value="User")           # unknown name -> falls back to the label
        self.assertEqual(self.page.by_id("last_name").value, "User")

    def test_value_that_does_not_stick_is_a_failure(self):
        self.page.refuse_fill.add("email")
        with self.assertRaisesRegex(runner.FillError, "did not stick"):
            self.fill(label="Email", name="email", value="test@example.com")

    def test_phone_reformatting_is_tolerated(self):
        self.assertTrue(runner._same_text("+91 12345 67890", "+911234567890"))
        self.assertTrue(runner._same_text("1234567890", "+911234567890"))
        self.assertFalse(runner._same_text("+91 99999 99999", "+911234567890"))

    def test_unknown_field_raises(self):
        with self.assertRaisesRegex(runner.FillError, "not found"):
            self.fill(label="Nothing like this", name="nope", value="x")

    def test_long_option_label_in_react_select(self):
        long = WORKED[2]
        self.fill(kind="select", label="Do you currently or have you previously worked for Acme Corp?", name="question_9000003",
                  value=long, option=long)
        self.assertEqual(self.page.shown_value("question_9000003"), long)

    def test_select_option_that_is_not_offered_fails_without_guessing(self):
        with self.assertRaisesRegex(runner.FillError, "option not found"):
            self.fill(kind="select", name="question_9000009", label="What do you identify as?", value="Decline", option="Decline")
        self.assertEqual(self.page.shown_value("question_9000009"), "")
        self.assertEqual(self.page.by_id("question_9000009").value, "")                 # typed filter text cleaned up

    def test_multiselect_selects_each_option(self):
        self.fill(kind="multiselect", name="question_9000008[]", label="sanctions", value=["I am a restricted party", "None of the above"],
                  option="I am a restricted party", options=["I am a restricted party", "None of the above"])
        self.assertEqual(self.page.shown_value("question_9000008"), "I am a restricted party|None of the above")

    def test_location_autocomplete_waits_for_late_suggestions(self):
        self.page.suggest_delay = 3
        self.fill(label="Location (City)", name="x", value="Bengaluru")
        self.assertEqual(self.page.by_id("candidate-location").value, "Bengaluru, Karnataka, India")

    def test_location_without_suggestions_is_not_accepted(self):
        with self.assertRaisesRegex(runner.FillError, "option not found"):
            self.fill(label="Location (City)", name="x", value="Atlantis")

    def test_file_upload_and_cover_letter_pick(self):
        f = self.home / "cover.pdf"
        f.write_bytes(b"x")
        self.fill(kind="file", label="Cover Letter", name="cover_letter", value=str(f))
        self.assertEqual(self.page.by_id("cover_letter").files, ["cover.pdf"])
        self.fill(kind="file", label="Resume/CV", name="", value=str(self.resume))      # no id: first file input = resume
        self.assertEqual(self.page.by_id("resume").files, ["resume.pdf"])

    def test_checkbox(self):
        from tests.apply.fakes import Node
        n = Node("input", {"type": "checkbox", "id": "agree"}, self.page.by_id("application-form"))
        self.page.by_id("application-form").children.append(n)
        self.fill(kind="checkbox", label="Agree", name="agree", value=True)
        self.assertTrue(n.checked)
        self.fill(kind="checkbox", label="Agree", name="agree", value=False)
        self.assertFalse(n.checked)

    def test_fake_is_strict_like_playwright(self):
        with self.assertRaises(StrictModeViolation):
            self.page.locator('input[type="file"]').click()
        with self.assertRaises(PWTimeout):
            self.page.get_by_role("option").first.click()                              # menus are closed: not actionable


class AshbyFillOneTests(HomeTestCase):
    def setUp(self):
        super().setUp()
        self.clock = FakeClock()
        self.page = FakePage("ashby_form.html", self.clock)
        p = mock.patch.object(runner, "time", self.clock)
        p.start()
        self.addCleanup(p.stop)

    def fill(self, **kw):
        base = dict(label="x", kind="bool", name="", value=True, how="t", required=True)
        base.update(kw)
        return runner.fill_one(self.page, Fill(**base))

    def test_yes_no_buttons_are_verified(self):
        box = "22222222-aaaa-bbbb-cccc-000000000001"
        self.assertEqual(self.fill(name=box, value=True), "")
        self.assertEqual(self.page.active_buttons(box), ["Yes"])
        self.fill(name=box, value=False)
        self.assertEqual(self.page.active_buttons(box), ["No"])

    def test_yes_no_found_by_label_text_when_id_is_unknown(self):
        self.fill(label="Are you legally authorized to work in India?", name="unknown-id", value=True)
        self.assertEqual(self.page.active_buttons("22222222-aaaa-bbbb-cccc-000000000001"), ["Yes"])

    def test_yes_no_that_does_not_stay_selected_is_a_failure(self):
        box = "22222222-aaaa-bbbb-cccc-000000000001"
        no = self.page.by_id(box).find(lambda n: n.tag == "button" and n.text() == "No")[0]
        no.attrs["class"] = "_active"                                                    # page ignores our click on Yes
        with mock.patch.object(self.page, "_click", lambda n: None):
            with self.assertRaisesRegex(runner.FillError, "still selected"):
                self.fill(name=box, value=True)

    def test_native_select(self):
        sid = "22222222-aaaa-bbbb-cccc-000000000004"
        self.fill(kind="select", name=sid, value="1 month", option="1 month")
        self.assertEqual(self.page.shown_value(sid), "1 month")
        with self.assertRaises(Exception):
            self.fill(kind="select", name=sid, value="Never", option="Never")


class ActionTimeoutTests(RunnerBase):
    ACTIONS = ("click", "fill", "press_sequentially", "check", "uncheck", "select_option", "set_input_files", "input_value",
               "is_checked", "evaluate", "inner_text")

    def record_timeouts(self):
        seen = []
        for name in self.ACTIONS:
            real = getattr(FakeLocator, name)

            def wrapped(loc, *a, _real=real, _name=name, **kw):
                seen.append((_name, kw.get("timeout")))
                return _real(loc, *a, **kw)

            p = mock.patch.object(FakeLocator, name, wrapped)
            p.start()
            self.addCleanup(p.stop)
        return seen

    def test_the_default_is_one_short_constant(self):
        self.assertEqual(runner.ACTION_TIMEOUT_MS, 8000)

    def test_every_locator_action_gets_the_short_timeout(self):
        for html, questions in (("greenhouse_form.html", gh_questions()), ("ashby_form.html", ashby_questions())):
            with self.subTest(html=html):
                self.html = html
                self.prepare(questions=questions)
                seen = self.record_timeouts()
                with mock.patch.object(runner, "ACTION_TIMEOUT_MS", 1234):
                    self.assertEqual(self.run_it(auto_submit=True), ("SUBMITTED", "auto-submitted"))
                self.assertTrue(seen)
                self.assertEqual({name for name, t in seen if t != 1234}, set(), seen)

    def test_a_field_that_cannot_be_reached_fails_fast_and_keeps_its_two_attempts(self):
        self.prepare()
        waits = []
        real = FakeLocator.fill

        def stuck(loc, value, **kw):
            if loc._one().attrs.get("id") == "first_name":
                waits.append(kw.get("timeout", 30000) / 1000)
                self.clock.sleep(waits[-1])
                raise PWTimeout("element is not stable")
            return real(loc, value, **kw)

        with mock.patch.object(FakeLocator, "fill", stuck):
            status, note = self.run_it(auto_submit=True)
        self.assertEqual(status, "NEEDS_HUMAN")
        self.assertIn("First Name", note)
        self.assertEqual(waits, [8.0, 8.0])
        self.assertEqual(self.page.submits, 0)


class ShouldStopTests(RunnerBase):
    def run_stoppable(self, should_stop, auto_submit=False):
        return runner.run_apply(self.job, self.ans, auto_submit=auto_submit, should_stop=should_stop,
                                on_event=lambda lvl, msg: self.events.append((lvl, msg)))

    def test_stop_during_the_human_wait_closes_the_browser(self):
        self.prepare()
        stop = []
        self.clock.at(50, lambda: stop.append(True))
        self.assertEqual(self.run_stoppable(lambda: bool(stop)), ("ERROR", runner.STOPPED_NOTE))
        self.assertTrue(self.pw.chromium.context.closed)
        self.assertEqual(self.page.submits, 0)
        self.assertLess(self.clock.now, runner.HUMAN_WAIT_S)
        self.assertIn(("warn", runner.STOPPED_NOTE), self.events)

    def test_stop_set_before_the_run_never_opens_a_browser(self):
        self.prepare()
        self.assertEqual(self.run_stoppable(lambda: True, auto_submit=True), ("ERROR", runner.STOPPED_NOTE))
        self.assertIsNone(self.pw.chromium.context)

    def test_stop_while_a_captcha_page_waits_for_the_human(self):
        self.prepare()
        self.page.reveal("captcha-frame")
        stop = []
        self.clock.at(30, lambda: stop.append(True))
        self.assertEqual(self.run_stoppable(lambda: bool(stop))[0], "ERROR")
        self.assertTrue(self.pw.chromium.context.closed)
        self.assertEqual(self.page.by_id("first_name").value, "")

    def test_stop_after_our_submit_click_is_unconfirmed_never_an_error(self):
        self.prepare(outcome="errors")
        status, note = self.run_stoppable(lambda: self.page.submits > 0, auto_submit=True)
        self.assertEqual(status, "UNCONFIRMED")
        self.assertIn("watchdog", note)
        self.assertEqual(self.page.submits, 1)
        self.assertTrue(self.pw.chromium.context.closed)

    def test_a_flag_that_never_fires_changes_nothing(self):
        self.prepare()
        self.assertEqual(self.run_stoppable(lambda: False, auto_submit=True), ("SUBMITTED", "auto-submitted"))


class _StubPage:
    def wait_for_timeout(self, ms):
        pass

    def locator(self, sel):
        return mock.Mock(count=lambda: 0)


class UnverifiedFillTests(unittest.TestCase):
    FILLS = [Fill("Authorized?", "bool", "q1", True, required=True), Fill("Name", "text", "q2", "Test User", required=True)]

    def run_fill_all(self, notes, strict):
        events = []
        with mock.patch.object(runner, "fill_one", side_effect=notes):
            failed = runner._fill_all(_StubPage(), self.FILLS, lambda lvl, msg: events.append((lvl, msg)), strict=strict)
        return failed, events

    def test_unverified_blocks_a_run_that_may_submit(self):
        failed, events = self.run_fill_all(["unverified", ""], strict=True)
        self.assertEqual(failed, ["Authorized? (could not confirm the value)"])
        self.assertTrue(any("unverified" in msg for _, msg in events))

    def test_unverified_is_only_a_note_when_a_human_clicks_submit(self):
        failed, _ = self.run_fill_all(["unverified", ""], strict=False)
        self.assertEqual(failed, [])

    def test_each_field_reports_its_outcome(self):
        results = {}
        with mock.patch.object(runner, "fill_one", side_effect=["unverified", RuntimeError("no such control"), RuntimeError("no such control")]):
            runner._fill_all(_StubPage(), self.FILLS, lambda *a: None, results=results)
        self.assertEqual(results, {"q1": "unverified", "q2": "failed"})
        with mock.patch.object(runner, "fill_one", return_value=""):
            runner._fill_all(_StubPage(), self.FILLS, lambda *a: None, results=results)
        self.assertEqual(results, {"q1": "ok", "q2": "ok"})

    def test_verified_fills_pass_when_strict(self):
        failed, _ = self.run_fill_all(["", ""], strict=True)
        self.assertEqual(failed, [])

    def test_unverified_fill_is_not_retried(self):
        with mock.patch.object(runner, "fill_one", side_effect=["unverified", ""]) as m:
            runner._fill_all(_StubPage(), self.FILLS, lambda *a: None, strict=True)
        self.assertEqual(m.call_count, 2)


if __name__ == "__main__":
    unittest.main()
