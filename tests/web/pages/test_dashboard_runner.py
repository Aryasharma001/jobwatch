"""The dashboard's note about what fills forms on this computer: Playwright missing, Playwright present but no Edge / Chrome /
Chromium found, or nothing to say (a browser is there, or a paired extension was heard from lately). Filesystem checks mocked;
nothing is launched or downloaded."""
from __future__ import annotations

import time
import unittest
from unittest import mock

from jobwatch import engine
from jobwatch.ext import pairing
from jobwatch.web.ui.context import Ctx
from jobwatch.web.views import dashboard as dv

from tests.web.helpers import WebBase
from tests.web.pages.test_dashboard import full_vm, text_of

ORIGIN = "chrome-extension://" + "abcdefghijklmnop" * 2
INSTALL = "pip install playwright"
NO_APP = "no Edge or Chrome was found"


class RunnerNoticeView(unittest.TestCase):
    def text(self, **kw):
        return text_of(str(dv.render(Ctx(), full_vm(apply=dv.ApplyState("auto", **kw)))))

    def test_each_case_says_its_own_thing(self):
        t = self.text(browser_missing=True)
        self.assertIn("Playwright, which is not installed", t)
        self.assertNotIn(NO_APP, t)
        t = self.text(browser_missing=True, playwright_found=True)
        self.assertIn(NO_APP, t)
        self.assertIn("python -m playwright install chromium", t)
        self.assertNotIn("not installed", t)
        self.assertNotIn("Playwright", self.text())


class RunnerNoticeRoute(WebBase):
    def page(self, missing, installed):
        with mock.patch.object(engine, "browser_missing", return_value=missing), \
                mock.patch.object(engine, "playwright_installed", return_value=installed):
            return text_of(self.get("/")[2])

    def test_playwright_package_missing(self):
        t = self.page(True, False)
        self.assertIn(INSTALL, t)
        self.assertNotIn(NO_APP, t)

    def test_package_present_but_no_browser_found(self):
        t = self.page(True, True)
        self.assertIn(NO_APP, t)
        self.assertNotIn(INSTALL, t)

    def test_a_browser_on_disk_needs_no_notice(self):
        t = self.page(False, True)
        self.assertNotIn(INSTALL, t)
        self.assertNotIn(NO_APP, t)

    def test_a_paired_extension_heard_from_lately_needs_no_notice(self):
        pairing.redeem(self.store, pairing.mint_code(self.store), ORIGIN)
        self.store.set_setting("ext_seen_at", time.time())
        t = self.page(True, False)
        self.assertNotIn(INSTALL, t)
        self.assertNotIn(NO_APP, t)
        self.store.set_setting("ext_seen_at", time.time() - 3600)
        self.assertIn(INSTALL, self.page(True, False))
