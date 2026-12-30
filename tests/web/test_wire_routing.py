"""Where automatic jobs run once the extension is paired (the pool first when this computer has a browser), the applying hours in
the LinkedIn lane, and the extension's plan for a job you pressed Assisted apply on when the profile cannot be read. Fake apply
API, fake clock, fake LinkedIn runner; no browser, no network, nothing is submitted anywhere. Fictional companies only."""
from __future__ import annotations

from datetime import datetime
from unittest import mock

from jobwatch import engine, linkedinlane, paths
from jobwatch.ext import queue as ext_queue
from jobwatch.models import Profile

from tests.ext.test_plan import PlanBase
from tests.ext.test_routing import pair_store
from tests.web.test_applyqueue import QueueBase, wait_for
from tests.web.test_linkedin_lane import LaneBase


def at(hour):
    return datetime.now().replace(hour=hour, minute=0, second=0, microsecond=0).timestamp()


def hours(store, start, end):
    store.set_setting("apply_hours_start", start)
    store.set_setting("apply_hours_end", end)


class PoolBeforeExtension(QueueBase):
    """Product review P1-1: a paired, heard extension used to take every automatic job, one at a time."""

    def setUp(self):
        super().setUp()
        engine.save_profile(self.auto_profile(cap=50))
        pair_store(self.store, seen_ago=10)
        # these tests predate the Greenhouse-first rule (engine._ext_first): its own test turns it back on
        for p in (mock.patch.object(engine, "setup_checklist", return_value=[]),
                  mock.patch.object(engine, "EXT_FIRST_SOURCES", ())):
            p.start()
            self.addCleanup(p.stop)


    def test_a_site_the_pool_cannot_fill_goes_to_the_extension(self):
        jid = self.strong(1, "Acme Corp")
        self.apply.preflight = lambda job, plan=None: ("alert", "apply yourself") if job["id"] == jid else ("auto", "")
        self.assertEqual(engine.ext_route(self.store, {"id": jid}), "ext")
        other = self.strong(2, "Globex")
        self.assertEqual(engine.ext_route(self.store, {"id": other}), "")

    def test_greenhouse_goes_to_the_owners_browser_when_the_extension_is_heard(self):
        """Greenhouse scores each Submit with reCAPTCHA; the owner's own browser meets its emailed code less often."""
        gh = self.strong(1, "Acme Corp")
        self.assertEqual(engine.ext_route(self.store, {"id": gh}), "", "with the rule off: the pool")
        with mock.patch.object(engine, "EXT_FIRST_SOURCES", ("greenhouse",)):
            self.assertEqual(engine.ext_route(self.store, {"id": gh}), "ext")

    def test_review_mode_still_fills_in_your_own_browser(self):
        engine.save_profile(self.auto_profile(cap=50, mode="review"))
        jid = self.strong(1, "Acme Corp")
        self.assertEqual(engine.ext_route(self.store, {"id": jid}), "ext")


    def test_a_job_you_sent_yourself_stays_with_the_extension(self):
        jid = self.strong(1, "Acme Corp")
        ext_queue.add(self.store, jid)              # Send to extension on the job page: no QUEUED row
        self.assertEqual(engine.reroute_ext_jobs(self.store), [])
        self.assertEqual(ext_queue.list(self.store), [jid])


class ExtensionPlanWithoutAProfile(PlanBase):
    def test_a_job_you_pressed_assisted_apply_on_still_gets_its_plan_when_the_profile_cannot_be_read(self):
        paths.profile_path().write_text("{not json", encoding="utf-8")
        b = self.plan("ashby")
        self.assertTrue(b["fills"])
        self.assertFalse(b["submit_allowed"])


class LinkedInLaneHours(LaneBase):
    """Review F11: automatic LinkedIn jobs wait outside the applying hours in Auto mode; a job you start yourself does not."""

    def setUp(self):
        super().setUp()
        self.on()
        hours(self.store, 22, 7)
        self.now = at(12)
        p = mock.patch.object(engine, "clock", lambda: self.now)
        p.start()
        self.addCleanup(p.stop)
        self.ran = []
        self.lane.runner = lambda job, answers, **kw: (self.ran.append(job["id"]), ("SUBMITTED", "submitted with LinkedIn Easy Apply"))[1]

    def test_an_automatic_job_waits_with_the_window_text_and_yours_goes_ahead(self):
        auto_job, mine = self.linkedin_job(1234567890), self.linkedin_job(1234567891)
        with mock.patch.object(self.lane, "_do", side_effect=lambda store, jid, *a: (self.ran.append(jid), False)[1]):
            self.assertTrue(self.lane.submit(self.store, auto_job, auto_submit=True, origin="auto"))
            self.assertTrue(wait_for(lambda: self.lane.status()["hold"] == engine.apply_window_text(self.store)))
            self.assertEqual(self.ran, [])
            self.assertTrue(self.lane.submit(self.store, mine, auto_submit=True, origin="ui"))
            self.assertTrue(wait_for(lambda: self.ran == [mine]))
            self.assertEqual(self.app(auto_job)[0], "QUEUED")
            self.now = at(23)
            self.assertTrue(wait_for(lambda: self.ran == [mine, auto_job]))

    def test_practice_mode_holds_automatic_linkedin_jobs(self):
        self.now = at(23)
        self.store.set_setting("rehearsal", 1)
        jid = self.linkedin_job(1234567890)
        with mock.patch.object(self.lane, "_do", side_effect=lambda store, j, *a: (self.ran.append(j), False)[1]):
            self.assertTrue(self.lane.submit(self.store, jid, auto_submit=True, origin="auto"))
            self.assertTrue(wait_for(lambda: self.lane.status()["hold"] == linkedinlane.PRACTICE_REASON))
            self.assertEqual(self.ran, [])
            self.store.set_setting("rehearsal", 0)
            self.assertTrue(wait_for(lambda: self.ran == [jid]))

    def test_review_mode_and_open_hours_are_not_held(self):
        self.mode("review")
        self.assertEqual(linkedinlane.auto_hold(self.store), "")
        self.mode("auto")
        self.now = at(23)
        self.assertEqual(linkedinlane.auto_hold(self.store), "")

    def test_a_profile_that_cannot_be_read_holds_them(self):
        self.now = at(23)
        paths.profile_path().write_text("{not json", encoding="utf-8")
        self.assertEqual(linkedinlane.auto_hold(self.store), engine.PROFILE_UNREADABLE_TEXT)
        self.assertEqual(Profile().max_apply_per_day, engine.load_profile().max_apply_per_day)
