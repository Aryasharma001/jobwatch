"""Scheduler lanes: dream, market and feeds each in their own thread, timed start to start (review F3), the daily re-score of
the housekeeping step, and the old watchlist rows becoming dream rows."""
from __future__ import annotations

import os
import shutil
import sqlite3
import tempfile
import threading
import time
import unittest
from unittest import mock

from jobwatch import engine, scheduler
from jobwatch.engine import CycleResult
from jobwatch.models import Company, Profile
from jobwatch.scheduler import Scheduler

from tests.web.helpers import Base


def wait_for(cond, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.002)
    return bool(cond())


class FakeClock:
    def __init__(self, t: float = 0.0):
        self.t = t
        self._lock = threading.Lock()

    def __call__(self) -> float:
        with self._lock:
            return self.t

    def set(self, t: float) -> None:
        with self._lock:
            self.t = t


class LanesTests(Base):
    def make(self, clock, **fns):
        s = Scheduler(self.store, load_profile=Profile, jitter=0, tick=0.001, clock=clock, first_market_delay=0,
                      first_feeds_delay=0, rescore_at_start=False, **fns)
        self.addCleanup(s.stop)
        return s

    def test_dream_lane_runs_every_5_minutes_during_a_20_minute_market_sweep(self):
        clock = FakeClock(0.0)
        dream_starts, market_starts, feeds_starts = [], [], []
        release = threading.Event()

        def dream(store, profile, **k):
            dream_starts.append(clock())
            return CycleResult(kind="watch")

        def market(store, profile, **k):
            market_starts.append(clock())
            if len(market_starts) == 1:
                assert release.wait(10), "the fake 20-minute sweep was never released"
            return CycleResult(kind="market")

        def feeds(store, profile, **k):
            feeds_starts.append(clock())
            return CycleResult(kind="feeds")

        s = self.make(clock, watch_fn=dream, market_fn=market, feeds_fn=feeds)
        s.start()
        self.assertTrue(wait_for(lambda: dream_starts == [0.0] and market_starts == [0.0] and feeds_starts == [0.0]))
        for minute in range(1, 21):                 # 20 fake minutes; the market sweep is still running all along
            clock.set(minute * 60.0)
            self.assertTrue(wait_for(lambda: len(dream_starts) == 1 + minute // 5), (minute, dream_starts))
            self.assertEqual(s.status()["lanes"]["market"]["state"], "checking")
        self.assertEqual(dream_starts, [0.0, 300.0, 600.0, 900.0, 1200.0])
        self.assertEqual(feeds_starts, [0.0, 900.0])             # the feeds lane is not held up by the sweep either
        self.assertEqual(market_starts, [0.0])
        release.set()                                            # the sweep ends at 20:00, after its 15-minute mark
        self.assertTrue(wait_for(lambda: len(market_starts) == 2))
        self.assertEqual(market_starts[1], 1200.0)                # due at 0 + 15 min: starts at once, not 15 min after the end
        self.assertTrue(wait_for(lambda: s.status()["next_market_at"] == 1200.0 + 900.0))

    def test_start_to_start_dream_cadence_does_not_drift_with_run_time(self):
        clock = FakeClock(1000.0)
        starts = []

        def dream(store, profile, **k):
            starts.append(clock())
            clock.set(clock() + 100.0)          # each scout takes 100 fake seconds
            return CycleResult(kind="watch")

        s = self.make(clock, watch_fn=dream, market_fn=lambda *a, **k: CycleResult(kind="market"),
                      feeds_fn=lambda *a, **k: CycleResult(kind="feeds"))
        s.start()
        self.assertTrue(wait_for(lambda: len(starts) == 1))
        self.assertTrue(wait_for(lambda: s.status()["next_dream_at"] == 1300.0))
        clock.set(1300.0)
        self.assertTrue(wait_for(lambda: len(starts) == 2))
        self.assertEqual(starts, [1000.0, 1300.0])
        self.assertTrue(wait_for(lambda: s.status()["next_watch_at"] == 1600.0))

    def test_run_now_status_and_disabled_market(self):
        clock = FakeClock(0.0)
        calls = {"dream": 0, "market": 0, "feeds": 0}

        def fn(kind):
            def run(store, profile, **k):
                calls[kind] += 1
                return CycleResult(kind={"dream": "watch"}.get(kind, kind))
            return run
        s = Scheduler(self.store, load_profile=Profile, jitter=0, tick=0.001, clock=clock, rescore_at_start=False,
                      watch_fn=fn("dream"), market_fn=fn("market"), feeds_fn=fn("feeds"), market_enabled=lambda: False,
                      first_market_delay=0, first_feeds_delay=0)
        self.addCleanup(s.stop)
        s.start()
        self.assertTrue(wait_for(lambda: calls["dream"] == 1 and calls["feeds"] == 1))
        time.sleep(0.05)
        self.assertEqual(calls["market"], 0)            # switched off: skipped, but a forced run still goes
        s.run_now("market")
        self.assertTrue(wait_for(lambda: calls["market"] == 1))
        s.run_now("watch")
        self.assertTrue(wait_for(lambda: calls["dream"] == 2))
        st = s.status()
        self.assertTrue(st["running"])
        self.assertIn("Dream companies check", st["last_watch"]["summary"])
        self.assertIn("Market sweep", st["last_market"]["summary"])
        self.assertIn("Job feeds", st["last_feeds"]["summary"])
        s.stop()
        self.assertFalse(any(t.is_alive() for t in s._threads.values()))
        self.assertEqual(s.status()["state"], "idle")

    def test_a_failing_lane_never_dies_or_stops_the_others(self):
        clock = FakeClock(0.0)
        n = {"dream": 0, "feeds": 0}

        def dream(store, profile, **k):
            n["dream"] += 1
            raise RuntimeError("network on fire")

        def feeds(store, profile, **k):
            n["feeds"] += 1
            return CycleResult(kind="feeds")
        s = self.make(clock, watch_fn=dream, market_fn=lambda *a, **k: CycleResult(kind="market"), feeds_fn=feeds)
        s.start()
        self.assertTrue(wait_for(lambda: n["dream"] == 1 and n["feeds"] == 1))
        self.assertTrue(wait_for(lambda: "RuntimeError" in s.status()["last_error"]))
        clock.set(300.0)
        self.assertTrue(wait_for(lambda: n["dream"] == 2))
        self.assertTrue(s._thread.is_alive())

    def test_default_cadence_is_5_and_15_minutes(self):
        s = Scheduler(self.store, rescore_at_start=False, jitter=0)
        self.assertEqual((s._interval("watch"), s._interval("market"), s._interval("feeds")), (300.0, 900.0, 900.0))
        self.assertEqual(s._rescore_every, 24 * 3600.0)

    def test_a_30_minute_market_setting_runs_the_market_every_30_minutes_and_dream_still_every_5(self):
        self.store.set_setting(scheduler.MARKET_SETTING, 30)
        clock = FakeClock(0.0)
        dream_starts, market_starts = [], []

        def dream(store, profile, **k):
            dream_starts.append(clock())
            return CycleResult(kind="watch")

        def market(store, profile, **k):
            market_starts.append(clock())
            return CycleResult(kind="market")
        s = self.make(clock, watch_fn=dream, market_fn=market, feeds_fn=lambda *a, **k: CycleResult(kind="feeds"))
        s.start()
        self.assertTrue(wait_for(lambda: dream_starts == [0.0] and market_starts == [0.0]))
        for minute in range(1, 61):                         # one fake hour, a minute at a time
            clock.set(minute * 60.0)
            self.assertTrue(wait_for(lambda: len(dream_starts) == 1 + minute // 5 and len(market_starts) == 1 + minute // 30),
                            (minute, dream_starts, market_starts))
        self.assertEqual(market_starts, [0.0, 1800.0, 3600.0])
        self.assertEqual(dream_starts, [m * 300.0 for m in range(13)])
        self.assertTrue(wait_for(lambda: s.status()["next_market_at"] == 3600.0 + 1800.0))

    def test_only_15_30_or_60_minutes_count_and_a_change_applies_from_the_last_start(self):
        for stored, minutes in ((None, 15), (30, 30), (60, 60), (45, 15), ("x", 15), (5, 15)):
            if stored is not None:
                self.store.set_setting(scheduler.MARKET_SETTING, stored)
            self.assertEqual(scheduler.market_minutes(self.store), minutes, stored)
        self.store.set_setting(scheduler.MARKET_SETTING, 60)
        clock = FakeClock(0.0)
        s = self.make(clock, watch_fn=lambda *a, **k: CycleResult(kind="watch"),
                      market_fn=lambda *a, **k: CycleResult(kind="market"), feeds_fn=lambda *a, **k: CycleResult(kind="feeds"))
        s.start()
        self.assertTrue(wait_for(lambda: s.status()["next_market_at"] == 3600.0))
        clock.set(600.0)
        self.store.set_setting(scheduler.MARKET_SETTING, 15)
        s.reschedule("market")
        self.assertEqual(s.status()["next_market_at"], 900.0, "15 minutes after the last search started, not after now")

    def test_the_market_lane_counts_the_data_its_searches_used_each_day(self):
        day = time.mktime((2026, 12, 30, 9, 0, 0, 0, 0, -1))
        clock = FakeClock(day)
        sizes = [5_000_000, 2_500_000, 1_000_000]

        def market(store, profile, **k):
            return CycleResult(kind="market", bytes=sizes.pop(0))
        s = self.make(clock, watch_fn=lambda *a, **k: CycleResult(kind="watch"), market_fn=market,
                      feeds_fn=lambda *a, **k: CycleResult(kind="feeds", bytes=9_999))
        s.start()
        self.assertTrue(wait_for(lambda: scheduler.scan_bytes_today(self.store, day) == 5_000_000))
        clock.set(day + 900.0)
        self.assertTrue(wait_for(lambda: scheduler.scan_bytes_today(self.store, day) == 7_500_000))
        clock.set(day + 86400.0)                                  # the next day starts from nothing
        self.assertTrue(wait_for(lambda: scheduler.scan_bytes_today(self.store, day + 86400.0) == 1_000_000))
        self.assertEqual(scheduler.scan_bytes_today(self.store, day + 2 * 86400.0), 0)


class DailyRescore(Base):
    """Review item 8: freshness is part of every stored score, so the housekeeping step re-scores every job once a day."""

    def setUp(self):
        super().setUp()
        self.started = []
        p = mock.patch.object(engine, "rescore_async", side_effect=lambda store, profile: self.started.append(self.clock()))
        p.start()
        self.addCleanup(p.stop)
        self.clock = FakeClock(1000.0)

    def make(self, **kw):
        s = Scheduler(self.store, load_profile=Profile, jitter=0, tick=0.001, clock=self.clock, first_market_delay=9999,
                      first_feeds_delay=9999, watch_fn=lambda *a, **k: CycleResult(kind="watch"),
                      market_fn=lambda *a, **k: CycleResult(kind="market"), feeds_fn=lambda *a, **k: CycleResult(kind="feeds"),
                      **kw)
        self.addCleanup(s.stop)
        return s

    def test_once_a_day_by_the_fake_clock_and_kept_across_a_restart(self):
        s = self.make(rescore_at_start=False)
        s.housekeeping()                                    # never re-scored: due at once
        for t in (1000.0 + 3600, 1000.0 + 86399):
            self.clock.set(t)
            s.housekeeping()
        self.assertEqual(self.started, [1000.0])
        self.clock.set(1000.0 + 86400)
        s.housekeeping()
        self.assertEqual(self.started, [1000.0, 87400.0])
        again = self.make(rescore_at_start=False)           # a restart reads the time of the last one from the store
        self.clock.set(87400.0 + 600)
        again.housekeeping()
        self.assertEqual(len(self.started), 2)
        self.clock.set(500.0)                               # the clock went back: due again, once
        again.housekeeping()
        again.housekeeping()
        self.assertEqual(self.started, [1000.0, 87400.0, 500.0])

    def test_the_housekeeping_thread_rescores_a_day_after_the_version_rescore_at_start(self):
        self.match.SCORE_VERSION = 2
        self.store.set_setting(engine.SCORE_VERSION_KEY, 1)     # an old score version: one re-score at start
        s = self.make(housekeeping_tick=0.001)
        s.start(run_immediately=False)
        self.assertTrue(wait_for(lambda: self.started == [1000.0]))
        time.sleep(0.05)
        self.assertEqual(self.started, [1000.0], "the version re-score counts as the day's")
        self.clock.set(1000.0 + 86400)
        self.assertTrue(wait_for(lambda: self.started == [1000.0, 87400.0]))
        s.stop()
        self.assertFalse(any(t.is_alive() for t in s._threads.values()))


class WatchlistBecomesDreamList(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="jobwatch-test-")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_old_watch_rows_become_dream_rows_once(self):
        path = os.path.join(self.tmp, "jobs.db")
        con = sqlite3.connect(path)
        con.execute("CREATE TABLE companies(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, ats TEXT NOT NULL, "
                    "token TEXT NOT NULL COLLATE NOCASE, enabled INTEGER NOT NULL DEFAULT 1, tier TEXT NOT NULL DEFAULT 'watch', "
                    "UNIQUE(ats, token))")
        con.execute("INSERT INTO companies(name, ats, token, enabled, tier) VALUES('Acme Corp','greenhouse','acme',1,'watch')")
        con.execute("INSERT INTO companies(name, ats, token, enabled, tier) VALUES('Globex','lever','globex',0,'watch')")
        con.execute("INSERT INTO companies(name, ats, token, enabled, tier) VALUES('Initech','ashby','initech',1,'market')")
        con.commit()
        con.close()
        from jobwatch.db import Store
        s = Store(path)
        try:
            rows = {r["token"]: r for r in s.dream_companies()}
            self.assertEqual(set(rows), {"acme", "globex"})
            self.assertEqual(rows["acme"]["page_kind"], "ats")
            self.assertTrue(rows["acme"]["enabled"])
            self.assertFalse(rows["globex"]["enabled"])
            self.assertTrue(s.is_dream(source="greenhouse", token="ACME"))
            self.assertTrue(s.is_dream(company="  acme   corp "))
            self.assertFalse(s.is_dream(company="Initech", source="ashby", token="initech"))
            s.remove_company("lever", "globex")
            s.add_company(Company("Firm 1", "ashby", "firm1", tier="market"))
            s.add_company(Company("Firm 2", "greenhouse", "firm2"))      # a new "watch" company is a dream company
        finally:
            s.close()
        s = Store(path)                                       # the migration runs once: a removed row stays removed
        try:
            self.assertEqual({r["token"] for r in s.dream_companies()}, {"acme", "firm2"})
            self.assertTrue(s.is_dream(company="Firm 2"))
            self.assertFalse(s.is_dream(company="Firm 1"))
        finally:
            s.close()


if __name__ == "__main__":
    unittest.main()
