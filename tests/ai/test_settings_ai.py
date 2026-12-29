"""Settings, AI answers (/settings/ai) through the real server: forms need CSRF, keys are shown masked only and never reach
flashes, events, the log, the diagnostics text, the tracker CSV or any page; Test reports a plain sentence; the /settings card
links here. The providers point at a fake provider on 127.0.0.1 and the offline guard is on."""
from __future__ import annotations

import copy
import html
import re
import unittest
from unittest import mock

from jobwatch import diagnostics, paths
from jobwatch.ai import client, keys, providers
from jobwatch.web.routes import ai as ai_routes
from jobwatch.web.views import _ai as ai_view

from tests.ai.fake_provider import ACCOUNT, KEY_A, KEY_B, FakeProvider, _mock, chat
from tests.web.helpers import WebBase
from tests.web.pages.test_welcome import assert_ledger_page

PAGE = "/settings/ai"


def flash(body: str) -> str:
    m = re.search(r'<div class="flash flash--([a-z]+)" role="status">.*?<p class="flash__text">(.*?)</p>', body, re.S)
    return "%s: %s" % (m.group(1), m.group(2)) if m else ""


class AISettings(WebBase):
    def setUp(self):
        super().setUp()
        self.fake = FakeProvider()
        self.addCleanup(self.fake.close)
        self.addCleanup(_mock.install_offline_guard())
        rows = copy.deepcopy(providers.load())
        rows["groq"]["base_url"] = self.fake.url + "/groq/v1"
        rows["openrouter"]["base_url"] = self.fake.url + "/or/v1"
        p = mock.patch.dict(providers._cache, {"providers": rows})
        p.start()
        self.addCleanup(p.stop)
        client._recent.clear()

    def save(self, slot=1, **fields):
        data = dict({"provider": "groq", "key": KEY_A, "on_form": "1", "on": "1"}, **fields)
        return self.post("/settings/ai/key/%d/save" % slot, data)

    def page(self):
        s, _h, body = self.get(PAGE)
        self.assertEqual(s, 200)
        return body

    def assert_no_key(self, *texts):
        for t in texts:
            for k in (KEY_A, KEY_B, ACCOUNT[:20]):
                self.assertNotIn(k, t)

    def test_empty_page_renders_clean_with_the_note_and_providers(self):
        s, h, body = self.get(PAGE)
        self.assertEqual((s, h.get("Cache-Control")), (200, "no-store"))
        assert_ledger_page(self, body)
        self.assertIn(html.escape(ai_view.NEVER_SENT), body)
        for words in ("work authorisation, visa, pay", "never sent", "Your name, email, phone and address are removed"):
            self.assertIn(words, ai_view.NEVER_SENT)
        self.assertIn('href="https://console.groq.com/keys"', body)
        self.assertIn("Groq&#x27;s terms say it does not train on what you send.", body)
        self.assertIn("Free limits (checked 2026-12-29)", body)
        self.assertLess(body.index("Groq (recommended)"), body.index("Cloudflare Workers AI</option>"))
        self.assertIn('type="password"', body)
        self.assertIn('action="/settings/ai/key/1/save"', body)
        self.assertNotIn('action="/settings/ai/key/1/test"', body, "nothing to test before a key is saved")

    def test_settings_has_the_card_and_nav_entry_but_no_key_field(self):
        body = self.get("/settings")[2]
        self.assertIn('href="#ai"', body)
        self.assertIn('id="ai"', body)
        self.assertIn('href="/settings/ai"', body)
        self.assertNotIn('type="password"', body)
        self.assertNotRegex(body, r"(?i)api key")

    def test_save_shows_the_key_masked_only_and_writes_ai_json(self):
        s, h, _b = self.save(daily_cap="50")
        self.assertEqual((s, h["Location"]), (303, "/settings/ai#ai-key-1"))
        body = self.page()
        self.assertEqual(flash(body), "ok: Saved key 1: Groq, model openai/gpt-oss-120b, at most 50 requests a day. Press Test "
                                      "this key to check it.")
        assert_ledger_page(self, body)
        self.assertIn("••••3333", body)
        self.assertIn("Today: 0 of 50 requests, 0 tokens.", body)
        self.assertIn('action="/settings/ai/key/1/test"', body)
        self.assert_no_key(body)
        self.assertRegex(body, r'<input type="password" value=""')
        self.assertEqual(keys.load()[0]["key"], KEY_A)
        self.assertTrue(paths.ai_path().is_file())

    def test_bad_values_are_refused_with_a_plain_sentence(self):
        self.save(key="has a space")
        self.assertIn("warn: Not saved: That does not look like a Groq key", flash(self.page()))
        self.save(provider="cloudflare", key=KEY_B)
        self.assertIn("Account ID", flash(self.page()))
        self.save()
        self.save(slot=2)
        self.assertIn("already a key for Groq", flash(self.page()))
        self.assertEqual(len(keys.load()), 1)

    def test_test_reports_a_sentence_for_success_and_each_failure(self):
        self.save()
        rows = [((200, {}, chat("ok")), "ok: Groq answered with openai/gpt-oss-120b. This key works."),
                ((401, {}, {"error": {"message": "Invalid API Key " + KEY_A}}),
                 "warn: Groq did not accept the key (HTTP 401). Copy the whole key again from https://console.groq.com/keys, "
                 "paste it and save it."),
                ((404, {}, {}), "warn: Groq does not offer the model openai/gpt-oss-120b to this key. Choose another model (Load "
                                "models lists them) and save it."),
                ((503, {}, ""), "warn: Groq had a problem of its own (HTTP 503).")]
        for reply, want in rows:
            with self.subTest(status=reply[0]):
                self.fake.script("/groq/", reply)
                s, h, _b = self.post("/settings/ai/key/1/test", {})
                self.assertEqual((s, h["Location"]), (303, "/settings/ai#ai-key-1"))
                body = self.page()
                self.assertEqual(flash(body).replace("&#x27;", "'"), want)
                self.assert_no_key(body)
        self.assertEqual(self.store.get_setting(client.USAGE_KEY)["groq"]["requests"], 4)
        self.save(key="")                                   # saving again clears the stop the 401 left
        self.assertEqual(client.status(self.store)[0]["state"], "ready")

    def test_load_models_fills_the_suggestions(self):
        self.save(provider="openrouter", key=KEY_B)
        self.fake.script("/or/v1/models", (200, {}, {"data": [{"id": "globex/tiny:free"}, {"id": "acme/paid"}]}))
        self.post("/settings/ai/key/1/models", {})
        body = self.page()
        self.assertIn("ok: OpenRouter (free models) lists 1 model for this key; 1 takes JSON output", flash(body))
        self.assertIn('<option value="globex/tiny:free">', body)
        self.assertNotIn("acme/paid", body)
        self.assertEqual(self.fake.sent("/or/v1/models")[0]["method"], "GET")

    def test_remove_switch_and_missing_key(self):
        self.save()
        self.save(slot=2, provider="openrouter", key=KEY_B)
        self.post("/settings/ai/key/1/remove", {})
        self.assertIn("Removed key 1 (Groq)", flash(self.page()))
        self.assertEqual([e["provider"] for e in keys.load()], ["openrouter"])
        self.post("/settings/ai/key/2/test", {})
        self.assertEqual(flash(self.page()), "info: No key 2 is saved.")
        s, h, _b = self.post("/settings/ai/switch", {"ai_on": "0"})
        self.assertEqual((s, h["Location"]), (303, "/settings/ai#ai"))
        self.assertFalse(keys.enabled())
        self.assertIn("AI answers are off", flash(self.page()))
        self.assertFalse(client.available(self.store))
        self.post("/settings/ai/switch", {"ai_on": "1"})
        self.assertTrue(client.available(self.store))
        self.assertEqual(self.post("/settings/ai/key/3/save", {})[0], 404)
        self.assertEqual(self.post("/settings/ai/key/1/explode", {})[0], 404)
        self.assertEqual(self.fake.sent(), [], "nothing on this page calls the provider by itself")

    def test_forms_need_csrf(self):
        for path in ("/settings/ai/switch", "/settings/ai/key/1/save", "/settings/ai/key/1/test", "/settings/ai/key/1/models",
                     "/settings/ai/key/2/remove"):
            with self.subTest(path=path):
                self.assertEqual(self.post(path, {"provider": "groq", "key": KEY_A}, token=False)[0], 403)
        self.assertEqual(keys.load(), [])

    def test_keys_never_reach_events_the_log_diagnostics_or_the_tracker(self):
        self.save()
        self.save(slot=2, provider="openrouter", key=KEY_B)
        self.fake.script("/groq/", (401, {}, {"error": {"message": "bad key " + KEY_A}}))
        self.fake.script("/or/", (400, {}, {"error": {"message": "echo " + KEY_B}}))
        r = client.ask_json(self.store, "s", "u", {"type": "object"})
        self.assertFalse(r.ok)
        self.post("/settings/ai/key/1/test", {})
        diagnostics._private_cache["at"] = None
        diagnostics.log_line("warn", "something mentioned " + KEY_A)       # even a careless caller is scrubbed in the log
        job = self.add_job(1, "Backend Engineer")
        self.store.set_application(job, "SUBMITTED", "sent")
        self.store.flush_tracker()
        texts = [r.error, self.page(), self.get("/settings")[2], self.get("/diagnostics")[2],
                 paths.tracker_csv_path().read_text(encoding="utf-8")]
        log = diagnostics.log_path()
        if log.exists():
            texts.append(log.read_text(encoding="utf-8"))
        events = [e["message"] for e in self.store.recent_events(50)]
        self.assertTrue(any("stopped using the Groq key" in m for m in events))
        self.assertIn("something mentioned <private>", texts[-1])
        self.assert_no_key(*(texts + events))

    def test_page_vm_degrades_without_a_saved_model_list(self):
        self.save()
        self.store.set_setting(ai_routes.MODELS_KEY, {"groq": "not a dict"})
        vm = ai_routes.page_vm(self.app)
        self.assertEqual(vm.keys[0].models[:1], ("openai/gpt-oss-120b",))
        self.assertEqual((vm.keys[1].saved, vm.checked), (False, "2026-12-29"))


if __name__ == "__main__":
    unittest.main()
