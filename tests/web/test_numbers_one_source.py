"""One source of numbers (counts.py): the synthetic night of the second product review (17 jobs, every status) counted by every
consumer, the morning report, the 08:00 summary, the cap ("Applied today"), the forecast, Limits and Copy diagnostics, gives the
same number for the same bucket. Fake clock, temp home, fictional companies only."""
from __future__ import annotations

import re
from datetime import datetime, timedelta
from unittest import mock

from jobwatch import counts, daily, diagnostics, engine, forecast, report
from jobwatch.models import Profile
from jobwatch.web.routes import settings as settings_route

from tests.web.helpers import Base

NIGHT = datetime(2026, 12, 27, 22, 0, 0)
EVENING = datetime(2026, 12, 28, 20, 30, 0)          # read the evening after the night, as the review did
# (status, note, minutes after 22:00, source): the review's row mix
PLAN = (
    ("SUBMITTED", "auto-submitted: confirmation seen", 30, "greenhouse"),
    ("SUBMITTED", "auto-submitted: confirmation seen", 60, "lever"),
    ("SUBMITTED", "auto-submitted: confirmation seen", 90, "ashby"),
    ("SUBMITTED", "marked as applied by you", 100, "greenhouse"),
    ("UNCONFIRMED", "the form went away without a confirmation", 120, "greenhouse"),
    ("UNCONFIRMED", "the form went away without a confirmation", 130, "lever"),
    ("FILLED", engine.PRACTICE_NOTE, 140, "greenhouse"),
    ("FILLED", engine.PRACTICE_NOTE, 150, "ashby"),
    ("FILLED", "filled, waiting for you to submit", 160, "lever"),
    ("NEEDS_HUMAN", "missing: Years of experience with Kafka [question]", 170, "greenhouse"),
    ("NEEDS_HUMAN", "missing: Years of experience with Kafka; Notice period [question]", 180, "ashby"),
    ("NEEDS_HUMAN", "missing: CAPTCHA [captcha]", 190, "lever"),
    ("ERROR", "browser error: page crashed", 200, "lever"),
    ("ERROR", "timeout: the page stopped responding", 210, "greenhouse"),
    ("NO_BROWSER", "no browser available", 220, "greenhouse"),
    ("SKIPPED", "the posting was closed", 230, "ashby"),
    ("NEEDS_HUMAN", "missing: Notice period [question]", 240, "greenhouse"),
)
NIGHT_BUCKETS = {"sent_confirmed": 3, "marked_by_you": 1, "sent_unconfirmed": 2, "practice": 2, "filled_waiting": 1,
                 "needs_you": 4, "no_browser": 1, "error": 2, "skipped": 1, "queued": 0, "not_interested": 0, "other": 0}


class SyntheticNight(Base):
    def setUp(self):
        super().setUp()
        self.now = EVENING
        clock = mock.patch.object(engine, "clock", lambda: self.now.timestamp())
        clock.start()
        self.addCleanup(clock.stop)
        self.profile = Profile(max_apply_per_day=10)
        engine.set_auto_mode(self.profile, "auto")
        engine.save_profile(self.profile)
        self.store.set_setting("apply_hours_start", 22)
        self.store.set_setting("apply_hours_end", 7)
        self.ids = []
        for i, (status, note, minutes, source) in enumerate(PLAN):
            jid = self.add_job(i + 1, "Backend Engineer", source=source, token="firm%d" % (i + 1), company="Firm %d" % (i + 1))
            self.store.set_application(jid, "QUEUED", "queued for auto-apply")
            self.store.set_application(jid, status, note)
            t = NIGHT + timedelta(minutes=minutes)
            self.store._conn.execute("UPDATE applications SET time=? WHERE job_id=? AND status='QUEUED'",
                                     ((t - timedelta(minutes=2)).isoformat(timespec="seconds"), jid))
            self.store._conn.execute("UPDATE applications SET time=? WHERE job_id=? AND status!='QUEUED'",
                                     (t.isoformat(timespec="seconds"), jid))
            self.ids.append(jid)
        late = self.ids[-1]                       # answered this morning in Needs you and queued again
        self.store.set_application(late, "QUEUED", "answered in Needs you: queued again")
        self.store._conn.execute("UPDATE applications SET time=? WHERE id=(SELECT MAX(id) FROM applications)",
                                 ((EVENING - timedelta(hours=2)).isoformat(timespec="seconds"),))

    def period(self):
        return report.period_for_night(self.now, 22, 7)


class EveryConsumerSaysTheSame(SyntheticNight):
    def test_the_morning_report_and_night_counts_agree_and_add_up(self):
        since, until = self.period()
        r = report.last_night(self.store, since, until)
        n = counts.night_counts(self.store, since, until)
        self.assertEqual(n["buckets"], NIGHT_BUCKETS)
        self.assertEqual(r["buckets"], n["buckets"])
        self.assertEqual(sum(n["buckets"].values()), r["jobs"])
        self.assertEqual(r["jobs"], 17)
        self.assertEqual((r["confirmed"], r["marked_by_you"], r["unconfirmed"], r["practice"], r["no_browser"]["total"],
                          r["needs_you"]["total"], r["errors"]["total"], r["skipped"]["total"], r["went_out"]),
                         (3, 1, 2, 2, 1, 4, 2, 1, 6))
        self.assertEqual(r["headlines"][0], "Sent 6 applications: 3 confirmed by the site, 1 marked as applied by you, 2 sent but "
                                            "not confirmed (check your e-mail).")
        self.assertIn("1 job could not run because no browser could start for jobwatch, 1 of them on greenhouse.", r["headlines"])
        gh = [v for v in r["vendors"] if v["vendor"] == "greenhouse"][0]
        self.assertEqual((gh["confirmed"], gh["marked_by_you"], gh["no_browser"]), (1, 1, 1))
        rows = sum(v[k] for v in r["vendors"] for k in ("submitted", "unconfirmed", "filled", "needs_you", "errors", "no_browser",
                                                         "skipped"))
        self.assertEqual(rows, 17, "every job in one per-site figure")

    def test_the_24_hour_summary_equals_the_report_for_the_same_hours(self):
        for start, end in ((0, 0), (22, 7)):
            self.store.set_setting("apply_hours_start", start)
            self.store.set_setting("apply_hours_end", end)
            since = self.now - timedelta(hours=24)
            r = report.last_night(self.store, since, self.now)
            d = daily.last_24h(self.store)
            self.assertEqual({b: d[b] for b in counts.BUCKETS}, r["buckets"])
            self.assertEqual((d["submitted"], d["needs_you"], d["errors"]),
                             (r["submitted"], r["needs_you"]["total"], r["errors"]["total"]))
            self.assertEqual(d["needs_you"], 3, "the job answered this morning waits again: it no longer needs you")
            self.assertEqual(d["queued"], 1)

    def test_today_is_the_cap_day_for_the_cap_the_limits_the_forecast_and_diagnostics(self):
        today = counts.today_counts(self.store, profile=self.profile)
        self.assertEqual(today["since"], NIGHT.isoformat(timespec="seconds"))
        self.assertEqual(today["applied"], 6)
        self.assertEqual(engine.applied_today(self.store, self.profile), today["applied"])
        vm = settings_route.limits_vm(self.store, self.profile, engine.get_pacing(self.store, self.profile))
        self.assertEqual(vm.done, today["applied"])
        self.assertEqual(forecast._cap_left(self.store, self.profile, self.now, self.now), today["left"])
        bundle = diagnostics.bundle(self.store)
        m = re.search(r"applications this cap day \(since 2026-12-27 22:00\) (\d+) of (\d+)", bundle)
        self.assertIsNotNone(m, bundle)
        self.assertEqual((int(m.group(1)), int(m.group(2))), (today["applied"], today["cap"]))
        self.assertEqual(today["buckets"]["sent_confirmed"] + today["buckets"]["sent_unconfirmed"]
                         + today["buckets"]["marked_by_you"], today["applied"])

    def test_practice_fills_never_count_against_the_cap_even_in_review_mode(self):
        engine.set_auto_mode(self.profile, "review")
        engine.save_profile(self.profile)
        self.assertEqual(engine.applied_today(self.store, self.profile), 7, "6 sent and the 1 form filled for you")
        self.assertEqual(counts.today_counts(self.store, profile=self.profile)["applied"], 7)

    def test_ready_is_one_number_for_the_forecast_and_the_coverage_row(self):
        for i in range(30):
            self.add_job(100 + i, "Software Engineer", token="co%d" % (i % 12), company="Company %d" % (i % 12))
        got = forecast.tonight(self.store, self.profile)
        # the two ERROR / NO_BROWSER jobs on greenhouse may run again; lever is not an applyable source of the test's fake sources
        self.assertEqual((got["ready"], got["retries"], got["eligible"]), (12, 2, 14))
        rows = counts.shared_counts(engine.apply_stats(self.store), engine.coverage(self.store, self.profile), ready=got["ready"])
        self.assertEqual([r["count"] for r in rows if r["key"] == "ready"], [got["ready"]])
        self.assertEqual(got["sentences"][0], "12 jobs are ready to apply to, and 2 jobs tried before may be tried again.")


class Buckets(SyntheticNight):
    def test_every_status_has_exactly_one_bucket(self):
        from jobwatch.models import APP_STATUSES
        for status in APP_STATUSES:
            self.assertIn(counts.bucket_of({"status": status, "note": ""}), counts.BUCKETS)
        self.assertEqual(counts.bucket_of({"app_status": "SUBMITTED", "app_note": "browser extension: sent"}), "sent_confirmed")
        self.assertEqual(counts.bucket_of({"status": "SUBMITTED", "note": "finished by hand"}), "marked_by_you")
        self.assertEqual(counts.bucket_of({"status": "FILLED", "note": engine.PRACTICE_NOTE + "; screenshot: x.png"}), "practice")
        self.assertEqual(counts.bucket_of({"status": "SOMETHING_NEW"}), "other")
        self.assertEqual(counts.summary(NIGHT_BUCKETS), {"went_out": 6, "sent": 5, "submitted": 4, "filled": 3, "jobs": 17})

    def test_the_summary_message_names_each_bucket_once(self):
        self.now = datetime(2026, 12, 28, 8, 0, 0)
        d = daily.last_24h(self.store)
        msg = daily.summary_message(d)
        self.assertEqual(msg, "Sent and confirmed by the site 3, Marked as applied by you 1, Sent but not confirmed 2, Filled "
                              "for practice 2, Filled, waiting for your Submit click 1, Need you 4, No browser could start 1, "
                              "Failed with an error 2, Skipped 1. Skipped because: the posting was closed (1).")
