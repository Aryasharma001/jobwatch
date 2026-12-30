"""Public API tests with the network mocked out: dispatch, resilience, detect() URL patterns, registry file, feed aggregation."""
from __future__ import annotations

import json
import unittest
from unittest import mock

from tests.sources._util import load
import jobwatch.sources as S
from jobwatch import net
from jobwatch.models import Company, Job, Profile


class Listing(unittest.TestCase):
    def test_list_sources(self):
        src = S.list_sources()
        for name in ("greenhouse", "lever", "ashby", "rippling", "radancy", "smartrecruiters", "amazon", "workday", "workable", "hn_hiring"):
            self.assertIn(name, src)
        applyable = {"greenhouse", "ashby", "lever", "workable", "recruitee", "breezy", "teamtailor", "personio", "pinpoint", "keka",
                     "freshteam", "jobvite", "jazzhr"}
        self.assertEqual({n for n, i in src.items() if i.applyable}, applyable)
        self.assertEqual(src["greenhouse"].kind, "ats")
        self.assertEqual(src["hn_hiring"].kind, "feed")
        self.assertEqual(set(S.APPLYABLE), applyable)
        self.assertEqual(len(S.APPLYABLE), 13)
        self.assertEqual(src["arbeitnow"].kind, "feed")


class FetchCompany(unittest.TestCase):
    def test_dispatch_and_tidy(self):
        with mock.patch("jobwatch.net.get_json", return_value=load("greenhouse.json")):
            jobs = S.fetch_company(Company("Acme Corp", "greenhouse", "acme"))
        self.assertEqual(len(jobs), 3)
        self.assertTrue(all(j.apply_url and j.company == "Acme Corp" for j in jobs))

    def test_unknown_source_is_clear_error(self):
        with self.assertRaises(S.SourceError) as cm:
            S.fetch_company(Company("X", "nope", "x"))
        self.assertIn("unknown source", str(cm.exception))

    def test_http_404_becomes_source_error(self):
        with mock.patch("jobwatch.net.get_json", side_effect=net.HttpError(404, "u")):
            with self.assertRaises(S.SourceError) as cm:
                S.fetch_company(Company("Gone", "lever", "gone"))
        self.assertIn("404", str(cm.exception))

    def test_timeout_becomes_source_error(self):
        with mock.patch("jobwatch.net.get_json", side_effect=TimeoutError("timed out")):
            with self.assertRaises(S.SourceError) as cm:
                S.fetch_company(Company("Slow", "ashby", "slow"))
        self.assertIn("TimeoutError", str(cm.exception))

    def test_smartrecruiters_partial_result_survives_later_page_failure(self):
        first = {"totalFound": 250, "content": [{"id": str(i), "name": f"Developer {i}", "location": {"city": "Pune", "country": "in"}}
                                              for i in range(100)]}
        calls = []

        def fake(url, **kw):
            calls.append(url)
            if len(calls) == 1:
                return first
            raise TimeoutError("boom")
        with mock.patch("jobwatch.net.get_json", side_effect=fake):
            jobs = S.fetch_company(Company("Big", "smartrecruiters", "big"))
        self.assertEqual(len(jobs), 100)

    def test_lever_falls_back_to_eu_on_404(self):
        urls = []

        def fake(url, **kw):
            urls.append(url)
            if "api.lever.co" in url:
                raise net.HttpError(404, url)
            return load("lever.json")
        with mock.patch("jobwatch.net.get_json", side_effect=fake):
            jobs = S.fetch_company(Company("EU Co", "lever", "euco"))
        self.assertEqual(len(jobs), 2)
        self.assertTrue(urls[-1].startswith("https://api.eu.lever.co/"))

    def test_dedupes_ids(self):
        data = load("greenhouse.json")
        data["jobs"].append(dict(data["jobs"][0]))
        with mock.patch("jobwatch.net.get_json", return_value=data):
            self.assertEqual(len(S.fetch_company(Company("A", "greenhouse", "acme"))), 3)

    def test_get_description(self):
        j = Job("greenhouse", "Acme", "acme", "1001", "SWE")
        with mock.patch("jobwatch.net.get_json", return_value={"content": "&lt;p&gt;Needs 4+ years of experience&lt;/p&gt;"}):
            self.assertEqual(S.get_description(j), "Needs 4+ years of experience")
        j2 = Job("lever", "Acme", "acme", "1", "SWE", description="already here")
        self.assertEqual(S.get_description(j2), "already here")
        with mock.patch("jobwatch.net.get_json", side_effect=TimeoutError("x")):
            self.assertEqual(S.get_description(j), "")          # never raises
        self.assertEqual(S.get_description(Job("remoteok", "A", "remoteok", "1", "t")), "")

    def test_get_description_raises_only_for_a_refusal_to_serve_or_a_gone_posting(self):
        j = Job("greenhouse", "Acme", "acme", "1001", "SWE")
        for status in (429, 403, 404, 410):
            with mock.patch("jobwatch.net.get_json", side_effect=net.HttpError(status, "https://example.com")):
                with self.assertRaises(net.HttpError) as caught:
                    S.get_description(j)
            self.assertEqual(caught.exception.status, status)
        for status in (400, 500, 502, 503):
            with mock.patch("jobwatch.net.get_json", side_effect=net.HttpError(status, "https://example.com")):
                self.assertEqual(S.get_description(j), "")


class Detect(unittest.TestCase):
    def _detect(self, text, page="", probe=lambda ats, tok: True, guess=lambda ats, tok, name, domain: 0):
        with mock.patch.object(S, "_probe", side_effect=probe), mock.patch.object(S, "_guess_count", side_effect=guess), \
                mock.patch("jobwatch.net.http_get", return_value=page):
            return [(c.ats, c.token) for c in S.detect(text)]

    def test_url_patterns(self):
        cases = {
            "https://job-boards.greenhouse.io/acme/jobs/123": ("greenhouse", "acme"),
            "https://boards.greenhouse.io/embed/job_board?for=acme": ("greenhouse", "acme"),
            "https://boards-api.greenhouse.io/v1/boards/acme/jobs": ("greenhouse", "acme"),
            "https://jobs.lever.co/acme/aaaa-1111": ("lever", "acme"),
            "https://jobs.ashbyhq.com/acme/1111": ("ashby", "acme"),
            "https://ats.rippling.com/acme/jobs": ("rippling", "acme"),
            "https://jobs.smartrecruiters.com/Acme/74400": ("smartrecruiters", "Acme"),
            "https://apply.workable.com/acme/j/ABC/": ("workable", "acme"),
            "https://acme.recruitee.com/o/backend": ("recruitee", "acme"),
            "https://acme.teamtailor.com/jobs": ("teamtailor", "acme"),
            "https://acme.jobs.personio.de/job/5": ("personio", "acme"),
            "https://acme.breezy.hr/p/abc": ("breezy", "acme"),
            "https://jobs.gem.com/acme": ("gem", "acme"),
        }
        for url, expect in cases.items():
            got = self._detect(url)
            self.assertIn(expect, got, url)

    def test_bamboohr_is_registered_and_probeable(self):
        self.assertIn("bamboohr", S.ATS)
        with mock.patch.object(S.ATS["bamboohr"], "fetch", return_value=[object()]):
            self.assertTrue(S._probe("bamboohr", "acme"))
        self.assertIn(("bamboohr", "acme"), self._detect("https://acme.bamboohr.com/careers"))

    def test_a_board_linked_many_times_is_probed_once(self):
        page = " ".join('<a href="https://boards.greenhouse.io/acmeco/jobs/%d">x</a>' % i for i in range(40))
        probed = []

        def probe(ats, tok):
            probed.append((ats, tok))
            return True

        got = self._detect("https://www.acme.example/careers", page, probe=probe)
        self.assertEqual(got.count(("greenhouse", "acmeco")), 1)
        self.assertEqual(probed.count(("greenhouse", "acmeco")), 1)

    def test_workday_url(self):
        got = self._detect("https://acme.wd5.myworkdayjobs.com/en-US/External_Site/job/Pune/SWE_R1")
        self.assertIn(("workday", "acme/wd5/External_Site"), got)

    def test_links_found_in_page_html(self):
        page = '<a href="https://boards.greenhouse.io/acmeco/jobs/9">Careers</a>'
        got = self._detect("https://www.acme.example/careers", page)
        self.assertIn(("greenhouse", "acmeco"), got)

    def test_only_working_boards_returned(self):
        got = self._detect("https://jobs.lever.co/acme/x", probe=lambda ats, tok: False)
        self.assertEqual(got, [])

    def test_embed_and_api_words_are_not_tokens(self):
        got = self._detect("https://boards.greenhouse.io/embed/job_board?for=acme")
        self.assertNotIn(("greenhouse", "embed"), got)

    def test_amazon_name(self):
        c = S.detect("Amazon")
        self.assertEqual((c[0].ats, c[0].name), ("amazon", "Amazon"))

    def test_company_name_probes_slug_variants(self):
        seen = []

        def guess(ats, tok, name, domain):
            seen.append((ats, tok, name))
            return int((ats, tok) == ("lever", "acme-labs"))
        got = self._detect("Acme Labs", probe=lambda ats, tok: False, guess=guess)
        self.assertEqual(got, [("lever", "acme-labs")])
        self.assertIn(("greenhouse", "acmelabs", "Acme Labs"), seen)

    def test_empty(self):
        self.assertEqual(S.detect("  "), [])


class Registry(unittest.TestCase):
    def test_registry_file_is_valid(self):
        data = json.loads(S.REGISTRY_PATH.read_text(encoding="utf-8"))
        entries = data["companies"] if isinstance(data, dict) else data
        self.assertGreaterEqual(len(entries), 1)
        keys = set()
        for e in entries:
            self.assertEqual(set(e), {"name", "ats", "token", "tier"}, e)
            self.assertEqual(e["tier"], "market")
            self.assertIn(e["ats"], S.ATS, e)
            self.assertTrue(e["name"] and e["token"])
            k = (e["ats"], e["token"].lower())
            self.assertNotIn(k, keys, f"duplicate board {k}")
            keys.add(k)

    def test_market_companies(self):
        cs = S.market_companies()
        self.assertTrue(cs)
        self.assertTrue(all(c.tier == "market" and c.enabled for c in cs))

    def test_missing_registry_is_empty_not_crash(self):
        with mock.patch.object(S, "REGISTRY_PATH", S.REGISTRY_PATH.with_name("does-not-exist.json")):
            self.assertEqual(S.market_companies(), [])


class MarketFeeds(unittest.TestCase):
    def test_one_failing_feed_does_not_lose_the_others(self):
        good = Job("remoteok", "Acme", "remoteok", "1", "Backend Engineer", remote=True)
        dup = Job("weworkremotely", "ACME", "weworkremotely", "x", "Backend  Engineer", remote=True)
        errors = []
        patches = {n: mock.patch.object(m, "fetch", side_effect=RuntimeError("down")) for n, m in S.FEEDS.items()}
        patches["remoteok"] = mock.patch.object(S.FEEDS["remoteok"], "fetch", return_value=[good])
        patches["weworkremotely"] = mock.patch.object(S.FEEDS["weworkremotely"], "fetch", return_value=[dup])
        for p in patches.values():
            p.start()
        try:
            jobs = S.fetch_market_feeds(Profile(), on_error=lambda n, e: errors.append(n))
        finally:
            for p in patches.values():
                p.stop()
        self.assertEqual([j.key for j in jobs], [good.key])        # cross-feed duplicate dropped
        self.assertEqual(len(errors), len(S.FEEDS) - 2)
        st = S.feed_status()
        self.assertEqual(st["remoteok"]["jobs"], 1)
        self.assertIn("RuntimeError", st["hn_hiring"]["error"])

    def test_all_feeds_failing_raises(self):
        ps = [mock.patch.object(m, "fetch", side_effect=RuntimeError("down")) for m in S.FEEDS.values()]
        for p in ps:
            p.start()
        try:
            with self.assertRaises(S.SourceError):
                S.fetch_market_feeds(Profile())
        finally:
            for p in ps:
                p.stop()

    def test_himalayas_uses_profile_locations(self):
        urls = []

        def fake(url, **kw):
            urls.append(url)
            return load("himalayas.json")
        from jobwatch.sources import feed_himalayas
        with mock.patch("jobwatch.net.get_json", side_effect=fake):
            jobs = feed_himalayas.fetch(Profile(locations=["India"], families=["backend", "ml"]))
        self.assertEqual(len(urls), 3)
        self.assertTrue(all("country=India" in u for u in urls))
        self.assertEqual(len(jobs), 1)                              # same posting from three queries is deduped

    def test_hn_fetch_uses_latest_thread(self):
        from jobwatch.sources import feed_hn
        urls = []

        def fake(url, **kw):
            urls.append(url)
            return load("hn_search.json") if "search_by_date" in url else load("hn_thread.json")
        with mock.patch("jobwatch.net.get_json", side_effect=fake):
            jobs = feed_hn.fetch(Profile())
        self.assertTrue(urls[-1].endswith("/items/50716606"))
        self.assertEqual(len(jobs), 2)


if __name__ == "__main__":
    unittest.main()
