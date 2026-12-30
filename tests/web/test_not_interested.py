"""Not interested: a job the user turns down leaves every queue, is never submitted, frees its slot at once and can be brought
back with Undo. Fake apply API, fictional companies, nothing is ever submitted anywhere."""
from __future__ import annotations

import re
import threading
import time
from unittest import mock

from jobwatch import applyqueue, engine
from jobwatch.ext import queue as ext_queue
from jobwatch.queuesets import queue_sets
from jobwatch.web.routes import _shared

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
    def test_suppressed_company_not_queued(self):
        p = self.auto_profile()
        engine.save_profile(p)
        skipped = self.strong(1, "Acme Corp", posted=ago(0))
        other = self.strong(2, "Globex", posted=ago(1))
        self.store.suppress_company("ACME  corp.")
        self.assertEqual(engine.kick_auto_apply(self.store, p, wait=None)["queued"], 1)
        self.assertTrue(engine.APPLY.wait_idle(10))
        self.assertEqual(self.rec.order(), [other])
        self.assertEqual(self.status_of(skipped), "")
        self.assertEqual(engine._Pacer(self.store).why_not(self.store.get_job(skipped)), "suppressed")
        self.assertNotEqual(engine._Pacer(self.store).why_not(self.store.get_job(other)), "suppressed")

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
        return self.post(f"/job/{jid}/not-interested", dict({"next": "/jobs"}, **fields))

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
        self.assertEqual(self.not_interested(jid, next="/applications?status=QUEUED")[1]["Location"], "/applications?status=QUEUED")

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
        s, h, _ = self.post(f"/job/{jid}/dismissed", {"next": "/jobs"})
        self.assertEqual((s, h["Location"]), (303, "/jobs"))
        self.assertEqual(self.store.get_job(jid)["state"], "dismissed")
        self.assertIn("Not interested: Backend Engineer", self.get("/jobs")[2])

    def test_sequence_is_reject_then_extension_then_cancel_then_refill(self):
        jid = self.strong(1, "Acme Corp")
        calls = []
        real_reject = self.store.reject_job
        with mock.patch.object(self.store, "reject_job", side_effect=lambda *a: (calls.append("reject"), real_reject(*a))[1]), \
             mock.patch.object(ext_queue, "remove", side_effect=lambda *a: calls.append("ext")), \
             mock.patch.object(engine.APPLY, "cancel", side_effect=lambda *a: calls.append("cancel")), \
             mock.patch.object(engine.APPLY, "request_refill", side_effect=lambda *a: calls.append("refill")):
            self.not_interested(jid)
        self.assertEqual(calls, ["reject", "ext", "cancel", "refill"])

    def test_the_flash_carries_an_undo_form_and_undo_restores_the_job(self):
        jid = self.strong(1, "Acme Corp")
        self.store.set_job_state(jid, "saved")
        self.not_interested(jid)
        body = self.get("/jobs")[2]
        m = re.search(r'<div class="flash__undo"><form method="post" action="/job/%d/not-interested/undo"[^>]*>(.*?)</form>' % jid, body, re.S)
        self.assertIsNotNone(m, "the no-JS banner carries the Undo form")
        self.assertIn('name="csrf"', m.group(1))
        self.assertIn('name="next" value="/jobs"', m.group(1))
        self.assertNotIn("unsuppress", m.group(1))
        self.assertEqual(self.store.get_job(jid)["state"], "dismissed")
        s, h, _ = self.post(f"/job/{jid}/not-interested/undo", {"next": "/jobs"})
        self.assertEqual((s, h["Location"]), (303, "/jobs"))
        self.assertEqual(self.store.get_job(jid)["state"], "saved")           # exactly the state it had
        after = self.get("/jobs")[2]
        self.assertIn("Restored.", after)
        self.assertNotIn("flash__undo", after)

    def test_undo_restores_only_that_job_and_its_queue_row(self):
        a, b = self.strong(1, "Acme Corp"), self.strong(2, "Globex")
        for jid in (a, b):
            self.store.set_application(jid, "NEEDS_HUMAN", "missing: Salary [question]")
        self.not_interested(a)
        self.not_interested(b)
        sets = queue_sets(self.store)
        self.assertEqual((sets.needs_you_ids, sets.chips["NOT_INTERESTED"]), ((), 2))
        self.post(f"/job/{a}/not-interested/undo", {"next": "/needs-you"})
        sets = queue_sets(self.store)
        self.assertEqual(sets.needs_you_ids, (a,))
        self.assertEqual((self.store.get_job(a)["state"], self.store.get_job(b)["state"]), ("new", "dismissed"))
        self.assertEqual(self.status_of(a), "NEEDS_HUMAN")

    def test_badge_and_chips_drop_and_the_chip_equals_its_list(self):
        ids = [self.strong(i, co) for i, co in enumerate(COMPANIES[:3], 1)]
        for jid in ids:
            self.store.set_application(jid, "NEEDS_HUMAN", "missing: Salary [question]")
        self.assertEqual(self.app.counts()["needs_you"], 3)
        self.not_interested(ids[0])
        self.assertEqual(self.app.counts()["needs_you"], 2)
        body = self.get("/applications?status=")[2]
        chips = dict(re.findall(r'<span>([^<]*)</span><span class="chip__count">(\d+)</span>', body))
        self.assertEqual((chips["All"], chips["Needs you"], chips["Not interested"]), ("2", "2", "1"))
        listed = self.get("/applications?status=NOT_INTERESTED")[2]
        self.assertEqual(len(re.findall(r'<td><a href="/job/\d+"', listed)), 1)
        self.assertEqual(len(re.findall(r'<td><a href="/job/\d+"', body)), 2)   # All leaves it out
        self.assertRegex(body, r'data-needs-count[^>]*>2</span>')

    def test_not_interested_cancels_the_queue_and_starts_the_next_job(self):
        self.store.set_setting("apply_workers", 1)
        self.rec.hook = lambda job: (self.gate.wait(10) if "Slow" in job["title"] else None) and None
        slow = self.strong(1, "Acme Corp", title="Backend Engineer Slow", posted=ago(0))
        self.auto(slow)
        self.assertTrue(wait_for(lambda: self.rec.active == 1))
        queued = self.strong(2, "Globex", posted=ago(1))
        self.auto(queued)
        later = self.strong(3, "Initech", posted=ago(2))                       # eligible, not queued yet: the refill finds it
        self.assertNotIn(later, engine.APPLY.live_ids())
        self.not_interested(queued)
        self.gate.set()
        self.assertTrue(wait_for(lambda: self.status_of(later) == "SUBMITTED"))
        self.assertEqual(self.rec.order(), [slow, later])
        self.assertEqual(self.status_of(queued), "NOT_INTERESTED")

    def test_taken_back_from_the_extension(self):
        jid = self.strong(1, "Acme Corp")
        with mock.patch.object(ext_queue, "remove") as remove:
            self.not_interested(jid)
        remove.assert_called_once_with(self.store, jid)

    def test_explicit_apply_and_the_extension_are_refused_for_a_dismissed_job(self):
        jid = self.strong(1, "Acme Corp")
        self.not_interested(jid)
        self.post(f"/job/{jid}/apply", {"next": "/jobs"})
        self.assertIn("marked this job not interested", self.get("/jobs")[2])
        self.assertEqual((self.rec.order(), self.store.get_job(jid)["state"]), ([], "dismissed"))
        with mock.patch.object(ext_queue, "add", return_value=True) as add, \
             mock.patch.object(_shared, "ext_status", return_value={"paired": True}):
            self.post(f"/job/{jid}/extension", {"next": f"/job/{jid}"})
        add.assert_not_called()
        self.assertIn("marked this job not interested", self.get("/jobs")[2])
        self.assertNotIn(f'action="/job/{jid}/apply"', self.get(f"/job/{jid}")[2])

    def test_seen_and_saved_bring_a_dismissed_job_back(self):
        jid = self.strong(1, "Acme Corp")
        self.store.set_application(jid, "NEEDS_HUMAN", "missing: Salary [question]")
        self.not_interested(jid)
        self.post(f"/job/{jid}/seen", {})
        self.assertEqual((self.store.get_job(jid)["state"], self.status_of(jid)), ("seen", "NEEDS_HUMAN"))

    def test_company_button_suppresses_rejects_the_waiting_rows_and_undo_lifts_only_its_own_suppression(self):
        a = self.strong(1, "Acme Corp", posted=ago(0))
        b = self.strong(2, "Acme Corp", title="Backend Developer", posted=ago(1))
        c = self.strong(3, "Acme Corp", title="Platform Engineer", posted=ago(2))
        d = self.strong(4, "Globex", posted=ago(3))
        self.store.set_application(b, "NEEDS_HUMAN", "missing: Salary [question]")
        self.store.set_application(c, "QUEUED", "waiting to start")
        self.store.set_application(d, "NEEDS_HUMAN", "missing: Salary [question]")
        self.not_interested(a, company="1", reason="company")
        self.assertEqual(self.store.suppressed_companies(), ["acme corp"])
        self.assertEqual([self.store.get_job(i)["state"] for i in (a, b, c, d)], ["dismissed", "dismissed", "dismissed", "new"])
        self.assertEqual((self.status_of(b), self.status_of(c), self.status_of(d)), ("NOT_INTERESTED", "NOT_INTERESTED", "NEEDS_HUMAN"))
        body = self.get("/jobs")[2]
        self.assertIn("Not interested in Acme Corp", body)
        self.assertIn("2 other waiting applications cancelled", body)
        self.assertIn('name="unsuppress" value="acme corp"', body)
        self.post(f"/job/{a}/not-interested/undo", {"next": "/jobs", "unsuppress": "acme corp"})
        self.assertEqual(self.store.suppressed_companies(), [])
        self.assertEqual((self.store.get_job(a)["state"], self.store.get_job(b)["state"]), ("new", "dismissed"))
        self.not_interested(d)                                                 # a plain click never touches the list
        self.post(f"/job/{d}/not-interested/undo", {"next": "/jobs"})
        self.assertEqual(self.store.suppressed_companies(), [])

    def test_a_second_company_click_does_not_offer_to_lift_a_suppression_it_did_not_add(self):
        a, b = self.strong(1, "Acme Corp"), self.strong(2, "Acme Corp", title="Backend Developer")
        self.not_interested(a, company="1")
        self.not_interested(b, company="1")
        body = self.get("/jobs")[2]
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
        for i, (co, status) in enumerate([("Acme Corp", "NEEDS_HUMAN"), ("Globex", "QUEUED"), ("Initech", "SUBMITTED"),
                                         ("Example Labs", "UNCONFIRMED"), ("Sample Co", "ERROR")], 1):
            jid = self.strong(i, co, title="Backend Engineer %d" % i)
            self.store.set_application(jid, status, "note")
            self.ids[status] = jid

    def row(self, body, jid):
        return re.search(r'<tr[^>]*>(?:(?!</tr>).)*?href="/job/%d"(?:(?!</tr>).)*</tr>' % jid, body, re.S).group(0)

    def test_applications_rows_have_an_actions_column_with_the_menu_in_non_final_states_only(self):
        body = self.get("/applications?status=NEEDS_HUMAN")[2]
        self.assertRegex(body, r"<th[^>]*>Actions</th>")
        action = 'action="/job/%d/not-interested"' % self.ids["NEEDS_HUMAN"]
        self.assertIn(action, body)
        self.assertIn('name="next" value="/applications?status=NEEDS_HUMAN"', self.row(body, self.ids["NEEDS_HUMAN"]))
        everything = self.get("/applications?status=")[2]
        for status in ("NEEDS_HUMAN", "QUEUED", "ERROR"):
            self.assertIn('action="/job/%d/not-interested"' % self.ids[status], self.row(everything, self.ids[status]), status)
        for status in ("SUBMITTED", "UNCONFIRMED"):
            self.assertNotIn("not-interested", self.row(everything, self.ids[status]), status)

    def test_company_button_carries_a_confirmation_on_every_text_surface(self):
        jid = self.ids["NEEDS_HUMAN"]
        for path in ("/applications?status=", f"/job/{jid}", "/needs-you"):
            body = self.get(path)[2]
            self.assertRegex(body, r'name="company" value="1"[^>]*>(?:(?!</form>).)*data-confirm="Stop applying to Acme Corp', msg=path)
        wire = self.get("/jobs?tier=all")[2]
        self.assertNotIn('name="company" value="1"', wire)                           # icon-only rows never offer it
        self.assertNotIn('data-confirm="', wire)

    def test_wire_rows_name_their_job(self):
        body = self.get("/jobs?tier=all")[2]
        self.assertIn("Not interested: Backend Engineer 1, Acme Corp", body)
        self.assertIn("Not interested: Backend Engineer 2, Globex", body)
        names = re.findall(r'<span class="visually-hidden">(Not interested: [^<]*)</span>', body)
        self.assertEqual(len(names), len(set(names)))
        self.assertNotIn("Dismiss", body)

    def test_the_not_interested_chip_lists_the_row_with_a_restore_and_all_leaves_it_out(self):
        jid = self.ids["NEEDS_HUMAN"]
        self.post(f"/job/{jid}/not-interested", {"next": "/applications"})
        everything = self.get("/applications?status=")[2]
        self.assertNotIn(f'href="/job/{jid}"', everything.split('class="ledger-wrap"', 1)[1])
        chips = dict(re.findall(r'<span>([^<]*)</span><span class="chip__count">(\d+)</span>', everything))
        self.assertEqual((chips["All"], chips["Not interested"], chips["Needs you"]), ("4", "1", "0"))
        listed = self.get("/applications?status=NOT_INTERESTED")[2]
        self.assertIn(f'action="/job/{jid}/not-interested/undo"', listed)
        self.assertIn("Restore", listed)
        self.assertNotIn(f'action="/job/{jid}/not-interested"', listed)
        self.assertIn('name="next" value="/applications?status=NOT_INTERESTED"', listed)
        self.post(f"/job/{jid}/not-interested/undo", {"next": "/applications"})
        again = dict(re.findall(r'<span>([^<]*)</span><span class="chip__count">(\d+)</span>',
                                self.get("/applications?status=")[2]))
        self.assertEqual((again["All"], again["Not interested"], again["Needs you"]), ("5", "0", "1"))

    def test_the_dashboard_funnel_ignores_not_interested(self):
        step = lambda body: re.search(r'<a href="/applications">Queued</a><span class="funnel__count">(\d+)</span>',
                                      body).group(1)
        self.assertEqual(step(self.get("/")[2]), "3")                       # needs you, submitted, not confirmed (the queued row is stalled)
        self.post(f"/job/{self.ids['QUEUED']}/not-interested", {})
        self.post(f"/job/{self.ids['NEEDS_HUMAN']}/not-interested", {})
        self.assertEqual(step(self.get("/")[2]), "2")
        self.assertEqual(queue_sets(self.store).in_pipeline, 2)

    def test_the_detail_page_offers_the_menu_then_restore(self):
        jid = self.ids["ERROR"]
        self.assertIn(f'action="/job/{jid}/not-interested"', self.get(f"/job/{jid}")[2])
        self.post(f"/job/{jid}/not-interested", {"next": f"/job/{jid}"})
        body = self.get(f"/job/{jid}")[2]
        self.assertIn(f'action="/job/{jid}/not-interested/undo"', body)
        self.assertNotIn("Assisted apply", body)
        self.assertIn("Not interested</span>", body)

    def test_jobs_view_chip_and_shortcut_help_say_not_interested(self):
        body = self.get("/jobs")[2]
        self.assertIn("Not interested", body)
        self.assertNotIn("Dismiss", body)
        self.assertNotIn("Dismissed", body)
