"""Server-Timing on every page response, and Copy diagnostics' "slow pages" and "database speed" sections: what a slow page
waited for, by whom, with nothing personal (no query values, no job titles or companies)."""
from __future__ import annotations

import re
import threading
import time
import unittest

from jobwatch import perf

from tests.web.helpers import WebBase

TIMING = re.compile(r"^lock;dur=[0-9.]+, db;dur=[0-9.]+, render;dur=[0-9.]+, total;dur=[0-9.]+$")


class PerfPages(WebBase):
    def setUp(self):
        super().setUp()
        self.jid = self.add_job(1, "Staff Engineer Zebra Project", company="Initech")

    def test_every_page_response_carries_server_timing(self):
        for path in ("/", "/?q=Zebra", "/applications", "/settings", "/job/%d" % self.jid, "/api/status", "/static/app.css",
                     "/no-such-page"):
            with self.subTest(path=path):
                status, headers, _ = self.get(path)
                self.assertIn(status, (200, 404))
                self.assertRegex(headers.get("Server-Timing", ""), TIMING)

    def test_a_shared_header_dict_is_never_changed(self):
        from jobwatch.web.routes.settings import NO_STORE
        before = dict(NO_STORE)
        self.get("/diagnostics")
        self.get("/settings")
        self.assertEqual(NO_STORE, before)

    def test_diagnostics_shows_slow_pages_without_anything_personal(self):
        self.get("/?q=Zebra+Project&company=Initech&family=backend")
        self.get("/job/%d" % self.jid)
        _, headers, text = self.get("/diagnostics")
        self.assertTrue(headers["Content-Type"].startswith("text/plain"))
        part = text[text.index("== slow pages"):]
        self.assertIn("/?company&family&q took ", part)
        self.assertIn("/job/<...> took ", part)
        for private in ("Zebra", "Initech", "Staff Engineer", "backend took"):
            self.assertNotIn(private, part)
        self.assertIn("== database speed", part)
        self.assertRegex(part, r"A database save takes [0-9.]+ (ms|s) on this computer")

    def test_a_page_never_waits_behind_a_save(self):
        started = threading.Event()

        def writer():
            with self.store._tx() as db:
                db.execute("UPDATE jobs SET title = title WHERE id = ?", (self.jid,))
                started.set()
                time.sleep(1.1)
        t = threading.Thread(target=writer, name="jobwatch-apply-3")
        t.start()
        started.wait(5)
        status, headers, _ = self.get("/applications")
        t.join(5)
        self.assertEqual(status, 200)
        self.assertLess(float(re.search(r"lock;dur=([0-9.]+)", headers["Server-Timing"]).group(1)), 500)

    def test_a_page_that_waited_says_who_held_the_database(self):
        started = threading.Event()

        def poll():
            with self.store._rlock:
                self.store._rconn.execute("SELECT COUNT(*) FROM jobs").fetchone()
                started.set()
                time.sleep(1.1)
        t = threading.Thread(target=poll, name="jobwatch-events")
        t.start()
        started.wait(5)
        status, headers, _ = self.get("/applications")
        t.join(5)
        self.assertEqual(status, 200)
        self.assertGreater(float(re.search(r"lock;dur=([0-9.]+)", headers["Server-Timing"]).group(1)), 700)
        _, _, text = self.get("/diagnostics")
        line = next(ln for ln in text.splitlines() if ln[9:].startswith("/applications took"))
        self.assertIn('while the live status updates used the database (poll: "SELECT COUNT(*) FROM jobs")', line)
        self.assertIn("Slow pages per page in the last hour: /applications 1 of 1", text)

    def test_the_event_stream_has_no_timing_header(self):
        resp = self.app.handle(type("R", (), {"method": "GET", "path": "/api/events", "query": {}, "form": {}, "headers": {},
                                              "q": lambda self, k, d="": d, "header": lambda self, k, d="": d,
                                              "alive": lambda self: False})())
        try:
            self.assertIsNotNone(resp.stream)
            self.assertNotIn("Server-Timing", resp.headers)
        finally:
            resp.close()
        self.assertIsNone(perf.current())


if __name__ == "__main__":
    unittest.main()
