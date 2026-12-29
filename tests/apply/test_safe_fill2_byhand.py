"""A person-completed application counts (SUBMITTED "submitted by you", a learned confirmation) only when the run saw the form go
out (a form request on the form's site during the wait) and the confirmation showed after that request. A page that merely says
"Thanks for applying!" (the posting's overview page the person opened) is not a submission: the job stays FILLED, nothing is
learned and the vendor is not promoted. learned.capture refuses a record without that evidence. FakePage runs always; the local
browser runs need JOBWATCH_BROWSER=1."""
from __future__ import annotations

import http.server
import threading
import types
import unittest
from unittest import mock

from jobwatch import applyqueue
from jobwatch.apply import learned, resolver, runner
from jobwatch.apply.forms import Question
from jobwatch.models import Job
from tests.apply._common import HomeTestCase
from tests.apply.test_browser import ENABLED
from tests.apply.test_learned_confirmation import FakeStore, proof
from tests.apply.test_runner import RunnerBase


class FakeByHand(RunnerBase):
    def go(self):
        self.prepare()
        got = []
        status = runner.run_apply(self.job, self.ans, auto_submit=False, on_event=lambda lvl, msg: self.events.append((lvl, msg)),
                                  on_record=lambda kind, data: got.append((kind, data)))
        return status, dict(got)

    def test_a_confirmation_page_with_nothing_sent_is_not_submitted(self):
        def browse_away():
            self.page.url = "http://local/job/overview"
            self.page.reveal("result")                       # "thank you for applying" wording, no form request
        self.clock.at(120, browse_away)
        (status, note), records = self.go()
        self.assertEqual(status, "FILLED")
        self.assertIn("filled, not submitted", note)
        self.assertNotIn("confirmation", records)
        self.assertEqual(self.page.submits, 0)

    def test_the_person_s_submit_is_submitted_and_says_so_in_the_record(self):
        self.clock.at(120, lambda: self.page.click_submit())
        (status, note), records = self.go()
        self.assertEqual((status, note), ("SUBMITTED", "submitted by you"))
        self.assertIs(records["confirmation"]["posted"], True)

    def test_a_confirmation_already_showing_before_a_stray_request_does_not_count(self):
        self.clock.at(60, lambda: self.page.reveal("result"))
        self.clock.at(120, lambda: self.page.emit("request", types.SimpleNamespace(method="POST", url="http://local/job",
                                                                                   resource_type="fetch")))
        (status, note), records = self.go()
        self.assertEqual((status, note), ("UNCONFIRMED", runner.BY_YOU_SENT_NOTE))   # a form request went out: may be sent,
        self.assertNotIn("confirmation", records)                                     # never submitted, never applied again

    def test_a_request_elsewhere_or_a_get_is_not_the_form_going_out(self):
        def noise():
            for r in (types.SimpleNamespace(method="POST", url="https://tracker.example.org/collect", resource_type="fetch"),
                      types.SimpleNamespace(method="GET", url="http://local/job", resource_type="document"),
                      types.SimpleNamespace(method="POST", url="http://local/job", resource_type="ping")):
                self.page.emit("request", r)
            self.page.url = "http://local/job/confirmation"
        self.clock.at(120, noise)
        self.assertEqual(self.go()[0][0], "FILLED")


class CaptureNeedsTheRequest(unittest.TestCase):
    def setUp(self):
        learned.reset()
        self.addCleanup(learned.reset)

    def test_capture_refuses_a_record_without_a_form_request(self):
        for p in (proof(posted=False), {k: v for k, v in proof().items() if k != "posted"}, dict(proof(), posted="yes")):
            store = FakeStore(**{learned.TRUST_KEY: 1})
            self.assertEqual(learned.capture(store, "breezy", p, "2026-12-28"), (None, False))
            self.assertNotIn(learned.SEEN_PREFIX + "breezy", store.data)
            self.assertEqual(learned.promoted_on("breezy"), "")

    def test_capture_learns_a_record_with_one(self):
        store = FakeStore(**{learned.TRUST_KEY: 1})
        sig, first = learned.capture(store, "breezy", proof(posted=True), "2026-12-28")
        self.assertTrue(first)
        self.assertEqual(sig["shape"], "*.breezy.hr/p/{id}/apply/done")
        self.assertEqual(learned.promoted_on("breezy"), "2026-12-28")


FORM = ("<!doctype html><html><head><title>Apply</title></head><body><a id=\"ov\" href=\"/acme/j/AB12/\">Overview</a>"
        "<form id=\"apply\" onsubmit=\"return false\"><label for=\"first_name\">First Name</label>"
        "<input id=\"first_name\" name=\"first_name\" required><label for=\"email\">Email</label>"
        "<input id=\"email\" name=\"email\" type=\"email\" required>"
        "<button type=\"button\" id=\"send\">Submit application</button></form><script>"
        "document.getElementById('send').addEventListener('click', () => fetch(location.pathname, {method: 'POST', body: 'x'})"
        ".then(() => location.assign(location.pathname.replace(/\\/$/, '') + '/done')));</script></body></html>")
PAGES = {"/acme/j/AB12/apply": FORM,
         "/acme/j/AB12": ("<!doctype html><html><body><h1>Software Engineer</h1><p>We build things. If this sounds like you, we "
                          "look forward to hearing from you. Thanks for applying!</p></body></html>"),
         "/acme/j/AB12/apply/done": "<!doctype html><html><body><h1>Thank you for applying!</h1></body></html>"}


class _Vendor(http.server.BaseHTTPRequestHandler):
    posts: list = []

    def do_GET(self):
        body = PAGES.get(self.path.split("?")[0].rstrip("/"))
        if body is None:
            self.send_error(404)
            return
        data = body.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        type(self).posts.append(self.path)
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.send_response(204)
        self.end_headers()

    def log_message(self, *a):
        pass


@unittest.skipUnless(ENABLED, "set JOBWATCH_BROWSER=1 and install playwright to run real-browser tests")
class ByHandBrowser(HomeTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Vendor)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        super().tearDownClass()

    def setUp(self):
        super().setUp()
        learned.reset()
        self.addCleanup(learned.reset)
        _Vendor.posts = []
        from jobwatch.db import Store
        self.store = Store()
        self.addCleanup(self.store.close)
        self.store.set_setting(learned.TRUST_KEY, 1)
        real_launch = runner.launch_browser
        for p in (mock.patch.object(resolver, "read_form", return_value=[Question("First Name", True, "text", "first_name"),
                                                                          Question("Email", True, "text", "email")]),
                  mock.patch.object(runner, "apply_url", side_effect=lambda job: job.apply_url),
                  mock.patch.object(runner, "launch_browser", side_effect=lambda pw, headless, profile_dir=None:
                                    real_launch(pw, True, profile_dir)),
                  mock.patch.object(runner, "SETTLE_MS", 300), mock.patch.object(runner, "HUMAN_WAIT_S", 5),
                  mock.patch.object(runner, "POLL_S", 0.3)):
            p.start()
            self.addCleanup(p.stop)
        url = f"http://127.0.0.1:{self.server.server_address[1]}/acme/j/AB12/apply/"
        self.job = Job(source="workable", company="Acme Corp", token="acme", id="AB12", title="Software Engineer", url=url,
                       apply_url=url)

    def person(self, selector):
        real_wait = runner.wait_for_outcome

        def wait(page, *a, **kw):
            page.click(selector)
            return real_wait(page, *a, **kw)
        records = {}
        with mock.patch.object(runner, "wait_for_outcome", side_effect=wait):
            status, note = runner.run_apply(self.job, self.answers(), auto_submit=False, headless=False,
                                            on_record=lambda k, d: records.update({k: d}))
        applyqueue._learn(self.store, {"source": "workable"}, status, note, records, False, False)
        return status, note, records

    def test_opening_an_overview_that_says_thanks_for_applying_is_not_a_submission(self):
        status, note, records = self.person("#ov")
        self.assertEqual(status, "FILLED")
        self.assertIn("filled, not submitted", note)
        self.assertEqual(_Vendor.posts, [])
        self.assertNotIn("confirmation", records)
        self.assertIsNone(self.store.get_setting(learned.SEEN_PREFIX + "workable"))
        learned.load(self.store)
        self.assertEqual(learned.promoted_on("workable"), "")

    def test_the_person_s_real_submit_is_submitted_and_learned(self):
        status, note, records = self.person("#send")
        self.assertEqual((status, note), ("SUBMITTED", "submitted by you"))
        self.assertEqual(_Vendor.posts, ["/acme/j/AB12/apply/"])
        self.assertIs(records["confirmation"]["posted"], True)
        sig = self.store.get_setting(learned.SEEN_PREFIX + "workable")
        self.assertEqual((sig["shape"], sig["phrase"], sig["form_gone"]),
                         ("127.0.0.1/{name}/j/{id}/apply/done", "thank you for applying", True))
        self.assertTrue(learned.promoted_on("workable"))


if __name__ == "__main__":
    unittest.main()
