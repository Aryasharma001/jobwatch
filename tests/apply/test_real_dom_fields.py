"""Field controls as real application pages rendered them on 2026-12-28 (GET only, sanitised).

Ashby: the Location type-ahead (and a select) is an <input role=combobox> with no id and no name inside
<div data-field-path="<question path>">, whose <label for> points at nothing (fixtures/html/ashby_real_fields.html, form JSON
fixtures/html/ashby_real_form.json). Greenhouse: choosing a file removes the <input type=file> at once and shows a progress bar
until the upload finishes (fixtures/html/greenhouse_real_upload.html). The parser and locator tests always run; the filler tests
drive a real local browser and run only with JOBWATCH_BROWSER=1 (as tests/apply/test_browser.py).
"""
from __future__ import annotations

import json
import unittest
from html.parser import HTMLParser
from unittest import mock

from jobwatch.apply import forms, resolver, runner
from jobwatch.apply.forms import Question
from jobwatch.apply.resolver import Fill
from tests.apply._common import HomeTestCase
from tests.apply.fakes import HTML_DIR, FakePage
from tests.apply.test_browser import ENABLED
from tests.apply.test_runner import ASHBY_JOB
from tests.apply.test_vendor_workable import LocalPages

LOC = "_systemfield_location"
NOTICE = "44444444-aaaa-bbbb-cccc-000000000001"


def real_form():
    return json.loads((HTML_DIR / "ashby_real_form.json").read_text(encoding="utf-8"))


class _Entries(HTMLParser):
    def __init__(self):
        super().__init__()
        self.path, self.inputs, self.ids, self.label_for = [], {}, set(), {}

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if a.get("id"):
            self.ids.add(a["id"])
        if "data-field-path" in a:
            self.path.append(a["data-field-path"])
        if tag == "input" and self.path:
            self.inputs.setdefault(self.path[-1], []).append(a)
        if tag == "label" and self.path:
            self.label_for[self.path[-1]] = a.get("for")


class _Loc:
    def __init__(self, n=0, inner=None, tag="none"):
        self.n, self.inner, self.tag = n, inner, tag

    def count(self):
        return self.n

    @property
    def first(self):
        return self

    def locator(self, sel):
        return self.inner or _Loc()

    def get_attribute(self, name, **kw):
        return None


class _Page:
    """Answers only what the real Ashby page offers for the Location question: the [data-field-path] entry and its combobox."""

    def __init__(self):
        self.combo = _Loc(1, tag="combobox")
        self.asked = []

    def locator(self, sel):
        self.asked.append(sel)
        return _Loc(1, self.combo) if sel == f'[data-field-path="{LOC}"]' else _Loc()

    def get_by_label(self, *a, **kw):
        return _Loc()


class AshbyRealFormTests(HomeTestCase):
    def test_location_is_read_with_its_path_as_name(self):
        qs = {q.name: q for q in forms.parse_ashby(real_form())}
        q = qs[LOC]
        self.assertEqual((q.label, q.kind, q.ftype, q.required), ("Location", "text", "Location", True))
        self.assertEqual(qs["_systemfield_name"].kind, "text")
        self.assertEqual(qs["_systemfield_resume"].kind, "file")

    def test_location_is_planned_as_a_place_type_ahead(self):
        plan = resolver.build_plan(ASHBY_JOB, self.answers(), questions=forms.parse_ashby(real_form()))
        f = next(x for x in plan.fills if x.name == LOC)
        self.assertEqual((f.kind, f.widget, f.value), ("text", "", "Bengaluru"))
        self.assertEqual(f.context["city"], "Bengaluru")

    def test_fixture_keeps_the_real_markup(self):
        p = _Entries()
        p.feed((HTML_DIR / "ashby_real_fields.html").read_text(encoding="utf-8"))
        for path in (LOC, NOTICE):
            (combo,) = p.inputs[path]
            self.assertEqual(combo.get("role"), "combobox")
            self.assertNotIn("id", combo)
            self.assertNotIn("name", combo)
            self.assertNotIn(p.label_for[path], p.ids)                         # the label points at nothing
        self.assertIn("_systemfield_name", p.ids)

    def test_find_control_uses_the_field_entry(self):
        page = _Page()
        f = Fill(label="Location", kind="text", name=LOC, value="Bengaluru")
        self.assertIs(runner.find_control(page, f), page.combo)
        self.assertIn(f'[data-field-path="{LOC}"]', page.asked)

    def test_no_entry_still_says_not_found(self):
        f = Fill(label="Location", kind="text", name="_systemfield_other", value="Bengaluru")
        with self.assertRaises(runner.FillError):
            runner.find_control(_Page(), f)


class GreenhouseTakenInputTests(HomeTestCase):
    """The page removed the resume <input> after the first try (as real Greenhouse does): the retry must never put the resume
    into the Cover Letter input, and only a file name the page shows (without an upload error) counts as attached."""

    def page_without_resume_input(self, text=""):
        page = FakePage("greenhouse_form.html")
        n = page.by_id("resume")
        n.parent.children = [c for c in n.parent.children if c is not n] + ([text] if text else [])
        return page

    def resume_fill(self):
        return Fill(label="Resume/CV", kind="file", name="resume", value=str(self.resume))

    def test_retry_never_uses_the_cover_letter_input(self):
        page = self.page_without_resume_input()
        with self.assertRaises(runner.FillError):
            runner._upload(page, self.resume_fill())
        self.assertEqual(page.by_id("cover_letter").files, [])

    def test_the_file_name_in_the_page_text_alone_is_not_attached(self):
        page = self.page_without_resume_input("resume.pdf")
        with self.assertRaises(runner.FillError):
            runner._upload(page, self.resume_fill())
        self.assertEqual(page.by_id("cover_letter").files, [])

    def test_an_upload_error_is_not_attached(self):
        page = self.page_without_resume_input("resume.pdf failed to upload")
        with self.assertRaises(runner.FillError):
            runner._upload(page, self.resume_fill())

    def test_a_cover_letter_still_goes_into_the_cover_letter_input(self):
        cover = self.home / "cover.pdf"
        cover.write_bytes(b"%PDF-1.4 fake")
        page = FakePage("greenhouse_form.html")
        self.assertEqual(runner._upload(page, Fill(label="Cover Letter", kind="file", name="", value=str(cover))), "")
        self.assertEqual((page.by_id("cover_letter").files, page.by_id("resume").files), (["cover.pdf"], []))


@unittest.skipUnless(ENABLED, "set JOBWATCH_BROWSER=1 and install playwright to run real-browser tests")
class AshbyRealDomTests(LocalPages):
    def fills(self):
        qs = [Question("Name", True, "text", "_systemfield_name"), Question("Email", True, "text", "_systemfield_email"),
              Question("Location", True, "text", LOC, ftype="Location")]
        plan = resolver.build_plan(ASHBY_JOB, self.answers(), questions=qs)
        self.assertEqual(plan.missing, [])
        return plan.fills

    def test_location_without_id_or_name_is_filled_from_the_suggestions(self):
        page = self.browser()
        page.goto(self.url("ashby_real_fields.html"))
        self.assertEqual(runner._fill_all(page, self.fills(), lambda *a: None, strict=True), [])
        self.assertEqual(page.input_value(f'[data-field-path="{LOC}"] input'), "Bengaluru, Karnataka, India")
        self.assertEqual(page.input_value("#_systemfield_name"), "Test User")

    def test_a_select_without_id_or_name_is_chosen_in_its_entry(self):
        page = self.browser()
        page.goto(self.url("ashby_real_fields.html"))
        f = Fill(label="Notice period", kind="select", name=NOTICE, value="1 month", option="1 month")
        self.assertEqual(runner.fill_one(page, f), "")
        self.assertEqual(page.input_value(f'[data-field-path="{NOTICE}"] input'), "1 month")
        self.assertEqual(page.input_value(f'[data-field-path="{LOC}"] input'), "")

    def test_run_apply_fills_and_never_submits(self):
        self.patches("ashby_real_fields.html", [Question("Name", True, "text", "_systemfield_name"),
                                                Question("Email", True, "text", "_systemfield_email"),
                                                Question("Resume", True, "file", "_systemfield_resume"),
                                                Question("Location", True, "text", LOC, ftype="Location")])
        status, note = runner.run_apply(ASHBY_JOB, self.answers(), auto_submit=False, headless=True)
        self.assertEqual(status, "FILLED", note)


@unittest.skipUnless(ENABLED, "set JOBWATCH_BROWSER=1 and install playwright to run real-browser tests")
class GreenhouseRealUploadTests(LocalPages):
    def resume_fill(self):
        return Fill(label="Resume/CV", kind="file", name="resume", value=str(self.resume))

    def cover_files(self, page):
        return page.evaluate("document.querySelector('#cover_letter').files.length")

    def test_an_upload_that_finishes_is_attached_and_the_cover_letter_is_left_alone(self):
        page = self.browser()
        page.goto(self.url("greenhouse_real_upload.html?finish=1"))
        self.assertEqual(runner.fill_one(page, self.resume_fill()), "")                # first try: the input is gone at once
        self.assertEqual(page.locator("#resume").count(), 0)
        self.assertIn("resume.pdf", page.inner_text("body"))
        self.assertEqual(self.cover_files(page), 0)

    def test_an_upload_that_never_finishes_stops_and_never_fills_the_cover_letter(self):
        page = self.browser()
        page.goto(self.url("greenhouse_real_upload.html"))
        with mock.patch.object(runner, "UPLOAD_SHOWN_WAIT_MS", 1500):
            failed = runner._fill_all(page, [self.resume_fill()], lambda *a: None)
        self.assertEqual(failed, ["Resume/CV (upload did not register)"])
        self.assertEqual(self.cover_files(page), 0)
        self.assertEqual(page.evaluate("window.__chosen || []"), ["resume"])


if __name__ == "__main__":
    unittest.main()
