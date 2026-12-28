"""power.py: the keep-awake request (a fake operating system call, never the real one), the sleep-gap sentence, and the rule for
when the computer should stay awake. No browser, no network."""
from __future__ import annotations

import os
import shutil
import tempfile
import threading
import time
import unittest
from unittest import mock

from jobwatch import power

ON = power.ES_CONTINUOUS | power.ES_SYSTEM_REQUIRED


class FakeStore:
    def __init__(self):
        self.events = []

    def log_event(self, level, message):
        self.events.append((level, message))

    def texts(self):
        return [m for _, m in self.events]


class FakeOS:
    """Stands in for SetThreadExecutionState: records (flags, thread) and returns a previous state (0 = refused)."""

    def __init__(self, answer=1):
        self.calls, self.answer = [], answer

    def __call__(self, flags):
        self.calls.append((flags, threading.get_ident()))
        return self.answer

    def flags(self):
        return [f for f, _ in self.calls]


class AsleepFor(unittest.TestCase):
    def test_a_normal_wait_is_no_sleep(self):
        self.assertEqual(power.asleep_for(20.4, 20), 0.0)
        self.assertEqual(power.asleep_for(179, 20), 0.0)
        self.assertEqual(power.asleep_for(0.2, 0.1), 0.0)

    def test_over_three_ticks_and_three_minutes_is_a_sleep(self):
        self.assertEqual(power.asleep_for(2 * 3600 + 20, 20), 2 * 3600)
        self.assertEqual(power.asleep_for(181, 0.1), 181 - 0.1)
        self.assertEqual(power.asleep_for(500, 200), 0.0, "under three ticks")
        self.assertEqual(power.asleep_for(-3600, 20), 0.0, "the clock was set back")


class KeeperSteps(unittest.TestCase):
    def setUp(self):
        self.store, self.os = FakeStore(), FakeOS()
        self.want = False
        self.k = power.Keeper(self.store, call=self.os, want=lambda store: self.want, tick=20)

    def test_asks_once_when_work_starts_and_releases_once_when_it_ends(self):
        self.k.step(20)
        self.assertEqual((self.os.calls, self.store.events), ([], []))
        self.want = True
        self.k.step(20)
        self.k.step(20)
        self.assertEqual(self.os.flags(), [ON])
        self.want = False
        self.k.step(20)
        self.k.step(20)
        self.assertEqual(self.os.flags(), [ON, power.ES_CONTINUOUS])
        self.assertEqual(self.store.texts(), [power.AWAKE_TEXT, power.RELEASED_TEXT])
        self.assertEqual(self.store.texts(), ["Keeping this computer awake while applying", "No longer keeping the computer awake"])

    def test_a_sleep_is_logged_once_with_its_length(self):
        self.k.step(2 * 3600 + 20)
        self.k.step(20)
        (text,) = self.store.texts()                     # since the heartbeat round the line also says when the sleep started
        self.assertRegex(text, r"^The computer was asleep or paused for about 120 minutes, from \d\d:\d\d to \d\d:\d\d$")

    def test_a_refused_request_is_said_once_and_tried_again(self):
        self.os.answer = 0
        self.want = True
        for _ in range(3):
            self.k.step(20)
        self.assertEqual(self.os.flags(), [ON] * 3)
        self.assertFalse(self.k.awake)
        self.assertEqual(self.store.texts(), [power.REFUSED_TEXT])

    def test_a_failing_rule_means_no_keep_awake(self):
        self.k.want = lambda store: 1 / 0
        self.k.step(20)
        self.assertEqual(self.os.calls, [])

    def test_without_a_call_nothing_is_asked_or_logged(self):
        k = power.Keeper(self.store, call=None, want=lambda store: True, tick=20)
        k.step(20)
        k.set_awake(False)
        self.assertFalse(k.awake)
        self.assertEqual(self.store.events, [])


class KeeperThread(unittest.TestCase):
    def test_every_call_comes_from_the_one_keeper_thread_and_stop_releases(self):
        store, fake = FakeStore(), FakeOS()
        k = power.Keeper(store, call=fake, want=lambda store: True, tick=0.01)
        k.start()
        deadline = time.time() + 5
        while not fake.calls and time.time() < deadline:
            time.sleep(0.01)
        k.stop()
        self.assertFalse(k._thread.is_alive())
        self.assertEqual(fake.flags(), [ON, power.ES_CONTINUOUS])
        threads = {t for _, t in fake.calls}
        self.assertEqual(len(threads), 1)
        self.assertNotEqual(threads, {threading.get_ident()})

    def test_the_thread_reports_a_wall_clock_jump(self):
        store, fake = FakeStore(), FakeOS()
        jump = {"s": 0.0}
        k = power.Keeper(store, call=fake, want=lambda store: False, tick=0.01, wall=lambda: time.time() + jump["s"])
        k.start()
        try:
            time.sleep(0.05)
            jump["s"] = 3 * 3600
            deadline = time.time() + 5
            while not any("asleep" in m for m in store.texts()) and time.time() < deadline:
                time.sleep(0.01)
        finally:
            k.stop()
        texts = store.texts()                             # since the heartbeat round each run is logged as started and stopped
        self.assertEqual((texts[0], texts[-1]), (power.STARTED_TEXT, power.STOPPED_TEXT))
        (slept,) = [m for m in texts if "asleep" in m]
        self.assertTrue(slept.startswith("The computer was asleep or paused for about 180 minutes, from "), slept)


class Platform(unittest.TestCase):
    def test_only_windows_gets_the_call(self):
        with mock.patch.object(power.os, "name", "posix"):
            self.assertIsNone(power.default_call())
        with mock.patch.object(power.os, "name", "nt"):
            self.assertIs(power.default_call(), power.windows_call)

    def test_start_on_this_system_never_calls_the_operating_system(self):
        store = FakeStore()
        with mock.patch.object(power.os, "name", "posix"), mock.patch.object(power, "windows_call") as real:
            k = power.start(store)
            try:
                k.set_awake(True)
            finally:
                power.stop()
        real.assert_not_called()
        self.assertIsNone(power.KEEPER)


class Wanted(unittest.TestCase):
    """power.wanted against the real engine with a temp home: Auto mode, running or waiting work, hours, the daily limit."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="jobwatch-test-")
        self._home = os.environ.get("JOBWATCH_HOME")
        os.environ["JOBWATCH_HOME"] = self.tmp
        from jobwatch import engine
        from jobwatch.db import Store
        from jobwatch.models import Profile
        self.engine, self.store = engine, Store()
        p = Profile()
        engine.set_auto_mode(p, "auto")
        engine.save_profile(p)
        self.st = {"running": 0, "queued": 0}
        patch = mock.patch.object(engine.APPLY, "status", lambda: dict(self.st))
        patch.start()
        self.addCleanup(patch.stop)

    def tearDown(self):
        self.store.close()
        if self._home is None:
            os.environ.pop("JOBWATCH_HOME", None)
        else:
            os.environ["JOBWATCH_HOME"] = self._home
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_idle_auto_mode_lets_the_computer_sleep(self):
        self.assertFalse(power.wanted(self.store))

    def test_running_or_waiting_work_keeps_it_awake(self):
        self.st["running"] = 1
        self.assertTrue(power.wanted(self.store))
        self.st.update(running=0, queued=3)
        self.assertTrue(power.wanted(self.store))

    def test_waiting_work_outside_the_hours_or_over_the_limit_does_not(self):
        self.st["queued"] = 3
        with mock.patch.object(self.engine, "apply_window_open", return_value=False):
            self.assertFalse(power.wanted(self.store))
        with mock.patch.object(self.engine, "daily_cap_reached", return_value=True):
            self.assertFalse(power.wanted(self.store))

    def test_review_mode_never_keeps_it_awake(self):
        p = self.engine.load_profile()
        self.engine.set_auto_mode(p, "review")
        self.engine.save_profile(p)
        self.st["running"] = 1
        self.assertFalse(power.wanted(self.store))


if __name__ == "__main__":
    unittest.main()
