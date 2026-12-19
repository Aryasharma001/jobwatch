"""A fresh computer: no Playwright browser, the extension just paired. Jobs go to the extension on their own and the pages say
what is holding them, never "install Playwright" while the extension does the work. Fictional companies, nothing is submitted."""
from __future__ import annotations

import unittest
from unittest import mock

from jobwatch import engine
from jobwatch.ext import health, queue

from tests.ext.test_routing import RoutingBase, pair_store


class NoBrowserBlocker(RoutingBase):
    def blocker(self):
        with mock.patch.object(engine, "browser_missing", return_value=True):
            return engine.queue_blockers(self.store, self.profile)

    def test_unpaired_says_to_pair_the_extension_or_install_a_browser(self):
        b = self.blocker()
        self.assertEqual(b["code"], "no_browser")
        self.assertIn("pair the browser extension", b["text"])
        self.assertIn("Playwright", b["text"])

    def test_a_connected_extension_is_not_reported_as_a_missing_browser(self):
        pair_store(self.store, seen_ago=0)
        jid = self.strong(1, "Acme Corp")
        with mock.patch.object(engine, "browser_missing", return_value=True):
            self.kick()
        self.assertEqual(queue.list(self.store), [jid])
        b = self.blocker()
        self.assertEqual(b["code"], "extension")
        self.assertNotIn("Playwright", b["text"])
        self.assertNotIn("open your browser", b["text"])
        self.assertIn("1 job(s)", b["text"])
        health.mark_need_access(self.store, ["jobs.example.com"], engine.clock())
        self.assertIn("Allow all job sites", self.blocker()["text"])

    def test_a_silent_extension_without_a_browser_says_open_your_browser(self):
        pair_store(self.store, seen_ago=engine.EXT_SILENT_S + 5)
        b = self.blocker()
        self.assertEqual(b["code"], "no_browser")
        self.assertIn("open your browser", b["text"])

    def test_routing_off_without_a_browser_still_says_no_browser(self):
        pair_store(self.store, seen_ago=0)
        self.store.set_setting(health.ROUTING_KEY, False)
        self.assertEqual(self.blocker()["code"], "no_browser")


class AccessBanner(RoutingBase):
    def test_jobs_set_aside_for_site_access_are_named_on_the_pages_until_the_site_is_allowed(self):
        pair_store(self.store, seen_ago=0)
        self.store.set_setting(health.BEAT_KEY, {"phase": "idle", "host": "", "job": 0})
        self.assertEqual(engine.ext_health(self.store)["state"], "ok")
        health.mark_need_access(self.store, ["jobs.example.com"], engine.clock())
        h = engine.ext_health(self.store)
        self.assertEqual((h["state"], h["banner"]), ("access", True))
        self.assertIn("jobs.example.com", h["text"])
        self.assertIn("Allow all job sites", h["text"])
        health.clear_need_access(self.store, "jobs.example.com")
        self.assertEqual(engine.ext_health(self.store)["state"], "ok")


if __name__ == "__main__":
    unittest.main()
