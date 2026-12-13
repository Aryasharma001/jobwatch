from __future__ import annotations

import io
import logging
import unittest
from datetime import date
from urllib.parse import parse_qs, urlparse

from jobwatch import net
from jobwatch.discovery.pipeline import run_provider
from jobwatch.discovery.providers import (FRESHNESS, BraveProvider, Budget, ProviderBlocked, ProviderError, provider_from_settings,
                                          redact)
from jobwatch.discovery.query import WINDOWS, Query

KEY = "BSAtestkey0123456789abcdefSECRET"


class FakeBrave:
    def __init__(self, results=None, error=None):
        self.calls, self.results, self.error = [], results, error

    def __call__(self, url, headers=None, timeout=None):
        self.calls.append((url, dict(headers or {}), timeout))
        if self.error:
            raise self.error
        return {"web": {"results": self.results if self.results is not None else [
            {"title": "Senior <strong>Backend</strong> Engineer - Acme Corp", "url": "https://boards.greenhouse.io/acmecorp/jobs/1",
             "description": "Acme Corp is hiring", "age": "3 hours ago", "page_age": "2026-12-13T06:00:00"},
            {"title": "Backend Engineer", "url": "https://www.linkedin.com/jobs/view/1", "description": "x"},
            {"title": "bad", "url": "javascript:alert(1)"}]}}


class Store:
    def __init__(self):
        self.data = {}

    def get(self, k):
        return self.data.get(k)

    def set(self, k, v):
        self.data[k] = v


class Brave(unittest.TestCase):
    def test_freshness_mapping(self):
        expected = {"1h": "pd", "4h": "pd", "8h": "pd", "12h": "pd", "24h": "pd", "48h": "pw", "72h": "pw", "week": "pw",
                    "month": "pm", "year": "py"}
        self.assertEqual(FRESHNESS, expected)
        for window in WINDOWS:
            fake = FakeBrave()
            BraveProvider(KEY, fake).search('"Backend Engineer" site:jobs.lever.co', window)
            url, headers, timeout = fake.calls[0]
            p = urlparse(url)
            self.assertEqual((p.scheme, p.netloc, p.path), ("https", "api.search.brave.com", "/res/v1/web/search"))
            qs = parse_qs(p.query)
            self.assertEqual(qs["freshness"], [expected[window]])
            self.assertEqual(qs["q"], ['"Backend Engineer" site:jobs.lever.co'])
            self.assertEqual(qs["count"], ["20"])
            self.assertNotIn(KEY, url)
            self.assertEqual(headers["X-Subscription-Token"], KEY)
            self.assertEqual(timeout, 8)

    def test_results_become_links_only_hits(self):
        hits = BraveProvider(KEY, FakeBrave()).search(Query("q", "greenhouse", "week"))
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0].url, "https://boards.greenhouse.io/acmecorp/jobs/1")
        self.assertEqual(hits[0].title, "Senior Backend Engineer - Acme Corp")
        self.assertEqual(hits[0].snippet, "")

    def test_off_limits_query_sends_nothing(self):
        fake = FakeBrave()
        self.assertEqual(BraveProvider(KEY, fake).search("Engineer site:linkedin.com", "24h"), [])
        self.assertEqual(fake.calls, [])

    def test_no_keyless_provider(self):
        for k in ("", "  ", None):
            with self.assertRaises(ValueError):
                BraveProvider(k, FakeBrave())
        self.assertIsNone(provider_from_settings({"discovery_enabled": True}))
        self.assertIsNone(provider_from_settings({"brave_api_key": KEY}))
        self.assertIsNone(provider_from_settings({}))
        self.assertIsInstance(provider_from_settings({"discovery_enabled": True, "brave_api_key": KEY}, FakeBrave()), BraveProvider)

    def test_key_never_in_repr_exception_or_log(self):
        stream = io.StringIO()
        handler = logging.StreamHandler(stream)
        logger = logging.getLogger("jobwatch.discovery")
        logger.addHandler(handler)
        level = logger.level
        logger.setLevel(logging.DEBUG)
        try:
            p = BraveProvider(KEY, FakeBrave(error=RuntimeError(f"boom with header X-Subscription-Token: {KEY}")))
            texts = [repr(p), str(p), f"{p}", repr([p]), str(vars(p).get("_fetch_json"))]
            with self.assertRaises(ProviderError) as cm:
                p.search("q", "24h")
            texts += [str(cm.exception), repr(cm.exception), repr(cm.exception.args)]
            self.assertIsNone(cm.exception.__cause__)
            self.assertTrue(cm.exception.__suppress_context__)
            blocked = BraveProvider(KEY, FakeBrave(error=net.HttpError(429, "https://api.search.brave.com/res/v1/web/search")))
            with self.assertRaises(ProviderBlocked) as cm2:
                blocked.search("q", "24h")
            texts += [str(cm2.exception), repr(blocked)]
            notes = []
            run_provider(p, ["q"], notes=notes)
            texts += notes
        finally:
            logger.removeHandler(handler)
            logger.setLevel(level)
        texts.append(stream.getvalue())
        self.assertTrue(stream.getvalue())
        for t in texts:
            self.assertNotIn(KEY, t)
            self.assertNotIn(KEY[:12], t)

    def test_redact(self):
        self.assertEqual(redact(""), "")
        self.assertEqual(redact(None), "")
        self.assertEqual(redact("short"), "…")
        self.assertEqual(redact(KEY), "…" + KEY[-4:])


class BudgetCaps(unittest.TestCase):
    def test_per_run_and_per_day_caps_persist(self):
        store = Store()
        b = Budget(store.get, store.set, per_run=3, per_day=5, today=lambda: date(2026, 12, 13))
        self.assertEqual([b.take() for _ in range(4)], [True, True, True, False])
        b2 = Budget(store.get, store.set, per_run=3, per_day=5, today=lambda: date(2026, 12, 13))
        self.assertEqual(b2.used_today, 3)
        self.assertEqual(b2.remaining(), 2)
        self.assertEqual([b2.take() for _ in range(3)], [True, True, False])
        b3 = Budget(store.get, store.set, per_run=3, per_day=5, today=lambda: date(2026, 12, 14))
        self.assertTrue(b3.take())
        self.assertEqual(b3.used_today, 1)

    def test_garbage_state_resets(self):
        store = Store()
        store.data["discovery_budget"] = "{not json"
        self.assertTrue(Budget(store.get, store.set, today=lambda: date(2026, 12, 13)).take())

    def test_429_stops_and_marks_blocked_without_retry(self):
        store = Store()
        b = Budget(store.get, store.set, per_run=10, per_day=10, today=lambda: date(2026, 12, 13))
        fake = FakeBrave(error=net.HttpError(429, "https://api.search.brave.com/res/v1/web/search", retry_after=5))
        notes = []
        with self.assertLogs("jobwatch.discovery", "WARNING") as logs:
            hits = run_provider(BraveProvider(KEY, fake), [Query("a", "lever", "24h"), Query("b", "lever", "24h")], budget=b,
                                notes=notes)
        self.assertNotIn(KEY, " ".join(logs.output))
        self.assertEqual(hits, [])
        self.assertEqual(len(fake.calls), 1)
        self.assertTrue(b.blocked)
        self.assertIn("429", notes[0])
        again = Budget(store.get, store.set, today=lambda: date(2026, 12, 13))
        self.assertTrue(again.blocked)
        self.assertFalse(again.take())
        self.assertEqual(again.remaining(), 0)
        self.assertEqual(run_provider(BraveProvider(KEY, fake), ["c"], budget=again), [])
        self.assertEqual(len(fake.calls), 1)

    def test_run_provider_honours_budget_and_dedupes(self):
        store = Store()
        b = Budget(store.get, store.set, per_run=2, per_day=10, today=lambda: date(2026, 12, 13))
        fake = FakeBrave()
        notes = []
        hits = run_provider(BraveProvider(KEY, fake), ["a", "b", "c"], budget=b, notes=notes)
        self.assertEqual(len(fake.calls), 2)
        self.assertEqual([h.url for h in hits], ["https://boards.greenhouse.io/acmecorp/jobs/1"])
        self.assertIn("budget", notes[-1])

    def test_failed_query_is_noted_and_the_run_continues(self):
        class Flaky:
            def __init__(self):
                self.n = 0

            def search(self, q, window):
                self.n += 1
                if self.n == 1:
                    raise ProviderError("HTTP 500")
                return []

        notes = []
        f = Flaky()
        self.assertEqual(run_provider(f, ["a", "b"], notes=notes), [])
        self.assertEqual(f.n, 2)
        self.assertEqual(len(notes), 1)
        self.assertEqual(run_provider(None, ["a"]), [])


if __name__ == "__main__":
    unittest.main()
