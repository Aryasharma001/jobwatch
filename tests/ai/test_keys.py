"""ai/keys.py: ai.json in the data folder, at most two keys of different providers, written atomically, masked on pages."""
from __future__ import annotations

import json
import os
import shutil
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from jobwatch import paths
from jobwatch.ai import keys

KEY = "gsk_TESTKEYAAAAaaaa1111bbbb2222cccc3333"
ACCOUNT = "0123456789abcdef0123456789abcdef"


class Keys(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="jobwatch-ai-keys-")
        self._old = os.environ.get("JOBWATCH_HOME")
        os.environ["JOBWATCH_HOME"] = self.tmp

    def tearDown(self):
        if self._old is None:
            os.environ.pop("JOBWATCH_HOME", None)
        else:
            os.environ["JOBWATCH_HOME"] = self._old
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_path_and_round_trip(self):
        self.assertEqual(paths.ai_path(), Path(self.tmp) / "ai.json")
        self.assertEqual((keys.load(), keys.enabled()), ([], True))
        saved = keys.save_entry(1, {"provider": "groq", "key": "  %s  " % KEY})
        self.assertEqual(saved, {"provider": "groq", "key": KEY, "account_id": "", "model": "openai/gpt-oss-120b",
                                 "base_url": "", "daily_cap": 80, "on": True})
        self.assertEqual(keys.load(), [saved])
        data = json.loads(paths.ai_path().read_text(encoding="utf-8"))
        self.assertEqual(data, {"on": True, "keys": [saved]})
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(os.stat(paths.ai_path()).st_mode), 0o600)

    def test_masked(self):
        self.assertEqual(keys.masked(KEY), "••••3333")
        self.assertEqual(keys.masked("short-key"), "••••")
        self.assertEqual(keys.masked(""), "")

    def test_a_blank_key_keeps_the_saved_one_for_the_same_provider_only(self):
        keys.save_entry(1, {"provider": "groq", "key": KEY})
        self.assertEqual(keys.save_entry(1, {"provider": "groq", "key": "", "model": "openai/gpt-oss-20b"})["key"], KEY)
        with self.assertRaisesRegex(ValueError, "Paste your OpenRouter"):
            keys.save_entry(1, {"provider": "openrouter", "key": ""})
        self.assertEqual(keys.load()[0]["model"], "openai/gpt-oss-20b")

    def test_one_key_per_provider_and_at_most_two(self):
        keys.save_entry(1, {"provider": "groq", "key": KEY})
        with self.assertRaisesRegex(ValueError, "already a key for Groq"):
            keys.save_entry(2, {"provider": "groq", "key": KEY[::-1]})
        keys.save_entry(2, {"provider": "openrouter", "key": KEY[::-1]})
        keys.save_entry(5, {"provider": "local", "model": "llama3"})            # past the end: replaces the last
        self.assertEqual([e["provider"] for e in keys.load()], ["groq", "local"])
        self.assertTrue(keys.remove(1))
        self.assertEqual([e["provider"] for e in keys.load()], ["local"], "the other key becomes key 1")
        self.assertFalse(keys.remove(2))

    def test_checks_give_plain_sentences(self):
        rows = [({"provider": "nope"}, "Choose a provider from the list."),
                ({"provider": "groq", "key": "has space in it"}, "does not look like a Groq key"),
                ({"provider": "groq", "key": "abc\r\nX-Evil: 1"}, "does not look like a Groq key"),
                ({"provider": "cloudflare", "key": KEY}, "Account ID"),
                ({"provider": "cloudflare", "key": KEY, "account_id": "../../x"}, "Account ID"),
                ({"provider": "groq", "key": KEY, "model": "bad model!"}, "characters a model name does not have"),
                ({"provider": "groq", "key": KEY, "daily_cap": "0"}, "between 1 and 10000"),
                ({"provider": "groq", "key": KEY, "daily_cap": "lots"}, "between 1 and 10000"),
                ({"provider": "other", "key": KEY, "model": "m", "base_url": "http://api.example.com/v1"}, "https://"),
                ({"provider": "other", "key": KEY, "model": "m", "base_url": "https://user:pw@api.example.com/v1"},
                 "Type the provider's address"),
                ({"provider": "other", "key": KEY, "model": "m", "base_url": "https://127.0.0.1/v1"}, "A model on this computer"),
                ({"provider": "other", "key": KEY, "base_url": "https://api.example.com/v1"}, "Choose a model"),
                ({"provider": "local", "model": "m", "base_url": "http://192.168.1.5:11434/v1"}, "on this computer only"),
                ({"provider": "local", "model": "m", "base_url": "http://127.0.0.1:99999/v1"}, "not a web address")]
        for entry, text in rows:
            with self.subTest(entry=entry):
                with self.assertRaises(ValueError) as cm:
                    keys.check(entry)
                self.assertIn(text, str(cm.exception))
                self.assertNotIn(KEY, str(cm.exception))
        self.assertFalse(paths.ai_path().exists(), "nothing was saved")

    def test_good_entries(self):
        cf = keys.check({"provider": "cloudflare", "key": KEY, "account_id": ACCOUNT, "daily_cap": "10"})
        self.assertEqual((cf["account_id"], cf["daily_cap"], cf["model"]),
                         (ACCOUNT, 10, "@cf/meta/llama-3.3-70b-instruct-fp8-fast"))
        local = keys.check({"provider": "local", "model": "llama3"})
        self.assertEqual((local["base_url"], local["key"], local["daily_cap"]), ("http://127.0.0.1:11434/v1", "", 1000))
        other = keys.check({"provider": "other", "key": KEY, "model": "acme-large", "base_url": "https://api.example.com/v1/"})
        self.assertEqual((other["base_url"], other["daily_cap"]), ("https://api.example.com/v1", 100))
        self.assertEqual(keys.check({"provider": "groq", "key": KEY, "account_id": ACCOUNT})["account_id"], "")

    def test_switch(self):
        keys.save_entry(1, {"provider": "groq", "key": KEY})
        keys.set_enabled(False)
        self.assertFalse(keys.enabled())
        keys.save_entry(2, {"provider": "openrouter", "key": KEY[::-1]})
        self.assertFalse(keys.enabled(), "saving a key keeps the switch as it was")
        keys.set_enabled(True)
        self.assertTrue(keys.enabled())
        self.assertEqual(len(keys.load()), 2)

    def test_written_atomically(self):
        keys.save_entry(1, {"provider": "groq", "key": KEY})
        before = paths.ai_path().read_bytes()
        with mock.patch.object(keys.os, "replace", side_effect=PermissionError(13, "in use")), \
                mock.patch.object(keys.time, "sleep"):
            with self.assertRaises(PermissionError):
                keys.save_entry(2, {"provider": "openrouter", "key": KEY[::-1]})
        self.assertEqual(paths.ai_path().read_bytes(), before, "the old file is untouched")
        self.assertEqual(sorted(os.listdir(self.tmp)), ["ai.json"], "no temporary file is left behind")

    def test_a_damaged_file_is_no_keys(self):
        paths.ai_path().write_text("{not json", encoding="utf-8")
        self.assertEqual((keys.load(), keys.enabled()), ([], True))
        paths.ai_path().write_text(json.dumps({"keys": [{"provider": "gone"}, "x", {"provider": "groq", "key": KEY,
                                                                                    "daily_cap": "999999"}]}), encoding="utf-8")
        [e] = keys.load()
        self.assertEqual((e["provider"], e["daily_cap"]), ("groq", 10000))

    def test_secrets(self):
        keys.save_entry(1, {"provider": "cloudflare", "key": KEY, "account_id": ACCOUNT})
        self.assertEqual(keys.secrets(), [KEY, ACCOUNT])


if __name__ == "__main__":
    unittest.main()
