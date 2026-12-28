"""report.last_night and report.period_for_night on a synthetic store (a 22:00 to 07:00 night). Temp home, no network."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta
from unittest import mock

from jobwatch import report
from jobwatch.db import Store
from jobwatch.models import Fit, Job

NIGHT = datetime(2026, 12, 27, 22, 0, 0)
MORNING = datetime(2026, 12, 28, 7, 0, 0)


class Period(unittest.TestCase):
    def test_a_window_across_midnight(self):
        at = lambda h, m=0, d=28: datetime(2026, 12, d, h, m)  # noqa: E731
        self.assertEqual(report.period_for_night(at(10), 22, 7), (at(22, d=27), at(7)))
        self.assertEqual(report.period_for_night(at(3, 30), 22, 7), (at(22, d=27), at(3, 30)))
        self.assertEqual(report.period_for_night(at(23, 30), 22, 7), (at(22), at(23, 30)))
        self.assertEqual(report.period_for_night(at(7), 22, 7), (at(22, d=27), at(7)))

    def test_a_window_inside_one_day(self):
        at = lambda h, d=28: datetime(2026, 12, d, h)  # noqa: E731
        self.assertEqual(report.period_for_night(at(12), 9, 17), (at(9), at(12)))
        self.assertEqual(report.period_for_night(at(20), 9, 17), (at(9), at(17)))
        self.assertEqual(report.period_for_night(at(8), 9, 17), (at(9, 27), at(17, 27)))

    def test_all_day_is_the_last_24_hours(self):
        now = datetime(2026, 12, 28, 9, 15)
        self.assertEqual(report.period_for_night(now, 0, 0), (now - timedelta(hours=24), now))


class LastNight(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        env = mock.patch.dict(os.environ, {"JOBWATCH_HOME": self._tmp.name})
        env.start()
        self.addCleanup(env.stop)
        self.s = Store()
        self.addCleanup(self.s.close)
        self.n = 0

    def job(self, rows, source="greenhouse"):
        """One job with application rows [(status, note, minutes after 22:00)]."""
        self.n += 1
        (jid,) = self.s.upsert_jobs([Job(source=source, company=f"Firm {self.n}", token="firm", id=str(self.n),
                                         title="Software Engineer", url=f"https://example.com/firm/{self.n}")],
                                    [Fit(tier="strong", score=80)])
        for status, note, minutes in rows:
            self.s.set_application(jid, status, note)
            at = (NIGHT + timedelta(minutes=minutes)).isoformat(timespec="seconds")
            self.s._conn.execute("UPDATE applications SET time=? WHERE id=(SELECT MAX(id) FROM applications)", (at,))
        return jid

    def event(self, level, message, minutes):
        self.s.log_event(level, message)
        at = (NIGHT + timedelta(minutes=minutes)).isoformat(timespec="seconds")
        self.s._conn.execute("UPDATE events SET time=? WHERE id=(SELECT MAX(id) FROM events)", (at,))

    def seed(self):
        for m in (30, 60, 90):
            self.job([("QUEUED", "", m - 5), ("SUBMITTED", "auto-submitted", m)])
        for m in (120, 400):
            self.job([("QUEUED", "", m - 5), ("UNCONFIRMED", "submitted but no confirmation page was detected; screenshot: "
                                                             "/x/screenshots/a.png", m)])
        self.job([("FILLED", "filled, not submitted (needs review); screenshot: /x/screenshots/b.png", 200)])
        self.job([("NEEDS_HUMAN", "missing: Notice period; Expected CTC [notice period, pay]", 210)])
        self.job([("NEEDS_HUMAN", "missing: Notice period; Expected CTC [notice period, pay]", 220)])
        self.job([("NEEDS_HUMAN", "missing: Notice period [notice period]", 230)])
        self.job([("NEEDS_HUMAN", "missing: a CAPTCHA / human verification page is showing (only a person may solve it) "
                                  "[captcha]", 240)])
        self.job([("ERROR", "stopped after 5 min without finishing (the page did not respond)", 250)])
        self.job([("ERROR", "stopped after 5 min without finishing (the page did not respond)", 260)])
        self.job([("ERROR", "could not read the form: KeyError", 270)], source="lever")
        self.job([("SKIPPED", "you recently applied to another opening at Firm 1", 280)])
        self.job([("SKIPPED", "you recently applied to another opening at Firm 2", 290)])
        self.job([("SUBMITTED", "auto-submitted", -120)])                              # the evening before: not counted
        self.job([("SUBMITTED", "auto-submitted", 9 * 60 + 30)])                       # after the window: not counted
        self.job([("ERROR", "could not read the form: KeyError", -60), ("SUBMITTED", "auto-submitted", 300)])
        secret = self.job([("SUBMITTED", "auto-submitted", 310)])
        self.s.add_application_event(secret, "server", "answer_summary", "answers",
                                     {"rows": [{"label": "Email", "value": "test@example.com", "source": "profile"},
                                               {"label": "Why us", "value": "a-private-answer-text"}]})
        for v, ok in (("greenhouse", True), ("greenhouse", False), ("lever", False)):
            self.s.add_attempt(secret, "server", v, ok, [], [], 0, 0, 0, 0)
        self.s._conn.execute("UPDATE apply_attempts SET time=?", ((NIGHT + timedelta(hours=1)).isoformat(timespec="seconds"),))
        self.event("info", "Keeping this computer awake while applications run", 1)
        self.event("warn", "The computer was asleep or paused for about 95 minutes (from 01:10 to 02:45)", 285)
        self.event("info", "2 interrupted application(s) released: jobwatch was closed or restarted", 100)
        self.event("warn", "Applying looks stalled: nothing started for 30 minutes", 330)
        self.event("warn", "Applications to Greenhouse failed 5 times in a row and are paused for 30 min.", 255)
        self.event("info", "Daily limit reached: 300 of 300 applications today.", 420)
        self.event("info", "auto apply: queued 3 waiting job(s)", 5)
        self.event("warn", "The computer was asleep or paused for about 20 minutes", -300)     # before the window

    def test_counts_groups_and_headlines(self):
        self.seed()
        r = report.last_night(self.s, NIGHT, MORNING)
        self.assertEqual((r["submitted"], r["unconfirmed"], r["filled"]), (5, 2, 1))
        self.assertEqual(r["counts"]["NEEDS_HUMAN"], 4)
        self.assertEqual(r["errors"]["total"], 3)                    # the not-confirmed ones are not errors
        self.assertEqual(r["errors"]["by_vendor"], [("greenhouse", 2), ("lever", 1)])
        self.assertIn(("greenhouse", "the page stopped responding", 2), r["errors"]["by_reason"])
        self.assertIn(("lever", "the form did not load", 1), r["errors"]["by_reason"])
        self.assertEqual(r["skipped"]["by_reason"], [("you recently applied to another opening at ...", 2)])
        self.assertEqual(r["questions"], [{"label": "Notice period", "jobs": 3}, {"label": "Expected CTC", "jobs": 2}])
        self.assertEqual((r["unanswered_questions"], r["jobs_waiting_on_questions"]), (2, 3))
        reasons = dict(r["needs_you"]["by_reason"])
        self.assertEqual(reasons["a question: notice period"], 3)
        self.assertEqual(reasons["a CAPTCHA or human check"], 1)
        gh = [v for v in r["vendors"] if v["vendor"] == "greenhouse"][0]
        self.assertEqual((gh["attempts"], gh["completed"], gh["errors"], gh["paused"], gh["unconfirmed"]), (2, 1, 2, 1, 2))
        self.assertEqual(r["breaker_pauses"], [("Greenhouse", 1)])
        self.assertEqual(r["event_counts"], {"awake": 1, "sleep": 1, "restart": 1, "stall": 1, "breaker": 1, "cap": 1})
        self.assertEqual(r["first_application"], (NIGHT + timedelta(minutes=30)).isoformat(timespec="seconds"))
        self.assertEqual(r["last_application"], (NIGHT + timedelta(minutes=400)).isoformat(timespec="seconds"))
        h = r["headlines"]
        self.assertEqual(h[0], "Sent 7 applications: 5 confirmed by the site, 2 sent but not confirmed (check your e-mail).")
        self.assertIn("1 form is filled and waiting for you to submit.", h)
        self.assertTrue(any(x.startswith("4 jobs need you; 3 of them wait on 2 questions") and "'Notice period'" in x for x in h))
        self.assertIn("3 applications failed, 2 of them on greenhouse.", h)
        self.assertIn("The computer was asleep or paused 1 time.", h)
        self.assertIn("jobwatch was closed or restarted 1 time.", h)
        self.assertIn("The daily limit was reached at 05:00.", h)
        self.assertIn("First application at 22:30, last at 04:40.", h)

    def test_no_answers_resumes_or_emails_leave_the_report(self):
        self.seed()
        text = json.dumps(report.last_night(self.s, NIGHT, MORNING))
        for private in ("test@example.com", "a-private-answer-text", "/x/screenshots"):
            self.assertNotIn(private, text)

    def test_practice_fills_are_counted_apart_and_never_called_waiting_for_submit(self):
        from jobwatch import engine
        self.assertTrue(engine.PRACTICE_NOTE.startswith(report.PRACTICE_PREFIX))
        self.job([("FILLED", engine.PRACTICE_NOTE, 5)])
        self.job([("FILLED", engine.PRACTICE_NOTE, 6)])
        self.job([("FILLED", "filled, not submitted (Review mode); screenshot: x.png", 7)])
        r = report.last_night(self.s, NIGHT, MORNING)
        self.assertEqual((r["filled"], r["practice"]), (3, 2))
        self.assertIn("2 forms were filled for practice; nothing was sent.", r["headlines"])
        self.assertIn("1 form is filled and waiting for you to submit.", r["headlines"])
        self.assertNotIn("3 forms are filled and waiting for you to submit.", r["headlines"])

    def test_the_first_automatic_application_and_a_drop_back_are_events_of_their_own(self):
        from jobwatch import applyqueue, engine
        from jobwatch.apply import learned
        self.addCleanup(learned.reset)
        job = {"source": "workable"}
        applyqueue._learn(self.s, job, "SUBMITTED", "auto-submitted", {"submitting": True}, True, True)
        applyqueue._learn(self.s, job, "UNCONFIRMED", "submitted but no confirmation page was detected", {"submitting": True},
                          True, False)
        self.s.log_event("info", engine.trust_text(True))
        self.s.log_event("info", engine.trust_text(False))
        self.s.log_event("info", "Learned how Workable confirms an application, from the one you completed by hand.")
        r = report.last_night(self.s, datetime.now() - timedelta(hours=1))
        self.assertEqual(r["event_counts"], {"learned": 1, "demoted": 1})
        self.assertEqual(r["events"]["learned"][0]["text"], "First automatic application on Workable: check Last night")
        self.assertTrue(r["events"]["demoted"][0]["text"].startswith("Workable is back to filling the form for you to submit"))
    def test_an_empty_night(self):
        r = report.last_night(self.s, NIGHT, MORNING)
        self.assertEqual(r["jobs"], 0)
        self.assertEqual(r["headlines"], ["Nothing was applied to in this period."])
        self.assertEqual(r["counts"]["SUBMITTED"], 0)

    def test_a_job_counts_by_its_last_row_inside_the_period(self):
        self.job([("NEEDS_HUMAN", "missing: Notice period [notice period]", 60),
                  ("SUBMITTED", "finished by hand", 12 * 60)])             # answered and sent the next day
        r = report.last_night(self.s, NIGHT, MORNING)
        self.assertEqual((r["counts"]["NEEDS_HUMAN"], r["submitted"]), (1, 0))
        self.assertEqual(r["questions"], [{"label": "Notice period", "jobs": 1}])

    def test_until_none_means_up_to_now_and_strings_work(self):
        self.job([("SUBMITTED", "auto-submitted", 30)])
        self.assertEqual(report.last_night(self.s, NIGHT.isoformat())["submitted"], 1)
        self.assertEqual(report.last_night(self.s, NIGHT + timedelta(hours=1), None)["submitted"], 0)


if __name__ == "__main__":
    unittest.main()
