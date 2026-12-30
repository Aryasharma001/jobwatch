"""The old send-to-extension queue (ext.queue), which other modules still read; nothing serves it to the extension any more."""
from __future__ import annotations

import unittest

from jobwatch.ext import queue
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


if __name__ == "__main__":
    unittest.main()
