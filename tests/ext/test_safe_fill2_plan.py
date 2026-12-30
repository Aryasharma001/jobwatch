"""The extension's /plan never allows Submit on any vendor: not after the owner's trust promoted one (promotion is for
jobwatch's own browsers), not when the page belongs to another vendor than the job's stored source, and not on the job's own
vendor page."""
from __future__ import annotations

import unittest

from jobwatch.apply import learned
from jobwatch.ext import plan as ext_plan
from tests.apply.test_learned_confirmation import FakeStore, sig

FIELDS = [{"ref": "f1", "label": "First name", "kind": "text", "required": True, "name": "first_name"},
          {"ref": "f2", "label": "Email", "kind": "text", "required": True, "name": "email"}]
ANSWERS = {"first_name": "Test", "last_name": "User", "name": "Test User", "email": "test@example.com"}
GH = "https://job-boards.greenhouse.io/acme/jobs/4000001"


def job(src, url):
    return {"id": 1, "source": src, "token": "acme", "job_id": "4000001", "url": url, "apply_url": url, "title": "Engineer",
            "company": "Acme Corp"}


class PromotedVendors(unittest.TestCase):
    def setUp(self):
        learned.reset()
        self.addCleanup(learned.reset)

    def test_a_promoted_vendor_is_filled_and_never_submittable(self):
        for src, url, shape in (("breezy", "https://acme.breezy.hr/p/0c0000000001-software-engineer/apply",
                                 "*.breezy.hr/p/{id}/apply/done"),
                                ("workable", "https://apply.workable.com/acme/j/F88446C814/apply/",
                                 "*.workable.com/{name}/j/{id}/apply/done")):
            with self.subTest(src=src):
                learned.load(FakeStore(**{learned.SEEN_PREFIX + src: sig(shape=shape), learned.TRUST_KEY: 1}), "2026-12-28")
                self.assertTrue(learned.promoted_on(src))
                r = ext_plan.build(job(src, url), {"url": url, "fields": FIELDS}, ANSWERS)
                self.assertEqual((r["verdict"], r["submit_allowed"]), ("assist", False))
                self.assertEqual({f["ref"] for f in r["fills"]}, {"f1", "f2"})

    def test_the_page_s_vendor_and_the_job_s_own_vendor_page_alike(self):
        for url in ("https://acme.teamtailor.com/jobs/1-engineer/applications/new",
                    "https://acme.pinpointhq.com/en/postings/x/applications/new",
                    "https://acme.jobs.personio.de/job/1?display=en#apply",
                    "https://acme.breezy.hr/p/1-engineer/apply", GH):
            with self.subTest(url=url):
                r = ext_plan.build(job("greenhouse", GH), {"url": url, "fields": FIELDS}, ANSWERS)
                self.assertEqual((r["verdict"], r["submit_allowed"]), ("assist", False))


if __name__ == "__main__":
    unittest.main()
