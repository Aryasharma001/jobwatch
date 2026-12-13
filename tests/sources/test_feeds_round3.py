"""Round 3 feeds: Arbeitnow (keyless, paginated), Remotive daily cap, Workable widget list, no feed needing an account or key.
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
from jobwatch.sources import ats_workable, feed_arbeitnow, feed_remotive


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


class KeylessFeeds(unittest.TestCase):
    def test_no_feed_needs_a_key_or_an_account(self):
        self.assertNotIn("adzuna", S.FEEDS)
        self.assertNotIn("adzuna", S.list_sources())
        self.assertFalse([n for n, m in S.FEEDS.items() if getattr(m, "KEYED", False)])

    def test_every_feed_runs_with_no_settings(self):
        patches = [mock.patch.object(m, "fetch", return_value=[]) for m in S.FEEDS.values()]
        for p in patches:
            p.start()
        try:
            self.assertEqual(S.fetch_market_feeds(Profile()), [])
            self.assertEqual({n: v["error"] for n, v in S.feed_status().items()}, {n: None for n in S.FEEDS})
        finally:
            for p in patches:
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
