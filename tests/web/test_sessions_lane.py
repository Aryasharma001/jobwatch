"""The signed-in sites' lanes (sessionlane.py) against the scripted fakes of tests/apply/session_fakes.py: no browser, no
network, no real site. The safety lines of docs/SESSIONS.md each have a test here."""
from __future__ import annotations

import threading
import time
from unittest import mock

from jobwatch import engine, notify, sessionlane, sessions
from jobwatch.applyqueue import SUBMIT_CLICKED_NOTE
from jobwatch.apply.answers import default_answers
from jobwatch.models import Fit, Profile

from tests.apply import session_fakes as F
from tests.web.helpers import Base, mk_job

SITE = "naukri"
LABEL = "Naukri"


def full_answers():
    a = default_answers()
    a.update(first_name="Test", last_name="User", email="test@example.com", phone="+15550100", city="Bengaluru",
             country="India", yoe=4, authorized_to_work=True, needs_sponsorship=False, consent=True, resume_path="", rules=[])
    return a


class LaneBase(Base):
    def setUp(self):
        super().setUp()
        self.lanes = sessionlane.Lanes()
        p = mock.patch.object(sessionlane, "LANES", self.lanes)
        p.start()
        self.addCleanup(p.stop)
        q = mock.patch.object(sessionlane, "SETTLE_MS", 0)
        q.start()
        self.addCleanup(q.stop)
        self.page = F.FakeSitePage()
        self.opener = F.FakeOpener(self.page)
        self.flow = F.FakeFlow()
        F.install(self.lanes, self.opener, self.flow)
        self.slept = []
        self.lanes.sleep = self.slept.append
        self.lanes.signer = lambda opener, profile_dir, url, **kw: (True, "the window was closed")
        self.lanes.checker = lambda opener, profile_dir, site, url: "signed_in"
        self.apply.answers = full_answers()
        self.mode("auto")
        sessionlane.set_auto(self.store, True)      # the owner turned on unattended runs on signed-in sites (off by default)

    def tearDown(self):
        self.lanes.stop(5)
        super().tearDown()

    def fresh(self):
        """A new manager on the same fakes (a stopped lane still shows its last hold)."""
        self.lanes.stop(5)
        old, self.lanes = self.lanes, sessionlane.Lanes()
        sessionlane.LANES = self.lanes
        F.install(self.lanes, self.opener, old.flow)
        self.lanes.sleep, self.lanes.signer, self.lanes.checker = old.sleep, old.signer, old.checker

    def mode(self, mode, **over):
        p = Profile(current_title="Engineer", **over)
        engine.set_auto_mode(p, mode)
        engine.save_profile(p)
        return p

    def job(self, i, title="Software Engineer", company="Acme Corp", site=SITE, fit=None, location="Bengaluru, India"):
        if site.startswith("host:"):
            j = mk_job(i, title, source="workday", token="acme/x", company=company, location=location)
            j.url = j.apply_url = f"https://{site[5:]}/x/job/{i}"
        else:
            j = mk_job(i, title, source=site, token=site, company=company, location=location)
            j.url, j.apply_url = f"https://www.{site}.com/job-listings-{i}", ""
        return self.store.upsert_jobs([j], [fit or self.match.score(j, Profile())])[0]

    def on(self, site=SITE):
        sessions.accept(self.store, site)

    def send(self, jid, auto=True, origin="auto"):
        return self.lanes.submit(self.store, jid, auto_submit=auto, origin=origin)

    def wait(self):
        self.assertTrue(self.lanes.wait_idle(10))

    def app(self, jid):
        row = self.store.get_job(jid)
        return row.get("app_status"), row.get("app_note") or ""

    def hold(self, site=SITE, timeout=5.0):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            h = self.lanes.lane(site).status()["hold"]
            if h:
                return h
            time.sleep(0.01)
        self.fail("the lane never held")


class NotOn(LaneBase):
    def test_nothing_is_queued_or_opened_while_the_site_is_not_on(self):
        jid = self.job(1)
        job = self.store.get_job(jid)
        for state in ("off", "asked", "dismissed"):
            self.store.set_setting("session:" + SITE, {"state": state})
            self.assertFalse(sessionlane.claims(self.store, job), state)
            self.assertFalse(self.send(jid), state)
            self.assertFalse(self.lanes.lane(SITE).submit(self.store, jid, auto_submit=True, origin="auto"), state)
        self.assertEqual((self.opener.dirs, self.flow.calls, self.lanes.live_ids()), ([], [], set()))
        self.on()
        self.assertTrue(self.send(jid))
        self.wait()
        self.assertEqual(self.opener.dirs, [str(sessions.profile_dir(SITE))])
        self.assertEqual(self.page.visits, ["https://www.naukri.com/job-listings-1"])
        self.assertEqual(self.app(jid)[0], "FILLED")

    def test_switching_off_records_waiting_jobs_skipped_and_opens_nothing(self):
        self.on()
        gate = threading.Event()
        self.addCleanup(gate.set)
        lane = self.lanes.lane(SITE)
        lane.sleep = lambda s: gate.wait(5)
        lane._next_at = time.time() + 100
        first, second = self.job(1), self.job(2, company="Globex")
        self.assertTrue(self.send(first) and self.send(second))
        end = time.monotonic() + 5
        while "pausing" not in str((lane.status()["worker"] or {}).get("detail")) and time.monotonic() < end:
            time.sleep(0.01)
        self.assertEqual(lane.status()["worker"]["job_id"], first)       # the first one waits out the gap, already taken
        sessions.turn_off(self.store, SITE)
        note = "applying on Naukri is off (Settings, Signed-in sites): apply there yourself"
        self.assertEqual(self.app(second), ("SKIPPED", note + ": https://www.naukri.com/job-listings-2"))
        gate.set()
        self.wait()
        self.assertEqual(self.app(first), ("SKIPPED", note + ": https://www.naukri.com/job-listings-1"))
        self.assertEqual((self.opener.dirs, self.flow.calls), ([], []))
        self.assertEqual([e["kind"] for e in self.store.application_events(first)], ["queued", "skipped"])

    def test_switching_off_while_it_runs_refuses_the_final_press(self):
        self.on()
        self.flow.before = lambda page, kw: sessions.turn_off(self.store, SITE) and None
        self.flow.submit = True
        jid = self.job(1)
        self.send(jid)
        self.wait()
        self.assertEqual((self.flow.pressed, self.flow.refused), ([], 1))
        self.assertNotEqual(self.app(jid)[0], "SUBMITTED")
        self.assertNotIn("UNCONFIRMED", [h["status"] for h in self.store.application_history(jid, 50)])

    def test_linkedin_is_never_claimed_here(self):
        sessions.accept(self.store, "linkedin")
        j = mk_job(5, "Software Engineer", source="linkedin", token="linkedin")
        j.url, j.apply_url = "https://www.linkedin.com/jobs/view/5/", ""
        jid = self.store.upsert_jobs([j], [self.match.score(j, Profile())])[0]
        self.assertFalse(sessionlane.claims(self.store, self.store.get_job(jid)))
        self.assertFalse(self.send(jid))


class Passwords(LaneBase):
    def test_a_sign_in_page_parks_the_job_before_any_flow_and_nothing_is_typed(self):
        self.on()
        page = F.FakeSitePage(title="Login", headings=("Login",), password=1)
        self.opener.pages = [page]
        self.flow.before = lambda pg, kw: pg.password_field().fill("hunter2")
        first, second = self.job(1), self.job(2, company="Globex")
        self.send(first)
        self.send(second)
        self.assertIn("not signed in", self.hold())
        self.assertEqual(self.app(first), ("NEEDS_HUMAN", sessions.signed_out_note(SITE)))
        self.assertEqual(self.app(second)[0], "QUEUED")
        self.assertEqual((self.flow.calls, page.password_typed, page.calls), ([], [], []))
        self.assertEqual(len(self.opener.dirs), 1)
        self.assertTrue(sessions.is_signed_out(self.store, SITE))
        asks = [a for a in notify.alerts_since(0) if a["kind"] == "session"]
        self.assertEqual([a["title"] for a in asks], ["Sign in to Naukri"])
        self.assertIn("not signed in any more", asks[0]["message"])

    def test_a_password_field_that_shows_during_the_flow_stops_it_before_typing(self):
        self.on()

        def to_login(page, kw):
            page.password = 1                   # the Apply control led to a sign-in form
            if not kw["should_stop"]():
                page.password_field().fill("hunter2")
            return "NEEDS_HUMAN", "missing: the form asks for a password [needs review]"

        self.flow.before = to_login
        jid = self.job(1)
        self.send(jid)
        self.wait()
        self.assertEqual(self.page.password_typed, [])
        self.assertEqual(self.app(jid), ("NEEDS_HUMAN", sessions.signed_out_note(SITE)))
        self.assertTrue(sessions.is_signed_out(self.store, SITE))

    def test_sign_in_controls_and_sign_in_addresses_count_as_signed_out(self):
        self.on()
        for i, page in enumerate((F.FakeSitePage(sign_in=1), F.FakeSitePage(land_on="https://www.naukri.com/nlogin/login"),
                                  F.FakeSitePage(alerts=("Please log in to continue",))), start=1):
            sessions.mark_signed_in(self.store, SITE)
            self.opener.pages = [page]
            self.opener.opened = []
            jid = self.job(i, company="Firm %d" % i)
            self.send(jid)
            self.wait()
            self.assertEqual(self.app(jid), ("NEEDS_HUMAN", sessions.signed_out_note(SITE)), i)
        self.assertEqual(self.flow.calls, [])

    def test_a_job_title_with_sign_in_words_is_no_sign_in_page(self):
        self.on()
        self.page.headings = ["Sign In Platform Engineer"]
        jid = self.job(1, title="Sign In Platform Engineer")
        self.send(jid)
        self.wait()
        self.assertEqual(self.app(jid)[0], "FILLED")


class SecurityChecks(LaneBase):
    def test_a_security_check_pauses_the_site_and_stops_the_lane(self):
        for i, page in enumerate((F.FakeSitePage(headings=("Let's do a quick security check",)),
                                  F.FakeSitePage(captcha=True), F.FakeSitePage(alerts=("Too many requests",)),
                                  F.FakeSitePage(land_on="https://www.naukri.com/checkpoint/challenge")), start=1):
            self.store.set_setting("session:" + SITE, {"state": "on"})
            self.opener.pages, self.opener.opened, self.opener.dirs = [page], [], []
            first, second = self.job(10 * i, company="Firm %d" % i), self.job(10 * i + 1, company="Corp %d" % i)
            before = time.time()
            self.send(first)
            self.send(second)
            self.assertIn("paused until", self.hold())
            self.assertEqual(self.app(first), ("NEEDS_HUMAN", sessionlane.CHALLENGE_NOTE.format(label=LABEL)), i)
            self.assertEqual(self.app(second)[0], "QUEUED", i)
            until = sessions.get(self.store, SITE)["paused_until"]
            self.assertAlmostEqual(until - before, sessions.PAUSE_S, delta=5)
            self.assertEqual((len(self.opener.dirs), self.flow.calls), (1, []), i)
            self.assertEqual(page.calls, [])
            self.fresh()
        events = [e["message"] for e in self.store.recent_events(200)]
        self.assertIn("Naukri showed a security check: applying on Naukri is paused for 6 hours", events)

    def test_a_check_after_the_flow_also_pauses(self):
        self.on()

        def captcha(page, kw):
            page.captcha = True
            return "NEEDS_HUMAN", "missing: a CAPTCHA showed [captcha]"

        self.flow.before = captcha
        jid = self.job(1)
        self.send(jid)
        self.wait()
        self.assertEqual(self.app(jid)[0], "NEEDS_HUMAN")
        self.assertTrue(sessions.paused(self.store, SITE))


class Submitting(LaneBase):
    def test_the_submit_marker_is_written_before_the_final_press(self):
        self.on()
        seen = []
        jid = self.job(1)
        self.flow.submit = True
        self.flow.result = ("SUBMITTED", "confirmed by the site")
        self.flow.on_press = lambda page, kw: seen.append(self.app(jid))
        self.send(jid)
        self.wait()
        self.assertEqual(seen, [("UNCONFIRMED", SUBMIT_CLICKED_NOTE)])
        self.assertEqual(self.flow.pressed, ["https://www.naukri.com/job-listings-1"])
        self.assertEqual(self.app(jid), ("SUBMITTED", "auto-submitted in jobwatch's Naukri window: confirmed by the site"))
        self.assertEqual([h["status"] for h in reversed(self.store.application_history(jid, 10))],
                         ["QUEUED", "UNCONFIRMED", "SUBMITTED"])
        self.assertTrue(self.flow.calls[0]["auto_submit"])

    def test_practice_never_presses_the_final_control(self):
        self.on()
        self.store.set_setting("rehearsal", 1)
        self.flow.submit = True
        jid = self.job(1)
        self.send(jid)
        self.wait()
        self.assertEqual((self.flow.pressed, self.flow.refused), ([], 1))
        self.assertEqual((self.flow.calls[0]["auto_submit"], self.flow.calls[0]["practice"]), (False, True))
        self.assertEqual(self.app(jid), ("FILLED", engine.PRACTICE_NOTE))
        self.assertNotIn("UNCONFIRMED", [h["status"] for h in self.store.application_history(jid, 10)])

    def test_review_mode_and_jobs_you_start_are_filled_not_submitted(self):
        self.on()
        self.flow.submit = True
        self.mode("review")
        jid = self.job(1)
        self.send(jid, auto=False)
        self.wait()
        self.assertEqual((self.flow.pressed, self.app(jid)[0]), ([], "FILLED"))
        self.mode("auto")
        other = self.job(2, company="Globex")
        self.send(other, auto=False, origin="ui")
        self.wait()
        self.assertEqual((self.flow.pressed, self.app(other)[0]), ([], "FILLED"))
        self.assertEqual(self.flow.refused, 2)

    def test_an_error_after_the_press_is_unconfirmed(self):
        self.on()
        self.flow.submit = True

        def broken(page, kw):
            raise RuntimeError("page crashed")

        self.flow.result = broken
        jid = self.job(1)
        self.send(jid)
        self.wait()
        self.assertEqual(self.app(jid), ("UNCONFIRMED", SUBMIT_CLICKED_NOTE))

    def test_the_gap_follows_a_real_submit_from_the_pacing_settings(self):
        self.on()
        engine.save_pacing(self.store, engine.load_profile(), apply_gap_min=7, apply_gap_max=9, company_cooldown_days=0)
        self.flow.submit = True
        self.flow.result = ("SUBMITTED", "confirmed by the site")
        a, b = self.job(1), self.job(2, company="Globex")
        self.send(a)
        self.send(b)
        self.wait()
        self.assertEqual(len(self.slept), 1)
        self.assertTrue(6.5 <= self.slept[0] <= 9.0, self.slept)


class Holds(LaneBase):
    def check_held(self, setup, expect):
        self.fresh()
        self.store.set_setting("session:" + SITE, {"state": "on"})
        setup()
        self.opener.dirs = []
        jid = self.job(100 + len(self.slept) + int(time.time() * 1000) % 1000, company="Firm %d" % time.monotonic_ns())
        self.assertTrue(self.send(jid))
        hold = self.hold()
        self.assertIn(expect, hold)
        self.assertEqual(self.app(jid)[0], "QUEUED")
        self.assertEqual(self.opener.dirs, [])
        return hold

    def test_a_paused_or_capped_site_holds_jobs_with_a_plain_reason(self):
        self.check_held(lambda: sessions.pause(self.store, SITE, time.time()),
                        "Naukri showed a security check: applying on Naukri is paused until")
        self.check_held(lambda: sessions.set_cap(self.store, SITE, 0), "Naukri's daily limit is set to 0")

        def one_today():
            sessions.set_cap(self.store, SITE, 1)
            done = self.job(90, company="Initech")
            self.store.set_application(done, "SUBMITTED", "confirmed")

        self.check_held(one_today, "Naukri's daily limit is reached")

        def global_cap():
            sessions.set_cap(self.store, SITE, 20)
            self.mode("auto", max_apply_per_day=1)

        self.assertEqual(self.check_held(global_cap, "daily cap"), "daily cap reached, resumes at midnight")
        self.assertEqual(self.flow.calls, [])

    def test_the_applying_hours_hold_auto_mode_jobs_but_practice_does_not(self):
        self.on()
        with mock.patch.object(engine, "apply_window_text", return_value="Outside your applying hours"):
            jid = self.job(1)
            self.send(jid)
            self.assertEqual(self.hold(), "Outside your applying hours")
            self.assertEqual(self.app(jid)[0], "QUEUED")
        self.fresh()
        self.store.set_setting("rehearsal", 1)
        jid = self.job(2, company="Globex")
        self.send(jid)
        self.wait()
        self.assertEqual(self.app(jid), ("FILLED", engine.PRACTICE_NOTE))


class Checks(LaneBase):
    def test_every_fit_tier_is_applied_to_and_the_owners_filters_still_hold(self):
        self.on()
        self.mode("auto", auto_scope="strong", exclude_words=["blockchain"])
        engine.save_pacing(self.store, engine.load_profile(), company_cooldown_days=0)
        stretch = self.job(1, "Platform Engineer", company="Firm 1")
        other = self.job(2, "Senior Engineer", company="Firm 2")
        word = self.job(3, "Blockchain Engineer", company="Firm 3")
        score = self.match.score
        hard_fit = Fit("other", 30, reasons=["location: Pune"])
        p = mock.patch.object(self.match, "score", side_effect=lambda j, pr, *a: hard_fit if "Onsite" in j.title
                              else score(j, pr))
        p.start()
        self.addCleanup(p.stop)
        hard = self.job(4, "Onsite Software Engineer", company="Firm 4")
        self.store.suppress_company("Firm 5")
        turned_down = self.job(5, "Software Engineer", company="Firm 5")
        for jid in (stretch, other, word, hard, turned_down):
            self.send(jid)
        self.wait()
        self.assertEqual(sorted(c["job_id"] for c in self.flow.calls), [stretch, other])
        for jid in (word, hard, turned_down):
            self.assertEqual(self.app(jid)[0], "SKIPPED", jid)

    def test_the_same_opening_applied_to_elsewhere_is_a_duplicate(self):
        self.on()
        engine.save_pacing(self.store, engine.load_profile(), company_cooldown_days=0)
        elsewhere = self.add_job(9, "Software Engineer", company="Acme Corp")
        self.store.set_application(elsewhere, "SUBMITTED", "sent")
        jid = self.job(1)
        self.send(jid)
        self.wait()
        self.assertEqual(self.app(jid), ("SKIPPED", "the same opening was already applied to or dismissed on another board "
                                                   "(job %d)" % elsewhere))
        self.assertEqual(self.opener.dirs, [])

    def test_the_company_cooldown_holds(self):
        self.on()
        done = self.add_job(9, "Data Engineer", company="Acme Corp")
        self.store.set_application(done, "SUBMITTED", "sent")
        jid = self.job(1)
        self.send(jid)
        self.wait()
        self.assertEqual(self.app(jid)[0], "NEEDS_HUMAN")
        self.assertIn("recently applied", self.app(jid)[1])

    def test_closed_and_already_applied_are_skipped(self):
        self.on()
        self.opener.pages = [F.FakeSitePage(alerts=("This job is no longer accepting applications",)),
                             F.FakeSitePage(alerts=("You've already applied to this job",))]
        closed, applied = self.job(1), self.job(2, company="Globex")
        self.send(closed)
        self.send(applied)
        self.wait()
        self.assertEqual(self.app(closed), ("SKIPPED", sessionlane.CLOSED_NOTE.format(label=LABEL)))
        self.assertEqual(self.store.get_job(closed)["state"], "dismissed")
        self.assertEqual(self.app(applied), ("SKIPPED", sessionlane.APPLIED_NOTE.format(label=LABEL)))
        self.assertEqual(self.flow.calls, [])

    def test_a_pasted_link_is_checked_once_its_page_is_read_and_never_submitted_unread(self):
        self.on()
        added = sessionlane.add_link(self.store, engine.load_profile(), "https://www.naukri.com/job-listings-77", SITE)
        self.assertEqual(added["status"], "found", added)
        self.flow.submit = True
        self.wait()
        self.assertEqual((self.flow.pressed, self.flow.refused), ([], 1))
        jid = added["jobs"][0]["id"]
        self.assertEqual(self.app(jid)[0], "FILLED")
        self.flow.details = {"title": "Sales Manager", "company": "Initech", "location": "Pune"}
        again = sessionlane.add_link(self.store, engine.load_profile(), "https://www.naukri.com/job-listings-78", SITE)
        self.wait()
        other = again["jobs"][0]["id"]
        self.assertEqual(self.store.get_job(other)["title"], "Sales Manager")
        self.assertEqual(self.app(other)[0], "SKIPPED")
        self.assertEqual(self.flow.pressed, [])


class Elsewhere(LaneBase):
    def test_an_apply_button_to_another_site(self):
        self.on()
        self.flow.result = sessionlane.Result("SKIPPED", "", external="https://jobs.initech.example/apply/1")
        jid = self.job(1)
        self.send(jid)
        self.wait()
        status, note = self.app(jid)            # the other host is offered: its job waits there until you sign in
        self.assertEqual(status, "SKIPPED")
        self.assertIn("leads to initech.example: jobwatch added it as job", note)
        self.assertIn("which waits there until you sign in to initech.example once (Settings, Signed-in sites)", note)
        offered = int(note.split("as job ", 1)[1].split(",")[0])
        self.assertEqual(sessions.site_for_job(self.store.get_job(offered)), "host:initech.example")
        self.assertFalse(self.app(offered)[0])
        self.on("host:initech.example")
        self.flow.result = sessionlane.Result("SKIPPED", "", external="https://jobs.initech.example/apply/2")
        jid2 = self.job(2, company="Globex")
        self.send(jid2)
        self.wait()
        status, note = self.app(jid2)
        self.assertEqual(status, "SKIPPED")
        self.assertIn("leads to initech.example: jobwatch added it as job", note)
        new = int(note.rsplit("job ", 1)[1].split()[0])
        self.assertEqual(sessions.site_for_job(self.store.get_job(new)), "host:initech.example")
        self.assertTrue(self.lanes.wait_idle(10))
        self.assertEqual(self.flow.calls[-1]["job_id"], new)

    def test_without_a_site_flow_the_job_waits_for_you(self):
        self.on()
        self.lanes.flow = sessionlane.default_flow
        with mock.patch.object(sessionlane.importlib.util, "find_spec", return_value=None):
            jid = self.job(1)
            self.send(jid)
            self.wait()
        self.assertEqual(self.app(jid), ("NEEDS_HUMAN", sessionlane.NO_FLOW_NOTE.format(label=LABEL)))


class Abandoned(LaneBase):
    def test_a_run_that_does_not_end_holds_the_site_until_it_does(self):
        self.on()
        self.lanes.job_timeout_s, self.lanes.grace_s = 0.2, 0.2
        release = threading.Event()
        self.addCleanup(release.set)
        self.flow.before = lambda page, kw: release.wait(10) and None
        first, second = self.job(1), self.job(2, company="Globex")
        self.send(first)
        end = time.monotonic() + 5
        while self.app(first)[0] != "ERROR" and time.monotonic() < end:
            time.sleep(0.01)
        self.assertEqual(self.app(first)[0], "ERROR")
        self.assertIn("took longer than", self.app(first)[1])
        self.assertIn(first, self.lanes.live_ids())
        self.assertFalse(self.send(first))
        self.assertIn("stopped answering", self.lanes.sign_in(self.store, SITE))
        self.send(second)
        self.assertIn("stopped answering", self.hold())
        self.assertEqual(self.app(second)[0], "QUEUED")
        self.flow.before = None
        release.set()
        self.wait()
        self.assertEqual(self.app(second)[0], "FILLED")
        self.assertEqual(self.app(first)[0], "ERROR")


class SignIn(LaneBase):
    def test_the_sign_in_window_opens_and_i_am_signed_in_checks_the_site(self):
        self.lanes.signer = lambda opener, d, url, **kw: sessionlane.sign_in_window(opener, d, url, poll_s=0.01, **kw)
        checked = []
        self.lanes.checker = lambda opener, d, site, url: checked.append(url) or "signed_in"
        self.assertIn("not switched on", self.lanes.sign_in(self.store, SITE))
        self.on()
        sessions.mark_signed_out(self.store, SITE)
        self.assertEqual(self.lanes.sign_in(self.store, SITE), "")
        lane = self.lanes.lane(SITE)
        self.assertIn("already open", self.lanes.sign_in(self.store, SITE))
        jid = self.job(1)
        self.send(jid)
        self.assertEqual(self.hold(), "jobwatch's Naukri window is open for you to sign in")
        self.assertEqual(self.page.visits, [sessions.SITES[SITE].sign_in_url])
        self.assertEqual(self.lanes.signed_in(self.store, SITE), "")
        self.wait()
        self.assertFalse(lane.status()["signing_in"])
        self.assertEqual(checked, [sessions.SITES[SITE].home_url])
        self.assertFalse(sessions.is_signed_out(self.store, SITE))
        self.assertEqual(self.app(jid)[0], "FILLED")
        self.assertEqual(self.page.calls, [])

    def test_still_signed_out_after_the_window_keeps_the_jobs_waiting(self):
        self.on()
        self.lanes.checker = lambda opener, d, site, url: "signed_out"
        self.assertEqual(self.lanes.signed_in(self.store, SITE), "")
        end = time.monotonic() + 5
        while not sessions.is_signed_out(self.store, SITE) and time.monotonic() < end:
            time.sleep(0.01)
        jid = self.job(1)
        self.send(jid)
        self.assertIn("not signed in", self.hold())
        self.assertEqual(self.flow.calls, [])

    def test_the_check_reads_the_page_and_types_nothing(self):
        cases = ((F.FakeSitePage(), "signed_in"), (F.FakeSitePage(sign_in=1), "signed_out"),
                 (F.FakeSitePage(password=1), "signed_out"), (F.FakeSitePage(captcha=True), "challenge"),
                 (F.FakeSitePage(land_on="https://www.naukri.com/nlogin/login"), "signed_out"))
        for page, want in cases:
            got = sessionlane.check_signed_in(F.FakeOpener(page), "/x", SITE, "https://www.naukri.com/")
            self.assertEqual(got, want, page.__dict__)
            self.assertEqual((page.calls, page.password_typed, page.visits), ([], [], ["https://www.naukri.com/"]))
        self.assertEqual(sessionlane.check_signed_in(F.FakeOpener(error=sessionlane.NoBrowser("none")), "/x", SITE, "u"), "")
        markers = {"signed_in": (".account-menu",), "signed_out": ()}
        with mock.patch.object(sessionlane, "_markers", return_value=markers):
            self.assertEqual(sessionlane.check_signed_in(F.FakeOpener(F.FakeSitePage()), "/x", SITE, "u"), "signed_out")
            page = F.FakeSitePage(markers={".account-menu": 1})
            self.assertEqual(sessionlane.check_signed_in(F.FakeOpener(page), "/x", SITE, "u"), "signed_in")

    def test_no_browser_says_so(self):
        self.on()
        with mock.patch.object(engine, "browser_missing", return_value=True):
            self.assertIn("No browser", self.lanes.sign_in(self.store, SITE))
        self.opener.error = sessionlane.NoBrowser("could not start Chrome/Chromium (none)")
        jid = self.job(1)
        self.send(jid)
        self.wait()
        self.assertEqual(self.app(jid)[0], "NO_BROWSER")


class PageState(LaneBase):
    def test_page_state_reads_addresses_and_short_notices(self):
        ps = sessionlane.page_state
        self.assertEqual(ps("https://www.naukri.com/jobs/sign-in-engineer-1", "Sign In Engineer"), "")
        self.assertEqual(ps("https://www.naukri.com/nlogin/login", ""), "signed_out")
        self.assertEqual(ps("https://x.example/a", "", password_fields=1), "signed_out")
        self.assertEqual(ps("https://x.example/a", "", sign_in_buttons=1), "signed_out")
        self.assertEqual(ps("https://x.example/a", "Verify you are human"), "challenge")
        self.assertEqual(ps("https://x.example/a", "Access denied"), "challenge")
        self.assertEqual(ps("https://x.example/cdn-cgi/challenge-platform/h/b", ""), "challenge")
        self.assertEqual(ps("https://x.example/a", "Backend Engineer"), "")
