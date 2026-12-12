"""net.py tests against a local http.server thread. No real network."""
from __future__ import annotations

import gzip
import json
import os
import shutil
import ssl
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from jobwatch import net


class _Handler(BaseHTTPRequestHandler):
    server_version = "T/1"

    def log_message(self, *a):  # silence
        pass

    def _send(self, status, body=b"", headers=None):
        self.send_response(status)
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _handle(self):
        srv = self.server
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n) if n else b""
        srv.hits.append((self.command, self.path, dict(self.headers), body, time.time()))
        path = self.path.split("?")[0]
        count = sum(1 for h in srv.hits if h[1].split("?")[0] == path)
        if path == "/ok":
            return self._send(200, b'{"ok": true}', {"Content-Type": "application/json"})
        if path == "/gzip":
            return self._send(200, gzip.compress('{"msg": "héllo"}'.encode()), {"Content-Encoding": "gzip"})
        if path == "/echo":
            return self._send(200, json.dumps({"method": self.command, "body": body.decode(),
                                               "ctype": self.headers.get("Content-Type"),
                                               "x": self.headers.get("X-Test")}).encode())
        if path.startswith("/status/"):
            return self._send(int(path.split("/")[2]), b"nope")
        if path == "/flaky":      # 500 twice, then ok
            return self._send(500) if count <= 2 else self._send(200, b"recovered")
        if path == "/ratelimit":  # 429 with Retry-After once
            return self._send(429, b"", {"Retry-After": "0"}) if count == 1 else self._send(200, b"after429")
        if path == "/slow":
            time.sleep(1.5)
            return self._send(200, b"late")
        return self._send(404)

    do_GET = do_POST = _handle


class NetTestBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        cls.srv.daemon_threads = True
        cls.srv.hits = []
        cls.base = f"http://127.0.0.1:{cls.srv.server_address[1]}"
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def setUp(self):
        self.srv.hits.clear()
        self._env = mock.patch.dict(os.environ, {"no_proxy": "127.0.0.1,localhost", "NO_PROXY": "127.0.0.1,localhost"})
        self._env.start()
        for k in ("JOBWATCH_FORCE_CURL",):
            os.environ.pop(k, None)
        self._pat = mock.patch.multiple(net, MIN_SPACING=0.0, BACKOFF=0.01)
        self._pat.start()
        net._state["curl"] = False
        net._state["insecure"] = False
        net._ctx_cache.clear()

    def tearDown(self):
        self._pat.stop()
        self._env.stop()
        net._state["curl"] = False
        net._state["insecure"] = False
        net._ctx_cache.clear()

    def paths(self):
        return [h[1] for h in self.srv.hits]


class TestUrllibPath(NetTestBase):
    def test_get_ok(self):
        self.assertEqual(net.http_get(self.base + "/ok"), '{"ok": true}')
        self.assertEqual(net.get_json(self.base + "/ok"), {"ok": True})

    def test_user_agent_and_custom_headers_sent(self):
        net.http_get(self.base + "/echo", headers={"X-Test": "abc"})
        hdrs = self.srv.hits[0][2]
        self.assertIn("jobwatch", hdrs["User-Agent"])
        self.assertEqual(hdrs["X-Test"], "abc")
        self.assertEqual(hdrs["Accept-Encoding"], "gzip")

    def test_gzip_is_decoded_as_utf8(self):
        self.assertEqual(net.get_json(self.base + "/gzip"), {"msg": "héllo"})

    def test_post_json(self):
        r = net.post_json(self.base + "/echo", {"a": [1, 2], "b": "x"})
        self.assertEqual(r["method"], "POST")
        self.assertEqual(json.loads(r["body"]), {"a": [1, 2], "b": "x"})
        self.assertEqual(r["ctype"], "application/json")

    def test_no_retry_on_client_errors(self):
        for code in (400, 401, 403, 404, 410, 422):
            self.srv.hits.clear()
            with self.assertRaises(net.HttpError) as cm:
                net.http_get(self.base + f"/status/{code}", retries=3)
            self.assertEqual(cm.exception.status, code)
            self.assertIn(f"/status/{code}", cm.exception.url)
            self.assertEqual(len(self.srv.hits), 1, f"{code} must not be retried")

    def test_5xx_is_retried_then_succeeds(self):
        self.assertEqual(net.http_get(self.base + "/flaky", retries=3), "recovered")
        self.assertEqual(self.paths().count("/flaky"), 3)

    def test_5xx_exhausts_retries_and_raises_http_error(self):
        with self.assertRaises(net.HttpError) as cm:
            net.http_get(self.base + "/status/503", retries=2)
        self.assertEqual(cm.exception.status, 503)
        self.assertEqual(len(self.srv.hits), 3)  # 1 try + 2 retries

    def test_retries_zero_means_single_attempt(self):
        with self.assertRaises(net.HttpError):
            net.http_get(self.base + "/status/500", retries=0)
        self.assertEqual(len(self.srv.hits), 1)

    def test_429_is_retried_and_honours_retry_after(self):
        self.assertEqual(net.http_get(self.base + "/ratelimit", retries=2), "after429")
        self.assertEqual(len(self.srv.hits), 2)

    def test_retry_after_header_parsing(self):
        self.assertEqual(net._retry_after({"Retry-After": "3"}), 3.0)
        self.assertEqual(net._retry_after({"Retry-After": "9999"}), net.MAX_RETRY_AFTER)
        self.assertIsNone(net._retry_after({"Retry-After": "Wed, 21 Oct 2026 07:28:00 GMT"}))
        self.assertIsNone(net._retry_after({}))

    def test_connection_refused_is_retried_then_raised(self):
        s = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        port = s.server_address[1]
        s.server_close()  # nothing listens here now
        with mock.patch.object(net.time, "sleep") as slp:
            with self.assertRaises(OSError):
                net.http_get(f"http://127.0.0.1:{port}/x", retries=2)
        self.assertEqual(slp.call_count, 2)  # backoff between the 3 attempts, none after the last

    def test_timeout_raises(self):
        t0 = time.time()
        with self.assertRaises(OSError):
            net.http_get(self.base + "/slow", timeout=0.3, retries=0)
        self.assertLess(time.time() - t0, 1.4)

    def test_backoff_grows_linearly(self):
        with mock.patch.object(net, "BACKOFF", 2.0), mock.patch.object(net.time, "sleep") as slp:
            with self.assertRaises(net.HttpError):
                net.http_get(self.base + "/status/500", retries=3)
        self.assertEqual([c.args[0] for c in slp.call_args_list], [2.0, 4.0, 6.0])


class TestSpacing(NetTestBase):
    def test_per_host_spacing(self):
        with mock.patch.object(net, "MIN_SPACING", 0.2):
            net._host_last.clear()
            t0 = time.time()
            for _ in range(3):
                net.http_get(self.base + "/ok")
            elapsed = time.time() - t0
        self.assertGreaterEqual(elapsed, 0.38)
        times = [h[4] for h in self.srv.hits]
        self.assertGreaterEqual(times[1] - times[0], 0.17)
        self.assertGreaterEqual(times[2] - times[1], 0.17)

    def test_spacing_is_per_host(self):
        with mock.patch.object(net, "MIN_SPACING", 5.0), mock.patch.object(net.time, "sleep") as slp:
            net._host_last.clear()
            net._space("http://a.example/x")
            net._space("http://b.example/x")
            self.assertEqual(slp.call_count, 0)
            net._space("http://a.example/y")
            self.assertEqual(slp.call_count, 1)
            self.assertGreater(slp.call_args.args[0], 4.0)

    def test_spacing_is_thread_safe(self):
        with mock.patch.object(net, "MIN_SPACING", 0.05):
            net._host_last.clear()
            t0 = time.time()
            ts = [threading.Thread(target=net.http_get, args=(self.base + "/ok",)) for _ in range(5)]
            [t.start() for t in ts]
            [t.join() for t in ts]
        self.assertGreaterEqual(time.time() - t0, 0.19)  # 5 requests, 4 gaps of 0.05


@unittest.skipUnless(shutil.which("curl"), "curl not installed")
class TestCurlFallback(NetTestBase):
    def setUp(self):
        super().setUp()
        os.environ["JOBWATCH_FORCE_CURL"] = "1"

    def test_env_switch_is_read_per_request(self):
        self.assertTrue(net._force_curl())
        os.environ.pop("JOBWATCH_FORCE_CURL")
        self.assertFalse(net._force_curl())

    def test_get_via_curl(self):
        self.assertEqual(net.get_json(self.base + "/ok"), {"ok": True})
        self.assertIn("jobwatch", self.srv.hits[0][2]["User-Agent"])

    def test_custom_headers_via_curl(self):
        r = net.get_json(self.base + "/echo", headers={"X-Test": "via-curl"})
        self.assertEqual(r["x"], "via-curl")

    def test_gzip_via_curl(self):
        self.assertEqual(net.get_json(self.base + "/gzip"), {"msg": "héllo"})

    def test_post_json_via_curl(self):
        r = net.post_json(self.base + "/echo", {"k": "v"})
        self.assertEqual(r["method"], "POST")
        self.assertEqual(json.loads(r["body"]), {"k": "v"})
        self.assertEqual(r["ctype"], "application/json")

    def test_404_via_curl_is_http_error_without_retry(self):
        with self.assertRaises(net.HttpError) as cm:
            net.http_get(self.base + "/status/404", retries=3)
        self.assertEqual(cm.exception.status, 404)
        self.assertEqual(len(self.srv.hits), 1)

    def test_5xx_retried_via_curl(self):
        self.assertEqual(net.http_get(self.base + "/flaky", retries=3), "recovered")
        self.assertEqual(self.paths().count("/flaky"), 3)

    def test_connection_refused_via_curl_raises_runtime_error_after_retries(self):
        s = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        port = s.server_address[1]
        s.server_close()
        with self.assertRaises(RuntimeError) as cm:
            net.http_get(f"http://127.0.0.1:{port}/x", retries=1)
        self.assertIn("curl", str(cm.exception))


class TestCertificateFallback(NetTestBase):
    def test_ssl_failure_switches_to_curl_once_and_keeps_it(self):
        err = ssl.SSLCertVerificationError("CERTIFICATE_VERIFY_FAILED")
        with mock.patch.object(net, "_via_urllib", side_effect=err) as u, \
                mock.patch.object(net, "_via_curl", return_value="from curl") as c, \
                mock.patch.object(net, "_curl_bin", return_value="/usr/bin/curl"):
            self.assertEqual(net.http_get("http://x.test/a", retries=0), "from curl")  # works even with retries=0
            self.assertEqual(u.call_count, 1)
            self.assertEqual(c.call_count, 1)
            self.assertEqual(net.http_get("http://x.test/b", retries=0), "from curl")
            self.assertEqual(u.call_count, 1, "curl mode is sticky, urllib is not tried again")
            self.assertEqual(c.call_count, 2)

    def test_ssl_failure_without_curl_raises_immediately(self):
        err = ssl.SSLCertVerificationError("CERTIFICATE_VERIFY_FAILED")
        with mock.patch.object(net, "_via_urllib", side_effect=err) as u, mock.patch.object(net, "_curl_bin", return_value=None), \
                mock.patch.object(net.time, "sleep") as slp:
            with self.assertRaises(ssl.SSLError):
                net.http_get("http://x.test/a", retries=3)
        self.assertEqual(u.call_count, 1)
        self.assertEqual(slp.call_count, 0)

    def test_ssl_failure_inside_curl_is_not_retried(self):
        os.environ["JOBWATCH_FORCE_CURL"] = "1"
        with mock.patch.object(net, "_via_curl", side_effect=RuntimeError("curl: SSL certificate problem: x")) as c:
            with self.assertRaises(RuntimeError):
                net.http_get("http://x.test/a", retries=3)
        self.assertEqual(c.call_count, 1)

    def test_url_error_wrapping_ssl_is_detected(self):
        import urllib.error
        e = urllib.error.URLError(ssl.SSLCertVerificationError("CERTIFICATE_VERIFY_FAILED"))
        self.assertTrue(net._is_ssl(e))
        self.assertFalse(net._is_ssl(ConnectionRefusedError()))

    def test_set_insecure_builds_unverified_context(self):
        net.set_insecure(True)
        self.assertEqual(net._ssl_ctx().verify_mode, ssl.CERT_NONE)
        net.set_insecure(False)
        self.assertEqual(net._ssl_ctx().verify_mode, ssl.CERT_REQUIRED)

    def test_ssl_context_is_cached(self):
        self.assertIs(net._ssl_ctx(), net._ssl_ctx())


class TestPreflight(NetTestBase):
    def test_ok(self):
        ok, msg = net.preflight(self.base + "/ok")
        self.assertTrue(ok)
        self.assertIn("network ok", msg)

    def test_http_failure_is_explained(self):
        ok, msg = net.preflight(self.base + "/status/404")
        self.assertFalse(ok)
        self.assertIn("HttpError", msg)
        self.assertIn("VPN", msg)

    def test_certificate_failure_suggests_fixes(self):
        err = ssl.SSLCertVerificationError("CERTIFICATE_VERIFY_FAILED")
        with mock.patch.object(net, "http_get", side_effect=err):
            ok, msg = net.preflight()
        self.assertFalse(ok)
        self.assertIn("truststore", msg)
        self.assertIn("--insecure", msg)


if __name__ == "__main__":
    unittest.main()
