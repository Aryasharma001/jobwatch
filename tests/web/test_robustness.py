"""Whole-app robustness on the mock-data preview (full, empty, fresh), through the real server:

* every GET route answers 200 (204 for the favicon) or a local redirect, in every scenario;
* every response carries the exact CSP header; no body has a style= attribute or inline <script> code;
* every same-origin link on every page resolves (href/src targets are fetched; POST form actions must match a POST route);
* HEAD runs the GET route without a body (and never opens the event stream);
* ETag/304 for /static/app.css, plain and gzip;
* the error pages (404, CSRF 403, 500 with a broken store) render in the Ledger shell.
"""
from __future__ import annotations

import re
import socket
import unittest
from html.parser import HTMLParser
from typing import Dict, List, Set, Tuple
from unittest import mock
from urllib.parse import urlencode, urlsplit

from jobwatch.web.server import CSP

from tests.web.helpers import WebBase
from tests.web.netutil import fetch
from tests.web.test_preview import Preview
from tests.web.ui.lint import assert_clean_page

SCENARIOS = ("full", "empty", "fresh")
STREAMS = {"/api/events"}                     # Server-Sent Events: covered by test_events, never fetched by the crawl
NOT_CRAWLED = {"/_design"}                    # dev gallery: its sample rows link to fictional job ids
OK = (200, 204, 302, 303)


class _Links(HTMLParser):
    """Same-document targets: (kind, url) with kind "get" (a/link/script/img/use and GET forms) or "post" (POST forms)."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.found: List[Tuple[str, str]] = []
        self.inline_scripts = 0
        self._in_script = False

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "form":
            kind = "post" if (a.get("method") or "get").lower() == "post" else "get"
            if a.get("method", "").lower() != "dialog":
                self.found.append((kind, a.get("action") or ""))
        for key in ("href", "src"):
            if a.get(key) and tag != "form":
                self.found.append(("get", a[key]))
        if tag == "script":
            self._in_script = "src" not in a

    def handle_endtag(self, tag):
        if tag == "script":
            self._in_script = False

    def handle_data(self, data):
        if self._in_script and data.strip():
            self.inline_scripts += 1


def local_target(url: str, base: str) -> str:
    """The path (+query) to fetch for a same-origin url, or "" for external, fragment-only, mailto/tel/data/javascript links."""
    url = (url or "").strip()
    if not url:
        return base
    if url.startswith("#") or re.match(r"^(mailto|tel|data|javascript):", url, re.I):
        return ""
    parts = urlsplit(url)
    if parts.scheme or parts.netloc:
        return ""
    path = parts.path or urlsplit(base).path
    if path.startswith("/static/"):
        return path                                # query variants (?v=hash) are the same file
    return path + ("?" + parts.query if parts.query else "")


def get_routes(app, job_id) -> List[str]:
    """Every GET route of the router as a concrete path; regex routes get a sample value (an unknown regex fails the test)."""
    out = []
    for method, pattern, _fn in app.router.routes():
        if method != "GET":
            continue
        if isinstance(pattern, str):
            out.append(pattern)
        elif pattern.pattern == r"/job/(\d+)":
            if job_id is not None:
                out.append("/job/%d" % job_id)
        elif pattern.pattern == r"/applications/(\d+)/proof":
            if job_id is not None:
                out.append("/applications/%d/proof" % job_id)          # 404 until the job has a proof record
        elif pattern.pattern == r"/applications/(\d+)/proof\.jpg":
            if job_id is not None:
                out.append("/applications/%d/proof.jpg" % job_id)      # 404 until it has a kept screenshot
        elif pattern.pattern == r"/static/(.*)":
            out += ["/static/app.css", "/static/js/main.js", "/static/js/theme-boot.js", "/static/icons.svg"]
        else:
            raise AssertionError("no sample path for the GET route %r: add one here" % pattern.pattern)
    return [p for p in dict.fromkeys(out) if p not in STREAMS]


def post_routed(app, path: str) -> bool:
    for method, pattern, _fn in app.router.routes():
        if method == "POST" and (pattern == path if isinstance(pattern, str) else pattern.fullmatch(path)):
            return True
    return False


class Crawl(unittest.TestCase):
    """One crawl per scenario (setUpClass); the tests below assert on what it collected."""

    results: Dict[str, Dict[str, Tuple[int, dict, str]]] = {}
    routes: Dict[str, List[str]] = {}
    links: Dict[str, Dict[str, Set[str]]] = {}          # scenario -> target -> pages linking to it
    posts: Dict[str, Dict[str, bool]] = {}
    inline: Dict[str, List[str]] = {}
    head: Dict[str, Dict[str, Tuple[int, dict, bytes]]] = {}

    @classmethod
    def setUpClass(cls):
        with mock.patch.dict("os.environ", {"JOBWATCH_DEV": "1"}):
            for sc in SCENARIOS:
                with Preview(sc) as p:
                    cls._crawl(sc, p)

    @classmethod
    def _crawl(cls, sc: str, p: Preview) -> None:
        jobs = p.store.list_jobs(limit=1)
        routes = get_routes(p.app, jobs[0]["id"] if jobs else None)
        res: Dict[str, Tuple[int, dict, str]] = {}
        links: Dict[str, Set[str]] = {}
        posts: Dict[str, bool] = {}
        inline: List[str] = []

        def visit(path: str) -> None:
            if path not in res:
                res[path] = p.get(path)
        for path in routes:
            visit(path)
            s, h, body = res[path]
            if s in (302, 303):
                links.setdefault(local_target(h.get("location", ""), path) or "EXTERNAL " + h.get("location", ""), set()).add(path)
            if s != 200 or not h.get("content-type", "").startswith("text/html"):
                continue
            parser = _Links()
            parser.feed(body)
            if parser.inline_scripts:
                inline.append(path)
            if path in NOT_CRAWLED:
                continue
            for kind, url in parser.found:
                target = local_target(url, path)
                if not target:
                    continue
                if kind == "post":
                    posts[urlsplit(target).path] = post_routed(p.app, urlsplit(target).path)
                else:
                    links.setdefault(target, set()).add(path)
        for target in links:
            if not target.startswith("EXTERNAL "):
                visit(target)
        head = {path: fetch(p.port, path, method="HEAD") for path in routes + ["/api/events"]}
        cls.results[sc], cls.routes[sc], cls.links[sc], cls.posts[sc], cls.inline[sc], cls.head[sc] = \
            res, routes, links, posts, inline, head

    def test_every_get_route_answers_in_every_scenario(self):
        for sc in SCENARIOS:
            self.assertGreaterEqual(len(self.routes[sc]), 15, sc)
            for path in self.routes[sc]:
                with self.subTest(scenario=sc, path=path):
                    s, h, body = self.results[sc][path]
                    self.assertIn(s, OK + ((404,) if path.endswith("/proof.jpg") else ()))   # an image with no file: 404
                    if path == "/favicon.ico":
                        self.assertEqual(s, 204)
                    if s in (302, 303):
                        self.assertTrue(h.get("location", "").startswith("/"), h.get("location"))
                    self.assertNotIn("Something went wrong", body)

    def test_fresh_redirects_and_job_pages_exist_where_there_are_jobs(self):
        self.assertEqual(self.results["fresh"]["/"][0], 303)
        self.assertTrue(any(r.startswith("/job/") for r in self.routes["full"]))

    def test_every_response_carries_the_exact_csp(self):
        for sc in SCENARIOS:
            for path, (s, h, _b) in self.results[sc].items():
                with self.subTest(scenario=sc, path=path):
                    self.assertEqual(h.get("content-security-policy"), CSP)
                    self.assertEqual((h.get("x-content-type-options"), h.get("x-frame-options")), ("nosniff", "DENY"))

    def test_no_style_attribute_or_inline_script_anywhere(self):
        for sc in SCENARIOS:
            self.assertEqual(self.inline[sc], [], sc)
            for path, (_s, h, body) in self.results[sc].items():
                with self.subTest(scenario=sc, path=path):
                    self.assertNotIn("style=", body)
                    if not h.get("content-type", "").startswith("text/html"):
                        continue                    # JSON/CSV carry stored text verbatim; only HTML is parsed as markup
                    self.assertIsNone(re.search(r"<script(?![^>]*\ssrc=)[^>]*>", body), "a <script> without src")

    def test_every_internal_link_resolves(self):
        for sc in SCENARIOS:
            self.assertGreater(len(self.links[sc]), {"full": 20, "empty": 12}.get(sc, 5), sc)
            for target, sources in sorted(self.links[sc].items()):
                with self.subTest(scenario=sc, target=target, linked_from=sorted(sources)[:3]):
                    self.assertFalse(target.startswith("EXTERNAL "), "a redirect left the app")
                    self.assertNotIn(self.results[sc][target][0], (404, 500))

    def test_every_post_form_targets_a_post_route(self):
        for sc in SCENARIOS:
            self.assertTrue(self.posts[sc], sc)
            for action, routed in sorted(self.posts[sc].items()):
                with self.subTest(scenario=sc, action=action):
                    self.assertTrue(routed)

    def test_head_runs_the_get_route_without_a_body(self):
        for sc in SCENARIOS:
            for path, (s, h, body) in self.head[sc].items():
                with self.subTest(scenario=sc, path=path):
                    if path in STREAMS:
                        self.assertEqual((s, body), (200, b""))      # answered, stream never opened (the fetch returned)
                        continue
                    self.assertEqual(s, self.results[sc][path][0])
                    self.assertEqual(body, b"")
                    self.assertEqual(h.get("content-security-policy"), CSP)
            css = self.head[sc]["/static/app.css"][1]
            self.assertEqual(int(css["content-length"]), len(self.results[sc]["/static/app.css"][2].encode("utf-8")))


class StaticCaching(WebBase):
    def test_app_css_etag_and_304_through_the_real_server(self):
        s, h, body = fetch(self.port, "/static/app.css")
        self.assertEqual((s, h["content-type"]), (200, "text/css; charset=utf-8"))
        self.assertTrue(body)
        etag = h["etag"]
        s2, h2, body2 = fetch(self.port, "/static/app.css", {"If-None-Match": etag})
        self.assertEqual((s2, body2, h2["etag"]), (304, b"", etag))
        self.assertEqual(h2["content-security-policy"], CSP)
        self.assertEqual(fetch(self.port, "/static/app.css", {"If-None-Match": '"stale"'})[0], 200)
        sg, hg, gz = fetch(self.port, "/static/app.css", {"Accept-Encoding": "gzip"})
        self.assertEqual((sg, hg.get("content-encoding")), (200, "gzip"))
        self.assertEqual(fetch(self.port, "/static/app.css", {"Accept-Encoding": "gzip", "If-None-Match": hg["etag"]})[0], 304)
        url = self.app._ctx().asset("app.css")                       # the fingerprinted URL hits the same file
        self.assertEqual(fetch(self.port, url, {"If-None-Match": etag})[0], 304)


class ErrorPages(WebBase):
    def test_404_is_a_ledger_page(self):
        s, h, body = self.get("/definitely-not-here")
        self.assertEqual(s, 404)
        assert_clean_page(body)
        self.assertIn("Error 404", body)
        self.assertIn("That page does not exist.", body)
        self.assertIn('href="/"', body)
        self.assertIn("/static/js/main.js", body)
        self.assertIn('class="rail"', body)

    def test_csrf_403_is_a_ledger_page_and_host_origin_403s_stay_plain(self):
        s, h, body = self.post("/settings", token=False)
        self.assertEqual(s, 403)
        assert_clean_page(body)
        self.assertIn("This form has expired or did not come from jobwatch. Reload the page and try again.", body)
        self.assertEqual(h["Cache-Control"], "no-store")
        s, h, body = fetch(self.port, "/", host="evil.example.com")
        self.assertEqual((s, h["content-type"], body), (403, "text/plain", b"Forbidden host"))
        s, h, body = fetch(self.port, "/settings", {"Origin": "http://evil.example.com", "Content-Type": "application/x-www-form-urlencoded"},
                           method="POST", body=urlencode({"csrf": self.app.token}).encode())
        self.assertEqual((s, h["content-type"], body), (403, "text/plain", b"Forbidden origin"))

    def test_500_renders_without_the_store(self):
        broken = RuntimeError("store-is-gone")
        with mock.patch.object(self.app, "handle", side_effect=broken), \
                mock.patch.object(self.store, "log_event", side_effect=broken), \
                mock.patch.object(self.store, "stats", side_effect=broken):
            s, h, body = self.get("/")
        self.assertEqual(s, 500)
        assert_clean_page(body)
        self.assertIn("Error 500", body)
        self.assertIn("Something went wrong on our side. The details are in Settings, Recent events.", body)
        self.assertNotIn("store-is-gone", body)
        self.assertEqual(h["Content-Security-Policy"], CSP)

    def test_message_page_from_a_bare_ctx(self):
        from jobwatch.web.ui.context import Ctx
        from jobwatch.web.views import errors
        body = errors.message_page(Ctx(), "Saved", "Your settings are saved.", back_href="/settings", back_label="Back to settings")
        assert_clean_page(body)
        self.assertIn('href="/settings"', body)
        self.assertIn("<title>Saved - jobwatch</title>", body)

    def test_head_on_the_event_stream_does_not_hang(self):
        c = socket.create_connection(("127.0.0.1", self.port), timeout=5)
        try:
            c.sendall(("HEAD /api/events HTTP/1.1\r\nHost: 127.0.0.1:%d\r\n\r\n" % self.port).encode())
            data = c.recv(4096)
        finally:
            c.close()
        self.assertTrue(data.startswith(b"HTTP/1.0 200") or data.startswith(b"HTTP/1.1 200"), data[:40])
        self.assertIn(b"text/event-stream", data)


if __name__ == "__main__":
    unittest.main()
