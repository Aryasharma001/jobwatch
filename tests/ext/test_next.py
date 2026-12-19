"""The send-to-extension queue and GET /api/ext/next (long-poll, leases, off-limits exclusion)."""
from __future__ import annotations

import os
import unittest

from jobwatch.ext import guard, queue
from jobwatch.models import Job, Profile

from tests.ext.base import ExtBase


class NextBase(ExtBase):
    def setUp(self):
        super().setUp()
        self.pair()

    def add_url_job(self, i, url, source="remoteok"):
        j = Job(source=source, company="Acme Corp", token="acme", id=str(i), title="Backend Engineer", location="Remote",
                url=url, apply_url=url, posted="2026-12-10")
        return self.store.upsert_jobs([j], [self.match.score(j, Profile())])[0]


class Queue(NextBase):
    def test_add_remove_list(self):
        a, b = self.add_job(1, "Backend Engineer"), self.add_job(2, "Platform Engineer")
        self.assertTrue(queue.add(self.store, a))
        self.assertTrue(queue.add(self.store, b))
        self.assertTrue(queue.add(self.store, a))
        self.assertEqual(queue.list(self.store), [a, b])
        self.assertEqual(self.store.get_setting(queue.QUEUE_KEY), [a, b])
        queue.remove(self.store, a)
        self.assertEqual(queue.list(self.store), [b])
        queue.remove(self.store, 12345)
        self.assertEqual(queue.list(self.store), [b])

    def test_unknown_and_off_limits_jobs_are_refused(self):
        self.assertFalse(queue.add(self.store, 9999))
        for i, url in enumerate(("https://www.linkedin.com/jobs/view/1", "https://in.indeed.com/viewjob?jk=1",
                                 "https://www.naukri.com/job-listings-1", "https://www.glassdoor.co.in/job/1",
                                 "https://www.instahyre.com/job-1", "https://wellfound.com/jobs/1", "https://cutshort.io/job/1",
                                 "https://lnkd.in/abc"), start=10):
            with self.subTest(url=url):
                self.assertFalse(queue.add(self.store, self.add_url_job(i, url)))
        self.assertEqual(queue.list(self.store), [])

    def test_a_fill_only_mark_is_set_cleared_by_a_normal_add_and_by_remove(self):
        a, b = self.add_job(1, "Backend Engineer"), self.add_job(2, "Platform Engineer")
        self.assertTrue(queue.add(self.store, a, fill_only=True))
        self.assertTrue(queue.add(self.store, b))
        self.assertEqual((queue.list(self.store), queue.fill_only(self.store)), ([a, b], [a]))
        self.assertTrue(queue.add(self.store, a))
        self.assertEqual((queue.list(self.store), queue.fill_only(self.store)), ([a, b], []))
        queue.add(self.store, b, fill_only=True)
        queue.remove(self.store, b)
        self.assertEqual((queue.list(self.store), queue.fill_only(self.store)), ([a], []))
        self.assertFalse(queue.add(self.store, 9999, fill_only=True))
        self.assertEqual(queue.fill_only(self.store), [])
        self.store.set_setting(queue.FILL_ONLY_KEY, ["x", None, a, a, -3])
        self.assertEqual(queue.fill_only(self.store), [a])

    def test_garbage_in_the_setting_is_ignored(self):
        a = self.add_job(1, "Backend Engineer")
        self.store.set_setting(queue.QUEUE_KEY, ["x", None, a, a, -3])
        self.assertEqual(queue.list(self.store), [a])
        self.store.set_setting(queue.QUEUE_KEY, {"bad": 1})
        self.assertEqual(queue.list(self.store), [])


class Next(NextBase):
    def test_empty_queue_returns_null_without_waiting(self):
        s, _h, b = self.ext("GET", "/api/ext/next")
        self.assertEqual((s, b), (200, {"job": None}))
        self.assertEqual(self.clock.slept, 0)

    def test_long_poll_waits_in_one_second_steps_and_is_clamped(self):
        self.assertEqual(self.ext("GET", "/api/ext/next?wait=5")[2], {"job": None})
        self.assertEqual(self.clock.slept, 5)
        self.clock.slept = 0
        self.assertEqual(self.ext("GET", "/api/ext/next?wait=999")[2], {"job": None})
        self.assertEqual(self.clock.slept, 20)
        self.clock.slept = 0
        for bad in ("-4", "abc", ""):
            self.assertEqual(self.ext("GET", "/api/ext/next?wait=" + bad)[2], {"job": None})
        self.assertEqual(self.clock.slept, 0)

    def test_long_poll_returns_a_job_queued_while_waiting(self):
        jid = self.add_job(1, "Backend Engineer")
        real = self.clock.sleep

        def sleep(s):
            real(s)
            if self.clock.slept >= 3:
                queue.add(self.store, jid)
        self.st.sleep = sleep
        s, _h, b = self.ext("GET", "/api/ext/next?wait=20")
        self.assertEqual(b["job"]["id"], jid)
        self.assertEqual(self.clock.slept, 3)

    def test_job_shape(self):
        resume = os.path.join(self.tmp, "resume.pdf")
        with open(resume, "wb") as f:
            f.write(b"%PDF-1.4 test")
        self.apply.answers["resume_path"] = resume
        jid = self.add_job(1, "Backend Engineer")
        queue.add(self.store, jid)
        job = self.ext("GET", "/api/ext/next")[2]["job"]
        self.assertEqual(set(job), {"id", "url", "title", "company", "source", "reason", "resume"})
        self.assertEqual((job["id"], job["title"], job["company"], job["source"], job["resume"]),
                         (jid, "Backend Engineer", "Acme Corp", "greenhouse", True))
        self.assertEqual(job["url"], "https://job-boards.greenhouse.io/acme/jobs/1")
        self.assertTrue(job["reason"])

    def test_resume_flag_false_without_a_file(self):
        queue.add(self.store, self.add_job(1, "Backend Engineer"))
        self.assertIs(self.ext("GET", "/api/ext/next")[2]["job"]["resume"], False)

    def test_lease_hands_each_job_out_once_per_lease(self):
        a, b = self.add_job(1, "Backend Engineer"), self.add_job(2, "Platform Engineer")
        queue.add(self.store, a)
        queue.add(self.store, b)
        self.assertEqual(self.ext("GET", "/api/ext/next")[2]["job"]["id"], a)
        self.assertEqual(self.ext("GET", "/api/ext/next")[2]["job"]["id"], b)
        self.assertIsNone(self.ext("GET", "/api/ext/next")[2]["job"])
        self.clock.t += guard.LEASE_S - 1
        self.assertIsNone(self.ext("GET", "/api/ext/next")[2]["job"])
        self.clock.t += 2
        self.assertEqual(self.ext("GET", "/api/ext/next")[2]["job"]["id"], a)

    def test_off_limits_jobs_are_never_handed_out(self):
        bad = [self.add_url_job(10, "https://www.linkedin.com/jobs/view/1"),
               self.add_url_job(11, "https://www.naukri.com/job-listings-1", source="greenhouse"),
               self.add_url_job(12, "https://in.indeed.com/viewjob?jk=1")]
        good = self.add_job(1, "Backend Engineer")
        self.store.set_setting(queue.QUEUE_KEY, bad + [good])
        self.assertEqual(self.ext("GET", "/api/ext/next")[2]["job"]["id"], good)
        self.assertIsNone(self.ext("GET", "/api/ext/next")[2]["job"])
        self.assertEqual(queue.list(self.store), [good])

    def test_submitted_and_deleted_jobs_drop_out(self):
        done = self.add_job(1, "Backend Engineer")
        self.store.set_application(done, "SUBMITTED", "applied")
        self.store.set_setting(queue.QUEUE_KEY, [done, 4242])
        self.assertIsNone(self.ext("GET", "/api/ext/next")[2]["job"])
        self.assertEqual(queue.list(self.store), [])


if __name__ == "__main__":
    unittest.main()
