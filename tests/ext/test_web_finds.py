"""Send this page: links to one posting on a site jobwatch never reads become jobs built from the result's own text (engine.
add_web_finds), never fetched; employer pages go through the lead path (a YC-style job page with JSON-LD arrives with its
description). Network: net's request choke point fails the test when called."""
from __future__ import annotations

import json
import socket
from unittest import mock

import jobwatch.sources as real_sources
from jobwatch import engine, net
from jobwatch.ext import outcome
from jobwatch.models import Profile
from jobwatch.sources import careers_page, robots, web_finds

from tests.ext.base import ExtBase
from tests.web.helpers import Base, mk_job

LINKEDIN = "https://in.linkedin.com/jobs/view/backend-engineer-at-acme-corp-4100000001"
NAUKRI = "https://www.naukri.com/job-listings-backend-developer-globex-pune-3-to-5-years-101224000001"
FINDS = {
    LINKEDIN: ("Acme Corp hiring Backend Engineer in Bengaluru, Karnataka, India | LinkedIn",
               "SNIPPET-LI Payment systems in Go."),
    NAUKRI: ("Backend Developer - Globex - 3 to 5 years - Pune - Naukri.com", "SNIPPET-NK Node.js and Postgres."),
    "https://www.linkedin.com/jobs/view/sales-manager-at-initech-4100000002":
        ("Initech hiring Sales Manager in Pune | LinkedIn", ""),
}
SKIPPED = ["https://www.linkedin.com/jobs/search/?keywords=backend", "https://www.linkedin.com/in/test-user",
           "https://www.naukri.com/backend-developer-jobs-in-pune", "https://lnkd.in/abcd"]
YC = "https://www.ycombinator.com/companies/acme-corp/jobs/Ab12Cd3-backend-engineer"
YC_PAGE = """<!doctype html><html><head><title>Backend Engineer at Acme Corp | Y Combinator</title>
<script type="application/ld+json">{"@context": "https://schema.org", "@type": "JobPosting", "title": "Backend Engineer",
"datePosted": "2026-12-20", "description": "&lt;p&gt;Build the payments API in Go and Postgres. 3+ years.&lt;/p&gt;",
"hiringOrganization": {"@type": "Organization", "name": "Acme Corp"}, "jobLocation": {"@type": "Place", "address":
{"@type": "PostalAddress", "addressLocality": "Bengaluru", "addressCountry": "India"}}}</script></head>
<body><h1>Backend Engineer</h1><p>Acme Corp (W24)</p></body></html>"""


def finds():
    return [web_finds.to_job(u, t, s) for u, (t, s) in FINDS.items()]


class Offline:
    """No request can leave: net's choke point and the target check fail the test, and so does any new socket."""

    def __enter__(self):
        boom = AssertionError("a request was made")
        self.patches = [mock.patch.object(net, "_request", side_effect=boom),
                        mock.patch.object(net, "_check_target", side_effect=boom),
                        mock.patch.object(socket, "getaddrinfo", side_effect=boom)]
        self.mocks = [p.start() for p in self.patches]
        return self

    def __exit__(self, *exc):
        for p in self.patches:
            p.stop()
        assert not any(m.called for m in self.mocks), "a request was attempted"


class EngineWebFinds(Base):
    def test_stored_and_scored_like_any_job_and_never_fetched(self):
        with Offline():
            got = engine.add_web_finds(self.store, Profile(), finds())
        self.assertEqual([(r["new"], r["site"]) for r in got], [(True, "LinkedIn"), (True, "Naukri"), (True, "LinkedIn")])
        rows = [self.store.get_job(r["id"]) for r in got]
        self.assertEqual([(x["source"], x["token"], x["title"], x["company"], x["location"]) for x in rows], [
            ("web", "linkedin", "Backend Engineer", "Acme Corp", "Bengaluru, Karnataka, India"),
            ("web", "naukri", "Backend Developer", "Globex", "Pune"),
            ("web", "linkedin", "Sales Manager", "Initech", "Pune")])
        self.assertEqual([x["tier"] for x in rows], ["strong", "strong", "excluded"], "scored by matching (title and place)")
        self.assertEqual(rows[0]["url"], LINKEDIN)
        self.assertTrue(all(x["description"] is None for x in rows))
        self.assertEqual(self.src.desc_calls, [], "no description is asked for")
        self.assertNotIn("SNIPPET", json.dumps(rows, default=str))

    def test_deduped_by_link_and_against_stored_jobs_without_changing_them(self):
        stored = self.add_job(1, "Backend Engineer", company="Acme Corp", location="Bengaluru, Karnataka, India")
        before = self.store.get_job(stored)
        again = web_finds.to_job("https://www.linkedin.com/jobs/view/4100000001", "Backend Engineer at Acme Corp")
        with Offline():
            got = engine.add_web_finds(self.store, Profile(), finds()[:2] + [again])
            twice = engine.add_web_finds(self.store, Profile(), finds()[:2])
        self.assertEqual(got[0], {"id": stored, "new": False, "site": "LinkedIn"}, "the same opening on its own board")
        self.assertEqual(len(got), 2, "two links to one LinkedIn posting are one job")
        self.assertEqual(self.store.get_job(stored)["url"], before["url"])
        self.assertEqual(self.store.get_job(stored)["source"], "greenhouse")
        self.assertEqual([(r["id"], r["new"]) for r in twice], [(stored, False), (got[1]["id"], False)])

    def test_the_network_layer_and_the_readers_still_refuse_them(self):
        for job in finds():
            with self.assertRaises(net.HttpError) as e:
                net._check_target(job.url, "target")
            self.assertEqual(e.exception.status, net.BLOCKED)
            with Offline():
                self.assertEqual(real_sources.resolve_lead(job.url), [])
                self.assertIsNone(careers_page.detail(job.url))
                self.assertEqual(real_sources.get_description(job), "")


class HarvestWebFinds(ExtBase):
    def setUp(self):
        super().setUp()
        self.pair()
        robots.clear()
        self.addCleanup(robots.clear)

        def fake(store, profile, blob):
            ids = []
            for i, line in enumerate(blob.splitlines()):
                key = "greenhouse:acme:%d" % (500 + i)
                ids.append(self.store.job_id_for_key(key) or self.add_job(500 + i, "Platform Engineer", company="Initech"))
            return [{"lead": line, "status": "found", "jobs": [{"id": i}]} for line, i in zip(blob.splitlines(), ids)]
        self.st.add_leads = fake

    def harvest(self, hits):
        return self.ext("POST", "/api/ext/harvest", {"engine": "google", "query": "backend engineer", "hits": hits})

    def test_never_read_sites_become_jobs_and_the_answer_says_where(self):
        hits = ([{"url": "https://job-boards.greenhouse.io/initech/jobs/1", "title": "Platform Engineer", "snippet": ""}]
                + [{"url": u, "title": t, "snippet": s} for u, (t, s) in list(FINDS.items())[:2]]
                + [{"url": u, "title": "Backend Engineer at Acme Corp", "snippet": ""} for u in SKIPPED])
        with mock.patch.object(net, "_request", side_effect=AssertionError("a request was made")) as req:
            s, _h, b = self.harvest(hits)
            with mock.patch.object(outcome, "_now", return_value="2999-01-01T00:00:00"):
                s2, _h, b2 = self.harvest(hits)
        self.assertFalse(req.called)
        self.assertEqual(s, 200, b)
        self.assertEqual({k: b[k] for k in ("added", "jobs", "pages", "web", "known", "skipped", "sites")},
                         {"added": 3, "jobs": 3, "pages": 1, "web": 2, "known": 0, "skipped": 4, "sites": ["LinkedIn", "Naukri"]})
        self.assertEqual(b["message"], "Added 3 jobs: 1 from careers pages, 2 found on LinkedIn and Naukri (open them there). "
                                       "Skipped 4 links that did not lead to a job.")
        self.assertEqual(s2, 200)
        self.assertEqual(b2["message"], "No new jobs. 3 were already in jobwatch. Skipped 4 links that did not lead to a job.")
        web = self.store.list_jobs(source="web")
        self.assertEqual(sorted(j["url"] for j in web), sorted([LINKEDIN, NAUKRI]))
        stored = json.dumps([self.store.get_job(j["id"]) for j in web] + self.store.recent_events(500), default=str)
        self.assertNotIn("SNIPPET", stored)

    def test_one_web_find_is_one_job_in_the_answer(self):
        s, _h, b = self.harvest([{"url": LINKEDIN, "title": FINDS[LINKEDIN][0], "snippet": ""}])
        self.assertEqual((s, b["message"]), (200, "Added 1 job found on LinkedIn (open it there)."))

    def test_a_yc_job_page_is_read_through_the_lead_path_with_its_description(self):
        self.st.add_leads = None
        urls = []

        def http_get(url, **kw):
            urls.append(url)
            return "User-agent: *\nDisallow: /admin\n" if url.endswith("/robots.txt") else YC_PAGE
        # restored before tearDown, which puts back the real engine.sources (a cleanup would run after it and undo that)
        with mock.patch.object(engine, "sources", lambda: real_sources), \
                mock.patch.object(net, "http_get", side_effect=http_get), \
                mock.patch.object(net, "get_json", side_effect=AssertionError("no JSON request expected")):
            s, _h, b = self.harvest([{"url": YC, "title": "Backend Engineer at Acme Corp | Y Combinator", "snippet": ""}])
        self.assertEqual(urls, ["https://www.ycombinator.com/robots.txt", YC], "robots.txt first, then the one page")
        self.assertEqual((s, b["message"]), (200, "Added 1 job from careers pages."))
        row = self.store.list_jobs(source="careers")[0]
        self.assertEqual((row["title"], row["company"], row["location"], row["url"]),
                         ("Backend Engineer", "Acme Corp", "Bengaluru, India", YC))
        self.assertIn("payments API in Go", self.store.get_job(row["id"])["description"])


if __name__ == "__main__":
    import unittest
    unittest.main()
