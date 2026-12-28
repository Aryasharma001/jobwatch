"""A file only counts as attached when the page shows no failed-upload notice: on Ashby the input keeps the file and a chip shows
its name while a toast says "<file> failed to upload". FakePage runs always; the browser runs (fixtures upload_toast.html, whose
script shows the toast after the file is set, and upload_ok.html, which shows a success toast and keeps a hidden failure hint)
need JOBWATCH_BROWSER=1."""
from __future__ import annotations

import unittest

from jobwatch.apply import resolver, runner
from jobwatch.apply.forms import Question
from jobwatch.apply.resolver import Fill
from jobwatch.models import Job
from tests.apply._common import HomeTestCase
from tests.apply.fakes import FakeClock, FakePage
from tests.apply.test_browser import ENABLED
from tests.apply.test_vendor_workable import LocalPages

FAILED = "Resume (upload did not register)"


def resume_fill(path):
    return Fill(label="Resume", kind="file", name="resume", value=str(path), how="resume file", required=True)


class FakeUploads(HomeTestCase):
    def run_fill(self, html, toast_after_upload):
        clock = FakeClock()
        page = FakePage(html, clock)
        if toast_after_upload:
            clock.at(0.01, lambda: page.reveal("upload-toast"))
        page.by_id("upload-toast").attrs["role"] = "alert"
        f = resume_fill(self.home / "resume.pdf")
        return runner._fill_all(page, [f], lambda *a: None, strict=True), page

    def test_a_failed_upload_toast_fails_the_field(self):
        failed, page = self.run_fill("upload_toast.html", toast_after_upload=True)
        self.assertEqual(failed, [FAILED])
        self.assertEqual(page.by_id("resume").files, ["resume.pdf"])          # the input holds it: only the toast tells

    def test_no_toast_or_a_success_toast_or_a_hidden_hint_is_attached(self):
        self.assertEqual(self.run_fill("upload_toast.html", toast_after_upload=False)[0], [])
        self.assertEqual(self.run_fill("upload_ok.html", toast_after_upload=True)[0], [])

    def test_the_notice_check_itself(self):
        page = FakePage("upload_toast.html")
        self.assertFalse(runner._upload_failed_shown(page))
        page.by_id("upload-toast").attrs["role"] = "alert"
        page.reveal("upload-toast")
        self.assertTrue(runner._upload_failed_shown(page))


JOB = Job(source="ashby", company="Acme Corp", token="acme", id="u-1", title="Backend Engineer")


@unittest.skipUnless(ENABLED, "set JOBWATCH_BROWSER=1 and install playwright to run real-browser tests")
class BrowserUploads(LocalPages):
    def fill(self, html):
        self.patches(html, [Question("Resume", True, "file", "resume")])
        plan = resolver.build_plan(JOB, self.answers())
        page = self.browser()
        page.goto(self.url(html))
        return runner._fill_all(page, plan.fills, lambda *a: None, strict=True), page

    def test_a_toast_after_the_file_is_set_fails_the_field(self):
        failed, page = self.fill("upload_toast.html")
        self.assertEqual(failed, [FAILED])
        self.assertEqual(page.evaluate("document.querySelector('#resume').files[0].name"), "resume.pdf")
        self.assertEqual(page.inner_text("#chip"), "resume.pdf")

    def test_no_failure_toast_is_attached(self):
        failed, _page = self.fill("upload_ok.html")
        self.assertEqual(failed, [])

    def test_a_run_reports_the_failed_upload_and_does_not_submit(self):
        self.patches("upload_toast.html", [Question("Resume", True, "file", "resume")])
        status, note = runner.run_apply(JOB, self.answers(), auto_submit=True, unattended=True, headless=True)
        self.assertEqual(status, "NEEDS_HUMAN")
        self.assertIn(FAILED, note)


if __name__ == "__main__":
    unittest.main()
