"""ai/client.py against a fake OpenAI-compatible provider on 127.0.0.1 (scripted: ok JSON, 429 per minute and per day, 401,
404, malformed JSON, a late answer), with the offline guard on: nothing in these tests can leave this computer."""
from __future__ import annotations

import json
import time
import unittest
from unittest import mock

from jobwatch import diagnostics
from jobwatch.ai import client, keys

from tests.ai.fake_provider import ACCOUNT, KEY_A, KEY_B, OK, SCHEMA, AIBase, chat

DAY_BODY = {"error": {"message": "Rate limit reached for model `openai/gpt-oss-120b` on requests per day (RPD): Limit 100, "
                                 "Used 100, Requested 1. Please try again in 14m24s.", "code": "rate_limit_exceeded"}}
MINUTE_BODY = {"error": {"message": "Rate limit reached on tokens per minute (TPM): Limit 8000. Please try again in 1.5s."}}


class Ask(AIBase):
    def test_ok_json_with_a_strict_schema_and_the_key_only_in_the_header(self):
        self.two_keys()
        self.fake.script("/groq/", OK)
        r = self.ask(max_tokens=900)
        self.assertTrue(r.ok, r.error)
        self.assertEqual((r.provider, r.model, r.calls, r.wait_until, r.error), ("groq", "openai/gpt-oss-120b", 1, None, ""))
        self.assertEqual(r.data["answers"][0]["quote"], "3 years of Go")
        [req] = self.fake.sent()
        self.assertEqual((req["method"], req["path"]), ("POST", "/groq/v1/chat/completions"))
        self.assertEqual(req["headers"]["Authorization"], "Bearer " + KEY_A)
        self.assertNotIn(KEY_A, json.dumps(req["body"]))
        self.assertTrue(req["headers"]["User-Agent"].startswith("Mozilla/5.0 (compatible; jobwatch"))
        body = req["body"]
        self.assertEqual((body["model"], body["max_completion_tokens"], body["temperature"]), ("openai/gpt-oss-120b", 2400, 0))
        self.assertNotIn("max_tokens", body)
        fmt = body["response_format"]
        self.assertEqual((fmt["type"], fmt["json_schema"]["strict"], fmt["json_schema"]["schema"]), ("json_schema", True, SCHEMA))
        u = self.usage("groq")
        self.assertEqual((u["requests"], u["tokens"], u["day"]), (1, 321, client._day(time.time())))

    def test_prompt_mode_spells_out_the_schema_and_reads_fenced_json(self):
        keys.save_entry(1, {"provider": "cloudflare", "key": KEY_B, "account_id": ACCOUNT, "model": "@cf/openai/gpt-oss-20b"})
        self.fake.script("/cf/", (200, {}, chat("```json\n" + json.dumps({"answers": []}) + "\n```")))
        r = self.ask()
        self.assertTrue(r.ok, r.error)
        body = self.fake.sent()[0]["body"]
        self.assertNotIn("response_format", body)                  # a prompt-mode model: the schema goes in the prompt
        self.assertIn('"required":["answers"]', body["messages"][0]["content"])

    def test_a_daily_limit_falls_back_to_the_second_key_and_stays_off_until_its_reset(self):
        self.two_keys()
        self.fake.script("/groq/", (429, {"retry-after": "864"}, DAY_BODY))
        self.fake.script("/or/", OK)
        before = time.time()
        r = self.ask()
        self.assertTrue(r.ok, r.error)
        self.assertEqual((r.provider, r.calls), ("openrouter", 2))
        u = self.usage("groq")
        self.assertGreater(u["exhausted_until"], before + 800)
        r2 = self.ask()
        self.assertEqual((r2.ok, r2.provider, r2.calls), (True, "openrouter", 1))
        self.assertEqual(len(self.fake.sent("/groq/")), 1, "the exhausted key is not asked again")
        st = {s["provider"]: s for s in client.status(self.store)}
        self.assertEqual(st["groq"]["state"], "exhausted")
        self.assertIn("reached its daily limit", st["groq"]["sentence"])
        self.assertTrue(any("Groq reached its daily limit" in e["message"] for e in self.store.recent_events(20)))
        self.assertEqual(self.slept, [])

    def test_a_short_per_minute_limit_waits_and_retries_the_same_key(self):
        self.two_keys()
        self.fake.script("/groq/", (429, {"retry-after": "2"}, MINUTE_BODY), OK)
        r = self.ask()
        self.assertEqual((r.ok, r.provider, r.calls), (True, "groq", 2))
        self.assertEqual(self.slept, [2.0])
        self.assertEqual(self.fake.sent("/or/"), [])

    def test_a_long_per_minute_limit_cools_the_key_and_uses_the_other(self):
        self.two_keys()
        self.fake.script("/groq/", (429, {"retry-after": "45"}, {"error": {"message": "requests per minute (RPM) reached"}}))
        self.fake.script("/or/", OK)
        r = self.ask()
        self.assertEqual((r.ok, r.provider), (True, "openrouter"))
        self.assertEqual(client.status(self.store)[0]["state"], "cooling")
        self.assertEqual(self.usage("groq")["exhausted_until"], 0.0)

    def test_limit_classification(self):
        now = time.time()
        rows = [({"retry-after": "3"}, "", "minute"),
                ({"retry-after": "3600"}, "", "day"),
                ({"x-ratelimit-remaining-requests": "0", "x-ratelimit-reset-requests": "2h3m4.5s"}, "", "day"),
                ({"x-ratelimit-remaining-requests": "0", "x-ratelimit-reset-requests": "2.5s"}, "", "minute"),
                ({"X-RateLimit-Reset": str(int((now + 7200) * 1000))}, "", "day"),
                ({}, json.dumps({"error": {"message": "Rate limit exceeded: free-models-per-day."}}), "day"),
                ({}, json.dumps({"error": {"message": "Rate limit exceeded: free-models-per-min."}}), "minute"),
                ({}, json.dumps({"error": {"message": "You used up your daily free allocation of 10,000 neurons."}}), "day"),
                ({}, json.dumps(MINUTE_BODY), "minute"), ({}, json.dumps(DAY_BODY), "day"), ({}, "", "minute")]
        for headers, body, want in rows:
            with self.subTest(headers=headers, body=body[:40]):
                kind, wait = client._limit(headers, body, now)
                self.assertEqual(kind, want)
                self.assertGreater(wait, 0)
                if kind == "minute":
                    self.assertLessEqual(wait, 60)
        self.assertAlmostEqual(client._limit({}, json.dumps(DAY_BODY), now)[1], 864, places=0)
        self.assertEqual(client._seconds("520ms"), 0.52)
        self.assertEqual(client._seconds("14h12m"), 14 * 3600 + 12 * 60)

    def test_401_stops_the_key_until_it_is_saved_again(self):
        self.two_keys()
        self.fake.script("/groq/", (401, {}, {"error": {"message": "Invalid API Key " + KEY_A}}))
        self.fake.script("/or/", OK)
        r = self.ask()
        self.assertEqual((r.ok, r.provider), (True, "openrouter"))
        self.assertIn("did not accept the key (HTTP 401)", self.usage("groq")["broken"])
        self.assertIn("https://console.groq.com/keys", self.usage("groq")["broken"])
        self.ask()
        self.assertEqual(len(self.fake.sent("/groq/")), 1)
        self.assertTrue(client.available(self.store))
        keys.remove(2)
        self.assertFalse(client.available(self.store), "the only key left is stopped")
        r = self.ask()
        self.assertEqual((r.ok, r.calls, r.wait_until), (False, 0, None))
        self.assertIn("did not accept the key", r.error)
        client.clear(self.store, "groq")                        # what saving the key again does
        self.assertTrue(client.available(self.store))
        self.assertTrue(any("stopped using the Groq key" in e["message"] for e in self.store.recent_events(20)))

    def test_404_model_asks_for_another_model(self):
        keys.save_entry(1, {"provider": "groq", "key": KEY_A, "model": "openai/gpt-oss-20b"})
        self.fake.script("/groq/", (404, {}, {"error": {"message": "The model does not exist"}}))
        r = self.ask()
        self.assertFalse(r.ok)
        self.assertIn("does not offer the model openai/gpt-oss-20b", r.error)
        self.assertIn("Choose another model", r.error)
        self.assertEqual(client.status(self.store)[0]["state"], "broken")

    def test_malformed_json_is_retried_once_then_the_other_key_answers(self):
        self.two_keys()
        self.fake.script("/groq/", (200, {}, chat("Sure! The answer is three.")))
        self.fake.script("/or/", OK)
        r = self.ask()
        self.assertEqual((r.ok, r.provider, r.calls), (True, "openrouter", 3))
        self.assertEqual(len(self.fake.sent("/groq/")), 2)
        self.assertIn("not the JSON object", self.usage("groq")["last_error"])

    def test_json_missing_a_required_key_or_cut_off_is_not_accepted(self):
        keys.save_entry(1, {"provider": "groq", "key": KEY_A})
        self.fake.script("/groq/", (200, {}, chat({"other": 1})), (200, {}, chat('{"answers": [', finish="length")))
        r = self.ask()
        self.assertFalse(r.ok)
        self.assertIn("cut off at 5400 tokens", r.error, "1200 + the 1500 reasoning allowance, doubled once")
        self.assertEqual(r.calls, 3)

    def bodies(self, model: str, provider: str = "groq", **kw) -> list:
        keys.save_entry(1, dict({"provider": provider, "key": KEY_A, "model": model, "account_id": ACCOUNT}, **kw))
        before = len(self.fake.sent())
        self.ask(max_tokens=900)
        return [q["body"] for q in self.fake.sent()[before:]]

    def test_the_exact_request_body_per_model(self):
        for prefix in ("/groq/", "/or/", "/cf/"):
            self.fake.script(prefix, OK)
        messages = [{"role": "system", "content": "Answer from the profile only."},
                    {"role": "user", "content": "Q1: years of Go?"}]
        in_prompt = [dict(messages[0], content=messages[0]["content"] + "\n\n" + client._schema_prompt(SCHEMA)), messages[1]]
        strict = {"type": "json_schema", "json_schema": {"name": "answers", "strict": True, "schema": SCHEMA}}
        rows = [("groq", "openai/gpt-oss-120b", {"model": "openai/gpt-oss-120b", "messages": messages, "temperature": 0,
                                                "max_completion_tokens": 2400, "response_format": strict,
                                                "reasoning_effort": "low", "include_reasoning": False}),
                ("groq", "openai/gpt-oss-20b", {"model": "openai/gpt-oss-20b", "messages": messages, "temperature": 0,
                                               "max_completion_tokens": 2400, "response_format": strict,
                                               "reasoning_effort": "low", "include_reasoning": False}),
                ("groq", "qwen/qwen3.8-27b", {"model": "qwen/qwen3.8-27b", "messages": messages, "temperature": 0,
                                             "max_completion_tokens": 900, "response_format": strict,
                                             "reasoning_effort": "none"}),
                ("groq", "acme-chat", {"model": "acme-chat", "messages": messages, "temperature": 0,
                                      "max_completion_tokens": 900, "response_format": strict}),
                ("openrouter", "openrouter/free", {"model": "openrouter/free", "messages": messages, "temperature": 0,
                                                  "max_tokens": 2400, "response_format": strict}),
                ("cloudflare", "@cf/openai/gpt-oss-120b", {"model": "@cf/openai/gpt-oss-120b", "messages": in_prompt,
                                                          "temperature": 0, "max_tokens": 2400})]
        for provider, model, want in rows:
            with self.subTest(model=model):
                self.assertEqual(self.bodies(model, provider), [want])

    def test_a_cut_off_reply_is_asked_once_more_with_a_larger_limit_within_the_caps(self):
        partial = (200, {}, chat('{"answers": [{"id": "q1"', finish="length"))
        self.fake.script("/groq/", partial, OK)
        sent = self.bodies("openai/gpt-oss-120b")
        self.assertEqual([b["max_completion_tokens"] for b in sent], [2400, 4800])
        self.assertEqual(self.usage("groq")["requests"], 2, "the retry counts toward the daily cap")
        self.fake.script("/groq/", (200, {}, chat("", finish="length")))
        r = client.ask_json(self.store, "s", "u", SCHEMA, max_tokens=5000)
        self.assertFalse(r.ok)
        self.assertEqual(r.calls, 1, "at MAX_LENGTH already: no larger retry")
        self.assertEqual(self.fake.sent()[-1]["body"]["max_completion_tokens"], client.MAX_LENGTH)
        self.assertIn("cut off at %d tokens" % client.MAX_LENGTH, r.error)
        keys.save_entry(1, {"provider": "groq", "key": "", "daily_cap": 4})
        self.fake.script("/groq/", partial)
        r = self.ask()
        self.assertEqual(r.calls, 1, "the daily cap of 4 leaves room for one request, so no retry")
        self.assertIn("Reached your daily limit of 4 requests", r.error)

    def test_a_400_naming_an_extra_is_asked_once_more_without_the_extras(self):
        self.fake.script("/groq/", (400, {}, {"error": {"message": "property 'include_reasoning' is unsupported"}}), OK)
        first, second = self.bodies("openai/gpt-oss-120b")
        self.assertEqual((first["reasoning_effort"], first["include_reasoning"]), ("low", False))
        self.assertNotIn("reasoning_effort", second)
        self.assertNotIn("include_reasoning", second)
        self.assertEqual(second["response_format"], first["response_format"], "the format is kept")
        self.assertEqual(second["max_completion_tokens"], 2400)
        self.fake.script("/groq/", (400, {}, {"error": {"message": "reasoning_effort must be one of low, medium, high"}}))
        sent = self.bodies("openai/gpt-oss-20b")
        self.assertEqual(len(sent), 3, "without the extras, then without response_format, then it stops")
        self.assertNotIn("response_format", sent[2])

    def test_tokens_per_minute_pacing_counts_the_reasoning_allowance(self):
        self.rows["groq"]["limits"] = dict(self.rows["groq"]["limits"], rpm=None, tpm=1000)
        self.fake.script("/groq/", (200, {}, chat({"answers": []}, tokens=0)))
        prompt = (len("Answer from the profile only.") + len("Q1: years of Go?") + len(json.dumps(SCHEMA))) // 4
        self.assertEqual(len(self.bodies("qwen/qwen3.8-27b")), 1)
        self.assertEqual(client._recent["groq"][-1][1], prompt + 900 // 2, "no allowance for a model that does not reason")
        client._recent.clear()
        keys.save_entry(1, {"provider": "groq", "key": "", "model": "openai/gpt-oss-120b"})
        self.assertTrue(self.ask(max_tokens=200).ok)
        self.assertEqual(client._recent["groq"][-1][1], prompt + (200 + 1500) // 2)
        r = self.ask(max_tokens=200)
        self.assertFalse(r.ok, "two requests of 950 tokens with their allowance pass 1000 a minute")
        self.assertIn("per-minute limit", r.error)

    def test_a_working_fallback_format_is_sent_first_next_time_until_the_key_is_saved_again(self):
        keys.save_entry(1, {"provider": "groq", "key": KEY_A})
        self.fake.script("/groq/", (400, {}, {"error": {"message": "response_format json_schema is not supported"}}), OK)
        self.assertEqual(self.ask().calls, 2)
        self.assertEqual(self.usage("groq")["learned"], {"model": "openai/gpt-oss-120b", "mode": "prompt", "extras": True})
        r = self.ask()
        self.assertEqual((r.ok, r.calls), (True, 1), "the second request costs one call")
        last = self.fake.sent()[-1]["body"]
        self.assertNotIn("response_format", last)
        self.assertEqual(last["reasoning_effort"], "low")
        keys.save_entry(1, {"provider": "groq", "key": "", "model": "openai/gpt-oss-20b"})
        self.assertIn("response_format", self.bodies("openai/gpt-oss-20b")[0], "learned for one model only")
        client.clear(self.store, "groq")                    # what saving the key again does
        self.assertEqual(self.usage("groq")["learned"], {})
        self.assertIn("response_format", self.bodies("openai/gpt-oss-120b")[0])

    def test_working_without_the_extras_is_remembered_too(self):
        keys.save_entry(1, {"provider": "groq", "key": KEY_A})
        self.fake.script("/groq/", (400, {}, {"error": {"message": "include_reasoning is not supported"}}), OK)
        self.assertEqual(self.ask().calls, 2)
        r = self.ask()
        self.assertEqual(r.calls, 1)
        last = self.fake.sent()[-1]["body"]
        self.assertNotIn("reasoning_effort", last)
        self.assertEqual(last["response_format"]["type"], "json_schema")

    def test_ready_only_while_a_key_can_answer_now(self):
        self.assertFalse(client.ready(self.store))
        self.two_keys(cap_a=1)
        self.assertTrue(client.ready(self.store))
        now = time.time()
        for change in ({"exhausted_until": now + 600}, {"cooling_until": now + 60}, {"broken": "Groq did not accept the key."},
                       {"requests": 40}):                        # 40: both daily caps (1 and the default 40)
            with self.subTest(change=change):
                rec = dict(client._blank(now), **change)
                self.store.set_setting(client.USAGE_KEY, {"groq": rec})
                self.assertTrue(client.ready(self.store), "the second key can still answer")
                self.store.set_setting(client.USAGE_KEY, {"groq": rec, "openrouter": rec})
                self.assertFalse(client.ready(self.store))
                self.assertEqual(client.available(self.store), "broken" not in change)
        self.store.set_setting(client.USAGE_KEY, {})
        keys.set_enabled(False)
        self.assertFalse(client.ready(self.store))
        keys.set_enabled(True)
        keys.save_entry(1, {"provider": "groq", "key": "", "on": False})
        keys.remove(2)
        self.assertFalse(client.ready(self.store), "the only key is switched off")

    def test_a_slow_reply_stops_at_the_deadline_without_blaming_the_key(self):
        self.two_keys()
        self.fake.script("/groq/", (200, {}, "SLEEP:3"))
        self.fake.script("/or/", OK)
        start = time.time()
        r = self.ask(deadline=start + 1.0)
        self.assertLess(time.time() - start, 2.0)
        self.assertEqual((r.ok, r.error, r.wait_until, r.calls), (False, client.LATE, None, 1))
        self.assertEqual(self.fake.sent("/or/"), [], "no call starts after the deadline")
        u = self.usage("groq")
        self.assertEqual((u["fails"], u["cooling_until"]), (0, 0.0))
        self.assertTrue(client.ready(self.store))

    def test_no_call_starts_after_the_deadline(self):
        self.two_keys()
        self.fake.script("/groq/", OK)
        r = self.ask(deadline=time.time() - 1)
        self.assertEqual((r.ok, r.error, r.wait_until, r.calls), (False, client.LATE, None, 0))
        self.assertEqual(self.fake.sent(), [])
        self.assertEqual(self.ask(deadline=time.time() + 30).calls, 1, "time enough: as without a deadline")

    def test_no_wait_runs_past_the_deadline(self):
        self.two_keys()
        self.fake.script("/groq/", (429, {"retry-after": "5"}, MINUTE_BODY), OK)
        self.fake.script("/or/", OK)
        r = self.ask(deadline=time.time() + 3)
        self.assertEqual((r.ok, r.provider, self.slept), (True, "openrouter", []), "a 5 s wait does not fit: the other key")
        self.rows["groq"]["limits"] = dict(self.rows["groq"]["limits"], rpm=1, tpm=None)
        client.clear(self.store, "groq")
        client._recent.clear()
        client._recent.setdefault("groq", client.deque()).append((time.time() - 50, 10))   # pacing: about 10 s to wait
        keys.remove(2)
        r = self.ask(deadline=time.time() + 3)
        self.assertEqual((r.ok, self.slept), (False, []))
        self.assertIn("per-minute limit", r.error)
        client.clear(self.store, "groq")
        self.assertTrue(self.ask().ok, "without a deadline it waits for its pacing as before")
        self.assertEqual(len(self.slept), 1)
        self.assertGreater(self.slept[0], 8)

    def test_loopback_means_this_computer_only(self):
        for host in ("127.0.0.1", "127.5.6.7", "::1", "[::1]", "localhost"):
            self.assertTrue(client._loopback(host), host)
        for host in ("127.example.com", "localhost.example.com", "example.com", "10.0.0.1", "0.0.0.0", ""):
            self.assertFalse(client._loopback(host), host)
        with self.assertRaises(client._Refused):
            client._http("http://127.example.com/v1/models", KEY_A, None, 1)

    def test_a_rejected_response_format_is_retried_with_the_schema_in_the_prompt(self):
        keys.save_entry(1, {"provider": "groq", "key": KEY_A})
        self.fake.script("/groq/", (400, {}, {"error": {"message": "response_format is not supported"}}), OK)
        r = self.ask()
        self.assertEqual((r.ok, r.calls), (True, 2))
        first, second = [q["body"] for q in self.fake.sent()]
        self.assertIn("response_format", first)
        self.assertNotIn("response_format", second)

    def test_a_late_answer_cools_the_key_with_a_growing_backoff(self):
        keys.save_entry(1, {"provider": "groq", "key": KEY_A})
        self.fake.script("/groq/", (200, {}, "SLEEP:1.5"))
        with mock.patch.object(client, "TIMEOUT_S", 0.4):
            r = self.ask()
        self.assertFalse(r.ok)
        self.assertIn("did not answer within 1 second.", r.error)
        u = self.usage("groq")
        self.assertEqual(u["fails"], 1)
        self.assertGreater(r.wait_until, time.time() + client.COOL_BASE_S - 5)
        self.store.set_setting(client.USAGE_KEY, {"groq": dict(u, cooling_until=0.0)})
        with mock.patch.object(client, "TIMEOUT_S", 0.4):
            r2 = self.ask()
        self.assertEqual(self.usage("groq")["fails"], 2)
        self.assertGreater(r2.wait_until, time.time() + 2 * client.COOL_BASE_S - 5)

    def test_server_errors_cool_down(self):
        keys.save_entry(1, {"provider": "groq", "key": KEY_A})
        self.fake.script("/groq/", (503, {}, "busy"))
        r = self.ask()
        self.assertIn("had a problem of its own (HTTP 503)", r.error)
        self.assertEqual(client.status(self.store)[0]["state"], "cooling")
        self.assertEqual(self.ask().calls, 0)

    def test_the_daily_cap_is_respected_per_key(self):
        self.two_keys(cap_a=2)
        self.fake.script("/groq/", OK)
        self.fake.script("/or/", OK)
        self.assertEqual([self.ask().provider for _ in range(3)], ["groq", "groq", "openrouter"])
        self.assertEqual(len(self.fake.sent("/groq/")), 2)
        keys.remove(2)
        r = self.ask()
        self.assertEqual((r.ok, r.calls), (False, 0))
        self.assertIn("Reached your daily limit of 2 requests", r.error)
        self.assertAlmostEqual(r.wait_until, client.next_reset(time.time()), delta=5)
        self.assertEqual(client.status(self.store)[0]["requests"], 2)

    def test_the_count_starts_again_on_a_new_utc_day(self):
        keys.save_entry(1, {"provider": "groq", "key": KEY_A, "daily_cap": 1})
        self.fake.script("/groq/", OK)
        self.assertTrue(self.ask().ok)
        self.assertFalse(self.ask().ok)
        later = client.next_reset(time.time()) + 10
        with mock.patch.object(client, "_clock", return_value=later):
            self.assertTrue(self.ask().ok)

    def test_requests_per_minute_are_paced(self):
        self.rows["groq"]["limits"] = dict(self.rows["groq"]["limits"], rpm=2, tpm=None)
        keys.save_entry(1, {"provider": "groq", "key": KEY_A})
        self.fake.script("/groq/", OK)
        self.assertTrue(self.ask().ok and self.ask().ok)
        r = self.ask()
        self.assertFalse(r.ok)
        self.assertIn("per-minute limit", r.error)
        self.assertEqual(len(self.fake.sent()), 2)
        self.assertLess(r.wait_until, time.time() + 61)

    def test_tokens_per_minute_are_paced(self):
        self.rows["groq"]["limits"] = dict(self.rows["groq"]["limits"], rpm=None, tpm=2000)
        keys.save_entry(1, {"provider": "groq", "key": KEY_A})
        self.fake.script("/groq/", (200, {}, chat({"answers": []}, tokens=1500)))
        self.assertTrue(self.ask(max_tokens=1200).ok)
        self.assertFalse(self.ask(max_tokens=1200).ok, "1500 used + about 650 asked would pass 2000 a minute")
        self.assertEqual(len(self.fake.sent()), 1)

    def test_total_requests_are_capped(self):
        self.two_keys()
        self.fake.script("/groq/", (429, {"retry-after": "1"}, MINUTE_BODY))
        self.fake.script("/or/", (429, {"retry-after": "1"}, MINUTE_BODY))
        r = self.ask()
        self.assertFalse(r.ok)
        self.assertEqual(r.calls, client.MAX_CALLS)
        self.assertEqual(len(self.fake.sent()), client.MAX_CALLS)
        self.assertIsNotNone(r.wait_until)

    def test_off_and_no_keys(self):
        self.assertEqual(self.ask().error, "No AI key is saved. Add one in Settings, AI answers.")
        self.assertFalse(client.available(self.store))
        keys.save_entry(1, {"provider": "groq", "key": KEY_A})
        keys.set_enabled(False)
        r = self.ask()
        self.assertEqual((r.ok, r.error, r.calls), (False, "AI answers are off in Settings.", 0))
        self.assertFalse(client.available(self.store))
        keys.save_entry(1, {"provider": "groq", "key": "", "on": False})
        keys.set_enabled(True)
        self.assertFalse(client.available(self.store), "the only key is switched off")
        self.assertEqual(self.fake.sent(), [])

    def test_redirects_are_not_followed(self):
        keys.save_entry(1, {"provider": "groq", "key": KEY_A})
        self.fake.script("/groq/", (302, {"Location": self.fake.url + "/elsewhere"}, ""))
        r = self.ask()
        self.assertIn("redirect", r.error)
        self.assertEqual([q["path"] for q in self.fake.sent()], ["/groq/v1/chat/completions"])

    def test_cloudflare_puts_the_account_id_in_the_address(self):
        keys.save_entry(1, {"provider": "cloudflare", "key": KEY_A, "account_id": ACCOUNT})
        self.fake.script("/cf/", OK)
        self.assertTrue(self.ask().ok)
        self.assertEqual(self.fake.sent()[0]["path"], "/cf/%s/ai/v1/chat/completions" % ACCOUNT)

    def test_nothing_leaves_this_computer(self):
        keys.save_entry(1, {"provider": "groq", "key": KEY_A})
        self.rows["groq"]["base_url"] = "https://api.groq.com/openai/v1"      # the real address, behind the offline guard
        r = self.ask()
        self.assertFalse(r.ok)
        self.assertIn("Could not reach Groq", r.error)
        self.assertEqual(self.fake.sent(), [])
        with self.assertRaises(client._Refused):
            client._http("http://example.com/v1/models", KEY_A, None, 1)

    def test_the_key_never_reaches_a_message_an_event_or_the_log(self):
        self.two_keys()
        echo = {"error": {"message": "Bad request for key %s and %s" % (KEY_A, KEY_B)}}
        self.fake.script("/groq/", (400, {}, echo))
        self.fake.script("/or/", (400, {}, echo))
        r = self.ask()
        self.assertFalse(r.ok)
        self.assertIn("did not accept the request (HTTP 400)", r.error)
        texts = [r.error, repr(r), json.dumps(self.store.get_setting(client.USAGE_KEY, {})),
                 json.dumps(client.status(self.store)), json.dumps(self.store.recent_events(50)), diagnostics.bundle(self.store)]
        log = diagnostics.log_path()
        if log.exists():
            texts.append(log.read_text(encoding="utf-8"))
        for t in texts:
            for k in (KEY_A, KEY_B, KEY_A[-12:], KEY_B[-12:]):
                self.assertNotIn(k, t)

    def test_never_raises(self):
        with mock.patch.object(client, "_ask", side_effect=RuntimeError("boom " + KEY_A)):
            r = self.ask()
        self.assertEqual((r.ok, r.error), (False, "AI answers failed (RuntimeError)."))
        broken = mock.Mock()
        broken.get_setting.side_effect = RuntimeError("db gone")
        self.assertEqual(client.status(broken), [])
        self.assertFalse(client.available(broken))


class TestAndModels(AIBase):
    def entry(self, provider: str = "groq", **kw):
        keys.save_entry(1, dict({"provider": provider, "key": KEY_A}, **kw))
        return keys.load()[0]

    def test_test_key_sentences(self):
        e = self.entry()
        rows = [((200, {}, chat("ok")), True, "Groq answered with openai/gpt-oss-120b. This key works."),
                ((401, {}, {"error": {"message": "Invalid API Key"}}), False, "Groq did not accept the key (HTTP 401)"),
                ((403, {}, {}), False, "Groq did not accept the key (HTTP 403)"),
                ((404, {}, {}), False, "Groq does not offer the model openai/gpt-oss-120b to this key"),
                ((402, {}, {}), False, "Groq says this key has no credits left."),
                ((429, {"retry-after": "5"}, MINUTE_BODY), True, "reached its per-minute limit"),
                ((429, {}, DAY_BODY), True, "reached its daily limit"),
                ((500, {}, "oops"), False, "Groq had a problem of its own (HTTP 500)."),
                ((400, {}, {"error": {"message": "context too long"}}), False,
                 "Groq did not accept the request (HTTP 400): context too long."),
                ((200, {}, "<html>not json</html>"), False, "Groq answered, but not with a chat reply.")]
        for reply, ok, text in rows:
            with self.subTest(reply=reply[0]):
                self.fake.script("/groq/", reply)
                got_ok, sentence = client.test_key(e)
                self.assertEqual(got_ok, ok, sentence)
                self.assertIn(text, sentence)
                self.assertNotIn(KEY_A, sentence)
        self.assertEqual(self.fake.sent()[0]["body"]["max_completion_tokens"], 16)

    def test_test_key_with_the_store_counts_and_clears_or_stops_the_key(self):
        e = self.entry()
        self.fake.script("/groq/", (401, {}, {}), (200, {}, chat("ok")))
        self.assertFalse(client.test_key(e, self.store)[0])
        self.assertEqual(client.status(self.store)[0]["state"], "broken")
        self.assertTrue(client.test_key(e, self.store)[0])
        self.assertEqual((client.status(self.store)[0]["state"], self.usage("groq")["requests"]), ("ready", 2))

    def test_test_key_late_and_unreachable(self):
        e = self.entry()
        self.fake.script("/groq/", (200, {}, "SLEEP:1.5"))
        with mock.patch.object(client, "TEST_TIMEOUT_S", 0.4):
            ok, sentence = client.test_key(e)
        self.assertFalse(ok)
        self.assertIn("did not answer within", sentence)
        local = {"provider": "local", "key": "", "model": "llama3", "base_url": "http://127.0.0.1:9/v1"}
        ok, sentence = client.test_key(local)
        self.assertFalse(ok)
        self.assertIn("Nothing answers at http://127.0.0.1:9/v1. Start Ollama or LM Studio", sentence)

    def test_models_openrouter_free_only_and_known_first(self):
        e = self.entry("openrouter")
        listing = {"data": [{"id": "z-ai/glm-5.3:free"}, {"id": "acme/paid-model"}, {"id": "openrouter/free"},
                            {"id": "globex/tiny:free"}]}
        self.fake.script("/or/v1/models", (200, {}, listing))
        ids, sentence = client.models(e)
        self.assertEqual((ids, sentence), (["openrouter/free", "z-ai/glm-5.3:free", "globex/tiny:free"], ""))
        self.assertEqual(self.fake.sent()[0]["headers"]["Authorization"], "Bearer " + KEY_A)

    def test_models_groq_skips_speech_and_guard_models_and_falls_back_to_the_known_list(self):
        e = self.entry()
        self.fake.script("/groq/v1/models", (200, {}, {"data": [{"id": "whisper-large-v3"}, {"id": "openai/gpt-oss-20b"},
                                                                {"id": "openai/gpt-oss-safeguard-20b"}, {"id": "acme-chat"}]}))
        self.assertEqual(client.models(e), (["openai/gpt-oss-20b", "acme-chat"], ""))
        self.fake.script("/groq/v1/models", (401, {}, {}))
        ids, sentence = client.models(e)
        self.assertEqual(ids, ["openai/gpt-oss-120b", "openai/gpt-oss-20b", "qwen/qwen3.8-27b"])
        self.assertIn("did not accept the key", sentence)
        self.assertIn("These are the models jobwatch knows.", sentence)

    def test_local_models_send_no_key(self):
        keys.save_entry(1, {"provider": "local", "base_url": "http://127.0.0.1:%s/local/v1" % self.fake.url.rsplit(":", 1)[1],
                            "model": "llama3"})
        self.fake.script("/local/v1/models", (200, {}, {"data": [{"id": "llama3"}, {"id": "nomic-embed-text"}]}))
        self.assertEqual(client.models(keys.load()[0]), (["llama3"], ""))
        self.assertNotIn("Authorization", self.fake.sent()[0]["headers"])

    def test_status_rows(self):
        self.two_keys(cap_a=5)
        [a, b] = client.status(self.store)
        self.assertEqual((a["slot"], a["label"], a["masked"], a["model"], a["requests"], a["cap"], a["state"]),
                         (1, "Groq", "••••3333", "openai/gpt-oss-120b", 0, 5, "ready"))
        self.assertEqual((b["slot"], b["provider"], b["cap"]), (2, "openrouter", 40))
        self.assertNotIn(KEY_A, json.dumps([a, b]))
        self.assertEqual(client.token_limit(self.store), 8000)


if __name__ == "__main__":
    unittest.main()
