"""Signed-in sites, the lane side of confirmation review 5 (2026-12-29): a filled form left to the owner keeps its window open
(F-9), a host site's notification (F-10), a page frozen inside a count (P0-5 residual), the pool's pick next to extension jobs
(N-9 residual), the job log's marker line (F-8) and Tonight's numbers (N-12). Fakes of tests/apply/session_fakes.py only: no
browser, no network, no real site."""
from __future__ import annotations

import threading
import time
from unittest import mock

from jobwatch import engine, forecast, notify, record, sessionlane, sessions
from jobwatch.apply import runner, siteflows
from jobwatch.applyqueue import SUBMIT_CLICKED_NOTE
from jobwatch.models import Fit, Profile
from jobwatch.web.views import _sessions as view

from tests.apply import session_fakes as F
from tests.web.helpers import mk_job
from tests.web.test_applyqueue import QueueBase
from tests.web.test_sessions_engine import Wiring

A = "host:acme.example"
LABEL_A = "acme.example"
REVIEW_NOTE = "filled the first page; the next steps and Submit are yours"


def wait_until(check, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.01)
    return False


class Request:
    def __init__(self, url, method="POST", resource_type="fetch"):
        self.url, self.method, self.resource_type = url, method, resource_type


class OwnerPage(F.FakeSitePage):
    """A job page the owner can finish: its body text, the request and navigation listeners the wait arms, and `closed`."""

    def __init__(self, body="Backend Engineer\nApply\nSubmit application", **kw):
        super().__init__(**kw)
        self.body, self.listeners = body, {}

    def inner_text(self, selector, timeout=None):
        if self.closed:
            raise RuntimeError("Target page, context or browser has been closed")
        return self.body

    def on(self, event, fn):
        self.listeners.setdefault(event, []).append(fn)

    def remove_listener(self, event, fn):
        self.listeners.get(event, []).remove(fn)

    def owner_sends(self, path="/apply/submit"):
        for fn in list(self.listeners.get("request", [])):
            fn(Request("https://" + runner._hostname(self.url) + path))

    def clicks(self):
        return [c for c in self.calls if c[0] in ("click", "press", "fill", "type")]


class OwnerWait(Wiring):
    """F-9: a fill left to the owner (Review mode, a handed-over site) keeps the site's window open for the owner; their own
    Submit is told by the person-completed rule (a form request, then the success wording); nothing is pressed meanwhile and
    the site's next job waits."""

    def setUp(self):
        super().setUp()
        self.page = OwnerPage()
        self.opener.pages[:] = [self.page]
        for name, value in (("OWNER_WAIT_S", 5.0),):
            p = mock.patch.object(sessionlane, name, value)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(runner, "POLL_S", 0.01)
        p.start()
        self.addCleanup(p.stop)
        self.on()
        self.flow.result = ("FILLED", REVIEW_NOTE)

    def ctx_open(self):
        return not self.page.closed

    def waiting(self, site="naukri"):
        return wait_until(lambda: self.lanes.lane(site).status()["hold"].startswith("jobwatch's"))

    def test_review_mode_keeps_the_window_open_and_the_owner_s_submit_is_recorded(self):
        self.mode("review")
        first, second = self.job(1), self.job(2, company="Globex")
        self.send(first, auto=False, origin="ui")
        self.send(second, auto=False, origin="ui")
        self.assertTrue(self.waiting())
        hold = self.lanes.lane("naukri").status()["hold"]
        self.assertEqual(hold, sessionlane.OWNER_WAIT_REASON.format(label="Naukri", at=hold.split("until ")[1].split(" ")[0]))
        self.assertTrue(self.ctx_open())                                    # the form is still there for the owner
        self.assertEqual([c["job_id"] for c in self.flow.calls], [first])  # the next job waits
        self.assertEqual(self.app(first)[0], "QUEUED")
        self.page.owner_sends()
        self.page.body = "Thank you for applying! Your application was submitted."
        self.wait()
        self.assertEqual(self.app(first), ("SUBMITTED", sessionlane.BY_YOU_NOTE))
        self.assertEqual(self.page.clicks(), [])                            # jobwatch pressed nothing
        self.assertEqual([c["job_id"] for c in self.flow.calls], [first, second])
        kinds = [e["kind"] for e in self.store.application_events(first)]
        self.assertIn("confirmation", kinds)
        self.assertFalse(self.lanes.lane("naukri").status()["hold"].startswith("jobwatch's Naukri window shows"))

    def test_success_wording_without_a_form_request_is_not_a_submit(self):
        self.mode("review")
        with mock.patch.object(sessionlane, "OWNER_WAIT_S", 0.3):
            jid = self.job(1)
            self.send(jid, auto=False, origin="ui")
            self.assertTrue(self.waiting())
            self.page.body = "Application submitted"
            self.wait()
        status, note = self.app(jid)
        self.assertEqual(status, "FILLED")
        self.assertTrue(note.startswith(REVIEW_NOTE), note)
        self.assertIn(sessionlane.OWNER_TIMEOUT_NOTE.format(label="Naukri", minutes=0), note)

    def test_the_owner_closing_the_window_leaves_it_filled_and_says_so(self):
        self.mode("review")
        jid = self.job(1)
        self.send(jid, auto=False, origin="ui")
        self.assertTrue(self.waiting())
        self.page.closed = True
        self.wait()
        self.assertEqual(self.app(jid), ("FILLED", REVIEW_NOTE + sessionlane.OWNER_CLOSED_NOTE.format(label="Naukri")))
        self.assertFalse(sessionlane.maybe_sent(self.store, jid))

    def test_a_handed_over_site_waits_too_and_the_owner_s_submit_opens_its_probe_again(self):
        engine.save_pacing(self.store, engine.load_profile(), company_cooldown_days=0)
        self.store.set_setting(siteflows.PROBE_PREFIX + "naukri", {"state": "handover"})
        self.flow.result = ("FILLED", siteflows.HANDOVER_NOTE.format(label="Naukri"))
        jid = self.job(1)
        self.send(jid)
        self.assertTrue(self.waiting())
        self.page.owner_sends()
        self.page.body = "We have received your application"
        self.wait()
        self.assertEqual(self.app(jid), ("SUBMITTED", sessionlane.BY_YOU_NOTE))
        self.assertEqual(siteflows.probe_state(self.store, "naukri"), "due")
        self.assertTrue(engine.submit_clicked(self.store, jid))

    def test_the_owner_is_told_when_the_form_is_ready_not_after_the_window_closed(self):
        self.mode("review")
        jid = self.job(1)
        self.send(jid, auto=False, origin="ui")
        self.assertTrue(self.waiting())
        ready = [a for a in notify.alerts_since(0) if a.get("job_id") == jid]
        self.assertEqual([a["title"] for a in ready], ["Ready to submit: Acme Corp"])
        self.page.closed = True
        self.wait()
        self.assertEqual([a["title"] for a in notify.alerts_since(0) if a.get("job_id") == jid], ["Ready to submit: Acme Corp"])

    def test_stopping_while_it_waits_closes_the_window_and_keeps_the_fill(self):
        self.mode("review")
        jid = self.job(1)
        self.send(jid, auto=False, origin="ui")
        self.assertTrue(self.waiting())
        self.assertTrue(self.lanes.cancel(jid))
        self.wait()
        status, note = self.app(jid)
        self.assertEqual(status, "FILLED")
        self.assertIn(sessionlane.OWNER_STOPPED_NOTE.format(label="Naukri"), note)
        self.assertEqual(self.page.clicks(), [])

    def test_a_run_whose_submit_the_lane_refused_does_not_wait(self):
        from jobwatch import linkedinlane
        self.mode("auto", max_apply_per_day=1)
        other = self.job(9, company="Initech")

        def place_taken(page, kw):          # another lane used the day's only place while this form was filled
            self.store.set_application(other, "SUBMITTED", "auto-submitted")
        self.flow.before, self.flow.submit = place_taken, True
        jid = self.job(1)
        self.send(jid)
        self.wait()
        self.assertEqual(self.flow.refused, 1)
        self.assertEqual(self.page.listeners.get("request", []), [])
        self.assertEqual(self.app(jid), ("ERROR", linkedinlane.UNSENT_NOTE.format(why="the daily limit was reached")))
        self.assertFalse(any(a.get("job_id") == jid for a in notify.alerts_since(0)))

    def test_the_owner_s_submit_after_a_jobwatch_press_is_theirs_and_decides_no_probe(self):
        engine.save_pacing(self.store, engine.load_profile(), company_cooldown_days=0)
        self.flow.submit = True
        self.flow.result = ("FILLED", siteflows.UNREAD_NOTE)
        jid = self.job(1)
        self.send(jid)
        self.assertTrue(self.waiting())
        self.page.owner_sends()
        self.page.body = "Thank you for your application"
        self.wait()
        self.assertEqual(self.flow.pressed, [self.page.url])
        self.assertEqual(self.app(jid), ("SUBMITTED", sessionlane.BY_YOU_NOTE))
        self.assertEqual(siteflows.probe_state(self.store, "naukri"), "due")
        self.assertFalse(engine.submitted_by_jobwatch(self.app(jid)[1]))

    def test_practice_fills_do_not_wait(self):
        self.store.set_setting("rehearsal", 1)
        jid = self.job(1)
        self.send(jid)
        self.wait()
        self.assertEqual(self.app(jid), ("FILLED", engine.PRACTICE_NOTE))
        self.assertEqual(self.page.listeners.get("request", []), [])


class HostNotification(Wiring):
    """F-10: a `host:` site whose sign-in need is unknown is never told to "Sign in there once"."""

    KEY = "host:acme.zohorecruit.com"

    def test_its_alert_says_jobwatch_opens_it_and_you_sign_in_only_if_asked(self):
        text = sessions.alert_text(self.KEY, 3)
        self.assertNotIn("Sign in there once", text)
        self.assertIn("jobwatch applies to 3 jobs on acme.zohorecruit.com in its own window; sign in there if it asks you to.",
                      text)
        entry = sessions.alert(self.store, self.KEY, 3)
        self.assertFalse(entry["title"].startswith("Sign in"), entry["title"])
        self.assertIn("Sign in there once", sessions.alert_text("naukri", 3))      # a board does ask for a sign-in
        self.assertIn("Sign in there once", sessions.alert_text("host:acme.wd5.myworkdayjobs.com", 3))

    def test_the_hint_is_siteflows_own_and_the_card_reads_the_same(self):
        self.assertEqual(sessions.sign_in_hint(self.KEY), siteflows.sign_in_hint(self.KEY))
        self.assertEqual(sessions.sign_in_hint("naukri"), "")
        self.assertTrue(view.unknown_need(self.KEY))
        self.assertFalse(view.unknown_need("host:acme.wd5.myworkdayjobs.com"))
        self.assertEqual(view.unknown_need("host:acme.taleo.net"), bool(siteflows.sign_in_hint("host:acme.taleo.net")))

    def test_a_family_whose_tenants_may_need_no_sign_in_is_not_told_to_sign_in_to_each(self):
        items = [("host:acme.taleo.net", 2), ("host:globex.taleo.net", 1)]
        if all(siteflows.sign_in_hint(k) for k, _n in items):
            self.assertNotIn("Sign in to each once", sessions.family_text("Taleo", items))
            self.assertIn("sign in there if one asks you to", sessions.family_text("Taleo", items))
        self.assertIn("Sign in to each once",
                      sessions.family_text("Workday", [("host:acme.wd5.myworkdayjobs.com", 2)]))


class LinkedInRow(Wiring):
    """LinkedIn's probe (key "linkedin", linkedinlane) shows on its Settings row as every site's does, and turning it on
    again makes its next automatic application a test again."""

    def test_a_handed_over_linkedin_says_so_and_turning_it_on_again_resets_it(self):
        sessions.accept(self.store, "linkedin")
        self.store.set_setting(siteflows.PROBE_PREFIX + "linkedin", {"state": "handover"})
        row = {r["key"]: r for r in sessions.rows(self.store)}["linkedin"]
        self.assertEqual((row["probe"], row["state_text"]), ("handover", sessions.HANDOVER_TEXT))
        sessions.accept(self.store, "linkedin")
        self.assertEqual(siteflows.probe_state(self.store, "linkedin"), "due")


class FrozenCount:
    """A result page whose thread froze after it answered the title: every later timed call runs out, and a count waits for
    ever (Playwright's locator.count has no time limit)."""

    def __init__(self, gate):
        self.gate, self.asked, self.url = gate, 0, "https://wellfound.com/role/backend-engineer"
        self.counted = []

    def wait_for_function(self, expression, arg=None, timeout=None, polling=None):
        self.asked += 1
        if self.asked == 1:
            class Handle:
                def json_value(self):
                    return {"v": "Backend Engineer jobs"}

                def dispose(self):
                    pass
            return Handle()
        raise TimeoutError("Timeout %dms exceeded" % timeout)

    def _loc(self, what):
        page = self

        class Loc:
            def count(self):
                page.counted.append(what)
                page.gate.wait(30)
                return 0

            def nth(self, i):
                return self

            @property
            def first(self):
                return self

            def inner_text(self, timeout=None):
                raise TimeoutError("Timeout")
        return Loc()

    def locator(self, selector, **kw):
        return self._loc(selector)

    def get_by_role(self, role, **kw):
        return self._loc(role)

    def title(self):
        raise AssertionError("an untimed call on a frozen page")

    def evaluate(self, script, arg=None):
        raise AssertionError("an untimed call on a frozen page")


class FrozenInsideACount(Wiring):
    """P0-5 residual: a page that freezes after its title answered stops the search within the time limit, not after the
    11-minute watchdog, also inside a count; the sign-in check too."""

    def run_bounded(self, fn):
        box = {}

        def go():
            try:
                box["out"] = fn()
            except BaseException as e:
                box["error"] = e
        t = threading.Thread(target=go, daemon=True)
        t.start()
        t.join(3)
        return t.is_alive(), box

    def test_search_state_raises_frozen_instead_of_waiting_in_a_count(self):
        gate = threading.Event()
        self.addCleanup(gate.set)
        page = FrozenCount(gate)
        alive, box = self.run_bounded(lambda: sessionlane.search_state(sessionlane._Timed(page, 50), "wellfound"))
        self.assertFalse(alive, "search_state waited in a count: %s" % page.counted)
        self.assertIsInstance(box.get("error"), sessionlane._Frozen)
        self.assertEqual(page.counted, [])

    def test_the_sign_in_check_gives_up_on_a_frozen_home_page(self):
        gate = threading.Event()
        self.addCleanup(gate.set)
        page = FrozenCount(gate)
        page.asked = 1                                  # frozen from the first call on

        class Opener:
            def __call__(self, profile_dir):
                class Ctx:
                    pages = [page]

                    def __enter__(self):
                        return self

                    def __exit__(self, *a):
                        return False
                page.goto = lambda url, **kw: None
                page.wait_for_timeout = lambda ms: None
                return Ctx()
        with mock.patch.object(sessionlane, "ANSWER_MS", 50):
            alive, box = self.run_bounded(lambda: sessionlane.check_signed_in(Opener(), "x", "wellfound",
                                                                               "https://wellfound.com/"))
        self.assertFalse(alive, "the sign-in check waited in a count: %s" % page.counted)
        self.assertEqual(box.get("out"), "")


class Counting:
    def __init__(self):
        self.calls = 0

    def __call__(self, job, answers, *, auto_submit, on_event=lambda l, m: None, headless=False, unattended=False,
                 strict_captcha=False, should_stop=None, on_record=None):
        self.calls += 1          # a whole form fill happens here in the real runner
        if not runner._emit(on_record, "submitting", {"url": "https://boards.example.com/acme/jobs/1"}):
            return "NEEDS_HUMAN", "not stored"
        return "SUBMITTED", "auto-submitted"


class PoolPickAtTheCap(QueueBase):
    """N-9 residual: the pool's pick counts the jobs waiting for the browser extension as its Submit marker does, so no form
    is filled only to be refused at the marker."""

    def test_an_extension_job_holding_the_last_place_starts_no_pool_run(self):
        engine.save_profile(self.auto_profile(cap=2))
        done = self.strong(1, "Acme Corp")
        self.store.set_application(done, "SUBMITTED", "auto-submitted")
        waiting_ext = self.strong(2, "Initech")
        self.store.set_application(waiting_ext, "QUEUED", engine.EXT_QUEUED_NOTE)
        job = self.strong(3, "Globex")
        run = Counting()
        self.apply.run_apply = run
        with mock.patch.object(engine, "ext_waiting_ids", return_value=[waiting_ext]):
            engine.APPLY.submit(self.store, job, auto_submit=True, origin="auto")
            time.sleep(0.3)
            self.assertEqual(run.calls, 0)
            self.assertEqual(self.store.get_job(job)["app_status"], "QUEUED")
            self.assertIn("daily", engine.APPLY.status()["lanes"]["unattended"]["hold"].lower())
        engine.APPLY.stop(5)

    def test_without_extension_jobs_the_pick_still_takes_the_last_place(self):
        engine.save_profile(self.auto_profile(cap=2))
        self.store.set_application(self.strong(1, "Acme Corp"), "SUBMITTED", "auto-submitted")
        job = self.strong(3, "Globex")
        run = Counting()
        self.apply.run_apply = run
        with mock.patch.object(engine, "ext_waiting_ids", return_value=[]):
            engine.APPLY.submit(self.store, job, auto_submit=True, origin="auto")
            self.assertTrue(engine.APPLY.wait_idle(10))
        self.assertEqual((run.calls, self.store.get_job(job)["app_status"]), (1, "SUBMITTED"))


class MarkerLine(Wiring):
    """F-8: the job's log does not say "Submit was clicked" for the marker written before a press."""

    def test_the_marker_row_reads_as_a_press_that_could_send(self):
        from jobwatch.apply import generic
        self.assertEqual(record.MARKER_NOTE, SUBMIT_CLICKED_NOTE)
        self.assertEqual(record.PRESSED_TEXT, generic.PRESSED_CONTROL_NOTE)
        text = record.status_text("UNCONFIRMED", SUBMIT_CLICKED_NOTE)
        self.assertNotIn("Submit was clicked", text)
        self.assertIn("jobwatch pressed a control that could send this application", text)
        self.assertEqual(record.status_text("UNCONFIRMED", "submitted but no confirmation page was detected"),
                         "no confirmation seen: submitted but no confirmation page was detected")

    def test_a_step_press_then_an_error_does_not_say_submit_was_clicked(self):
        self.on()

        def step_then_error(page, kw):
            runner._emit(kw["on_record"], "submitting", {"url": page.url, "final": False,
                                                         "note": record.PRESSED_TEXT})
            return "ERROR", "TimeoutError: the page did not answer after Next"

        self.flow.before = step_then_error
        jid = self.job(1)
        self.send(jid)
        self.wait()
        self.assertEqual(self.app(jid), ("UNCONFIRMED", sessionlane.STEP_STOPPED_NOTE.format(label="Naukri")))
        self.assertTrue(sessionlane.maybe_sent(self.store, jid))
        self.flow.before = lambda page, kw: runner._emit(kw["on_record"], "submitting", {"url": page.url, "final": True}) \
            and ("ERROR", "TimeoutError: the page did not answer after Submit")
        other = self.job(2, company="Globex")
        self.send(other)
        self.wait()
        self.assertEqual(self.app(other), ("UNCONFIRMED", SUBMIT_CLICKED_NOTE))

    def test_a_press_that_sent_nothing_reads_press_then_not_sent(self):
        self.on()
        self.flow.submit = True

        def after(page, kw):
            runner._emit(kw["on_record"], "nothing_sent", {"url": page.url, "why": "form"})
            return "NEEDS_HUMAN", "missing: Notice period [unknown question]"

        self.flow.result = after
        jid = self.job(1)
        self.send(jid)
        self.wait()
        texts = [e["text"] for e in self.store.application_events(jid)]
        self.assertFalse(any("Submit was clicked" in t for t in texts), texts)
        i = next(n for n, t in enumerate(texts) if "could send this application" in t)
        self.assertTrue(texts[i + 1].startswith(record.NOT_SENT_TEXT), texts)


class TonightAddsUp(Wiring):
    """N-12: Tonight's first sentence and the signed-in sites' own sentences count the same ready jobs."""

    def test_a_signed_out_site_s_ready_jobs_are_named_in_its_sentence(self):
        engine.save_pacing(self.store, engine.load_profile(), company_cooldown_days=0)
        self.on()
        sessions.accept(self.store, "instahyre")
        for i in range(1, 4):
            self.job(i, company="Firm %d" % i)
        j = mk_job(9, "Backend Engineer", source="instahyre", token="instahyre", company="Firm 9")
        j.url, j.apply_url = "https://www.instahyre.com/job-900009-backend-engineer/", ""
        self.store.upsert_jobs([j], [Fit("strong", 90)])
        sessions.mark_signed_out(self.store, "instahyre")
        got = forecast.tonight(self.store)
        self.assertEqual(got["sentences"][0], "4 jobs are ready to apply to (4 of them on your signed-in sites).")
        joined = " ".join(got["sentences"])
        self.assertIn("Naukri, where jobwatch applies in your signed-in session: 3 jobs ready", joined)
        self.assertIn("jobwatch's Instahyre window is signed out: nothing goes out there until you sign in again (Settings, "
                      "Signed-in sites); 1 job ready there waits for that.", joined)
        sessions.mark_signed_in(self.store, "instahyre")
        sessions.pause(self.store, "instahyre", time.time())
        joined = " ".join(forecast.tonight(self.store)["sentences"])
        self.assertRegex(joined, r"Instahyre showed a security check: nothing goes out there until \d\d:\d\d; 1 job ready "
                                 r"there waits for that\.")
