"""Round 3 feeds: Arbeitnow (keyless, paginated), Adzuna (optional key, never leaked), Remotive daily cap, Workable widget list.
Fixtures are recorded response SHAPES with fake names. No network."""
from __future__ import annotations

import json
import traceback
import unittest
from unittest import mock

from tests.sources._util import load
import jobwatch.sources as S
from jobwatch import net, paths
from jobwatch.models import Profile
from jobwatch.sources import ats_workable, feed_adzuna, feed_arbeitnow, feed_remotive

APP_ID, APP_KEY = "id-7f3a9c", "key-0b1e2d3c4f5a"
SETTINGS = {"adzuna_app_id": APP_ID, "adzuna_app_key": APP_KEY}


class Arbeitnow(unittest.TestCase):
    def test_parse(self):
        jobs = feed_arbeitnow.parse(load("arbeitnow.json"))
        self.assertEqual([j.company for j in jobs], ["Acme Corp", "Initech", "Globex"])          # the sales row is dropped
        a, b, c = jobs
        self.assertEqual(a.location, "Remote - Europe")           # "Homeoffice" on a Europe-centric board is not worldwide
        self.assertEqual(b.location, "Remote - Berlin")
        self.assertEqual((c.location, c.remote), ("Munich", False))
        self.assertTrue(a.url.startswith("https://www.arbeitnow.com/jobs/"))     # link-back credit preserved
        self.assertEqual(a.id, "senior-python-backend-engineer-acme-corp-100001")
        self.assertIn("5+ years", a.description)
        self.assertTrue(a.posted.startswith("2026-12"))

    def test_fetch_paginates_with_plain_encoding_and_keeps_partial(self):
        calls = []
        page1 = json.dumps(load("arbeitnow.json"))

        def fake(url, **kw):
            calls.append((url, kw.get("headers")))
            if url.endswith("page=1"):
                return page1
            raise TimeoutError("slow")
        with mock.patch("jobwatch.net.http_get", side_effect=fake):
            jobs = feed_arbeitnow.fetch(Profile())
        self.assertEqual(len(jobs), 3)
        self.assertEqual([u for u, _ in calls], [feed_arbeitnow.URL.format(page=1), feed_arbeitnow.URL.format(page=2)])
        self.assertEqual(calls[0][1], {"Accept-Encoding": "identity"})

    def test_first_page_failure_raises(self):
        with mock.patch("jobwatch.net.http_get", side_effect=TimeoutError("slow")):
            with self.assertRaises(TimeoutError):
                feed_arbeitnow.fetch(Profile())


class Adzuna(unittest.TestCase):
    def test_no_keys_is_a_no_op(self):
        with mock.patch.object(net, "_request", side_effect=AssertionError("a request was made")) as req:
            self.assertEqual(feed_adzuna.fetch(Profile()), [])
            self.assertEqual(feed_adzuna.fetch(Profile(), settings={"adzuna_app_id": APP_ID}), [])
            self.assertEqual(feed_adzuna.fetch(Profile(), settings={"adzuna_app_id": " ", "adzuna_app_key": APP_KEY}), [])
        self.assertFalse(req.called)

    def test_parse(self):
        jobs = feed_adzuna.parse(load("adzuna.json"))
        self.assertEqual(len(jobs), 1)                            # the sales row is dropped
        j = jobs[0]
        self.assertEqual(j.title, "Senior Software Engineer - Backend")           # <strong> highlights removed
        self.assertEqual((j.company, j.location), ("Acme Corp", "Bangalore, Karnataka, India"))
        self.assertEqual(j.url, "https://www.adzuna.in/land/ad/4900000001?se=x&utm_medium=api")
        self.assertEqual(j.salary, "INR 1800000-2600000")
        self.assertIn("4+ years", j.description)
        self.assertEqual(j.posted, "2026-12-10T09:30:00Z")

    def test_fetch_with_keys(self):
        urls = []

        def fake(url, **kw):
            urls.append(url)
            return load("adzuna.json")
        with mock.patch("jobwatch.net.get_json", side_effect=fake):
            jobs = feed_adzuna.fetch(Profile(families=["backend", "ml", "data"]), settings=SETTINGS)
        self.assertEqual(len(urls), feed_adzuna.MAX_QUERIES)
        self.assertTrue(all(u.startswith("https://api.adzuna.com/v1/api/jobs/in/search/1?") and APP_KEY in u for u in urls))
        self.assertEqual(len(jobs), 1)                            # same posting from every query is deduped

    def test_errors_never_contain_the_key(self):
        for exc in (net.HttpError(401, f"https://api.adzuna.com/v1/api/jobs/in/search/1?app_id={APP_ID}&app_key={APP_KEY}"),
                    RuntimeError(f"curl: failed for https://api.adzuna.com/...?app_id={APP_ID}&app_key={APP_KEY}"),
                    TimeoutError("timed out")):
            with self.subTest(exc=type(exc).__name__):
                with mock.patch("jobwatch.net.get_json", side_effect=exc):
                    with self.assertRaises(S.SourceError) as cm:
                        feed_adzuna.fetch(Profile(), settings=SETTINGS)
                e = cm.exception
                text = str(e) + "".join(traceback.format_exception(type(e), e, e.__traceback__))
                self.assertNotIn(APP_KEY, text)
                self.assertNotIn(APP_ID, text)
                self.assertIsNone(e.__cause__)
                self.assertIsNone(e.__context__)
        with mock.patch("jobwatch.net.get_json", side_effect=net.HttpError(401, "u")):
            with self.assertRaises(S.SourceError) as cm:
                feed_adzuna.fetch(Profile(), settings=SETTINGS)
        self.assertIn("check the Adzuna app id and key", str(cm.exception))

    def test_market_feeds_skip_or_pass_settings_and_never_leak(self):
        others = {n: mock.patch.object(m, "fetch", return_value=[]) for n, m in S.FEEDS.items() if n != "adzuna"}
        for p in others.values():
            p.start()
        try:
            with mock.patch("jobwatch.net.get_json", side_effect=AssertionError("no request without keys")):
                S.fetch_market_feeds(Profile())
            self.assertEqual(S.feed_status()["adzuna"]["skipped"], "no API key in Settings")
            seen = []
            with mock.patch("jobwatch.net.get_json", side_effect=net.HttpError(401, f"https://x?app_key={APP_KEY}")):
                S.fetch_market_feeds(Profile(), on_error=lambda n, e: seen.append((n, str(e))), settings=SETTINGS)
            st = S.feed_status()["adzuna"]
            self.assertIn("HTTP 401", st["error"])
            self.assertNotIn(APP_KEY, json.dumps(S.feed_status()) + repr(seen))
            with mock.patch("jobwatch.net.get_json", return_value=load("adzuna.json")):
                jobs = S.fetch_market_feeds(Profile(), settings=SETTINGS)
            self.assertEqual([j.source for j in jobs], ["adzuna"])
        finally:
            for p in others.values():
                p.stop()


class RemotiveCap(unittest.TestCase):
    def setUp(self):
        feed_remotive._cache_path().unlink(missing_ok=True)
        self.addCleanup(feed_remotive._cache_path().unlink, missing_ok=True)

    def test_at_most_one_request_per_gap_and_cache_in_jobwatch_home(self):
        with mock.patch("jobwatch.net.get_json", return_value=load("remotive.json")) as g:
            a = feed_remotive.fetch(Profile())
            b = feed_remotive.fetch(Profile())
        self.assertEqual(g.call_count, 1)
        self.assertEqual([j.key for j in a], [j.key for j in b])
        self.assertTrue(str(feed_remotive._cache_path()).startswith(str(paths.home())))
        self.assertGreaterEqual(24 * 3600 / feed_remotive.MIN_GAP, 1)
        self.assertLessEqual(24 * 3600 / feed_remotive.MIN_GAP, 4)

    def test_refetches_after_the_gap_and_falls_back_to_stale(self):
        with mock.patch("jobwatch.net.get_json", return_value=load("remotive.json")):
            feed_remotive.fetch(Profile())
        with mock.patch("time.time", return_value=__import__("time").time() + feed_remotive.MIN_GAP + 1), \
                mock.patch("jobwatch.net.get_json", side_effect=TimeoutError("down")) as g:
            jobs = feed_remotive.fetch(Profile())
        self.assertEqual(g.call_count, 1)
        self.assertEqual(len(jobs), 1)


class WorkableWidget(unittest.TestCase):
    def test_parse_widget(self):
        jobs = ats_workable.parse_widget(load("workable_widget.json"), "acme", "Acme Corp")
        self.assertEqual([j.id for j in jobs], ["ABC123DEF4", "ZZZ999YYY8"])
        a, b = jobs
        self.assertEqual(a.url, "https://apply.workable.com/acme/j/ABC123DEF4/")      # same url/key as the v3 adapter
        self.assertEqual(a.location, "Pune, Maharashtra, India (remote)")
        self.assertTrue(a.remote)
        self.assertEqual(b.location, "Bengaluru, Karnataka, India")                    # falls back to city/state/country
        self.assertEqual(a.posted, "2026-12-01")


if __name__ == "__main__":
    unittest.main()
