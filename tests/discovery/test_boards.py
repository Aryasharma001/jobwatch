from __future__ import annotations

import ast
import re
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from jobwatch.discovery import boards
from jobwatch.discovery.boards import ALLOWED_HOSTS, NOTE_NO_FILTER, NOTE_UNCONFIRMED, WINDOW_KEYS, BoardLink, board_links
from jobwatch.models import Profile

SOURCE = Path(boards.__file__)
BOARD_ORDER = ["linkedin", "indeed", "naukri", "glassdoor", "wellfound", "instahyre", "cutshort"]
HOSTILE = ["a&b=c&f_TPR=r1", "x#frag", "q\"uote'", "<script>alert(1)</script>", "line1\nline2\r\n\tend", "z" * 10000, "\x00\x07ctrl\x1b[0m",
           "100%26 =sure", "user@evil.example/../..", "C++ / .NET", "  spaced   out  ", "​zero‍width", "Sao Paulo ã 中文"]

# board -> window -> (applied window, query key, query value, extra note substrings). "" key: no filter in the URL.
U = (NOTE_UNCONFIRMED,)
HOURS = ("1h", "3h", "6h", "12h")
SPANS = {"1h": "hour", "3h": "3 hours", "6h": "6 hours", "12h": "12 hours"}


def by_day(key, values, unconfirmed=True):
    """A board that filters by whole days: an hours window is the past day, and says so."""
    rows = {w: ("24h", key, "1", ("no filter for the past %s; closest is the past day" % SPANS[w],) + (U if unconfirmed else ()))
            for w in HOURS}
    rows.update({w: (w, key, v, U if unconfirmed else ()) for w, v in values.items()})
    return rows


TABLE = {
    "linkedin": {"1h": ("1h", "f_TPR", "r3600", U), "3h": ("3h", "f_TPR", "r10800", U), "6h": ("6h", "f_TPR", "r21600", U),
                 "12h": ("12h", "f_TPR", "r43200", U), "24h": ("24h", "f_TPR", "r86400", ()),
                 "3d": ("3d", "f_TPR", "r259200", U), "7d": ("7d", "f_TPR", "r604800", ()),
                 "30d": ("30d", "f_TPR", "r2592000", ())},
    "indeed": dict(by_day("fromage", {"24h": "1", "3d": "3", "7d": "7"}),
                   **{"30d": ("", "", "", ("cannot filter by the past month", "sort by newest there"))}),
    "naukri": by_day("jobAge", {"24h": "1", "3d": "3", "7d": "7", "30d": "30"}),
    "glassdoor": by_day("fromAge", {"24h": "1", "3d": "3", "7d": "7", "30d": "30"}),
    "wellfound": {"1h": ("1h", "tbs", "qdr:h", ()), "3h": ("3h", "tbs", "qdr:h3", U), "6h": ("6h", "tbs", "qdr:h6", U),
                  "12h": ("12h", "tbs", "qdr:h12", U), "24h": ("24h", "tbs", "qdr:d", ()), "3d": ("3d", "tbs", "qdr:d3", U),
                  "7d": ("7d", "tbs", "qdr:w", ()), "30d": ("30d", "tbs", "qdr:m", ())},
    "instahyre": {w: ("", "", "", (NOTE_NO_FILTER,)) for w in WINDOW_KEYS},
    "cutshort": {w: ("", "", "", (NOTE_NO_FILTER,)) for w in WINDOW_KEYS},
}
GOOGLE_TBS = {"1h": "qdr:h", "3h": "qdr:h3", "6h": "qdr:h6", "12h": "qdr:h12", "24h": "qdr:d", "3d": "qdr:d3", "7d": "qdr:w",
              "30d": "qdr:m"}


def by_board(links):
    return {b.board: b for b in links}


def query(url: str):
    return parse_qs(urlsplit(url).query, keep_blank_values=True)


class Shape(unittest.TestCase):
    def test_every_link_is_plain_https_on_an_allowed_host(self):
        for w in WINDOW_KEYS:
            for remote in (False, True):
                for kw, loc in (("backend engineer", "Pune"), ("backend engineer", ""), *[(h, h) for h in HOSTILE]):
                    for b in board_links(kw, loc, remote, w):
                        with self.subTest(board=b.board, window=w, kw=kw[:20]):
                            p = urlsplit(b.url)
                            self.assertEqual(p.scheme, "https")
                            self.assertIn(p.hostname, ALLOWED_HOSTS)
                            self.assertIsNone(p.username)
                            self.assertIsNone(p.password)
                            self.assertIsNone(p.port)
                            self.assertEqual(p.fragment, "")
                            self.assertTrue(boards.is_board_url(b.url))
                            self.assertIsInstance(b, BoardLink)
                            self.assertTrue(b.label)

    def test_seven_boards_in_order_and_empty_words_give_none(self):
        self.assertEqual([b.board for b in board_links("backend engineer", "Pune")], BOARD_ORDER)
        for empty in ("", "   ", "\n\t", "\x00\x07", "​", None):
            self.assertEqual(board_links(empty, "Pune"), [])

    def test_unknown_window_means_seven_days(self):
        self.assertEqual(board_links("x", "", False, "forever"), board_links("x", "", False, "7d"))

    def test_links_are_the_expected_urls(self):
        got = by_board(board_links("backend engineer", "Pune", False, "7d"))
        self.assertEqual(got["linkedin"].url,
                         "https://www.linkedin.com/jobs/search/?keywords=backend%20engineer&location=Pune&f_TPR=r604800")
        self.assertEqual(got["indeed"].url, "https://in.indeed.com/jobs?q=backend%20engineer&l=Pune&fromage=7&sort=date")
        self.assertEqual(got["naukri"].url, "https://www.naukri.com/backend-engineer-jobs-in-pune?jobAge=7")
        self.assertEqual(got["glassdoor"].url, "https://www.glassdoor.com/Job/jobs.htm?sc.keyword=backend%20engineer&fromAge=7")
        self.assertEqual(got["wellfound"].url,
                         "https://www.google.com/search?q=site%3Awellfound.com%20backend%20engineer%20Pune&tbs=qdr%3Aw")
        self.assertEqual(got["instahyre"].url, "https://www.instahyre.com/search-jobs/")
        self.assertEqual(got["cutshort"].url, "https://www.cutshort.io/jobs")

    def test_naukri_without_a_place(self):
        got = by_board(board_links("Data  Engineer", "", False, "24h"))
        self.assertEqual(got["naukri"].url, "https://www.naukri.com/data-engineer-jobs?jobAge=1")
        self.assertNotIn("location", query(got["linkedin"].url))
        self.assertNotIn("l", query(got["indeed"].url))


class TimeMapping(unittest.TestCase):
    def test_the_windows_from_one_hour_to_a_month(self):
        self.assertEqual(WINDOW_KEYS, ("1h", "3h", "6h", "12h", "24h", "3d", "7d", "30d"))
        self.assertEqual([boards.window_label(w) for w in WINDOW_KEYS],
                         ["Past hour", "Past 3 hours", "Past 6 hours", "Past 12 hours", "Past day", "Past 3 days", "Past week",
                          "Past month"])
        self.assertEqual([boards.SECONDS[w] for w in WINDOW_KEYS], sorted(boards.SECONDS[w] for w in WINDOW_KEYS))
        self.assertEqual(boards.SECONDS["6h"], 6 * 3600)

    def test_every_board_and_window(self):
        for board, rows in TABLE.items():
            for w, (applied, key, value, notes) in rows.items():
                with self.subTest(board=board, window=w):
                    b = by_board(board_links("backend engineer", "", False, w))[board]
                    self.assertEqual(b.applied_window, applied)
                    q = query(b.url)
                    if key:
                        self.assertEqual(q.get(key), [value])
                    else:
                        for k in ("f_TPR", "fromage", "jobAge", "fromAge", "tbs"):
                            self.assertNotIn(k, q)
                        if board not in ("instahyre", "cutshort"):
                            self.assertEqual(q.get("sort"), ["date"])
                    for n in notes:
                        self.assertIn(n, b.note)
                    if not notes:
                        self.assertEqual(b.note.replace("Opens a Google search limited to Wellfound.", "").strip(), "")
                    if NOTE_UNCONFIRMED not in notes:
                        self.assertNotIn(NOTE_UNCONFIRMED, b.note)

    def test_a_missing_window_widens_to_the_nearest_larger_one_never_smaller(self):
        table = {"7d": ("a", True), "30d": ("b", True)}
        self.assertEqual(boards.resolve_window(table, "14d"), "30d")
        self.assertEqual(boards.resolve_window(table, "3d"), "7d")
        self.assertEqual(boards.resolve_window(table, "7d"), "7d")
        self.assertIsNone(boards.resolve_window({"3d": ("a", True)}, "30d"))
        self.assertEqual(boards.resolve_window({"7d": ("a", True), "15d": ("b", True), "30d": ("c", True)}, "14d"), "15d")
        self.assertEqual(boards.resolve_window({"24h": ("1", False), "3d": ("3", False)}, "1h"), "24h")

    def test_widened_links_say_so(self):
        for b in board_links("backend engineer", "", False, "6h"):
            if b.board in ("indeed", "naukri", "glassdoor"):
                self.assertIn("no filter for the past 6 hours; closest is the past day", b.note)
                self.assertEqual(b.applied_window, "24h")

    def test_remote_only(self):
        got = by_board(board_links("backend engineer", "", True, "7d"))
        self.assertEqual(query(got["linkedin"].url)["keywords"], ["backend engineer remote"])
        self.assertEqual(query(got["linkedin"].url)["location"], ["Remote"])
        self.assertEqual(query(got["indeed"].url)["q"], ["backend engineer remote"])
        self.assertTrue(got["naukri"].url.startswith("https://www.naukri.com/backend-engineer-remote-jobs?"))
        placed = by_board(board_links("backend engineer", "Pune", True, "7d"))
        self.assertEqual(query(placed["linkedin"].url)["location"], ["Pune"])
        self.assertEqual(query(by_board(board_links("backend engineer", "", False))["linkedin"].url).get("location"), None)


class Hostile(unittest.TestCase):
    KNOWN = {"linkedin": {"keywords", "location", "f_TPR"}, "indeed": {"q", "l", "fromage", "sort"}, "naukri": {"jobAge"},
             "glassdoor": {"sc.keyword", "fromAge"}, "wellfound": {"q", "tbs"}, "instahyre": set(), "cutshort": set()}

    def test_hostile_input_never_adds_or_breaks_parameters(self):
        for text in HOSTILE:
            for remote in (False, True):
                for w in WINDOW_KEYS:
                    shown = boards.clean(text)
                    words = boards.clean(shown + " remote") if remote else shown
                    if not words:
                        continue
                    for b in board_links(text, text, remote, w):
                        with self.subTest(board=b.board, text=text[:20], window=w, remote=remote):
                            q = query(b.url)
                            self.assertLessEqual(set(q), self.KNOWN[b.board])
                            self.assertTrue(all(len(v) == 1 for v in q.values()))
                            self.assertNotIn("\n", b.url)
                            self.assertNotIn(" ", b.url)
                            self.assertNotIn("<", b.url)
                            self.assertNotIn('"', b.url)
                            self.assertNotIn("'", b.url)
                            self.assertEqual(urlsplit(b.url).path.count("?"), 0)
                            if b.board == "linkedin":
                                self.assertEqual(q["keywords"], [words])
                                self.assertEqual(q["location"], [shown or "Remote"] if (shown or remote) else None)
                            if b.board == "indeed":
                                self.assertEqual(q["q"], [words])
                            if b.board == "glassdoor":
                                self.assertEqual(q["sc.keyword"], [words])
                            if b.board == "wellfound":
                                self.assertEqual(q["q"], [" ".join(x for x in ("site:wellfound.com", words, shown) if x)])
                            if b.board == "naukri":
                                self.assertRegex(urlsplit(b.url).path, r"^/[a-z0-9-]+$")

    def test_fields_are_capped_and_cleaned(self):
        self.assertEqual(len(boards.clean("z" * 10000)), 100)
        self.assertEqual(boards.clean("  a \n\t b\x00\x07 ​ c  "), "a b c")
        self.assertEqual(boards.clean(None), "")
        got = by_board(board_links("k" * 10000, "p" * 10000))
        self.assertEqual(query(got["linkedin"].url)["keywords"], ["k" * 100])
        self.assertEqual(query(got["linkedin"].url)["location"], ["p" * 100])
        self.assertLess(max(len(b.url) for b in board_links("k" * 10000, "p" * 10000)), 700)

    def test_naukri_slug_is_lowercase_alphanumerics_joined_by_hyphens(self):
        self.assertEqual(boards.slug("  Full-Stack / C++ Dev!! "), "full-stack-c-dev")
        got = by_board(board_links("!!! ???", "Pune"))
        self.assertNotIn("naukri", got)

    def test_urls_that_leave_the_allowlist_are_rejected(self):
        for url in ("http://www.linkedin.com/jobs", "https://evil.example/", "https://www.linkedin.com.evil.example/",
                    "https://user@www.linkedin.com/", "https://www.linkedin.com:8443/", "javascript:alert(1)", "//www.linkedin.com/", ""):
            self.assertFalse(boards.is_board_url(url), url)


class WebSearches(unittest.TestCase):
    """The Search the web panel's board searches: a Google search of the board's job pages, and the board's own search."""

    def links(self, *a):
        return {label: links for label, links in boards.web_links(*a)}

    def test_groups_queries_and_own_searches(self):
        got = self.links("backend engineer", "Pune", "6h")
        self.assertEqual(list(got), ["LinkedIn", "Naukri", "YC Work at a Startup"])
        self.assertEqual([b.board for b in got["LinkedIn"]], ["linkedin", "linkedin"])
        self.assertEqual([b.label for b in got["LinkedIn"]], ["Job pages on Google", "LinkedIn search"])
        self.assertEqual([b.label for b in got["Naukri"]], ["Job pages on Google", "Naukri search"])
        self.assertEqual([b.label for b in got["YC Work at a Startup"]], ["Job pages on Google"])
        qs = {label: query(links[0].url)["q"][0] for label, links in got.items()}
        self.assertEqual(qs, {"LinkedIn": 'site:linkedin.com/jobs/view "backend engineer" Pune',
                              "Naukri": 'site:naukri.com/job-listings "backend engineer" Pune',
                              "YC Work at a Startup": '(site:workatastartup.com/jobs OR site:ycombinator.com/companies) jobs '
                                                      '"backend engineer" Pune'})
        self.assertEqual(query(got["LinkedIn"][1].url)["f_TPR"], ["r21600"])
        self.assertEqual((query(got["Naukri"][1].url)["jobAge"], got["Naukri"][1].applied_window), (["1"], "24h"))
        self.assertIn("closest is the past day", got["Naukri"][1].note)

    def test_every_window_gives_the_exact_google_and_board_values(self):
        seconds = {"1h": 3600, "3h": 10800, "6h": 21600, "12h": 43200, "24h": 86400, "3d": 259200, "7d": 604800, "30d": 2592000}
        days = {"1h": "1", "3h": "1", "6h": "1", "12h": "1", "24h": "1", "3d": "3", "7d": "7", "30d": "30"}
        for w in WINDOW_KEYS:
            with self.subTest(window=w):
                got = self.links("backend engineer", "", w)
                for label, links in got.items():
                    self.assertEqual(query(links[0].url)["tbs"], [GOOGLE_TBS[w]], label)
                    self.assertEqual(links[0].applied_window, w)
                self.assertEqual(query(got["LinkedIn"][1].url)["f_TPR"], ["r%d" % seconds[w]])
                self.assertEqual(query(got["Naukri"][1].url)["jobAge"], [days[w]])

    def test_queries_stay_under_googles_word_limit_and_on_google(self):
        for words, place in (("backend engineer", "Pune"), (" ".join("w%d" % i for i in range(60)), "a b c d e f g h"),
                             *[(h, h) for h in HOSTILE]):
            for _label, links in boards.web_links(words, place, "24h"):
                for b in links:
                    self.assertTrue(boards.is_board_url(b.url), b.url)
                    if urlsplit(b.url).hostname == "www.google.com":
                        self.assertEqual(set(query(b.url)), {"q", "tbs"})
                        self.assertLessEqual(boards.google_words(query(b.url)["q"][0]), boards.GOOGLE_MAX_WORDS)

    def test_no_words_no_links_and_unknown_window_is_the_default(self):
        self.assertEqual(boards.web_links("", "Pune", "6h"), [])
        self.assertEqual(boards.web_links("x", "", "forever"), boards.web_links("x", "", boards.DEFAULT_WINDOW))

    def test_google_link(self):
        b = boards.google_link("careers", "Job systems", '"backend engineer" (site:jobs.lever.co OR site:keka.com)', "12h")
        self.assertEqual(b.url, "https://www.google.com/search?q=%22backend%20engineer%22%20%28site%3Ajobs.lever.co%20OR%20"
                                "site%3Akeka.com%29&tbs=qdr%3Ah12")
        self.assertEqual((b.board, b.label, b.applied_window, b.note), ("careers", "Job systems", "12h", NOTE_UNCONFIRMED))

    def test_phrase(self):
        self.assertEqual(boards.phrase("  backend   engineer "), '"backend engineer"')
        self.assertEqual(boards.phrase("SRE"), "SRE")
        self.assertEqual(boards.phrase('"data engineer" OR analyst'), '"data engineer" OR analyst')
        self.assertEqual(boards.phrase("a b c d e f", 4), '"a b c d"')
        self.assertEqual(boards.phrase("\x00"), "")


class Privacy(unittest.TestCase):
    def test_only_the_search_words_reach_the_links(self):
        p = Profile(families=["backend"], locations=["Pune"], allow_remote=False, exclude_words=["SENTINEL-EXCLUDE"],
                    past_employers=["SENTINEL-EMPLOYER Ltd"], current_title="SENTINEL-TITLE")
        d = boards.search_defaults(p)
        self.assertEqual(d, {"keywords": "backend engineer", "location": "Pune", "remote": False})
        blob = " ".join(b.url + b.label + b.note for b in board_links(d["keywords"], d["location"], d["remote"], "24h"))
        for s in ("SENTINEL", "sentinel", "Ltd"):
            self.assertNotIn(s, blob)
        self.assertIn("backend%20engineer", blob)

    def test_current_title_is_used_only_when_no_role_family_is_known(self):
        p = Profile(families=[], locations=[], allow_remote=True, past_employers=["SENTINEL-EMPLOYER"], exclude_words=["SENTINEL-X"],
                    current_title="SENTINEL-TITLE")
        d = boards.search_defaults(p)
        self.assertEqual(d, {"keywords": "SENTINEL-TITLE", "location": "", "remote": True})
        blob = " ".join(b.url for b in board_links(d["keywords"], d["location"], d["remote"], "7d"))
        self.assertIn("SENTINEL-TITLE", blob)
        for s in ("EMPLOYER", "SENTINEL-X"):
            self.assertNotIn(s, blob)

    def test_defaults_for_a_missing_or_bare_profile(self):
        self.assertEqual(boards.search_defaults(None), {"keywords": "", "location": "", "remote": False})
        self.assertEqual(boards.search_defaults(Profile(locations=["Remote", "Pune"]))["location"], "Pune")
        self.assertEqual(boards.search_defaults(Profile(families=["unknown"], current_title="Chef"))["keywords"], "Chef")
        self.assertTrue(boards.search_defaults(Profile(locations=["Remote"], allow_remote=True))["remote"])
        self.assertFalse(boards.search_defaults(Profile(locations=["Pune"], allow_remote=True))["remote"])

    def test_boards_module_reaches_for_no_network_or_project_code(self):
        tree = ast.parse(SOURCE.read_text())
        mods = set()
        for n in ast.walk(tree):
            if isinstance(n, ast.Import):
                mods.update(a.name for a in n.names)
            elif isinstance(n, ast.ImportFrom):
                self.assertEqual(n.level, 0)
                mods.add(n.module or "")
        self.assertEqual(mods, {"__future__", "re", "unicodedata", "dataclasses", "typing", "urllib.parse"})
        text = SOURCE.read_text()
        self.assertIsNone(re.search(r"\b(urlopen|urlretrieve|Request|http\.client|socket|requests|net\.)\b", text))


if __name__ == "__main__":
    unittest.main()
