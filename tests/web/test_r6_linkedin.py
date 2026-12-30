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


if __name__ == "__main__":
    import unittest
    unittest.main()
