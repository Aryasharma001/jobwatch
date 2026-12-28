"""Uploads count only on positive evidence and go only into the control meant for the file: a failed upload worded in any common
way (an alert, status, toast or error box) fails the field; the file name somewhere in the page text is not an upload; a cover
letter never goes into a Transcript input or replaces the resume; an input that says nothing is used for the resume only when it
is the page's only file input. Also: a reCAPTCHA Enterprise checkbox counts as a challenge. FakePage runs always; the browser
runs (page content set in the headless shell, nothing loaded from any host) need JOBWATCH_BROWSER=1."""
from __future__ import annotations

import shutil
import tempfile
import unittest

from jobwatch.apply import runner
from jobwatch.apply.resolver import Fill
from tests.apply._common import HomeTestCase
from tests.apply.fakes import FakeClock, FakePage
from tests.apply.test_browser import ENABLED

TOAST = ('<html><body><form id="f"><label for="resume">Resume</label><input type="file" id="resume" name="resume">'
         '<div id="upload-toast" %s hidden>%s</div><button type="submit">Submit</button></form></body></html>')


class FakeUploadBase(HomeTestCase):
    def page(self, html, clock=None):
        p = self.home / "page.html"
        p.write_text(html, encoding="utf-8")
        return FakePage(str(p), clock)

    def fill(self, name="resume", label="Resume", file="resume.pdf"):
        path = self.home / file
        path.write_bytes(b"%PDF-1.4 fake")
        return Fill(label=label, kind="file", name=name, value=str(path), how="resume file", required=True)


class FailedUploadWording(FakeUploadBase):
    def run_toast(self, attrs, text):
        clock = FakeClock()
        page = self.page(TOAST % (attrs, text), clock)
        clock.at(0.01, lambda: page.reveal("upload-toast"))
        return runner._fill_all(page, [self.fill()], lambda *a: None, strict=True), page

    def test_every_common_refusal_fails_the_field(self):
        for attrs, text in (('role="alert"', "There was an error uploading resume.pdf. The file is too large."),
                            ('role="status"', "resume.pdf: unsupported file type"),
                            ('role="alert"', "Upload unsuccessful, please try again"),
                            ('role="status"', "The file exceeds the 5 MB limit"),
                            ('aria-live="polite"', "We couldn't upload your file"),
                            ('role="alert"', "resume.pdf could not be processed: invalid file")):
            with self.subTest(text=text):
                failed, page = self.run_toast(attrs, text)
                self.assertEqual(failed, ["Resume (upload did not register)"])
                self.assertEqual(page.by_id("resume").files, ["resume.pdf"])

    def test_a_success_notice_or_one_about_something_else_is_attached(self):
        for attrs, text in (('role="status"', "resume.pdf uploaded"), ('role="alert"', "Saved"),
                            ('role="alert"', "This field is required")):
            with self.subTest(text=text):
                self.assertEqual(self.run_toast(attrs, text)[0], [])


class WhereTheFileGoes(FakeUploadBase):
    def test_a_cover_letter_never_goes_into_a_transcript_input(self):
        page = self.page('<html><body><form id="f"><label for="f1">Resume/CV</label><input type="file" id="f1" name="attachment_1">'
                         '<label for="f2">Transcript</label><input type="file" id="f2" name="attachment_2"></form></body></html>')
        with self.assertRaises(runner.FillError):
            runner._upload(page, self.fill(name="", label="Cover Letter", file="cover.pdf"))
        self.assertEqual((page.by_id("f1").files, page.by_id("f2").files), ([], []))

    def test_a_cover_letter_never_replaces_the_resume(self):
        page = self.page(TOAST % ('role="alert"', ""))
        with self.assertRaises(runner.FillError):
            runner._upload(page, self.fill(name="", label="Cover Letter", file="cover.pdf"))
        self.assertEqual(page.by_id("resume").files, [])

    def test_a_cover_letter_goes_into_the_input_its_label_names(self):
        page = self.page('<html><body><form id="f"><label for="f1">Resume/CV</label><input type="file" id="f1" name="attachment_1">'
                         '<label for="f2">Cover letter</label><input type="file" id="f2" name="attachment_2"></form></body></html>')
        self.assertEqual(runner._upload(page, self.fill(name="", label="Cover Letter", file="cover.pdf")), "")
        self.assertEqual((page.by_id("f1").files, page.by_id("f2").files), ([], ["cover.pdf"]))

    def test_an_input_that_says_nothing_takes_the_resume_only_when_it_is_the_only_one(self):
        page = self.page('<html><body><form id="f"><input type="file" id="file-input-0"></form></body></html>')
        self.assertEqual(runner._upload(page, self.fill(name="")), "")
        self.assertEqual(page.by_id("file-input-0").files, ["resume.pdf"])
        page = self.page('<html><body><form id="f"><input type="file" id="file-input-0"><input type="file" id="file-input-1">'
                         '</form></body></html>')
        with self.assertRaises(runner.FillError):
            runner._upload(page, self.fill(name=""))
        self.assertEqual((page.by_id("file-input-0").files, page.by_id("file-input-1").files), ([], []))

    def test_the_resume_never_goes_into_a_transcript_or_photo_input(self):
        page = self.page('<html><body><form id="f"><label for="f2">Transcript</label><input type="file" id="f2" name="a2">'
                         '<input type="file" id="ph" name="photo" accept="image/*"></form></body></html>')
        with self.assertRaises(runner.FillError):
            runner._upload(page, self.fill(name=""))
        self.assertEqual((page.by_id("f2").files, page.by_id("ph").files), ([], []))

    def test_the_file_name_in_the_page_text_is_not_an_upload(self):
        page = self.page('<html><body><form id="f"><p>Upload a document, for example resume.pdf</p>'
                         '<label for="f1">Resume/CV</label></form></body></html>')
        with self.assertRaises(runner.FillError):
            runner._upload(page, self.fill())


GREENHOUSE_LIKE = (
    '<form id="application"><div class="file-upload" data-field="resume"><div class="label">Resume/CV</div>'
    '<div class="file-upload__wrapper"><div><button type="button">Attach</button><input id="resume" type="file"></div></div></div>'
    '<div class="file-upload" data-field="cover_letter"><div class="label">Cover Letter</div><div class="file-upload__wrapper">'
    '<div><input id="cover_letter" type="file"></div></div></div><p>Tip: name your file like resume.pdf</p></form>'
    '<script>window.__chosen = []; document.querySelectorAll(".file-upload__wrapper input[type=file]").forEach(function (i) {'
    'i.addEventListener("change", function () { var w = i.closest(".file-upload__wrapper"), n = i.files[0].name; '
    'window.__chosen.push(i.id); w.innerHTML = "<div role=progressbar>0%</div>"; if (MODE === "done") setTimeout(function () {'
    'w.innerHTML = "<p class=file-upload__filename>" + n + "</p>"; }, 300); if (MODE === "refused") setTimeout(function () {'
    'w.innerHTML = "<p>" + n + " - this file is too large</p>"; }, 300); }); });</script>')


@unittest.skipUnless(ENABLED, "set JOBWATCH_BROWSER=1 and install playwright to run real-browser tests")
class BrowserEvidence(HomeTestCase):
    def setUp(self):
        super().setUp()
        from playwright.sync_api import sync_playwright
        self._pw = sync_playwright().start()
        self.addCleanup(self._pw.stop)
        d = tempfile.mkdtemp(prefix="jobwatch-test-profile-")
        self.addCleanup(shutil.rmtree, d, True)
        self.ctx = runner.launch_browser(self._pw, True, d)
        self.addCleanup(self.ctx.close)

    def page(self, html):
        p = self.ctx.new_page()
        p.set_content(html)
        return p

    def fill(self):
        return Fill(label="Resume/CV", kind="file", name="resume", value=str(self.resume))

    def test_the_widget_s_own_chip_is_the_evidence(self):
        p = self.page(GREENHOUSE_LIKE.replace("MODE", "'done'"))
        self.assertEqual(runner._upload(p, self.fill()), "")
        self.assertEqual(p.evaluate("window.__chosen"), ["resume"])

    def test_a_progress_bar_forever_is_not_attached_though_the_page_names_the_file(self):
        p = self.page(GREENHOUSE_LIKE.replace("MODE", "'never'"))
        orig = runner.UPLOAD_SHOWN_WAIT_MS
        runner.UPLOAD_SHOWN_WAIT_MS = 1200
        self.addCleanup(setattr, runner, "UPLOAD_SHOWN_WAIT_MS", orig)
        failed = runner._fill_all(p, [self.fill()], lambda *a: None)
        self.assertEqual(failed, ["Resume/CV (upload did not register)"])
        self.assertEqual(p.evaluate("window.__chosen"), ["resume"])              # never the cover letter input

    def test_the_widget_naming_the_file_next_to_a_refusal_is_not_attached(self):
        p = self.page(GREENHOUSE_LIKE.replace("MODE", "'refused'"))
        orig = runner.UPLOAD_SHOWN_WAIT_MS
        runner.UPLOAD_SHOWN_WAIT_MS = 1200
        self.addCleanup(setattr, runner, "UPLOAD_SHOWN_WAIT_MS", orig)
        with self.assertRaises(runner.FillError):
            runner._upload(p, self.fill())

    def test_a_refusal_in_a_toast_error_or_notification_box_fails_the_field(self):
        html = ('<form><label for="resume">Resume</label><input type="file" id="resume" name="resume"></form>'
                '<div id="note" class="%s" hidden>%s</div><script>document.getElementById("resume").addEventListener("change", '
                'function () { setTimeout(function () { document.getElementById("note").hidden = false; }, 100); });</script>')
        for cls, text, failed in (("Toast_root", "Upload unsuccessful, please try again", True),
                                  ("field-error", "The file exceeds the 5 MB limit", True),
                                  ("notification", "resume.pdf could not be processed: invalid file", True),
                                  ("Toast_root", "resume.pdf uploaded", False)):
            with self.subTest(cls=cls, text=text):
                p = self.page(html % (cls, text))
                got = runner._fill_all(p, [Fill(label="Resume", kind="file", name="resume", value=str(self.resume))],
                                       lambda *a: None, strict=True)
                self.assertEqual(got, ["Resume (upload did not register)"] if failed else [])
                p.close()

    def test_a_recaptcha_enterprise_checkbox_is_a_challenge(self):
        frame = '<iframe src="http://127.0.0.1:9/recaptcha/%s/anchor?k=x" width="304" height="78"%s></iframe>'
        for kind, extra, want in (("enterprise", "", True), ("api2", "", True),
                                  ("enterprise", ' style="display:none"', False)):
            with self.subTest(kind=kind, extra=extra):
                p = self.page("<html><body><form><input name=a></form>" + frame % (kind, extra) + "</body></html>")
                self.assertIs(bool(p.evaluate(runner._CAPTCHA_JS)), want)
                self.assertEqual(runner._gate(p, "Apply"), "challenge" if want else None)
                p.close()


if __name__ == "__main__":
    unittest.main()
