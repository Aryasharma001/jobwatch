"""instance.py and its use in cli.main: one jobwatch per data folder. The real POSIX lock is tested with a second process of
this interpreter in a temp JOBWATCH_HOME (no server is started, no port is bound, no network); the Windows branch with a fake
msvcrt module. Nothing is ever submitted anywhere."""
from __future__ import annotations

import io
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import types
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from jobwatch import cli, instance

ROOT = Path(__file__).resolve().parents[2]
HOLDER = """
import sys, time
sys.path.insert(0, sys.argv[1])
from jobwatch import instance
lock = instance.InstanceLock(sys.argv[2])
if not lock.acquire():
    print("busy", flush=True)
    sys.exit(3)
lock.record(54321)
print("ready", flush=True)
time.sleep(60)
"""
SECOND = """
import sys
sys.path.insert(0, sys.argv[1])
from jobwatch import cli, net
from jobwatch.web import server
net.preflight = lambda url=None: (True, "not checked in tests")


def refuse(*a, **k):
    print("a second server started", flush=True)
    raise SystemExit(9)


server.Server.serve_forever = refuse
sys.exit(cli.main(sys.argv[2:]))
"""


class TempHome(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="jobwatch-test-")
        self._old = os.environ.get("JOBWATCH_HOME")
        os.environ["JOBWATCH_HOME"] = self.home

    def tearDown(self):
        if self._old is None:
            os.environ.pop("JOBWATCH_HOME", None)
        else:
            os.environ["JOBWATCH_HOME"] = self._old
        shutil.rmtree(self.home, ignore_errors=True)


@unittest.skipIf(os.name == "nt", "the POSIX lock")
class PosixLock(TempHome):
    def test_a_second_lock_on_the_same_folder_is_refused_until_the_first_is_released(self):
        a, b = instance.InstanceLock(self.home), instance.InstanceLock(self.home)
        self.assertTrue(a.acquire())
        self.assertFalse(b.acquire())
        a.record(8765)
        self.assertEqual(instance.holder(self.home), {"pid": os.getpid(), "port": 8765})
        a.release()
        self.assertEqual(instance.holder(self.home), {})
        self.assertTrue(b.acquire())
        b.release()

    def start_holder(self):
        p = subprocess.Popen([sys.executable, "-c", HOLDER, str(ROOT / "src"), self.home], stdout=subprocess.PIPE, text=True)
        self.addCleanup(lambda: (p.poll() is None and p.kill(), p.wait(10), p.stdout.close()))
        self.assertEqual(p.stdout.readline().strip(), "ready")
        return p

    def run_py(self, *args):
        """cli.main in a second process, as run.py starts it; one that got past the lock fails at once (no serving, no network)."""
        env = dict(os.environ, JOBWATCH_HOME=self.home, JOBWATCH_NO_OS_NOTIFY="1")
        return subprocess.run([sys.executable, "-c", SECOND, str(ROOT / "src"), "--no-browser", "--port", "0", *args], env=env,
                              capture_output=True, text=True, timeout=60)

    def test_a_second_run_py_says_where_the_first_is_and_starts_nothing(self):
        self.start_holder()
        r = self.run_py()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("jobwatch is already running at http://127.0.0.1:54321/", r.stdout)
        self.assertNotIn("jobwatch is running at", r.stdout)
        self.assertFalse((Path(self.home) / "jobwatch.db").exists(), "the second start never opened the store")
        once = self.run_py("--once")
        self.assertEqual(once.returncode, 1)
        self.assertIn("Close it first to run --once.", once.stdout)
        self.assertFalse((Path(self.home) / "jobwatch.db").exists())

    def test_a_crashed_holder_leaves_no_stale_lock(self):
        p = self.start_holder()
        self.assertFalse(instance.InstanceLock(self.home).acquire())
        p.send_signal(signal.SIGKILL)
        p.wait(10)
        self.assertTrue((Path(self.home) / instance.LOCK_NAME).exists(), "the file stays; its lock does not")
        lock = instance.InstanceLock(self.home)
        self.assertTrue(lock.acquire())
        lock.release()


class FakeMsvcrt:
    """msvcrt.locking on one shared table of locked byte offsets, as if every InstanceLock were in another process."""
    LK_UNLCK, LK_NBLCK = 0, 2

    def __init__(self):
        self.held, self.calls = set(), []

    def locking(self, fd, mode, nbytes):
        at = os.lseek(fd, 0, os.SEEK_CUR)
        self.calls.append((mode, at, nbytes))
        if mode == self.LK_NBLCK:
            if at in self.held:
                raise PermissionError(13, "Permission denied")
            self.held.add(at)
        elif mode == self.LK_UNLCK:
            self.held.discard(at)


class WindowsBranch(TempHome):
    def setUp(self):
        super().setUp()
        self.fake = FakeMsvcrt()
        mod = types.ModuleType("msvcrt")
        mod.LK_UNLCK, mod.LK_NBLCK, mod.locking = self.fake.LK_UNLCK, self.fake.LK_NBLCK, self.fake.locking
        patch = mock.patch.dict(sys.modules, {"msvcrt": mod})
        patch.start()
        self.addCleanup(patch.stop)

    def test_one_byte_past_the_text_is_locked_without_waiting(self):
        a, b = instance.InstanceLock(self.home, windows=True), instance.InstanceLock(self.home, windows=True)
        self.assertTrue(a.acquire())
        a.record(8766)
        self.assertEqual(self.fake.calls, [(FakeMsvcrt.LK_NBLCK, instance.LOCK_OFFSET, 1)])
        self.assertLess(os.path.getsize(Path(self.home) / instance.LOCK_NAME), instance.LOCK_OFFSET)
        self.assertEqual(instance.holder(self.home)["port"], 8766)
        self.assertFalse(b.acquire())
        a.release()
        self.assertEqual(self.fake.calls[-1], (FakeMsvcrt.LK_UNLCK, instance.LOCK_OFFSET, 1))
        self.assertTrue(b.acquire())
        b.release()

    def test_the_platform_picks_the_branch(self):
        self.assertEqual(instance._platform_locks(True), (instance._lock_windows, instance._unlock_windows))
        self.assertEqual(instance._platform_locks(False), (instance._lock_posix, instance._unlock_posix))


class CliMain(TempHome):
    def main(self, *argv):
        out = io.StringIO()
        with redirect_stdout(out), mock.patch.object(cli, "_run", side_effect=AssertionError("a second jobwatch started")):
            code = cli.main(list(argv))
        return code, out.getvalue()

    def test_when_another_holds_the_lock_nothing_opens_the_store(self):
        other = instance.InstanceLock(self.home)
        self.assertTrue(other.acquire())
        self.addCleanup(other.release)
        other.record(8770)
        with mock.patch.object(cli, "_open_store", side_effect=AssertionError("store opened")), \
                mock.patch.object(cli.engine, "recover_interrupted", side_effect=AssertionError("recover ran")), \
                mock.patch.object(cli.webbrowser, "open") as browser:
            code, out = self.main()
            self.assertEqual(code, 0)
            browser.assert_called_once_with("http://127.0.0.1:8770/")
            code, out = self.main("--no-browser")
            self.assertEqual(code, 0)
            self.assertEqual(browser.call_count, 1)
        self.assertIn("jobwatch is already running at http://127.0.0.1:8770/", out)

    def test_still_starting_has_no_address_yet(self):
        other = instance.InstanceLock(self.home)
        self.assertTrue(other.acquire())
        self.addCleanup(other.release)
        with mock.patch.object(cli.webbrowser, "open") as browser:
            code, out = self.main()
        self.assertEqual(code, 0)
        browser.assert_not_called()
        self.assertIn("jobwatch is already running (it is still starting)", out)

    def test_the_lock_is_held_while_jobwatch_runs_and_released_after(self):
        seen = {}

        def run(args, lock):
            seen["second"] = instance.InstanceLock(self.home).acquire()
            return 7

        with mock.patch.object(cli, "_run", run), redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(["--no-browser"]), 7)
        self.assertFalse(seen["second"])
        lock = instance.InstanceLock(self.home)
        self.assertTrue(lock.acquire())
        lock.release()


if __name__ == "__main__":
    unittest.main()
