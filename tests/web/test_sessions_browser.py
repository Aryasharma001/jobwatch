"""The signed-in lane's own page reads in a real headless browser (JOBWATCH_BROWSER=1): a sign-in box the page keeps hidden is no
sign-in page, one that shows is; a tenant host whose address does not resolve is offline, not a failed application. Every
request of the browser is answered locally or aborted (no network)."""
from __future__ import annotations

import tempfile
import unittest
from contextlib import contextmanager

from jobwatch import sessionlane
from jobwatch.apply import runner, siteflows
from tests.apply.fakes import HTML_DIR
from tests.apply.test_browser import ENABLED

PAGE = "https://www.naukri.com/job-listings-backend-engineer-acme-123456789012"
TENANT_JOB = "https://careers-acme.icims.com/jobs/17794/backend-engineer/job"


@unittest.skipUnless(ENABLED, "set JOBWATCH_BROWSER=1 and install playwright to run real-browser tests")
class LanePages(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from playwright.sync_api import sync_playwright
        cls._tmp = tempfile.TemporaryDirectory(prefix="jobwatch-lane-")
        cls._pw = sync_playwright().start()
        cls.ctx = runner.launch_browser(cls._pw, True, cls._tmp.name)
        cls.served = {PAGE: (HTML_DIR / "session_hidden_login.html").read_text(encoding="utf-8")}

        def route(r):
            body = cls.served.get(r.request.url)
            if body is not None and r.request.method == "GET":
                r.fulfill(status=200, content_type="text/html; charset=utf-8", body=body)
            else:
                r.abort("namenotresolved")
        cls.ctx.route("**/*", route)

    @classmethod
    def tearDownClass(cls):
        try:
            cls.ctx.close()
        finally:
            cls._pw.stop()
            cls._tmp.cleanup()

    def opener(self):
        ctx = self.ctx

        @contextmanager
        def opener(_profile_dir):
            page = ctx.new_page()
            try:
                yield type("Window", (), {"pages": [page], "new_page": lambda s: page})()
            finally:
                page.close()
        return opener

    def run_job(self, address, site):
        calls = []

        def flow(page, job, answers, **kw):
            calls.append(page.url)
            return "FILLED", "filled on the site"
        got = sessionlane.run({"id": 1, "title": "Backend Engineer"}, {}, site=site, address=address, auto_submit=False,
                              practice=False, profile_dir="", opener=self.opener(), flow=flow)
        return got, calls

    def test_a_hidden_sign_in_box_is_no_sign_in_page_and_a_shown_one_is(self):
        page = self.ctx.new_page()
        self.addCleanup(page.close)
        page.goto(PAGE)
        self.assertEqual(page.locator('input[type="password"]').count(), 2)      # both are there, hidden
        self.assertEqual(sessionlane._count(page, sessionlane.PASSWORD_CSS), 0)
        self.assertEqual(sessionlane.read_state(page, "naukri")[0], "")
        watch = sessionlane._Watch(None)
        watch.page = page
        self.assertFalse(watch())
        page.evaluate("showLogin()")
        self.assertEqual(sessionlane._count(page, sessionlane.PASSWORD_CSS), 1)
        self.assertEqual(sessionlane.read_state(page, "naukri")[0], "signed_out")
        self.assertTrue(watch())

    def test_the_lane_opens_a_page_with_a_hidden_sign_in_box_and_hands_it_to_the_flow(self):
        got, calls = self.run_job(PAGE, "naukri")
        self.assertEqual((got.status, got.signed_out, calls), ("FILLED", False, [PAGE]))

    def test_a_tenant_address_that_does_not_resolve_is_offline(self):
        got, calls = self.run_job(TENANT_JOB, "host:careers-acme.icims.com")
        self.assertEqual((got.status, got.note), ("ERROR", siteflows.OFFLINE_NOTE.format(host="careers-acme.icims.com")))
        self.assertEqual(calls, [])
        other, calls = self.run_job("https://acme.wd5.myworkdayjobs.com/x/job/1", "host:acme.wd5.myworkdayjobs.com")
        self.assertEqual((other.status, calls), ("ERROR", []))
        self.assertIn("ERR_NAME_NOT_RESOLVED", other.note)
        self.assertNotEqual(other.note, siteflows.OFFLINE_NOTE.format(host="acme.wd5.myworkdayjobs.com"))


if __name__ == "__main__":
    unittest.main()
