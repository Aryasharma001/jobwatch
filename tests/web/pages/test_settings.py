"""Settings (/settings): grouped sections, pacing incl. the Auto-mode settings (apply_workers, apply_headless, strict_captcha)
against the real engine get_pacing/save_pacing, no key or account fields, events escaped, the run-now actions."""
from __future__ import annotations

import re
import unittest

from jobwatch import engine, paths
from jobwatch.web.ui.context import Ctx
from jobwatch.web.views import settings as view

from tests.web.helpers import HOSTILE, WebBase
from tests.web.pages.test_welcome import assert_ledger_page, scenario_pages
from tests.web.ui.lint import assert_clean_page, assert_no_injection, hostile

SECRET = "k3y-SECRET-9f8e7d"


def control(body: str, name: str) -> str:
    m = re.search(r'<(input|select)[^>]*\bname="%s"[^>]*>(.*?</select>)?' % re.escape(name), body, re.S)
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

    def test_grouped_sections_and_hooks(self):
        body = self.pages[("full", "/settings")][2]
        for anchor, _label in view.INDEX:
            self.assertIn('href="#%s"' % anchor, body)
            self.assertIn('id="%s"' % anchor, body)
        for action in ("/settings", "/settings/pacing", "/settings/discovery", "/settings/insecure", "/settings/test-alert",
                       "/settings/check-now", "/settings/market-now", "/settings/preflight"):
            self.assertIn('action="%s"' % action, body)
        self.assertRegex(body, r'<button type="button" class="btn" data-sound-toggle')
        self.assertIn("data-sound-test", body)
        self.assertIn("Preview mode: no network checks.", body)      # last network check
        self.assertIn("&lt;script&gt;", body)                          # the hostile seeded event, escaped
        self.assertIn('class="ledger"', body)

    def test_new_pacing_settings_with_engine_defaults(self):
        body = self.pages[("full", "/settings")][2]
        self.assertIn('value="10"', control(body, "apply_workers"))
        self.assertIn('min="1" max="10"', control(body, "apply_workers"))
        self.assertRegex(control(body, "apply_headless"), r'<option value="1" selected>On</option>')
        self.assertRegex(control(body, "strict_captcha"), r'<option value="0" selected>Off</option>')
        for text in ("Applications at the same time", "Run Auto applications in a hidden window",
                     "Never auto-submit a form that embeds any CAPTCHA, even an invisible one"):
            self.assertIn(text, body)


class SettingsView(unittest.TestCase):
    def test_hostile_values_are_escaped(self):
        bad = hostile("s")
        vm = view.settings_vm(None, [{"time": bad, "level": bad, "message": bad}], True, False, (False, bad),
                              {"apply_workers": bad}, bad)
        html = view.render(Ctx(token="t", flash=bad), vm)
        assert_clean_page(html)
        assert_no_injection(html)
        self.assertIn("checks SKIPPED", html)
        self.assertIn("Turn certificate checks back ON (safe)", html)

    def test_no_events_is_an_empty_state(self):
        html = view.render(Ctx(), view.settings_vm(None, [], False, True, None, None, ""))
        self.assertIn("No events yet.", html)
        self.assertIn("Skip certificate checks (not recommended)", html)
        self.assertIn('class="btn btn--danger"', html)


class SettingsFlow(WebBase):
    def test_pacing_saves_the_new_settings_through_the_engine(self):
        s, h, _ = self.post("/settings/pacing", {"company_cooldown_days": "3", "apply_gap_min": "10", "apply_gap_max": "30",
                                                 "max_apply_per_day": "12", "apply_workers": "5", "apply_headless": "0",
                                                 "strict_captcha": "1"})
        self.assertEqual((s, h["Location"]), (303, "/settings#pacing"))
        self.assertEqual(self.page_flash(), "Pacing saved. It applies to the next applications.")
        p = engine.get_pacing(self.store)
        self.assertEqual({k: p[k] for k in ("company_cooldown_days", "apply_gap_min", "apply_gap_max", "max_apply_per_day",
                                            "apply_workers", "apply_headless", "strict_captcha")},
                         {"company_cooldown_days": 3, "apply_gap_min": 10, "apply_gap_max": 30, "max_apply_per_day": 12,
                          "apply_workers": 5, "apply_headless": 0, "strict_captcha": 1})
        body = self.get("/settings")[2]
        self.assertIn('value="5"', control(body, "apply_workers"))
        self.assertRegex(control(body, "apply_headless"), r'<option value="0" selected>Off</option>')
        self.assertRegex(control(body, "strict_captcha"), r'<option value="1" selected>On</option>')

    def test_pacing_validation(self):
        before = engine.get_pacing(self.store)
        self.post("/settings/pacing", {"apply_workers": "11"})
        self.assertIn("between 1 and 10", self.page_flash())
        self.post("/settings/pacing", {"strict_captcha": "2"})
        self.assertIn("on (1) or off (0)", self.page_flash())
        self.post("/settings/pacing", {"apply_headless": "<b>"})
        self.assertIn("whole numbers", self.page_flash())
        self.post("/settings/pacing", {"apply_gap_min": "90", "apply_gap_max": "10"})
        flash = self.page_flash()
        self.assertIn("Not saved: The shortest gap cannot be longer than the longest gap.", flash)
        self.assertEqual(engine.get_pacing(self.store), before)
        self.post("/settings/pacing", {"apply_workers": "", "apply_headless": "1"})     # blank keeps a value
        self.assertEqual(engine.get_pacing(self.store)["apply_workers"], before["apply_workers"])

    def test_daily_cap_limit_is_10000_on_profile_settings_and_engine(self):
        self.assertEqual(engine.get_pacing(self.store)["max_apply_per_day"], engine.load_profile().max_apply_per_day)
        self.assertIn('max="10000"', control(self.get("/settings")[2], "max_apply_per_day"))
        self.assertIn('max="10000"', control(self.get("/profile")[2], "max_apply_per_day"))
        self.post("/profile", {"yoe": "3", "families": ["backend"], "locations": "Pune", "auto_mode": "off",
                               "max_apply_per_day": "150"})
        self.assertEqual(engine.load_profile().max_apply_per_day, 150)
        body = self.get("/settings")[2]
        tag = control(body, "max_apply_per_day")
        self.assertIn('value="150"', tag)
        self.post("/settings/pacing", {"max_apply_per_day": "10000"})      # the whole form still saves with the Profile value
        self.assertEqual(engine.load_profile().max_apply_per_day, 10000)
        self.post("/settings/pacing", {"max_apply_per_day": "10001"})
        self.assertIn("between 0 and 10000", self.page_flash())
        self.assertEqual(engine.load_profile().max_apply_per_day, 10000)
        self.post("/profile", {"yoe": "3", "families": ["backend"], "locations": "Pune", "auto_mode": "off",
                               "max_apply_per_day": "99999"})
        self.assertEqual(engine.load_profile().max_apply_per_day, 10000)

    def test_no_key_or_account_fields_anywhere(self):
        body = self.get("/settings")[2]
        self.assertNotIn('type="password"', body)
        self.assertNotRegex(body, r"(?i)adzuna|brave search api|api key")
        self.assertEqual(self.post("/settings/adzuna", {"app_id": "abcd1234", "app_key": SECRET})[0], 404)

    def test_intervals_alerts_and_events(self):
        self.store.log_event("warn", f"event {HOSTILE}")
        s, h, _ = self.post("/settings", {"interval_minutes": "30", "market_interval_minutes": "240"})
        self.assertEqual((s, h["Location"]), (303, "/settings"))
        self.assertFalse(self.store.get_setting("os_alerts", True))          # unticked box means off
        body = self.get("/settings")[2]
        assert_ledger_page(self, body)
        self.assertIn('value="30"', control(body, "interval_minutes"))
        self.assertIn('value="240"', control(body, "market_interval_minutes"))
        self.assertNotRegex(control(body, "os_alerts"), r"\schecked")
        self.assertNotIn(HOSTILE, body)
        self.assertIn(str(paths.home()), body)

    def test_actions_and_unknown_action(self):
        s, h, _ = self.post("/settings/test-alert", {"next": "/start"})
        self.assertEqual((s, h["Location"]), (303, "/start"))
        self.assertEqual(self.post("/settings/explode", {})[0], 404)
        self.assertEqual(self.post("/settings/market-now", {"next": "//evil.example.com"})[2], "")
        _s, h, _ = self.post("/settings/market-now", {"next": "//evil.example.com"})
        self.assertEqual(h["Location"], "/")
        self.assertIn("not running", self.page_flash())

    def test_requires_csrf(self):
        for path in ("/settings", "/settings/pacing", "/settings/discovery", "/settings/test-alert"):
            self.assertEqual(self.post(path, {"apply_workers": "2"}, token=False)[0], 403, path)


if __name__ == "__main__":
    unittest.main()
