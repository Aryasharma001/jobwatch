"""The recorded outcomes and "No reply yet" are gone (the owner's request of 2026-12-29: jobwatch cannot know whether an employer
replied). No record controls on the job page; no Outcome column, outcome chips, summary line or "What gets replies" card on
Applications; no "No reply yet" on the dashboard or in Settings; POST /job/<id>/outcome is 404 and an old ?outcome= link shows the
list. What stays: the dashboard's Last 24 hours and the daily summary setting (POST /settings/followup)."""
from __future__ import annotations

import csv
import io
import re
import unittest
from datetime import datetime, timedelta
from urllib.parse import quote

from jobwatch import daily, notify

from tests.web.helpers import HOSTILE, WebBase
from tests.web.pages.test_applications import assert_classes_styled, table_job_ids
from tests.web.ui.lint import assert_clean_page

RECORD_LABEL = re.compile(r">\s*(Interview|Offer|Rejected|Withdrawn)\s*<")
GONE = ("No reply", "no reply", "What gets replies", "After applying", "What happened?", "Filter by outcome", "apps__outcomes",
        "apps-insights", "dash-followup", "jd-outcome", "?outcome=", 'name="outcome"', "followup_days")


class AppliedBase(WebBase):
    def applied(self, i: int, status: str = "SUBMITTED", days: float = 0.0) -> int:
        jid = self.add_job(i, "Backend Engineer %d" % i)
        self.store.set_application(jid, status, "sent")
        if days:
            when = (datetime.now() - timedelta(days=days)).isoformat(timespec="seconds")
            self.store._conn.execute("UPDATE applications SET time=? WHERE job_id=?", (when, jid))
        return jid

    def assert_gone(self, body: str) -> None:
        for text in GONE:
            self.assertNotIn(text, body)
        self.assertIsNone(RECORD_LABEL.search(body))


class Removed(AppliedBase):
    def setUp(self):
        super().setUp()
        self.sent = self.applied(1, days=20)
        self.unconfirmed = self.applied(2, "UNCONFIRMED", days=30)
        self.by_hand = self.add_job(3, "Backend Engineer 3")
        self.post("/job/%d/applied" % self.by_hand, {"next": "/"})
        self.waiting = self.add_job(4, "Backend Engineer 4")
        self.store.set_application(self.waiting, "NEEDS_HUMAN", "missing: Salary")
        # what an older database may still hold: an outcome recorded before the removal
        self.store._conn.execute("UPDATE jobs SET outcome='interview', outcome_at='2026-12-01T10:00:00' WHERE id=?", (self.sent,))
        self.store.set_setting("followup_days", 10)

    def test_the_job_page_has_no_record_controls(self):
        for jid in (self.sent, self.unconfirmed, self.by_hand, self.waiting):
            body = self.get("/job/%d" % jid)[2]
            assert_clean_page(body)
            assert_classes_styled(self, body)
            self.assert_gone(body)
            self.assertNotIn("/job/%d/outcome" % jid, body)
            self.assertNotIn("Recorded:", body)
            self.assertNotIn("Nothing recorded yet", body)

    def test_the_record_route_is_gone(self):
        self.assertEqual(self.post("/job/%d/outcome" % self.sent, {"outcome": "offer", "next": "/"})[0], 404)
        self.assertEqual(self.post("/job/%d/outcome" % self.unconfirmed, {"outcome": "clear"})[0], 404)
        self.assertEqual(self.post("/job/9999/outcome", {"outcome": "offer"})[0], 404)
        self.assertEqual(self.store.get_job(self.sent)["outcome"], "interview")
        self.assertEqual(self.store.get_job(self.unconfirmed)["outcome"], "")

    def test_applications_has_no_outcome_column_chips_summary_or_insights(self):
        body = self.get("/applications?status=")[2]
        assert_clean_page(body)
        assert_classes_styled(self, body)
        self.assert_gone(body)
        self.assertEqual(re.findall(r'<th scope="col"[^>]*>([^<]+)</th>', body),
                         ["Company", "Role", "Status", "Lane", "Fit", "When", "Actions"])
        self.assertEqual(sorted(table_job_ids(body)), sorted([self.sent, self.unconfirmed, self.by_hand, self.waiting]))
        self.assertEqual(body.count('aria-label="Filter by status"'), 1)
        self.assertIn('href="/applications?status=" class="chip chip--link" aria-current="true"', body)

    def test_an_old_outcome_link_shows_the_list(self):
        every = sorted([self.sent, self.unconfirmed, self.by_hand, self.waiting])
        for key in ("interview", "offer", "rejected", "withdrawn", "noreply", "<script>", ""):
            status, _, body = self.get("/applications?outcome=" + quote(key))
            self.assertEqual(status, 200, key)
            assert_clean_page(body)
            self.assert_gone(body)
            self.assertEqual(sorted(table_job_ids(body)), every, key)
            self.assertNotIn("No applications under", body)
        body = self.get("/applications?status=UNCONFIRMED&outcome=noreply")[2]
        self.assertEqual(table_job_ids(body), [self.unconfirmed])

    def test_the_dashboard_has_no_no_reply_block(self):
        body = self.get("/")[2]
        assert_clean_page(body)
        self.assert_gone(body)
        self.assertIn('id="dash-day"', body)

    def test_the_csv_has_no_outcome_columns(self):
        text = self.get("/applications.csv")[2].lstrip("\ufeff")
        rows = list(csv.reader(io.StringIO(text)))
        self.assertEqual(rows[0], ["time", "company", "title", "location", "url", "fit", "status", "note", "last_event"])
        self.assertEqual({len(r) for r in rows}, {9})
        self.assertEqual(len(rows), 1 + 4)
        self.assertNotIn("interview", text)

    def test_settings_keeps_only_the_daily_summary(self):
        body = self.get("/settings")[2]
        assert_clean_page(body)
        self.assert_gone(body)
        self.assertNotIn("Follow-up", body)
        section = body.split('id="followup"', 1)[1].split("</section>", 1)[0]
        self.assertIn(">Daily summary</h2>", section)
        self.assertIn('name="daily_summary"', section)
        self.assertIn('action="/settings/followup"', section)
        self.assertIn('href="#followup"', body)


class DailySummarySetting(AppliedBase):
    def test_saves_off_and_on(self):
        r = self.post("/settings/followup", {"daily_summary": "0"})
        self.assertEqual((r[0], r[1]["Location"]), (303, "/settings#followup"))
        self.assertEqual(self.page_flash(), "Saved. The daily summary is off.")
        self.assertFalse(daily.enabled(self.store))
        self.post("/settings/followup", {"daily_summary": "1"})
        self.assertEqual(self.page_flash(), "Saved. The daily summary is on.")
        self.assertTrue(daily.enabled(self.store))
        self.assertIn('<option value="1" selected>', self.get("/settings")[2].split('name="daily_summary"', 1)[1][:300])

    def test_an_old_form_with_the_days_field_saves_the_summary_and_ignores_the_days(self):
        for days in ("14", "500", "abc"):
            r = self.post("/settings/followup", {"followup_days": days, "daily_summary": "0"})
            self.assertEqual(r[0], 303, days)
            self.assertFalse(daily.enabled(self.store), days)
            self.assertIsNone(self.store.get_setting("followup_days"), days)
            self.store.set_setting(daily.SETTING, True)

    def test_csrf_is_required(self):
        self.assertEqual(self.post("/settings/followup", {"daily_summary": "0"}, token=False)[0], 403)
        self.assertIsNone(self.store.get_setting(daily.SETTING))

    def test_the_saved_setting_decides_whether_the_summary_is_sent(self):
        jid = self.applied(1)
        nine = datetime.now().replace(hour=9, minute=0, second=0, microsecond=0)
        self.store._conn.execute("UPDATE applications SET time=? WHERE job_id=?",
                                 ((nine - timedelta(hours=2)).isoformat(timespec="seconds"), jid))
        self.post("/settings/followup", {"daily_summary": "0"})
        self.assertFalse(daily.summary_tick(self.store, nine.timestamp()))
        self.post("/settings/followup", {"daily_summary": "1"})
        self.assertTrue(daily.summary_tick(self.store, nine.timestamp()))
        self.assertEqual([a["kind"] for a in notify.alerts_since(0)], ["summary"])


class DashboardDay(AppliedBase):
    def test_last_24_hours(self):
        self.applied(1)
        s = self.add_job(2, "Backend Engineer 2")
        self.store.set_application(s, "SKIPPED", "posting is closed")
        q = self.add_job(3, "Backend Engineer 3")
        self.store.set_application(q, "QUEUED", "")
        self.applied(4, days=14)
        body = self.get("/")[2]
        assert_clean_page(body)
        assert_classes_styled(self, body)
        day = body.split('id="dash-day"', 1)[1].split("</section>", 1)[0]
        values = re.findall(r'<dt class="tally__label">([^<]+)</dt><dd class="tally__value">'
                            r'(?:<a [^>]*>)?<strong[^>]*>(\d+)', day)
        # one tally per counts bucket in counts.LABELS words; "sent" is not a jobwatch submit note, so it is marked by you
        self.assertEqual(values, [("Sent and confirmed by the site", "0"), ("Marked as applied by you", "1"),
                                  ("Sent but not confirmed", "0"), ("Need you", "0"), ("Failed with an error", "0"),
                                  ("Skipped", "1"), ("Waiting or running", "1")])
        self.assertIn("Most common skip reasons: the posting was closed (1).", day)
        self.assert_gone(body)

    def test_quiet_day(self):
        self.applied(1, days=14)
        body = self.get("/")[2]
        self.assertIn("No application moved in the last 24 hours.", body)

    def test_hostile_skip_note_is_escaped(self):
        s = self.add_job(1, "Backend Engineer")
        self.store.set_application(s, "SKIPPED", HOSTILE)
        body = self.get("/")[2]
        assert_clean_page(body)
        self.assertNotIn("<script>alert(1)", body)


if __name__ == "__main__":
    unittest.main()
