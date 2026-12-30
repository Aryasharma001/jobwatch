"""The jobs columns outcome, outcome_at and outcome_note (schema v8) stay so older databases keep opening, but nothing records,
counts or exports them any more: the recorded outcomes were removed on 2026-12-29 (docs/MVP.md). Also Store.latest_since."""
from __future__ import annotations

import csv
import importlib
import sqlite3
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from jobwatch.db import SCHEMA_VERSION, Store

from tests.core.test_db import StoreCase, mk

HEADER = ["time", "company", "title", "location", "url", "fit", "status", "note", "last_event"]


def backdate(store: Store, job_id: int, days: float) -> None:
    when = (datetime.now() - timedelta(days=days)).isoformat(timespec="seconds")
    store._conn.execute("UPDATE applications SET time=? WHERE job_id=?", (when, job_id))


class Columns(StoreCase):
    def test_a_v7_database_gains_the_columns_and_keeps_its_rows(self):
        (jid,) = self.add([mk(1)])
        self.s.set_application(jid, "SUBMITTED", "kept")
        path = self.s.path
        self.s.close()
        c = sqlite3.connect(str(path))
        for col in ("outcome", "outcome_at", "outcome_note"):
            c.execute(f"ALTER TABLE jobs DROP COLUMN {col}")
        c.execute("PRAGMA user_version=7")
        c.commit()
        c.close()
        for _ in range(2):
            s = Store(path)
            try:
                cols = {r["name"] for r in s._conn.execute("PRAGMA table_info(jobs)")}
                self.assertLessEqual({"outcome", "outcome_at", "outcome_note"}, cols)
                self.assertEqual(s._conn.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSION)
                self.assertEqual([h["note"] for h in s.application_history(jid)], ["kept"])
            finally:
                s.close()

    def test_an_outcome_recorded_before_the_removal_stays_in_the_database_and_is_never_exported(self):
        (jid,) = self.add([mk(1)])
        self.s.set_application(jid, "SUBMITTED", "sent")
        self.s._conn.execute("UPDATE jobs SET outcome='interview', outcome_at='2026-12-01T10:00:00', outcome_note='x' WHERE id=?",
                             (jid,))
        self.assertEqual(self.s.get_job(jid)["outcome"], "interview")
        out = Path(self._tmp.name) / "t.csv"
        self.s.export_tracker_csv(out)
        with open(out, newline="", encoding="utf-8-sig") as f:
            rows = list(csv.reader(f))
        self.assertEqual(rows[0], HEADER)
        self.assertEqual([len(r) for r in rows], [len(HEADER)] * 2)
        self.assertNotIn("interview", out.read_text(encoding="utf-8-sig"))
        self.assertNotIn("2026-12-01", out.read_text(encoding="utf-8-sig"))

    def test_nothing_records_or_counts_an_outcome_any_more(self):
        for name in ("set_outcome", "count_no_reply", "applied_for_insights"):
            self.assertFalse(hasattr(Store, name), name)
        with self.assertRaises(ImportError):
            importlib.import_module("jobwatch.outcomes")


class LatestSince(StoreCase):
    def test_latest_since_lists_only_jobs_that_moved(self):
        a, b = self.add([mk(1), mk(2)])
        self.s.set_application(a, "QUEUED", "")
        self.s.set_application(a, "SKIPPED", "posting is closed")
        self.s.set_application(b, "SUBMITTED", "sent")
        backdate(self.s, b, 2)
        since = (datetime.now() - timedelta(days=1)).isoformat(timespec="seconds")
        self.assertEqual([(r["job_id"], r["status"], r["note"]) for r in self.s.latest_since(since)],
                         [(a, "SKIPPED", "posting is closed")])


if __name__ == "__main__":
    unittest.main()
