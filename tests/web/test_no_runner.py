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

    def test_a_job_you_set_aside_stays_where_it_is(self):
        jid = self.strong(1, "Acme Corp")
        self.kick_without_browser()
        self.store.reject_job(jid, "other")
        self.kick()
        self.assertEqual(self.rec.calls, [])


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

    def test_waiting_for_allow_after_a_tab_needed_site_access(self):
        pair_store(self.store, seen_ago=5)
        health.mark_need_access(self.store, ["jobs.example.com"], engine.clock())
        self.store.set_setting(health.BEAT_KEY, {"phase": "idle", "host": "", "job": None})
        b = self.blockers(False)
        self.assertEqual(b["code"], "extension")
        self.assertIn("The extension needs site access for jobs.example.com: click Allow all job sites (or Allow)", b["text"])

    def test_waiting_for_allow_while_the_extension_asks_for_it(self):
        pair_store(self.store, seen_ago=5)
        self.store.set_setting(health.BEAT_KEY, {"phase": "permission", "host": "jobs.example.com", "job": 3})
        self.assertEqual(self.blockers(False)["text"],
                         "The extension needs site access for jobs.example.com: click Allow in its popup.")
