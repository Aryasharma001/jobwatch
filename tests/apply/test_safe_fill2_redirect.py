"""The vendor check is continuous: a page that leaves the vendor at any time during the run (a delayed redirect 2-3 s after load,
or one fired while the fields are being filled) gets nothing more typed, no file chosen and no Submit click; the run ends
NEEDS_HUMAN with MOVED_NOTE. FakePage runs always; the two-host browser runs (127.0.0.1 is the vendor, localhost the company's
site) need JOBWATCH_BROWSER=1."""
from __future__ import annotations

import http.server
import threading
import types
import unittest
from unittest import mock

from jobwatch.apply import resolver, runner
from jobwatch.apply.forms import Question
from jobwatch.models import Job
from tests.apply._common import HomeTestCase
from tests.apply.test_browser import ENABLED
from tests.apply.test_runner import RunnerBase

OFF = "https://careers.acme.example/jobs/4000001-engineer/"
MOVED = runner.MOVED_NOTE.format(host="careers.acme.example")


class FakeMoves(RunnerBase):
    def go(self, **kw):
        self.prepare()
        return runner.run_apply(self.job, self.ans, on_event=lambda lvl, msg: self.events.append((lvl, msg)), **kw)

    def assert_stopped(self, status, note):
        self.assertEqual((status, note), ("NEEDS_HUMAN", MOVED))
        self.assertEqual(self.page.by_id("first_name").value, "")
        self.assertEqual(self.page.by_id("email").value, "")
        self.assertEqual(self.page.submits, 0)
        self.assertIn(("warn", "the posting moved to the company's own site (careers.acme.example): left for you, nothing was "
                               "filled"), self.events)

    def test_a_move_while_the_fields_are_filled_stops_before_the_next_field(self):
        def after_upload(page, name=""):
            page.url = OFF
            return False
        for kw in ({"auto_submit": True, "unattended": True}, {"auto_submit": False, "headless": True}):
            with self.subTest(**kw), mock.patch.object(runner, "_upload_failed_shown", side_effect=after_upload):
                self.assert_stopped(*self.go(**kw))
                self.assertEqual(self.page.by_id("resume").files, ["resume.pdf"])     # chosen before the move only

    def test_a_main_frame_navigation_off_the_vendor_trips_even_when_the_page_comes_back(self):
        def nav_away_and_back(page, name=""):
            page.emit("framenavigated", types.SimpleNamespace(parent_frame=None, url=OFF))
            return False
        with mock.patch.object(runner, "_upload_failed_shown", side_effect=nav_away_and_back):
            status, note = self.go(auto_submit=True, unattended=True)
        self.assert_stopped(status, note)
        self.assertEqual(self.page.url, "http://local/job")

    def test_a_subframe_navigation_does_not_trip(self):
        def frame_nav(page, name=""):
            page.emit("framenavigated", types.SimpleNamespace(parent_frame=object(), url=OFF))
            return False
        with mock.patch.object(runner, "_upload_failed_shown", side_effect=frame_nav):
            status, _note = self.go(auto_submit=False, headless=True)
        self.assertEqual(status, "FILLED")
        self.assertEqual(self.page.by_id("first_name").value, "Test")

    def test_a_move_right_before_submit_is_never_clicked(self):
        real = runner._empty_required

        def last_look(page, fills, before_submit=False):
            if before_submit:
                page.url = OFF
                return []
            return real(page, fills, before_submit)
        with mock.patch.object(runner, "_empty_required", side_effect=last_look):
            status, note = self.go(auto_submit=True, unattended=True)
        self.assertEqual((status, note), ("NEEDS_HUMAN", MOVED))
        self.assertEqual(self.page.submits, 0)
        self.assertEqual(self.page.by_id("first_name").value, "Test")        # filled while still on the vendor


VENDOR_FORM = ("<!doctype html><html><head><title>Software Engineer</title></head><body>"
               "<form id=\"apply\" onsubmit=\"event.preventDefault(); fetch('/__vendor_submitted');\">"
               "<label for=\"first_name\">First Name</label><input id=\"first_name\" name=\"first_name\" required>"
               "<label for=\"email\">Email</label><input id=\"email\" name=\"email\" type=\"email\" required>"
               "<label for=\"resume\">Resume/CV</label><input id=\"resume\" name=\"resume\" type=\"file\" required>"
               "<button type=\"submit\">Submit application</button></form><script>%s</script></body></html>")
AWAY = "location.replace(location.href.replace('//127.0.0.1:', '//localhost:').split('?')[0].replace(/[^/]*$/, 'company.html'))"
PAGES = {
    "delayed.html": lambda q: VENDOR_FORM % ("setTimeout(() => %s, %d);" % (AWAY, int(q.get("ms", "2650")))),
    "on_file.html": lambda q: VENDOR_FORM % ("document.getElementById('resume').addEventListener('change', () => %s);" % AWAY),
    "company.html": lambda q: (
        "<!doctype html><html><head><title>Careers at Acme Corp</title></head><body><h1>Software Engineer</h1>"
        "<form id=\"apply\" onsubmit=\"event.preventDefault(); fetch('/__submitted');\">"
        "<label for=\"first_name\">First Name</label><input id=\"first_name\" name=\"first_name\" required>"
        "<label for=\"email\">Email</label><input id=\"email\" name=\"email\" type=\"email\" required>"
        "<label for=\"resume\">Resume/CV</label><input id=\"resume\" name=\"resume\" type=\"file\" required>"
        "<button type=\"submit\">Submit application</button></form><script>"
        "fetch('/__landed'); let typed = false; document.addEventListener('input', (e) => { if (e.target.type !== 'file' && "
        "!typed) { typed = true; fetch('/__typed'); } }); document.getElementById('resume').addEventListener('change', "
        "() => fetch('/__file_chosen'));</script></body></html>"),
}


class _TwoHosts(http.server.BaseHTTPRequestHandler):
    hits: list = []

    def do_GET(self):
        path, _, query = self.path.partition("?")
        name = path.rsplit("/", 1)[-1]
        host = (self.headers.get("Host") or "").split(":")[0]
        if name.startswith("__"):
            type(self).hits.append((host, "/" + name))
            self.send_response(204)
            self.end_headers()
            return
        if name not in PAGES:
            self.send_error(404)
            return
        q = dict(p.partition("=")[::2] for p in query.split("&") if p)
        data = PAGES[name](q).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


SIMPLE = [Question("First Name", True, "text", "first_name"), Question("Email", True, "text", "email"),
          Question("Resume/CV", True, "file", "resume")]
JOB = Job(source="greenhouse", company="Acme Corp", token="acme", id="4000001", title="Software Engineer")


@unittest.skipUnless(ENABLED, "set JOBWATCH_BROWSER=1 and install playwright to run real-browser tests")
class TwoHostDelayedBrowser(HomeTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _TwoHosts)
        cls.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        super().tearDownClass()

    def run_on(self, page, **kw):
        _TwoHosts.hits.clear()
        for p in (mock.patch.object(runner, "apply_url", return_value=f"http://127.0.0.1:{self.port}/{page}"),
                  mock.patch.object(resolver, "read_form", return_value=SIMPLE),
                  mock.patch.object(runner, "SUBMIT_WAIT_S", 3), mock.patch.object(runner, "POLL_S", 0.3)):
            p.start()
            self.addCleanup(p.stop)
        events = []
        got = runner.run_apply(JOB, self.answers(), headless=True, on_event=lambda lvl, msg: events.append((lvl, msg)), **kw)
        return got, events

    def assert_nothing_on_the_company_site(self, kw):
        company = [path for host, path in _TwoHosts.hits if host == "localhost"]
        for path in ("/__typed", "/__file_chosen", "/__submitted"):
            self.assertNotIn(path, company, (kw, _TwoHosts.hits))

    def test_a_redirect_two_to_three_seconds_after_load_gets_nothing(self):
        for ms in (2650, 3000):
            for kw in ({"auto_submit": True, "unattended": True}, {"auto_submit": False}):
                (status, note), events = self.run_on(f"delayed.html?ms={ms}", **kw)
                self.assert_nothing_on_the_company_site((ms, kw))
                if ("localhost", "/__landed") in _TwoHosts.hits:
                    self.assertEqual((status, note), ("NEEDS_HUMAN", runner.MOVED_NOTE.format(host="localhost")), (ms, kw))
                    self.assertIn(("warn", "the posting moved to the company's own site (localhost): left for you, nothing "
                                           "was filled"), events)

    def test_a_redirect_fired_while_the_fields_are_filled_stops_the_fill(self):
        for kw in ({"auto_submit": True, "unattended": True}, {"auto_submit": False}):
            (status, note), _events = self.run_on("on_file.html", **kw)
            self.assertEqual((status, note), ("NEEDS_HUMAN", runner.MOVED_NOTE.format(host="localhost")), kw)
            self.assertIn(("localhost", "/__landed"), _TwoHosts.hits)
            self.assert_nothing_on_the_company_site(kw)
            self.assertNotIn(("127.0.0.1", "/__vendor_submitted"), _TwoHosts.hits)


if __name__ == "__main__":
    unittest.main()
