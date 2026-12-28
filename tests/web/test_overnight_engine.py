"""Overnight rules of the engine: the daily cap counts per night when the applying hours cross midnight, safety checks that cannot
run fail closed with one plain event, a stalled Auto mode is reported once, and a job whose Submit was clicked is never run again
without your say. Fake clock, fake apply API; no browser, no network, nothing is submitted anywhere. Fictional companies only."""
from __future__ import annotations

from datetime import datetime
from unittest import mock

from jobwatch import engine, guards, paths
from jobwatch.applyqueue import SUBMIT_CLICKED_NOTE
from jobwatch.models import Profile

from tests.web.helpers import Base
from tests.web.test_applyqueue import COMPANIES, QueueBase
from tests.web.test_apply_window import window

D = datetime(2026, 12, 20)


def at(day: int, hour: int, minute: int = 0) -> float:
    return D.replace(day=D.day + day, hour=hour, minute=minute).timestamp()


def iso(day: int, hour: int, minute: int = 0) -> str:
    return D.replace(day=D.day + day, hour=hour, minute=minute).isoformat(timespec="seconds")


class Clocked(Base):
    def setUp(self):
        super().setUp()
        self.now = at(0, 12)
        clock = mock.patch.object(engine, "clock", lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)
        engine._failing.clear()
        self.addCleanup(engine._failing.clear)

    def auto(self, cap=10):
        p = Profile(max_apply_per_day=cap)
        engine.set_auto_mode(p, "auto")
        engine.save_profile(p)
        return p

    def row(self, jid, status, when):
        with self.store._lock:
            self.store._conn.execute("INSERT INTO applications(job_id, status, note, screenshot, time) VALUES(?,?,?,?,?)",
                                     (jid, status, "", "", when))

    def messages(self):
        return [e["message"] for e in self.store.recent_events(100)]


class CapDay(Clocked):
    def setUp(self):
        super().setUp()
        self.auto(cap=2)
        window(self.store, 22, 7)
        self.ids = [self.add_job(i, "Backend Engineer", company=c, token=f"t{i}") for i, c in enumerate(COMPANIES[:3])]

    def test_a_night_window_is_one_cap_day(self):
        self.row(self.ids[0], "SUBMITTED", iso(0, 21, 30))
        self.now = at(0, 21, 59)
        self.assertEqual(engine.cap_day_start(self.store), datetime.fromisoformat(iso(-1, 22)))
        self.assertEqual(engine.applied_today(self.store), 1)
        self.now = at(0, 22, 1)
        self.assertEqual(engine.cap_day_start(self.store), datetime.fromisoformat(iso(0, 22)))
        self.assertEqual(engine.applied_today(self.store), 0, "22:00 starts a new cap day: those hours are not lost")
        self.row(self.ids[1], "SUBMITTED", iso(0, 22, 30))
        self.row(self.ids[2], "UNCONFIRMED", iso(1, 3))
        self.now = at(1, 6, 59)
        self.assertEqual(engine.applied_today(self.store), 2, "23:30 and 03:00 are the same night")
        self.assertTrue(engine.daily_cap_reached(self.store))
        self.now = at(1, 7, 1)
        self.assertEqual(engine.applied_today(self.store), 2)
        self.assertEqual(engine.cap_reason(self.store), "Daily limit reached: 2 of 2 applications since 22:00. jobwatch carries on "
                                                        "at 22:00, or raise Applications per day in your profile.")
        with mock.patch.object(engine, "setup_checklist", return_value=[]):
            blocked = engine.queue_blockers(self.store, engine.load_profile())
        self.assertEqual((blocked["code"], blocked["resume_at"]), ("daily_cap", iso(1, 22)))

    def test_other_windows_keep_the_calendar_day(self):
        for start, end in ((0, 0), (9, 17), (7, 7)):
            window(self.store, start, end)
            self.assertIsNone(engine.cap_day_start(self.store))
            with mock.patch.object(self.store, "applications_today", return_value=4) as counted:
                self.assertEqual(engine.applied_today(self.store), 4)
            # counts.cap_count passes the start of the calendar day from engine.clock (fake-clock safe), as for a night
            counted.assert_called_once_with(engine.SENT_STATUSES, since=datetime.fromtimestamp(self.now).replace(
                hour=0, minute=0, second=0).isoformat(timespec="seconds"))

    def test_every_commit_is_synced_to_disk(self):
        with self.store._lock:
            self.assertEqual(self.store._conn.execute("PRAGMA synchronous").fetchone()[0], 2, "FULL")

    def test_the_store_counts_from_since(self):
        self.row(self.ids[0], "SUBMITTED", iso(0, 21))
        self.row(self.ids[1], "SUBMITTED", iso(0, 23))
        self.assertEqual(self.store.applications_today(("SUBMITTED",), since=iso(0, 22)), 1)
        self.assertEqual(self.store.applications_today(("SUBMITTED",), since=iso(-1, 22)), 2)


class FailClosedChecks(Clocked):
    def test_a_daily_cap_check_that_cannot_run_counts_as_reached_and_is_logged_once(self):
        self.auto(cap=10)
        with mock.patch.object(self.store, "applications_today", side_effect=RuntimeError("locked")):
            self.assertTrue(all(engine.daily_cap_reached(self.store) for _ in range(3)))
            self.assertEqual(engine.cap_reason(self.store), engine.CAP_CHECK_FAILED)
        self.assertEqual(self.messages().count("Could not check the daily limit, so applications are left for later."), 1)
        self.assertFalse(engine.daily_cap_reached(self.store))
        self.assertNotIn("daily_cap", engine._failing)

    def test_an_applying_hours_check_that_cannot_run_counts_as_closed(self):
        with mock.patch.object(engine, "_pacing", side_effect=RuntimeError("bad settings")):
            self.assertFalse(engine.apply_window_open(self.store))
            self.assertEqual(engine.apply_window_text(self.store), engine.WINDOW_CHECK_FAILED)
        self.assertEqual(self.messages().count(engine.WINDOW_CHECK_FAILED), 1)
        self.assertTrue(engine.apply_window_open(self.store))

    def test_an_unreadable_profile_is_no_profile_and_is_said_once(self):
        self.addCleanup(engine._profile_problem.update, error="", told="")
        self.auto(cap=10)
        paths.profile_path().write_text("[1, 2", encoding="utf-8")
        with self.assertRaises(ValueError):
            engine.load_profile(strict=True)
        p = engine.load_profile()
        self.assertEqual((engine.auto_mode(p), p.exclude_words), ("off", []))
        self.assertTrue(engine.daily_cap_reached(self.store), "Auto never runs on the defaults")
        with mock.patch.object(engine, "kick_auto_apply") as kick:
            engine.apply_tick(self.store)
            engine.apply_tick(self.store)
        kick.assert_not_called()
        said = [m for m in self.messages() if m.startswith(engine.PROFILE_UNREADABLE_TEXT)]
        self.assertEqual(said, [engine.PROFILE_UNREADABLE_TEXT + " (JSONDecodeError)."])
        self.auto(cap=10)
        engine.load_profile()
        self.assertEqual(engine._profile_problem["error"], "")

    def test_a_profile_read_that_fails_once_is_tried_again(self):
        self.auto(cap=7)
        real = paths.Path.read_text
        calls = []

        def flaky(path, *a, **k):
            if path.name == "profile.json" and not calls:
                calls.append(1)
                raise PermissionError(13, "in use")
            return real(path, *a, **k)

        with mock.patch.object(paths.Path, "read_text", flaky), mock.patch.object(engine.time, "sleep"):
            self.assertEqual(engine.load_profile(strict=True).max_apply_per_day, 7)

    def test_guards_fail_closed_only_for_auto_and_answered(self):
        job = {"id": 1, "title": "Backend Engineer", "company": "Acme Corp", "state": "new", "url": "https://example.com/1"}
        with mock.patch.object(engine, "refit", side_effect=RuntimeError("x")):
            self.assertEqual(guards._fit(job, Profile(), self.store, self.now).code, guards.CHECK_FAILED)
        with mock.patch.object(engine, "company_block", side_effect=RuntimeError("x")):
            self.assertEqual(guards._company(job, self.store).code, guards.CHECK_FAILED)
            self.assertEqual(guards.answered_block(job, Profile(), self.store).code, guards.CHECK_FAILED)
        self.assertEqual(guards.recheck(None, Profile(), {}, self.now, auto=True).code, guards.CHECK_FAILED)
        self.assertEqual(guards.recheck(None, Profile(), {}, self.now, answered=True).code, guards.CHECK_FAILED)
        self.assertTrue(guards.recheck(None, Profile(), {}, self.now).ok)
        self.assertEqual(guards.status_for(guards.CHECK_FAILED), "ERROR")


class Stall(Clocked):
    BLOCKER = {"code": "checklist", "text": "Finish your checklist first: Resume."}

    def setUp(self):
        super().setUp()
        self.profile = self.auto(cap=10)
        engine._stall.update(since=None, told=False)
        self.addCleanup(engine._stall.update, since=None, told=False)
        self.pending = 0
        for patch in (mock.patch.object(engine.APPLY, "pending", lambda: self.pending),
                      mock.patch.object(self.store, "count_apply_candidates", return_value=5),
                      mock.patch.object(engine, "queue_blockers", return_value=self.BLOCKER)):
            patch.start()
            self.addCleanup(patch.stop)

    def watch(self, *minutes):
        start = self.now
        for m in minutes:
            self.now = start + m * 60
            engine._watch_stall(self.store, self.profile)

    def stalls(self):
        return [m for m in self.messages() if m.startswith("Applying looks stalled: ")]

    def test_one_event_after_ten_quiet_minutes_and_again_only_after_something_ran(self):
        self.watch(0, 5, 9)
        self.assertEqual(self.stalls(), [])
        self.watch(1, 20, 40)
        self.assertEqual(self.stalls(), ["Applying looks stalled: Finish your checklist first: Resume."])
        self.pending = 1
        self.watch(1)
        self.pending = 0
        self.watch(1, 12)
        self.assertEqual(len(self.stalls()), 2)

    def test_a_reason_to_wait_is_no_stall(self):
        for wait in engine.STALL_WAITS:
            self.store.set_setting(engine.LAST_KICK_KEY, {"reason": "x", "queued": 0, "wait": wait})
            self.watch(0, 11, 30)
        self.store.set_setting(engine.LAST_KICK_KEY, {"reason": "x", "queued": 0, "wait": ""})
        with mock.patch.object(engine.APPLY, "paused_vendors", return_value={"greenhouse"}):
            self.watch(0, 11, 30)
        window(self.store, 22, 7)
        self.watch(0, 11, 30)
        self.assertEqual(self.stalls(), [])

    def test_no_ready_job_is_no_stall(self):
        with mock.patch.object(self.store, "count_apply_candidates", return_value=0):
            self.watch(0, 11, 30)
        self.assertEqual(self.stalls(), [])

    def test_the_minute_tick_watches(self):
        with mock.patch.object(engine, "kick_auto_apply"), mock.patch.object(engine, "unpark_answered"):
            for m in (0, 6, 12, 18):
                self.now = at(0, 12) + m * 60
                engine.apply_tick(self.store)
        self.assertEqual(len(self.stalls()), 1)


class SubmitClicked(QueueBase):
    def setUp(self):
        super().setUp()
        engine.save_profile(self.auto_profile(cap=50))
        self.store.set_setting("apply_gap_max", 0)
        self.store.set_setting("apply_gap_min", 0)
        later = mock.patch.object(engine, "clock", lambda: __import__("time").time() + 2 * engine.RETRY_BACKOFF_S)
        later.start()
        self.addCleanup(later.stop)
        checklist = mock.patch.object(engine, "setup_checklist", return_value=[])
        checklist.start()
        self.addCleanup(checklist.stop)

    def history(self, jid, *rows):
        for status, note in rows:
            self.store.set_application(jid, status, note)

    def test_a_watchdog_error_after_the_click_is_never_retried(self):
        clicked, plain = self.strong(1, COMPANIES[0]), self.strong(2, COMPANIES[1])
        self.history(clicked, ("QUEUED", "waiting to start"), ("UNCONFIRMED", SUBMIT_CLICKED_NOTE),
                     ("ERROR", "stopped after 5 min without finishing (the page did not respond)"))
        self.history(plain, ("QUEUED", "waiting to start"), ("ERROR", "TimeoutError: slow"))
        self.assertTrue(engine.submit_clicked(self.store, clicked))
        self.assertFalse(engine.submit_clicked(self.store, plain))
        engine.kick_auto_apply(self.store, wait=None)
        self.assertTrue(engine.APPLY.wait_idle(10))
        self.assertEqual(self.rec.order(), [plain])
        self.assertEqual(self.status_of(clicked), "ERROR")

    def test_needs_you_keeps_a_clicked_job_unless_you_choose_to_apply_again(self):
        jid = self.strong(1, COMPANIES[0])
        self.history(jid, ("QUEUED", "waiting to start"), ("UNCONFIRMED", SUBMIT_CLICKED_NOTE),
                     ("NEEDS_HUMAN", "the page still shows errors after Submit"))
        res = engine.requeue_answered(self.store, [(jid, [])])
        self.assertEqual(res, {"queued": [], "waiting": [], "kept": [jid], "skipped": []})
        self.assertEqual(self.rec.calls, [])
        res = engine.requeue_answered(self.store, [(jid, [])], apply_again=[jid])
        self.assertEqual(res["queued"], [jid])
        self.assertTrue(engine.APPLY.wait_idle(10))
        self.assertEqual(self.rec.order(), [jid])


if __name__ == "__main__":
    import unittest
    unittest.main()
