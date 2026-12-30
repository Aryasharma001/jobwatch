"""Description fetches for the backlog of jobs waiting for a description check and for new jobs run on a bounded pool: at most
DESC_WORKERS at once, DESC_PER_SOURCE per source, one at a time for workable, a source answering 429/403 (or failing three times
in a row) left for the cycle, a gone posting (404/410) no failure of its source and not asked again for a day, and every
re-score and store write on the calling thread. Fakes only: no network."""
from __future__ import annotations

import threading
import time
from types import SimpleNamespace
from unittest import mock

from jobwatch import engine
from jobwatch import matching as real_matching
from jobwatch.db import Store
from jobwatch.models import Profile
from jobwatch.net import HttpError

from tests.web.helpers import Base, mk_job
from tests.web.test_applyqueue import ago

BARRIER_S = 5

ENG_DESC = "You will write production code in Python and do code reviews with the team. 2 years of experience."
SALES_DESC = ("You will own a sales quota, prospect new accounts, run demos for customers, negotiate contracts and close deals "
              "with enterprise buyers.")
SOURCES = ("greenhouse", "lever", "ashby", "remotive", "workable")


class Describer:
    """A fake get_description that records how many fetches overlap, overall and per source. With `rendezvous` the first that
    many fetches all wait for each other, so the peak is exactly what the limits allow (a regression fails after BARRIER_S
    instead of hanging)."""

    def __init__(self, text=None, fail=None, sleep=0.03, gone=(), rendezvous=0):
        self.text = text or (lambda job: ENG_DESC if int(job.id) % 2 else SALES_DESC)
        self.fail = fail or {}                   # source -> exception raised, or "" for an empty answer
        self.gone = set(gone)                    # job keys whose posting answers 404
        self.sleep = sleep
        self.barrier = threading.Barrier(rendezvous, timeout=BARRIER_S) if rendezvous else None
        self.lock = threading.Lock()
        self.calls, self.threads = [], set()
        self.active, self.max_active = 0, 0
        self.per, self.max_per = {}, {}
        self.on_call = None

    def __call__(self, job):
        with self.lock:
            self.calls.append(job.key)
            self.threads.add(threading.get_ident())
            self.active += 1
            self.max_active = max(self.max_active, self.active)
            self.per[job.source] = self.per.get(job.source, 0) + 1
            self.max_per[job.source] = max(self.max_per.get(job.source, 0), self.per[job.source])
            n = len(self.calls)
        try:
            if self.on_call:
                self.on_call(n)
            if self.barrier and n <= self.barrier.parties:
                self.barrier.wait()
            time.sleep(self.sleep)
            if job.key in self.gone:
                raise HttpError(404, "https://example.com/" + job.id)
            f = self.fail.get(job.source)
            if isinstance(f, BaseException):
                raise f
            return "" if f == "" else self.text(job)
        finally:
            with self.lock:
                self.active -= 1
                self.per[job.source] -= 1


class DrainBase(Base):
    def setUp(self):
        super().setUp()
        engine.matching = lambda: real_matching
        self.events = []

    def seed(self, store, n, sources=SOURCES):
        ids = {}
        for i in range(n):
            s = sources[i % len(sources)]
            j = mk_job(i, f"Code Wrangler {i}", source=s, token=s)
            j.posted = ago(hours=i)
            ids[j.key] = store.upsert_jobs([j], [real_matching.score(j, Profile())])[0]
        return ids

    def ctx(self, store=None):
        store = store or self.store
        return engine._Ctx(store, Profile(), lambda level, msg: self.events.append((level, msg)),
                           engine.CycleResult(kind="market", started=time.time()))

    def snapshot(self, store, ids):
        out = {}
        for key, i in ids.items():
            r = store.get_job(i)
            out[key] = (r["tier"], r["score"], r["description"])
        return out


class BacklogTests(DrainBase):
    def test_a_large_backlog_drains_in_one_sweep_within_the_limits(self):
        ids = self.seed(self.store, 120)
        d = self.src.get_description = Describer(rendezvous=engine.DESC_WORKERS)
        main = threading.get_ident()
        writes = []
        for name in ("update_description", "set_verdict", "upsert_jobs"):
            real = getattr(self.store, name)
            setattr(self.store, name, lambda *a, _real=real, **k: (writes.append(threading.get_ident()), _real(*a, **k))[1])
        self.assertEqual(engine.unusual_status(self.store)["pending"], 120)
        engine.run_market_sweep(self.store, Profile())
        self.assertEqual(sorted(d.calls), sorted(ids))
        self.assertEqual(d.max_active, engine.DESC_WORKERS)
        self.assertTrue(all(n <= engine.DESC_PER_SOURCE for n in d.max_per.values()), d.max_per)
        self.assertEqual(d.max_per["workable"], 1)
        self.assertGreater(len(d.threads - {main}), 1)
        self.assertNotIn(main, d.threads)
        self.assertTrue(writes)
        self.assertEqual(set(writes), {main})
        self.assertEqual(engine.unusual_status(self.store), {"pending": 0, "fetched_last_sweep": 120})

    def test_results_are_the_same_as_one_fetch_at_a_time(self):
        other = Store(self.store.path.parent / "serial.db")
        self.addCleanup(other.close)
        ids_a, ids_b = self.seed(other, 40), self.seed(self.store, 40)
        self.src.get_description = Describer(sleep=0)
        with mock.patch.object(engine, "DESC_WORKERS", 1), mock.patch.object(engine, "DESC_PER_SOURCE", 1):
            serial = self.ctx(other)
            engine._unusual_backlog(serial)
        self.src.get_description = Describer(sleep=0.005)
        parallel = self.ctx()
        engine._unusual_backlog(parallel)
        a, b = self.snapshot(other, ids_a), self.snapshot(self.store, ids_b)
        self.assertEqual(a, b)
        self.assertEqual({t for t, _s, _d in a.values()}, {"stretch", "excluded"})
        self.assertEqual((serial.unusual_fetched, serial.unusual_budget), (parallel.unusual_fetched, parallel.unusual_budget))
        self.assertEqual(parallel.unusual_fetched, 40)

    def test_one_source_gets_at_most_its_share_while_another_fills_the_pool(self):
        self.seed(self.store, 18, sources=("greenhouse",) * 12 + ("lever",) * 6)
        d = self.src.get_description = Describer(rendezvous=2 * engine.DESC_PER_SOURCE)
        engine._unusual_backlog(self.ctx())
        self.assertEqual(len(d.calls), 18)
        self.assertEqual(d.max_per, {"greenhouse": engine.DESC_PER_SOURCE, "lever": engine.DESC_PER_SOURCE})
        self.assertEqual(d.max_active, engine.DESC_WORKERS)

    def test_workable_is_fetched_one_at_a_time(self):
        self.seed(self.store, 8, sources=("workable",))
        d = self.src.get_description = Describer(sleep=0.01)
        engine._unusual_backlog(self.ctx())
        self.assertEqual((len(d.calls), d.max_active), (8, 1))

    def test_a_source_answering_429_is_left_alone_after_the_first_failure(self):
        ids = self.seed(self.store, 20, sources=("workable", "greenhouse"))
        d = self.src.get_description = Describer(fail={"workable": HttpError(429, "https://example.com", retry_after=30)})
        ctx = self.ctx()
        engine._unusual_backlog(ctx)
        wk = [k for k in ids if k.startswith("workable:")]
        gh = [k for k in ids if k.startswith("greenhouse:")]
        self.assertEqual(len([c for c in d.calls if c.startswith("workable:")]), 1)
        self.assertEqual(sorted(c for c in d.calls if c.startswith("greenhouse:")), sorted(gh))
        first = next(c for c in d.calls if c.startswith("workable:"))
        self.assertEqual(ctx.unusual_tried, {first})
        for k in wk:
            if k != first:
                r = self.store.get_job(ids[k])
                self.assertEqual((r["tier"], r["description"]), ("other", None))
        self.assertIn("workable", ctx.desc_blocked)
        self.assertTrue(any("workable" in m and "429" in m for _l, m in self.events))
        self.assertEqual(engine.unusual_status(self.store)["pending"], len(wk))

    def test_a_source_stopped_earlier_in_the_cycle_does_not_use_up_the_budget(self):
        self.seed(self.store, 20, sources=("workable",) * 10 + ("greenhouse",) * 10)
        self.store.set_setting("unusual_desc_budget", 10)
        d = self.src.get_description = Describer(sleep=0)
        ctx = self.ctx()
        ctx.desc_blocked.add("workable")
        engine._unusual_backlog(ctx)
        self.assertEqual(sorted(d.calls), sorted(f"greenhouse:greenhouse:{i}" for i in range(10, 20)))

    def test_403_stops_a_source_within_what_was_already_running(self):
        self.seed(self.store, 30, sources=("remotive", "greenhouse"))
        d = self.src.get_description = Describer(fail={"remotive": HttpError(403, "https://example.com")})
        engine._unusual_backlog(self.ctx())
        self.assertLessEqual(len([c for c in d.calls if c.startswith("remotive:")]), engine.DESC_PER_SOURCE)
        self.assertEqual(len([c for c in d.calls if c.startswith("greenhouse:")]), 15)

    def test_three_empty_answers_in_a_row_stop_a_source(self):
        self.seed(self.store, 10, sources=("workable",))
        d = self.src.get_description = Describer(fail={"workable": ""}, sleep=0)
        ctx = self.ctx()
        engine._unusual_backlog(ctx)
        self.assertEqual(len(d.calls), engine.DESC_FAILS_IN_A_ROW)
        self.assertEqual(ctx.unusual_tried, set(d.calls))

    def test_failed_and_empty_fetches_are_not_retried_in_the_sweep(self):
        ids = self.seed(self.store, 6, sources=("greenhouse", "ashby", "lever"))
        boom = RuntimeError("down")
        d = self.src.get_description = Describer(fail={"ashby": boom, "lever": ""}, sleep=0)
        ctx = self.ctx()
        engine._unusual_backlog(ctx)
        failed = {k for k in ids if not k.startswith("greenhouse:")}
        self.assertEqual(ctx.unusual_tried, failed)
        self.assertEqual((ctx.unusual_fetched, len(d.calls)), (6, 6))
        self.assertTrue(any(l == "warn" and "RuntimeError" in m for l, m in self.events))
        ctx.unusual_budget = 10
        engine._unusual_backlog(ctx)
        self.assertEqual(len(d.calls), 6)

    def test_budget_is_spent_exactly(self):
        self.seed(self.store, 50)
        self.store.set_setting("unusual_desc_budget", 17)
        d = self.src.get_description = Describer(sleep=0.005)
        ctx = self.ctx()
        engine._unusual_backlog(ctx)
        self.assertEqual((len(d.calls), ctx.unusual_fetched, ctx.unusual_budget), (17, 17, 0))
        self.assertEqual(engine.unusual_status(self.store)["pending"], 33)

    def test_should_stop_ends_it_without_waiting_for_running_fetches(self):
        self.seed(self.store, 60)
        stop, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        d = self.src.get_description = Describer(sleep=0)

        def on_call(n):
            if n >= 4:
                stop.set()
                release.wait(10)
        d.on_call = on_call
        t0 = time.monotonic()
        engine._unusual_backlog(self.ctx(), stop.is_set)
        self.assertLess(time.monotonic() - t0, 2.0)
        self.assertLessEqual(len(d.calls), 3 + engine.DESC_WORKERS)
        self.assertGreaterEqual(engine.unusual_status(self.store)["pending"], 60 - 3)

    def test_defaults(self):
        self.assertEqual((engine.UNUSUAL_DESC_BUDGET, engine.UNUSUAL_BUDGET_LIMITS, engine.DESC_BUDGET), (300, (0, 2000), 150))
        self.assertEqual(engine._unusual_budget(self.store), 300)
        self.assertEqual((engine.DESC_RETRY_GONE_S, engine.DESC_RETRY_FAILED_S, engine.DESC_RETRY_MAX), (86400, 21600, 50000))


class WaitingForADescriptionCheck(DrainBase):
    """Every row `engine.undecided` calls waiting is drained: an unusual title and a normal title with two soft gaps alike."""

    def test_a_normal_title_with_two_soft_gaps_gets_its_description_and_is_decided(self):
        job = mk_job(1, "Software Engineer", location="")
        fit = real_matching.score(job, Profile())
        self.assertEqual((fit.tier, fit.needs_description), ("other", True))
        jid = self.store.upsert_jobs([job], [fit])[0]
        self.assertTrue(engine.undecided(self.store.get_job(jid)))
        self.assertEqual((self.store.count_unusual_pending(), engine.unusual_status(self.store)["pending"]), (1, 1))
        before = {r["key"]: r["count"] for r in engine.apply_coverage(self.store, Profile())}
        self.assertEqual(before["undecided"], 1)
        d = self.src.get_description = Describer(text=lambda j: ENG_DESC, sleep=0)
        engine._unusual_backlog(self.ctx())
        row = self.store.get_job(jid)
        self.assertEqual(d.calls, [job.key])
        self.assertEqual((row["description"], row["needs_description"], engine.undecided(row)), (ENG_DESC, False, False))
        self.assertEqual(self.store.count_unusual_pending(), 0)
        engine._coverage_cache.clear()
        after = {r["key"]: r["count"] for r in engine.apply_coverage(self.store, Profile())}
        self.assertEqual(after["undecided"], 0)

    def test_the_count_and_the_drain_pick_the_same_rows(self):
        self.seed(self.store, 6)
        normal = self.store.upsert_jobs([mk_job(50, "Software Engineer", location="")],
                                        [real_matching.score(mk_job(50, "Software Engineer", location=""), Profile())])[0]
        dismissed = self.store.upsert_jobs([mk_job(51, "Software Engineer", location="")],
                                           [real_matching.score(mk_job(51, "Software Engineer", location=""), Profile())])[0]
        self.store.set_job_state(dismissed, "dismissed")
        rows = self.store.unusual_pending()
        self.assertEqual(len(rows), self.store.count_unusual_pending())
        self.assertEqual((len(rows), normal in {r["id"] for r in rows}, dismissed in {r["id"] for r in rows}), (7, True, False))


class DeadPostings(DrainBase):
    def keys(self, ids, lo, hi):
        return {k for k, i in ids.items() if lo <= int(k.rsplit(":", 1)[1]) < hi}

    def test_dead_postings_at_the_head_do_not_block_the_live_ones_behind_them(self):
        ids = self.seed(self.store, 12, sources=("greenhouse",))
        dead = self.keys(ids, 0, 5)
        d = self.src.get_description = Describer(sleep=0, gone=dead)
        ctx = self.ctx()
        engine._unusual_backlog(ctx)
        self.assertEqual(sorted(d.calls), sorted(ids))
        self.assertEqual((ctx.desc_blocked, ctx.desc_fails.get("greenhouse", 0)), (set(), 0))
        self.assertFalse(any(l == "warn" for l, _m in self.events), self.events)
        for k, i in ids.items():
            self.assertEqual(self.store.get_job(i)["description"] is None, k in dead, k)

    def test_a_gone_posting_is_not_asked_again_until_a_day_has_passed(self):
        ids = self.seed(self.store, 4, sources=("greenhouse",))
        dead = self.keys(ids, 0, 2)
        d = self.src.get_description = Describer(sleep=0, gone=dead)
        now = [1_000_000.0]
        with mock.patch.object(engine, "clock", lambda: now[0]):
            engine._unusual_backlog(self.ctx())
            self.assertEqual(len(d.calls), 4)
            engine._unusual_backlog(self.ctx())
            self.assertEqual(len(d.calls), 4, "the gone ones wait, the others are decided")
            now[0] += engine.DESC_RETRY_GONE_S - 10
            engine._unusual_backlog(self.ctx())
            self.assertEqual(len(d.calls), 4)
            self.assertEqual(engine.unusual_status(self.store)["pending"], 2)
            now[0] += 20
            engine._unusual_backlog(self.ctx())
            self.assertEqual(sorted(d.calls[4:]), sorted(dead))

    def test_a_failed_or_empty_fetch_waits_six_hours(self):
        ids = self.seed(self.store, 4, sources=("workable",))      # workable is fetched one at a time: the order is fixed
        d = self.src.get_description = Describer(sleep=0, fail={"workable": ""})
        now = [1_000_000.0]
        with mock.patch.object(engine, "clock", lambda: now[0]):
            engine._unusual_backlog(self.ctx())
            self.assertEqual(len(d.calls), engine.DESC_FAILS_IN_A_ROW)
            engine._unusual_backlog(self.ctx())
            self.assertEqual(len(d.calls), 4, "the three that failed wait, the fourth is next")
            now[0] += engine.DESC_RETRY_FAILED_S - 10
            engine._unusual_backlog(self.ctx())
            self.assertEqual(len(d.calls), 4)
            now[0] += 20
            engine._unusual_backlog(self.ctx())
            self.assertEqual(len(d.calls), 4 + engine.DESC_FAILS_IN_A_ROW)
        self.assertEqual(len(ids), 4)

    def test_sources_that_cannot_give_a_description_do_not_use_up_the_window(self):
        self.seed(self.store, 30, sources=("breezy",))
        ids = self.seed(self.store, 6, sources=("greenhouse",))
        self.src.ATS = {"breezy": SimpleNamespace(), "greenhouse": SimpleNamespace(description=lambda job: "")}
        d = self.src.get_description = Describer(sleep=0)
        ctx = self.ctx()
        ctx.unusual_budget = 6
        engine._unusual_backlog(ctx)
        self.assertEqual(sorted(d.calls), sorted(ids))
        self.assertEqual(ctx.desc_blocked, set())

    def test_a_posting_that_answers_403_waits_six_hours_while_its_source_stays_stopped_for_the_cycle(self):
        self.seed(self.store, 3, sources=("workable",))
        self.src.get_description = Describer(sleep=0, fail={"workable": HttpError(403, "https://example.com")})
        ctx = self.ctx()
        engine._unusual_backlog(ctx)
        self.assertIn("workable", ctx.desc_blocked)
        self.assertEqual(len(engine._desc_retry_keys(self.store)), 1)

    def test_a_failed_rescore_does_not_end_the_drain(self):
        ids = self.seed(self.store, 4, sources=("greenhouse",))
        self.src.get_description = Describer(sleep=0)
        real, calls = engine._rescore_stored, []

        def flaky(ctx, row_id, text):
            calls.append(row_id)
            if len(calls) == 1:
                raise RuntimeError("store busy")
            return real(ctx, row_id, text)

        with mock.patch.object(engine, "_rescore_stored", flaky):
            engine._unusual_backlog(self.ctx())
        self.assertEqual(len(calls), len(ids))
        self.assertTrue(any(l == "warn" and "re-scoring" in m for l, m in self.events), self.events)

    def test_a_refusal_to_serve_is_not_remembered_by_job(self):
        self.seed(self.store, 6, sources=("workable",))
        self.src.get_description = Describer(sleep=0, fail={"workable": HttpError(429, "https://example.com")})
        engine._unusual_backlog(self.ctx())
        self.assertEqual(engine._desc_retry_keys(self.store), set())

    def test_the_memory_is_bounded_and_forgets_the_oldest_first(self):
        now, store = [1000.0], self.store
        with mock.patch.object(engine, "clock", lambda: now[0]), mock.patch.object(engine, "DESC_RETRY_MAX", 3):
            for i in range(5):
                engine._desc_retry_later(store, "k%d" % i, 100)
            self.assertEqual(engine._desc_retry_keys(store), {"k2", "k3", "k4"})
            engine._desc_retry_later(store, "k2", 100)
            engine._desc_retry_later(store, "k5", 100)
            self.assertEqual(engine._desc_retry_keys(store), {"k4", "k2", "k5"})
            other = Store(self.store.path.parent / "other.db")
            self.addCleanup(other.close)
            self.assertEqual(engine._desc_retry_keys(other), set(), "another database remembers nothing of it")
            now[0] += 101
            self.assertEqual(engine._desc_retry_keys(store), set())

    def test_stopped_sources_are_left_out_by_the_query_and_the_limit_stays(self):
        self.seed(self.store, 40, sources=("workable", "greenhouse"))
        self.store.set_setting("unusual_desc_budget", 5)
        d = self.src.get_description = Describer(sleep=0)
        ctx = self.ctx()
        ctx.desc_blocked.add("workable")
        with mock.patch.object(self.store, "unusual_pending", wraps=self.store.unusual_pending) as spy:
            engine._unusual_backlog(ctx)
        self.assertEqual(spy.call_args.args, (5,))
        self.assertEqual(set(spy.call_args.kwargs["skip_sources"]), {"workable", "web"})    # web finds are never fetched
        self.assertEqual(len(d.calls), 5)
        self.assertTrue(all(c.startswith("greenhouse:") for c in d.calls))

    def test_the_store_reads_only_the_rows_it_hands_back(self):
        ids = self.seed(self.store, 40, sources=("workable", "greenhouse"))
        with mock.patch.object(self.store, "_row", wraps=self.store._row) as spy:
            rows = self.store.unusual_pending(3, skip_sources=("workable",), skip_keys=("greenhouse:greenhouse:0",))
        self.assertEqual(spy.call_count, 3)
        self.assertEqual([r["key"] for r in rows], ["greenhouse:greenhouse:%d" % i for i in (1, 3, 5)])
        self.assertEqual(len(self.store.unusual_pending(skip_sources=("workable",))), 20)
        self.assertEqual(self.store.unusual_pending(0), [])
        self.assertEqual(len(ids), 40)


class NewJobsWithTheRealScorer(DrainBase):
    def score_one(self, fail, title="Code Wrangler"):
        ctx = self.ctx()
        ctx.unusual_budget = 0          # the unusual-title budget is spent: the job goes by the new-job budget
        self.src.get_description = Describer(fail={"greenhouse": fail}, sleep=0)
        ((j, f),) = engine._score_new(ctx, [mk_job(1, title)], True)
        return j, f

    def test_an_empty_or_failed_fetch_never_marks_an_unusual_title_as_not_engineering(self):
        for fail in ("", HttpError(404, "https://example.com"), HttpError(500, "https://example.com"), RuntimeError("down")):
            j, f = self.score_one(fail)
            self.assertEqual((j.description, f.tier, f.needs_description), (None, "other", True), repr(fail))

    def test_a_real_description_still_decides_it(self):
        self.src.get_description = Describer(text=lambda job: ENG_DESC, sleep=0)
        ctx = self.ctx()
        ctx.unusual_budget = 0
        ((j, f),) = engine._score_new(ctx, [mk_job(1, "Code Wrangler")], True)
        self.assertEqual((j.description, f.needs_description), (ENG_DESC, False))
        self.assertNotEqual(f.tier, "excluded")

    def test_a_gone_posting_is_quiet_and_remembered(self):
        self.score_one(HttpError(404, "https://example.com"))
        self.assertFalse(any(l == "warn" for l, _m in self.events), self.events)
        self.assertEqual(engine._desc_retry_keys(self.store), {"greenhouse:acme:1"})


class NewJobTests(DrainBase):
    def setUp(self):
        super().setUp()
        engine.matching = lambda: self.match

    def jobs(self, n):
        return [mk_job(i, f"NEEDDESC Engineer {i}") for i in range(n)]

    def test_new_jobs_are_fetched_together_and_scored_in_input_order(self):
        self.src.get_description = Describer(text=lambda job: "Requires 5+ years." if int(job.id) % 3 == 0 else "2 years.",
                                             sleep=0)
        with mock.patch.object(engine, "DESC_WORKERS", 1), mock.patch.object(engine, "DESC_PER_SOURCE", 1):
            serial = engine._score_new(self.ctx(), self.jobs(30), True)
        d = self.src.get_description = Describer(text=lambda job: "Requires 5+ years." if int(job.id) % 3 == 0 else "2 years.",
                                                 sleep=0.01, rendezvous=engine.DESC_PER_SOURCE)
        jobs = self.jobs(30)
        fits = engine._score_new(self.ctx(), jobs, True)
        self.assertEqual([j.key for j, _f in fits], [j.key for j in jobs])
        self.assertEqual([(j.description, f.tier, f.score) for j, f in fits],
                         [(j.description, f.tier, f.score) for j, f in serial])
        self.assertEqual({f.tier for _j, f in fits}, {"strong", "other"})
        self.assertEqual((len(d.calls), d.max_active), (30, engine.DESC_PER_SOURCE))

    def test_desc_budget_is_spent_on_the_first_jobs(self):
        d = self.src.get_description = Describer(text=lambda job: "2 years.", sleep=0)
        ctx = self.ctx()
        ctx.desc_budget = 5
        fits = engine._score_new(ctx, self.jobs(12), True)
        self.assertEqual(sorted(d.calls), sorted(f"greenhouse:acme:{i}" for i in range(5)))
        self.assertEqual(ctx.desc_budget, 0)
        self.assertEqual([f.tier for _j, f in fits], ["strong"] * 5 + ["stretch"] * 7)

    def test_no_fetch_for_a_job_that_has_a_description_or_on_a_first_scan(self):
        d = self.src.get_description = Describer(sleep=0)
        jobs = self.jobs(3)
        jobs[1].description = "2 years."
        engine._score_new(self.ctx(), jobs, True)
        self.assertEqual(sorted(d.calls), ["greenhouse:acme:0", "greenhouse:acme:2"])
        engine._score_new(self.ctx(), self.jobs(3), False)
        self.assertEqual(len(d.calls), 2)

    def test_a_failed_fetch_keeps_the_first_fit(self):
        self.src.get_description = Describer(fail={"greenhouse": RuntimeError("down")}, sleep=0)
        fits = engine._score_new(self.ctx(), self.jobs(2), True)
        self.assertEqual([(j.description, f.tier, f.needs_description) for j, f in fits], [(None, "stretch", True)] * 2)
        self.assertTrue(any(l == "warn" and "RuntimeError" in m for l, m in self.events))
