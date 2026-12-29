"""perf.py: the store's timed lock (holder label set and cleared, waits counted per request), the request Timing, the slow-pages
list (ranked, rolling hour, per-page counts) and the one database save measurement."""
from __future__ import annotations

import shutil
import tempfile
import threading
import time
import unittest
from pathlib import Path

from jobwatch import perf
from jobwatch.db import Store


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="jobwatch-perf-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.store = Store(Path(self.tmp) / "jobwatch.db")
        self.addCleanup(self.store.close)


def slow_holder(store, started, hold_s):
    with store._lock:
        store._conn.execute("SELECT COUNT(*) FROM jobs WHERE title = ?", ("x",)).fetchone()
        started.set()
        time.sleep(hold_s)


def slow_writer(store, started, hold_s):
    with store._tx() as db:
        db.execute("INSERT INTO settings(key, value) VALUES('perf_test', '1') ON CONFLICT(key) DO UPDATE SET value='2'")
        started.set()
        time.sleep(hold_s)


class TimedLockTest(Base):
    def test_the_holder_label_is_set_while_held_and_cleared_on_release(self):
        lock = self.store._lock
        self.assertIsInstance(lock, perf.TimedLock)
        self.assertIsNone(lock.holder())
        with lock:
            with lock:                                   # reentrant: the label stays the outer one
                self.store._conn.execute("SELECT 1").fetchone()
                h = lock.holder()
        self.assertEqual((h["thread"], h["what"], h["sql"]), (threading.current_thread().name,
                                                              "test_the_holder_label_is_set_while_held_and_cleared_on_release",
                                                              "SELECT 1"))
        self.assertIsNone(lock.holder())
        self.assertEqual(lock.sql, "")
        self.store.get_setting("k")                      # a Store method names itself
        self.assertIsNone(lock.holder())

    def test_a_long_wait_records_who_held_the_lock_and_what_it_ran(self):
        for fn, what, sql in ((slow_holder, "slow_holder", "SELECT COUNT(*) FROM jobs WHERE title = ?"),
                              (slow_writer, "slow_writer", "INSERT INTO settings(key, value) VALUES('perf_test', '1') ON")):
            with self.subTest(holder=what):
                started = threading.Event()
                t = threading.Thread(target=fn, args=(self.store, started, 0.35), name="jobwatch-apply-7")
                t.start()
                started.wait(5)
                with perf.measure() as timing:
                    self.store.get_setting("k")
                t.join(5)
                self.assertGreaterEqual(timing.lock, 0.25)
                self.assertEqual(len(timing.waits), 1)
                w = timing.waits[0]
                self.assertEqual((w["thread"], w["what"], w["sql"]), ("jobwatch-apply-7", what, sql[:60]))
                self.assertGreaterEqual(w["held"], 0.3)
                self.assertEqual(perf.thread_words(w["thread"]), "apply worker 7")
                self.assertIsNone(self.store._lock.holder())

    def test_db_time_and_sql_calls_count_only_inside_measure(self):
        self.store.get_setting("k")
        with perf.measure() as t:
            self.store.get_setting("a")
            self.store.set_setting("b", 1)
            for _ in self.store._conn.execute("SELECT key FROM settings"):
                pass
        self.assertGreater(t.db, 0)
        self.assertEqual(t.sql, 1 + 3 + 1, "get_setting, BEGIN + INSERT + COMMIT, the SELECT")
        self.assertEqual(t.lock, 0.0)
        self.assertEqual(t.waits, [])
        self.assertIsNone(perf.current())
        split = t.split(1.0)
        self.assertAlmostEqual(split["render"], 1.0 - t.db)
        self.assertRegex(perf.server_timing(split), r"^lock;dur=0\.0, db;dur=[0-9.]+, render;dur=[0-9.]+, total;dur=1000\.0$")

    def test_other_threads_add_nothing_to_a_request(self):
        with perf.measure() as t:
            th = threading.Thread(target=lambda: [self.store.get_setting("x") for _ in range(20)])
            th.start()
            th.join(5)
        self.assertEqual(t.sql, 0)


class SlowPagesTest(unittest.TestCase):
    def setUp(self):
        self.now = 1_000_000.0
        self.slow = perf.SlowPages(keep=3, window_s=3600, slow_s=1.0, clock=lambda: self.now)

    def note(self, page, total, **kw):
        self.slow.note(page, {"lock": kw.get("lock", 0.0), "db": 0.1, "render": 0.1, "total": total}, 10, 2048,
                       kw.get("waits", []), kw.get("ctx"))

    def test_keeps_the_slowest_ranked_and_counts_slow_pages_per_page(self):
        for page, total in (("/", 0.2), ("/needs-you", 2.5), ("/jobs?q", 0.4), ("/needs-you", 1.2), ("/", 3.0), ("/", 0.1)):
            self.note(page, total)
        worst, per = self.slow.snapshot()
        ranked = [(r["page"], r["split"]["total"]) for r in worst]
        self.assertEqual(ranked, [("/", 3.0), ("/needs-you", 2.5), ("/needs-you", 1.2)])
        self.assertEqual(per, {"/": (3, 1), "/needs-you": (2, 2), "/jobs?q": (1, 0)})
        self.assertTrue(self.slow.wants(1.3))
        self.assertFalse(self.slow.wants(1.1))

    def test_an_hour_later_the_old_pages_are_gone(self):
        self.note("/", 5.0)
        self.now += 1800
        self.note("/jobs", 0.3)
        self.now += 1801
        worst, per = self.slow.snapshot()
        self.assertEqual([r["page"] for r in worst], ["/jobs"])
        self.assertEqual(per, {"/jobs": (1, 0)})
        self.now += 3600
        self.assertEqual(self.slow.snapshot(), ([], {}))
        self.assertIn("No page was shown in the last hour.", self.slow.text())

    def test_the_text_says_where_the_time_went_in_plain_words(self):
        waits = [{"thread": "jobwatch-apply-2", "what": "set_application", "sql": "INSERT INTO applications(job_id, status",
                  "waited": 1.6, "held": 1.7}]
        ctx = {"checking": True, "applying": 2, "jobs": 12244, "applications": 2921}
        self.note("/needs-you", 2.4, lock=1.8, waits=waits, ctx=ctx)
        text = "\n".join(self.slow.text())
        self.assertIn("/needs-you took 2.40 s: waited 1.80 s for the database, 100 ms inside the database (10 queries), "
                      "100 ms building the page; 2 KB.", text)
        self.assertIn('It waited 1.60 s while apply worker 2 used the database (set_application: '
                      '"INSERT INTO applications(job_id, status") for 1.70 s.', text)
        self.assertIn("Meanwhile a job check was running and 2 jobs were being applied to.", text)
        self.assertIn("The database then held 12,244 jobs and 2,921 applications.", text)
        self.assertIn("Slow pages per page in the last hour: /needs-you 1 of 1", text)

    def test_route_names_keep_query_names_and_drop_values(self):
        import re
        from jobwatch.web.routing import Route
        routes = [Route("GET", "/jobs", None), Route("GET", re.compile(r"/job/(\d+)"), None)]
        self.assertEqual(perf.route_name("/jobs", {"q": ["Secret Title"], "tier": ["strong"]}, routes), "/jobs?q&tier")
        self.assertEqual(perf.route_name("/job/42", {}, routes), "/job/<...>")
        self.assertEqual(perf.route_name("/nope", {"x y": ["1"]}, routes), "(unknown page)")

    def test_sizes_are_read_at_most_once_a_minute(self):
        calls = []
        read = lambda: calls.append(1) or (5, 2)     # noqa: E731
        self.assertEqual(self.slow.sizes(read), (5, 2))
        self.assertEqual(self.slow.sizes(read), (5, 2))
        self.assertEqual(len(calls), 1)


class SaveSpeedTest(Base):
    def test_one_save_is_measured_once_per_process(self):
        perf._SAVE.clear()
        self.addCleanup(perf._SAVE.clear)
        s = perf.save_speed(self.store)
        self.assertEqual(set(s), {"waited", "write", "save"})
        self.assertTrue(all(v >= 0 for v in s.values()))
        self.assertIsNotNone(self.store.get_setting("diagnostics_save_probe"))
        self.assertIs(perf.save_speed(self.store), s)
        lines = perf.speed_text(self.store)
        self.assertTrue(lines[0].startswith("A database save takes "))
        self.assertTrue(lines[1].startswith("File sizes: database "))


if __name__ == "__main__":
    unittest.main()
