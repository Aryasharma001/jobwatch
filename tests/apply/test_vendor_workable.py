"""Workable against what real pages showed on 2026-12-28 (GET only, sanitised): three form JSONs (fixtures/html/workable_forms.json)
and the rendered apply page (fixtures/html/workable_apply.html). The parser tests always run; the filler tests drive a real local
browser and run only with JOBWATCH_BROWSER=1 (as tests/apply/test_browser.py), against a throwaway http.server on 127.0.0.1.
"""
from __future__ import annotations

import functools
import http.server
import json
import threading
import unittest
from unittest import mock

from jobwatch.apply import forms, resolver, runner
from jobwatch.models import Job
from tests.apply._common import HomeTestCase
from tests.apply.fakes import HTML_DIR
from tests.apply.test_browser import ENABLED

WORKABLE_JOB = Job(source="workable", company="Acme Corp", token="acme", id="ABC123", title="Software Engineer",
                   url="https://apply.workable.com/acme/j/ABC123/")
RULES = [{"match": "github profile", "answer": "https://example.com/test"},
         {"match": "have you read the job description", "answer": "Yes"},
         {"match": "experience with open-source projects", "answer": "No"},
         {"match": "portfolio you can share", "answer": "Yes"},
         {"match": "why acme corp", "answer": "I like the product."},
         {"match": "share two pieces of work", "answer": "https://example.com/work"}]


def real_forms():
    return json.loads((HTML_DIR / "workable_forms.json").read_text(encoding="utf-8"))


class WorkableRealJsonTests(HomeTestCase):
    def plan(self, form):
        with mock.patch.object(resolver, "read_form", return_value=forms.parse_workable(form)):
            return resolver.build_plan(WORKABLE_JOB, self.answers(rules=RULES))

    def test_every_real_type_gets_a_kind(self):
        for key, form in real_forms().items():
            qs = {q.name: q for q in forms.parse_workable(form)}
            self.assertEqual(forms.parse_workable(form).meta["captcha"], "turnstile-invisible")
            for q in qs.values():
                self.assertIn(q.kind, forms.QUESTION_KINDS, (key, q.name))
                self.assertNotEqual(q.kind, "checkbox", (key, q.name))          # no privacy box in any of the three
        page = {q.name: q for q in forms.parse_workable(real_forms()["apply_page"])}
        self.assertEqual((page["CA_20004"].kind, page["CA_20004"].options[4]), ("select", "1 month"))
        self.assertEqual((page["QA_30001"].kind, page["QA_30001"].required), ("bool", True))
        self.assertEqual(page["resume"].kind, "file")

    def test_date_and_multiple_are_left_for_a_person(self):
        dated = {q.name: q for q in forms.parse_workable(real_forms()["with_photo_and_date"])}
        multi = {q.name: q for q in forms.parse_workable(real_forms()["with_multiple"])}
        self.assertEqual((dated["CA_11634"].kind, dated["CA_11634"].ftype), ("other", "date"))
        self.assertEqual((multi["QA_12975241"].kind, multi["QA_12975241"].ftype), ("other", "multiple"))
        self.assertEqual(len(multi["QA_12975241"].options), 4)
        self.assertNotIn("education", dated)                                     # optional groups are left out
        why = self.plan(real_forms()["with_photo_and_date"]).why
        self.assertEqual(why["Date Available"], "unsupported field type (date)")
        why = self.plan(real_forms()["with_multiple"]).why
        self.assertEqual(why["What kinds of products have you built professionally? (Select all that apply)"],
                         "unsupported field type (multiple)")

    def test_the_photo_is_never_planned_for_the_resume(self):
        plan = self.plan(real_forms()["with_photo_and_date"])
        self.assertEqual([f.name for f in plan.fills if f.kind == "file"], ["resume"])

    def test_workable_stays_assist_only(self):
        self.assertEqual(runner.preflight(WORKABLE_JOB, self.plan(real_forms()["apply_page"]))[0], "assist")


class _Pages(http.server.SimpleHTTPRequestHandler):
    hits: list = []

    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.path.startswith("/__"):
            type(self).hits.append(self.path.split("?")[0])
        return super().do_GET()


class LocalPages(HomeTestCase):
    """Serves fixtures/html on 127.0.0.1; `hits` lists the fixture scaffolding's reports (/__submitted, /__clicked, ...)."""

    @classmethod
    def setUpClass(cls):
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(_Pages, directory=str(HTML_DIR)))
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        super().setUp()
        _Pages.hits.clear()

    def url(self, page):
        return f"http://127.0.0.1:{self.server.server_address[1]}/{page}"

    def patches(self, page, questions):
        for p in (mock.patch.object(runner, "apply_url", return_value=self.url(page)),
                  mock.patch.object(resolver, "read_form", return_value=questions),
                  mock.patch.object(runner, "SETTLE_MS", 300), mock.patch.object(runner, "SUBMIT_WAIT_S", 4),
                  mock.patch.object(runner, "UPLOAD_SETTLE_MS", 100), mock.patch.object(runner, "ACTION_TIMEOUT_MS", 3000),
                  mock.patch.object(runner, "POLL_S", 0.3)):
            p.start()
            self.addCleanup(p.stop)

    def browser(self):
        from playwright.sync_api import sync_playwright
        pw = sync_playwright().start()
        self.addCleanup(pw.stop)
        ctx = runner.launch_browser(pw, headless=True, profile_dir=str(self.home / "profile"))
        self.addCleanup(ctx.close)
        return ctx.new_page()

    def settle_hits(self, page):
        page.wait_for_timeout(300)
        return list(_Pages.hits)


@unittest.skipUnless(ENABLED, "set JOBWATCH_BROWSER=1 and install playwright to run real-browser tests")
class WorkableRealDomTests(LocalPages):
    def plan(self, form=None):
        self.patches("workable_apply.html", forms.parse_workable(form or real_forms()["apply_page"]))
        return resolver.build_plan(WORKABLE_JOB, self.answers(rules=RULES))

    def test_every_planned_field_is_filled_and_read_back(self):
        plan = self.plan()
        self.assertEqual(plan.missing, [])
        self.assertEqual(len(plan.fills), 14)     # the optional "eligible to work in the country you are applying" is no longer guessed from the profile country
        page = self.browser()
        page.goto(self.url("workable_apply.html"))
        self.assertEqual(runner._fill_all(page, plan.fills, lambda *a: None, strict=True), [])
        for f in plan.fills:
            if f.kind in ("text", "textarea"):
                self.assertEqual(page.input_value(f'[name="{f.name}"]'), str(f.value), f.name)
            elif f.kind == "select":
                self.assertEqual(page.input_value(f'[data-ui="{f.name}"] [role="combobox"]'), f.option)
                self.assertTrue(page.input_value(f'input[name="{f.name}"][aria-hidden="true"]'))
            elif f.kind == "bool":
                want, other = ("true", "false") if f.value else ("false", "true")
                self.assertTrue(page.is_checked(f'input[name="{f.name}"][value="{want}"]'), f.name)
                self.assertFalse(page.is_checked(f'input[name="{f.name}"][value="{other}"]'), f.name)
            elif f.kind == "file":
                self.assertEqual(page.evaluate("document.querySelector('[data-ui=\"resume\"]').files[0].name"), "resume.pdf")
            else:
                self.fail(f"unexpected kind {f.kind}")
        self.assertEqual(runner._empty_required(page, plan.fills), [])
        self.assertEqual(runner._submit_button(page).inner_text(), "Submit application")
        self.assertEqual(self.settle_hits(page), [])                             # no Submit, no cookie button

    def test_the_resume_never_goes_into_a_photo_input(self):
        plan = self.plan()
        resume = next(f for f in plan.fills if f.kind == "file")
        page = self.browser()
        for drop_data_ui in (False, True):                                       # by data-ui, then the unnamed fallback
            page.goto(self.url("workable_apply.html"))
            page.evaluate("""(drop) => { const r = document.querySelector('input[data-ui="resume"]'); const p = document.createElement('input');
                p.type = 'file'; p.setAttribute('data-ui', 'avatar'); p.accept = 'image/*'; p.id = 'input_files_input_photo';
                r.closest('form').querySelector('[data-ui="section-fields"]').prepend(p); if (drop) r.removeAttribute('data-ui'); }""",
                          drop_data_ui)
            self.assertEqual(runner.fill_one(page, resume), "")
            self.assertEqual(page.evaluate("document.querySelector('#input_files_input_photo').files.length"), 0)
            self.assertEqual(page.evaluate("document.querySelector('input[type=file]:not(#input_files_input_photo)').files[0].name"),
                             "resume.pdf")

    def test_auto_submit_never_clicks_submit(self):
        self.plan()
        status, note = runner.run_apply(WORKABLE_JOB, self.answers(rules=RULES), auto_submit=True, headless=True)
        self.assertEqual(status, "FILLED")
        self.assertIn("not verified", note)
        self.assertEqual(_Pages.hits, [])

    def test_a_required_control_the_plan_missed_stops_the_run(self):
        form = real_forms()["apply_page"]
        form[2]["fields"] = [x for x in form[2]["fields"] if x["id"] != "QA_30005"]
        self.plan(form)
        status, note = runner.run_apply(WORKABLE_JOB, self.answers(rules=RULES), auto_submit=True, headless=True)
        self.assertEqual(status, "NEEDS_HUMAN")
        self.assertIn("Share two pieces of work you are proud of", note)
        self.assertIn("not in the plan", note)
        self.assertEqual(_Pages.hits, [])

    def test_a_covering_cookie_backdrop_is_reported_never_clicked(self):
        plan = self.plan()
        page = self.browser()
        page.goto(self.url("workable_apply.html?cover=1"))
        events = []
        failed = runner._fill_all(page, plan.fills, lambda lvl, msg: events.append((lvl, msg)))
        covered = [x for x in failed if runner.COVERED_BY_COOKIES in x]
        self.assertEqual(len(covered), 4)                                        # the select and the three YES/NO questions that are answered
        self.assertTrue(any("Notice period" in x for x in covered))
        self.assertEqual([m for _, m in events].count(runner.COOKIE_BANNER_NOTE), 1)
        self.assertEqual(page.input_value('[name="firstname"]'), "Test")         # typing and uploads need no click
        self.assertEqual(page.evaluate("document.querySelector('[data-ui=\"resume\"]').files.length"), 1)
        self.assertTrue(page.is_visible('[data-ui="cookie-consent"]'))
        self.assertEqual(self.settle_hits(page), [])


if __name__ == "__main__":
    unittest.main()
