"""The market sweep is measured (seconds, bytes, boards ok and failed, HTTP 429/403 per host), a host that answers 429 is
skipped for the rest of the sweep and until its Retry-After ends, review D1's full-or-sliced rule, and the description budget
goes to the best-ranked unread jobs first."""
from __future__ import annotations

import threading
import time
import unittest
from unittest import mock

from jobwatch import engine, net
from jobwatch.models import Company, Fit, Profile

from tests.web.helpers import Base, mk_job


class FakeWire:
    """Stands in for net._via_urllib: answers by host, records every request that reached the 'network'."""

    def __init__(self):
        self.calls = []
        self.lock = threading.Lock()
        self.limited = {}           # host -> Retry-After seconds of its first 429

    def __call__(self, url, data, timeout, headers, meta=None):
        host = net.host_of(url)
        with self.lock:
            self.calls.append(url)
            first = host in self.limited and not any(net.host_of(u) == host for u in self.calls[:-1])
        if host in self.limited and first:
            raise net.HttpError(429, url, 5.0, hold=self.limited[host])
        if "forbidden" in url:
            raise net.HttpError(403, url)
        body = '{"jobs": []}' + " " * 100
        if meta is not None:
            meta.update(bytes=len(body), url=url)
        return body

    def hits(self, host):
        return sum(1 for u in self.calls if net.host_of(u) == host)


class WireSources:
    """Sources whose boards are read through net.http_get (so the meter sees them)."""

    def __init__(self, boards):
        self.boards = boards        # list of (Company, host)
        self.host = {(c.ats, c.token): h for c, h in boards}

    def list_sources(self):
        return {}

    def market_companies(self):
        return [c for c, _h in self.boards]

    def fetch_company(self, c):
        try:
            net.http_get(f"https://{self.host[(c.ats, c.token)]}/{c.token}", retries=2)
        except net.HttpError as e:
            raise RuntimeError(f"board not readable, HTTP {e.status}") from e
        return []

    def fetch_market_feeds(self, profile, on_error=None):
        return []

    def get_description(self, job):
        return ""


class MeterTests(unittest.TestCase):
    def setUp(self):
        self.wire = FakeWire()
        for p in (mock.patch.object(net, "_via_urllib", self.wire), mock.patch.object(net, "MIN_SPACING", 0.0),
                  mock.patch.object(net, "BACKOFF", 0.0), mock.patch.object(net, "_force_curl", lambda: False)):
            p.start()
            self.addCleanup(p.stop)

    def test_counts_requests_bytes_and_statuses_per_host(self):
        m = net.Meter()
        with net.metering(m):
            net.http_get("https://a.example/one")
            net.http_get("https://a.example/two")
            with self.assertRaises(net.HttpError):
                net.http_get("https://b.example/forbidden")
        net.http_get("https://a.example/unmetered")             # outside the block: not counted
        snap = m.snapshot()
        self.assertEqual(snap["hosts"]["a.example"]["requests"], 2)
        self.assertEqual(snap["hosts"]["a.example"]["bytes"], 2 * 112)
        self.assertEqual(snap["hosts"]["b.example"]["403"], 1)
        self.assertEqual((snap["requests"], snap["bytes"], snap["http_403"], snap["http_429"]), (3, 224, 1, 0))

    def test_429_holds_the_host_without_retrying_and_records_retry_after(self):
        self.wire.limited["a.example"] = 120.0
        m = net.Meter()
        with net.metering(m):
            with self.assertRaises(net.HttpError) as e:
                net.http_get("https://a.example/one", retries=3)
            self.assertEqual(e.exception.status, 429)
            with self.assertRaises(net.HttpError) as e2:
                net.http_get("https://a.example/two")
            self.assertEqual(e2.exception.reason, net.HELD_REASON)
            net.http_get("https://b.example/fine")
        self.assertEqual(self.wire.hits("a.example"), 1)          # no retry, and the held host is not asked again
        snap = m.snapshot()
        self.assertEqual(snap["held"], {"a.example": 120.0})
        self.assertEqual(snap["hosts"]["a.example"]["429"], 1)
        self.assertEqual(snap["hosts"]["a.example"]["skipped"], 1)

    def test_retry_after_http_date_and_cap(self):
        from email.utils import formatdate
        h = {"Retry-After": formatdate(time.time() + 600, usegmt=True)}
        self.assertAlmostEqual(net._retry_after(h, cap=None), 600, delta=3)
        self.assertEqual(net._retry_after(h), net.MAX_RETRY_AFTER)
        self.assertEqual(net._retry_after({"Retry-After": "7"}), 7.0)
        self.assertIsNone(net._retry_after({"Retry-After": "soon"}))


class SweepTests(Base):
    def setUp(self):
        super().setUp()
        self.wire = FakeWire()
        for p in (mock.patch.object(net, "_via_urllib", self.wire), mock.patch.object(net, "MIN_SPACING", 0.0),
                  mock.patch.object(net, "BACKOFF", 0.0), mock.patch.object(net, "_force_curl", lambda: False)):
            p.start()
            self.addCleanup(p.stop)
        boards = [(Company(f"Acme {i}", "greenhouse", f"acme{i}", tier="market"), "a.example") for i in range(5)]
        boards += [(Company(f"Globex {i}", "lever", f"globex{i}", tier="market"), "b.example") for i in range(3)]
        self.wsrc = WireSources(boards)
        engine.sources = lambda: self.wsrc

    def test_sweep_is_measured_and_a_429_host_is_skipped_for_the_rest_of_it(self):
        self.wire.limited["a.example"] = 1800.0               # Retry-After half an hour
        res = engine.run_market_sweep(self.store, Profile(), workers=1)
        self.assertEqual(self.wire.hits("a.example"), 1)
        self.assertEqual(self.wire.hits("b.example"), 3)
        self.assertEqual((res.boards_total, res.boards_ok, res.boards_failed, res.boards_skipped), (8, 3, 1, 4))
        self.assertEqual((res.http_429, res.http_403), (1, 0))
        self.assertEqual(res.hosts["a.example"]["429"], 1)
        self.assertEqual(res.hosts["b.example"]["requests"], 3)
        self.assertEqual(res.bytes, 3 * 112)
        self.assertGreaterEqual(res.seconds, 0.0)
        self.assertEqual(res.workers, 1)
        stats = self.store.get_setting(engine.SWEEP_STATS_KEY)
        self.assertEqual((stats["http_429"], stats["boards_total"], stats["boards_ok"]), (1, 8, 3))
        hold = self.store.get_setting(engine.HOST_HOLD_KEY)
        self.assertAlmostEqual(hold["a.example"], time.time() + 1800, delta=30)
        checks = self.store.board_checks()
        self.assertEqual(checks["lever:globex0"]["error"], "")
        self.assertIn("429", checks["greenhouse:acme0"]["error"])
        self.assertIn("slow down", checks["greenhouse:acme3"]["error"])
        # the next sweep honours the Retry-After: a.example is not asked at all
        res = engine.run_market_sweep(self.store, Profile(), workers=1, full=True)
        self.assertEqual(self.wire.hits("a.example"), 1)
        self.assertEqual((res.boards_ok, res.boards_skipped), (3, 5))

    def test_coverage_line_counts_checked_oldest_and_failed(self):
        self.wire.limited["a.example"] = 0.0          # no Retry-After: skipped for this sweep only
        engine.run_market_sweep(self.store, Profile(), workers=1)
        engine._coverage_line.clear()
        engine.note_next_scan("market", time.time() + 14 * 60)
        cov = engine.coverage(self.store)
        self.assertEqual((cov["checked"], cov["total"]), (3, 8))
        self.assertEqual(cov["oldest_minutes"], 0)
        self.assertEqual(len(cov["failed"]), 5)
        self.assertEqual(cov["failed"][0], {"company": "Acme 0", "source": "greenhouse", "why": "HTTP 429: too many requests"})
        self.assertIn(cov["next_scan_minutes"], (13, 14))
        self.assertIsNone(cov["dream_checked_minutes"])
        self.assertEqual(self.store.get_setting(engine.HOST_HOLD_KEY), {})
        engine.run_market_sweep(self.store, Profile(), workers=1, full=True)     # a.example answers again
        engine._coverage_line.clear()
        cov = engine.coverage(self.store)
        self.assertEqual((cov["checked"], cov["total"], cov["failed"]), (8, 8, []))

    def test_coverage_never_raises(self):
        class Broken:
            def board_checks(self):
                raise RuntimeError("disk on fire")
        cov = engine.coverage(Broken())
        self.assertEqual((cov["checked"], cov["total"], cov["failed"]), (0, 0, []))


class PlanTests(Base):
    def companies(self, n=40):
        return [Company(f"Firm {i}", "greenhouse", f"firm{i}", tier="market") for i in range(n)]

    def test_full_sweep_while_it_fits_in_ten_minutes_without_429(self):
        cs = self.companies()
        self.assertEqual(engine.sweep_plan(self.store, cs)[1:], ("full", None))        # nothing measured yet
        self.store.set_setting(engine.SWEEP_STATS_KEY, {"full_estimate_s": 590, "http_429": 0})
        got, mode, k = engine.sweep_plan(self.store, cs)
        self.assertEqual((len(got), mode, k), (40, "full", None))

    def test_slow_or_limited_sweep_reads_hot_boards_and_rotating_slices(self):
        cs = self.companies()
        self.store.upsert_jobs([mk_job(1, "Backend Engineer", token="firm7")], [Fit("strong", 90)])
        self.store.upsert_jobs([mk_job(2, "Sales Lead", token="firm8")], [Fit("excluded", 0)])
        self.store.set_setting(engine.SWEEP_STATS_KEY, {"full_estimate_s": 1400, "http_429": 0, "slice": -1})
        seen: dict = {}
        for n in range(engine.SWEEP_SLICES):
            got, mode, k = engine.sweep_plan(self.store, cs)
            self.assertEqual((mode, k), ("sliced", n))
            self.assertIn("firm7", {c.token for c in got})              # a board with a fitting job: every sweep
            self.assertLess(len(got), len(cs))
            for c in got:
                seen[c.token] = seen.get(c.token, 0) + 1
            self.store.set_setting(engine.SWEEP_STATS_KEY, {"full_estimate_s": 1400, "http_429": 0, "slice": k})
        self.assertEqual(set(seen), {c.token for c in cs})                  # every board within 4 sweeps (an hour)
        self.assertEqual(seen["firm7"], engine.SWEEP_SLICES)
        self.store.set_setting(engine.SWEEP_STATS_KEY, {"full_estimate_s": 300, "http_429": 2, "slice": 0})
        self.assertEqual(engine.sweep_plan(self.store, cs)[1], "sliced")    # a 429 last time: sliced even when fast


class HotBoardTests(Base):
    def test_hot_means_a_fitting_job_or_a_job_new_after_the_first_read(self):
        self.store.upsert_jobs([mk_job(1, "Backend Engineer", token="fit")], [Fit("strong", 90)])
        self.store.upsert_jobs([mk_job(2, "Code Wrangler", token="waits")], [Fit("other", 20, needs_description=True)])
        self.store.upsert_jobs([mk_job(3, "Sales Lead", token="first")], [Fit("excluded", 0)])
        self.store.record_board_checks([{"source": "greenhouse", "token": t, "ok": True, "jobs": 1, "at": time.time() + 2}
                                        for t in ("fit", "waits", "first")])      # their jobs came with their first read
        self.store.record_board_checks([{"source": "greenhouse", "token": "later", "ok": True, "jobs": 0,
                                         "at": time.time() - 3600}])
        self.assertEqual(self.store.hot_boards(), {("greenhouse", "fit")})       # a first read alone is not news
        self.store.upsert_jobs([mk_job(4, "Sales Lead Two", token="later")], [Fit("excluded", 0)])   # new an hour later
        self.assertEqual(self.store.hot_boards(), {("greenhouse", "fit"), ("greenhouse", "later")})


class DescriptionBudgetTests(Base):
    def test_budget_goes_to_the_best_ranked_unread_jobs_first(self):
        rows = [(mk_job(1, "Backend Engineer A", token="t1"), Fit("other", 20)),
                (mk_job(2, "Backend Engineer B", token="t2"), Fit("strong", 95)),
                (mk_job(3, "Backend Engineer C", token="t3"), Fit("stretch", 55)),
                (mk_job(4, "Backend Engineer D", token="t4"), Fit("strong", 80)),
                (mk_job(5, "Backend Engineer E", token="t5", desc="already read"), Fit("strong", 99)),
                (mk_job(6, "Sales Lead", token="t6"), Fit("excluded", 0))]
        self.store.upsert_jobs([j for j, _ in rows], [f for _, f in rows])
        with mock.patch.object(engine, "DESC_BUDGET", 2), mock.patch.object(engine, "DESC_WORKERS", 1):
            engine.run_market_sweep(self.store, Profile())
        self.assertEqual(self.src.desc_calls, ["greenhouse:t2:2", "greenhouse:t4:4"])

    def test_no_inline_description_reads_while_boards_are_read(self):
        self.src.market = [Company("Acme Corp", "greenhouse", "acme", tier="market")]
        self.src.boards[("greenhouse", "acme")] = [mk_job(1, "Backend Engineer")]
        engine.run_market_sweep(self.store, Profile())         # quiet first scan
        self.src.desc_calls.clear()
        self.src.boards[("greenhouse", "acme")] = [mk_job(1, "Backend Engineer")] + [
            mk_job(i, f"NEEDDESC Engineer {i}") for i in range(2, 6)]
        order = []
        real = engine._fit_backlog

        def spy(ctx, should_stop=None):
            order.append(("backlog", list(self.src.desc_calls)))
            return real(ctx, should_stop)
        with mock.patch.object(engine, "_fit_backlog", spy):
            res = engine.run_market_sweep(self.store, Profile())
        self.assertEqual(res.new, 4)
        self.assertEqual(order, [("backlog", [])])                  # nothing was fetched before the backlog ran
        self.assertEqual(len(self.src.desc_calls), 4)                # job 1 was read by the first sweep


if __name__ == "__main__":
    unittest.main()
