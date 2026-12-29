"""Signed-in sites, the fixes of 2026-12-29 (docs/SESSIONS.md, "Decisions made while fixing"): the notification card keeps a site
it asked about, the notification opens #sessions, the job feeds and small employer sites ask nobody, a job the title leaves
undecided is queued and checked on its own page, an offline tenant is no attempt, a job on a board that is not on is never opened.
Fakes of tests/apply/session_fakes.py only: no browser, no network."""
from __future__ import annotations

import time
from unittest import mock

from jobwatch import engine, linkedinlane, matching, net, sessionlane, sessions
from jobwatch.apply import linkedin as li
from jobwatch.apply import runner, siteflows
from jobwatch.db import STALE_QUEUED_NOTE
from jobwatch.models import Profile
from jobwatch.web.routes import sessions as sessions_routes
from jobwatch.web.views import _sessions as view

from tests.apply import session_fakes as F
from tests.web.helpers import mk_job
from tests.web.test_sessions_engine import Wiring, session_alerts

HOST = "host:acme.wd5.myworkdayjobs.com"
TENANT = "host:careers-acme.icims.com"
GOOD = ("We build backend services in Python and Go. You will design REST APIs, distributed systems and microservices, write "
        "unit tests, review code and run services on Kubernetes and AWS. 3+ years of software engineering experience.")
SENIOR = GOOD.replace("3+ years", "12+ years")


class Card(Wiring):
    def test_a_site_stays_on_the_card_once_its_notification_went_out(self):
        self.job(1)
        self.job(2, company="Globex")
        self.assertEqual(engine.session_alerts(self.store, force=True), ["naukri"])
        self.assertEqual(sessions.get(self.store, "naukri")["state"], "asked")
        self.assertEqual(sessions.pending(self.store), [])                    # the engine asks no second time
        self.assertEqual([(p["key"], p["jobs"]) for p in sessions.pending(self.store, asked=True)], [("naukri", 2)])
        self.assertEqual(sessions_routes.pending_vm(self.store), (view.Pending("naukri", "Naukri", 2,
                                                                               sessions.terms_note("naukri")),))
        self.assertEqual(engine.session_alerts(self.store, force=True), [])
        sessions.dismiss(self.store, "naukri")
        self.assertEqual((sessions.pending(self.store, asked=True), sessions_routes.pending_vm(self.store)), ([], ()))

    def test_the_notification_opens_the_sessions_section(self):
        self.job(1)
        engine.session_alerts(self.store, force=True)
        self.assertEqual([a["link"] for a in session_alerts(self.store)], ["/settings#sessions"])
        self.assertEqual(sessions.LINK, view.HREF)


class Noise(Wiring):
    def host_job(self, i, host, company=None):
        return self.job(i, site="host:" + host, company=company or "Firm %d" % i)

    def test_small_employer_sites_ask_nobody_and_show_in_settings_with_their_jobs(self):
        self.job(1, company="Firm 1")
        for i in (2, 3, 4, 5):
            self.host_job(i, "big.example")
        self.host_job(6, "one.example")
        self.host_job(7, "two.example")
        self.host_job(8, "two.example")
        self.assertEqual([(p["key"], p["jobs"]) for p in sessions.pending(self.store)], [("naukri", 1), ("host:big.example", 4)])
        self.assertEqual([p["key"] for p in sessions.pending(self.store, every=True)],
                         ["naukri", "host:big.example", "host:two.example", "host:one.example"])
        self.assertEqual(sorted(engine.session_alerts(self.store, force=True)), ["host:big.example", "naukri"])
        # review 5, F-10: a host whose sign-in need is unknown is not told to sign in (sessions.sign_in_hint)
        self.assertEqual(sorted(a["title"] for a in session_alerts(self.store)), ["Let jobwatch apply on big.example",
                                                                                "Sign in to Naukri"])
        self.assertEqual([p.key for p in sessions_routes.pending_vm(self.store)], ["naukri", "host:big.example"])
        self.assertNotIn("host:one.example", [r["key"] for r in sessions.rows(self.store)])     # /api/status stays cheap
        rows = {r.key: r for r in sessions_routes.state_vm(self.store).rows}
        self.assertEqual((rows["host:one.example"].state, rows["host:one.example"].waiting), ("off", 1))
        self.assertEqual((rows["host:two.example"].state, rows["host:two.example"].waiting), ("off", 2))
        self.assertEqual((rows["naukri"].state, rows["naukri"].waiting), ("asked", 1))
        # an off host whose sign-in need nobody knows: its jobs wait until you turn it on (review 5: it said jobwatch applies)
        self.assertEqual(view.detail(rows["host:two.example"]), "2 jobs wait on two.example. Turn it on and jobwatch applies to "
                                                                "them in its own window; sign in there if it asks you to.")
        self.assertEqual(view.detail(rows["host:one.example"]), "1 job waits on one.example. Turn it on and jobwatch applies to "
                                                                "it in its own window; sign in there if it asks you to.")
        self.assertEqual(sessions.get(self.store, "host:one.example")["state"], "off")
        self.assertEqual(engine.session_alerts(self.store, force=True), [])

    def test_the_card_puts_the_known_boards_first(self):
        for i in range(1, 7):
            self.host_job(i, "big.example")
        self.job(9, site="indeed")
        self.assertEqual([(p.key, p.jobs) for p in sessions_routes.pending_vm(self.store)], [("indeed", 1), ("host:big.example", 6)])

    def test_feed_jobs_ask_nobody_and_are_never_queued(self):
        self.mode("auto")
        for i, name in enumerate(("remoteok", "weworkremotely", "hn_hiring"), start=1):
            j = mk_job(i, "Software Engineer", source=name, token=name, company="Firm %d" % i)
            j.url, j.apply_url = "https://feed.example/jobs/%d" % i, "https://jobs.acme.example/apply/%d" % i
            self.store.upsert_jobs([j], [self.match.score(j, Profile())])
        for i in range(4, 7):
            j = mk_job(i, "Software Engineer", source="remoteok", token="remoteok", company="Firm %d" % i)
            j.url, j.apply_url = "https://remoteok.com/remote-jobs/%d" % i, ""
            self.store.upsert_jobs([j], [self.match.score(j, Profile())])
        self.assertEqual(sessions.pending(self.store, every=True), [])
        self.assertEqual(engine.session_alerts(self.store, force=True), [])
        sessions.accept(self.store, "host:acme.example")
        self.assertEqual(engine._kick_sessions(self.store, engine.load_profile()), 0)
        self.wait()
        self.assertEqual((self.opener.dirs, self.flow.calls), ([], []))


class OffBoards(Wiring):
    def test_a_job_whose_apply_address_is_a_board_that_is_not_on_is_never_opened(self):
        self.mode("auto")
        feed = mk_job(1, "Software Engineer", source="remoteok", token="remoteok")
        feed.url, feed.apply_url = "https://remoteok.com/remote-jobs/1", "https://www.naukri.com/job-listings-backend-1"
        li_feed = mk_job(2, "Software Engineer", source="himalayas", token="himalayas", company="Globex")
        li_feed.url, li_feed.apply_url = "https://himalayas.app/jobs/2", "https://www.linkedin.com/jobs/view/2/"
        other = mk_job(3, "Software Engineer", source="workday", token="acme/x", company="Initech")
        other.url, other.apply_url = "https://jobs.initech.example/3", "https://www.naukri.com/job-listings-backend-3"
        ids = self.store.upsert_jobs([feed, li_feed, other], [self.match.score(j, Profile()) for j in (feed, li_feed, other)])
        jobs = [self.store.get_job(i) for i in ids]
        boom = AssertionError("a request was attempted")
        with mock.patch.object(net.socket, "getaddrinfo", side_effect=boom), \
                mock.patch.object(net.urllib.request.OpenerDirector, "open", side_effect=boom), \
                mock.patch.object(net.subprocess, "run", side_effect=boom), mock.patch.object(net, "MIN_SPACING", 0):
            for job in jobs:
                self.assertFalse(sessionlane.claims(self.store, job), job["id"])
                self.assertFalse(linkedinlane.claims(self.store, job), job["id"])
                self.assertFalse(self.send(job["id"]), job["id"])
                with self.assertRaises(net.HttpError) as cm:
                    net.http_get(job["apply_url"])
                self.assertEqual(cm.exception.status, net.BLOCKED)
            engine._kick(self.store, engine.load_profile(), "auto", None, "test")
            self.wait()
            self.assertTrue(engine.APPLY.wait_idle(10))
            self.assertEqual((self.opener.dirs, self.flow.calls, self.apply.runs), ([], [], []))
            sessions.accept(self.store, "naukri")              # the feeds' postings stay on no site even then
            self.assertEqual([sessionlane.claims(self.store, j) for j in jobs], [False, False, True])
            self.assertFalse(self.send(jobs[0]["id"]))


class Undecided(Wiring):
    def setUp(self):
        super().setUp()
        self.match = matching                  # the real matcher: an unusual title waits for its description
        self.mode("auto")
        engine.save_pacing(self.store, engine.load_profile(), company_cooldown_days=0)
        self.on()

    def undecided(self, i, company):
        jid = self.job(i, "Technologist", company=company)
        self.assertTrue(engine.undecided(self.store.get_job(jid)), self.store.get_job(jid))
        return jid

    def test_an_undecided_job_of_an_on_site_is_queued_and_its_page_decides(self):
        fits, skipped = self.undecided(1, "Firm 1"), self.undecided(2, "Firm 2")
        unread = self.undecided(3, "Firm 3")
        details = {fits: GOOD, skipped: SENIOR}
        self.flow.submit = True
        self.flow.result = ("SUBMITTED", "confirmed by the site")

        def read_page(page, kw):
            jid = self.flow.calls[-1]["job_id"]
            if jid in details:
                return kw["check_job"]({"title": "Technologist", "company": self.store.get_job(jid)["company"],
                                        "location": "Bengaluru, India", "description": details[jid]}, "")
            return None

        self.flow.before = read_page
        self.assertEqual(engine._kick_sessions(self.store, engine.load_profile()), 3)
        self.wait()
        self.assertEqual(sorted(c["job_id"] for c in self.flow.calls), sorted([fits, skipped, unread]))
        self.assertEqual(self.app(fits)[0], "SUBMITTED")
        self.assertFalse(engine.undecided(self.store.get_job(fits)))               # its description was stored and scored
        self.assertIn(self.store.get_job(fits)["tier"], ("strong", "stretch"))
        status, note = self.app(skipped)
        self.assertEqual(status, "SKIPPED")
        self.assertIn("asks 12+ yrs", note)
        self.assertEqual(self.flow.pressed, [self.store.get_job(fits)["url"]])     # the skipped one was never pressed
        self.assertEqual((self.app(unread)[0], self.flow.refused), ("FILLED", 1))   # never read: never submitted
        self.assertEqual(self.page.calls, [])

    def test_linkedin_s_lane_reads_and_checks_an_undecided_job_too(self):
        li.save_settings(self.store, linkedin_apply="1")
        seen = []

        def runner(job, answers, *, check_job, **kw):
            seen.append(job["id"])
            held = check_job({"title": job["title"], "company": job["company"], "location": "Bengaluru, India",
                              "description": SENIOR}, "")
            return li.Result(*held) if held else li.Result("FILLED", "filled on LinkedIn")

        self.li_lane.runner = runner
        jid = self.linkedin_job(21, "Technologist")
        self.assertTrue(engine.undecided(self.store.get_job(jid)))
        self.assertEqual(engine._kick_sessions(self.store, engine.load_profile()), 1)
        self.assertTrue(self.li_lane.wait_idle(10))
        self.assertEqual(seen, [jid])
        status, note = self.app(jid)
        self.assertEqual(status, "SKIPPED")
        self.assertIn("asks 12+ yrs", note)

    def test_the_owners_filters_still_hold_before_the_window_opens(self):
        self.mode("auto", exclude_words=["technologist"])
        first = self.undecided(1, "Firm 1")
        self.assertEqual(engine._kick_sessions(self.store, engine.load_profile()), 0)
        self.store.set_job_state(first, "dismissed")
        self.mode("auto")
        jid = self.undecided(2, "Firm 2")
        self.store.suppress_company("Firm 2")
        self.assertEqual(engine._kick_sessions(self.store, engine.load_profile()), 0)
        self.assertTrue(self.send(jid))                       # sent anyway: the lane's own check before its window opens
        self.wait()
        self.assertEqual((self.app(jid), self.opener.dirs), (("SKIPPED", "you are not interested in Firm 2"), []))
        by_hand = self.undecided(3, "Firm 3")
        self.store.set_job_state(by_hand, "applied_manually")
        self.mode("auto", max_posting_age_days=7)
        old = mk_job(4, "Technologist", source="naukri", token="naukri", company="Firm 4")
        old.url, old.apply_url, old.posted = "https://www.naukri.com/job-listings-4", "", "2025-01-02"
        old = self.store.upsert_jobs([old], [matching.score(old, Profile())])[0]
        self.assertTrue(engine.undecided(self.store.get_job(old)))
        self.assertEqual(engine._kick_sessions(self.store, engine.load_profile()), 0)
        self.mode("auto")
        self.assertEqual(engine._kick_sessions(self.store, engine.load_profile()), 1)     # the old one, now that age is no limit
        self.wait()
        self.assertEqual([c["job_id"] for c in self.flow.calls], [old])

    def test_a_retry_follows_the_retry_rules(self):
        jid = self.undecided(1, "Firm 1")
        self.store.set_application(jid, "QUEUED", "x")
        self.store.set_application(jid, "ERROR", "the page did not load")
        self.assertEqual(engine._kick_sessions(self.store, engine.load_profile()), 0)        # inside the back-off
        self.store.set_application(jid, "ERROR", STALE_QUEUED_NOTE)
        self.assertEqual(engine._kick_sessions(self.store, engine.load_profile()), 1)        # not an attempt: back at once
        self.wait()
        other = self.undecided(2, "Firm 2")
        for _ in range(engine.APPLY_RETRIES + 1):
            self.store.set_application(other, "QUEUED", "x")
            self.store.set_application(other, "ERROR", "the page did not load")
        with mock.patch.object(engine, "RETRY_BACKOFF_S", -3600):
            self.assertEqual(engine._kick_sessions(self.store, engine.load_profile()), 0)    # out of attempts


class Offline(Wiring):
    def offline_page(self):
        page = F.FakeSitePage()

        def goto(url, wait_until=None, timeout=None):
            page.visits.append(url)
            raise RuntimeError(f"Page.goto: net::ERR_NAME_NOT_RESOLVED at {url}")
        page.goto = goto
        return page

    def test_an_offline_tenant_is_no_attempt_and_the_site_waits_an_hour(self):
        self.mode("auto")
        self.on(TENANT)
        down = self.offline_page()
        self.opener.pages = [down]
        first, second = self.job(1, site=TENANT, company="Firm 1"), self.job(2, site=TENANT, company="Firm 2")
        self.send(first)
        self.send(second)
        hold = self.hold(TENANT)
        self.assertTrue(hold.startswith("careers-acme.icims.com is offline right now, so nothing was sent; jobwatch tries again "
                                        "in 1 hour, at "), hold)
        self.assertEqual(self.app(first), ("ERROR", hold))       # the plain sentence, not "jobwatch was closed or restarted"
        self.assertIn(("ERROR", STALE_QUEUED_NOTE), [(h["status"], h["note"]) for h in self.store.application_history(first, 9)])
        self.assertEqual(self.app(second)[0], "QUEUED")
        self.assertEqual(len(self.opener.dirs), 1)
        self.assertEqual(self.flow.calls, [])
        log = [(e["kind"], e["text"]) for e in self.store.application_events(first)]
        self.assertIn(("released", siteflows.OFFLINE_NOTE.format(host="careers-acme.icims.com")), log)
        retry_before = "9999-12-31T00:00:00"
        again = self.store.apply_candidates(sessions.job_sources(), 50, retry_before=retry_before, max_attempts=1,
                                            tiers=("strong", "stretch", "other"))
        self.assertIn(first, [r["id"] for r in again])          # one QUEUED, one released: no attempt spent
        lane = self.lanes.lane(TENANT)
        self.opener.pages = [F.FakeSitePage()]
        with lane._cond:
            lane._offline = (time.time() - 1, lane._offline[1])     # the hour is over: one job tries again
        self.wait()
        self.assertEqual(len(self.opener.dirs), 2)
        self.assertEqual(self.app(second)[0], "FILLED")

    def test_a_failure_elsewhere_is_an_ordinary_error(self):
        self.mode("auto")
        self.on(HOST)
        self.opener.pages = [self.offline_page()]
        jid = self.job(1, site=HOST)
        self.send(jid)
        self.wait()
        status, note = self.app(jid)
        self.assertEqual(status, "ERROR")
        self.assertIn("ERR_NAME_NOT_RESOLVED", note)
        self.assertEqual(self.lanes.lane(HOST).status()["hold"], "")

    def test_the_flows_own_offline_note_holds_the_site_too(self):
        self.mode("auto")
        self.on(TENANT)
        self.flow.result = ("ERROR", siteflows.OFFLINE_NOTE.format(host="careers-acme.icims.com"))
        jid, later = self.job(1, site=TENANT), self.job(2, site=TENANT, company="Globex")
        self.send(jid)
        self.send(later)
        hold = self.hold(TENANT)
        self.assertIn("offline right now", hold)
        self.assertEqual(self.app(jid), ("ERROR", hold))
        self.assertEqual((self.app(later)[0], len(self.flow.calls)), ("QUEUED", 1))


class TenantSignIn(Wiring):
    def test_a_job_parked_with_the_tenant_sign_in_words_asks_again(self):
        self.mode("auto")
        self.on(HOST)
        jid = self.job(1, site=HOST)
        self.flow.result = siteflows.Result("NEEDS_HUMAN", siteflows.signed_out_note(HOST), signed_out=True)
        self.send(jid)
        self.wait()
        self.assertEqual(self.app(jid), ("NEEDS_HUMAN", siteflows.TENANT_SIGNIN_NOTE.format(host=HOST[5:])))
        self.assertTrue(sessions.is_signed_out(self.store, HOST))
        self.assertEqual([(p["key"], p["jobs"]) for p in sessions.pending(self.store)], [(HOST, 1)])


class ChallengeInTheFlow(Wiring):
    def test_the_captcha_note_of_the_applier_pauses_the_site(self):
        self.mode("auto")
        self.on()
        self.flow.result = lambda page, kw: siteflows._result("NEEDS_HUMAN", runner.CAPTCHA_PAGE_NOTE, "naukri")
        jid = self.job(1)
        self.send(jid)
        self.wait()
        self.assertEqual(self.app(jid), ("NEEDS_HUMAN", sessionlane.CHALLENGE_NOTE.format(label="Naukri")))   # its own words
        self.assertTrue(sessions.paused(self.store, "naukri"))

