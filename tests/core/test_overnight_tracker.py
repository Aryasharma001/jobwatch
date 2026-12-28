"""The tracker CSV is rewritten at most once per TRACKER_DELAY_S from a timer thread, and flushed at close. Temp home, no network."""
from __future__ import annotations

import csv
import os
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from jobwatch import db as dbmod
from jobwatch.db import Store
from jobwatch.models import Fit, Job


def mk(i):
    return Job(source="greenhouse", company="Acme Corp", token="acme", id=str(i), title=f"Software Engineer {i}",
               location="Remote", url=f"https://example.com/acme/{i}")


class TrackerCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        env = mock.patch.dict(os.environ, {"JOBWATCH_HOME": self._tmp.name})
        env.start()
        self.addCleanup(env.stop)
        self.s = Store()
        self.addCleanup(self.s.close)
        self.csv = Path(self._tmp.name) / "applications.csv"
        self.exports = []
        real = Store.export_tracker_csv

        def counted(store, path=None, **kw):
            self.exports.append(time.monotonic())
            return real(store, path, **kw)
        p = mock.patch.object(Store, "export_tracker_csv", counted)
        p.start()
        self.addCleanup(p.stop)

    def rows(self):
        with open(self.csv, newline="", encoding="utf-8-sig") as f:
            return list(csv.reader(f))

    def add(self, n):
        return self.s.upsert_jobs([mk(i) for i in range(1, n + 1)], [Fit(tier="strong", score=80) for _ in range(n)])


class Debounce(TrackerCase):
    def test_500_rapid_status_writes_cause_few_exports_and_flush_completes_the_file(self):
        ids = self.add(50)
        t0 = time.monotonic()
        for k in range(500):
            self.s.set_application(ids[k % 50], ("QUEUED", "UNCONFIRMED", "SUBMITTED")[k % 3], f"step {k}")
        took = time.monotonic() - t0
        self.assertLessEqual(len(self.exports), 2 + int(took / dbmod.TRACKER_DELAY_S))
        self.assertTrue(self.s.flush_tracker())
        rows = self.rows()
        self.assertEqual(len(rows), 1 + 500)
        self.assertEqual(rows[-1][7], "step 499")
        self.assertFalse(self.s.flush_tracker())      # nothing new: no second write

    def test_the_timer_writes_without_a_flush(self):
        (jid,) = self.add(1)
        with mock.patch.object(dbmod, "TRACKER_DELAY_S", 0.2):
            self.s.set_application(jid, "SUBMITTED", "first")
            for _ in range(300):
                if self.csv.exists() and len(self.rows()) == 2:
                    break
                time.sleep(0.01)
            self.assertEqual(len(self.rows()), 2)
            self.s.set_application(jid, "UNCONFIRMED", "second")
            self.s.set_application(jid, "SUBMITTED", "third")
            for _ in range(300):
                if len(self.rows()) == 4:
                    break
                time.sleep(0.01)
        self.assertEqual([r[7] for r in self.rows()[1:]], ["first", "second", "third"])
        self.assertGreaterEqual(self.exports[1] - self.exports[0], 0.15)   # the second write waited for the delay
        self.assertEqual(len(self.exports), 2)

    def test_reject_restore_and_outcome_are_debounced_too(self):
        (jid,) = self.add(1)
        self.s.set_application(jid, "SUBMITTED", "sent")
        self.s.set_outcome(jid, "interview", "")
        self.s.reject_job(jid)
        self.s.restore_job(jid)
        self.assertLessEqual(len(self.exports), 1)
        self.s.flush_tracker()
        self.assertEqual(self.rows()[-1][6], "SUBMITTED")

    def test_close_writes_the_pending_change(self):
        (jid,) = self.add(1)
        with mock.patch.object(dbmod, "TRACKER_DELAY_S", 3600):
            self.s.set_application(jid, "SUBMITTED", "a")
            self.s.set_application(jid, "UNCONFIRMED", "b")
            self.s.close()
        self.assertEqual([r[7] for r in self.rows()[1:]], ["a", "b"])

    def test_a_locked_file_stays_pending_and_the_next_flush_writes_it(self):
        (jid,) = self.add(1)
        with mock.patch.object(dbmod, "TRACKER_DELAY_S", 3600):
            self.s.set_application(jid, "QUEUED", "w")      # written at once: nothing was written before
            self.assertEqual(len(self.exports), 1)
            self.s.set_application(jid, "SUBMITTED", "x")    # pending for an hour
            real = Path.replace
            calls = []

            def locked(p, target):
                calls.append(p)
                if len(calls) == 1:
                    raise PermissionError("the file is open in a spreadsheet")
                return real(p, target)
            with mock.patch.object(Path, "replace", locked):
                self.assertFalse(self.s.flush_tracker())
                self.assertEqual(self.rows()[-1][7], "w")
                self.assertTrue(self.s.flush_tracker())
        self.assertEqual(self.rows()[-1][7], "x")
        self.assertEqual(sorted(p.name for p in self.csv.parent.glob("applications.csv*")), ["applications.csv"])

    def test_a_home_folder_that_is_gone_is_not_created_again(self):
        sub = Path(self._tmp.name) / "gone"
        sub.mkdir()
        s = Store(sub / "jobwatch.db")
        (jid,) = s.upsert_jobs([mk(1)], [Fit(tier="strong", score=80)])
        with mock.patch.object(dbmod, "TRACKER_DELAY_S", 3600):
            s.set_application(jid, "SUBMITTED", "x")
            s.flush_tracker()
            s.set_application(jid, "UNCONFIRMED", "y")     # pending for an hour
            shutil.rmtree(sub)
            self.assertFalse(s.flush_tracker())
            s.close()
        self.assertFalse(sub.exists())


if __name__ == "__main__":
    unittest.main()
