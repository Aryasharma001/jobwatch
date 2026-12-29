"""Keys running out, against a fake provider on 127.0.0.1 answering with OpenRouter's documented bodies (docs/api-reference
limits and errors, read 2026-12-30): the free daily limit (429, X-RateLimit-Reset in milliseconds, no Retry-After), the
per-minute limit, 402 insufficient credits and 401. Then: the one alert, the banner on the dashboard, Needs you and the AI
page, the fallback to the owner's own facts, a second key, and small request bodies."""
from __future__ import annotations

import copy
import json
import time
import unittest
from unittest import mock

from jobwatch import engine, notify
from jobwatch.ai import answer, client, keys, providers

from tests.ai.fake_provider import KEY_A, KEY_B, OK, AIBase, FakeProvider, _mock, chat
from tests.web.helpers import WebBase

RATE = {"error": {"code": 429, "message": "Rate limit exceeded", "metadata": {"error_type": "rate_limit_exceeded"}}}
CREDITS = {"error": {"code": 402, "message": "Insufficient credits. Add more using https://openrouter.ai/credits",
                     "metadata": {"limit_source": "openrouter_credits"}}}
IN_FLIGHT = {"error": {"code": 402, "message": "This request would exceed your available credits given your current "
                                              "in-flight requests.",
                       "metadata": {"reason": "in_flight_budget_exhausted", "limit_source": "openrouter_in_flight_budget"}}}
NO_AUTH = {"error": {"code": 401, "message": "No auth credentials found"}}
MAP_SCHEMA = answer.MAP_SCHEMA
OUT_START = "Your AI key ran out (OpenRouter: daily free limit until "
BANNER = '<div class="notice notice--warn"><p class="flash__text">'       # the notice, not the alert feed's copy
OUT_END = "). Add another key in Settings, AI answers. Until then jobwatch answers only from your own facts."


def reset_ms(at: float) -> str:
    return str(int(at * 1000))


def alerts(title: str = "Your AI key") -> list:
    return [a for a in notify.alerts_since(0) if str(a.get("title", "")).startswith(title)]


class RanOut(AIBase):
    def openrouter(self, **kw):
        keys.save_entry(1, dict({"provider": "openrouter", "key": KEY_B}, **kw))

    def test_test_works_with_the_free_model_and_sends_only_x_title(self):
        self.openrouter()
        self.fake.script("/or/", (200, {}, chat("", finish="length", tokens=16)))      # a reasoning model used all 16
        ok, sentence = client.test_key(keys.load()[0], self.store)
        self.assertEqual((ok, sentence), (True, "OpenRouter (free models) answered with openrouter/free. This key works."))
        [req] = self.fake.sent()
        for name in ("X-Title", "HTTP-Referer", "Referer", "X-OpenRouter-Title"):
            self.assertNotIn(name, req["headers"],
                             "nothing that names the app or the person: OpenRouter makes public app pages from these")
        self.assertNotIn("Referer", req["headers"])
        self.assertEqual((req["body"]["max_tokens"], req["body"]["temperature"]), (16, 0))
        self.assertEqual(set(req["body"]), {"model", "messages", "max_tokens", "temperature"}, "no extras for OpenRouter")
        self.assertEqual(self.usage("openrouter")["tokens"], 16)

    def test_test_sentences_for_openrouter_failures(self):
        self.openrouter()
        rows = [((429, {"X-RateLimit-Reset": reset_ms(client.next_reset(time.time()))}, RATE), True, "daily limit"),
                ((402, {}, CREDITS), False, "OpenRouter (free models) says this key has no credits left."),
                ((401, {}, NO_AUTH), False, "did not accept the key (HTTP 401)"),
                ((404, {}, {"error": {"code": 404, "message": "No endpoints found matching your data policy"}}), False,
                 "fits your privacy settings there"),
                ((200, {}, {"error": {"code": 402, "message": "Insufficient credits"}}), False, "no credits left")]
        for reply, ok, text in rows:
            with self.subTest(status=reply[0]):
                self.fake.script("/or/", reply)
                got, sentence = client.test_key(keys.load()[0])
                self.assertEqual(got, ok, sentence)
                self.assertIn(text, sentence)

    def test_the_free_daily_limit_runs_the_key_out_until_the_reset_with_one_alert(self):
        self.openrouter()
        reset = client.next_reset(time.time())
        self.fake.script("/or/", (429, {"X-RateLimit-Reset": reset_ms(reset)}, RATE))
        r = self.ask()
        self.assertFalse(r.ok)
        self.assertAlmostEqual(r.wait_until, reset, delta=2)
        self.assertAlmostEqual(self.usage("openrouter")["exhausted_until"], reset, delta=2)
        self.assertFalse(client.ready(self.store))
        out = client.out_sentence(self.store)
        self.assertTrue(out.startswith(OUT_START) and out.endswith(OUT_END), out)
        self.assertEqual(len(alerts()), 1)
        self.assertEqual(alerts()[0]["link"], "/settings/ai")
        self.assertEqual(self.ask().calls, 0, "the key is not asked again before its reset")
        self.assertEqual(len(alerts()), 1, "not repeated every pass")
        keys.save_entry(2, {"provider": "groq", "key": KEY_A})                     # a second key: answers go on
        self.fake.script("/groq/", OK)
        r = self.ask()
        self.assertEqual((r.ok, r.provider), (True, "groq"))
        self.assertEqual(client.out_sentence(self.store), "")
        keys.remove(2)
        with mock.patch.object(client, "_clock", return_value=reset + 5):
            self.assertEqual(client.out_sentence(self.store), "", "the banner leaves when the key is ready again")
            self.assertTrue(client.ready(self.store))

    def test_a_second_run_out_alerts_again_only_after_a_key_answered(self):
        self.openrouter()
        self.fake.script("/or/", (429, {"X-RateLimit-Reset": reset_ms(client.next_reset(time.time()))}, RATE))
        self.ask()
        client.clear(self.store, "openrouter")                                    # saved again
        self.fake.script("/or/", OK)
        self.assertTrue(self.ask().ok)
        self.fake.script("/or/", (402, {}, CREDITS))
        self.ask()
        self.assertEqual(len(alerts()), 2)
        self.assertIn("(OpenRouter: no credits left)", alerts()[-1]["message"])

    def test_the_free_per_minute_limit_only_waits(self):
        self.openrouter()
        self.fake.script("/or/", (429, {"X-RateLimit-Reset": reset_ms(time.time() + 30)}, RATE))
        r = self.ask()
        self.assertFalse(r.ok)
        self.assertEqual(self.usage("openrouter")["exhausted_until"], 0.0)
        self.assertEqual(client.status(self.store)[0]["state"], "cooling")
        self.assertEqual((client.out_sentence(self.store), alerts()), ("", []), "cooling is not running out")

    def test_402_runs_the_key_out_until_a_new_key_is_saved(self):
        self.openrouter()
        self.fake.script("/or/", (402, {}, CREDITS))
        r = self.ask()
        self.assertFalse(r.ok)
        self.assertIsNone(r.wait_until, "only the owner can fix it")
        self.assertEqual(self.usage("openrouter")["stop"], "credits")
        self.assertIn("(OpenRouter: no credits left)", client.out_sentence(self.store))
        with mock.patch.object(client, "_clock", return_value=time.time() + 3 * 86400):
            self.assertIn("no credits left", client.out_sentence(self.store), "a new day does not bring credits back")
        client.clear(self.store, "openrouter")
        self.assertEqual(client.out_sentence(self.store), "")
        self.fake.script("/or/", (402, {"Retry-After": "3"}, IN_FLIGHT))
        self.ask()
        self.assertNotEqual(self.usage("openrouter")["stop"], "credits", "the in-flight budget only waits")

    def test_401_is_a_key_problem(self):
        self.openrouter()
        self.fake.script("/or/", (401, {}, NO_AUTH))
        r = self.ask()
        self.assertIn("did not accept the key (HTTP 401)", r.error)
        self.assertEqual(self.usage("openrouter")["stop"], "key")
        self.assertEqual(client.out_sentence(self.store),
                         "Your AI key cannot answer (OpenRouter: key not accepted). Add another key in Settings, AI answers. "
                         "Until then jobwatch answers only from your own facts.")

    def test_any_provider_out_of_quota_or_credits(self):
        keys.save_entry(1, {"provider": "groq", "key": KEY_A})
        rows = [(429, {"error": {"message": "You exceeded your current quota, please check your plan and billing details.",
                                 "type": "insufficient_quota"}}, "credits"),
                (403, {"error": {"message": "Key budget exceeded: $5 of $5 used."}}, "credits"),
                (429, {"error": {"message": "Rate limit reached on requests per day (RPD). Please try again in 3h2m."}}, "")]
        for status, body, stop in rows:
            with self.subTest(status=status, stop=stop):
                client.clear(self.store, "groq")
                self.fake.script("/groq/", (status, {}, body))
                self.ask()
                u = self.usage("groq")
                self.assertEqual(u["stop"], stop)
                if not stop:
                    self.assertGreater(u["exhausted_until"], time.time() + 3 * 3600 - 60)
                self.assertTrue(client.out_sentence(self.store).startswith("Your AI key ran out (Groq: "))

    def test_a_three_label_mapping_request_is_small(self):
        labels = ["Years of experience with Kafka", "Have you used Terraform?", "How long have you worked with gRPC?"]
        user = answer.QUESTIONS_BEGIN + "\n" + json.dumps([{"id": "q%d" % i, "question": t} for i, t in enumerate(labels, 1)],
                                                          separators=(",", ":")) + "\n" + answer.QUESTIONS_END
        keys.save_entry(1, {"provider": "groq", "key": KEY_A, "model": "qwen/qwen3.8-27b"})
        self.fake.script("/groq/", OK)
        client.ask_json(self.store, answer.MAP_SYSTEM, user, MAP_SCHEMA, max_tokens=72)
        req = self.fake.sent()[-1]
        self.assertEqual(req["body"]["max_completion_tokens"], 72, "sized to its answers: no reasoning model, no allowance")
        self.assertLess(int(req["headers"]["Content-Length"]), 1600)
        self.openrouter()
        self.fake.script("/or/", OK)
        client.ask_json(self.store, answer.MAP_SYSTEM, user, MAP_SCHEMA, max_tokens=72)
        req = self.fake.sent()[-1]
        self.assertEqual(req["body"]["max_tokens"], 72 + 1500, "openrouter/free reasons: the allowance keeps the answer")
        self.assertEqual(set(req["body"]), {"model", "messages", "max_tokens", "temperature", "response_format"})
        self.assertLess(int(req["headers"]["Content-Length"]), 1600)
        self.assertEqual(req["body"]["temperature"], 0)

    def test_load_models_marks_json_output_from_the_live_list(self):
        self.openrouter()
        listing = {"data": [{"id": "openrouter/free", "supported_parameters": ["response_format", "structured_outputs"]},
                            {"id": "globex/plain:free", "supported_parameters": ["temperature"]},
                            {"id": "globex/json:free", "supported_parameters": ["response_format"]},
                            {"id": "acme/paid", "supported_parameters": ["structured_outputs"]}]}
        self.fake.script("/or/v1/models", (200, {}, listing))
        rows, sentence = client.model_list(keys.load()[0], self.store)
        self.assertEqual(sentence, "")
        self.assertEqual([(r["id"], r["json"], r["mode"]) for r in rows],
                         [("openrouter/free", True, "json_schema"), ("globex/json:free", True, "json_object"),
                          ("globex/plain:free", False, "prompt")])
        keys.save_entry(1, {"provider": "openrouter", "key": "", "model": "globex/plain:free"})
        self.fake.script("/or/", OK)
        self.ask()
        self.assertNotIn("response_format", self.fake.sent()[-1]["body"], "the live list's mode is used")


class RanOutPages(WebBase):
    def setUp(self):
        super().setUp()
        self.fake = FakeProvider()
        self.addCleanup(self.fake.close)
        self.addCleanup(_mock.install_offline_guard())
        rows = copy.deepcopy(providers.load())
        rows["openrouter"]["base_url"] = self.fake.url + "/or/v1"
        rows["groq"]["base_url"] = self.fake.url + "/groq/v1"
        p = mock.patch.dict(providers._cache, {"providers": rows})
        p.start()
        self.addCleanup(p.stop)
        client._recent.clear()
        keys.save_entry(1, {"provider": "openrouter", "key": KEY_B})

    def run_out(self):
        self.fake.script("/or/", (429, {"X-RateLimit-Reset": reset_ms(client.next_reset(time.time()))}, RATE))
        client.ask_json(self.store, "s", "u", MAP_SCHEMA)

    def test_the_banner_on_the_dashboard_needs_you_and_the_ai_page_until_a_key_is_ready(self):
        for path in ("/", "/needs-you", "/settings/ai"):
            self.assertNotIn(BANNER + "Your AI key", self.get(path)[2], path)
        self.run_out()
        for path in ("/", "/needs-you", "/settings/ai"):
            with self.subTest(path=path):
                s, _h, body = self.get(path)
                self.assertEqual(s, 200)
                self.assertIn(BANNER + OUT_START, body)
                self.assertIn("Until then jobwatch answers only from your own facts.", body)
                self.assertEqual('href="/settings/ai">Open AI answers</a>' in body, path != "/settings/ai")
        self.post("/settings/ai/key/2/save", {"provider": "groq", "key": KEY_A})
        for path in ("/", "/needs-you", "/settings/ai"):
            self.assertNotIn(BANNER + "Your AI key", self.get(path)[2], path)

    def test_without_a_usable_key_jobs_wait_for_the_owner_and_nothing_is_sent(self):
        p = engine.load_profile()
        p.auto_apply, p.auto_submit = True, True
        engine.save_profile(p)
        jid = self.add_job(1, "Backend Engineer")
        self.store.set_application(jid, "NEEDS_HUMAN", "a question")
        from jobwatch.ext import questions as asked_mod
        job = self.store.get_job(jid)
        self.store.set_setting(answer.PENDING_KEY, {"at": time.time(), "jobs": {str(jid): answer._stamp(job)},
                                                    "bank": asked_mod.fingerprint(self.apply.load_answers())})
        answer._MEMO.pop("pending", None)
        self.assertEqual(answer.pending_ids(self.store), {jid}, "a key can answer: the job is the model's")
        self.run_out()
        answer._MEMO.pop("pending", None)
        self.assertEqual(answer.pending_ids(self.store), set(), "ran out: the job is listed for the owner again")
        before = len(self.fake.sent())
        self.assertEqual(answer.answer_missing(self.store, job, [{"label": "Years of experience with Kafka", "kind": "text",
                                                                  "options": []}], deadline=5), [])
        self.assertEqual(len(self.fake.sent()), before, "nothing is sent while no key can answer")


if __name__ == "__main__":
    unittest.main()
