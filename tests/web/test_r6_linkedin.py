"""Confirmation review 5, F-2 and N-10 as permanent tests: LinkedIn Easy Apply follows the signed-in sites' rules (docs/SESSIONS.md,
"Decisions made while fixing confirmation review 5"; docs/LINKEDIN.md). Review mode fills the first step and presses no Easy
Apply control; Auto mode writes the marker before every press of Next, Review and Submit; a stop for a question with no form
request since the first marker sent nothing ("nothing_sent"); LinkedIn's first automatic application is its probe (siteflows,
key "linkedin"), and an unconfirmed one hands LinkedIn over until it is turned on again; the lane holds while LinkedIn is signed
out. Every page is the scripted fake of tests/apply/linkedin_fakes.py: no browser, no network."""
from __future__ import annotations

import threading
import time

from jobwatch import counts, engine, linkedinlane, sessionlane, sessions
from jobwatch.apply import generic, siteflows
from jobwatch.apply import linkedin as li
from tests.apply import linkedin_fakes as F
from tests.apply.test_linkedin import RunBase
from tests.web.test_linkedin_lane import LaneBase

EASY = "Easy Apply to Software Engineer at Acme Corp"
STEPS = [F.CONTACT, F.RESUME, F.QUESTIONS, F.REVIEW]


# ------------------------------------------------------------------------------------------------ one LinkedIn page
class ReviewPressesNothing(RunBase):
    def test_review_fills_the_first_step_and_presses_no_easy_apply_control(self):
        site = F.FakeLinkedIn(steps=list(STEPS))
        r = self.run_site(site, submit=False)
        self.assertEqual((r.status, r.note), ("FILLED", li.WAITING_NOTE))
        self.assertEqual(site.clicks, [EASY])
        self.assertEqual((site.step, site.submitted), (0, False))
        self.assertEqual(dict(site.filled)["first"], "Test")
        self.assertNotIn("yoe", dict(site.filled))
        self.assertEqual(self.kinds(), ["opened", "answers", "waiting"])
        self.assertIn(("alert", li.READY_ALERT), self.events)

    def test_the_person_finishes_it_and_jobwatch_reads_the_confirmation(self):
        site = F.FakeLinkedIn(steps=list(STEPS), human_submit=True)
        r = self.run_site(site, submit=False)
        self.assertEqual(r.status, "SUBMITTED")
        self.assertEqual(site.clicks, [EASY])               # every step and Submit were the person's
        self.assertNotIn("submitting", self.kinds())


class AutoMarkers(RunBase):
    def record(self, site):
        def on_record(kind, data):
            self.records.append((kind, data, list(site.clicks)))
        return on_record

    def test_the_marker_comes_before_every_easy_apply_control(self):
        site = F.FakeLinkedIn(steps=list(STEPS))
        r = self.run_site(site, on_record=self.record(site))
        self.assertEqual(r.status, "SUBMITTED")
        marks = [(d, clicks) for k, d, clicks in self.records if k == "submitting"]
        presses = ["Continue to next step", "Continue to next step", "Review your application", "Submit application"]
        self.assertEqual([clicks for _d, clicks in marks], [[EASY] + presses[:i] for i in range(4)])
        self.assertEqual([d["final"] for d, _c in marks], [False, False, False, True])
        self.assertEqual([d.get("note") for d, _c in marks], [generic.PRESSED_CONTROL_NOTE] * 3 + [None])
        self.assertEqual(site.clicks, [EASY] + presses)

    def test_a_refused_first_marker_presses_no_step(self):
        def on_record(kind, data):
            if kind == "submitting":
                raise linkedinlane.SubmitRefused("the daily limit was reached")
        site = F.FakeLinkedIn(steps=list(STEPS))
        r = self.run_site(site, on_record=on_record)
        self.assertEqual((r.status, r.note), ("NEEDS_HUMAN", li.STEP_MARKER_NOTE.format(button="Next")))
        self.assertNotIn("Continue to next step", site.clicks)
        self.assertEqual((site.step, site.submitted), (0, False))

    def test_a_question_after_steps_that_sent_no_request_sent_nothing(self):
        site = F.FakeLinkedIn(steps=[F.CONTACT, F.SKILL, F.REVIEW])
        r = self.run_site(site)
        self.assertEqual(r.status, "NEEDS_HUMAN")
        self.assertTrue(r.note.startswith("missing: How many years of work experience do you have with"), r.note)
        self.assertNotIn(generic.STEP_KEPT, r.note)
        self.assertEqual(self.kinds(), ["opened", "submitting", "answers", "nothing_sent"])
        self.assertTrue(site.discarded)

    def test_a_question_after_a_step_that_sent_a_request_keeps_the_step(self):
        site = F.FakeLinkedIn(steps=[F.CONTACT, F.SKILL, F.REVIEW], posts_on_next=True)
        r = self.run_site(site)
        self.assertEqual(r.status, "NEEDS_HUMAN")
        self.assertIn(generic.STEP_KEPT, r.note)
        self.assertEqual(self.kinds(), ["opened", "submitting", "answers"])

    def test_a_stop_or_an_error_after_a_step_may_have_sent(self):
        site = F.FakeLinkedIn(steps=list(STEPS))
        r = self.run_site(site, should_stop=lambda: "Continue to next step" in site.clicks)
        self.assertEqual((r.status, r.note), ("UNCONFIRMED", li.STEP_STOPPED_NOTE))

        def breaks(s):
            if s.step == 1:
                raise RuntimeError("Target page, context or browser has been closed")
        site = F.FakeLinkedIn(steps=list(STEPS), on_tick=breaks)
        r = self.run_site(site)
        self.assertEqual((r.status, r.note), ("UNCONFIRMED", li.STEP_STOPPED_NOTE))

# --------------------------------------------------------------------------------------------------------- the lane
class LaneProbe(LaneBase):
    def job_of(self, link="https://www.linkedin.com/jobs/view/software-engineer-at-acme-corp-1234567890/"):
        return self.add(link)["jobs"][0]["id"]

    def messages(self):
        return [e["message"] for e in self.store.recent_events(300)]

    def test_turning_linkedin_on_again_makes_the_next_one_a_probe_again(self):
        siteflows.probe_result(self.store, li.SOURCE, "UNCONFIRMED")
        li.save_settings(self.store, linkedin_apply="1")
        self.assertEqual(siteflows.probe_state(self.store, li.SOURCE), "due")       # off -> on
        siteflows.probe_result(self.store, li.SOURCE, "UNCONFIRMED")
        li.save_settings(self.store, linkedin_apply="1", linkedin_max_per_day="20")
        self.assertEqual(siteflows.probe_state(self.store, li.SOURCE), "handover")  # on -> on keeps it
        li.save_settings(self.store, linkedin_apply="0")
        li.save_settings(self.store, linkedin_apply="1")
        self.assertEqual(siteflows.probe_state(self.store, li.SOURCE), "due")
        siteflows.probe_result(self.store, li.SOURCE, "UNCONFIRMED")
        li.save_settings(self.store, linkedin_apply="0")
        sessions.accept(self.store, li.SOURCE)
        self.assertEqual(siteflows.probe_state(self.store, li.SOURCE), "due")

    def test_a_confirmed_first_application_passes_the_probe(self):
        self.on()
        self.use_site(lambda: F.FakeLinkedIn(steps=list(STEPS)))
        jid = self.job_of()
        self.wait()
        self.assertEqual(self.app(jid)[0], "SUBMITTED")
        self.assertEqual(siteflows.probe_state(self.store, li.SOURCE), "passed")
        self.assertIn("First automatic application on LinkedIn: check Last night", self.messages())

    def test_an_unconfirmed_first_application_hands_linkedin_over(self):
        self.on()
        pages = [{"title": "Software Engineer", "company": "Acme Corp", "location": "Bengaluru, India", "description": "Python."},
                 {"title": "Software Engineer", "company": "Globex", "location": "Bengaluru, India", "description": "Python."}]
        self.use_site(lambda: F.FakeLinkedIn(steps=list(STEPS), after_submit="none", job=pages.pop(0)))
        first = self.job_of()
        self.wait()
        self.assertEqual(self.app(first)[0], "UNCONFIRMED")
        self.assertEqual(siteflows.probe_state(self.store, li.SOURCE), "handover")
        self.assertIn(sessionlane.HANDOVER_EVENT.format(label="LinkedIn"), self.messages())
        second = self.job_of("https://www.linkedin.com/jobs/view/2234567890/")
        self.wait()
        status, note = self.app(second)
        # LinkedIn's own hand-over note (only turning LinkedIn applying off and on again resets it), then how the wait ended
        self.assertEqual(status, "FILLED")
        self.assertTrue(note.startswith(linkedinlane.HANDOVER_NOTE + ". "), note)
        self.assertNotIn("apply to one there yourself", note)
        site = self.sites_run[1]
        self.assertEqual((site.clicks, site.submitted), ([EASY], False))      # filled and handed over: nothing pressed

    def test_a_question_after_a_step_that_sent_nothing_takes_no_place_and_decides_no_probe(self):
        self.on()
        self.use_site(lambda: F.FakeLinkedIn(steps=[F.CONTACT, F.SKILL, F.REVIEW]))
        jid = self.job_of()
        self.wait()
        self.assertEqual(self.app(jid)[0], "NEEDS_HUMAN")
        hist = [(h["status"], h["note"]) for h in reversed(self.store.application_history(jid, 20))]
        self.assertIn(("ERROR", sessionlane.NOTHING_SENT_NOTE), hist)
        self.assertFalse(engine.submit_clicked(self.store, jid))
        self.assertEqual((siteflows.probe_state(self.store, li.SOURCE), counts.cap_count(self.store)), ("due", 0))

    def test_a_question_after_a_step_that_sent_a_request_is_possibly_sent(self):
        self.on()
        self.use_site(lambda: F.FakeLinkedIn(steps=[F.CONTACT, F.SKILL, F.REVIEW], posts_on_next=True))
        jid = self.job_of()
        self.wait()
        self.assertEqual(self.app(jid)[0], "NEEDS_HUMAN")
        self.assertTrue(engine.submit_clicked(self.store, jid))
        self.assertEqual(siteflows.probe_state(self.store, li.SOURCE), "handover")

    def test_a_later_marker_refused_decides_no_probe_and_says_why(self):
        self.on()

        def review_after_the_first_step(site):
            if site.step == 1:
                self.mode("review")
        self.use_site(lambda: F.FakeLinkedIn(steps=list(STEPS), on_tick=review_after_the_first_step))
        jid = self.job_of()
        self.wait()
        status, note = self.app(jid)
        self.assertEqual(status, "NEEDS_HUMAN")
        self.assertEqual(note, sessionlane.PRESSED_UNSENT_NOTE.format(label="LinkedIn", why=linkedinlane.UNSENT_WHY["mode"]))
        self.assertEqual(siteflows.probe_state(self.store, li.SOURCE), "due")
        self.assertNotIn("Review your application", self.sites_run[0].clicks)

    def test_a_hung_window_after_a_marker_hands_linkedin_over(self):
        self.on()
        self.lane.job_timeout_s, self.lane.grace_s = 0.1, 0.1
        release = threading.Event()
        self.addCleanup(release.set)

        def marks_then_hangs(job, answers, *, on_record, **kw):
            on_record("submitting", {"url": job["url"], "final": False, "note": generic.PRESSED_CONTROL_NOTE})
            release.wait(10)
            return li.Result("SUBMITTED", "late")
        self.lane.runner = marks_then_hangs
        jid = self.job_of()
        deadline = time.time() + 5
        while self.lane.status()["hold"] != linkedinlane.HANG_REASON and time.time() < deadline:
            time.sleep(0.01)
        self.assertEqual(self.app(jid)[0], "UNCONFIRMED")
        self.assertEqual(siteflows.probe_state(self.store, li.SOURCE), "handover")

    def test_a_job_you_start_yourself_in_review_mode_is_no_probe(self):
        self.on()
        self.mode("review")
        self.use_site(lambda: F.FakeLinkedIn(steps=list(STEPS), after_submit="none"))
        jid = self.job_of()
        self.wait()
        self.assertEqual(self.app(jid), ("FILLED", li.WAITING_NOTE))
        self.assertEqual(siteflows.probe_state(self.store, li.SOURCE), "due")


class SignedOutHold(LaneBase):
    def test_linkedin_jobs_wait_while_its_window_is_signed_out(self):
        self.on()
        self.use_site(lambda: F.FakeLinkedIn(steps=[F.REVIEW]))
        sessions.mark_signed_out(self.store, li.SOURCE)
        jid = self.add()["jobs"][0]["id"]
        deadline = time.time() + 5
        while self.lane.status()["hold"] != linkedinlane.SIGNED_OUT_REASON and time.time() < deadline:
            time.sleep(0.01)
        self.assertEqual(self.lane.status()["hold"], linkedinlane.SIGNED_OUT_REASON)
        self.assertEqual((self.app(jid)[0], self.sites_run), ("QUEUED", []))
        self.assertEqual(self.lane.sign_in(self.store), "")         # the owner may still open the sign-in window
        sessions.mark_signed_in(self.store, li.SOURCE)
        self.wait()
        self.assertEqual(self.app(jid)[0], "SUBMITTED")

    def test_a_signed_out_run_holds_the_next_job(self):
        self.on()
        self.use_site(lambda: F.FakeLinkedIn(landing="signed_out"))
        first = self.add()["jobs"][0]["id"]
        self.wait()
        self.assertEqual(self.app(first), ("NEEDS_HUMAN", li.SIGNED_OUT_NOTE))
        second = self.add("https://www.linkedin.com/jobs/view/2234567890/")["jobs"][0]["id"]
        deadline = time.time() + 5
        while self.lane.status()["hold"] != linkedinlane.SIGNED_OUT_REASON and time.time() < deadline:
            time.sleep(0.01)
        self.assertEqual((self.app(second)[0], len(self.sites_run)), ("QUEUED", 1))


if __name__ == "__main__":
    import unittest
    unittest.main()
