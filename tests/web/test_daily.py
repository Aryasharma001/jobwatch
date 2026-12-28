"""The last 24 hours (daily.last_24h), the once-a-day summary and follow-up notifications with a fake clock, and their hook in
the scheduler's minute tick."""
from __future__ import annotations

import threading
import unittest
from datetime import datetime, timedelta
from unittest import mock

from jobwatch import daily, engine, notify, outcomes
from jobwatch.db import Store
from jobwatch.scheduler import Scheduler

from tests.web.helpers import Base

MORNING = datetime(2026, 12, 22, 8, 0, 0)


def ts(dt: datetime) -> float:
    return dt.timestamp()


class DailyBase(Base):
    def setUp(self):
        super().setUp()
        self.now = ts(MORNING)
        clock = mock.patch.object(engine, "clock", lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)

    def at(self, jid: int, when: datetime) -> None:
        self.store._conn.execute("UPDATE applications SET time=? WHERE job_id=?", (when.isoformat(timespec="seconds"), jid))

    def job(self, i: int, status: str, note: str = "", hours_ago: float = 2.0, **kw) -> int:
        jid = self.add_job(i, "Backend Engineer %d" % i, **kw)
        self.store.set_application(jid, status, note)
        self.at(jid, MORNING - timedelta(hours=hours_ago))
        return jid

    def sent(self, kind: str) -> list:
        return [a for a in notify.alerts_since(0) if a["kind"] == kind]


class LastDay(DailyBase):
    def test_groups_by_where_each_job_stands_now(self):
        self.job(1, "SUBMITTED", "sent")
        self.job(2, "NEEDS_HUMAN", "missing: Salary")
        self.job(3, "FILLED", "form filled")
        self.job(4, "SKIPPED", "posting is closed")
        self.job(5, "SKIPPED", "the posting is closed (it says it is no longer accepting applications)")
        self.job(6, "SKIPPED", "apply yourself (Workday requires creating an account to apply) https://example.com/w")
        self.job(7, "SKIPPED", "no longer matches your location filter (location: Pune)")
        self.job(8, "SKIPPED", "the form says you already applied")
        self.job(9, "ERROR", "browser closed")
        self.job(10, "UNCONFIRMED", "no confirmation")
        self.job(11, "NO_BROWSER", "Playwright is not installed")
        self.job(12, "QUEUED", "")
        self.job(13, "SUBMITTED", "sent", hours_ago=30)
        hidden = self.job(14, "NEEDS_HUMAN", "missing: Notice period")
        self.store.set_job_state(hidden, "applied_manually")
        gone = self.add_job(15, "Backend Engineer 15")
        self.store.set_application(gone, "QUEUED", "")
        self.store.reject_job(gone)
        d = daily.last_24h(self.store)
        # counts.classify since the one-source round: FILLED is its own bucket (not "needs you"), UNCONFIRMED and NO_BROWSER are not
        # errors, and a job is counted by its row in the period whatever its state now (job 14 needed you in the period)
        self.assertEqual({k: d[k] for k in ("submitted", "needs_you", "skipped", "errors", "queued")},
                         {"submitted": 1, "needs_you": 2, "skipped": 5, "errors": 1, "queued": 1})
        self.assertEqual({k: d[k] for k in ("marked_by_you", "sent_unconfirmed", "filled_waiting", "no_browser", "error")},
                         {"marked_by_you": 1, "sent_unconfirmed": 1, "filled_waiting": 1, "no_browser": 1, "error": 1})
        self.assertEqual(d["total"], 13)
        self.assertEqual(d["skip_reasons"], [("the posting was closed", 2), ("a site jobwatch cannot fill", 1),
                                             ("already applied", 1)])

    def test_plain_reason_falls_back_to_the_first_clause(self):
        self.assertEqual(daily.plain_reason("you are not interested in Globex"), "a company you turned down")
        self.assertEqual(daily.plain_reason("the fit score is now 61, below your minimum of 70"), "no longer a close enough fit")
        self.assertEqual(daily.plain_reason("some new rule: details here"), "some new rule")
        self.assertEqual(daily.plain_reason(""), "no reason given")
        self.assertEqual(daily.plain_reason("<script>alert(1)</script>"), "<script>alert")

    def test_window_is_the_last_24_hours(self):
        self.job(1, "SUBMITTED", "sent", hours_ago=23.9)
        self.job(2, "SUBMITTED", "sent", hours_ago=24.1)
        self.assertEqual(daily.last_24h(self.store)["submitted"], 1)


class Summary(DailyBase):
    def test_before_eight_nothing_then_one_quiet_summary_per_day(self):
        self.job(1, "SUBMITTED", "sent")
        self.job(2, "SKIPPED", "posting is closed")
        self.now = ts(MORNING - timedelta(minutes=1))
        self.assertFalse(daily.summary_tick(self.store))
        self.assertIsNone(self.store.get_setting(daily.DAY_KEY))
        self.now = ts(MORNING)
        with mock.patch.object(notify, "notify", wraps=notify.notify) as n:
            self.assertTrue(daily.summary_tick(self.store))
            self.now = ts(MORNING + timedelta(hours=5))
            self.assertFalse(daily.summary_tick(self.store))
        self.assertEqual(n.call_count, 1)
        kw = n.call_args[1]
        self.assertFalse(kw["loud"])
        self.assertEqual(kw["speak"], "")
        (a,) = self.sent("summary")
        self.assertFalse(a["loud"])
        # one-source round: the counts buckets by name, only those that are not 0
        self.assertEqual(a["message"], "Marked as applied by you 1, Skipped 1. Skipped because: the posting was closed (1).")
        self.assertEqual(self.store.get_setting(daily.DAY_KEY), "2026-12-22")

    def test_a_restart_on_the_same_day_does_not_repeat_it_and_the_next_day_sends_again(self):
        self.job(1, "SUBMITTED", "sent")
        self.assertTrue(daily.summary_tick(self.store))
        path = self.store.path
        self.store.close()
        self.store = Store(path)
        self.now = ts(MORNING + timedelta(hours=3))
        self.assertFalse(daily.summary_tick(self.store))
        self.assertEqual(len(self.sent("summary")), 1)
        later = self.add_job(2, "Backend Engineer 2")
        self.store.set_application(later, "SUBMITTED", "sent")
        self.at(later, MORNING + timedelta(hours=20))
        self.now = ts(MORNING + timedelta(days=1, minutes=1))
        self.assertTrue(daily.summary_tick(self.store))
        self.assertEqual(len(self.sent("summary")), 2)

    def test_quiet_when_nothing_happened(self):
        self.job(1, "SUBMITTED", "sent", hours_ago=30)
        self.assertFalse(daily.summary_tick(self.store))
        self.assertEqual(self.sent("summary"), [])
        self.assertEqual(self.store.get_setting(daily.DAY_KEY), "2026-12-22")

    def test_setting_off_sends_nothing(self):
        self.job(1, "SUBMITTED", "sent")
        self.store.set_setting(daily.SETTING, False)
        self.assertFalse(daily.summary_tick(self.store))
        self.assertEqual(self.sent("summary"), [])
        self.assertIsNone(self.store.get_setting(daily.DAY_KEY))

    def test_os_level_alert_only_when_os_alerts_are_on_and_never_loud_or_spoken(self):
        self.job(1, "SUBMITTED", "sent")
        seen, done = [], threading.Event()

        def fake(title, message, loud, speak):
            seen.append((loud, speak))
            done.set()
        with mock.patch.object(notify, "_os_alert", fake):
            notify.OS_ENABLED = False
            self.assertTrue(daily.summary_tick(self.store))
            self.assertFalse(done.wait(0.2))
            self.store.set_setting(daily.DAY_KEY, "")
            notify.OS_ENABLED = True
            try:
                self.assertTrue(daily.summary_tick(self.store))
                self.assertTrue(done.wait(5))
            finally:
                notify.OS_ENABLED = False
        self.assertEqual(seen, [(False, "")])


class Followup(DailyBase):
    def submitted(self, i: int, days: float, status: str = "SUBMITTED") -> int:
        jid = self.add_job(i, "Backend Engineer %d" % i)
        self.store.set_application(jid, status, "sent")
        self.at(jid, MORNING - timedelta(days=days))
        return jid

    def cutoff_on(self, day: int) -> str:
        return outcomes.cutoff(10, ts(MORNING + timedelta(days=day)))

    def test_first_run_counts_only_the_last_7_days_of_crossings(self):
        for i, days in ((1, 11), (2, 16.5), (3, 40), (4, 9)):
            self.submitted(i, days)
        self.submitted(5, 12, "UNCONFIRMED")
        self.assertTrue(daily.nudge_tick(self.store))
        (a,) = self.sent("followup")
        self.assertFalse(a["loud"])
        self.assertEqual(a["link"], "/applications?outcome=noreply")
        self.assertEqual(a["message"], outcomes.nudge_message(3, 10))
        self.assertIn("has not sent anything to anyone", a["message"])
        self.assertEqual(self.store.count_no_reply(self.cutoff_on(0)), 4)
        self.assertEqual(self.store.get_setting(daily.NUDGE_CUTOFF_KEY), self.cutoff_on(0))

    def test_only_new_crossings_and_a_quiet_day_still_advances_the_cutoff(self):
        self.submitted(1, 12)
        self.assertTrue(daily.nudge_tick(self.store))
        self.now = ts(MORNING + timedelta(days=1))
        self.assertFalse(daily.nudge_tick(self.store))
        self.assertEqual(self.store.get_setting(daily.NUDGE_CUTOFF_KEY), self.cutoff_on(1))
        self.submitted(2, 8.5)
        self.submitted(3, 8.7, "UNCONFIRMED")
        self.now = ts(MORNING + timedelta(days=1, hours=4))
        self.assertFalse(daily.nudge_tick(self.store))
        self.now = ts(MORNING + timedelta(days=2))
        self.assertTrue(daily.nudge_tick(self.store))
        self.assertEqual([a["message"] for a in self.sent("followup")],
                         [outcomes.nudge_message(1, 10), outcomes.nudge_message(2, 10)])
        self.now = ts(MORNING + timedelta(days=3))
        self.assertFalse(daily.nudge_tick(self.store))
        self.assertEqual(self.store.count_no_reply(self.cutoff_on(3)), 3)

    def test_restart_does_not_repeat_and_an_outcome_is_not_counted(self):
        self.submitted(1, 12)
        self.assertTrue(daily.nudge_tick(self.store))
        path = self.store.path
        self.store.close()
        self.store = Store(path)
        self.assertFalse(daily.nudge_tick(self.store))
        late = self.submitted(2, 9.5)
        self.store.set_outcome(late, "rejected")
        self.now = ts(MORNING + timedelta(days=1))
        self.assertFalse(daily.nudge_tick(self.store))
        self.store.close()
        self.store = Store(path)
        self.now = ts(MORNING + timedelta(days=2))
        self.assertFalse(daily.nudge_tick(self.store))
        self.assertEqual(len(self.sent("followup")), 1)

    def test_raising_the_days_never_counts_a_job_twice(self):
        self.store.set_setting(outcomes.FOLLOWUP_KEY, 4)
        self.submitted(1, 5)
        self.submitted(2, 8.5)
        self.assertTrue(daily.nudge_tick(self.store))
        self.store.set_setting(outcomes.FOLLOWUP_KEY, 10)
        for day in (1, 2, 3):
            self.now = ts(MORNING + timedelta(days=day))
            self.assertFalse(daily.nudge_tick(self.store), day)
        self.assertEqual([a["message"] for a in self.sent("followup")], [outcomes.nudge_message(2, 4)])

    def test_zero_days_is_off(self):
        self.submitted(1, 12)
        self.store.set_setting(outcomes.FOLLOWUP_KEY, 0)
        self.assertFalse(daily.nudge_tick(self.store))
        self.assertIsNone(self.store.get_setting(daily.NUDGE_DAY_KEY))
        self.assertIsNone(self.store.get_setting(daily.NUDGE_CUTOFF_KEY))
        self.assertEqual(self.sent("followup"), [])

    def test_before_eight_waits(self):
        self.submitted(1, 12)
        self.now = ts(MORNING - timedelta(hours=1))
        self.assertFalse(daily.nudge_tick(self.store))
        self.assertIsNone(self.store.get_setting(daily.NUDGE_CUTOFF_KEY))
        self.now = ts(MORNING + timedelta(minutes=5))
        self.assertTrue(daily.nudge_tick(self.store))


class NeverRaises(DailyBase):
    def test_tick_survives_a_broken_store_and_logs(self):
        class Broken:
            logged = []

            def get_setting(self, key, default=None):
                raise RuntimeError("disk gone")

            def log_event(self, level, message):
                self.logged.append(message)
        b = Broken()
        self.assertEqual(daily.tick(b), [("summary", False), ("followup", False)])
        self.assertEqual(b.logged, ["daily summary: RuntimeError", "daily followup: RuntimeError"])

    def test_one_failing_check_does_not_stop_the_other(self):
        jid = self.add_job(1, "Backend Engineer 1")
        self.store.set_application(jid, "SUBMITTED", "sent")
        self.at(jid, MORNING - timedelta(days=12))
        with mock.patch.object(self.store, "latest_since", side_effect=RuntimeError("x")):
            self.assertEqual(daily.tick(self.store), [("summary", False), ("followup", True)])


class SchedulerHook(Base):
    def make(self) -> Scheduler:
        return Scheduler(self.store, load_profile=lambda: engine.Profile(), watch_fn=lambda *a, **k: None,
                         market_fn=lambda *a, **k: None, jitter=0)

    def test_heal_runs_the_daily_tick_after_the_apply_work(self):
        order = []
        with mock.patch.object(engine, "reroute_ext_jobs", lambda *a, **k: order.append("reroute")), \
                mock.patch.object(engine, "apply_tick", lambda *a, **k: order.append("apply")), \
                mock.patch.object(daily, "tick", lambda s: order.append("daily")):
            s = self.make()
            s._heal(1000.0)
            s._heal(1001.0)
        self.assertEqual(order, ["reroute", "apply", "daily"])

    def test_a_failing_apply_tick_still_runs_the_daily_tick(self):
        ran = []

        def boom(*a, **k):
            raise RuntimeError("x")
        with mock.patch.object(engine, "reroute_ext_jobs", lambda *a, **k: None), \
                mock.patch.object(engine, "apply_tick", boom), mock.patch.object(daily, "tick", lambda s: ran.append(1)):
            with self.assertRaises(RuntimeError):
                self.make()._heal(1000.0)
        self.assertEqual(ran, [1])

    def test_a_failing_daily_store_never_breaks_heal(self):
        with mock.patch.object(engine, "reroute_ext_jobs", lambda *a, **k: None), \
                mock.patch.object(engine, "apply_tick", lambda *a, **k: None), \
                mock.patch.object(self.store, "get_setting", side_effect=RuntimeError("x")):
            self.make()._heal(1000.0)


if __name__ == "__main__":
    unittest.main()
