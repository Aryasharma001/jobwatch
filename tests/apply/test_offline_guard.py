"""The suite cannot reach the network: Python sockets connect to loopback only, and jobwatch's browsers abort other hosts."""
from __future__ import annotations

import os
import socket
import unittest

from jobwatch.apply import runner


class _Route:
    def __init__(self, url):
        self.request = type("R", (), {"url": url})()
        self.done = None

    def continue_(self):
        self.done = "continue"

    def abort(self, code=None):
        self.done = ("abort", code)


class _Ctx:
    def __init__(self):
        self.routes = []

    def route(self, pattern, fn):
        self.routes.append((pattern, fn))


class OfflineGuard(unittest.TestCase):
    def test_the_suite_runs_offline(self):
        self.assertEqual(os.environ.get(runner.OFFLINE_ENV), "1")

    def test_a_python_socket_to_a_public_address_is_refused(self):
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.addCleanup(s.close)
        with self.assertRaises(OSError):
            s.connect(("93.184.216.34", 80))

    def test_browser_requests_to_other_hosts_are_aborted_and_loopback_continues(self):
        ctx = _Ctx()
        runner._offline_guard(ctx)
        (_pattern, fn), = ctx.routes
        for url, want in (("https://www.linkedin.com/", ("abort", "namenotresolved")),
                          ("https://example.com/x", ("abort", "namenotresolved")),
                          ("http://127.0.0.1:8765/form.html", "continue"), ("http://localhost:9/x", "continue"),
                          ("data:text/html,hi", "continue"), ("about:blank", "continue")):
            r = _Route(url)
            fn(r)
            self.assertEqual(r.done, want, url)

    def test_no_guard_outside_offline_runs(self):
        ctx = _Ctx()
        old = os.environ.pop(runner.OFFLINE_ENV)
        try:
            runner._offline_guard(ctx)
        finally:
            os.environ[runner.OFFLINE_ENV] = old
        self.assertEqual(ctx.routes, [])
