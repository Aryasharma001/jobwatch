"""Ten applications at the same time: the pool size and its limits, the one-time move off the old pacing defaults, a queue that
gets its workers back by itself (heal), the reason waiting jobs do not start, and the pool under load. Fake apply API and fake
sleep; no browser, no network, nothing is submitted anywhere. Fictional companies only."""
from __future__ import annotations

import random
import threading
import time
from unittest import mock

from jobwatch import applyqueue, engine
from jobwatch.ext import queue as ext_queue
from jobwatch.models import Profile
from jobwatch.web.routes import dashboard as dash_route

from tests.ext.test_routing import pair_store
from tests.web.helpers import Base
from tests.web.test_applyqueue import QueueBase, wait_for

SOURCES = ["vendor-a", "vendor-b", "vendor-c", "vendor-d", "vendor-e", "vendor-f", "vendor-g", "vendor-h"]


class PoolSize(Base):
    def test_ten_at_once_is_the_default_and_the_most(self):
        self.assertEqual((applyqueue.MAX_WORKERS, applyqueue.DEFAULT_WORKERS), (10, 10))
        self.assertEqual((applyqueue.VENDOR_LIMIT, applyqueue.LOOKAHEAD), (5, 30))
        self.assertEqual({k: engine.PACING_DEFAULTS[k] for k in ("apply_workers", "apply_gap_min", "apply_gap_max")},
                         {"apply_workers": 10, "apply_gap_min": 5, "apply_gap_max": 15})
        self.assertEqual(engine._PACING_LIMITS["apply_workers"], (1, 10))
        self.store.set_setting("apply_workers", 10)
        self.assertEqual(applyqueue._workers_setting(self.store), 10)
        self.store.set_setting("apply_workers", 11)
        self.assertEqual(applyqueue._workers_setting(self.store), 10)
        with self.assertRaises(ValueError) as e:
            engine.save_pacing(self.store, Profile(), apply_workers=11)
        self.assertIn("between 1 and 10", str(e.exception))

    def test_set_workers_clamps_to_ten(self):
        w = applyqueue.ApplyWorker()
        w.set_workers(25)
        self.assertEqual(w.status()["lanes"]["unattended"]["max_threads"], 10)
        w.set_workers(0)
        self.assertEqual(w.status()["lanes"]["unattended"]["max_threads"], 1)


class PacingMigration(Base):
    def stored(self):
        return tuple(self.store.get_setting(k, None) for k in ("apply_workers", "apply_gap_min", "apply_gap_max"))

    def test_the_old_defaults_move_to_the_new_ones_once(self):
        for k, v in (("apply_workers", 3), ("apply_gap_min", 20), ("apply_gap_max", 60)):
            self.store.set_setting(k, v)
        self.assertTrue(engine.migrate_pacing(self.store))
        self.assertEqual(self.stored(), (10, 5, 15))
        self.store.set_setting("apply_workers", 3)
        self.store.set_setting("apply_gap_min", 20)
        self.store.set_setting("apply_gap_max", 60)
        self.assertFalse(engine.migrate_pacing(self.store), "it runs once")
        self.assertEqual(self.stored(), (3, 20, 60), "a value chosen after the move stays")

    def test_values_you_chose_stay(self):
        for k, v in (("apply_workers", 4), ("apply_gap_min", 30), ("apply_gap_max", 90)):
            self.store.set_setting(k, v)
        self.assertTrue(engine.migrate_pacing(self.store))
        self.assertEqual(self.stored(), (4, 30, 90))

    def test_the_gap_moves_only_when_both_ends_are_the_old_defaults(self):
        self.store.set_setting("apply_gap_min", 20)
        self.store.set_setting("apply_gap_max", 90)
        engine.migrate_pacing(self.store)
        self.assertEqual(self.stored(), (None, 20, 90))

    def test_nothing_stored_means_the_new_defaults(self):
        self.assertTrue(engine.migrate_pacing(self.store))
        self.assertEqual(self.stored(), (None, None, None))
        got = engine.get_pacing(self.store, Profile())
        self.assertEqual((got["apply_workers"], got["apply_gap_min"], got["apply_gap_max"]), (10, 5, 15))

    def test_it_never_raises(self):
        broken = mock.Mock()
        broken.get_setting.side_effect = RuntimeError("database is locked")
        self.assertFalse(engine.migrate_pacing(broken))


class HoldIsShown(Base):
    def test_status_and_the_dashboard_carry_the_hold(self):
        from jobwatch.web.server import App
        app = App(self.store, scheduler=None)
        why = engine.CAP_TEXT.format(done=3, cap=3)
        real = engine.APPLY.status()
        real["lanes"]["unattended"]["hold"] = why
        with mock.patch.object(engine.APPLY, "status", return_value=real):
            self.assertEqual(app.status()["applying"]["hold"], why)
            self.assertEqual(dash_route.build(app, Profile()).apply.hold, why)
        self.assertEqual(app.status()["applying"]["hold"], "")

    def test_the_status_line_of_every_page_names_the_hold(self):
        p = Profile(max_apply_per_day=50)
        engine.set_auto_mode(p, "auto")
        engine.save_profile(p)
        real = engine.APPLY.status()
        real["lanes"]["unattended"].update(hold=applyqueue.VENDOR_REASON, queued=3)
        with mock.patch.object(engine, "setup_checklist", return_value=[]), \
                mock.patch.object(engine.APPLY, "status", return_value=real):
            got = engine.queue_blockers(self.store)
        self.assertEqual((got["code"], got["text"]), ("hold", "Waiting for other applications to the same site to finish."))

    def test_the_cap_line_counts_what_was_sent(self):
        p = Profile(max_apply_per_day=1)
        engine.set_auto_mode(p, "auto")
        engine.save_profile(p)
        jid = self.add_job(1, "Backend Engineer")
        self.store.set_application(jid, "SUBMITTED", "")
        with mock.patch.object(engine, "setup_checklist", return_value=[]):
            got = engine.queue_blockers(self.store)
        self.assertEqual((got["code"], got["text"]), ("daily_cap", engine.CAP_TEXT.format(done=1, cap=1)))
        self.assertEqual(engine.cap_reason(self.store), got["text"])


class PoolBase(QueueBase):
    def setUp(self):
        super().setUp()
        engine.save_profile(self.auto_profile(cap=200))
        self.store.set_setting("apply_workers", 10)
        self.n = 0

    def jobs(self, count, sources=SOURCES, score=None):
        out = []
        for _ in range(count):
            self.n += 1
            out.append(self.strong(self.n, "Firm %d" % self.n, score=score if score is not None else 90,
                                   source=sources[self.n % len(sources)]))
        return out

    def calls_of(self, jid):
        return sum(1 for c in self.rec.calls if c["job_id"] == jid)


class TenAtOnce(PoolBase):
    def test_exactly_ten_run_at_once_and_the_eleventh_starts_when_one_ends(self):
        ids = self.jobs(14, sources=["vendor-%d" % i for i in range(14)])
        gates = {j: threading.Event() for j in ids}
        self.addCleanup(lambda: [g.set() for g in gates.values()])
        self.rec.hook = lambda job: (gates[job["id"]].wait(10), None)[1]
        self.assertTrue(all(self.auto(j) for j in ids))
        self.assertTrue(wait_for(lambda: self.rec.active == 10), self.rec.active)
        time.sleep(0.2)
        self.assertEqual((self.rec.active, self.rec.max_active, len(self.rec.calls)), (10, 10, 10))
        first = self.rec.order()[0]
        gates[first].set()
        self.assertTrue(wait_for(lambda: len(self.rec.calls) == 11), "the eleventh job did not start when one ended")
        self.assertEqual(self.rec.max_active, 10)
        for g in gates.values():
            g.set()
        self.assertTrue(engine.APPLY.wait_idle(10))
        self.assertEqual(self.rec.max_active, 10)
        self.assertEqual({self.status_of(j) for j in ids}, {"SUBMITTED"})
        self.assertEqual([self.calls_of(j) for j in ids], [1] * 14)

    def test_one_vendor_runs_at_most_five_at_once_and_says_why_the_rest_wait(self):
        ids = self.jobs(12, sources=["greenhouse"])
        self.rec.hook = lambda job: (self.gate.wait(10), None)[1]
        for j in ids:
            self.auto(j)
        self.assertTrue(wait_for(lambda: self.rec.active == 5))
        self.assertTrue(wait_for(lambda: engine.APPLY.status()["lanes"]["unattended"]["hold"] == applyqueue.VENDOR_REASON))
        time.sleep(0.2)
        self.assertEqual(self.rec.max_active, 5)
        self.gate.set()
        self.assertTrue(engine.APPLY.wait_idle(10))
        self.assertEqual(self.rec.max_active, 5)
        self.assertEqual({self.status_of(j) for j in ids}, {"SUBMITTED"})
        self.assertEqual(engine.APPLY.status()["lanes"]["unattended"]["hold"], "")

    def test_lowering_the_setting_shrinks_the_pool(self):
        first = self.jobs(10)
        self.rec.hook = lambda job: (self.gate.wait(10), None)[1] if job["id"] in first else later(job)
        lock, seen = threading.Lock(), {"now": 0, "max": 0}

        def later(job):
            with lock:
                seen["now"] += 1
                seen["max"] = max(seen["max"], seen["now"])
            time.sleep(0.05)
            with lock:
                seen["now"] -= 1

        for j in first:
            self.auto(j)
        self.assertTrue(wait_for(lambda: self.rec.active == 10))
        self.store.set_setting("apply_workers", 2)
        engine.APPLY.set_workers(2)
        rest = self.jobs(6)
        for j in rest:
            self.auto(j)
        self.gate.set()
        self.assertTrue(engine.APPLY.wait_idle(10))
        self.assertLessEqual(seen["max"], 2)
        self.assertEqual({self.status_of(j) for j in first + rest}, {"SUBMITTED"})
        self.assertTrue(wait_for(lambda: engine.APPLY.status()["lanes"]["unattended"]["threads"] <= 2))

    def test_cancel_and_stop_with_ten_running_never_hang(self):
        ids = self.jobs(14)
        self.rec.hook = lambda job: (self.gate.wait(10), None)[1]
        for j in ids:
            self.auto(j)
        self.assertTrue(wait_for(lambda: self.rec.active == 10))
        running = {c["job_id"] for c in self.rec.calls}
        waiting = [j for j in ids if j not in running]
        self.assertEqual(len(waiting), 4)
        self.assertTrue(engine.APPLY.cancel(waiting[0]))
        self.assertTrue(engine.APPLY.cancel(waiting[1]))
        threading.Timer(0.3, self.gate.set).start()
        began = time.monotonic()
        self.assertTrue(engine.APPLY.stop(10))
        self.assertLess(time.monotonic() - began, 8)
        self.assertEqual({self.status_of(j) for j in running}, {"SUBMITTED"})
        self.assertEqual([self.calls_of(j) for j in waiting], [0, 0, 0, 0])
        self.assertEqual({self.status_of(j) for j in waiting[2:]}, {"ERROR"})
        self.assertEqual(engine.APPLY.pending(), 0)

    def test_the_pause_after_a_submitted_job_holds_only_that_worker(self):
        self.store.set_setting("apply_gap_min", 5)
        self.store.set_setting("apply_gap_max", 15)
        ids = self.jobs(11, score=95)
        last = self.strong(99, "Firm 99", score=10, source="vendor-z")
        gates = {j: threading.Event() for j in ids}
        self.addCleanup(lambda: [g.set() for g in gates.values()])
        self.rec.hook = lambda job: (gates[job["id"]].wait(10), None)[1] if job["id"] in gates else None
        pause, waits = threading.Event(), []
        self.addCleanup(pause.set)
        engine.APPLY.sleep = lambda s: (waits.append(s), pause.wait(10))
        for j in ids[:10]:
            self.auto(j)
        self.assertTrue(wait_for(lambda: self.rec.active == 10))
        self.auto(last)
        gates[self.rec.order()[0]].set()
        self.assertTrue(wait_for(lambda: len(waits) == 1), "the worker that submitted pauses before its next job")
        self.assertTrue(4 <= waits[0] <= 15, waits)
        self.assertEqual(self.rec.active, 9, "the other nine keep applying")
        for j in ids[:10]:
            gates[j].set()
        self.assertTrue(wait_for(lambda: all(self.status_of(j) == "SUBMITTED" for j in ids[:10])))
        self.assertEqual(self.status_of(last), "QUEUED")
        self.assertEqual(len(waits), 1, "the other workers had nothing left to pause before")
        pause.set()
        self.assertTrue(wait_for(lambda: self.status_of(last) == "SUBMITTED"))


class Stress(PoolBase):
    def test_forty_jobs_ten_workers_fifteen_rounds(self):
        rng = random.Random(7)
        self.rec.hook = lambda job: time.sleep(rng.random() * 0.004)
        with mock.patch.object(engine, "daily_cap_reached", return_value=False):
            for round_no in range(15):
                self.rec.calls.clear()
                self.rec.max_active = 0
                ids = self.jobs(40)
                for j in ids:
                    self.assertTrue(self.auto(j))
                if not engine.APPLY.wait_idle(30):
                    self.fail("round %d: the queue did not drain in 30 s (deadlock?): %s" % (round_no, engine.APPLY.status()))
                self.assertEqual([self.calls_of(j) for j in ids], [1] * 40, "round %d" % round_no)
                self.assertEqual({self.status_of(j) for j in ids}, {"SUBMITTED"}, "round %d" % round_no)
                self.assertLessEqual(self.rec.max_active, 10, "round %d" % round_no)


class Heal(PoolBase):
    def queue_without_workers(self, n):
        with mock.patch.object(engine.APPLY, "_spawn_locked", lambda: None):
            ids = self.jobs(n)
            for j in ids:
                self.assertTrue(self.auto(j))
        time.sleep(0.1)
        self.assertEqual(self.rec.calls, [])
        self.assertEqual(engine.APPLY.status()["lanes"]["unattended"]["threads"], 0)
        return ids

    def test_heal_starts_workers_for_jobs_nothing_takes(self):
        ids = self.queue_without_workers(3)
        self.assertEqual(engine.APPLY.heal(), 3)
        self.assertTrue(engine.APPLY.wait_idle(10))
        self.assertEqual({self.status_of(j) for j in ids}, {"SUBMITTED"})
        self.assertEqual(engine.APPLY.heal(), 0)

    def test_the_minute_tick_heals_the_queue(self):
        ids = self.queue_without_workers(2)
        engine.apply_tick(self.store)
        self.assertTrue(engine.APPLY.wait_idle(10))
        self.assertEqual({self.status_of(j) for j in ids}, {"SUBMITTED"})

    def test_heal_restarts_the_assist_lane(self):
        jid = self.jobs(1)[0]
        item = (self.store, jid, False, [], "ui")
        w = engine.APPLY
        with w._lock:
            w._queued_ids.add(jid)
            w._assist_ids.add(jid)
            w._assist_waiting[jid] = item
            w._idle.clear()
        w._q.put(item)
        self.assertEqual(w.heal(), 1)
        self.assertTrue(w.wait_idle(10))
        self.assertEqual(self.rec.calls[0]["auto_submit"], False)


class TheHoldGoesWhenNothingWaits(QueueBase):
    def setUp(self):
        super().setUp()
        engine.save_profile(self.auto_profile(cap=1))
        self.store.set_application(self.strong(1, "Globex"), "SUBMITTED", "auto-submitted")
        self.ids = [self.strong(2, "Initech"), self.strong(3, "Acme Corp")]
        for j in self.ids:
            self.assertTrue(self.auto(j))
        self.assertTrue(wait_for(lambda: self.hold()), "the daily cap holds the waiting jobs")

    def hold(self):
        return engine.APPLY.status()["lanes"]["unattended"]["hold"]

    def test_cancelling_the_last_waiting_job_clears_it(self):
        self.assertIn("Daily limit reached", self.hold())
        self.assertTrue(engine.APPLY.cancel(self.ids[0]))
        self.assertIn("Daily limit reached", self.hold(), "one job still waits")
        self.assertTrue(engine.APPLY.cancel(self.ids[1]))
        self.assertEqual(self.hold(), "")

    def test_stopping_clears_it(self):
        self.assertTrue(engine.APPLY.stop(5))
        self.assertEqual(self.hold(), "")

    def test_the_minute_tick_wakes_workers_a_raised_cap_no_longer_holds(self):
        engine.APPLY.cap_poll_s = 30
        time.sleep(0.3)
        with mock.patch.object(engine.APPLY, "poke"):
            engine.save_profile(self.auto_profile(cap=5))
        time.sleep(0.3)
        self.assertEqual(self.rec.calls, [])
        engine.apply_tick(self.store)
        self.assertTrue(wait_for(lambda: self.hold() == "" and len(self.rec.calls) == 2, 5))


class AJobIsNeverQueuedInTwoPlaces(QueueBase):
    def setUp(self):
        super().setUp()
        engine.save_profile(self.auto_profile())
        pair_store(self.store, seen_ago=5)

    def test_a_job_already_running_in_the_apply_queue_is_not_sent_to_the_extension_by_a_stale_row(self):
        jid = self.strong(1, "Acme Corp")
        stale = dict(self.store.get_job(jid))
        self.rec.hook = lambda job: (self.gate.wait(10), None)[1]
        self.assertTrue(engine.APPLY.submit(self.store, jid, auto_submit=True, origin="auto", priority=True))
        self.assertTrue(wait_for(lambda: self.rec.active == 1))
        self.assertEqual(engine._send(self.store, stale, "auto"), "")
        self.assertEqual(ext_queue.list(self.store), [])
        self.assertNotEqual(self.store.get_job(jid)["app_note"], engine.EXT_QUEUED_NOTE)
        self.gate.set()
        self.assertTrue(engine.APPLY.wait_idle(10))
        self.assertEqual((self.status_of(jid), self.rec.order(), ext_queue.list(self.store)), ("SUBMITTED", [jid], []))

    def test_a_job_waiting_in_the_apply_queue_is_not_sent_either(self):
        jid = self.strong(1, "Acme Corp")
        stale = dict(self.store.get_job(jid))
        with mock.patch.object(engine.APPLY, "_spawn_locked", lambda: None):
            self.assertTrue(engine.APPLY.submit(self.store, jid, auto_submit=True, origin="auto"))
        self.assertIn(jid, engine.APPLY.live_ids())
        self.assertEqual(engine._send(self.store, stale, "auto"), "")
        self.assertEqual(ext_queue.list(self.store), [])
        self.assertEqual(self.status_of(jid), "QUEUED")
        self.assertNotEqual(self.store.get_job(jid)["app_note"], engine.EXT_QUEUED_NOTE)

    def test_a_job_that_is_nowhere_goes_to_the_extension(self):
        jid = self.strong(1, "Acme Corp")
        with mock.patch.object(engine, "pool_can_apply", return_value=False):      # a site only the extension fills
            self.assertEqual(engine._send(self.store, self.store.get_job(jid), "auto"), "queued")
        self.assertEqual(ext_queue.list(self.store), [jid])

