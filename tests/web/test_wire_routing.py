"""Where automatic jobs run once the extension is paired (the pool first when this computer has a browser), the applying hours in
the extension lane and the LinkedIn lane, and the extension's plan failing closed when the profile cannot be read. Fake apply API,
fake clock, fake LinkedIn runner; no browser, no network, nothing is submitted anywhere. Fictional companies only."""
from __future__ import annotations

import threading
from datetime import datetime
from types import SimpleNamespace
from unittest import mock

from jobwatch import engine, linkedinlane, paths
from jobwatch.ext import guard, health, queue as ext_queue
from jobwatch.models import Profile
from jobwatch.web.routes import ext as ext_routes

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

    def test_with_a_browser_auto_jobs_go_to_the_pool_and_run_in_parallel(self):
        self.store.set_setting("apply_workers", 3)
        ids = [self.strong(i, co) for i, co in enumerate(("Acme Corp", "Globex", "Initech"), start=1)]
        self.assertEqual([engine.ext_route(self.store, {"id": j}) for j in ids], ["", "", ""])
        barrier = threading.Barrier(3, timeout=5)
        self.rec.hook = lambda job: (barrier.wait(), None)[1]
        self.assertEqual(engine.kick_auto_apply(self.store, wait=None)["queued"], 3)
        self.assertTrue(engine.APPLY.wait_idle(10))
        self.assertEqual((ext_queue.list(self.store), sorted(self.rec.order())), ([], sorted(ids)))
        self.assertEqual(self.rec.max_active, 3, "three at once, not one after the other")

    def test_without_a_browser_the_extension_still_takes_them(self):
        jid = self.strong(1, "Acme Corp")
        with mock.patch.object(engine, "browser_missing", return_value=True):
            self.assertEqual(engine.ext_route(self.store, {"id": jid}), "ext")
            self.assertEqual(engine._send(self.store, self.store.get_job(jid), "auto"), "queued")
        self.assertEqual(ext_queue.list(self.store), [jid])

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

    def test_jobs_routed_before_are_taken_back_after_the_start_grace(self):
        jid = self.strong(1, "Acme Corp")
        self.store.set_application(jid, "QUEUED", engine.EXT_QUEUED_NOTE)
        ext_queue.add(self.store, jid)
        engine.ext_startup(self.store)
        self.assertEqual(ext_queue.list(self.store), [jid], "it may be in the extension's hands just after a restart")
        with mock.patch.object(engine, "clock", lambda: engine.time.time() + health.GRACE_S + 5):
            pair_store(self.store, seen_ago=10)
            self.assertEqual(engine.reroute_ext_jobs(self.store), [jid])
        self.assertTrue(engine.APPLY.wait_idle(10))
        self.assertEqual((ext_queue.list(self.store), self.rec.order(), self.status_of(jid)), ([], [jid], "SUBMITTED"))

    def test_a_job_you_sent_yourself_stays_with_the_extension(self):
        jid = self.strong(1, "Acme Corp")
        ext_queue.add(self.store, jid)              # Send to extension on the job page: no QUEUED row
        self.assertEqual(engine.reroute_ext_jobs(self.store), [])
        self.assertEqual(ext_queue.list(self.store), [jid])


class ExtensionLaneHours(PlanBase):
    """Review F11: jobs jobwatch routed to the extension wait outside Auto mode's applying hours; yours never do."""

    def setUp(self):
        super().setUp()
        hours(self.store, 22, 7)
        self.now = at(12)
        p = mock.patch.object(engine, "clock", lambda: self.now)
        p.start()
        self.addCleanup(p.stop)
        ext_routes._window_told["on"] = False
        self.app_ns = SimpleNamespace(store=self.store)
        self.state = guard.state_for(self.app_ns)

    def routed(self, src):
        jid = self.jobs[src]
        self.store.set_application(jid, "QUEUED", engine.EXT_QUEUED_NOTE)
        ext_queue.add(self.store, jid)
        return jid

    def offered(self):
        job = ext_routes._offer(self.app_ns, self.state)
        return job and job["id"]

    def test_a_routed_job_waits_and_the_wait_is_logged_once(self):
        self.routed("ashby")
        self.assertIsNone(self.offered())
        self.assertIsNone(self.offered())
        text = ext_routes.WINDOW_LOG + engine.apply_window_text(self.store)
        self.assertEqual([e["message"] for e in self.store.recent_events(50) if e["message"] == text], [text])
        self.now = at(23)
        self.assertEqual(self.offered(), self.jobs["ashby"])

    def test_a_job_you_sent_and_a_fill_only_job_are_offered(self):
        self.routed("ashby")
        ext_queue.add(self.store, self.jobs["lever"])
        self.assertEqual(self.offered(), self.jobs["lever"])
        ext_queue.remove(self.store, self.jobs["lever"])
        ext_queue.add(self.store, self.jobs["greenhouse"], fill_only=True)
        self.store.set_application(self.jobs["greenhouse"], "NEEDS_HUMAN", "missing: Why us? [question]")
        self.assertEqual(self.offered(), self.jobs["greenhouse"])

    def test_review_mode_is_not_held(self):
        self.set_mode("review")
        self.routed("ashby")
        self.assertEqual(self.offered(), self.jobs["ashby"])


class ExtensionPlanFailsClosed(PlanBase):
    def routed(self, src):
        jid = self.jobs[src]
        self.store.set_application(jid, "QUEUED", engine.EXT_QUEUED_NOTE)
        ext_queue.add(self.store, jid)
        return jid

    def test_a_routed_job_is_not_submitted_when_the_profile_cannot_be_read(self):
        self.routed("ashby")
        self.assertTrue(self.plan("ashby")["submit_allowed"])
        paths.profile_path().write_text("{not json", encoding="utf-8")
        b = self.plan("ashby")
        self.assertFalse(b["submit_allowed"])
        self.assertIn(ext_routes.PROFILE_REASON, b["reason"])

    def test_a_job_you_sent_yourself_still_gets_its_plan(self):
        paths.profile_path().write_text("{not json", encoding="utf-8")
        b = self.plan("ashby")
        self.assertNotIn(ext_routes.PROFILE_REASON, b["reason"])
        self.assertTrue(b["fills"])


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
