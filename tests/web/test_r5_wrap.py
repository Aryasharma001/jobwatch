"""Signed-in sites, the wrap-up of review 5 (2026-12-29): the pool's own Submit marker takes the lanes' cap lock (N-9), a press
that sent nothing uses no place of the daily cap and is no Submit click, its own line in the job log, the Settings rows' words
(the per-site count, a stuck window, a host that is off), and the lane's watch for a sign-in box. Fakes only: no browser, no
network, nothing is submitted anywhere. Fictional companies only."""
from __future__ import annotations

import re
import threading
import unittest
from unittest import mock

from jobwatch import counts, engine, linkedinlane, record, sessionlane, sessions
from jobwatch.applyqueue import SUBMIT_CLICKED_NOTE
from jobwatch.apply import runner as real_runner
from jobwatch.db import STALE_QUEUED_NOTE
from jobwatch.web.routes import sessions as sessions_routes
from jobwatch.web.views import _sessions as view

from tests.apply import session_fakes as F
from tests.web.pages.test_sessions_ui import actions_of, row_html, state
from tests.web.test_applyqueue import QueueBase
from tests.web.test_sessions_engine import Wiring

NOT_STORED = ("missing: the application log could not be written before Submit, so Submit was not clicked; check the form "
              "and submit it yourself [needs review]")      # runner.run_apply when the "submitting" record was refused
CAP_UNSENT = linkedinlane.UNSENT_NOTE.format(why=linkedinlane.UNSENT_WHY["cap"])
NAUKRI_JOB = "https://www.naukri.com/job-listings-backend-engineer-acme-123456789012"


class MarkRunner:
    """runner.run_apply's Submit step: waits on `gate`, then hands over the "submitting" record through runner._emit and presses
    only when it was stored, as the runner does."""

    def __init__(self):
        self.started, self.gate, self.pressed = threading.Event(), threading.Event(), []

    def __call__(self, job, answers, *, auto_submit, on_event=lambda l, m: None, headless=False, unattended=False,
                 strict_captcha=False, should_stop=None, on_record=None):
        self.started.set()
        self.gate.wait(10)
        if not real_runner._emit(on_record, "submitting", {"url": "https://boards.example.com/acme/jobs/1"}):
            return "NEEDS_HUMAN", NOT_STORED
        self.pressed.append(job["id"])
        return "SUBMITTED", "auto-submitted"


class CheckedLock:
    """SUBMIT_LOCK for a test: records who takes it, and whether that thread held the apply queue's own lock then (the lock
    order is SUBMIT_LOCK first, then the queue's: cap_full reads the queue's status inside it)."""

    def __init__(self):
        self.inner, self.taken, self.bad = threading.Lock(), [], []

    def __enter__(self):
        free = engine.APPLY._lock.acquire(timeout=1.0)
        if free:
            engine.APPLY._lock.release()
        else:
            self.bad.append(threading.current_thread().name)
        self.inner.acquire()
        self.taken.append(threading.current_thread().name)
        return self

    def __exit__(self, *exc):
        self.inner.release()
        return False


class PoolMarkerCap(QueueBase):
    """N-9: the pool's Submit marker reads the daily cap again under linkedinlane.SUBMIT_LOCK, as the lanes' markers do."""

    def setUp(self):
        super().setUp()
        engine.save_profile(self.auto_profile(cap=1))
        self.run = MarkRunner()
        self.addCleanup(self.run.gate.set)
        self.apply.run_apply = self.run

    def rows(self, jid):
        return [(h["status"], h["note"]) for h in reversed(self.store.application_history(jid, 50))]

    def test_a_pick_between_the_lanes_two_reads_is_refused_at_the_pools_own_marker(self):
        lane_job, pool_job = self.strong(1, "Acme Corp"), self.strong(2, "Globex")
        real, me, picked = engine.daily_cap_reached, threading.current_thread(), threading.Event()

        def lane_reads_cap(store, running=0):
            if threading.current_thread() is me and not picked.is_set():     # the lane read the pool's workers already
                picked.set()
                self.assertTrue(self.auto(pool_job))
                self.assertTrue(self.run.started.wait(5))                   # the pool's own pick saw room
            return real(store, running)

        with mock.patch.object(engine, "daily_cap_reached", side_effect=lane_reads_cap):
            self.assertEqual(linkedinlane.refuse_submit(self.store, lane_job, True), "")
            self.assertTrue(picked.is_set())
            self.run.gate.set()
            self.assertTrue(engine.APPLY.wait_idle(10))
        self.assertEqual(self.run.pressed, [])
        self.assertEqual(engine.applied_today(self.store), 1)
        rows = self.rows(pool_job)
        self.assertEqual(rows[-1], ("ERROR", CAP_UNSENT))
        self.assertNotIn(("UNCONFIRMED", SUBMIT_CLICKED_NOTE), rows)
        self.assertEqual(sum(s == "QUEUED" for s, _n in rows), sum(r == ("ERROR", STALE_QUEUED_NOTE) for r in rows))  # no attempt
        self.assertEqual(self.store.attempts_since("2000-01-01"), [])

    def test_the_pools_marker_takes_the_cap_lock_without_its_own_and_the_last_place_is_its_own(self):
        jid = self.strong(1, "Acme Corp")
        lock = CheckedLock()
        with mock.patch.object(linkedinlane, "SUBMIT_LOCK", lock):
            self.assertTrue(self.auto(jid))
            self.assertTrue(self.run.started.wait(5))
            self.run.gate.set()
            self.assertTrue(engine.APPLY.wait_idle(10))
        self.assertEqual(len(lock.taken), 1)
        self.assertTrue(lock.taken[0].startswith("jobwatch-apply-job"), lock.taken)
        self.assertEqual(lock.bad, [])
        self.assertEqual(self.run.pressed, [jid])
        self.assertIn(("UNCONFIRMED", SUBMIT_CLICKED_NOTE), self.rows(jid))
        self.assertEqual(engine.applied_today(self.store), 1)

    def test_a_marker_the_lane_wrote_first_leaves_the_pool_job_waiting(self):
        lane_job, pool_job = self.strong(1, "Acme Corp"), self.strong(2, "Globex")
        self.assertTrue(self.auto(pool_job))
        self.assertTrue(self.run.started.wait(5))
        with linkedinlane.SUBMIT_LOCK:      # a lane's marker, taken before the pool's job was counted by anyone
            self.store.set_application(lane_job, "UNCONFIRMED", SUBMIT_CLICKED_NOTE)
        self.run.gate.set()
        self.assertTrue(engine.APPLY.wait_idle(10))
        self.assertEqual((self.run.pressed, engine.applied_today(self.store)), ([], 1))
        self.assertEqual(self.store.get_job(pool_job)["app_note"], CAP_UNSENT)


class NothingSent(QueueBase):
    """A Submit marker followed right away by the signed-in lane's NOTHING_SENT_NOTE row sent nothing: no place of the daily
    cap, no Submit click, its own kind in the job log."""

    def unsent_press(self, jid, then=()):
        self.store.set_application(jid, "QUEUED", "waiting to start")
        self.store.set_application(jid, "UNCONFIRMED", SUBMIT_CLICKED_NOTE)
        self.store.set_application(jid, "ERROR", sessionlane.NOTHING_SENT_NOTE)
        for status, note in then:
            self.store.set_application(jid, status, note)

    def test_a_press_that_sent_nothing_takes_no_place_of_the_cap(self):
        engine.save_profile(self.auto_profile(cap=1))
        jid = self.strong(1, "Acme Corp")
        self.unsent_press(jid, [("NEEDS_HUMAN", "missing: Notice period [unknown question]")])
        self.assertEqual(counts.cap_count(self.store), 0)
        self.assertEqual(engine.applied_today(self.store), 0)
        self.assertFalse(engine.daily_cap_reached(self.store))
        self.assertFalse(linkedinlane.counted_today(self.store, jid))
        self.assertEqual(counts.today_counts(self.store)["left"], 1)

    def test_a_later_marker_or_a_sent_row_still_counts(self):
        engine.save_profile(self.auto_profile(cap=5))
        again, sent, two = self.strong(1, "Acme Corp"), self.strong(2, "Globex"), self.strong(3, "Initech")
        self.unsent_press(again, [("UNCONFIRMED", SUBMIT_CLICKED_NOTE)])
        self.unsent_press(sent, [("UNCONFIRMED", SUBMIT_CLICKED_NOTE), ("SUBMITTED", "auto-submitted")])
        for status, note in (("QUEUED", "waiting to start"), ("UNCONFIRMED", SUBMIT_CLICKED_NOTE),
                             ("UNCONFIRMED", SUBMIT_CLICKED_NOTE), ("ERROR", sessionlane.NOTHING_SENT_NOTE)):
            self.store.set_application(two, status, note)       # two markers in a row, then nothing went out
        self.assertEqual(counts.cap_count(self.store), 2)
        self.assertEqual([linkedinlane.counted_today(self.store, j) for j in (again, sent, two)], [True, True, False])
        self.assertEqual([engine.submit_clicked(self.store, j) for j in (again, sent, two)], [True, True, False])

    def test_review_mode_still_counts_the_form_it_filled(self):
        engine.save_profile(self.auto_profile(cap=5, mode="review"))
        jid = self.strong(1, "Acme Corp")
        self.store.set_application(jid, "FILLED", "filled, waiting for your Submit click")
        self.unsent_press(jid)
        self.assertEqual(counts.cap_count(self.store), 1)
        self.assertTrue(linkedinlane.counted_today(self.store, jid))

    def test_the_cleared_job_takes_a_new_place_at_its_next_marker(self):
        engine.save_profile(self.auto_profile(cap=1))
        sent, cleared = self.strong(1, "Acme Corp"), self.strong(2, "Globex")
        self.store.set_application(sent, "SUBMITTED", "auto-submitted")
        self.unsent_press(cleared)
        self.assertEqual(engine.applied_today(self.store), 1)
        self.assertTrue(linkedinlane.cap_full(self.store, cleared))
        self.assertEqual(linkedinlane.refuse_submit(self.store, cleared, False), "cap")
        self.assertEqual(engine.applied_today(self.store), 1)

    def test_it_is_no_submit_click(self):
        jid = self.strong(1, "Acme Corp")
        self.unsent_press(jid)
        self.assertFalse(engine.submit_clicked(self.store, jid))
        self.store.set_application(jid, "UNCONFIRMED", "submitted, then stopped by the apply watchdog")
        self.assertTrue(engine.submit_clicked(self.store, jid))

    def test_its_job_log_line_is_not_a_failure(self):
        jid = self.strong(1, "Acme Corp")
        self.unsent_press(jid, [("ERROR", "TimeoutError: slow")])
        events = self.store.application_events(jid)
        self.assertEqual([e["kind"] for e in events], ["queued", "unconfirmed", "not_sent", "failed"])
        self.assertEqual(events[2]["text"], "nothing reached the site: after the press only a form or a sign-in box showed and no "
                                            "form request went out (jobwatch counts it as no press)")
        self.assertIn("not_sent", record.KINDS)
        self.assertEqual(record.status_kind("ERROR", sessionlane.NOTHING_SENT_NOTE), "not_sent")
        self.assertEqual(record.status_kind("ERROR", "not started: applying was stopped"), "released")
        self.assertEqual(record.status_kind("ERROR", "could not read the form"), "failed")
        self.assertEqual(record.status_text("ERROR", "could not read the form"), "could not read the form")


class AnsweredAfterNothingSent(Wiring):
    def test_a_job_whose_press_sent_nothing_goes_out_again_once_answered(self):
        self.on()
        jid = self.job(1)
        self.store.set_application(jid, "UNCONFIRMED", SUBMIT_CLICKED_NOTE)
        self.store.set_application(jid, "ERROR", sessionlane.NOTHING_SENT_NOTE)
        self.store.set_application(jid, "NEEDS_HUMAN", "missing: Notice period [unknown question]")
        out = engine.requeue_answered(self.store, [(jid, [])])
        self.assertEqual((out["queued"], out["kept"]), ([jid], []))
        self.wait()
        self.assertEqual(self.flow.calls[0]["job_id"], jid)

    def test_the_sites_own_count_skips_it_too(self):
        self.on()
        unsent, filled = self.job(1), self.job(2, company="Globex")
        for jid in (unsent, filled):
            self.store.set_application(jid, "UNCONFIRMED", SUBMIT_CLICKED_NOTE)
            self.store.set_application(jid, "ERROR", sessionlane.NOTHING_SENT_NOTE)
        self.store.set_application(filled, "FILLED", "filled on the site")
        self.assertEqual(sessions.today(self.store, "naukri"), 1)


class SettingsRows(unittest.TestCase):
    STUCK = sessions.STUCK_TEXT.format(label="Naukri")

    def test_the_per_site_count_reads_filled_or_sent(self):
        out = row_html(state(state="on", signed_in=True, today=3))
        self.assertIn(">3 of 20 filled or sent today<", out)
        self.assertIn("Filled or sent today, per day", out)
        self.assertNotIn("Applied today", out)

    def test_a_stuck_row_says_so_and_offers_no_sign_in_or_search(self):
        for kw in (dict(signed_in=True, search=True), dict(signed_in=False), dict(signing_in=True)):
            with self.subTest(**kw):
                out = row_html(state(state="on", stuck=True, state_text=self.STUCK, **kw)).replace("&#x27;", "'")
                self.assertRegex(out, r'<span class="stamp[^"]*">%s</span>' % re.escape(self.STUCK))
                self.assertEqual(actions_of(out), ["cap", "off"])
        out = row_html(state(state="on", signed_in=True, search=True))
        self.assertEqual(actions_of(out), ["cap", "signin", "search", "off"])

    def test_the_route_reads_the_stuck_lane(self):
        r = sessions_routes.site_state({"key": "naukri", "label": "Naukri", "state": "on", "stuck": True,
                                        "state_text": self.STUCK})
        self.assertEqual((r.stuck, r.state_text), (True, self.STUCK))
        self.assertEqual(view.state_word(r), self.STUCK)
        self.assertFalse(sessions_routes.site_state({"key": "naukri", "label": "Naukri", "state": "on"}).stuck)

    def test_an_off_host_says_its_jobs_wait_and_an_on_host_that_jobwatch_applies(self):
        off = view.SiteState(key="host:two.example", label="two.example", state="off", waiting=2)
        self.assertEqual(view.detail(off), "2 jobs wait on two.example. Turn it on and jobwatch applies to them in its own "
                                           "window; sign in there if it asks you to.")
        one = view.SiteState(key="host:one.example", label="one.example", state="asked", waiting=1)
        self.assertEqual(view.detail(one), "1 job waits on one.example. Turn it on and jobwatch applies to it in its own "
                                           "window; sign in there if it asks you to.")
        on = view.SiteState(key="host:two.example", label="two.example", state="on", signed_in=False, waiting=3)
        self.assertEqual(view.detail(on), "jobwatch applies to 3 jobs on two.example in its own window; sign in there if it "
                                          "asks you to.")
        board = view.SiteState(key="naukri", label="Naukri", state="off", waiting=2)
        self.assertEqual(view.detail(board), "2 jobs wait here.")


class Watch(unittest.TestCase):
    """The lane's watch: a sign-in box on the job's own site trips it, another host's page does not."""

    def page(self, url, password=0):
        p = F.FakeSitePage(password=password)
        p.url = url
        return p

    def test_a_watch_without_an_address_trips_on_a_sign_in_box_that_shows(self):
        watch = sessionlane._Watch(None)
        watch.page = self.page(NAUKRI_JOB)
        self.assertFalse(watch())
        watch.page.password = 1
        self.assertTrue(watch())

    def test_a_watch_of_a_site_trips_on_its_own_pages_only(self):
        watch = sessionlane._Watch(None, NAUKRI_JOB, "naukri")
        watch.page = self.page("https://login.initech.example/signin", password=1)
        self.assertFalse(watch())
        watch.page = self.page("https://www.naukri.com/nlogin/login", password=1)
        self.assertTrue(watch())


if __name__ == "__main__":
    unittest.main()
