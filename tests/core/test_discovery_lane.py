"""The discovery lane in the scheduler (fake clock): first run an hour after start, then every 24 hours start to start, never at
the same time as a market sweep, off by its setting, a restart keeping the day; and the engine side: the summary event and the
market sweep reading the boards it found."""
from __future__ import annotations

import threading
import time
from unittest import mock

from jobwatch import engine
from jobwatch.discovery import tenants
from jobwatch.engine import CycleResult
from jobwatch.models import Company, Profile
from jobwatch.scheduler import Scheduler

from tests.core.test_lanes import FakeClock, wait_for
from tests.web.helpers import Base, mk_job

DAY = 86400.0


def quick(kind):
    return lambda *a, **k: CycleResult(kind=kind)


class DiscoveryLane(Base):
    def make(self, clock, discovery, **kw):
        kw.setdefault("market_fn", quick("market"))
        s = Scheduler(self.store, load_profile=Profile, jitter=0, tick=0.001, clock=clock, first_market_delay=0,
                      first_feeds_delay=0, rescore_at_start=False, watch_fn=quick("watch"), feeds_fn=quick("feeds"),
                      discovery_fn=discovery, **kw)
        self.addCleanup(s.stop)
        return s

    def test_first_run_an_hour_after_start_then_every_24_hours_start_to_start(self):
        clock, starts = FakeClock(0.0), []

        def discovery(store, profile, wait_turn=None, **k):
            starts.append(clock())
            self.assertTrue(wait_turn())
            clock.set(clock() + 600)             # a 10-minute run does not move the next start
            return tenants.DiscoveryRun()
        s = self.make(clock, discovery)
        s.start()
        self.assertTrue(wait_for(lambda: s.status()["next_discovery_at"] == 3600.0))
        clock.set(3599.0)
        time.sleep(0.05)
        self.assertEqual(starts, [])
        clock.set(3600.0)
        self.assertTrue(wait_for(lambda: starts == [3600.0]))
        self.assertTrue(wait_for(lambda: s.status()["next_discovery_at"] == 3600.0 + DAY))
        clock.set(3600.0 + DAY - 1)
        time.sleep(0.05)
        self.assertEqual(starts, [3600.0])
        clock.set(3600.0 + DAY)
        self.assertTrue(wait_for(lambda: starts == [3600.0, 3600.0 + DAY]))

    def test_never_at_the_same_time_as_a_market_sweep(self):
        clock = FakeClock(0.0)
        market_starts, disc_starts, overlaps = [], [], []
        in_request = threading.Event()
        hold_sweep, next_request = threading.Event(), threading.Event()

        def market(store, profile, **k):
            market_starts.append(clock())
            if in_request.is_set():
                overlaps.append(clock())
            if len(market_starts) == 2:
                assert hold_sweep.wait(10)
            return CycleResult(kind="market")

        def discovery(store, profile, wait_turn=None, **k):
            disc_starts.append(clock())
            self.assertTrue(wait_turn())
            in_request.set()
            assert next_request.wait(10)
            in_request.clear()
            self.assertTrue(wait_turn())           # a sweep is due: this waits until it has run
            in_request.set()
            in_request.clear()
            return tenants.DiscoveryRun()
        s = self.make(clock, discovery, market_fn=market, first_discovery_delay=950.0)
        s.start()
        self.assertTrue(wait_for(lambda: market_starts == [0.0]))
        clock.set(900.0)
        self.assertTrue(wait_for(lambda: market_starts == [0.0, 900.0]))
        clock.set(950.0)                           # discovery is due while the sweep runs: it waits
        time.sleep(0.05)
        self.assertEqual(disc_starts, [])
        hold_sweep.set()
        self.assertTrue(wait_for(lambda: disc_starts == [950.0] and in_request.is_set()))
        clock.set(1800.0)                          # a sweep is due during a discovery request: it waits for that request
        time.sleep(0.05)
        self.assertEqual(market_starts, [0.0, 900.0])
        next_request.set()
        self.assertTrue(wait_for(lambda: market_starts == [0.0, 900.0, 1800.0]))
        self.assertTrue(wait_for(lambda: s.status()["lanes"]["discovery"]["runs"] == 1))
        self.assertEqual(overlaps, [])

    def test_the_setting_turns_it_off_and_on(self):
        clock, starts = FakeClock(0.0), []
        self.store.set_setting(tenants.ENABLED_KEY, False)
        s = self.make(clock, lambda *a, **k: starts.append(clock()) or tenants.DiscoveryRun())
        s.start()
        clock.set(3600.0)
        self.assertTrue(wait_for(lambda: s.status()["next_discovery_at"] == 3600.0 + DAY))
        self.assertEqual(starts, [])
        self.store.set_setting(tenants.ENABLED_KEY, True)
        clock.set(3600.0 + DAY)
        self.assertTrue(wait_for(lambda: starts == [3600.0 + DAY]))

    def test_a_restart_keeps_the_day_of_the_last_run(self):
        self.store.set_setting(tenants.STATE_KEY, {"last_run": 1000.0})
        s = self.make(FakeClock(1000.0 + 7200), quick("discovery"))
        s.start()
        self.assertEqual(s.status()["next_discovery_at"], 1000.0 + DAY)
        s.stop()
        self.store.set_setting(tenants.STATE_KEY, {"last_run": 1000.0 - 3 * DAY})
        s = self.make(FakeClock(1000.0), quick("discovery"))
        s.start()
        self.assertEqual(s.status()["next_discovery_at"], 1000.0 + 3600)

    def test_without_a_discovery_function_there_is_no_lane(self):
        s = Scheduler(self.store, load_profile=Profile, rescore_at_start=False, watch_fn=quick("watch"),
                      market_fn=quick("market"), feeds_fn=quick("feeds"))
        self.addCleanup(s.stop)
        s.start(run_immediately=False)
        s.run_now("discovery")
        st = s.status()
        self.assertIsNone(st["next_discovery_at"])
        self.assertEqual(st["lanes"]["discovery"]["state"], "idle")
        self.assertNotIn("discovery", s._threads)


class EngineSide(Base):
    def test_the_run_logs_one_summary_event(self):
        res = tenants.DiscoveryRun(added=3)
        with mock.patch.object(tenants, "run", return_value=res) as run:
            self.assertIs(engine.run_board_discovery(self.store, Profile()), res)
        self.assertTrue(callable(run.call_args.kwargs["registry"]))
        self.assertIn("Found 3 new companies' careers boards today", [e["message"] for e in self.store.recent_events(5)])

    def test_the_market_sweep_reads_found_boards_but_not_twice_and_not_dream_ones(self):
        self.src.market = [Company("Acme Corp", "greenhouse", "acme", tier="market")]
        self.src.boards[("keka", "globex")] = [mk_job(1, "Backend Engineer", source="keka", token="globex", company="Globex")]
        self.store.add_found_boards([Company("Globex", "keka", "globex", True, "found"),
                                     Company("Acme Corp", "greenhouse", "ACME", True, "found"),
                                     Company("Initech", "keka", "initech", True, "found")])
        self.store.add_dream(Company("Initech", "keka", "initech"))
        self.assertEqual(self.store.add_found_boards([Company("Globex", "keka", "globex", True, "found")]), 0)
        res = engine.run_market_sweep(self.store, Profile(), full=True)
        self.assertEqual(res.boards_total, 2)
        self.assertEqual(self.src.fetch_calls, 2)
        self.assertEqual({k.lower() for k in self.store.board_checks()}, {"greenhouse:acme", "keka:globex"})
        cov = engine._coverage_now(self.store, time.time())
        self.assertEqual(cov["total"], 3, "registry, found and the dream board")
