"""sources/web_finds: a search result linking to one posting on a site jobwatch never reads -> a job built only from the
result's text. Pure: no request is possible (net's choke point is patched to fail)."""
from __future__ import annotations

import unittest
from unittest import mock

from jobwatch import net
from jobwatch.sources import web_finds as W

JOB_LINKS = {
    "https://www.linkedin.com/jobs/view/backend-engineer-at-acme-corp-4100000001": ("LinkedIn", "linkedin", "4100000001"),
    "https://in.linkedin.com/jobs/view/4100000001/?trk=x": ("LinkedIn", "linkedin", "4100000001"),
    "https://www.naukri.com/job-listings-backend-developer-globex-pune-3-to-5-years-101224000001":
        ("Naukri", "naukri", "101224000001"),
    "https://in.indeed.com/viewjob?jk=0a1b2c3d4e5f6a7b": ("Indeed", "indeed", "0a1b2c3d4e5f6a7b"),
    "https://www.glassdoor.co.in/job-listing/backend-engineer-acme-corp-JV_IC2940587.htm?jl=1009000000001":
        ("Glassdoor", "glassdoor", "1009000000001"),
    "https://www.instahyre.com/job-100001-backend-engineer-at-acme-corp-bangalore/": ("Instahyre", "instahyre", "100001"),
    "https://wellfound.com/jobs/100001-backend-engineer": ("Wellfound", "wellfound", "100001"),
    "https://angel.co/company/acme-corp/jobs/100002-platform-engineer": ("Wellfound", "wellfound", "100002"),
    "https://cutshort.io/job/Backend-Engineer-Bengaluru-Acme-Corp-AbCd1234": ("Cutshort", "cutshort", "AbCd1234"),
}
NOT_JOBS = [
    "https://www.linkedin.com/jobs/search/?keywords=backend%20engineer&location=Bengaluru",
    "https://www.linkedin.com/jobs/backend-engineer-jobs-bengaluru",
    "https://www.linkedin.com/in/test-user",
    "https://www.linkedin.com/company/acme-corp/jobs",
    "https://www.linkedin.com/posts/test-user_hiring-backend-activity-1",
    "https://lnkd.in/abcd",
    "https://www.naukri.com/backend-developer-jobs-in-pune",
    "https://www.indeed.com/q-backend-engineer-jobs.html",
    "https://in.indeed.com/jobs?q=backend&l=Pune&vjk=0a1b2c3d4e5f6a7b",
    "https://www.glassdoor.co.in/Job/bengaluru-backend-engineer-jobs-SRCH_IL.0,9_IC2940587.htm",
    "https://wellfound.com/role/l/backend-engineer/bengaluru",
    "https://cutshort.io/jobs/backend-jobs",
    "https://job-boards.greenhouse.io/acme/jobs/1",
    "https://careers.acme.example/jobs/123",
    "javascript:alert(1)",
    "",
]


def no_network():
    return mock.patch.object(net, "_request", side_effect=AssertionError("a request was made"))


class Links(unittest.TestCase):
    def test_one_posting_on_a_never_read_site(self):
        for url, ref in JOB_LINKS.items():
            self.assertEqual(W.job_ref(url), ref, url)

    def test_search_pages_profiles_and_other_links_are_not_jobs(self):
        for url in NOT_JOBS:
            self.assertIsNone(W.job_ref(url), url)
            self.assertIsNone(W.to_job(url, "Backend Engineer at Acme Corp"), url)


class Titles(unittest.TestCase):
    def test_result_titles_of_each_site(self):
        cases = {
            "Backend Engineer - Acme Corp - Bengaluru | LinkedIn": ("Backend Engineer", "Acme Corp", "Bengaluru"),
            "Backend Developer - Globex - 3 to 5 years - Pune - Naukri.com": ("Backend Developer", "Globex", "Pune"),
            "Acme Corp hiring Backend Engineer in Bengaluru, Karnataka, India | LinkedIn":
                ("Backend Engineer", "Acme Corp", "Bengaluru, Karnataka, India"),
            "Initech hiring Software Engineer in Test in Pune, Maharashtra, India | LinkedIn":
                ("Software Engineer in Test", "Initech", "Pune, Maharashtra, India"),
            "Acme Corp hiring Senior Backend Engineer in Bengaluru, Karnataka ...":
                ("Senior Backend Engineer", "Acme Corp", "Bengaluru, Karnataka"),
            "Backend Engineer job at Acme Corp in Bangalore - Instahyre": ("Backend Engineer", "Acme Corp", "Bangalore"),
            "Backend Engineer at Acme Corp \u2022 Remote | Wellfound": ("Backend Engineer", "Acme Corp", "Remote"),
            "Backend Engineer job in Bengaluru at Acme Corp | Glassdoor": ("Backend Engineer", "Acme Corp", "Bengaluru"),
            "Java Developer Job In Globex At Pune - Naukri.com": ("Java Developer", "Globex", "Pune"),
            "Backend Engineer - Acme Corp - Hyderabad, Telangana - Indeed.com":
                ("Backend Engineer", "Acme Corp", "Hyderabad, Telangana"),
            "SDE 2 - Globex - 2-4 Yrs - \u20b9 20-30 Lacs P.A. - Noida - Naukri.com": ("SDE 2", "Globex", "Noida"),
            "Backend Engineer - Pune | LinkedIn": ("Backend Engineer", "", "Pune"),
            "Backend Engineer | Acme Corp": ("Backend Engineer", "Acme Corp", ""),
            "Software Engineer - Backend - Acme Corp - Pune | LinkedIn": ("Software Engineer - Backend", "Acme Corp", "Pune"),
            "We're hiring a Backend Engineer at Acme Corp": ("Backend Engineer", "Acme Corp", ""),
            "Hiring: Backend Engineer - Globex": ("Backend Engineer", "Globex", ""),
        }
        for title, want in cases.items():
            self.assertEqual(W.parse_result(title), want, title)

    def test_the_place_comes_from_the_snippet_when_the_title_has_none(self):
        self.assertEqual(W.parse_result("Backend Engineer at Acme Corp | LinkedIn", "Bengaluru, Karnataka, India \u00b7 Acme "
                                        "Corp is building payment systems."), ("Backend Engineer", "Acme Corp",
                                                                               "Bengaluru, Karnataka, India"))
        self.assertEqual(W.parse_result("Backend Developer - Globex", "Location: Pune. 3 to 5 years.")[2], "Pune")
        self.assertEqual(W.parse_result("Backend Developer - Globex", "Great team, good pay, 2 offices.")[2], "")

    def test_titles_that_name_no_job(self):
        for title in ("Sign Up | LinkedIn", "LinkedIn", "Jobs - Naukri.com", "", "   ", "- | -", "12345"):
            self.assertEqual(W.parse_result(title), ("", "", ""), title)


class Jobs(unittest.TestCase):
    def test_a_job_built_only_from_the_text_shown(self):
        url = "https://in.linkedin.com/jobs/view/backend-engineer-at-acme-corp-4100000001#top"
        with no_network():
            j = W.to_job(url, "Acme Corp hiring Backend Engineer in Bengaluru, Karnataka, India | LinkedIn",
                         "Posted 2 days ago. Payment systems in Go.")
        self.assertEqual((j.source, j.token, j.id, j.title, j.company, j.location),
                         ("web", "linkedin", "4100000001", "Backend Engineer", "Acme Corp", "Bengaluru, Karnataka, India"))
        self.assertEqual((j.url, j.apply_url), (url[:-4], url[:-4]))
        self.assertIsNone(j.description)
        self.assertEqual((j.posted, j.salary, j.remote), ("", "", False))
        self.assertEqual(W.site_name(j), "LinkedIn")

    def test_the_same_posting_from_two_country_hosts_has_one_key(self):
        a = W.to_job("https://www.linkedin.com/jobs/view/4100000001", "Backend Engineer - Acme Corp - Pune | LinkedIn")
        b = W.to_job("https://in.linkedin.com/jobs/view/backend-engineer-4100000001", "Backend Engineer at Acme Corp")
        self.assertEqual(a.key, b.key)

    def test_remote_and_caps(self):
        j = W.to_job("https://wellfound.com/jobs/100001-x", "Backend Engineer at Acme Corp \u2022 Remote | Wellfound")
        self.assertTrue(j.remote)
        long = W.to_job("https://www.naukri.com/job-listings-x-101224000001", "Engineer " * 80 + "\x00\x07- Globex")
        self.assertLessEqual(len(long.title), W.MAX_TITLE)
        self.assertNotIn("\x00", long.title + long.company)

    def test_a_job_title_that_names_no_job_is_not_stored(self):
        self.assertIsNone(W.to_job("https://www.linkedin.com/jobs/view/4100000001", "Sign Up | LinkedIn"))


POSTING = """<html><head><script type="application/ld+json">{"@context": "https://schema.org", "@type": "JobPosting",
"title": "Backend Engineer", "datePosted": "2026-12-20", "description": "<p>Payments API in Go. 3+ years.</p>",
"hiringOrganization": {"@type": "Organization", "name": "Acme Corp"}, "jobLocation": {"address": {"addressLocality": "Pune",
"addressCountry": "India"}}}</script></head><body><h1>Backend Engineer</h1></body></html>"""


class PageLeads(unittest.TestCase):
    """A job page that is no ATS board (a YC company job page, a company's own job page): robots.txt, one read, its JSON-LD."""

    def setUp(self):
        import jobwatch.sources as S
        from jobwatch.sources import robots
        self.S, self.calls = S, []
        robots.clear()
        self.addCleanup(robots.clear)
        p = mock.patch.object(S, "market_companies", return_value=[])
        p.start()
        self.addCleanup(p.stop)

    def resolve(self, url, page, robots_txt="User-agent: *\nDisallow: /admin\n"):
        def http_get(u, **kw):
            self.calls.append(u)
            return robots_txt if u.endswith("/robots.txt") else page
        with mock.patch.object(net, "http_get", side_effect=http_get), \
                mock.patch.object(net, "get_json", side_effect=AssertionError("no JSON request expected")):
            return self.S.resolve_lead(url)

    def test_yc_and_company_job_pages_arrive_with_their_description(self):
        for url in ("https://www.ycombinator.com/companies/acme-corp/jobs/Ab12Cd3-backend-engineer",
                    "https://careers.acme.example/jobs/backend-engineer"):
            self.calls = []
            jobs = self.resolve(url, POSTING)
            host = url.split("/")[2]
            self.assertEqual(self.calls, [f"https://{host}/robots.txt", url])
            self.assertEqual([(j.source, j.title, j.company, j.location, j.url, j.apply_url) for j in jobs],
                             [("careers", "Backend Engineer", "Acme Corp", "Pune, India", url, url)])
            self.assertEqual(jobs[0].token, host.replace("www.", ""))
            self.assertIn("Payments API in Go", jobs[0].description)
            self.assertEqual(jobs[0].posted, "2026-12-20")

    def test_robots_txt_keeps_jobwatch_away(self):
        url = "https://www.ycombinator.com/companies/acme-corp/jobs/Ab12Cd3-backend-engineer"
        self.assertEqual(self.resolve(url, POSTING, robots_txt="User-agent: *\nDisallow: /companies/\n"), [])
        self.assertEqual(self.calls, ["https://www.ycombinator.com/robots.txt"])

    def test_a_page_without_a_posting_or_ats_link_is_no_job(self):
        self.assertEqual(self.resolve("https://careers.acme.example/jobs/1", "<html><h1>Jobs</h1></html>"), [])


if __name__ == "__main__":
    unittest.main()
