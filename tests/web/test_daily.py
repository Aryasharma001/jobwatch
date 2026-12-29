"""The last 24 hours (daily.last_24h) and the once-a-day summary notification with a fake clock, and its hook in the scheduler's
minute tick. The follow-up notification was removed on 2026-12-29: the tick sends the summary only."""
from __future__ import annotations

import threading
import unittest
from datetime import datetime, timedelta
from unittest import mock

from jobwatch import daily, engine, notify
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


class SummaryOnly(DailyBase):
    def test_the_tick_sends_the_summary_and_never_a_no_reply_alert(self):
        # an older database may still hold the follow-up settings, and old applications have nothing recorded
        self.store.set_setting("followup_days", 10)
        self.store.set_setting("followup_cutoff", "2026-12-01T08:00:00")
        for i, days in ((1, 11), (2, 16.5), (3, 40)):
            jid = self.add_job(i, "Backend Engineer %d" % i)
            self.store.set_application(jid, "SUBMITTED", "sent")
            self.at(jid, MORNING - timedelta(days=days))
        self.job(4, "SUBMITTED", "sent")
        self.assertEqual(daily.tick(self.store), [("summary", True)])
        self.now = ts(MORNING + timedelta(days=1))
        self.assertEqual(daily.tick(self.store), [("summary", False)])
        self.assertEqual([a["kind"] for a in notify.alerts_since(0)], ["summary"])
        self.assertIsNone(self.store.get_setting("followup_notified_day"))
        self.assertEqual(self.store.get_setting("followup_cutoff"), "2026-12-01T08:00:00")


class NeverRaises(DailyBase):
    def test_tick_survives_a_broken_store_and_logs(self):
        class Broken:
            logged = []

            def get_setting(self, key, default=None):
                raise RuntimeError("disk gone")

            def log_event(self, level, message):
                self.logged.append(message)
        b = Broken()
        self.assertEqual(daily.tick(b), [("summary", False)])
        self.assertEqual(b.logged, ["daily summary: RuntimeError"])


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
