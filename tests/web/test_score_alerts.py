"""Score alerts: one loud alert per job that reaches the alert score (Settings, default 80) at ingest, after its description is
read, after a re-score or from a lead; one summary for what first scans store; the per-cycle popup cap; never for a job applied
to, dismissed or at a company you skip; the Settings field."""
from __future__ import annotations

import os
import re
import sqlite3
import tempfile
import unittest
from unittest import mock

from jobwatch import db, engine, notify
from jobwatch.db import Store
from jobwatch.models import Company, Fit, Profile

from tests.web.helpers import Base, WebBase, mk_job


class Upgrade(unittest.TestCase):
    def test_jobs_stored_before_score_alerts_existed_are_told_about_once(self):
        # the owner's existing strong fits were never alerted: after the upgrade they are due (alert_due gives one summary)
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "jobwatch.db")
            c = sqlite3.connect(path)
            c.execute(db._TABLES[1])
            c.execute("INSERT INTO jobs(key, source, company, title, tier, score) VALUES('greenhouse:globex:1', 'greenhouse', "
                      "'Globex', 'Backend Engineer', 'strong', 95)")
            c.commit()
            c.close()
            s = Store(path)
            try:
                old = s.notify_candidates(80)
                self.assertEqual(len(old), 1)
                jid = s.upsert_jobs([mk_job(2, "Backend Developer", token="globex", company="Globex")], [Fit("strong", 90)])[0]
                self.assertEqual(sorted(s.notify_candidates(80)), sorted(old + [jid]))
                self.assertEqual((s.mark_notified([jid, jid]), s.mark_notified([jid])), ([jid], []))
                self.assertEqual(s.notify_candidates(80), old)
            finally:
                s.close()


def tier(n):
    return "strong" if n >= 70 else "stretch" if n >= 50 else "other"


class ScoreMatching:
    """The score is in the title ("score 85"); a 'NEEDDESC' title scores 60 until its description is read, then 88. `bump` is
    added to every score in the title (a re-score that lifts jobs)."""

    def __init__(self):
        self.bump = 0

    def score(self, job, profile):
        if "NEEDDESC" in job.title:
            n = 60 if job.description is None else 88
            return Fit(tier(n), n, needs_description=job.description is None)
        m = re.search(r"score (\d+)", job.title)
        n = min(100, (int(m.group(1)) if m else 20) + self.bump)
        return Fit(tier(n), n)


class Recorder:
    """Every notify.notify call, nothing sent."""

    def __init__(self, case):
        self.calls = []
        p = mock.patch.object(notify, "notify", side_effect=self.record)
        p.start()
        case.addCleanup(p.stop)

    def record(self, title, message, loud=True, speak="", link="", job_id=None, os_level=True, kind="job"):
        self.calls.append(dict(title=title, message=message, loud=loud, link=link, job_id=job_id, os_level=os_level, kind=kind))
        return {}

    def popups(self):
        return [c for c in self.calls if c["os_level"]]

    def loud(self):
        return [(c["title"], c["job_id"]) for c in self.calls if c["loud"]]


def job(i, title, company="Globex", token="globex"):
    return mk_job(i, title, token=token, company=company)


class ScoreAlertBase(Base):
    def setUp(self):
        super().setUp()
        self.m = ScoreMatching()
        engine.matching = lambda: self.m
        self.profile = Profile()
        self.src.market = [Company("Globex", "greenhouse", "globex", tier="market")]
        self.rec = Recorder(self)

    def board(self, jobs, token="globex"):
        self.src.boards[("greenhouse", token)] = list(jobs)

    def sweep(self):
        return engine.run_market_sweep(self.store, self.profile)

    def baseline(self):
        self.board([job(1, "Backend score 20")])
        self.sweep()
        self.assertEqual(self.rec.calls, [])

    def jid(self, i, token="globex"):
        return self.store.job_id_for_key(f"greenhouse:{token}:{i}")

    def rescore(self):
        engine.rescore_async(self.store, self.profile).join(30)


class AtIngest(ScoreAlertBase):
    def test_a_new_job_at_the_score_alerts_once_with_sound_popup_and_link(self):
        self.baseline()
        self.board([job(1, "Backend score 20"), job(2, "Backend score 85")])
        self.sweep()
        jid = self.jid(2)
        self.assertEqual([(c["title"], c["link"], c["job_id"], c["os_level"], c["loud"]) for c in self.rec.calls],
                         [("Strong match (85): Globex", f"/job/{jid}", jid, True, True)])
        self.sweep()
        self.rescore()
        self.assertEqual(len(self.rec.calls), 1)

    def test_told_once_survives_a_restart(self):
        self.baseline()
        self.board([job(1, "Backend score 20"), job(2, "Backend score 85")])
        self.sweep()
        self.store.close()
        self.store = Store()
        self.assertEqual(self.store.notify_candidates(80), [])
        self.rescore()
        self.sweep()
        self.assertEqual(len(self.rec.calls), 1)

    def test_a_75_does_not_pop_up_with_the_default(self):
        self.baseline()
        self.board([job(1, "Backend score 20"), job(2, "Backend score 75")])
        self.sweep()
        self.assertEqual(self.rec.popups(), [])
        self.assertEqual(self.rec.loud(), [])

    def test_alert_score_70_makes_a_75_pop_up(self):
        self.store.set_setting(engine.NOTIFY_MIN_KEY, 70)
        self.baseline()
        self.board([job(1, "Backend score 20"), job(2, "Backend score 75")])
        self.sweep()
        self.assertEqual(self.rec.loud(), [("Strong match (75): Globex", self.jid(2))])
        self.assertEqual(len(self.rec.popups()), 1)

    def test_the_setting_is_clamped(self):
        for raw, want in ((45, 50), (120, 100), ("x", 80), (None, 80), (True, 80), (85, 85)):
            self.store.set_setting(engine.NOTIFY_MIN_KEY, raw)
            self.assertEqual(engine.notify_min(self.store), want, raw)

    def test_popups_per_cycle_are_capped_then_one_summary(self):
        self.baseline()
        self.board([job(1, "Backend score 20")] + [job(i, f"Backend {i} score {90 + i}") for i in range(2, 7)])
        self.sweep()
        strong = [c for c in self.rec.calls if c["title"].startswith("Strong match")]
        self.assertEqual(len(strong), 5)
        self.assertEqual([c["os_level"] for c in strong], [True] * engine.ALERT_OS_LIMIT + [False] * 2)
        self.assertEqual([c["title"] for c in self.rec.popups()][-1], "More new jobs")
        self.assertEqual(len(self.rec.popups()), engine.ALERT_OS_LIMIT + 1)

    def test_a_new_job_at_a_company_you_skip_never_alerts(self):
        self.store.suppress_company("Globex")
        self.baseline()
        self.board([job(1, "Backend score 20"), job(2, "Backend score 95")])
        self.sweep()
        self.assertEqual(self.rec.loud(), [])


class AfterTheDescription(ScoreAlertBase):
    def test_a_job_that_crosses_the_score_once_its_description_is_read_alerts_once(self):
        self.baseline()
        self.board([job(1, "Backend score 20"), job(2, "NEEDDESC Backend")])
        self.sweep()
        jid = self.jid(2)
        self.assertEqual(self.store.get_job(jid)["score"], 88)
        self.assertEqual(self.rec.loud(), [("Strong match (88): Globex", jid)])
        self.assertEqual([c["job_id"] for c in self.rec.popups()], [jid])
        self.sweep()
        self.rescore()
        self.assertEqual(self.rec.loud(), [("Strong match (88): Globex", jid)])


class FirstSweep(ScoreAlertBase):
    def test_a_first_sweep_gives_one_summary_and_marks_its_jobs_told(self):
        self.src.market = [Company("Globex", "greenhouse", "globex", tier="market"),
                           Company("Initech", "greenhouse", "initech", tier="market"),
                           Company("Acme Corp", "greenhouse", "acme", tier="market")]
        self.board([job(1, "Backend score 90"), job(2, "Backend score 85"), job(3, "Backend score 40")])
        self.board([job(1, "Backend score 95", "Initech", "initech")], "initech")
        self.board([job(1, "Backend score 30", "Acme Corp", "acme")], "acme")
        self.sweep()
        self.assertEqual([(c["title"], c["message"], c["link"][:7], c["loud"], c["os_level"]) for c in self.rec.calls],
                         [("Strong matches found", "jobwatch found 3 jobs scoring 80 or more. Open Jobs to see them.", "/?told=",
                           True, True)])
        self.assertEqual(self.store.notify_candidates(80), [])
        self.sweep()
        self.rescore()
        self.assertEqual(len(self.rec.calls), 1)

    def test_a_first_sweep_below_the_score_says_nothing(self):
        self.board([job(1, "Backend score 60")])
        self.sweep()
        self.assertEqual(self.rec.popups(), [])


class AfterARescore(ScoreAlertBase):
    def test_applied_dismissed_and_skipped_jobs_never_alert(self):
        self.src.market.append(Company("Initech", "greenhouse", "initech", tier="market"))
        self.board([job(i, f"Backend {i} score 50") for i in range(1, 5)])
        self.board([job(9, "Backend score 50", "Initech", "initech")], "initech")
        self.sweep()
        self.store.set_job_state(self.jid(1), "applied_manually")
        self.store.set_job_state(self.jid(2), "dismissed")
        self.store.set_application(self.jid(3), "SUBMITTED", "sent")
        self.store.suppress_company("Initech")
        self.m.bump = 40
        self.rescore()
        self.assertEqual(self.rec.loud(), [("Strong match (90): Globex", self.jid(4))])
        self.board([job(10, "Backend score 99", "Initech", "initech"), job(9, "Backend score 50", "Initech", "initech")],
                   "initech")
        self.sweep()
        self.assertEqual(self.rec.loud(), [("Strong match (90): Globex", self.jid(4))])

    def test_many_jobs_lifted_by_a_rescore_give_one_summary(self):
        self.board([job(i, f"Backend {i} score 50") for i in range(1, 6)])
        self.sweep()
        self.m.bump = 40
        self.rescore()
        self.assertEqual([(c["title"], c["message"], c["link"][:7]) for c in self.rec.calls],
                         [("Strong matches found", "jobwatch found 5 jobs scoring 80 or more. Open Jobs to see them.",
                           "/?told=")])
        self.rescore()
        self.assertEqual(len(self.rec.calls), 1)


class DreamAndLeads(ScoreAlertBase):
    def test_a_dream_company_role_keeps_its_own_alert_and_is_told_once(self):
        self.src.market = []
        self.store.add_company(Company("Acme Corp", "greenhouse", "acme"))
        self.board([job(1, "Backend score 20", "Acme Corp", "acme")], "acme")
        engine.run_dream_scout(self.store, self.profile)
        self.board([job(1, "Backend score 20", "Acme Corp", "acme"), job(2, "Backend score 90", "Acme Corp", "acme")], "acme")
        engine.run_dream_scout(self.store, self.profile)
        jid = self.jid(2, "acme")
        self.assertEqual(self.rec.loud(), [("New role at your dream company: Acme Corp", jid)])
        self.rescore()
        engine.run_dream_scout(self.store, self.profile)
        self.assertEqual(self.rec.loud(), [("New role at your dream company: Acme Corp", jid)])

    def test_a_job_found_through_a_lead_alerts_once(self):
        lead = mk_job("x1", "Backend score 92", source="lever", token="firm1", company="Firm 1")
        self.src.resolve_lead = lambda text, location="": [lead]
        engine.add_leads(self.store, self.profile, "Backend Engineer at Firm 1")
        jid = self.store.job_id_for_key(lead.key)
        self.assertEqual(self.rec.loud(), [("Strong match (92): Firm 1", jid)])
        engine.add_leads(self.store, self.profile, "Backend Engineer at Firm 1")
        self.assertEqual(len(self.rec.loud()), 1)


class SettingsField(WebBase):
    def control(self, body):
        m = re.search(r'<input[^>]*\bname="notify_min_score"[^>]*>', body)
        self.assertIsNotNone(m, "no notify_min_score field")
        return m.group(0)

    def test_the_alert_score_is_shown_saved_and_checked(self):
        c = self.control(self.get("/settings")[2])
        for attr in ('type="number"', 'value="80"', 'min="50"', 'max="100"'):
            self.assertIn(attr, c)
        self.assertIn("Notify me about jobs scoring at least", self.get("/settings")[2])
        self.assertEqual(self.post("/settings", {"market_every_minutes": "15", "notify_min_score": "70"})[0], 303)
        self.assertEqual(engine.notify_min(self.store), 70)
        self.assertIn("scoring 70 or more", self.page_flash())
        for bad in ("45", "101", "abc", ""):
            self.post("/settings", {"market_every_minutes": "15", "notify_min_score": bad})
            self.assertEqual(engine.notify_min(self.store), 70, bad)
        self.assertIn('value="70"', self.control(self.get("/settings")[2]))

    def test_a_lower_alert_score_tells_about_the_jobs_it_now_reaches(self):
        j = mk_job(1, "Backend Engineer")
        jid = self.store.upsert_jobs([j], [Fit("strong", 75)])[0]
        rec = Recorder(self)
        self.post("/settings", {"market_every_minutes": "15", "notify_min_score": "70"})
        self.assertEqual(rec.loud(), [("Strong match (75): Acme Corp", jid)])
        self.post("/settings", {"market_every_minutes": "15", "notify_min_score": "60"})
        self.assertEqual(len(rec.loud()), 1)
