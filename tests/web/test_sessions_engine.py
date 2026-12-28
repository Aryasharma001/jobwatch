"""The signed-in sites' wiring: the apply queue's routing, Auto mode's candidate selection (every fit tier, the owner's filters
kept), LinkedIn's wider fit scope for the jobs Auto mode queues, the one notification per site, pasted links, and /api/status.
Every page is a fake of tests/apply/session_fakes.py or a fake LinkedIn runner: no browser, no network."""
from __future__ import annotations

import json
import threading
import time
from unittest import mock

from jobwatch import engine, linkedinlane, net, notify, sessions
from jobwatch.apply import linkedin as li
from jobwatch.models import Fit, Profile

from tests.web.helpers import WebBase, mk_job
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

    def test_a_job_you_answered_goes_back_to_its_sites_lane(self):
        self.on()
        jid = self.job(1)
        self.store.set_application(jid, "NEEDS_HUMAN", "missing: Notice period [unknown question]")
        out = engine.requeue_answered(self.store, [(jid, [])])
        self.assertEqual(out["queued"], [jid])
        self.wait()
        self.assertEqual(self.flow.calls[0]["job_id"], jid)
        self.assertTrue(self.flow.calls[0]["auto_submit"])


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
    def test_one_notification_per_waiting_site_and_never_twice(self):
        self.job(1)
        self.job(2, company="Globex")
        for i in (3, 5, 6):         # a host site asks once sessions.HOST_ASK_MIN jobs wait there
            self.job(i, site="host:acme.wd5.myworkdayjobs.com", company="Firm %d" % i)
        self.job(4, "Sales Executive", site="indeed")
        pending = {p["key"]: p for p in sessions.pending(self.store)}
        self.assertEqual(set(pending), {"naukri", "host:acme.wd5.myworkdayjobs.com"})
        self.assertEqual(pending["naukri"]["jobs"], 2)
        self.assertEqual(pending["naukri"]["sign_in_url"], sessions.SITES["naukri"].sign_in_url)
        self.assertIn(pending["host:acme.wd5.myworkdayjobs.com"]["sign_in_url"],
                      ["https://acme.wd5.myworkdayjobs.com/x/job/%d" % i for i in (3, 5, 6)])
        self.assertEqual(sorted(engine.session_alerts(self.store, force=True)), ["host:acme.wd5.myworkdayjobs.com", "naukri"])
        alerts = session_alerts(self.store)
        self.assertEqual(len(alerts), 2)
        naukri = next(a for a in alerts if a["title"] == "Sign in to Naukri")
        self.assertTrue(naukri["message"].startswith("2 jobs wait on Naukri. Sign in there once in jobwatch's Naukri window "
                                                     "and jobwatch applies to them for you."))
        self.assertEqual(sessions.get(self.store, "naukri")["state"], "asked")
        self.assertEqual(engine.session_alerts(self.store, force=True), [])
        self.assertEqual(len(session_alerts(self.store)), 2)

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

    def test_an_on_site_asks_again_once_it_is_signed_out(self):
        self.on()
        self.job(1)
        self.assertEqual(sessions.pending(self.store), [])
        self.assertEqual(engine.session_alerts(self.store, force=True), [])
        sessions.mark_signed_out(self.store, "naukri")
        self.assertEqual([p["key"] for p in sessions.pending(self.store)], ["naukri"])
        self.assertEqual(engine.session_alerts(self.store, force=True), ["naukri"])
        self.assertIn("not signed in any more", session_alerts(self.store)[0]["message"])
        self.assertEqual(sessions.get(self.store, "naukri")["state"], "on")
        self.assertEqual(engine.session_alerts(self.store, force=True), [])

    def test_the_minute_tick_raises_them_at_most_every_few_minutes(self):
        self.job(1)
        engine.apply_tick(self.store)
        self.assertEqual(len(session_alerts(self.store)), 1)
        sessions.turn_off(self.store, "naukri")
        with mock.patch.object(sessions, "ask_due", return_value=True):
            engine.apply_tick(self.store)
        self.assertEqual(len(session_alerts(self.store)), 1)


class PastedLinks(Wiring):
    def test_a_link_to_an_on_board_is_stored_without_a_request_and_queued(self):
        self.on()
        boom = AssertionError("fetched")
        with mock.patch.object(net, "http_get", side_effect=boom), mock.patch.object(net, "get_json", side_effect=boom):
            out = engine.add_leads(self.store, engine.load_profile(), "https://www.naukri.com/job-listings-backend-acme-12")
        self.assertEqual(len(out), 1)
        r = out[0]
        self.assertEqual(r["status"], "found", r)
        row = self.store.get_job(r["jobs"][0]["id"])
        self.assertEqual((row["source"], row["url"], row["company"]), ("naukri", "https://www.naukri.com/job-listings-backend-acme-12", ""))
        self.wait()
        self.assertEqual(self.flow.calls[0]["job_id"], row["id"])

    def test_an_off_board_stores_the_link_without_a_request_and_asks(self):
        score = self.match.score            # the real matcher's answer for a placeholder title
        p = mock.patch.object(self.match, "score", side_effect=lambda j, pr, *a: Fit("excluded", 0, reasons=[
            "not a software engineering role"]) if j.title == "Naukri job" else score(j, pr))
        p.start()
        self.addCleanup(p.stop)
        boom = AssertionError("fetched")
        with mock.patch.object(net, "http_get", side_effect=boom), mock.patch.object(net, "get_json", side_effect=boom):
            r = engine.add_leads(self.store, engine.load_profile(), "https://www.naukri.com/job-listings-x-1")[0]
            li_r = engine.add_leads(self.store, engine.load_profile(), "https://www.linkedin.com/jobs/view/1234567890/")[0]
        self.assertEqual(r["status"], "found", r)
        self.assertEqual(r["message"], "Added the Naukri job. jobwatch never fetches Naukri pages itself: sign in to Naukri once "
                                       "under Settings, Signed-in sites, and jobwatch applies to it in its own Naukri window.")
        row = self.store.get_job(r["jobs"][0]["id"])
        self.assertEqual((row["source"], row["title"], row.get("app_status") or ""), ("naukri", "Naukri job", ""))
        self.assertEqual([(p["key"], p["jobs"]) for p in sessions.pending(self.store)], [("naukri", 1)])
        self.assertEqual(engine.session_alerts(self.store, force=True), ["naukri"])
        self.assertEqual((self.flow.calls, self.lanes.live_ids()), ([], set()))
        self.assertEqual(li_r["status"], "off_limits")      # LinkedIn while off: nothing stored (docs/LINKEDIN.md)
        self.assertIn("LinkedIn pages are never fetched by jobwatch.", li_r["message"])
        self.assertTrue(li_r["message"].endswith("You can sign in to LinkedIn once under Settings, Signed-in sites, and "
                                                 "jobwatch then applies there for you."), li_r["message"])
        sessions.dismiss(self.store, "naukri")
        again = engine.add_leads(self.store, engine.load_profile(), "https://www.naukri.com/job-listings-x-2")[0]
        self.assertEqual((again["status"], again["jobs"]), ("off_limits", []))     # Not this site: nothing more is stored


class Status(WebBase):
    def test_api_status_lists_the_sites_without_private_data(self):
        sessions.accept(self.store, "host:acme.wd5.myworkdayjobs.com")
        s, _h, body = self.get("/api/status")
        self.assertEqual(s, 200)
        data = json.loads(body)
        rows = {r["key"]: r for r in data["sessions"]}
        self.assertEqual(list(rows)[:7], list(sessions.SITES))
        self.assertEqual((rows["host:acme.wd5.myworkdayjobs.com"]["state"], rows["naukri"]["state"]), ("on", "off"))
        for r in rows.values():
            self.assertTrue({"label", "state", "state_text", "cap", "today", "hold", "queued", "running"} <= set(r))
        self.assertNotIn(self.tmp, body)
        self.assertNotIn("site-browsers", body)
