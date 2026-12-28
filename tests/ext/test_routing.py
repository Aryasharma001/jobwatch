"""Automatic jobs go to the paired extension: routing, the heartbeat, the silent-extension fallback, the sweeper and the banner.
Fake apply API and fictional companies; nothing is ever submitted anywhere."""
from __future__ import annotations

import json
import unittest
from unittest import mock

from jobwatch import engine
from jobwatch.ext import guard, health, pairing, queue

from tests.ext.base import ExtBase
from tests.web.test_applyqueue import QueueBase, apply_threads, wait_for


def pair_store(store, seen_ago=None):
    store.set_setting(pairing.TOKEN_KEY, "hash")
    store.set_setting(pairing.ORIGIN_KEY, "chrome-extension://" + "a" * 32)
    if seen_ago is not None:
        store.set_setting(health.SEEN_KEY, engine.clock() - seen_ago)


class RoutingBase(QueueBase):
    def setUp(self):
        super().setUp()
        self.profile = self.auto_profile(cap=5)
        engine.save_profile(self.profile)
        p = mock.patch.object(engine, "browser_missing", return_value=False)
        p.start()
        self.addCleanup(p.stop)
        # the extension lane: these jobs are on a site jobwatch's own browser cannot fill (engine.pool_can_apply), so in Auto mode a
        # paired extension takes them; with a browser, a job the pool can fill goes to the pool (tests/web/test_wire_routing.py)
        q = mock.patch.object(engine, "pool_can_apply", return_value=False)
        q.start()
        self.addCleanup(q.stop)

    def kick(self):
        r = engine.kick_auto_apply(self.store, self.profile, wait=None)
        engine.APPLY.wait_idle(10)
        return r

    def note_of(self, jid):
        return self.store.get_job(jid)["app_note"]


class Routing(RoutingBase):
    def test_paired_auto_job_goes_to_ext_queue(self):
        jid = self.strong(1, "Acme Corp")
        pair_store(self.store, seen_ago=10)
        self.assertEqual(self.kick()["queued"], 1)
        self.assertEqual(queue.list(self.store), [jid])
        self.assertEqual((self.status_of(jid), self.note_of(jid)), ("QUEUED", "waiting for the extension"))
        self.assertEqual(self.rec.calls, [])
        self.assertEqual(engine.APPLY.live_ids(), set())
        sets = engine.queue_sets(self.store)
        self.assertEqual((sets.queued_ids, sets.stalled_ids), ((jid,), ()))

    def test_review_mode_job_goes_to_ext_queue_too(self):
        jid = self.strong(1, "Acme Corp")
        pair_store(self.store, seen_ago=0)
        self.profile = self.auto_profile(cap=5, mode="review")
        engine.save_profile(self.profile)
        self.assertEqual(self.kick()["queued"], 1)
        self.assertEqual(queue.list(self.store), [jid])

    def test_unpaired_auto_job_uses_server_runner(self):
        jid = self.strong(1, "Acme Corp")
        self.assertEqual(self.kick()["queued"], 1)
        self.assertEqual(queue.list(self.store), [])
        self.assertEqual(self.rec.order(), [jid])
        self.assertEqual(self.status_of(jid), "SUBMITTED")

    def test_silent_extension_falls_back_to_server_runner_then_needs_you(self):
        jid = self.strong(1, "Acme Corp")
        pair_store(self.store, seen_ago=engine.EXT_SILENT_S + 5)
        self.assertEqual(engine.ext_route(self.store, {"id": jid}), "silent")
        self.assertEqual(self.kick()["queued"], 1)
        self.assertEqual(queue.list(self.store), [])
        self.assertEqual(self.status_of(jid), "SUBMITTED")
        self.assertEqual(self.rec.order(), [jid])
        other = self.strong(2, "Globex")
        with mock.patch.object(engine, "browser_missing", return_value=True):
            self.kick()
        self.assertEqual(self.status_of(other), "NEEDS_HUMAN")
        self.assertEqual(self.note_of(other), "the browser extension has not responded: open your browser")
        self.assertEqual(queue.list(self.store), [])
        self.assertEqual(self.rec.order(), [jid])

    def test_just_inside_the_silence_limit_still_routes_to_the_extension(self):
        pair_store(self.store, seen_ago=engine.EXT_SILENT_S - 5)
        jid = self.strong(1, "Acme Corp")
        self.assertEqual(engine.ext_route(self.store, {"id": jid}), "ext")

    def test_never_seen_but_just_started_counts_as_alive_when_jobwatch_has_no_browser_of_its_own(self):
        jid = self.strong(1, "Acme Corp")
        pair_store(self.store)
        with mock.patch.object(engine, "browser_missing", return_value=True):
            self.assertEqual(engine.ext_route(self.store, {"id": jid}), "silent")
            engine.ext_startup(self.store)
            self.assertEqual(engine.ext_route(self.store, {"id": jid}), "ext")
            with mock.patch.object(engine, "clock", lambda: engine.time.time() + engine.EXT_SILENT_S + 5):
                self.assertEqual(engine.ext_route(self.store, {"id": jid}), "silent")

    def test_never_heard_since_the_start_applies_in_jobwatchs_own_browser_at_once(self):
        jid = self.strong(1, "Acme Corp")
        pair_store(self.store)
        engine.ext_startup(self.store)
        self.assertEqual(engine.ext_route(self.store, {"id": jid}), "silent")
        self.assertEqual(self.kick()["queued"], 1)
        self.assertEqual(queue.list(self.store), [])
        self.assertEqual(self.rec.order(), [jid])

    def test_heard_just_before_the_start_still_goes_to_the_extension(self):
        jid = self.strong(1, "Acme Corp")
        pair_store(self.store, seen_ago=20)
        engine.ext_startup(self.store)
        self.assertEqual(engine.ext_route(self.store, {"id": jid}), "ext")

    def test_ext_routing_toggle_off(self):
        jid = self.strong(1, "Acme Corp")
        pair_store(self.store, seen_ago=0)
        self.store.set_setting(health.ROUTING_KEY, False)
        self.assertEqual(engine.ext_route(self.store, {"id": jid}), "")
        self.assertEqual(self.kick()["queued"], 1)
        self.assertEqual(queue.list(self.store), [])
        self.assertEqual(self.rec.order(), [jid])

    def test_sites_the_extension_may_not_take_use_the_server_runner(self):
        jid = self.strong(1, "Acme Corp")
        pair_store(self.store, seen_ago=0)
        with self.store._tx() as db:
            db.execute("UPDATE jobs SET apply_url='https://www.linkedin.com/jobs/view/1', url='https://www.linkedin.com/jobs/view/1'"
                       " WHERE id=?", (jid,))
        self.assertEqual(engine.ext_route(self.store, {"id": jid}), "")

    def test_a_job_is_not_queued_for_the_extension_twice(self):
        jid = self.strong(1, "Acme Corp")
        pair_store(self.store, seen_ago=0)
        row = self.store.get_job(jid)
        self.assertEqual(engine._send(self.store, row, "auto"), "queued")
        self.assertEqual(engine._send(self.store, row, "auto"), "")
        self.assertEqual(queue.list(self.store), [jid])

    def test_ext_jobs_count_toward_daily_cap(self):
        self.profile = self.auto_profile(cap=2)
        engine.save_profile(self.profile)
        pair_store(self.store, seen_ago=0)
        done = self.strong(1, "Done Co")
        self.store.set_application(done, "SUBMITTED", "ok")
        a, b = self.strong(2, "Acme Corp", score=95), self.strong(3, "Globex", score=90)
        self.assertEqual(engine._remaining_today(self.store, self.profile), 1)
        self.assertEqual(self.kick()["queued"], 1)
        self.assertEqual(queue.list(self.store), [a])
        self.assertEqual(engine._remaining_today(self.store, self.profile), 0)
        self.assertEqual(self.status_of(b), "")
        self.assertEqual(engine.apply_stats(self.store)["waiting"], 1)

    def test_ext_jobs_take_room_in_the_apply_queue(self):
        pair_store(self.store, seen_ago=0)
        before = engine._room(self.store, self.profile)
        self.store.set_setting(queue.QUEUE_KEY, [self.strong(1, "Acme Corp"), self.strong(2, "Globex")])
        self.assertEqual(engine._room(self.store, self.profile), before - 2)

    def test_orphan_ext_queued_recovered(self):
        orphan, held = self.strong(1, "Acme Corp"), self.strong(2, "Globex")
        for j in (orphan, held):
            self.store.set_application(j, "QUEUED", "waiting for the extension")
        queue.add(self.store, held)
        self.assertEqual(engine.queue_sets(self.store).stalled_ids, (orphan,))
        self.assertEqual(engine.recover_interrupted(self.store), [orphan])
        self.assertEqual(self.status_of(orphan), "ERROR")
        self.assertEqual(self.status_of(held), "QUEUED")
        self.assertEqual(queue.list(self.store), [held])
        queue.remove(self.store, held)
        self.assertEqual(engine.queue_sets(self.store).stalled_ids, (held,))

    def test_manual_send_is_not_taken_back_by_the_sweeper(self):
        jid = self.strong(1, "Acme Corp")
        self.store.set_application(jid, "NEEDS_HUMAN", "2 question(s)")
        queue.add(self.store, jid)
        pair_store(self.store, seen_ago=engine.EXT_SILENT_S + 60)
        self.assertEqual(engine.reroute_ext_jobs(self.store), [])
        self.assertEqual(queue.list(self.store), [jid])


class Sweeper(RoutingBase):
    def routed(self, *names):
        pair_store(self.store, seen_ago=0)
        ids = [self.strong(i, n) for i, n in enumerate(names, 1)]
        self.assertEqual(self.kick()["queued"], len(ids))
        self.assertEqual(sorted(queue.list(self.store)), sorted(ids))
        return ids

    def test_silent_extension_gets_its_jobs_back(self):
        a, b = self.routed("Acme Corp", "Globex")
        self.store.set_setting(health.SEEN_KEY, engine.clock() - engine.EXT_SILENT_S - 1)
        self.assertEqual(sorted(engine.reroute_ext_jobs(self.store)), sorted([a, b]))
        engine.APPLY.wait_idle(10)
        self.assertEqual(queue.list(self.store), [])
        self.assertEqual(sorted(self.rec.order()), sorted([a, b]))
        self.assertEqual([self.status_of(a), self.status_of(b)], ["SUBMITTED", "SUBMITTED"])

    def test_silent_extension_and_no_browser_leaves_the_jobs_for_you(self):
        (a,) = self.routed("Acme Corp")
        self.store.set_setting(health.SEEN_KEY, engine.clock() - engine.EXT_SILENT_S - 1)
        with mock.patch.object(engine, "browser_missing", return_value=True):
            self.assertEqual(engine.reroute_ext_jobs(self.store), [a])
        self.assertEqual((self.status_of(a), self.note_of(a)),
                         ("NEEDS_HUMAN", "the browser extension has not responded: open your browser"))
        self.assertEqual(queue.list(self.store), [])

    def test_a_heard_extension_keeps_its_jobs(self):
        (a,) = self.routed("Acme Corp")
        self.assertEqual(engine.reroute_ext_jobs(self.store), [])
        self.assertEqual(queue.list(self.store), [a])
        self.assertEqual(self.rec.calls, [])

    def test_switching_routing_off_takes_the_jobs_back(self):
        (a,) = self.routed("Acme Corp")
        self.store.set_setting(health.ROUTING_KEY, False)
        self.assertEqual(engine.reroute_ext_jobs(self.store), [a])
        engine.APPLY.wait_idle(10)
        self.assertEqual(self.rec.order(), [a])

    def test_the_scheduler_tick_runs_the_sweeper(self):
        from jobwatch.scheduler import Scheduler
        s = Scheduler(self.store, load_profile=lambda: self.profile, watch_fn=lambda *a, **k: None, market_fn=lambda *a, **k: None)
        with mock.patch.object(engine, "reroute_ext_jobs") as sweep:
            s._step()
            s._step()
        self.assertEqual(sweep.call_count, 1)

    def test_a_queueing_pass_runs_the_sweeper(self):
        (a,) = self.routed("Acme Corp")
        self.store.set_setting(health.SEEN_KEY, engine.clock() - engine.EXT_SILENT_S - 1)
        self.kick()
        self.assertEqual(queue.list(self.store), [])
        self.assertEqual(self.rec.order(), [a])


class Refill(RoutingBase):
    def test_refill_is_throttled(self):
        with mock.patch.object(engine, "kick_auto_apply") as kick, mock.patch.object(engine, "_ext_kicked_at", 0.0):
            engine.ext_refill(self.store)
            engine.ext_refill(self.store)
            self.assertEqual(kick.call_count, 1)
            real = engine.clock
            with mock.patch.object(engine, "clock", lambda: real() + engine.EXT_REFILL_EVERY_S + 1):
                engine.ext_refill(self.store)
            self.assertEqual(kick.call_count, 2)

    def tearDown(self):
        super().tearDown()
        self.assertTrue(wait_for(lambda: not apply_threads(), 8))


class Heartbeat(ExtBase):
    def setUp(self):
        super().setUp()
        self.pair()
        self.writes = []
        real = self.store.set_setting
        self.store.set_setting = lambda k, v: (self.writes.append((k, v)) if k in (health.SEEN_KEY, health.BEAT_KEY) else None,
                                               real(k, v))[1]

    def test_ping_records_last_seen_and_phase(self):
        s, _h, b = self.ext("GET", "/api/ext/ping?phase=permission&host=jobs.example.com&job=7")
        self.assertEqual((s, b["ok"]), (200, True))
        self.assertEqual(self.store.get_setting(health.SEEN_KEY), self.clock.t)
        self.assertEqual(self.store.get_setting(health.BEAT_KEY), {"phase": "permission", "host": "jobs.example.com", "job": 7})
        self.assertEqual(health.health(self.store, self.clock.t)["state"], "permission")

    def test_the_last_seen_time_is_written_at_most_every_30_seconds(self):
        self.ext("GET", "/api/ext/ping?phase=idle")
        n = len(self.writes)
        self.clock.t += 10
        self.ext("GET", "/api/ext/ping?phase=idle")
        self.ext("GET", "/api/ext/next")
        self.assertEqual(len(self.writes), n)
        self.assertEqual(self.st.seen, self.clock.t)
        self.clock.t += 25
        self.ext("GET", "/api/ext/ping?phase=idle")
        self.assertGreater(len(self.writes), n)
        self.assertEqual(self.store.get_setting(health.SEEN_KEY), self.clock.t)

    def test_a_changed_phase_is_written_at_once(self):
        self.ext("GET", "/api/ext/ping?phase=idle")
        self.clock.t += 1
        self.ext("GET", "/api/ext/ping?phase=running&host=jobs.example.com&job=3")
        self.assertEqual(self.store.get_setting(health.BEAT_KEY)["phase"], "running")

    def test_a_ping_without_parameters_still_counts_as_seen(self):
        s, _h, _b = self.ext("GET", "/api/ext/ping")
        self.assertEqual(s, 200)
        self.assertEqual(self.store.get_setting(health.SEEN_KEY), self.clock.t)

    def test_next_and_pairing_count_as_seen(self):
        self.store.set_setting(health.SEEN_KEY, None)
        self.st._beat_written = 0.0
        self.ext("GET", "/api/ext/next")
        self.assertEqual(self.store.get_setting(health.SEEN_KEY), self.clock.t)

    def test_pairing_records_the_first_sighting(self):
        self.store.set_setting(health.SEEN_KEY, None)
        self.st._beat_written = 0.0
        self.pair()
        self.assertEqual(self.store.get_setting(health.SEEN_KEY), self.clock.t)

    def test_ping_rejects_bad_host_param(self):
        before = self.store.get_setting(health.SEEN_KEY)
        for q in ("phase=idle&host=evil.com/x", "phase=idle&host=localhost", "phase=idle&host=10.0.0.1",
                  "phase=idle&host=a%20b.com", "phase=idle&host=" + "a" * 300 + ".com", "phase=idle&host=*.example.com",
                  "phase=idle&host=jobs.example.com:8443", "phase=bogus", "phase=Idle", "phase=idle&job=abc", "phase=idle&job=-1",
                  "phase=idle&job=1%3B2", "host=jobs.example.com"):
            with self.subTest(q=q):
                s, _h, b = self.ext("GET", "/api/ext/ping?" + q)
                self.assertEqual(s, 400, b)
        self.assertEqual(self.store.get_setting(health.SEEN_KEY), before)
        self.assertIsNone(self.store.get_setting(health.BEAT_KEY))

    def test_ping_renews_the_lease_of_the_job_in_hand(self):
        jid = self.add_job(1, "Backend Engineer")
        queue.add(self.store, jid)
        self.assertEqual(self.ext("GET", "/api/ext/next")[2]["job"]["id"], jid)
        for _ in range(4):
            self.clock.t += 60
            self.ext("GET", "/api/ext/ping?phase=permission&host=job-boards.greenhouse.io&job=%d" % jid)
            self.assertIsNone(self.ext("GET", "/api/ext/next")[2]["job"])
        self.clock.t += guard.LEASE_S + 1
        self.assertEqual(self.ext("GET", "/api/ext/next")[2]["job"]["id"], jid)

    def test_an_abandoned_claim_is_offered_again_after_the_short_lease(self):
        self.assertLessEqual(guard.LEASE_S, 180)
        jid = self.add_job(1, "Backend Engineer")
        queue.add(self.store, jid)
        self.ext("GET", "/api/ext/next")
        self.clock.t += guard.LEASE_S + 1
        self.assertEqual(self.ext("GET", "/api/ext/next")[2]["job"]["id"], jid)

    def test_a_restart_does_not_hand_a_job_in_hand_to_the_extension_again(self):
        jid = self.add_job(1, "Backend Engineer")
        queue.add(self.store, jid)
        self.ext("GET", "/api/ext/next")
        self.st.leases.clear()
        self.ext("GET", "/api/ext/ping?phase=running&host=job-boards.greenhouse.io&job=%d" % jid)
        self.assertIsNone(self.ext("GET", "/api/ext/next")[2]["job"])

    def test_a_dismissed_job_is_not_handed_out(self):
        jid = self.add_job(1, "Backend Engineer")
        queue.add(self.store, jid)
        self.store.set_job_state(jid, "dismissed")
        self.assertIsNone(self.ext("GET", "/api/ext/next")[2]["job"])
        self.assertEqual(queue.list(self.store), [])

    def test_a_final_result_of_a_routed_job_asks_for_a_refill(self):
        jid = self.add_job(1, "Backend Engineer")
        self.store.set_application(jid, "QUEUED", "waiting for the extension")
        queue.add(self.store, jid)
        with mock.patch.object(engine, "ext_refill") as refill:
            self.ext("POST", "/api/ext/result", {"job_id": jid, "stage": "opened"})
            self.assertEqual(refill.call_count, 0)
            self.ext("POST", "/api/ext/result", {"job_id": jid, "stage": "filled", "note": "ok"})
            self.assertEqual(refill.call_count, 1)

    def test_a_result_of_a_job_you_sent_yourself_asks_for_nothing(self):
        jid = self.add_job(1, "Backend Engineer")
        self.store.set_application(jid, "NEEDS_HUMAN", "2 question(s)")
        queue.add(self.store, jid)
        with mock.patch.object(engine, "ext_refill") as refill:
            self.ext("POST", "/api/ext/result", {"job_id": jid, "stage": "filled", "note": "ok"})
        self.assertEqual(refill.call_count, 0)


class HealthTexts(ExtBase):
    def beat(self, ago=0, phase="idle", host="", job=0):
        self.store.set_setting(health.SEEN_KEY, self.clock.t - ago)
        self.store.set_setting(health.BEAT_KEY, {"phase": phase, "host": host, "job": job})

    def text(self):
        return health.health(self.store, self.clock.t)

    def test_ext_health_texts(self):
        self.assertEqual(self.text(), {"state": "unpaired", "text": "Not paired", "banner": False})
        self.pair()
        self.assertEqual(self.text()["state"], "ok")
        self.store.set_setting(health.SEEN_KEY, None)
        self.assertEqual((self.text()["state"], self.text()["banner"]), ("unseen", False))
        self.beat(phase="permission", host="jobs.example.com")
        self.assertEqual(self.text(), {"state": "permission", "banner": True, "text":
                                       "Extension needs site access for jobs.example.com: click Allow in its popup or side panel"})
        self.beat(phase="running", host="jobs.example.com")
        self.assertEqual(self.text(), {"state": "filling", "text": "Extension is filling jobs.example.com", "banner": True})
        self.beat(phase="idle")
        self.assertEqual(self.text(), {"state": "ok", "text": "Extension connected", "banner": False})
        self.beat(ago=4 * 60)
        self.assertEqual(self.text(), {"state": "quiet", "text": "Extension last seen 4 min ago", "banner": False})
        self.beat(ago=3 * 3600)
        self.assertEqual(self.text()["text"], "Extension last seen 3 h ago")

    def test_waiting_when_the_queue_is_not_empty_and_the_extension_is_quiet(self):
        self.pair()
        self.store.set_setting(queue.QUEUE_KEY, [self.add_job(1, "Backend Engineer")])
        self.beat(ago=60)
        self.assertEqual(self.text()["state"], "ok")
        self.beat(ago=health.WAITING_S + 1)
        self.assertEqual(self.text(), {"state": "waiting", "text": "Waiting for the extension: open your browser", "banner": True})
        self.beat(phase="paused")
        self.assertEqual(self.text()["state"], "paused")

    def test_a_stale_permission_phase_is_not_shown(self):
        self.pair()
        self.beat(ago=health.WAITING_S + 1, phase="permission", host="jobs.example.com")
        self.assertEqual(self.text()["state"], "quiet")


class Pages(ExtBase):
    def setUp(self):
        super().setUp()
        self.pair()
        self.jid = self.add_job(1, "Backend Engineer")
        self.store.set_application(self.jid, "QUEUED", "waiting for the extension")
        queue.add(self.store, self.jid)

    def silent(self, ago=200):
        self.store.set_setting(health.SEEN_KEY, engine.clock() - ago)

    def test_banner_on_applications_needs_you_and_dashboard(self):
        self.silent()
        for path in ("/applications", "/needs-you", "/"):
            with self.subTest(path=path):
                s, _h, body = self.get(path)
                self.assertEqual(s, 200)
                self.assertIn("Waiting for the extension: open your browser", body)
                self.assertEqual(body.count("status-card__act"), 1)

    def test_no_banner_when_the_extension_is_heard_from_or_unpaired(self):
        self.silent(ago=5)
        for path in ("/applications", "/needs-you", "/"):
            self.assertNotIn("Waiting for the extension", self.get(path)[2])
        pairing.revoke(self.store)
        self.silent()
        for path in ("/applications", "/needs-you", "/"):
            self.assertNotIn("Waiting for the extension", self.get(path)[2])

    def test_permission_banner_names_the_host(self):
        self.store.set_setting(health.SEEN_KEY, engine.clock())
        self.store.set_setting(health.BEAT_KEY, {"phase": "permission", "host": "job-boards.greenhouse.io", "job": self.jid})
        body = self.get("/applications")[2]
        self.assertIn("Extension needs site access for job-boards.greenhouse.io: click Allow in its popup or side panel", body)

    def test_the_queued_row_carries_the_status_as_its_note(self):
        self.silent()
        body = self.get("/applications?status=QUEUED")[2]
        self.assertEqual(body.count("Waiting for the extension: open your browser"), 2)

    def test_settings_shows_the_connection_and_the_routing_switch(self):
        self.silent(ago=240)
        self.assertIn("Waiting for the extension: open your browser", self.get("/settings")[2])
        queue.remove(self.store, self.jid)
        body = self.get("/settings")[2]
        self.assertIn("Extension last seen 4 min ago", body)
        self.assertIn("Turn routing off", body)
        s, _h, _b = self.post("/settings/extension/routing", {"enabled": "0"})
        self.assertEqual(s, 303)
        self.assertIs(self.store.get_setting(health.ROUTING_KEY), False)
        self.assertIn("Turn routing on", self.get("/settings")[2])
        self.post("/settings/extension/routing", {"enabled": "1"})
        self.assertIs(self.store.get_setting(health.ROUTING_KEY), True)

    def test_switching_routing_off_reroutes_waiting_jobs(self):
        with mock.patch.object(engine, "reroute_ext_jobs") as sweep:
            self.post("/settings/extension/routing", {"enabled": "0"})
        self.assertEqual(sweep.call_count, 1)

    def test_revoking_reroutes_waiting_jobs(self):
        with mock.patch.object(engine, "reroute_ext_jobs") as sweep:
            self.post("/settings/extension/revoke")
        self.assertEqual(sweep.call_count, 1)


if __name__ == "__main__":
    unittest.main()
