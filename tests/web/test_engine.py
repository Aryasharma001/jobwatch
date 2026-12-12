from __future__ import annotations

import unittest
from unittest import mock

from jobwatch import engine, notify
from jobwatch.models import Company, Profile

from tests.web.helpers import Base, Q, mk_job


def acme(token="acme", ats="greenhouse"):
    return Company("Acme Corp", ats, token)


class WatchCycleTests(Base):
    def setUp(self):
        super().setUp()
        self.store.add_company(acme())
        self.profile = Profile()

    def alerts(self):
        return notify.alerts_since(0)

    def test_first_scan_is_baseline_no_alerts(self):
        self.src.boards[("greenhouse", "acme")] = [mk_job(1, "Backend Engineer"), mk_job(2, "Platform Engineer")]
        res = engine.run_watch_cycle(self.store, self.profile)
        self.assertEqual(res.baselined, 1)
        self.assertEqual(res.new, 0)
        self.assertEqual(self.alerts(), [])
        self.assertEqual(self.store.count_jobs(tiers=["strong", "stretch", "other"]), 2)   # stored for the Jobs page

    def test_writes_last_cycle_setting_for_stats(self):
        self.src.boards[("greenhouse", "acme")] = [mk_job(1, "Backend Engineer")]
        engine.run_watch_cycle(self.store, self.profile)
        self.assertEqual(self.store.stats()["last_cycle"]["kind"], "watch")
        self.assertIn("Watchlist check", self.store.get_setting("last_cycle")["summary"])

    def test_new_jobs_alert_by_tier(self):
        self.src.boards[("greenhouse", "acme")] = [mk_job(1, "Backend Engineer")]
        engine.run_watch_cycle(self.store, self.profile)
        self.src.boards[("greenhouse", "acme")] = [mk_job(1, "Backend Engineer"), mk_job(2, "Backend Developer"),
                                                    mk_job(3, "Platform Engineer"), mk_job(4, "Senior Staff Thing"),
                                                    mk_job(5, "Sales Manager")]
        res = engine.run_watch_cycle(self.store, self.profile)
        self.assertEqual((res.strong, res.stretch), (1, 1))
        a = self.alerts()
        self.assertEqual(len(a), 2)
        strong = [x for x in a if x["loud"]]
        soft = [x for x in a if not x["loud"]]
        self.assertEqual(len(strong), 1)
        self.assertIn("STRONG", strong[0]["title"])
        self.assertEqual(len(soft), 1)
        self.assertTrue(strong[0]["link"].startswith("/job/"))
        # a third pass sees nothing new: no duplicate alerts
        engine.run_watch_cycle(self.store, self.profile)
        self.assertEqual(len(self.alerts()), 2)

    def test_source_error_never_aborts_cycle(self):
        self.store.add_company(Company("Beta Inc", "lever", "beta"))
        self.src.boards[("greenhouse", "acme")] = RuntimeError("boom")
        self.src.boards[("lever", "beta")] = [mk_job(1, "Backend Engineer", source="lever", token="beta", company="Beta Inc")]
        res = engine.run_watch_cycle(self.store, self.profile)
        self.assertEqual(res.errors, 1)
        self.assertEqual(res.baselined, 1)
        self.assertTrue(any("boom" in m for m in res.error_messages))
        self.assertTrue(any("source error" in e["message"] for e in self.store.recent_events(20)))

    def test_lazy_description_fetch_and_rescore(self):
        self.src.boards[("greenhouse", "acme")] = [mk_job(1, "Backend Engineer")]
        engine.run_watch_cycle(self.store, self.profile)   # baseline
        self.src.boards[("greenhouse", "acme")] = [mk_job(1, "Backend Engineer"), mk_job(2, "NEEDDESC Backend"),
                                                    mk_job(3, "NEEDDESC OLD")]
        res = engine.run_watch_cycle(self.store, self.profile)
        self.assertEqual(len(self.src.desc_calls), 2)
        self.assertEqual(res.strong, 1)        # job 2 became strong after its description; job 3 became 'other'
        self.assertEqual(res.stretch, 0)

    def test_no_description_fetch_during_baseline(self):
        self.src.boards[("greenhouse", "acme")] = [mk_job(1, "NEEDDESC Backend")]
        engine.run_watch_cycle(self.store, self.profile)
        self.assertEqual(self.src.desc_calls, [])

    def test_empty_board_still_counts_as_baselined(self):
        self.src.boards[("greenhouse", "acme")] = []
        engine.run_watch_cycle(self.store, self.profile)
        self.src.boards[("greenhouse", "acme")] = [mk_job(1, "Backend Engineer")]
        res = engine.run_watch_cycle(self.store, self.profile)
        self.assertEqual(res.strong, 1)

    def test_os_popup_cap_with_summary(self):
        self.src.boards[("greenhouse", "acme")] = [mk_job(0, "Backend Engineer")]
        engine.run_watch_cycle(self.store, self.profile)
        self.src.boards[("greenhouse", "acme")] = [mk_job(i, f"Backend Engineer {i}") for i in range(0, 8)]
        with mock.patch.object(notify, "notify", wraps=notify.notify) as n:
            engine.run_watch_cycle(self.store, self.profile)
        flags = [c.kwargs.get("os_level", True) for c in n.call_args_list]
        self.assertEqual(sum(1 for f in flags if f), engine.ALERT_OS_LIMIT + 1)  # 3 popups + 1 summary
        self.assertEqual(len(self.alerts()), 7 + 1)


class AutoApplyTests(Base):
    def setUp(self):
        super().setUp()
        self.store.add_company(acme())
        self.profile = Profile(auto_apply=True, auto_submit=False, max_apply_per_day=2)
        self.src.boards[("greenhouse", "acme")] = [mk_job(0, "Seed Platform")]
        engine.run_watch_cycle(self.store, self.profile)   # baseline

    def cycle(self, jobs, source="greenhouse", profile=None):
        self.src.boards[("greenhouse", "acme")] = [mk_job(0, "Seed Platform")] + jobs
        res = engine.run_watch_cycle(self.store, profile or self.profile)
        engine.APPLY.wait_idle(10)
        return res

    def test_strong_applyable_auto_applies(self):
        res = self.cycle([mk_job(1, "Backend Engineer")])
        self.assertEqual(res.queued_apply, 1)
        self.assertEqual(len(self.apply.runs), 1)
        self.assertFalse(self.apply.runs[0]["auto_submit"])
        job = self.store.list_jobs(q="Backend")[0]
        self.assertEqual(self.store.get_job(job["id"])["app_status"], "FILLED")

    def test_auto_submit_flag_is_passed_only_in_auto_mode(self):
        self.profile.auto_submit = True
        self.cycle([mk_job(1, "Backend Engineer")])
        self.assertTrue(self.apply.runs[0]["auto_submit"])

    def test_off_means_no_apply(self):
        self.profile.auto_apply = False
        res = self.cycle([mk_job(1, "Backend Engineer")])
        self.assertEqual(res.queued_apply, 0)
        self.assertEqual(self.apply.runs, [])
        self.assertEqual(res.strong, 1)   # still alerts

    def test_stretch_is_never_auto_applied(self):
        res = self.cycle([mk_job(1, "Platform Engineer")])
        self.assertEqual((res.stretch, res.queued_apply), (1, 0))

    def test_alert_only_source_is_not_auto_applied(self):
        self.store.add_company(Company("Beta Inc", "lever", "beta"))
        self.src.boards[("lever", "beta")] = [mk_job(0, "Seed Platform", source="lever", token="beta", company="Beta Inc")]
        engine.run_watch_cycle(self.store, self.profile)
        self.src.boards[("lever", "beta")].append(mk_job(1, "Backend Engineer", source="lever", token="beta", company="Beta Inc"))
        res = engine.run_watch_cycle(self.store, self.profile)
        engine.APPLY.wait_idle(10)
        self.assertEqual((res.strong, res.queued_apply), (1, 0))
        self.assertEqual(self.apply.runs, [])
        self.assertIn("Open the posting", [a for a in notify.alerts_since(0) if a["loud"]][-1]["message"])

    def test_daily_cap(self):
        for i in (11, 12):   # two applications already filled today
            jid = self.add_job(i, f"Backend Engineer {i}", token="other")
            self.store.set_application(jid, "FILLED", "x")
        res = self.cycle([mk_job(1, "Backend Engineer")])
        self.assertEqual(res.queued_apply, 0)
        self.assertEqual(self.apply.runs, [])

    def test_cap_counts_queued_auto_applies_in_same_cycle(self):
        res = self.cycle([mk_job(i, f"Backend Engineer {i}") for i in range(1, 6)])
        self.assertLessEqual(res.queued_apply, 2)
        self.assertLessEqual(len(self.apply.runs), 2)

    def test_missing_answers_queue_needs_human_with_loud_alert(self):
        self.apply.missing = [Q("Notice period?")]
        notify.clear_feed()
        self.cycle([mk_job(1, "Backend Engineer")])
        self.assertEqual(self.apply.runs, [])           # never filled or submitted
        job = self.store.list_jobs(q="Backend")[0]
        self.assertEqual(self.store.get_job(job["id"])["app_status"], "NEEDS_HUMAN")
        loud = [a for a in notify.alerts_since(0) if a["loud"] and a["kind"] == "needs"]
        self.assertEqual(len(loud), 1)

    def test_apply_exception_becomes_error_status_and_worker_survives(self):
        def boom(*a, **k):
            raise RuntimeError("browser exploded")
        self.apply.run_apply = boom
        self.cycle([mk_job(1, "Backend Engineer")])
        job = self.store.list_jobs(q="Backend")[0]
        self.assertEqual(self.store.get_job(job["id"])["app_status"], "ERROR")
        self.apply.run_apply = lambda *a, **k: ("FILLED", "ok")
        j2 = self.add_job(77, "Backend Another")
        self.assertTrue(engine.APPLY.submit(self.store, j2, origin="ui"))
        engine.APPLY.wait_idle(10)
        self.assertEqual(self.store.get_job(j2)["app_status"], "FILLED")

    def test_duplicate_submit_is_ignored(self):
        import threading
        gate = threading.Event()
        self.apply.run_apply = lambda *a, **k: (gate.wait(5), ("FILLED", "ok"))[1]
        jid = self.add_job(5, "Backend Engineer Z")
        self.assertTrue(engine.APPLY.submit(self.store, jid))
        self.assertFalse(engine.APPLY.submit(self.store, jid))
        gate.set()
        engine.APPLY.wait_idle(10)


class MarketSweepTests(Base):
    def test_threads_bounded_baseline_and_feeds(self):
        comps = [Company(f"Co{i}", "greenhouse", f"co{i}", tier="market") for i in range(24)]
        self.src.market = comps
        for c in comps:
            self.src.boards[(c.ats, c.token)] = [mk_job(1, "Backend Engineer", token=c.token, company=c.name)]
        self.src.feed_jobs = [mk_job(9, "Backend Engineer", source="remoteok", token="remoteok", company="Remote Co")]
        self.src.delay = 0.05
        p = Profile()
        res = engine.run_market_sweep(self.store, p)
        self.assertEqual(res.kind, "market")
        self.assertLessEqual(self.src.max_active, 6)
        self.assertGreater(self.src.max_active, 1)
        self.assertEqual(res.baselined, 25)
        self.assertEqual(notify.alerts_since(0), [])
        self.src.boards[("greenhouse", "co3")].append(mk_job(2, "Backend Engineer Two", token="co3", company="Co3"))
        self.src.feed_jobs.append(mk_job(10, "Platform Engineer", source="remoteok", token="remoteok", company="Remote Co"))
        res = engine.run_market_sweep(self.store, p)
        self.assertEqual((res.strong, res.stretch), (1, 1))
        self.assertEqual(self.store.get_setting("last_market")["strong"], 1)

    def test_should_stop_ends_sweep_early(self):
        comps = [Company(f"Co{i}", "greenhouse", f"co{i}", tier="market") for i in range(30)]
        self.src.market = comps
        self.src.delay = 0.02
        res = engine.run_market_sweep(self.store, Profile(), should_stop=lambda: True)
        self.assertLess(self.src.fetch_calls, 30)
        self.assertTrue(res.finished)

    def test_feed_failure_is_logged_not_raised(self):
        def bad(profile, on_error=None):
            raise RuntimeError("feed down")
        self.src.fetch_market_feeds = bad
        res = engine.run_market_sweep(self.store, Profile())
        self.assertEqual(res.errors, 1)


class ProfileStorageTests(Base):
    def test_roundtrip_modes_and_tolerance(self):
        p = Profile(yoe=3.5, families=["backend", "ml"], locations=["Pune"], interval_minutes=10)
        engine.set_auto_mode(p, "review")
        engine.save_profile(p)
        q = engine.load_profile()
        self.assertEqual((q.yoe, q.families, q.locations, engine.auto_mode(q)), (3.5, ["backend", "ml"], ["Pune"], "review"))
        engine.set_auto_mode(q, "auto")
        self.assertTrue(q.auto_apply and q.auto_submit)
        engine.set_auto_mode(q, "off")
        self.assertFalse(q.auto_apply or q.auto_submit)
        from jobwatch import paths
        paths.profile_path().write_text('{"yoe": "oops", "unknown": 1, "families": "x"}')
        r = engine.load_profile()
        self.assertEqual(r.yoe, Profile().yoe)

    def test_clean_families(self):
        self.assertEqual(engine.clean_families(["backend", "nope"]), ["backend"])
        self.assertEqual(engine.clean_families([]), ["backend"])


if __name__ == "__main__":
    unittest.main()
