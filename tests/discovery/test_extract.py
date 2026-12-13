from __future__ import annotations

import unittest

from jobwatch.discovery.extract import Candidate, Hit, canonical_url, extract, parse_pasted
from tests.discovery._util import load, no_network

LEVER_ID = "0f3c2a11-1111-4a2b-9c3d-aaaaaaaaaaaa"
ASHBY_ID = "11111111-aaaa-bbbb-cccc-000000000001"


class Canonical(unittest.TestCase):
    def test_tracking_fragment_slash_host_case(self):
        self.assertEqual(canonical_url("HTTPS://Job-Boards.Greenhouse.IO/acmecorp/jobs/123/?utm_source=x&gh_src=y&gclid=z#apply"),
                         "https://job-boards.greenhouse.io/acmecorp/jobs/123")
        self.assertEqual(canonical_url(f"https://jobs.lever.co/acme/{LEVER_ID}?lever-source=Google&lever-origin=applied"),
                         f"https://jobs.lever.co/acme/{LEVER_ID}")
        self.assertEqual(canonical_url("https://careers.acme.example/jobs?gh_jid=4012345&utm_campaign=a"),
                         "https://careers.acme.example/jobs?gh_jid=4012345")
        self.assertEqual(canonical_url("www.acme.example:443/careers/"), "https://www.acme.example/careers")
        self.assertEqual(canonical_url("https://acme.example:8443/x"), "https://acme.example:8443/x")

    def test_non_http_is_dropped(self):
        for u in ("mailto:test@example.com", "javascript:alert(1)", "ftp://acme.example/jobs", "", "   "):
            self.assertEqual(canonical_url(u), "", u)

    def test_malformed_ports_and_hosts_are_dropped_not_raised(self):
        for u in ("https://acme.example:99999/jobs/1", "https://acme.example:abc/x", "https://[::1/x", "acme.example:-1/jobs"):
            self.assertEqual(canonical_url(u), "", u)


class Extract(unittest.TestCase):
    def test_one_malformed_link_does_not_lose_the_batch(self):
        hits = [Hit("https://acme.example:99999/jobs/1", "Backend Engineer - Acme Corp"),
                Hit("https://boards.greenhouse.io/acmecorp/jobs/4012345", "Job Application for Backend Engineer at Acme Corp")]
        urls = [c.url for c in extract(hits)]
        self.assertIn("https://boards.greenhouse.io/acmecorp/jobs/4012345", urls)

    def test_supported_ats_links(self):
        hits = [
            Hit("https://boards.greenhouse.io/acmecorp/jobs/4012345", "Job Application for Senior Backend Engineer at Acme Corp"),
            Hit(f"https://jobs.lever.co/globex/{LEVER_ID}", "Globex - Platform Engineer"),
            Hit(f"https://jobs.ashbyhq.com/initech/{ASHBY_ID}", "Data Engineer @ Initech"),
            Hit("https://apply.workable.com/umbrella-labs/j/ABC123DEF/", "Backend Developer - Umbrella Labs"),
            Hit("https://jobs.smartrecruiters.com/AcmeCorp/744000012345678-senior-backend-engineer", ""),
            Hit("https://acme.recruitee.com/o/backend-engineer", "Backend Engineer"),
            Hit("https://acme.wd5.myworkdayjobs.com/en-US/External/job/Pune/Backend-Engineer_R123", ""),
            Hit("https://careers.acme.example/jobs/42", "Backend Engineer - Acme Corp | Careers"),
        ]
        with no_network() as req:
            cands = extract(hits)
        self.assertFalse(req.called)
        got = [(c.ats, c.token, c.job_id) for c in cands]
        self.assertEqual(got, [("greenhouse", "acmecorp", "4012345"), ("lever", "globex", LEVER_ID), ("ashby", "initech", ASHBY_ID),
                               ("workable", "umbrella-labs", "ABC123DEF"), ("smartrecruiters", "AcmeCorp", "744000012345678"),
                               ("recruitee", "acme", "backend-engineer"),
                               ("workday", "acme/wd5/External", "/job/Pune/Backend-Engineer_R123"), ("", "", "")])
        self.assertEqual((cands[0].title, cands[0].company), ("Senior Backend Engineer", "Acme Corp"))
        self.assertEqual((cands[1].title, cands[1].company), ("Platform Engineer", "Globex"))
        self.assertEqual((cands[2].title, cands[2].company), ("Data Engineer", "Initech"))
        self.assertEqual((cands[3].title, cands[3].company), ("Backend Developer", "Umbrella Labs"))
        self.assertEqual(cands[4].company, "AcmeCorp")
        self.assertEqual((cands[7].title, cands[7].company), ("Backend Engineer", "Acme Corp"))

    def test_dedupe_keeps_first_and_order(self):
        cands = extract([Hit("https://jobs.lever.co/globex/" + LEVER_ID + "?utm_source=a", "Globex - Platform Engineer"),
                         Hit("https://boards.greenhouse.io/acmecorp/jobs/1", "x"),
                         Hit("https://JOBS.lever.co/globex/" + LEVER_ID + "/#top", "dup")])
        self.assertEqual([c.url for c in cands], [f"https://jobs.lever.co/globex/{LEVER_ID}", "https://boards.greenhouse.io/acmecorp/jobs/1"])
        self.assertEqual(cands[0].title, "Platform Engineer")

    def test_off_limits_and_non_http_dropped(self):
        hits = [Hit("https://www.linkedin.com/jobs/view/4100000001/", "Backend Engineer at Acme Corp"),
                Hit("https://in.indeed.com/viewjob?jk=abc", "x"), Hit("https://wellfound.com/jobs/1-backend", "x"),
                Hit("https://angel.co/company/acme/jobs", "x"), Hit("mailto:test@example.com", "x"),
                Hit("https://boards.greenhouse.io/acmecorp/jobs/1", "see linkedin.com/jobs/view/1")]
        self.assertEqual(extract(hits), [])

    def test_url_less_leads_need_a_company(self):
        cands = extract([Hit("", "Backend Engineer at Globex"), Hit("", "Backend Engineer"), Hit("", "Backend Engineer at Globex")])
        self.assertEqual(cands, [Candidate("", "", "", "", "Globex", "Backend Engineer")])


class Pasted(unittest.TestCase):
    def test_search_result_copy(self):
        hits = parse_pasted(load("pasted_results.txt"))
        self.assertEqual([h.url for h in hits], [
            "https://job-boards.greenhouse.io/acmecorp/jobs/4012345",
            f"https://jobs.lever.co/globex/{LEVER_ID}?lever-source=google&utm_source=search",
            "https://job-boards.greenhouse.io/acmecorp/jobs/4012345/?gh_src=abc123&utm_medium=email#apply"])
        self.assertEqual(hits[0].title, "Senior Backend Engineer - Acme Corp")
        self.assertTrue(hits[0].snippet.startswith("Acme Corp is hiring"))
        self.assertEqual(hits[1].title, "Globex - Platform Engineer")
        self.assertTrue(hits[1].snippet.startswith("Join the Globex platform team"))

    def test_plain_url_block_and_inline_titles(self):
        text = ("https://jobs.lever.co/globex/" + LEVER_ID + "\n"
                "  boards.greenhouse.io/acmecorp/jobs/1, \n"
                "Backend Engineer - Initech https://jobs.ashbyhq.com/initech/" + ASHBY_ID + "\n"
                "[Data Engineer at Umbrella Labs](https://apply.workable.com/umbrella-labs/j/ABC123/)\n")
        hits = parse_pasted(text)
        self.assertEqual([h.url for h in hits], [f"https://jobs.lever.co/globex/{LEVER_ID}", "boards.greenhouse.io/acmecorp/jobs/1",
                                                 f"https://jobs.ashbyhq.com/initech/{ASHBY_ID}",
                                                 "https://apply.workable.com/umbrella-labs/j/ABC123/"])
        self.assertEqual(hits[2].title, "Backend Engineer - Initech")
        self.assertEqual(hits[3].title, "Data Engineer at Umbrella Labs")
        self.assertEqual(len(extract(hits)), 4)

    def test_title_company_lines_without_links(self):
        hits = parse_pasted("- Backend Engineer at Globex\n2. Data Engineer - Initech\nView all jobs\nunsubscribe\n")
        self.assertEqual(hits, [Hit("", "Backend Engineer at Globex"), Hit("", "Data Engineer - Initech")])
        self.assertEqual([(c.title, c.company) for c in extract(hits)], [("Backend Engineer", "Globex"), ("Data Engineer", "Initech")])

    def test_off_limits_lines_dropped(self):
        self.assertEqual(parse_pasted("https://www.linkedin.com/jobs/view/1\nhttps://cutshort.io/job/x"), [])
        self.assertEqual(parse_pasted("Backend Engineer at Globex https://www.naukri.com/job-listings-1"), [])
        self.assertEqual(parse_pasted(""), [])


if __name__ == "__main__":
    unittest.main()
