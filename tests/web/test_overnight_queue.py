"""Overnight safety of the apply queue: a clean stop never spends a waiting job's attempts, a sleep of the computer is not a job's
time limit and does not count against a site, and a re-check that cannot run holds the job. Fake apply API, fake clocks; no
browser, no network, nothing is submitted anywhere. Fictional companies only."""
from __future__ import annotations

import threading
import time
from datetime import datetime, timedelta
from unittest import mock

from jobwatch import engine, guards
from jobwatch.db import STALE_QUEUED_NOTE

from tests.web.test_applyqueue import COMPANIES, QueueBase, wait_for
from tests.web.test_apply_window import NIGHT_TEXT, ClosedBase


def attempts(store, jid):
    rows = store.application_history(jid, 500)
    return sum(r["status"] == "QUEUED" for r in rows) - sum(r["status"] == "ERROR" and r["note"] == STALE_QUEUED_NOTE for r in rows)


class CleanStop(ClosedBase):
    def eligible(self):
        retry_before = (datetime.now() - timedelta(seconds=engine.RETRY_BACKOFF_S)).isoformat(timespec="seconds")
        return {r["id"] for r in self.store.apply_candidates(["greenhouse"], retry_before=retry_before,
                                                             max_attempts=engine.APPLY_RETRIES + 1)}

    def test_five_stops_and_restarts_spend_no_attempt_and_the_jobs_stay_eligible(self):
        ids = self.jobs(3)
        for _ in range(5):
            self.assertTrue(set(ids) <= self.eligible() | {j for j in ids if not self.store.application_history(j)})
            self.assertTrue(all(self.auto(j) for j in ids))
            self.assertTrue(wait_for(lambda: self.hold() == NIGHT_TEXT))
            self.assertTrue(engine.APPLY.stop(5))
            self.assertEqual([self.store.get_job(j)["app_note"] for j in ids], [STALE_QUEUED_NOTE] * 3)
        self.assertEqual(self.rec.calls, [])
        self.assertEqual([attempts(self.store, j) for j in ids], [0, 0, 0])
        self.assertEqual(set(ids) & self.eligible(), set(ids), "still picked up again at once")
        self.assertEqual({e["kind"] for j in ids for e in self.store.application_events(j)}, {"queued", "released"})


class SleepBase(QueueBase):
    def setUp(self):
        super().setUp()
        engine.save_profile(self.auto_profile(cap=50))
        self.store.set_setting("apply_workers", 1)
        self.store.set_setting("apply_job_timeout_s", 30)
        self.jump = 0.0
        saved = (engine.APPLY.wall_clock, engine.APPLY.mono_clock)
        engine.APPLY.wall_clock = lambda: time.time() + self.jump
        engine.APPLY.mono_clock = lambda: time.monotonic() + self.jump
        self.addCleanup(lambda: setattr(engine.APPLY, "wall_clock", saved[0]) or setattr(engine.APPLY, "mono_clock", saved[1]))
        self.slept = threading.Event()

    def sleep_during_the_job(self, result):
        def hook(job):
            self.jump += 2 * 3600
            time.sleep(0.5)                 # several watchdog rounds see the jump
            self.slept.set()
            self.gate.wait(5)
            return result
        self.rec.hook = hook


class SleepGap(SleepBase):
    """The computer sleeps for two hours while one unattended job runs: both fake clocks jump, as on Windows."""

    def test_a_job_running_across_a_sleep_is_not_timed_out(self):
        self.sleep_during_the_job(("SUBMITTED", "auto-submitted"))
        jid = self.strong(1, COMPANIES[0])
        self.assertTrue(self.auto(jid))
        self.assertTrue(self.slept.wait(5))
        self.assertEqual(self.status_of(jid), "QUEUED", "the watchdog did not count the sleep")
        self.gate.set()
        self.assertTrue(engine.APPLY.wait_idle(10))
        self.assertEqual(self.status_of(jid), "SUBMITTED")
        self.assertFalse(any("apply watchdog" in e["message"] for e in self.store.recent_events(50)))

    def test_a_site_failure_right_after_a_sleep_does_not_count_for_the_breaker(self):
        self.sleep_during_the_job(("ERROR", "TimeoutError: the page did not respond"))
        jid = self.strong(1, COMPANIES[0])
        self.auto(jid)
        self.assertTrue(self.slept.wait(5))
        self.gate.set()
        self.assertTrue(engine.APPLY.wait_idle(10))
        self.assertEqual(self.status_of(jid), "ERROR")
        self.assertEqual(engine.APPLY.breakers(), {})

    def test_the_same_failure_without_a_sleep_counts(self):
        self.rec.result = ("ERROR", "TimeoutError: the page did not respond")
        jid = self.strong(1, COMPANIES[0])
        self.auto(jid)
        self.assertTrue(engine.APPLY.wait_idle(10))
        self.assertEqual([b["fails"] for b in engine.APPLY.breakers().values()], [1])

    def test_a_job_that_really_hangs_after_waking_still_times_out(self):
        self.store.set_setting("apply_job_timeout_s", 30)
        released = threading.Event()

        def hook(job):
            self.jump += 2 * 3600
            time.sleep(0.5)
            self.jump += 31                 # then 31 s pass on both clocks without a sleep
            released.wait(5)
            return ("SUBMITTED", "auto-submitted")
        self.rec.hook = hook
        jid = self.strong(1, COMPANIES[0])
        self.auto(jid)
        self.assertTrue(wait_for(lambda: self.status_of(jid) == "ERROR", 5))
        self.assertTrue(self.store.get_job(jid)["app_note"].startswith("stopped after"))
        released.set()
        self.assertTrue(engine.APPLY.wait_idle(10))


class SleepGapWallOnly(SleepBase):
    """Where the monotonic clock does not count a sleep (macOS, Linux) only the wall clock jumps: the deadline must not grow."""

    def setUp(self):
        super().setUp()
        self.mono_jump = 0.0
        engine.APPLY.mono_clock = lambda: time.monotonic() + self.mono_jump

    def test_a_hang_after_waking_still_times_out(self):
        released = threading.Event()

        def hook(job):
            self.jump += 2 * 3600
            time.sleep(0.5)
            self.mono_jump += 31
            released.wait(5)
            return ("SUBMITTED", "auto-submitted")
        self.rec.hook = hook
        jid = self.strong(1, COMPANIES[0])
        self.auto(jid)
        self.assertTrue(wait_for(lambda: self.status_of(jid) == "ERROR", 5), "the sleep did not buy the job two more hours")
        released.set()
        self.assertTrue(engine.APPLY.wait_idle(10))


class PreSubmitRunner:
    """run_apply that asks pre_submit right before its (fake) Submit and returns SUBMITTED only when nothing held it."""

    def __init__(self):
        self.submitted = []

    def __call__(self, job, answers, *, auto_submit, on_event=lambda l, m: None, headless=False, unattended=False,
                 strict_captcha=False, pre_submit=None):
        held = pre_submit("Apply for this job") if pre_submit else None
        if held:
            return held
        self.submitted.append(job["id"])
        return "SUBMITTED", "auto-submitted"


class FailClosed(QueueBase):
    def setUp(self):
        super().setUp()
        engine.save_profile(self.auto_profile(cap=50))
        self.runner = PreSubmitRunner()
        self.apply.run_apply = self.runner
        engine._failing.clear()
        self.addCleanup(engine._failing.clear)
        self.addCleanup(engine._profile_problem.update, error="", told="")

    def test_a_failing_fit_check_at_take_time_holds_the_job(self):
        jid = self.strong(1, COMPANIES[0])
        with mock.patch.object(engine, "refit", side_effect=RuntimeError("scorer broke")):
            self.assertTrue(self.auto(jid))
            self.assertTrue(engine.APPLY.wait_idle(10))
        job = self.store.get_job(jid)
        self.assertEqual((job["app_status"], job["app_note"]),
                         ("ERROR", "could not check that this job still fits your profile, left for later"))
        self.assertEqual(self.runner.submitted, [])
        self.assertEqual(engine.APPLY.breakers(), {}, "our own failure never pauses a site")

    def test_a_re_check_that_raises_right_before_submit_holds_the_job(self):
        jid = self.strong(1, COMPANIES[0])
        real, calls = guards.recheck, []

        def flaky(*a, **k):
            calls.append(1)
            if len(calls) > 1:
                raise RuntimeError("store went away")
            return real(*a, **k)

        with mock.patch.object(guards, "recheck", flaky), mock.patch.object(guards, "posting_state", return_value=guards.LIVE):
            self.assertTrue(self.auto(jid))
            self.assertTrue(engine.APPLY.wait_idle(10))
        self.assertEqual(len(calls), 2)
        self.assertEqual(self.runner.submitted, [])
        self.assertEqual(self.store.get_job(jid)["app_note"], guards.CHECK_FAILED_NOTE)
        self.assertTrue(any("could not re-check job" in e["message"] for e in self.store.recent_events(20)))

    def test_an_unreadable_profile_holds_waiting_jobs_instead_of_using_defaults(self):
        jid = self.strong(1, COMPANIES[0])
        engine.APPLY.cap_poll_s = 60.0
        from jobwatch import paths
        paths.profile_path().write_text("{ not json", encoding="utf-8")
        self.assertTrue(self.auto(jid))
        self.assertTrue(wait_for(lambda: engine.APPLY.status()["lanes"]["unattended"]["hold"] == engine.CAP_CHECK_FAILED))
        self.assertEqual(self.status_of(jid), "QUEUED")
        self.assertEqual(self.runner.submitted, [])
        self.assertEqual(sum(e["message"] == engine.CAP_CHECK_FAILED for e in self.store.recent_events(50)), 1)

    def test_a_job_you_started_yourself_is_not_held_by_a_failing_check(self):
        jid = self.strong(1, COMPANIES[0])
        with mock.patch.object(guards, "recheck", side_effect=RuntimeError("x")):
            from jobwatch import applyqueue
            self.assertTrue(applyqueue._recheck(self.store, jid, False, {}, time.time()).ok)
            self.assertEqual(applyqueue._recheck(self.store, jid, True, {}, time.time()).code, guards.CHECK_FAILED)
            self.assertEqual(applyqueue._recheck(self.store, jid, False, {}, time.time(), answered=True).code,
                             guards.CHECK_FAILED)


if __name__ == "__main__":
    import unittest
    unittest.main()
