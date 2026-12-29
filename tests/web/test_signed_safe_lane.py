"""Signed-in sites, the review-3 fixes of 2026-12-29 (safety: a search page that never answers, the global daily cap across lanes,
the mode and hours read again at the Submit marker, one notification per tenant vendor, no sign-in window while stopping;
product: jobwatch's own signed-in submissions, the boards' invitation, practice fills, parked jobs that resume, an Apply button
that leads to another host, LinkedIn's cap day). Fakes of tests/apply/session_fakes.py only: no browser, no network, no real site."""
from __future__ import annotations

import threading
import time
from datetime import datetime, timedelta
from unittest import mock

from jobwatch import counts, engine, linkedinlane, notify, sessionlane, sessions
from jobwatch.apply import linkedin as li
from jobwatch.apply import runner
from jobwatch.applyqueue import SUBMIT_CLICKED_NOTE, UNATTENDED
from jobwatch.db import STALE_QUEUED_NOTE

from tests.apply.test_sitesearch_lane import links, wellfound
from tests.web.helpers import mk_job
from tests.web.test_sessions_engine import Wiring, session_alerts
from tests.web.test_sessions_search import SearchBase

A, B = "host:acme.example", "host:globex.example"
SITE = "wellfound"


def feed():
    return [a for a in notify.alerts_since(0) if a["kind"] == "session"]


def tries(store, jid):
    hist = store.application_history(jid, 50)
    return sum(h["status"] == "QUEUED" for h in hist) - sum(h["status"] == "ERROR" and h["note"] == STALE_QUEUED_NOTE
                                                            for h in hist)


class FrozenSearch(SearchBase):
    """SAFETY_REVIEW_3 P0-5: a result page whose own thread stops answering."""

    def test_a_search_that_never_answers_frees_the_window_and_holds_the_lane_like_an_abandoned_job(self):
        self.on()
        self.script(anchors=links(wellfound(1)))
        gate = threading.Event()
        self.addCleanup(gate.set)
        real = self.results.evaluate

        def frozen(script, arg=None):
            gate.wait(30)                       # a page whose main thread never answers (until the test lets it go)
            return real(script, arg)

        self.results.evaluate = frozen
        self.lanes.search_limit_s = 0.3
        self.assertEqual(sessionlane.search_now(self.store, SITE), "")
        self.assertTrue(self.lanes.wait_searches(5))                     # the window's claim is released by the watchdog
        self.assertIn("the Wellfound search stopped answering", " ".join(self.events("warn")))
        jid = self.job(1)
        self.assertTrue(self.send(jid))
        self.assertEqual(self.hold(SITE), sessionlane.HANG_REASON.format(label="Wellfound"))
        self.assertEqual(self.lanes.sign_in(self.store, SITE), sessionlane.HANG_SIGNIN.format(label="Wellfound"))
        self.assertIn(sessionlane.search_now(self.store, SITE), (sessionlane.SEARCH_CLAIM["hung"].format(label="Wellfound"),
                                                                 sessionlane.SEARCH_CLAIM["busy"].format(label="Wellfound")))
        self.assertEqual(self.flow.calls, [])
        gate.set()                                                       # the window answers again: the lane goes on
        self.wait()
        self.assertEqual(self.app(jid)[0], "FILLED")

    def test_a_page_whose_thread_does_not_answer_ends_the_run_and_closes_its_window(self):
        self.on()
        self.script(anchors=links(wellfound(1)))
        asked, real = [], self.results.locator

        class Frozen:
            def wait_for(self, state=None, timeout=None):     # Playwright's own time limit runs out on a frozen page
                asked.append((state, timeout))
                raise TimeoutError("Timeout 15000ms exceeded")

        self.results.locator = lambda selector: Frozen() if selector == "html" else real(selector)
        out = self.search()
        self.assertEqual(out["stopped"], "frozen")
        self.assertIn("a Wellfound page stopped answering", out["message"])
        self.assertTrue(self.opener.opened[-1].closed)
        self.assertEqual(asked[0][0], "attached")
        self.assertLessEqual(asked[0][1], sessionlane.ANSWER_MS)
        self.assertEqual(self.store.job_id_for_key("wellfound:wellfound:1000001"), None)    # nothing was read from it


class GlobalCap(Wiring):
    """SAFETY_REVIEW_3 P1-1: the global daily cap across lanes, and at most SITES_AT_ONCE sites at a time."""

    def host_job(self, i, site, company):
        return self.job(i, site=site, company=company)

    def test_two_lanes_at_the_marker_with_room_for_one_submit_once(self):
        from tests.apply import session_fakes as F
        self.mode("auto", max_apply_per_day=1)
        sessions.accept(self.store, A)
        sessions.accept(self.store, B)
        self.opener.pages = [F.FakeSitePage(), F.FakeSitePage()]       # each lane its own window
        ja, jb = self.host_job(1, A, "Acme Corp"), self.host_job(2, B, "Globex")
        barrier = threading.Barrier(2, timeout=5)
        pressed = []

        def before(page, kw):
            barrier.wait()                      # both lanes are inside a job at once
            if runner._emit(kw.get("on_record"), "submitting", {"url": page.url}):
                pressed.append(page.url)
                return "SUBMITTED", "confirmed by the fake"
            return "NEEDS_HUMAN", "missing: the application log could not be written before Submit [needs review]"

        self.flow.before = before
        real = engine.daily_cap_reached

        def slow(store, running=0):             # a slow read: without one lock for every marker both reads would see room
            got = real(store, running)
            time.sleep(0.2)
            return got

        p = mock.patch.object(engine, "daily_cap_reached", side_effect=slow)
        p.start()
        self.addCleanup(p.stop)
        self.assertTrue(self.send(ja) and self.send(jb))
        self.assertTrue(self.lanes.wait_idle(15))
        self.assertEqual(len(pressed), 1, pressed)
        self.assertEqual(engine.applied_today(self.store), 1)
        out = [self.app(ja), self.app(jb)]
        self.assertEqual(sorted(s for s, _ in out), ["ERROR", "SUBMITTED"])
        status, note = next(x for x in out if x[0] == "ERROR")
        self.assertEqual(note, "not sent: the daily limit was reached before Submit, so jobwatch did not press it; it tries this "
                               "job again later")
        refused = ja if self.app(ja)[0] == "ERROR" else jb
        self.assertEqual(tries(self.store, refused), 0)                  # no attempt spent

    def test_the_apply_queues_running_jobs_count_against_the_cap(self):
        self.mode("auto", max_apply_per_day=1)
        sessions.accept(self.store, A)
        pool = {"workers": [{"lane": UNATTENDED, "job_id": 999999}], "lanes": {}, "running": 1, "queued": 0}
        with mock.patch.object(engine.APPLY, "status", return_value=pool):
            jid = self.host_job(1, A, "Acme Corp")
            self.flow.submit = True
            self.assertTrue(self.send(jid))
            self.assertEqual(self.hold(A), linkedinlane.GLOBAL_CAP_REASON)
            self.assertEqual((self.flow.calls, self.flow.pressed), ([], []))
            self.lanes.cancel(jid)

    def test_at_most_three_sites_apply_at_once(self):
        from tests.apply import session_fakes as F
        sites = ["host:firm%d.example" % i for i in range(1, 6)]
        self.opener.pages = [F.FakeSitePage() for _ in sites]           # each lane its own window
        inside, most, lock = set(), [0], threading.Lock()
        release = threading.Event()
        self.addCleanup(release.set)

        def before(page, kw):
            me = threading.get_ident()
            with lock:
                inside.add(me)
                most[0] = max(most[0], len(inside))
            release.wait(5)
            with lock:
                inside.discard(me)

        self.flow.before = before
        ids = []
        for i, site in enumerate(sites, start=1):
            sessions.accept(self.store, site)
            ids.append(self.host_job(i, site, "Firm %d" % i))
            self.assertTrue(self.send(ids[-1]))
        end = time.monotonic() + 5
        while len(inside) < 3 and time.monotonic() < end:
            time.sleep(0.01)
        time.sleep(0.2)
        holds = [self.lanes.lane(s).status()["hold"] for s in sites]
        self.assertEqual(sum(1 for h in holds if h.startswith("jobwatch applies on at most 3 signed-in sites at a time")), 2,
                         holds)
        release.set()
        self.assertTrue(self.lanes.wait_idle(15))
        self.assertEqual(most[0], 3)
        self.assertEqual([self.app(j)[0] for j in ids], ["FILLED"] * 5)

    def test_linkedins_lane_reads_the_cap_again_at_its_marker(self):
        li_lane = self.li_lane
        sessions.accept(self.store, "linkedin")
        self.mode("auto", max_apply_per_day=1)
        other = self.add_job(77, "Data Engineer", company="Initech")
        pressed = []

        def runner_(job, answers, *, on_record=None, **kw):
            self.store.set_application(other, "UNCONFIRMED", SUBMIT_CLICKED_NOTE)   # another lane took the last place
            if not runner._emit(on_record, "submitting", {"url": job["url"]}):
                return li.Result("NEEDS_HUMAN", "missing: the application log could not be written before Submit [needs review]")
            pressed.append(job["id"])
            return li.Result("SUBMITTED", li.SENT_NOTE)

        li_lane.runner = runner_
        jid = self.linkedin_job(4100000001, "Software Engineer")
        self.assertTrue(li_lane.submit(self.store, jid, auto_submit=True, origin="auto", wide=True))
        self.assertTrue(li_lane.wait_idle(10))
        self.assertEqual(pressed, [])
        self.assertEqual(self.app(jid)[0], "ERROR")
        self.assertIn("the daily limit was reached before Submit", self.app(jid)[1])


class ReadAgainAtTheMarker(Wiring):
    """SAFETY_REVIEW_3 P2-1: Auto mode, practice and the applying hours are read again right before the press."""

    def run_with(self, change):
        self.on()
        self.flow.submit = True
        self.flow.result = ("SUBMITTED", "confirmed by the site")
        self.flow.before = lambda page, kw: change() and None
        jid = self.job(1)
        self.send(jid)
        self.wait()
        return jid

    def test_a_switch_to_review_during_the_job_presses_nothing(self):
        jid = self.run_with(lambda: self.mode("review"))
        self.assertEqual((self.flow.pressed, self.flow.refused), ([], 1))
        self.assertEqual(self.app(jid)[0], "ERROR")
        self.assertIn("Auto mode was switched off before Submit", self.app(jid)[1])
        self.assertNotIn("UNCONFIRMED", [h["status"] for h in self.store.application_history(jid, 20)])

    def test_the_applying_hours_closing_during_the_job_presses_nothing(self):
        p = mock.patch.object(engine, "apply_window_text", return_value="")
        p.start()
        self.addCleanup(p.stop)
        jid = self.run_with(lambda: setattr(engine.apply_window_text, "return_value", "Applying hours: closed now."))
        self.assertEqual(self.flow.pressed, [])
        self.assertIn("the applying hours ended before Submit", self.app(jid)[1])
        self.assertEqual(tries(self.store, jid), 0)

    def test_practice_switched_on_during_the_job_is_a_practice_fill(self):
        jid = self.run_with(lambda: self.store.set_setting("rehearsal", 1))
        self.assertEqual(self.flow.pressed, [])
        self.assertEqual(self.app(jid), ("FILLED", engine.PRACTICE_NOTE))


class TenantFamilies(Wiring):
    """SAFETY_REVIEW_3 P2-5: alert-only tenants of one vendor ask in one notification; each keeps its row in Settings."""

    def test_every_workday_tenant_in_one_line_and_every_icims_tenant_in_another(self):
        tenants = ["host:acme.wd5.myworkdayjobs.com", "host:globex.wd1.myworkdayjobs.com", "host:careers-initech.icims.com",
                   "host:careers-acme.icims.com"]
        n = 0
        for t in tenants:
            for _ in range(3):
                n += 1
                self.job(n, site=t, company="Firm %d" % n)
        asked = engine.session_alerts(self.store, force=True)
        self.assertEqual(sorted(asked), sorted(tenants))
        alerts = sorted(feed(), key=lambda a: a["title"])
        self.assertEqual([a["title"] for a in alerts], ["Sign in to Workday sites", "Sign in to iCIMS sites"])
        self.assertTrue(alerts[0]["message"].startswith("6 jobs wait on Workday sites: acme.wd5.myworkdayjobs.com, "
                                                        "globex.wd1.myworkdayjobs.com."), alerts[0]["message"])
        self.assertIn("careers-initech.icims.com", alerts[1]["message"])
        self.assertIn("careers-acme.icims.com", alerts[1]["message"])
        self.assertEqual({sessions.get(self.store, t)["state"] for t in tenants}, {"asked"})
        rows = {r["key"]: r for r in sessions.rows(self.store, waiting=True)}
        self.assertTrue(all(rows[t]["waiting"] == 3 for t in tenants))
        for i in range(3):                          # a new tenant of a vendor asked before: on the card, no new notification
            n += 1
            self.job(n, site="host:initech.wd3.myworkdayjobs.com", company="Firm %d" % n)
        self.assertEqual(engine.session_alerts(self.store, force=True), ["host:initech.wd3.myworkdayjobs.com"])
        self.assertEqual(len(feed()), 2)
        self.assertIn("host:initech.wd3.myworkdayjobs.com", [p["key"] for p in sessions.pending(self.store, asked=True)])

    def test_other_hosts_still_ask_one_by_one(self):
        for i in range(3):
            self.job(i + 1, site="host:big.example", company="Firm %d" % i)
        self.assertEqual(engine.session_alerts(self.store, force=True), ["host:big.example"])
        self.assertEqual([a["title"] for a in feed()], ["Let jobwatch apply on big.example"])     # review 5, F-10


class Stopping(Wiring):
    """SAFETY_REVIEW_3 P2-8: no sign-in window opens while applying is stopping."""

    def test_sign_in_is_refused_while_stopping(self):
        self.on()
        opened = []
        self.lanes.signer = lambda opener, d, url, **kw: opened.append(url) or (True, "closed")
        self.lanes._stopping = True
        try:
            self.assertEqual(self.lanes.sign_in(self.store, "naukri"), linkedinlane.STOPPING_SIGNIN)
            self.assertEqual(self.lanes.signed_in(self.store, "naukri"), linkedinlane.STOPPING_SIGNIN)
            self.assertEqual(self.lanes.sign_in(self.store, "linkedin"), linkedinlane.STOPPING_SIGNIN)
        finally:
            self.lanes._stopping = False
        self.li_lane._stop.set()
        try:
            self.assertEqual(self.li_lane.sign_in(self.store), linkedinlane.STOPPING_SIGNIN)
        finally:
            self.li_lane._stop.clear()
        self.assertEqual(opened, [])


class OwnSubmissions(Wiring):
    """PRODUCT_REVIEW_3 G1: jobwatch's own confirmed submissions on signed-in sites are jobwatch's, never "marked by you"."""

    def test_the_lanes_submitted_rows_are_sent_and_confirmed(self):
        self.on()
        self.flow.submit = True
        notes = ("submitted on the site and the site confirmed it", "applied with the site's own Apply button and the site "
                 "confirmed it", "a wording nobody listed")
        ids = []
        for i, note in enumerate(notes, start=1):
            self.flow.result = ("SUBMITTED", note)
            ids.append(self.job(i, company="Firm %d" % i))
            self.send(ids[-1])
            self.wait()
        for jid in ids:
            row = self.store.get_job(jid)
            self.assertEqual(counts.bucket_of(row), "sent_confirmed", row["app_note"])
            self.assertTrue(engine.submitted_by_jobwatch(row["app_note"]))
        stats = engine.apply_stats(self.store)
        self.assertEqual((stats["auto_submitted"], stats["by_you"]), (3, 0))


class Invitations(Wiring):
    """PRODUCT_REVIEW_3 G2 (b): each board jobwatch can search is invited once, with no job waiting there."""

    def setUp(self):
        super().setUp()
        self.store.set_setting(getattr(sessions, "INVITED_KEY", "session_invited"), "")

    def test_each_search_board_is_invited_once_the_first_time_auto_mode_is_on(self):
        self.mode("review")
        self.assertEqual(engine.session_alerts(self.store, force=True), [])
        sessions.dismiss(self.store, "cutshort")
        self.mode("auto")
        asked = engine.session_alerts(self.store, force=True)
        boards = [k for k, s in sessions.SITES.items() if s.search and k != "cutshort"]
        self.assertEqual(sorted(asked), sorted(boards))
        texts = {a["title"]: a["message"] for a in feed()}
        self.assertEqual(texts["Sign in to Naukri"], "Naukri: sign in once and jobwatch searches it for your roles and applies to "
                                                     "jobs that pass your filters. " + sessions.terms_note("naukri"))
        self.assertNotIn("Sign in to Cutshort", texts)
        self.assertEqual({sessions.get(self.store, k)["state"] for k in boards}, {"asked"})
        self.assertEqual(engine.session_alerts(self.store, force=True), [])
        sessions.dismiss(self.store, "naukri")
        sessions.turn_off(self.store, "naukri")
        self.assertEqual(engine.session_alerts(self.store, force=True), [])
        self.assertEqual(len(feed()), len(boards))

    def test_a_board_whose_jobs_already_asked_is_not_invited_again(self):
        self.job(1)
        asked = engine.session_alerts(self.store, force=True)
        self.assertIn("naukri", asked)
        naukri = [a["message"] for a in feed() if a["title"] == "Sign in to Naukri"]
        self.assertEqual(len(naukri), 1)
        self.assertTrue(naukri[0].startswith("1 job waits on Naukri."))


class PracticeFills(Wiring):
    """PRODUCT_REVIEW_3 G5: practice fills on a signed-in site are applied to for real once practice is off."""

    def test_a_practice_fill_goes_back_to_its_sites_lane(self):
        self.on()
        self.store.set_setting("rehearsal", 1)
        jid = self.job(1)
        self.send(jid)
        self.wait()
        self.assertEqual(self.app(jid), ("FILLED", engine.PRACTICE_NOTE))
        self.store.set_setting("rehearsal", 0)
        self.flow.submit = True
        self.flow.result = ("SUBMITTED", "confirmed by the site")
        self.assertEqual(engine._kick_sessions(self.store, engine.load_profile()), 1)
        self.wait()
        self.assertEqual(self.flow.calls[-1]["job_id"], jid)
        self.assertTrue(self.flow.calls[-1]["auto_submit"])
        self.assertEqual(self.app(jid)[0], "SUBMITTED")


class Parked(Wiring):
    """PRODUCT_REVIEW_3 G6: jobs parked by a sign-out, a tenant account step or a security check go out again by themselves."""

    def test_signed_out_jobs_resume_once_you_sign_in(self):
        self.on()
        self.opener.pages = [F_login()]
        first, second = self.job(1), self.job(2, company="Globex")
        self.send(first)
        self.send(second)
        self.assertIn("not signed in", self.hold("naukri"))
        note = self.app(first)[1]
        self.assertEqual(note, sessions.signed_out_note("naukri"))
        self.lanes.cancel(second)
        self.opener.pages = [F_page()]
        self.assertEqual(self.lanes.signed_in(self.store, "naukri"), "")
        end = time.monotonic() + 5
        while self.app(first)[0] == "NEEDS_HUMAN" and time.monotonic() < end:
            time.sleep(0.01)
        self.wait()
        self.assertEqual(self.app(first)[0], "FILLED")
        self.assertTrue(self.flow.calls[-1]["auto_submit"])
        self.assertEqual(tries(self.store, first), 1)                    # the parked run was no attempt
        self.assertNotIn("Try again", note)                              # no such button: the note names the real one
        self.assertIn("I'm signed in", note)

    def test_a_security_check_park_resumes_when_the_pause_ends_and_not_before(self):
        self.on()
        jid = self.job(1)
        self.flow.result = sessionlane.Result("NEEDS_HUMAN", runner.CAPTCHA_PAGE_NOTE, pause=True)    # as siteflows says it
        self.send(jid)
        self.wait()
        self.assertTrue(sessions.paused(self.store, "naukri"))
        self.assertEqual(self.app(jid), ("NEEDS_HUMAN", sessionlane.CHALLENGE_NOTE.format(label="Naukri")))
        engine._kick_sessions(self.store, engine.load_profile())
        self.assertEqual(self.app(jid)[0], "NEEDS_HUMAN")                # still paused: it waits
        self.store.set_setting("session:naukri", dict(self.store.get_setting("session:naukri"), paused_until=0))
        self.flow.result = ("FILLED", "filled on the site")
        engine._kick_sessions(self.store, engine.load_profile())
        self.wait()
        self.assertEqual(self.app(jid)[0], "FILLED")

    def test_review_mode_leaves_them_for_you(self):
        self.on()
        self.opener.pages = [F_login()]
        jid = self.job(1)
        self.send(jid)
        self.wait()
        self.assertEqual(self.app(jid), ("NEEDS_HUMAN", sessions.signed_out_note("naukri")))
        self.mode("review")
        self.opener.pages = [F_page()]
        self.assertEqual(self.lanes.signed_in(self.store, "naukri"), "")
        end = time.monotonic() + 5
        while sessions.is_signed_out(self.store, "naukri") and time.monotonic() < end:
            time.sleep(0.01)
        time.sleep(0.1)
        self.assertEqual(self.app(jid)[0], "NEEDS_HUMAN")


def F_login():
    from tests.apply import session_fakes as F
    return F.FakeSitePage(title="Login", headings=("Login",), password=1)


def F_page():
    from tests.apply import session_fakes as F
    return F.FakeSitePage()


class AnotherHost(Wiring):
    """PRODUCT_REVIEW_3 G12: an Apply button that leads to a host nobody turned on offers that host."""

    def test_the_other_host_gets_the_jobs_shows_in_settings_and_asks_after_three(self):
        self.on()
        for i in range(1, 4):
            self.flow.result = sessionlane.Result("SKIPPED", "", external="https://careers.initech.example/apply/%d" % i)
            jid = self.job(i, company="Firm %d" % i)
            self.send(jid)
            self.wait()
            self.assertEqual(self.app(jid)[0], "SKIPPED")
            self.assertIn("leads to initech.example: jobwatch added it as job", self.app(jid)[1])
        rows = {r["key"]: r for r in sessions.rows(self.store, waiting=True)}
        self.assertEqual((rows["host:initech.example"]["state"], rows["host:initech.example"]["waiting"]), ("off", 3))
        self.assertIn(("host:initech.example", 3), [(p["key"], p["jobs"]) for p in sessions.pending(self.store)])
        self.assertIn("host:initech.example", engine.session_alerts(self.store, force=True))
        sessions.accept(self.store, "host:initech.example")
        self.flow.result = ("FILLED", "filled on the site")
        self.assertEqual(engine._kick_sessions(self.store, engine.load_profile()), 3)     # no duplicate of the jobs it came from
        self.wait()
        self.assertEqual(sum(1 for c in self.flow.calls if c["url"].startswith("https://careers.initech.example/")), 3)


class LinkedInCapDay(Wiring):
    """PRODUCT_REVIEW_3 G9: LinkedIn's daily count runs over the cap day, as every other site's."""

    def test_a_night_window_counts_from_its_start(self):
        sessions.accept(self.store, "linkedin")
        engine.save_pacing(self.store, engine.load_profile(), apply_hours_start=22, apply_hours_end=7)
        today = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
        now = today + timedelta(hours=1, minutes=56)
        for i, at in enumerate((today - timedelta(minutes=80), today - timedelta(minutes=40), today + timedelta(minutes=10))):
            jid = self.linkedin_job(4100000010 + i, "Software Engineer")
            self.store.set_application(jid, "SUBMITTED", li.SENT_NOTE)
            self.store._conn.execute("UPDATE applications SET time=? WHERE job_id=?", (at.isoformat(timespec="seconds"), jid))
        with mock.patch.object(engine, "clock", return_value=now.timestamp()):
            self.assertEqual(linkedinlane.linkedin_today(self.store), 3)
            self.assertEqual(sessions.today(self.store, "linkedin"), 3)
            self.assertEqual(next(r["today"] for r in sessions.rows(self.store) if r["key"] == "linkedin"), 3)



class BotWall(Wiring):
    """PRODUCT_REVIEW_3 G3: a bot wall jobwatch never works around is no site to sign in to."""

    def test_smartrecruiters_jobs_ask_nobody(self):
        for i in range(1, 4):
            s = mk_job(10 + i, "Backend Engineer", source="smartrecruiters", token="globex", company="Globex")
            s.url = s.apply_url = "https://jobs.smartrecruiters.com/Globex/%d" % (900 + i)
            self.store.upsert_jobs([s], [self.match.score(s, None)])
        self.assertEqual(sessions.pending(self.store, every=True), [])
        self.assertEqual(engine.session_alerts(self.store, force=True), [])


class LandedElsewhere(Wiring):
    """The lane's own open: a redirect to another host or to another job stops before the flow (siteflows.on_site, same_job)."""

    def host_job(self, i, url, company="Acme Corp"):
        j = mk_job(i, "Software Engineer", source="workday", token="acme/x", company=company)
        j.url = j.apply_url = url
        return self.store.upsert_jobs([j], [self.match.score(j, None)])[0]

    def test_another_host_is_never_read_as_this_job(self):
        from tests.apply import session_fakes as F
        sessions.accept(self.store, A)
        self.opener.pages = [F.FakeSitePage(land_on="https://jobs.initech.example/landed",
                                            alerts=("This job is no longer accepting applications",))]
        jid = self.host_job(1, "https://acme.example/jobs/70001-backend-engineer")
        self.send(jid)
        self.wait()
        self.assertEqual(self.app(jid), ("NEEDS_HUMAN", runner.MOVED_NOTE.format(host="jobs.initech.example")))
        self.assertNotEqual(self.store.get_job(jid)["state"], "dismissed")       # the other page's words are not this job's
        self.assertEqual(self.flow.calls, [])

    def test_another_job_of_the_site_is_never_applied_to(self):
        from jobwatch.apply import siteflows
        from tests.apply import session_fakes as F
        sessions.accept(self.store, A)
        self.opener.pages = [F.FakeSitePage(land_on="https://acme.example/jobs/70002-site-reliability-engineer")]
        jid = self.host_job(1, "https://acme.example/jobs/70001-backend-engineer")
        self.send(jid)
        self.wait()
        self.assertEqual(self.app(jid), ("NEEDS_HUMAN", siteflows.OTHER_JOB_NOTE))
        self.assertEqual(self.flow.calls, [])


class FirstAutomaticApplication(Wiring):
    """An unverified site's first automatic application is its probe (siteflows.probe_due / probe_result)."""

    def test_the_flow_gets_the_opened_address_and_the_store_and_the_result_is_reported(self):
        from jobwatch.apply import siteflows
        sessions.accept(self.store, A)
        self.assertEqual(siteflows.probe_state(self.store, A), "due")
        self.flow.submit = True
        self.flow.result = ("UNCONFIRMED", "Apply was pressed but no confirmation was seen")
        jid = self.job(1, site=A)
        self.send(jid)
        self.wait()
        call = self.flow.calls[0]
        self.assertEqual((call["expected_url"], call["store"]), ("https://acme.example/x/job/1", self.store))
        self.assertEqual(siteflows.probe_state(self.store, A), "handover")
        self.assertIn("First automatic application on acme.example: check Last night",
                      [e["message"] for e in self.store.recent_events(50)])
        rows = {r["key"]: r for r in sessions.rows(self.store)}
        self.assertEqual(rows[A]["state_text"], sessions.HANDOVER_TEXT)
        self.assertEqual(sessions.HANDOVER_TEXT, "Fills, you submit (the first automatic try was not confirmed)")
        sessions.turn_off(self.store, A)
        sessions.accept(self.store, A)                              # turned on again: its next one is a probe again
        self.assertEqual(siteflows.probe_state(self.store, A), "due")

    def test_a_confirmed_probe_passes_and_a_run_that_pressed_nothing_decides_nothing(self):
        from jobwatch.apply import siteflows
        sessions.accept(self.store, A)
        self.flow.result = ("FILLED", "filled on the site")
        self.send(self.job(1, site=A))
        self.wait()
        self.assertEqual(siteflows.probe_state(self.store, A), "due")
        self.flow.submit, self.flow.result = True, ("SUBMITTED", "confirmed by the site")
        self.send(self.job(2, site=A, company="Globex"))
        self.wait()
        self.assertEqual(siteflows.probe_state(self.store, A), "passed")

    def test_one_job_at_a_time_so_the_next_one_knows_how_the_probe_ended(self):
        from jobwatch.apply import siteflows
        engine.save_pacing(self.store, engine.load_profile(), company_cooldown_days=0)
        sessions.accept(self.store, A)
        seen, inside, most = [], [0], [0]

        def before(page, kw):
            inside[0] += 1
            most[0] = max(most[0], inside[0])
            seen.append(siteflows.probe_state(kw["store"], A))
            inside[0] -= 1

        self.flow.before, self.flow.submit = before, True
        self.flow.result = ("UNCONFIRMED", "Apply was pressed but no confirmation was seen")
        for i in range(1, 4):
            self.job(i, site=A, company="Firm %d" % i)
        self.assertEqual(engine._kick_sessions(self.store, engine.load_profile()), 3)
        self.wait()
        self.assertEqual((most[0], seen), (1, ["due", "handover", "handover"]))
        warns = [e["message"] for e in self.store.recent_events(80) if e["level"] == "warn"]
        handover = [m for m in warns if m.startswith("acme.example is back to filling the form for you to submit")]
        self.assertEqual(handover, [sessionlane.HANDOVER_EVENT.format(label="acme.example")])     # one, when it switched
        from jobwatch import report
        self.assertEqual(report._kind_of(handover[0])[0], "demoted")
        self.assertEqual(report._kind_of("First automatic application on acme.example: check Last night")[0], "learned")


class QueueChip(Wiring):
    """The queue chip (engine.queue_status) shows the LinkedIn lane and the signed-in sites' lanes apart from the pool, whose
    count is compared with its own AUTO_QUEUE_CAP (confirmation review 4, N-12)."""

    def test_running_and_waiting_jobs_of_the_lanes_count(self):
        self.on()
        release = threading.Event()
        self.addCleanup(release.set)
        self.flow.before = lambda page, kw: release.wait(5) and None
        first, second = self.job(1), self.job(2, company="Globex")
        self.send(first)
        self.send(second)
        end = time.monotonic() + 5
        while not self.lanes.lane("naukri").status()["running"] and time.monotonic() < end:
            time.sleep(0.01)
        q = engine.queue_status(self.store)
        self.assertEqual(((q["lanes"]["running"], q["lanes"]["queued"]), (q["auto"]["running"], q["auto"]["queued"])),
                         ((1, 1), (0, 0)))
        release.set()
        self.wait()
        lanes = engine.queue_status(self.store)["lanes"]
        self.assertEqual((lanes["running"], lanes["queued"]), (0, 0))


class NightCap(Wiring):
    """The global daily cap's hold follows the cap day: overnight applying hours count from their start, not midnight."""

    def test_the_hold_names_the_cap_days_start(self):
        self.on()
        self.mode("auto", max_apply_per_day=1)
        engine.save_pacing(self.store, engine.load_profile(), apply_hours_start=22, apply_hours_end=7)
        done = self.add_job(90, "Data Engineer", company="Initech")
        self.store.set_application(done, "SUBMITTED", "auto-submitted")
        start = datetime.now().replace(hour=22, minute=0, second=0, microsecond=0)
        now = start + timedelta(hours=1)
        self.store._conn.execute("UPDATE applications SET time=? WHERE job_id=?", (now.isoformat(timespec="seconds"), done))
        with mock.patch.object(engine, "clock", return_value=now.timestamp()), \
                mock.patch.object(engine, "apply_window_text", return_value=""):
            self.assertTrue(self.send(self.job(1)))
            self.assertEqual(self.hold("naukri"), "daily cap reached since 22:00, resumes at 22:00")
            self.assertEqual(linkedinlane.global_cap_reason(self.store), "daily cap reached since 22:00, resumes at 22:00")
        engine.save_pacing(self.store, engine.load_profile(), apply_hours_start=0, apply_hours_end=0)
        self.assertEqual(linkedinlane.global_cap_reason(self.store), linkedinlane.GLOBAL_CAP_REASON)
