"""No paired extension and no usable browser for jobwatch: the job waits in Needs you with a plain note instead of failing as
No browser, and goes out on its own once the extension pairs or a browser appears. Fictional companies; nothing is submitted."""
from __future__ import annotations

import os
import sys
from types import SimpleNamespace
from unittest import mock

from jobwatch import engine
from jobwatch.ext import health, queue

from tests.ext.test_routing import RoutingBase, pair_store

REAL_BROWSER_MISSING = engine.browser_missing


class BrowserCheck(RoutingBase):
    def spec(self):
        return SimpleNamespace(submodule_search_locations=[os.path.join(self.tmp, "pkg")])

    def check(self, *, spec, paths=(), cache=""):
        env = {"PLAYWRIGHT_BROWSERS_PATH": cache or os.path.join(self.tmp, "none")}
        with mock.patch.object(engine.importlib.util, "find_spec", return_value=spec), \
                mock.patch.object(engine, "_browser_paths", return_value=list(paths)), mock.patch.dict(os.environ, env):
            return REAL_BROWSER_MISSING()

    def test_missing_without_the_playwright_package(self):
        self.assertTrue(self.check(spec=None))

    def test_missing_with_the_package_but_no_chrome_or_chromium_on_disk(self):
        cache = os.path.join(self.tmp, "browsers")
        os.makedirs(os.path.join(cache, "ffmpeg-1"))
        self.assertTrue(self.check(spec=self.spec(), paths=[os.path.join(self.tmp, "no-chrome")], cache=cache))

    def test_present_when_chrome_is_where_playwright_looks(self):
        chrome = os.path.join(self.tmp, "chrome")
        with open(chrome, "w") as f:
            f.write("")
        self.assertFalse(self.check(spec=self.spec(), paths=[chrome]))

    def test_present_when_playwright_downloaded_a_chromium(self):
        cache = os.path.join(self.tmp, "browsers")
        os.makedirs(os.path.join(cache, "chromium-1234"))
        self.assertFalse(self.check(spec=self.spec(), cache=cache))

    def test_the_channel_paths_follow_the_operating_system(self):
        with mock.patch.object(sys, "platform", "darwin"):
            self.assertIn("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome", engine._browser_paths())
        with mock.patch.object(sys, "platform", "linux"):
            self.assertIn("/opt/google/chrome/chrome", engine._browser_paths())
        with mock.patch.object(sys, "platform", "win32"), mock.patch.dict(os.environ, {"PROGRAMFILES": "C:\\Program Files"}):
            self.assertTrue(any(p.endswith("chrome.exe") for p in engine._browser_paths()))

    def test_edge_is_not_a_browser_for_jobwatch_on_any_operating_system(self):
        env = {"LOCALAPPDATA": "C:\\Users\\x\\AppData\\Local", "PROGRAMFILES": "C:\\Program Files",
               "PROGRAMFILES(X86)": "C:\\Program Files (x86)"}
        for platform in ("darwin", "win32", "linux"):
            with mock.patch.object(sys, "platform", platform), mock.patch.dict(os.environ, env):
                found = engine._browser_paths()
            self.assertTrue(any("chrome" in p.lower() for p in found), platform)
            self.assertFalse([p for p in found if "edge" in p.lower() or "msedge" in p.lower()], platform)


class NoRunner(RoutingBase):
    def kick_without_browser(self):
        with mock.patch.object(engine, "browser_missing", return_value=True):
            return self.kick()

    def test_unpaired_without_a_browser_waits_in_needs_you_with_a_plain_note(self):
        jid = self.strong(1, "Acme Corp")
        self.kick_without_browser()
        self.assertEqual((self.status_of(jid), self.note_of(jid)), ("NEEDS_HUMAN", engine.NO_RUNNER_NOTE))
        self.assertEqual(self.rec.calls, [], "no server run is started that can only end as No browser")
        self.assertIn(jid, engine.queue_sets(self.store).needs_you_ids)
        self.kick_without_browser()
        self.assertEqual([r["status"] for r in self.store.application_history(jid)], ["NEEDS_HUMAN"],
                         "a second pass writes nothing more")
        self.assertEqual(self.note_of(jid), engine.NO_RUNNER_NOTE)

    def test_the_job_goes_out_on_its_own_once_a_browser_appears(self):
        jid = self.strong(1, "Acme Corp")
        self.kick_without_browser()
        self.assertEqual(self.status_of(jid), "NEEDS_HUMAN")
        self.kick()
        self.assertEqual(self.rec.order(), [jid])
        self.assertEqual(self.status_of(jid), "SUBMITTED")

    def test_the_job_goes_to_the_extension_once_it_pairs(self):
        jid = self.strong(1, "Acme Corp")
        self.kick_without_browser()
        pair_store(self.store, seen_ago=5)
        self.kick_without_browser()
        self.assertEqual(queue.list(self.store), [jid])
        self.assertEqual((self.status_of(jid), self.note_of(jid)), ("QUEUED", engine.EXT_QUEUED_NOTE))
        self.assertEqual(self.rec.calls, [])

    def test_the_minute_tick_picks_it_up(self):
        jid = self.strong(1, "Acme Corp")
        self.kick_without_browser()
        with mock.patch.object(engine, "setup_checklist", return_value=[]):
            engine.apply_tick(self.store)
            self.assertTrue(engine._kick_lock.acquire(timeout=10))
            engine._kick_lock.release()
        engine.APPLY.wait_idle(10)
        self.assertEqual(self.status_of(jid), "SUBMITTED")

    def test_a_job_that_ended_no_browser_for_want_of_playwright_is_tried_again_when_it_is_there(self):
        jid = self.strong(1, "Acme Corp")
        for _ in range(engine.APPLY_RETRIES + 1):
            self.store.set_application(jid, "QUEUED", "")
            self.store.set_application(jid, "NO_BROWSER", "Playwright is not installed. Run: pip install playwright")
        self.kick_without_browser()
        self.assertEqual(self.status_of(jid), "NO_BROWSER", "without a browser nothing changes")
        self.kick()
        self.assertEqual(self.status_of(jid), "SUBMITTED")

    def test_a_job_you_set_aside_stays_where_it_is(self):
        jid = self.strong(1, "Acme Corp")
        self.kick_without_browser()
        self.store.reject_job(jid, "other")
        self.kick()
        self.assertEqual(self.rec.calls, [])

    def test_paired_but_the_extension_cannot_take_the_page_says_so(self):
        jid = self.strong(1, "Acme Corp")
        pair_store(self.store, seen_ago=5)
        with mock.patch.object(engine._ext_queue, "site_url", return_value=""):
            self.kick_without_browser()
        self.assertEqual((self.status_of(jid), self.note_of(jid)), ("NEEDS_HUMAN", engine.NO_RUNNER_PAGE_NOTE))

    def test_a_full_needs_you_holds_jobs_nothing_can_run(self):
        jid = self.strong(1, "Acme Corp")
        with mock.patch.object(engine, "_needs_count", return_value=engine.NEEDS_QUEUE_CAP):
            r = self.kick_without_browser()
        self.assertFalse(self.status_of(jid))
        self.assertIn("Needs you is full", r["reason"])


class StatusLine(RoutingBase):
    def blockers(self, missing):
        with mock.patch.object(engine, "setup_checklist", return_value=[]), \
                mock.patch.object(engine, "browser_missing", return_value=missing):
            return engine.queue_blockers(self.store, self.profile)

    def test_no_browser_and_no_extension(self):
        self.strong(1, "Acme Corp")
        b = self.blockers(True)
        self.assertEqual(b["code"], "no_browser")
        self.assertIn("pair the browser extension (Settings, Browser extension) or install Playwright", b["text"])

    def test_waiting_for_allow_with_nothing_left_in_the_extension_queue(self):
        pair_store(self.store, seen_ago=5)
        health.mark_need_access(self.store, ["jobs.example.com"], engine.clock())
        self.store.set_setting(health.BEAT_KEY, {"phase": "idle", "host": "", "job": None})
        b = self.blockers(False)
        self.assertEqual(b["code"], "extension")
        self.assertIn("Jobs on jobs.example.com wait in Needs you for site access: click Allow", b["text"])

    def test_waiting_for_allow_while_the_extension_asks_for_it(self):
        pair_store(self.store, seen_ago=5)
        self.store.set_setting(health.BEAT_KEY, {"phase": "permission", "host": "jobs.example.com", "job": 3})
        self.assertEqual(self.blockers(False)["text"],
                         "Extension needs site access for jobs.example.com: click Allow in its popup or side panel.")
