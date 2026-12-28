"""The extension's /plan never allows Submit on a vendor that is assist-only by default: not after the owner's trust promoted it
(promotion is for jobwatch's own browsers, which probe and drop back), and not when the page the extension is on belongs to such a
vendor although the job's stored source is another one."""
from __future__ import annotations

import unittest

from jobwatch.apply import learned
from jobwatch.ext import plan as ext_plan
from tests.apply.test_learned_confirmation import FakeStore, sig

FIELDS = [{"ref": "f1", "label": "First name", "kind": "text", "required": True, "name": "first_name"},
          {"ref": "f2", "label": "Email", "kind": "text", "required": True, "name": "email"}]
ANSWERS = {"first_name": "Test", "last_name": "User", "name": "Test User", "email": "test@example.com"}


def job(src, url):
    return {"id": 1, "source": src, "token": "acme", "job_id": "4000001", "url": url, "apply_url": url, "title": "Engineer",
            "company": "Acme Corp"}


class PromotedVendors(unittest.TestCase):
    def setUp(self):
        learned.reset()
        self.addCleanup(learned.reset)

    def test_a_promoted_vendor_is_still_assist_for_the_extension(self):
        for src, url, shape in (("breezy", "https://acme.breezy.hr/p/0c0000000001-software-engineer/apply",
                                 "*.breezy.hr/p/{id}/apply/done"),
                                ("workable", "https://apply.workable.com/acme/j/F88446C814/apply/",
                                 "*.workable.com/{name}/j/{id}/apply/done")):
            with self.subTest(src=src):
                learned.load(FakeStore(**{learned.SEEN_PREFIX + src: sig(shape=shape), learned.TRUST_KEY: 1}), "2026-12-28")
                self.assertTrue(learned.promoted_on(src))
                r = ext_plan.build(job(src, url), {"url": url, "fields": FIELDS}, ANSWERS, "auto")
                self.assertEqual((r["verdict"], r["submit_allowed"]), ("assist", False))
                self.assertIn("you", r["reason"])

    def test_the_page_s_vendor_counts_too(self):
        gh = "https://job-boards.greenhouse.io/acme/jobs/4000001"
        for url in ("https://acme.teamtailor.com/jobs/1-engineer/applications/new",
                    "https://acme.pinpointhq.com/en/postings/x/applications/new",
                    "https://acme.jobs.personio.de/job/1?display=en#apply",
                    "https://acme.breezy.hr/p/1-engineer/apply"):
            with self.subTest(url=url):
                r = ext_plan.build(job("greenhouse", gh), {"url": url, "fields": FIELDS}, ANSWERS, "auto")
                self.assertEqual((r["verdict"], r["submit_allowed"]), ("assist", False))

    def test_a_greenhouse_job_on_greenhouse_may_still_submit(self):
        gh = "https://job-boards.greenhouse.io/acme/jobs/4000001"
        r = ext_plan.build(job("greenhouse", gh), {"url": gh, "fields": FIELDS}, ANSWERS, "auto")
        self.assertEqual((r["verdict"], r["submit_allowed"]), ("auto", True))


if __name__ == "__main__":
    unittest.main()
