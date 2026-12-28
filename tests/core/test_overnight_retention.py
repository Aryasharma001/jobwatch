"""Retention for a long night: the application log keeps every job's answers and confirmation, warnings outlive info lines in the
events log, per-field progress lines are not stored, attempts keep a whole night. Temp home, no network."""
from __future__ import annotations

import os
import tempfile
import unittest
from datetime import datetime, timedelta
from unittest import mock

from jobwatch import db as dbmod
from jobwatch.db import Store
from jobwatch.models import Fit, Job


def mk(i):
    return Job(source="greenhouse", company=f"Firm {i}", token="firm", id=str(i), title="Software Engineer",
               url=f"https://example.com/firm/{i}")


class RetentionCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        env = mock.patch.dict(os.environ, {"JOBWATCH_HOME": self._tmp.name})
        env.start()
        self.addCleanup(env.stop)
        self.s = Store()
        self.addCleanup(self.s.close)

    def add(self, n):
        return self.s.upsert_jobs([mk(i) for i in range(1, n + 1)], [Fit(tier="strong", score=80) for _ in range(n)])

    def count(self, where="1=1", args=()):
        return self.s._conn.execute(f"SELECT COUNT(*) FROM application_events WHERE {where}", args).fetchone()[0]


class ApplicationLog(RetentionCase):
    def test_a_night_of_3000_jobs_keeps_the_first_jobs_answers_and_confirmation(self):
        ids = self.add(3000)
        for jid in ids:                       # about 7 rows per submitted job, as the server runner writes them
            for kind in ("queued", "started", "opened"):
                self.s.add_application_event(jid, "server", kind, kind)
            self.s.add_application_event(jid, "server", "answer_summary", "answers", {"rows": [{"label": "Notice period"}]})
            self.s.add_application_event(jid, "server", "unconfirmed", "submitting")
            self.s.add_application_event(jid, "server", "submitted", "submitted")
            self.s.add_application_event(jid, "server", "confirmation", "the page confirmed the application")
        self.assertEqual(self.count(), 21000)
        kinds = [e["kind"] for e in self.s.application_events(ids[0])]
        self.assertIn("answer_summary", kinds)
        self.assertIn("confirmation", kinds)

    def test_the_per_job_cap_stays_200(self):
        self.assertEqual(dbmod._MAX_APP_EVENTS_PER_JOB, 200)
        (jid,) = self.add(1)
        for i in range(250):
            self.s.add_application_event(jid, "server", "queued", f"e{i}")
        got = [e["text"] for e in self.s.application_events(jid)]
        self.assertEqual(got, [f"e{i}" for i in range(50, 250)])

    def test_limits_hold_a_night_of_10000_jobs(self):
        self.assertGreaterEqual(dbmod._APP_EVENTS_SOFT_CAP, 10000 * 7 * 4)   # several such nights
        self.assertGreater(dbmod._MAX_APP_EVENTS, dbmod._APP_EVENTS_SOFT_CAP)
        self.assertEqual(dbmod._APP_EVENTS_KEEP_DAYS, 60)

    def test_age_prune_drops_old_rows_of_finished_jobs_only(self):
        done, waiting, recent = self.add(3)
        for jid in (done, waiting, recent):
            for i in range(3):
                self.s.add_application_event(jid, "server", "queued", f"{jid}-{i}")
        self.s._conn.execute("UPDATE jobs SET app_status='SUBMITTED' WHERE id IN (?, ?)", (done, recent))
        self.s._conn.execute("UPDATE jobs SET app_status='NEEDS_HUMAN' WHERE id=?", (waiting,))
        old = (datetime.now() - timedelta(days=70)).isoformat(timespec="seconds")
        self.s._conn.execute("UPDATE application_events SET time=? WHERE job_id IN (?, ?)", (old, done, waiting))
        with self.s._tx() as db:
            Store._prune_app_events_locked(db)
        self.assertEqual(self.s.application_events(done), [])
        self.assertEqual(len(self.s.application_events(waiting)), 3)
        self.assertEqual(len(self.s.application_events(recent)), 3)

    def test_age_prune_runs_by_itself_every_few_hundred_rows(self):
        a, b = self.add(2)
        self.s._conn.execute("UPDATE jobs SET app_status='SUBMITTED'")
        self.s.add_application_event(a, "server", "queued", "old")
        old = (datetime.now() - timedelta(days=61)).isoformat(timespec="seconds")
        self.s._conn.execute("UPDATE application_events SET time=?", (old,))
        with mock.patch.object(dbmod, "_APP_EVENTS_PRUNE_EVERY", 10):
            for i in range(12):
                self.s.add_application_event(b, "server", "queued", f"new {i}")
        self.assertEqual(self.s.application_events(a), [])
        self.assertEqual(len(self.s.application_events(b)), 12)

    def test_over_the_soft_cap_the_oldest_rows_of_finished_jobs_go_first(self):
        waiting, *done = self.add(6)
        self.s._conn.execute("UPDATE jobs SET app_status='SUBMITTED'")
        self.s._conn.execute("UPDATE jobs SET app_status='NEEDS_HUMAN' WHERE id=?", (waiting,))
        with mock.patch.object(dbmod, "_APP_EVENTS_SOFT_CAP", 100), mock.patch.object(dbmod, "_APP_EVENTS_PRUNE_EVERY", 50):
            for i in range(20):
                self.s.add_application_event(waiting, "server", "queued", f"w{i}")
            for i in range(280):
                self.s.add_application_event(done[i % 5], "server", "queued", f"d{i}")
        self.assertEqual(len(self.s.application_events(waiting)), 20)          # the oldest rows, but its job is open
        left = sorted(int(e["text"][1:]) for j in done for e in self.s.application_events(j))
        self.assertLessEqual(self.count(), 100 + 50)
        self.assertEqual(left, list(range(280 - len(left), 280)))                # what is left is the newest


class EventsLog(RetentionCase):
    def test_a_warning_outlives_a_night_of_info_lines(self):
        self.s.log_event("warn", "apply watchdog: job 7 took longer than 5 min, its slot goes to the next job")
        with mock.patch.object(dbmod, "_MAX_EVENTS", 100):
            for i in range(1100):
                self.s.log_event("info", f"auto apply: queued {i} waiting job(s)")
        msgs = [e["message"] for e in self.s.recent_events(10000)]
        self.assertIn("apply watchdog: job 7 took longer than 5 min, its slot goes to the next job", msgs)
        self.assertLessEqual(len(msgs), 1 + 600)

    def test_per_field_progress_lines_are_not_stored(self):
        for msg in ("filled 'Email' (profile: email)", "answered 'City' from profile", "ticked 'I agree' (rule)",
                    "opening https://example.com/acme/1", "opened the application form at https://example.com/a",
                    "filled 9/12 fields; screenshot: /tmp/x.png"):
            self.s.log_event("info", msg)
        self.s.log_event("info", "auto apply: queued 3 waiting job(s)")
        self.s.log_event("warn", "filled 'Email' but it did not stick")
        self.assertEqual([e["message"] for e in self.s.recent_events()],
                         ["filled 'Email' but it did not stick", "auto apply: queued 3 waiting job(s)"])


class Attempts(RetentionCase):
    def test_a_night_of_attempts_is_kept_and_read_in_a_range(self):
        self.assertGreaterEqual(dbmod._MAX_ATTEMPTS, 20000)
        (jid,) = self.add(1)
        for v in ("greenhouse", "lever", "lever"):
            self.s.add_attempt(jid, "server", v, v == "greenhouse", [], [], 0, 0, 0, 0)
        old = (datetime.now() - timedelta(days=2)).isoformat(timespec="seconds")
        self.s._conn.execute("UPDATE apply_attempts SET time=? WHERE vendor='greenhouse'", (old,))
        mid = (datetime.now() - timedelta(days=1)).isoformat(timespec="seconds")
        self.assertEqual([r["vendor"] for r in self.s.attempts_since("", mid)], ["greenhouse"])
        self.assertEqual(len(self.s.attempts_since(mid)), 2)
        self.assertEqual(len(self.s.attempts_since("", limit=1)), 1)


if __name__ == "__main__":
    unittest.main()
