"""The signed-in sites' wiring: the apply queue's routing, Auto mode's candidate selection (every fit tier, the owner's filters
kept), LinkedIn's wider fit scope for the jobs Auto mode queues, the one notification per site, and pasted links.
Every page is a fake of tests/apply/session_fakes.py or a fake LinkedIn runner: no browser, no network."""
from __future__ import annotations

import threading
import time
from unittest import mock

from jobwatch import engine, linkedinlane, net, notify, sessions
from jobwatch.apply import linkedin as li
from jobwatch.models import Fit, Profile

from tests.web.helpers import mk_job
from tests.web.test_sessions_lane import LaneBase


def session_alerts(store):
    return [a for a in notify.alerts_since(0) if a["kind"] == "session"]


class Wiring(LaneBase):
    def setUp(self):
        super().setUp()
        self.li_lane = linkedinlane.LinkedInLane()
        self.li_lane.idle_exit_s, self.li_lane.poll_s = 0.05, 0.02
        self.li_lane.sleep = lambda s: None
        p = mock.patch.object(linkedinlane, "LANE", self.li_lane)
        p.start()
        self.addCleanup(p.stop)
        c = mock.patch.object(engine, "setup_checklist", return_value=[])
        c.start()
        self.addCleanup(c.stop)
        engine._session_alert["at"] = None
        self.store.set_setting(getattr(sessions, "INVITED_KEY", "session_invited"), "before")   # the boards were invited already

    def tearDown(self):
        self.li_lane.stop(5)
        super().tearDown()

    def linkedin_job(self, i, title):
        j = mk_job(i, title, source="linkedin", token="linkedin")
        j.url, j.apply_url = "https://www.linkedin.com/jobs/view/%d/" % i, ""
        return self.store.upsert_jobs([j], [self.match.score(j, Profile())])[0]


class Routing(Wiring):
    def test_the_apply_queue_hands_claimed_jobs_to_their_sites_lane(self):
        self.on()
        release = threading.Event()
        self.addCleanup(release.set)
        self.flow.before = lambda page, kw: release.wait(5) and None
        jid = self.job(1)
        self.assertTrue(engine.APPLY.submit(self.store, jid, auto_submit=True, origin="auto"))
        end = time.monotonic() + 5
        while not engine.APPLY.status()["lanes"].get("session:naukri", {}).get("running") and time.monotonic() < end:
            time.sleep(0.01)
        st = engine.APPLY.status()
        self.assertEqual(st["lanes"]["session:naukri"]["running"], 1)
        self.assertIn(jid, engine.APPLY.live_ids())
        self.assertEqual(engine.APPLY.pending(), 1)
        self.assertIn("session:naukri", [w["lane"] for w in st["workers"]])
        self.assertFalse(engine.APPLY.submit(self.store, jid, auto_submit=True, origin="auto"))
        self.assertTrue(engine.APPLY.cancel(jid))
        release.set()
        self.wait()
        self.assertEqual(self.opener.dirs, [str(sessions.profile_dir("naukri"))])

    def test_a_job_queued_before_its_site_was_on_is_handed_over_when_it_starts(self):
        jid = self.job(1)
        self.on()
        engine.APPLY._do(self.store, jid, True, [], origin="auto")
        self.wait()
        self.assertEqual(len(self.flow.calls), 1)
        self.assertEqual(self.apply.runs, [])


class Candidates(Wiring):
    def test_auto_mode_queues_every_fit_tier_of_an_on_site_with_the_owners_filters(self):
        self.mode("auto", auto_scope="strong", exclude_words=["blockchain"], max_posting_age_days=60)
        engine.save_pacing(self.store, engine.load_profile(), company_cooldown_days=0)
        self.on()
        strong = self.job(1, "Software Engineer", company="Firm 1")
        stretch = self.job(2, "Platform Engineer", company="Firm 2")
        other = self.job(3, "Senior Engineer", company="Firm 3")
        hard = self.job(4, "Backend Engineer", company="Firm 4", fit=Fit("other", 40, reasons=["location: Pune"]))
        word = self.job(5, "Blockchain Engineer", company="Firm 5")
        self.store.suppress_company("Firm 6")
        turned_down = self.job(6, "Software Engineer", company="Firm 6")
        old = mk_job(7, "Software Engineer", source="naukri", token="naukri", company="Firm 7")
        old.url, old.apply_url, old.posted = "https://www.naukri.com/job-listings-7", "", "2025-01-02"
        old = self.store.upsert_jobs([old], [self.match.score(old, Profile())])[0]
        elsewhere = self.job(8, "Software Engineer", company="Firm 8", site="indeed")
        tenant = self.job(9, "Software Engineer", company="Firm 9", site="host:acme.wd5.myworkdayjobs.com")
        got = engine._kick(self.store, engine.load_profile(), "auto", None, "test")
        self.wait()
        ran = sorted(c["job_id"] for c in self.flow.calls)
        self.assertEqual(ran, sorted([strong, stretch, other]))
        for jid in (hard, word, turned_down, old, elsewhere, tenant):
            self.assertIsNone(self.store.get_job(jid).get("app_status") or None, jid)
        self.assertGreaterEqual(got["queued"], 3)
        sessions.accept(self.store, "host:acme.wd5.myworkdayjobs.com")
        engine._kick(self.store, engine.load_profile(), "auto", None, "test")
        self.wait()
        self.assertEqual(self.flow.calls[-1]["job_id"], tenant)
        self.assertEqual(self.opener.dirs[-1], str(sessions.profile_dir("host:acme.wd5.myworkdayjobs.com")))

    def test_review_mode_and_off_sites_queue_nothing(self):
        self.on()
        self.job(1)
        self.mode("review")
        engine._kick(self.store, engine.load_profile(), "review", None, "test")
        self.wait()
        self.assertEqual(self.flow.calls, [])
        self.mode("auto")
        sessions.turn_off(self.store, "naukri")
        engine._kick(self.store, engine.load_profile(), "auto", None, "test")
        self.wait()
        self.assertEqual(self.flow.calls, [])

    def test_the_sites_daily_cap_limits_what_is_queued(self):
        self.on()
        sessions.set_cap(self.store, "naukri", 2)
        engine.save_pacing(self.store, engine.load_profile(), company_cooldown_days=0)
        for i in range(1, 6):
            self.job(i, company="Firm %d" % i)
        self.assertEqual(engine._kick_sessions(self.store, engine.load_profile()), 2)

    def test_linkedin_takes_every_tier_for_the_jobs_auto_mode_queues(self):
        self.mode("auto", auto_scope="strong")
        li.save_settings(self.store, linkedin_apply="1")
        seen = []

        def runner(job, answers, *, check_job, **kw):
            held = check_job({"title": job["title"], "company": job["company"], "location": "Bengaluru, India"}, "")
            seen.append(job["id"])
            return held and li.Result(*held) or li.Result("FILLED", "filled on LinkedIn")

        self.li_lane.runner = runner
        stretch = self.linkedin_job(11, "Platform Engineer")
        engine._kick(self.store, engine.load_profile(), "auto", None, "test")
        self.assertTrue(self.li_lane.wait_idle(10))
        self.assertEqual(seen, [stretch])
        self.assertEqual(self.store.get_job(stretch)["app_status"], "FILLED")
        pasted = self.linkedin_job(12, "Platform Engineer")
        self.li_lane.submit(self.store, pasted, auto_submit=True, origin="auto")
        self.assertTrue(self.li_lane.wait_idle(10))
        self.assertEqual(self.store.get_job(pasted)["app_status"], "SKIPPED")


class Notifications(Wiring):

    def test_nothing_is_asked_while_applying_is_off_or_for_a_dismissed_site(self):
        self.job(1)
        self.mode("off")
        self.assertEqual(engine.session_alerts(self.store, force=True), [])
        self.mode("review")
        self.assertEqual([p["key"] for p in sessions.pending(self.store)], ["naukri"])
        sessions.dismiss(self.store, "naukri")
        self.assertEqual(sessions.pending(self.store), [])
        self.assertEqual(engine.session_alerts(self.store, force=True), [])
        self.assertEqual(session_alerts(self.store), [])
        sessions.turn_off(self.store, "naukri")
        sessions.mark_asked(self.store, "naukri")
        self.assertEqual((sessions.get(self.store, "naukri")["state"], sessions.pending(self.store)), ("asked", []))

    def test_jobs_outside_the_owners_filters_ask_nothing(self):
        self.mode("auto", exclude_words=["blockchain"])
        self.job(1, "Blockchain Engineer")
        self.job(2, "Backend Engineer", company="Firm 2", fit=Fit("other", 40, reasons=["location: Pune"]))
        self.store.suppress_company("Firm 3")
        self.job(3, company="Firm 3")
        self.assertEqual(sessions.pending(self.store), [])
