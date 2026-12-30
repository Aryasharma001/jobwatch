"""Search (/search, views/search.py, routes/search.py): link-outs only to each engine's own https host in a new tab with
rel="noopener noreferrer", grouped by engine, the time-window and job-board selector, the paste round trip into
engine.discover_text (CSRF, redirect + flash, the summary with dead links), escaping, and the preview scenarios."""
from __future__ import annotations

import re
import unittest
from html.parser import HTMLParser
from typing import Dict, List
from unittest import mock
from urllib.parse import parse_qs, quote, urlsplit

from jobwatch import engine
from jobwatch.discovery import boards
from jobwatch.models import Profile
from jobwatch.ext import pairing
from jobwatch.web.routes import search as routes
from jobwatch.web.ui.context import Ctx
from jobwatch.web.views import search as view

from tests.web.helpers import HOSTILE, WebBase
from tests.web.pages.test_welcome import assert_ledger_page, scenario_pages
from tests.web.ui.lint import assert_clean_page, assert_no_injection, hostile

ORIGIN = "chrome-extension://" + "abcdefghijklmnop" * 2


class Anchors(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.found: List[Dict[str, str]] = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self.found.append({k: v or "" for k, v in attrs})


def engine_anchors(html: str) -> List[Dict[str, str]]:
    """External links of the search-engine section only (the job-board panel above it has its own tests)."""
    return external_anchors(html.split('id="links"', 1)[1])


def external_anchors(html: str) -> List[Dict[str, str]]:
    p = Anchors()
    p.feed(html)
    return [a for a in p.found if a.get("href", "").startswith(("http://", "https://", "//"))]


class PostForms(HTMLParser):
    """Every POST form's action and whether a csrf field sits inside it."""

    def __init__(self) -> None:
        super().__init__()
        self.forms: List[Dict[str, object]] = []
        self.cur = None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "form":
            self.cur = {"action": a.get("action"), "method": (a.get("method") or "get").lower(), "csrf": False}
            self.forms.append(self.cur)
        elif tag == "input" and self.cur is not None and a.get("name") == "csrf" and a.get("value"):
            self.cur["csrf"] = True

    def handle_endtag(self, tag):
        if tag == "form":
            self.cur = None


def assert_post_forms_carry_csrf(test: unittest.TestCase, html: str) -> List[str]:
    p = PostForms()
    p.feed(html)
    posts = [f for f in p.forms if f["method"] == "post"]
    for f in posts:
        test.assertTrue(f["csrf"], f["action"])
    return [str(f["action"]) for f in posts]


def link(engine_key: str, url: str, ats: str = "greenhouse", window: str = "24h") -> dict:
    return {"label": "%s on %s, past %s" % (ats, engine_key, window), "engine": engine_key, "ats_key": ats, "window": window,
            "url": url}


class SearchScenarios(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pages = scenario_pages(["/search", "/search?window=4h&ats=lever&ats=ashby"])

    def test_every_scenario_renders_clean(self):
        for (sc, path), (status, headers, body) in self.pages.items():
            with self.subTest(scenario=sc, path=path):
                self.assertEqual(status, 200)
                self.assertEqual(headers.get("cache-control"), "no-store")
                assert_ledger_page(self, body, sc + path)
                self.assertIn('aria-current="page"', body.split('href="/matches"', 1)[1][:80])     # Search is under Matches

    def test_link_outs_only_on_engine_hosts_in_a_new_tab(self):
        for (sc, path), (_s, _h, body) in self.pages.items():
            engines = body.split('class="engines"', 1)[1].split('id="paste"', 1)[0]
            anchors = external_anchors(engines)
            self.assertTrue(anchors, sc)
            for a in anchors:
                with self.subTest(scenario=sc, href=a["href"][:60]):
                    parts = urlsplit(a["href"])
                    self.assertEqual(parts.scheme, "https")
                    self.assertIn(parts.hostname, set(view.ENGINE_HOSTS.values()))
                    self.assertEqual(a.get("target"), "_blank")
                    self.assertEqual(a.get("rel"), "noopener noreferrer")
                    self.assertIn("(opens a new tab)", a.get("aria-label", ""))

    def test_grouped_by_engine_in_order_and_the_copy_is_honest(self):
        body = self.pages[("full", "/search")][2]
        positions = [body.index('id="engine-%s"' % k) for k, _n in view.ENGINES]
        self.assertEqual(positions, sorted(positions))
        self.assertIn(view.YOUR_BROWSER.replace("'", "&#x27;"), body)
        self.assertIn("jobwatch confirms the exact posting time from the company&#x27;s own job board", body)

    def test_selector_reflects_the_query_and_coarse_engines_say_so(self):
        body = self.pages[("full", "/search?window=4h&ats=lever&ats=ashby")][2]
        self.assertRegex(body, r'<option value="4h" selected>Past 4 hours</option>')
        self.assertRegex(body, r'<input type="checkbox" name="ats" value="lever" checked>')
        self.assertRegex(body, r'<input type="checkbox" name="ats" value="greenhouse">')
        self.assertIn("Job boards: 2 of", body)
        self.assertIn("the closest Bing has to past 4 hours", body)
        hrefs = [a["href"] for a in engine_anchors(body)]
        self.assertTrue(all("lever" in h or "ashby" in h for h in hrefs), hrefs[:3])

    def test_full_preview_shows_the_last_paste_with_escaped_dead_links_and_the_extension_hint(self):
        body = self.pages[("full", "/search")][2]
        self.assertIn("Last pasted results", body)
        self.assertIn("Links that no longer work", body)
        self.assertIn("Northwind Labs &lt;script&gt;alert(1)&lt;/script&gt;", body)
        self.assertNotIn(HOSTILE, body)
        self.assertIn("own careers page", body)
        self.assertIn("No posting date", body)
        self.assertIn("Send this results page", body)
        self.assertEqual(assert_post_forms_carry_csrf(self, body.split('<main', 1)[1]), ["/search/paste"])

    def test_unpaired_scenarios_point_to_pairing_and_have_no_result_yet(self):
        for sc in ("empty", "fresh"):
            body = self.pages[(sc, "/search")][2]
            self.assertIn('href="/settings#extension"', body)
            self.assertNotIn("Last pasted results", body)


class SearchView(unittest.TestCase):
    def test_no_links_is_an_empty_state_and_missing_engine_a_notice(self):
        out = view.render(Ctx(token="t"), view.SearchVM())
        assert_clean_page(out)
        self.assertIn("No search links for these choices.", out)
        out = view.render(Ctx(token="t"), view.SearchVM(available=False))
        self.assertIn("Search links are not available in this install.", out)

    def test_hostile_values_are_escaped(self):
        bad = hostile("s")
        vm = view.SearchVM(window=bad, ats=(bad,), links=(view.SearchLink(bad, "google", bad, bad, "https://www.google.com/search?q=x"),),
                           result=view.PasteResult(bad, 1, 1, (view.DeadLink(bad, bad, bad),), 2, (bad,)))
        out = view.render(Ctx(token="t", flash=bad), vm)
        assert_clean_page(out)
        assert_no_injection(out)

    def test_repeated_board_links_get_distinct_names(self):
        links = (view.SearchLink("a", "bing", "lever", "24h", "https://www.bing.com/search?q=1"),
                 view.SearchLink("b", "bing", "lever", "24h", "https://www.bing.com/search?q=2"))
        out = view.render(Ctx(token="t"), view.SearchVM(window="24h", links=links))
        self.assertIn(">Lever<", out)
        self.assertIn(">Lever 2<", out)


class SearchRoutes(WebBase):
    def board_anchors(self, body: str) -> List[Dict[str, str]]:
        return external_anchors(body.split('id="boards"', 1)[1].split('id="links"', 1)[0])

    def test_board_panel_is_first_and_each_board_opens_in_a_new_tab(self):
        body = self.get("/search")[2]
        order = [body.index(m) for m in ('id="boards"', 'id="links"', 'id="paste"')]
        self.assertEqual(order, sorted(order))
        self.assertIn("Search other job boards", body)
        anchors = self.board_anchors(body)
        self.assertEqual(len(anchors), 7)
        for a in anchors:
            with self.subTest(href=a["href"][:50]):
                self.assertEqual((a.get("target"), a.get("rel")), ("_blank", "noopener noreferrer"))
                self.assertIn("(opens a new tab)", a["aria-label"])
                self.assertIn(urlsplit(a["href"]).hostname, boards.ALLOWED_HOSTS)
        self.assertNotIn("Open all", body)
        self.assertIn(boards.PRIVACY, body)
        assert_clean_page(body)

    def test_board_fields_start_from_the_profile(self):
        engine.save_profile(Profile(families=["ml", "backend"], locations=["Pune"], allow_remote=True, current_title="Staff Cook"))
        body = self.get("/search")[2]
        self.assertRegex(body, r'name="kw"[^>]*value="machine learning engineer"|value="machine learning engineer"[^>]*name="kw"')
        self.assertRegex(body, r'name="loc"[^>]*value="Pune"|value="Pune"[^>]*name="loc"')
        self.assertRegex(body, r'<option value="7d" selected>Past 7 days</option>')
        self.assertIn("keywords=machine%20learning%20engineer&amp;location=Pune&amp;f_TPR=r604800", body)
        engine.save_profile(Profile(families=[], locations=[], allow_remote=True, current_title="Staff Cook"))
        body = self.get("/search")[2]
        self.assertIn('value="Staff Cook"', body)
        self.assertRegex(body, r'<input type="checkbox" name="remote" value="1" checked id="boards-remote">')
        self.assertIn("keywords=Staff%20Cook%20remote&amp;location=Remote", body)

    def test_board_fields_are_remembered_in_the_query_string_only(self):
        body = self.get("/search?kw=data+engineer&loc=Chennai&remote=1&age=14d")[2]
        self.assertRegex(body, r'<option value="14d" selected>Past 14 days</option>')
        self.assertIn('value="data engineer"', body)
        self.assertIn("keywords=data%20engineer%20remote&amp;location=Chennai&amp;f_TPR=r2592000", body)
        self.assertIn("This site has no filter for the past 14 days; closest is the past 30 days.", body)
        self.assertNotIn("Set-Cookie", "".join(self.get("/search?kw=a")[1]))
        self.assertIn("sort=date", body)

    def test_empty_words_give_no_board_links_and_hostile_ones_stay_inside_their_value(self):
        body = self.get("/search?kw=&loc=Pune")[2]
        self.assertEqual(self.board_anchors(body), [])
        self.assertIn("Add some job words", body)
        evil = "a&b=1#x\"'<script>alert(1)</script>\n" + "z" * 5000
        body = self.get("/search?kw=%s&loc=%s&age=%s" % (quote(evil), quote(evil), quote(evil)))[2]
        self.assertNotIn("<script>alert", body)
        anchors = self.board_anchors(body)
        self.assertEqual(len(anchors), 7)
        for a in anchors:
            self.assertEqual(set(parse_qs(urlsplit(a["href"]).query)) - {"keywords", "location", "f_TPR", "q", "l", "fromage", "sort",
                                                                          "sc.keyword", "fromAge", "tbs", "jobAge"}, set())
        self.assertIn('value="Pune"', self.get("/search?kw=x&loc=Pune&age=nope")[2])
        self.assertIn('<option value="7d" selected>', self.get("/search?kw=x&age=nope")[2])

    def test_links_off_the_engine_host_are_dropped(self):
        raw = [link("google", "https://www.google.com/search?q=ok"), link("google", "https://evil.example.com/search?q=x"),
               link("bing", "http://www.bing.com/search?q=plain-http"), link("bing", "https://user@www.bing.com/search?q=x"),
               link("duckduckgo", "https://duckduckgo.com.evil.example/?q=x"), link("brave", "javascript:alert(1)"),
               link("nope", "https://www.google.com/search?q=wrong-engine"), link("brave", "https://search.brave.com/search?q=ok")]
        with mock.patch.object(engine, "discovery_links", return_value=raw) as fn:
            body = self.get("/search?window=48h&ats=lever&ats=bogus")[2]
        self.assertEqual(fn.call_args.kwargs["window"], "48h")
        self.assertEqual(fn.call_args.kwargs["ats"], ["lever"])
        hrefs = sorted(a["href"] for a in engine_anchors(body))
        self.assertEqual(hrefs, ["https://search.brave.com/search?q=ok", "https://www.google.com/search?q=ok"])
        self.assertNotIn("evil.example", body)
        self.assertNotIn("javascript:", body)

    def test_unknown_window_falls_back_and_no_boards_means_no_engine_call(self):
        with mock.patch.object(engine, "discovery_links", return_value=[]) as fn:
            body = self.get("/search?window=forever")[2]
            self.assertEqual(fn.call_args.kwargs["window"], "week")
            fn.reset_mock()
            body = self.get("/search?window=24h&ats=bogus")[2]
            fn.assert_not_called()
            body = self.get("/search?window=24h&pick=1")[2]
            fn.assert_not_called()
        self.assertIn("No search links for these choices.", body)
        self.assertEqual(self.get("/search?window=%3Cscript%3E")[0], 200)

    def test_engine_without_discovery_shows_a_notice(self):
        with mock.patch.object(engine, "discovery_links", None):
            body = self.get("/search")[2]
        self.assertIn("Search links are not available in this install.", body)
        assert_clean_page(body)

    def test_paste_needs_csrf_and_text(self):
        with mock.patch.object(engine, "discover_text") as fn:
            self.assertEqual(self.post("/search/paste", {"results": "x"}, token=False)[0], 403)
            s, h, _ = self.post("/search/paste", {"results": "   "})
            fn.assert_not_called()
        self.assertEqual((s, h["Location"]), (303, "/search#paste"))
        self.assertEqual(self.app._flash[1], "warn")
        self.assertEqual(self.get("/search/paste")[0], 404)

    def test_paste_round_trip_shows_the_summary_and_flashes(self):
        res = {"jobs": 4, "new": 2, "age_unknown": 1, "notes": ["one note"],
               "dead": [{"url": "https://example.com/gone/1", "company": HOSTILE, "title": "Backend Engineer"}]}
        with mock.patch.object(engine, "discover_text", return_value=res) as fn:
            s, h, _ = self.post("/search/paste", {"results": "Backend Engineer at Acme Corp https://example.com/gone/1"})
        self.assertEqual((s, h["Location"]), (303, "/search#paste-result"))
        self.assertEqual(fn.call_args.args[2], "Backend Engineer at Acme Corp https://example.com/gone/1")
        self.assertEqual(self.app._flash, ("Checked the pasted results: 4 jobs found, 2 new.", "ok"))
        body = self.get("/search")[2]
        assert_clean_page(body)
        assert_no_injection(body, expect_amp=False)
        self.assertNotIn(HOSTILE, body)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", body)
        self.assertIn("https://example.com/gone/1", body)
        self.assertNotIn('href="https://example.com/gone/1"', body)
        self.assertIn("one note", body)
        self.assertRegex(body, r'Jobs found</dt><dd class="tally__value"><a href="[^"]+" class="tally__link"><strong class="fig">4<')
        self.assertIn("job has no posting date", body)
        self.assertIn("Last pasted results", self.get("/search")[2])          # kept until the next paste

    def test_paste_with_nothing_found_and_failures(self):
        with mock.patch.object(engine, "discover_text", return_value={"jobs": 0, "new": 0, "dead": [], "notes": []}):
            self.post("/search/paste", {"results": "nothing here"})
        self.assertEqual(self.app._flash[1], "info")
        with mock.patch.object(engine, "discover_text", side_effect=RuntimeError("secret detail")):
            s, h, _ = self.post("/search/paste", {"results": "boom"})
        self.assertEqual((s, h["Location"]), (303, "/search#paste"))
        self.assertEqual(self.app._flash, ("Could not check those results (RuntimeError).", "warn"))
        with mock.patch.object(engine, "discover_text", None):
            self.post("/search/paste", {"results": "x"})
        self.assertIn("not available", self.app._flash[0])

    def test_real_engine_paste_counts_lists_and_numbers_alike(self):
        r = routes.paste_result({"jobs": [1, 2, 3], "new": 1, "age_unknown": ["k"], "dead": [{"url": "u"}, "junk"]}, when=0)
        self.assertEqual((r.found, r.new, r.age_unknown, len(r.dead)), (3, 1, 1, 1))

    def test_paired_extension_hint(self):
        self.assertIn('href="/settings#extension"', self.get("/search")[2])
        pairing.redeem(self.store, pairing.mint_code(self.store), ORIGIN)
        body = self.get("/search")[2]
        self.assertIn("Send this results page", body)
        self.assertTrue(re.search(r'href="/matches"[^>]*aria-current="page"', body))


if __name__ == "__main__":
    unittest.main()
