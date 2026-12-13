"""Lead resolver tests: URL parsing, slug variants, 404-vs-200 probing, fuzzy title match, off-limits guard, parse_leads. No network:
every HTTP call is mocked, and the guard tests patch net's single request choke point so any request would fail the test."""
from __future__ import annotations

import unittest
from unittest import mock

from tests.sources._util import load
import jobwatch.sources as S
from jobwatch import net
from jobwatch.models import Company, Job
from jobwatch.sources import leads
from jobwatch.sources._common import off_limits_site

LEVER_ID = "0f3c2a11-1111-4a2b-9c3d-aaaaaaaaaaaa"
ASHBY_ID = "11111111-aaaa-bbbb-cccc-000000000001"
OFF_LIMITS_URLS = [
    "https://www.linkedin.com/jobs/view/4100000001/",
    "linkedin.com/jobs/view/4100000001",
    "https://lnkd.in/abcd",
    "https://in.indeed.com/viewjob?jk=abc123",
    "https://www.indeed.com/q-software-engineer-jobs.html",
    "https://www.naukri.com/job-listings-software-engineer-acme-corp-bengaluru-3-to-5-years-101224000001",
    "https://www.glassdoor.co.in/job-listing/software-engineer-acme-corp-JV_IC2940587.htm",
    "https://www.instahyre.com/job-100001-software-engineer-at-acme-corp-bangalore/",
    "https://wellfound.com/jobs/100001-backend-engineer",
    "https://angel.co/company/acme-corp/jobs",
    "https://cutshort.io/job/Backend-Engineer-Bengaluru-Acme-Corp-abc",
]


def no_network():
    """Patch the one function every jobwatch request goes through; any call fails the test."""
    return mock.patch.object(net, "_request", side_effect=AssertionError("a request was made"))


class OffLimits(unittest.TestCase):
    def test_site_detection(self):
        for u in OFF_LIMITS_URLS:
            self.assertTrue(off_limits_site(u), u)
        self.assertEqual(off_limits_site("Apply here https://www.linkedin.com/jobs/view/1"), "LinkedIn")
        for ok in ("https://job-boards.greenhouse.io/acme/jobs/1", "Senior Engineer at Indeed", "Acme Corp", "https://acme.example/careers"):
            self.assertEqual(off_limits_site(ok), "", ok)

    def test_spellings_that_resolve_to_an_off_limits_host_are_caught(self):
        variants = ["https://www.linkedin。com/jobs", "https://www.linkedin．com/jobs", "https://www.linkedin｡com/jobs",
                    "https://ｗｗｗ．ｌｉｎｋｅｄｉｎ．ｃｏｍ/jobs",
                    "https://LINKEDIN.COM./x", "https://linked%69n.com/x", "https://www%2Elinkedin%2Ecom/x",
                    "https://linked­in.com/", "https://linked​in.com/", "https://in‍deed.com/viewjob",
                    "https://user:pw@www.linkedin.com:443/x", "https://glaßdoor.com/x", "https://ANGEL。co/x",
                    "https://wellfound️.com/jobs", "lnkd。in/abc"]
        for u in variants:
            host = u.split("//", 1)[-1].split("/", 1)[0].rsplit("@", 1)[-1].split(":", 1)[0]
            if "%" not in host:
                self.assertIn(host.encode("idna").lower().rstrip(b".").split(b".")[-2], (b"linkedin", b"lnkd", b"indeed", b"glassdoor",
                                                                                         b"angel", b"wellfound"), u)
            self.assertTrue(off_limits_site(u), u)
        from jobwatch.ext import queue
        self.assertEqual(queue.off_limits_url("https://www.linkedin。com/jobs/view/1"), "LinkedIn")
        self.assertEqual(queue.off_limits({"url": "https://acme.example/x", "apply_url": "https://linked%69n.com/x"}), "LinkedIn")
        for ok in ("https://café.example.com/jobs", "100% remote, Bengaluru", "https://acme.example/careers?q=a%20b",
                   "Senior Engineer at Indeed。", "https://job-boards.greenhouse.io/acme/jobs/1"):
            self.assertEqual(off_limits_site(ok), "", ok)

    def test_resolve_lead_never_requests_off_limits_sites(self):
        with no_network() as req:
            for u in OFF_LIMITS_URLS:
                self.assertEqual(S.resolve_lead(u), [], u)
                self.assertEqual(S.resolve_lead("Backend Engineer at Acme Corp " + u), [], u)
            self.assertFalse(req.called)

    def test_detect_and_resolve_company_never_request_off_limits_sites(self):
        with no_network() as req:
            for u in OFF_LIMITS_URLS:
                self.assertEqual(S.detect(u), [], u)
                self.assertEqual(S.resolve_company(u), [], u)
            self.assertFalse(req.called)

    def test_off_limits_link_inside_a_fetched_page_is_not_followed(self):
        page = '<a href="https://www.linkedin.com/jobs/view/4100000001/">See on LinkedIn</a>'
        urls = []

        def fake_get(url, **kw):
            urls.append(url)
            return page
        with mock.patch("jobwatch.net.http_get", side_effect=fake_get), \
                mock.patch("jobwatch.net.get_json", side_effect=AssertionError("no JSON request expected")):
            self.assertEqual(S.resolve_lead("https://careers.acme.example/jobs/123"), [])
        self.assertEqual(urls, ["https://careers.acme.example/jobs/123"])


class UrlParsing(unittest.TestCase):
    def test_parse_job_url(self):
        cases = {
            "https://job-boards.greenhouse.io/acme/jobs/1001": ("greenhouse", "acme", "1001"),
            "https://boards.greenhouse.io/acme/jobs/1001?gh_src=x": ("greenhouse", "acme", "1001"),
            "https://job-boards.eu.greenhouse.io/acme/jobs/1001": ("greenhouse", "acme", "1001"),
            "https://boards.greenhouse.io/embed/job_app?for=acme&token=1001": ("greenhouse", "acme", "1001"),
            "https://job-boards.greenhouse.io/acme": ("greenhouse", "acme", ""),
            f"https://jobs.lever.co/acme/{LEVER_ID}/apply": ("lever", "acme", LEVER_ID),
            f"https://jobs.eu.lever.co/acme/{LEVER_ID}": ("lever", "acme", LEVER_ID),
            "https://jobs.lever.co/acme": ("lever", "acme", ""),
            f"https://jobs.ashbyhq.com/acme/{ASHBY_ID}/application": ("ashby", "acme", ASHBY_ID),
            "https://apply.workable.com/acme/j/ABC123DEF4/": ("workable", "acme", "ABC123DEF4"),
            "https://apply.workable.com/j/ABC123DEF4": ("workable", "", "ABC123DEF4"),
            "https://acme.workable.com/j/ABC123DEF4": ("workable", "acme", "ABC123DEF4"),
            "https://acme.recruitee.com/o/backend-engineer": ("recruitee", "acme", "backend-engineer"),
            "https://jobs.smartrecruiters.com/Acme/7440001-backend-engineer": ("smartrecruiters", "Acme", "7440001"),
            "https://ats.rippling.com/acme/jobs/22222222-aaaa-bbbb-cccc-000000000002": ("rippling", "acme", "22222222-aaaa-bbbb-cccc-000000000002"),
            "https://acme.wd5.myworkdayjobs.com/en-US/External/job/Pune/SWE_R1": ("workday", "acme/wd5/External", "/job/Pune/SWE_R1"),
            "https://acme.wd5.myworkdayjobs.com/External": ("workday", "acme/wd5/External", ""),
            "https://acme.teamtailor.com/jobs/123-backend-engineer": ("teamtailor", "acme", "jobs/123-backend-engineer"),
            "jobs.lever.co/acme": ("lever", "acme", ""),
        }
        for url, expect in cases.items():
            self.assertEqual(leads.parse_job_url(url), expect, url)
        self.assertIsNone(leads.parse_job_url("https://careers.acme.example/jobs/123"))


class Names(unittest.TestCase):
    def test_slug_variants(self):
        v = leads.slug_variants("Acme Labs Pvt. Ltd.")
        self.assertEqual(v[:3], ["acmelabs", "acme", "acme-labs"])
        self.assertEqual(leads.slug_variants("Acme Corp")[:3], ["acme", "acmecorp", "acme-corp"])
        self.assertIn("acme_data", leads.slug_variants("Acme Data Inc"))
        self.assertEqual(leads.slug_variants("Smith & Jones")[0], "smithandjones")
        self.assertEqual(leads.slug_variants("O'Brien Tech")[:2], ["obrientech", "obrien"])
        self.assertEqual(leads.slug_variants("  "), [])

    def test_split_lead(self):
        cases = {
            "Senior Backend Engineer at Acme Corp": ("Senior Backend Engineer", "Acme Corp", ""),
            "Senior Backend Engineer @ Acme Corp (Pune)": ("Senior Backend Engineer", "Acme Corp", "Pune"),
            "Software Engineer at Acme Corp in Bengaluru": ("Software Engineer", "Acme Corp", "Bengaluru"),
            "Software Engineer at Acme Corp · Bengaluru, Karnataka, India": ("Software Engineer", "Acme Corp", "Bengaluru, Karnataka, India"),
            "Acme Corp - Software Engineer": ("Software Engineer", "Acme Corp", ""),
            "Software Engineer - Acme Corp": ("Software Engineer", "Acme Corp", ""),
            "Acme Corp | Backend Developer | Remote": ("Backend Developer", "Acme Corp", "Remote"),
            "Acme Corp: Data Engineer": ("Data Engineer", "Acme Corp", ""),
            "Acme Corp is hiring a Platform Engineer": ("Platform Engineer", "Acme Corp", ""),
            "Acme Corp": ("", "Acme Corp", ""),
            "Senior Backend Engineer": ("Senior Backend Engineer", "", ""),
        }
        for text, expect in cases.items():
            self.assertEqual(leads.split_lead(text), expect, text)

    def test_title_score(self):
        self.assertEqual(leads.title_score("Sr. Back-end Engineer", "Senior Backend Engineer"), 1.0)
        self.assertEqual(leads.title_score("SDE II", "Software Development Engineer 2"), 1.0)
        self.assertGreater(leads.title_score("Senior Backend Engineer", "Senior Software Engineer, Backend"),
                           leads.title_score("Senior Backend Engineer", "Senior Frontend Engineer"))
        self.assertLess(leads.title_score("Backend Engineer", "Recruiter"), 0.5)
        self.assertEqual(leads.title_score("", "Backend Engineer"), 0.0)

    def test_rank_prefers_title_then_location_then_newest(self):
        pool = [Job("lever", "Acme", "acme", "1", "Senior Frontend Engineer", "Pune", posted="2026-12-10"),
                Job("lever", "Acme", "acme", "2", "Senior Backend Engineer", "Hyderabad", posted="2026-12-01"),
                Job("lever", "Acme", "acme", "3", "Senior Backend Engineer", "Pune", posted="2026-11-01"),
                Job("lever", "Acme", "acme", "4", "Recruiter", "Pune"),
                Job("lever", "Acme", "acme", "5", "Senior Backend Engineer", "Hyderabad", posted="2026-12-05")]
        got = [j.id for j in leads.rank(pool, "Senior Backend Engineer", "Pune")]
        self.assertEqual(got[:3], ["3", "5", "2"])
        self.assertNotIn("4", got)
        self.assertEqual([j.id for j in leads.rank(pool, "", "")][0], "1")      # no title: engineering jobs, newest first
        self.assertLessEqual(len(leads.rank(pool * 3, "", "")), leads.MAX_RESULTS)

    def test_rank_compares_posting_times_not_raw_strings(self):
        pool = [Job("lever", "Acme", "acme", "1", "Backend Engineer", "Pune", posted="2026-12-10T23:00:00-08:00"),
                Job("lever", "Acme", "acme", "2", "Backend Engineer", "Pune", posted="2026-12-11T05:00:00+05:30"),
                Job("lever", "Acme", "acme", "3", "Backend Engineer", "Pune", posted="Wed, 09 Dec 2026 10:00:00 +0000")]
        self.assertEqual([j.id for j in leads.rank(pool, "", "")], ["1", "2", "3"])


def lever_board():
    return [{"id": LEVER_ID, "text": "Senior Software Engineer, Backend", "hostedUrl": f"https://jobs.lever.co/acme/{LEVER_ID}",
             "applyUrl": f"https://jobs.lever.co/acme/{LEVER_ID}/apply", "createdAt": 1796000000000,
             "categories": {"location": "Pune"}, "descriptionPlain": "3+ years."},
            {"id": "0f3c2a11-2222-4a2b-9c3d-bbbbbbbbbbbb", "text": "Account Executive",
             "hostedUrl": "https://jobs.lever.co/acme/0f3c2a11-2222-4a2b-9c3d-bbbbbbbbbbbb", "categories": {"location": "Pune"}}]


class Probing(unittest.TestCase):
    def setUp(self):
        self.calls, self.timeouts = [], []
        p = mock.patch.object(S, "market_companies", return_value=[])
        p.start()
        self.addCleanup(p.stop)

    def fake(self, boards):
        def get_json(url, **kw):
            self.calls.append(url)
            self.timeouts.append(kw.get("timeout"))
            for frag, data in boards.items():
                if frag in url:
                    return data
            raise net.HttpError(404, url)
        return mock.patch("jobwatch.net.get_json", side_effect=get_json)

    def test_title_and_company_finds_the_board_and_best_posting(self):
        with self.fake({"api.lever.co/v0/postings/acme?": lever_board()}):
            jobs = S.resolve_lead("Senior Backend Engineer at Acme Corp")
        self.assertEqual([j.id for j in jobs], [LEVER_ID])
        self.assertEqual(jobs[0].apply_url, f"https://jobs.lever.co/acme/{LEVER_ID}/apply")
        self.assertEqual(jobs[0].company, "Acme Corp")
        self.assertEqual(len(self.calls), len(leads.RESOLVE_ATS))     # first slug variant found it: no second wave
        self.assertTrue(all("acme" in u for u in self.calls))
        self.assertEqual(set(self.timeouts), {leads.TIMEOUT})

    def test_404_everywhere_is_empty_and_bounded(self):
        with self.fake({}):
            self.assertEqual(S.resolve_lead("Backend Engineer at Acme Labs Pvt Ltd"), [])
        self.assertLessEqual(len(self.calls), leads.MAX_PROBES)
        self.assertEqual(len(self.calls), 12)
        self.assertTrue(any("api.ashbyhq.com" in u for u in self.calls))
        self.assertTrue(any("apply.workable.com/api/v1/widget/accounts/" in u for u in self.calls))
        self.assertTrue(any(".recruitee.com/api/offers/" in u for u in self.calls))

    def test_200_board_without_a_matching_title_is_empty(self):
        with self.fake({"api.lever.co/v0/postings/acme?": lever_board()}):
            self.assertEqual(S.resolve_lead("Head of Finance at Acme Corp"), [])

    def test_bare_company_name_returns_engineering_postings(self):
        with self.fake({"widget/accounts/acme": load("workable_widget.json")}):
            jobs = S.resolve_lead("Acme Corp")
        self.assertEqual([(j.source, j.id) for j in jobs], [("workable", "ABC123DEF4")])
        self.assertEqual(jobs[0].url, "https://apply.workable.com/acme/j/ABC123DEF4/")
        self.assertIn("Pune", jobs[0].location)

    def test_bare_title_makes_no_request(self):
        with no_network() as req:
            self.assertEqual(S.resolve_lead("Senior Backend Engineer"), [])
            self.assertEqual(S.resolve_lead(""), [])
        self.assertFalse(req.called)

    def test_resolve_company_lists_every_board_of_the_first_hit(self):
        with self.fake({"boards/acme/jobs": load("greenhouse.json"), "acme.recruitee.com": load("recruitee.json")}):
            got = S.resolve_company("Acme Corp")
        self.assertEqual(sorted((c.ats, c.token, c.name) for c in got),
                         [("greenhouse", "acme", "Acme Corp"), ("recruitee", "acme", "Acme Corp")])

    def test_registry_answers_known_names_without_slug_probes(self):
        reg = [Company("Acme Corp", "greenhouse", "acme-careers", tier="market")]
        with mock.patch.object(S, "market_companies", return_value=reg), self.fake({"boards/acme-careers/jobs": load("greenhouse.json")}):
            got = S.resolve_company("ACME Corp, Inc.")
        self.assertEqual([(c.ats, c.token) for c in got], [("greenhouse", "acme-careers")])
        self.assertEqual(len(self.calls), 1)

    def test_certificate_failure_is_reported_not_hidden(self):
        with mock.patch("jobwatch.net.get_json", side_effect=RuntimeError("SSL certificate problem: unable to get local issuer")):
            with self.assertRaises(S.SourceError):
                S.resolve_lead("Backend Engineer at Acme Corp")


class UrlResolution(unittest.TestCase):
    def setUp(self):
        self.calls = []
        p = mock.patch.object(S, "market_companies", return_value=[])
        p.start()
        self.addCleanup(p.stop)

    def run_with(self, routes, text, page=""):
        def get_json(url, **kw):
            self.calls.append(url)
            for frag, data in routes.items():
                if frag in url:
                    if isinstance(data, Exception):
                        raise data
                    return data
            raise net.HttpError(404, url)

        def http_get(url, **kw):
            self.calls.append(url)
            return page
        with mock.patch("jobwatch.net.get_json", side_effect=get_json), mock.patch("jobwatch.net.http_get", side_effect=http_get):
            return S.resolve_lead(text)

    def test_greenhouse_job_link_uses_the_detail_endpoint(self):
        detail = dict(load("greenhouse.json")["jobs"][1], content="&lt;p&gt;5+ years of Go&lt;/p&gt;", company_name="Acme Corp")
        jobs = self.run_with({"boards-api.greenhouse.io/v1/boards/acme/jobs/1002": detail},
                             "https://job-boards.greenhouse.io/acme/jobs/1002?gh_src=abc")
        self.assertEqual(self.calls, ["https://boards-api.greenhouse.io/v1/boards/acme/jobs/1002"])
        self.assertEqual([(j.id, j.company, j.title) for j in jobs], [("1002", "Acme Corp", "Senior Backend Engineer")])
        self.assertEqual(jobs[0].apply_url, "https://job-boards.greenhouse.io/acme/jobs/1002")
        self.assertIn("5+ years", jobs[0].description)

    def test_lever_job_link(self):
        jobs = self.run_with({f"api.lever.co/v0/postings/acme/{LEVER_ID}": lever_board()[0]}, f"https://jobs.lever.co/acme/{LEVER_ID}/apply")
        self.assertEqual([j.id for j in jobs], [LEVER_ID])
        self.assertTrue(jobs[0].apply_url.endswith("/apply"))

    def test_closed_posting_is_empty(self):
        self.assertEqual(self.run_with({}, "https://job-boards.greenhouse.io/acme/jobs/999"), [])
        self.assertEqual(len(self.calls), 1)

    def test_ashby_job_link_filters_the_board(self):
        jobs = self.run_with({"posting-api/job-board/acme": load("ashby.json")}, f"https://jobs.ashbyhq.com/acme/{ASHBY_ID}/application")
        self.assertEqual([j.id for j in jobs], [ASHBY_ID])
        self.assertTrue(jobs[0].apply_url.endswith("/application"))

    def test_recruitee_job_link_matches_by_page_url(self):
        jobs = self.run_with({"acme.recruitee.com/api/offers": load("recruitee.json")}, "https://acme.recruitee.com/o/backend-engineer")
        self.assertEqual([j.id for j in jobs], ["2861327"])

    def test_workable_job_link_uses_the_detail_endpoint(self):
        detail = {"id": "5", "shortcode": "ABC123DEF4", "title": "Backend Engineer", "remote": True, "state": "published",
                  "isInternal": False, "published": "2026-12-01T00:00:00.000Z", "workplace": "remote",
                  "location": {"city": "Pune", "country": "India", "countryCode": "IN", "region": "Maharashtra"},
                  "locations": [{"city": "Pune", "country": "India", "countryCode": "IN", "region": "Maharashtra", "hidden": False}],
                  "description": "<p>4 years of Python</p>", "requirements": "", "benefits": ""}
        jobs = self.run_with({"apply.workable.com/api/v2/accounts/acme/jobs/ABC123DEF4": detail}, "https://apply.workable.com/acme/j/ABC123DEF4/")
        self.assertEqual([(j.source, j.id, j.url) for j in jobs], [("workable", "ABC123DEF4", "https://apply.workable.com/acme/j/ABC123DEF4/")])
        self.assertIn("4 years", jobs[0].description)

    def test_account_less_workable_link_makes_no_request(self):
        self.assertEqual(self.run_with({}, "https://apply.workable.com/j/ABC123DEF4"), [])
        self.assertEqual(self.calls, [])

    def test_workday_job_link(self):
        info = {"jobPostingInfo": {"title": "Software Engineer", "location": "India - Pune", "startDate": "2026-12-10",
                                   "jobDescription": "<p>3+ years</p>", "jobPostingId": "SWE_R1"}}
        jobs = self.run_with({"acme.wd5.myworkdayjobs.com/wday/cxs/acme/External/job/Pune/SWE_R1": info},
                             "https://acme.wd5.myworkdayjobs.com/en-US/External/job/Pune/SWE_R1")
        self.assertEqual([(j.id, j.token, j.posted) for j in jobs], [("SWE_R1", "acme/wd5/External", "2026-12-10")])
        self.assertEqual(jobs[0].url, "https://acme.wd5.myworkdayjobs.com/External/job/Pune/SWE_R1")

    def test_board_link_returns_its_engineering_postings(self):
        jobs = self.run_with({"boards/acme/jobs": load("greenhouse.json")}, "https://job-boards.greenhouse.io/acme")
        self.assertEqual(sorted(j.id for j in jobs), ["1001", "1002"])          # the recruiter posting is left out

    def test_company_careers_page_with_gh_jid(self):
        page = '<script src="https://boards.greenhouse.io/embed/job_board/js?for=acme"></script>'
        detail = dict(load("greenhouse.json")["jobs"][0], content="x")
        jobs = self.run_with({"boards/acme/jobs/1001": detail}, "https://www.acme.example/careers/job?gh_jid=1001", page)
        self.assertEqual([j.id for j in jobs], ["1001"])
        self.assertEqual(self.calls[0], "https://www.acme.example/careers/job?gh_jid=1001")

    def test_aggregator_page_linking_to_an_ats_posting(self):
        page = f'<a class="apply" href="https://jobs.lever.co/acme/{LEVER_ID}">Apply</a>'
        jobs = self.run_with({f"api.lever.co/v0/postings/acme/{LEVER_ID}": lever_board()[0]}, "https://remote-board.example/job/42", page)
        self.assertEqual([j.id for j in jobs], [LEVER_ID])


class ParseLeads(unittest.TestCase):
    def test_parse_leads(self):
        blob = """
        Jobs you may be interested in
        - Senior Backend Engineer at Acme Corp
        * Acme Corp - Software Engineer
        1. Data Engineer @ Initech (Pune)
        • https://jobs.lever.co/acme/%s/apply.
        Apply here: <https://job-boards.greenhouse.io/acme/jobs/1001>  and https://www.linkedin.com/jobs/view/4100000001/
        View job
        Easy Apply
        3 days ago
        42 applicants
        test@example.com
        From: Job Alerts <alerts@example.com>
        Unsubscribe from these emails
        Senior Backend Engineer at Acme Corp
        ---
        """ % LEVER_ID
        got = S.parse_leads(blob)
        self.assertEqual(got, ["Senior Backend Engineer at Acme Corp", "Acme Corp - Software Engineer", "Data Engineer @ Initech (Pune)",
                               f"https://jobs.lever.co/acme/{LEVER_ID}/apply", "https://job-boards.greenhouse.io/acme/jobs/1001",
                               "https://www.linkedin.com/jobs/view/4100000001/"])

    def test_cap_and_empty(self):
        self.assertEqual(S.parse_leads(""), [])
        self.assertEqual(S.parse_leads(None), [])
        many = "\n".join(f"Backend Engineer {i} at Acme Corp" for i in range(500))
        self.assertEqual(len(S.parse_leads(many)), leads.MAX_LEADS)

    def test_company_names_with_noise_words_survive(self):
        self.assertEqual(S.parse_leads("Help Desk Robotics - Backend Engineer\nToday Labs"),
                         ["Help Desk Robotics - Backend Engineer", "Today Labs"])


if __name__ == "__main__":
    unittest.main()
