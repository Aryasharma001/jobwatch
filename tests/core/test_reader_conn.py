"""The store's second connection (WAL): inside ReadScope(reader=True) SELECTs go through it and never wait for another thread's
save; every write, any transaction and anything outside such a scope uses the main connection exactly as before; a page that
writes then reads sees its write; without a second connection nothing changes."""
from __future__ import annotations

import shutil
import sqlite3
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from jobwatch import perf
from jobwatch.db import ReadScope, Store
from jobwatch.models import Fit, Job


class Reader(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="jobwatch-reader-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.store = Store(Path(self.tmp) / "jobwatch.db")
        self.addCleanup(self.store.close)
        jobs = [Job(source="greenhouse", company="Acme Corp", token="acme", id=str(i), title="Engineer %d" % i, location="Remote",
                    url="https://example.com/acme/%d" % i) for i in range(3)]
        self.ids = self.store.upsert_jobs(jobs, [Fit("strong", 90)] * 3)
        self.store.set_application(self.ids[0], "NEEDS_HUMAN", "test")
        self.sql = {"main": [], "reader": []}
        self.store._wconn.set_trace_callback(lambda q: self.sql["main"].append(q))
        self.store._rconn.set_trace_callback(lambda q: self.sql["reader"].append(q))

    def status(self, jid):
        return next(r["status"] for r in self.store.latest_applications() if r["job_id"] == jid)

    def test_a_get_page_reads_through_the_second_connection_and_writes_through_the_main_one(self):
        self.assertIsNotNone(self.store._rconn)
        with ReadScope(reader=True):
            self.store.latest_applications()
            self.store.get_setting("k")
            self.store.set_setting("k", 1)
            self.store._conn.execute("UPDATE jobs SET title = title WHERE id = ?", (self.ids[1],))     # a raw write
            self.store.get_job(self.ids[1])
        self.assertTrue(self.sql["reader"])
        self.assertTrue(all(q.lstrip().upper().startswith(("SELECT", "PRAGMA")) for q in self.sql["reader"]), self.sql["reader"])
        main = " ".join(self.sql["main"])
        for write in ("BEGIN IMMEDIATE", "INSERT INTO settings", "COMMIT", "UPDATE jobs SET title"):
            self.assertIn(write, main)
        self.assertNotIn("SELECT a.id AS app_id", main, "the page's reads did not use the main connection")

    def test_a_page_that_writes_then_reads_sees_its_write(self):
        with ReadScope(reader=True):
            self.assertEqual(self.status(self.ids[0]), "NEEDS_HUMAN")
            self.store.set_application(self.ids[0], "SUBMITTED", "test")
            self.assertEqual(self.status(self.ids[0]), "SUBMITTED")
            self.assertIsNone(self.store.get_setting("x"))
            self.store.set_setting("x", [1, 2])
            self.assertEqual(self.store.get_setting("x"), [1, 2])

    def test_a_transaction_reads_what_it_wrote_on_the_main_connection(self):
        with ReadScope(reader=True):
            with self.store._tx() as db:
                db.execute("UPDATE jobs SET title = 'Changed' WHERE id = ?", (self.ids[2],))
                self.assertIs(self.store._conn, self.store._wconn)
                self.assertEqual(self.store.get_job(self.ids[2])["title"], "Changed")
            self.assertIs(self.store._conn, self.store._rconn)

    def test_a_post_and_other_threads_keep_the_main_connection(self):
        with ReadScope():                                   # a POST: memo only
            self.assertIs(self.store._conn, self.store._wconn)
        self.assertIs(self.store._conn, self.store._wconn)
        seen = []
        with ReadScope(reader=True):
            t = threading.Thread(target=lambda: seen.append(self.store._conn is self.store._wconn))
            t.start()
            t.join(5)
        self.assertEqual(seen, [True])

    def test_page_reads_never_wait_for_another_threads_save(self):
        started, done = threading.Event(), threading.Event()

        def saver():
            with self.store._tx() as db:
                db.execute("UPDATE jobs SET title = title WHERE id = ?", (self.ids[1],))
                started.set()
                done.wait(5)
        t = threading.Thread(target=saver, name="jobwatch-apply-1")
        t.start()
        started.wait(5)
        try:
            with perf.measure() as timing, ReadScope(reader=True):
                t0 = time.perf_counter()
                self.assertEqual(len(self.store.latest_applications()), 1)
                self.store.stats()
                took = time.perf_counter() - t0
        finally:
            done.set()
            t.join(5)
        self.assertLess(took, 2.0)
        self.assertEqual(timing.lock, 0.0, "no wait for the main lock")

    def test_the_memo_follows_writes_of_other_threads(self):
        with ReadScope(reader=True):
            self.assertEqual(self.status(self.ids[0]), "NEEDS_HUMAN")
            t = threading.Thread(target=lambda: self.store.set_application(self.ids[0], "ERROR", "test"))
            t.start()
            t.join(5)
            self.assertEqual(self.status(self.ids[0]), "ERROR")

    def test_close_closes_both_connections(self):
        store = Store(Path(self.tmp) / "other.db")
        reader = store._rconn
        store.close()
        with self.assertRaises(sqlite3.ProgrammingError):
            reader.execute("SELECT 1")


class NoReader(unittest.TestCase):
    def test_without_a_second_connection_everything_is_as_before(self):
        tmp = tempfile.mkdtemp(prefix="jobwatch-noreader-")
        self.addCleanup(shutil.rmtree, tmp, True)
        with mock.patch.object(Store, "_open_reader", return_value=None):
            store = Store(Path(tmp) / "jobwatch.db")
        self.addCleanup(store.close)
        with ReadScope(reader=True):
            self.assertIs(store._conn, store._wconn)
            self.assertIs(store._lock, store._wlock)
            store.set_setting("k", 1)
            self.assertEqual(store.get_setting("k"), 1)

    def test_a_connection_that_cannot_open_falls_back(self):
        tmp = tempfile.mkdtemp(prefix="jobwatch-noreader-")
        self.addCleanup(shutil.rmtree, tmp, True)
        real = sqlite3.connect
        calls = []

        def connect(*a, **k):
            calls.append(1)
            if len(calls) > 1:
                raise sqlite3.OperationalError("unable to open database file")
            return real(*a, **k)
        with mock.patch("jobwatch.db.sqlite3.connect", connect):
            store = Store(Path(tmp) / "jobwatch.db")
        self.addCleanup(store.close)
        self.assertIsNone(store._rconn)
        with ReadScope(reader=True):
            self.assertIsNone(store.get_setting("k"))


if __name__ == "__main__":
    unittest.main()
