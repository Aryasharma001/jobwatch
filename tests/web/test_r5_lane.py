"""Signed-in sites, the lane side of confirmation review 4 (2026-12-29): a run that writes the Submit marker more than once (N-4),
pasted links of a board turned on later (N-6), a window that stopped answering (P0-5), a sign-in box after a pressed Apply
(N-7), the forms a handed-over site fills (N-8), extension jobs at the marker (N-9), LinkedIn's own sign-in window (N-10),
another host after a redirect (N-11), Tonight's numbers and the queue chip (N-12). Fakes of tests/apply/session_fakes.py only:
no browser, no network, no real site."""
from __future__ import annotations

import threading
import time
from unittest import mock

from jobwatch import engine, forecast, linkedinlane, net, sessionlane, sessions
from jobwatch.apply import linkedin as li
from jobwatch.apply import runner, siteflows
from jobwatch.applyqueue import SUBMIT_CLICKED_NOTE
from jobwatch.ext import queue as ext_queue
from jobwatch.models import Fit

from tests.apply import session_fakes as F
from tests.apply.test_sitesearch_lane import ResultsPage, links, wellfound
from tests.web.helpers import mk_job
from tests.web.test_sessions_engine import Wiring
from tests.web.test_sessions_search import SearchBase

A = "host:acme.example"
LABEL_A = "acme.example"


def statuses(store, jid):
    return [h["status"] for h in reversed(store.application_history(jid, 50))]


def wait_until(check, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.01)
    return False


class TwoMarkers(Wiring):
    """N-4: a one-click Apply that opens a form writes the marker before the press and again before the form's Submit."""

    def two_presses(self, between=None):
        pressed = []

        def before(page, kw):
            rec = kw["on_record"]
            if not runner._emit(rec, "submitting", {"url": page.url}):
                return "NEEDS_HUMAN", "missing: the application log could not be written before Apply [needs review]"
            pressed.append("apply")
            if between is not None:
                between()
            if not runner._emit(rec, "submitting", {"url": page.url}):
                return "NEEDS_HUMAN", ("missing: the application log could not be written before Submit, so Submit was not "
                                       "pressed; check the form and submit it yourself [needs review]")
            pressed.append("submit")
            return "SUBMITTED", "submitted on the site and the site confirmed it"

        self.flow.before = before
        return pressed

    def test_the_cap_s_last_place_is_the_job_s_own_at_its_second_marker(self):
        self.mode("auto", max_apply_per_day=1)
        sessions.accept(self.store, A)
        pressed = self.two_presses()
        jid = self.job(1, site=A)
        self.assertTrue(self.send(jid))
        self.wait()
        self.assertEqual(pressed, ["apply", "submit"])
        self.assertEqual(self.app(jid)[0], "SUBMITTED")
        self.assertEqual(engine.applied_today(self.store), 1)
        self.assertEqual(siteflows.probe_state(self.store, A), "passed")

    def test_the_own_marker_is_not_counted_but_every_other_job_is(self):
        self.mode("auto", max_apply_per_day=1)
        mine, other = self.job(1), self.job(2, company="Globex")
        self.store.set_application(mine, "UNCONFIRMED", SUBMIT_CLICKED_NOTE)
        self.assertFalse(linkedinlane.cap_full(self.store, mine))
        self.assertTrue(linkedinlane.cap_full(self.store, other))
        self.assertTrue(linkedinlane.cap_full(self.store))
        self.assertEqual(linkedinlane.refuse_submit(self.store, other, True), "cap")
        self.assertEqual(linkedinlane.refuse_submit(self.store, mine, True), "")

    def test_the_applying_hours_closing_between_the_markers_let_the_started_application_finish(self):
        sessions.accept(self.store, A)
        p = mock.patch.object(engine, "apply_window_text", return_value="")
        p.start()
        self.addCleanup(p.stop)
        pressed = self.two_presses(lambda: setattr(engine.apply_window_text, "return_value", "Applying hours: closed now."))
        jid = self.job(1, site=A)
        self.send(jid)
        self.wait()
        self.assertEqual(pressed, ["apply", "submit"])
        self.assertEqual(self.app(jid)[0], "SUBMITTED")

    def test_a_switch_to_review_between_the_markers_says_why_and_decides_no_probe(self):
        sessions.accept(self.store, A)
        pressed = self.two_presses(lambda: self.mode("review"))
        jid = self.job(1, site=A)
        self.send(jid)
        self.wait()
        self.assertEqual(pressed, ["apply"])
        status, note = self.app(jid)
        self.assertEqual(status, "NEEDS_HUMAN")
        self.assertEqual(note, sessionlane.PRESSED_UNSENT_NOTE.format(label=LABEL_A, why="Auto mode was switched off"))
        self.assertIn("UNCONFIRMED", statuses(self.store, jid))         # the first press may have sent: never run again
        self.assertTrue(engine.submit_clicked(self.store, jid))
        self.assertEqual(siteflows.probe_state(self.store, A), "due")


    def refused_then_nothing_sent(self, change):
        sessions.accept(self.store, A)
        pressed = []

        def before(page, kw):
            rec = kw["on_record"]
            runner._emit(rec, "submitting", {"url": page.url})         # the Apply press: a form opened, nothing went out
            pressed.append("apply")
            change()
            if runner._emit(rec, "submitting", {"url": page.url}):
                pressed.append("submit")
                return "SUBMITTED", "submitted on the site and the site confirmed it"
            runner._emit(rec, "nothing_sent", {"url": page.url, "why": "form"})
            return "NEEDS_HUMAN", ("missing: the application log could not be written before Submit, so Submit was not "
                                   "pressed; check the form and submit it yourself [needs review]")

        self.flow.before = before
        jid = self.job(1, site=A)
        self.send(jid)
        self.wait()
        self.assertEqual(pressed, ["apply"])
        self.assertFalse(sessionlane.maybe_sent(self.store, jid))
        self.assertEqual(siteflows.probe_state(self.store, A), "due")
        return jid

    def test_a_refused_submit_after_a_press_that_sent_nothing_goes_back_to_waiting(self):
        jid = self.refused_then_nothing_sent(lambda: self.mode("review"))
        self.assertEqual(self.app(jid), ("ERROR", linkedinlane.UNSENT_NOTE.format(why="Auto mode was switched off")))

    def test_a_site_paused_between_the_markers_after_a_press_that_sent_nothing(self):
        jid = self.refused_then_nothing_sent(lambda: sessions.pause(self.store, A, time.time()))
        self.assertEqual(self.app(jid), ("ERROR", sessionlane.NOTHING_SENT_NOTE))      # waits; tried again after the pause
        self.assertEqual(statuses(self.store, jid), ["QUEUED", "UNCONFIRMED", "ERROR"])


class PastedLater(Wiring):
    """N-6: a board link pasted while the board is off waits there and is applied to once the board is turned on."""

    def setUp(self):
        super().setUp()
        score = self.match.score           # the real matcher's answer for a placeholder title
        p = mock.patch.object(self.match, "score", side_effect=lambda j, pr, *a: Fit("excluded", 0, reasons=[
            "not a software engineering role"]) if j.title == "Naukri job" else score(j, pr))
        p.start()
        self.addCleanup(p.stop)
        engine.save_pacing(self.store, engine.load_profile(), company_cooldown_days=0)

    def paste(self, *urls):
        boom = AssertionError("fetched")
        with mock.patch.object(net, "http_get", side_effect=boom), mock.patch.object(net, "get_json", side_effect=boom):
            return [engine.add_leads(self.store, engine.load_profile(), u)[0]["jobs"][0]["id"] for u in urls]

    def test_pasted_links_are_queued_once_the_board_is_on_and_checked_on_their_page(self):
        first, second = self.paste("https://www.naukri.com/job-listings-backend-acme-1",
                                   "https://www.naukri.com/job-listings-backend-globex-2")
        self.assertEqual(engine._kick_sessions(self.store, engine.load_profile()), 0)      # off: nothing opens
        self.assertEqual(self.flow.calls, [])
        sessions.accept(self.store, "naukri")

        def page_says(page, kw):                # each page names its own employer
            return kw["check_job"]({"title": "Backend Engineer", "company": "Firm %d" % len(self.flow.calls),
                                    "location": "Bengaluru, India", "description": "Python services."}, "") or None

        self.flow.before = page_says
        self.assertEqual(engine._kick_sessions(self.store, engine.load_profile()), 2)
        self.wait()
        self.assertEqual(sorted(c["job_id"] for c in self.flow.calls), sorted([first, second]))
        self.assertEqual((self.app(first)[0], self.app(second)[0]), ("FILLED", "FILLED"))
        self.assertEqual(self.store.get_job(first)["title"], "Backend Engineer")
        self.assertEqual(sessions.pending(self.store, asked=True, every=True), [])

    def test_the_owner_s_filters_still_hold_on_the_page(self):
        self.mode("auto", exclude_words=["blockchain"])
        jid, = self.paste("https://www.naukri.com/job-listings-x-3")
        sessions.accept(self.store, "naukri")
        self.flow.details = {"title": "Blockchain Engineer", "company": "Initech", "location": "Bengaluru, India",
                             "description": "Chains."}
        self.flow.submit = True
        self.assertEqual(engine._kick_sessions(self.store, engine.load_profile()), 1)
        self.wait()
        self.assertEqual(self.app(jid)[0], "SKIPPED")
        self.assertEqual(self.flow.pressed, [])

    def test_an_unread_pasted_link_is_nobody_s_duplicate(self):
        first, second = self.paste("https://www.naukri.com/job-listings-x-5", "https://www.naukri.com/job-listings-x-6")
        self.store.set_application(first, "NEEDS_HUMAN", "missing: Notice period [unknown question]")   # its page never read
        sessions.accept(self.store, "naukri")
        self.assertEqual(engine._kick_sessions(self.store, engine.load_profile()), 1)
        self.wait()
        self.assertEqual([c["job_id"] for c in self.flow.calls], [second])

    def test_a_pasted_link_whose_run_was_stopped_is_tried_again(self):
        jid, = self.paste("https://www.naukri.com/job-listings-x-4")
        sessions.accept(self.store, "naukri")
        from jobwatch.db import STALE_QUEUED_NOTE
        self.store.set_application(jid, "QUEUED", "waiting")
        self.store.set_application(jid, "ERROR", STALE_QUEUED_NOTE)
        self.assertEqual(engine._kick_sessions(self.store, engine.load_profile()), 1)
        self.wait()
        self.assertEqual(self.flow.calls[-1]["job_id"], jid)


class StuckWindow(SearchBase):
    """P0-5: a window frozen inside a page call holds its own lane, visibly, and no other site's lane."""

    def test_the_row_and_the_log_say_restart_and_other_sites_go_on(self):
        self.on()
        sessions.accept(self.store, A)
        other = F.FakeSitePage()
        self.opener.pages[:] = [self.results, other]
        self.script(anchors=links(wellfound(1)))
        gate = threading.Event()
        self.addCleanup(gate.set)
        real = self.results.evaluate

        def frozen(script, arg=None):
            gate.wait(30)
            return real(script, arg)

        self.results.evaluate = frozen
        self.lanes.search_limit_s = 0.3
        self.assertEqual(sessionlane.search_now(self.store, "wellfound"), "")
        self.assertTrue(self.lanes.wait_searches(5))
        text = sessions.STUCK_TEXT.format(label="Wellfound")
        self.assertEqual(text, "jobwatch's Wellfound window stopped answering; restart jobwatch to free it")
        self.assertIn(text, " ".join(self.events("warn")))
        rows = {r["key"]: r for r in sessionlane.status_rows(self.store)}
        self.assertEqual((rows["wellfound"]["state_text"], rows["wellfound"]["stuck"]), (text, True))
        self.assertFalse(rows[A]["stuck"])
        jid = self.store.upsert_jobs([self.host_job()], [Fit("strong", 90)])[0]
        self.assertTrue(self.send(jid))
        self.assertTrue(wait_until(lambda: self.app(jid)[0] == "FILLED"))     # another site's lane is not held
        gate.set()                                                      # the window answers again and closes
        self.assertTrue(wait_until(lambda: not {r["key"]: r for r in sessionlane.status_rows(self.store)}["wellfound"]["stuck"]))

    def host_job(self):
        j = mk_job(7, "Backend Engineer", source="workday", token="acme/x", company="Globex", location="Bengaluru")
        j.url = j.apply_url = "https://acme.example/x/job/7"
        return j

    def test_a_freeze_after_the_answering_check_ends_the_run_by_playwright_s_own_time_limit(self):
        self.on()
        self.script(anchors=links(wellfound(1)))
        asked = []

        class Timed(ResultsPage):
            def set_default_timeout(self, ms):
                asked.append(("default", ms))

            def wait_for_function(self, expression, arg=None, timeout=None, polling=None):
                asked.append(("wait", timeout))
                raise TimeoutError("Timeout %dms exceeded" % timeout)       # the page's thread froze after it answered

            def title(self):
                raise AssertionError("an untimed call on a frozen page")

            def evaluate(self, script, arg=None):
                raise AssertionError("an untimed call on a frozen page")

        page = Timed(self.results.pages, default={"anchors": []})
        self.opener.pages[:] = [page]
        out = self.search()
        self.assertEqual(out["stopped"], "frozen")
        self.assertIn(("default", sessionlane.ANSWER_MS), asked)
        self.assertTrue(asked and all(t <= sessionlane.ANSWER_MS for k, t in asked if k == "wait"))
        self.assertTrue(page.closed)
        self.assertIn("a Wellfound search page stopped answering", " ".join(self.events("warn")))


def nothing_sent(result, why="sign-in"):
    """A flow result after a press the flow says sent nothing (generic.one_click's "nothing_sent" record first)."""
    def flow_result(page, kw):
        runner._emit(kw["on_record"], "nothing_sent", {"url": page.url, "why": why})
        return result
    return flow_result


class PressedThenSignIn(Wiring):
    """N-7: a sign-in box after a pressed Apply, with nothing sent ("nothing_sent"), parks the job like any sign-out and
    decides no probe; a sign-in box after a press that may have sent promises nothing."""

    def test_it_resumes_once_you_sign_in_and_the_probe_stays_due(self):
        self.on()
        jid = self.job(1)
        self.flow.submit = True
        self.flow.result = nothing_sent(sessionlane.Result("NEEDS_HUMAN", siteflows.signed_out_note("naukri"), signed_out=True))
        self.send(jid)
        self.wait()
        self.assertEqual(self.app(jid), ("NEEDS_HUMAN", sessions.signed_out_note("naukri")))
        self.assertEqual(statuses(self.store, jid)[-3:], ["UNCONFIRMED", "ERROR", "NEEDS_HUMAN"])
        self.assertFalse(sessionlane.maybe_sent(self.store, jid))
        self.assertEqual(siteflows.probe_state(self.store, "naukri"), "due")
        self.assertTrue(sessions.is_signed_out(self.store, "naukri"))
        self.assertIn(("naukri", 1), [(p["key"], p["jobs"]) for p in sessions.pending(self.store)])
        self.flow.submit, self.flow.result = False, ("FILLED", "filled on the site")
        self.assertEqual(self.lanes.signed_in(self.store, "naukri"), "")
        self.assertTrue(wait_until(lambda: self.app(jid)[0] == "FILLED"))
        self.assertEqual(len(self.flow.calls), 2)

    def test_a_sign_in_box_after_a_press_that_may_have_sent_promises_nothing(self):
        self.on()
        jid = self.job(1)
        self.flow.submit = True
        self.flow.result = sessionlane.Result("NEEDS_HUMAN", siteflows.signed_out_note("naukri"), signed_out=True)
        self.send(jid)
        self.wait()
        self.assertEqual(self.app(jid), ("NEEDS_HUMAN", sessionlane.PRESSED_SIGNIN_NOTE.format(label="Naukri")))
        self.assertTrue(sessionlane.maybe_sent(self.store, jid))
        self.assertTrue(sessions.is_signed_out(self.store, "naukri"))
        self.flow.submit, self.flow.result = False, ("FILLED", "filled on the site")
        self.lanes.signed_in(self.store, "naukri")
        time.sleep(0.2)
        self.wait()
        self.assertEqual((self.app(jid)[0], len(self.flow.calls)), ("NEEDS_HUMAN", 1))

    def test_a_press_that_led_to_a_vendor_and_sent_nothing_goes_to_the_apply_queue(self):
        self.on()
        target = "https://boards.greenhouse.io/acme/jobs/1234567"
        v = mk_job(1234567, "Software Engineer", source="greenhouse", token="acme", company="Acme Corp")
        v.url, v.apply_url = target, ""
        self.src.resolve_lead = lambda url: [v] if url == target else []
        self.flow.submit = True
        self.flow.result = nothing_sent(sessionlane.Result("SKIPPED", "the Apply button leads to boards.greenhouse.io",
                                                           external=target), why="vendor")
        sent = []
        with mock.patch.object(engine.APPLY, "submit", side_effect=lambda store, jid, **kw: sent.append((jid, kw)) or True):
            jid = self.job(1)
            self.send(jid)
            self.wait()
        self.assertEqual(sent, [(self.store.job_id_for_key(v.key), {"auto_submit": True, "origin": "auto"})])
        self.assertEqual(self.app(jid)[0], "SKIPPED")
        self.assertEqual(siteflows.probe_state(self.store, "naukri"), "due")
        self.assertFalse(sessionlane.maybe_sent(self.store, jid))

    def test_a_press_that_may_have_sent_is_never_parked_for_a_sign_in(self):
        self.on()
        jid = self.job(1)
        self.flow.submit = True

        def after(page, kw):
            page.password = 1                                       # the site's own sign-in page shows after the press
            return "ERROR", "TimeoutError: the page did not answer after Submit"

        self.flow.result = after
        self.send(jid)
        self.wait()
        self.assertEqual(self.app(jid), ("UNCONFIRMED", SUBMIT_CLICKED_NOTE))
        self.assertTrue(sessions.is_signed_out(self.store, "naukri"))
        self.page.password = 0
        self.lanes.signed_in(self.store, "naukri")
        time.sleep(0.2)
        self.wait()
        self.assertEqual(self.app(jid)[0], "UNCONFIRMED")
        self.assertEqual(len(self.flow.calls), 1)


class HandoverFills(Wiring):
    """N-8: a handed-over site fills at most its daily cap a day."""

    def test_handover_fills_count_against_the_site_s_cap(self):
        engine.save_pacing(self.store, engine.load_profile(), company_cooldown_days=0)
        sessions.accept(self.store, A)
        self.store.set_setting(siteflows.PROBE_PREFIX + A, {"state": "handover"})
        sessions.set_cap(self.store, A, 2)
        self.flow.result = ("FILLED", siteflows.HANDOVER_NOTE.format(label=LABEL_A))
        for i in range(1, 5):
            self.job(i, site=A, company="Firm %d" % i)
        self.assertEqual(engine._kick_sessions(self.store, engine.load_profile()), 2)
        self.wait()
        self.assertEqual(sessions.today(self.store, A), 2)
        self.assertEqual(engine._kick_sessions(self.store, engine.load_profile()), 0)
        self.assertEqual(engine.applied_today(self.store), 0)          # Auto mode's global cap counts what was sent
        self.store.set_setting("rehearsal", 1)
        self.flow.result = ("FILLED", "filled on the site")
        sessions.set_cap(self.store, A, 3)
        self.send(self.job(5, site=A, company="Firm 5"))
        self.wait()
        self.assertEqual(sessions.today(self.store, A), 2)              # practice fills never count


class ExtensionAtTheMarker(Wiring):
    """N-9: jobs waiting for the browser extension hold places of the global cap at every lane's marker."""

    def test_an_extension_job_holds_the_cap_s_last_place(self):
        self.mode("auto", max_apply_per_day=1)
        ext = self.add_job(91, "Data Engineer", company="Initech")
        self.assertTrue(ext_queue.add(self.store, ext))
        jid = self.job(1)
        self.assertTrue(linkedinlane.cap_full(self.store, jid))
        self.assertEqual(linkedinlane.refuse_submit(self.store, jid, True), "cap")
        ext_queue.remove(self.store, ext)
        self.assertFalse(linkedinlane.cap_full(self.store, jid))


class LinkedInSignIn(Wiring):
    """N-10: closing LinkedIn's own sign-in window checks and records the sign-in, as every other site's window does."""

    def setUp(self):
        super().setUp()
        sessions.accept(self.store, "linkedin")
        self.li_lane.signer = lambda profile_dir, should_stop=None: (True, "jobwatch's LinkedIn window was closed")

    def sign_in(self):
        self.assertEqual(self.li_lane.sign_in(self.store), "")
        self.assertTrue(wait_until(lambda: not self.li_lane.status()["signing_in"]))

    def test_closing_it_records_the_sign_in_and_resumes_the_parked_jobs(self):
        seen = []
        self.li_lane.runner = lambda job, answers, **kw: seen.append(job["id"]) or li.Result("FILLED", "filled on LinkedIn")
        jid = self.linkedin_job(4100000001, "Software Engineer")
        self.store.set_application(jid, "NEEDS_HUMAN", li.SIGNED_OUT_NOTE)
        sessions.mark_signed_out(self.store, "linkedin")
        checked = []
        self.lanes.checker = lambda opener, profile_dir, site, url: checked.append((site, url)) or "signed_in"
        self.sign_in()
        self.assertEqual(checked, [("linkedin", sessions.SITES["linkedin"].home_url)])
        self.assertFalse(sessions.is_signed_out(self.store, "linkedin"))
        self.assertTrue(self.li_lane.wait_idle(5))
        self.assertEqual((seen, self.app(jid)[0]), ([jid], "FILLED"))

    def test_still_signed_out_is_recorded_too(self):
        self.lanes.checker = lambda opener, profile_dir, site, url: "signed_out"
        self.sign_in()
        self.assertTrue(sessions.is_signed_out(self.store, "linkedin"))
        self.assertIn("jobwatch's LinkedIn window is still not signed in", " ".join(
            e["message"] for e in self.store.recent_events(20)))


class AnotherHost(Wiring):
    """N-11: another host's page is never read as this site's, and a vendor jobwatch fills gets the job."""

    TARGET = "https://boards.greenhouse.io/acme/jobs/1234567"

    def vendor(self):
        v = mk_job(1234567, "Software Engineer", source="greenhouse", token="acme", company="Acme Corp")
        v.url, v.apply_url = self.TARGET, ""
        self.src.resolve_lead = lambda url: [v] if url == self.TARGET else []
        return v

    def test_another_host_s_sign_in_page_after_the_open_does_not_sign_this_site_out(self):
        self.on()
        self.opener.pages = [F.FakeSitePage(land_on="https://login.initech.example/signin", title="Sign in",
                                            headings=("Sign in",), password=1)]
        jid = self.job(1)
        self.send(jid)
        self.wait()
        self.assertEqual(self.app(jid), ("NEEDS_HUMAN", runner.MOVED_NOTE.format(host="login.initech.example")))
        self.assertFalse(sessions.is_signed_out(self.store, "naukri"))
        self.assertEqual(self.flow.calls, [])

    def test_a_flow_that_lands_on_a_vendor_s_sign_in_page_routes_the_job_to_the_apply_queue(self):
        self.on()
        v = self.vendor()

        def moved(page, kw):
            page.url, page.password = self.TARGET, 1             # the employer's form asks to sign in there
            self.assertFalse(kw["should_stop"]())               # not this site's password field
            return sessionlane.Result("SKIPPED", "", external=self.TARGET)

        self.flow.before = moved
        sent = []
        with mock.patch.object(engine.APPLY, "submit", side_effect=lambda store, jid, **kw: sent.append((jid, kw)) or True):
            jid = self.job(1)
            self.send(jid)
            self.wait()
        vid = self.store.job_id_for_key(v.key)
        self.assertFalse(sessions.is_signed_out(self.store, "naukri"))
        self.assertEqual(self.app(jid)[0], "SKIPPED")
        self.assertIn("job %d" % vid, self.app(jid)[1])
        self.assertEqual(sent, [(vid, {"auto_submit": True, "origin": "auto"})])

    def test_a_job_address_that_redirects_to_a_vendor_goes_to_the_apply_queue(self):
        self.on()
        v = self.vendor()
        self.opener.pages = [F.FakeSitePage(land_on=self.TARGET)]
        sent = []
        with mock.patch.object(engine.APPLY, "submit", side_effect=lambda store, jid, **kw: sent.append((jid, kw)) or True):
            jid = self.job(1)
            self.send(jid)
            self.wait()
        self.assertEqual(self.flow.calls, [])
        self.assertEqual(sent, [(self.store.job_id_for_key(v.key), {"auto_submit": True, "origin": "auto"})])


class ProbeOnEveryBoard(Wiring):
    """siteflows.probe_state is "due" on every site now (no site's signed-in apply flow was seen): a board's first automatic
    application is its probe too, one job at a time, with the first-application event."""

    def test_a_board_s_first_automatic_application_is_its_probe(self):
        engine.save_pacing(self.store, engine.load_profile(), company_cooldown_days=0)
        sessions.accept(self.store, "instahyre")
        self.assertEqual(siteflows.probe_state(self.store, "instahyre"), "due")
        seen, inside, most = [], [0], [0]

        def before(page, kw):
            inside[0] += 1
            most[0] = max(most[0], inside[0])
            seen.append(siteflows.probe_state(kw["store"], "instahyre"))
            inside[0] -= 1
            if seen[-1] == "handover":          # as siteflows does there: fill and leave the last step to you
                return "FILLED", siteflows.HANDOVER_NOTE.format(label="Instahyre")
            return None

        self.flow.before, self.flow.submit = before, True
        self.flow.result = ("UNCONFIRMED", "Apply was pressed but no confirmation was seen")
        ids = [self.job(i, site="instahyre", company="Firm %d" % i) for i in range(1, 4)]
        self.assertEqual(engine._kick_sessions(self.store, engine.load_profile()), 3)
        self.wait()
        self.assertEqual((most[0], seen), (1, ["due", "handover", "handover"]))
        self.assertEqual([self.app(j)[0] for j in ids].count("UNCONFIRMED"), 1)
        messages = [e["message"] for e in self.store.recent_events(80)]
        self.assertEqual(messages.count("First automatic application on Instahyre: check Last night"), 1)
        self.assertEqual(messages.count(sessionlane.HANDOVER_EVENT.format(label="Instahyre")), 1)
        row = {r["key"]: r for r in sessions.rows(self.store)}["instahyre"]
        self.assertEqual((row["probe"], row["state_text"]), ("handover", sessions.HANDOVER_TEXT))


class TonightAndTheChip(Wiring):
    """N-12: Tonight's first sentence and the queue chip compare like with like."""

    def test_the_first_sentence_counts_the_signed_in_sites_too(self):
        engine.save_pacing(self.store, engine.load_profile(), company_cooldown_days=0)
        self.on()
        for i in range(1, 4):
            self.job(i, company="Firm %d" % i)
        got = forecast.tonight(self.store)
        self.assertEqual(got["ready"], 0)                               # counts.READY: the pool's own
        self.assertEqual(got["signed_in"]["ready"], 3)
        self.assertEqual(got["sentences"][0], "3 jobs are ready to apply to (3 of them on your signed-in sites).")
        self.assertIn("Naukri, where jobwatch applies in your signed-in session: 3 jobs ready", " ".join(got["sentences"]))

    def test_the_chip_s_pool_numbers_are_the_pool_s_and_the_lanes_come_apart(self):
        self.on()
        release = threading.Event()
        self.addCleanup(release.set)
        self.flow.before = lambda page, kw: release.wait(5) and None
        self.send(self.job(1))
        self.send(self.job(2, company="Globex"))
        self.assertTrue(wait_until(lambda: self.lanes.lane("naukri").status()["running"]))
        q = engine.queue_status(self.store)
        self.assertEqual(q["auto"], {"queued": 0, "running": 0, "waiting_refill": False})
        self.assertEqual(q["lanes"], {"queued": 1, "running": 1})
        self.assertEqual(q["caps"]["auto"], engine.AUTO_QUEUE_CAP)
        release.set()
        self.wait()
        self.assertEqual(engine.queue_status(self.store)["lanes"], {"queued": 0, "running": 0})
