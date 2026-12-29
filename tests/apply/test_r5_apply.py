"""Confirmation review 4 (signed-in sites), the applier's findings as permanent tests: apply/generic.py and apply/siteflows.py on
the r5_*.html fixtures (sanitised copies of the review's pages) and some signed_safe_*.html ones. The lead's decisions of
2026-12-29 (docs/SESSIONS.md, "Decisions made while fixing confirmation review 4"):

N-1 / D3 a code or verification control ("Send OTP", "Resend code") is never pressed: NEEDS_HUMAN [code] for this job, no site
pause, no marker; the final control is an allow-list without code words. N-2 / D1 practice and review press nothing of the form
(a plain Continue may send it). D2 Auto writes the marker before every step press too; a stop for a question after one says
the step was sent. N-3 / D4 a one-click press that only opened a form and sent nothing keeps the question (NEEDS_HUMAN) and
says so ("nothing_sent"). N-5 / D5 an email and phone step is an application step; a sign-in box needs sign-in words. N-7 / D7
a sign-in box after a press that sent nothing: signed out and "nothing_sent". N-11 a page on a vendor jobwatch fills:
Result.external. N-13 "Applied" only on the job's own control or status. D8 the host: sign-in wording.

The fake tests always run; the real-browser ones need JOBWATCH_BROWSER=1 (pages on 127.0.0.1, every other request aborted
inside the browser)."""
from __future__ import annotations

import contextlib
import functools
import http.server
import os
import threading
import types
import unittest
from unittest import mock

from jobwatch import counts, engine, sessions
from jobwatch.apply import generic, runner, siteflows
from tests.apply._common import HomeTestCase
from tests.apply.fakes import HTML_DIR
from tests.apply.test_browser import ENABLED
from tests.apply.test_generic_scan import JOB, FakeCase, GenericFake
from tests.apply.test_signed_safe_apply import ACME, SITE, FakeFlows, _job, _Pages
from tests.apply.test_siteflows import IC_JOB, IC_SITE, SiteFake

GREENHOUSE = "https://boards.greenhouse.io/acme/jobs/1234567"
FINALS = ("Submit", "Submit application", "Send application", "Apply", "Apply now", "Finish application",
          "Complete application", "Review and submit", "Continue and submit", "Proceed to submit my application",
          "Next: submit application", "Save and submit", "Apply for this job")
NOT_FINALS = ("Send OTP", "Send code", "Submit code", "Verify and submit", "Get code", "Resend", "Send", "Continue to apply",
              "Next", "Continue", "Save and continue")


def _apply(case, *, auto=True, practice=False, on_record=None, should_stop=None, answers=None):
    return generic.apply_page(case.page, JOB, answers or case.answers(), auto_submit=auto, practice=practice,
                              on_event=case.on_event, on_record=on_record or case.on_record, should_stop=should_stop)


# --------------------------------------------------------------------------------------- N-1, D3: codes and verification
class Verification(FakeCase):
    def test_a_send_otp_button_is_never_pressed_and_holds_only_this_job(self):
        self.fake("r5_otp_in_form.html")
        got = _apply(self, answers=self.answers(phone="+1 555 0100"))
        self.assertEqual(got, ("NEEDS_HUMAN", generic.VERIFY_NOTE.format(button="Send OTP")))
        self.assertEqual((self.page.clicks, self.page.submits, self.kinds()), ([], 0, ["answers"]))
        self.assertEqual(self.page.by_id("phone").value, "+1 555 0100")       # filled, never sent
        self.assertEqual(siteflows._result(*got, SITE), (got[0], got[1], "", False, False))     # no site pause
        for practice in (True, False):
            self.records.clear()
            self.fake("r5_otp_in_form.html")
            self.assertEqual(_apply(self, auto=False, practice=practice)[0], "FILLED")
            self.assertEqual((self.page.clicks, "submitting" in self.kinds()), ([], False))

    def test_the_final_control_is_an_allow_list_without_code_words(self):
        for text in FINALS + NOT_FINALS:
            self.fake("signed_safe_step_submit.html")
            self.page.by_id("go").children = [text]
            self.assertEqual(generic._final_button(self.page.locator("body"))[1], text if text in FINALS else "", text)
        for text in ("Send OTP", "Get code", "Verify phone"):
            self.fake("signed_safe_step_submit.html")
            self.page.by_id("go").children = [text]
            self.assertEqual(generic._step_button(self.page.locator("body")), (None, ""), text)

    def test_the_words_of_a_code_or_verification_control(self):
        for text in ("Send OTP", "Send code", "Get code", "Resend", "Resend code", "Verify phone", "Verify email",
                     "Verify mobile number", "Request code", "Text me", "Call me", "Send me a code", "Send verification code",
                     "Verify", "Get a new code"):
            self.assertTrue(generic._VERIFY_RE.search(text), text)
        for text in ("Next", "Continue", "Submit application", "Apply now", "Code of conduct", "Privacy policy",
                     "Save and continue", "Upload resume"):
            self.assertFalse(generic._VERIFY_RE.search(text), text)

    def test_a_code_note_after_a_press_never_pauses_the_site(self):
        note = generic.PRESSED_THEN_NOTE.format(what=generic.VERIFY_NOTE.format(button="Send OTP")[len("missing: "):])
        self.fake("generic_one_click.html")
        page = self.page
        with mock.patch.object(generic, "one_click", lambda *a, **kw: ("UNCONFIRMED", note)):
            got = siteflows._press(page, {"n": 0}, JOB, {}, submit=True, practice=False, on_event=self.on_event, on_record=None,
                                   should_stop=None, site=SITE, expected=page.url, flow=siteflows.GENERIC, own=set(), title="")
        self.assertEqual((got.status, got.pause), ("UNCONFIRMED", False))
        kept = generic._kept(generic.VERIFY_NOTE.format(button="Get code"))
        self.assertFalse(siteflows._result("NEEDS_HUMAN", kept, SITE).pause)
        self.assertTrue(siteflows._result("NEEDS_HUMAN", generic.CODE_NOTE, SITE).pause)        # a site's code check still does


# ---------------------------------------------------------------------------------------------- N-2, D1, D2: the steps
class Steps(FakeCase):
    def test_practice_and_review_never_press_a_plain_continue_or_next(self):
        for text in ("Continue", "Next", "Save and continue"):
            for practice, note in ((True, engine.PRACTICE_NOTE), (False, generic.FIRST_PAGE_NOTE)):
                with self.subTest(text=text, practice=practice):
                    self.records.clear()
                    self.fake("signed_safe_step_submit.html")
                    self.page.by_id("go").children = [text]
                    self.assertEqual(_apply(self, auto=False, practice=practice), ("FILLED", note))
                    self.assertEqual((self.page.clicks, self.page.submits, "submitting" in self.kinds()), ([], 0, False))

    def test_auto_writes_the_marker_before_a_step_that_sends(self):
        self.fake("signed_safe_step_submit.html")
        self.page.by_id("go").children = ["Continue"]
        self.assertEqual(_apply(self), ("UNCONFIRMED", generic.STEP_SENT_NOTE.format(button="Continue")))
        self.assertEqual([(k, c) for k, _s, c in self.records], [("submitting", []), ("answers", ["go"])])

    def test_a_refused_marker_presses_no_step(self):
        for refuse_at, clicks, note in ((1, [], generic.STEP_MARKER_NOTE.format(button="Next")),
                                        (2, ["next-1"], generic._kept(generic.STEP_MARKER_NOTE.format(button="Continue")))):
            marks = []

            def on_record(kind, data, refuse_at=refuse_at):
                self.on_record(kind, data)
                if kind == "submitting":
                    marks.append(1)
                    if len(marks) == refuse_at:
                        raise RuntimeError("Submit is not allowed for this run")
            self.records.clear()
            self.fake("generic_wizard.html")
            self.assertEqual(_apply(self, on_record=on_record), ("NEEDS_HUMAN", note))
            self.assertEqual((self.page.clicks, self.page.submits), (clicks, 0))

    def test_a_question_after_a_step_that_sent_nothing_says_nothing_was_sent(self):
        # review 5, F-3 (2026-12-29): the page only re-rendered on Next and no form request went out since the marker
        self.page = _RendersOnNext("r5_contact_step.html", self.clock)
        status, note = _apply(self, answers=self.answers(first_name=""))
        self.assertEqual(status, "NEEDS_HUMAN")
        self.assertTrue(note.startswith("missing: First name [") and generic.STEP_KEPT not in note, note)
        self.assertEqual((self.page.clicks, self.kinds()), (["next-1"], ["submitting", "answers", "nothing_sent"]))

    def test_a_question_after_a_step_that_sent_a_request_says_the_step_was_sent(self):
        self.page = _RendersOnNext("r5_contact_step.html", self.clock)
        real = self.page._click

        def click(n):
            if n.attrs.get("id") == "next-1":
                self.page.emit("request", types.SimpleNamespace(method="POST", url=self.page.url, resource_type="fetch"))
            return real(n)
        self.page._click = click
        status, note = _apply(self, answers=self.answers(first_name=""))
        self.assertTrue(note.startswith("missing: First name (" + generic.STEP_KEPT + ") ["), note)
        self.assertEqual((self.page.clicks, self.kinds()), (["next-1"], ["submitting", "answers"]))

    def test_a_stop_after_a_step_may_have_sent(self):
        self.fake("generic_wizard.html")
        got = _apply(self, should_stop=lambda: "next-1" in self.page.clicks)
        self.assertEqual(got, ("UNCONFIRMED", generic.STEP_STOPPED_NOTE))


# ------------------------------------------------------------------------------------------------- N-5, D5: sign-in boxes
class _RendersOnNext(GenericFake):
    """r5_contact_step.html: step 2 is not on the page until Next renders it (its <template>), as on the review's page."""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        tpl = self.by_id("step-2-tpl")
        tpl.parent.children.remove(tpl)
        self.step2 = next(c for c in tpl.children if not isinstance(c, str))

    def _click(self, n):
        if n.attrs.get("id") == "next-1":
            self.clicks.append("next-1")
            form = self.by_id("application-form")
            form.children = [c for c in form.children if isinstance(c, str) or c.attrs.get("id") != "step-1"] + [self.step2]
            self.step2.parent = form
            return
        return super()._click(n)


class ContactStep(FakeCase):
    def fake(self, html, outcome=None):
        self.page = _RendersOnNext(html, self.clock, outcome)
        return self.page

    def test_an_email_and_phone_step_with_next_is_an_application_step(self):
        self.fake("r5_contact_step.html")
        self.assertEqual(_apply(self), ("SUBMITTED", generic.SENT_NOTE))
        self.assertEqual((self.page.clicks, self.page.submits), (["next-1", "submit-app"], 1))
        self.assertEqual(self.kinds(), ["submitting", "answers", "submitting", "confirmation"])

    def test_the_same_box_with_sign_in_words_is_a_sign_in_box_and_nothing_is_typed(self):
        for words in ("Sign in to continue.", "Sign in: we send you a one-time code.", "Enter your account email."):
            with self.subTest(words=words):
                self.records.clear()
                self.fake("r5_contact_step.html")
                self.page.by_id("intro").children = [words]
                self.assertEqual(_apply(self), ("NEEDS_HUMAN", generic.SIGNED_OUT_NOTE.format(host="local")))
                self.assertEqual((self.page.by_id("email").value, self.page.clicks, self.kinds()), ("", [], []))

    def test_the_same_box_that_only_speaks_of_a_code_is_the_owner_s_verification_step(self):
        # review 5, F-5 (2026-12-29): no sign-in word, so the site is not signed out; nothing is typed or pressed either
        self.fake("r5_contact_step.html")
        self.page.by_id("intro").children = ["We send you a one-time code."]
        self.assertEqual(_apply(self), ("NEEDS_HUMAN", generic.VERIFY_NOTE.format(button="Next")))
        self.assertEqual((self.page.by_id("email").value, self.page.clicks, self.kinds()), ("", [], []))


# ----------------------------------------------------------------------------------- N-3, N-7, D4, D7: what a press sent
class WhatThePressSent(FakeFlows):
    def test_a_press_that_only_opened_a_form_keeps_the_question_for_you(self):
        self.open("r5_oc_question.html", ACME + "/jobs/9002-backend-engineer")
        got = self.go()
        self.assertEqual(got.status, "NEEDS_HUMAN")
        self.assertTrue(got.note.startswith("missing: Why do you want to work at Acme Corp?"), got.note)
        self.assertEqual((self.page.clicks, self.page.submits, self.value("first_name")), (["open-apply"], 0, ""))
        self.assertEqual(self.kinds(), ["submitting", "answers", "nothing_sent"])
        self.assertNotEqual(counts.bucket_of({"status": got.status, "note": got.note}), "sent_unconfirmed")

    def test_a_press_that_only_opened_a_form_that_jobwatch_then_submits(self):
        self.open("r5_oc_question.html", ACME + "/jobs/9002-backend-engineer")
        form = self.page.by_id("application-form")
        form.children = [c for c in form.children if isinstance(c, str) or "why" not in (c.attrs.get("id"), c.attrs.get("for"))]
        status, _note, *_ = self.go()
        self.assertEqual((status, self.page.submits, self.kinds()), ("SUBMITTED", 1, ["submitting", "answers", "submitting",
                                                                                     "confirmation"]))

    def test_a_sign_in_box_after_a_press_that_sent_nothing_is_a_resumable_park(self):
        self.open("signed_safe_otp_modal.html", ACME + "/jobs/6001-backend-engineer")
        self.assertEqual(self.go(), ("NEEDS_HUMAN", sessions.signed_out_note(SITE), "", False, True))
        self.assertEqual((self.value("em"), self.kinds()), ("", ["submitting", "nothing_sent"]))


class _GoesTo(SiteFake):
    """Pressing #own-apply takes the page to `there` (a GET: nothing is sent)."""
    there = ""

    def _click(self, n):
        if n.attrs.get("id") == "own-apply":
            self.clicks.append("own-apply")
            self.url = self.there
            self.emit("framenavigated", types.SimpleNamespace(url=self.there, parent_frame=None))
            return
        return super()._click(n)


# ----------------------------------------------------------------------------------------------- N-11: a vendor's posting
class VendorPages(FakeFlows):
    def test_a_job_address_that_landed_on_a_vendor_posting_goes_to_the_apply_queue(self):
        self.open("generic_one_page.html", GREENHOUSE)
        got = self.go(job=_job(ACME + "/jobs/1001-software-engineer"))
        self.assertEqual(got, ("SKIPPED", siteflows.LANDED_NOTE.format(host="boards.greenhouse.io"), GREENHOUSE, False, False))
        self.assertEqual((self.page.clicks, self.kinds(), self.value("first_name")), ([], [], ""))

    def test_an_apply_link_that_lands_on_a_vendor_posting_goes_to_the_apply_queue(self):
        self.open("siteflows_icims_tenant_synthetic.html", IC_JOB, {IC_JOB + "?mode=apply": ("generic_one_page.html", GREENHOUSE)})
        got = self.go(IC_SITE, job=_job(IC_JOB))
        self.assertEqual(got, ("SKIPPED", siteflows.LANDED_NOTE.format(host="boards.greenhouse.io"), GREENHOUSE, False, False))
        self.assertEqual((self.page.submits, self.value("first_name")), (0, ""))

    def test_an_apply_press_that_leads_to_a_vendor_posting_sent_nothing(self):
        self.page = _GoesTo("signed_safe_moving_apply.html", self.clock, ACME + "/jobs/9001-backend-engineer")
        self.page.there = GREENHOUSE
        got = self.go()
        self.assertEqual(got, ("SKIPPED", siteflows.EXTERNAL_NOTE.format(host="boards.greenhouse.io"), GREENHOUSE, False, False))
        self.assertEqual(self.kinds(), ["submitting", "nothing_sent"])

    def test_an_apply_press_that_leads_to_another_site_keeps_the_marker(self):
        self.page = _GoesTo("signed_safe_moving_apply.html", self.clock, ACME + "/jobs/9001-backend-engineer")
        self.page.there = "https://careers.globex.example/apply"
        got = self.go()
        self.assertEqual(got, ("NEEDS_HUMAN", runner.MOVED_NOTE.format(host="careers.globex.example"), "", False, False))
        self.assertEqual(self.kinds(), ["submitting"])

    def test_which_addresses_are_vendor_postings(self):
        self.assertEqual(siteflows.vendor_url(GREENHOUSE), GREENHOUSE)
        for url in ("http://boards.greenhouse.io/acme/jobs/1234567", "https://boards.greenhouse.io/acme", ACME + "/jobs/1",
                    "", "https://www.naukri.com/job-listings-x-123456789012"):
            self.assertEqual(siteflows.vendor_url(url), "", url)


# ---------------------------------------------------------------------------------------------- N-13: whose "Applied"
class WhoseApplied(FakeFlows):
    def test_applied_on_a_tab_a_count_a_link_or_another_entry_is_not_this_job(self):
        self.open("r5_applied_tab.html", ACME + "/jobs/9101-backend-engineer")
        self.assertEqual(self.pick(SITE).kind, "one")
        status, _note, *_ = self.go()
        self.assertEqual((status, self.page.clicks), ("SUBMITTED", ["quick-apply"]))

    def test_the_job_s_own_applied_control_still_skips(self):
        self.open("r5_applied_tab.html", ACME + "/jobs/9101-backend-engineer")
        self.page.by_id("quick-apply").children = ["Applied"]
        self.assertEqual(self.go(), ("SKIPPED", siteflows.APPLIED_NOTE.format(label="acme.example"), "", False, False))
        self.assertEqual(self.page.clicks, [])


# --------------------------------------------------------------------------------------------------- D8: the host: words
class Words(unittest.TestCase):
    def test_a_host_site_s_sign_in_need_is_not_claimed(self):
        self.assertEqual(siteflows.sign_in_hint("host:jobs.example.com"),
                         "jobwatch opens jobs.example.com in its own window; sign in there if it asks you to")
        for key in ("naukri", "linkedin", "host:acme.wd5.myworkdayjobs.com", IC_SITE, ""):
            self.assertEqual(siteflows.sign_in_hint(key), "", key)


# --------------------------------------------------------------------------------------------------- the real browser
class _R5Pages(_Pages):
    routes: dict = {}
    redirects: dict = {}
    gets: list = []
    posts: list = []


@unittest.skipUnless(ENABLED, "set JOBWATCH_BROWSER=1 and install playwright to run real-browser tests")
class BrowserBase(HomeTestCase):
    """The local page server, the isolated browser and the helpers of the real-browser tests (no tests of its own)."""
    ROUTES = {"/apply/otp": "r5_otp_in_form.html", "/apply/contact": "r5_contact_step.html", "/step": "signed_safe_step_submit.html",
              "/jobs/9002-backend-engineer": "r5_oc_question.html", "/jobs/9101-backend-engineer": "r5_applied_tab.html",
              "/jobs/6001-backend-engineer": "signed_safe_otp_modal.html"}

    @classmethod
    def setUpClass(cls):
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(_R5Pages, directory=str(HTML_DIR)))
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        super().setUp()
        _R5Pages.routes = dict(self.ROUTES)
        _R5Pages.gets.clear()
        _R5Pages.posts.clear()
        self.events, self.records = [], []
        for p in (mock.patch.object(runner, "SUBMIT_WAIT_S", 4), mock.patch.object(runner, "POLL_S", 0.3),
                  mock.patch.object(runner, "ACTION_TIMEOUT_MS", 3000), mock.patch.object(generic, "SETTLE_MS", 300)):
            p.start()
            self.addCleanup(p.stop)

    def url(self, path):
        return f"http://127.0.0.1:{self.server.server_address[1]}{path}"

    @contextlib.contextmanager
    def opener(self, profile_dir):
        if getattr(self, "pw", None) is None:
            from playwright.sync_api import sync_playwright
            self.pw = sync_playwright().start()
            self.addCleanup(self.pw.stop)
            self.addCleanup(setattr, self, "pw", None)
        own = os.environ.get("JOBWATCH_CHROMIUM", "").strip()
        kw = {"executable_path": own} if own and os.path.isfile(own) else {"channel": "chrome"}
        ctx = self.pw.chromium.launch_persistent_context(
            str(profile_dir), headless=True,
            args=["--no-proxy-server", "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1, EXCLUDE localhost"], **kw)
        ctx.route("**/*", lambda route: route.continue_() if runner._hostname(route.request.url) in ("127.0.0.1", "localhost")
                  else route.abort("namenotresolved"))
        try:
            yield ctx
        finally:
            ctx.close()

    def open(self, path):
        _R5Pages.posts.clear()
        self.records.clear()
        self.opened = getattr(self, "opened", 0) + 1
        cm = self.opener(self.home / f"profile{self.opened}")
        ctx = cm.__enter__()
        self.addCleanup(cm.__exit__, None, None, None)
        self.page = ctx.new_page()
        self.page.goto(self.url(path), wait_until="domcontentloaded")
        self.page.wait_for_timeout(200)
        return self.page

    def on_event(self, level, msg):
        self.events.append((level, msg))

    def on_record(self, kind, data):
        if kind != "opened":
            self.records.append((kind, len(_R5Pages.posts)))

    def kinds(self):
        return [k for k, _n in self.records]

    def posted(self):
        self.page.wait_for_timeout(300)
        return [p for _h, p, _b in _R5Pages.posts]

    def apply(self, path, *, auto=True, practice=False, setup=None):
        page = self.open(path)
        if setup:
            page.evaluate(setup)
        return generic.apply_page(page, JOB, self.answers(), auto_submit=auto, practice=practice, on_event=self.on_event,
                                  on_record=self.on_record, should_stop=None)

    def flow(self, path):
        page = self.open(path)
        return siteflows.run(page, _job(page.url), self.answers(), site=SITE, auto_submit=True, on_event=self.on_event,
                             on_record=self.on_record, should_stop=None)


class Browser(BrowserBase):
    def test_n1_a_send_otp_or_resend_code_control_is_never_pressed(self):
        self.assertEqual(self.apply("/apply/otp"), ("NEEDS_HUMAN", generic.VERIFY_NOTE.format(button="Send OTP")))
        self.assertEqual((self.posted(), self.kinds()), ([], ["answers"]))
        got = self.apply("/apply/otp", setup="() => { document.getElementById('otp').remove(); "
                                              "document.getElementById('resend').hidden = false; }")
        self.assertEqual(got, ("NEEDS_HUMAN", generic.VERIFY_NOTE.format(button="Resend code")))
        self.assertEqual(self.posted(), [])
        for practice in (True, False):
            self.assertEqual(self.apply("/apply/otp", auto=False, practice=practice)[0], "FILLED")
            self.assertEqual((self.posted(), "submitting" in self.kinds()), ([], False))

    def test_n2_a_plain_continue_or_next_that_sends_is_never_pressed_in_practice_or_review(self):
        for text in ("Continue", "Next", "Save and continue"):
            set_text = "() => { document.getElementById('go').textContent = %r; }" % text
            for mode in ("practice", "review", "auto"):
                with self.subTest(text=text, mode=mode):
                    status, note = self.apply("/step", auto=mode == "auto", practice=mode == "practice", setup=set_text)
                    if mode == "auto":
                        self.assertEqual((status, note), ("UNCONFIRMED", generic.STEP_SENT_NOTE.format(button=text)))
                        self.assertEqual(self.posted(), ["/__apply"])
                        self.assertEqual(self.records[0], ("submitting", 0))          # the marker before the press
                    else:
                        self.assertEqual(status, "FILLED")
                        self.assertEqual((self.posted(), "submitting" in self.kinds()), ([], False))

    def test_n3_a_press_that_only_opened_a_form_keeps_the_question(self):
        got = self.flow("/jobs/9002-backend-engineer")
        self.assertEqual(got.status, "NEEDS_HUMAN")
        self.assertTrue(got.note.startswith("missing: Why do you want to work at Acme Corp?"), got.note)
        self.assertEqual((self.posted(), self.kinds()), ([], ["submitting", "answers", "nothing_sent"]))

    def test_n5_an_email_and_phone_step_is_an_application_step(self):
        self.assertEqual(self.apply("/apply/contact"), ("SUBMITTED", generic.SENT_NOTE))
        self.assertEqual(self.posted(), ["/__api/apply"])
        self.assertEqual(self.kinds(), ["submitting", "answers", "submitting", "confirmation"])
        got = self.apply("/apply/contact", setup="() => { document.getElementById('intro').textContent = "
                                                  "'Sign in to continue: we email you a one-time code.'; }")
        self.assertEqual(got, ("NEEDS_HUMAN", generic.SIGNED_OUT_NOTE.format(host="127.0.0.1")))
        self.assertEqual((self.page.input_value("#email"), self.posted(), self.kinds()), ("", [], []))

    def test_n7_a_sign_in_box_after_a_press_that_sent_nothing_is_a_resumable_park(self):
        got = self.flow("/jobs/6001-backend-engineer")
        self.assertEqual((got.status, got.signed_out), ("NEEDS_HUMAN", True))
        self.assertEqual((self.page.input_value("#em"), self.posted(), self.kinds()), ("", [], ["submitting", "nothing_sent"]))

    def test_n13_applied_elsewhere_on_the_page_is_not_this_job(self):
        got = self.flow("/jobs/9101-backend-engineer")
        self.assertEqual(got.status, "SUBMITTED")
        self.assertEqual(self.posted(), ["/__api/quick-apply"])


if __name__ == "__main__":
    unittest.main()
