"""apply/sitesearch.py in a real browser against the sanitised result pages (tests/apply/fixtures/html/sitesearch_*).

Skipped unless JOBWATCH_BROWSER=1 and Playwright is importable. Each fixture is put into a blank page with set_content and a
<base> of the address it was seen at, so links resolve as on the site; every request the page tries is aborted, so nothing
leaves the machine.
"""
from __future__ import annotations

import os
import tempfile
import unittest

from jobwatch.apply import runner
from jobwatch.apply import sitesearch as ss
from tests.apply.test_sitesearch import BASE, HTML, IDS

try:
    import playwright  # noqa: F401
    HAVE_PW = True
except ImportError:
    HAVE_PW = False

ENABLED = bool(os.environ.get("JOBWATCH_BROWSER")) and HAVE_PW

CARDS = {
    "glassdoor": {"1000000031676": ("Engineer, Software", "Globex", "Bengaluru", "20d"),
                  "1000000079190": ("Software Engineer 3", "Acme Corp", "Bengaluru", "26d"),
                  "1000000229651": ("Senior Software Engineer", "Globex", "Bengaluru", "30d+")},
    "instahyre": {"345489": ("Staff Software Engineer", "Globex", "Bangalore", ""),
                  "361327": ("Forward Deployed Software Engineer", "Initech", "Bangalore, Mumbai", ""),
                  "369246": ("Lead Software Engineer - P4", "Acme Corp", "Bangalore", "")},
    "wellfound": {"1419707": ("Senior Data Systems Engineer", "Initech", "New York", "5 days ago"),
                  "1467221": ("Senior Software Engineer, Backend", "Acme Corp", "In office • New York City", "1 week ago"),
                  "1498897": ("Software Engineer", "Initech", "Onsite or remote • Burlington+1", "5 days ago")},
    "cutshort": {"JAVUbbbb": ("Backend Engineer", "Initech", "Bengaluru (Bangalore), Pune", "Posted 25 Dec 2026"),
                 "LcXYdddd": ("Full Stack Developer", "Acme Corp", "Remote only", "Posted 20 Dec 2026"),
                 "NeZAffff": ("Frontend Engineer", "", "Bengaluru (Bangalore), Chennai", "Posted 12 Dec 2026")},
}


@unittest.skipUnless(ENABLED, "set JOBWATCH_BROWSER=1 and install playwright to run real-browser tests")
class RealBrowserSearchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from playwright.sync_api import sync_playwright
        cls._tmp = tempfile.TemporaryDirectory(prefix="jobwatch-sitesearch-")
        cls._pw = sync_playwright().start()
        cls.ctx = runner.launch_browser(cls._pw, True, cls._tmp.name)
        cls.requests = []
        cls.ctx.route("**/*", lambda route: (cls.requests.append(route.request.url), route.abort()))

    @classmethod
    def tearDownClass(cls):
        try:
            cls.ctx.close()
        finally:
            cls._pw.stop()
            cls._tmp.cleanup()

    def load(self, name: str, key: str):
        html = (HTML / name).read_text(encoding="utf-8")
        page = self.ctx.new_page()
        self.addCleanup(page.close)
        page.set_content(html.replace("<head>", '<head><base href="%s">' % BASE[key], 1), wait_until="domcontentloaded")
        return page

    def test_collect_each_result_page(self):
        for key, ids in IDS.items():
            with self.subTest(key=key):
                found = ss.collect(self.load("sitesearch_%s_search.html" % key, key), key)
                self.assertEqual([f.site_id for f in found], ids)
                got = {f.site_id: (f.title, f.company, f.location, f.posted) for f in found}
                for sid, want in CARDS[key].items():
                    self.assertEqual(got[sid], want)
                for f in found:
                    self.assertEqual(f.url, ss.job_page_url(key, f.site_id, f.url))
                    ss.found_to_job(f, key)
        self.assertEqual([u for u in self.requests if not u.startswith(("about:", "data:"))], [])

    def test_card_fields_read_the_json_ld(self):
        fields = ss.ADAPTERS["instahyre"].card_fields(self.load("sitesearch_instahyre_search.html", "instahyre"))
        self.assertEqual(sorted(fields), sorted(IDS["instahyre"]))
        fields = ss.ADAPTERS["cutshort"].card_fields(self.load("sitesearch_cutshort_search.html", "cutshort"))
        self.assertEqual(fields["MdYZeeee"]["title"], "Data Engineer")

    def test_blocked_pages(self):
        for key in ("linkedin", "naukri", "indeed", "glassdoor"):
            with self.subTest(key=key):
                page = self.load("sitesearch_%s_blocked.html" % key, key)
                self.assertEqual(ss.collect(page, key), [])
                heads = "\n".join(t.strip() for t in page.locator("h1, h2, [role=alert]").all_inner_texts())
                if key == "linkedin":
                    asked = ss.search_url("linkedin", "software engineer", "Bengaluru")
                    self.assertTrue(ss.ADAPTERS[key].challenge("https://www.linkedin.com/", page.title(), heads, requested=asked))
                else:
                    self.assertTrue(ss.ADAPTERS[key].challenge(BASE[key], page.title(), heads))

    def test_signed_out_selectors_and_more_button_exist_on_the_seen_pages(self):
        for key in IDS:
            page = self.load("sitesearch_%s_search.html" % key, key)
            for sel in ss.signed_in_markers(key)["signed_out"]:
                with self.subTest(key=key, sel=sel):
                    self.assertGreaterEqual(page.locator(sel).count(), 1)
        page = self.load("sitesearch_glassdoor_search.html", "glassdoor")
        self.assertEqual(page.locator(ss.ADAPTERS["glassdoor"].more_button).count(), 1)


if __name__ == "__main__":
    unittest.main()
