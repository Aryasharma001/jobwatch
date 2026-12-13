"""Settings (/settings): grouped sections, pacing incl. the Auto-mode settings (apply_workers, apply_headless, strict_captcha)
against the real engine get_pacing/save_pacing, the Adzuna key never echoed, events escaped, the run-now actions."""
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
        for action in ("/settings", "/settings/pacing", "/settings/adzuna", "/settings/insecure", "/settings/test-alert",
                       "/settings/check-now", "/settings/market-now", "/settings/preflight"):
            self.assertIn('action="%s"' % action, body)
        self.assertRegex(body, r'<button type="button" class="btn" data-sound-toggle')
        self.assertIn("data-sound-test", body)
        self.assertIn("Preview mode: no network checks.", body)      # last network check
        self.assertIn("&lt;script&gt;", body)                          # the hostile seeded event, escaped
        self.assertIn('class="ledger"', body)

    def test_new_pacing_settings_with_engine_defaults(self):
        body = self.pages[("full", "/settings")][2]
        self.assertIn('value="3"', control(body, "apply_workers"))
        self.assertIn('min="1" max="6"', control(body, "apply_workers"))
        self.assertRegex(control(body, "apply_headless"), r'<option value="1" selected>On</option>')
        self.assertRegex(control(body, "strict_captcha"), r'<option value="0" selected>Off</option>')
        for text in ("Applications at the same time", "Run Auto applications in a hidden window",
                     "Never auto-submit a form that embeds any CAPTCHA, even an invisible one"):
            self.assertIn(text, body)


class SettingsView(unittest.TestCase):
    def test_hostile_values_are_escaped(self):
        bad = hostile("s")
        vm = view.settings_vm(None, [{"time": bad, "level": bad, "message": bad}], True, False, (False, bad),
                              {"apply_workers": bad}, {"configured": True, "app_id_masked": bad, "app_key": SECRET}, bad)
        html = view.render(Ctx(token="t", flash=bad), vm)
        assert_clean_page(html)
        assert_no_injection(html)
        self.assertNotIn(SECRET, html)                    # only `configured` and the masked id are ever used
        self.assertIn("checks SKIPPED", html)
        self.assertIn("Turn certificate checks back ON (safe)", html)

    def test_no_events_is_an_empty_state(self):
        html = view.render(Ctx(), view.settings_vm(None, [], False, True, None, None, None, ""))
        self.assertIn("No events yet.", html)
        self.assertIn("not set", html)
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
        self.post("/settings/pacing", {"apply_workers": "9"})
        self.assertIn("between 1 and 6", self.page_flash())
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

    def test_adzuna_key_is_never_echoed(self):
        s, _h, rbody = self.post("/settings/adzuna", {"app_id": "abcd1234", "app_key": SECRET})
        self.assertEqual(s, 303)
        self.assertIn("Adzuna is now on", self.page_flash())
        body = self.get("/settings")[2]
        for leak in (SECRET, "abcd1234"):
            self.assertNotIn(leak, body)
            self.assertNotIn(leak, rbody)
        self.assertIn("ab****", body)
        self.assertIn('value=""', control(body, "app_key"))
        self.assertIn('type="password"', control(body, "app_key"))
        self.assertNotIn(SECRET, str(self.store.recent_events(100)))
        self.post("/settings/adzuna", {"app_id": "bad id!", "app_key": SECRET})
        flash = self.page_flash()
        self.assertIn("ValueError", flash)
        self.assertNotIn(SECRET, flash)
        self.post("/settings/adzuna", {"clear": "1"})
        self.assertIn("Adzuna key removed.", self.page_flash())
        self.assertIn("not set", self.get("/settings")[2])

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
        for path in ("/settings", "/settings/pacing", "/settings/adzuna", "/settings/test-alert"):
            self.assertEqual(self.post(path, {"apply_workers": "2"}, token=False)[0], 403, path)


if __name__ == "__main__":
    unittest.main()
