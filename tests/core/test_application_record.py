"""The per-application log: schema v7, the store methods, the trim limits, the automatic events and the privacy rules of record.py.
Fictional data only."""
from __future__ import annotations

import csv
import json
import sqlite3
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from jobwatch import db as dbmod
from jobwatch import record
from jobwatch.db import Store

from tests.core.test_db import StoreCase, mk


class Schema(StoreCase):
    def test_v6_database_migrates_idempotently_and_keeps_its_data(self):
        (jid,) = self.add([mk(1)])
        self.s.set_application(jid, "FILLED", "kept")
        path = self.s.path
        self.s.close()
        c = sqlite3.connect(str(path))
        c.execute("DROP TABLE application_events")
        c.execute("PRAGMA user_version=6")
        c.commit()
        c.close()
        for _ in range(3):
            s = Store(path)
            try:
                self.assertEqual(s._conn.execute("PRAGMA user_version").fetchone()[0], 8)
                cols = [r["name"] for r in s._conn.execute("PRAGMA table_info(application_events)")]
                self.assertEqual(cols, ["id", "job_id", "time", "via", "kind", "text", "data"])
                self.assertEqual([h["note"] for h in s.application_history(jid)], ["kept"])
                self.assertEqual(s.application_events(jid), [])
                self.assertIsNotNone(s._conn.execute("SELECT 1 FROM sqlite_master WHERE name='ix_appevents_job'").fetchone())
            finally:
                s.close()

    def test_vocabulary_is_closed(self):
        (jid,) = self.add([mk(1)])
        with self.assertRaises(ValueError):
            self.s.add_application_event(jid, "robot", "queued")
        with self.assertRaises(ValueError):
            self.s.add_application_event(jid, "server", "exploded")
        with self.assertRaises(ValueError):
            self.s.add_application_event(99999, "server", "queued")
        for via in record.VIAS:
            for kind in record.KINDS:
                self.s.add_application_event(jid, via, kind, "x")
        self.assertEqual(len(self.s.application_events(jid)), len(record.VIAS) * len(record.KINDS))

    def test_events_are_returned_oldest_first_with_parsed_data(self):
        (jid,) = self.add([mk(1)])
        self.s.add_application_event(jid, "extension", "opened", "first", {"url": "example.com/a"})
        self.s.add_application_event(jid, "extension", "filled", "second")
        got = self.s.application_events(jid)
        self.assertEqual([(e["via"], e["kind"], e["text"]) for e in got], [("extension", "opened", "first"),
                                                                           ("extension", "filled", "second")])
        self.assertEqual((got[0]["data"], got[1]["data"]), ({"url": "example.com/a"}, {}))
        self.assertEqual(self.s.application_events(424242), [])

    def test_oversized_data_is_replaced_not_cut_in_half(self):
        (jid,) = self.add([mk(1)])
        self.s.add_application_event(jid, "server", "answer_summary", "big", {"rows": ["x" * 100] * 1000})
        self.assertEqual(self.s.application_events(jid)[0]["data"], {"truncated": True})

    def test_per_job_trim_keeps_the_newest(self):
        a, b = self.add([mk(1), mk(2)])
        with mock.patch.object(dbmod, "_MAX_APP_EVENTS_PER_JOB", 5):
            for i in range(12):
                self.s.add_application_event(a, "server", "queued", f"a{i}")
            self.s.add_application_event(b, "server", "queued", "b0")
        self.assertEqual([e["text"] for e in self.s.application_events(a)], [f"a{i}" for i in range(7, 12)])
        self.assertEqual([e["text"] for e in self.s.application_events(b)], ["b0"])

    def test_overall_trim_keeps_the_newest(self):
        a, b = self.add([mk(1), mk(2)])
        with mock.patch.object(dbmod, "_MAX_APP_EVENTS", 10):
            for i in range(9):
                self.s.add_application_event(a if i % 2 else b, "server", "queued", f"e{i}")
            for i in range(9, 30):
                self.s.add_application_event(a if i % 2 else b, "server", "queued", f"e{i}")
                total = self.s._conn.execute("SELECT COUNT(*) FROM application_events").fetchone()[0]
                self.assertLessEqual(total, 10)
        texts = [e["text"] for j in (a, b) for e in self.s.application_events(j)]
        self.assertEqual(sorted(texts, key=lambda t: int(t[1:])), [f"e{i}" for i in range(20, 30)])

    def test_default_limits(self):
        self.assertEqual((dbmod._MAX_APP_EVENTS_PER_JOB, dbmod._MAX_APP_EVENTS), (200, 400000))

    def test_deleting_a_job_deletes_its_log(self):
        (jid,) = self.add([mk(1)])
        self.s.set_application(jid, "QUEUED", "waiting")
        self.assertTrue(self.s.application_events(jid))
        with self.s._tx() as db:
            db.execute("DELETE FROM jobs WHERE id=?", (jid,))
        self.assertEqual(self.s._conn.execute("SELECT COUNT(*) FROM application_events").fetchone()[0], 0)


class Automatic(StoreCase):
    def kinds(self, jid):
        return [(e["via"], e["kind"]) for e in self.s.application_events(jid)]

    def test_every_status_writes_one_event_with_its_kind(self):
        (jid,) = self.add([mk(1)])
        expect = {"QUEUED": "queued", "NEEDS_HUMAN": "needs_you", "FILLED": "filled", "SUBMITTED": "submitted",
                  "UNCONFIRMED": "unconfirmed", "ERROR": "failed", "NO_BROWSER": "failed", "SKIPPED": "skipped",
                  "NOT_INTERESTED": "not_interested"}
        for status, kind in expect.items():
            self.s.set_application(jid, status, "note")
            self.assertEqual(self.s.application_events(jid)[-1]["kind"], kind, status)
        self.assertEqual(len(self.s.application_events(jid)), len(expect))

    def test_text_is_the_note_and_unconfirmed_says_so(self):
        (jid,) = self.add([mk(1)])
        self.s.set_application(jid, "FILLED", "filled, not submitted")
        self.s.set_application(jid, "UNCONFIRMED", "page unclear")
        got = self.s.application_events(jid)
        self.assertEqual(got[0]["text"], "filled, not submitted")
        self.assertEqual(got[1]["text"], "no confirmation seen: page unclear")

    def test_via_is_recorded_and_checked(self):
        (jid,) = self.add([mk(1)])
        self.s.set_application(jid, "QUEUED", "x")
        self.s.set_application(jid, "FILLED", "x", via="extension")
        self.s.set_application(jid, "SUBMITTED", "marked as applied by you", via="you")
        self.assertEqual(self.kinds(jid), [("server", "queued"), ("extension", "filled"), ("you", "submitted")])
        with self.assertRaises(ValueError):
            self.s.set_application(jid, "ERROR", "x", via="nobody")
        self.assertEqual(len(self.s.application_history(jid)), 3)

    def test_a_not_started_error_is_a_release(self):
        (jid,) = self.add([mk(1)])
        self.s.set_application(jid, "ERROR", "not started: applying was stopped")
        self.s.set_application(jid, "ERROR", "TimeoutError: slow")
        self.assertEqual([e["kind"] for e in self.s.application_events(jid)], ["released", "failed"])

    def test_reset_stale_queued_records_a_release(self):
        (jid,) = self.add([mk(1)])
        self.s.set_application(jid, "QUEUED", "waiting to start")
        self.assertEqual(self.s.reset_stale_queued([], 0), [jid])
        self.assertEqual(self.kinds(jid), [("server", "queued"), ("server", "released")])

    def test_dismissed_job_ignores_a_late_row_and_logs_nothing(self):
        (jid,) = self.add([mk(1)])
        self.s.set_application(jid, "QUEUED", "waiting")
        self.assertTrue(self.s.reject_job(jid))
        before = self.s.application_events(jid)
        self.s.set_application(jid, "FILLED", "late worker")
        self.s.set_application(jid, "NEEDS_HUMAN", "late worker")
        self.assertEqual(self.s.application_events(jid), before)
        self.assertEqual(self.s.application_history(jid)[0]["status"], "NOT_INTERESTED")
        self.s.set_application(jid, "SUBMITTED", "the click went through")
        self.assertEqual(self.s.application_events(jid)[-1]["kind"], "submitted")

    def test_reject_and_restore_are_yours(self):
        (jid,) = self.add([mk(1)])
        self.assertTrue(self.s.reject_job(jid))
        self.assertFalse(self.s.reject_job(jid))
        self.assertTrue(self.s.restore_job(jid))
        self.assertFalse(self.s.restore_job(jid))
        self.assertEqual(self.kinds(jid), [("you", "not_interested"), ("you", "restored")])

    def test_csv_appends_last_event_and_keeps_the_event_log_semantics(self):
        a, b = self.add([mk(1), mk(2)])
        self.s.set_application(a, "QUEUED", "waiting")
        self.s.set_application(a, "SUBMITTED", "auto-submitted")
        self.s.add_application_event(a, "server", "confirmation", "Thank you for applying")
        out = Path(self._tmp.name) / "t.csv"
        self.s.export_tracker_csv(out)
        with open(out, newline="", encoding="utf-8-sig") as f:
            rows = list(csv.reader(f))
        self.assertEqual(rows[0][:8], ["time", "company", "title", "location", "url", "fit", "status", "note"])
        self.assertEqual(rows[0][8:], ["last_event", "outcome", "outcome_date"])
        self.assertEqual([r[6] for r in rows[1:]], ["QUEUED", "SUBMITTED"])
        self.assertEqual([r[8] for r in rows[1:]], ["Thank you for applying"] * 2)

    def test_csv_last_event_cannot_inject_a_formula(self):
        (a,) = self.add([mk(1)])
        self.s.set_application(a, "FILLED", "x")
        self.s.add_application_event(a, "server", "failed", "=HYPERLINK(1)")
        out = Path(self._tmp.name) / "t.csv"
        self.s.export_tracker_csv(out)
        with open(out, newline="", encoding="utf-8-sig") as f:
            self.assertEqual(list(csv.reader(f))[1][8], "'=HYPERLINK(1)")


class Privacy(unittest.TestCase):
    SENSITIVE = {
        "Gender": "demographics", "Are you Hispanic or Latino?": "demographics", "Race / Ethnicity": "demographics",
        "Do you have a disability?": "disability", "Veteran status": "veteran status",
        "Are you legally authorized to work in the United States?": "work authorisation",
        "Will you now or in the future require sponsorship?": "sponsorship", "Expected salary": "pay",
        "Current compensation": "pay", "I consent to the privacy policy": "consent",
        "I certify the information is accurate": "consent", "Password": "credential", "Date of birth": "credential",
    }
    ORDINARY = ["First name", "Email", "Phone", "LinkedIn URL", "City", "Current company", "Current title", "Website"]

    def test_sensitive_labels_are_recognised(self):
        for label, category in self.SENSITIVE.items():
            with self.subTest(label):
                self.assertEqual(record.sensitive_category(label), category)

    def test_ordinary_labels_are_not(self):
        for label in self.ORDINARY:
            with self.subTest(label):
                self.assertEqual(record.sensitive_category(label), "")

    def test_the_provenance_text_can_make_a_question_sensitive(self):
        self.assertEqual(record.sensitive_category("Question 7", "profile: your pay 120000 USD in band 100-150k"), "pay")
        self.assertEqual(record.sensitive_category("Question 8", "profile: your declared status in India: citizen"),
                         "work authorisation")

    def test_sensitive_rows_keep_label_source_and_category_only(self):
        sentinel = "SENTINEL-DISABILITY"
        row = record.answer_row("Do you have a disability?", sentinel, f"profile: {sentinel} declared", True, True)
        self.assertTrue(row["sensitive"])
        self.assertEqual((row["answer"], row["basis"], row["source"]), ("", "disability", "profile"))
        self.assertNotIn(sentinel, json.dumps(row))
        pay = record.answer_row("Expected salary", "SENTINEL-PAY", "profile: your pay SENTINEL-PAY USD in band x", True)
        self.assertNotIn("SENTINEL-PAY", json.dumps(pay))
        self.assertEqual(pay["basis"], "pay")

    def test_ordinary_values_are_cut_to_120(self):
        row = record.answer_row("City", "x" * 500, "profile: city", True, None)
        self.assertEqual(len(row["answer"]), 120)
        self.assertEqual((row["basis"], row["source"], row["sensitive"], row["verified"]), ("profile: city", "profile", False, None))
        self.assertEqual(record.answer_row("Relocate?", True, "profile: willing_to_relocate", True)["answer"], "yes")
        self.assertEqual(record.answer_row("Skills", ["a", "b"], "saved rule", True)["answer"], "a, b")

    def test_files_keep_their_name_never_their_contents(self):
        row = record.answer_row("Resume", "/home/test/docs/My Resume.pdf", "resume file", True, True, kind="file")
        self.assertEqual((row["answer"], row["source"]), ("My Resume.pdf", "resume"))
        fill = SimpleNamespace(label="CV", kind="file", name="cv", value="C:\\Users\\test\\cv.pdf", option=None, options=[],
                               how="resume file")
        self.assertEqual(record.fill_rows([fill])[0]["answer"], "cv.pdf")

    def test_fill_rows_use_the_runner_results(self):
        fills = [SimpleNamespace(label=n, kind="text", name=n, value="v", option=None, options=[], how="profile: x") for n in "abc"]
        rows = record.fill_rows(fills, {"a": "ok", "b": "unverified", "c": "failed"})
        self.assertEqual([(r["filled"], r["verified"]) for r in rows], [(True, True), (True, False), (False, False)])
        rows = record.fill_rows(fills, None, filled_default=True)
        self.assertEqual([(r["filled"], r["verified"]) for r in rows], [(True, None)] * 3)

    def test_missing_questions_are_not_sent(self):
        row = record.missing_row("Why us?", "essay / free text (never invented)")
        self.assertEqual((row["filled"], row["answer"], row["source"]), (False, "", "needs you"))

    def test_url_keeps_host_and_path_only(self):
        self.assertEqual(record.safe_url("https://jobs.example.com/acme/thanks?token=SECRET&x=1#frag"), "jobs.example.com/acme/thanks")
        self.assertEqual(record.safe_url("https://user:pw@jobs.example.com:8443/a/b?q=1"), "jobs.example.com/a/b")
        for bad in ("", None, "javascript:alert(1)", "not a url", "ftp://x.example/a"):
            self.assertEqual(record.safe_url(bad), "")

    def test_confirmation_text_is_cut_and_flattened(self):
        text = record.confirmation_text("Thank you\n\n  for applying\x00!" + " x" * 400)
        self.assertEqual(len(text), 300)
        self.assertTrue(text.startswith("Thank you for applying !"))
        self.assertEqual(record.confirmation_text(None), "")


if __name__ == "__main__":
    unittest.main()
