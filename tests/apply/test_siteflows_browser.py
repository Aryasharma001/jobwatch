"""apply/siteflows.py in a real browser on the local siteflows_*.html fixtures (skipped unless JOBWATCH_BROWSER=1 and Playwright
is installed). Pages are served on 127.0.0.1; localhost counts as another site. Every request to any other host is aborted
inside the browser and the browser resolves no other name, so nothing ever leaves this machine."""
from __future__ import annotations

import functools
import http.server
import os
import re
import socket
import threading
import unittest
from unittest import mock

from jobwatch import engine, sessions
from jobwatch.apply import generic, runner, siteflows
from tests.apply._common import HomeTestCase
from tests.apply.fakes import HTML_DIR
from tests.apply.test_browser import ENABLED
from tests.apply.test_generic_scan import JOB

WD_JOB = "/External/job/Bangalore/Full-Stack-Engineer_R100001"
WD_SITE = "host:acme.wd5.myworkdayjobs.com"
IC_JOB = "/jobs/17794/backend-engineer/job"
IC_SITE = "host:careers-acme.icims.com"
LOCAL = ("127.0.0.1", "localhost")


def _local(url: str) -> bool:
    """127.0.0.1 and localhost; a name under the reserved .invalid top level goes on to the browser's own resolver, which the
    launch arguments make answer "not found" for every other name without asking any server."""
    host = runner._hostname(url)
    return host in LOCAL or host.endswith(".invalid")


class _Pages(http.server.SimpleHTTPRequestHandler):
    routes: dict = {}          # path (with query) -> fixture name
    redirects: dict = {}       # path -> address ("{port}" filled in)
    gets: list = []
    posts: list = []

    def log_message(self, *a):
        pass

    def do_GET(self):
        type(self).gets.append(self.path)
        port = self.server.server_address[1]
        if self.path.startswith("/__"):
            self.send_response(204)
            self.end_headers()
            return
        if self.path in self.redirects:
            self.send_response(302)
            self.send_header("Location", self.redirects[self.path].format(port=port))
            self.end_headers()
            return
        name = self.routes.get(self.path)
        if name is None:
            return super().do_GET()
        body = (HTML_DIR / name).read_text(encoding="utf-8")
        body = body.replace("https://acme.wd5.myworkdayjobs.com", f"http://127.0.0.1:{port}").encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        type(self).posts.append((self.path, body))
        if self.path == "/__apply":
            out, ctype = b"<!doctype html><title>Done</title><h1>Thank you for applying</h1>", "text/html"
        else:
            out, ctype = b'{"ok": true}', "application/json"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)


@unittest.skipUnless(ENABLED, "set JOBWATCH_BROWSER=1 and install playwright to run real-browser tests")
class Browser(HomeTestCase):
    ROUTES = {"/jobs/2001-platform-engineer": "siteflows_similar_synthetic.html",
              "/jobs/3003-data-engineer": "siteflows_external_synthetic.html",
              "/jobs/4004-backend-developer": "siteflows_naukri_both_synthetic.html",
              "/job-100001-backend-developer/": "siteflows_instahyre_applied_synthetic.html",
              "/job-100002-backend-developer/": "siteflows_instahyre_signup_synthetic.html",
              "/job-100003-backend-developer/": "siteflows_instahyre_job.html",
              "/jobs/1234567-software-engineer": "siteflows_wellfound_job.html",
              "/jobs/1234567-software-engineer?autoOpenApplication=true": "siteflows_wellfound_application_synthetic.html",
              "/job/Backend-Engineer-Acme-KKo2aaaa": "siteflows_cutshort_job.html",
              "/job-listing/x.htm?jl=1": "siteflows_glassdoor_easyapply_synthetic.html",
              "/job-listing/y.htm?jl=2": "siteflows_glassdoor_job.html",
              WD_JOB: "siteflows_workday_job.html",
              WD_JOB + "/apply": "siteflows_workday_choice_synthetic.html",
              WD_JOB + "/apply/applyManually": "siteflows_workday_wizard_synthetic.html",
              IC_JOB: "siteflows_icims_tenant_synthetic.html",
              IC_JOB + "?mode=apply": "siteflows_icims_login_synthetic.html"}

    @classmethod
    def setUpClass(cls):
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(_Pages, directory=str(HTML_DIR)))
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        super().setUp()
        _Pages.routes = dict(self.ROUTES)
        _Pages.redirects = {"/out/3003": "http://localhost:{port}/generic_landed.html"}
        _Pages.gets.clear()
        _Pages.posts.clear()
        self.events, self.records = [], []
        for p in (mock.patch.object(runner, "SUBMIT_WAIT_S", 5), mock.patch.object(runner, "POLL_S", 0.3),
                  mock.patch.object(runner, "ACTION_TIMEOUT_MS", 3000), mock.patch.object(generic, "SETTLE_MS", 300)):
            p.start()
            self.addCleanup(p.stop)

    def url(self, path, host="127.0.0.1"):
        return f"http://{host}:{self.server.server_address[1]}{path}"

    def open(self, path):
        from playwright.sync_api import sync_playwright
        if getattr(self, "pw", None) is None:
            self.pw = sync_playwright().start()
            self.addCleanup(self.pw.stop)
            self.addCleanup(setattr, self, "pw", None)
        pw = self.pw
        own = os.environ.get("JOBWATCH_CHROMIUM", "").strip()
        kw = {"executable_path": own} if own and os.path.isfile(own) else {"channel": "chrome"}
        self.opened = getattr(self, "opened", 0) + 1
        ctx = pw.chromium.launch_persistent_context(
            str(self.home / f"profile{self.opened}"), headless=True,
            args=["--no-proxy-server", "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1, EXCLUDE localhost"], **kw)
        self.addCleanup(ctx.close)
        ctx.route("**/*", lambda route: route.continue_() if _local(route.request.url) else route.abort("namenotresolved"))
        self.page = ctx.new_page()
        self.page.goto(self.url(path), wait_until="domcontentloaded")
        self.page.wait_for_timeout(200)
        return self.page

    def on_event(self, level, msg):
        self.events.append((level, msg))

    def on_record(self, kind, data):
        if kind != "opened":
            self.records.append((kind, len(_Pages.posts)))

    def kinds(self):
        return [k for k, _n in self.records]

    def flow(self, site, **kw):
        kw.setdefault("auto_submit", True)
        return siteflows.run(self.page, dict(JOB, url=self.page.url, apply_url=""), self.answers(), site=site,
                             on_event=self.on_event, on_record=self.on_record, should_stop=None, **kw)

    def pressed(self):
        self.page.wait_for_timeout(300)
        return [g for g in _Pages.gets if g.startswith("/__pressed")]

    def pick(self, site):
        start = self.page.url
        return siteflows.pick(siteflows.facts(self.page, siteflows.flow_for(site), JOB["title"]), site=site, start=start,
                              own=siteflows.own_keys({"url": start}, start, site))

    # ------------------------------------------------------------------------------------------------ the Apply control
    def test_the_similar_jobs_apply_is_never_pressed(self):
        self.open("/jobs/2001-platform-engineer")
        self.assertEqual(self.flow(""), ("SUBMITTED", generic.ONE_CLICK_SENT_NOTE, "", False, False))
        self.assertEqual([p for p, _b in _Pages.posts], ["/__api/quick-apply?b=quick-apply"])
        self.assertEqual(self.records[0], ("submitting", 0))
        self.assertEqual(self.pressed(), [])                    # never the nav's or footer's Apply, Save or "Apply to all"
        self.assertEqual([self.page.inner_text("#" + i) for i in ("similar-1", "similar-2", "similar-3")], ["Apply"] * 3)
        self.assertEqual(self.page.evaluate("Object.keys(window).filter((k) => /jobwatch/i.test(k))"), [])

    def test_without_the_job_s_own_apply_nothing_else_is_pressed(self):
        self.open("/jobs/2001-platform-engineer")
        self.page.evaluate("document.getElementById('quick-apply').remove()")
        self.assertEqual(self.flow(""), ("NEEDS_HUMAN", siteflows.NONE_NOTE, "", False, False))
        self.assertEqual((_Pages.posts, self.pressed(), self.kinds()), ([], [], []))

    def test_two_candidates_are_left_for_you(self):
        self.open("/jobs/4004-backend-developer")
        self.assertEqual(self.flow("naukri"), ("NEEDS_HUMAN", siteflows.MANY_NOTE.format(n=2), "", False, False))
        self.assertEqual((_Pages.posts, self.pressed(), self.kinds()), ([], [], []))

    def test_a_link_to_another_site_is_handed_to_the_lane_unopened(self):
        page = self.open("/jobs/3003-data-engineer")
        tabs = len(page.context.pages)
        got = self.flow("")
        self.assertEqual((got.status, got.external), ("SKIPPED", "https://careers.acme.example/jobs/3003/apply"))
        self.assertEqual((page.url, len(page.context.pages)), (self.url("/jobs/3003-data-engineer"), tabs))

    def test_a_same_site_company_site_link_is_followed_by_get(self):
        page = self.open("/jobs/3003-data-engineer")
        page.evaluate("document.getElementById('company-site').remove(); document.getElementById('redirect').hidden = false")
        got = self.flow("")
        self.assertEqual((got.status, got.external), ("SKIPPED", self.url("/generic_landed.html", "localhost")))
        self.assertIn("/out/3003", _Pages.gets)
        self.assertEqual(_Pages.posts, [])

    def test_the_recon_pages_each_show_one_apply_control_for_the_job(self):
        for path, site, want in (("/job-100003-backend-developer/", "instahyre", "Apply now"),
                                 ("/jobs/1234567-software-engineer", "wellfound", "Apply Now"),
                                 ("/job/Backend-Engineer-Acme-KKo2aaaa", "cutshort", "Apply to this job"),
                                 (WD_JOB, WD_SITE, "Apply"),
                                 ("/job-listing/x.htm?jl=1", "glassdoor", "Easy Apply")):
            self.open(path)
            got = self.pick(site)
            self.assertEqual((got.kind, (got.control or {}).get("text"), bool((got.control or {}).get("css"))),
                             ("one", want, True), path)

    def test_only_sign_in_to_apply_means_signed_out(self):
        self.open("/job-listing/y.htm?jl=2")
        self.assertEqual(self.flow("glassdoor"), ("NEEDS_HUMAN", sessions.signed_out_note("glassdoor"), "", False, True))
        self.assertEqual((_Pages.posts, self.kinds()), ([], []))

    # ------------------------------------------------------------------------------------------------------- pressing
    def test_practice_and_review_never_press_then_auto_presses_once_after_the_marker(self):
        for kw, note in (({"practice": True}, f"{engine.PRACTICE_NOTE}; {generic.READY_NOTE}"),
                         ({"auto_submit": False}, generic.READY_NOTE)):
            self.open("/job-100001-backend-developer/")
            self.assertEqual(self.flow("instahyre", **kw), ("FILLED", note, "", False, False))
            self.assertEqual((_Pages.posts, self.page.inner_text("#job_details_top")), ([], "Apply now"))
        self.open("/job-100001-backend-developer/")
        self.assertEqual(self.flow("instahyre"), ("SUBMITTED", generic.ONE_CLICK_SENT_NOTE, "", False, False))
        self.assertEqual(len(_Pages.posts), 1)
        self.assertEqual(self.records, [("submitting", 0), ("confirmation", 1)])

    def test_a_same_site_apply_link_that_opens_a_new_tab_is_pressed_in_this_window(self):
        _Pages.routes["/jobs/2001-platform-engineer/apply"] = "generic_one_page.html"
        page = self.open("/jobs/2001-platform-engineer")
        page.evaluate("""() => { const a = document.createElement('a'); a.id = 'quick-apply'; a.textContent = 'Apply';
                                 a.href = '/jobs/2001-platform-engineer/apply'; a.target = '_blank';
                                 document.getElementById('quick-apply').replaceWith(a); }""")
        tabs = len(page.context.pages)
        status, _note, *_ = self.flow("")
        self.assertEqual(status, "SUBMITTED")
        self.assertEqual((len(page.context.pages), [p for p, _b in _Pages.posts]), (tabs, ["/__apply"]))
        self.assertEqual(self.records[0], ("submitting", 0))
        self.assertEqual(self.kinds(), ["submitting", "answers", "submitting", "confirmation"])

    def test_a_press_that_only_opens_a_sign_up_box_is_signed_out(self):
        self.open("/job-100002-backend-developer/")
        self.assertEqual(self.flow("instahyre"), ("NEEDS_HUMAN", sessions.signed_out_note("instahyre"), "", False, True))
        self.assertEqual(_Pages.posts, [])
        self.assertEqual([self.page.input_value(s) for s in ("#su-email", "#su-password")], ["", ""])
        self.assertEqual(self.pressed(), [])

    def test_a_press_inside_the_job_s_own_header_opens_the_form_and_so_does_one_outside_it(self):
        # Until 2026-12-29 generic refused every control inside a <header>; the job's own header (holding its h1) is no chrome now.
        self.open("/job-listing/x.htm?jl=1")
        status, _note, *_ = self.flow("glassdoor")
        self.assertEqual(status, "SUBMITTED")
        self.assertEqual([p for p, _b in _Pages.posts], ["/__api/apply"])
        self.assertEqual([k for k in self.kinds() if k == "submitting"], ["submitting", "submitting"])
        _Pages.posts.clear()
        self.records.clear()
        page = self.open("/job-listing/x.htm?jl=1")
        page.evaluate("""() => { const h = document.querySelector('header'); const d = document.createElement('div');
                                 while (h.firstChild) d.appendChild(h.firstChild); h.replaceWith(d); }""")
        status, _note, *_ = self.flow("glassdoor")
        self.assertEqual(status, "SUBMITTED")
        self.assertEqual([p for p, _b in _Pages.posts], ["/__api/apply"])
        self.assertEqual([k for k in self.kinds() if k == "submitting"], ["submitting", "submitting"])
        self.assertTrue(all(n == 0 for k, n in self.records if k == "submitting"))

    # ----------------------------------------------------------------------------------------------------- per site
    def test_wellfound_opens_the_application_by_get(self):
        self.open("/jobs/1234567-software-engineer")
        self.assertEqual(self.flow("wellfound", practice=True), ("FILLED", engine.PRACTICE_NOTE, "", False, False))
        self.assertEqual(_Pages.posts, [])
        self.open("/jobs/1234567-software-engineer")
        self.assertEqual(self.flow("wellfound"), ("SUBMITTED", generic.SENT_NOTE, "", False, False))
        self.assertEqual(self.page.url, self.url("/jobs/1234567-software-engineer?autoOpenApplication=true"))
        self.assertEqual([p for p, _b in _Pages.posts], ["/__api/apply"])
        self.assertEqual(self.records[0], ("submitting", 0))

    def test_workday_apply_then_apply_manually_then_the_wizard(self):
        self.open(WD_JOB)
        self.assertEqual(self.flow(WD_SITE), ("SUBMITTED", generic.SENT_NOTE, "", False, False))
        self.assertIn(WD_JOB + "/apply", _Pages.gets)
        self.assertIn(WD_JOB + "/apply/applyManually", _Pages.gets)
        self.assertFalse([g for g in _Pages.gets if re.search(r"autofillWithResume|useMyLastApplication", g)])
        self.assertEqual(self.pressed(), ["/__pressed?b=next-1", "/__pressed?b=next-2"])
        self.assertEqual([p for p, _b in _Pages.posts], ["/__api/apply"])
        self.assertIn(b"Test", _Pages.posts[0][1])
        self.assertEqual(self.kinds(), ["submitting", "submitting", "answers", "submitting", "confirmation"])     # D2

    def test_workday_create_account_page_is_signed_out(self):
        _Pages.routes[WD_JOB + "/apply/applyManually"] = "siteflows_workday_signin_synthetic.html"
        self.open(WD_JOB)
        self.assertEqual(self.flow(WD_SITE),
                         ("NEEDS_HUMAN", siteflows.TENANT_SIGNIN_NOTE.format(host="acme.wd5.myworkdayjobs.com"), "", False, True))
        self.assertEqual([self.page.input_value(s) for s in ("#ca-email", "#ca-password")], ["", ""])
        self.assertEqual((_Pages.posts, self.pressed()), ([], []))

    def test_icims_login_page_is_signed_out_and_nothing_is_typed(self):
        self.open(IC_JOB)
        self.assertEqual(self.flow(IC_SITE),
                         ("NEEDS_HUMAN", siteflows.TENANT_SIGNIN_NOTE.format(host="careers-acme.icims.com"), "", False, True))
        self.assertEqual((self.page.input_value("#email"), _Pages.posts), ("", []))

    def test_the_browser_s_dns_and_connection_failures_read_as_offline_on_an_icims_host(self):
        page = self.open("/jobs/2001-platform-engineer")
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            closed = s.getsockname()[1]
        for there in ("http://jobwatch-test.invalid/", f"http://127.0.0.1:{closed}/"):
            with self.assertRaises(Exception) as cm:
                page.goto(there, timeout=10000)
            self.assertTrue(siteflows.OFFLINE_RE.search(str(cm.exception)), str(cm.exception)[:200])
            self.assertTrue(siteflows.offline(cm.exception, "https://careers-acme.icims.com/jobs/17794/x/job?mode=apply"))
            self.assertFalse(siteflows.offline(cm.exception, there))


if __name__ == "__main__":
    unittest.main()
