"""ai/providers.py and data/ai_providers.json: the built-in providers, their checked limits, privacy sentences and key pages."""
from __future__ import annotations

import copy
import json
import unittest

from jobwatch.ai import providers

BUILT_IN = ("groq", "cloudflare", "openrouter", "local", "other")


class Providers(unittest.TestCase):
    def test_the_shipped_file_is_valid(self):
        data = json.loads(providers.DATA.read_text(encoding="utf-8"))
        self.assertEqual(providers.validate(data), [])
        self.assertEqual(tuple(providers.load()), BUILT_IN)
        self.assertEqual(providers.checked(), "2026-12-29")
        self.assertEqual(providers.keys()[0], "groq", "the recommended provider comes first")

    def test_every_provider_says_where_data_goes_and_when_limits_were_checked(self):
        for key, p in providers.load().items():
            with self.subTest(key):
                self.assertEqual(p["limits"]["checked"], "2026-12-30" if key == "openrouter" else "2026-12-29")
                self.assertTrue(p["privacy"].endswith("."))
                self.assertTrue(p["signup_note"])
                if key in ("groq", "cloudflare", "openrouter"):
                    self.assertTrue(p["key_page"].startswith("https://"))
                    self.assertTrue(p["default_model"])
        self.assertEqual(providers.get("groq")["privacy"], "Groq's terms say it does not train on what you send.")
        self.assertEqual(providers.get("groq")["key_page"], "https://console.groq.com/keys")
        self.assertIn("switch off", providers.get("openrouter")["signup_note"])

    def test_limits_from_the_research(self):
        g = providers.get("groq")["limits"]
        self.assertEqual((g["rpm"], g["rpd"], g["tpm"], g["tpd"]), (10, 100, 8000, 200000))
        o = providers.get("openrouter")["limits"]
        self.assertEqual((o["rpm"], o["rpd"]), (20, 50))
        self.assertEqual(providers.model_ids(providers.get("groq")),
                         ["openai/gpt-oss-120b", "openai/gpt-oss-20b", "qwen/qwen3.8-27b"])

    def test_default_caps_and_modes(self):
        self.assertEqual([providers.default_cap(providers.get(k)) for k in BUILT_IN], [80, 24, 40, 1000, 100])
        g = providers.get("groq")
        self.assertEqual(providers.json_mode(g, "openai/gpt-oss-20b"), "json_schema")
        self.assertEqual(providers.json_mode(providers.get("openrouter"), "acme/other:free"), "json_object")
        self.assertEqual(providers.json_mode(providers.get("cloudflare"), "@cf/openai/gpt-oss-120b"), "prompt")

    def test_base_url(self):
        self.assertEqual(providers.base_url({"provider": "groq", "base_url": "https://evil.example.com"}),
                         "https://api.groq.com/openai/v1")
        self.assertEqual(providers.base_url({"provider": "cloudflare", "account_id": "abc123"}),
                         "https://api.cloudflare.com/client/v4/accounts/abc123/ai/v1")
        self.assertEqual(providers.base_url({"provider": "local"}), "http://127.0.0.1:11434/v1")
        self.assertEqual(providers.base_url({"provider": "other", "base_url": "https://api.example.com/v1/"}),
                         "https://api.example.com/v1")

    def test_validate_finds_problems(self):
        data = json.loads(providers.DATA.read_text(encoding="utf-8"))
        bad = copy.deepcopy(data)
        bad["providers"][0]["base_url"] = "http://api.example.com"
        bad["providers"][1]["limits"].pop("checked")
        bad["providers"][2]["json_mode"] = "xml"
        del bad["providers"][3]["privacy"]
        bad["providers"][4]["key"] = "groq"
        problems = providers.validate(bad)
        self.assertEqual(len(problems), 5, problems)
        self.assertEqual(providers.validate({}), ["the file lists no providers"])

    def test_only_the_providers_the_design_allows(self):
        text = providers.DATA.read_text(encoding="utf-8").lower()
        for name in ("gemini", "cohere", "nvidia", "cerebras", "mistral", "hugging", "sambanova"):
            self.assertNotIn(name, text)


if __name__ == "__main__":
    unittest.main()
