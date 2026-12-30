"""The daily discovery lane (discovery/tenants.py), network faked: archived addresses -> board tokens, the archive's limits and
waits, Workable's search, one probe per new board with the harvest's place rules, the daily cap, the found tier, and the state
the status line reads."""
from __future__ import annotations

import os
import shutil
import tempfile
import time
import unittest
from unittest import mock
from urllib.parse import parse_qs, urlsplit

from jobwatch import net
from jobwatch.db import Store
from jobwatch.discovery import tenants as T
from jobwatch.models import Company, Job, Profile

from tests.discovery._util import no_network

NOW = time.mktime((2026, 12, 31, 10, 0, 0, 0, 0, -1))


def job(title, location, ats="keka", token="acme", url=""):
    return Job(source=ats, company="", token=token, id=title[:8], title=title, location=location,
               url=url or "https://example.com/1")


class Clock:
    def __init__(self, t=NOW):
        self.t, self.sleeps = t, []

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.sleeps.append(round(s, 3))
        self.t += s


class Archive:
    """Fake CDX answers by pattern key (the `url` parameter): a list of pages (each a list of lines) or an exception."""

    def __init__(self, clock, answers=None, search=None):
        self.clock, self.answers, self.search = clock, dict(answers or {}), dict(search or {})
        self.calls, self.at = [], []

    def __call__(self, url, timeout):
        q = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
        self.calls.append(q)
        self.at.append(self.clock())
        if url.startswith(T.WORKABLE_SEARCH):
            v = self.search.get((q.get("query"), q.get("location")), "")
            if isinstance(v, Exception):
                raise v
            return v
        v = self.answers.get(q["url"], [[]])
        if isinstance(v, Exception):
            raise v
        page = int(q.get("resumeKey", "0") or 0)
        step = v[page] if isinstance(v[page], Exception) else None
        if step is not None:
            v[page] = []          # the retry answers
            raise step
        lines = list(v[page])
        if page + 1 < len(v):
            lines += ["", str(page + 1)]
        return "\n".join(lines)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="jobwatch-test-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.store = Store(os.path.join(self.tmp, "jobs.db"))
        self.addCleanup(self.store.close)
        self.clock = Clock()
        self.boards = {}          # (ats, token) -> probe result
        self.probed = []
        robots = mock.patch.object(T.robots, "can_fetch", return_value=True)
        robots.start()
        self.addCleanup(robots.stop)
        self.registry = []

    def probe(self, ats, token):
        self.probed.append((ats, token))
        return self.boards.get((ats, token), ("none",))

    def run_lane(self, archive, profile=None, **kw):
        kw.setdefault("search", False)
        kw.setdefault("vendors", tuple(p.key for p in T.ARCHIVE))
        with no_network():
            return T.run(self.store, profile or Profile(), clock=self.clock, sleep=self.clock.sleep, get=archive,
                         probe=self.probe, owner=lambda ats, tok: None, registry=lambda: list(self.registry), gaps={}, **kw)

    def found(self):
        return {(c.ats, c.token): c.name for c in self.store.list_companies(enabled_only=False, tier=T.TIER)}


class TokensFromArchivedAddresses(unittest.TestCase):
    def test_each_vendor_address_gives_its_board_token(self):
        cases = [("https://Acme.keka.com/careers/jobdetails/12", "keka", "acme"),
                 ("https://www.keka.com/careers", "keka", None),
                 ("https://acme.zohorecruit.in/jobs/Careers/123", "zohorecruit", "acme.zohorecruit.in"),
                 ("https://globex.zohorecruit.com/jobs/Careers", "zohorecruit", "globex"),
                 ("https://acme.wd5.myworkdayjobs.com/en-US/External/job/Bengaluru-India/Engineer_R1", "workday",
                  "acme/wd5/External"),
                 ("https://acme.wd5.myworkdayjobs.com/External", "workday", None),
                 ("https://apply.workable.com/initech/j/ABC123/", "workable", "initech"),
                 ("https://apply.workable.com/j/ABC123", "workable", None),
                 ("https://boards.greenhouse.io/embed/job_board?for=globex", "greenhouse", "globex"),
                 ("https://job-boards.greenhouse.io/acme/jobs/1", "greenhouse", "acme"),
                 ("https://jobs.lever.co/initech/uuid/apply", "lever", "initech"),
                 ("https://careers.kula.ai/acme/12", "kula", "acme"),
                 ("https://acme.breezy.hr/p/1", "breezy", "acme"),
                 ("https://acmedemo.keka.com/careers", "keka", None),
                 ("https://jobs.lever.co/acme-sandbox/1", "lever", None)]
        for url, ats, want in cases:
            with self.subTest(url=url):
                self.assertEqual(T.token_of(url, ats), want)

    def test_archive_query_asks_only_for_captures_since_a_time(self):
        p = T.ARCHIVE[0]
        q = {k: v[0] for k, v in parse_qs(urlsplit(T.archive_url(p, NOW - 86400, resume="k1")).query).items()}
        self.assertEqual(q["url"], "keka.com")
        self.assertEqual(q["matchType"], "domain")
        self.assertEqual(q["from"], time.strftime("%Y%m%d%H%M%S", time.gmtime(NOW - 86400)))
        self.assertEqual((q["fl"], q["collapse"], q["limit"], q["resumeKey"]), ("original", "urlkey", str(T.ARCHIVE_LIMIT), "k1"))
        self.assertTrue(q["filter"].startswith("original:^https?://"))

    def test_workday_filter_names_india_and_the_persons_places(self):
        f = T._workday_filter(Profile(locations=["India", "New York", "Remote"]))
        self.assertIn("Bengaluru", f)
        self.assertIn("New[-_ ]?York", f)
        self.assertNotIn("Remote", f)


class ArchiveLookups(Base):
    def test_a_quiet_day_costs_one_request_per_pattern_and_reads_no_board(self):
        res = self.run_lane(Archive(self.clock))
        self.assertEqual(res.requests, len(T.ARCHIVE))
        self.assertEqual(self.probed, [])
        self.assertEqual(res.summary(), "Found 0 new companies' careers boards today")

    def test_requests_are_at_least_two_seconds_apart_and_pages_are_limited(self):
        pages = [["https://t%d.keka.com/careers" % i] for i in range(T.ARCHIVE_PAGES + 2)]
        a = Archive(self.clock, {"keka.com": pages})
        res = self.run_lane(a, vendors=("keka", "lever"))
        self.assertEqual(len(a.calls), T.ARCHIVE_PAGES + 1)
        self.assertTrue(all(b - x >= T.ARCHIVE_GAP_S for x, b in zip(a.at, a.at[1:])), a.at)
        self.assertEqual(res.sources["keka"]["tokens"], T.ARCHIVE_PAGES)
        self.assertTrue(res.sources["keka"]["last"].startswith("ok, more than"))

    def test_the_window_starts_at_the_last_run_with_an_overlap_and_a_failed_pattern_keeps_its_start(self):
        stamp = lambda t: time.strftime("%Y%m%d%H%M%S", time.gmtime(t))     # noqa: E731
        a = Archive(self.clock)
        self.run_lane(a, vendors=("keka", "lever"))
        self.assertEqual({c["url"]: c["from"] for c in a.calls}, {"keka.com": stamp(NOW - T.FIRST_WINDOW_S),
                                                                   "jobs.lever.co/": stamp(NOW - T.FIRST_WINDOW_S)})
        self.clock.t = NOW + 86400
        b = Archive(self.clock, {"jobs.lever.co/": net.HttpError(504, "x")})
        self.run_lane(b, vendors=("keka", "lever"))
        self.assertEqual({c["url"]: c["from"] for c in b.calls}, {"keka.com": stamp(NOW - T.LAG_S),
                                                                   "jobs.lever.co/": stamp(NOW - T.LAG_S)})
        self.clock.t = NOW + 2 * 86400
        c = Archive(self.clock)
        self.run_lane(c, vendors=("keka", "lever"))
        self.assertEqual({q["url"]: q["from"] for q in c.calls}, {"keka.com": stamp(NOW + 86400 - T.LAG_S),
                                                                   "jobs.lever.co/": stamp(NOW - T.LAG_S)},
                         "the failed day is asked for again")
        self.clock.t = NOW + 30 * 86400                  # a long gap: at most MAX_WINDOW_S back
        d = Archive(self.clock)
        self.run_lane(d, vendors=("keka",))
        self.assertEqual(d.calls[0]["from"], stamp(self.clock.t - T.MAX_WINDOW_S))

    def test_a_short_retry_after_is_waited_out_once_and_a_long_one_ends_the_archive_for_the_run(self):
        short = Archive(self.clock, {"keka.com": [net.HttpError(429, "x", retry_after=30, hold=30)]})
        res = self.run_lane(short, vendors=("keka", "lever"))
        self.assertGreaterEqual(short.at[1] - short.at[0], 30)
        self.assertEqual([c["url"] for c in short.calls], ["keka.com", "keka.com", "jobs.lever.co/"])
        self.assertEqual(res.sources["keka"]["last"], "ok")
        long_wait = Archive(self.clock, {"keka.com": [net.HttpError(503, "x", retry_after=30, hold=7200)]})
        res = self.run_lane(long_wait, vendors=("keka", "lever"))
        self.assertEqual([c["url"] for c in long_wait.calls], ["keka.com"], "nothing more is asked this run")
        self.assertEqual(res.sources["keka"]["last"], "HTTP 503")

    def test_an_overloaded_archive_without_a_retry_after_fails_only_that_pattern(self):
        a = Archive(self.clock, {"keka.com": net.HttpError(503, "x")})
        self.run_lane(a, vendors=("keka", "lever"))
        self.assertEqual([c["url"] for c in a.calls], ["keka.com", "jobs.lever.co/"])

    def test_robots_refusal_stops_the_archive(self):
        with mock.patch.object(T.robots, "can_fetch", return_value=False):
            a = Archive(self.clock)
            res = self.run_lane(a)
        self.assertEqual(a.calls, [])
        self.assertEqual(res.sources["keka"]["last"], "robots.txt keeps jobwatch away")


class NewBoards(Base):
    def lane(self, lines_by_pattern, **kw):
        return self.run_lane(Archive(self.clock, {k: [v] for k, v in lines_by_pattern.items()}), **kw)

    def test_a_board_with_an_engineering_role_in_india_is_added_once_as_found(self):
        self.boards[("keka", "acme")] = ("ok", [job("Backend Engineer", "Bengaluru, Karnataka, India")], None)
        self.boards[("keka", "globex")] = ("ok", [job("Backend Engineer", "Austin, TX")], None)
        self.boards[("keka", "initech")] = ("ok", [job("Accountant", "Pune, India")], None)
        res = self.lane({"keka.com": ["https://acme.keka.com/careers", "https://acme.keka.com/careers/jobdetails/2",
                                      "https://globex.keka.com/careers", "https://initech.keka.com/careers"]})
        self.assertEqual(self.found(), {("keka", "acme"): "Acme"})
        self.assertEqual(sorted(self.probed), [("keka", "acme"), ("keka", "globex"), ("keka", "initech")])
        self.assertEqual((res.added, res.summary()), (1, "Found 1 new company's careers board today"))
        self.assertEqual(res.sources["keka"], {"tokens": 3, "new": 3, "added": 1, "last": "ok"})
        self.probed.clear()
        self.clock.t += 86400
        self.lane({"keka.com": ["https://acme.keka.com/careers", "https://globex.keka.com/careers"]})
        self.assertEqual(self.probed, [], "a board read once is not read again, added or not")

    def test_the_persons_places_count_and_open_remote_only_on_greenhouse_lever_ashby(self):
        self.boards[("keka", "acme")] = ("ok", [job("Software Engineer", "Berlin, Germany")], None)
        self.boards[("keka", "globex")] = ("ok", [job("Software Engineer", "Remote")], None)
        self.boards[("lever", "initech")] = ("ok", [job("Software Engineer", "Remote - Worldwide", "lever", "initech")], None)
        self.lane({"keka.com": ["https://acme.keka.com/careers", "https://globex.keka.com/careers"],
                   "jobs.lever.co/": ["https://jobs.lever.co/initech/1"]}, profile=Profile(locations=["Berlin"]))
        self.assertEqual(set(self.found()), {("keka", "acme"), ("lever", "initech")})

    def test_known_boards_dream_and_not_this_company_are_never_added(self):
        self.registry = [Company("Acme Corp", "keka", "acme", tier="market")]
        self.store.add_dream(Company("Globex", "greenhouse", "globex-old"))
        self.store.suppress_company("Initech")
        for t in ("acme", "globex", "initech", "umbrella"):
            self.boards[("keka", t)] = ("ok", [job("Backend Engineer", "Pune, India")], None)
        self.lane({"keka.com": ["https://%s.keka.com/careers" % t for t in ("acme", "globex", "initech", "umbrella")]})
        self.assertNotIn(("keka", "acme"), self.probed, "a registry board is not read")
        self.assertEqual(self.found(), {("keka", "umbrella"): "Umbrella"})

    def test_placeholder_postings_and_sandbox_boards_prove_nothing(self):
        self.boards[("keka", "acme")] = ("ok", [job("Software Engineer - do not apply", "Pune, India"),
                                                job("Test job", "Pune, India")], None)
        self.boards[("keka", "globex")] = ("ok", [job("Test Engineer", "Pune, India")], None)
        self.lane({"keka.com": ["https://acme.keka.com/careers", "https://acmesandbox.keka.com/careers",
                                "https://globex.keka.com/careers"]})
        self.assertEqual(self.found(), {("keka", "globex"): "Globex"}, "a real Test Engineer role counts")
        self.assertEqual(self.probed, [("keka", "acme"), ("keka", "globex")])

    def test_at_most_100_new_boards_a_day_the_rest_wait_for_the_next_day(self):
        lines = ["https://firm%03d.keka.com/careers" % i for i in range(T.MAX_ADD + 5)]
        for i in range(T.MAX_ADD + 5):
            self.boards[("keka", "firm%03d" % i)] = ("ok", [job("Backend Engineer", "Chennai, India")], None)
        res = self.lane({"keka.com": lines})
        self.assertEqual((res.added, len(self.found()), res.pending), (T.MAX_ADD, T.MAX_ADD, 5))
        self.clock.t += 3600                         # the same day: no room
        self.probed.clear()
        res = self.lane({})
        self.assertEqual((res.added, self.probed), (0, []))
        self.assertEqual(T.status(self.store, self.clock.t)["today"], T.MAX_ADD)
        self.clock.t += 86400                        # the next day: the five waiting ones
        started = self.clock.t
        res = self.lane({})
        self.assertEqual((res.added, len(self.found())), (5, T.MAX_ADD + 5))
        st = T.status(self.store, self.clock.t)
        self.assertEqual((st["today"], st["total"], st["last_run"]), (5, T.MAX_ADD + 5, started))

    def test_vendors_take_turns_for_the_reads_of_one_run(self):
        res = self.lane({"keka.com": ["https://k%d.keka.com/careers" % i for i in range(5)],
                         "jobs.lever.co/": ["https://jobs.lever.co/l%d/1" % i for i in range(5)]}, max_probes=4)
        self.assertEqual([a for a, _t in self.probed], ["keka", "lever", "keka", "lever"])
        self.assertEqual(res.pending, 6)

    def test_a_vendor_answering_429_is_left_for_the_next_run(self):
        for i in range(3):
            self.boards[("keka", "k%d" % i)] = ("error", "HTTP 429", 60)
        res = self.lane({"keka.com": ["https://k%d.keka.com/careers" % i for i in range(3)]})
        self.assertEqual(self.probed, [("keka", "k0")])
        self.assertEqual(res.pending, 3)

    def test_a_stop_or_the_market_lanes_turn_ends_the_run_and_keeps_the_rest(self):
        turns = iter([True, False])
        res = self.lane({"keka.com": ["https://k%d.keka.com/careers" % i for i in range(3)]}, vendors=("keka",),
                        wait_turn=lambda: next(turns, False))
        self.assertTrue(res.stopped)
        self.assertEqual(self.probed, [])
        self.assertEqual(T.status(self.store, self.clock.t)["last_run"], NOW)

    def test_boards_found_before_a_stop_are_kept_for_the_next_run(self):
        turns = iter([True, False])               # the archive's second request meets a stop
        res = self.lane({"keka.com": ["https://k%d.keka.com/careers" % i for i in range(2)]}, vendors=("keka", "lever"),
                        wait_turn=lambda: next(turns, False))
        self.assertTrue(res.stopped)
        self.assertEqual(res.pending, 2, "keka's lookup finished, so its boards wait for the next run")
        self.clock.t += 86400
        self.boards[("keka", "k1")] = ("ok", [job("Backend Engineer", "Pune, India")], None)
        self.lane({}, vendors=("keka",))
        self.assertEqual(self.found(), {("keka", "k1"): "K1"})

    def test_robots_is_checked_before_a_reader_that_does_not_check_it(self):
        asked = []

        def refuse(url):
            asked.append(url)
            raise T.robots.SourceError("acme.breezy.hr: robots.txt asks jobwatch not to read /json")
        with mock.patch.object(T.robots, "require", side_effect=refuse), mock.patch.object(T.bp, "probe_jobs") as read:
            self.assertEqual(T.probe_board("breezy", "acme"), ("robots",))
        self.assertEqual(asked, ["https://acme.breezy.hr/json"])
        read.assert_not_called()


class WorkableSearch(Base):
    PAGE = ("# Workable Job Board — Search Results\n\n| Title | Company | Location | Workplace | Type | Link |\n"
            "|---|---|---|---|---|---|\n"
            "| Backend Engineer | Acme Corp | Bengaluru, India | on site | Full-time | [View](https://example.com/1) |\n"
            "| Accountant | Globex | Pune, India | on site | Full-time | [View](https://example.com/2) |\n"
            "| Data Engineer | Initech Labs | Hyderabad, India | hybrid | Full-time | [View](https://example.com/3) |\n")

    def test_names_from_the_search_are_kept_only_when_the_account_is_theirs(self):
        self.boards[("workable", "acmecorp")] = ("ok", [job("Backend Engineer", "Bengaluru, India", "workable")], "Acme Corp")
        self.boards[("workable", "initechlabs")] = ("ok", [job("Data Engineer", "Hyderabad, India", "workable")], "Umbrella Inc")
        a = Archive(self.clock, search={("software engineer", "India"): self.PAGE})
        res = self.run_lane(a, vendors=("workable",), search=True)
        self.assertEqual(self.found(), {("workable", "acmecorp"): "Acme Corp"})
        self.assertNotIn(("workable", "globex"), self.probed, "no engineering role: not looked up")
        self.assertEqual(res.sources[T.SEARCH_KEY]["added"], 1)
        day_range = {c.get("day_range") for c in a.calls if "query" in c}
        self.assertEqual(day_range, {"7"})
        self.assertEqual(sorted({(c["query"], c["location"]) for c in a.calls if "query" in c}),
                         [("developer", "India"), ("software engineer", "India")])

    def test_rows_are_read_from_the_markdown_table(self):
        self.assertEqual(T.search_rows(self.PAGE)[0], ("Backend Engineer", "Acme Corp", "Bengaluru, India"))
        self.assertEqual(len(T.search_rows(self.PAGE)), 3)
        self.assertTrue(T.owner_matches("Acme Corp", "ACME Corporation Pvt Ltd"))
        self.assertFalse(T.owner_matches("Initech Labs", "Umbrella Inc"))


if __name__ == "__main__":
    unittest.main()
