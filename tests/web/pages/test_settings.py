"""Settings (/settings): the sections and their index, checking and alerts, the extension (connect, code, disconnect), the
companies you skip, no key or account fields, events escaped, the run-now actions, and the cut settings gone."""
from __future__ import annotations

import re
import time
import unittest
from types import SimpleNamespace

from jobwatch import paths, scheduler
from jobwatch.web.ui.context import Ctx
from jobwatch.web.views import settings as view

from tests.web.helpers import HOSTILE, WebBase
from tests.web.pages.pagekit import assert_ledger_page, scenario_pages
from tests.web.ui.lint import assert_clean_page, assert_no_injection, hostile

SECRET = "k3y-SECRET-9f8e7d"


def control(body: str, name: str) -> str:
    m = re.search(r'<(input|select|textarea)[^>]*\bname="%s"[^>]*>(.*?</select>)?' % re.escape(name), body, re.S)
    if not m:
        raise AssertionError("no control named %s" % name)
    return m.group(0)


class SettingsScenarios(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pages = scenario_pages(["/settings"])

    def test_every_scenario_renders_clean(self):
        for (sc, _p), (status, _h, body) in self.pages.items():
            with self.subTest(scenario=sc):
                self.assertEqual(status, 200)
                assert_ledger_page(self, body, sc)

    def test_sections_and_hooks(self):
        body = self.pages[("full", "/settings")][2]
        for anchor, _label in view.SECTIONS:
            self.assertIn('href="#%s"' % anchor, body)
            self.assertIn('id="%s"' % anchor, body)
        for action in ("/settings", "/settings/insecure", "/settings/test-alert", "/settings/check-now", "/settings/market-now",
                       "/settings/preflight", "/settings/extension/pair"):
            self.assertIn('action="%s"' % action, body)
        for gone in ("/settings/pacing", "/settings/discovery", "/settings/basic", "/settings/optin", "/settings/linkedin",
                     "/settings/followup", "/settings/extension/routing", "/settings/ai"):
            self.assertNotIn(gone, body)
        self.assertRegex(body, r'<button type="button" class="btn" data-sound-toggle')
        self.assertIn("data-sound-test", body)
        self.assertIn("Preview mode: no network checks.", body)      # last network check
        self.assertIn("&lt;script&gt;", body)                          # the hostile seeded event, escaped
        self.assertIn('class="ledger"', body)


class SettingsView(unittest.TestCase):
    def test_hostile_values_are_escaped(self):
        bad = hostile("s")
        vm = view.settings_vm(None, [{"time": bad, "level": bad, "message": bad}], True, False, (False, bad), bad,
                              suppressed=[(bad, bad)])
        html = view.render(Ctx(token="t", flash=bad), vm)
        assert_clean_page(html)
        assert_no_injection(html)
        self.assertIn("checks SKIPPED", html)
        self.assertIn("Turn certificate checks back ON (safe)", html)

    def test_no_events_is_an_empty_state(self):
        html = view.render(Ctx(), view.settings_vm(None, [], False, True, None, ""))
        self.assertIn("No events yet.", html)
        self.assertIn("No company is skipped.", html)
        self.assertIn("Skip certificate checks (not recommended)", html)
        self.assertIn('class="btn btn--danger"', html)
        self.assertIn("Not connected", html)


class SettingsFlow(WebBase):
    def test_no_key_or_account_fields_anywhere(self):
        body = self.get("/settings")[2]
        self.assertNotIn('type="password"', body)
        self.assertNotRegex(body, r"(?i)adzuna|brave search api|api key")
        self.assertEqual(self.post("/settings/adzuna", {"app_id": "abcd1234", "app_key": SECRET})[0], 404)

    def test_cadence_market_choice_alerts_and_events(self):
        self.store.log_event("warn", f"event {HOSTILE}")
        body = self.get("/settings")[2]
        self.assertIn("Dream companies are read every 5 minutes.", body)
        self.assertEqual(re.findall(r'<option value="(\d+)"', control(body, "market_every_minutes")), ["15", "30", "60"])
        self.assertRegex(control(body, "market_every_minutes"), r'value="15" selected')
        for gone in ('name="interval_minutes"', 'name="market_interval_minutes"', "watchlist"):
            self.assertNotIn(gone, body)
        self.assertNotRegex(body, r"every\s*(?:\(minutes\))?\s*120")
        calls = []
        self.app.scheduler = SimpleNamespace(reschedule=calls.append, status=lambda: {})
        try:
            s, h, _ = self.post("/settings", {"market_every_minutes": "30"})
        finally:
            self.app.scheduler = None
        self.assertEqual((s, h["Location"]), (303, "/settings"))
        self.assertEqual(calls, ["market"], "the next search is planned from the new interval")
        self.assertEqual(self.store.get_setting(scheduler.MARKET_SETTING), 30)
        self.assertFalse(self.store.get_setting("os_alerts", True))          # unticked box means off
        self.assertIn("searched every 30 minutes", self.page_flash())
        for bad in ("45", "5", "abc", ""):
            self.post("/settings", {"market_every_minutes": bad, "os_alerts": "1"})
            self.assertEqual(self.store.get_setting(scheduler.MARKET_SETTING), 30, bad)
        self.assertTrue(self.store.get_setting("os_alerts", False))
        scheduler.add_scan_bytes(self.store, 65_800_000, time.time())
        body = self.get("/settings")[2]
        assert_ledger_page(self, body)
        self.assertRegex(control(body, "market_every_minutes"), r'value="30" selected')
        self.assertIn("Data used by scans today: 65.8 MB", body)
        self.assertRegex(control(body, "os_alerts"), r"\schecked")
        self.assertNotIn(HOSTILE, body)
        self.assertIn(str(paths.home()), body)

    def test_no_scan_yet_today_says_zero(self):
        self.assertIn("Data used by scans today: 0 MB", self.get("/settings")[2])

    def test_extension_code_shown_once_then_disconnect(self):
        s, h, _ = self.post("/settings/extension/pair", {})
        self.assertEqual((s, h["Location"]), (303, "/settings#extension"))
        body = self.get("/settings")[2]
        self.assertIn("Connection code", body)
        self.assertRegex(body, r'class="ext-code__value"[^>]*>\S{6,}<')
        self.assertNotIn("Connection code", self.get("/settings")[2], "single use: shown on the next page only")
        s, h, _ = self.post("/settings/extension/revoke", {})
        self.assertEqual((s, h["Location"]), (303, "/settings#extension"))
        self.assertIn("Extension disconnected", self.page_flash())

    def test_skipped_companies_can_be_let_back_in(self):
        jid = self.add_job(1, "Backend Engineer", company="Globex")
        self.post("/job/%d/not-interested" % jid, {"company": "1", "reason": "company"})
        body = self.get("/settings")[2]
        self.assertIn("Remove Globex", body)
        self.post("/settings/suppressed/remove", {"company": "globex"})
        self.assertIn("Globex is back in: you no longer skip it.", self.page_flash())
        self.assertNotIn("Remove Globex", self.get("/settings")[2])

    def test_actions_and_unknown_action(self):
        s, h, _ = self.post("/settings/test-alert", {"next": "/profile"})
        self.assertEqual((s, h["Location"]), (303, "/profile"))
        self.assertEqual(self.post("/settings/explode", {})[0], 404)
        for gone in ("/settings/pacing", "/settings/linkedin", "/settings/basic", "/settings/optin", "/settings/followup",
                     "/settings/discovery", "/settings/extension/routing"):
            self.assertEqual(self.post(gone, {})[0], 404, gone)
        _s, h, _ = self.post("/settings/market-now", {"next": "//evil.example.com"})
        self.assertEqual(h["Location"], "/")
        self.assertIn("not running", self.page_flash())

    def test_requires_csrf(self):
        for path in ("/settings", "/settings/test-alert", "/settings/extension/pair"):
            self.assertEqual(self.post(path, {}, token=False)[0], 403, path)


if __name__ == "__main__":
    unittest.main()
