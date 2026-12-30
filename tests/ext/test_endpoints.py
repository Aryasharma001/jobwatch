"""GET /api/ext/resume, POST /api/ext/result and POST /api/ext/harvest."""
from __future__ import annotations

import base64
import json
import os
import unittest

from jobwatch.ext import files

from tests.ext.base import ExtBase


class Resume(ExtBase):
    def setUp(self):
        super().setUp()
        self.pair()

    def write(self, name, data=b"%PDF-1.4 test"):
        p = os.path.join(self.tmp, name)
        with open(p, "wb") as f:
            f.write(data)
        return p

    def test_returns_the_file(self):
        p = self.write("Test User Resume.pdf")
        self.apply.answers["resume_path"] = p
        s, h, b = self.ext("GET", "/api/ext/resume")
        self.assertEqual(s, 200)
        self.assertEqual((b["name"], b["type"], b["size"]), ("Test User Resume.pdf", "application/pdf", 13))
        self.assertEqual(base64.b64decode(b["data_b64"]), b"%PDF-1.4 test")
        self.assertNotIn(self.tmp, json.dumps(b))
        self.assertEqual(h["cache-control"], "no-store")

    def test_docx_type_and_quoted_path(self):
        self.apply.answers["resume_path"] = '"%s"' % self.write("cv.docx", b"PK")
        b = self.ext("GET", "/api/ext/resume")[2]
        self.assertEqual(b["type"], "application/vnd.openxmlformats-officedocument.wordprocessingml.document")

    def test_cover_letter_kind(self):
        self.apply.answers["cover_letter_path"] = self.write("cover.txt", b"Dear Acme Corp")
        b = self.ext("GET", "/api/ext/resume?kind=cover_letter")[2]
        self.assertEqual((b["name"], b["type"]), ("cover.txt", "text/plain"))
        self.assertEqual(self.ext("GET", "/api/ext/resume?kind=../../etc")[0], 400)

    def test_refusals(self):
        big = self.write("big.pdf", b"")
        with open(big, "r+b") as f:
            f.truncate(files.MAX_FILE + 1)
        os.mkdir(os.path.join(self.tmp, "folder.pdf"))
        cases = {"": "no resume", os.path.join(self.tmp, "gone.pdf"): "does not exist", self.write("run.exe", b"MZ"): ".pdf",
                 os.path.join(self.tmp, "folder.pdf"): "not a regular file", big: "8 MB"}
        for path, why in cases.items():
            with self.subTest(why=why):
                self.apply.answers["resume_path"] = path
                s, _h, b = self.ext("GET", "/api/ext/resume")
                self.assertEqual(s, 400)
                self.assertIn(why, b["error"])
                if path:
                    self.assertNotIn(path, b["error"])


class Result(ExtBase):
    def setUp(self):
        super().setUp()
        self.pair()
        self.jid = self.add_job(1, "Backend Engineer")

    def result(self, stage, note="", jid=None, **extra):
        body = {"job_id": self.jid if jid is None else jid, "stage": stage, "note": note, **extra}
        s, _h, b = self.ext("POST", "/api/ext/result", body)
        return s, b

    def status(self):
        return self.store.get_job(self.jid).get("app_status")

    def test_opened_changes_no_status_and_each_assisted_apply_click_is_logged(self):
        self.assertEqual(self.result("opened"), (200, {"ok": True}))
        self.assertFalse(self.status())
        self.assertEqual(self.store.application_history(self.jid), [])
        self.assertEqual(self.result("opened"), (200, {"ok": True}))
        self.assertEqual([e["kind"] for e in self.store.application_events(self.jid)], ["opened", "opened"])

    def test_filled_then_your_press_then_the_confirmation(self):
        self.result("opened")
        self.assertEqual(self.result("filled"), (200, {"ok": True}))
        self.assertEqual(self.status(), "FILLED")
        self.assertEqual(self.result("filled"), (200, {"ok": True, "ignored": True}))
        self.assertEqual(self.result("submitted_by_you"), (200, {"ok": True}))
        self.assertEqual(self.status(), "UNCONFIRMED")
        self.assertEqual(self.result("submitted_by_you"), (200, {"ok": True, "ignored": True}))
        self.assertEqual(self.result("confirmed", confirmation_text="Thanks for applying"), (200, {"ok": True}))
        self.assertEqual(self.status(), "SUBMITTED")
        for stage in ("filled", "needs_human", "submitted_by_you", "confirmed"):
            self.assertEqual(self.result(stage), (200, {"ok": True, "ignored": True}), stage)
        self.assertEqual([h["status"] for h in self.store.application_history(self.jid)], ["SUBMITTED", "UNCONFIRMED", "FILLED"])

    def test_needs_human_keeps_the_note(self):
        self.result("needs_human", note="CAPTCHA\non the page")
        self.assertEqual(self.status(), "NEEDS_HUMAN")
        self.assertEqual(self.store.get_job(self.jid)["app_note"], "browser extension: CAPTCHA on the page")
        self.result("confirmed")
        self.assertEqual(self.status(), "SUBMITTED")

    def test_failed_is_error(self):
        self.result("failed", note="x" * 900)
        self.assertEqual(self.status(), "ERROR")
        self.assertEqual(len(self.store.get_job(self.jid)["app_note"]), len("browser extension: ") + 500)

    def test_a_closed_tab_changes_no_status(self):
        self.result("filled")
        self.assertEqual(self.result("closed"), (200, {"ok": True}))
        self.assertEqual(self.status(), "FILLED")

    def test_already_submitted_jobs_are_never_moved_back(self):
        self.store.set_application(self.jid, "SUBMITTED", "applied")
        for stage in ("opened", "filled", "needs_human", "failed", "submitted_by_you"):
            self.assertEqual(self.result(stage), (200, {"ok": True, "ignored": True}))
        self.assertEqual(self.status(), "SUBMITTED")

    def test_validation(self):
        self.assertEqual(self.result("opened", jid=99999)[0], 404)
        self.assertEqual(self.result("opened", jid="1")[0], 404)
        for stage in ("applied", "submitted", None):
            self.assertEqual(self.result(stage)[0], 400, stage)


class Harvest(ExtBase):
    def setUp(self):
        super().setUp()
        self.pair()
        self.calls = []

        def fake(store, profile, blob):
            self.calls.append(blob)
            out = []
            for i, line in enumerate(blob.splitlines()):
                if "nothing" in line:
                    out.append({"lead": line, "status": "not_found", "jobs": []})
                else:
                    out.append({"lead": line, "status": "found", "jobs": [{"id": 100 + i}, {"id": 200 + i}]})
            return out
        self.st.add_leads = fake

    def harvest(self, hits, **extra):
        body = {"engine": "example-search", "query": "backend engineer acme", "hits": hits}
        body.update(extra)
        return self.ext("POST", "/api/ext/harvest", body)

    def test_passes_only_links_and_skips_what_is_not_a_job(self):
        hits = [{"url": "https://job-boards.greenhouse.io/acme/jobs/1", "title": "Backend Engineer", "snippet": "SNIPPET-ONE"},
                {"url": "https://www.linkedin.com/jobs/view/2", "title": "x", "snippet": "y"},
                {"url": "https://www.naukri.com/job-listings-3", "title": "x", "snippet": "y"},
                {"url": "https://jobs.lever.co/acme/abc", "title": "Platform", "snippet": "SNIPPET-TWO"},
                {"url": "https://jobs.lever.co/acme/abc", "title": "dup", "snippet": ""},
                {"url": "javascript:alert(1)", "title": "x", "snippet": "y"},
                {"url": "https://example.com/nothing", "title": "x", "snippet": "y"},
                {"title": "no url"}, "not an object"]
        s, _h, b = self.harvest(hits)
        self.assertEqual(s, 200)
        self.assertEqual({k: b[k] for k in ("added", "jobs", "known", "skipped")},
                         {"added": 0, "jobs": 4, "known": 4, "skipped": 7})
        self.assertEqual(b["message"], "No new jobs. 4 were already in jobwatch. Skipped 7 links that did not lead to a job.")
        self.assertEqual(self.calls, ["https://job-boards.greenhouse.io/acme/jobs/1\nhttps://jobs.lever.co/acme/abc\n"
                                      "https://example.com/nothing"])
        stored = json.dumps(self.store.recent_events(500))
        self.assertNotIn("SNIPPET", stored)
        self.assertNotIn("SNIPPET", self.calls[0])

    def test_nothing_left_means_no_lookup(self):
        s, _h, b = self.harvest([{"url": "https://in.indeed.com/viewjob?jk=1"}])
        self.assertEqual((s, b["added"], b["jobs"], b["skipped"], self.calls), (200, 0, 0, 1, []))
        self.assertEqual(b["message"], "No jobs found on this page. Skipped 1 link that did not lead to a job.")

    def test_limits(self):
        self.assertEqual(self.harvest([{"url": "https://example.com/%d" % i} for i in range(101)])[0], 400)
        self.assertEqual(self.harvest("x")[0], 400)
        self.assertEqual(self.harvest([], engine=5)[0], 400)
        self.assertEqual(self.harvest([], query="q" * 501)[0], 400)

    def test_default_seam_is_the_engine(self):
        self.st.add_leads = None
        self.src.resolve_lead = lambda lead, location="": []
        s, _h, b = self.harvest([{"url": "https://job-boards.greenhouse.io/acme/jobs/1"}])
        self.assertEqual((s, b["added"], b["jobs"], b["skipped"]), (200, 0, 0, 1))


if __name__ == "__main__":
    unittest.main()
