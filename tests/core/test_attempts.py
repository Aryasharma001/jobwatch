"""apply_attempts: the table behind the failure-reason tally (db.Store.add_attempt / attempts_since) and its migration."""
from __future__ import annotations

import os
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from jobwatch import db as dbmod
from jobwatch.db import Store

from tests.core.test_db import StoreCase, mk


class Attempts(StoreCase):
    def setUp(self):
        super().setUp()
        self.jid = self.add([mk(1)])[0]

    def test_round_trip(self):
        self.s.add_attempt(self.jid, "extension", "greenhouse", False, ["captcha", "missing_required:unknown question"],
                           ["Favourite colour?"], 1, 2, 3, 5)
        (row,) = self.s.attempts_since("")
        self.assertEqual({k: row[k] for k in ("job_id", "via", "vendor", "completed", "reasons", "questions", "req_done",
                                              "req_total", "all_done", "all_total")},
                         {"job_id": self.jid, "via": "extension", "vendor": "greenhouse", "completed": 0,
                          "reasons": ["captcha", "missing_required:unknown question"], "questions": ["Favourite colour?"],
                          "req_done": 1, "req_total": 2, "all_done": 3, "all_total": 5})
        self.assertRegex(row["time"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d$")

    def test_since_filters_by_time_and_lists_newest_first(self):
        for via in ("server", "extension"):
            self.s.add_attempt(self.jid, via, "lever", True, [], [], 0, 0, 0, 0)
        old = (datetime.now() - timedelta(days=40)).isoformat(timespec="seconds")
        self.s._conn.execute("UPDATE apply_attempts SET time=? WHERE via='server'", (old,))
        cutoff = (datetime.now() - timedelta(days=30)).isoformat(timespec="seconds")
        self.assertEqual([r["via"] for r in self.s.attempts_since(cutoff)], ["extension"])
        self.assertEqual([r["via"] for r in self.s.attempts_since("")], ["extension", "server"])

    def test_the_table_is_pruned_to_the_newest_rows(self):
        with mock.patch.object(dbmod, "_MAX_ATTEMPTS", 3):
            for _ in range(500):
                self.s.add_attempt(self.jid, "server", "", False, ["other"], [], 0, 0, 0, 0)
        ids = [r[0] for r in self.s._conn.execute("SELECT id FROM apply_attempts ORDER BY id")]
        self.assertEqual(ids, [498, 499, 500])

    def test_deleting_a_job_deletes_its_attempts(self):
        self.s.add_attempt(self.jid, "server", "", False, ["other"], [], 0, 0, 0, 0)
        self.s._conn.execute("DELETE FROM jobs WHERE id=?", (self.jid,))
        self.assertEqual(self.s.attempts_since(""), [])


class Migration(unittest.TestCase):
    def test_a_database_from_before_the_table_gets_it_and_keeps_its_data(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"JOBWATCH_HOME": tmp}):
            path = Path(tmp) / "old.db"
            s = Store(path)
            jid = s.upsert_jobs([mk(1)], [dbmod.Fit(tier="strong", score=80)])[0]
            s.set_application(jid, "NEEDS_HUMAN", "missing: x [unknown question]")
            s.close()
            c = sqlite3.connect(str(path))
            c.execute("DROP TABLE apply_attempts")
            c.execute("PRAGMA user_version=4")
            c.commit()
            c.close()
            s = Store(path)
            try:
                self.assertEqual(s._conn.execute("PRAGMA user_version").fetchone()[0], dbmod.SCHEMA_VERSION)
                self.assertEqual(s.attempts_since(""), [])
                self.assertEqual(s.get_job(jid)["app_status"], "NEEDS_HUMAN")
                s.add_attempt(jid, "server", "greenhouse", False, ["other"], [], 0, 0, 0, 0)
                self.assertEqual(len(s.attempts_since("")), 1)
            finally:
                s.close()
            s = Store(path)
            try:
                self.assertEqual(len(s.attempts_since("")), 1)
            finally:
                s.close()


if __name__ == "__main__":
    unittest.main()
