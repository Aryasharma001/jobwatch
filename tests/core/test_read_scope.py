"""db.ReadScope / Store.memo: one read of the queue snapshot per page render on the page's own thread, a fresh read after any
write, copies for every caller, nothing seen by other threads, and exactly today's behaviour outside a scope."""
from __future__ import annotations

import os
import shutil
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from jobwatch import engine, queuesets
from jobwatch.db import ReadScope, Store
from jobwatch.models import Fit, Job

LATEST_SQL = "SELECT a.id AS app_id"


class Counted(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="jobwatch-scope-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.store = Store(Path(self.tmp) / "jobwatch.db")
        self.addCleanup(self.store.close)
        jobs = [Job(source="greenhouse", company="Acme Corp", token="acme", id=str(i), title="Backend Engineer %d" % i,
                    location="Remote", url="https://example.com/acme/%d" % i) for i in range(4)]
        self.ids = self.store.upsert_jobs(jobs, [Fit("strong", 90)] * len(jobs))
        for jid, status in zip(self.ids, ("NEEDS_HUMAN", "SUBMITTED", "QUEUED", "FILLED")):
            self.store.set_application(jid, status, "test")
        self.reads = 0
        self.statements = []
        for conn in (self.store._wconn, self.store._rconn):     # both connections: a GET page reads on the second
            if conn is not None:
                conn.set_trace_callback(self._trace)

    def _trace(self, sql):
        self.statements.append(sql)
        if LATEST_SQL in sql:
            self.reads += 1

    def status_of(self, rows, jid):
        return next(r["status"] for r in rows if r["job_id"] == jid)


class MemoTest(Counted):
    def test_outside_a_scope_every_call_reads(self):
        a = self.store.latest_applications()
        b = self.store.latest_applications()
        self.assertEqual(self.reads, 2)
        self.assertEqual(a, b)
        self.assertIsNot(a, b)
        self.assertFalse(ReadScope.active())

    def test_inside_a_scope_one_read_and_each_caller_gets_its_own_copy(self):
        with ReadScope():
            self.assertTrue(ReadScope.active())
            a = self.store.latest_applications()
            a[0]["status"] = "CHANGED"
            a.append({"job_id": -1})
            b = self.store.latest_applications()
            self.assertEqual(self.reads, 1)
            self.assertNotIn("CHANGED", [r["status"] for r in b])
            self.assertEqual(len(b), 4)
            self.assertIsNot(a[1], b[1])
        self.assertFalse(ReadScope.active())
        self.store.latest_applications()
        self.assertEqual(self.reads, 2, "the scope's memo is gone once it ends")

    def test_every_write_path_drops_the_memo(self):
        first, second = self.ids[0], self.ids[1]
        writes = [
            ("set_application", lambda: self.store.set_application(first, "ERROR", "test")),
            ("set_job_state", lambda: self.store.set_job_state(first, "dismissed")),
            ("set_setting", lambda: self.store.set_setting("k", 1)),
            ("log_event", lambda: self.store.log_event("info", "a line")),
            ("add_application_event", lambda: self.store.add_application_event(first, "you", "queued", "text")),
            ("set_verdicts_by_key (executemany)", lambda: self.store.set_verdicts_by_key(
                {self.store.get_job(second)["key"]: ("alert", "why")})),
            ("_tx", lambda: self._in_tx("UPDATE jobs SET title='Changed' WHERE id=%d" % second)),
            ("raw connection", lambda: self.store._conn.execute("UPDATE jobs SET company='Globex' WHERE id=?", (second,))),
            ("raw DELETE", lambda: self.store._conn.execute("DELETE FROM applications WHERE job_id=? AND status='SUBMITTED'",
                                                            (second,))),
        ]
        with ReadScope():
            self.store.latest_applications()
            n = self.reads
            for name, write in writes:
                with self.subTest(write=name):
                    write()
                    rows = self.store.latest_applications()
                    self.assertEqual(self.reads, n + 1, "%s must drop the memo" % name)
                    n = self.reads
                    self.assertEqual(rows, self.store._read_latest_applications())
                    self.reads -= 1
                    self.store.latest_applications()
                    self.assertEqual(self.reads, n, "and the next read is shared again")
        with ReadScope():
            self.assertEqual(self.status_of(self.store.latest_applications(), self.ids[3]), "FILLED")
            self.store.set_application(self.ids[3], "SUBMITTED", "test")
            self.assertEqual(self.status_of(self.store.latest_applications(), self.ids[3]), "SUBMITTED")

    def _in_tx(self, sql):
        with self.store._tx() as db:
            db.execute(sql)

    def test_a_rolled_back_write_is_not_served_from_a_stale_memo(self):
        with ReadScope():
            self.store.latest_applications()
            with self.assertRaises(RuntimeError):
                with self.store._tx() as db:
                    db.execute("UPDATE applications SET status='ERROR'")
                    raise RuntimeError("abort")
            rows = self.store.latest_applications()
        self.assertEqual(self.status_of(rows, self.ids[1]), "SUBMITTED")

    def test_other_threads_never_see_a_scope(self):
        seen = {}

        def other(name, scoped):
            reads_before = self.reads
            if scoped:
                with ReadScope():
                    rows = [self.store.latest_applications(), self.store.latest_applications()]
            else:
                rows = [self.store.latest_applications(), self.store.latest_applications()]
            seen[name] = (ReadScope.active(), self.reads - reads_before, rows[0])

        with ReadScope():
            mine = self.store.latest_applications()
            mine[0]["status"] = "ONLY MINE"
            for name, scoped in (("plain", False), ("scoped", True)):
                t = threading.Thread(target=other, args=(name, scoped))
                t.start()
                t.join(10)
            self.assertEqual(self.reads, 1 + 2 + 1, "one read here, two in the plain thread, one in its own scope")
            self.assertEqual(seen["plain"][:2], (False, 2))
            self.assertEqual(seen["scoped"][:2], (False, 1))
            self.assertNotIn("ONLY MINE", [r["status"] for r in seen["plain"][2]])
            self.store.latest_applications()
            self.assertEqual(self.reads, 4, "the other threads did not end or replace this scope")

    def test_a_write_on_another_thread_drops_the_memo_too(self):
        with ReadScope():
            self.store.latest_applications()
            t = threading.Thread(target=lambda: self.store.set_application(self.ids[0], "ERROR", "test"))
            t.start()
            t.join(10)
            self.assertEqual(self.status_of(self.store.latest_applications(), self.ids[0]), "ERROR")
        self.assertEqual(self.reads, 2)

    def test_nested_scopes_share_the_outer_memo(self):
        with ReadScope():
            self.store.latest_applications()
            with ReadScope():
                self.store.latest_applications()
            self.assertTrue(ReadScope.active())
            self.store.latest_applications()
        self.assertEqual(self.reads, 1)

    def test_two_stores_keep_their_own_reads(self):
        other = Store(Path(self.tmp) / "other.db")
        self.addCleanup(other.close)
        with ReadScope():
            self.assertEqual(len(self.store.latest_applications()), 4)
            self.assertEqual(other.latest_applications(), [])


class SettingsMemoTest(Counted):
    def _setting_reads(self):
        return sum(1 for sql in self.statements if "FROM settings WHERE key" in sql)

    def test_a_scope_reads_each_setting_once_and_hands_out_fresh_values(self):
        self.store.set_setting("filters", {"words": ["a"]})
        self.statements.clear()
        with ReadScope():
            first = self.store.get_setting("filters")
            first["words"].append("changed")
            second = self.store.get_setting("filters")
            self.assertEqual(self.store.get_setting("missing", "dflt"), "dflt")
            self.assertEqual(self.store.get_setting("missing", "dflt"), "dflt")
            self.assertEqual(self._setting_reads(), 2, "one read per key")
            self.assertEqual(second, {"words": ["a"]})
            self.store.set_setting("filters", {"words": ["b"]})
            self.assertEqual(self.store.get_setting("filters"), {"words": ["b"]}, "a write drops it")
        self.statements.clear()
        self.store.get_setting("filters")
        self.store.get_setting("filters")
        self.assertEqual(self._setting_reads(), 2, "outside a scope every call reads")

    def test_a_memo_hit_does_not_wait_for_the_lock(self):
        import time
        with ReadScope():
            self.store.latest_applications()
            self.store.get_setting("k")
            started, done = threading.Event(), threading.Event()

            def hold():
                with self.store._lock:
                    started.set()
                    done.wait(5)
            t = threading.Thread(target=hold)
            t.start()
            started.wait(5)
            t0 = time.perf_counter()
            self.store.latest_applications()
            self.store.get_setting("k")
            took = time.perf_counter() - t0
            done.set()
            t.join(5)
        self.assertLess(took, 1.0, "served from the memo while another thread held the lock")


class QueueSetsMemoTest(Counted):
    def setUp(self):
        super().setUp()
        self.live = {self.ids[2]}
        for target, value in ((engine.APPLY, "live_ids"), (engine, "ext_waiting_ids")):
            p = mock.patch.object(target, value, (lambda: set(self.live)) if value == "live_ids" else (lambda store: []))
            p.start()
            self.addCleanup(p.stop)
        self.builds = 0
        real = queuesets._queue_sets

        def counted(*a, **k):
            self.builds += 1
            return real(*a, **k)
        p = mock.patch.object(queuesets, "_queue_sets", counted)
        p.start()
        self.addCleanup(p.stop)

    def test_built_once_per_scope_and_copied(self):
        plain = queuesets.queue_sets(self.store)
        with ReadScope():
            a = queuesets.queue_sets(self.store)
            a.rows[0]["chip"] = "CHANGED"
            a.chips["QUEUED"] = 99
            b = engine.queue_sets(self.store)
        self.assertEqual(self.builds, 2)
        self.assertEqual(self.reads, 2)
        self.assertEqual(b, plain)
        self.assertEqual((b.needs_you_ids, b.queued_ids, b.chips["QUEUED"]), ((self.ids[0],), (self.ids[2],), 1))

    def test_a_change_of_the_live_jobs_or_a_write_builds_again(self):
        with ReadScope():
            self.assertEqual(queuesets.queue_sets(self.store).stalled_ids, ())
            self.live.clear()
            self.assertEqual(queuesets.queue_sets(self.store).stalled_ids, (self.ids[2],), "the job left the apply queue")
            self.assertEqual(self.reads, 1, "the store was not read again for it")
            self.store.set_application(self.ids[0], "SUBMITTED", "test")
            self.assertEqual(queuesets.queue_sets(self.store).needs_you_ids, ())
            self.assertEqual(queuesets.queue_sets(self.store, live=[self.ids[2]]).stalled_ids, ())
        self.assertEqual(self.builds, 4)

    def test_outside_a_scope_it_builds_every_time(self):
        queuesets.queue_sets(self.store)
        queuesets.queue_sets(self.store)
        self.assertEqual((self.builds, self.reads), (2, 2))


if __name__ == "__main__":
    os.environ.setdefault("JOBWATCH_NO_OS_NOTIFY", "1")
    unittest.main()
