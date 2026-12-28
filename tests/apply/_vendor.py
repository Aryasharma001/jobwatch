"""Shared pieces of the Breezy / Teamtailor / Personio tests: the recorded fixture pages and a throwaway 127.0.0.1 server with a
headless browser page for the real-browser tests (skipped unless JOBWATCH_BROWSER=1 and Playwright is installed)."""
from __future__ import annotations

import contextlib
import functools
import http.server
import threading
from unittest import mock

from jobwatch.apply import resolver, runner
from tests.apply._common import HomeTestCase
from tests.apply.fakes import HTML_DIR
from tests.apply.test_browser import ENABLED, _Quiet

__all__ = ["ENABLED", "HTML_DIR", "LocalPages", "page_html"]


def page_html(name: str) -> str:
    return (HTML_DIR / name).read_text(encoding="utf-8")


class LocalPages(HomeTestCase):
    """Serves tests/apply/fixtures/html on 127.0.0.1 only; nothing here contacts another host."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(_Quiet, directory=str(HTML_DIR)))
        cls.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        super().tearDownClass()

    def url(self, page: str) -> str:
        return f"http://127.0.0.1:{self.port}/{page}"

    def patches(self, page: str, questions) -> None:
        for p in (mock.patch.object(runner, "apply_url", return_value=self.url(page)),
                  mock.patch.object(resolver, "read_form", return_value=questions),
                  mock.patch.object(runner, "SETTLE_MS", 300), mock.patch.object(runner, "SUBMIT_WAIT_S", 4),
                  mock.patch.object(runner, "UPLOAD_SETTLE_MS", 100), mock.patch.object(runner, "POLL_S", 0.3)):
            p.start()
            self.addCleanup(p.stop)

    @contextlib.contextmanager
    def browser_page(self, page: str):
        """The fixture page open in a headless browser (closed again when the block ends)."""
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            ctx = runner.launch_browser(pw, headless=True)
            try:
                p = ctx.new_page()
                p.goto(self.url(page))
                yield p
            finally:
                ctx.close()
