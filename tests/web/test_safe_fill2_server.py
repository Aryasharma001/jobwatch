"""make_server waits for the preferred port before moving on, but only while this process holds the instance lock: on Windows the
exclusive bind of a jobwatch that just closed keeps the port busy while its connections linger, and the browser extension only
talks to that port. A fake socket layer (no port is bound) and a fake clock."""
from __future__ import annotations

import errno
import os
import shutil
import tempfile
import unittest

from jobwatch import instance
from jobwatch.web import server


class FakeServer:
    """Stands in for server.Server: the ports in `busy` refuse the first `times[port]` binds."""
    busy: dict = {}
    binds: list = []

    def __init__(self, addr, handler):
        port = addr[1]
        type(self).binds.append(port)
        left = type(self).busy.get(port, 0)
        if left:
            type(self).busy[port] = left - 1
            raise OSError(errno.EADDRINUSE, "Address already in use")
        self.server_address = addr


class PreferredPort(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="jobwatch-test-")
        self.addCleanup(shutil.rmtree, self.home, True)
        old = os.environ.get("JOBWATCH_HOME")
        os.environ["JOBWATCH_HOME"] = self.home
        self.addCleanup(lambda: os.environ.pop("JOBWATCH_HOME") if old is None else os.environ.update(JOBWATCH_HOME=old))
        self.real = server.Server
        server.Server = FakeServer
        self.addCleanup(setattr, server, "Server", self.real)
        FakeServer.busy, FakeServer.binds = {}, []
        self.now, self.slept = 0.0, []

    def sleep(self, s):
        self.slept.append(s)
        self.now += s

    def make(self, port=8765):
        return server.make_server(object(), port, sleep=self.sleep, clock=lambda: self.now)

    def lock(self):
        lk = instance.InstanceLock(self.home)
        self.assertTrue(lk.acquire())
        self.addCleanup(lk.release)
        return lk

    def test_with_the_lock_a_briefly_busy_port_is_waited_for(self):
        self.lock()
        FakeServer.busy = {8765: 3}
        self.assertEqual(self.make().server_address[1], 8765)
        self.assertEqual(self.slept, [server.PORT_RETRY_S] * 3)
        self.assertEqual(FakeServer.binds, [8765] * 4)

    def test_with_the_lock_a_port_busy_past_ten_seconds_moves_on(self):
        self.lock()
        FakeServer.busy = {8765: 10 ** 6}
        self.assertEqual(self.make().server_address[1], 8766)
        self.assertLessEqual(self.now, server.PORT_WAIT_S)
        self.assertGreaterEqual(self.now, server.PORT_WAIT_S - server.PORT_RETRY_S)
        self.assertEqual(FakeServer.binds.count(8765), len(self.slept) + 1)

    def test_without_the_lock_the_next_port_is_taken_at_once(self):
        FakeServer.busy = {8765: 1}
        self.assertFalse(instance.held_here(self.home))
        self.assertEqual(self.make().server_address[1], 8766)
        self.assertEqual(self.slept, [])

    def test_a_released_lock_no_longer_counts_and_port_zero_never_waits(self):
        lk = self.lock()
        self.assertTrue(instance.held_here(self.home))
        lk.release()
        self.assertFalse(instance.held_here(self.home))
        FakeServer.busy = {0: 1}
        with self.assertRaises(OSError):
            self.make(port=0)
        self.assertEqual(self.slept, [])

    def test_the_numbers(self):
        self.assertEqual((server.PORT_WAIT_S, server.PORT_RETRY_S), (10.0, 0.5))


if __name__ == "__main__":
    unittest.main()
