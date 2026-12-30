"""The extension's heartbeat (GET /api/ext/ping), the sites it still needs access to, and the one sentence the pages show
about it. Fictional companies; nothing is ever submitted anywhere."""
from __future__ import annotations

import unittest
from types import SimpleNamespace

from jobwatch import engine
from jobwatch.ext import guard, health, queue

from tests.ext.base import ExtBase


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
        self.ext("GET", "/api/ext/job?id=1")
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

    def test_asking_for_a_job_counts_as_seen(self):
        self.store.set_setting(health.SEEN_KEY, None)
        self.st._beat_written = 0.0
        self.ext("GET", "/api/ext/job?id=1")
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
                                       "The extension needs site access for jobs.example.com: click Allow in its popup"})
        self.beat(phase="running", host="jobs.example.com")
        self.assertEqual(self.text(), {"state": "filling", "text": "The extension is filling a form on jobs.example.com",
                                       "banner": False})
        self.beat(phase="idle")
        self.assertEqual(self.text(), {"state": "ok", "text": "Extension connected", "banner": False})
        self.beat(ago=4 * 60)
        self.assertEqual(self.text(), {"state": "quiet", "text": "Extension last seen 4 min ago", "banner": False})
        self.beat(ago=3 * 3600)
        self.assertEqual(self.text()["text"], "Extension last seen 3 h ago")

    def test_nothing_queued_ever_makes_the_extension_look_late(self):
        self.pair()
        self.store.set_setting(queue.QUEUE_KEY, [self.add_job(1, "Backend Engineer")])
        self.beat(ago=health.WAITING_S + 1)
        self.assertEqual(self.text()["state"], "quiet")
        self.beat(phase="paused")
        self.assertEqual(self.text()["state"], "ok")

    def test_sites_without_access_are_named_until_they_are_allowed(self):
        self.pair()
        self.beat(phase="idle")
        health.mark_need_access(self.store, ["jobs.example.com"], self.clock.t)
        h = self.text()
        self.assertEqual((h["state"], h["banner"]), ("access", True))
        self.assertIn("jobs.example.com", h["text"])
        self.assertIn("Allow all job sites", h["text"])
        health.clear_need_access(self.store, "jobs.example.com")
        self.assertEqual(self.text()["state"], "ok")

    def test_no_health_sentence_names_a_page_or_mode_that_is_gone(self):
        self.pair()
        texts = []
        for phase, host in (("permission", "jobs.example.com"), ("running", "jobs.example.com"), ("idle", ""), ("paused", "")):
            self.beat(phase=phase, host=host)
            texts.append(self.text()["text"])
        health.mark_need_access(self.store, ["jobs.example.com"], self.clock.t)
        self.beat(phase="idle")
        texts.append(self.text()["text"])
        for t in texts:
            self.assertNotRegex(t, r"(?i)needs you|\bauto|automatic|by itself|sign.?in|\bAI\b|routing")

    def test_a_stale_permission_phase_is_not_shown(self):
        self.pair()
        self.beat(ago=health.WAITING_S + 1, phase="permission", host="jobs.example.com")
        self.assertEqual(self.text()["state"], "quiet")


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


class NeedAccess(ExtBase):
    def setUp(self):
        super().setUp()
        self.pair()

    def host_of(self, jid):
        return queue.host(queue.offer_url(self.store.get_job(jid)))

    def test_a_running_beat_or_an_opened_job_on_the_site_clears_it(self):
        a, b = self.add_job(1, "Backend Engineer"), self.add_job(2, "Backend Engineer", token="globex", company="Globex")
        site = self.host_of(a)
        health.mark_need_access(self.store, [site, "boards.example.net"], engine.clock())
        self.ext("GET", "/api/ext/ping?phase=running&host=boards.example.net&job=%d" % a)
        self.assertEqual(list(health.need_access(self.store, engine.clock())), [site])
        self.ext("POST", "/api/ext/result", {"job_id": b, "stage": "opened"})
        self.assertEqual(health.need_access(self.store, engine.clock()), {})

    def test_a_record_older_than_a_day_is_dropped(self):
        now = engine.clock()
        health.mark_need_access(self.store, ["old.example.com"], now - health.NEED_ACCESS_S - 1)
        health.mark_need_access(self.store, ["new.example.com"], now)
        self.assertEqual(list(health.need_access(self.store, now)), ["new.example.com"])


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


if __name__ == "__main__":
    unittest.main()
