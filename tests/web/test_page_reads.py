"""A page render, and one live-status poll, read the queue snapshot (Store.latest_applications) and build the queue sets at most
once: App.handle and App.live_status run inside a db.ReadScope. Counted on the real store's SQL, not through any wrapper."""
from __future__ import annotations

import unittest
from unittest import mock
from urllib.parse import parse_qs, urlsplit

from jobwatch import engine, queuesets
from jobwatch.db import ReadScope
from jobwatch.models import Profile
from jobwatch.web.routing import Req

from tests.web.helpers import Base, mk_job

LATEST_SQL = "SELECT a.id AS app_id"
PAGES = ("/", "/needs-you", "/jobs", "/jobs?tier=all&q=engineer", "/settings", "/applications", "/api/status")


class PageReads(Base):
    def setUp(self):
        super().setUp()
        from jobwatch.web.server import App
        engine.save_profile(Profile(current_title="Engineer", auto_apply=True))
        self.app = App(self.store, scheduler=None)
        jobs = [mk_job(i, "Backend Engineer %d" % i, company="Firm %d" % i) for i in range(1, 9)]
        for i, j in enumerate(jobs[4:], 5):        # waiting on a site jobwatch has no filler for
            j.source, j.url, j.apply_url = "workday", "https://acme.wd5.myworkdayjobs.com/x/job/%d" % i, ""
        ids = self.store.upsert_jobs(jobs, [self.match.score(j, Profile()) for j in jobs])
        for jid, status in zip(ids, ("NEEDS_HUMAN", "SUBMITTED", "QUEUED", "FILLED")):
            self.store.set_application(jid, status, "test")
        self.reads = 0
        for conn in (self.store._wconn, self.store._rconn):     # both connections: a GET page reads on the second
            if conn is not None:
                conn.set_trace_callback(self._trace)
        self.builds = 0
        real = queuesets._queue_sets

        def counted(*a, **k):
            self.builds += 1
            return real(*a, **k)
        p = mock.patch.object(queuesets, "_queue_sets", counted)
        p.start()
        self.addCleanup(p.stop)

    def _trace(self, sql):
        if LATEST_SQL in sql:
            self.reads += 1

    def get(self, path):
        parts = urlsplit(path)
        req = Req("GET", parts.path, parse_qs(parts.query, keep_blank_values=True), {}, {})
        req.raw_target = path
        req.alive = lambda: True
        return self.app.handle(req)

    def test_each_page_reads_the_snapshot_at_most_once(self):
        for path in PAGES:
            with self.subTest(path=path):
                self.reads = self.builds = 0
                r = self.get(path)
                self.assertEqual(r.status, 200)
                self.assertLessEqual(self.reads, 1, "%s read latest_applications %d times" % (path, self.reads))
                self.assertLessEqual(self.builds, 1, "%s built the queue sets %d times" % (path, self.builds))
                self.assertFalse(ReadScope.active(), "the scope ends with the request")
        self.reads = 0
        self.get("/")
        self.get("/")
        self.assertEqual(self.reads, 2, "every request reads afresh")

    def test_the_live_status_poll_reads_once(self):
        self.assertEqual(self.app.events._status, self.app.live_status)
        st = self.app.live_status()
        self.assertEqual(self.reads, 1)
        self.assertLessEqual(self.builds, 1)
        self.assertEqual(st["counts"]["needs_you"], 1)
        self.assertFalse(ReadScope.active())
        self.app.status()
        self.assertGreater(self.reads, 1, "outside a scope status() reads as before")

    def test_pages_show_the_same_with_and_without_the_scope(self):
        def bodies():
            return {p: self.get(p).body for p in ("/needs-you", "/jobs", "/settings")}
        scoped = bodies()
        with mock.patch.object(ReadScope, "__enter__", lambda self: self), \
                mock.patch.object(ReadScope, "__exit__", lambda self, *e: None):
            plain = bodies()
        for p in scoped:
            self.assertEqual(scoped[p], plain[p], p)


if __name__ == "__main__":
    unittest.main()
