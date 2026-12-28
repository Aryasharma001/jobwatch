"""The apply loop never idles while eligible jobs remain: a job that needs a person is parked in Needs you, its slot and lease go
free and the next candidate starts; an extension that cannot take jobs does not hold them. Fictional companies, nothing is
submitted anywhere."""
from __future__ import annotations

import time
import unittest
from types import SimpleNamespace
from unittest import mock

from jobwatch import engine
from jobwatch.ext import guard, health, queue
from jobwatch.models import Profile
from jobwatch.scheduler import Scheduler

from tests.ext.base import ExtBase
from tests.ext.test_routing import RoutingBase, pair_store
from tests.web.test_applyqueue import apply_threads, wait_for


class Fallback(RoutingBase):
    def beat(self, phase, *, ago=0, since_ago=0, job=0, host="jobs.example.com"):
        self.store.set_setting(health.BEAT_KEY, {"phase": phase, "host": host, "job": job})
        self.store.set_setting(health.SEEN_KEY, engine.clock() - ago)
        self.store.set_setting("ext_beat_since", engine.clock() - since_ago)

    def test_a_paused_extension_does_not_take_jobs(self):
        jid = self.strong(1, "Acme Corp")
        pair_store(self.store, seen_ago=0)
        self.beat("paused")
        self.assertEqual(engine.ext_route(self.store, {"id": jid}), "silent")
        self.assertEqual(self.kick()["queued"], 1)
        self.assertEqual(queue.list(self.store), [])
        self.assertEqual(self.rec.order(), [jid])
        self.assertEqual(self.status_of(jid), "SUBMITTED")

    def test_a_paused_extension_and_no_browser_says_so(self):
        jid = self.strong(1, "Acme Corp")
        pair_store(self.store, seen_ago=0)
        self.beat("paused")
        with mock.patch.object(engine, "browser_missing", return_value=True):
            self.kick()
        self.assertEqual(self.status_of(jid), "NEEDS_HUMAN")
        self.assertIn("paused", self.note_of(jid))

    def test_jobs_waiting_for_an_extension_that_gets_paused_are_taken_back(self):
        pair_store(self.store, seen_ago=0)
        ids = [self.strong(i, n) for i, n in enumerate(("Acme Corp", "Globex", "Initech"), 1)]
        self.assertEqual(self.kick()["queued"], 3)
        self.assertEqual(sorted(queue.list(self.store)), sorted(ids))
        self.beat("paused")
        self.assertEqual(sorted(engine.reroute_ext_jobs(self.store)), sorted(ids))
        engine.APPLY.wait_idle(10)
        self.assertEqual(queue.list(self.store), [])
        self.assertEqual(sorted(self.rec.order()), sorted(ids))

    def test_a_site_access_wait_that_lasts_hands_the_queue_to_the_server(self):
        pair_store(self.store, seen_ago=0)
        ids = [self.strong(i, n) for i, n in enumerate(("Acme Corp", "Globex", "Initech"), 1)]
        self.assertEqual(self.kick()["queued"], 3)
        working = queue.list(self.store)[0]
        others = sorted(set(ids) - {working})
        self.beat("permission", since_ago=10, job=working)
        self.assertEqual(engine.ext_route(self.store, {"id": others[0]}), "ext")
        self.assertEqual(engine.reroute_ext_jobs(self.store), [])
        self.beat("permission", since_ago=health.STUCK_S + 5, job=working)
        self.assertEqual(engine.ext_route(self.store, {"id": others[0]}), "silent")
        self.assertEqual(sorted(engine.reroute_ext_jobs(self.store)), others)
        engine.APPLY.wait_idle(10)
        self.assertEqual(queue.list(self.store), [working], "the job the extension is filling stays with it")
        self.assertEqual(sorted(self.rec.order()), others)
        self.assertEqual(self.status_of(working), "QUEUED")

    def test_the_job_the_extension_is_filling_is_never_run_by_the_server_too(self):
        jid = self.strong(1, "Acme Corp")
        pair_store(self.store, seen_ago=0)
        self.assertEqual(self.kick()["queued"], 1)
        self.beat("permission", since_ago=health.STUCK_S + 1, job=jid, host="www.google.com")
        self.assertEqual(engine.reroute_ext_jobs(self.store), [])
        self.kick()
        self.assertEqual(self.rec.order(), [])
        self.assertEqual((queue.list(self.store), self.status_of(jid)), ([jid], "QUEUED"))

    def test_a_job_the_extension_holds_a_lease_on_is_not_taken_back(self):
        jid = self.strong(1, "Acme Corp")
        pair_store(self.store, seen_ago=0)
        self.assertEqual(self.kick()["queued"], 1)
        app = SimpleNamespace(store=self.store)
        self.assertTrue(guard.state_for(app).lease(jid))
        self.beat("paused")
        self.assertEqual(engine.reroute_ext_jobs(self.store), [])
        self.assertEqual(self.rec.order(), [])
        self.assertEqual(queue.list(self.store), [jid])

    def test_the_working_job_comes_from_a_fresh_running_or_waiting_beat_only(self):
        pair_store(self.store, seen_ago=0)
        now = engine.clock()
        for phase, ago, want in (("running", 0, 7), ("permission", 0, 7), ("paused", 0, 0), ("idle", 0, 0),
                                 ("running", health.WAITING_S + 5, 0)):
            self.beat(phase, ago=ago, job=7)
            self.assertEqual(health.working_job(self.store, now), want, (phase, ago))

    def test_a_working_extension_keeps_its_jobs(self):
        jid = self.strong(1, "Acme Corp")
        pair_store(self.store, seen_ago=0)
        self.beat("running", since_ago=3600, job=jid)
        self.assertEqual(engine.ext_route(self.store, {"id": jid}), "ext")

    def test_a_pause_nobody_reported_lately_does_not_count(self):
        jid = self.strong(1, "Acme Corp")
        pair_store(self.store, seen_ago=0)
        self.beat("paused", ago=health.WAITING_S + 10)
        self.assertEqual(engine.ext_route(self.store, {"id": jid}), "ext")


class BeatSince(ExtBase):
    def test_the_time_a_phase_began_is_kept_while_it_lasts(self):
        self.pair()
        self.ext("GET", "/api/ext/ping?phase=permission&host=jobs.example.com&job=7")
        began = self.clock.t
        self.assertEqual(self.store.get_setting("ext_beat_since"), began)
        self.clock.t += 45
        self.ext("GET", "/api/ext/ping?phase=permission&host=jobs.example.com&job=7")
        self.assertEqual(self.store.get_setting("ext_beat_since"), began)
        self.clock.t += 5
        self.ext("GET", "/api/ext/ping?phase=running&host=jobs.example.com&job=7")
        self.assertEqual(self.store.get_setting("ext_beat_since"), self.clock.t)


class Offering(ExtBase):
    def setUp(self):
        super().setUp()
        self.pair()
        self.set_mode("auto")

    def queued(self, i, name="Acme Corp"):
        jid = self.add_job(i, "Backend Engineer", token=name.lower().replace(" ", ""), company=name)
        self.store.set_application(jid, "QUEUED", "waiting for the extension")
        queue.add(self.store, jid)
        return jid

    def next_id(self):
        s, _h, b = self.ext("GET", "/api/ext/next")
        self.assertEqual(s, 200, b)
        return (b["job"] or {}).get("id")

    def result(self, jid, stage, note="", **kw):
        s, _h, b = self.ext("POST", "/api/ext/result", dict({"job_id": jid, "stage": stage, "note": note, "confirmation": False}, **kw))
        self.assertEqual(s, 200, b)
        return b

    def test_a_claimed_job_does_not_hold_up_the_ones_behind_it(self):
        a, b = self.queued(1), self.queued(2, "Globex")
        self.assertEqual(self.next_id(), a)
        self.ext("GET", "/api/ext/ping?phase=permission&host=example.com&job=%d" % a)
        self.assertEqual(self.next_id(), b)
        self.assertIsNone(self.next_id())

    def test_a_job_that_needs_you_goes_again_when_it_is_sent_again(self):
        jid = self.queued(1)
        self.assertEqual(self.next_id(), jid)
        self.result(jid, "opened")
        self.result(jid, "needs_human", "first reason")
        self.assertEqual(self.store.get_job(jid)["app_status"], "NEEDS_HUMAN")
        self.assertEqual(queue.list(self.store), [])
        self.store.set_application(jid, "QUEUED", "waiting for the extension")
        queue.add(self.store, jid)
        self.assertEqual(self.next_id(), jid, "a finished run gives its lease back")
        self.result(jid, "opened")
        self.result(jid, "needs_human", "second reason")
        job = self.store.get_job(jid)
        self.assertEqual(job["app_status"], "NEEDS_HUMAN")
        self.assertIn("second reason", job["app_note"])
        self.assertEqual(queue.list(self.store), [], "the second run's result is not ignored, so the job leaves the queue")

    def test_a_failed_job_that_is_retried_reports_its_second_run(self):
        jid = self.queued(1)
        self.assertEqual(self.next_id(), jid)
        self.result(jid, "opened")
        self.result(jid, "failed", "The page did not finish in time.")
        self.assertEqual(self.store.get_job(jid)["app_status"], "ERROR")
        self.store.set_application(jid, "QUEUED", "waiting for the extension")
        queue.add(self.store, jid)
        self.assertEqual(self.next_id(), jid)
        self.result(jid, "opened")
        self.result(jid, "needs_human", "needs a person")
        self.assertEqual(self.store.get_job(jid)["app_status"], "NEEDS_HUMAN")
        self.assertEqual(queue.list(self.store), [])

    def test_a_job_the_extension_cannot_open_is_handed_to_needs_you_and_the_next_is_offered(self):
        bad, good = self.queued(1), self.queued(2, "Globex")
        with self.store._tx() as db:
            db.execute("UPDATE jobs SET source='recruitee', apply_url='http://example.com/x', url='http://example.com/x' WHERE id=?",
                       (bad,))
        self.assertEqual(self.next_id(), good)
        self.assertEqual(self.store.get_job(bad)["app_status"], "NEEDS_HUMAN")
        self.assertNotIn(bad, queue.list(self.store))


class NeedAccess(ExtBase):
    queued, next_id, result = Offering.queued, Offering.next_id, Offering.result

    def setUp(self):
        super().setUp()
        self.pair()
        self.set_mode("auto")

    def host_of(self, jid):
        return queue.host(queue.offer_url(self.store.get_job(jid)))

    def test_a_parked_job_records_the_sites_that_need_access(self):
        jid = self.queued(1)
        self.assertEqual(self.next_id(), jid)
        self.result(jid, "needs_human", "Needs site access", hosts=["www.boards.example.net", "not a host", "jobs.example.org",
                                                                   "four.example.com"])
        want = ["boards.example.net", "jobs.example.org"]
        self.assertEqual(sorted(self.store.get_setting(health.NEED_ACCESS_KEY)), want)
        other = self.queued(2, "Globex")
        self.result(other, "needs_human", "Needs site access", hosts="five.example.com")
        self.assertEqual(sorted(self.store.get_setting(health.NEED_ACCESS_KEY)), want)

    def test_a_running_beat_or_an_opened_job_on_the_site_clears_it(self):
        a, b = self.queued(1), self.queued(2, "Globex")
        site = self.host_of(a)
        health.mark_need_access(self.store, [site, "boards.example.net"], engine.clock())
        self.ext("GET", "/api/ext/ping?phase=running&host=boards.example.net&job=%d" % a)
        self.assertEqual(list(health.need_access(self.store, engine.clock())), [site])
        self.result(b, "opened")
        self.assertEqual(health.need_access(self.store, engine.clock()), {})

    def test_a_record_older_than_a_day_is_dropped(self):
        now = engine.clock()
        health.mark_need_access(self.store, ["old.example.com"], now - health.NEED_ACCESS_S - 1)
        health.mark_need_access(self.store, ["new.example.com"], now)
        self.assertEqual(list(health.need_access(self.store, now)), ["new.example.com"])


class NeedAccessRouting(RoutingBase):
    def test_jobs_on_a_site_that_needs_access_use_the_server_browser(self):
        jid, other = self.strong(1, "Acme Corp"), self.strong(2, "Globex", source="ashby")
        pair_store(self.store, seen_ago=0)
        site = queue.host(queue.offer_url(self.store.get_job(jid)))
        health.mark_need_access(self.store, [site], engine.clock())
        self.assertEqual(engine.ext_route(self.store, {"id": jid}), "")
        self.assertEqual(engine.ext_route(self.store, {"id": other}), "ext")
        self.kick()
        self.assertEqual((self.rec.order(), queue.list(self.store)), ([jid], [other]))
        health.clear_need_access(self.store, site)
        self.assertEqual(engine.ext_route(self.store, {"id": jid}), "ext")

    def test_without_a_browser_such_a_job_still_goes_to_the_extension_which_sets_it_aside_for_the_allow_click(self):
        jid = self.strong(1, "Acme Corp")
        pair_store(self.store, seen_ago=0)
        health.mark_need_access(self.store, [queue.host(queue.offer_url(self.store.get_job(jid)))], engine.clock())
        with mock.patch.object(engine, "browser_missing", return_value=True):
            self.assertEqual(engine.ext_route(self.store, {"id": jid}), "ext")
            self.kick()
            self.assertEqual(engine.reroute_ext_jobs(self.store), [])
        self.assertEqual((self.status_of(jid), self.rec.order(), queue.list(self.store)), ("QUEUED", [], [jid]))
        self.assertEqual(self.note_of(jid), engine.EXT_QUEUED_NOTE)


class Cap(ExtBase):
    def setUp(self):
        super().setUp()
        self.pair()

    def mode(self, mode, cap=1):
        p = Profile(current_title="Engineer", max_apply_per_day=cap)
        engine.set_auto_mode(p, mode)
        engine.save_profile(p)

    def routed(self):
        jid = self.add_job(1, "Backend Engineer")
        self.store.set_application(jid, "QUEUED", "waiting for the extension")
        queue.add(self.store, jid)
        return jid

    def result(self, jid, stage, note="", **kw):
        s, _h, b = self.ext("POST", "/api/ext/result", dict({"job_id": jid, "stage": stage, "note": note, "confirmation": False}, **kw))
        self.assertEqual(s, 200, b)

    def test_a_form_handed_back_in_auto_mode_does_not_use_up_the_daily_cap(self):
        self.mode("auto")
        jid = self.routed()
        for stage in ("opened", "filled", "needs_human"):
            self.result(jid, stage, "Needs your answer: Why us?")
        self.assertEqual(self.store.get_job(jid)["app_status"], "NEEDS_HUMAN")
        self.assertEqual(self.store.applications_today(), 0)
        self.assertFalse(engine.daily_cap_reached(self.store))

    def test_a_filled_form_in_auto_mode_stays_queued_until_the_run_ends(self):
        self.mode("auto")
        jid = self.routed()
        self.result(jid, "opened")
        self.result(jid, "filled", "Filled 3 field(s).")
        self.assertEqual(self.store.get_job(jid)["app_status"], "QUEUED")
        self.assertEqual(queue.list(self.store), [jid])
        self.assertEqual(self.store.applications_today(), 0)
        self.result(jid, "submitted", "Submitted and the page confirmed it.", confirmation=True)
        self.assertEqual(self.store.get_job(jid)["app_status"], "SUBMITTED")
        self.assertEqual(queue.list(self.store), [])
        self.assertEqual(self.store.applications_today(), 1)

    def test_a_filled_form_in_review_mode_still_counts(self):
        self.mode("review")
        jid = self.routed()
        self.result(jid, "opened")
        self.result(jid, "filled", "Filled 3 field(s).")
        self.assertEqual(self.store.get_job(jid)["app_status"], "FILLED")
        self.assertEqual(self.store.applications_today(), 1)


class Refill(ExtBase):
    def setUp(self):
        super().setUp()
        self.pair()
        self.set_mode("auto")
        self.store.set_setting(health.SEEN_KEY, engine.clock())
        # pool_can_apply False: jobs on a site only the extension fills (with a browser, Auto mode sends the others to the pool)
        for p in (mock.patch.object(engine, "setup_checklist", return_value=[]), mock.patch.object(engine, "browser_missing", return_value=False),
                  mock.patch.object(engine, "_ext_kicked_at", 0.0), mock.patch.object(engine, "AUTO_QUEUE_CAP", 1),
                  mock.patch.object(engine, "pool_can_apply", return_value=False)):
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(lambda: self.assertTrue(wait_for(lambda: not apply_threads(), 8)))

    def result(self, jid, stage, note=""):
        s, _h, b = self.ext("POST", "/api/ext/result", {"job_id": jid, "stage": stage, "note": note, "confirmation": False})
        self.assertEqual(s, 200, b)

    def test_a_job_that_needs_you_frees_its_place_and_the_next_one_starts(self):
        a = self.add_job(1, "Backend Engineer", token="acme", company="Acme Corp")
        b = self.add_job(2, "Backend Engineer", token="globex", company="Globex")
        engine.kick_auto_apply(self.store, wait=None)
        first = queue.list(self.store)
        self.assertEqual(len(first), 1)
        done = first[0]
        later = b if done == a else a
        self.assertEqual(self.store.get_job(later)["app_status"], "")
        self.result(done, "opened")
        self.result(done, "needs_human", "Needs site access for example.com")
        self.assertEqual(self.store.get_job(done)["app_status"], "NEEDS_HUMAN")
        self.assertTrue(wait_for(lambda: queue.list(self.store) == [later]), "the freed place is filled at once")
        self.assertEqual(self.store.get_job(later)["app_status"], "QUEUED")


class Window(RoutingBase):
    def test_jobs_beyond_the_candidate_window_are_still_queued(self):
        done = self.strong(1, "Acme Corp", score=99)
        self.store.set_application(done, "SUBMITTED", "ok")
        for i in range(2, 5):
            self.strong(i, "Acme Corp", score=95)
        ready = self.strong(9, "Globex", score=80)
        with mock.patch.object(engine, "CANDIDATE_WINDOW", 3):
            self.assertEqual(self.kick()["queued"], 1)
        self.assertEqual(self.rec.order(), [ready])

    def test_jobs_due_for_a_retry_are_named_when_the_window_is_full_of_waiting_ones(self):
        for i, name in ((1, "Acme Corp"), (2, "Globex")):
            self.assertTrue(queue.add(self.store, self.strong(i, name)))
        retry = self.strong(3, "Initech", score=99)
        self.store.set_application(retry, "QUEUED", "x")
        self.store.set_application(retry, "ERROR", "the page did not load")
        with mock.patch.object(engine, "CANDIDATE_WINDOW", 2):
            r = self.kick()
        self.assertEqual(r["queued"], 0)
        self.assertIn("1 job(s) that stopped earlier will be tried again", r["reason"])


class Tick(RoutingBase):
    def scheduler(self):
        return Scheduler(self.store, load_profile=lambda: self.profile, watch_fn=lambda *a, **k: None, market_fn=lambda *a, **k: None)

    def test_the_periodic_tick_queues_waiting_jobs(self):
        jid = self.strong(1, "Acme Corp")
        self.assertEqual(self.status_of(jid), "")
        self.scheduler()._step()
        self.assertTrue(wait_for(lambda: self.status_of(jid) == "SUBMITTED"), "nothing else asked for a queueing pass")

    def test_the_tick_does_nothing_while_applying_is_off(self):
        jid = self.strong(1, "Acme Corp")
        off = Profile()
        engine.set_auto_mode(off, "off")
        engine.save_profile(off)
        self.scheduler()._step()
        time.sleep(0.2)
        self.assertEqual(self.status_of(jid), "")
        self.assertEqual(self.rec.calls, [])

    def test_the_tick_runs_about_once_a_minute(self):
        s = self.scheduler()
        with mock.patch.object(engine, "apply_tick") as tick, mock.patch.object(engine, "reroute_ext_jobs"):
            s._step()
            s._step()
        self.assertEqual(tick.call_count, 1)

    def test_a_long_watch_cycle_does_not_stop_the_tick(self):
        s = self.scheduler()
        seen = []

        def watch(store, profile, *, should_stop=None, on_progress=None):
            s._ext_sweep_at = 0.0
            on_progress(1, 2)
            seen.append(True)

        s._watch = watch
        with mock.patch.object(engine, "apply_tick") as tick, mock.patch.object(engine, "reroute_ext_jobs"):
            s._ext_sweep_at = time.time() + 3600
            s._run("watch")
        self.assertEqual((seen, tick.call_count), ([True], 1))


if __name__ == "__main__":
    import unittest
    unittest.main()


class StateRegistry(unittest.TestCase):
    def test_a_state_is_forgotten_with_its_app(self):
        import gc

        store = SimpleNamespace()
        app = SimpleNamespace(store=store)
        guard.state_for(app)
        self.assertIn(id(store), guard._by_store)
        del app
        gc.collect()
        self.assertNotIn(id(store), guard._by_store)
