"""Store.prefetch_jobs / prefetch_events / prefetch_histories: inside a ReadScope one read stands in for a loop of get_job,
application_events and application_history calls, which then return exactly what they return without it; a write in between
reads afresh; outside a scope nothing happens."""
from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path

from jobwatch.db import ReadScope, Store
from jobwatch.models import Fit, Job


class Prefetch(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="jobwatch-prefetch-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.store = Store(Path(self.tmp) / "jobwatch.db")
        self.addCleanup(self.store.close)
        jobs = [Job(source="greenhouse", company="Acme Corp", token="acme", id=str(i), title="Engineer %d" % i, location="Remote",
                    url="https://example.com/acme/%d" % i) for i in range(5)]
        self.ids = self.store.upsert_jobs(jobs, [Fit("strong", 90, families=["backend"], reasons=["a", "b"])] * 5)
        for n, jid in enumerate(self.ids[:4]):
            for status in ("QUEUED", "NEEDS_HUMAN", "ERROR", "SUBMITTED")[:n + 1]:
                self.store.set_application(jid, status, "note %d" % n)
        summary = {"rows": [{"label": "Q", "source": "x"}]}
        self.store.add_application_event(self.ids[1], "server", "answer_summary", "asked", summary)
        self.all = self.ids + [999999]                           # one id that is no job
        self.sql = []
        for conn in (self.store._wconn, self.store._rconn):
            if conn is not None:
                conn.set_trace_callback(self.sql.append)

    def plain(self):
        return ({j: self.store.get_job(j) for j in self.all}, {j: self.store.application_events(j) for j in self.all},
                {j: self.store.application_history(j, 2) for j in self.all})

    def test_the_batched_reads_return_what_the_single_reads_return(self):
        want = self.plain()
        for reader in (False, True):
            with self.subTest(reader=reader), ReadScope(reader=reader):
                self.sql.clear()
                self.store.prefetch_jobs(self.all)
                self.store.prefetch_events(self.all)
                self.store.prefetch_histories(self.all, 2)
                self.assertEqual(len(self.sql), 4, "two reads for the jobs, one for the logs, one for the histories")
                got = self.plain()
                self.assertEqual(len(self.sql), 4, "every call came from the batch")
            self.assertEqual(got, want)
        self.assertIsNone(want[0][999999])
        self.assertEqual(want[1][999999], [])
        self.assertEqual([h["status"] for h in want[2][self.ids[3]]], ["SUBMITTED", "ERROR"])

    def test_callers_get_their_own_copies(self):
        with ReadScope(reader=True):
            self.store.prefetch_jobs(self.ids)
            self.store.prefetch_events(self.ids)
            job = self.store.get_job(self.ids[1])
            job["families"].append("changed")
            job["title"] = "changed"
            self.store.application_events(self.ids[1])[-1]["data"]["rows"].append("changed")
            self.assertEqual(self.store.get_job(self.ids[1])["families"], ["backend"])
            self.assertEqual(self.store.get_job(self.ids[1])["title"], "Engineer 1")
            self.assertEqual(self.store.application_events(self.ids[1])[-1]["data"], {"rows": [{"label": "Q", "source": "x"}]})

    def test_a_write_after_the_batch_reads_afresh(self):
        with ReadScope(reader=True):
            self.store.prefetch_jobs(self.ids)
            self.store.prefetch_histories(self.ids, 5)
            self.store.set_application(self.ids[0], "FILLED", "later")
            self.assertEqual(self.store.get_job(self.ids[0])["app_status"], "FILLED")
            self.assertEqual(self.store.application_history(self.ids[0], 5)[0]["status"], "FILLED")

    def test_outside_a_scope_nothing_is_read_or_kept(self):
        self.sql.clear()
        self.store.prefetch_jobs(self.ids)
        self.store.prefetch_events(self.ids)
        self.store.prefetch_histories(self.ids)
        self.assertEqual(self.sql, [])
        self.store.get_job(self.ids[0])
        self.store.get_job(self.ids[0])
        self.assertEqual(len(self.sql), 4, "two reads per call, as before")

    def test_many_ids_are_read_in_chunks(self):
        with ReadScope():
            self.sql.clear()
            self.store.prefetch_events(list(range(1, 1201)))
            self.assertEqual(len(self.sql), 3)
            self.assertEqual(self.store.application_events(1100), [])
            self.assertEqual(len(self.sql), 3)


if __name__ == "__main__":
    unittest.main()
