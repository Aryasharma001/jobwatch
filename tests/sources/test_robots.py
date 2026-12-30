"""robots.txt read per RFC 9309: the longest matching rule wins, Allow wins a tie, * and $ wildcards, percent-encoding normalised,
the jobwatch group before the * group, and what each robots.txt answer status means. The cases are the ones a probe of real
careers sites met (an API path closed while the careers path is open, an allow-only careers path, a file only for one bot)."""
from __future__ import annotations

import unittest
from unittest import mock

from jobwatch import net
from jobwatch.sources import careers_page as cp
from jobwatch.sources import robots


def ok(text: str, path: str) -> bool:
    return robots.allowed(robots.parse(text), path)


class LongestMatch(unittest.TestCase):
    def test_a_closed_api_path_next_to_an_open_careers_path(self):
        text = "User-agent: *\nAllow: /careers/\nDisallow: /api/\n"
        self.assertTrue(ok(text, "/careers/acme"))
        self.assertFalse(ok(text, "/api/internal/job_posts?accountName=acme"))
        self.assertTrue(ok(text, "/"))

    def test_disallow_everything_then_allow_only_the_careers_path(self):
        text = "User-agent: *\nDisallow: /\nAllow: /careers/\n"
        self.assertTrue(ok(text, "/careers/api/jobs/default/active"))
        self.assertTrue(ok(text, "/careers/jobdetails/20001"))
        self.assertFalse(ok(text, "/admin"))
        self.assertFalse(ok(text, "/"))

    def test_the_order_of_the_rules_does_not_matter(self):
        a = "User-agent: *\nDisallow: /\nAllow: /jobs\n"
        b = "User-agent: *\nAllow: /jobs\nDisallow: /\n"
        for text in (a, b):
            self.assertTrue(ok(text, "/jobs"))
            self.assertTrue(ok(text, "/jobs/TESTJOB0001/backend-engineer"))
            self.assertFalse(ok(text, "/hire/widgets/jobs.json"))

    def test_allow_wins_a_tie(self):
        self.assertTrue(ok("User-agent: *\nDisallow: /page\nAllow: /page\n", "/page"))
        self.assertTrue(ok("User-agent: *\nAllow: /page\nDisallow: /page\n", "/page"))

    def test_a_longer_disallow_beats_a_shorter_allow(self):
        text = "User-agent: *\nAllow: /careers\nDisallow: /careers/internal\n"
        self.assertFalse(ok(text, "/careers/internal/list"))
        self.assertTrue(ok(text, "/careers/open"))

    def test_an_empty_disallow_allows_everything_and_robots_txt_is_always_allowed(self):
        self.assertTrue(ok("User-agent: *\nDisallow:\n", "/anything"))
        self.assertTrue(ok("User-agent: *\nDisallow: /\n", "/robots.txt"))

    def test_no_groups_at_all_or_rules_before_any_user_agent_mean_no_rules(self):
        self.assertTrue(ok("", "/x"))
        self.assertTrue(ok("Disallow: /\n", "/x"))
        self.assertTrue(ok("<html><body>Sign in</body></html>", "/x"))


class Wildcards(unittest.TestCase):
    def test_star_matches_any_sequence(self):
        text = "User-agent: *\nDisallow: /*.php\nDisallow: /fish*\n"
        self.assertFalse(ok(text, "/index.php"))
        self.assertFalse(ok(text, "/folder/filename.php?parameters"))
        self.assertFalse(ok(text, "/fish.html"))
        self.assertFalse(ok(text, "/fishheads/catfish.php?parameters"))
        self.assertTrue(ok(text, "/Fish.asp"))
        self.assertTrue(ok(text, "/"))

    def test_dollar_anchors_the_end(self):
        text = "User-agent: *\nDisallow: /*.json$\n"
        self.assertFalse(ok(text, "/data/jobs.json"))
        self.assertTrue(ok(text, "/data/jobs.json?page=2"))
        self.assertTrue(ok(text, "/data/jobs.jsonp"))

    def test_a_wildcard_rule_and_a_plain_rule_compare_by_length(self):
        text = "User-agent: *\nAllow: /*.js\nDisallow: /\n"
        self.assertTrue(ok(text, "/static/app.js"))
        self.assertFalse(ok(text, "/careerpage/4d75"))

    def test_the_query_string_is_part_of_the_path(self):
        text = "User-agent: *\nDisallow: /search?q=\n"
        self.assertFalse(ok(text, "/search?q=backend"))
        self.assertTrue(ok(text, "/search"))


class PercentEncoding(unittest.TestCase):
    def test_non_ascii_rules_match_their_encoded_form(self):
        self.assertFalse(ok("User-agent: *\nDisallow: /foo/bar/ツ\n", "/foo/bar/%E3%83%84"))
        self.assertFalse(ok("User-agent: *\nDisallow: /foo/bar/%E3%83%84\n", "/foo/bar/ツ"))
        self.assertFalse(ok("User-agent: *\nDisallow: /foo/bar/%e3%83%84\n", "/foo/bar/%E3%83%84"))

    def test_encoded_unreserved_characters_are_decoded(self):
        self.assertFalse(ok("User-agent: *\nDisallow: /foo/bar/%62%61%7A\n", "/foo/bar/baz"))
        self.assertFalse(ok("User-agent: *\nDisallow: /~joe\n", "/%7Ejoe/index.html"))

    def test_an_encoded_reserved_character_stays_encoded(self):
        text = "User-agent: *\nDisallow: /a%2Fb\n"
        self.assertFalse(ok(text, "/a%2fb"))
        self.assertTrue(ok(text, "/a/b"))


class Groups(unittest.TestCase):
    def test_a_file_only_one_other_bot_may_read_keeps_jobwatch_away(self):
        text = "User-agent: PreviewBot\nAllow: /\n\nUser-agent: *\nDisallow: /\n"
        self.assertFalse(ok(text, "/v1/companies/acme/postings"))

    def test_the_jobwatch_group_wins_over_the_star_group(self):
        text = "User-agent: *\nDisallow: /\n\nUser-agent: jobwatch\nAllow: /\nDisallow: /private\n"
        self.assertTrue(ok(text, "/careers"))
        self.assertFalse(ok(text, "/private/x"))

    def test_the_product_token_matches_without_case_or_version(self):
        for line in ("JobWatch", "jobwatch/1.0", "JOBWATCH-personal"):
            with self.subTest(line=line):
                self.assertFalse(ok(f"User-agent: *\nAllow: /\n\nUser-agent: {line}\nDisallow: /\n", "/x"))

    def test_another_bot_whose_name_starts_like_jobwatch_is_not_jobwatch(self):
        self.assertTrue(ok("User-agent: jobwatchers\nDisallow: /\n", "/x"))

    def test_groups_for_the_same_agent_are_merged_and_shared_lines_count(self):
        text = ("User-agent: Googlebot\nUser-agent: *\nDisallow: /a\n\nUser-agent: Otherbot\nDisallow: /\n\n"
                "User-agent: *\nDisallow: /b\n")
        self.assertFalse(ok(text, "/a"))
        self.assertFalse(ok(text, "/b"))
        self.assertTrue(ok(text, "/c"))

    def test_comments_spacing_case_and_other_lines_are_tolerated(self):
        text = ("# robots\nSitemap: https://acme.example/sitemap.xml\nuser-agent : *   # everyone\nCrawl-delay: 5\n"
                "DISALLOW: /private  # keep out\n")
        self.assertFalse(ok(text, "/private/x"))
        self.assertTrue(ok(text, "/public"))


class Fetching(unittest.TestCase):
    def setUp(self):
        robots.clear()
        self.addCleanup(robots.clear)
        self.calls = []

    def answer(self, outcome):
        def fake(url, **kw):
            self.calls.append(url)
            if isinstance(outcome, BaseException):
                raise outcome
            return outcome
        return mock.patch.object(robots.net, "http_get", side_effect=fake)

    def test_rules_are_read_once_per_host_and_cached(self):
        with self.answer("User-agent: *\nDisallow: /api/\n"):
            self.assertTrue(robots.can_fetch("https://careers.acme.example/acme", now=100))
            self.assertFalse(robots.can_fetch("https://careers.acme.example/api/internal/x", now=101))
            self.assertTrue(robots.can_fetch("https://other.acme.example/careers", now=102))
        self.assertEqual(self.calls, ["https://careers.acme.example/robots.txt", "https://other.acme.example/robots.txt"])

    def test_a_missing_robots_txt_allows_everything(self):
        for status in (404, 410, 400):
            robots.clear()
            with self.subTest(status=status), self.answer(net.HttpError(status, "x")):
                self.assertTrue(robots.can_fetch("https://acme.example/jobs", now=1))

    def test_401_403_5xx_429_and_no_answer_keep_jobwatch_away(self):
        for outcome in (net.HttpError(401, "x"), net.HttpError(403, "x"), net.HttpError(503, "x"), net.HttpError(429, "x"),
                        OSError("connection refused")):
            robots.clear()
            with self.subTest(outcome=repr(outcome)), self.answer(outcome):
                self.assertFalse(robots.can_fetch("https://acme.example/jobs", now=1))

    def test_an_unreachable_robots_txt_is_asked_again_after_a_short_wait(self):
        with self.answer(net.HttpError(503, "x")):
            self.assertFalse(robots.can_fetch("https://acme.example/jobs", now=1))
            self.assertFalse(robots.can_fetch("https://acme.example/jobs", now=2))
        with self.answer("User-agent: *\nAllow: /\n"):
            self.assertTrue(robots.can_fetch("https://acme.example/jobs", now=2 + robots.RETRY_S))
        self.assertEqual(len(self.calls), 2)

    def test_an_answer_is_kept_for_the_ttl_then_read_again(self):
        with self.answer("User-agent: *\nDisallow: /\n"):
            self.assertFalse(robots.can_fetch("https://acme.example/jobs", now=1))
        with self.answer("User-agent: *\nAllow: /\n"):
            self.assertFalse(robots.can_fetch("https://acme.example/jobs", now=robots.TTL_S))
            self.assertTrue(robots.can_fetch("https://acme.example/jobs", now=2 + robots.TTL_S))

    def test_the_careers_page_reader_uses_the_same_rules(self):
        cp.clear_robots()
        with self.answer("User-agent: *\nDisallow: /\nAllow: /careers/\n"):
            self.assertTrue(cp.robots_allowed("https://acme.example/careers/jobdetails/1"))
            self.assertFalse(cp.robots_allowed("https://acme.example/admin"))


if __name__ == "__main__":
    unittest.main()
