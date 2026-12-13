"""Real-browser tests of the filler against the local HTML fixtures (served from a throwaway http.server on 127.0.0.1).

Skipped unless JOBWATCH_BROWSER=1 and the `playwright` package is importable and an Edge/Chrome/Chromium can be launched.
Nothing here ever touches a real company: the pages are local, the submit handler just reveals a message.
"""
from __future__ import annotations

import functools
import http.server
import os
import threading
import unittest
from unittest import mock

from jobwatch.apply import resolver, runner
from tests.apply._common import HomeTestCase
from tests.apply.fakes import HTML_DIR
from tests.apply.test_runner import ASHBY_JOB, JOB, ashby_questions, gh_questions

try:
    import playwright  # noqa: F401
    HAVE_PW = True
except ImportError:
    HAVE_PW = False

ENABLED = bool(os.environ.get("JOBWATCH_BROWSER")) and HAVE_PW


class _Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass


@unittest.skipUnless(ENABLED, "set JOBWATCH_BROWSER=1 and install playwright to run real-browser tests")
class RealBrowserTests(HomeTestCase):
    @classmethod
    def setUpClass(cls):
        handler = functools.partial(_Quiet, directory=str(HTML_DIR))
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        cls.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def url(self, page):
        return f"http://127.0.0.1:{self.port}/{page}"

    def patches(self, page, questions):
        for p in (mock.patch.object(runner, "apply_url", return_value=self.url(page)),
                  mock.patch.object(resolver, "read_form", return_value=questions),
                  mock.patch.object(runner, "SETTLE_MS", 300), mock.patch.object(runner, "SUBMIT_WAIT_S", 4),
                  mock.patch.object(runner, "UPLOAD_SETTLE_MS", 100),
                  mock.patch.object(runner, "POLL_S", 0.3)):
            p.start()
            self.addCleanup(p.stop)

    def answers_(self):
        return self.answers(rules=[{"match": "achievements", "answer": "Shipped a payments migration."},
                                   {"match": "why do you want", "answer": "I like the product."}])

    def test_greenhouse_fill_then_read_back_the_dom(self):
        from playwright.sync_api import sync_playwright
        self.patches("greenhouse_form.html", gh_questions())
        plan = resolver.build_plan(JOB, self.answers_())
        self.assertTrue(plan.ready)
        with sync_playwright() as pw:
            ctx = runner.launch_browser(pw, headless=True)
            try:
                page = ctx.new_page()
                page.goto(self.url("greenhouse_form.html"))
                self.assertEqual(runner._fill_all(page, plan.fills, lambda *a: None), [])
                self.assertEqual(page.input_value("#first_name"), "Test")
                self.assertEqual(page.input_value("#candidate-location"), "Bengaluru, Karnataka, India")
                self.assertIn("I have never been employed", page.inner_text("form"))
                self.assertEqual(page.evaluate("document.querySelector('#resume').files[0].name"), "resume.pdf")
                self.assertEqual(page.evaluate("window.__submits || 0"), 0)
            finally:
                ctx.close()

    def test_greenhouse_assisted_headless_never_submits(self):
        self.patches("greenhouse_form.html", gh_questions())
        status, _ = runner.run_apply(JOB, self.answers_(), auto_submit=False, headless=True)
        self.assertEqual(status, "FILLED")

    def test_greenhouse_auto_submit(self):
        self.patches("greenhouse_form.html", gh_questions())
        self.assertEqual(runner.run_apply(JOB, self.answers_(), auto_submit=True, headless=True), ("SUBMITTED", "auto-submitted"))

    def test_ashby_auto_submit(self):
        self.patches("ashby_form.html", ashby_questions())
        self.assertEqual(runner.run_apply(ASHBY_JOB, self.answers_(), auto_submit=True, headless=True), ("SUBMITTED", "auto-submitted"))

    def test_lever_auto_submit(self):
        from jobwatch.apply.forms import parse_lever
        from tests.apply.test_adapters import LEVER_HTML
        from tests.apply.test_ats_runner import LEVER_JOB
        self.patches("lever_form.html", parse_lever(LEVER_HTML))
        status = runner.run_apply(LEVER_JOB, self.answers(current_company="Example Labs"), auto_submit=True, headless=True)
        self.assertEqual(status, ("SUBMITTED", "auto-submitted"))

    def test_recruitee_auto_submit(self):
        from jobwatch.apply.forms import parse_recruitee
        from tests.apply._common import load_fixture
        from tests.apply.test_ats_runner import RECRUITEE_JOB
        self.patches("recruitee_form.html", parse_recruitee(load_fixture("recruitee_offers.json"), "4000001"))
        self.assertEqual(runner.run_apply(RECRUITEE_JOB, self.answers(), auto_submit=True, headless=True), ("SUBMITTED", "auto-submitted"))


if __name__ == "__main__":
    unittest.main()
