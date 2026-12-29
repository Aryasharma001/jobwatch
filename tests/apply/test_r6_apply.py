"""Confirmation review 5 (signed-in sites), the applier's findings as permanent tests: apply/generic.py and apply/siteflows.py on
the r6_*.html fixtures (sanitised copies of the review's pages). The decisions of 2026-12-29 (docs/SESSIONS.md, "Decisions made
while fixing confirmation review 5"):

F-1, F-5, F-6 a box that asks only for a phone, an email or a code and speaks of sending a code or confirming the number is the
owner's verification step whatever its button says: VERIFY_NOTE, nothing typed or pressed, never signed out, never paused,
"nothing_sent" after a press that sent nothing. F-7 the verification words need a code noun, or verify / confirm applied to a
phone, number, email or code. F-3 a stop for a question after a step, with no form request since the first marker, sent
nothing. F-4 a POST while the form opens keeps the job possibly sent (a known limit). F-11 practice, review and a hand-over stop
at Workday's start page. F-8 the marker of a press other than Submit says so. Workday's myworkdaysite.com tenants are Workday's.

The fake tests always run; the real-browser ones need JOBWATCH_BROWSER=1 (pages on 127.0.0.1, every other request aborted
inside the browser)."""
from __future__ import annotations

import types
import unittest

from jobwatch import engine, sessions
from jobwatch.apply import generic, runner, siteflows
from tests.apply.test_generic_scan import JOB, FakeCase, GenericFake
from tests.apply.test_r5_apply import BrowserBase, _apply
from tests.apply.test_signed_safe_apply import ACME, SITE, FakeFlows, _Store
from tests.apply.test_siteflows import WD_JOB, WD_SITE, Flows, SiteFake

PHONE = ACME + "/jobs/9201-backend-engineer"
STEPS = ACME + "/jobs/9202-backend-engineer"
PING = ACME + "/jobs/9203-backend-engineer"
# The review's five phone boxes (F-1 A and D, F-5 B and C, F-6 E): heading, sentence, button.
VARIANTS = {"A": ("Confirm your mobile number", "We will text you a 6-digit code to confirm your number before you apply.",
                  "Continue"),
            "B": ("Verify your mobile number", "We will send an OTP to this number.", "Continue"),
            "C": ("Verify your phone number", "Your recruiter needs a confirmed number.", "Continue"),
            "D": ("Mobile number", "We will send you a code by SMS to confirm it.", "Next"),
            "E": ("Step 2: mobile verification", "Enter your mobile number to receive a verification code.", "Next")}
FALSE_VERIFY = ("How we verify employment history", "E-Verify", "This employer participates in E-Verify",
                "Email me a link to apply later", "Get the link", "Text me updates", "Call me back about this role",
                "Verified employer", "Read our Code of Conduct", "Verify your identity", "Send link")
TRUE_VERIFY = ("Send OTP", "Send code", "Get code", "Resend", "Resend code", "Verify phone", "Verify email", "Verify mobile number",
               "Request code", "Text me", "Call me", "Send me a code", "Send verification code", "Verify", "Get a new code",
               "Send 6-digit code", "Send SMS", "Confirm number", "Confirm your mobile number", "Validate mobile",
               "Resend confirmation email", "Generate OTP", "Text me a code", "Enter code", "Phone verification")
FINALS = ("Submit", "Submit application", "Apply", "Apply now", "Apply for this job")


def _variant(page, k):
    head, words, button = VARIANTS[k]
    page.by_id("head").children, page.by_id("words").children, page.by_id("go").children = [head], [words], [button]


class _Sends(GenericFake):
    """Pressing a control whose id is in `sends` also sends a form request (to `to`, default the page's own address)."""
    sends: tuple = ()
    to = ""

    def _click(self, n):
        if n.attrs.get("id") in self.sends:
            self.emit("request", types.SimpleNamespace(method="POST", url=self.to or self.url, resource_type="fetch"))
        return super()._click(n)


class _SendsOnFill(GenericFake):
    """The page sends a form request (an autosave) when the email field gets a value."""

    def _on_input(self, n):
        super()._on_input(n)
        if n.attrs.get("id") == "email":
            self.emit("request", types.SimpleNamespace(method="POST", url=self.url, resource_type="fetch"))


def _site(cls, html, clock, url, **attrs):
    """A SiteFake (siteflows' page stand-in) that is also `cls`: siteflows' scripts and the fixture's behaviour."""
    return type("_Page", (cls, SiteFake), dict(attrs))(html, clock, url)


# ------------------------------------------------------------------------------- F-1, F-5, F-6: what the step asks
class VerificationStep(FakeFlows):
    def test_a_phone_box_after_apply_is_the_owner_s_whatever_its_button_says(self):
        for k, (_head, _words, button) in VARIANTS.items():
            with self.subTest(variant=k):
                self.records.clear()
                self.open("r6_phone_step.html", PHONE)
                _variant(self.page, k)
                got = self.go()
                self.assertEqual(got, ("NEEDS_HUMAN", generic.VERIFY_NOTE.format(button=button), "", False, False))
                self.assertEqual((self.value("mobile"), self.page.clicks, self.page.submits), ("", ["open-apply"], 0))
                self.assertEqual(self.kinds(), ["submitting", "nothing_sent"])      # no cap place, no probe, no sign-out

    def test_after_a_request_it_stays_possibly_sent_and_never_pauses_the_site(self):
        self.page = _site(_Sends, "r6_phone_step.html", self.clock, PHONE, sends=("open-apply",))
        _variant(self.page, "E")
        got = self.go()
        self.assertEqual((got.status, got.pause, got.signed_out), ("UNCONFIRMED", False, False))
        self.assertTrue(generic.is_verify_note(got.note), got.note)
        self.assertEqual((self.value("mobile"), self.kinds()), ("", ["submitting"]))

    def test_the_box_on_the_page_itself_is_the_owner_s_in_every_mode(self):
        for practice, auto in ((True, False), (False, False), (False, True)):
            with self.subTest(practice=practice, auto=auto):
                self.records.clear()
                self.page = GenericFake("r6_phone_step.html", self.clock)
                self.page.reveal("dialog")
                self.assertEqual(_apply(self, auto=auto, practice=practice),
                                 ("NEEDS_HUMAN", generic.VERIFY_NOTE.format(button="Continue")))
                self.assertEqual((self.value("mobile"), self.page.clicks, self.kinds()), ("", [], []))

    def test_a_phone_box_after_a_step_that_sent_nothing(self):
        self.page = GenericFake("r6_step_then_phone.html", self.clock)
        self.assertEqual(_apply(self), ("NEEDS_HUMAN", generic.VERIFY_NOTE.format(button="Continue")))
        self.assertEqual((self.page.clicks, self.value("mobile")), (["next-1"], ""))
        self.assertEqual(self.kinds(), ["submitting", "answers", "nothing_sent"])
        self.records.clear()
        self.page = _Sends("r6_step_then_phone.html", self.clock)
        self.page.sends = ("next-1",)
        self.assertEqual(_apply(self), ("NEEDS_HUMAN", generic._kept(generic.VERIFY_NOTE.format(button="Continue"))))
        self.assertEqual(self.kinds(), ["submitting", "answers"])

    def test_sign_in_words_keep_the_sign_in_rules(self):
        for words in ("Sign in with your mobile number: we will text you a one-time code.",
                      "Log in to your account with a code we send by SMS."):
            with self.subTest(words=words):
                self.records.clear()
                self.open("r6_phone_step.html", PHONE)
                self.page.by_id("words").children = [words]
                self.assertEqual(self.go(), ("NEEDS_HUMAN", sessions.signed_out_note(SITE), "", False, True))
                self.assertEqual((self.value("mobile"), self.kinds()), ("", ["submitting", "nothing_sent"]))

    def test_a_code_box_before_anything_was_pressed_is_still_the_site_s_check(self):
        self.page = GenericFake("r6_code_box.html", self.clock)
        got = _apply(self)
        self.assertEqual(got, ("NEEDS_HUMAN", generic.CODE_NOTE))
        self.assertTrue(siteflows._result(*got, SITE).pause)
        self.assertEqual((self.value("code"), self.page.clicks), ("", []))

    def test_the_shape_of_a_verification_step(self):
        shape = generic._verify_shape
        mobile = [("text", "Mobile number mobile tel")]
        self.assertTrue(shape(["Verify your phone number"], "Your recruiter needs it.", ["Continue"], mobile))
        self.assertTrue(shape([], "We will text you a code", ["Next"], [("select", "Country code"), ("text", "Mobile number")]))
        self.assertTrue(shape(["Email verification"], "Enter your email address", ["Continue"], [("text", "Email")]))
        self.assertTrue(shape([], "Enter the code we sent to your phone", ["Continue"], [("text", "Code")]))
        self.assertFalse(shape([], "Enter the code we sent to your phone", ["Continue"], [("text", "Code")], any_code=False))
        self.assertTrue(shape([], "Enter the code we sent to your phone", ["Continue"],
                              [("text", "Mobile"), ("text", "One-time code otp")], any_code=False))
        # application steps and other boxes
        self.assertFalse(shape([], "Step 1 of 2: your contact details", ["Next"], [("text", "Email"), ("text", "Phone")]))
        self.assertFalse(shape([], "We text you a code. Step 1", ["Next"], [("text", "Email"), ("text", "Phone"),
                                                                             ("text", "PIN code")]))
        self.assertFalse(shape([], "By applying you accept our Code of Conduct.", ["Next"], [("text", "Email"), ("text", "Phone")]))
        self.assertFalse(shape([], "Please confirm your email address", ["Next"], [("text", "Email"), ("text", "Confirm email")]))
        self.assertFalse(shape(["Get job alerts"], "We will text you a code", ["Subscribe"], mobile))
        self.assertFalse(shape([], "We will text you updates by SMS", ["Next"], mobile))
        self.assertFalse(shape(["Sign in"], "We will text you a one-time code", ["Continue"], mobile))
        self.assertFalse(shape([], "We will text you a code", ["Next"], mobile + [("text", "First name")]))
        self.assertFalse(shape([], "We will text you a code", ["Next"], [("textarea", "Phone")]))
        self.assertFalse(shape([], "We will text you a code", ["Next"], mobile * 4))
        self.assertFalse(shape([], "We will text you a code", ["Next"], []))


# ------------------------------------------------------------------------------------------------ F-7: the words
class VerificationWords(FakeCase):
    def test_ordinary_words_are_no_code_or_verification_control(self):
        for text in FALSE_VERIFY:
            self.assertFalse(generic._VERIFY_RE.search(text), text)
        for text in TRUE_VERIFY:
            self.assertTrue(generic._VERIFY_RE.search(text), text)

    def test_submit_and_apply_stay_final(self):
        for text in FINALS:
            self.assertFalse(generic._VERIFY_RE.search(text), text)
            self.fake("signed_safe_step_submit.html")
            self.page.by_id("go").children = [text]
            self.assertEqual(generic._final_button(self.page.locator("body"))[1], text, text)

    def test_an_ordinary_form_with_those_words_is_submitted(self):
        self.fake("r6_verify_fp.html")
        self.assertEqual(_apply(self), ("SUBMITTED", generic.SENT_NOTE))
        self.assertEqual((self.page.clicks, self.page.submits), (["submit-app"], 1))
        self.records.clear()
        self.fake("r6_verify_fp.html")
        self.assertEqual(_apply(self, auto=False), ("FILLED", generic.FILLED_NOTE))
        self.assertEqual(self.page.submits, 0)


# -------------------------------------------------------------------------------- F-3: a step that sent nothing
class StepsThatSentNothing(FakeCase):
    QUESTION = "missing: Why do you want to work at Acme Corp? ["

    def test_a_question_after_a_client_side_next_sent_nothing(self):
        self.fake("r6_spa_question.html")
        status, note = _apply(self)
        self.assertEqual(status, "NEEDS_HUMAN")
        self.assertTrue(note.startswith(self.QUESTION) and generic.STEP_KEPT not in note, note)
        self.assertEqual((self.page.clicks, self.page.submits), (["next-1"], 0))
        self.assertEqual(self.kinds(), ["submitting", "answers", "nothing_sent"])

    def test_a_question_after_a_next_that_sent_a_request_keeps_the_step(self):
        self.page = _Sends("r6_spa_question.html", self.clock)
        self.page.sends = ("next-1",)
        status, note = _apply(self)
        self.assertTrue(note.startswith("missing: Why do you want to work at Acme Corp? (" + generic.STEP_KEPT + ") ["), note)
        self.assertEqual(self.kinds(), ["submitting", "answers"])

    def test_telemetry_after_the_next_is_no_form_request(self):
        self.page = _Sends("r6_spa_question.html", self.clock)
        self.page.sends, self.page.to = ("next-1",), "https://www.google-analytics.com/g/collect"
        self.assertNotIn(generic.STEP_KEPT, _apply(self)[1])
        self.assertEqual(self.kinds(), ["submitting", "answers", "nothing_sent"])

    def test_the_site_s_own_analytics_after_the_next_is_no_form_request_either(self):
        # rounds 8 and 9 (reviews 7 N4, 8 N-E): only a telemetry-looking address that names the application may be a step
        self.page = _Sends("r6_spa_question.html", self.clock)
        self.page.sends, self.page.to = ("next-1",), "http://local/analytics/collect"
        self.assertNotIn(generic.STEP_KEPT, _apply(self)[1])
        self.assertEqual(self.kinds(), ["submitting", "answers", "nothing_sent"])

    def test_other_stops_after_a_step_still_say_the_step_was_sent(self):
        self.fake("generic_wizard.html")
        status, note = generic.apply_page(self.page, JOB, self.answers(), auto_submit=True, practice=False,
                                          on_event=self.on_event, on_record=self.on_record, should_stop=None, max_steps=1)
        self.assertEqual((status, note), ("NEEDS_HUMAN", generic._kept(generic.TOO_MANY_STEPS_NOTE.format(n=1))))
        self.assertNotIn("nothing_sent", self.kinds())


class OneClickThenSteps(FakeFlows):
    QUESTION = "missing: Why do you want to work at Acme Corp? ["

    def test_apply_then_a_client_side_next_then_a_question_sent_nothing(self):
        self.open("r6_oc_steps.html", STEPS)
        got = self.go()
        self.assertEqual(got.status, "NEEDS_HUMAN")
        self.assertTrue(got.note.startswith(self.QUESTION) and generic.STEP_KEPT not in got.note, got.note)
        self.assertEqual(self.page.clicks, ["open-apply", "next-1"])
        self.assertEqual(self.kinds(), ["submitting", "submitting", "answers", "nothing_sent"])

    def test_a_request_after_apply_keeps_the_marker(self):
        self.page = _site(_Sends, "r6_oc_steps.html", self.clock, STEPS, sends=("open-apply",))
        got = self.go()
        self.assertEqual(got.status, "UNCONFIRMED")
        self.assertTrue(got.note.startswith("Apply was pressed, so the site may have applied"), got.note)
        self.assertNotIn("nothing_sent", self.kinds())

    def test_a_request_while_the_form_was_filled_keeps_the_marker(self):
        self.page = _site(_SendsOnFill, "r6_oc_steps.html", self.clock, STEPS)
        got = self.go()
        self.assertEqual(got.status, "NEEDS_HUMAN")
        self.assertIn(generic.STEP_KEPT, got.note)
        self.assertEqual(self.kinds(), ["submitting", "submitting", "answers"])

    def test_a_request_on_next_keeps_the_marker(self):
        self.page = _site(_Sends, "r6_oc_steps.html", self.clock, STEPS, sends=("next-1",))
        got = self.go()
        self.assertEqual(got.status, "NEEDS_HUMAN")
        self.assertIn(generic.STEP_KEPT, got.note)
        self.assertNotIn("nothing_sent", self.kinds())


# ----------------------------------------------------------------------------- F-4: a POST while the form opens
class FormLoadedByAPost(FakeFlows):
    def test_a_post_right_after_apply_keeps_the_job_possibly_sent(self):
        # docs/SESSIONS.md (2026-12-29, F-4): a read cannot be told from an application sent with the stored profile
        self.page = _site(_Sends, "r6_q_ping.html", self.clock, PING, sends=("open-apply",))
        got = self.go()
        self.assertEqual(got.status, "UNCONFIRMED")
        self.assertIn("Why do you want to work at Acme Corp?", got.note)
        self.assertEqual((self.value("first_name"), self.page.submits), ("", 0))
        self.assertNotIn("nothing_sent", self.kinds())


# ---------------------------------------------------------------------------------- F-8: what the marker says
class MarkerWords(FakeFlows):
    def test_only_the_submit_marker_is_final(self):
        seen = []
        self.open("r6_oc_steps.html", STEPS)
        why = self.page.by_id("why")
        why.parent.children = [c for c in why.parent.children if isinstance(c, str) or (c.attrs.get("for") != "why" and c is not why)]
        self.on_record = lambda kind, data: seen.append(data) if kind == "submitting" else None
        self.assertEqual(self.go().status, "SUBMITTED")
        self.assertEqual([d.get("final") for d in seen], [False, False, True])
        self.assertEqual([d.get("note") for d in seen], [generic.PRESSED_CONTROL_NOTE] * 2 + [None])
        self.assertNotIn("Submit", generic.PRESSED_CONTROL_NOTE)


# --------------------------------------------------------------------------------- F-11: Workday's start page
class WorkdayStart(Flows):
    ROUTES = {WD_JOB + "/apply": "siteflows_workday_choice_synthetic.html",
              WD_JOB + "/apply/applyManually": "siteflows_workday_wizard_synthetic.html"}

    def test_practice_and_review_stop_at_the_start_page_and_press_nothing(self):
        for practice, auto, note in ((True, True, f"{engine.PRACTICE_NOTE}; {siteflows.CHOICE_YOURS_NOTE}"),
                                     (False, False, siteflows.CHOICE_YOURS_NOTE)):
            with self.subTest(practice=practice):
                self.records.clear()
                self.open("siteflows_workday_job.html", WD_JOB, self.ROUTES)
                self.assertEqual(self.flow(WD_SITE, auto=auto, practice=practice), ("FILLED", note, "", False, False))
                self.assertEqual((self.page.clicks, self.page.goto_calls, self.kinds()), ([], [WD_JOB + "/apply"], []))

    def test_a_handed_over_tenant_stops_there_too(self):
        store = _Store()
        siteflows.probe_result(store, WD_SITE, "UNCONFIRMED")
        self.open("siteflows_workday_job.html", WD_JOB, self.ROUTES)
        got = siteflows.run(self.page, dict(JOB, url=WD_JOB, apply_url=""), self.answers(), site=WD_SITE, auto_submit=True,
                            on_event=self.on_event, on_record=self.on_record, store=store)
        self.assertEqual(got, ("FILLED", siteflows.HANDOVER_NOTE.format(label="acme.wd5.myworkdayjobs.com"), "", False, False))
        self.assertEqual(self.page.clicks, [])

    def test_auto_still_chooses_apply_manually(self):
        self.open("siteflows_workday_job.html", WD_JOB, self.ROUTES)
        self.assertEqual(self.flow(WD_SITE)[0], "SUBMITTED")
        self.assertEqual(self.page.clicks[0], "Apply Manually")

    def test_myworkdaysite_tenants_are_workday_s(self):
        site = "host:acme.wd3.myworkdaysite.com"
        self.assertEqual(siteflows.flow_for(site).key, "workday")
        self.assertEqual(siteflows.signed_out_note(site), siteflows.TENANT_SIGNIN_NOTE.format(host="acme.wd3.myworkdaysite.com"))
        for other in ("host:myworkdaysite.com.evil.example", "host:acme.myworkdaysite.co"):
            self.assertIs(siteflows.flow_for(other), siteflows.GENERIC, other)


# --------------------------------------------------------------------------------------------------- the real browser
class Browser(BrowserBase):
    ROUTES = {"/jobs/9201-backend-engineer": "r6_phone_step.html", "/jobs/9202-backend-engineer": "r6_oc_steps.html",
              "/jobs/9203-backend-engineer": "r6_q_ping.html", "/apply/question": "r6_spa_question.html",
              "/apply/phone": "r6_step_then_phone.html", "/apply/fp": "r6_verify_fp.html", "/apply/code": "r6_code_box.html"}

    def flow_with(self, path, setup=None):
        page = self.open(path)
        if setup:
            page.evaluate(setup)
        return siteflows.run(page, dict(JOB, url=page.url, apply_url="", title="Backend Engineer"), self.answers(), site=SITE,
                             auto_submit=True, on_event=self.on_event, on_record=self.on_record, should_stop=None)

    def test_f1_f5_f6_phone_boxes_after_apply_are_the_owner_s(self):
        for k, (head, words, button) in VARIANTS.items():
            with self.subTest(variant=k):
                setup = ("() => { document.getElementById('head').textContent = %r; document.getElementById('words').textContent"
                         " = %r; document.getElementById('go').textContent = %r; }" % (head, words, button))
                got = self.flow_with("/jobs/9201-backend-engineer", setup)
                self.assertEqual(got, ("NEEDS_HUMAN", generic.VERIFY_NOTE.format(button=button), "", False, False))
                self.assertEqual((self.page.input_value("#mobile"), self.posted(), self.kinds()),
                                 ("", [], ["submitting", "nothing_sent"]))

    def test_f1_a_phone_box_after_a_client_side_step(self):
        self.assertEqual(self.apply("/apply/phone"), ("NEEDS_HUMAN", generic.VERIFY_NOTE.format(button="Continue")))
        self.assertEqual((self.page.input_value("#mobile"), self.posted(), self.kinds()),
                         ("", [], ["submitting", "answers", "nothing_sent"]))

    def test_f3_a_client_side_next_then_a_question_sent_nothing(self):
        status, note = self.apply("/apply/question")
        self.assertTrue(note.startswith("missing: Why do you want to work at Acme Corp? [") and status == "NEEDS_HUMAN", note)
        self.assertEqual((self.posted(), self.kinds()), ([], ["submitting", "answers", "nothing_sent"]))
        status, note = self.apply("/apply/question", setup="() => { window.sendOnNext = true; }")
        self.assertIn(generic.STEP_KEPT, note)
        self.assertEqual((self.posted(), self.kinds()), (["/__api/step"], ["submitting", "answers"]))

    def test_f3_apply_then_a_client_side_next_then_a_question(self):
        got = self.flow_with("/jobs/9202-backend-engineer")
        self.assertEqual(got.status, "NEEDS_HUMAN")
        self.assertNotIn(generic.STEP_KEPT, got.note)
        self.assertEqual((self.posted(), self.kinds()), ([], ["submitting", "submitting", "answers", "nothing_sent"]))

    def test_f4_a_post_while_the_form_opens_stays_possibly_sent(self):
        got = self.flow_with("/jobs/9203-backend-engineer")
        self.assertEqual(got.status, "UNCONFIRMED")
        self.assertEqual(self.posted(), ["/graphql"])
        self.assertNotIn("nothing_sent", self.kinds())

    def test_f7_verify_words_in_an_ordinary_form(self):
        self.assertEqual(self.apply("/apply/fp"), ("SUBMITTED", generic.SENT_NOTE))
        self.assertEqual(self.posted(), ["/__api/apply"])

    def test_a_code_box_before_anything_was_pressed(self):
        self.assertEqual(self.apply("/apply/code"), ("NEEDS_HUMAN", generic.CODE_NOTE))
        self.assertEqual(self.posted(), [])


if __name__ == "__main__":
    unittest.main()
