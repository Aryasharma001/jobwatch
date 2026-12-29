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

    def test_switching_off_while_queued_skips_without_opening(self):
        self.on()
        self.lane.runner = lambda *a, **k: self.fail("opened while off")
        gate = threading.Event()
        self.lane.sleep = lambda s: gate.wait(5)
        self.lane._next_at = time.time() + 100
        r = self.add()
        jid = r["jobs"][0]["id"]
        li.save_settings(self.store, linkedin_apply="0")
        gate.set()
        self.wait()
        self.assertEqual(self.app(jid)[0], "SKIPPED")
        self.assertIn(li.OFF_NOTE, self.app(jid)[1])


class AddLinkTests(LaneBase):
    def test_a_pasted_link_is_stored_canonical_and_queued(self):
        self.on()
        self.use_site(lambda: F.FakeLinkedIn(steps=[F.CONTACT, F.QUESTIONS, F.REVIEW]))
        r = self.add(LINK + "?trk=public_jobs")
        self.assertEqual(r["status"], "found", r)
        jid = r["jobs"][0]["id"]
        row = self.store.get_job(jid)
        self.assertEqual((row["source"], row["url"]), ("linkedin", "https://www.linkedin.com/jobs/view/1234567890/"))
        self.assertEqual((row["title"], row["company"]), ("Software Engineer", "Acme Corp"))
        self.wait()
        self.assertEqual(self.app(jid), ("SUBMITTED", li.SENT_NOTE))
        self.assertEqual(self.sites_run[0].visits, ["https://www.linkedin.com/jobs/view/1234567890/"])

    def test_without_a_slug_the_title_is_a_placeholder_and_no_company(self):
        self.on()
        self.mode("off")
        r = self.add("https://www.linkedin.com/jobs/view/1234567890/")
        row = self.store.get_job(r["jobs"][0]["id"])
        self.assertEqual((row["title"], row["company"]), ("LinkedIn job 1234567890", ""))
        self.assertEqual(self.lane.live_ids(), set())

    def test_non_job_and_spoofed_links_are_refused(self):
        self.on()
        for link in ("https://www.linkedin.com/in/test-user/", "https://www.linkedin.com/jobs/search/?keywords=python"):
            r = self.add(link)
            self.assertEqual(r["status"], "off_limits", link)
            self.assertIn("not", r["message"])
        r = self.add("https://www.linkedin.com.evil.example/jobs/view/1234567890/")
        self.assertNotEqual(r["status"], "found")
        self.assertEqual(self.lane.live_ids(), set())

    def test_the_page_is_read_and_the_job_rescored_first(self):
        self.on()
        self.use_site(lambda: F.FakeLinkedIn(steps=[F.REVIEW], job={"title": "Backend Engineer", "company": "Globex",
                                                                   "location": "Pune, India", "description": "Python services."}))
        jid = self.add("https://www.linkedin.com/jobs/view/1234567890/")["jobs"][0]["id"]
        self.wait()
        row = self.store.get_job(jid)
        self.assertEqual((row["title"], row["company"], row["location"]), ("Backend Engineer", "Globex", "Pune, India"))
        self.assertEqual(row["description"], "Python services.")
        self.assertEqual(row["app_status"], "SUBMITTED")

    def test_below_a_strong_fit_is_skipped_before_easy_apply_opens(self):
        engine.update_profile(lambda p: setattr(p, "auto_scope", "strong"))
        self.on()
        self.use_site(lambda: F.FakeLinkedIn(steps=[F.REVIEW], job={"title": "Senior Staff Engineer", "company": "Initech",
                                                                   "location": "Pune", "description": "Lead."}))
        jid = self.add()["jobs"][0]["id"]
        self.wait()
        self.assertEqual(self.app(jid)[0], "SKIPPED")
        self.assertFalse(self.sites_run[0].dialog_open or self.sites_run[0].submitted)
        self.assertEqual(self.sites_run[0].filled, [])

    def test_a_closed_job_is_recorded_closed_and_dismissed(self):
        self.on()
        self.use_site(lambda: F.FakeLinkedIn(steps=[F.REVIEW], closed=True))
        jid = self.add()["jobs"][0]["id"]
        self.wait()
        self.assertEqual(self.app(jid)[0], "SKIPPED")
        self.assertEqual(self.store.get_job(jid)["state"], "dismissed")

    def test_the_same_opening_applied_to_elsewhere_is_a_duplicate(self):
        self.on()
        engine.save_pacing(self.store, engine.load_profile(), company_cooldown_days=0)
        other = self.add_job(9, "Software Engineer", company="Acme Corp", location="Bengaluru, India")
        self.store.set_application(other, "SUBMITTED", "sent")
        self.use_site(lambda: F.FakeLinkedIn(steps=[F.REVIEW]))
        jid = self.add()["jobs"][0]["id"]
        self.wait()
        status, note = self.app(jid)
        self.assertEqual(status, "SKIPPED")
        self.assertIn("job %d" % other, note)
        self.assertFalse(self.sites_run[0].submitted)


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

    def test_review_mode_fills_and_waits(self):
        self.on()
        self.mode("review")
        self.use_site(lambda: F.FakeLinkedIn(steps=[F.CONTACT, F.REVIEW]))
        jid = self.add()["jobs"][0]["id"]
        self.wait()
        self.assertEqual(self.app(jid), ("FILLED", li.WAITING_NOTE))
        self.assertFalse(self.sites_run[0].submitted)

    def test_switching_off_stops_a_running_job_before_submit(self):
        self.on()

        def switch_off(site):
            if site.dialog_open:
                self.store.set_setting(li.SETTING_ON, 0)
        self.use_site(lambda: F.FakeLinkedIn(steps=[F.CONTACT, F.REVIEW], on_tick=switch_off))
        jid = self.add()["jobs"][0]["id"]
        self.wait()
        self.assertFalse(self.sites_run[0].submitted)
        status, note = self.app(jid)
        self.assertEqual(status, "SKIPPED")
        self.assertIn(li.OFF_NOTE, note)


class SignedOutAndChallengeTests(LaneBase):
    def test_signed_out_parks_the_job(self):
        self.on()
        self.use_site(lambda: F.FakeLinkedIn(landing="signed_out"))
        jid = self.add()["jobs"][0]["id"]
        self.wait()
        self.assertEqual(self.app(jid), ("NEEDS_HUMAN", li.SIGNED_OUT_NOTE))
        self.assertEqual(li.paused_until(self.store), 0.0)

    def test_a_security_check_pauses_the_lane_and_holds_the_next_job(self):
        self.on()
        self.use_site(lambda: F.FakeLinkedIn(landing="challenge"))
        first = self.add()["jobs"][0]["id"]
        self.wait()
        self.assertEqual(self.app(first), ("NEEDS_HUMAN", li.CHALLENGE_NOTE))
        self.assertGreater(li.paused_until(self.store), time.time() + 5 * 3600)
        second = self.add("https://www.linkedin.com/jobs/view/backend-engineer-at-globex-2234567890/")["jobs"][0]["id"]
        deadline = time.time() + 5
        while not self.lane.status()["hold"] and time.time() < deadline:
            time.sleep(0.01)
        self.assertIn("security check", self.lane.status()["hold"])
        self.assertEqual(self.app(second)[0], "QUEUED")
        self.assertEqual(len(self.sites_run), 1)
        self.store.set_setting(li.SETTING_PAUSE, 0)
        self.wait()
        self.assertEqual(len(self.sites_run), 2)


class QuestionTests(LaneBase):
    def test_unanswered_questions_reach_needs_you_and_answers_finish_the_job(self):
        self.on()
        self.use_site(lambda: F.FakeLinkedIn(steps=[F.CONTACT, F.SKILL, F.REVIEW]))
        jid = self.add()["jobs"][0]["id"]
        self.wait()
        status, note = self.app(jid)
        self.assertEqual(status, "NEEDS_HUMAN")
        self.assertEqual(asked_questions.category(note), "question")
        self.assertTrue(self.sites_run[0].discarded)
        job = self.store.get_job(jid)
        asked = asked_questions.asked(self.store, job)
        self.assertEqual([(q["kind"], q["options"]) for q in asked], [("text", []), ("select", ["Under 50000", "50000 or more"])])
        self.assertEqual(len(asked_questions.open_questions(self.store, job, self.apply.load_answers())), 2)
        self.apply.answers["rules"] = [{"match": "years of work experience do you have with kubernetes", "answer": "3"},
                                       {"match": "expected salary in usd", "answer": "50000 or more", "kind": "select"}]
        self.assertEqual(asked_questions.open_questions(self.store, job, self.apply.load_answers()), [])
        engine.APPLY.submit(self.store, jid, auto_submit=True, origin="auto")
        engine.APPLY.wait_idle(10)
        self.wait()
        self.assertEqual(self.app(jid)[0], "SUBMITTED")
        self.assertFalse(self.sites_run[1].discarded)

    def test_requeue_answered_sends_it_again(self):
        self.on()
        self.use_site(lambda: F.FakeLinkedIn(steps=[F.CONTACT, F.SKILL, F.REVIEW]))
        jid = self.add()["jobs"][0]["id"]
        self.wait()
        self.apply.answers["rules"] = [{"match": "years of work experience do you have with kubernetes", "answer": "3"},
                                       {"match": "expected salary in usd", "answer": "50000 or more", "kind": "select"}]
        engine.requeue_answered(self.store, [(jid, [])])
        engine.APPLY.wait_idle(10)
        self.wait()
        self.assertEqual(self.app(jid)[0], "SUBMITTED")


class ExternalTests(LaneBase):
    def test_a_vendor_form_becomes_its_own_job_and_goes_to_the_apply_queue(self):
        self.on()
        target = "https://boards.greenhouse.io/acme/jobs/1234567"
        self.use_site(lambda: F.FakeLinkedIn(easy=False, external={"href": target}))
        vendor = mk_job(1234567, "Software Engineer", source="greenhouse", token="acme")
        vendor.apply_url = ""
        self.src.resolve_lead = lambda url: [vendor] if url == target else []
        sent = []
        with mock.patch.object(engine.APPLY, "submit", side_effect=lambda store, jid, **kw: sent.append((jid, kw)) or True):
            jid = self.add()["jobs"][0]["id"]
            self.wait()
        status, note = self.app(jid)
        self.assertEqual(status, "SKIPPED")
        self.assertEqual(self.store.get_job(jid)["apply_url"], target)
        vid = self.store.job_id_for_key(vendor.key)
        self.assertIn("job %d" % vid, note)
        self.assertEqual(sent, [(vid, {"auto_submit": True, "origin": "auto"})])
        self.assertEqual(self.store.get_job(vid)["apply_url"], target)

    def vendor_case(self, vendor, title="Software Engineer"):
        target = "https://boards.greenhouse.io/acme/jobs/1234567"
        page = {"title": title, "company": "Acme Corp", "location": "Karnataka, India", "description": "Python."}
        self.use_site(lambda: F.FakeLinkedIn(easy=False, external={"href": target}, job=page))
        self.src.resolve_lead = lambda url: [vendor]
        sent = []
        with mock.patch.object(engine.APPLY, "submit", side_effect=lambda store, jid, **kw: sent.append(jid) or True):
            jid = self.add()["jobs"][0]["id"]
            self.wait()
        return jid, sent

    def test_a_vendor_posting_submitted_before_is_never_sent_again(self):
        self.on()
        vendor = mk_job(1234567, "Software Engineer", source="greenhouse", token="acme")
        vid = self.store.upsert_jobs([vendor], [self.match.score(vendor, Profile())])[0]
        self.store.set_application(vid, "SUBMITTED", "sent")
        self.store.set_application(vid, "ERROR", "a later retry failed")
        before = self.store.get_job(vid)
        jid, sent = self.vendor_case(mk_job(1234567, "Software Engineer", source="greenhouse", token="acme"),
                                     title="Software Engineer II")      # not a twin by name: the posting's own key decides
        self.assertEqual(sent, [])
        status, note = self.app(jid)
        self.assertEqual(status, "SKIPPED")
        self.assertIn("already applied to this opening on Greenhouse", note)
        self.assertEqual(self.store.get_job(vid)["app_status"], before["app_status"])

    def test_a_vendor_posting_you_dismissed_or_applied_to_by_hand_is_never_sent(self):
        for state in ("dismissed", "applied_manually"):
            self.on()
            vendor = mk_job(7654321, "Software Engineer", source="greenhouse", token=state.replace("_", ""))
            vid = self.store.upsert_jobs([vendor], [self.match.score(vendor, Profile())])[0]
            self.store.set_job_state(vid, state)
            jid, sent = self.vendor_case(vendor)
            self.assertEqual(sent, [], state)
            self.assertIn("already applied", self.app(jid)[1], state)
            self.store.set_job_state(jid, "dismissed")

    def test_the_same_opening_under_another_name_is_never_sent(self):
        self.on()
        other = mk_job(42, "Software Engineer", source="lever", token="acme", company="Acme, Inc.", location="Remote")
        oid = self.store.upsert_jobs([other], [self.match.score(other, Profile())])[0]
        self.store.set_application(oid, "UNCONFIRMED", "maybe sent")
        vendor = mk_job(1234567, "Software Engineer", source="greenhouse", token="acme", company="Acme Corporation",
                        location="Bengaluru, India")
        jid, sent = self.vendor_case(vendor)
        self.assertEqual(sent, [])
        self.assertIn("job %d" % oid, self.app(jid)[1])
        self.assertIsNone(self.store.job_id_for_key(vendor.key))

    def test_the_vendor_job_keeps_the_linkedin_jobs_origin_and_submit_choice(self):
        self.on()
        self.mode("review")
        target = "https://boards.greenhouse.io/acme/jobs/1234567"
        self.use_site(lambda: F.FakeLinkedIn(easy=False, external={"href": target}))
        vendor = mk_job(1234567, "Software Engineer", source="greenhouse", token="acme")
        self.src.resolve_lead = lambda url: [vendor]
        sent = []
        with mock.patch.object(engine.APPLY, "submit", side_effect=lambda store, jid, **kw: sent.append(kw) or True):
            self.add()
            self.wait()
        self.assertEqual(sent, [{"auto_submit": False, "origin": "auto"}])

    def test_a_vendor_page_that_cannot_be_read_is_left_for_the_person(self):
        self.on()
        target = "https://boards.greenhouse.io/acme/jobs/1234567"
        self.use_site(lambda: F.FakeLinkedIn(easy=False, external={"href": target}))
        self.src.resolve_lead = lambda url: []
        jid = self.add()["jobs"][0]["id"]
        self.wait()
        status, note = self.app(jid)
        self.assertEqual(status, "NEEDS_HUMAN")
        self.assertIn(target, note)

    def test_another_site_is_left_for_the_person_with_the_link(self):
        self.on()
        self.use_site(lambda: F.FakeLinkedIn(easy=False, external={"href": "https://careers.example.com/jobs/42"}))
        jid = self.add()["jobs"][0]["id"]
        self.wait()
        status, note = self.app(jid)
        self.assertEqual(status, "NEEDS_HUMAN")
        self.assertIn("https://careers.example.com/jobs/42", note)


class PacingTests(LaneBase):
    def fake_runner(self, results):
        calls = []

        def runner(job, answers, *, on_record=None, check_job=None, **kw):
            calls.append(job["id"])
            status = results.pop(0)
            if status in ("SUBMITTED", "UNCONFIRMED"):
                on_record("submitting", {})
            return li.Result(status, "fake " + status)
        self.lane.runner = runner
        return calls

    def links(self, n):
        return ["https://www.linkedin.com/jobs/view/%d/" % (3234567890 + i) for i in range(n)]

    def test_a_gap_only_after_a_real_submit(self):
        self.on()
        self.lane.rng.seed(7)
        calls = self.fake_runner(["NEEDS_HUMAN", "SUBMITTED", "NEEDS_HUMAN", "UNCONFIRMED", "SUBMITTED"])
        gate = threading.Event()
        first = self.lane.runner
        self.lane.runner = lambda *a, **k: (gate.wait(5), first(*a, **k))[1]
        for link in self.links(5):
            self.add(link)
        gate.set()
        self.wait()
        self.assertEqual(len(calls), 5)
        self.assertEqual(len(self.slept), 2, self.slept)
        for s in self.slept:
            self.assertTrue(55 <= s <= 180, s)

    def test_one_job_at_a_time(self):
        self.on()
        live, most = [0], [0]
        lock = threading.Lock()

        def runner(job, answers, **kw):
            with lock:
                live[0] += 1
                most[0] = max(most[0], live[0])
            time.sleep(0.02)
            with lock:
                live[0] -= 1
            return li.Result("NEEDS_HUMAN", "fake")
        self.lane.runner = runner
        for link in self.links(4):
            self.add(link)
        self.wait()
        self.assertEqual(most[0], 1)

    def test_the_linkedin_daily_cap_holds_jobs(self):
        self.on(linkedin_max_per_day="1")
        calls = self.fake_runner(["SUBMITTED", "SUBMITTED"])
        a, b = (self.add(x)["jobs"][0]["id"] for x in self.links(2))
        deadline = time.time() + 5
        while self.lane.status()["hold"] != linkedinlane.CAP_REASON and time.time() < deadline:
            time.sleep(0.01)
        self.assertEqual(self.lane.status()["hold"], linkedinlane.CAP_REASON)
        self.assertEqual(calls, [a])
        self.assertEqual(self.app(b)[0], "QUEUED")
        self.assertEqual(linkedinlane.linkedin_today(self.store), 1)

    def test_the_global_daily_cap_counts_too(self):
        self.on()
        calls = self.fake_runner(["SUBMITTED"])
        with mock.patch.object(engine, "daily_cap_reached", return_value=True):
            jid = self.add()["jobs"][0]["id"]
            deadline = time.time() + 5
            while not self.lane.status()["hold"] and time.time() < deadline:
                time.sleep(0.01)
            self.assertEqual(self.lane.status()["hold"], linkedinlane.GLOBAL_CAP_REASON)
            self.assertEqual(calls, [])
            self.lane.cancel(jid)

    def test_an_exception_after_the_click_is_unconfirmed(self):
        self.on()
        self.use_site(lambda: F.FakeLinkedIn(steps=[F.REVIEW], after_submit="none", crash_after_submit=True))
        jid = self.add()["jobs"][0]["id"]
        self.wait()
        self.assertEqual(self.app(jid)[0], "UNCONFIRMED")
        self.assertGreater(self.lane._next_at, time.time() + 50)


class StopAndTimeTests(LaneBase):
    def test_the_gap_ends_when_applying_stops(self):
        self.on()
        self.lane.sleep = self.lane._gap_wait
        self.assertEqual(linkedinlane.LinkedInLane().sleep.__func__, linkedinlane.LinkedInLane._gap_wait)
        self.lane.runner = lambda *a, **k: self.fail("started during a stop")
        self.lane._next_at = time.time() + 120
        jid = self.add()["jobs"][0]["id"]
        deadline = time.time() + 5
        while "pausing" not in str((self.lane.status()["worker"] or {}).get("detail")) and time.time() < deadline:
            time.sleep(0.01)
        t0 = time.monotonic()
        self.assertTrue(self.lane.stop(5))
        self.assertLess(time.monotonic() - t0, 3)
        self.assertEqual(self.app(jid), ("ERROR", "not started: jobwatch was closed or restarted"))   # no attempt spent

    def test_each_job_has_a_time_limit(self):
        self.on()
        self.lane.job_timeout_s = 0.2

        def hangs(job, answers, *, should_stop, **kw):
            end = time.monotonic() + 5
            while not should_stop() and time.monotonic() < end:
                time.sleep(0.01)
            return li.Result("ERROR", "stopped") if should_stop() else li.Result("NEEDS_HUMAN", "ran to the end")
        self.lane.runner = hangs
        jid = self.add()["jobs"][0]["id"]
        self.wait()
        status, note = self.app(jid)
        self.assertEqual(status, "ERROR")
        self.assertIn("took longer than", note)

    def test_stopping_the_apply_queue_stops_linkedin_first(self):
        self.on()
        release, seen = threading.Event(), {}

        def slow(job, answers, **kw):
            release.wait(10)
            return ("FILLED", "form filled")
        self.apply.run_apply = slow
        other = self.add_job(23, "Software Engineer")
        engine.APPLY.submit(self.store, other, auto_submit=False, origin="ui")
        started = threading.Event()

        def waits(job, answers, *, should_stop, **kw):
            started.set()
            end = time.monotonic() + 10
            while not should_stop() and time.monotonic() < end:
                time.sleep(0.01)
            seen["stopped_at"] = time.monotonic()
            return li.Result("ERROR", "stopped")
        self.lane.runner = waits
        self.add()
        self.assertTrue(started.wait(5))
        threading.Timer(1.0, lambda: (seen.setdefault("released_at", time.monotonic()), release.set())).start()
        engine.APPLY.stop(10)
        self.assertLess(seen["stopped_at"], seen["released_at"])


class IsolationTests(LaneBase):
    def test_a_stuck_linkedin_window_does_not_block_the_other_lanes(self):
        self.on()
        release = threading.Event()
        started = threading.Event()

        def stuck(job, answers, **kw):
            started.set()
            release.wait(10)
            return li.Result("NEEDS_HUMAN", "fake")
        self.lane.runner = stuck
        self.add()
        self.assertTrue(started.wait(5))
        other = self.add_job(21, "Software Engineer")
        engine.APPLY.submit(self.store, other, auto_submit=False, origin="ui")
        self.assertTrue(engine.APPLY.wait_idle(10) or self.store.get_job(other)["app_status"] != "QUEUED")
        deadline = time.time() + 10
        while not self.apply.runs and time.time() < deadline:
            time.sleep(0.01)
        self.assertEqual([r["job_id"] for r in self.apply.runs], [other])
        release.set()
        self.wait()

    def test_a_stuck_apply_lane_does_not_block_linkedin(self):
        self.on()
        release = threading.Event()
        orig = self.apply.run_apply

        def slow(job, answers, **kw):
            release.wait(10)
            return orig(job, answers, **kw)
        self.apply.run_apply = slow
        other = self.add_job(22, "Software Engineer")
        engine.APPLY.submit(self.store, other, auto_submit=False, origin="ui")
        done = []
        self.lane.runner = lambda job, answers, **kw: done.append(job["id"]) or li.Result("NEEDS_HUMAN", "fake")
        jid = self.add()["jobs"][0]["id"]
        self.wait()
        self.assertEqual(done, [jid])
        release.set()
        engine.APPLY.wait_idle(10)

    def test_cancel_and_stop(self):
        self.on()
        gate = threading.Event()
        self.lane.runner = lambda job, answers, **kw: (gate.wait(5), li.Result("NEEDS_HUMAN", "fake"))[1]
        a = self.add()["jobs"][0]["id"]
        b = self.add("https://www.linkedin.com/jobs/view/2234567890/")["jobs"][0]["id"]
        self.assertIn(b, engine.APPLY.live_ids())
        self.assertTrue(engine.APPLY.cancel(b))
        self.assertNotIn(b, self.lane.live_ids())
        gate.set()
        self.wait()
        self.assertEqual(self.app(a)[0], "NEEDS_HUMAN")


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

    def test_sign_in_is_refused_while_the_lane_is_busy(self):
        self.on()
        gate, started = threading.Event(), threading.Event()
        self.lane.runner = lambda job, answers, **kw: (started.set(), gate.wait(5), li.Result("NEEDS_HUMAN", "fake"))[2]
        self.add()
        self.assertTrue(started.wait(5))
        self.assertIn("busy", self.lane.sign_in(self.store))
        gate.set()
        self.wait()

    def test_sign_in_is_allowed_while_jobs_wait_for_a_pause(self):
        self.on()
        li.pause(self.store, time.time())
        self.lane.runner = lambda *a, **k: self.fail("ran during the pause")
        self.add()
        deadline = time.time() + 5
        while not self.lane.status()["hold"] and time.time() < deadline:
            time.sleep(0.01)
        self.assertEqual(self.lane.sign_in(self.store), "")
        self.lane.cancel(next(iter(self.lane.live_ids())))

    def test_jobs_wait_while_the_sign_in_window_is_open(self):
        self.on()
        gate = threading.Event()
        self.lane.signer = lambda *a, **k: (gate.wait(5), (True, "closed"))[1]
        self.assertEqual(self.lane.sign_in(self.store), "")
        done = []
        self.lane.runner = lambda job, answers, **kw: done.append(1) or li.Result("NEEDS_HUMAN", "fake")
        self.add()
        deadline = time.time() + 5
        while self.lane.status()["hold"] != linkedinlane.SIGNIN_REASON and time.time() < deadline:
            time.sleep(0.01)
        self.assertEqual(self.lane.status()["hold"], linkedinlane.SIGNIN_REASON)
        self.assertEqual(done, [])
        gate.set()
        self.wait()
        self.assertEqual(done, [1])


class SitesTests(Base):
    def test_the_linkedin_row_shows_only_when_on(self):
        self.assertNotIn("linkedin", [r.key for r in sites.site_levels()])
        self.assertIn("linkedin", [r.key for r in sites.site_levels(linkedin=True)])
        self.assertFalse(any("linkedin" in p for p in sites.extension_host_patterns()))


class SettingsPageTests(WebBase):
    def setUp(self):
        super().setUp()
        self.lane = linkedinlane.LinkedInLane()
        p = mock.patch.object(linkedinlane, "LANE", self.lane)
        p.start()
        self.addCleanup(p.stop)

    def test_the_section_shows_the_warning_and_is_off(self):
        s, _h, body = self.get("/settings")
        self.assertEqual(s, 200)
        self.assertIn("LinkedIn&#x27;s terms restrict automation" if "&#x27;" in body else "LinkedIn's terms restrict automation", body)
        self.assertIn('action="/settings/linkedin"', body)
        self.assertIn('action="/settings/linkedin/sign-in"', body)
        self.assertFalse(self.app.applyable("linkedin"))

    def test_saving_switches_it_on_and_validates(self):
        s, h, _b = self.post("/settings/linkedin", {"linkedin_apply": "1", "linkedin_max_per_day": "10"})
        self.assertEqual(s, 303)
        self.assertTrue(li.enabled(self.store))
        self.assertEqual(li.max_per_day(self.store), 10)
        self.assertTrue(self.app.applyable("linkedin"))
        self.post("/settings/linkedin", {"linkedin_apply": "1", "linkedin_max_per_day": "99"})
        self.assertEqual(li.max_per_day(self.store), 10)
        self.assertIn("between 0 and 50", self.page_flash())

    def test_saving_needs_the_csrf_token(self):
        s, _h, _b = self.post("/settings/linkedin", {"linkedin_apply": "1"}, token=False)
        self.assertNotEqual(s, 303)
        self.assertFalse(li.enabled(self.store))

    def test_sign_in_is_refused_while_linkedin_applying_is_off(self):
        self.lane.signer = lambda *a, **k: self.fail("opened while off")
        self.post("/settings/linkedin/sign-in")
        self.assertIn("Switch it on first", self.page_flash())

    def test_sign_in_is_refused_while_busy(self):
        li.save_settings(self.store, linkedin_apply="1")
        with self.lane._cond:
            self.lane._slot = {"job_id": 1}
        try:
            self.post("/settings/linkedin/sign-in")
            self.assertIn("busy", self.page_flash())
        finally:
            with self.lane._cond:
                self.lane._slot = None

    def test_sign_in_opens_the_window(self):
        li.save_settings(self.store, linkedin_apply="1")
        done = threading.Event()
        self.lane.signer = lambda *a, **k: (done.set(), (True, "closed"))[1]
        self.post("/settings/linkedin/sign-in")
        self.assertTrue(done.wait(5))
        self.assertIn("Sign in to LinkedIn there yourself", self.page_flash())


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
    def test_review_mode_keeps_the_filled_form_past_the_time_limit(self):
        self.on()
        self.mode("review")
        self.lane.job_timeout_s = 0.2
        with mock.patch.object(li, "HUMAN_WAIT_S", 1.0):
            self.use_site(lambda: F.FakeLinkedIn(steps=[F.CONTACT, F.REVIEW]))
            jid = self.add()["jobs"][0]["id"]
            self.wait()
        self.assertEqual(self.app(jid), ("FILLED", li.WAITING_NOTE))
        self.assertFalse(self.sites_run[0].discarded)

    # 3
    def test_a_vendor_posting_waiting_for_the_extension_is_not_sent(self):
        self.on()
        v = self.vendor()
        vid = self.store.upsert_jobs([v], [self.match.score(v, Profile())])[0]
        from jobwatch.ext import queue as ext_queue
        with mock.patch.object(ext_queue, "list", return_value=[vid]):
            jid, sent = self.external(self.vendor())
        self.assertEqual(sent, [])
        self.assertIn("browser extension", self.app(jid)[1])

    def test_a_vendor_posting_in_an_apply_lane_is_not_sent(self):
        self.on()
        v = self.vendor()
        vid = self.store.upsert_jobs([v], [self.match.score(v, Profile())])[0]
        with mock.patch.object(engine.APPLY, "live_ids", return_value={vid}):
            jid, sent = self.external(self.vendor())
        self.assertEqual(sent, [])
        self.assertIn("apply queue", self.app(jid)[1])

    def test_a_vendor_posting_waiting_in_needs_you_is_not_sent(self):
        self.on()
        v = self.vendor()
        vid = self.store.upsert_jobs([v], [self.match.score(v, Profile())])[0]
        self.store.set_application(vid, "NEEDS_HUMAN", "missing: a question [question]")
        jid, sent = self.external(self.vendor())
        self.assertEqual(sent, [])
        self.assertIn("Needs you", self.app(jid)[1])

    def test_a_vendor_posting_for_another_job_is_left_for_the_person(self):
        self.on()
        jid, sent = self.external(self.vendor(company="Globex"))
        self.assertEqual(sent, [])
        status, note = self.app(jid)
        self.assertEqual(status, "NEEDS_HUMAN")
        self.assertIn("https://boards.greenhouse.io/acme/jobs/1234567", note)
        self.assertIsNone(self.store.job_id_for_key(self.vendor(company="Globex").key))

    # 7
    def test_a_job_submitted_while_the_thread_decides_to_end_still_runs(self):
        import sys
        self.on()
        self.lane.idle_exit_s = 0.0
        ran, armed, fired = [], [False], []
        second = self.linkedin_job(2234567890)
        lane, store = self.lane, self.store

        class HookCond:
            def __init__(self, inner):
                self.inner = inner

            def __enter__(self):
                return self.inner.__enter__()

            def __exit__(self, *a):
                r = self.inner.__exit__(*a)
                if armed[0] and not fired and threading.current_thread().name == "jobwatch-apply-linkedin" \
                        and sys._getframe(1).f_code.co_name == "_take" and not lane._queue:
                    fired.append(1)
                    lane.submit(store, second, auto_submit=True, origin="auto")
                return r

            def __getattr__(self, name):
                return getattr(self.inner, name)
        self.lane._cond = HookCond(self.lane._cond)

        def runner(job, answers, **kw):
            ran.append(job["id"])
            armed[0] = True
            return li.Result("NEEDS_HUMAN", "fake")
        self.lane.runner = runner
        first = self.add()["jobs"][0]["id"]
        deadline = time.time() + 5
        while len(ran) < 2 and time.time() < deadline:
            time.sleep(0.01)
        self.assertEqual(fired, [1])
        self.assertEqual(ran, [first, second])

    # 8
    def test_a_hung_window_is_abandoned_and_the_lane_holds(self):
        self.on()
        self.lane.job_timeout_s, self.lane.grace_s = 0.1, 0.1
        release = threading.Event()
        self.addCleanup(release.set)
        calls = []

        def hangs(job, answers, **kw):
            calls.append(job["id"])
            release.wait(10)
            return li.Result("NEEDS_HUMAN", "late")
        self.lane.runner = hangs
        a = self.add()["jobs"][0]["id"]
        b = self.add("https://www.linkedin.com/jobs/view/2234567890/")["jobs"][0]["id"]
        deadline = time.time() + 5
        while self.lane.status()["hold"] != linkedinlane.HANG_REASON and time.time() < deadline:
            time.sleep(0.01)
        self.assertEqual(self.lane.status()["hold"], linkedinlane.HANG_REASON)
        status, note = self.app(a)
        self.assertEqual(status, "ERROR")
        self.assertIn("took longer than", note)
        self.assertEqual(calls, [a])
        self.assertEqual(self.app(b)[0], "QUEUED")
        release.set()
        self.wait()
        self.assertEqual(calls, [a, b])

    def test_a_hung_window_after_the_submit_click_stays_unconfirmed(self):
        self.on()
        self.lane.job_timeout_s, self.lane.grace_s = 0.1, 0.1
        release = threading.Event()
        self.addCleanup(release.set)

        def clicks_then_hangs(job, answers, *, on_record, **kw):
            on_record("submitting", {})
            release.wait(10)
            return li.Result("SUBMITTED", "late")
        self.lane.runner = clicks_then_hangs
        jid = self.add()["jobs"][0]["id"]
        deadline = time.time() + 5
        while self.lane.status()["hold"] != linkedinlane.HANG_REASON and time.time() < deadline:
            time.sleep(0.01)
        self.assertEqual(self.app(jid)[0], "UNCONFIRMED")

    # 9
    def test_sign_in_is_allowed_during_the_gap_and_the_job_waits_for_the_window(self):
        self.on()
        gap, signer_done, ran = threading.Event(), threading.Event(), []
        self.lane.sleep = lambda s: gap.wait(5)
        self.lane.signer = lambda *a, **k: (signer_done.wait(5), (True, "closed"))[1]
        self.lane._next_at = time.time() + 100
        self.lane.runner = lambda job, answers, **kw: ran.append(1) or li.Result("NEEDS_HUMAN", "fake")
        self.add()
        deadline = time.time() + 5
        while "pausing" not in str((self.lane.status()["worker"] or {}).get("detail")) and time.time() < deadline:
            time.sleep(0.01)
        self.assertEqual(self.lane.sign_in(self.store), "")
        gap.set()
        deadline = time.time() + 5
        while self.lane.status()["hold"] != linkedinlane.SIGNIN_REASON and time.time() < deadline:
            time.sleep(0.01)
        self.assertEqual(ran, [])
        signer_done.set()
        self.wait()
        self.assertEqual(ran, [1])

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

    def test_the_daily_cap_is_checked_again_after_the_gap(self):
        self.on()
        capped, ran = [False], []

        def gap(seconds):
            capped[0] = True
        self.lane.sleep = gap
        self.lane._next_at = time.time() + 100
        self.lane.runner = lambda job, answers, **kw: ran.append(1) or li.Result("NEEDS_HUMAN", "fake")
        with mock.patch.object(engine, "daily_cap_reached", side_effect=lambda *a, **k: capped[0]):
            jid = self.add()["jobs"][0]["id"]
            deadline = time.time() + 5
            while self.lane.status()["hold"] != linkedinlane.GLOBAL_CAP_REASON and time.time() < deadline:
                time.sleep(0.01)
            self.assertEqual(self.lane.status()["hold"], linkedinlane.GLOBAL_CAP_REASON)
            self.assertEqual(ran, [])
            self.assertEqual(self.app(jid)[0], "QUEUED")
            self.lane.cancel(jid)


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

    def test_sign_in_is_refused_while_a_hung_run_is_alive(self):
        self.on()
        release, _calls = self.hang()
        self.add()
        t = self.held()
        self.assertEqual(self.lane.sign_in(self.store), linkedinlane.HANG_SIGNIN)
        release.set()
        self.ended(t)
        self.wait()
        self.assertEqual(self.lane.sign_in(self.store), "")

    def test_the_hung_job_is_refused_while_its_run_lives_and_accepted_after(self):
        self.on()
        release, calls = self.hang()
        a = self.add()["jobs"][0]["id"]
        t = self.held()
        self.assertFalse(self.lane.submit(self.store, a, auto_submit=True, origin="auto"))
        self.assertIn(a, self.lane.live_ids())
        release.set()
        self.ended(t)
        self.wait()
        self.assertTrue(self.lane.submit(self.store, a, auto_submit=True, origin="auto"))
        self.wait()
        self.assertEqual(calls, [a, a])

    def test_no_other_run_starts_while_a_hung_run_lives(self):
        self.on()
        release, calls = self.hang()
        a = self.add()["jobs"][0]["id"]
        t = self.held()
        b = self.add("https://www.linkedin.com/jobs/view/2234567890/")["jobs"][0]["id"]
        time.sleep(0.3)
        self.assertEqual(self.lane.status()["hold"], linkedinlane.HANG_REASON)
        self.assertEqual(calls, [a])
        self.assertEqual(self.app(b)[0], "QUEUED")
        release.set()
        self.ended(t)
        self.wait()
        self.assertEqual(calls, [a, b])

    def test_a_clicked_hung_job_is_never_run_again(self):
        self.on()
        release, calls = self.hang(click=True)
        a = self.add()["jobs"][0]["id"]
        t = self.held()
        self.assertFalse(self.lane.submit(self.store, a, auto_submit=True, origin="auto"))
        release.set()
        self.ended(t)
        self.wait()
        self.assertFalse(self.lane.submit(self.store, a, auto_submit=True, origin="auto"))
        self.assertEqual(calls, [a])
        self.assertEqual(self.app(a)[0], "UNCONFIRMED")

    def test_late_callbacks_of_an_abandoned_run_write_nothing(self):
        self.on()
        out = {}

        def late(kw):
            out["check"] = kw["check_job"]({"title": "Data Analyst", "company": "Globex"}, "No longer accepting applications")
            kw["on_record"]("answers", [{"label": "Phone", "value": "+911234567890", "source": "needs you"}])
            kw["on_record"]("opened", {"url": LINK})
        release, _calls = self.hang(then=late)
        a = self.add()["jobs"][0]["id"]
        t = self.held()
        before = (self.store.get_job(a), self.store.application_history(a, 50), self.store.application_events(a))
        release.set()
        self.ended(t)
        self.assertTrue(out["check"])
        self.assertEqual((self.store.get_job(a), self.store.application_history(a, 50), self.store.application_events(a)), before)

    # B
    def test_the_same_opening_with_another_location_wording_is_a_duplicate(self):
        self.on()
        engine.save_pacing(self.store, engine.load_profile(), company_cooldown_days=0)
        other = self.add_job(9, "Software Engineer", company="Acme Corp", location="Bengaluru")
        self.store.set_application(other, "SUBMITTED", "sent")
        page = {"title": "Software Engineer", "company": "Acme Corp", "location": "Bengaluru, Karnataka, India",
                "description": "Python."}
        self.use_site(lambda: F.FakeLinkedIn(steps=[F.CONTACT, F.REVIEW], job=page))
        jid = self.add()["jobs"][0]["id"]
        self.wait()
        self.assertEqual(self.app(jid), ("SKIPPED", linkedinlane.DUPLICATE_NOTE % other))
        self.assertFalse(self.sites_run[0].submitted)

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
    def test_switching_off_in_settings_skips_the_waiting_jobs(self):
        self.on()
        gate = threading.Event()
        self.addCleanup(gate.set)
        self.lane.sleep = lambda s: gate.wait(5)
        self.lane._next_at = time.time() + 100
        self.lane.runner = lambda *a, **k: self.fail("opened while off")
        self.add()
        deadline = time.time() + 5
        while self.lane._queue and time.time() < deadline:
            time.sleep(0.01)
        b = self.add("https://www.linkedin.com/jobs/view/2234567890/")["jobs"][0]["id"]
        li.save_settings(self.store, linkedin_apply="0")
        self.assertEqual(self.lane.skip_waiting(), 1)
        self.assertNotIn(b, self.lane.live_ids())
        self.assertEqual(self.app(b)[0], "SKIPPED")
        self.assertIn(li.OFF_NOTE, self.app(b)[1])
        gate.set()
        self.wait()

    # 6
    def test_cancelling_the_job_in_the_gap_ends_the_gap(self):
        self.on()
        self.lane.sleep = self.lane._gap_wait
        self.lane._next_at = time.time() + 100
        self.lane.runner = lambda *a, **k: self.fail("opened after cancel")
        jid = self.add()["jobs"][0]["id"]
        deadline = time.time() + 5
        while "pausing" not in str((self.lane.status()["worker"] or {}).get("detail")) and time.time() < deadline:
            time.sleep(0.01)
        self.assertTrue(self.lane.cancel(jid))
        self.assertTrue(self.lane.wait_idle(2))
        self.assertGreater(self.lane._next_at, time.time())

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
    def test_a_cap_of_zero_says_it_is_switched_off(self):
        self.on(linkedin_max_per_day="0")
        self.lane.runner = lambda *a, **k: self.fail("ran with a cap of 0")
        jid = self.add()["jobs"][0]["id"]
        deadline = time.time() + 5
        while self.lane.status()["hold"] != linkedinlane.CAP_OFF_REASON and time.time() < deadline:
            time.sleep(0.01)
        self.assertEqual(self.lane.status()["hold"], linkedinlane.CAP_OFF_REASON)
        self.assertNotIn("midnight", linkedinlane.CAP_OFF_REASON)
        self.lane.cancel(jid)


class SwitchOffRouteTests(WebBase):
    def test_saving_off_skips_the_jobs_waiting_for_the_linkedin_window(self):
        lane = linkedinlane.LinkedInLane()
        p = mock.patch.object(linkedinlane, "LANE", lane)
        p.start()
        self.addCleanup(p.stop)
        with mock.patch.object(lane, "skip_waiting", return_value=1) as skip:
            self.post("/settings/linkedin", {"linkedin_apply": "0"})
        self.assertEqual(skip.call_count, 1)
