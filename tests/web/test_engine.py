from __future__ import annotations

import os
import threading
import time
import unittest
from unittest import mock

from jobwatch import engine, notify
from jobwatch.models import Company, Profile

from tests.web.helpers import Base, Q, mk_job


_saved_sleep = []


def setUpModule():
    # pacing between automatic applications must never really wait in tests
    _saved_sleep.append(engine.APPLY.sleep)
    engine.APPLY.sleep = lambda seconds: None


def tearDownModule():
    engine.APPLY.sleep = _saved_sleep.pop()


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

    def test_update_profile_changes_one_field_and_keeps_the_rest(self):
        from jobwatch import paths
        engine.save_profile(Profile(yoe=4.0, locations=["Pune"], max_apply_per_day=7))
        engine.update_profile(lambda q: setattr(q, "max_apply_per_day", 3))
        q = engine.load_profile()
        self.assertEqual((q.yoe, q.locations, q.max_apply_per_day), (4.0, ["Pune"], 3))
        self.assertEqual(sorted(x.name for x in paths.profile_path().parent.glob("profile*")), [paths.profile_path().name])

    def test_a_save_cannot_land_inside_an_update(self):
        engine.save_profile(Profile(yoe=1.0, max_apply_per_day=5))
        inside, order = threading.Event(), []

        def change(q):
            inside.set()
            time.sleep(0.3)
            q.max_apply_per_day = 9
            order.append("update done")

        def user_save():
            inside.wait(5)
            engine.save_profile(Profile(yoe=6.0, max_apply_per_day=5))
            order.append("user saved")

        t = threading.Thread(target=user_save)
        t.start()
        engine.update_profile(change)
        t.join()
        self.assertEqual(order, ["update done", "user saved"])
        self.assertEqual(engine.load_profile().yoe, 6.0)

    def test_parallel_saves_never_fail_on_a_shared_temp_file(self):
        errors = []

        def save(n):
            try:
                for _ in range(20):
                    engine.save_profile(Profile(yoe=float(n)))
            except Exception as e:
                errors.append(e)

        ts = [threading.Thread(target=save, args=(n,)) for n in range(6)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        self.assertEqual(errors, [])
        self.assertIn(engine.load_profile().yoe, {0.0, 1.0, 2.0, 3.0, 4.0, 5.0})

    def test_a_waiting_refresh_does_not_hold_up_another_refresh(self):
        import itertools
        release, joined = threading.Event(), threading.Event()

        class SlowRescore:
            def join(self, timeout=None):
                joined.set()
                release.wait(10)

        shapes = itertools.count()
        with mock.patch.object(engine, "rescore_async", return_value=SlowRescore()), \
                mock.patch.object(engine, "_map_shape", side_effect=lambda m: next(shapes)):
            slow = threading.Thread(target=engine.refresh_domains, args=(self.store, Profile()), kwargs={"wait": True})
            slow.start()
            self.assertTrue(joined.wait(5))
            done = []
            quick = threading.Thread(target=lambda: done.append(engine.refresh_domains(self.store, Profile())))
            quick.start()
            quick.join(3)
            finished = not quick.is_alive()
            release.set()
            slow.join(5)
            quick.join(5)
        self.assertTrue(finished, "a profile save would hang behind a long re-score")
        self.assertEqual(done, [[]])

    def test_clean_families(self):
        self.assertEqual(engine.clean_families(["backend", "nope"]), ["backend"])
        self.assertEqual(engine.clean_families([]), ["backend"])


FINTECH_DESC = ("We build payment processing and lending products for banks and merchants: ledger, reconciliation, "
                "fraud detection and KYC.")
HEALTH_DESC = "Our platform helps clinicians and hospitals with electronic health records so patients get better care."


def wait_for(cond, timeout=8.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


class DomainProfileTests(Base):
    def test_new_fields_roundtrip_with_validation(self):
        p = Profile(past_employers=["Acme Corp", " Globex "], domains=["fintech", "nope", "fintech", "health"],
                    domain_mode="focus", domains_auto=False)
        engine.save_profile(p)
        q = engine.load_profile()
        self.assertEqual(q.past_employers, ["Acme Corp", "Globex"])
        self.assertEqual(q.domains, ["fintech", "health"])
        self.assertEqual((q.domain_mode, q.domains_auto), ("focus", False))
        from jobwatch import paths
        paths.profile_path().write_text('{"domain_mode": "weird", "domains": "fintech", "past_employers": "Acme Corp, Globex;"}')
        r = engine.load_profile()
        self.assertEqual((r.domain_mode, r.domains, r.past_employers), ("prefer", [], ["Acme Corp", "Globex"]))
        self.assertTrue(r.domains_auto)

    def test_scorer_passes_company_domains_only_when_supported(self):
        from jobwatch import matching as real
        cmap = {"Acme Corp": {"fintech": 0.9}}
        fake = engine._scorer(Profile(), cmap)      # FakeMatching.score(job, profile) has no such parameter
        self.assertEqual(fake(mk_job(1, "Backend Engineer")).tier, "strong")
        engine.matching = lambda: real
        f = engine._scorer(Profile(domains=["fintech"]), cmap)(mk_job(1, "Backend Engineer", desc="2 years of experience."))
        self.assertEqual(f.domains, ["fintech"])
        self.assertTrue(any(r.startswith("matches your background") for r in f.reasons))


class DomainEngineTests(Base):
    def setUp(self):
        super().setUp()
        from jobwatch import matching as real
        engine.matching = lambda: real            # real domain-aware scoring for these tests

    def store_jobs(self, company, desc, n=3, token=None):
        from jobwatch import matching as real
        jobs = [mk_job(i, "Backend Engineer", token=token or company.lower().replace(" ", ""), company=company,
                       desc=desc + " 2 years of experience.") for i in range(n)]
        return self.store.upsert_jobs(jobs, [real.score(j, Profile()) for j in jobs])

    def test_company_domain_map_builds_once_then_reads_cache(self):
        self.store_jobs("Acme Corp", FINTECH_DESC)
        m = engine.company_domain_map(self.store)
        self.assertIn("fintech", m["Acme Corp"])
        self.assertEqual(self.store.get_setting("company_domains"), m)
        self.store.set_setting("company_domains", {"Acme Corp": {"health": 0.5}})
        self.assertEqual(engine.company_domain_map(self.store), {"Acme Corp": {"health": 0.5}})

    def test_refresh_infers_saves_and_rescores(self):
        ids = self.store_jobs("Acme Corp", FINTECH_DESC)
        self.store_jobs("Globex", HEALTH_DESC)
        p = Profile(past_employers=["ACME corp"])
        engine.save_profile(p)
        before = self.store.get_job(ids[0])["score"]
        got = engine.refresh_domains(self.store, p, wait=True)
        self.assertEqual(got, ["fintech"])
        self.assertEqual(p.domains, ["fintech"])
        self.assertEqual(engine.load_profile().domains, ["fintech"])
        row = self.store.get_job(ids[0])
        self.assertEqual(row["domains"], ["fintech"])
        self.assertGreater(row["score"], before)
        self.assertTrue(any(r.startswith("matches your background") for r in row["reasons"]))
        self.assertIn("Globex", self.store.get_setting("company_domains"))

    def test_refresh_respects_manual_domains_unless_forced(self):
        self.store_jobs("Acme Corp", FINTECH_DESC)
        p = Profile(past_employers=["Acme Corp"], domains=["gaming"], domains_auto=False)
        engine.save_profile(p)
        self.assertEqual(engine.refresh_domains(self.store, p), ["gaming"])
        self.assertEqual(engine.load_profile().domains, ["gaming"])
        self.assertIn("Acme Corp", self.store.get_setting("company_domains"))     # the map is refreshed anyway
        self.assertEqual(engine.refresh_domains(self.store, p, force=True, wait=True), ["fintech"])
        self.assertEqual(engine.load_profile().domains, ["fintech"])

    def test_refresh_without_profile_file_does_not_create_one(self):
        p = Profile(past_employers=["Globex Health"])
        self.assertEqual(engine.refresh_domains(self.store, p), ["health"])
        self.assertFalse(engine.profile_exists())

    def test_refresh_never_raises(self):
        class Broken:
            def __getattr__(self, name):
                raise RuntimeError("db down")
        self.assertEqual(engine.refresh_domains(Broken(), Profile(domains=["media"])), ["media"])

    def test_empty_inference_clears_nothing_when_nothing_known(self):
        p = Profile()
        self.assertEqual(engine.refresh_domains(self.store, p), [])

    def test_ingest_uses_company_map_for_new_jobs(self):
        self.store.add_company(acme())
        self.src.boards[("greenhouse", "acme")] = [mk_job(1, "Backend Engineer", desc="2 years of experience.")]
        engine.run_watch_cycle(self.store, Profile())                 # baseline
        self.store.set_setting("company_domains", {"Acme Corp": {"fintech": 0.9}})
        self.src.boards[("greenhouse", "acme")].append(mk_job(2, "Backend Developer", desc="2 years of experience."))
        engine.run_watch_cycle(self.store, Profile(domains=["fintech"], domains_auto=False))
        row = self.store.list_jobs(q="Developer")[0]
        self.assertEqual(row["domains"], ["fintech"])
        self.assertTrue(any(r.startswith("matches your background") for r in row["reasons"]))

    def test_watch_cycle_with_new_company_refreshes_domains(self):
        self.store.add_company(acme())
        self.src.boards[("greenhouse", "acme")] = [mk_job(i, "Backend Engineer", desc=FINTECH_DESC) for i in range(3)]
        engine.run_watch_cycle(self.store, Profile(past_employers=["Acme Corp"]))
        self.assertIn("fintech", self.store.get_setting("company_domains")["Acme Corp"])
        self.store.set_setting("company_domains", {})
        engine.run_watch_cycle(self.store, Profile())          # no new company: no refresh
        self.assertEqual(self.store.get_setting("company_domains"), {})


def ready_answers(tmp, **over):
    resume = os.path.join(tmp, "resume.pdf")
    with open(resume, "wb") as f:
        f.write(b"%PDF-1.4 fake")
    a = {"first_name": "Test", "last_name": "User", "email": "test@example.com", "phone": "+1 555 0100",
         "resume_path": f'"{resume}"', "rules": []}
    a.update(over)
    return a


class JourneyTests(Base):
    def test_checklist_rules(self):
        self.apply.answers = ready_answers(self.tmp)
        self.assertTrue(all(i["ok"] for i in engine.setup_checklist()))
        self.assertEqual([i["key"] for i in engine.setup_checklist()], ["name", "email", "phone", "resume"])
        for over, key in [({"last_name": " "}, "name"), ({"email": "test.example.com"}, "email"), ({"phone": ""}, "phone"),
                          ({"resume_path": os.path.join(self.tmp, "missing.pdf")}, "resume"),
                          ({"resume_path": self.tmp}, "resume")]:
            items = {i["key"]: i for i in engine.setup_checklist(ready_answers(self.tmp, **over))}
            self.assertFalse(items[key]["ok"], over)
            self.assertEqual(sum(1 for i in items.values() if not i["ok"]), 1, over)
            self.assertEqual(items[key]["fix_url"], "/profile#answers")

    def test_stages_from_welcome_to_applying(self):
        p = Profile(max_apply_per_day=5)
        j = engine.journey(self.store, p)
        self.assertEqual((j["stage"], j["profile_done"], j["sweep_done"], j["sweep_running"]), ("welcome", False, False, False))
        self.store.set_setting("welcome_seen", True)
        self.assertEqual(engine.journey(self.store, p)["stage"], "profile")
        engine.save_profile(p)
        self.assertEqual(engine.journey(self.store, p)["stage"], "sweep")
        self.src.market = [Company("Acme Corp", "greenhouse", "acme", tier="market")]
        self.src.boards[("greenhouse", "acme")] = [mk_job(1, "Backend Engineer"), mk_job(2, "Platform Engineer"),
                                                    mk_job(3, "Senior Engineer")]
        engine.run_market_sweep(self.store, p)
        j = engine.journey(self.store, p)
        self.assertEqual(j["stage"], "ready")
        self.assertTrue(j["sweep_done"])
        self.assertEqual(j["counts"], {"strong": 1, "stretch": 1, "applyable_strong": 1, "total": 3})
        self.assertEqual((j["mode"], j["ready_to_apply"]), ("off", False))
        zero = {"auto_submitted": 0, "filled_waiting": 0, "needs_you": 0, "alert_only": 0, "unconfirmed": 0, "total": 0,
                "applying_now": 0, "waiting": 0}
        self.assertEqual(j["apply"], {"started": False, "queued": 0, "done_today": 0, "cap": 5, "remaining": 5, "stats": zero,
                                      "applying_now": 0, "waiting": 0, "parallel": 3})
        self.assertIsNone(j["progress"])
        engine.set_auto_mode(p, "review")
        self.apply.answers = ready_answers(self.tmp)
        self.assertTrue(engine.journey(self.store, p)["ready_to_apply"])
        self.assertEqual(engine.start_initial_apply(self.store, p)["queued"], 1)
        engine.APPLY.wait_idle(10)
        j = engine.journey(self.store, p)
        self.assertEqual(j["stage"], "applying")
        self.assertEqual((j["apply"]["started"], j["apply"]["done_today"], j["counts"]["applyable_strong"]), (True, 1, 0))

    def test_live_progress_while_sweeping(self):
        engine.save_profile(Profile())
        gate = threading.Event()
        self.src.market = [Company(f"Co{i}", "greenhouse", f"co{i}", tier="market") for i in range(3)]
        orig = self.src.fetch_company

        def fetch(c):
            if c.token == "co2":
                gate.wait(10)
            return orig(c)
        self.src.fetch_company = fetch
        t = threading.Thread(target=engine.run_market_sweep, args=(self.store, Profile()))
        t.start()
        try:
            self.assertTrue(wait_for(lambda: (engine.journey(self.store, Profile())["progress"] or [0])[0] == 2))
            j = engine.journey(self.store, Profile())
            self.assertEqual((j["stage"], j["sweep_running"], j["progress"]), ("sweep", True, [2, 3]))
        finally:
            gate.set()
            t.join(10)
        j = engine.journey(self.store, Profile())
        self.assertEqual((j["sweep_running"], j["progress"], j["stage"]), (False, None, "ready"))

    def test_scheduler_status_is_used_for_progress(self):
        class Sched:
            def status(self):
                return {"state": "checking", "kind": "market", "progress": [4, 9]}
        j = engine.journey(self.store, Profile(), scheduler=Sched())
        self.assertEqual((j["sweep_running"], j["progress"]), (True, [4, 9]))

    def test_scheduler_reports_kind(self):
        from jobwatch.scheduler import Scheduler
        seen = {}
        gate = threading.Event()

        def market(store, profile, **k):
            gate.wait(5)
            return engine.CycleResult(kind="market")

        def watch(store, profile, **k):
            return engine.CycleResult(kind="watch")
        s = Scheduler(self.store, load_profile=Profile, watch_fn=watch, market_fn=market, jitter=0, first_market_delay=0,
                      tick=0.02)
        self.addCleanup(s.stop)
        s.start(run_immediately=False)
        self.assertTrue(wait_for(lambda: s.status()["kind"] == "market"))
        seen["during"] = s.status()["kind"]
        gate.set()
        self.assertTrue(wait_for(lambda: s.status()["state"] == "waiting" and s.status()["kind"] == ""))
        self.assertEqual(seen["during"], "market")

    def test_first_sweep_done_rules(self):
        engine.save_profile(Profile())
        self.src.market = [Company("Acme Corp", "greenhouse", "acme", tier="market")]
        self.src.boards[("greenhouse", "acme")] = RuntimeError("down")
        engine.run_market_sweep(self.store, Profile())
        self.assertFalse(self.store.get_setting("first_sweep_done", False))      # nothing fetched
        self.src.boards[("greenhouse", "acme")] = [mk_job(1, "Backend Engineer")]
        engine.run_market_sweep(self.store, Profile(), should_stop=lambda: True)
        self.assertFalse(self.store.get_setting("first_sweep_done", False))      # stopped
        engine.run_market_sweep(self.store, Profile())
        self.assertTrue(self.store.get_setting("first_sweep_done", False))
        self.assertIsInstance(self.store.get_setting("company_domains"), dict)  # refresh_domains ran

    def test_feeds_alone_count_as_fetched(self):
        self.src.feed_jobs = [mk_job(9, "Backend Engineer", source="remoteok", token="remoteok", company="Remote Co")]
        engine.run_market_sweep(self.store, Profile())
        self.assertTrue(self.store.get_setting("first_sweep_done", False))


class InitialApplyTests(Base):
    def setUp(self):
        super().setUp()
        self.store.set_setting("company_cooldown_days", 0)     # every job here is Acme Corp; the cooldown has its own tests
        self.apply.answers = ready_answers(self.tmp)
        self.profile = Profile(max_apply_per_day=10)
        engine.set_auto_mode(self.profile, "review")
        jobs = [mk_job(i, f"Backend Engineer {i}") for i in range(1, 6)]
        fits = [engine.matching().score(j, self.profile) for j in jobs]
        for k, f in enumerate(fits):
            f.score = 90 - k                                   # job 1 best ... job 5 worst
        self.ids = self.store.upsert_jobs(jobs, fits)
        self.add_job(20, "Platform Engineer")                  # stretch: never queued
        self.add_job(21, "Backend Engineer L", source="lever", token="lv")   # alert-only source
        self.store.set_job_state(self.ids[1], "dismissed")

    def run_start(self, **kw):
        r = engine.start_initial_apply(self.store, self.profile, **kw)
        engine.APPLY.wait_idle(10)
        return r

    def applied(self):
        return [r["job_id"] for r in self.apply.runs]

    def test_off_mode_refuses(self):
        engine.set_auto_mode(self.profile, "off")
        r = self.run_start()
        self.assertEqual(r["queued"], 0)
        self.assertIn("off", r["reason"].lower())
        self.assertEqual(self.apply.runs, [])
        self.assertFalse(self.store.get_setting("initial_apply_started", False))

    def test_incomplete_checklist_refuses(self):
        self.apply.answers = ready_answers(self.tmp, phone="")
        r = self.run_start()
        self.assertEqual(r["queued"], 0)
        self.assertIn("Phone", r["reason"])
        self.assertEqual(self.apply.runs, [])

    def test_review_mode_queues_best_first_without_submitting(self):
        r = self.run_start(limit=2)
        self.assertEqual(r["queued"], 2)
        self.assertEqual(self.applied(), [self.ids[0], self.ids[2]])     # dismissed job 2 skipped
        self.assertTrue(all(run["auto_submit"] is False for run in self.apply.runs))
        self.assertTrue(self.store.get_setting("initial_apply_started"))

    def test_auto_mode_submits(self):
        engine.set_auto_mode(self.profile, "auto")
        self.run_start(limit=1)
        self.assertEqual([run["auto_submit"] for run in self.apply.runs], [True])

    def test_idempotent_and_exhausts_candidates(self):
        self.assertEqual(self.run_start(limit=2)["queued"], 2)
        self.assertEqual(self.run_start(limit=2)["queued"], 2)
        r = self.run_start()
        self.assertEqual(r["queued"], 0)
        self.assertEqual(sorted(self.applied()), sorted([self.ids[0], self.ids[2], self.ids[3], self.ids[4]]))
        self.assertEqual(len(set(self.applied())), len(self.applied()))       # nothing applied twice

    def test_daily_cap_counts_today_and_pending(self):
        self.profile.max_apply_per_day = 3
        other = self.add_job(30, "Backend Engineer Done", token="done")
        self.store.set_application(other, "FILLED", "earlier today")
        self.assertEqual(self.run_start()["queued"], 2)
        r = self.run_start()
        self.assertEqual(r["queued"], 0)
        self.assertIn("limit", r["reason"].lower())

    def test_cap_includes_jobs_already_in_the_apply_queue(self):
        self.profile.max_apply_per_day = 2
        gate = threading.Event()
        self.apply.run_apply = lambda *a, **k: (gate.wait(5), ("FILLED", "ok"))[1]
        extra = self.add_job(40, "Backend Engineer Manual", token="m")
        self.assertTrue(engine.APPLY.submit(self.store, extra))
        try:
            r = engine.start_initial_apply(self.store, self.profile)
            self.assertEqual(r["queued"], 1)
        finally:
            gate.set()
            engine.APPLY.wait_idle(10)

    def test_already_queued_job_is_not_queued_again(self):
        gate = threading.Event()
        self.apply.run_apply = lambda *a, **k: (gate.wait(5), ("FILLED", "ok"))[1]
        try:
            r1 = engine.start_initial_apply(self.store, self.profile, limit=1)
            r2 = engine.start_initial_apply(self.store, self.profile, limit=1)
        finally:
            gate.set()
            engine.APPLY.wait_idle(10)
        self.assertEqual((r1["queued"], r2["queued"]), (1, 1))
        rows = [self.store.get_job(i) for i in (self.ids[0], self.ids[2])]
        self.assertTrue(all(r["app_status"] == "FILLED" for r in rows))

    def test_nothing_to_apply(self):
        for i in self.ids:
            self.store.set_job_state(i, "dismissed")
        r = self.run_start()
        self.assertEqual(r["queued"], 0)
        self.assertFalse(self.store.get_setting("initial_apply_started", False))


class AutoStartTests(Base):
    def setUp(self):
        super().setUp()
        self.src.market = [Company("Acme Corp", "greenhouse", "acme", tier="market")]
        self.src.boards[("greenhouse", "acme")] = [mk_job(1, "Backend Engineer"), mk_job(2, "Backend Developer"),
                                                    mk_job(3, "Platform Engineer")]
        self.apply.answers = ready_answers(self.tmp)
        self.store.set_setting("company_cooldown_days", 0)     # one company; the cooldown has its own tests

    def sweep(self, p):
        res = engine.run_market_sweep(self.store, p)
        engine.APPLY.wait_idle(10)
        return res

    def test_auto_mode_starts_once_after_first_sweep(self):
        p = Profile(max_apply_per_day=10)
        engine.set_auto_mode(p, "auto")
        engine.save_profile(p)
        res = self.sweep(p)
        self.assertEqual(res.queued_apply, 2)
        self.assertEqual(len(self.apply.runs), 2)
        self.assertTrue(all(r["auto_submit"] for r in self.apply.runs))
        self.assertEqual([a for a in notify.alerts_since(0) if "STRONG" in a["title"]], [])   # first sweep is a baseline
        self.assertTrue(self.store.get_setting("initial_apply_started"))
        self.sweep(p)
        self.assertEqual(len(self.apply.runs), 2)                  # never again

    def test_review_mode_never_starts_by_itself(self):
        p = Profile()
        engine.set_auto_mode(p, "review")
        res = self.sweep(p)
        self.assertEqual((res.queued_apply, self.apply.runs), (0, []))
        self.assertFalse(self.store.get_setting("initial_apply_started", False))

    def test_off_mode_never_starts(self):
        res = self.sweep(Profile())
        self.assertEqual((res.queued_apply, self.apply.runs), (0, []))

    def test_auto_waits_for_checklist_then_starts_on_a_later_sweep(self):
        p = Profile()
        engine.set_auto_mode(p, "auto")
        self.apply.answers = ready_answers(self.tmp, resume_path="")
        self.sweep(p)
        self.assertEqual(self.apply.runs, [])
        self.assertFalse(self.store.get_setting("initial_apply_started", False))
        self.apply.answers = ready_answers(self.tmp)
        self.sweep(p)
        self.assertEqual(len(self.apply.runs), 2)

    def test_stopped_sweep_does_not_start(self):
        p = Profile()
        engine.set_auto_mode(p, "auto")
        engine.run_market_sweep(self.store, p, should_stop=lambda: True)
        engine.APPLY.wait_idle(10)
        self.assertEqual(self.apply.runs, [])



# ------------------------------------------------------------------------------------------------ round 3b
from datetime import datetime, timedelta, timezone  # noqa: E402
from types import SimpleNamespace  # noqa: E402

from jobwatch.models import Job  # noqa: E402

DEEP = "https://example.com/careers/apply"


def fake_preflight(job, plan=None):
    title = job["title"] if isinstance(job, dict) else job.title
    if "ALERTSITE" in title:
        return "alert", f"apply yourself (the site needs an account): {DEEP}"
    if plan is not None and getattr(plan, "missing", None):
        return "assist", "1 required question(s) need you"
    return "auto", ""


def days_ago(n):
    return (datetime.now() - timedelta(days=n)).strftime("%Y-%m-%d")


class Round3bBase(Base):
    def setUp(self):
        super().setUp()
        self.apply.preflight = fake_preflight
        self.apply.answers = ready_answers(self.tmp)

    def backdate_apps(self, days):
        t = (datetime.now() - timedelta(days=days)).isoformat(timespec="seconds")
        with self.store._tx() as db:
            db.execute("UPDATE applications SET time=?", (t,))


class ApplyRankTests(unittest.TestCase):
    def test_tier_then_score_and_recency(self):
        now = datetime(2026, 12, 13, 12, 0).timestamp()
        strong_weak_old = {"tier": "strong", "score": 1, "posted": "2026-10-01"}
        stretch_best_new = {"tier": "stretch", "score": 100, "posted": "2026-12-13"}
        self.assertGreater(engine.apply_rank(strong_weak_old, now), engine.apply_rank(stretch_best_new, now))
        new = {"tier": "strong", "score": 80, "posted": "2026-12-13"}
        old = {"tier": "strong", "score": 80, "posted": "2026-12-01"}
        unknown = {"tier": "strong", "score": 80, "posted": ""}
        self.assertGreater(engine.apply_rank(new, now), engine.apply_rank(old, now))
        self.assertAlmostEqual(engine.apply_rank(unknown, now) - engine.apply_rank(dict(unknown, score=0), now), 0.48)
        self.assertAlmostEqual(engine.apply_rank(unknown, now), 30 + 0.48 + 0.12)            # unknown posted = 0.3 recency
        self.assertAlmostEqual(engine.apply_rank({"tier": "strong", "score": 0, "posted": "2026-10-01"}, now), 30.0)
        self.assertEqual(engine.apply_rank({}, now), 0.12)                                   # never raises on a bare row

    def test_recency_uses_aware_posting_times(self):
        from datetime import timezone
        now = datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc).timestamp()
        self.assertAlmostEqual(engine.apply_rank({"tier": "strong", "score": 50, "posted": "2026-12-13T12:00:00Z"}, now), 30.7)
        self.assertAlmostEqual(engine.apply_rank({"tier": "strong", "score": 50, "posted": "2026-11-28T12:00:00Z"}, now), 30.5)
        stored = {"tier": "strong", "score": 50, "posted": "3 days ago", "posted_ts": "2026-12-13T12:00:00Z",
                  "posted_conf": "inferred"}
        self.assertAlmostEqual(engine.apply_rank(stored, now), 30.7)                          # the stored time, not a re-parse


class ApplyOrderKeyTests(unittest.TestCase):
    def test_newest_posting_time_then_score_then_id_with_first_seen_fallback(self):
        rows = {
            "afternoon": {"id": 5, "score": 60, "posted": "2026-12-11T15:00:00Z"},
            "morning_best": {"id": 4, "score": 99, "posted": "2026-12-11T09:00:00Z"},
            "morning_tie_low_id": {"id": 2, "score": 80, "posted": "2026-12-11T09:00:00Z"},
            "morning_tie_high_id": {"id": 3, "score": 80, "posted": "2026-12-11T09:00:00Z"},
            "date_only": {"id": 1, "score": 99, "posted": "2026-12-11"},
            "unknown_seen_today": {"id": 6, "score": 10, "posted": "", "first_seen": "2026-12-12T08:00:00"},
            "unknown_seen_old": {"id": 7, "score": 99, "posted": "", "first_seen": "2026-11-01T08:00:00"},
            "unknown_never_seen": {"id": 8, "score": 99, "posted": "nonsense"},
        }
        got = sorted(rows, key=lambda k: engine.apply_order_key(rows[k]))
        self.assertEqual(got, ["unknown_seen_today", "afternoon", "morning_best", "morning_tie_low_id", "morning_tie_high_id",
                               "date_only", "unknown_seen_old", "unknown_never_seen"])

    def test_stored_posting_time_wins_over_the_posted_text(self):
        stored = {"id": 1, "score": 50, "posted": "30 days ago", "posted_ts": "2026-12-12T10:00:00Z", "posted_conf": "inferred"}
        unknown = {"id": 2, "score": 50, "posted": "2026-12-12T11:00:00Z", "posted_ts": "", "posted_conf": "unknown",
                   "first_seen": "2026-12-01T00:00:00"}
        fresh = {"id": 3, "score": 50, "posted": "2026-12-12T09:00:00Z"}
        self.assertEqual(sorted([unknown, fresh, stored], key=engine.apply_order_key), [stored, fresh, unknown])


class PostedConfTests(Base):
    def test_upsert_prefers_the_adapter_confidence(self):
        jobs = [mk_job(1, "Backend Engineer"), mk_job(2, "Backend Developer"), mk_job(3, "Backend Engineer II")]
        jobs[0].posted, jobs[0].posted_conf = "2026-12-10T00:00:00Z", "date_only"
        jobs[1].posted, jobs[1].posted_conf = "2026-12-10T08:30:00Z", "unknown"
        jobs[2].posted = "2026-12-10T08:30:00Z"
        ids = self.store.upsert_jobs(jobs, [self.match.score(j, Profile()) for j in jobs])
        rows = [self.store.get_job(i) for i in ids]
        self.assertEqual([(r["posted_ts"], r["posted_conf"]) for r in rows],
                         [("2026-12-10T00:00:00Z", "date_only"), ("", "unknown"), ("2026-12-10T08:30:00Z", "exact")])
        self.assertEqual(Job("greenhouse", "Acme Corp", "acme", "9", "Backend Engineer").posted_conf, "")


class VerdictIngestTests(Round3bBase):
    def setUp(self):
        super().setUp()
        self.store.add_company(acme())
        self.store.add_company(Company("Beta Inc", "greenhouse", "beta"))
        self.profile = Profile(auto_apply=True, auto_submit=False, max_apply_per_day=10)
        self.boards = {"acme": [mk_job(0, "Seed Platform")], "beta": [mk_job(0, "Seed Platform", token="beta", company="Beta Inc")]}
        self.cycle()

    def cycle(self):
        for tok, jobs in self.boards.items():
            self.src.boards[("greenhouse", tok)] = list(jobs)
        res = engine.run_watch_cycle(self.store, self.profile)
        engine.APPLY.wait_idle(10)
        return res

    def test_verdicts_stored_for_strong_and_stretch_only(self):
        self.boards["acme"] += [mk_job(1, "Backend Engineer"), mk_job(2, "Platform Engineer"), mk_job(3, "Senior Thing")]
        self.cycle()
        rows = {r["title"]: r for r in self.store.list_jobs()}
        self.assertEqual(rows["Platform Engineer"]["apply_verdict"], "auto")
        self.assertEqual(rows["Senior Thing"]["apply_verdict"], "")
        self.assertEqual(rows["Seed Platform"]["apply_verdict"], "auto")       # baseline jobs get a verdict too

    def test_alert_verdict_strong_job_is_not_applied_and_raises_apply_now(self):
        notify.clear_feed()
        self.boards["acme"].append(mk_job(1, "Backend ALERTSITE"))
        res = self.cycle()
        self.assertEqual((res.strong, res.queued_apply), (1, 0))
        self.assertEqual(self.apply.runs, [])
        loud = [a for a in notify.alerts_since(0) if a["loud"]]
        self.assertEqual(len(loud), 1)
        self.assertIn("APPLY NOW", loud[0]["title"])
        self.assertEqual(loud[0]["link"], "https://example.com/acme/1/apply")
        self.assertIn(DEEP, loud[0]["message"])
        row = self.store.list_jobs(verdict="alert")[0]
        self.assertEqual(row["title"], "Backend ALERTSITE")
        self.assertIn("needs an account", row["apply_reason"])
        self.assertEqual(engine.apply_stats(self.store)["alert_only"], 1)

    def test_company_cooldown(self):
        old = self.add_job(50, "Backend Engineer Old", token="acme-old")
        self.store.set_application(old, "SUBMITTED", "earlier")
        self.backdate_apps(2)
        self.boards["acme"].append(mk_job(1, "Backend Engineer"))
        self.boards["beta"].append(mk_job(1, "Backend Engineer", token="beta", company="Beta Inc"))
        res = self.cycle()
        self.assertEqual(res.queued_apply, 1)
        self.assertEqual([self.store.get_job(r["job_id"])["company"] for r in self.apply.runs], ["Beta Inc"])
        self.backdate_apps(8)                                     # older than the 7 day default: Acme is allowed again
        self.boards["acme"].append(mk_job(2, "Backend Developer"))
        self.assertEqual(self.cycle().queued_apply, 1)

    def test_one_application_per_company_per_cycle(self):
        self.boards["acme"] += [mk_job(1, "Backend Engineer"), mk_job(2, "Backend Developer")]
        res = self.cycle()
        self.assertEqual((res.strong, res.queued_apply), (2, 1))

    def test_cross_board_duplicate_is_skipped(self):
        dup = self.add_job(60, "Backend Engineer", source="ashby", token="acme-ashby")
        self.store.set_application(dup, "SKIPPED", "")
        self.store.set_setting("company_cooldown_days", 0)
        self.boards["acme"] += [mk_job(1, "Backend  ENGINEER"), mk_job(2, "Backend Developer")]
        res = self.cycle()
        self.assertEqual(res.queued_apply, 1)
        self.assertEqual(self.store.get_job(self.apply.runs[0]["job_id"])["title"], "Backend Developer")

    def test_new_jobs_are_queued_in_apply_rank_order(self):
        self.store.set_setting("company_cooldown_days", 0)
        old = mk_job(1, "Backend Engineer Old")
        old.posted = days_ago(25)
        new = mk_job(2, "Backend Engineer New")
        new.posted = days_ago(0)
        self.boards["acme"] += [old, new]
        self.cycle()
        self.assertEqual([self.store.get_job(r["job_id"])["title"] for r in self.apply.runs],
                         ["Backend Engineer New", "Backend Engineer Old"])


class InitialApplyRulesTests(Round3bBase):
    def setUp(self):
        super().setUp()
        self.profile = Profile(max_apply_per_day=10)
        engine.set_auto_mode(self.profile, "review")

    def job(self, i, title, company, posted, score):
        j = mk_job(i, title, token=company.lower().replace(" ", ""), company=company)
        j.posted = posted
        f = self.match.score(j, self.profile)
        f.score = score
        return self.store.upsert_jobs([j], [f])[0]

    def test_rank_alert_cooldown_and_duplicates(self):
        a = self.job(1, "Backend Engineer", "Acme Corp", days_ago(20), 95)
        b = self.job(2, "Backend Engineer", "Globex", days_ago(0), 90)
        c = self.job(3, "Backend ALERTSITE", "Example Labs", days_ago(0), 99)        # alert verdict computed lazily: skipped
        d = self.job(4, "Backend Developer", "Acme Corp", days_ago(28), 60)     # ranks below a, same company: cooldown
        e = self.job(5, "Backend Engineer", "Sample Co", days_ago(0), 70)
        dup = mk_job(6, "Backend Engineer", source="ashby", token="umb", company="Sample Co")
        self.store.set_job_state(self.store.upsert_jobs([dup], [self.match.score(dup, self.profile)])[0], "applied_manually")
        r = engine.start_initial_apply(self.store, self.profile)
        engine.APPLY.wait_idle(10)
        self.assertEqual(r["queued"], 2)
        self.assertEqual([x["job_id"] for x in self.apply.runs], [b, a])          # 0.6*0.90+0.4*1 > 0.6*0.95+0.4*0.33
        self.assertEqual(self.store.get_job(c)["apply_verdict"], "alert")
        self.assertEqual(self.store.get_job(d)["app_status"], "")
        self.assertEqual(self.store.get_job(e)["app_status"], "")

    def test_random_gaps_between_automatic_applications(self):
        self.store.set_setting("apply_gap_min", 5)
        self.store.set_setting("apply_gap_max", 7)
        slept = []
        engine.APPLY.sleep = slept.append
        engine.APPLY.rng = __import__("random").Random(7)
        try:
            for i, co in enumerate(["Acme Corp", "Globex", "Example Labs"]):
                self.job(i + 1, "Backend Engineer", co, days_ago(0), 90 - i)
            self.assertEqual(engine.start_initial_apply(self.store, self.profile)["queued"], 3)
            engine.APPLY.wait_idle(10)
        finally:
            engine.APPLY.sleep = lambda seconds: None
        self.assertEqual(len(self.apply.runs), 3)
        self.assertEqual(len(slept), 2)                       # no wait before the first one
        self.assertTrue(all(4 <= x <= 7 for x in slept), slept)


class WorkerOutcomeTests(Round3bBase):
    def test_needs_human_note_and_alert_carry_categories_and_refined_verdict(self):
        self.apply.missing = [Q("Why do you want to work here?")]
        jid = self.add_job(1, "Backend Engineer")
        engine.APPLY.submit(self.store, jid)
        engine.APPLY.wait_idle(10)
        row = self.store.get_job(jid)
        self.assertEqual(row["app_status"], "NEEDS_HUMAN")
        self.assertTrue(row["app_note"].startswith("missing: Why do you want to work here? ["), row["app_note"])
        self.assertEqual(row["apply_verdict"], "assist")
        needs = [a for a in notify.alerts_since(0) if a["kind"] == "needs"]
        self.assertIn("unknown question", needs[0]["message"])

    def test_plan_categories_are_used(self):
        plan = SimpleNamespace(missing=[Q("a"), Q("b")], why={"a": "essay", "b": "code"})
        self.assertEqual(sorted(engine._plan_categories(plan, plan.missing)), ["code", "essay"])

    def test_alert_verdict_at_apply_time_skips_without_reading_the_form(self):
        jid = self.add_job(1, "Backend ALERTSITE")
        engine.APPLY.submit(self.store, jid)
        engine.APPLY.wait_idle(10)
        self.assertEqual(self.apply.plan_calls, 0)
        row = self.store.get_job(jid)
        self.assertEqual((row["app_status"], row["apply_verdict"]), ("SKIPPED", "alert"))
        self.assertTrue(any("APPLY NOW" in a["title"] for a in notify.alerts_since(0)))

    def test_unconfirmed_soft_alert_and_stats(self):
        self.apply.result = ("UNCONFIRMED", "no confirmation page")
        jid = self.add_job(1, "Backend Engineer")
        engine.APPLY.submit(self.store, jid)
        engine.APPLY.wait_idle(10)
        a = [x for x in notify.alerts_since(0) if x["title"].startswith("Check this application")]
        self.assertEqual(len(a), 1)
        self.assertFalse(a[0]["loud"])
        self.assertIn("confirmation email", a[0]["message"])
        for i, st in [(2, "SUBMITTED"), (3, "FILLED"), (4, "NEEDS_HUMAN")]:
            self.store.set_application(self.add_job(i, f"Backend Engineer {i}"), st)
        self.assertEqual(engine.apply_stats(self.store), {"auto_submitted": 1, "filled_waiting": 1, "needs_you": 1,
                                                          "alert_only": 0, "unconfirmed": 1, "total": 4,
                                                          "applying_now": 0, "waiting": 0})
        self.assertEqual(engine.journey(self.store, Profile())["apply"]["stats"]["unconfirmed"], 1)


class PacingTests(Base):
    def test_defaults_save_and_validation(self):
        p = Profile(max_apply_per_day=10)
        engine.save_profile(p)
        auto = {"apply_workers": 3, "apply_headless": 1, "strict_captcha": 0, "apply_job_timeout_s": 300}
        self.assertEqual(engine.get_pacing(self.store), dict(auto, company_cooldown_days=7, apply_gap_min=20, apply_gap_max=60,
                                                             max_apply_per_day=10))
        got = engine.save_pacing(self.store, p, company_cooldown_days="3", apply_gap_min=0, apply_gap_max="90",
                                 max_apply_per_day=25)         # only the older keys: the Auto-mode settings keep their values
        self.assertEqual(got, dict(auto, company_cooldown_days=3, apply_gap_min=0, apply_gap_max=90, max_apply_per_day=25))
        self.assertEqual((p.max_apply_per_day, engine.load_profile().max_apply_per_day), (25, 25))
        self.assertEqual(engine.get_pacing(self.store), got)
        for bad in ({"company_cooldown_days": 61}, {"apply_gap_max": 601}, {"apply_gap_min": 100}, {"max_apply_per_day": -1},
                    {"max_apply_per_day": 201}, {"company_cooldown_days": "abc"}, {"apply_gap_min": 1.5}):
            with self.assertRaises(ValueError, msg=bad):
                engine.save_pacing(self.store, p, **bad)
        self.assertEqual(engine.get_pacing(self.store), got)          # nothing saved on error
        self.assertEqual(engine.save_pacing(self.store, p, apply_gap_min="")["apply_gap_min"], 0)   # blank keeps

    def test_apply_job_timeout_round_trip_and_clamping(self):
        p = Profile()
        self.assertEqual(engine.save_pacing(self.store, p, apply_job_timeout_s="900")["apply_job_timeout_s"], 900)
        self.assertEqual(engine.get_pacing(self.store, p)["apply_job_timeout_s"], 900)
        self.assertEqual(self.store.get_setting("apply_job_timeout_s"), 900)
        from jobwatch import applyqueue
        self.assertEqual(applyqueue._job_timeout(self.store, 1.0), 900.0)
        self.assertEqual(engine.save_pacing(self.store, p, apply_job_timeout_s=5)["apply_job_timeout_s"], 30)
        self.assertEqual(engine.save_pacing(self.store, p, apply_job_timeout_s=99999)["apply_job_timeout_s"], 3600)
        self.assertEqual(engine.save_pacing(self.store, p, apply_job_timeout_s="")["apply_job_timeout_s"], 3600)
        self.assertEqual(engine.save_pacing(self.store, p, apply_gap_min=10)["apply_job_timeout_s"], 3600)
        for bad in ("soon", 1.5):
            with self.assertRaises(ValueError):
                engine.save_pacing(self.store, p, apply_job_timeout_s=bad)
        self.store.set_setting("apply_job_timeout_s", 7)
        self.assertEqual(engine.get_pacing(self.store, p)["apply_job_timeout_s"], 300)




class KeylessEngineTests(Base):
    def test_no_key_settings_remain(self):
        for name in ("save_adzuna", "adzuna_status", "run_discovery", "_run_discovery", "_watch_discovery", "_brave_key"):
            self.assertFalse(hasattr(engine, name), name)
        self.assertEqual(set(engine.discovery_status(self.store)), {"window", "ats"})

    def test_sweep_error_text_is_recorded_as_is_and_the_sweep_goes_on(self):
        def feeds(profile, on_error=None):
            raise RuntimeError("upstream is down")
        self.src.fetch_market_feeds = feeds
        events = []
        res = engine.run_market_sweep(self.store, Profile(), on_event=lambda lvl, msg: events.append(msg))
        self.assertEqual(res.errors, 1)
        self.assertTrue(any("market feeds failed: RuntimeError: upstream is down" in m for m in events), events)

    def test_sweep_with_feed_jobs_only(self):
        self.src.feed_jobs = [mk_job(9, "Backend Engineer", source="remoteok", token="remoteok", company="Remote Co")]
        engine.run_market_sweep(self.store, Profile())
        self.assertTrue(self.store.get_setting("first_sweep_done", False))


class LeadTests(Round3bBase):
    def setUp(self):
        super().setUp()
        self.resolved = []
        self.src.resolve_lead = self.resolve_lead
        self.src.resolve_company = self.resolve_company

    def resolve_lead(self, text, *, location=""):
        self.resolved.append((text, location))
        if "boom" in text:
            raise RuntimeError("network")
        if "Acme" in text:
            return [mk_job(1, "Backend Engineer"), mk_job(2, "Platform Engineer")]
        return []

    def resolve_company(self, name):
        if "boom" in name:
            raise RuntimeError("network")
        if name.lower().startswith("acme"):
            return [Company("Acme Corp", "greenhouse", "acme"), Company("Acme Corp", "lever", "acme")]
        return []

    def test_add_leads_results(self):
        blob = ("Backend Engineer at Acme Corp\nhttps://www.linkedin.com/jobs/view/123\nboom at Nowhere\n"
                "Data Engineer at Globex\n")
        out = engine.add_leads(self.store, Profile(locations=["India"]), blob)
        self.assertEqual([r["status"] for r in out], ["found", "off_limits", "error", "not_found"])
        self.assertTrue(all("linkedin" not in t.lower() for t, _ in self.resolved))     # never fetched
        self.assertEqual(self.resolved[0][1], "India")
        self.assertEqual(out[1]["site"], "LinkedIn")
        self.assertIn("never fetched", out[1]["message"])
        self.assertTrue(all(r["message"] for r in out))
        jobs = out[0]["jobs"]
        self.assertEqual([(j["title"], j["tier"], j["verdict"]) for j in jobs],
                         [("Backend Engineer", "strong", "auto"), ("Platform Engineer", "stretch", "auto")])
        self.assertEqual(set(jobs[0]), {"id", "title", "company", "url", "tier", "score", "verdict"})
        self.assertEqual(self.store.get_job(jobs[0]["id"])["state"], "new")
        self.assertEqual(engine.add_leads(self.store, Profile(), "Backend Engineer at Acme Corp")[0]["jobs"][0]["id"],
                         jobs[0]["id"])                              # same posting again: no duplicate row
        self.assertEqual(self.store.count_jobs(), 2)

    def test_lead_board_first_watch_scan_is_still_a_quiet_baseline(self):
        engine.add_leads(self.store, Profile(), "Backend Engineer at Acme Corp")
        self.store.add_company(acme())
        self.src.boards[("greenhouse", "acme")] = [mk_job(1, "Backend Engineer")] + [mk_job(i, f"Backend Dev {i}")
                                                                                     for i in range(3, 6)]
        notify.clear_feed()
        res = engine.run_watch_cycle(self.store, Profile())
        self.assertEqual((res.baselined, res.new), (1, 0))
        self.assertEqual(notify.alerts_since(0), [])
        self.src.boards[("greenhouse", "acme")].append(mk_job(9, "Backend Dev 9"))
        self.assertEqual(engine.run_watch_cycle(self.store, Profile()).strong, 1)

    def test_add_leads_never_raises(self):
        self.src.parse_leads = lambda blob: (_ for _ in ()).throw(RuntimeError("bad"))
        self.assertEqual(engine.add_leads(self.store, Profile(), "x"), [])

    def test_import_companies(self):
        self.store.add_company(Company("Acme Corp", "greenhouse", "acme"))
        out = engine.import_companies(self.store, "Acme Corp\nGlobex, boom; Inc.\nhttps://www.naukri.com/acme\nacme corp")
        self.assertEqual([(r["name"], r["status"]) for r in out],
                         [("Acme Corp", "added"), ("Globex", "not_found"), ("boom", "not_found"),
                          ("https://www.naukri.com/acme", "not_found")])
        self.assertEqual(out[0]["boards"], ["greenhouse:acme", "lever:acme"])
        self.assertEqual({(c.ats, c.tier) for c in self.store.list_companies(tier="watch")}, {("greenhouse", "watch"),
                                                                                              ("lever", "watch")})
        self.assertEqual(engine.import_companies(self.store, "Acme Corp")[0]["status"], "exists")

class AdapterPostedConfTests(Base):
    NOW = datetime(2026, 12, 13, tzinfo=timezone.utc)
    EPOCH = 1796896800                  # 2026-12-10T10:00:00Z

    def test_epoch_adapters_are_exact(self):
        from jobwatch.sources import ats_lever, feed_arbeitnow, feed_remoteok
        lever = ats_lever.parse([{"id": "a1", "text": "Backend Engineer", "createdAt": self.EPOCH * 1000},
                                 {"id": "a2", "text": "Backend Engineer II"}], "acme", "Acme Corp")
        self.assertEqual([(j.posted, j.posted_conf) for j in lever], [("2026-12-10T10:00:00Z", "exact"), ("", "")])
        arbeitnow = feed_arbeitnow.parse({"data": [{"slug": "backend-engineer-acme", "title": "Backend Engineer",
                                                    "company_name": "Acme Corp", "created_at": self.EPOCH}]})
        self.assertEqual([j.posted_conf for j in arbeitnow], ["exact"])
        remoteok = feed_remoteok.parse([{"legal": "notice"},
                                        {"id": 1, "position": "Backend Engineer", "epoch": self.EPOCH},
                                        {"id": 2, "position": "Backend Engineer", "date": "2026-12-10T08:00:00+00:00",
                                         "epoch": self.EPOCH},
                                        {"id": 3, "position": "Backend Engineer", "date": "2026-12-10"}])
        self.assertEqual([j.posted_conf for j in remoteok], ["exact", "", ""])
        ids = self.store.upsert_jobs(remoteok, [self.match.score(j, Profile()) for j in remoteok])
        self.assertEqual([self.store.get_job(i)["posted_conf"] for i in ids], ["exact", "exact", "date_only"])

    def test_workday_relative_dates_are_inferred(self):
        from jobwatch.sources import ats_workday
        jobs = ats_workday.parse({"jobPostings": [
            {"externalPath": "/job/Pune/Backend-Engineer_R1", "title": "Backend Engineer", "postedOn": "Posted 3 Days Ago"},
            {"externalPath": "/job/Pune/Backend-Engineer_R2", "title": "Backend Engineer II"}]},
            "acme/wd5/External", "Acme Corp", today=self.NOW)
        self.assertEqual([(j.posted, j.posted_conf) for j in jobs], [("2026-12-10T00:00:00Z", "inferred"), ("", "")])
        ids = self.store.upsert_jobs(jobs[:1], [self.match.score(jobs[0], Profile())])
        row = self.store.get_job(ids[0])
        self.assertEqual((row["posted_ts"], row["posted_conf"]), ("2026-12-10T00:00:00Z", "inferred"))

    def test_lead_workday_posting_states_its_confidence(self):
        from jobwatch.sources import leads
        tok, jid = "acme/wd5/External", "/job/Pune/Backend-Engineer_R1"
        infos = [{"title": "Backend Engineer", "startDate": "2026-12-10"},
                 {"title": "Backend Engineer", "startDate": "2026-12-10T09:30:00Z"},
                 {"title": "Backend Engineer", "postedOn": "Posted Yesterday"}]
        got = []
        for info in infos:
            with mock.patch.object(leads, "_get_json", return_value={"jobPostingInfo": info}):
                got.append(leads._single("workday", tok, jid, "", leads._Budget())[0].posted_conf)
        self.assertEqual(got, ["date_only", "exact", "inferred"])


class WatchdogStopTests(Round3bBase):
    def test_the_watchdog_tells_a_hung_run_to_stop(self):
        saved = (engine.APPLY.job_timeout_s, engine.APPLY.idle_exit_s)
        engine.APPLY.job_timeout_s, engine.APPLY.idle_exit_s = 0.2, 0.05
        self.addCleanup(lambda: (setattr(engine.APPLY, "job_timeout_s", saved[0]),
                                 setattr(engine.APPLY, "idle_exit_s", saved[1])))
        seen = []

        def run_apply(job, answers, *, auto_submit, on_event=lambda l, m: None, headless=False, unattended=False,
                      strict_captcha=False, should_stop=None):
            end = time.time() + 5
            while not should_stop() and time.time() < end:
                time.sleep(0.01)
            seen.append(should_stop())
            return "ERROR", "stopped"
        self.apply.run_apply = run_apply
        jid = self.add_job(1, "Backend Engineer")
        self.assertTrue(engine.APPLY.submit(self.store, jid, auto_submit=True, origin="auto"))
        self.assertTrue(wait_for(lambda: seen and engine.APPLY.pending() == 0, 5))
        self.assertEqual(seen, [True])
        row = self.store.get_job(jid)
        self.assertEqual(row["app_status"], "ERROR")
        self.assertIn("without finishing", row["app_note"])         # the stopped run does not write a second result
        with self.store._tx() as db:
            statuses = [r["status"] for r in db.execute("SELECT status FROM applications WHERE job_id=? ORDER BY id", (jid,))]
        self.assertEqual(statuses, ["QUEUED", "ERROR"])


if __name__ == "__main__":
    unittest.main()
