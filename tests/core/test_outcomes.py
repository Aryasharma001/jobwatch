"""Application outcomes in the store (Store.set_outcome, count_no_reply, latest_since, the v8 migration, the CSV columns) and the
pure helpers of jobwatch.outcomes."""
from __future__ import annotations

import csv
import sqlite3
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from jobwatch import outcomes
from jobwatch.db import Store

from tests.core.test_db import StoreCase, mk


def backdate(store: Store, job_id: int, days: float) -> None:
    when = (datetime.now() - timedelta(days=days)).isoformat(timespec="seconds")
    store._conn.execute("UPDATE applications SET time=? WHERE job_id=?", (when, job_id))


class Migration(StoreCase):
    def test_a_v7_database_gains_the_outcome_columns_and_keeps_its_rows(self):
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
                self.assertEqual(s._conn.execute("PRAGMA user_version").fetchone()[0], 8)
                self.assertEqual(s.get_job(jid)["outcome"], "")
                self.assertEqual([h["note"] for h in s.application_history(jid)], ["kept"])
            finally:
                s.close()


class SetOutcome(StoreCase):
    def test_set_change_and_clear_for_a_submitted_job(self):
        (jid,) = self.add([mk(1)])
        self.s.set_application(jid, "SUBMITTED", "sent")
        self.assertTrue(self.s.set_outcome(jid, "interview", "  call with Test User \n"))
        j = self.s.get_job(jid)
        self.assertEqual((j["outcome"], j["outcome_note"]), ("interview", "call with Test User"))
        self.assertEqual(j["outcome_at"][:10], datetime.now().strftime("%Y-%m-%d"))
        self.assertTrue(self.s.set_outcome(jid, "offer"))
        self.assertEqual(self.s.get_job(jid)["outcome"], "offer")
        self.assertTrue(self.s.set_outcome(jid, ""))
        j = self.s.get_job(jid)
        self.assertEqual((j["outcome"], j["outcome_at"], j["outcome_note"]), ("", "", ""))
        events = [(e["via"], e["kind"], e["text"]) for e in self.s.application_events(jid) if e["kind"] == "outcome"]
        self.assertEqual(events, [("you", "outcome", "what happened: Interview"), ("you", "outcome", "what happened: Offer"),
                                  ("you", "outcome", "what happened: cleared")])
        self.assertEqual(self.s.get_job(jid)["app_status"], "SUBMITTED")

    def test_unconfirmed_and_applied_by_hand_may_be_set(self):
        a, b = self.add([mk(1), mk(2)])
        self.s.set_application(a, "UNCONFIRMED", "no confirmation")
        self.s.set_job_state(b, "applied_manually")
        self.assertTrue(self.s.set_outcome(a, "rejected"))
        self.assertTrue(self.s.set_outcome(b, "withdrawn"))

    def test_refused_for_a_job_that_was_not_applied_to(self):
        a, b, c = self.add([mk(1), mk(2), mk(3)])
        self.s.set_application(b, "NEEDS_HUMAN", "missing: Salary")
        self.s.set_application(c, "SUBMITTED", "sent")
        self.s.set_application(c, "ERROR", "later run failed")
        for jid in (a, b, c):
            self.assertFalse(self.s.set_outcome(jid, "interview"), jid)
            self.assertEqual(self.s.get_job(jid)["outcome"], "", jid)
            self.assertFalse(self.s.set_outcome(jid, ""), jid)
            self.assertEqual([e for e in self.s.application_events(jid) if e["kind"] == "outcome"], [], jid)

    def test_unknown_outcome_and_unknown_job_raise(self):
        (jid,) = self.add([mk(1)])
        self.s.set_application(jid, "SUBMITTED", "sent")
        with self.assertRaises(ValueError):
            self.s.set_outcome(jid, "hired")
        with self.assertRaises(ValueError):
            self.s.set_outcome(jid + 99, "offer")
        self.assertEqual(self.s.get_job(jid)["outcome"], "")

    def test_note_is_cut_and_upsert_keeps_the_outcome(self):
        (jid,) = self.add([mk(1)])
        self.s.set_application(jid, "SUBMITTED", "sent")
        self.s.set_outcome(jid, "interview", "x" * 500)
        self.assertEqual(len(self.s.get_job(jid)["outcome_note"]), outcomes.NOTE_MAX)
        self.add([mk(1)])
        self.assertEqual(self.s.get_job(jid)["outcome"], "interview")

    def test_latest_applications_carry_the_outcome(self):
        (jid,) = self.add([mk(1)])
        self.s.set_application(jid, "SUBMITTED", "sent")
        self.s.set_outcome(jid, "offer")
        (row,) = self.s.latest_applications()
        self.assertEqual(row["outcome"], "offer")
        self.assertTrue(row["outcome_at"])


class Csv(StoreCase):
    def test_outcome_columns_come_last_with_the_date(self):
        a, b = self.add([mk(1), mk(2)])
        self.s.set_application(a, "SUBMITTED", "sent")
        self.s.set_application(b, "FILLED", "filled")
        self.s.set_outcome(a, "rejected")
        out = Path(self._tmp.name) / "t.csv"
        self.s.export_tracker_csv(out)
        with open(out, newline="", encoding="utf-8-sig") as f:
            rows = list(csv.reader(f))
        self.assertEqual(rows[0], ["time", "company", "title", "location", "url", "fit", "status", "note", "last_event", "outcome",
                                   "outcome_date"])
        by_status = {r[6]: r for r in rows[1:]}
        self.assertEqual(by_status["SUBMITTED"][9:], ["rejected", datetime.now().strftime("%Y-%m-%d")])
        self.assertEqual(by_status["SUBMITTED"][8], "what happened: Rejected")
        self.assertEqual(by_status["FILLED"][9:], ["", ""])


class NoReplyAndActivity(StoreCase):
    def test_count_no_reply_threshold_outcome_and_dismissed(self):
        a, b, c, d, e = self.add([mk(i) for i in range(1, 6)])
        for jid in (a, b, c, d):
            self.s.set_application(jid, "SUBMITTED", "sent")
        self.s.set_application(e, "UNCONFIRMED", "no confirmation")
        for jid, days in ((a, 12), (b, 9), (c, 15), (d, 11), (e, 10.5)):
            backdate(self.s, jid, days)
        self.s.set_outcome(c, "interview")
        self.s.reject_job(d)
        cut = outcomes.cutoff(10, datetime.now().timestamp())
        self.assertEqual(self.s.count_no_reply(cut), 2)          # a and e; b too recent, c has an outcome, d not interested
        self.assertEqual(self.s.count_no_reply(outcomes.cutoff(8, datetime.now().timestamp())), 3)
        self.assertEqual(self.s.count_no_reply(cut, outcomes.cutoff(11, datetime.now().timestamp())), 1)   # only e

    def test_latest_since_lists_only_jobs_that_moved(self):
        a, b = self.add([mk(1), mk(2)])
        self.s.set_application(a, "QUEUED", "")
        self.s.set_application(a, "SKIPPED", "posting is closed")
        self.s.set_application(b, "SUBMITTED", "sent")
        backdate(self.s, b, 2)
        since = (datetime.now() - timedelta(days=1)).isoformat(timespec="seconds")
        self.assertEqual([(r["job_id"], r["status"], r["note"]) for r in self.s.latest_since(since)],
                         [(a, "SKIPPED", "posting is closed")])


class Pure(unittest.TestCase):
    def test_counts_and_summary_line(self):
        cut = "2026-12-10T00:00:00"
        rows = [{"status": "SUBMITTED", "outcome": "interview", "time": "2026-12-01T09:00:00"},
                {"status": "SUBMITTED", "outcome": "", "time": "2026-12-01T09:00:00"},
                {"status": "UNCONFIRMED", "outcome": "", "time": "2026-12-09T23:00:00"},
                {"status": "SUBMITTED", "outcome": "", "time": "2026-12-12T09:00:00"},
                {"status": "SUBMITTED", "outcome": "", "time": "2026-12-01T09:00:00", "state": "dismissed"},
                {"status": "QUEUED", "outcome": "", "time": "2026-12-01T09:00:00"}]
        c = outcomes.counts(rows, cut)
        self.assertEqual((c["applied"], c["interview"], c["offer"], c[outcomes.NO_REPLY]), (5, 1, 0, 2))
        self.assertEqual(outcomes.summary_line(c, True), "Applied 5 · Interview 1 · Offer 0 · Rejected 0 · No reply yet 2")
        self.assertEqual(outcomes.summary_line(c, False), "Applied 5 · Interview 1 · Offer 0 · Rejected 0")
        self.assertEqual(outcomes.summary_line(dict(c, withdrawn=2), False),
                         "Applied 5 · Interview 1 · Offer 0 · Rejected 0 · Withdrawn 2")
        self.assertEqual(outcomes.counts(rows, "")[outcomes.NO_REPLY], 0)
        self.assertEqual([outcomes.matches(r, outcomes.NO_REPLY, cut) for r in rows], [False, True, True, False, False, False])

    def test_followup_days_setting_and_parsing(self):
        class S:
            def __init__(self, v):
                self.v = v

            def get_setting(self, key, default=None):
                return default if self.v is None else self.v
        self.assertEqual(outcomes.followup_days(S(None)), 10)
        self.assertEqual(outcomes.followup_days(S(0)), 0)
        self.assertEqual(outcomes.followup_days(S(500)), outcomes.FOLLOWUP_MAX)
        self.assertEqual(outcomes.followup_days(S("junk")), 10)
        self.assertEqual(outcomes.parse_followup_days(" 14 "), 14)
        for bad in ("-1", "91", "2.5", "ten", "", "inf", "-inf", "nan", "1e400"):
            with self.assertRaises(ValueError, msg=bad):
                outcomes.parse_followup_days(bad)
        self.assertEqual(outcomes.cutoff(0, 0.0), "")

    def test_nudge_wording_is_factual(self):
        msg = outcomes.nudge_message(1, 10)
        self.assertIn("1 application passed 10 days with no reply recorded", msg)
        self.assertIn("has not sent anything to anyone", msg)
        self.assertIn("3 applications passed 10 days", outcomes.nudge_message(3, 10))
        for word in ("should", "must", "don't forget", "remember", "!"):
            self.assertNotIn(word, msg.lower())


if __name__ == "__main__":
    unittest.main()
