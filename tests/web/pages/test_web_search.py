"""The Jobs page's Posted filter in hours and days (posted=1h..30d, the old since=<days> addresses too) and the Search the web
panel: Google searches of careers pages, LinkedIn, Naukri and YC Work at a Startup plus the two boards' own searches, built
from your profile's words, opened by your own browser in a new tab. jobwatch itself opens none of them."""
from __future__ import annotations

import html
import re
import time
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock
from urllib.parse import parse_qs, urlsplit

from jobwatch import engine
from jobwatch.discovery import boards
from jobwatch.models import Profile

from tests.web.helpers import WebBase, mk_job
from tests.web.test_product_words import hits
from tests.web.ui.lint import assert_clean_page

UTC_TEXT = "%Y-%m-%dT%H:%M:%SZ"
SEND_LINE = "On a results page, click the jobwatch extension and press Send this page: the jobs are added to your list."
ROW_IDS = re.compile(r'data-href="/job/(\d+)"')


def qs(url: str) -> dict:
    return {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}


class Base(WebBase):
    def setUp(self):
        super().setUp()
        engine.save_profile(Profile(families=["backend"], locations=["Pune"]))

    def body(self, path: str) -> str:
        status, _h, body = self.get(path)
        self.assertEqual(status, 200, path)
        return body

    def ids(self, path: str) -> set:
        return {int(x) for x in ROW_IDS.findall(self.body(path))}

    def add(self, i: int, posted: str) -> int:
        j = mk_job(i, "Backend Engineer %d" % i)
        j.posted = posted
        return self.store.upsert_jobs([j], [self.match.score(j, Profile())])[0]


class PostedFilterTest(Base):
    def select(self, body: str) -> str:
        part = body[body.index('name="posted"'):]
        return part[:part.index("</select>")]

    def test_the_windows_from_an_hour_to_a_month(self):
        sel = self.select(self.body("/"))
        self.assertEqual(re.findall(r'<option value="([^"]*)"', sel), ["", "1h", "3h", "6h", "12h", "24h", "3d", "7d", "30d"])
        for text in ("Posted any time", "Posted in the past hour", "Posted in the past 3 hours", "Posted in the past 12 hours",
                     "Posted in the past day", "Posted in the past week", "Posted in the past month"):
            self.assertIn(text, sel)
        self.assertIn('value="3h" selected', self.select(self.body("/?posted=3h")))
        self.assertIn('value="" selected', self.select(self.body("/?posted=2h")), "an unknown window is any time")

    def test_hours_windows_filter_by_the_posting_time(self):
        now = datetime.now(timezone.utc)
        two, five, day = (self.add(i, (now - timedelta(hours=h)).strftime(UTC_TEXT)) for i, h in ((1, 2), (2, 5), (3, 30)))
        self.assertEqual(self.ids("/?posted=1h"), set())
        self.assertEqual(self.ids("/?posted=3h"), {two})
        self.assertEqual(self.ids("/?posted=6h"), {two, five})
        self.assertEqual(self.ids("/?posted=24h"), {two, five})
        self.assertEqual(self.ids("/?posted=3d"), {two, five, day})
        self.assertEqual(self.ids("/"), {two, five, day})

    def test_a_date_only_job_first_seen_on_its_day_is_in_an_hours_window(self):
        today = datetime.now(timezone.utc)
        fresh = self.add(1, today.strftime("%Y-%m-%d"))
        old = self.add(2, (today - timedelta(days=3)).strftime("%Y-%m-%d"))
        self.assertEqual(self.ids("/?posted=1h"), {fresh})
        self.assertEqual(self.ids("/?posted=7d"), {fresh, old})

    def test_old_since_addresses_still_work_and_new_links_use_posted(self):
        for days, key in (("1", "24h"), ("3", "3d"), ("7", "7d"), ("30", "30d")):
            body = self.body("/?since=" + days)
            self.assertIn('value="%s" selected' % key, self.select(body))
            self.assertIn("posted=%s" % key, body, "the sort links carry the window as posted=")
        calls = []
        real = self.store.list_jobs

        def list_jobs(**kw):
            calls.append(kw.get("since"))
            return real(**kw)
        with mock.patch.object(self.store, "list_jobs", list_jobs):
            self.body("/?since=7")
            self.body("/?posted=6h")
        week, six = (datetime.fromisoformat(c) for c in calls[:2])
        self.assertLess(abs((datetime.now() - timedelta(days=7) - week).total_seconds()), 60)
        self.assertLess(abs((datetime.now() - timedelta(hours=6) - six).total_seconds()), 60)


class WebSearchPanelTest(Base):
    def panel(self, path: str = "/") -> str:
        body = self.body(path)
        start = body.index('<details class="websearch"')
        return body[start:body.index("</details>", start)]

    def links(self, panel: str) -> list:
        return [(html.unescape(u), attrs, html.unescape(re.sub(r"<[^>]+>", "", text)))
                for u, attrs, text in re.findall(r'<a href="([^"]+)"([^>]*)>(.*?)</a>', panel)]

    def google(self, panel: str) -> list:
        return [qs(u) for u, _a, _t in self.links(panel) if urlsplit(u).hostname == "www.google.com"]

    def test_collapsed_by_default_with_your_profile_words(self):
        p = self.panel()
        self.assertTrue(p.startswith('<details class="websearch" id="web-search"><summary'), p[:80])
        summary = p[p.index("<summary"):p.index("</summary>")]
        self.assertIn("Search the web", summary)
        self.assertIn('name="web_words"', p)
        self.assertIn('value="backend engineer"', p)
        self.assertIn('value="Pune"', p)
        self.assertIn('<option value="24h" selected>Past day</option>', p)
        self.assertIn(SEND_LINE, p)
        self.assertEqual(hits(p), [])

    def test_every_link_opens_a_new_tab_and_every_site_is_there(self):
        p = self.panel()
        links = self.links(p)
        self.assertEqual(len(links), 3 + 2 + 2 + 1)
        for url, attrs, _text in links:
            self.assertIn('target="_blank"', attrs, url)
            self.assertRegex(attrs, r'rel="noopener[^"]*"')
            self.assertTrue(boards.is_board_url(url), url)
        for group in ("Careers pages", "LinkedIn", "Naukri", "YC Work at a Startup"):
            self.assertIn(">%s<" % group, p)
        self.assertEqual([t for _u, _a, t in links][:3], ["Job systems", "Indian job systems", "Company careers pages"])
        google = self.google(p)
        self.assertEqual(len(google), 6)
        for q in google:
            self.assertEqual(q["tbs"], "qdr:d")
            self.assertLessEqual(boards.google_words(q["q"]), boards.GOOGLE_MAX_WORDS, q["q"])
            self.assertIn('"backend engineer" Pune', q["q"])
        joined = " ".join(q["q"] for q in google)
        for part in ("site:keka.com", "site:zohorecruit.in", "site:kula.ai", "site:darwinbox.in", "site:turbohire.co",
                     "site:freshteam.com", "site:apply.workable.com", "site:careers.*", "site:*/careers/*",
                     "site:linkedin.com/jobs/view", "site:naukri.com/job-listings", "site:workatastartup.com/jobs",
                     "site:ycombinator.com/companies"):
            self.assertIn(part, joined)
        own = {urlsplit(u).hostname: qs(u) for u, _a, _t in self.links(p) if urlsplit(u).hostname != "www.google.com"}
        self.assertEqual(own["www.linkedin.com"]["f_TPR"], "r86400")
        self.assertEqual(urlsplit([u for u, _a, _t in self.links(p) if "naukri.com/" in u and "google" not in u][0]).path,
                         "/backend-engineer-jobs-in-pune")

    def test_words_place_and_window_from_the_form_open_the_panel(self):
        p = self.panel("/?web_words=data+engineer&web_place=Hyderabad&web_window=6h")
        self.assertTrue(p.startswith('<details class="websearch" id="web-search" open>'), p[:80])
        self.assertIn('<option value="6h" selected>', p)
        for q in self.google(p):
            self.assertEqual(q["tbs"], "qdr:h6")
            self.assertIn('"data engineer" Hyderabad', q["q"])
        links = {t: u for u, _a, t in self.links(p)}
        self.assertEqual(qs(links["LinkedIn search"])["f_TPR"], "r21600")
        naukri = [t for t in links if t.startswith("Naukri search")]
        self.assertEqual(naukri, ["Naukri search (past day)"], "Naukri filters by whole days")
        self.assertEqual(qs(links[naukri[0]])["jobAge"], "1")

    def test_every_window_gives_the_exact_time_filter(self):
        tbs = {"1h": "qdr:h", "3h": "qdr:h3", "6h": "qdr:h6", "12h": "qdr:h12", "24h": "qdr:d", "3d": "qdr:d3", "7d": "qdr:w",
               "30d": "qdr:m"}
        tpr = {"1h": "r3600", "3h": "r10800", "6h": "r21600", "12h": "r43200", "24h": "r86400", "3d": "r259200", "7d": "r604800",
               "30d": "r2592000"}
        age = {"1h": "1", "3h": "1", "6h": "1", "12h": "1", "24h": "1", "3d": "3", "7d": "7", "30d": "30"}
        for w in boards.WINDOW_KEYS:
            with self.subTest(window=w):
                p = self.panel("/?web_window=" + w)
                self.assertEqual({q["tbs"] for q in self.google(p)}, {tbs[w]})
                own = {urlsplit(u).hostname: qs(u) for u, _a, _t in self.links(p) if urlsplit(u).hostname != "www.google.com"}
                self.assertEqual((own["www.linkedin.com"]["f_TPR"], own["www.naukri.com"]["jobAge"]), (tpr[w], age[w]))

    def test_the_posted_filter_is_the_default_window_and_the_form_keeps_the_filters(self):
        p = self.panel("/?posted=3h&family=backend&hide_applied=0")
        self.assertEqual({q["tbs"] for q in self.google(p)}, {"qdr:h3"})
        form = p[p.index("<form"):p.index("</form>")]
        self.assertIn('action="/#web-search"', form)
        self.assertIn('method="get"', form)
        for name, value in (("family", "backend"), ("posted", "3h"), ("hide_applied", "0")):
            self.assertIn('<input type="hidden" name="%s" value="%s">' % (name, value), form)
        self.assertNotIn(" open>", p[:p.index("<summary")], "a Posted filter alone does not open the panel")

    def test_without_role_words_it_says_what_to_type(self):
        engine.save_profile(Profile(families=[], locations=[], allow_remote=False))
        p = self.panel()
        self.assertEqual(self.links(p), [])
        self.assertIn("Type the role words you look for, then press Update links.", p)

    def test_the_page_stays_clean(self):
        assert_clean_page(self.body("/?web_words=backend&web_window=12h"))


class PanelViewTest(unittest.TestCase):           # the pure view, no server
    def test_hostile_words_are_escaped_and_every_class_is_styled(self):
        from jobwatch.web.ui.context import Ctx
        from jobwatch.web.views import jobs as jv
        from tests.web.pages.pagekit import unstyled_classes
        from tests.web.ui.lint import assert_no_injection, hostile
        h = hostile
        link = boards.BoardLink("linkedin", h("label"), "https://www.linkedin.com/jobs/search/?keywords=x", "24h", h("note"))
        web = jv.WebSearch(words=h("words"), place=h("place"), window="6h", groups=((h("group"), (link,)),), open=True)
        out = str(jv.render(Ctx(token="t", path="/"), jv.DashVM(filters=jv.Filters(q=h("q")), jobs=(), total=0, fit_total=0,
                                                                found_total=0, now=time.time(), web=web)))
        assert_clean_page(out)
        assert_no_injection(out)
        self.assertEqual(unstyled_classes(out), [])
        self.assertIn("(past day)", out, "a link that filters wider than the window says so")


if __name__ == "__main__":
    unittest.main()
