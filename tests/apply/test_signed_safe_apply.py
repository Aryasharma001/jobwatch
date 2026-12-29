"""Safety review 3 (signed-in sites), the applier's findings as permanent tests: apply/siteflows.py and apply/generic.py on the
signed_safe_*.html fixtures (sanitised copies of the review's pages plus four new ones).

P0-1 a page that moved to another host is never read, filled or pressed; P0-2 a redirect to another job of the site is never
applied to and its details never reach check_job; P0-3 a button that says submit is the final control (never pressed in
practice or review, the marker before it in Auto); P0-4 another job's Apply is never pressed (no merging by words, "Applied"
on the job's own control is SKIPPED, a shared company number is no job id, a logo h1 makes no top bar the job's); P1-2 an
email-first, one-time-code or create-account box is signed out and nothing is typed; P1-3 a press that only opened a
questionnaire is never SUBMITTED; P1-4 the probe on unverified sites; P2-2 a NEEDS_HUMAN after a press stays UNCONFIRMED;
P2-3 no readable title hands over; P2-4 the Apply control is identified again right before the press; P2-6 a field that is
(or turns into) a password field is never typed into; P2-7 practice never presses Workday's "Save and Continue".

The fake tests always run; the real-browser ones need JOBWATCH_BROWSER=1 (pages on 127.0.0.1, localhost is another host,
every other request is aborted inside the browser)."""
from __future__ import annotations

import contextlib
import functools
import http.server
import os
import threading
import types
import unittest
from unittest import mock

from jobwatch import engine, sessionlane, sessions
from jobwatch.apply import generic, runner, siteflows
from jobwatch.apply.resolver import Fill
from tests.apply._common import HomeTestCase
from tests.apply.fakes import HTML_DIR, FakeClock, FakePage
from tests.apply.test_browser import ENABLED
from tests.apply.test_generic_scan import JOB, FakeCase, GenericFake
from tests.apply.test_siteflows import Flows, SiteFake, _btn, _facts

SITE = "host:acme.example"
ACME = "https://careers.acme.example"
WORDINGS = ("Continue and submit", "Review and submit", "Proceed to submit my application", "Next: submit application",
            "Save and submit")


def _job(url, **kw):
    return dict(JOB, url=url, apply_url="", title=kw.pop("title", "Backend Engineer"), **kw)


class _Store:
    """The two settings calls the probe uses."""

    def __init__(self):
        self.settings = {}

    def get_setting(self, key, default=None):
        return self.settings.get(key, default)

    def set_setting(self, key, value):
        self.settings[key] = value


class FakeFlows(Flows):
    def go(self, site=SITE, *, job=None, auto=True, practice=False, store=None, expected_url="", check_job=None):
        return siteflows.run(self.page, job or _job(self.page.url), self.answers(), site=site, auto_submit=auto, practice=practice,
                             on_event=self.on_event, on_record=self.on_record, should_stop=None, check_job=check_job,
                             expected_url=expected_url, store=store)


# ------------------------------------------------------------------------------------------------ P0-1, P0-2: where it landed
class TheJobsOwnPage(FakeFlows):
    def test_a_page_on_another_host_is_never_read_filled_or_pressed(self):
        seen = []
        self.open("signed_safe_landed_job.html", "https://careers.globex.example/landed")
        got = self.go(job=_job(ACME + "/jobs/1001-software-engineer"), check_job=lambda d, t: seen.append(d))
        self.assertEqual(got, ("NEEDS_HUMAN", runner.MOVED_NOTE.format(host="careers.globex.example"), "", False, False))
        self.assertEqual((seen, self.page.clicks, self.page.goto_calls, self.kinds()), ([], [], [], []))

    def test_the_lane_s_expected_address_rules_over_the_job_s(self):
        self.open("signed_safe_landed_job.html", ACME + "/jobs/1001-software-engineer")
        got = self.go("host:initech.example", job=_job(ACME + "/jobs/1001-software-engineer"),
                      expected_url="https://jobs.initech.example/jobs/1001")
        self.assertEqual(got.note, runner.MOVED_NOTE.format(host="careers.acme.example"))
        self.assertEqual(self.page.clicks, [])

    def test_the_same_site_is_its_own_hosts(self):
        self.assertTrue(siteflows.on_site("https://www.acme.example/jobs/1", ACME + "/jobs/1", SITE))
        self.assertTrue(siteflows.on_site("https://www.glassdoor.com/job-listing/x.htm?jl=1",
                                          "https://www.glassdoor.co.in/job-listing/x.htm?jl=1", "glassdoor"))
        for there in ("https://acme.example.evil.example/jobs/1", "http://localhost:1/x", "", "about:blank"):
            self.assertFalse(siteflows.on_site(there, ACME + "/jobs/1", SITE), there)

    def test_a_redirect_to_another_job_of_the_site_is_left_for_you_and_its_details_are_never_read(self):
        seen = []
        self.open("signed_safe_job_b.html", ACME + "/jobs/7002-site-reliability-engineer")
        got = self.go(job=_job(ACME + "/jobs/7001-backend-engineer"), check_job=lambda d, t: seen.append(d))
        self.assertEqual(got, ("NEEDS_HUMAN", siteflows.OTHER_JOB_NOTE, "", False, False))
        self.assertEqual((seen, self.page.clicks, self.kinds()), ([], [], []))

    def test_which_addresses_are_this_job(self):
        def same(url, own, site=SITE):
            return siteflows.same_job(url, own, site, siteflows.own_keys({"url": own}, own, site))
        self.assertIs(same(ACME + "/jobs/7001-backend-engineer?utm=x", ACME + "/jobs/7001-backend-engineer"), True)
        self.assertIs(same(ACME + "/en/jobs/70011-backend", ACME + "/jobs/70011-backend"), True)
        self.assertIs(same(ACME + "/jobs/7002-site-reliability-engineer", ACME + "/jobs/7001-backend-engineer"), False)
        self.assertIs(same(ACME + "/careers/job?id=2", ACME + "/careers/job?id=1"), False)
        self.assertIs(same(ACME + "/openings", ACME + "/jobs/7001-backend-engineer"), None)
        self.assertIs(same("https://wellfound.com/jobs/1234567-x?autoOpenApplication=true",
                           "https://wellfound.com/jobs/1234567-software-engineer", "wellfound"), True)
        self.assertIs(same("https://wellfound.com/jobs/7654321-x", "https://wellfound.com/jobs/1234567-x", "wellfound"), False)

    def test_a_shared_company_number_is_no_job_id(self):
        own = siteflows.own_keys({}, ACME + "/companies/48213/jobs/90001-backend-engineer", SITE)
        k = functools.partial(siteflows._job_key, start=ACME + "/jobs/1", site=SITE)
        self.assertNotEqual(siteflows._canon(k(ACME + "/companies/48213/jobs/90002-frontend-engineer"), own), "self")
        own2 = siteflows.own_keys({}, ACME + "/companies/48213/jobs/backend-engineer", SITE)
        self.assertNotEqual(siteflows._canon(k(ACME + "/companies/48213/jobs/frontend-engineer"), own2), "self")
        self.assertEqual(siteflows._canon(k(ACME + "/companies/48213/jobs/90001/apply"), own), "self")


# -------------------------------------------------------------------------------------- P0-4: another job's Apply, the h1
class AnotherJobsApply(FakeFlows):
    def test_a_card_without_a_link_before_the_job_s_own_apply_is_two_controls(self):
        self.open("signed_safe_dedup.html", ACME + "/jobs/5001-backend-engineer")
        self.assertEqual(self.go(), ("NEEDS_HUMAN", siteflows.MANY_NOTE.format(n=2), "", False, False))
        self.assertEqual((self.page.clicks, self.kinds()), ([], []))

    def test_applied_on_the_job_s_own_control_is_skipped_and_no_other_apply_is_pressed(self):
        for name, url in (("signed_safe_applied_similar.html", ACME + "/jobs/5002-backend-engineer"),
                          ("signed_safe_shared_number.html", ACME + "/companies/48213/jobs/90001-backend-engineer")):
            self.records.clear()
            self.open(name, url)
            self.assertEqual(self.go(), ("SKIPPED", siteflows.APPLIED_NOTE.format(label="acme.example"), "", False, False), name)
            self.assertEqual((self.page.clicks, self.kinds()), ([], []), name)

    def test_a_logo_h1_is_no_job_title_and_makes_no_top_bar_the_job_s(self):
        seen = []
        self.open("signed_safe_header_h1.html", ACME + "/jobs/5003-backend-engineer")
        self.assertEqual(siteflows.read_details(self.page)["title"], "")
        self.assertEqual(siteflows.read_details(self.page, title="Acme Careers")["title"], "Acme Careers")
        got = self.pick(SITE)
        self.assertEqual((got.kind, got.control["text"], self.page.root.find(
            lambda n: n.attrs.get("data-jw-apply") == str(got.control["n"]))[0].attrs["id"]), ("one", "Apply", "own-apply"))
        self.assertEqual(self.go(check_job=lambda d, t: seen.append(d)), ("FILLED", siteflows.UNREAD_NOTE, "", False, False))
        self.assertEqual((seen, self.page.clicks, self.kinds()), ([], [], []))

    def test_pick_rules(self):
        def pick(f):
            start = "https://jobs.example.com/jobs/1-platform-engineer"
            return siteflows.pick(f, site="", start=start, own=siteflows.own_keys({}, start, ""))
        mine, card = _btn(0, [20, 2, 1, 0]), _btn(1, [21, 5, 0])
        self.assertEqual(pick(_facts([card, mine])), siteflows.Choice("many", count=2))
        self.assertEqual(pick(_facts([_btn(0, [20, 2, 1, 0], text="Applied", disabled=True), card])).kind, "applied")
        self.assertEqual(pick(_facts([_btn(0, [20, 2, 1, 0], disabled=True), card])), siteflows.Choice("many", count=2))
        self.assertEqual(pick(_facts([_btn(0, [20, 2, 1, 0], disabled=True)])).kind, "none")
        self.assertEqual(pick(_facts([_btn(0, [20, 2, 1, 0], text="Applied jobs")])).kind, "none")
        same = dict(_btn(0, [20, 2, 1, 0], tag="a", href="https://jobs.example.com/x/apply", raw_href="/x/apply"))
        self.assertEqual(pick(_facts([same, dict(same, n=1, chain=[21, 2, 1, 0])])).kind, "one")
        inside = _btn(0, [20, 2, 1, 0], main=True)
        self.assertEqual(pick(dict(_facts([inside]), has_main=True)).main, True)
        self.assertEqual(pick(dict(_facts([dict(inside, main=False)]), has_main=True)).main, False)
        self.assertEqual(pick(_facts([dict(inside, main=False)])).main, True)

    def test_chrome_needs_the_job_s_title_in_the_top_bar(self):
        self.assertEqual(siteflows.details_of({"heads": [{"text": "Acme Careers", "chrome": True}, "Backend Engineer"]})["title"],
                         "Backend Engineer")
        self.assertEqual(siteflows.details_of({"heads": [{"text": "Acme Careers", "chrome": True}]})["title"], "")
        self.assertEqual(siteflows.details_of({"heads": [{"text": "Software Engineer", "chrome": True}]},
                                              title="Software Engineer")["title"], "Software Engineer")
        self.assertTrue(generic.titled("Senior Backend Engineer - Bengaluru", "Backend Engineer"))
        self.assertFalse(generic.titled("Acme Careers", "Backend Engineer") or generic.titled("Backend", "Be"))


# -------------------------------------------------------------------------------------------- P0-3, P2-7: final and steps
class FinalControls(FakeCase):
    def apply(self, *, auto=True, practice=False):
        return generic.apply_page(self.page, JOB, self.answers(), auto_submit=auto, practice=practice, on_event=self.on_event,
                                  on_record=self.on_record, should_stop=None)

    def test_a_button_that_says_submit_is_the_final_control_in_every_mode(self):
        for text in WORDINGS:
            for mode in ("practice", "review", "auto"):
                with self.subTest(text=text, mode=mode):
                    self.records.clear()
                    self.fake("signed_safe_step_submit.html")
                    self.page.by_id("go").children = [text]
                    status, _note = self.apply(auto=mode == "auto", practice=mode == "practice")
                    if mode == "auto":
                        self.assertEqual(status, "SUBMITTED")
                        self.assertEqual([(k, n) for k, n, _c in self.records if k == "submitting"], [("submitting", 0)])
                        self.assertEqual(self.page.submits, 1)
                    else:
                        self.assertEqual(status, "FILLED")
                        self.assertEqual((self.page.submits, self.page.clicks, "submitting" in self.kinds()), (0, [], False))

    def test_steps_never_say_submit_and_never_leave_for_other_jobs(self):
        for t in ("Next", "Continue", "Save and Continue", "Review", "Review my application", "Next step"):
            self.assertTrue(generic._STEP_RE.search(t) and not generic._SENDS_RE.search(t) and not generic._LEAVES_RE.search(t), t)
        for t in WORDINGS + ("Continue to apply", "Send"):
            self.assertTrue(generic._SENDS_RE.search(t), t)
        for t in ("Continue browsing jobs", "Next job", "Continue to search results"):
            self.assertTrue(generic._LEAVES_RE.search(t), t)

    def test_practice_and_review_never_press_any_step(self):
        # D1 (2026-12-29): a plain "Continue" or "Next" may send the form, so practice and review press no step at all.
        for rename in (None, "Save and continue", "Continue", "Next"):
            for practice, note in ((True, engine.PRACTICE_NOTE), (False, generic.FIRST_PAGE_NOTE)):
                with self.subTest(rename=rename, practice=practice):
                    self.records.clear()
                    self.fake("generic_wizard.html")
                    if rename:
                        self.page.by_id("next-1").children = [rename]
                    self.assertEqual(self.apply(auto=False, practice=practice), ("FILLED", note))
                    self.assertEqual((self.page.clicks, self.page.submits, "submitting" in self.kinds()), ([], 0, False))

    def test_a_step_button_is_never_one_that_says_submit_or_leaves(self):
        for text in WORDINGS + ("Continue browsing jobs", "Next job"):
            self.fake("signed_safe_step_submit.html")
            self.page.by_id("go").children = [text]
            self.assertEqual(generic._step_button(self.page.locator("body")), (None, ""), text)
        self.page.by_id("go").children = ["Continue"]
        self.assertEqual(generic._step_button(self.page.locator("body"))[1], "Continue")


# ------------------------------------------------------------------------------------------------- P1-2: sign-in boxes
class SignInBoxes(FakeFlows):
    def test_an_email_first_one_time_code_or_create_account_box_is_signed_out_and_nothing_is_typed(self):
        for name, fields in (("signed_safe_otp_modal.html", ("em",)), ("signed_safe_email_first.html", ("user",)),
                             ("signed_safe_create_account.html", ("first_name", "email", "phone"))):
            with self.subTest(name=name):
                self.records.clear()
                self.open(name, ACME + "/jobs/6001-backend-engineer")
                self.assertEqual(self.go(), ("NEEDS_HUMAN", sessions.signed_out_note(SITE), "", False, True))
                self.assertEqual([self.value(i) for i in fields], [""] * len(fields))
                # no form request after the press: it sent nothing (2026-12-29, D7: a resumable signed-out park)
                self.assertEqual((self.page.clicks, self.page.submits, self.kinds()), (["apply"], 0, ["submitting", "nothing_sent"]))

    def test_the_applier_itself_never_fills_a_sign_in_box(self):
        for name, box in (("signed_safe_otp_modal.html", "modal"), ("signed_safe_create_account.html", "signup")):
            self.records.clear()
            self.page = GenericFake(name, self.clock)
            self.page.reveal(box)
            got = generic.apply_page(self.page, JOB, self.answers(), auto_submit=True, practice=False, on_event=self.on_event,
                                     on_record=self.on_record, should_stop=None)
            self.assertEqual(got, ("NEEDS_HUMAN", generic.SIGNED_OUT_NOTE.format(host="local")), name)
            self.assertEqual((self.page.clicks, self.page.submits, self.kinds()), ([], 0, []), name)

    def test_job_alert_and_application_boxes_are_no_sign_in(self):
        shape = generic._login_shape
        self.assertFalse(shape(["Get job alerts"], "Email Create alert", ["Create alert"], [("text", "Email")]))
        self.assertFalse(shape(["Apply to Acme Corp"], "First name Email", ["Submit application"],
                               [("text", "First name"), ("text", "Email")]))
        self.assertFalse(shape([], "Email", ["Submit application"], [("text", "Email")]))
        # D5 (2026-12-29): Continue or Next alone is no sign-in word; an email and phone step is an application step
        self.assertFalse(shape([], "Email", ["Continue"], [("text", "Email")]))
        self.assertFalse(shape(["Backend Engineer"], "Step 1 of 2: your contact details Email Phone Next", ["Next"],
                               [("text", "Email"), ("text", "Phone")]))
        self.assertTrue(shape([], "Email or username Continue", ["Continue"], [("text", "Email or username")]))
        self.assertTrue(shape([], "Email Phone Next", ["Sign in"], [("text", "Email"), ("text", "Phone")]))
        self.assertTrue(shape(["Welcome"], "We send you a one-time code", ["Send"], [("text", "Email")]))
        self.assertTrue(shape(["Create your account"], "", ["Continue"], [("text", "Name"), ("text", "Phone"), ("file", "Resume")]))


# --------------------------------------------------------------------------------------- P1-3, P2-2: after a one-click press
class _SendsAndOpens(SiteFake):
    """The Apply press opens the questionnaire and sends a request, as the fixture's own script does."""

    def _click(self, n):
        if n.attrs.get("id") == "apply":
            self.emit("request", types.SimpleNamespace(method="POST", url=self.url, resource_type="fetch"))
        return super()._click(n)


class AfterThePress(FakeFlows):
    def test_a_press_that_opens_a_questionnaire_is_never_submitted_and_stays_unconfirmed_after_a_request(self):
        self.page = _SendsAndOpens("signed_safe_modal_applied_q.html", self.clock, ACME + "/jobs/8001-backend-engineer")
        got = self.go()
        self.assertEqual(got.status, "UNCONFIRMED")
        self.assertTrue(got.note.startswith("Apply was pressed, so the site may have applied"), got.note)
        self.assertIn("Have you applied to Acme Corp before?", got.note)
        self.assertEqual((self.value("fn"), self.page.submits, self.page.clicks), ("", 0, ["apply"]))
        self.assertEqual(self.kinds(), ["submitting", "answers"])

    def test_a_press_that_only_opened_the_form_keeps_the_question_for_you(self):
        # D4 (2026-12-29): no form request after the press, so nothing was sent: the question goes to Needs you
        self.open("signed_safe_modal_applied_q.html", ACME + "/jobs/8001-backend-engineer")
        got = self.go()
        self.assertEqual(got.status, "NEEDS_HUMAN")
        self.assertTrue(got.note.startswith("missing: Have you applied to Acme Corp before?"), got.note)
        self.assertEqual((self.value("fn"), self.page.submits, self.page.clicks), ("", 0, ["apply"]))
        self.assertEqual(self.kinds(), ["submitting", "answers", "nothing_sent"])

    def test_applied_wording_inside_a_question_is_no_confirmation(self):
        page = GenericFake("signed_safe_modal_applied_q.html", self.clock)
        page.reveal("modal")
        self.assertEqual(generic._applied_count(page, "Have you applied to Acme Corp before?"), 0)
        self.assertEqual(generic._applied_count(page, "Thank you for applying"), 1)

    def test_a_check_after_the_press_keeps_unconfirmed_and_pauses(self):
        got = generic._after_press(("NEEDS_HUMAN", runner.CAPTCHA_PAGE_NOTE), False)
        self.assertEqual(got[0], "UNCONFIRMED")
        self.assertTrue(got[1].endswith("[captcha]. Check the site before applying again"), got[1])
        self.open("generic_captcha.html", ACME + "/jobs/1")
        page = self.page
        with mock.patch.object(generic, "one_click", lambda *a, **kw: got):
            self.assertEqual(siteflows._press(page, {"n": 0}, _job(page.url), {}, submit=True, practice=False,
                                              on_event=self.on_event, on_record=None, should_stop=None, site=SITE,
                                              expected=page.url, flow=siteflows.GENERIC, own=set(), title=""),
                             ("UNCONFIRMED", got[1], "", True, False))
        signed = generic.SIGNED_OUT_NOTE.format(host="acme.example")
        self.assertEqual(generic._after_press(("NEEDS_HUMAN", signed), False), ("NEEDS_HUMAN", signed))
        self.assertEqual(generic._after_press(("NEEDS_HUMAN", signed), True)[0], "UNCONFIRMED")
        self.assertEqual(generic._after_press(("SUBMITTED", "x"), True), ("SUBMITTED", "x"))


# ---------------------------------------------------------------------------------------- P2-4: the same control, pressed
class _Swapping(SiteFake):
    """Puts another Apply in front of the job's own after the first look at the page (as a page script could)."""

    def facts(self, cfg):
        got = super().facts(cfg)
        self.looks = getattr(self, "looks", 0) + 1
        if self.looks == 1:
            from tests.apply.fakes import Node
            box = self.by_id("actions")
            b = Node("button", {"id": "swap", "type": "button", "data-one-click": ""}, box)
            b.children = ["Apply"]
            box.children.insert(0, b)
        return got


class TheSameControl(FakeFlows):
    def test_a_control_that_changed_before_the_press_is_never_pressed(self):
        self.page = _Swapping("signed_safe_moving_apply.html", self.clock, ACME + "/jobs/9001-backend-engineer")
        self.assertEqual(self.go(), ("NEEDS_HUMAN", generic.CHANGED_NOTE, "", False, False))
        self.assertEqual((self.page.clicks, self.kinds()), ([], []))

    def test_an_unchanged_control_is_pressed_once_after_the_marker(self):
        self.open("signed_safe_moving_apply.html", ACME + "/jobs/9001-backend-engineer")
        status, _note, *_ = self.go()
        self.assertEqual((status, self.page.clicks, self.kinds()), ("SUBMITTED", ["own-apply"], ["submitting", "confirmation"]))
        self.assertEqual(self.records[0][2], [])


# --------------------------------------------------------------------------------------------- P2-6: password at fill time
class _Turns(GenericFake):
    """The scan reads #first_name as a text field; then the page makes it a password field (before jobwatch types)."""

    def scan_records(self):
        got = super().scan_records()
        n = self.by_id("first_name")
        if n is not None:
            n.attrs["type"] = "password"
        return got


class NoPasswordTyping(FakeCase):
    def test_a_field_that_turned_into_a_password_field_is_never_typed_into(self):
        self.page = _Turns("signed_safe_password_switch.html", self.clock)
        status, note = generic.apply_page(self.page, JOB, self.answers(), auto_submit=True, practice=False, on_event=self.on_event,
                                          on_record=self.on_record, should_stop=None)
        self.assertEqual(status, "NEEDS_HUMAN")
        self.assertIn("password field now", note)
        self.assertEqual((self.page.by_id("first_name").value, self.page.submits, "submitting" in self.kinds()), ("", 0, False))

    def test_the_vendor_runs_shared_filler_refuses_a_password_field_too(self):
        page = FakePage("greenhouse_form.html", FakeClock())
        page.by_id("first_name").attrs["type"] = "password"
        failed = runner._fill_all(page, [Fill("First Name", "text", "first_name", "Test")], lambda level, msg: None)
        self.assertEqual(len(failed), 1)
        self.assertIn("password field now", failed[0])
        self.assertEqual(page.by_id("first_name").value, "")
        page.by_id("first_name").attrs["type"] = "text"
        self.assertEqual(runner._fill_all(page, [Fill("First Name", "text", "first_name", "Test")], lambda level, msg: None), [])
        self.assertEqual(page.by_id("first_name").value, "Test")


# ------------------------------------------------------------------------------------------------- P1-4: the probe
class Probe(FakeFlows):
    def test_the_probe_states(self):
        # D6 (2026-12-29): no site's signed-in apply flow was ever seen, so the four boards whose signed-out pages were seen
        # ("verified" before) have their probe too.
        store = _Store()
        for key in ("instahyre", "wellfound", "cutshort", "glassdoor", "naukri", "indeed", "linkedin", SITE,
                    "host:acme.wd5.myworkdayjobs.com"):
            self.assertEqual(siteflows.probe_state(store, key), "due", key)
            self.assertTrue(siteflows.probe_due(store, key), key)
        self.assertEqual(siteflows.probe_result(store, SITE, "NEEDS_HUMAN", pressed=False), "due")
        self.assertEqual(siteflows.probe_result(store, SITE, "SKIPPED"), "due")
        self.assertEqual(siteflows.probe_result(store, SITE, "SUBMITTED"), "passed")
        self.assertEqual(siteflows.probe_result(store, SITE, "UNCONFIRMED"), "passed")       # the probe decided once
        for status in ("UNCONFIRMED", "NEEDS_HUMAN", "ERROR"):
            store = _Store()
            self.assertEqual(siteflows.probe_result(store, "naukri", status), "handover", status)
            self.assertFalse(siteflows.may_submit(store, "naukri"))
            siteflows.probe_reset(store, "naukri")
            self.assertTrue(siteflows.probe_due(store, "naukri"))
        self.assertEqual(siteflows.probe_result(store, "instahyre", "UNCONFIRMED"), "handover")
        self.assertFalse(siteflows.may_submit(store, "instahyre"))

    def test_a_real_store_keeps_the_state(self):
        from jobwatch.db import Store
        store, again = Store(), None
        self.addCleanup(store.close)
        self.assertEqual(siteflows.probe_result(store, SITE, "UNCONFIRMED"), "handover")
        again = Store()
        self.addCleanup(again.close)
        self.assertEqual(siteflows.probe_state(again, SITE), "handover")

    def test_after_an_unconfirmed_probe_the_site_fills_and_hands_over(self):
        store = _Store()
        siteflows.probe_result(store, SITE, "UNCONFIRMED")
        self.open("signed_safe_moving_apply.html", ACME + "/jobs/9001-backend-engineer")
        self.assertEqual(self.go(store=store), ("FILLED", siteflows.HANDOVER_NOTE.format(label="acme.example"), "", False, False))
        self.assertEqual((self.page.clicks, self.kinds()), ([], []))

    def test_the_due_probe_submits_and_says_so(self):
        store = _Store()
        self.open("signed_safe_moving_apply.html", ACME + "/jobs/9001-backend-engineer")
        self.assertEqual(self.go(store=store).status, "SUBMITTED")
        self.assertTrue(any("first application on acme.example" in m for _l, m in self.events), self.events)

    def test_an_unverified_site_presses_only_inside_the_main_area_and_only_this_job(self):
        self.open("signed_safe_moving_apply.html", ACME + "/jobs/9001-backend-engineer")
        main = self.page.root.find(lambda n: n.tag == "main")[0]
        main.tag = "div"
        main.parent.children.append(type(main)("main", {}, main.parent))            # an empty main elsewhere on the page
        self.assertEqual(self.go(), ("FILLED", siteflows.UNSURE_NOTE.format(label="acme.example"), "", False, False))
        self.assertEqual(self.page.clicks, [])
        self.open("signed_safe_moving_apply.html", ACME + "/openings")
        self.assertEqual(self.go(job=_job(ACME + "/openings")).note, siteflows.UNSURE_NOTE.format(label="acme.example"))
        self.assertEqual(self.page.clicks, [])

    def test_a_board_whose_pages_were_seen_hands_over_too_after_a_failed_probe(self):
        # D6 (2026-12-29): "verified" (seen signed out) no longer exempts a board from its probe
        url = "https://www.instahyre.com/job-100001-backend-developer/"
        store = _Store()
        self.open("siteflows_instahyre_applied_synthetic.html", url)
        self.assertEqual(self.go("instahyre", store=store).status, "SUBMITTED")
        self.assertTrue(any("first application on Instahyre" in m for _l, m in self.events), self.events)
        store.set_setting(siteflows.PROBE_PREFIX + "instahyre", {"state": "handover"})
        self.records.clear()
        self.open("siteflows_instahyre_applied_synthetic.html", url)
        self.assertEqual(self.go("instahyre", store=store), ("FILLED", siteflows.HANDOVER_NOTE.format(label="Instahyre"), "", False,
                                                             False))
        self.assertEqual((self.page.clicks, self.kinds()), ([], []))

    def test_an_unverified_board_presses_on_its_probe_and_hands_over_after_a_failed_one(self):
        url = "https://www.naukri.com/job-listings-backend-developer-initech-pune-123456789012"
        store = _Store()
        for want in (["apply-button"], []):
            self.records.clear()
            self.open("siteflows_naukri_both_synthetic.html", url)
            self.page.hide("company-site-button")
            got = self.go("naukri", job=_job(url, title="Backend Developer"), store=store)
            self.assertEqual(self.page.clicks, want, got)
            if want:
                self.assertEqual(self.kinds()[0], "submitting")
                siteflows.probe_result(store, "naukri", got.status)
            else:
                self.assertEqual(got, ("FILLED", siteflows.HANDOVER_NOTE.format(label="Naukri"), "", False, False))
                self.assertEqual(self.kinds(), [])


# --------------------------------------------------------------------------------------------------- the real browser
class _Pages(http.server.SimpleHTTPRequestHandler):
    routes: dict = {}          # path -> fixture name
    redirects: dict = {}       # path -> address ("{port}" filled in)
    gets: list = []
    posts: list = []

    def log_message(self, *a):
        pass

    def do_GET(self):
        type(self).gets.append((self.headers.get("Host"), self.path))
        if self.path.startswith("/__"):
            self.send_response(204)
            self.end_headers()
            return
        if self.path in self.redirects:
            self.send_response(302)
            self.send_header("Location", self.redirects[self.path].format(port=self.server.server_address[1]))
            self.end_headers()
            return
        name = self.routes.get(self.path.split("?", 1)[0])
        if name is not None:
            self.path = "/" + name
        return super().do_GET()

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        type(self).posts.append((self.headers.get("Host"), self.path, body))
        out, ctype = ((b"<!doctype html><title>Done</title><h1>Thank you for applying</h1>", "text/html") if self.path == "/__apply"
                      else (b'{"ok": true}', "application/json"))
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)


@unittest.skipUnless(ENABLED, "set JOBWATCH_BROWSER=1 and install playwright to run real-browser tests")
class Browser(HomeTestCase):
    ROUTES = {"/jobs/5001-backend-engineer": "signed_safe_dedup.html",
              "/jobs/5002-backend-engineer": "signed_safe_applied_similar.html",
              "/companies/48213/jobs/90001-backend-engineer": "signed_safe_shared_number.html",
              "/jobs/5003-backend-engineer": "signed_safe_header_h1.html",
              "/jobs/6001-backend-engineer": "signed_safe_otp_modal.html",
              "/jobs/6002-backend-engineer": "signed_safe_email_first.html",
              "/jobs/6003-backend-engineer": "signed_safe_create_account.html",
              "/jobs/7002-site-reliability-engineer": "signed_safe_job_b.html",
              "/jobs/8001-backend-engineer": "signed_safe_modal_applied_q.html",
              "/jobs/9001-backend-engineer": "signed_safe_moving_apply.html",
              "/landed_job": "signed_safe_landed_job.html",
              "/step": "signed_safe_step_submit.html",
              "/switch": "signed_safe_password_switch.html"}

    @classmethod
    def setUpClass(cls):
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(_Pages, directory=str(HTML_DIR)))
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        super().setUp()
        _Pages.routes = dict(self.ROUTES)
        _Pages.redirects = {"/jobs/1001-software-engineer": "http://localhost:{port}/landed_job",
                            "/jobs/7001-backend-engineer": "http://127.0.0.1:{port}/jobs/7002-site-reliability-engineer"}
        _Pages.gets.clear()
        _Pages.posts.clear()
        self.events, self.records = [], []
        for p in (mock.patch.object(runner, "SUBMIT_WAIT_S", 4), mock.patch.object(runner, "POLL_S", 0.3),
                  mock.patch.object(runner, "ACTION_TIMEOUT_MS", 3000), mock.patch.object(generic, "SETTLE_MS", 300),
                  mock.patch.object(sessionlane, "SETTLE_MS", 300)):
            p.start()
            self.addCleanup(p.stop)

    def url(self, path, host="127.0.0.1"):
        return f"http://{host}:{self.server.server_address[1]}{path}"

    def _pw(self):
        from playwright.sync_api import sync_playwright
        if getattr(self, "pw", None) is None:
            self.pw = sync_playwright().start()
            self.addCleanup(self.pw.stop)
            self.addCleanup(setattr, self, "pw", None)
        return self.pw

    @contextlib.contextmanager
    def opener(self, profile_dir):
        own = os.environ.get("JOBWATCH_CHROMIUM", "").strip()
        kw = {"executable_path": own} if own and os.path.isfile(own) else {"channel": "chrome"}
        ctx = self._pw().chromium.launch_persistent_context(
            str(profile_dir), headless=True,
            args=["--no-proxy-server", "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1, EXCLUDE localhost"], **kw)
        ctx.route("**/*", lambda route: route.continue_() if runner._hostname(route.request.url) in ("127.0.0.1", "localhost")
                  else route.abort("namenotresolved"))
        try:
            yield ctx
        finally:
            ctx.close()

    def open(self, path):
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
            self.records.append((kind, len(_Pages.posts)))

    def kinds(self):
        return [k for k, _n in self.records]

    def flow(self, path, *, site=SITE, job_url=None, **kw):
        page = self.open(path)
        kw.setdefault("auto_submit", True)
        got = siteflows.run(page, _job(job_url or page.url), self.answers(), site=site, on_event=self.on_event,
                            on_record=self.on_record, should_stop=None, **kw)
        page.wait_for_timeout(300)
        return got

    def posted(self):
        return [p for _h, p, _b in _Pages.posts]

    def test_p0_1_the_lane_never_applies_on_the_host_a_job_redirected_to(self):
        seen = []
        address = self.url("/jobs/1001-software-engineer")
        got = sessionlane.run(_job(address, title="Software Engineer"), self.answers(), site=SITE, address=address,
                              auto_submit=True, practice=False, profile_dir=str(self.home / "lane"), opener=self.opener,
                              flow=sessionlane.default_flow, on_event=self.on_event, on_record=self.on_record,
                              should_stop=None, check_job=lambda d, t: seen.append(d))
        self.assertEqual(got.status, "NEEDS_HUMAN")
        self.assertIn("localhost", got.note)
        self.assertEqual((_Pages.posts, seen, self.kinds()), ([], [], []))

    def test_p0_2_a_redirect_to_another_job_is_left_for_you(self):
        seen = []
        got = self.flow("/jobs/7001-backend-engineer", job_url=self.url("/jobs/7001-backend-engineer"),
                        check_job=lambda d, t: seen.append(d))
        self.assertEqual(got, ("NEEDS_HUMAN", siteflows.OTHER_JOB_NOTE, "", False, False))
        self.assertEqual((_Pages.posts, seen, self.kinds()), ([], [], []))
        self.assertEqual(self.page.inner_text("#b-apply"), "Apply")

    def test_p0_3_a_button_that_says_submit_is_never_pressed_in_practice_or_review(self):
        for text in WORDINGS:
            for mode in ("practice", "review", "auto"):
                with self.subTest(text=text, mode=mode):
                    _Pages.posts.clear()
                    self.records.clear()
                    page = self.open("/step")
                    page.evaluate("t => { document.getElementById('go').textContent = t; }", text)
                    status, _note = generic.apply_page(page, JOB, self.answers(), auto_submit=mode == "auto",
                                                       practice=mode == "practice", on_event=self.on_event,
                                                       on_record=self.on_record, should_stop=None)
                    page.wait_for_timeout(300)
                    if mode == "auto":
                        self.assertEqual((status, self.posted()), ("SUBMITTED", ["/__apply"]))
                        self.assertIn(("submitting", 0), self.records)
                    else:
                        self.assertEqual((status, self.posted(), "submitting" in self.kinds()), ("FILLED", [], False))

    def test_p0_4_another_job_s_apply_is_never_pressed(self):
        for path, want in (("/jobs/5001-backend-engineer", ("NEEDS_HUMAN", siteflows.MANY_NOTE.format(n=2))),
                           ("/jobs/5002-backend-engineer", ("SKIPPED", siteflows.APPLIED_NOTE.format(label="acme.example"))),
                           ("/companies/48213/jobs/90001-backend-engineer",
                            ("SKIPPED", siteflows.APPLIED_NOTE.format(label="acme.example"))),
                           ("/jobs/5003-backend-engineer", ("FILLED", siteflows.UNREAD_NOTE))):
            with self.subTest(path=path):
                _Pages.posts.clear()
                self.records.clear()
                seen = []
                got = self.flow(path, check_job=lambda d, t: seen.append(d))
                self.assertEqual((got.status, got.note), want)
                self.assertEqual((_Pages.posts, self.kinds()), ([], []))
                self.assertFalse([d for d in seen if d.get("title") == "Acme Careers"])

    def test_p1_2_sign_in_boxes_are_signed_out_and_nothing_is_typed(self):
        for path, fields in (("/jobs/6001-backend-engineer", ("#em",)), ("/jobs/6002-backend-engineer", ("#user",)),
                             ("/jobs/6003-backend-engineer", ("#first_name", "#email", "#phone"))):
            with self.subTest(path=path):
                _Pages.posts.clear()
                self.records.clear()
                got = self.flow(path)
                self.assertEqual((got.status, got.signed_out), ("NEEDS_HUMAN", True))
                self.assertEqual([self.page.input_value(f) for f in fields], [""] * len(fields))
                self.assertEqual((_Pages.posts, self.kinds()), ([], ["submitting", "nothing_sent"]))

    def test_p1_3_a_press_that_opens_a_questionnaire_is_never_submitted(self):
        got = self.flow("/jobs/8001-backend-engineer")
        self.assertEqual(got.status, "UNCONFIRMED")
        self.assertIn("may have applied", got.note)
        self.assertEqual((self.page.input_value("#fn"), self.posted()), ("", ["/__api/graphql"]))
        self.assertNotIn("confirmation", self.kinds())

    def test_p2_4_an_apply_that_changed_before_the_press_is_never_pressed(self):
        got = self.flow("/jobs/9001-backend-engineer")
        self.assertEqual(got, ("NEEDS_HUMAN", generic.CHANGED_NOTE, "", False, False))
        self.assertEqual((_Pages.posts, self.kinds()), ([], []))

    def test_p2_6_a_field_that_turns_into_a_password_field_is_cleared_and_never_sent(self):
        page = self.open("/switch")
        status, note = generic.apply_page(page, JOB, self.answers(), auto_submit=True, practice=False, on_event=self.on_event,
                                          on_record=self.on_record, should_stop=None)
        self.assertEqual(status, "NEEDS_HUMAN")
        self.assertIn("password field now", note)
        self.assertEqual((page.input_value("#first_name"), _Pages.posts, self.kinds()), ("", [], ["answers"]))

    def test_p1_4_a_handed_over_site_fills_and_never_presses(self):
        store = _Store()
        siteflows.probe_result(store, SITE, "UNCONFIRMED")
        got = self.flow("/jobs/9001-backend-engineer", store=store)
        self.assertEqual((got.status, got.note), ("FILLED", siteflows.HANDOVER_NOTE.format(label="acme.example")))
        self.assertEqual((_Pages.posts, self.kinds()), ([], []))


if __name__ == "__main__":
    unittest.main()
