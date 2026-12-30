"""Dream companies on local fixture servers (review F5): the verdict of a Greenhouse board link, a careers page that links an
Ashby board, a plain page with JSON-LD and job links, a page that shows nothing until scripts run and a page robots.txt keeps
jobwatch from; then the plain-page reader's scouts: a quiet first read, a conditional GET, and one new role -> one alert."""
from __future__ import annotations

import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock
from urllib.parse import urlsplit

from jobwatch import engine, net, notify
from jobwatch.sources import careers_page as cp

from tests.sources._util import load
from tests.web.helpers import Base

GREENHOUSE = json.dumps(load("greenhouse.json"))
ASHBY = json.dumps(load("ashby.json"))


def _posting(title: str, slug: str, port: int) -> str:
    ld = {"@context": "https://schema.org", "@type": "JobPosting", "title": title, "datePosted": "2026-12-20",
          "description": f"<p>{title}: build services in Go and Postgres. 2+ years.</p>",
          "hiringOrganization": {"@type": "Organization", "name": "Acme Corp"},
          "jobLocation": {"@type": "Place", "address": {"addressLocality": "Bengaluru", "addressCountry": "India"}},
          "url": f"http://127.0.0.1:{port}/careers/jobs/{slug}"}
    return json.dumps(ld)


class Site:
    """The fixture web: /careers is a plain page (job links + one JSON-LD posting, an ETag), /careers/jobs/<slug> the postings,
    /linked links an Ashby board, /spa shows nothing until scripts run, /private is closed by robots.txt. Any https host
    jobwatch asks for is served under /<host>/<path> (the ATS APIs)."""

    def __init__(self):
        self.roles = [("Backend Engineer", "backend-engineer-101"), ("Data Engineer", "data-engineer-102")]
        self.version = 1
        self.hits = []
        site = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                site.hits.append((self.path, self.headers.get("If-None-Match") or ""))
                code, ctype, body, extra = site.answer(self.path, self.headers)
                data = body.encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                for k, v in extra.items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                if code != 304:
                    self.wfile.write(data)

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.srv.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"
        threading.Thread(target=self.srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()

    def page(self) -> str:
        links = "".join(f'<li><a href="/careers/jobs/{slug}">{title}</a></li>' for title, slug in self.roles[1:])
        return ("<html><head><title>Careers | Acme Corp</title>"
                f'<script type="application/ld+json">{_posting(self.roles[0][0], self.roles[0][1], self.port)}</script></head>'
                '<body><nav><a href="/careers">All jobs</a> <a href="/careers/life-at-acme">Life at Acme</a> '
                '<a href="/about">About us</a></nav>'
                f'<h1>Open roles</h1><ul>{links}</ul><a href="https://elsewhere.example/jobs/9">Partner role</a>'
                "<p>" + "We build things. " * 40 + "</p></body></html>")

    def answer(self, path, headers):
        p = urlsplit(path)
        if p.path == "/robots.txt":
            return 200, "text/plain", "User-agent: *\nDisallow: /private\n", {}
        if p.path == "/careers":
            etag = f'"v{self.version}"'
            if headers.get("If-None-Match") == etag:
                return 304, "text/html", "", {"ETag": etag}
            return 200, "text/html; charset=utf-8", self.page(), {"ETag": etag}
        if p.path.startswith("/careers/jobs/"):
            slug = p.path.rsplit("/", 1)[1]
            title = next((t for t, s in self.roles if s == slug), "")
            if not title:
                return 404, "text/html", "gone", {}
            if slug.endswith("-plain"):       # no JSON-LD: the page's h1 and <title> are the logo text, not the role
                return 200, "text/html", ("<html><head><title>Acme Corp | Careers</title></head><body><header><h1>Acme Corp</h1>"
                                          f"</header><main><p>{title}: build payment services in Go. 2+ years.</p></main>"
                                          "</body></html>"), {}
            return 200, "text/html", (f'<html><head><script type="application/ld+json">{_posting(title, slug, self.port)}'
                                      f"</script></head><body><h1>{title}</h1></body></html>"), {}
        if p.path == "/linked":
            return 200, "text/html", ('<html><body><h1>Join Globex</h1><a href="https://jobs.ashbyhq.com/globex">See open '
                                      "roles</a>" + "<p>text</p>" * 50 + "</body></html>"), {}
        if p.path == "/spa":
            return 200, "text/html", ('<html><head><script src="/a.js"></script><script src="/b.js"></script>'
                                      '<script>boot()</script></head><body><div id="root"></div></body></html>'), {}
        if p.path.startswith("/private"):
            return 200, "text/html", self.page(), {}
        if p.path.startswith("/boards-api.greenhouse.io/v1/boards/acme/jobs"):
            return 200, "application/json", GREENHOUSE, {}
        if p.path.startswith("/api.ashbyhq.com/posting-api/job-board/globex"):
            return 200, "application/json", ASHBY, {}
        return 404, "text/html", "not here", {}


class CareersPageTests(Base):
    @classmethod
    def setUpClass(cls):
        cls.site = Site()

    @classmethod
    def tearDownClass(cls):
        cls.site.close()

    def setUp(self):
        super().setUp()
        from jobwatch import sources
        engine.sources = lambda: sources           # the real sources, on the fixture web
        self.site.roles = [("Backend Engineer", "backend-engineer-101"), ("Data Engineer", "data-engineer-102")]
        self.site.version = 1
        self.site.hits.clear()
        cp.clear_robots()
        real = net._via_urllib
        base = self.site.base

        def local(url, *a, **k):
            if url.startswith("https://"):
                p = urlsplit(url)
                url = f"{base}/{p.hostname}{p.path}" + (f"?{p.query}" if p.query else "")
            return real(url, *a, **k)
        for p in (mock.patch.object(net, "_via_urllib", local), mock.patch.object(net, "MIN_SPACING", 0.0),
                  mock.patch.object(net, "_force_curl", lambda: False), mock.patch.object(net, "BACKOFF", 0.0),
                  mock.patch.object(net, "ALLOW_PRIVATE", True)):
            p.start()
            self.addCleanup(p.stop)

    # ------------------------------------------------------------------------------------------- the four verdicts
    def test_greenhouse_board_link(self):
        v = cp.verdict("https://boards.greenhouse.io/acme")
        self.assertEqual(v["kind"], "ats")
        self.assertEqual([(c.ats, c.token, n) for c, n in v["boards"]], [("greenhouse", "acme", 3)])
        self.assertEqual(v["text"], "Greenhouse board found: 3 open roles. Checked every 5 minutes.")

    def test_careers_page_linking_an_ashby_board(self):
        v = cp.verdict(self.site.base + "/linked")
        self.assertEqual(v["kind"], "ats")
        self.assertEqual([(c.ats, c.token, n) for c, n in v["boards"]], [("ashby", "globex", 1)])
        self.assertEqual(v["text"], "Ashby board found: 1 open role. Checked every 5 minutes.")

    def test_plain_page_with_json_ld_and_job_links(self):
        v = cp.verdict(self.site.base + "/careers")
        self.assertEqual(v["kind"], "page")
        self.assertEqual(v["roles"], 2)            # the JSON-LD posting and one job link; nav, about and off-site links are not
        self.assertEqual(v["text"], "Plain page: 2 job links; new links will be reported.")
        self.assertEqual(v["name"], "Acme Corp")
        scan = cp.read(self.site.base + "/careers")
        by_title = {r.title: r for r in scan.roles}
        self.assertEqual(set(by_title), {"Backend Engineer", "Data Engineer"})
        self.assertEqual(by_title["Backend Engineer"].location, "Bengaluru, India")
        self.assertIn("Go and Postgres", by_title["Backend Engineer"].description)
        self.assertIsNone(by_title["Data Engineer"].description)

    def test_script_only_page(self):
        v = cp.verdict(self.site.base + "/spa")
        self.assertEqual(v["kind"], "script_only")
        self.assertEqual(v["text"], "This page shows no jobs until scripts run: paste one job link from it.")

    def test_robots_txt_keeps_jobwatch_away(self):
        v = cp.verdict(self.site.base + "/private/careers")
        self.assertEqual(v["kind"], "robots")
        self.assertNotIn("/private/careers", [h for h, _e in self.site.hits])     # the page itself was never asked for

    def test_off_limits_site_is_never_fetched(self):
        v = cp.verdict("https://www.linkedin.com/company/acme/jobs")
        self.assertEqual(v["kind"], "off_limits")
        self.assertEqual(self.site.hits, [])

    # ------------------------------------------------------------------------------------------- the dream lane
    def test_add_then_scout_quiet_first_read_then_one_new_role_one_alert(self):
        got = engine.add_dream(self.store, self.site.base + "/careers")
        self.assertEqual((got["kind"], got["ok"], got["added"]), ("page", True, ["Acme Corp"]))
        rows = self.store.dream_companies()
        self.assertEqual([(r["ats"], r["page_kind"]) for r in rows], [("careers", "page")])
        token = rows[0]["token"]
        self.assertEqual(token, f"127.0.0.1:{self.site.port}/careers")
        self.assertTrue(self.store.is_dream(source="careers", token=token))
        res = engine.run_dream_scout(self.store, engine.Profile())
        self.assertEqual((res.baselined, res.new), (1, 0))
        self.assertEqual(len(self.store.known_keys("careers", token)), 2)
        self.assertEqual([a for a in notify.alerts_since(0) if a["kind"] == "dream"], [])        # quiet first read
        self.assertEqual(self.store.dream_companies()[0]["open_roles"], 2)
        self.site.hits.clear()
        res = engine.run_dream_scout(self.store, engine.Profile())                   # unchanged page: a 304, nothing new
        self.assertEqual(res.new, 0)
        self.assertEqual(self.site.hits, [("/careers", '"v1"')])
        self.site.roles.append(("Platform Engineer", "platform-engineer-103"))
        self.site.roles.append(("Sales Lead", "sales-lead-104"))
        self.site.version = 2
        self.site.hits.clear()
        before = notify.latest_id()
        res = engine.run_dream_scout(self.store, engine.Profile())
        self.assertEqual(res.new, 2)
        pages = sorted(h for h, _e in self.site.hits)
        self.assertEqual(pages, ["/careers", "/careers/jobs/platform-engineer-103", "/careers/jobs/sales-lead-104"])
        alerts = [a for a in notify.alerts_since(before) if a["kind"] == "dream"]
        self.assertEqual(len(alerts), 1)                         # the engineering role; the sales role is not engineering
        self.assertEqual(alerts[0]["title"], "New role at your dream company: Acme Corp")
        self.assertTrue(alerts[0]["message"].startswith("Platform Engineer (Bengaluru, India)"))
        job = self.store.get_job(alerts[0]["job_id"])
        self.assertIn("Go and Postgres", job["description"])
        self.assertEqual(job["source"], "careers")
        row = self.store.dream_companies()[0]
        self.assertEqual((row["open_roles"], row["new_roles"], row["scout_note"]), (4, 2, ""))
        self.assertTrue(row["last_scout"])

    def test_dream_board_alerts_every_engineering_role_and_market_skips_it(self):
        got = engine.add_dream(self.store, "https://boards.greenhouse.io/acme")
        self.assertEqual((got["kind"], got["ok"]), ("ats", True))
        res = engine.run_dream_scout(self.store, engine.Profile())
        self.assertEqual((res.baselined, res.boards_ok), (1, 1))
        self.assertTrue(self.store.is_dream(source="greenhouse", token="acme"))
        cov = engine.coverage(self.store)
        self.assertEqual(cov["dream_checked_minutes"], 0)

    def test_a_detail_page_without_json_ld_keeps_the_link_title(self):
        engine.add_dream(self.store, self.site.base + "/careers")
        engine.run_dream_scout(self.store, engine.Profile())
        url = self.site.base + "/careers/jobs/backend-payments-105-plain"
        self.site.roles.append(("Backend Payments Engineer", "backend-payments-105-plain"))
        self.assertEqual(cp.detail(url, "Backend Payments Engineer").title, "Backend Payments Engineer")
        self.site.version = 2
        before = notify.latest_id()
        res = engine.run_dream_scout(self.store, engine.Profile())
        self.assertEqual(res.new, 1)
        (alert,) = [a for a in notify.alerts_since(before) if a["kind"] == "dream"]
        job = self.store.get_job(alert["job_id"])
        self.assertEqual(job["title"], "Backend Payments Engineer")
        self.assertIn("build payment services in Go", job["description"])

    def test_script_only_and_name_only_rows_are_kept_but_not_read(self):
        self.assertEqual(engine.add_dream(self.store, self.site.base + "/spa")["kind"], "script_only")
        with mock.patch("jobwatch.sources.detect_counts", return_value=[]):
            got = engine.add_dream(self.store, "Initech")
        self.assertEqual((got["kind"], got["ok"], got["added"]), ("none", False, ["Initech"]))
        kinds = {r["ats"]: (r["page_kind"], r["scout_note"]) for r in self.store.dream_companies()}
        self.assertEqual(kinds["careers"], ("script_only", cp.SCRIPT_NOTE))
        self.assertIn("No public job board found for Initech", kinds["name"][1])
        self.assertTrue(self.store.is_dream(company="initech"))
        self.site.hits.clear()
        res = engine.run_dream_scout(self.store, engine.Profile())
        self.assertEqual((res.companies, self.site.hits), (0, []))


LIST_LINK = "https://acme.listhost.example/careerpage/4d75"


class Host:
    """One local web host: `pages` maps a path to (status, body); every request is kept in `hits`."""

    def __init__(self, pages):
        self.pages, self.hits = pages, []
        host = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                host.hits.append(self.path)
                code, body = host.pages.get(urlsplit(self.path).path, (404, "not here"))
                data = body.encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "text/plain" if self.path == "/robots.txt" else "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"
        threading.Thread(target=self.srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


def _cards_page() -> str:
    """A careers home whose job cards carry no links (placeholder text) and whose Jobs link goes to a list on another host."""
    cards = "".join(f'<div class="job-card"><h6>{t}</h6><div class="location">Location : <strong>Bengaluru, Karnat...</strong>'
                    "</div></div>" for t in ("Senior Software Engin...", "Backend Developer", "Tech Lead - Software Dev..."))
    return ("<html><head><title>Acme Careers - Grow With Us Every Day</title></head><body><nav>"
            '<a href="aboutus">About Acme</a><a href="lifeatacme">Life At Acme</a>'
            f'<a href="{LIST_LINK}">Jobs</a><a href="jobslist">Jobs</a></nav>'
            "<h1><span>Find </span>your next role here</h1>"
            f'<section id="current_openings"><h2>Current Openings</h2>{cards}</section>'
            "<p>" + "We build things together. " * 30 + "</p></body></html>")


class OffSiteListTests(Base):
    """A pasted careers page whose job list is on another host: that host's robots.txt decides, and nothing past it is read."""

    def setUp(self):
        super().setUp()
        from jobwatch import sources
        engine.sources = lambda: sources
        cp.clear_robots()
        self.page = Host({"/robots.txt": (200, "User-agent: *\nAllow: /\n"), "/": (200, _cards_page())})
        self.lst = Host({"/robots.txt": (200, "User-agent: *\nDisallow: /\n\nUser-agent: Googlebot\nAllow: /careerpage/\n"),
                         "/careerpage/4d75": (200, "<html><body><a href='/job/1'>Backend Engineer</a></body></html>")})
        self.addCleanup(self.page.close)
        self.addCleanup(self.lst.close)
        real = net._via_urllib
        hosts = {"careers.acme.example": self.page.base, "acme.listhost.example": self.lst.base}

        def local(url, data, timeout, headers, meta=None):
            p = urlsplit(url)
            mapped = hosts.get(p.hostname or "", f"{self.page.base}/{p.hostname}") + p.path + (f"?{p.query}" if p.query else "")
            out = real(mapped, data, timeout, headers, meta)
            if meta is not None:
                meta["url"] = url
            return out
        for p in (mock.patch.object(net, "_via_urllib", local), mock.patch.object(net, "MIN_SPACING", 0.0),
                  mock.patch.object(net, "_force_curl", lambda: False), mock.patch.object(net, "BACKOFF", 0.0),
                  mock.patch.object(net, "ALLOW_PRIVATE", True)):
            p.start()
            self.addCleanup(p.stop)

    def test_cards_without_links_never_become_roles(self):
        scan = cp.read("https://careers.acme.example/")
        self.assertEqual((scan.status, scan.roles), ("ok", []))
        self.assertEqual(scan.company, "Acme")

    def test_a_job_list_on_a_host_whose_robots_txt_says_no_is_named_never_read(self):
        v = cp.verdict("https://careers.acme.example/")
        self.assertEqual((v["kind"], v["name"], v["list_url"]), ("robots", "Acme", LIST_LINK))
        self.assertEqual(v["text"], "Acme's job list is on another site that asks tools like jobwatch not to read it. "
                                    f"jobwatch will not read it; open it yourself: {LIST_LINK}")
        self.assertEqual(self.lst.hits, ["/robots.txt"])
        got = engine.add_dream(self.store, "https://careers.acme.example/")
        self.assertEqual((got["kind"], got["ok"], got["added"]), ("robots", False, ["Acme"]))
        (row,) = self.store.dream_companies()
        self.assertIn(LIST_LINK, row["scout_note"])
        engine.run_dream_scout(self.store, engine.Profile())
        self.assertEqual([h for h in self.lst.hits if h != "/robots.txt"], [])

    def test_a_job_list_host_that_allows_reading_is_not_called_off_limits(self):
        self.lst.pages["/robots.txt"] = (200, "User-agent: *\nAllow: /\n")
        v = cp.verdict("https://careers.acme.example/")
        self.assertNotEqual(v["kind"], "robots")
        self.assertEqual(self.lst.hits, ["/robots.txt"])


class PureReaderTests(unittest.TestCase):
    def test_company_name_prefers_typed_then_json_ld_then_site_name_then_host(self):
        marketing = ("<html><head><title>Acme Careers - Grow With Us Every Day</title></head><body><h1>Grow With Us Every Day"
                     "</h1></body></html>")
        org = '<script type="application/ld+json">{"@type": "Organization", "name": "Globex"}</script>'
        site = '<meta property="og:site_name" content="Initech">'
        posting = [cp.Role(url="https://acmecareers.com/jobs/1", title="Backend Engineer", company="Acme Corp")]
        self.assertEqual(cp.company_name(org + marketing, "https://www.acmecareers.com", typed="Firm 1"), "Firm 1")
        self.assertEqual(cp.company_name(org + site + marketing, "https://www.acmecareers.com", posting), "Acme Corp")
        self.assertEqual(cp.company_name(site + org + marketing, "https://www.acmecareers.com"), "Globex")
        self.assertEqual(cp.company_name(site + marketing, "https://www.acmecareers.com"), "Initech")
        for url, name in (("https://www.acmecareers.com/index", "Acme"), ("https://careers.acme.com/", "Acme"),
                          ("https://jobs.globex.io/open", "Globex"), ("https://acme-careers.co.uk/", "Acme"),
                          ("https://careers-globex.com/", "Globex"), ("https://globexjobs.com", "Globex"),
                          ("https://www.initech.com/careers", "Initech")):
            self.assertEqual(cp.company_name(marketing, url), name, url)
        self.assertEqual(cp.company_name('<meta property="og:site_name" content="Acme Careers">', "https://x.example"), "Acme")


    def test_page_key_is_stable(self):
        self.assertEqual(cp.page_key("https://www.Example.com/careers/"), "example.com/careers")
        self.assertEqual(cp.page_key("https://jobs.example.com/open?team=eng"), "jobs.example.com/open?team=eng")
        self.assertEqual(cp.job_id("https://example.com/jobs/1/"), cp.job_id("https://EXAMPLE.com/jobs/1"))

    def test_job_links_keep_same_site_job_paths_with_title_text(self):
        html = ('<a href="/jobs/123">Senior Backend Engineer</a><a href="https://jobs.example.com/careers/9-sre">Site '
                'Reliability Engineer</a><a href="/careers">Careers</a><a href="/jobs/">See all jobs</a>'
                '<a href="/careers/benefits">Benefits</a><a href="/blog/hiring">How we hire engineers</a>'
                '<a href="https://other.example/jobs/5">Elsewhere Engineer</a><a href="/jobs/124#apply">Apply</a>'
                '<a href="mailto:jobs@example.com">Email us</a>')
        got = [(r.url, r.title) for r in cp.job_links(html, "https://www.example.com/careers")]
        self.assertEqual(got, [("https://www.example.com/jobs/123", "Senior Backend Engineer"),
                               ("https://jobs.example.com/careers/9-sre", "Site Reliability Engineer")])

    def test_json_ld_graph_and_list_forms(self):
        html = ('<script type="application/ld+json">{"@graph": [{"@type": "Organization", "name": "Globex"}, '
                '{"@type": ["JobPosting"], "title": "ML Engineer", "identifier": {"value": "77"}, '
                '"jobLocationType": "TELECOMMUTE"}]}</script>')
        (r,) = cp.ld_postings(html, "https://example.com/careers")
        self.assertEqual((r.title, r.location, r.url), ("ML Engineer", "Remote", "https://example.com/careers#job-77"))


if __name__ == "__main__":
    unittest.main()
