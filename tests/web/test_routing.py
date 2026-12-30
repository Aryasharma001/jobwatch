"""Router, request/response plumbing, security headers and parity of the declarative routing with the old if-chain."""
from __future__ import annotations

import re
import socket
import threading
import unittest
import urllib.request
from html.parser import HTMLParser
from types import SimpleNamespace
from unittest import mock

from jobwatch.web import app as webapp
from jobwatch.web import server
from jobwatch.web.routing import Req, Resp, Route, Router, json_resp, redirect, safe_next, split_list, to_float
from jobwatch.web.ui.context import Ctx

from tests.web.helpers import HOSTILE, WebBase
from tests.web.netutil import fetch

CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; object-src 'none'; "
       "base-uri 'none'; form-action 'self'; frame-ancestors 'none'")


def req(method="GET", path="/"):
    return Req(method, path, {}, {}, {})


class RouterUnit(unittest.TestCase):
    def test_exact_regex_groups_and_order(self):
        r = Router()
        r.get("/a", lambda q: Resp(200, "exact"))
        r.get(re.compile(r"/a/(\d+)"), lambda q, n: Resp(200, "n=" + n))
        r.get(re.compile(r"/a/(.*)"), lambda q, rest: Resp(200, "rest=" + rest))
        self.assertEqual(r.dispatch(req(path="/a")).body, b"exact")
        self.assertEqual(r.dispatch(req(path="/a/12")).body, b"n=12")        # first registered match wins
        self.assertEqual(r.dispatch(req(path="/a/x/y")).body, b"rest=x/y")
        self.assertIsNone(r.dispatch(req(path="/b")))
        self.assertIsNone(r.dispatch(req(path="/ab")), "regexes match the whole path")

    def test_method_is_part_of_the_key(self):
        r = Router()
        r.post("/p", lambda q: Resp(200, "posted"))
        self.assertIsNone(r.dispatch(req("GET", "/p")))
        self.assertEqual(r.dispatch(req("POST", "/p")).body, b"posted")

    def test_extend_and_routes(self):
        r = Router([Route("GET", "/x", lambda q: Resp(200, "x"))])
        r.extend([Route("get", "/y", lambda q: Resp(200, "y"))])
        self.assertEqual([x.pattern for x in r.routes()], ["/x", "/y"])
        self.assertEqual(r.dispatch(req(path="/y")).body, b"y")

    def test_req_helpers(self):
        q = Req("GET", "/", {"a": ["1", "2"], "e": []}, {"f": ["x"], "l": ["1", "2"]}, {"Origin": "o"})
        self.assertEqual((q.q("a"), q.q("e", "d"), q.q("zz")), ("1", "d", ""))
        self.assertEqual((q.f("f"), q.fl("l"), q.fl("none")), ("x", ["1", "2"], []))
        self.assertEqual((q.header("Origin"), q.header("X", "dflt")), ("o", "dflt"))

    def test_resp_encodes_text_and_json_resp(self):
        self.assertEqual(Resp(200, "é").body, "é".encode("utf-8"))
        j = json_resp({"a": 1}, 201)
        self.assertEqual((j.status, j.body, j.headers["Cache-Control"]), (201, b'{"a": 1}', "no-store"))

    def test_safe_next_and_redirect(self):
        for bad in ("//evil.com", "https://evil.com", "/\\evil.com", "javascript:1", "/a\r\nSet-Cookie: x", "", None, "x"):
            self.assertEqual(safe_next(bad), "/", bad)
        self.assertEqual(safe_next("/jobs?tier=all#x"), "/jobs?tier=all#x")
        r = redirect("//evil.com")
        self.assertEqual((r.status, r.headers["Location"]), (303, "/"))

    def test_small_helpers(self):
        self.assertEqual(to_float("5", 1, 0, 3), 3)
        self.assertEqual(to_float("abc", 7, 0, 9), 7)
        self.assertEqual(split_list("a, B;a\nc"), ["a", "B", "c"])


class RouteParity(WebBase):
    """Every URL answers as before: same statuses, same 404 for unknown paths and wrong methods (there is no 405)."""

    def seed(self):
        self.jid = self.add_job(1, "Backend Engineer")

    def test_get_routes_exist(self):
        self.seed()
        for p in ["/", "/welcome", "/start", "/onboarding", "/jobs", f"/job/{self.jid}", "/needs-you", "/applications",
                  "/companies", "/profile", "/settings", "/applications.csv", "/api/status", "/api/alerts", "/api/journey",
                  "/static/app.css", "/static/js/main.js"]:
            self.assertIn(self.get(p)[0], (200, 303), p)
        self.assertEqual(self.get("/favicon.ico")[0], 204)

    def test_unknown_paths_and_wrong_methods_are_404(self):
        self.seed()
        for p in ["/nope", "/job/abc", "/job/1/x", "/jobs/", "/static", "/api", "/Jobs", "/_design"]:
            self.assertEqual(self.get(p)[0], 404, p)
        for p in ["/jobs", "/needs-you", "/api/status", "/welcome", f"/job/{self.jid}", "/static/app.css", "/favicon.ico"]:
            self.assertEqual(self.post(p)[0], 404, "POST " + p)
        for p in ["/leads/add", "/profile/domains", "/start/apply", "/api/check-path", f"/job/{self.jid}/saved", "/settings/test-alert"]:
            self.assertEqual(self.get(p)[0], 404, "GET " + p)

    def test_post_patterns(self):
        self.seed()
        j = self.jid
        self.assertEqual(self.post(f"/job/{j}/saved")[0], 303)
        self.assertEqual(self.post(f"/job/{j}/bogus")[0], 404)             # not in JOB_ACTIONS
        self.assertEqual(self.post("/job/99999/saved")[0], 404)            # job missing
        self.assertEqual(self.post("/settings/unknown-thing")[0], 404)
        self.assertEqual(self.post("/settings/test-alert")[0], 303)
        self.assertEqual(self.post("/companies/nothing")[0], 404)
        self.assertEqual(self.post("/companies/market", {"enabled": "1"})[0], 303)
        self.assertEqual(self.post("/needs-you/99999")[0], 404)
        s, _, body = self.post("/api/check-path", {"path": "/definitely/not/here"})
        self.assertEqual((s, body), (200, '{"exists": false, "empty": false}'))

    def test_exact_settings_routes_win_over_the_pattern(self):
        s, h, _ = self.post("/settings/pacing", {"apply_gap_min": "x"})
        self.assertEqual((s, h["Location"]), (303, "/settings#pacing"))

    def test_add_routes_from_another_module(self):
        seen = []

        def hello(app, rq, name):
            seen.append((app is self.app, name))
            return Resp(200, "hi " + name, "text/plain")
        self.app.add_routes([("GET", re.compile(r"/hello/(\w+)"), hello)])
        s, _, body = self.get("/hello/bob")
        self.assertEqual((s, body, seen), (200, "hi bob", [(True, "bob")]))


class Security(WebBase):
    def test_csp_header_is_exact_on_every_kind_of_response(self):
        self.assertEqual(server.CSP, CSP)
        for p in ["/", "/nope", "/api/status", "/static/app.css", "/static/js/main.js", "/applications.csv"]:
            s, h, _ = self.get(p)
            self.assertEqual(h["Content-Security-Policy"], CSP, p)
        self.assertEqual(self.post("/settings", token=False)[1]["Content-Security-Policy"], CSP)
        self.assertNotIn("unsafe-inline", CSP)
        s, h, _ = self.get("/")
        self.assertEqual((h["X-Content-Type-Options"], h["X-Frame-Options"], h["Referrer-Policy"]), ("nosniff", "DENY", "same-origin"))

    def test_host_origin_and_csrf(self):
        self.assertEqual(self.raw("/", host="evil.example")[0], 403)
        self.assertEqual(self.raw("/", host=f"localhost:{self.port}")[0], 200)
        self.assertEqual(self.raw("/", host=f"[::1]:{self.port}")[0], 200)
        self.assertEqual(self.post("/settings", token=False)[0], 403)
        self.assertEqual(self.post("/settings", token="wrong")[0], 403)
        self.assertEqual(self.post("/settings", extra={"Origin": "https://evil.example"})[0], 403)
        self.assertEqual(self.post("/settings", extra={"Origin": f"http://127.0.0.1:{self.port}"})[0], 303)
        self.assertEqual(self.post("/settings", extra={"Origin": "null"})[0], 303, "Origin: null with a valid token is tolerated")
        self.assertEqual(self.post("/settings", token=False, extra={"Origin": "null"})[0], 403)
        s, _, _ = fetch(self.port, "/settings", {"X-CSRF-Token": self.app.token, "Content-Type": "application/x-www-form-urlencoded"},
                        "POST", b"interval_minutes=15")
        self.assertEqual(s, 303, "the token may come in a header")

    def test_oversized_body_is_413(self):
        s, _, _ = fetch(self.port, "/settings", {"Content-Length": "1000001"}, method="POST")
        self.assertEqual(s, 413)

    def raw_post(self, length: str) -> bytes:
        """POST with a hand-written Content-Length over a socket whose write side stays open (a server reading to EOF hangs)."""
        c = socket.create_connection(("127.0.0.1", self.port), timeout=3)
        try:
            c.sendall((f"POST /settings HTTP/1.1\r\nHost: 127.0.0.1:{self.port}\r\nContent-Type: application/x-www-form-urlencoded\r\n"
                       f"Content-Length: {length}\r\n\r\ncsrf={self.app.token}").encode())
            return c.recv(4096)
        finally:
            c.close()

    def test_negative_or_unparseable_content_length_is_refused_without_reading(self):
        for length, status in (("-1", b" 413 "), ("-99999", b" 413 "), ("abc", b" 400 "), ("1e3", b" 400 ")):
            with self.subTest(length=length):
                data = self.raw_post(length)
                self.assertIn(status, data.split(b"\r\n", 1)[0])


class _Inline(HTMLParser):
    def __init__(self):
        super().__init__()
        self.found = []
        self._script = None

    def handle_starttag(self, tag, attrs):
        d = dict(attrs)
        if tag == "style":
            self.found.append("<style>")
        if tag == "script":
            self._script = "src" in d
            if "src" not in d:
                self.found.append("inline <script>")
        for k in d:
            if k == "style" or k.startswith("on"):
                self.found.append(f"{tag}[{k}]")

    def handle_endtag(self, tag):
        self._script = None


class PagesHaveNoInlineCode(WebBase):
    """The CSP forbids inline style and script; no page may rely on either."""

    def test_no_inline_style_script_or_handlers(self):
        jid = self.add_job(1, "Backend Engineer")
        self.add_job(2, HOSTILE)
        self.store.set_application(jid, "NEEDS_HUMAN", "missing: Expected salary")
        self.store.set_application(self.add_job(3, "Platform Engineer"), "FILLED", "form filled")
        pages = ["/", "/jobs", "/jobs?tier=all", f"/job/{jid}", "/needs-you", "/applications", "/companies", "/profile", "/settings",
                 "/onboarding", "/welcome", "/start", "/nope"]
        for p in pages:
            s, _, body = self.get(p)
            self.assertIn(s, (200, 404), p)
            ip = _Inline()
            ip.feed(body)
            self.assertEqual(ip.found, [], p)


class AppContext(WebBase):
    def test_ctx_is_the_shared_ui_context(self):
        self.store.set_application(self.add_job(1, "Backend Engineer"), "NEEDS_HUMAN", "a CAPTCHA page")   # Waiting for you
        self.app.flash("hello", "ok")
        c = self.app._ctx("/jobs")
        self.assertIsInstance(c, Ctx)
        self.assertEqual((c.token, c.path, c.flash, c.flash_kind, c.needs_count), (self.app.token, "/jobs", "hello", "ok", 1))
        self.assertIn("scheduler", c.status)
        self.assertEqual(c.status["counts"]["needs_you"], 1)
        self.assertRegex(c.asset("app.css"), r"^/static/app\.css\?v=[0-9a-f]{8}$")
        self.assertEqual(self.app._ctx().flash, "", "the flash is shown once")

    def test_a_partial_refresh_of_the_dashboard_leaves_the_flash_for_the_next_page_view(self):
        self.app.flash("Saved", "ok")
        status, _, _ = self._do(urllib.request.Request(self.url("/"), headers={"X-JW-Partial": "top"}))
        self.assertEqual(status, 200)
        self.assertEqual(self.app._ctx("/jobs").flash, "Saved")
        self.assertEqual(self.app._ctx("/jobs").flash, "")

    def test_a_plain_dashboard_view_shows_and_clears_the_flash(self):
        self.app.flash("Saved", "ok")
        _, _, body = self.get("/")
        self.assertIn("Saved", body)
        self.assertEqual(self.app._ctx("/jobs").flash, "")

    def test_500_page_uses_the_ui_ctx(self):
        with mock.patch.object(webapp.App, "handle", side_effect=RuntimeError("boom")):
            s, _, body = self.get("/")
        self.assertEqual(s, 500)
        self.assertIn("Something went wrong", body)
        self.assertNotIn("boom", body)
        self.assertTrue(any("RuntimeError" in e["message"] for e in self.store.recent_events(5)))


class DevGallery(WebBase):
    def test_404_unless_dev_env(self):
        with mock.patch.dict("os.environ", {"JOBWATCH_DEV": "0"}):
            self.assertEqual(self.get("/_design")[0], 404)
        with mock.patch.dict("os.environ", clear=False) as env:
            env.pop("JOBWATCH_DEV", None)
            self.assertEqual(self.get("/_design")[0], 404)

    def test_501_when_gallery_module_is_missing(self):
        err = ModuleNotFoundError("no module", name="jobwatch.web.ui.gallery")
        with mock.patch.dict("os.environ", {"JOBWATCH_DEV": "1"}), mock.patch.object(webapp, "import_module", side_effect=err):
            s, h, body = self.get("/_design")
        self.assertEqual(s, 501)
        self.assertTrue(h["Content-Type"].startswith("text/plain"))

    def test_gallery_is_called_with_the_ctx(self):
        got = []
        fake = SimpleNamespace(gallery=lambda ctx: got.append(ctx) or "<!doctype html><p>gallery</p>")
        with mock.patch.dict("os.environ", {"JOBWATCH_DEV": "1"}), mock.patch.object(webapp, "import_module", return_value=fake):
            s, _, body = self.get("/_design")
        self.assertEqual((s, body), (200, "<!doctype html><p>gallery</p>"))
        self.assertIsInstance(got[0], Ctx)

    def test_other_import_errors_are_a_500_not_a_501(self):
        err = ModuleNotFoundError("no module named x", name="x")
        with mock.patch.dict("os.environ", {"JOBWATCH_DEV": "1"}), mock.patch.object(webapp, "import_module", side_effect=err):
            self.assertEqual(self.get("/_design")[0], 500)


class ReexportsAndShutdown(unittest.TestCase):
    def test_names_other_code_imports(self):
        for name in ("App", "Req", "Resp", "make_server", "Handler", "Server", "domain_taxonomy", "redirect", "json_resp", "safe_next"):
            self.assertTrue(hasattr(server, name), name)
        from jobwatch.web.server import App, make_server  # noqa: F401  (what cli.py imports)

    def test_server_shutdown_still_works_when_serving(self):
        from jobwatch.web.app import App

        class S:
            def log_event(self, *a): pass
        srv = server.make_server(App(S()), 0)
        t = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        t.start()
        srv.shutdown()
        srv.server_close()
        t.join(5)
        self.assertFalse(t.is_alive())


if __name__ == "__main__":
    unittest.main()
