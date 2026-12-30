from __future__ import annotations

import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from jobwatch import notify
from jobwatch.engine import CycleResult
from jobwatch.models import Profile
from jobwatch.scheduler import Scheduler

from tests.web.helpers import Base

ROOT = Path(__file__).resolve().parents[2]


def wait_for(cond, timeout=8.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


class SchedulerTests(Base):
    def make(self, **kw):
        self.calls = {"watch": 0, "market": 0}
        self.gate = None

        def watch(store, profile, **k):
            self.calls["watch"] += 1
            if self.gate:
                self.gate.wait(5)
            if k.get("on_progress"):
                k["on_progress"](1, 2)
            return CycleResult(kind="watch", started=time.time(), finished=time.time(), companies=2)

        def market(store, profile, **k):
            self.calls["market"] += 1
            return CycleResult(kind="market")

        kw.setdefault("jitter", 0)
        kw.setdefault("first_market_delay", 9999)
        s = Scheduler(self.store, load_profile=lambda: Profile(interval_minutes=60), watch_fn=watch, market_fn=market,
                      feeds_fn=lambda *a, **k: CycleResult(kind="feeds"), first_feeds_delay=9999, rescore_at_start=False,
                      tick=0.02, **kw)
        self.addCleanup(s.stop)
        return s

    def test_runs_immediately_then_waits_with_countdown(self):
        s = self.make()
        self.assertFalse(s.status()["running"])
        s.start()
        self.assertTrue(wait_for(lambda: s.status()["last_watch"] is not None))
        self.assertTrue(wait_for(lambda: s.status()["state"] == "waiting"))
        st = s.status()
        self.assertTrue(st["running"])
        self.assertGreater(st["next_watch_at"], time.time() + 290)     # 5 minutes after it started, whatever the profile says
        self.assertLess(st["next_watch_at"], time.time() + 301)
        self.assertEqual(self.calls["watch"], 1)
        self.assertIn("Dream companies check", st["last_watch"]["summary"])

    def test_checking_state_and_progress_visible(self):
        s = self.make()
        self.gate = threading.Event()
        s.start()
        self.assertTrue(wait_for(lambda: s.status()["state"] == "checking"))
        self.assertEqual(s.status()["what"], "your dream companies")
        self.gate.set()
        self.assertTrue(wait_for(lambda: s.status()["state"] == "waiting"))

    def test_run_now_triggers_cycle_and_market(self):
        s = self.make()
        s.start()
        wait_for(lambda: s.status()["last_watch"] is not None)
        s.run_now("watch")
        self.assertTrue(wait_for(lambda: self.calls["watch"] == 2))
        s.run_now("market")
        self.assertTrue(wait_for(lambda: self.calls["market"] == 1))
        self.assertTrue(wait_for(lambda: s.status()["last_market"] is not None))

    def test_market_respects_disabled_setting(self):
        s = self.make(market_enabled=lambda: False, first_market_delay=0)
        s.start()
        wait_for(lambda: s.status()["last_watch"] is not None)
        time.sleep(0.3)
        self.assertEqual(self.calls["market"], 0)

    def test_exceptions_never_kill_the_thread(self):
        s = self.make()
        n = {"i": 0}

        def flaky(store, profile, **k):
            n["i"] += 1
            if n["i"] == 1:
                raise RuntimeError("network on fire")
            return CycleResult(kind="watch")
        s._fns["dream"] = flaky
        s.start()
        self.assertTrue(wait_for(lambda: n["i"] == 1 and s.status()["state"] == "waiting"))
        self.assertIn("RuntimeError", s.status()["last_error"])
        s.run_now("watch")
        self.assertTrue(wait_for(lambda: n["i"] == 2))
        self.assertTrue(s._thread.is_alive())

    def test_graceful_stop(self):
        s = self.make()
        s.start()
        wait_for(lambda: s.status()["last_watch"] is not None)
        s.stop()
        self.assertFalse(s._thread.is_alive())
        st = s.status()
        self.assertFalse(st["running"])
        self.assertEqual(st["state"], "idle")

    def test_jitter_bounds(self):
        s = self.make(jitter=30)
        for _ in range(50):
            d = s._next("watch") - time.time()
            self.assertTrue(300 - 31 <= d <= 300 + 31)


class NotifyTests(unittest.TestCase):
    def setUp(self):
        notify.clear_feed()

    def test_feed_ids_and_since(self):
        a = notify.notify("t1", "m1", False, os_level=False)
        b = notify.notify("t2", "m2", True, link="/jobs", os_level=False)
        self.assertEqual(b["id"], a["id"] + 1)
        self.assertEqual([x["title"] for x in notify.alerts_since(a["id"])], ["t2"])
        self.assertTrue(notify.alerts_since(0)[-1]["loud"])
        self.assertEqual(notify.latest_id(), b["id"])

    def test_never_raises_even_if_os_tools_explode(self):
        old = notify.OS_ENABLED
        notify.OS_ENABLED = True
        try:
            with mock.patch.object(subprocess, "run", side_effect=OSError("no such tool")), \
                    mock.patch.object(notify.time, "sleep"), mock.patch("builtins.print"):
                entry = notify.notify("title", 'message with "quotes" and \\ backslash\nand newline', True, "speak")
                self.assertTrue(entry["id"])
                notify._os_alert("t", "m", True, "s")   # direct call also never raises
        finally:
            notify.OS_ENABLED = old

    def test_feed_is_bounded(self):
        for i in range(notify.FEED_MAX + 300):           # the feed keeps FEED_MAX (1000, was 200), the oldest go first
            notify.push_alert(f"t{i}", "m")
        kept = notify.alerts_since(0, limit=5000)
        self.assertEqual(len(kept), notify.FEED_MAX)
        self.assertEqual(kept[0]["title"], "t300")

    def test_macos_message_is_sanitised_for_applescript(self):
        if sys.platform != "darwin":
            self.skipTest("macOS only")
        calls = []
        with mock.patch.object(subprocess, "run", side_effect=lambda cmd, **k: calls.append(cmd)):
            notify._os_alert('He said "hi" \\', 'x" & do shell script "evil', True, "")
        osa = [c for c in calls if c[0] == "osascript"][0][2]
        self.assertNotIn('\\', osa)
        self.assertEqual(osa.count('"'), 4)   # only the two pairs we add ourselves


class LauncherTests(unittest.TestCase):
    def test_run_py_works_from_any_directory(self):
        r = subprocess.run([sys.executable, str(ROOT / "run.py"), "--help"], cwd="/", capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("--no-browser", r.stdout)

    def test_module_entry_point(self):
        env = {"PYTHONPATH": str(ROOT / "src"), "PATH": ""}
        r = subprocess.run([sys.executable, "-m", "jobwatch", "--help"], cwd="/", capture_output=True, text=True, timeout=60, env=env)
        self.assertEqual(r.returncode, 0, r.stderr)


if __name__ == "__main__":
    unittest.main()
