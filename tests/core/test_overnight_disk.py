"""Disk hygiene for a long night: old screenshots and stale throwaway browser profiles are removed, hung runs are counted.
Temp folders only; no browser is started."""
from __future__ import annotations

import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from jobwatch import paths
from jobwatch.apply import runner
from jobwatch.db import Store
from jobwatch.models import Fit, Job

DAY = 86400.0


def touch(p: Path, age_s: float, size: int = 10, now: float = None) -> Path:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"x" * size)
    t = (now or time.time()) - age_s
    os.utime(p, (t, t))
    return p


class Screenshots(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.d = Path(self._tmp.name) / "screenshots"
        self.now = time.time()

    def names(self):
        return sorted(p.name for p in self.d.iterdir())

    def test_old_screenshots_go_unless_a_person_still_needs_them(self):
        touch(self.d / "sent.png", 4 * DAY)
        touch(self.d / "needs.png", 30 * DAY)
        touch(self.d / "recent.png", 2 * DAY)
        touch(self.d / "notes.txt", 30 * DAY)
        out = paths.sweep_screenshots({"needs.png"}, now=self.now, folder=self.d)
        self.assertEqual(self.names(), ["needs.png", "notes.txt", "recent.png"])
        self.assertEqual(out["deleted"], 1)

    def test_the_folder_is_capped_oldest_first_kept_ones_last_fresh_ones_never(self):
        touch(self.d / "a_old_kept.png", 2.5 * DAY, 100)
        touch(self.d / "b_old.png", 2 * DAY, 100)
        touch(self.d / "c_mid.png", 1 * DAY, 100)
        touch(self.d / "d_kept.png", 0.5 * DAY, 100)
        touch(self.d / "e_fresh.png", 60, 100)
        paths.sweep_screenshots({"a_old_kept.png", "d_kept.png"}, now=self.now, folder=self.d, max_bytes=250)
        self.assertEqual(self.names(), ["d_kept.png", "e_fresh.png"])
        paths.sweep_screenshots({"d_kept.png"}, now=self.now, folder=self.d, max_bytes=50)
        self.assertEqual(self.names(), ["e_fresh.png"])

    def test_never_raises_and_ignores_links(self):
        self.assertEqual(paths.sweep_screenshots(now=self.now, folder=self.d / "missing")["deleted"], 0)
        target = touch(Path(self._tmp.name) / "elsewhere" / "keep.png", 30 * DAY)
        self.d.mkdir()
        try:
            os.symlink(target, self.d / "link.png")
        except (OSError, NotImplementedError):
            self.skipTest("no symlinks here")
        paths.sweep_screenshots(now=self.now, folder=self.d)
        self.assertTrue(target.exists())

    def test_which_screenshots_are_kept_comes_from_the_latest_rows(self):
        with mock.patch.dict(os.environ, {"JOBWATCH_HOME": self._tmp.name}):
            s = Store()
            self.addCleanup(s.close)
            ids = s.upsert_jobs([Job(source="greenhouse", company="Acme Corp", token="acme", id=str(i), title="Engineer")
                                 for i in range(4)], [Fit(tier="strong", score=80)] * 4)
            notes = [("NEEDS_HUMAN", "no Submit button found; screenshot: /x/screenshots/aaa.png"),
                     ("SUBMITTED", "auto-submitted; screenshot: /x/screenshots/bbb.png"),
                     ("UNCONFIRMED", "submitted but no confirmation page was detected; screenshot: C:\\j\\screenshots\\ccc.png"),
                     ("FILLED", "filled, not submitted; screenshot: /x/screenshots/ddd.png")]
            for jid, (status, note) in zip(ids, notes):
                s.set_application(jid, status, note)
            own = {os.path.basename(runner.screenshot_path(s.get_job(ids[i]))) for i in (0, 2)}   # the waiting and unconfirmed jobs' own names
            self.assertEqual(runner.screenshots_to_keep(s), {"aaa.png", "ccc.png"} | own)
            for name, age in (("aaa.png", 9), ("bbb.png", 9), ("ccc.png", 9), ("ddd.png", 9), ("eee.png", 1)):
                touch(Path(self._tmp.name) / "screenshots" / name, age * DAY)
            with mock.patch.object(paths, "sweep_temp_profiles", return_value=0):
                out = runner.housekeeping(s)
            self.assertEqual(out["screenshots"]["deleted"], 2)
            self.assertEqual(sorted(p.name for p in (Path(self._tmp.name) / "screenshots").iterdir()),
                             ["aaa.png", "ccc.png", "eee.png"])


class TempProfiles(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.now = time.time()

    def profile(self, name, age_s):
        d = self.base / name
        touch(d / "Default" / "Cookies", age_s)
        touch(d / "Local State", age_s)
        t = self.now - age_s
        os.utime(d / "Default", (t, t))
        os.utime(d, (t, t))
        return d

    def test_only_stale_folders_with_the_exact_prefix_go(self):
        old = self.profile("jobwatch-run-old1", 2 * 3600)
        new = self.profile("jobwatch-run-new1", 60)
        live = self.profile("jobwatch-run-live", 2 * 3600)
        other = self.profile("other-run-old", 2 * 3600)
        near = self.profile("xjobwatch-run-old", 2 * 3600)
        f = touch(self.base / "jobwatch-run-file", 2 * 3600)
        n = paths.sweep_temp_profiles(now=self.now, skip=[str(live)], tmp_dir=str(self.base))
        self.assertEqual(n, 1)
        self.assertFalse(old.exists())
        for p in (new, live, other, near, f):
            self.assertTrue(p.exists(), p)

    def test_a_recent_file_inside_keeps_the_folder(self):
        d = self.profile("jobwatch-run-busy", 2 * 3600)
        touch(d / "lockfile", 10)
        os.utime(d, (self.now - 7200, self.now - 7200))
        self.assertEqual(paths.sweep_temp_profiles(now=self.now, tmp_dir=str(self.base)), 0)
        self.assertTrue(d.exists())

    def test_symlinks_are_never_followed_or_removed(self):
        outside = self.profile("outside-target", 2 * 3600)
        link = self.base / "jobwatch-run-link"
        try:
            os.symlink(outside, link, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("no symlinks here")
        inner = self.profile("jobwatch-run-withlink", 2 * 3600)
        os.symlink(outside, inner / "escape", target_is_directory=True)
        t = self.now - 7200
        os.utime(inner, (t, t))
        os.utime(inner / "escape", (t, t), follow_symlinks=False)
        os.utime(link, (t, t), follow_symlinks=False)
        removed, real = [], paths.shutil.rmtree

        def rmtree(p, *a, **k):
            removed.append(os.path.basename(p))
            return real(p, *a, **k)
        with mock.patch.object(paths.shutil, "rmtree", rmtree):
            paths.sweep_temp_profiles(now=self.now, tmp_dir=str(self.base))
        self.assertEqual(removed, ["jobwatch-run-withlink"])          # the link itself is never handed to rmtree
        self.assertTrue(os.path.lexists(link))
        self.assertFalse(inner.exists())
        self.assertTrue((outside / "Default" / "Cookies").exists())

    def test_never_raises(self):
        self.assertEqual(paths.sweep_temp_profiles(tmp_dir=str(self.base / "missing")), 0)


class HungRuns(unittest.TestCase):
    def setUp(self):
        self.release = threading.Event()
        self.addCleanup(self.release.set)
        self.stop = {"on": False}
        for p in (mock.patch.object(runner, "_browse", self._hang), mock.patch.object(runner, "maybe_housekeeping", lambda *a, **k: False)):
            p.start()
            self.addCleanup(p.stop)
        self.dirs = []

    def _hang(self, job, plan, pw, auto_submit, on_event, headless, answers, assist_reason, unattended, profile_dir, *rest):
        self.dirs.append(profile_dir)
        self.release.wait(10)
        return "ERROR", "stopped"

    def start(self, i):
        t = threading.Thread(target=runner._run_in_browser,
                             args=({"source": "greenhouse", "token": "acme", "job_id": str(i)}, None, None, True,
                                   lambda level, msg: None, True),
                             kwargs={"unattended": True, "should_stop": lambda: self.stop["on"]}, daemon=True)
        t.start()
        return t

    def test_runs_the_watchdog_gave_up_on_are_counted_until_they_return(self):
        threads = [self.start(i) for i in range(3)]
        for _ in range(500):
            if len(self.dirs) == 3:
                break
            time.sleep(0.01)
        self.assertEqual(runner.abandoned_runs(), [])          # running, nobody asked them to stop
        self.stop["on"] = True
        self.assertEqual(len(runner.abandoned_runs()), 3)
        self.assertTrue(runner.too_many_abandoned(limit=3))
        self.assertFalse(runner.too_many_abandoned(limit=4))
        self.assertFalse(runner.too_many_abandoned())
        self.assertEqual({r["job"]["id"] for r in runner.abandoned_runs()}, {"0", "1", "2"})
        self.release.set()
        for t in threads:
            t.join(5)
        self.assertEqual(runner.abandoned_runs(), [])
        for d in self.dirs:
            self.assertTrue(os.path.basename(d).startswith(paths.TEMP_PROFILE_PREFIX))
            self.assertFalse(os.path.exists(d))

    def test_housekeeping_keeps_the_profiles_of_runs_still_alive(self):
        t = self.start(9)
        for _ in range(500):
            if self.dirs:
                break
            time.sleep(0.01)
        seen = {}

        def sweep(now=None, skip=()):
            seen["skip"] = list(skip)
            return 0
        with mock.patch.object(paths, "sweep_temp_profiles", sweep):
            runner.housekeeping()
        self.assertEqual(seen["skip"], self.dirs)
        self.release.set()
        t.join(5)


class Throttle(unittest.TestCase):
    def setUp(self):
        saved = dict(runner._hk)
        self.addCleanup(runner._hk.update, saved)
        runner._hk.update(at=None, store=None, running=False)
        self.calls = []
        done = threading.Event()
        self.done = done

        def fake(store=None, now=None):
            self.calls.append((store, now))
            done.set()
        p = mock.patch.object(runner, "housekeeping", fake)
        p.start()
        self.addCleanup(p.stop)

    def wait(self):
        self.assertTrue(self.done.wait(5))
        self.done.clear()
        for _ in range(500):
            if not runner._hk["running"]:
                return
            time.sleep(0.01)

    def test_at_most_once_an_hour_with_the_store_given_at_startup(self):
        store = mock.Mock()
        self.assertTrue(runner.maybe_housekeeping(store, now=1000.0))
        self.wait()
        self.assertFalse(runner.maybe_housekeeping(now=1000.0 + 600))
        self.assertTrue(runner.maybe_housekeeping(now=1000.0 + 3601))
        self.wait()
        self.assertEqual([c[0] for c in self.calls], [store, store])


if __name__ == "__main__":
    unittest.main()
