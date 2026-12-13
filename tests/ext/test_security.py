"""Auth matrix, pairing, CORS preflight, body rules, rate limit and lockout, and secrets hygiene of /api/ext."""
from __future__ import annotations

import io
import json
import logging
import os
import shutil
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

from jobwatch.ext import files, guard, pairing

from tests.ext.base import EXT, OTHER_EXT, ExtBase
from tests.web.netutil import fetch


class AuthMatrix(ExtBase):
    def setUp(self):
        super().setUp()
        self.pair()

    def test_valid_token_with_pinned_origin(self):
        s, h, b = self.ext("GET", "/api/ext/ping")
        self.assertEqual(s, 200)
        self.assertEqual((b["ok"], b["version"], b["paired"]), (True, "1", True))
        self.assertIn(b["mode"], ("auto", "review", "alert"))
        self.assertEqual(h["access-control-allow-origin"], EXT)
        self.assertEqual(h["cache-control"], "no-store")
        self.assertEqual(h["vary"], "Origin")
        self.assertNotIn("set-cookie", h)

    def test_missing_origin_with_valid_token_is_accepted(self):
        s, h, b = self.ext("GET", "/api/ext/ping", origin=None)
        self.assertEqual(s, 200)
        self.assertNotIn("access-control-allow-origin", h)

    def test_no_token(self):
        s, h, b = self.ext("GET", "/api/ext/ping", token="")
        self.assertEqual(s, 401)
        self.assertNotIn("token", json.dumps(b).replace("bearer token", ""))

    def test_wrong_token(self):
        self.assertEqual(self.ext("GET", "/api/ext/ping", token="x" * 43)[0], 401)

    def test_ui_csrf_token_is_never_accepted(self):
        self.assertEqual(self.ext("GET", "/api/ext/ping", token=self.app.token)[0], 401)
        s, _h, _b = self.ext("GET", "/api/ext/ping", token="", headers={"X-CSRF-Token": self.app.token})
        self.assertEqual(s, 401)
        s, _h, _b = self.ext("POST", "/api/ext/result", {"job_id": 1, "stage": "opened", "csrf": self.app.token}, token="")
        self.assertEqual(s, 401)

    def test_foreign_web_origin(self):
        s, h, _b = self.ext("GET", "/api/ext/ping", origin="https://evil.example.com")
        self.assertEqual(s, 403)
        self.assertNotIn("access-control-allow-origin", h)

    def test_wrong_pinned_extension_origin(self):
        s, h, _b = self.ext("GET", "/api/ext/ping", origin=OTHER_EXT)
        self.assertEqual(s, 403)
        self.assertNotIn("access-control-allow-origin", h)

    def test_null_origin_is_rejected(self):
        self.assertEqual(self.ext("GET", "/api/ext/ping", origin="null")[0], 403)

    def test_bearer_token_is_not_accepted_on_normal_routes(self):
        s, _h, _b = fetch(self.port, "/settings/os-alerts", {"Authorization": "Bearer " + self.token,
                                                             "Content-Type": "application/x-www-form-urlencoded"},
                          method="POST", body=b"os_alerts=0")
        self.assertEqual(s, 403)
        s, _h, _b = fetch(self.port, "/api/check-path", {"Authorization": "Bearer " + self.token}, method="POST", body=b"path=x")
        self.assertEqual(s, 403)

    def test_normal_routes_unaffected(self):
        s, _h, _b = self.post("/api/check-path", {"path": ""})
        self.assertEqual(s, 200)
        self.assertEqual(self.get("/applications")[0], 200)
        s, _h, _b = fetch(self.port, "/", method="OPTIONS")
        self.assertEqual(s, 501)

    def test_host_check_applies(self):
        s, _h, _b = fetch(self.port, "/api/ext/ping", {"Authorization": "Bearer " + self.token}, host="evil.example.com")
        self.assertEqual(s, 403)

    def test_unknown_endpoint_and_wrong_method(self):
        self.assertEqual(self.ext("GET", "/api/ext/nope")[0], 404)
        s, h, _b = self.ext("POST", "/api/ext/ping", {})
        self.assertEqual(s, 405)
        self.assertEqual(self.ext("HEAD", "/api/ext/ping")[0], 405)

    def test_ext_routes_are_not_in_the_app_router(self):
        for _m, pattern, _fn in self.app.router.routes():
            self.assertFalse(isinstance(pattern, str) and pattern.startswith("/api/ext"), pattern)


class Pairing(ExtBase):
    def test_pair_returns_token_and_pins_origin(self):
        code = pairing.mint_code(self.store, clock=self.clock)
        self.assertEqual(len(code), 8)
        self.assertTrue(set(code) <= set(pairing.CODE_ALPHABET))
        s, h, b = self.ext("POST", "/api/ext/pair", {"code": code}, token="")
        self.assertEqual(s, 200)
        self.assertEqual((b["version"], b["origin_pinned"]), ("1", EXT))
        self.assertGreaterEqual(len(b["token"]), 43)
        self.assertEqual(h["access-control-allow-origin"], EXT)
        st = pairing.status(self.store)
        self.assertEqual((st["paired"], st["origin"]), (True, EXT))
        self.assertTrue(st["paired_at"])
        self.assertNotEqual(self.store.get_setting(pairing.TOKEN_KEY), b["token"])
        self.assertEqual(len(self.store.get_setting(pairing.TOKEN_KEY)), 64)

    def test_code_is_single_use(self):
        code = pairing.mint_code(self.store, clock=self.clock)
        self.assertEqual(self.ext("POST", "/api/ext/pair", {"code": code}, token="")[0], 200)
        self.assertEqual(self.ext("POST", "/api/ext/pair", {"code": code}, token="")[0], 401)

    def test_code_expires_after_ten_minutes(self):
        code = pairing.mint_code(self.store, clock=self.clock)
        self.clock.t += 601
        self.assertEqual(self.ext("POST", "/api/ext/pair", {"code": code}, token="")[0], 401)
        self.assertFalse(pairing.status(self.store)["paired"])

    def test_code_still_valid_just_before_expiry_and_case_insensitive(self):
        code = pairing.mint_code(self.store, clock=self.clock)
        self.clock.t += 599
        self.assertEqual(self.ext("POST", "/api/ext/pair", {"code": code.lower()}, token="")[0], 200)

    def test_pair_needs_an_extension_origin(self):
        code = pairing.mint_code(self.store, clock=self.clock)
        for origin in (None, "https://evil.example.com", "null", "chrome-extension://short"):
            with self.subTest(origin=origin):
                self.assertEqual(self.ext("POST", "/api/ext/pair", {"code": code}, token="", origin=origin)[0], 403)
        self.assertEqual(self.ext("POST", "/api/ext/pair", {"code": code}, token="")[0], 200)

    def test_re_pair_revokes_previous_token(self):
        old = self.pair()
        new = self.pair(OTHER_EXT)
        self.assertNotEqual(old, new)
        self.assertEqual(self.ext("GET", "/api/ext/ping", token=old, origin=OTHER_EXT)[0], 401)
        self.assertEqual(self.ext("GET", "/api/ext/ping", token=new, origin=EXT)[0], 403)
        self.assertEqual(self.ext("GET", "/api/ext/ping", token=new, origin=OTHER_EXT)[0], 200)
        self.assertEqual(pairing.status(self.store)["origin"], OTHER_EXT)

    def test_revoke(self):
        self.pair()
        pairing.revoke(self.store)
        self.assertEqual(self.ext("GET", "/api/ext/ping")[0], 401)
        self.assertEqual(pairing.status(self.store), {"paired": False, "origin": "", "paired_at": ""})

    def test_wrong_codes_lock_out(self):
        code = pairing.mint_code(self.store, clock=self.clock)
        for _ in range(guard.FAIL_LIMIT):
            self.assertEqual(self.ext("POST", "/api/ext/pair", {"code": "WRONG234"}, token="")[0], 401)
        s, h, _b = self.ext("POST", "/api/ext/pair", {"code": code}, token="")
        self.assertEqual(s, 429)
        self.assertTrue(1 <= int(h["retry-after"]) <= 60)
        self.clock.t += guard.LOCKOUT_S + 1
        self.assertEqual(self.ext("POST", "/api/ext/pair", {"code": code}, token="")[0], 401, "the guessed-at code is burned")
        self.assertIsNone(self.store.get_setting(pairing.CODE_KEY))
        fresh = pairing.mint_code(self.store, clock=self.clock)
        self.assertEqual(self.ext("POST", "/api/ext/pair", {"code": fresh}, token="")[0], 200)

    def test_rotating_extension_origins_cannot_evade_the_lockout(self):
        code = pairing.mint_code(self.store, clock=self.clock)
        for i in range(guard.FAIL_LIMIT):
            origin = "chrome-extension://" + chr(ord("a") + i) * 32
            self.assertEqual(self.ext("POST", "/api/ext/pair", {"code": "WRONG234"}, token="", origin=origin)[0], 401)
        self.assertEqual(self.ext("POST", "/api/ext/pair", {"code": code}, token="", origin="chrome-extension://" + "o" * 32)[0], 429)
        self.clock.t += guard.LOCKOUT_S + 1
        self.assertEqual(self.ext("POST", "/api/ext/pair", {"code": code}, token="")[0], 401)
        self.assertFalse(pairing.status(self.store)["paired"])

    def test_failures_from_many_clients_together_burn_the_code(self):
        st = guard.State(clock=self.clock, store=self.store)
        code = pairing.mint_code(self.store, clock=self.clock)
        for i in range(guard.FAIL_LIMIT - 1):
            st.failed(guard.client_key((f"10.0.0.{i}", 1000 + i), "chrome-extension://" + chr(ord("a") + i) * 32))
        self.assertIsNotNone(self.store.get_setting(pairing.CODE_KEY))
        st.failed(guard.client_key(("10.0.0.99", 1), OTHER_EXT))
        self.assertIsNone(self.store.get_setting(pairing.CODE_KEY))
        self.assertIsNone(pairing.redeem(self.store, code, EXT, clock=self.clock))
        self.assertTrue(all(st.admit(guard.client_key((f"10.0.0.{i}", 1), "")) is None for i in range(guard.FAIL_LIMIT - 1)))

    def test_redeem_unit_rules(self):
        code = pairing.mint_code(self.store, clock=self.clock)
        self.assertIsNone(pairing.redeem(self.store, code, "https://example.com", clock=self.clock))
        self.assertIsNone(pairing.redeem(self.store, "", EXT, clock=self.clock))
        self.assertIsNotNone(pairing.redeem(self.store, code, EXT, clock=self.clock))
        self.assertIsNone(pairing.redeem(self.store, code, EXT, clock=self.clock))


class Preflight(ExtBase):
    def preflight(self, path, origin):
        return fetch(self.port, path, {"Origin": origin, "Access-Control-Request-Method": "POST",
                                       "Access-Control-Request-Headers": "authorization,content-type"}, method="OPTIONS")

    def test_preflight_for_pinned_origin(self):
        self.pair()
        s, h, body = self.preflight("/api/ext/plan", EXT)
        self.assertEqual(s, 204)
        self.assertEqual(body, b"")
        self.assertEqual(h["access-control-allow-origin"], EXT)
        self.assertEqual(h["access-control-allow-methods"], "GET, POST, OPTIONS")
        self.assertEqual(h["access-control-allow-headers"], "Authorization, Content-Type")
        self.assertEqual(h["access-control-max-age"], "600")
        self.assertEqual((h["vary"], h["cache-control"]), ("Origin", "no-store"))
        self.assertNotIn("access-control-allow-credentials", h)

    def test_preflight_rejects_other_origins(self):
        self.pair()
        for origin in (OTHER_EXT, "https://evil.example.com", "null"):
            with self.subTest(origin=origin):
                s, h, _b = self.preflight("/api/ext/plan", origin)
                self.assertEqual(s, 403)
                self.assertNotIn("access-control-allow-origin", h)

    def test_preflight_for_pair_accepts_any_extension(self):
        s, h, _b = self.preflight("/api/ext/pair", OTHER_EXT)
        self.assertEqual((s, h["access-control-allow-origin"]), (204, OTHER_EXT))
        s, h, _b = self.preflight("/api/ext/pair", "https://evil.example.com")
        self.assertEqual(s, 403)
        self.assertNotIn("*", "".join(h.values()))

    def test_preflight_before_pairing_has_no_allowed_origin(self):
        s, h, _b = self.preflight("/api/ext/ping", EXT)
        self.assertEqual(s, 403)
        self.assertNotIn("access-control-allow-origin", h)


class BodyRules(ExtBase):
    def setUp(self):
        super().setUp()
        self.pair()
        self.jid = self.add_job(1, "Backend Engineer")

    def test_content_type_required(self):
        s, _h, _b = self.ext("POST", "/api/ext/result", raw=json.dumps({"job_id": self.jid, "stage": "opened"}).encode(),
                             headers={"Content-Type": "text/plain"})
        self.assertEqual(s, 415)
        s, _h, _b = self.ext("POST", "/api/ext/result", raw=b"job_id=1", headers={"Content-Type": "application/x-www-form-urlencoded"})
        self.assertEqual(s, 415)

    def test_charset_parameter_is_fine(self):
        s, _h, b = self.ext("POST", "/api/ext/result", raw=json.dumps({"job_id": self.jid, "stage": "opened"}).encode(),
                            headers={"Content-Type": "application/json; charset=utf-8"})
        self.assertEqual((s, b), (200, {"ok": True}))

    def test_body_cap(self):
        big = {"engine": "x", "query": "y", "hits": [], "pad": "a" * (256 * 1024)}
        self.assertEqual(self.ext("POST", "/api/ext/harvest", big)[0], 413)

    def test_refused_uploads_always_get_their_status(self):
        big = {"engine": "x", "query": "y", "hits": [], "pad": "a" * (900 * 1024)}
        statuses = {self.ext("POST", "/api/ext/harvest", big)[0] for _ in range(40)}
        self.assertEqual(statuses, {413})

    def test_bad_json_and_non_object(self):
        h = {"Content-Type": "application/json"}
        self.assertEqual(self.ext("POST", "/api/ext/result", raw=b"{nope", headers=h)[0], 400)
        self.assertEqual(self.ext("POST", "/api/ext/result", raw=b"[1,2]", headers=h)[0], 400)
        self.assertEqual(self.ext("POST", "/api/ext/result", raw=b"", headers=h)[0], 400)


class RateLimit(ExtBase):
    def test_sliding_window(self):
        self.pair()
        for _ in range(guard.RATE_LIMIT):
            self.st.admit(guard.client_key(("127.0.0.1", 0), EXT))
        s, h, _b = self.ext("GET", "/api/ext/ping")
        self.assertEqual(s, 429)
        self.assertTrue(1 <= int(h["retry-after"]) <= 60)
        self.assertEqual(h["access-control-allow-origin"], EXT)
        self.assertEqual(self.ext("GET", "/api/ext/ping", origin=None)[0], 429, "dropping the Origin is no way around the limit")
        self.clock.t += guard.RATE_WINDOW_S + 0.1
        self.assertEqual(self.ext("GET", "/api/ext/ping")[0], 200)

    def test_bad_tokens_lock_out_even_the_good_token(self):
        self.pair()
        for _ in range(guard.FAIL_LIMIT):
            self.assertEqual(self.ext("GET", "/api/ext/ping", token="bad" * 15)[0], 401)
        s, h, _b = self.ext("GET", "/api/ext/ping")
        self.assertEqual(s, 429)
        self.assertIn("retry-after", h)
        self.clock.t += guard.LOCKOUT_S + 1
        self.assertEqual(self.ext("GET", "/api/ext/ping")[0], 200)

    def test_missing_tokens_do_not_count_as_failures(self):
        self.pair()
        for _ in range(guard.FAIL_LIMIT + 3):
            self.assertEqual(self.ext("GET", "/api/ext/ping", token="")[0], 401)
        self.assertEqual(self.ext("GET", "/api/ext/ping")[0], 200)

    def test_other_origins_cannot_lock_out_the_paired_extension(self):
        self.pair()
        for origin in (OTHER_EXT, "https://evil.example.com", "null"):
            for tok in ("bad" * 15, ""):
                for _ in range(guard.FAIL_LIMIT + 1):
                    self.assertIn(self.ext("GET", "/api/ext/ping", token=tok, origin=origin)[0], (401, 403))
        self.assertEqual(self.ext("GET", "/api/ext/ping")[0], 200)

    def test_client_key_ignores_the_origin(self):
        self.assertEqual(guard.client_key(("127.0.0.1", 5), EXT), guard.client_key(("127.0.0.1", 6), OTHER_EXT))
        self.assertEqual(guard.client_key(("127.0.0.1", 5), EXT), "127.0.0.1")
        self.assertNotEqual(guard.client_key(("127.0.0.1", 5), EXT), guard.client_key(("::1", 5), EXT))

    def test_tables_stay_bounded(self):
        st = guard.State(clock=self.clock)
        for i in range(guard.MAX_CLIENTS * 3):
            key = f"10.{i // 65536}.{i // 256 % 256}.{i % 256}"
            st.admit(key)
            for _ in range(guard.FAIL_LIMIT):
                st.failed(key)
            self.clock.t += 0.01
        for table in (st._hits, st._fails, st._locked_until):
            self.assertLessEqual(len(table), guard.MAX_CLIENTS)
        self.assertIsNotNone(st.admit(key), "the newest lockout is still enforced")
        self.clock.t += guard.LOCKOUT_S + guard.RATE_WINDOW_S + 1
        st.failed("192.0.2.1")
        self.assertEqual((len(st._hits), len(st._fails), len(st._locked_until)), (0, 1, 0), "expired entries are pruned")

    def test_failures_outside_the_window_are_forgotten(self):
        self.pair()
        for _ in range(guard.FAIL_LIMIT - 1):
            self.ext("GET", "/api/ext/ping", token="bad" * 15)
        self.clock.t += guard.FAIL_WINDOW_S + 1
        self.ext("GET", "/api/ext/ping", token="bad" * 15)
        self.assertEqual(self.ext("GET", "/api/ext/ping")[0], 200)


class Secrets(ExtBase):
    def test_token_and_code_never_logged_or_echoed(self):
        out, err = io.StringIO(), io.StringIO()
        handler = logging.StreamHandler(err)
        logging.getLogger().addHandler(handler)
        try:
            with redirect_stdout(out), redirect_stderr(err):
                code = pairing.mint_code(self.store, clock=self.clock)
                s, _h, b = self.ext("POST", "/api/ext/pair", {"code": code}, token="")
                token = b["token"]
                self.token = token
                bodies = []
                for args in (("GET", "/api/ext/ping"), ("GET", "/api/ext/next"), ("GET", "/api/ext/resume"),
                             ("POST", "/api/ext/result", {"job_id": 999, "stage": "opened"}),
                             ("GET", "/api/ext/ping", None)):
                    bodies.append(json.dumps(self.ext(*args)[2]))
                bodies.append(json.dumps(self.ext("GET", "/api/ext/ping", token=token[:-2] + "zz")[2]))
                bodies.append(json.dumps(self.ext("POST", "/api/ext/pair", {"code": code}, token="")[2]))
        finally:
            logging.getLogger().removeHandler(handler)
        events = json.dumps(self.store.recent_events(500))
        settings = json.dumps([self.store.get_setting(k) for k in (pairing.TOKEN_KEY, pairing.CODE_KEY, pairing.ORIGIN_KEY)])
        for secret in (token, code):
            for where, text in (("stdout", out.getvalue()), ("stderr", err.getvalue()), ("events", events),
                                ("settings", settings), ("bodies", " ".join(bodies))):
                with self.subTest(where=where):
                    self.assertNotIn(secret, text)


class ResumeFileSwap(unittest.TestCase):
    """The upload re-checks the file it actually opened: a path swapped after the check must not block, follow or overflow."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.real = os.path.join(self.dir, "resume.pdf")
        with open(self.real, "wb") as f:
            f.write(b"%PDF-1.4 resume")

    def swapped(self, path):
        return mock.patch.object(files, "checked_path", return_value=path)

    def payload_within(self, seconds=5.0):
        out = []
        t = threading.Thread(target=lambda: out.append(files.payload({"resume_path": self.real})), daemon=True)
        t.start()
        t.join(seconds)
        self.assertFalse(t.is_alive(), "payload blocked")
        return out[0]

    def test_regular_file_is_read(self):
        got = files.payload({"resume_path": self.real})
        self.assertEqual((got["name"], got["size"], got["type"]), ("resume.pdf", 15, "application/pdf"))

    @unittest.skipUnless(hasattr(os, "mkfifo"), "no FIFOs on this platform")
    def test_fifo_swapped_in_does_not_block(self):
        fifo = os.path.join(self.dir, "pipe.pdf")
        os.mkfifo(fifo)
        with self.swapped(fifo):
            self.assertIsNone(self.payload_within())

    @unittest.skipUnless(hasattr(os, "O_NOFOLLOW"), "no O_NOFOLLOW on this platform")
    def test_symlink_swapped_in_is_not_followed(self):
        link = os.path.join(self.dir, "link.pdf")
        os.symlink(self.real, link)
        with self.swapped(link):
            self.assertIsNone(self.payload_within())

    def test_file_grown_past_the_cap_after_the_check_is_refused(self):
        with open(self.real, "r+b") as f:
            f.truncate(files.MAX_FILE + 1)
        with self.swapped(self.real):
            self.assertIsNone(self.payload_within())

    def test_directory_or_missing_file_swapped_in_is_refused(self):
        for path in (self.dir, os.path.join(self.dir, "gone.pdf")):
            with self.swapped(path):
                self.assertIsNone(self.payload_within())


if __name__ == "__main__":
    unittest.main()
