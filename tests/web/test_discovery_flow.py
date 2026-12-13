"""Discovery through the engine with fakes only: pasted search results and a fake search API provider -> employer ATS
postings -> stored, scored, alerted and auto-applied newest first. No network, no browser. Fictional companies only."""
from __future__ import annotations

import contextlib
import json
import socket
from datetime import date
from unittest import mock

from jobwatch import discovery, engine, net
from jobwatch.discovery import Hit, ProviderBlocked
from jobwatch.models import Job, Profile

from tests.web.helpers import mk_job
from tests.web.test_applyqueue import QueueBase, ago, wait_for

KEY = "BSAfakeKEY0123456789abcdef"
GH_ACME = "https://boards.greenhouse.io/acmecorp/jobs/101"
GH_GLOBEX = "https://boards.greenhouse.io/globex/jobs/202"
GH_VANDELAY = "https://boards.greenhouse.io/vandelay/jobs/404"
DEAD = "https://jobs.lever.co/initech/0f3c2a11-1111-4a2b-9c3d-aaaaaaaaaaaa"
PASTED = f"""Backend Engineer - Acme Corp
{GH_ACME}?utm_source=newsletter
Senior Backend Engineer - Globex
{GH_GLOBEX}
Backend Developer - Vandelay Industries
{GH_VANDELAY}
Platform Engineer - Initech
{DEAD}
Backend Engineer - Hooli
https://www.linkedin.com/jobs/view/123
"""


def posting(jid, title, token, company, posted):
    j = mk_job(jid, title, token=token, company=company)
    j.url = j.apply_url = f"https://boards.greenhouse.io/{token}/jobs/{jid}"
    j.posted = posted
    return j


@contextlib.contextmanager
def no_network():
    with mock.patch.object(net, "_request") as req, mock.patch.object(socket.socket, "connect") as conn, \
            mock.patch.object(socket, "create_connection") as create, mock.patch.object(socket, "getaddrinfo") as dns:
        for m in (req, conn, create, dns):
            m.side_effect = OSError("network is off in tests")
        yield
    assert not (req.called or conn.called or create.called or dns.called), "a network request was attempted"


class FakeProvider:
    name = "brave"

    def __init__(self, hits=(), error=None):
        self.hits, self.error, self.queries = list(hits), error, []

    def search(self, query, window="24h"):
        self.queries.append(query)
        if self.error is not None:
            raise self.error
        return list(self.hits)


class DiscoveryBase(QueueBase):
    def setUp(self):
        super().setUp()
        self.store.set_setting("apply_workers", 1)
        self.resolved = []
        self.found = {GH_ACME: [posting(101, "Backend Engineer", "acmecorp", "Acme Corp", ago(days=1))],
                      GH_GLOBEX: [posting(202, "Senior Backend Engineer", "globex", "Globex", ago(days=1))],
                      GH_VANDELAY: [posting(404, "Backend Developer", "vandelay", "Vandelay Industries", ago(hours=1))]}
        self.src.resolve_lead = self.resolve_lead
        self.careers_asked = []

    def resolve_lead(self, lead, *, location=""):
        self.resolved.append(lead)
        return list(self.found.get(lead, []))

    def careers(self, company, title, domain=None):
        self.careers_asked.append((company, title, domain))
        if company == "Initech":
            return [posting(303, "Platform Engineer", "initech", "Initech", ago(days=2))]
        return []

    def enable(self, key=KEY, **kw):
        return engine.save_discovery(self.store, enabled=True, brave_api_key=key, **kw)

    def row(self, token, jid):
        return self.store.get_job(self.store.job_id_for_key(f"greenhouse:{token}:{jid}"))


class PastedResultsTests(DiscoveryBase):
    def test_pasted_results_are_stored_scored_and_strong_ones_auto_applied_newest_first(self):
        with no_network():
            out = engine.discover_text(self.store, self.auto_profile(), PASTED, careers=self.careers)
            engine.APPLY.wait_idle(10)
        self.assertEqual((out["jobs"], out["new"], out["age_unknown"]), (4, 4, 0))
        self.assertEqual(out["dead"], [{"url": DEAD, "company": "Initech", "title": "Platform Engineer"}])
        self.assertEqual(self.resolved, [GH_ACME, GH_GLOBEX, GH_VANDELAY, DEAD])           # tracking parameters dropped
        self.assertEqual(self.careers_asked, [("Initech", "Platform Engineer", None)])
        self.assertTrue(any("1 link(s) to sites jobwatch never fetches were skipped" in n for n in out["notes"]))
        tiers = {t: self.row(t, i)["tier"] for t, i in (("acmecorp", 101), ("globex", 202), ("vandelay", 404), ("initech", 303))}
        self.assertEqual(tiers, {"acmecorp": "strong", "globex": "other", "vandelay": "strong", "initech": "stretch"})
        self.assertEqual(self.rec.order(), [self.row("vandelay", 404)["id"], self.row("acmecorp", 101)["id"]])
        self.assertTrue(all(c["unattended"] for c in self.rec.calls))
        self.assertEqual(self.store.count_jobs(), 4)
        self.assertNotIn("linkedin", json.dumps(out).lower() + repr(self.store.recent_events(50)).lower())

    def test_pasting_the_same_results_again_adds_nothing(self):
        engine.discover_text(self.store, Profile(), PASTED, careers=self.careers)
        again = engine.discover_text(self.store, Profile(), PASTED, careers=self.careers)
        self.assertEqual((again["jobs"], again["new"]), (4, 0))
        self.assertEqual(self.store.count_jobs(), 4)

    def test_a_discovered_board_is_still_a_quiet_baseline_on_its_first_watch_scan(self):
        from jobwatch.models import Company
        engine.discover_text(self.store, Profile(), GH_ACME, careers=self.careers)
        self.store.add_company(Company("Acme Corp", "greenhouse", "acmecorp"))
        self.src.boards[("greenhouse", "acmecorp")] = self.found[GH_ACME] + [mk_job(7, "Backend Dev", token="acmecorp")]
        res = engine.run_watch_cycle(self.store, Profile())
        self.assertEqual((res.baselined, res.new), (1, 0))

    def test_failures_are_notes_never_exceptions(self):
        def broken(lead):
            raise RuntimeError("upstream broke")
        out = engine.discover_text(self.store, Profile(), PASTED, resolve=broken, careers=self.careers)
        self.assertEqual(out["jobs"], 1)                                                   # the careers fallback still ran
        self.assertTrue(any("upstream broke" in n for n in out["notes"]))
        with mock.patch.object(discovery, "parse_pasted", side_effect=ValueError("bad")):
            self.assertEqual(engine.discover_text(self.store, Profile(), "x")["jobs"], 0)

    def test_only_off_limits_links_does_nothing(self):
        out = engine.discover_text(self.store, Profile(), "https://www.linkedin.com/jobs/view/1\nhttps://www.naukri.com/job/2",
                                   careers=self.careers)
        self.assertEqual((out["jobs"], self.resolved, self.careers_asked), (0, [], []))
        self.assertIn("2 link(s) to sites jobwatch never fetches were skipped.", out["notes"])


class SettingsTests(DiscoveryBase):
    def test_status_save_and_the_key_never_leaves_the_engine(self):
        st = engine.discovery_status(self.store)
        self.assertEqual((st["enabled"], st["provider"], st["has_key"], st["window"]), (False, "", False, "week"))
        self.assertEqual(st["ats"], list(discovery.DEFAULT_ATS))
        flash = self.enable(window="24h", ats=["greenhouse", "lever", "nosuch"])
        self.assertIn("1 unknown site group(s) ignored", flash)
        st = engine.discovery_status(self.store)
        self.assertEqual((st["enabled"], st["provider"], st["has_key"], st["window"], st["ats"], st["per_day"]),
                         (True, "brave", True, "24h", ["greenhouse", "lever"], engine.DISCOVERY_PER_DAY))
        engine.save_discovery(self.store, enabled=True, brave_api_key="", window="nonsense")
        self.assertTrue(engine.discovery_status(self.store)["has_key"])                     # blank keeps the key
        self.assertEqual(engine.discovery_status(self.store)["window"], "24h")
        self.assertIn("not saved", engine.save_discovery(self.store, enabled=True, brave_api_key="bad key!"))

        def leaky(url, headers, timeout=8):
            raise RuntimeError(f"upstream echoed {headers['X-Subscription-Token']}")
        events = []
        with no_network(), mock.patch.object(discovery.providers, "_default_fetch_json", leaky), \
                self.assertLogs("jobwatch.discovery", "WARNING") as logs:
            out = engine.run_discovery(self.store, Profile(), fetch_json=leaky)
            res = engine.run_market_sweep(self.store, Profile(), on_event=lambda lvl, msg: events.append(msg))
        blob = (json.dumps(out) + repr(logs.output) + repr(engine.discovery_status(self.store))
                + repr(self.store.recent_events(200)) + flash
                + repr(events) + repr(res.asdict()) + repr(self.store.get_setting("last_market"))
                + repr(self.store.get_setting("discovery_last")) + repr(engine.discovery_links(self.store, Profile())))
        self.assertNotIn(KEY, blob)
        self.assertGreater(out["queries"], 0)
        self.assertEqual(engine.discovery_status(self.store)["used_today"], out["queries"] * 2)
        engine.save_discovery(self.store, enabled=False, brave_api_key="-")
        st = engine.discovery_status(self.store)
        self.assertEqual((st["enabled"], st["has_key"], st["provider"]), (False, False, ""))

    def test_links_follow_the_profile_and_stay_on_the_engines(self):
        p = Profile(families=["backend", "ml"], locations=["Bengaluru", "India"], current_title="Software Engineer II")
        links = engine.discovery_links(self.store, p, window="24h", ats=["greenhouse", "lever"], engines=["google", "bing"])
        self.assertEqual(links, engine.discovery_links(self.store, p, window="24h", ats=["greenhouse", "lever"],
                                                       engines=["google", "bing"]))
        self.assertEqual([(x["ats_key"], x["engine"]) for x in links],
                         [("greenhouse", "google"), ("greenhouse", "bing"), ("lever", "google"), ("lever", "bing")])
        self.assertEqual(set(links[0]), {"label", "engine", "ats_key", "window", "url"})
        from urllib.parse import parse_qs, urlparse
        q = parse_qs(urlparse(links[0]["url"]).query)
        self.assertEqual(q["tbs"], ["qdr:d"])
        for phrase in ('"Software Engineer II"', '"backend engineer"', '"machine learning engineer"', '"software engineer"',
                       "Bengaluru", "site:boards.greenhouse.io"):
            self.assertIn(phrase, q["q"][0])
        self.assertTrue(all(urlparse(x["url"]).netloc in ("www.google.com", "www.bing.com") for x in links))
        default = engine.discovery_links(self.store, Profile())
        self.assertEqual(len(default), min(engine.DISCOVERY_MAX_LINKS, len(discovery.DEFAULT_ATS) * len(discovery.ENGINES)))
        self.assertEqual({x["window"] for x in default if x["engine"] == "google"}, {"week"})
        self.assertEqual(engine.discovery_links(self.store, Profile(), window="bogus", engines=["nosuch"])[0]["engine"], "google")


class ScheduledDiscoveryTests(DiscoveryBase):
    def use(self, provider):
        p = mock.patch.object(discovery, "provider_from_settings", return_value=provider)
        p.start()
        self.addCleanup(p.stop)
        return provider

    def test_disabled_or_keyless_discovery_does_nothing(self):
        prov = self.use(FakeProvider([Hit(GH_ACME, "Backend Engineer - Acme Corp")]))
        self.assertEqual(engine.run_discovery(self.store, Profile(), provider=prov)["notes"], ["Discovery is off."])
        engine.save_discovery(self.store, enabled=True)
        self.assertEqual(engine.run_discovery(self.store, Profile(), provider=prov)["queries"], 0)
        with no_network():
            res = engine.run_market_sweep(self.store, Profile())
            engine.run_watch_cycle(self.store, Profile())
        self.assertEqual((prov.queries, res.discovered, self.store.count_jobs()), ([], 0, 0))
        self.assertIsNone(self.store.get_setting("discovery_last"))

    def test_market_sweep_runs_discovery_once_and_auto_applies_what_it_finds(self):
        self.enable()
        prov = self.use(FakeProvider([Hit(GH_VANDELAY, "Backend Developer - Vandelay Industries"),
                                      Hit("https://www.linkedin.com/jobs/view/9", "Backend Engineer - Hooli")]))
        self.src.feed_jobs = [mk_job(9, "Backend Engineer", source="remoteok", token="remoteok", company="Remote Co")]
        with no_network(), mock.patch.object(engine, "_run_discovery", wraps=engine._run_discovery) as run:
            res = engine.run_market_sweep(self.store, self.auto_profile())
            engine.APPLY.wait_idle(10)
        self.assertEqual(run.call_count, 1)
        self.assertEqual(len(prov.queries), engine.DISCOVERY_PER_RUN)
        self.assertEqual({q.window for q in prov.queries}, {"week"})
        self.assertEqual(self.resolved, [GH_VANDELAY])
        self.assertEqual((res.discovered, res.strong, res.baselined, res.errors), (1, 1, 1, 0))
        self.assertIn("1 found by discovery", res.summary())
        self.assertEqual(self.rec.order(), [self.row("vandelay", 404)["id"]])
        last = engine.discovery_status(self.store)
        self.assertEqual((last["last_added"], last["used_today"]), (1, engine.DISCOVERY_PER_RUN))
        self.assertTrue(last["last_run"])
        stored = json.dumps([self.store.get_setting(k) for k in ("discovery_last", "discovery_budget")])
        self.assertNotIn("Backend Developer - Vandelay", stored)                           # hits are never persisted

    def test_budget_exhaustion_leaves_the_sweep_intact(self):
        self.enable()
        prov = self.use(FakeProvider([Hit(GH_ACME, "Backend Engineer - Acme Corp")]))
        self.store.set_setting("discovery_budget", json.dumps({"day": date.today().isoformat(), "used": 60, "blocked": False}))
        self.src.feed_jobs = [mk_job(9, "Backend Engineer", source="remoteok", token="remoteok", company="Remote Co")]
        with no_network():
            res = engine.run_market_sweep(self.store, Profile())
        self.assertEqual((prov.queries, res.discovered, res.errors), ([], 0, 0))
        self.assertTrue(self.store.get_setting("first_sweep_done", False))
        self.assertEqual(self.store.count_jobs(), 1)
        self.assertTrue(any("budget reached" in n for n in engine.discovery_status(self.store)["notes"]))

    def test_provider_blocked_stops_for_the_day_and_leaves_the_sweep_intact(self):
        self.enable()
        prov = self.use(FakeProvider(error=ProviderBlocked("Brave Search API returned 429 (rate or quota limit)")))
        self.src.feed_jobs = [mk_job(9, "Backend Engineer", source="remoteok", token="remoteok", company="Remote Co")]
        with no_network():
            res = engine.run_market_sweep(self.store, Profile())
            again = engine.run_discovery(self.store, Profile(), provider=prov)
        self.assertEqual((len(prov.queries), res.errors, self.store.count_jobs()), (1, 0, 1))
        self.assertEqual((again["blocked"], again["queries"]), (True, 0))
        self.assertTrue(engine.discovery_status(self.store)["notes"])

    def test_a_broken_discovery_never_breaks_the_sweep(self):
        self.enable()
        self.src.feed_jobs = [mk_job(9, "Backend Engineer", source="remoteok", token="remoteok", company="Remote Co")]
        with mock.patch.object(engine, "_run_discovery", side_effect=RuntimeError("boom")):
            res = engine.run_market_sweep(self.store, Profile())
            watch = engine.run_watch_cycle(self.store, Profile())
        self.assertEqual((res.errors, self.store.count_jobs(), watch.errors), (0, 1, 0))
        self.assertTrue(any("discovery failed" in e["message"] for e in self.store.recent_events(50)))

    def test_watch_cycle_sends_at_most_two_24h_queries_an_hour(self):
        self.enable(window="month")
        prov = self.use(FakeProvider([Hit(GH_ACME, "Backend Engineer - Acme Corp")]))
        now = [1_000_000.0]
        with no_network(), mock.patch.object(engine, "clock", lambda: now[0]):
            first = engine.run_watch_cycle(self.store, Profile())
            engine.run_watch_cycle(self.store, Profile())
            self.assertEqual(len(prov.queries), engine.DISCOVERY_WATCH_QUERIES)
            now[0] += engine.DISCOVERY_WATCH_GAP_S + 1
            engine.run_watch_cycle(self.store, Profile())
        self.assertEqual(len(prov.queries), 2 * engine.DISCOVERY_WATCH_QUERIES)
        self.assertEqual({q.window for q in prov.queries}, {"24h"})
        self.assertEqual((first.discovered, first.new, first.strong), (1, 1, 1))


class LeadCareersFallbackTests(DiscoveryBase):
    def test_a_lead_naming_the_company_domain_tries_its_careers_pages(self):
        asked = []

        def careers(company, title, **kw):
            asked.append((company, title, kw.get("domain")))
            return [posting(505, "Backend Engineer", "acmeexample", "Acme Corp", ago(days=1)),
                    Job("greenhouse", "Acme Corp", "acmeexample", "506", "Backend Engineer",
                        url="https://www.linkedin.com/jobs/view/5")]
        with mock.patch.object(discovery, "find_careers_postings", side_effect=careers):
            out = engine.add_leads(self.store, Profile(), "Backend Engineer at acme.example\nBackend Engineer at Globex")
        self.assertEqual(asked, [("acme.example", "Backend Engineer", "acme.example")])   # a plain name is not probed twice
        self.assertEqual([r["status"] for r in out], ["found", "not_found"])
        self.assertEqual([j["title"] for j in out[0]["jobs"]], ["Backend Engineer"])
        self.assertEqual(set(out[0]["jobs"][0]), {"id", "title", "company", "url", "tier", "score", "verdict"})
        self.assertTrue(wait_for(lambda: self.store.count_jobs() == 1, 2))
