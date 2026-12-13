from __future__ import annotations

import ssl
import unittest

from jobwatch.discovery.careers import MAX_BOARDS, candidate_career_urls, find_careers_postings
from jobwatch.models import Company, Job
from jobwatch.sources._common import SourceError
from tests.discovery._util import no_network


def job(title, token="acmecorp", jid="1", source="greenhouse", company="Acme Corp"):
    return Job(source=source, company=company, token=token, id=jid, title=title, url=f"https://boards.greenhouse.io/{token}/jobs/{jid}")


def never_fetch(*a, **kw):
    raise AssertionError("fetch must not be called")


class CareerUrls(unittest.TestCase):
    def test_domain_guesses_then_board_guesses(self):
        urls = candidate_career_urls("Acme Corp", "https://www.acme.example/about")
        self.assertEqual(urls[:4], ["https://careers.acme.example", "https://acme.example/careers", "https://acme.example/jobs",
                                    "https://jobs.acme.example"])
        self.assertIn("https://job-boards.greenhouse.io/acmecorp", urls)
        self.assertIn("https://jobs.lever.co/acme", urls)
        self.assertIn("https://acmecorp.recruitee.com", urls)
        self.assertEqual(len(urls), len(set(urls)))

    def test_without_domain_only_board_guesses(self):
        urls = candidate_career_urls("Globex")
        self.assertEqual(urls[0], "https://job-boards.greenhouse.io/globex")
        self.assertFalse(any("careers." in u for u in urls))

    def test_off_limits(self):
        self.assertEqual(candidate_career_urls("Acme Corp", "linkedin.com"), [])
        self.assertEqual(candidate_career_urls("https://www.indeed.com/cmp/acme"), [])
        self.assertEqual(candidate_career_urls(""), [])


class FindPostings(unittest.TestCase):
    def test_boards_from_resolve_company_ranked_by_title(self):
        boards = {"acmecorp": [job("Senior Backend Engineer", jid="1"), job("Sr. Back-end Engineer", jid="2"),
                               job("Account Executive", jid="3"), job("Frontend Engineer", jid="4")]}
        seen = []

        def fetch_board(c):
            seen.append(c)
            return boards[c.token]

        with no_network() as req:
            out = find_careers_postings("Acme Corp", "Senior Backend Engineer", fetch=never_fetch,
                                        resolve_company=lambda n: [Company("Acme Corp", "greenhouse", "acmecorp")],
                                        fetch_board=fetch_board)
        self.assertFalse(req.called)
        self.assertEqual({j.id for j in out}, {"1", "2"})
        self.assertEqual(seen, [Company("Acme Corp", "greenhouse", "acmecorp")])

    def test_careers_page_links_are_followed_when_no_board_matches(self):
        page = ('<a href="https://www.linkedin.com/company/globex/jobs">LinkedIn</a>'
                '<a href="https://jobs.lever.co/globex/22222222-2222-4a2b-9c3d-bbbbbbbbbbbb">Platform Engineer</a>'
                '<a href="https://jobs.lever.co/globex">All jobs</a>')
        fetched, boards = [], []

        def fetch(url, timeout=None, retries=None):
            fetched.append((url, timeout, retries))
            return page

        def fetch_board(c):
            boards.append((c.ats, c.token, c.name))
            return [job("Platform Engineer", token="globex", jid="22222222", source="lever", company="Globex")]

        with no_network():
            out = find_careers_postings("Globex", "Platform Engineer", fetch=fetch, domain="globex.example",
                                        resolve_company=lambda n: [], fetch_board=fetch_board)
        self.assertEqual([j.id for j in out], ["22222222"])
        self.assertEqual(fetched, [("https://careers.globex.example", 8, 0)])
        self.assertEqual(boards, [("lever", "globex", "Globex")])

    def test_no_domain_no_page_fetch_and_no_match_is_empty(self):
        out = find_careers_postings("Globex", "Platform Engineer", fetch=never_fetch, resolve_company=lambda n: [],
                                    fetch_board=lambda c: [])
        self.assertEqual(out, [])

    def test_board_cap_and_failures_are_contained(self):
        calls = []

        def fetch_board(c):
            calls.append(c.token)
            if c.token == "b0":
                raise SourceError("board not readable, HTTP 500")
            return [job("Backend Engineer", token=c.token)]

        out = find_careers_postings("Acme Corp", "Backend Engineer", fetch=never_fetch,
                                    resolve_company=lambda n: [Company("Acme Corp", "greenhouse", f"b{i}") for i in range(6)],
                                    fetch_board=fetch_board)
        self.assertEqual(calls, [f"b{i}" for i in range(MAX_BOARDS)])
        self.assertEqual([j.token for j in out], ["b1", "b2"])

    def test_resolve_company_error_is_contained_but_certificate_errors_surface(self):
        def boom(n):
            raise RuntimeError("timeout")

        self.assertEqual(find_careers_postings("Acme Corp", "Backend Engineer", fetch=never_fetch, resolve_company=boom,
                                               fetch_board=lambda c: []), [])

        def bad_cert(n):
            raise ssl.SSLError("CERTIFICATE_VERIFY_FAILED")

        with self.assertRaises(SourceError):
            find_careers_postings("Acme Corp", "Backend Engineer", fetch=never_fetch, resolve_company=bad_cert,
                                  fetch_board=lambda c: [])

    def test_off_limits_inputs(self):
        for company, domain in (("https://www.linkedin.com/company/acme", None), ("Acme Corp", "glassdoor.com")):
            self.assertEqual(find_careers_postings(company, "Backend Engineer", fetch=never_fetch, domain=domain,
                                                   resolve_company=never_fetch, fetch_board=never_fetch), [])


if __name__ == "__main__":
    unittest.main()
