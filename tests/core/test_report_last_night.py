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


class NightBase(unittest.TestCase):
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


class LastNight(NightBase):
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


class SignedInSites(NightBase):
    """The signed-in sites' events and notes (docs/SESSIONS.md), with the texts the lane and the core write."""

    def at(self, minutes):
        at = (NIGHT + timedelta(minutes=minutes)).isoformat(timespec="seconds")
        self.s._conn.execute("UPDATE events SET time=? WHERE id=(SELECT MAX(id) FROM events)", (at,))

    def site_job(self, rows, host="careers-initech.icims.com"):
        self.n += 1
        (jid,) = self.s.upsert_jobs([Job(source="site", company=f"Firm {self.n}", token="host:" + host, id=str(self.n),
                                         title="Software Engineer", url=f"https://{host}/jobs/{self.n}/job")],
                                    [Fit(tier="strong", score=80)])
        for status, note, minutes in rows:
            self.s.set_application(jid, status, note)
            at = (NIGHT + timedelta(minutes=minutes)).isoformat(timespec="seconds")
            self.s._conn.execute("UPDATE applications SET time=? WHERE id=(SELECT MAX(id) FROM applications)", (at,))
        return jid

    def sign_in_check(self, site, answer, minutes):
        """The lane's own check after a sign-in (SessionLane._sign_in) with a fake checker: no window opens."""
        from types import SimpleNamespace
        from jobwatch import sessionlane, sessions
        sessions.accept(self.s, site)
        mgr = SimpleNamespace(checker=lambda *a: answer, signer=None, opener=None)
        sessionlane.SessionLane(site, mgr)._sign_in(self.s, "")
        self.at(minutes)

    def test_every_event_of_the_signed_in_sites_has_its_kind(self):
        from jobwatch import notify, sessionlane, sessions
        from jobwatch.apply import siteflows, sitesearch
        hours = sessions.PAUSE_S // 3600
        self.event("info", sessionlane._search_text("instahyre", "Instahyre", 14, 6, ""), 10)
        self.event("info", sessionlane._search_text("linkedin", "LinkedIn", 7, 7, ""), 12)
        self.event("info", sessionlane._search_text("glassdoor", "Glassdoor", 0, 0, "challenge"), 64)
        self.event("warn", sessionlane.SEARCH_CHALLENGE_NOTE.format(label="Glassdoor"), 65)
        self.event("warn", f"Glassdoor showed a security check: applying on Glassdoor is paused for {hours} hours", 66)
        self.event("warn", f"LinkedIn showed a security check: LinkedIn applying is paused for {hours} hours", 67)
        self.event("warn", sessionlane.SEARCH_SIGNED_OUT_NOTE.format(label="Wellfound"), 70)
        self.event("warn", sitesearch.LAYOUT_NOTE.format(label="Naukri"), 80)
        self.event("warn", "the Naukri search stopped: TimeoutError: page did not load", 81)
        jid = self.site_job([("ERROR", "not started: jobwatch was closed or restarted", 90)])
        host = "careers-initech.icims.com"
        self.event("warn", f"{host} job {jid}: " + siteflows.OFFLINE_NOTE.format(host=host), 90)
        with mock.patch.object(notify, "notify", return_value={}):
            sessions.alert(self.s, "wellfound", 2, again=True)
        self.at(71)
        self.sign_in_check("instahyre", "signed_in", 5)
        self.sign_in_check("cutshort", "signed_out", 6)
        self.sign_in_check("naukri", "challenge", 7)
        r = report.last_night(self.s, NIGHT, MORNING)
        self.assertEqual(r["event_counts"], {"search": 3, "site_check": 4, "signed_out": 2, "layout": 1, "search_stopped": 1,
                                             "offline": 1, "asked": 1, "signed_in": 1})
        self.assertEqual(r["site_events"]["site_check"], [("Glassdoor", 2), ("LinkedIn", 1), ("Naukri", 1)])
        self.assertEqual(r["site_events"]["signed_out"], [("Cutshort", 1), ("Wellfound", 1)])
        self.assertEqual(r["site_events"]["search"], [("Glassdoor", 1), ("Instahyre", 1), ("LinkedIn", 1)])
        self.assertEqual(r["site_events"]["asked"], [("Wellfound", 1)])
        self.assertEqual(r["events"]["signed_in"][0]["text"], "jobwatch's Instahyre window is signed in: Instahyre jobs can start")
        h = r["headlines"]
        self.assertIn("Paused after a security check: Glassdoor (2 times), LinkedIn (1 time), Naukri (1 time). Open the site "
                      "yourself to clear it.", h)
        self.assertIn("jobwatch's window was not signed in on: Cutshort (1 time), Wellfound (1 time). Sign in again under "
                      "Settings, Signed-in sites.", h)
        self.assertIn("Asked you to sign in: Wellfound (1 time).", h)
        self.assertIn("Searched: Glassdoor (1 time), Instahyre (1 time), LinkedIn (1 time).", h)

    def test_the_lanes_later_events_have_their_kinds_too(self):
        from jobwatch import linkedinlane, notify, sessionlane, sessions
        jid = self.job([("ERROR", "not started: jobwatch was closed or restarted", 30)], source="instahyre")
        note = linkedinlane.UNSENT_NOTE.format(why=linkedinlane.UNSENT_WHY["cap"])
        self.event("info", f"Instahyre job {jid}: {note}", 31)
        self.event("warn", sessionlane.SEARCH_HUNG_NOTE.format(label="Naukri"), 40)
        self.event("warn", "a Glassdoor search page stopped answering: jobwatch closed its window", 41)
        self.event("warn", "Wellfound job 7: the window stopped answering; Wellfound jobs wait until it closes", 42)
        self.event("info", "jobwatch's first application on careers-initech.icims.com by itself: it checks how this one ends "
                           "before it sends another there", 50)
        self.event("info", "2 job(s) that waited for you to sign in or to clear a security check went back to jobwatch's "
                           "signed-in windows", 60)
        with mock.patch.object(notify, "notify", return_value={}):
            sessions.invite(self.s, "naukri")
            self.at(70)
            sessions.alert_family(self.s, "Workday", [("host:acme.wd5.myworkdayjobs.com", 3)])
            self.at(71)
        r = report.last_night(self.s, NIGHT, MORNING)
        self.assertEqual(r["event_counts"], {"unsent": 1, "search_stopped": 2, "hung": 1, "probe": 1, "resumed": 1,
                                             "asked": 2})
        self.assertEqual(r["site_events"]["asked"], [("Naukri", 1), ("acme.wd5.myworkdayjobs.com", 1)])
        self.assertTrue(r["events"]["probe"][0]["text"].startswith("jobwatch's first application on careers-initech"))

    def test_a_run_stopped_at_its_submit_marker_is_not_a_failure(self):
        from jobwatch import linkedinlane
        note = linkedinlane.UNSENT_NOTE.format(why=linkedinlane.UNSENT_WHY["cap"])
        self.job([("ERROR", "not started: jobwatch was closed or restarted", 30), ("ERROR", note, 30)], source="instahyre")
        self.job([("ERROR", "could not read the form: KeyError", 40)], source="lever")
        r = report.last_night(self.s, NIGHT, MORNING)
        self.assertEqual((r["errors"]["total"], r["errors"]["failed"]), (2, 1))
        self.assertEqual(r["unsent"], {"total": 1, "by_reason": [("the daily limit was reached", 1)]})
        self.assertEqual({v["vendor"]: (v["errors"], v["unsent"]) for v in r["vendors"]}, {"instahyre": (0, 1), "lever": (1, 0)})
        self.assertIn("1 job was stopped before Submit and not sent (the daily limit was reached): no attempt was spent; "
                      "jobwatch tries again later.", r["headlines"])
        self.assertIn("1 application failed, 1 of them on lever.", r["headlines"])

    def test_an_offline_site_is_not_a_failure_and_is_named_by_its_host(self):
        from jobwatch.apply import siteflows
        from jobwatch.db import STALE_QUEUED_NOTE
        host = "careers-initech.icims.com"
        jid = self.site_job([("QUEUED", "", 20), ("ERROR", STALE_QUEUED_NOTE, 21)])
        self.event("warn", f"{host} job {jid}: " + siteflows.OFFLINE_NOTE.format(host=host), 21)
        self.site_job([("ERROR", siteflows.OFFLINE_NOTE.format(host="acme.wd5.myworkdayjobs.com"), 30)],
                      host="acme.wd5.myworkdayjobs.com")
        released = self.job([("ERROR", STALE_QUEUED_NOTE, 40)])          # a restart, no offline event: a real failure
        r = report.last_night(self.s, NIGHT, MORNING)
        self.assertEqual(r["errors"]["total"], 3)
        self.assertEqual(r["errors"]["failed"], 1)
        self.assertEqual(r["errors"]["failed_by_vendor"], [("greenhouse", 1)])
        self.assertEqual(r["offline"], {"total": 2, "by_site": [("acme.wd5.myworkdayjobs.com", 1), (host, 1)]})
        self.assertIn((host, report.OFFLINE_WORDS, 1), r["errors"]["by_reason"])
        self.assertIn(("greenhouse", "not started", 1), r["errors"]["by_reason"])
        self.assertEqual({v["vendor"]: (v["errors"], v["offline"]) for v in r["vendors"]},
                         {"acme.wd5.myworkdayjobs.com": (0, 1), host: (0, 1), "greenhouse": (1, 0)})
        h = r["headlines"]
        self.assertIn("1 application failed, 1 of them on greenhouse.", h)
        self.assertIn("2 jobs were not sent because the site was offline (acme.wd5.myworkdayjobs.com, %s): nothing was sent "
                      "and no attempt was spent; jobwatch tries again later." % host, h)
        self.assertFalse(any(" on site." in x for x in h))
        self.assertTrue(released)

    def test_the_signed_in_sites_notes_read_as_plain_reasons(self):
        from jobwatch import sessionlane, sessions
        from jobwatch.apply import linkedin, siteflows
        tenant = "acme.wd5.myworkdayjobs.com"
        for note in (sessions.signed_out_note("wellfound"), sessions.signed_out_note("wellfound"), linkedin.SIGNED_OUT_NOTE,
                     sessionlane.CHALLENGE_NOTE.format(label="Glassdoor"), linkedin.CHALLENGE_NOTE,
                     siteflows.TENANT_SIGNIN_NOTE.format(host=tenant),
                     sessionlane.ELSEWHERE_NOTE.format(label="Instahyre", host="example.com", url="https://example.com/x")):
            self.job([("NEEDS_HUMAN", note, 50)])
        reasons = dict(report.last_night(self.s, NIGHT, MORNING)["needs_you"]["by_reason"])
        self.assertEqual(reasons, {"jobwatch's Wellfound window was signed out": 2,
                                   "jobwatch's LinkedIn window was signed out": 1,
                                   "a security check on Glassdoor, which pauses the site": 1,
                                   "a security check on LinkedIn, which pauses the site": 1,
                                   "an account to sign in to or create on %s" % tenant: 1,
                                   "an Apply button on Instahyre that leads to another site": 1})

    def test_short_keeps_words_whole_and_apostrophes(self):
        self.assertEqual(report._short("the company's form didn't load. Try again later"), "the company's form didn't load")
        self.assertEqual(report._short("the site said 'closed' for this job"), "the site said for this job")
        long = "word " * 30
        out = report._short(long)
        self.assertTrue(out.endswith(" ...") and len(out) <= 84 and "wor ..." not in out, out)
        self.assertEqual(report._short(""), "no reason given")


if __name__ == "__main__":
    unittest.main()
