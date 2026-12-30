"""The apply queue around Greenhouse's emailed code step: a run that ended at it after jobwatch's Submit leaves the Submit
marker as no press (submit_clicked False, no daily-cap place, not in Applied today) and Clear checks takes the job without
Apply again anyway; only Clear checks presses Greenhouse's first Submit (a complete form whose last row is the code step, never
in practice mode); an unattended run keeps the code step open only in the awake hours, with a visible browser, and says so
loudly."""
from __future__ import annotations

import unittest
from unittest import mock

from jobwatch import counts, engine, notify, sitting
from jobwatch.applyqueue import PERSON, SITTING
from jobwatch.apply import runner
from jobwatch.models import Profile
from tests.web.helpers import Base, Q, WebBase


def greenhouse(source):
    return source == "greenhouse"


class QueueBase(Base):
    def setUp(self):
        super().setUp()
        engine.save_profile(Profile(current_title="Engineer", auto_apply=True, auto_submit=True, max_apply_per_day=10))
        self.calls, self.result, self.press = [], ("NEEDS_HUMAN", runner.GH_CODE_NOTE), True

        def run_apply(job, answers, *, auto_submit, on_event=lambda lvl, msg: None, headless=False, attended=False,
                      code_wait=False, on_record=None, unattended=False, **kw):
            self.calls.append({"job_id": job["id"], "auto_submit": auto_submit, "code_wait": code_wait, "headless": headless,
                               "unattended": unattended})
            if auto_submit and self.press and on_record is not None:
                on_record("submitting", {"url": "https://job-boards.greenhouse.io/acme/jobs/1"})
                if code_wait:
                    on_record("waiting", {"seconds": runner.GH_HOLD_S, "check": "code"})
            return self.result
        self.apply.run_apply = run_apply

    def go(self, jid, **kw):
        self.assertTrue(engine.APPLY.submit(self.store, jid, **kw))
        self.assertTrue(engine.APPLY.wait_idle(10))


class GreenhouseQueueTest(QueueBase):

    def test_the_code_step_after_our_submit_is_not_sent_anywhere(self):
        jid = self.add_job(1, "Backend Engineer")
        self.go(jid, auto_submit=True, origin="ui")
        hist = [(h["status"], h["note"]) for h in reversed(self.store.application_history(jid, 10))]
        self.assertEqual(hist[-3:][0][0], "UNCONFIRMED")                         # the marker written before the press
        self.assertEqual(hist[-2:], [("ERROR", __import__("jobwatch.sessionlane", fromlist=["x"]).NOTHING_SENT_NOTE),
                                     ("NEEDS_HUMAN", runner.GH_CODE_NOTE)])
        self.assertFalse(engine.submit_clicked(self.store, jid))
        self.assertEqual(counts.cap_count(self.store, engine.load_profile()), 0)
        self.assertEqual(counts.today_counts(self.store)["applied"], 0)
        self.assertEqual(sitting.human_jobs(self.store, greenhouse)["open"], [jid])     # no Apply again anyway needed

    def test_any_other_code_step_still_counts_as_possibly_sent(self):
        self.result = ("NEEDS_HUMAN", "missing: an emailed security code step showed after Submit; open the posting and finish "
                                      "the application yourself [code]")
        jid = self.add_job(1, "Backend Engineer")
        self.go(jid, auto_submit=True, origin="ui")
        self.assertTrue(engine.submit_clicked(self.store, jid))
        self.assertEqual(counts.cap_count(self.store, engine.load_profile()), 1)

    def test_only_clear_checks_presses_greenhouse_s_first_submit(self):
        jid = self.add_job(1, "Backend Engineer")
        self.store.set_application(jid, "NEEDS_HUMAN", runner.GH_CODE_NOTE)
        self.result = ("SUBMITTED", "submitted by you")
        self.go(jid, auto_submit=False, origin=SITTING)
        self.assertEqual((self.calls[-1]["auto_submit"], self.calls[-1]["code_wait"]), (True, True))
        others = [(PERSON, runner.GH_CODE_NOTE, []), (SITTING, "missing: a CAPTCHA / human verification page is showing "
                                                             "(only a person may solve it) [captcha]", []),
                  (SITTING, runner.GH_CODE_NOTE, [Q("Why do you want to work with us?", "textarea")])]
        for i, (origin, note, missing) in enumerate(others, 2):
            with self.subTest(origin=origin, note=note[:20], missing=bool(missing)):
                j = self.add_job(i, "Backend Engineer", token="t%d" % i)
                self.store.set_application(j, "NEEDS_HUMAN", note)
                self.apply.missing = missing
                self.result = ("FILLED", "filled, not submitted")
                self.go(j, auto_submit=False, origin=origin)
                self.assertEqual((self.calls[-1]["auto_submit"], self.calls[-1]["code_wait"]), (False, False))
        self.apply.missing = []
        self.store.set_setting("rehearsal", 1)                                   # practice mode: nothing is pressed
        j = self.add_job(9, "Backend Engineer", token="t9")
        self.store.set_application(j, "NEEDS_HUMAN", runner.GH_CODE_NOTE)
        self.go(j, auto_submit=False, origin=SITTING)
        self.assertEqual((self.calls[-1]["auto_submit"], self.calls[-1]["code_wait"]), (False, False))

    def test_an_unattended_run_holds_the_code_step_only_awake_and_visible(self):
        from jobwatch import awake as _awake
        notify.clear_feed()
        for i, (awake, opted, headless, want) in enumerate(((True, True, 0, True), (False, True, 0, False),
                                                             (True, False, 0, False)), 1):     # the follow-up is opt-in
            with self.subTest(awake=awake, opted=opted, headless=headless):
                _awake.set_follow_up(self.store, opted)
                self.store.set_setting("apply_headless", headless)
                jid = self.add_job(i, "Backend Engineer", token="u%d" % i)
                with mock.patch("jobwatch.awake.now", lambda store, when=None, a=awake: a), \
                        mock.patch.object(engine.APPLY, "sleep", lambda seconds: None):
                    self.go(jid, auto_submit=True, origin="answered", priority=True)
                call = [c for c in self.calls if c["job_id"] == jid][-1]
                self.assertEqual((call["unattended"], call["code_wait"]), (True, want))
        loud = [a for a in notify.alerts_since(0) if "Needs you now" in str(a.get("title"))]
        self.assertEqual(len(loud), 1)
        self.assertIn("Greenhouse emailed you a code for Backend Engineer", str(loud[0].get("message") or loud[0]))


class AwakeHoursTest(unittest.TestCase):
    def test_hours_default_cross_midnight_and_all_day(self):
        from datetime import datetime
        from jobwatch import awake

        class Store(dict):
            def get_setting(self, k, d=None):
                return self.get(k, d)

            def set_setting(self, k, v):
                self[k] = v
        st = Store()
        self.assertEqual(awake.hours(st), (8, 23))
        self.assertEqual([awake.now(st, datetime(2026, 12, 29, h)) for h in (7, 8, 22, 23)], [False, True, True, False])
        awake.save(st, "22", "6")
        self.assertEqual([awake.now(st, datetime(2026, 12, 29, h)) for h in (21, 22, 2, 6)], [False, True, True, False])
        awake.save(st, 5, 5)
        self.assertTrue(awake.now(st, datetime(2026, 12, 29, 3)))
        with self.assertRaises(ValueError):
            awake.save(st, 24, 1)
        st[awake.FROM_KEY] = "junk"
        self.assertEqual(awake.hours(st)[0], 8)


class AwakeSettingsTest(WebBase):
    def test_settings_shows_and_saves_the_awake_hours(self):
        from jobwatch import awake
        body = self.get("/settings")[2]
        self.assertIn('name="awake_from"', body)
        self.assertIn('name="awake_to"', body)
        self.assertIn("usually awake from", body)
        s, _h, _b = self.post("/settings/pacing", {"awake_from": "7", "awake_to": "22"})
        self.assertEqual(s, 303)
        self.assertEqual(awake.hours(self.store), (7, 22))
        self.assertRegex(self.get("/settings")[2], r'<option value="7" selected>07:00</option>')


class FollowUpTest(QueueBase):
    """A headless unattended run that ends at Greenhouse's code step gets ONE visible follow-up run in the awake hours."""

    def setUp(self):
        super().setUp()
        __import__("jobwatch.awake", fromlist=["x"]).set_follow_up(self.store, True)    # opt-in (Settings, Advanced)
        for target, name, value in ((__import__("jobwatch.awake", fromlist=["x"]), "now", lambda store, when=None: True),
                                    (engine.APPLY, "sleep", lambda seconds: None)):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)

    def coded(self, i=1):
        jid = self.add_job(i, "Backend Engineer", token="f%d" % i)
        self.store.set_application(jid, "NEEDS_HUMAN", runner.GH_CODE_NOTE)
        return jid

    def test_a_headless_code_step_opens_one_visible_run_that_presses_and_holds_and_never_loops(self):
        from jobwatch.applyqueue import FOLLOW_UP_KEY
        jid = self.add_job(1, "Backend Engineer")
        self.go(jid, auto_submit=True, origin="answered", priority=True)
        self.assertEqual([(c["unattended"], c["headless"], c["auto_submit"], c["code_wait"]) for c in self.calls],
                         [(True, True, True, False), (False, False, True, True)])     # the follow-up ended at a code step too
        self.assertFalse(runner._GH_HOLD.locked())
        self.assertIn(str(jid), self.store.get_setting(FOLLOW_UP_KEY, {}))
        self.assertEqual(self.store.get_job(jid)["app_note"], runner.GH_CODE_NOTE)
        self.assertFalse(engine.submit_clicked(self.store, jid))
        self.go(jid, auto_submit=True, origin="answered", priority=True)          # the same awake period: no second one
        self.assertEqual(len(self.calls), 3)

    def test_a_visible_unattended_run_keeps_its_own_hold_and_starts_no_follow_up(self):
        self.store.set_setting("apply_headless", 0)
        jid = self.add_job(1, "Backend Engineer")
        self.go(jid, auto_submit=True, origin="answered", priority=True)
        self.assertEqual([(c["unattended"], c["code_wait"]) for c in self.calls], [(True, True)])

    def test_each_rule_that_keeps_the_job_for_clear_checks(self):
        cases = (("asleep", mock.patch("jobwatch.awake.now", lambda store, when=None: False)),
                 ("review mode", mock.patch.object(engine, "auto_mode", lambda profile: "review")),
                 ("applying hours closed", mock.patch.object(engine, "apply_window_open", lambda store, when=None: False)),
                 ("practice mode", mock.patch.object(engine, "practice_on", lambda store: True)))
        for i, (why, patch) in enumerate(cases, 1):
            with self.subTest(why=why), patch:
                self.assertFalse(engine.APPLY._gh_follow_up(self.store, self.store.get_job(self.coded(i))))
        self.assertTrue(runner._GH_HOLD.acquire(blocking=False))                 # another code-step window is open
        try:
            self.assertFalse(engine.APPLY._gh_follow_up(self.store, self.store.get_job(self.coded(9))))
        finally:
            runner._GH_HOLD.release()
        self.assertTrue(engine.APPLY.wait_idle(10))
        self.assertEqual(self.calls, [])

    def test_one_window_at_a_time_and_once_per_job_and_period(self):
        import threading
        a, b = self.coded(1), self.coded(2)
        release, fake = threading.Event(), self.apply.run_apply

        def held(job, answers, **kw):           # the visible run stays open until the checks below are done
            release.wait(5)
            return fake(job, answers, **kw)
        self.apply.run_apply = held
        self.assertTrue(engine.APPLY._gh_follow_up(self.store, self.store.get_job(a)))
        self.assertTrue(runner._GH_HOLD.locked())                                # held from the start of the visible run
        self.assertFalse(engine.APPLY._gh_follow_up(self.store, self.store.get_job(b)))    # never a second window
        release.set()
        self.assertTrue(engine.APPLY.wait_idle(10))
        self.assertFalse(runner._GH_HOLD.locked())
        self.assertFalse(engine.APPLY._gh_follow_up(self.store, self.store.get_job(a)))    # same job, same period
        with mock.patch("jobwatch.awake.period", lambda store, when=None: "2026-12-31@8"):
            self.assertTrue(engine.APPLY._gh_follow_up(self.store, self.store.get_job(a)))
            self.assertTrue(engine.APPLY.wait_idle(10))
        self.assertEqual([c["job_id"] for c in self.calls], [a, a])
        self.assertTrue(all(not c["unattended"] and not c["headless"] for c in self.calls))


class Review8QueueTest(QueueBase):
    def coded(self, i):
        jid = self.add_job(i, "Backend Engineer", token="r%d" % i)
        self.store.set_application(jid, "NEEDS_HUMAN", runner.GH_CODE_NOTE)
        return jid

    def test_clear_checks_presses_only_in_auto_mode_read_when_the_run_starts(self):
        engine.save_profile(Profile(current_title="Engineer", auto_apply=True, auto_submit=False))      # Review mode
        self.go(self.coded(1), auto_submit=False, origin=SITTING)
        self.assertEqual((self.calls[-1]["auto_submit"], self.calls[-1]["code_wait"]), (False, False))
        engine.save_profile(Profile(current_title="Engineer", auto_apply=False, auto_submit=False))     # off
        self.go(self.coded(2), auto_submit=False, origin=SITTING)
        self.assertEqual((self.calls[-1]["auto_submit"], self.calls[-1]["code_wait"]), (False, False))
        engine.save_profile(Profile(current_title="Engineer", auto_apply=True, auto_submit=True))       # Auto mode
        self.go(self.coded(3), auto_submit=False, origin=SITTING)
        self.assertEqual((self.calls[-1]["auto_submit"], self.calls[-1]["code_wait"]), (True, True))

    def test_a_follow_up_checks_mode_hours_and_awake_again_when_it_starts(self):
        from jobwatch.applyqueue import FOLLOW_UP
        __import__("jobwatch.awake", fromlist=["x"]).set_follow_up(self.store, True)
        cases = (("asleep", mock.patch("jobwatch.awake.now", lambda store, when=None: False)),
                 ("review mode", mock.patch.object(engine, "auto_mode", lambda profile: "review")),
                 ("applying hours closed", mock.patch.object(engine, "apply_window_open", lambda store, when=None: False)),
                 ("practice mode", mock.patch.object(engine, "practice_on", lambda store: True)))
        for i, (why, patch) in enumerate(cases, 1):
            with self.subTest(why=why), patch, mock.patch("jobwatch.awake.now", lambda store, when=None: why != "asleep"):
                jid = self.coded(i)
                self.assertTrue(runner._GH_HOLD.acquire(blocking=False))      # as _gh_follow_up takes it for the run
                engine.APPLY._gh_holder = jid
                self.go(jid, auto_submit=False, origin=FOLLOW_UP)
                job = self.store.get_job(jid)
                self.assertEqual((job["app_status"], job["app_note"]), ("NEEDS_HUMAN", runner.GH_CODE_NOTE))
                self.assertFalse(runner._GH_HOLD.locked())
        self.assertEqual(self.calls, [])

    def test_the_slot_is_freed_exactly_once(self):
        from jobwatch.applyqueue import FOLLOW_UP
        self.assertTrue(runner._GH_HOLD.acquire(blocking=False))
        engine.APPLY._gh_holder = 5
        with engine.APPLY._lock:
            engine.APPLY._done_locked(5, FOLLOW_UP)                           # the follow-up ended (or was cancelled)
        self.assertFalse(runner._GH_HOLD.locked())
        self.assertTrue(runner._GH_HOLD.acquire(blocking=False))              # another window holds it now
        try:
            with engine.APPLY._lock:
                engine.APPLY._done_locked(5, FOLLOW_UP)                       # stop() dropping the same item again
            self.assertTrue(runner._GH_HOLD.locked())
        finally:
            runner._GH_HOLD.release()


class AwakeSettingsMessagesTest(WebBase):
    def test_same_hour_means_all_day_and_one_hour_alone_is_refused_plainly(self):
        from jobwatch import awake
        self.assertIn("same hour", self.get("/settings")[2])
        self.post("/settings/pacing", {"awake_from": "7"})
        self.assertIn("both", self.app._flash[0])
        self.assertEqual(awake.hours(self.store), awake.DEFAULT)
