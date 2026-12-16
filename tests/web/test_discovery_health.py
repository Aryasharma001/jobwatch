"""Discovery must not depend on the apply queues, and a cycle says which boards gave jobs, which gave none and which failed."""
from __future__ import annotations

import unittest

from jobwatch import engine, notify
from jobwatch.models import Company, Profile

from tests.web.helpers import Base, mk_job


def board_jobs(token, ats, n, start=1, title="Backend Engineer"):
    return [mk_job(start + i, f"{title} {start + i}", source=ats, token=token, company=token.title()) for i in range(n)]


class DiscoveryHealthTests(Base):
    def setUp(self):
        super().setUp()
        self.store.add_company(Company("Acme", "greenhouse", "acme"))
        self.store.add_company(Company("Globex", "lever", "globex"))
        self.profile = Profile()

    def events(self, level=None):
        return [e for e in self.store.recent_events(200) if level is None or e["level"] == level]

    def test_per_source_counts_are_kept(self):
        self.src.boards[("greenhouse", "acme")] = board_jobs("acme", "greenhouse", 2)
        self.src.boards[("lever", "globex")] = board_jobs("globex", "lever", 1)
        engine.run_watch_cycle(self.store, self.profile)
        self.src.boards[("greenhouse", "acme")] = board_jobs("acme", "greenhouse", 5)
        self.src.boards[("lever", "globex")] = RuntimeError("boom")
        res = engine.run_watch_cycle(self.store, self.profile)
        self.assertEqual(res.by_source["greenhouse"], {"companies": 1, "fetched": 5, "new": 3, "errors": 0, "empty": 0})
        self.assertEqual(res.by_source["lever"], {"companies": 0, "fetched": 0, "new": 0, "errors": 1, "empty": 0})
        self.assertEqual(self.store.get_setting("last_cycle")["by_source"]["greenhouse"]["new"], 3)

    def test_a_board_that_goes_quiet_is_reported(self):
        self.src.boards[("greenhouse", "acme")] = board_jobs("acme", "greenhouse", 4)
        engine.run_watch_cycle(self.store, self.profile)
        self.src.boards[("greenhouse", "acme")] = []
        res = engine.run_watch_cycle(self.store, self.profile)
        self.assertEqual(res.empty_boards, 1)
        self.assertEqual(res.by_source["greenhouse"]["empty"], 1)
        self.assertIn("1 board(s) returned no jobs", res.summary())
        warn = [e["message"] for e in self.events("warn") if "returned no jobs" in e["message"]]
        self.assertEqual(len(warn), 1)
        self.assertIn("greenhouse:acme", warn[0])

    def test_an_empty_new_board_is_not_a_warning(self):
        res = engine.run_watch_cycle(self.store, self.profile)
        self.assertEqual(res.empty_boards, 0)
        self.assertNotIn("returned no jobs", res.summary())
        self.assertEqual([e for e in self.events() if "returned no jobs" in e["message"]], [])

    def test_every_source_failing_is_an_error_event(self):
        self.src.boards[("greenhouse", "acme")] = RuntimeError("down")
        self.src.boards[("lever", "globex")] = RuntimeError("down")
        res = engine.run_watch_cycle(self.store, self.profile)
        self.assertEqual(res.errors, 2)
        self.assertTrue([e for e in self.events("error") if "every source failed" in e["message"]])

    def test_one_failing_source_is_not_an_all_failed_error(self):
        self.src.boards[("greenhouse", "acme")] = RuntimeError("down")
        self.src.boards[("lever", "globex")] = board_jobs("globex", "lever", 1)
        engine.run_watch_cycle(self.store, self.profile)
        self.assertEqual([e for e in self.events("error") if "every source failed" in e["message"]], [])


class DiscoveryIsIndependentOfQueuesTests(Base):
    def setUp(self):
        super().setUp()
        self.store.add_company(Company("Acme", "greenhouse", "acme"))
        notify.clear_feed()

    def fill_needs_you(self, n=50):
        for i in range(n):
            jid = self.add_job(1000 + i, "Backend Engineer", company=f"Seed {i}", token=f"seed{i}")
            self.store.set_application(jid, "NEEDS_HUMAN", "missing: Why us? [essay]")

    def test_full_needs_you_does_not_hold_back_new_jobs(self):
        for mode in ("review", "auto", "off"):
            with self.subTest(mode=mode):
                profile = Profile()
                engine.set_auto_mode(profile, mode)
                token = f"acme{mode}"
                self.store.add_company(Company("Acme", "greenhouse", token))
                self.src.boards[("greenhouse", token)] = board_jobs(token, "greenhouse", 1)
                engine.run_watch_cycle(self.store, profile)
                if mode == "review":
                    self.fill_needs_you(50)
                self.src.boards[("greenhouse", token)] = board_jobs(token, "greenhouse", 6)
                before = self.store.count_jobs(tiers=["strong", "stretch", "other"])
                res = engine.run_watch_cycle(self.store, profile)
                engine.APPLY.wait_idle(10)
                self.assertEqual(res.new, 5)
                self.assertEqual(res.strong, 5)
                self.assertEqual(self.store.count_jobs(tiers=["strong", "stretch", "other"]) - before, 5)
                self.assertEqual(self.store.count_jobs(tiers=["strong"], states=["new"], company=token.title()), 6)


if __name__ == "__main__":
    unittest.main()
