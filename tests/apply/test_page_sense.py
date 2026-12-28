"""Runner page understanding (form / closed / login / captcha / none), following an Apply button, settling, resume first,
the post-submit watcher and the mark-before-submit record, all against the fake page."""
from __future__ import annotations

import types
import unittest
from unittest import mock

from jobwatch.apply import resolver, runner
from tests.apply._common import HomeTestCase
from tests.apply.fakes import HTML_DIR, FakeClock, FakePage, FakePlaywright, parse_html
from tests.apply.test_runner import JOB, gh_questions


class NavPage(FakePage):
    """A fake page whose `data-goto` buttons load another fixture, like a link to the application form."""

    def _click(self, n):
        if "data-goto" in n.attrs:
            self.clicks.append(n.text()[:30])
            self.root = parse_html(HTML_DIR / n.attrs["data-goto"])
            self.url = self.url.rstrip("/") + "/apply"
            return
        super()._click(n)


class Classify(unittest.TestCase):
    def test_kinds(self):
        c = runner.classify_page
        self.assertEqual(c("Please verify you are human", files=1, required=3), "captcha")
        self.assertEqual(c("Welcome back", password=1), "login")
        self.assertEqual(c("Sign in to apply for this job"), "login")
        self.assertEqual(c("Apply", files=1), "form")
        self.assertEqual(c("", required=2), "form")
        self.assertEqual(c("", identity=1), "form")
        self.assertEqual(c("This job is no longer accepting applications"), "closed")
        self.assertEqual(c("The position has been filled.", required=1), "closed")
        self.assertEqual(c("Backend Engineer. We are hiring."), "none")

    def test_a_form_that_mentions_closing_dates_is_still_a_form(self):
        self.assertEqual(runner.classify_page("Applications close on Friday; this job is no longer accepting applications after that",
                                              files=1, required=4), "form")


class Settle(unittest.TestCase):
    def test_without_script_support_it_waits_the_quiet_time(self):
        page = FakePage("greenhouse_form.html", FakeClock())
        runner._settle(page, 400)
        self.assertAlmostEqual(page.clock.now, 0.4)

    def test_with_script_support_it_waits_for_a_quiet_dom(self):
        calls = []

        class P:
            def evaluate(self, js, arg=None):
                calls.append((js, arg))
                return True

            def wait_for_timeout(self, ms):
                raise AssertionError("no fixed wait when the page can report quiet")

        runner._settle(P(), 400)
        self.assertIn("MutationObserver", calls[0][0])
        self.assertEqual(calls[0][1], 400)


class Browse(HomeTestCase):
    def setUp(self):
        super().setUp()
        self.clock = FakeClock()
        self.events, self.records = [], []

    def go(self, page, auto_submit=True, unattended=True, questions=None, on_record=None):
        self.page = page
        self.pw = FakePlaywright(page)
        for p in (mock.patch.object(runner, "_load_playwright", return_value=self.pw),
                  mock.patch.object(runner, "apply_url", return_value="http://local/job"),
                  mock.patch.object(runner, "time", self.clock),
                  mock.patch.object(resolver, "read_form", return_value=gh_questions() if questions is None else questions)):
            p.start()
            self.addCleanup(p.stop)
        a = self.answers(rules=[{"match": "achievements", "answer": "Shipped a payments migration."},
                                {"match": "why do you want", "answer": "I like the product."}])
        return runner.run_apply(JOB, a, auto_submit=auto_submit, unattended=unattended, headless=True,
                                on_event=lambda lv, m: self.events.append((lv, m)),
                                on_record=on_record or (lambda k, d: self.records.append((k, d, page.submits))))

    def test_a_closed_posting_is_skipped_without_filling(self):
        status, note = self.go(FakePage("closed_posting.html", self.clock))
        self.assertEqual(status, "SKIPPED")
        self.assertIn("no longer", note)

    def test_an_account_wall_is_left_for_you(self):
        status, note = self.go(FakePage("login_wall.html", self.clock))
        self.assertEqual(status, "NEEDS_HUMAN")
        self.assertTrue(note.endswith("[login]"))
        self.assertEqual(self.page.by_id("login-email").value, "")

    def test_a_posting_page_follows_its_apply_button_and_never_a_social_one(self):
        status, note = self.go(NavPage("posting_page.html", self.clock))
        self.assertEqual(self.page.clicks[0], "Apply for this job")
        self.assertEqual((status, note), ("SUBMITTED", "auto-submitted"))

    def test_a_form_inside_a_frame_is_found(self):
        class Frame:
            def __init__(self, url, n):
                self.url, self.n = url, n

            def locator(self, sel):
                return types.SimpleNamespace(count=lambda: self.n)

        page = FakePage("posting_page.html", self.clock)
        page.frames = [page, Frame("http://local/ad", 0), Frame("http://local/embed/job_app", 2)]
        self.assertEqual(runner._form_frame_url(page), "http://local/embed/job_app")
        page.frames = [page, Frame("http://local/ad", 0)]
        self.assertEqual(runner._form_frame_url(page), "")

    def test_the_resume_is_uploaded_before_any_other_field(self):
        order = []
        real = runner.fill_one

        def spy(page, f, *a):
            order.append(f.kind)
            return real(page, f, *a)

        with mock.patch.object(runner, "fill_one", side_effect=spy):
            self.go(FakePage("greenhouse_form.html", self.clock), auto_submit=False, questions=list(reversed(gh_questions())))
        self.assertEqual(order[0], "file")
        self.assertIn("text", order[1:])

    def test_submitting_is_recorded_before_the_click(self):
        status, _ = self.go(FakePage("greenhouse_form.html", self.clock))
        self.assertEqual(status, "SUBMITTED")
        marks = [(k, submits) for k, _d, submits in self.records if k == "submitting"]
        self.assertEqual(marks, [("submitting", 0)])

    def test_submit_is_never_clicked_when_the_submitting_mark_cannot_be_stored(self):
        def on_record(kind, data):
            if kind == "submitting":
                raise OSError("database is locked")

        page = FakePage("greenhouse_form.html", self.clock)
        status, note = self.go(page, on_record=on_record)
        self.assertEqual(status, "NEEDS_HUMAN")
        self.assertEqual(page.submits, 0)
        self.assertIn("not clicked", note)

    def test_errors_after_submit_end_an_unattended_run_early_and_never_click_twice(self):
        status, note = self.go(FakePage("greenhouse_form.html", self.clock, "errors"))
        self.assertEqual(status, "NEEDS_HUMAN")
        self.assertIn("not confirmed", note)
        self.assertIn("required fields are missing", note)
        self.assertEqual(self.page.submits, 1)
        self.assertLess(self.clock.now, runner.SUBMIT_WAIT_S)


    def test_an_apply_button_that_leads_to_a_site_never_automated_is_left_for_you(self):
        class OffSite(NavPage):
            def _click(self, n):
                super()._click(n)
                if self.clicks and self.clicks[-1] == "Apply for this job":
                    self.url = "https://www.linkedin.com/jobs/view/123"

        status, note = self.go(OffSite("posting_page.html", self.clock))
        self.assertEqual(status, "NEEDS_HUMAN")
        self.assertIn("https://www.linkedin.com/jobs/view/123", note)
        self.assertEqual(self.page.submits, 0)


class _Loc:
    def __init__(self, page, href=None, goto=None, new_tab=None):
        self.page, self.href, self.goto, self.new_tab, self.clicked = page, href, goto, new_tab, 0
        self.first = self

    def count(self):
        return 1

    def get_attribute(self, name, timeout=None):
        return self.href if name == "href" else None

    def click(self, timeout=None):
        self.clicked += 1
        if self.new_tab is not None:
            self.page.ctx.pages.append(self.new_tab)
        elif self.goto:
            self.page.url = self.goto


class _Tab:
    def __init__(self, url):
        self.url, self.closed, self.frames = url, False, []

    def wait_for_timeout(self, ms):
        pass

    def evaluate(self, js, arg=None):
        return True

    def close(self):
        self.closed = True


class _Posting(_Tab):
    def __init__(self, url, role, loc):
        super().__init__(url)
        self.role, self.loc = role, loc
        self.frames = [self]
        self.ctx = types.SimpleNamespace(pages=[self])

    def get_by_role(self, role, name=None):
        return self.loc if role == self.role else types.SimpleNamespace(count=lambda: 0)


class FollowApply(unittest.TestCase):
    HERE = "https://careers.acme-corp.example/jobs/1"

    def open(self, role="link", href=None, goto=None, new_tab=None):
        page = _Posting(self.HERE, role, None)
        page.loc = _Loc(page, href, goto, new_tab)
        return page, page.loc, runner._open_application(page, page.ctx)

    def test_a_link_to_a_site_never_automated_is_never_clicked(self):
        for href in ("https://www.linkedin.com/jobs/view/1", "https://in.indeed.com/viewjob?jk=1", "https://www.naukri.com/job/1",
                     "https://www.glassdoor.co.in/job/1", "https://www.instahyre.com/job-1", "https://wellfound.com/jobs/1",
                     "https://www.cutshort.io/job/1"):
            with self.subTest(href=href):
                _p, loc, got = self.open(href=href)
                self.assertEqual((got, loc.clicked), (href, 0))

    def test_a_link_to_an_unknown_other_site_is_handed_to_you_naming_it(self):
        _p, loc, got = self.open(href="https://apply.other-hiring.example/form/1")
        self.assertEqual((got, loc.clicked), ("https://apply.other-hiring.example/form/1", 0))

    def test_the_same_domain_and_known_application_vendors_are_followed(self):
        for href in ("/jobs/1/apply", "https://apply.acme-corp.example/1", "https://job-boards.greenhouse.io/acme/jobs/1",
                     "https://jobs.ashbyhq.com/acme/1/application", "https://jobs.lever.co/acme/1/apply"):
            with self.subTest(href=href):
                page, loc, got = self.open(href=href)
                self.assertIs(got, page)
                self.assertEqual(loc.clicked, 1)

    def test_a_button_whose_new_tab_is_on_another_site_is_closed_and_handed_to_you(self):
        tab = _Tab("https://www.indeed.com/apply/1")
        _p, loc, got = self.open(role="button", new_tab=tab)
        self.assertEqual(got, "https://www.indeed.com/apply/1")
        self.assertTrue(tab.closed)
        ok = _Tab("https://jobs.lever.co/acme/1/apply")
        _p, _l, got = self.open(role="button", new_tab=ok)
        self.assertIs(got, ok)
        self.assertFalse(ok.closed)

    def test_shared_hosts_downgrades_and_other_ports_are_never_followed(self):
        for here, there in (("https://acme.github.io/jobs", "https://evil.github.io/apply"),
                            ("https://acme.netlify.app/jobs", "https://phish.netlify.app/apply"),
                            ("https://acme.vercel.app/jobs", "https://other.vercel.app/apply"),
                            ("https://acme.herokuapp.com/jobs", "https://other.herokuapp.com/apply"),
                            ("https://acme.pages.dev/jobs", "https://other.pages.dev/apply"),
                            ("https://acme.co.uk/jobs", "https://evil.co.uk/apply"),
                            ("https://acme.firm.in/jobs", "https://evil.firm.in/apply"),
                            ("https://acme.com.au/jobs", "https://evil.com.au/apply"),
                            ("https://careers.acme.com/jobs/1", "http://apply.acme.com/x"),
                            ("https://careers.acme.com/jobs/1", "https://apply.acme.com:8443/x"),
                            ("https://careers.acme.com/jobs/1", "http://jobs.lever.co/acme/1"),
                            ("https://careers.acme.com/jobs/1", "https://acme.com.evil.example/apply"),
                            ("https://careers.acme.com/jobs/1", "https://acme.com@evil.example/apply"),
                            ("https://jobs.acme.com/", "https://evilgreenhouse.io/apply"),
                            ("https://jobs.acme.com/", "https://boards.greenhouse.io.evil.example/apply"),
                            ("https://jobs.acme.com/", "http://127.0.0.1:8765/api/x"),
                            ("http://127.0.0.1:8765/a", "http://10.0.0.1/x")):
            with self.subTest(there=there):
                self.assertFalse(runner._may_follow(here, there))

    def test_the_same_tenant_the_same_origin_and_vendor_hosts_are_still_followed(self):
        for here, there in (("https://acme.github.io/jobs", "https://acme.github.io/jobs/apply"),
                            ("https://careers.acme.co.uk/jobs", "https://apply.acme.co.uk/1"),
                            ("https://careers.acme.com/jobs/1", "https://apply.acme.com:443/x"),
                            ("http://local/job", "http://local/job/apply"),
                            ("https://acme.github.io/jobs", "https://job-boards.greenhouse.io/acme/jobs/1"),
                            ("https://acme.firm.in/jobs", "https://acme.recruitee.com/o/role")):
            with self.subTest(there=there):
                self.assertTrue(runner._may_follow(here, there))

    def test_a_button_that_navigates_to_another_site_is_handed_to_you(self):
        _p, _l, got = self.open(role="button", goto="https://apply.other-hiring.example/1")
        self.assertEqual(got, "https://apply.other-hiring.example/1")


if __name__ == "__main__":
    unittest.main()
