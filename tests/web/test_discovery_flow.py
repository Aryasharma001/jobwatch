"""Discovery through the engine with fakes only: pasted search results -> employer ATS postings -> stored, scored, alerted and
auto-applied newest first; search links and settings need no key; sweeps never search by themselves. No network, no browser.
Fictional companies only."""
from __future__ import annotations

import contextlib
import json
import socket
from datetime import date
from unittest import mock

from jobwatch import discovery, engine, net
from jobwatch.db import Store
from jobwatch.models import Company, Job, Profile

from tests.web.helpers import mk_job
from tests.web.test_applyqueue import QueueBase, ago, wait_for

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

    def row(self, token, jid):
        return self.store.get_job(self.store.job_id_for_key(f"greenhouse:{token}:{jid}"))


class PastedResultsTests(DiscoveryBase):
    def test_pasted_results_are_stored_scored_and_strong_ones_auto_applied_newest_first(self):
        with no_network():
            out = engine.discover_text(self.store, self.auto_profile(scope="strong"), PASTED, careers=self.careers)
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
    def test_status_and_save_need_no_key(self):
        st = engine.discovery_status(self.store)
        self.assertEqual(st, {"window": "week", "ats": list(discovery.DEFAULT_ATS)})
        flash = engine.save_discovery(self.store, window="24h", ats=["greenhouse", "lever", "nosuch"])
        self.assertIn("1 unknown site group(s) ignored", flash)
        self.assertEqual(engine.discovery_status(self.store), {"window": "24h", "ats": ["greenhouse", "lever"]})
        self.assertIn("Unknown time window ignored", engine.save_discovery(self.store, window="nonsense"))
        self.assertEqual(engine.discovery_status(self.store)["window"], "24h")
        with self.assertRaises(TypeError):
            engine.save_discovery(self.store, enabled=True, brave_api_key="x", window="24h")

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


class NoScheduledSearchTests(DiscoveryBase):
    def test_sweeps_and_watch_cycles_never_search_by_themselves(self):
        self.store.add_company(Company("Acme Corp", "greenhouse", "acme"))
        with no_network(), mock.patch.object(discovery, "build_queries", side_effect=AssertionError("searched")), \
                mock.patch.object(discovery, "discover", side_effect=AssertionError("searched")):
            sweep = engine.run_market_sweep(self.store, Profile())
            watch = engine.run_watch_cycle(self.store, Profile())
        self.assertEqual((sweep.discovered, watch.discovered), (0, 0))
        self.assertFalse([e for e in self.store.recent_events(200) if "discovery" in str(e).lower()])

    def test_retired_key_settings_are_deleted_when_the_store_opens(self):
        for k in ("brave_api_key", "adzuna_app_id", "adzuna_app_key", "discovery_enabled", "discovery_budget"):
            self.store.set_setting(k, "old-value")
        self.store.set_setting("discovery_window", "24h")
        path = self.store.path
        self.store.close()
        reopened = Store(path)
        self.addCleanup(reopened.close)
        for k in ("brave_api_key", "adzuna_app_id", "adzuna_app_key", "discovery_enabled", "discovery_budget"):
            self.assertIsNone(reopened.get_setting(k), k)
        self.assertEqual(reopened.get_setting("discovery_window"), "24h")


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
