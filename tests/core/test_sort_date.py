"""jobs.sort_date for a posting that gives only its date: sorted by when jobwatch first saw it when that was within 36 hours
after the start of the date, so a Posted window in hours keeps a job first seen in that window; otherwise the date itself."""
from __future__ import annotations

import sqlite3
import unittest
from datetime import datetime, timedelta, timezone

from jobwatch import db as dbmod
from jobwatch.db import Store

from tests.core.test_db import StoreCase, mk

UTC_TEXT = "%Y-%m-%dT%H:%M:%SZ"


def local(utc: datetime) -> str:
    """The naive local time first_seen holds for this UTC instant."""
    return utc.astimezone().replace(tzinfo=None).isoformat(timespec="seconds")


def utc_text(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime(UTC_TEXT)


class Rule(unittest.TestCase):
    def test_first_seen_within_36_hours_after_the_date_starts(self):
        day = "2026-12-10T00:00:00Z"
        start = datetime(2026, 12, 10, tzinfo=timezone.utc)
        for seen, want in ((start, utc_text(start)), (start + timedelta(hours=20), utc_text(start + timedelta(hours=20))),
                           (start + timedelta(hours=36), utc_text(start + timedelta(hours=36))),
                           (start + timedelta(hours=36, minutes=1), day), (start - timedelta(minutes=1), day),
                           (start + timedelta(days=9), day)):
            with self.subTest(seen=seen):
                self.assertEqual(dbmod._sort_date(day, "date_only", local(seen)), want)

    def test_other_postings_are_unchanged(self):
        seen = local(datetime(2026, 12, 10, 5, tzinfo=timezone.utc))
        self.assertEqual(dbmod._sort_date("2026-12-10T01:00:00Z", "exact", seen), "2026-12-10T01:00:00Z")
        self.assertEqual(dbmod._sort_date("2026-12-10T00:00:00Z", "inferred", seen), "2026-12-10T00:00:00Z")
        self.assertEqual(dbmod._sort_date("", "unknown", seen), "2026-12-10T05:00:00Z")
        self.assertEqual(dbmod._sort_date("2026-12-10T00:00:00Z", "date_only", ""), "2026-12-10T00:00:00Z")


class Stored(StoreCase):
    def cols(self, jid):
        sql = "SELECT posted_ts, posted_conf, sort_date, first_seen FROM jobs WHERE id=?"
        return self.s._conn.execute(sql, (jid,)).fetchone()

    def since(self, hours):
        return (datetime.now() - timedelta(hours=hours)).isoformat(timespec="seconds")

    def test_an_hours_window_keeps_a_date_only_job_first_seen_on_its_day(self):
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        (jid,) = self.add([mk(1, posted=today)])
        r = self.cols(jid)
        self.assertEqual((r["posted_ts"], r["posted_conf"]), (today + "T00:00:00Z", "date_only"))
        self.assertEqual(r["sort_date"], dbmod._local_to_utc_text(r["first_seen"]))
        self.assertEqual([j["id"] for j in self.s.list_jobs(since=self.since(1))], [jid])

    def test_a_date_only_job_first_seen_days_later_keeps_its_date(self):
        old = (datetime.now(timezone.utc) - timedelta(days=3)).strftime("%Y-%m-%d")
        (jid,) = self.add([mk(1, posted=old)])
        self.assertEqual(self.cols(jid)["sort_date"], old + "T00:00:00Z")
        self.assertEqual(self.s.list_jobs(since=self.since(24)), [])
        self.assertEqual([j["id"] for j in self.s.list_jobs(since=self.since(24 * 7))], [jid])

    def test_an_exact_time_is_still_the_posting_time(self):
        five = datetime.now(timezone.utc) - timedelta(hours=5)
        (jid,) = self.add([mk(1, posted=five.strftime(UTC_TEXT))])
        self.assertEqual(self.cols(jid)["sort_date"], five.strftime(UTC_TEXT))
        self.assertEqual(self.s.list_jobs(since=self.since(1)), [])
        self.assertEqual([j["id"] for j in self.s.list_jobs(since=self.since(6))], [jid])

    def test_a_date_learned_later_follows_the_same_rule(self):
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        (jid,) = self.add([mk(1, posted="")])
        seen = dbmod._local_to_utc_text(self.cols(jid)["first_seen"])
        self.assertTrue(self.s.upgrade_job(jid, posted=today, posted_ts=today + "T00:00:00Z", posted_conf="date_only"))
        self.assertEqual(tuple(self.cols(jid))[:3], (today + "T00:00:00Z", "date_only", seen))

    def test_a_v8_database_gets_the_rule_once(self):
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        old = (datetime.now(timezone.utc) - timedelta(days=3)).strftime("%Y-%m-%d")
        fresh, stale = self.add([mk(1, posted=today), mk(2, posted=old)])
        path = self.s.path
        self.s.close()
        c = sqlite3.connect(str(path))
        c.execute("UPDATE jobs SET sort_date = posted_ts")
        c.execute("PRAGMA user_version=8")
        c.commit()
        c.close()
        for _ in range(2):
            s = Store(path)
            try:
                self.assertEqual(s._conn.execute("PRAGMA user_version").fetchone()[0], dbmod.SCHEMA_VERSION)
                rows = {r["id"]: r for r in s._conn.execute("SELECT id, sort_date, first_seen FROM jobs")}
                self.assertEqual(rows[fresh]["sort_date"], dbmod._local_to_utc_text(rows[fresh]["first_seen"]))
                self.assertEqual(rows[stale]["sort_date"], old + "T00:00:00Z")
            finally:
                s.close()


if __name__ == "__main__":
    unittest.main()
