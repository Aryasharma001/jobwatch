"""Assisted apply only: no scan, lane, tick, refill or startup step ever queues, starts or submits an application."""
from __future__ import annotations

import time
import unittest
from unittest import mock

from jobwatch import engine
from jobwatch.ext import queue as ext_queue
from jobwatch.models import Company, Profile

from tests.web.helpers import Base, mk_job


def _auto_profile() -> Profile:
    p = Profile(current_title="Backend Engineer", stack_words=["Go", "Postgres", "Kafka"])
    p.auto_apply, p.auto_submit = True, True          # the old Auto mode switches: they must do nothing now
    return p


class NoApplyFromEngine(Base):
    def setUp(self):
        super().setUp()
        self.profile = _auto_profile()
        engine.save_profile(self.profile)
        self.submit = mock.patch.object(engine.APPLY, "submit", wraps=engine.APPLY.submit)
        self.submitted = self.submit.start()
        self.addCleanup(self.submit.stop)
        self.ext_add = mock.patch.object(ext_queue, "add", wraps=ext_queue.add)
        self.ext_added = self.ext_add.start()
        self.addCleanup(self.ext_add.stop)
        self.store.add_company(Company("Acme Corp", "greenhouse", "acme"))
        self.src.market = [Company("Globex", "ashby", "globex", tier="market")]

    def _boards(self, n0: int, n: int) -> None:
        self.src.boards[("greenhouse", "acme")] = [mk_job(i, f"Backend Engineer, team {i}") for i in range(n0, n)]
        self.src.boards[("ashby", "globex")] = [mk_job(100 + i, f"Backend Engineer, team {i}", source="ashby", token="globex",
                                                       company="Globex") for i in range(n0, n)]
        self.src.feed_jobs = [mk_job(200 + i, f"Backend Engineer, team {i}", source="remoteok", token="feed",
                                     company="Initech") for i in range(n0, n)]

    def assert_nothing_applied(self) -> None:
        engine.APPLY.wait_idle(2)
        self.assertEqual(self.store.list_applications(), [])
        self.assertEqual(engine.APPLY.pending(), 0)
        self.assertEqual(engine.APPLY.live_ids(), set())
        self.assertEqual(ext_queue.list(self.store), [])
        self.submitted.assert_not_called()
        self.ext_added.assert_not_called()

    def test_full_dream_market_and_feed_cycles_create_no_application(self):
        self._boards(0, 3)
        engine.run_watch_cycle(self.store, self.profile)          # quiet first scans
        engine.run_market_sweep(self.store, self.profile)
        engine.run_feeds(self.store, self.profile)
        self._boards(0, 8)                                       # new matching jobs everywhere
        res = engine.run_watch_cycle(self.store, self.profile)
        self.assertGreater(res.new, 0)
        res = engine.run_market_sweep(self.store, self.profile)
        self.assertGreater(res.new, 0)
        res = engine.run_feeds(self.store, self.profile)
        self.assertGreater(res.new, 0)
        self.assertGreater(self.store.count_jobs(tiers=["strong"]), 10)
        self.assert_nothing_applied()

    def test_ticks_refill_reroute_startup_and_kick_do_nothing(self):
        self._boards(0, 3)
        engine.run_watch_cycle(self.store, self.profile)
        self._boards(0, 6)
        engine.run_watch_cycle(self.store, self.profile)
        engine.apply_tick(self.store)
        engine.ext_refill(self.store)
        self.assertEqual(engine.reroute_ext_jobs(self.store), [])
        engine.ext_startup(self.store)
        r = engine.kick_auto_apply(self.store, self.profile, wait=None)
        self.assertEqual((r["queued"], r["started"]), (0, False))
        self.assertEqual(engine.start_initial_apply(self.store, self.profile)["queued"], 0)
        self.assertEqual(engine.unpark_answered(self.store), [])
        self.assertEqual(engine.refill_queue(self.store, engine.UNATTENDED)["queued"], 0)
        jid = self.store.list_jobs(tiers=["strong"], limit=1)[0]["id"]
        self.assertEqual(engine.requeue_answered(self.store, [(jid, [])])["queued"], [])
        self.assertEqual(engine.session_alerts(self.store, force=True), [])
        self.assertEqual(engine.session_searches(self.store), [])
        self.assert_nothing_applied()

    def test_scheduler_lanes_never_apply(self):
        from jobwatch.scheduler import Scheduler
        self._boards(0, 4)
        s = Scheduler(self.store, load_profile=lambda: self.profile, jitter=0, first_market_delay=0, tick=0.01)
        self.addCleanup(s.stop)
        s.start()
        end = time.time() + 10
        while time.time() < end and not (s.status()["last_watch"] and s.status()["last_market"]):
            time.sleep(0.02)
        self._boards(0, 7)
        s.run_now("watch")
        s.run_now("market")
        time.sleep(0.5)
        s.stop()
        self.assertTrue(s.status()["last_watch"] and s.status()["last_market"])
        self.assert_nothing_applied()

    def test_no_auto_apply_wording_in_engine_texts(self):
        texts = [engine.PROFILE_UNREADABLE_TEXT, engine.kick_auto_apply(self.store, self.profile, wait=None)["reason"],
                 engine.CycleResult(kind="watch").summary(), engine.CycleResult(kind="market").summary()]
        for t in texts:
            low = t.lower()
            for bad in ("auto apply", "auto-apply", "automatic", "auto mode", "by itself", "sign in", "signed-in"):
                self.assertNotIn(bad, low, t)


if __name__ == "__main__":
    unittest.main()
