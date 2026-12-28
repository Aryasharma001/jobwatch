"""The page an application opens on must still be the vendor's: a posting that moved to the company's own site (a real
Greenhouse posting redirected to the company's WordPress careers page, which has its own file input) is left for the person
before any field is touched or any file chosen. FakePage runs always; the two-host browser runs (127.0.0.1 and localhost are
different hosts) need JOBWATCH_BROWSER=1."""
from __future__ import annotations

import unittest
from unittest import mock

from jobwatch.apply import resolver, runner
from jobwatch.apply.forms import Question
from jobwatch.models import Job
from tests.apply.test_browser import ENABLED
from tests.apply.test_runner import RunnerBase
from tests.apply.test_vendor_workable import LocalPages, _Pages

GH = "https://job-boards.greenhouse.io/acme/jobs/4000001"
ok = runner.vendor_page_ok


class VendorPageOk(unittest.TestCase):
    def test_the_vendors_own_hosts(self):
        self.assertTrue(ok("greenhouse", GH, GH))
        self.assertTrue(ok("greenhouse", "https://boards.greenhouse.io/acme/jobs/4000001", GH))
        self.assertTrue(ok("lever", "https://jobs.eu.lever.co/acme/u1/apply", "https://jobs.lever.co/acme/u1/apply"))
        self.assertTrue(ok("ashby", "https://jobs.ashbyhq.com/acme/u1/application?x=1", "https://jobs.ashbyhq.com/acme/u1/application"))
        self.assertTrue(ok("workable", "https://apply.workable.com/acme/j/A1/apply/", "https://apply.workable.com/acme/j/A1/apply/"))
        self.assertTrue(ok("personio", "https://acme.jobs.personio.com/job/1/apply", "https://acme.jobs.personio.de/job/1/apply"))
        self.assertTrue(ok("jazzhr", "https://acme.applytojob.com/apply/x/y", "https://acme.applytojob.com/apply/x"))

    def test_the_company_s_own_site_is_never_the_vendor(self):
        for landed in ("https://careers.acme.example/jobs/4000001-engineer/",
                       "https://www.acme.example/careers/?gh_jid=4000001",
                       "https://greenhouse.io.acme.example/jobs/4000001",
                       "https://acme.example/redirect?to=greenhouse.io"):
            self.assertFalse(ok("greenhouse", landed, GH), landed)
        self.assertFalse(ok("lever", "https://jobs.lever.co.acme.example/acme/u1", "https://jobs.lever.co/acme/u1/apply"))

    def test_another_vendor_or_another_company_on_a_shared_host_is_not_this_job(self):
        self.assertFalse(ok("greenhouse", "https://jobs.lever.co/acme/u1/apply", GH))
        self.assertFalse(ok("breezy", "https://globex.breezy.hr/p/1/apply", "https://acme.breezy.hr/p/1/apply"))
        self.assertFalse(ok("teamtailor", "https://globex.teamtailor.com/jobs/1", "https://acme.teamtailor.com/jobs/1"))
        self.assertTrue(ok("breezy", "https://acme.breezy.hr/p/2/apply", "https://acme.breezy.hr/p/1/apply"))

    def test_plain_http_another_port_or_a_garbled_address_is_refused(self):
        self.assertFalse(ok("greenhouse", "http://boards.greenhouse.io/acme/jobs/1", GH))
        self.assertFalse(ok("greenhouse", "https://boards.greenhouse.io:8443/acme/jobs/1", GH))
        self.assertFalse(ok("greenhouse", "https://boards.greenhouse.io\\@acme.example/", GH))
        self.assertFalse(ok("greenhouse", "", GH))
        self.assertFalse(ok("nosuchsource", "https://jobs.example.com/1", "https://jobs.example.org/1"))

    def test_the_address_we_opened_is_fine_even_on_a_custom_domain(self):
        here = "https://careers.acme.example/o/engineer/c/new"
        self.assertTrue(ok("recruitee", here, here))
        self.assertTrue(ok("greenhouse", "http://127.0.0.1:8000/b.html", "http://127.0.0.1:8000/a.html"))
        self.assertFalse(ok("greenhouse", "http://localhost:8000/b.html", "http://127.0.0.1:8000/a.html"))


class MovedPosting(RunnerBase):
    def land(self, landed, **kw):
        self.prepare()
        p = mock.patch.object(runner, "apply_url", return_value=GH)
        p.start()
        self.addCleanup(p.stop)
        self.page.goto = lambda url, **_kw: (self.page.goto_calls.append(url), setattr(self.page, "url", landed))
        return runner.run_apply(self.job, self.ans, on_event=lambda lvl, msg: self.events.append((lvl, msg)), **kw)

    def assert_untouched(self, status, note, host):
        self.assertEqual(status, "NEEDS_HUMAN")
        self.assertEqual(note, f"missing: the posting moved to the company's own site ({host}); open it yourself, nothing was "
                               "filled [needs review]")
        self.assertEqual(self.page.by_id("first_name").value, "")
        self.assertEqual(self.page.by_id("email").value, "")
        self.assertEqual(self.page.by_id("resume").files, [])
        self.assertEqual(self.page.by_id("cover_letter").files, [])
        self.assertEqual(self.page.submits, 0)
        self.assertIn(("warn", f"the posting moved to the company's own site ({host}): left for you, nothing was filled"),
                      self.events)

    def test_assist_mode_leaves_a_moved_posting_untouched(self):
        status, note = self.land("https://www.acme.example/careers/?gh_jid=4000001", auto_submit=False)
        self.assert_untouched(status, note, "www.acme.example")
        self.assertTrue(self.pw.chromium.context.closed)

    def test_unattended_mode_leaves_a_moved_posting_untouched(self):
        status, note = self.land("https://careers.acme.example/jobs/4000001-engineer/", auto_submit=True, unattended=True)
        self.assert_untouched(status, note, "careers.acme.example")

    def test_a_move_within_the_vendor_is_filled(self):
        status, _note = self.land("https://boards.greenhouse.io/acme/jobs/4000001", auto_submit=False, headless=True)
        self.assertEqual(status, "FILLED")
        self.assertEqual(self.page.by_id("first_name").value, "Test")
        self.assertEqual(self.page.by_id("resume").files, ["resume.pdf"])

    def test_an_apply_button_that_leads_off_the_vendor_is_not_filled(self):
        self.prepare()
        for p in (mock.patch.object(runner, "apply_url", return_value=GH),
                  mock.patch.object(runner, "_sense", return_value="none"),
                  mock.patch.object(runner, "_open_application", side_effect=lambda page, ctx: (
                      setattr(page, "url", "https://jobs.lever.co/globex/u9/apply"), page)[1])):
            p.start()
            self.addCleanup(p.stop)
        self.page.goto = lambda url, **_kw: setattr(self.page, "url", GH)
        status, note = runner.run_apply(self.job, self.ans, auto_submit=True, unattended=True,
                                        on_event=lambda lvl, msg: self.events.append((lvl, msg)))
        self.assert_untouched(status, note, "jobs.lever.co")


SIMPLE = [Question("First Name", True, "text", "first_name"), Question("Email", True, "text", "email"),
          Question("Resume/CV", True, "file", "resume")]
JOB = Job(source="greenhouse", company="Acme Corp", token="acme", id="4000001", title="Software Engineer")


@unittest.skipUnless(ENABLED, "set JOBWATCH_BROWSER=1 and install playwright to run real-browser tests")
class TwoHostBrowser(LocalPages):
    def run_on(self, page, **kw):
        self.patches(page, SIMPLE)
        self.events = []
        return runner.run_apply(JOB, self.answers(), headless=True, on_event=lambda lvl, msg: self.events.append((lvl, msg)), **kw)

    def test_a_redirect_to_another_host_fills_nothing(self):
        for kw in ({"auto_submit": False}, {"auto_submit": True, "unattended": True}):
            _Pages.hits.clear()
            status, note = self.run_on("redirect_away.html", **kw)
            self.assertEqual(status, "NEEDS_HUMAN", kw)
            self.assertIn("moved to the company's own site (localhost)", note)
            self.assertIn("/__landed_localhost", _Pages.hits)
            self.assertNotIn("/__typed", _Pages.hits)
            self.assertNotIn("/__file_chosen", _Pages.hits)
            self.assertNotIn("/__submitted", _Pages.hits)

    def test_a_redirect_on_the_same_host_is_filled(self):
        status, _note = self.run_on("redirect_same.html", auto_submit=False)
        self.assertEqual(status, "FILLED")
        hits = list(_Pages.hits)
        self.assertIn("/__landed_127.0.0.1", hits)
        self.assertIn("/__typed", hits)
        self.assertIn("/__file_chosen", hits)
        self.assertNotIn("/__submitted", hits)


if __name__ == "__main__":
    unittest.main()
