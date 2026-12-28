"""Learned confirmations in a real local browser (skipped unless JOBWATCH_BROWSER=1 and Playwright is installed). A small fixture
"vendor" served on 127.0.0.1 only: the form at /<company>/j/<id>/apply, whose Submit button leads to /<company>/j/<id>/apply/done.
The test clicks that Submit as the person (never jobwatch) while the runner waits in assist mode; the confirmation it recognises is
captured, and then automatic runs on the same fixture vendor are judged with and without the owner's trust. Also: the hidden
success and "already applied" panels pre-rendered in the recorded Recruitee and Breezy pages never count as a confirmation."""
from __future__ import annotations

import http.server
import threading
import unittest
from unittest import mock

from jobwatch.apply import learned, resolver, runner
from jobwatch.apply.forms import Question
from jobwatch.models import Job
from tests.apply._common import HomeTestCase
from tests.apply._vendor import ENABLED, LocalPages, page_html

FORM_HTML = ("<!doctype html><html><head><title>Software Engineer</title></head><body><h1>Software Engineer</h1>"
             "<form id=\"application\" onsubmit=\"return false\"><h3>Full Name</h3><input type=\"text\" name=\"cName\" required>"
             "<h3>Email Address</h3><input type=\"email\" name=\"cEmail\" required>"
             "<button type=\"button\" id=\"send\">Submit Application</button></form>"
             "<script>document.getElementById('send').addEventListener('click', function () {"
             "fetch(window.location.pathname, {method: 'POST', body: 'sent'}).then(function () { "
             "window.location.assign(window.location.pathname.replace(/\\/$/, '') + '/done'); }); });</script></body></html>")
DONE_HTML = {
    "phrase": "<!doctype html><html><body><h1>Thank you for applying!</h1><p>We will be in touch.</p></body></html>",
    "plain": "<!doctype html><html><body><h1>Great, talk soon.</h1><p>We will be in touch.</p></body></html>",
    "form": FORM_HTML.replace("<h1>Software Engineer</h1>", "<h1>Almost there</h1>"),
}
QUESTIONS = [Question(label="Full Name", required=True, kind="text", name="cName"),
             Question(label="Email Address", required=True, kind="text", name="cEmail")]


class _Vendor(http.server.BaseHTTPRequestHandler):
    mode = "phrase"
    done_hits = 0
    posts = 0

    def do_GET(self):
        path = self.path.split("?")[0].rstrip("/")
        parts = path.split("/")
        if len(parts) == 5 and parts[2] == "j" and parts[4] == "apply":
            body = FORM_HTML
        elif len(parts) == 6 and parts[2] == "j" and parts[4] == "apply" and parts[5] == "done":
            type(self).done_hits += 1
            body = DONE_HTML[type(self).mode]
        else:
            self.send_error(404)
            return
        data = body.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        type(self).posts += 1
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.send_response(204)
        self.end_headers()

    def log_message(self, *a):
        pass


@unittest.skipUnless(ENABLED, "set JOBWATCH_BROWSER=1 and install playwright to run real-browser tests")
class PersonThenAuto(HomeTestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Vendor)
        cls.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        super().setUp()
        learned.reset()
        self.addCleanup(learned.reset)
        _Vendor.mode, _Vendor.done_hits = "phrase", 0
        from jobwatch.db import Store
        self.store = Store()
        self.addCleanup(self.store.close)
        real_launch = runner.launch_browser
        for p in (mock.patch.object(resolver, "read_form", return_value=QUESTIONS),
                  mock.patch.object(runner, "apply_url", side_effect=lambda job: job.apply_url),
                  mock.patch.object(runner, "launch_browser", side_effect=lambda pw, headless, profile_dir=None:
                                    real_launch(pw, True, profile_dir)),
                  mock.patch.object(runner, "SETTLE_MS", 300), mock.patch.object(runner, "SUBMIT_WAIT_S", 4),
                  mock.patch.object(runner, "HUMAN_WAIT_S", 15), mock.patch.object(runner, "POLL_S", 0.3)):
            p.start()
            self.addCleanup(p.stop)

    def job(self, company, code):
        url = f"http://127.0.0.1:{self.port}/{company}/j/{code}/apply"
        return Job(source="breezy", company=company.title(), token=company, id=code, title="Software Engineer",
                   location="Berlin, Germany", url=url, apply_url=url)

    def person_completes(self, job):
        """Runs jobwatch in assist mode; the person (this test) clicks the fixture's Submit while jobwatch waits."""
        real_wait = runner.wait_for_outcome
        clicks = []

        def person(page, *a, **kw):
            page.click("#send")
            clicks.append(page.url)
            return real_wait(page, *a, **kw)
        records, events = {}, []
        with mock.patch.object(runner, "wait_for_outcome", side_effect=person):
            got = runner.run_apply(job, self.answers(), auto_submit=False, headless=False,
                                   on_event=lambda lvl, msg: events.append(msg), on_record=lambda k, d: records.update({k: d}))
        self.assertEqual(len(clicks), 1)
        return got, records

    def auto(self, job):
        events = []
        got = runner.run_apply(job, self.answers(), auto_submit=True, unattended=True, headless=True,
                               on_event=lambda lvl, msg: events.append(msg))
        return got, events

    def test_a_person_completed_submit_is_captured_and_then_trusted(self):
        (status, note), records = self.person_completes(self.job("acme", "AB12CD"))
        self.assertEqual((status, note), ("SUBMITTED", "submitted by you"))
        conf = records["confirmation"]
        self.assertEqual((conf["form_gone"], conf["check"]), (True, ""))
        self.assertTrue(conf["start_url"].endswith("/acme/j/AB12CD/apply"))
        sig, first = learned.capture(self.store, "breezy", conf)
        self.assertTrue(first)
        stored = self.store.get_setting(learned.SEEN_PREFIX + "breezy")
        self.assertEqual({k: stored[k] for k in ("shape", "same_page", "phrase", "form_gone", "panel", "count")},
                         {"shape": "127.0.0.1/{name}/j/{id}/apply/done", "same_page": False, "phrase": "thank you for applying",
                          "form_gone": True, "panel": False, "count": 1})
        for private in ("acme", "AB12CD", "Test User", "test@example.com", "Software Engineer"):
            self.assertNotIn(private.lower(), str(stored).lower())

        self.assertEqual(runner.preflight(self.job("globex", "XY34"))[0], "assist")      # trust is off by default
        self.store.set_setting(learned.TRUST_KEY, 1)
        learned.load(self.store)
        self.assertEqual(runner.preflight(self.job("globex", "XY34")), ("auto", ""))

        _Vendor.mode = "plain"                    # no confirmation wording: only the learned address shape recognises it
        (status, note), events = self.auto(self.job("globex", "XY34"))
        self.assertEqual((status, note), ("SUBMITTED", "auto-submitted"))
        self.assertIn("the application went through: recognised from the confirmation you completed on %s" % stored["last_seen"],
                      events)

        _Vendor.mode = "phrase"
        self.assertEqual(self.auto(self.job("initech", "QQ77"))[0], ("SUBMITTED", "auto-submitted"))

        _Vendor.mode = "form"                     # the learned address, but the form still shows: never a success
        (status, note), _ = self.auto(self.job("vandelay", "ZZ11"))
        self.assertEqual(status, "NEEDS_HUMAN")
        self.assertIn("submit not confirmed", note)

    def test_trust_off_stays_assist_and_never_clicks(self):
        (status, _), records = self.person_completes(self.job("acme", "AB12CD"))
        self.assertEqual(status, "SUBMITTED")
        learned.capture(self.store, "breezy", records["confirmation"])
        hits = _Vendor.done_hits
        with mock.patch.object(runner, "_load_playwright", side_effect=AssertionError("must not launch")):
            status, note = runner.run_apply(self.job("globex", "XY34"), self.answers(), auto_submit=True, unattended=True)
        self.assertEqual(status, "NEEDS_HUMAN")
        self.assertIn("confirmation page", note)
        status, note = runner.run_apply(self.job("globex", "XY34"), self.answers(), auto_submit=True, headless=True)
        self.assertEqual(status, "FILLED")
        self.assertEqual(_Vendor.done_hits, hits)                                      # Submit was never clicked


@unittest.skipUnless(ENABLED, "set JOBWATCH_BROWSER=1 and install playwright to run real-browser tests")
class HiddenPanels(LocalPages):
    RATE = "radix-:Rl9r6l:-content-offer-application-rate-limited"
    DONE = "radix-:Rl9r6l:-content-offer-application-success"

    def show(self, p, element_id, on=True):
        p.evaluate("([i, on]) => { document.getElementById(i).hidden = !on; }", [element_id, on])

    def test_recruitee_hidden_panels_never_reach_the_confirmation_check(self):
        html = page_html("recruitee_apply.html")
        self.assertIn("You've already applied for this job", html)
        self.assertIn("Your application has been successfully submitted!", html)
        with self.browser_page("recruitee_apply.html") as p:
            start = p.url
            text = runner._body(p)
            self.assertNotRegex(text, runner.SUCCESS_RE)
            self.assertNotRegex(text, runner.ALREADY_RE)
            self.assertFalse(runner.verify_submitted(text, "", "recruitee"))
            self.show(p, self.RATE)
            text = runner._body(p)
            self.assertRegex(text, runner.ALREADY_RE)
            self.assertFalse(runner.verify_submitted(text, "", "recruitee"))
            self.show(p, self.DONE)                                   # both panels showing: "already applied" wins
            text = runner._body(p)
            self.assertRegex(text, runner.SUCCESS_RE)
            self.assertFalse(runner.verify_submitted(text, "", "recruitee"))
            self.assertFalse(runner._succeeded(p, text, start, "recruitee"))
            self.show(p, self.RATE, False)
            text = runner._body(p)
            self.assertTrue(runner.verify_submitted(text, "", "recruitee"))
            self.assertTrue(runner._succeeded(p, text, start, "recruitee"))

    def test_breezy_hidden_confirmation_counts_only_once_it_shows(self):
        self.assertIn("Application Submitted", page_html("breezy_form.html"))
        with self.browser_page("breezy_form.html") as p:
            start = p.url
            text = runner._body(p)
            self.assertNotIn("Application Submitted", text)
            self.assertFalse(runner.verify_submitted(text, "", "breezy"))
            self.assertFalse(runner._succeeded(p, text, start, "breezy"))
            p.click('button[ng-click="apply()"]')                     # the person submits (the fixture only shows the panel)
            text = runner._body(p)
            self.assertIn("Application Submitted", text)
            self.assertTrue(runner._succeeded(p, text, start, "breezy"))

    def test_jobvite_first_step_shows_no_submit_button_jobwatch_would_click(self):
        with self.browser_page("jobvite_form.html") as p:
            self.assertFalse(p.is_visible('button[aria-label="Send Application"]'))
            self.assertIsNone(runner._submit_button(p))           # a promoted Jobvite run ends "no Submit button found"


if __name__ == "__main__":
    unittest.main()
