"""What happened after applying, through the web UI: POST /job/<id>/outcome (set, clear, refusals, CSRF), the job detail control,
the Applications outcome column, chips, summary line and CSV, the dashboard's Last 24 hours and No reply yet blocks, and the
Settings form for followup_days and daily_summary."""
from __future__ import annotations

import csv
import io
import re
import unittest
from datetime import datetime, timedelta

from jobwatch import daily, outcomes

from tests.web.helpers import HOSTILE, WebBase
from tests.web.pages.test_applications import assert_classes_styled, table_job_ids
from tests.web.ui.lint import assert_clean_page


class OutcomeBase(WebBase):
    def applied(self, i: int, status: str = "SUBMITTED", days: float = 0.0, **kw) -> int:
        jid = self.add_job(i, "Backend Engineer %d" % i, **kw)
        self.store.set_application(jid, status, "sent")
        if days:
            when = (datetime.now() - timedelta(days=days)).isoformat(timespec="seconds")
            self.store._conn.execute("UPDATE applications SET time=? WHERE job_id=?", (when, jid))
        return jid

    def flash_after(self, resp) -> str:
        self.assertEqual(resp[0], 303)
        return self.page_flash()


class OutcomeRoute(OutcomeBase):
    def test_set_change_and_clear(self):
        jid = self.applied(1)
        r = self.post("/job/%d/outcome" % jid, {"outcome": "interview", "next": "/job/%d" % jid})
        self.assertEqual(r[1]["Location"], "/job/%d" % jid)
        msg = self.flash_after(r)
        self.assertIn("Recorded: Interview", msg)
        self.assertIn("nothing was sent to anyone", msg)
        self.assertEqual(self.store.get_job(jid)["outcome"], "interview")
        self.post("/job/%d/outcome" % jid, {"outcome": "offer"})
        self.assertEqual(self.store.get_job(jid)["outcome"], "offer")
        self.assertIn("Cleared", self.flash_after(self.post("/job/%d/outcome" % jid, {"outcome": "clear"})))
        self.assertEqual(self.store.get_job(jid)["outcome"], "")

    def test_refused_for_a_job_not_applied_to(self):
        a = self.add_job(1, "Backend Engineer")
        b = self.add_job(2, "Backend Engineer 2")
        self.store.set_application(b, "NEEDS_HUMAN", "missing: Salary")
        for jid in (a, b):
            msg = self.flash_after(self.post("/job/%d/outcome" % jid, {"outcome": "offer"}))
            self.assertIn("only for a job you applied to", msg)
            self.assertEqual(self.store.get_job(jid)["outcome"], "")

    def test_unknown_value_is_refused_and_unknown_job_is_404(self):
        jid = self.applied(1)
        msg = self.flash_after(self.post("/job/%d/outcome" % jid, {"outcome": "hired"}))
        self.assertIn("Pick Interview, Offer, Rejected or Withdrawn", msg)
        self.assertEqual(self.store.get_job(jid)["outcome"], "")
        self.assertEqual(self.post("/job/9999/outcome", {"outcome": "offer"})[0], 404)

    def test_csrf_is_required(self):
        jid = self.applied(1)
        self.assertEqual(self.post("/job/%d/outcome" % jid, {"outcome": "offer"}, token=False)[0], 403)
        self.assertEqual(self.post("/job/%d/outcome" % jid, {"outcome": "offer"}, token="wrong")[0], 403)
        self.assertEqual(self.store.get_job(jid)["outcome"], "")

    def test_applied_by_hand_through_mark_applied(self):
        jid = self.add_job(1, "Backend Engineer")
        self.post("/job/%d/applied" % jid, {"next": "/"})
        self.post("/job/%d/outcome" % jid, {"outcome": "withdrawn"})
        self.assertEqual(self.store.get_job(jid)["outcome"], "withdrawn")


class JobDetailControl(OutcomeBase):
    def test_shown_only_for_an_applied_job_with_the_current_choice(self):
        a = self.applied(1)
        b = self.add_job(2, "Backend Engineer 2")
        self.store.set_outcome(a, "interview", HOSTILE)
        body = self.get("/job/%d" % a)[2]
        assert_clean_page(body)
        assert_classes_styled(self, body)
        self.assertIn('action="/job/%d/outcome"' % a, body)
        self.assertIn("<legend class=\"field__label\">What happened?</legend>", body)
        for key in outcomes.OUTCOMES + ("clear",):
            self.assertIn('name="outcome" value="%s"' % key, body)
        self.assertRegex(body, r'class="btn btn--primary btn--sm" type="submit" name="outcome" value="interview" aria-pressed="true"')
        self.assertIn("Recorded: <span class=\"stamp stamp--ok\"", body)
        self.assertIn("never contacts anyone", body)
        self.assertNotIn(HOSTILE, body)
        other = self.get("/job/%d" % b)[2]
        self.assertNotIn("/outcome", other)
        self.assertNotIn("What happened?", other)

    def test_enter_in_the_form_can_never_change_the_outcome(self):
        a = self.applied(1)
        self.store.set_outcome(a, "rejected")
        body = self.get("/job/%d" % a)[2]
        form = re.search(r'<form method="post" action="/job/%d/outcome".*?</form>' % a, body, re.S).group(0)
        inputs = re.findall(r'<input\b[^>]*>', form)
        self.assertTrue(inputs)
        self.assertEqual([i for i in inputs if 'type="hidden"' not in i], [])
        self.assertNotRegex(form, r"<(textarea|select)\b")

    def test_nothing_recorded_yet_has_no_clear(self):
        a = self.applied(1, "UNCONFIRMED")
        body = self.get("/job/%d" % a)[2]
        self.assertIn("Nothing recorded yet.", body)
        self.assertNotIn('value="clear"', body)


class ApplicationsPage(OutcomeBase):
    def setUp(self):
        super().setUp()
        self.i = self.applied(1, days=1)
        self.o = self.applied(2, days=20)
        self.r = self.applied(3, "UNCONFIRMED", days=3)
        self.n1 = self.applied(4, days=12)
        self.n2 = self.applied(5, "UNCONFIRMED", days=30)
        self.recent = self.applied(6, days=2)
        self.q = self.add_job(7, "Backend Engineer 7")
        self.store.set_application(self.q, "NEEDS_HUMAN", "missing: Salary")
        self.store.set_outcome(self.i, "interview")
        self.store.set_outcome(self.o, "offer")
        self.store.set_outcome(self.r, "rejected")

    def test_summary_line_outcome_column_and_no_reply_marks(self):
        body = self.get("/applications")[2]
        assert_clean_page(body)
        assert_classes_styled(self, body)
        self.assertIn('<p class="apps__outcomes">Applied 6 · Interview 1 · Offer 1 · Rejected 1 · No reply yet 2</p>', body)
        self.assertIn("<th scope=\"col\">Outcome</th>", body)
        marks = re.findall(r'<span class="stamp stamp--stretch" title="Sent 10 or more days ago and nothing recorded yet">'
                           r'No reply yet</span>', body)
        self.assertEqual(len(marks), 2)
        self.assertIn(">Interview</span>", body)
        self.assertEqual(len(table_job_ids(body)), 7)
        self.assertIn('href="/applications?status=SUBMITTED"', body)

    def test_outcome_chips_filter_next_to_the_status_chips(self):
        body = self.get("/applications")[2]
        bar = body.split('aria-label="Filter by outcome"', 1)[1].split("</ul>", 1)[0]
        chips = re.findall(r'href="/applications\?outcome=(\w+)" class="chip chip--link"><span>([^<]+)</span>'
                           r'<span class="chip__count">(\d+)</span>', bar)
        self.assertEqual(chips, [("interview", "Interview", "1"), ("offer", "Offer", "1"), ("rejected", "Rejected", "1"),
                                 ("withdrawn", "Withdrawn", "0"), ("noreply", "No reply yet", "2")])
        self.assertIn('aria-label="Filter by status"', body)
        for key, expect in (("interview", [self.i]), ("offer", [self.o]), ("noreply", [self.n2, self.n1]), ("withdrawn", [])):
            page = self.get("/applications?outcome=" + key)[2]
            assert_clean_page(page)
            self.assertEqual(sorted(table_job_ids(page)), sorted(expect), key)
            self.assertIn('href="/applications?outcome=%s" class="chip chip--link" aria-current="true"' % key, page)
        self.assertIn("No applications under Withdrawn.", self.get("/applications?outcome=withdrawn")[2])
        self.assertEqual(len(table_job_ids(self.get("/applications?outcome=<script>")[2])), 7)

    def test_followup_off_hides_no_reply(self):
        self.store.set_setting(outcomes.FOLLOWUP_KEY, 0)
        body = self.get("/applications")[2]
        self.assertIn('<p class="apps__outcomes">Applied 6 · Interview 1 · Offer 1 · Rejected 1</p>', body)
        self.assertNotIn("No reply yet", body)
        self.assertEqual(len(table_job_ids(self.get("/applications?outcome=noreply")[2])), 7)

    def test_csv_download_has_the_outcome_columns_last(self):
        rows = list(csv.reader(io.StringIO(self.get("/applications.csv")[2].lstrip("\ufeff"))))
        self.assertEqual(rows[0][-3:], ["last_event", "outcome", "outcome_date"])
        self.assertEqual(rows[0][:8], ["time", "company", "title", "location", "url", "fit", "status", "note"])
        got = {r[2]: r[9] for r in rows[1:]}
        self.assertEqual(got["Backend Engineer 2"], "offer")
        self.assertEqual(got["Backend Engineer 4"], "")


class Dashboard(OutcomeBase):
    def test_last_24_hours_and_no_reply(self):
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
        values = re.findall(r'<dt class="tally__label">([^<]+)</dt><dd class="tally__value">(?:<a [^>]*>)?<strong[^>]*>(\d+)', day)
        # one tally per counts bucket in counts.LABELS words (was Submitted / Errors or not confirmed, which lumped buckets the
        # Last night page keeps apart); "sent" is not a jobwatch submit note, so the applied one is marked by you
        self.assertEqual(values, [("Sent and confirmed by the site", "0"), ("Marked as applied by you", "1"),
                                  ("Sent but not confirmed", "0"), ("Need you", "0"), ("Failed with an error", "0"),
                                  ("Skipped", "1"), ("Waiting or running", "1")])
        self.assertIn("Most common skip reasons: the posting was closed (1).", day)
        follow = body.split('id="dash-followup"', 1)[1].split("</section>", 1)[0]
        self.assertIn('href="/applications?outcome=noreply"', follow)
        self.assertRegex(follow, r"<strong class=\"fig\">1</strong> application sent 10 or more days ago has no reply recorded\. "
                                 r"jobwatch has not sent anything to anyone\.")

    def test_quiet_day_and_followup_off(self):
        self.applied(1, days=14)
        self.store.set_setting(outcomes.FOLLOWUP_KEY, 0)
        body = self.get("/")[2]
        self.assertIn("No application moved in the last 24 hours.", body)
        self.assertNotIn('id="dash-followup"', body)

    def test_hostile_skip_note_is_escaped(self):
        s = self.add_job(1, "Backend Engineer")
        self.store.set_application(s, "SKIPPED", HOSTILE)
        body = self.get("/")[2]
        assert_clean_page(body)
        self.assertNotIn("<script>alert(1)", body)


class SettingsForm(OutcomeBase):
    def test_defaults_shown_save_and_refuse(self):
        body = self.get("/settings")[2]
        assert_clean_page(body)
        self.assertIn('href="#followup"', body)
        self.assertRegex(body, r'name="followup_days" [^>]*value="10"|value="10"[^>]*name="followup_days"')
        r = self.post("/settings/followup", {"followup_days": "14", "daily_summary": "0"})
        self.assertEqual((r[0], r[1]["Location"]), (303, "/settings#followup"))
        self.assertIn("after 14 days", self.page_flash())
        self.assertEqual(self.store.get_setting(outcomes.FOLLOWUP_KEY), 14)
        self.assertFalse(daily.enabled(self.store))
        self.assertIn("Not saved", self.flash_after(self.post("/settings/followup", {"followup_days": "500"})))
        self.assertEqual(self.store.get_setting(outcomes.FOLLOWUP_KEY), 14)
        msg = self.flash_after(self.post("/settings/followup", {"followup_days": "0", "daily_summary": "1"}))
        self.assertIn("The no-reply count is off.", msg)
        self.assertEqual(self.store.get_setting(outcomes.FOLLOWUP_KEY), 0)
        self.assertTrue(daily.enabled(self.store))

    def test_bad_days_are_refused_with_a_plain_message_and_nothing_is_saved(self):
        for raw in ("inf", "-inf", "nan", "NaN", "1e400", "abc", "10.5", "91", "-1"):
            r = self.post("/settings/followup", {"followup_days": raw, "daily_summary": "0"})
            self.assertEqual((r[0], r[1]["Location"]), (303, "/settings#followup"), raw)
            self.assertEqual(self.page_flash(), "Not saved: the follow-up days must be a whole number from 0 to 90.", raw)
            self.assertIsNone(self.store.get_setting(outcomes.FOLLOWUP_KEY), raw)
            self.assertIsNone(self.store.get_setting(daily.SETTING), raw)

    def test_blank_days_keep_the_value(self):
        self.post("/settings/followup", {"followup_days": "", "daily_summary": "0"})
        self.assertIsNone(self.store.get_setting(outcomes.FOLLOWUP_KEY))
        self.assertFalse(daily.enabled(self.store))
        self.store.set_setting(outcomes.FOLLOWUP_KEY, 5)
        self.post("/settings/followup", {"followup_days": " ", "daily_summary": "1"})
        self.assertEqual(self.store.get_setting(outcomes.FOLLOWUP_KEY), 5)

    def test_csrf_is_required(self):
        self.assertEqual(self.post("/settings/followup", {"followup_days": "3"}, token=False)[0], 403)
        self.assertIsNone(self.store.get_setting(outcomes.FOLLOWUP_KEY))


if __name__ == "__main__":
    unittest.main()
