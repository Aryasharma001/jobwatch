"""Not interested: a job the user turns down leaves every queue, is never submitted, frees its slot at once and can be brought
back with Undo. Fake apply API, fictional companies, nothing is ever submitted anywhere."""
from __future__ import annotations

import re
import threading
import time

from jobwatch import applyqueue, engine

from tests.web.helpers import WebBase
from tests.web.test_applyqueue import COMPANIES, QueueBase, ago, apply_threads, wait_for


class StopAware:
    """run_apply stand-in that takes should_stop, waits at a gate like a form being filled, then either stops or submits."""

    def __init__(self, gate):
        self.gate, self.entered = gate, threading.Event()
        self.calls, self.stopped, self.submitted = [], [], []
        self.ignore_stop = False

    def __call__(self, job, answers, *, auto_submit, on_event=lambda lvl, msg: None, headless=False, unattended=False,
                 strict_captcha=False, should_stop=None):
        self.calls.append(job["id"])
        self.entered.set()
        self.gate.wait(10)
        stop = bool(should_stop and should_stop())
        self.stopped.append(stop)
        if stop and not self.ignore_stop:
            return "ERROR", "stopped: you are not interested in this job any more"
        self.submitted.append(job["id"])
        return "SUBMITTED", "auto-submitted"


class QueueTests(QueueBase):
    def reject(self, jid, cancel=True):
        self.assertTrue(self.store.reject_job(jid, "wrong_role"))
        return engine.APPLY.cancel(jid) if cancel else False

    def test_not_interested_queued_never_runs(self):
        self.store.set_setting("apply_workers", 1)
        blocker = self.strong(1, "Acme Corp", title="Backend Engineer Slow", posted=ago(0))
        cancelled = self.strong(2, "Globex", posted=ago(1))
        by_state_only = self.strong(3, "Initech", posted=ago(2))
        last = self.strong(4, "Example Labs", posted=ago(3))
        self.rec.hook = lambda job: (self.gate.wait(10) if "Slow" in job["title"] else None) and None
        for jid in (blocker, cancelled, by_state_only, last):
            self.assertTrue(self.auto(jid))
        self.assertTrue(wait_for(lambda: self.rec.active == 1))
        self.assertEqual(engine.APPLY.pending(), 4)
        self.assertTrue(self.reject(cancelled))                              # dropped from the waiting list on the spot
        self.assertEqual(engine.APPLY.pending(), 3)
        self.assertNotIn(cancelled, engine.APPLY.live_ids())
        self.reject(by_state_only, cancel=False)                              # marked in the store only: the worker still skips it
        self.gate.set()
        self.assertTrue(engine.APPLY.wait_idle(10))
        self.assertEqual(self.rec.order(), [blocker, last])
        self.assertEqual((self.status_of(cancelled), self.status_of(by_state_only)), ("NOT_INTERESTED", "NOT_INTERESTED"))
        self.assertEqual(engine.APPLY.pending(), 0)
        self.assertEqual(engine.APPLY.auto_pending(), 0)
        self.assertEqual(engine.APPLY.lane_load("unattended"), 0)
        self.assertTrue(any("not interested" in e["message"] for e in self.store.recent_events(20)))

    def test_cancel_releases_the_vendor_slot_of_a_waiting_job(self):
        self.store.set_setting("apply_workers", 1)
        blocker = self.strong(1, "Acme Corp", title="Backend Engineer Slow")
        self.rec.hook = lambda job: (self.gate.wait(10) if "Slow" in job["title"] else None) and None
        self.auto(blocker)
        self.assertTrue(wait_for(lambda: self.rec.active == 1))
        waiting = [self.strong(i, co) for i, co in enumerate(COMPANIES[1:4], 2)]
        for jid in waiting:
            self.auto(jid)
        before = engine.APPLY.lane_load("unattended")
        self.reject(waiting[1])
        self.assertEqual(engine.APPLY.lane_load("unattended"), before - 1)
        self.assertEqual(engine.APPLY.status()["lanes"]["unattended"]["queued"], 2)
        self.assertFalse(engine.APPLY.cancel(waiting[1]))                     # nothing left to cancel
        self.gate.set()
        self.assertTrue(engine.APPLY.wait_idle(10))
        self.assertEqual(sorted(self.rec.order()), sorted([blocker, waiting[0], waiting[2]]))

    def test_not_interested_running_blocks_submit(self):
        run = self.apply.run_apply = StopAware(self.gate)
        jid = self.strong(1, "Acme Corp")
        self.assertTrue(self.auto(jid))
        self.assertTrue(run.entered.wait(8))
        self.assertTrue(self.reject(jid))                                     # the stop Event of the running job is set
        self.gate.set()
        self.assertTrue(engine.APPLY.wait_idle(10))
        self.assertEqual((run.stopped, run.submitted), ([True], []))
        self.assertEqual(self.status_of(jid), "NOT_INTERESTED")
        self.assertEqual([h["status"] for h in self.store.application_history(jid)], ["NOT_INTERESTED", "QUEUED"])

    def test_not_interested_running_in_the_visible_lane_blocks_submit(self):
        run = self.apply.run_apply = StopAware(self.gate)
        jid = self.strong(1, "Acme Corp")
        self.assertTrue(engine.APPLY.submit(self.store, jid, auto_submit=True, origin="ui"))
        self.assertTrue(run.entered.wait(8))
        self.assertTrue(self.reject(jid))
        self.gate.set()
        self.assertTrue(engine.APPLY.wait_idle(10))
        self.assertEqual((run.stopped, run.submitted), ([True], []))
        self.assertEqual(self.status_of(jid), "NOT_INTERESTED")

    def test_should_stop_follows_the_store_when_nobody_cancelled(self):
        run = self.apply.run_apply = StopAware(self.gate)
        jid = self.strong(1, "Acme Corp")
        self.auto(jid)
        self.assertTrue(run.entered.wait(8))
        self.reject(jid, cancel=False)
        time.sleep(applyqueue.STATE_POLL_S + 0.1)                              # the poll is throttled
        self.gate.set()
        self.assertTrue(engine.APPLY.wait_idle(10))
        self.assertEqual((run.stopped, run.submitted), ([True], []))

    def test_a_runner_that_ignores_the_stop_still_records_nothing_but_a_real_submit(self):
        run = self.apply.run_apply = StopAware(self.gate)
        run.ignore_stop = True
        stuck = self.strong(1, "Acme Corp")
        self.auto(stuck)
        self.assertTrue(run.entered.wait(8))
        self.reject(stuck)
        self.gate.set()
        self.assertTrue(engine.APPLY.wait_idle(10))
        self.assertEqual(run.submitted, [stuck])                              # it had clicked Submit: the real outcome is kept
        self.assertEqual(self.status_of(stuck), "SUBMITTED")

    def test_slot_refilled_after_reject(self):
        self.store.set_setting("apply_workers", 1)
        hung = self.strong(1, "Acme Corp", title="Backend Engineer Hung", posted=ago(0))
        nxt = self.strong(2, "Globex", posted=ago(1))
        self.rec.hook = lambda job: (self.gate.wait(10) if "Hung" in job["title"] else None) and None
        self.auto(hung)
        self.auto(nxt)
        self.assertTrue(wait_for(lambda: self.rec.active == 1))
        self.reject(hung)                                                     # its runner never looks at the stop: the thread is left behind
        self.assertTrue(wait_for(lambda: self.status_of(nxt) == "SUBMITTED"))
        self.assertEqual(self.status_of(hung), "NOT_INTERESTED")
        self.assertFalse(self.auto(hung))                                     # dismissed: never again, and its thread is still busy
        self.gate.set()
        self.assertTrue(wait_for(lambda: engine.APPLY.pending() == 0))
        self.assertTrue(wait_for(lambda: not apply_threads()))

    def test_submit_refused_for_dismissed(self):
        jid = self.strong(1, "Acme Corp")
        self.store.reject_job(jid)
        self.assertFalse(engine.APPLY.submit(self.store, jid, auto_submit=True, origin="auto"))
        self.assertFalse(engine.APPLY.submit(self.store, jid, origin="ui"))
        self.assertEqual((self.rec.order(), self.status_of(jid), engine.APPLY.pending()), ([], "", 0))

    def test_waiting_assist_job_is_dropped_and_never_opens_a_browser(self):
        run = self.apply.run_apply = StopAware(self.gate)
        first, second = self.strong(1, "Acme Corp"), self.strong(2, "Globex")
        self.assertTrue(engine.APPLY.submit(self.store, first, origin="ui"))
        self.assertTrue(run.entered.wait(8))
        self.assertTrue(engine.APPLY.submit(self.store, second, origin="ui"))
        self.assertEqual(engine.APPLY.lane_load("assist"), 2)
        self.assertTrue(self.reject(second))
        self.assertEqual(engine.APPLY.lane_load("assist"), 1)
        self.gate.set()
        self.assertTrue(engine.APPLY.wait_idle(10))
        self.assertEqual(run.calls, [first])
        self.assertEqual(self.status_of(second), "NOT_INTERESTED")


class SuppressedCompanyTests(QueueBase):
    def test_dismissed_job_counts_as_the_same_opening_applied_elsewhere(self):
        p = self.auto_profile()
        engine.save_profile(p)
        gone = self.strong(1, "Acme Corp", source="greenhouse")
        twin = self.strong(2, "Acme Corp", source="ashby")
        self.store.reject_job(gone)
        self.assertEqual(engine._Pacer(self.store).why_not(self.store.get_job(twin)), "duplicate")
        self.assertEqual(engine.kick_auto_apply(self.store, p, wait=None)["queued"], 0)


class RouteTests(QueueBase, WebBase):
    def setUp(self):
        super().setUp()
        self.p = self.auto_profile()
        engine.save_profile(self.p)

    def not_interested(self, jid, **fields):
        return self.post(f"/job/{jid}/not-interested", dict({"next": "/"}, **fields))

    def test_csrf_is_required_and_a_get_cannot_change_anything(self):
        jid = self.strong(1, "Acme Corp")
        for path in (f"/job/{jid}/not-interested", f"/job/{jid}/not-interested/undo"):
            self.assertEqual(self.post(path, {}, token=False)[0], 403, path)
            self.assertEqual(self.post(path, {}, token="wrong")[0], 403, path)
        self.assertEqual(self.get(f"/job/{jid}/not-interested")[0], 404)
        self.assertEqual(self.store.get_job(jid)["state"], "new")

    def test_next_is_sanitised(self):
        jid = self.strong(1, "Acme Corp")
        s, h, _ = self.not_interested(jid, next="//evil.example/x")
        self.assertEqual((s, h["Location"]), (303, "/"))
        s, h, _ = self.post(f"/job/{jid}/not-interested/undo", {"next": "https://evil.example/"})
        self.assertEqual((s, h["Location"]), (303, "/"))
        self.assertEqual(self.not_interested(jid, next="/?family=backend")[1]["Location"], "/?family=backend")

    def test_unknown_job_is_a_404(self):
        self.assertEqual(self.not_interested(999)[0], 404)
        self.assertEqual(self.post("/job/999/not-interested/undo", {})[0], 404)

    def test_reason_is_stored_and_unknown_reasons_are_dropped(self):
        a, b = self.strong(1, "Acme Corp"), self.strong(2, "Globex")
        self.not_interested(a, reason="wrong_location")
        self.not_interested(b, reason="<script>")
        self.assertEqual(self.store._conn.execute("SELECT dismiss_reason FROM jobs WHERE id=?", (a,)).fetchone()[0], "wrong_location")
        self.assertEqual(self.store._conn.execute("SELECT dismiss_reason FROM jobs WHERE id=?", (b,)).fetchone()[0], "")

    def test_legacy_dismissed_route_is_an_alias(self):
        jid = self.strong(1, "Acme Corp")
        s, h, _ = self.post(f"/job/{jid}/dismissed", {"next": "/"})
        self.assertEqual((s, h["Location"]), (303, "/"))
        self.assertEqual(self.store.get_job(jid)["state"], "dismissed")
        self.assertIn("Not interested: Backend Engineer", self.get("/")[2])

    def test_the_flash_carries_an_undo_form_and_undo_restores_the_job(self):
        jid = self.strong(1, "Acme Corp")
        self.store.set_job_state(jid, "saved")
        self.not_interested(jid)
        body = self.get("/")[2]
        m = re.search(r'<div class="flash__undo"><form method="post" action="/job/%d/not-interested/undo"[^>]*>(.*?)</form>' % jid, body, re.S)
        self.assertIsNotNone(m, "the no-JS banner carries the Undo form")
        self.assertIn('name="csrf"', m.group(1))
        self.assertIn('name="next" value="/"', m.group(1))
        self.assertNotIn("unsuppress", m.group(1))
        self.assertEqual(self.store.get_job(jid)["state"], "dismissed")
        s, h, _ = self.post(f"/job/{jid}/not-interested/undo", {"next": "/"})
        self.assertEqual((s, h["Location"]), (303, "/"))
        self.assertEqual(self.store.get_job(jid)["state"], "saved")           # exactly the state it had
        after = self.get("/")[2]
        self.assertIn("Restored.", after)
        self.assertNotIn("flash__undo", after)

    def test_seen_and_saved_bring_a_dismissed_job_back(self):
        jid = self.strong(1, "Acme Corp")
        self.not_interested(jid)
        self.post(f"/job/{jid}/seen", {})
        self.assertEqual(self.store.get_job(jid)["state"], "seen")

    def test_company_button_hides_the_company_and_undo_lifts_only_its_own_suppression(self):
        a = self.strong(1, "Acme Corp", posted=ago(0))
        b = self.strong(2, "Acme Corp", title="Backend Developer", posted=ago(1))
        d = self.strong(4, "Globex", posted=ago(3))
        self.not_interested(a, company="1", reason="company")
        self.assertEqual(self.store.suppressed_companies(), ["acme corp"])
        self.assertEqual([self.store.get_job(i)["state"] for i in (a, b, d)], ["dismissed", "new", "new"])
        body = self.get("/")[2]
        self.assertIn("Not interested in Acme Corp. You can let it back in under Settings, Companies you skip.", body)
        self.assertIn('name="unsuppress" value="acme corp"', body)
        self.post(f"/job/{a}/not-interested/undo", {"next": "/", "unsuppress": "acme corp"})
        self.assertEqual(self.store.suppressed_companies(), [])
        self.assertEqual((self.store.get_job(a)["state"], self.store.get_job(b)["state"]), ("new", "new"))
        self.not_interested(d)                                                 # a plain click never touches the list
        self.post(f"/job/{d}/not-interested/undo", {"next": "/"})
        self.assertEqual(self.store.suppressed_companies(), [])

    def test_a_second_company_click_does_not_offer_to_lift_a_suppression_it_did_not_add(self):
        a, b = self.strong(1, "Acme Corp"), self.strong(2, "Acme Corp", title="Backend Developer")
        self.not_interested(a, company="1")
        self.not_interested(b, company="1")
        body = self.get("/")[2]
        self.assertNotIn("unsuppress", body)
        self.assertEqual(self.store.suppressed_companies(), ["acme corp"])

    def test_settings_lists_skipped_companies_and_remove_works(self):
        a = self.strong(1, "Acme Corp")
        self.not_interested(a, company="1")
        body = self.get("/settings")[2]
        self.assertIn('id="skipped"', body)
        self.assertIn("Acme Corp", body.split('id="skipped"', 1)[1].split("</section>", 1)[0])
        self.assertIn('action="/settings/suppressed/remove"', body)
        self.assertEqual(self.post("/settings/suppressed/remove", {"company": "acme corp"}, token=False)[0], 403)
        s, h, _ = self.post("/settings/suppressed/remove", {"company": "acme corp"})
        self.assertEqual((s, h["Location"]), (303, "/settings#skipped"))
        self.assertEqual(self.store.suppressed_companies(), [])
        self.assertIn("No company is skipped", self.get("/settings")[2])


class PageTests(QueueBase, WebBase):
    def setUp(self):
        super().setUp()
        self.ids = {}
        for i, co in enumerate(("Acme Corp", "Globex", "Initech"), 1):
            self.ids[co] = self.strong(i, co, title="Backend Engineer %d" % i)

    def test_company_button_carries_a_confirmation_on_the_job_page_and_rows(self):
        jid = self.ids["Acme Corp"]
        for path in (f"/job/{jid}", "/"):
            body = self.get(path)[2]
            self.assertRegex(body, r'name="company" value="1"[^>]*>(?:(?!</form>).)*'
                                   r'data-confirm="Not interested in any job at Acme Corp\?',
                             msg=path)

    def test_rows_name_their_job_and_d_turns_one_down(self):
        body = self.get("/")[2]
        self.assertIn("Not interested: Backend Engineer 1, Acme Corp", body)
        self.assertIn("Not interested: Backend Engineer 2, Globex", body)
        names = re.findall(r'<span class="visually-hidden">(Not interested: [^<]*)</span>', body)
        self.assertEqual(len(names), len(set(names)))
        self.assertIn('data-key-action="dismiss"', body)
        self.assertNotIn("Dismiss", body)

    def test_the_not_interested_view_lists_the_row_with_a_restore(self):
        jid = self.ids["Acme Corp"]
        self.post(f"/job/{jid}/not-interested", {"next": "/"})
        self.assertNotIn(f'data-href="/job/{jid}"', self.get("/")[2])
        listed = self.get("/?view=dismissed")[2]
        self.assertIn(f'action="/job/{jid}/not-interested/undo"', listed)
        self.assertIn("Restore", listed)
        self.post(f"/job/{jid}/not-interested/undo", {"next": "/"})
        self.assertIn(f'data-href="/job/{jid}"', self.get("/")[2])

    def test_the_detail_page_offers_the_menu_then_restore(self):
        jid = self.ids["Initech"]
        self.assertIn(f'action="/job/{jid}/not-interested"', self.get(f"/job/{jid}")[2])
        self.post(f"/job/{jid}/not-interested", {"next": f"/job/{jid}"})
        body = self.get(f"/job/{jid}")[2]
        self.assertIn(f'action="/job/{jid}/not-interested/undo"', body)
        self.assertNotIn("Assisted apply", body)
        self.assertIn("Not interested</span>", body)

    def test_jobs_view_chip_and_shortcut_help_say_not_interested(self):
        body = self.get("/")[2]
        self.assertIn("Not interested", body)
        self.assertNotIn("Dismiss", body)
        self.assertNotIn("Dismissed", body)
