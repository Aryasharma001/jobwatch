"""LinkedIn lane: a job Auto mode queued keeps its hold (applying hours, practice) while the mode is Auto, and when the mode is
switched to Review (or Off) it is released with Submit off: filled for the person, never sent outside the hours or in practice.
Fake runner; no browser, no network."""
from __future__ import annotations

import threading
from datetime import datetime

from jobwatch import engine, linkedinlane
from jobwatch.apply import linkedin as li

from tests.web.test_linkedin_lane import LaneBase


class AutoJobsAfterAModeSwitch(LaneBase):
    def setUp(self):
        super().setUp()
        self.on()
        self.calls = []
        self.ran = threading.Event()

        def runner(job, answers, submit=False, **kw):
            self.calls.append(bool(submit))
            self.ran.set()
            return li.Result("NEEDS_HUMAN", "filled for you to check")
        self.lane.runner = runner

    def pacing(self, closed, practice):
        h = datetime.now().hour
        hours = {"apply_hours_start": (h + 2) % 24, "apply_hours_end": (h + 3) % 24} if closed else \
            {"apply_hours_start": 0, "apply_hours_end": 0}
        engine.save_pacing(self.store, engine.load_profile(), rehearsal=1 if practice else 0, **hours)

    def queue_auto(self):
        jid = self.linkedin_job(1)
        self.assertTrue(self.lane.submit(self.store, jid, auto_submit=True, origin="auto"))
        return jid

    def test_switching_to_review_releases_the_held_job_with_submit_off(self):
        self.pacing(closed=True, practice=True)
        self.queue_auto()
        self.assertFalse(self.ran.wait(0.4))                 # held: outside the applying hours, practice on
        self.assertTrue(linkedinlane.auto_hold(self.store))
        self.mode("review")
        self.assertTrue(self.ran.wait(5))
        self.wait()
        self.assertEqual(self.calls, [False])

    def test_off_mode_or_practice_never_submits_a_released_auto_job(self):
        for mode, practice in (("review", False), ("off", False), ("review", True)):
            with self.subTest(mode=mode, practice=practice):
                self.calls.clear()
                self.ran.clear()
                self.pacing(closed=False, practice=practice)
                self.mode(mode)
                jid = self.linkedin_job(10 + len(mode) + int(practice))
                self.assertTrue(self.lane.submit(self.store, jid, auto_submit=True, origin="auto"))
                self.assertTrue(self.ran.wait(5))
                self.wait()
                self.assertEqual(self.calls, [False])

    def test_auto_mode_in_the_open_window_without_practice_still_submits(self):
        self.pacing(closed=False, practice=False)
        self.queue_auto()
        self.assertTrue(self.ran.wait(5))
        self.wait()
        self.assertEqual(self.calls, [True])
