"""Live smoke tests: real network, real feeds. Run with JOBWATCH_LIVE=1. Counts are printed so they can be pasted into docs/SOURCES.md."""
from __future__ import annotations

import os
import unittest

from tests.sources import _util  # noqa: F401  (sets JOBWATCH_HOME to a temp dir)
import jobwatch.sources as S
from jobwatch.models import Company, Profile

LIVE = unittest.skipUnless(os.environ.get("JOBWATCH_LIVE"), "set JOBWATCH_LIVE=1 to hit the real feeds")

BOARDS = [("greenhouse", "databricks"), ("lever", "palantir"), ("ashby", "Serval"), ("rippling", "rippling"),
          ("smartrecruiters", "smartrecruiters"), ("workable", "huggingface"), ("recruitee", "bunq"), ("teamtailor", "career"),
          ("personio", "personio"), ("breezy", "breezy-hr"), ("gem", "gem"), ("workday", "salesforce/wd12/External_Career_Site"),
          ("amazon", "software development engineer")]


@LIVE
class LiveBoards(unittest.TestCase):
    def test_each_adapter_returns_jobs(self):
        for ats, tok in BOARDS:
            with self.subTest(ats=ats):
                jobs = S.fetch_company(Company(tok, ats, tok))
                print(f"\n  live {ats:16s} {tok:42s} {len(jobs):5d} jobs", end="")
                self.assertGreater(len(jobs), 0)
                j = jobs[0]
                self.assertTrue(j.id and j.title and j.url.startswith("http"))
                if ats == "greenhouse":
                    self.assertTrue(j.apply_url.startswith("https://job-boards.greenhouse.io/databricks/jobs/"))
                if ats == "ashby":
                    self.assertTrue(j.apply_url.endswith("/application"))

    def test_description_fetch(self):
        jobs = S.fetch_company(Company("databricks", "greenhouse", "databricks"))
        d = S.get_description(jobs[0])
        print(f"\n  live greenhouse description length {len(d)}", end="")
        self.assertGreater(len(d), 200)

    def test_workday_description(self):
        jobs = S.fetch_company(Company("sf", "workday", "salesforce/wd12/External_Career_Site"))
        self.assertGreater(len(S.get_description(jobs[0])), 100)

    def test_detect_by_url_and_name(self):
        found = S.detect("https://job-boards.greenhouse.io/databricks")
        self.assertIn(("greenhouse", "databricks"), [(c.ats, c.token) for c in found])
        found = S.detect("Palantir")
        self.assertIn("lever", [c.ats for c in found])


@LIVE
class LiveFeeds(unittest.TestCase):
    def test_market_feeds(self):
        jobs = S.fetch_market_feeds(Profile(locations=["India"], families=["backend", "fullstack"]))
        st = S.feed_status()
        print("\n  live feeds:", {k: v["jobs"] for k, v in st.items()}, "total", len(jobs), end="")
        self.assertGreater(len(jobs), 50)
        failed = {k: v["error"] for k, v in st.items() if v["error"]}
        self.assertLess(len(failed), 3, failed)
        self.assertTrue(all(j.remote or j.source == "hn_hiring" for j in jobs))


@LIVE
class LiveRound3(unittest.TestCase):
    def test_arbeitnow(self):
        from jobwatch.sources import feed_arbeitnow
        jobs = feed_arbeitnow.fetch(Profile())
        print(f"\n  live arbeitnow {len(jobs)} engineering jobs", end="")
        self.assertGreater(len(jobs), 20)

    def test_resolve_lead_url_and_title(self):
        board = S.fetch_company(Company("databricks", "greenhouse", "databricks"))
        got = S.resolve_lead(board[0].apply_url)
        self.assertEqual([j.key for j in got], [board[0].key])
        got = S.resolve_lead("Software Engineer at Palantir")
        print(f"\n  live resolve_lead title -> {[(j.source, j.title) for j in got]}", end="")
        self.assertTrue(got and all(j.apply_url for j in got))


@LIVE
class LiveRegistry(unittest.TestCase):
    def test_sample_of_registry_boards_still_work(self):
        cs = S.market_companies()
        self.assertGreater(len(cs), 100)
        sample = cs[:: max(1, len(cs) // 12)][:12]
        ok = 0
        for c in sample:
            try:
                ok += bool(S.fetch_company(c))
            except S.SourceError as e:
                print("\n  registry sample failed:", e, end="")
        print(f"\n  live registry sample {ok}/{len(sample)} boards returned jobs (registry size {len(cs)})", end="")
        self.assertGreaterEqual(ok, len(sample) - 2)


if __name__ == "__main__":
    unittest.main()
