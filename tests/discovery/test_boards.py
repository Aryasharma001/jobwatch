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
TABLE = {
    "linkedin": {"24h": ("24h", "f_TPR", "r86400", ()), "3d": ("3d", "f_TPR", "r259200", (NOTE_UNCONFIRMED,)),
                 "7d": ("7d", "f_TPR", "r604800", ()),
                 "14d": ("30d", "f_TPR", "r2592000", ("no filter for the past 14 days; closest is the past 30 days",)),
                 "30d": ("30d", "f_TPR", "r2592000", ())},
    "indeed": {"24h": ("24h", "fromage", "1", (NOTE_UNCONFIRMED,)), "3d": ("3d", "fromage", "3", (NOTE_UNCONFIRMED,)),
               "7d": ("7d", "fromage", "7", (NOTE_UNCONFIRMED,)), "14d": ("14d", "fromage", "14", (NOTE_UNCONFIRMED,)),
               "30d": ("", "", "", ("cannot filter by the past 30 days", "sort by newest there"))},
    "naukri": {"24h": ("24h", "jobAge", "1", (NOTE_UNCONFIRMED,)), "3d": ("3d", "jobAge", "3", (NOTE_UNCONFIRMED,)),
               "7d": ("7d", "jobAge", "7", (NOTE_UNCONFIRMED,)),
               "14d": ("15d", "jobAge", "15", ("no filter for the past 14 days; closest is the past 15 days", NOTE_UNCONFIRMED)),
               "30d": ("30d", "jobAge", "30", (NOTE_UNCONFIRMED,))},
    "glassdoor": {"24h": ("24h", "fromAge", "1", (NOTE_UNCONFIRMED,)), "3d": ("3d", "fromAge", "3", (NOTE_UNCONFIRMED,)),
                  "7d": ("7d", "fromAge", "7", (NOTE_UNCONFIRMED,)), "14d": ("14d", "fromAge", "14", (NOTE_UNCONFIRMED,)),
                  "30d": ("30d", "fromAge", "30", (NOTE_UNCONFIRMED,))},
    "wellfound": {"24h": ("24h", "tbs", "qdr:d", ()), "3d": ("3d", "tbs", "qdr:h72", (NOTE_UNCONFIRMED,)),
                  "7d": ("7d", "tbs", "qdr:w", ()),
                  "14d": ("30d", "tbs", "qdr:m", ("no filter for the past 14 days; closest is the past 30 days",)),
                  "30d": ("30d", "tbs", "qdr:m", ())},
    "instahyre": {w: ("", "", "", (NOTE_NO_FILTER,)) for w in WINDOW_KEYS},
    "cutshort": {w: ("", "", "", (NOTE_NO_FILTER,)) for w in WINDOW_KEYS},
}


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

    def test_widened_links_say_so(self):
        for b in board_links("backend engineer", "", False, "14d"):
            if b.board in ("linkedin", "naukri", "wellfound"):
                self.assertIn("closest is the past", b.note)
                self.assertNotEqual(b.applied_window, "14d")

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
