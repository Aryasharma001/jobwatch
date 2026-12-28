"""Where jobwatch applies: the Settings section (#sites), the one-line summary on Needs you and the line on the job detail page."""
from __future__ import annotations

import re
import unittest
from unittest import mock

from jobwatch import engine, sites
from jobwatch.models import Profile
from jobwatch.web.ui.context import Ctx
from jobwatch.web.views import job_detail, jobs as jobs_view
from jobwatch.web.views import needs as needs_view
from jobwatch.web.views import settings as settings_view

from tests.web.helpers import HOSTILE, WebBase
from tests.web.pages.test_welcome import assert_ledger_page, scenario_pages

# With no signed-in site switched on or dismissed, every deny-listed board asks you to sign in (docs/SESSIONS.md, Decisions),
# so no "Never touched" row is shown.
LEVEL_TEXT = (sites.APPLIES, sites.FILLS, sites.ALERT, sites.ASKS, sites.STOPS)


def section(body: str) -> str:
    m = re.search(r'<section class="section" id="sites".*?</section>', body, re.S)
    assert m, "no #sites section"
    return m.group(0)


class Scenarios(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pages = scenario_pages(["/settings", "/needs-you"])

    def test_settings_lists_every_row_with_a_text_level(self):
        for (sc, path), (status, _h, body) in self.pages.items():
            if path != "/settings":
                continue
            with self.subTest(scenario=sc):
                self.assertEqual(status, 200)
                assert_ledger_page(self, body, sc)
                sec = section(body)
                self.assertIn("Where jobwatch applies", sec)
                for row in sites.site_levels():
                    self.assertIn(row.label.replace("'", "&#x27;") if "'" in row.label else row.label, sec, row.key)
                for level in LEVEL_TEXT:
                    self.assertRegex(sec, r'<span class="stamp[^"]*">%s</span>' % re.escape(level))
                self.assertIn('<th scope="col">Site</th>', sec)
                self.assertIn('href="#sites"', body)
                self.assertRegex(sec, r'<p class="sites__now">[^<]+</p>')

    def test_needs_you_has_the_summary_and_the_link(self):
        for (sc, path), (status, _h, body) in self.pages.items():
            if path != "/needs-you":
                continue
            with self.subTest(scenario=sc):
                self.assertEqual(status, 200)
                self.assertIn(needs_view.sites_summary(sites.site_levels()), body)
                self.assertIn('href="/settings#sites"', body)
                self.assertLess(body.index("needs__sites"), body.index('id="needs-queues"'), "the summary sits above the lanes")


class RightNowOnThePage(WebBase):
    def set_mode(self, mode):
        p = Profile(current_title="Engineer")
        engine.set_auto_mode(p, mode)
        engine.save_profile(p)

    def now(self, mode, missing=False, health=None):
        self.set_mode(mode)
        health = health or {"state": "ok", "text": "Extension connected", "banner": False}
        with mock.patch.object(engine, "browser_missing", return_value=missing), \
                mock.patch.object(engine, "ext_health", return_value=health):
            status, _h, body = self.get("/settings")
        self.assertEqual(status, 200)
        m = re.search(r'<p class="sites__now">(.*?)</p>', section(body), re.S)
        return m.group(1)

    def test_each_mode(self):
        self.assertIn("Applying is off", self.now("off"))
        self.assertIn("Review mode is on, so jobs on these sites are filled and left for you to submit", self.now("review"))
        self.assertIn("Auto mode is on", self.now("auto"))

    def test_missing_browser_and_extension_state(self):
        self.assertIn("No browser is installed on this computer", self.now("review", missing=True))
        self.assertIn("Waiting for the extension: open your browser",
                      self.now("auto", health={"state": "waiting", "text": "Waiting for the extension: open your browser"}))
        self.assertIn("nothing can be filled yet",
                      self.now("auto", missing=True, health={"state": "unpaired", "text": "Not paired"}))


class JobDetailLine(WebBase):
    def line(self, source, **kw):
        jid = self.add_job(1, "Backend Engineer", source=source, **kw)
        status, _h, body = self.get("/job/%d" % jid)
        self.assertEqual(status, 200)
        m = re.search(r'<p class="job-detail__site">(.*?)</p>', body, re.S)
        self.assertIsNotNone(m, "no site line")
        return re.sub(r"<[^>]+>", "", m.group(1))

    def test_known_sources(self):
        self.assertIn("How jobwatch handles this site: Applies by itself", self.line("greenhouse"))

    def test_a_source_that_is_not_in_the_table_is_alert_only(self):
        self.assertIn("How jobwatch handles this site: Alert only: you apply", self.line("brandnew"))

    def test_a_hostile_source_is_escaped(self):
        jid = self.add_job(2, "Backend Engineer", source=HOSTILE)
        body = self.get("/job/%d" % jid)[2]
        self.assertNotIn(HOSTILE, body)
        self.assertIn("How jobwatch handles this site", body)

    def test_the_view_alone(self):
        row = jobs_view.JobRow(id=1, title="T", source="workable", url="https://apply.workable.com/a/j/1")
        html = str(job_detail.article(Ctx(), job_detail.JobDetail(job=row, now=0.0)))
        self.assertIn("How jobwatch handles this site: ", html)
        self.assertIn(settings_view.level_stamp(sites.FILLS), html)


if __name__ == "__main__":
    unittest.main()
