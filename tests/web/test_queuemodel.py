"""The apply queue model: best fit first, two bounded lanes, refill when a slot frees, restart recovery, the daily cap that pauses
instead of dropping, the one definition of "needs you / queued / stalled" every page reads, and the status line that says why the
queue is not moving. Fake apply API, fictional companies, nothing is ever submitted anywhere."""
from __future__ import annotations

import re
import threading
import time
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest import mock

from jobwatch import applyqueue, engine
from jobwatch.models import AUTO_MIN_SCORE_DEFAULT, AUTO_MIN_SCORE_LIMITS, Company, Fit, Profile
from jobwatch.queuesets import queue_sets

from tests.web.helpers import Base, WebBase, mk_job
from tests.web.test_applyqueue import COMPANIES, VENDORS, QueueBase, ago, ready_answers, wait_for


def seed_job(store, match, i, company, score=90, title="Backend Engineer", source="greenhouse", posted="2026-12-10"):
    j = mk_job(i, title, source=source, token=company.lower().replace(" ", ""), company=company)
    j.posted = posted
    f = match.score(j, Profile())
    f.score = score
    return store.upsert_jobs([j], [f])[0]


def human(store, jid, note="2 question(s)"):
    store.set_application(jid, "NEEDS_HUMAN", note)


ASKED = "missing: Notice period [question]"     # a question of the inbox: the job waits for you (not Manual)


class SeedMixin:
    def seed(self, i, company=None, **kw):
        return seed_job(self.store, self.match, i, company or f"Company {i}", **kw)


class OrderTests(QueueBase):
    def seed_one(self, i, company, score):
        return self.strong(i, company, score=score)

    def test_new_98_jumps_waiting_87s(self):
        self.store.set_setting("apply_workers", 1)
        blocker = self.strong(1, "Acme Corp", score=80)
        self.rec.hook = lambda job: (self.gate.wait(5) if job["id"] == blocker else None) and None
        self.auto(blocker)
        self.assertTrue(wait_for(lambda: self.rec.active == 1))
        waiting = [self.strong(i + 2, co, score=87, posted=ago(i)) for i, co in enumerate(COMPANIES[1:4])]
        for j in waiting:
            self.auto(j)
        top = self.strong(9, "Vandelay Industries", score=98, posted=ago(30))
        self.auto(top)
        self.gate.set()
        engine.APPLY.wait_idle(10)
        self.assertEqual(self.rec.order()[:2], [blocker, top])
        self.assertEqual(self.rec.order()[2:], waiting)


class CapacityTests(QueueBase):
    def seed_many(self, n, **kw):
        return [self.strong(i, f"Firm {i}", source=VENDORS[i % 2], score=70 + i % 30, **kw) for i in range(n)]

    def test_a_job_waiting_in_the_extension_queue_is_never_also_started_on_the_server(self):
        from jobwatch.ext import queue as ext_queue
        jid = self.strong(1, "Acme Corp")
        ext_queue.add(self.store, jid)
        r = engine.kick_auto_apply(self.store, self.auto_profile(), wait=None)
        self.assertEqual(r["queued"], 0)
        self.assertEqual(self.rec.calls, [])
        self.assertEqual(self.status_of(jid), "")

    def test_lanes_counted_separately(self):
        self.store.set_setting("apply_workers", 2)
        self.rec.hook = lambda job: (self.gate.wait(10), None)[1]
        autos = [self.strong(i, f"Auto {i}", source=VENDORS[i]) for i in range(3)]
        for j in autos:
            self.auto(j)
        mine = self.strong(10, "Mine Co")
        engine.APPLY.submit(self.store, mine, origin="ui")
        self.assertTrue(wait_for(lambda: self.rec.active == 3))
        sets = queue_sets(self.store)
        self.assertEqual((sets.auto_running, sets.auto_waiting, sets.assist_running, sets.assist_waiting), (2, 1, 1, 0))
        q = engine.queue_status(self.store)
        self.assertEqual((q["auto"]["queued"] + q["auto"]["running"], q["caps"]["auto"], q["caps"]["needs"]), (3, 50, 50))
        self.assertEqual(engine.APPLY.lane_load(applyqueue.UNATTENDED), 3)
        self.gate.set()

    def test_vendor_limit_is_five_and_lookahead_lets_others_pass(self):
        self.store.set_setting("apply_workers", 7)
        self.rec.hook = lambda job: (self.gate.wait(10) if job["title"].endswith("Hold") else None) and None
        self.assertEqual((applyqueue.VENDOR_LIMIT, applyqueue.LOOKAHEAD), (5, 30))
        held =[self.strong(i, f"Same {i}", source="greenhouse", title="Backend Engineer Hold", score=99 - i) for i in range(7)]
        other = [self.strong(10 + i, f"Other {i}", source="ashby", score=60 + i) for i in range(2)]
        for j in held + other:
            self.auto(j)
        self.assertTrue(wait_for(lambda: all(self.status_of(j) == "SUBMITTED" for j in other)))
        running ={c["job_id"] for c in self.rec.calls} & set(held)
        self.assertEqual(running, set(held[:5]))
        self.assertEqual([self.status_of(j) for j in held[5:]], ["QUEUED", "QUEUED"])
        self.gate.set()
        self.assertTrue(wait_for(lambda: all(self.status_of(j) == "SUBMITTED" for j in held)))


class DailyCapTests(QueueBase):
    def test_daily_cap_pauses_queue_not_drops(self):
        self.store.set_setting("apply_workers", 1)
        p = self.auto_profile(cap=2)
        engine.save_profile(p)
        ids = [self.strong(i, f"Firm {i}", score=95 - i) for i in range(5)]
        for j in ids:
            self.auto(j)
        self.assertTrue(wait_for(lambda: self.store.applications_today() == 2))
        capped = engine.CAP_TEXT.format(done=2, cap=2)
        self.assertTrue(wait_for(lambda: engine.APPLY.status()["lanes"]["unattended"]["hold"] == capped))
        self.assertEqual(self.rec.order(), ids[:2])
        self.assertEqual([self.status_of(j) for j in ids[2:]], ["QUEUED"] * 3)
        self.assertEqual(len(queue_sets(self.store).queued_ids), 3)
        self.assertEqual(applyqueue.CAP_REASON, "daily cap reached, resumes at midnight")
        yesterday = (datetime.now() - timedelta(days=1)).isoformat(timespec="seconds")
        with self.store._tx() as db:
            db.execute("UPDATE applications SET time=? WHERE status='SUBMITTED'", (yesterday,))
        self.assertTrue(wait_for(lambda: self.rec.order() == ids[:4]))
        self.assertTrue(wait_for(lambda: engine.APPLY.status()["lanes"]["unattended"]["hold"] == capped))

    def test_running_jobs_count_toward_the_cap(self):
        self.store.set_setting("apply_workers", 3)
        self.rec.hook = lambda job: (self.gate.wait(10), None)[1]
        p = self.auto_profile(cap=2)
        engine.save_profile(p)
        ids = [self.strong(i, f"Firm {i}", source=VENDORS[i]) for i in range(4)]
        for j in ids:
            self.auto(j)
        self.assertTrue(wait_for(lambda: self.rec.active == 2))
        time.sleep(0.3)
        self.assertEqual(self.rec.active, 2)
        self.assertEqual(len(self.rec.calls), 2)
        self.gate.set()


class RecoveryTests(QueueBase):
    def orphan(self, i, company, score=90):
        jid = self.strong(i, company, score=score)
        self.store.set_application(jid, "QUEUED", "waiting to start")
        return jid

    def test_orphan_queued_released_at_startup(self):
        a = self.orphan(1, "Acme Corp")
        b = self.orphan(2, "Globex")
        self.assertEqual(sorted(queue_sets(self.store).stalled_ids), sorted([a, b]))
        released = engine.recover_interrupted(self.store)
        self.assertEqual(sorted(released), sorted([a, b]))
        row = self.store.get_job(a)
        self.assertEqual((row["app_status"], row["app_note"]), ("ERROR", "not started: jobwatch was closed or restarted"))
        self.assertEqual(queue_sets(self.store).stalled_ids, ())
        self.assertEqual(engine.recover_interrupted(self.store), [])

    def test_fresh_queued_not_released(self):
        self.store.set_setting("apply_workers", 1)
        self.rec.hook = lambda job: (self.gate.wait(10), None)[1]
        running, waiting = self.strong(1, "Acme Corp"), self.strong(2, "Globex")
        self.auto(running)
        self.auto(waiting)
        self.assertTrue(wait_for(lambda: self.rec.active == 1))
        self.assertEqual(engine.recover_interrupted(self.store), [])
        self.assertEqual((self.status_of(running), self.status_of(waiting)), ("QUEUED", "QUEUED"))
        self.assertEqual(queue_sets(self.store).stalled_ids, ())
        self.gate.set()

    def test_recent_orphan_waits_out_the_grace_period_while_running(self):
        a = self.orphan(1, "Acme Corp")
        self.assertEqual(engine.recover_interrupted(self.store, engine.ORPHAN_GRACE_S), [])
        self.assertEqual(self.status_of(a), "QUEUED")
        old = (datetime.now() - timedelta(seconds=engine.ORPHAN_GRACE_S + 60)).isoformat(timespec="seconds")
        with self.store._tx() as db:
            db.execute("UPDATE applications SET time=? WHERE job_id=?", (old, a))
        self.assertEqual(engine.recover_interrupted(self.store, engine.ORPHAN_GRACE_S), [a])

    def test_once_runs_skip_recovery(self):
        a = self.orphan(1, "Acme Corp")
        with mock.patch.object(engine, "RECOVER_ORPHANS", False):
            engine.kick_auto_apply(self.store, self.auto_profile(), wait=None)
        self.assertEqual(self.status_of(a), "QUEUED")

    def test_extension_queue_entries_are_not_touched(self):
        from jobwatch.ext import queue as ext_queue
        a = self.orphan(1, "Acme Corp")
        before = ext_queue.list(self.store)
        engine.recover_interrupted(self.store)
        self.assertEqual(ext_queue.list(self.store), before)


class StatusReasonTests(QueueBase):
    def setUp(self):
        super().setUp()
        self.patches = [mock.patch.object(engine, "browser_missing", return_value=False)]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)

    def blockers(self, profile=None):
        return engine.queue_blockers(self.store, profile or self.auto_profile(cap=3))

    def test_status_reasons(self):
        self.assertEqual(self.blockers(Profile())["code"], "off")
        self.apply.answers = ready_answers(self.tmp, phone="")
        b = self.blockers()
        self.assertEqual(b["code"], "checklist")
        self.assertIn("phone", b["text"].lower())
        self.apply.answers = ready_answers(self.tmp)
        self.assertIsNone(self.blockers())
        with mock.patch.object(engine, "browser_missing", return_value=True):
            self.assertEqual(self.blockers()["code"], "no_browser")
        for i in range(3):
            jid = self.strong(i, f"Done {i}")
            self.store.set_application(jid, "SUBMITTED", "ok")
        b = self.blockers()
        self.assertEqual(b["code"], "daily_cap")
        self.assertIn("3 of 3", b["text"])
        self.assertTrue(re.match(r"\d{4}-\d\d-\d\dT00:00:00$", b["resume_at"]), b["resume_at"])
        self.assertEqual(self.blockers(self.auto_profile(cap=9)), None)
        with mock.patch.object(engine, "NEEDS_QUEUE_CAP", 1):
            human(self.store, self.strong(20, "Held Co"), "missing: a CAPTCHA / human verification page is showing (only a "
                  "person may solve it) [captcha]")         # a check at the form: it waits for you (not Manual)
            self.assertEqual(self.blockers(self.auto_profile(cap=9, mode="review"))["code"], "needs_full")
            self.assertIsNone(self.blockers(self.auto_profile(cap=9)))
        self.store.set_setting(engine.LAST_KICK_KEY, {"reason": "No new strong matches that can be applied to automatically yet."})
        self.assertEqual(self.blockers(self.auto_profile(cap=9))["code"], "last_kick")

    def test_priority_off_beats_everything_and_pacing_shows_the_resume_time(self):
        soon = time.time() + 120
        status = {"workers": [{"lane": "unattended", "resume_at": soon, "job_id": 1}], "queued": 0, "running": 1,
                  "lanes": {"unattended": {"running": 1, "queued": 0}, "assist": {"running": 0, "queued": 0}}}
        with mock.patch.object(engine.APPLY, "status", return_value=status):
            b = self.blockers(self.auto_profile(cap=9))
        self.assertEqual(b["code"], "pacing")
        self.assertEqual(b["resume_at"], datetime.fromtimestamp(soon).isoformat(timespec="seconds"))
        with mock.patch.object(engine, "browser_missing", return_value=True):
            self.assertEqual(self.blockers(Profile())["code"], "off")

    def test_waiting_for_the_extension(self):
        from jobwatch.ext import pairing, queue as ext_queue
        with mock.patch.object(ext_queue, "list", return_value=[{"job_id": 1}]), \
                mock.patch.object(pairing, "status", return_value={"paired": True}):
            b = self.blockers(self.auto_profile(cap=9))
        self.assertEqual(b["code"], "extension")
        self.assertIn("1 job", b["text"])


class SurfaceBase(SeedMixin, WebBase):
    def mixed(self):
        """Three jobs that need you (scores 80, 95, 90), one dismissed and one hand-applied job that still carry a NEEDS_HUMAN row,
        one stalled QUEUED row, one filled, one submitted."""
        self.ids = {}
        for n, score in ((1, 80), (2, 95), (3, 90)):
            self.ids[score] = self.seed(n, score=score, title=f"Role {score}")
            human(self.store, self.ids[score])
        self.dismissed = self.seed(4, score=99, title="Role dismissed")
        human(self.store, self.dismissed)
        self.store.set_job_state(self.dismissed, "dismissed")
        self.manual = self.seed(5, score=98, title="Role manual")
        human(self.store, self.manual)
        self.store.set_job_state(self.manual, "applied_manually")
        self.stalled = self.seed(6, score=85, title="Role stalled")
        self.store.set_application(self.stalled, "QUEUED", "waiting to start")
        self.filled = self.seed(7, score=75, title="Role filled")
        self.store.set_application(self.filled, "FILLED", "form filled")
        self.submitted = self.seed(8, score=77, title="Role submitted")
        self.store.set_application(self.submitted, "SUBMITTED", "done")


class OneNeedsYouSetTests(SurfaceBase):
    def test_live_jobs_are_queued_not_stalled(self):
        jid = self.seed(1)
        self.store.set_application(jid, "QUEUED", "waiting to start")
        sets = queue_sets(self.store, live=[jid])
        self.assertEqual((sets.queued_ids, sets.stalled_ids), ((jid,), ()))
        self.assertEqual(sets.in_pipeline, 1)
        self.assertEqual(queue_sets(self.store, live=[]).in_pipeline, 0)

    def test_funnel_queued_counts_the_pipeline_not_stalled_rows(self):
        self.mixed()
        sets = queue_sets(self.store)
        self.assertEqual(sets.in_pipeline, 3 + 1 + 1)
        self.assertEqual(sets.filled_ids, (self.filled,))
        self.assertEqual(sets.done["SUBMITTED"], 1)
