"""The generic applier and a security check it can only see by its box (a Turnstile drawn in a closed shadow root), and what
counts as page chrome for its buttons. GenericFake runs always; the real-browser runs (JOBWATCH_BROWSER=1) open the local
generic_*.html fixtures on 127.0.0.1 with every other request aborted.

Proven: a visible, unanswered Turnstile box stops apply_page before anything is typed, after a step, after filling and before
the final press, and one_click before its press, with the runner's CAPTCHA note (the lane pauses the site on it); an answered or
passive one does not; runner._gate sees the box too (the vendor runs had the same gap), and a vendor's recorded passive Turnstile
stays no challenge. A top bar, navigation, banner or page footer Apply is never pressed; the job's own header (holding its h1)
and headers inside sectioning content are no chrome."""
from __future__ import annotations

import unittest

from jobwatch.apply import generic, runner
from tests.apply.test_browser import ENABLED
from tests.apply.test_generic_scan import JOB, FakeCase, GenericFake, Site, _Site

# A Turnstile box drawn the way the widget draws itself (tests/apply/test_sitesearch_lane.py SHADOW_BOX): an empty frame inside a
# closed shadow root, next to its answer field. srcdoc: no request leaves the page.
BOX_JS = """(answered) => {
  const wrap = document.createElement('div'), host = document.createElement('div'), field = document.createElement('input');
  field.type = 'hidden'; field.name = 'cf-turnstile-response';
  if (answered) field.value = 'answered';
  wrap.appendChild(host); wrap.appendChild(field);
  host.attachShadow({mode: 'closed'}).innerHTML = '<iframe srcdoc="" style="width:300px;height:65px;border:0"></iframe>';
  (document.querySelector('form') || document.body).appendChild(wrap);
}"""
PASSIVE_JS = """() => { const wrap = document.createElement('div'), field = document.createElement('input');
  field.type = 'hidden'; field.name = 'cf-turnstile-response'; wrap.appendChild(document.createElement('div'));
  wrap.appendChild(field); document.body.appendChild(wrap); }"""


class TurnstileFake(GenericFake):
    """GenericFake whose visible Turnstile box shows while `turnstile()` says so."""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.turnstile = lambda: False

    def evaluate(self, expr, arg=None):
        if expr == runner._TURNSTILE_JS:
            return bool(self.turnstile())
        return super().evaluate(expr, arg)


class FakeChallenge(FakeCase):
    def named(self, name):
        return self.page.root.find(lambda x: x.attrs.get("name") == name)[0]

    def fake(self, html, outcome=None):
        self.page = TurnstileFake(html, self.clock, outcome)
        return self.page

    def run_page(self, html, when):
        self.fake(html)
        self.page.turnstile = when
        return generic.apply_page(self.page, JOB, self.answers(), auto_submit=True, practice=False, on_event=self.on_event,
                                  on_record=self.on_record, should_stop=None)

    def test_a_box_before_anything_is_filled(self):
        self.assertEqual(self.run_page("generic_one_page.html", lambda: True), ("NEEDS_HUMAN", runner.CAPTCHA_PAGE_NOTE))
        self.assertEqual((self.page.by_id("first_name").value, self.page.submits, self.kinds()), ("", 0, []))

    def test_a_box_after_a_step(self):
        status, note = self.run_page("generic_wizard.html", lambda: "next-1" in self.page.clicks)
        self.assertEqual((status, note), ("NEEDS_HUMAN", generic._kept(runner.CAPTCHA_PAGE_NOTE)))
        self.assertTrue(note.endswith("[captcha]"), note)                  # the site flow still pauses the site
        self.assertEqual((self.page.clicks, self.page.submits), (["next-1"], 0))
        self.assertEqual(self.kinds(), ["submitting", "answers"])         # the step's marker, never Submit's

    def test_a_box_that_shows_while_filling_stops_before_the_final_press(self):
        status, note = self.run_page("generic_one_page.html", lambda: bool(self.named("phone").value))
        self.assertEqual((status, note), ("NEEDS_HUMAN", runner.CAPTCHA_PAGE_NOTE))
        self.assertEqual(self.page.by_id("first_name").value, "Test")
        self.assertEqual((self.page.submits, "submitting" in self.kinds()), (0, False))

    def test_one_click_is_never_pressed_under_a_box(self):
        self.fake("generic_one_click.html")
        self.page.turnstile = lambda: True
        got = generic.one_click(self.page, self.page.locator('[id="quick-apply"]'), auto_submit=True, practice=False,
                                on_record=self.on_record, on_event=self.on_event, should_stop=None, job=JOB,
                                answers=self.answers())
        self.assertEqual(got, ("NEEDS_HUMAN", runner.CAPTCHA_PAGE_NOTE))
        self.assertEqual((self.page.clicks, self.kinds()), ([], []))

    def test_one_click_looks_again_right_before_its_press(self):
        self.fake("generic_one_click.html")
        seen = []
        self.page.turnstile = lambda: seen.append(1) or len(seen) > 1      # shows from the second look on
        got = generic.one_click(self.page, self.page.locator('[id="quick-apply"]'), auto_submit=True, practice=False,
                                on_record=self.on_record, on_event=self.on_event, should_stop=None, job=JOB,
                                answers=self.answers())
        self.assertEqual(got, ("NEEDS_HUMAN", runner.CAPTCHA_PAGE_NOTE))
        self.assertEqual((self.page.clicks, self.kinds(), len(seen)), ([], [], 2))

    def test_the_runner_gate_sees_the_box(self):
        self.fake("generic_one_page.html")
        self.assertIsNone(runner._gate(self.page, ""))
        self.page.turnstile = lambda: True
        self.assertEqual(runner._gate(self.page, ""), "challenge")


def _local(url: str, port: int) -> bool:
    return url.startswith((f"http://127.0.0.1:{port}/", f"http://localhost:{port}/", "about:", "data:"))


class _Local(Site):
    """Site with every request that is not to the local fixture server aborted."""

    def open(self, name):
        from playwright.sync_api import sync_playwright
        if getattr(self, "pw", None) is None:
            self.pw = sync_playwright().start()
            self.addCleanup(self.pw.stop)
            self.addCleanup(setattr, self, "pw", None)
        self.opened = getattr(self, "opened", 0) + 1
        ctx = runner.launch_browser(self.pw, headless=True, profile_dir=str(self.home / f"profile{self.opened}"))
        self.addCleanup(ctx.close)
        port = self.server.server_address[1]
        ctx.route("**/*", lambda route: route.continue_() if _local(route.request.url, port) else route.abort())
        self.page = ctx.new_page()
        self.page.goto(self.url(name))
        self.page.wait_for_timeout(200)
        return self.page

    def apply(self, page, name):
        return generic.apply_page(page, dict(JOB, apply_url=self.url(name)), self.answers(), auto_submit=True, practice=False,
                                  on_event=self.on_event, on_record=self.on_record, should_stop=None)


@unittest.skipUnless(ENABLED, "set JOBWATCH_BROWSER=1 and install playwright to run real-browser tests")
class BrowserChallenge(_Local):
    def test_a_box_stops_the_form_before_anything_is_typed(self):
        page = self.open("generic_one_page.html")
        page.evaluate(BOX_JS, False)
        self.assertTrue(page.evaluate(runner._TURNSTILE_JS))
        self.assertFalse(page.evaluate(runner._CAPTCHA_JS))            # the gap: the frame is out of the old probe's reach
        self.assertEqual(self.apply(page, "generic_one_page.html"), ("NEEDS_HUMAN", runner.CAPTCHA_PAGE_NOTE))
        self.assertEqual((page.input_value("#first_name"), _Site.posts, self.kinds()), ("", [], []))
        self.assertEqual(runner._gate(page, runner._body(page) or ""), "challenge")

    def test_a_box_after_a_step(self):
        page = self.open("generic_wizard.html")
        page.evaluate("(box) => document.getElementById('next-1').addEventListener('click', () => eval('(' + box + ')')(false))",
                      BOX_JS)
        self.assertEqual(self.apply(page, "generic_wizard.html"), ("NEEDS_HUMAN", generic._kept(runner.CAPTCHA_PAGE_NOTE)))
        self.assertEqual((self.settle_hits(), _Site.posts), (["/__pressed?b=next-1"], []))
        self.assertEqual(self.kinds(), ["submitting", "answers"])         # the step's marker (D2), never Submit's

    def test_one_click_is_never_pressed_under_a_box(self):
        page = self.open("generic_one_click.html")
        page.evaluate(BOX_JS, False)
        got = generic.one_click(page, page.locator("#quick-apply"), auto_submit=True, practice=False, on_record=self.on_record,
                                on_event=self.on_event, should_stop=None, job=dict(JOB, apply_url=self.url("generic_one_click.html")),
                                answers=self.answers())
        self.assertEqual(got, ("NEEDS_HUMAN", runner.CAPTCHA_PAGE_NOTE))
        self.assertEqual((_Site.posts, page.inner_text("#quick-apply"), self.kinds()), ([], "Apply", []))

    def test_an_answered_or_passive_turnstile_is_no_check(self):
        for js, arg in ((BOX_JS, True), (PASSIVE_JS, None)):
            with self.subTest(answered=arg):
                _Site.posts.clear()
                page = self.open("generic_one_page.html")
                page.evaluate(js, arg) if arg is not None else page.evaluate(js)
                self.assertIsNone(runner._gate(page, runner._body(page) or ""))
                self.assertEqual(self.apply(page, "generic_one_page.html"), ("SUBMITTED", generic.SENT_NOTE))
                self.assertEqual(len(self.posted("/__apply")), 1)

    def test_a_vendor_s_recorded_passive_turnstile_stays_no_challenge(self):
        page = self.open("personio_form.html")
        self.assertEqual(page.locator('[name="cf-turnstile-response"]').count(), 1)
        self.assertIsNone(runner._gate(page, ""))


@unittest.skipUnless(ENABLED, "set JOBWATCH_BROWSER=1 and install playwright to run real-browser tests")
class BrowserChrome(_Local):
    CHROME = {"top-apply": True, "post-job": True, "nav-apply": True, "nav-header-apply": True, "banner-apply": True,
              "footer-apply": True, "job-apply": False, "section-apply": False, "article-footer-apply": False}

    def test_what_counts_as_page_chrome(self):
        # A top bar holds the job's own control only when one of its h1 headings holds the job's title (Glassdoor's pane);
        # without the title (or with a logo's h1) the same header is chrome (safety review 3, P0-4).
        page = self.open("generic_chrome_apply.html")
        got = {i: generic._chrome(page.locator("#" + i), JOB["title"]) for i in self.CHROME}
        self.assertEqual(got, self.CHROME)
        self.assertEqual(page.locator("#job-apply").evaluate(generic._PAGE_CHROME_JS), ["Software Engineer"])
        self.assertTrue(generic._chrome(page.locator("#job-apply"), "Backend Engineer"))
        self.assertTrue(generic._chrome(page.locator("#job-apply"), ""))

    def test_a_top_bar_nav_or_footer_apply_is_never_pressed_and_the_job_s_own_is(self):
        for i in ("top-apply", "nav-apply", "post-job", "banner-apply", "footer-apply"):
            with self.subTest(control=i):
                page = self.open("generic_chrome_apply.html")
                got = generic.one_click(page, page.locator("#" + i), auto_submit=True, practice=False,
                                        on_record=self.on_record, on_event=self.on_event, should_stop=None)
                self.assertEqual(got, ("NEEDS_HUMAN", generic.NOT_PRESSED_NOTE))
                self.assertEqual((self.settle_hits(), _Site.posts, self.kinds()), ([], [], []))
        page = self.open("generic_chrome_apply.html")
        got = generic.one_click(page, page.locator("#job-apply"), auto_submit=True, practice=False, on_record=self.on_record,
                                on_event=self.on_event, should_stop=None, job=JOB, answers=self.answers())
        self.assertEqual(got, ("SUBMITTED", generic.ONE_CLICK_SENT_NOTE))
        self.assertEqual((len(self.posted("/__api/quick-apply")), self.settle_hits()), (1, []))


if __name__ == "__main__":
    unittest.main()
