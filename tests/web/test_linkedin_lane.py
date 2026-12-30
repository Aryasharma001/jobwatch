"""The LinkedIn lane (linkedinlane.py) and its wiring: settings, pasted links, the hand-off from the apply queue, Needs you, pacing
and isolation. Every LinkedIn page is the scripted fake of tests/apply/linkedin_fakes.py or a fake runner: no browser, no network."""
from __future__ import annotations

import threading
import time
from unittest import mock

from jobwatch import engine, linkedinlane, sessionlane, sites
from jobwatch.apply import linkedin as li
from jobwatch.apply.answers import default_answers
from jobwatch.ext import questions as asked_questions
from jobwatch.models import Profile

from tests.apply import linkedin_fakes as F
from tests.web.helpers import Base, WebBase, mk_job

LINK = "https://www.linkedin.com/jobs/view/software-engineer-at-acme-corp-1234567890/"


def full_answers(**over):
    a = default_answers()
    a.update(first_name="Test", last_name="User", email="test@example.com", phone="+911234567890", city="Bengaluru",
             country="India", yoe=4, authorized_to_work=True, needs_sponsorship=False, consent=True, resume_path="", rules=[])
    a.update(over)
    return a


def _no_window(profile_dir):
    raise sessionlane.NoBrowser("the tests open no real window")


class LaneBase(Base):
    """A fresh LinkedInLane in place of linkedinlane.LANE, waits that never sleep, Auto mode."""

    def setUp(self):
        super().setUp()
        self.lane = linkedinlane.LinkedInLane()
        self.lane.idle_exit_s, self.lane.poll_s = 0.05, 0.02
        self.slept = []
        self.lane.sleep = self.slept.append
        self.lane.signer = lambda *a, **k: (True, "closed")
        p = mock.patch.object(linkedinlane, "LANE", self.lane)
        p.start()
        self.addCleanup(p.stop)
        # the check after the sign-in window closed (sessionlane.record_sign_in) never opens a real window or a real site
        for name, fake in (("checker", lambda *a, **k: ""), ("opener", _no_window)):
            q = mock.patch.object(sessionlane.LANES, name, fake)
            q.start()
            self.addCleanup(q.stop)
        for name, value in (("SETTLE_MS", 0), ("POLL_MS", 0), ("SUBMIT_WAIT_S", 0.3), ("HUMAN_WAIT_S", 0.3)):
            q = mock.patch.object(li, name, value)
            q.start()
            self.addCleanup(q.stop)
        self.apply.answers = full_answers()
        self.mode("auto")
        self.sites_run = []

    def tearDown(self):
        self.lane.stop(5)
        super().tearDown()

    def mode(self, mode):
        p = Profile(current_title="Engineer")
        engine.set_auto_mode(p, mode)
        engine.save_profile(p)
        return p

    def on(self, **kw):
        li.save_settings(self.store, linkedin_apply="1", **kw)

    def use_site(self, make):
        """Every run opens a new fake page made by make()."""
        def runner(job, answers, **kw):
            site = make()
            self.sites_run.append(site)
            return li.run(job, answers, sync_playwright=site.playwright(), **kw)
        self.lane.runner = runner

    def linkedin_job(self, i):
        j = mk_job(i, "Software Engineer", source="linkedin", token="linkedin")
        j.url, j.apply_url = "https://www.linkedin.com/jobs/view/%d/" % i, ""
        return self.store.upsert_jobs([j], [self.match.score(j, Profile())])[0]

    def add(self, link=LINK):
        out = engine.add_leads(self.store, engine.load_profile(), link)
        self.assertEqual(len(out), 1)
        return out[0]

    def wait(self):
        self.assertTrue(self.lane.wait_idle(10))

    def app(self, jid):
        row = self.store.get_job(jid)
        return row.get("app_status"), row.get("app_note") or ""


class OffTests(LaneBase):
    def test_off_keeps_linkedin_alert_only(self):
        r = self.add()
        self.assertEqual(r["status"], "off_limits")
        self.assertIn("LinkedIn", r["message"])
        self.assertIsNone(self.store.job_id_for_key("linkedin:linkedin:1234567890"))
        self.assertFalse(linkedinlane.claims(self.store, {"source": "linkedin"}))
        self.assertNotIn("linkedin", [r.key for r in sites.site_levels()])

    def test_a_linkedin_job_sent_while_off_never_reaches_the_lane(self):
        jid = self.linkedin_job(7)
        called = []
        self.lane.runner = lambda *a, **k: called.append(1)
        engine.APPLY.submit(self.store, jid, auto_submit=False, origin="ui")
        engine.APPLY.wait_idle(10)
        self.assertEqual(called, [])
        self.assertEqual(self.lane.live_ids(), set())


class HandOffTests(LaneBase):
    def test_the_apply_queue_hands_linkedin_jobs_to_the_lane(self):
        self.on()
        self.use_site(lambda: F.FakeLinkedIn(steps=[F.REVIEW]))
        jid = self.linkedin_job(1234567890)
        engine.APPLY.submit(self.store, jid, auto_submit=True, origin="ui")
        engine.APPLY.wait_idle(10)
        self.wait()
        self.assertEqual(self.app(jid)[0], "SUBMITTED")
        self.assertEqual(self.apply.runs, [])

    def test_status_shows_the_linkedin_lane(self):
        st = engine.APPLY.status()
        self.assertIn("linkedin", st["lanes"])
        self.assertEqual(st["lanes"]["linkedin"]["running"], 0)


class OriginTests(LaneBase):
    def test_a_job_you_start_yourself_is_not_submitted_unattended_even_in_auto_mode(self):
        self.on()
        self.use_site(lambda: F.FakeLinkedIn(steps=[F.REVIEW]))
        jid = self.linkedin_job(1234567890)
        self.lane.submit(self.store, jid, auto_submit=False, origin="ui")
        self.wait()
        self.assertEqual(self.app(jid)[0], "FILLED")
        self.assertFalse(self.sites_run[0].submitted)

    def test_a_job_you_start_yourself_skips_the_auto_only_fit_rules(self):
        self.on()
        self.use_site(lambda: F.FakeLinkedIn(steps=[F.REVIEW], job={"title": "Senior Staff Engineer", "company": "Initech",
                                                                   "location": "Pune", "description": "Lead."}))
        jid = self.linkedin_job(1234567890)
        self.lane.submit(self.store, jid, auto_submit=True, origin="ui")
        self.wait()
        self.assertEqual(self.app(jid)[0], "SUBMITTED")


class SignInTests(LaneBase):
    def test_sign_in_opens_the_window_on_the_linkedin_profile(self):
        got = []
        done = threading.Event()
        self.lane.signer = lambda profile_dir, **kw: (got.append(profile_dir), done.set(), (True, "closed"))[2]
        self.assertEqual(self.lane.sign_in(self.store), "")
        self.assertTrue(done.wait(5))
        from jobwatch import paths
        self.assertEqual(got, [str(paths.linkedin_profile_dir())])
        self.assertNotEqual(str(paths.linkedin_profile_dir()), str(paths.browser_profile_dir()))


class SitesTests(Base):
    def test_the_linkedin_row_shows_only_when_on(self):
        self.assertNotIn("linkedin", [r.key for r in sites.site_levels()])
        self.assertIn("linkedin", [r.key for r in sites.site_levels(linkedin=True)])
        self.assertFalse(any("linkedin" in p for p in sites.extension_host_patterns()))


class SecondReviewLaneTests(LaneBase):
    def vendor(self, i=1234567, company="Acme Corp"):
        return mk_job(i, "Software Engineer", source="greenhouse", token="acme", company=company)

    def external(self, vendor, page_company="Acme Corp"):
        target = "https://boards.greenhouse.io/acme/jobs/1234567"
        page = {"title": "Software Engineer", "company": page_company, "location": "Karnataka, India", "description": "Python."}
        self.use_site(lambda: F.FakeLinkedIn(easy=False, external={"href": target}, job=page))
        self.src.resolve_lead = lambda url: [vendor]
        sent = []
        with mock.patch.object(engine.APPLY, "submit", side_effect=lambda store, jid, **kw: sent.append(jid) or True):
            jid = self.add()["jobs"][0]["id"]
            self.wait()
        return jid, sent

    # 1

    # 3


    # 7

    # 8


    # 9

    # 10
    def test_queued_is_written_before_the_thread_can_record_an_outcome(self):
        jid = self.linkedin_job(1234567890)        # applying is off: the thread skips it at once
        real = self.store

        class Slow:
            def __getattr__(self, name):
                return getattr(real, name)

            def set_application(self, job_id, status, note="", *a, **k):
                if status == "QUEUED":
                    time.sleep(0.3)
                return real.set_application(job_id, status, note, *a, **k)
        self.assertTrue(self.lane.submit(Slow(), jid, auto_submit=True, origin="auto"))
        self.wait()
        self.assertEqual(self.app(jid)[0], "SKIPPED")

    # 13
    def test_the_linkedin_cap_counts_a_submitted_job_that_was_later_skipped(self):
        jid = self.linkedin_job(1234567890)
        self.store.set_application(jid, "SUBMITTED", "sent")
        self.store.set_application(jid, "SKIPPED", "re-run: already applied")
        self.assertEqual(linkedinlane.linkedin_today(self.store), 1)


class ThirdReviewLaneTests(LaneBase):
    def hang(self, click=False, then=None):
        """A runner whose first call never ends until released (after clicking Submit when `click`); `then(kw)` runs after the
        release, before it returns. Later calls end at once. Returns (release event, the ids the runner was called with)."""
        self.lane.job_timeout_s, self.lane.grace_s = 0.1, 0.1
        release, calls = threading.Event(), []
        self.addCleanup(release.set)

        def runner(job, answers, **kw):
            calls.append(job["id"])
            if len(calls) == 1:
                if click:
                    kw["on_record"]("submitting", {})
                release.wait(10)
                if then is not None:
                    then(kw)
            return li.Result("NEEDS_HUMAN", "fake")
        self.lane.runner = runner
        return release, calls

    def held(self):
        deadline = time.time() + 5
        while self.lane._abandoned is None and time.time() < deadline:
            time.sleep(0.01)
        self.assertIsNotNone(self.lane._abandoned)
        return self.lane._abandoned[1]

    def ended(self, thread):
        thread.join(5)
        self.assertFalse(thread.is_alive())


    # B

    # 2
    def test_the_employer_posting_matches_the_title_by_whole_words(self):
        job = {"company": "Acme Corp", "title": "Engineer"}
        self.assertFalse(linkedinlane._same_opening(job, linkedinlane._Posting("Acme Corp", "Engineering Manager")))
        self.assertTrue(linkedinlane._same_opening(job, linkedinlane._Posting("Acme, Inc.", "Senior Engineer")))

    # 4
    def test_a_submitted_or_maybe_submitted_job_is_never_queued_again(self):
        self.on()
        self.lane.runner = lambda *a, **k: self.fail("ran again")
        for i, status in ((1234567890, "SUBMITTED"), (2234567890, "UNCONFIRMED")):
            jid = self.linkedin_job(i)
            self.store.set_application(jid, status, "sent")
            self.assertFalse(self.lane.submit(self.store, jid, auto_submit=False, origin="ui"), status)
            self.assertEqual(self.app(jid), (status, "sent"))

    # 5

    # 6

    # 7
    def external_stopped(self, when):
        target = "https://boards.greenhouse.io/acme/jobs/1234567"
        vendor = mk_job(1234567, "Software Engineer", source="greenhouse", token="acme")
        ids, self.read = {}, []

        def resolve(url):
            self.read.append(url)
            if when == "reading":
                self.lane.cancel(ids["jid"])
            return [vendor]
        self.src.resolve_lead = resolve

        def runner(job, answers, **kw):
            ids["jid"] = job["id"]
            if when == "run":
                self.lane.cancel(job["id"])
            return li.Result("SKIPPED", "", external=target)
        self.lane.runner = runner
        sent = []
        with mock.patch.object(engine.APPLY, "submit", side_effect=lambda store, jid, **kw: sent.append(jid) or True):
            self.add()
            self.wait()
        return sent

    def test_a_job_cancelled_during_the_run_is_not_handed_to_the_vendor(self):
        self.on()
        self.assertEqual(self.external_stopped("run"), [])
        self.assertEqual(self.read, [])

    def test_a_job_cancelled_while_the_vendor_posting_is_read_is_not_handed_on(self):
        self.on()
        self.assertEqual(self.external_stopped("reading"), [])

    # 9
