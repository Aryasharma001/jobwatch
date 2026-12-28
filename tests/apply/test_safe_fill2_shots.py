"""The screenshot sweep keeps the screenshots of jobs that wait for a person even when the jobwatch folder's path holds a space
(C:\\Users\\Test User\\...) or the note is so long that the database cut off its end, where the screenshot path was."""
from __future__ import annotations

import os
import shutil
import tempfile
import time
import unittest
from pathlib import Path

from jobwatch import paths
from jobwatch.apply import runner
from jobwatch.models import Fit, Job


class KeepWithSpaces(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="jobwatch test home ")
        self.addCleanup(shutil.rmtree, self.dir, True)
        old = os.environ.get("JOBWATCH_HOME")
        os.environ["JOBWATCH_HOME"] = os.path.join(self.dir, "Test User", ".jobwatch")
        self.addCleanup(lambda: os.environ.pop("JOBWATCH_HOME") if old is None else os.environ.update(JOBWATCH_HOME=old))
        from jobwatch.db import Store
        self.store = Store()
        self.addCleanup(self.store.close)
        jobs = [Job(source="greenhouse", company="Acme Corp", token="acme", id=str(4000000 + i), title="Software Engineer",
                    url=f"https://example.com/acme/{i}") for i in range(3)]
        self.store.upsert_jobs(jobs, [Fit(tier="strong", score=80)] * 3)
        self.rows = {r["job_id"]: r for r in (self.store.get_job(i) for i in range(1, 10)) if r}

    def shot(self, row) -> str:
        p = runner.screenshot_path(row)
        Path(p).write_bytes(b"\x89PNG fake")
        old = time.time() - 4 * 86400
        os.utime(p, (old, old))
        return p

    def test_screenshots_of_jobs_that_wait_for_you_survive_the_sweep(self):
        short, long_, done = (self.rows[str(4000000 + i)] for i in range(3))
        p1, p2, p3 = self.shot(short), self.shot(long_), self.shot(done)
        self.assertIn(" ", p1)
        self.store.set_application(short["id"], "NEEDS_HUMAN", f"submit not confirmed: the form is still showing; check the "
                                                               f"browser/screenshot: {p1}")
        missing = "missing: " + "; ".join(f"Question number {i} about something long enough" for i in range(60)) + " [question]"
        self.assertGreater(len(missing), 2100)
        self.store.set_application(long_["id"], "NEEDS_HUMAN", f"{missing}; screenshot: {p2}")
        self.store.set_application(done["id"], "SUBMITTED", f"auto-submitted; screenshot: {p3}")
        keep = runner.screenshots_to_keep(self.store)
        self.assertEqual(keep, {os.path.basename(p1), os.path.basename(p2)})
        out = runner.housekeeping(self.store)
        self.assertEqual(out["screenshots"]["deleted"], 1)
        self.assertEqual(sorted(os.listdir(paths.screenshots_dir())), sorted([os.path.basename(p1), os.path.basename(p2)]))


if __name__ == "__main__":
    unittest.main()
