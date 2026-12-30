"""Readers for boards common with Indian employers, and honest reading: Kula's public page, Oracle Recruiting Cloud's list,
a guessed slug that must name the company, the plain-page reader's precision (cases a probe of real careers pages met, with
fake names), the job list on another site, a Trakstar Hire list read like a plain page, robots-checked sources whose one
POST is Workday's read-only jobs search."""
from __future__ import annotations

import re
import unittest
from pathlib import Path
from unittest import mock

import jobwatch.sources as S
from jobwatch.models import Company, Job
from jobwatch.sources import ats_greenhouse, ats_kula, ats_oraclecloud, ats_workable, careers_page as cp, robots
from tests.sources._util import load

SOURCES_DIR = Path(S.__file__).parent


def allow_all(test):
    seen = []
    p = mock.patch.object(robots, "can_fetch", side_effect=lambda url, now=None: seen.append(url) or True)
    p.start()
    test.addCleanup(p.stop)
    return seen


class Kula(unittest.TestCase):
    def test_the_public_page_carries_every_listed_role(self):
        jobs = ats_kula.parse(load("kula_page.html"), "acme", "")
        self.assertEqual([(j.id, j.title) for j in jobs], [("11001", "SDE - III (Backend)"), ("11002", "Data Scientist - II")])
        a, b = jobs
        self.assertEqual((a.location, a.remote, a.posted), ("Bengaluru, Karnataka, India", False, "2026-10-28T08:00:34Z"))
        self.assertEqual(a.url, "https://careers.kula.ai/acme/11001")
        self.assertIn("payment services in Go", a.description)
        self.assertEqual(a.company, "Acme Corp")
        self.assertEqual((b.location, b.remote, b.description), ("Bengaluru, Karnataka, India (remote)", True, None))

    def test_fetch_reads_only_the_page_after_robots_txt(self):
        seen = allow_all(self)
        with mock.patch.object(ats_kula, "tget", return_value=load("kula_page.html")) as get:
            jobs = S.fetch_company(Company("Acme Corp", "kula", "acme"))
        self.assertEqual(len(jobs), 2)
        self.assertEqual(get.call_args_list, [mock.call("https://careers.kula.ai/acme")])
        self.assertEqual(seen, ["https://careers.kula.ai/acme"])
        code = (SOURCES_DIR / "ats_kula.py").read_text().split('"""', 2)[2]
        self.assertIsNone(re.search(r"kula\.ai/api|api\.kula\.ai", code))

    def test_links_name_the_account(self):
        self.assertEqual([(c.ats, c.token) for c in S.board_links('<a href="https://careers.kula.ai/acme/11001">x</a>')],
                         [("kula", "acme")])
        self.assertEqual(S.board_links("https://careers.kula.ai/api/internal/ats_job_posts?accountName=acme"), [])


class Oracle(unittest.TestCase):
    TOKEN = "acme.fa.ocs.oraclecloud.com/CX_1"

    def setUp(self):
        self.seen = allow_all(self)
        for p in (mock.patch.object(ats_oraclecloud, "PAUSE_S", 0), mock.patch.dict(ats_oraclecloud._numbers, clear=True)):
            p.start()
            self.addCleanup(p.stop)

    def test_the_public_list(self):
        jobs = ats_oraclecloud.parse(load("oraclecloud.json"), self.TOKEN, "Acme Corp")
        self.assertEqual([(j.id, j.title, j.location) for j in jobs], [
            ("7001", "Senior Software Engineer", "Pune, MH, India"),
            ("7002", "Staff Data Engineer", "Bengaluru, KA, India (remote)")])
        self.assertEqual(jobs[0].url, "https://acme.fa.ocs.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1/job/7001")
        self.assertEqual((jobs[0].posted, jobs[1].remote), ("2026-12-17", True))
        self.assertIn("Build services in Java", jobs[0].description)

    def test_pages_until_the_total_is_read(self):
        def page(n, total):
            return {"items": [{"TotalJobsCount": total, "requisitionList": [
                {"Id": str(n * 100 + i), "Title": f"Engineer {n}-{i}", "PrimaryLocation": "Pune, India"} for i in range(25)]}]}
        answers = [page(0, 60), page(1, 60), page(2, 60)]
        with mock.patch.object(ats_oraclecloud, "jget", side_effect=answers) as get:
            jobs = ats_oraclecloud.fetch(Company("Acme Corp", "oraclecloud", self.TOKEN))
        self.assertEqual(len(jobs), 75)
        urls = [c.args[0] for c in get.call_args_list]
        self.assertEqual([re.search(r"offset=(\d+)", u).group(1) for u in urls], ["0", "25", "50"])
        self.assertTrue(all("siteNumber=CX_1,limit=25" in u and u.startswith("https://acme.fa.ocs.oraclecloud.com/hcmRestApi/")
                            for u in urls))
        self.assertEqual(self.seen, urls)

    def test_a_site_linked_by_name_reads_its_number_from_its_page(self):
        page = '<link rel="manifest" href="/hcmUI/CandidateExperience/manifest?siteNumber=CX_7&size=16x16">'
        with mock.patch.object(ats_oraclecloud, "tget", return_value=page) as get, \
                mock.patch.object(ats_oraclecloud, "jget", return_value=load("oraclecloud.json")) as js:
            jobs = ats_oraclecloud.fetch(Company("Acme Corp", "oraclecloud", "acme.fa.ocs.oraclecloud.com/Jobs-at-Acme"))
            ats_oraclecloud.fetch(Company("Acme Corp", "oraclecloud", "acme.fa.ocs.oraclecloud.com/Jobs-at-Acme"))
        self.assertEqual(get.call_count, 1)                    # the number is remembered
        self.assertIn("siteNumber=CX_7,", js.call_args_list[0].args[0])
        self.assertTrue(jobs[0].url.endswith("/sites/Jobs-at-Acme/job/7001"))

    def test_candidate_experience_and_list_links_name_the_site(self):
        blob = ('<a href="https://acme.fa.ocs.oraclecloud.com/hcmUI/CandidateExperience/en/sites/Jobs-at-Acme/job/7001">x</a> '
                "https://globex.fa.em2.oraclecloud.com/hcmRestApi/resources/latest/recruitingCEJobRequisitions?onlyData=true"
                "&finder=findReqs;siteNumber=CX_2,limit=25")
        self.assertEqual([(c.ats, c.token) for c in S.board_links(blob)],
                         [("oraclecloud", "acme.fa.ocs.oraclecloud.com/Jobs-at-Acme"),
                          ("oraclecloud", "globex.fa.em2.oraclecloud.com/CX_2")])


def posting(title, desc="", company=""):
    return Job("lever", company, "acme", title.lower().replace(" ", "-"), title, "Pune", description=desc)


class WrongCompanyGuard(unittest.TestCase):
    def test_postings_of_another_company_do_not_vouch(self):
        jobs = [posting("Backend Engineer", "At Globex we build rockets."), posting("Designer", "Globex is hiring.")]
        self.assertFalse(S.names_company("lever", "acme", jobs, "Acme Corp"))
        self.assertTrue(S.names_company("lever", "acme", jobs + [posting("SRE", "Acme Corp runs payments.")], "Acme Corp"))

    def test_the_board_s_own_company_name_vouches_and_spacing_does_not_matter(self):
        self.assertTrue(S.names_company("smartrecruiters", "initech", [posting("Chef", company="Initechfoods")], "Initech Foods"))
        jobs = [posting("Analyst", company="Globex Pvt Ltd")]
        self.assertTrue(S.names_company("workable", "globex", jobs, "Globex Technologies"))

    def test_a_two_letter_name_proves_nothing_but_the_domain_does(self):
        jobs = [posting("Engineer", "Welcome to Ac. We build things.")]
        self.assertFalse(S.names_company("lever", "ac", jobs, "Ac"))
        self.assertTrue(S.names_company("lever", "ac", [posting("Engineer", "Apply at ac.example today.")], "Ac", "ac.example"))

    def test_placeholder_postings_prove_nothing(self):
        self.assertFalse(S.names_company("smartrecruiters", "acme", [posting("test", company="Acme")], "Acme"))

    def test_greenhouse_s_board_name_is_asked_only_when_the_postings_say_nothing(self):
        with mock.patch.object(ats_greenhouse, "jget", return_value={"name": "Acme Corp"}) as get:
            self.assertTrue(S.names_company("greenhouse", "acme", [posting("Engineer")], "Acme Corp"))
            self.assertTrue(S.names_company("greenhouse", "acme", [posting("Engineer", "Acme Corp")], "Acme Corp"))
        self.assertEqual(get.call_args_list, [mock.call("https://boards-api.greenhouse.io/v1/boards/acme")])

    def fetchers(self, boards):
        """Every slug-probed vendor answers 404 except the boards given as {(ats, token): [Job]}."""
        calls = []

        def make(ats):
            def fetch(c):
                calls.append((ats, c.token))
                if (ats, c.token) in boards:
                    return boards[(ats, c.token)]
                raise S.SourceError("404")
            return fetch
        for ats in S._SLUG_ATS:
            p = mock.patch.object(S.ATS[ats], "fetch", side_effect=make(ats))
            p.start()
            self.addCleanup(p.stop)
        for p in (mock.patch.object(S, "market_companies", return_value=[]),
                  mock.patch.object(ats_greenhouse, "owner", return_value="")):
            p.start()
            self.addCleanup(p.stop)
        return calls

    def test_a_guessed_name_slug_of_another_company_is_dropped(self):
        self.fetchers({("lever", "acme"): [posting("Performance Technician", "We serve Globex athletes.")]})
        self.assertEqual(S.detect_counts("Acme"), [])
        self.fetchers({("lever", "acme"): [posting("Backend Engineer", "Acme builds payments for India.")]})
        self.assertEqual([(c.ats, c.token, n) for c, n in S.detect_counts("Acme")], [("lever", "acme", 1)])

    def test_a_slug_guessed_from_the_host_needs_the_page_s_company_or_domain(self):
        page = '<html><head><meta property="og:site_name" content="Acme Money"></head><body>Careers</body></html>'
        with mock.patch("jobwatch.net.http_get", side_effect=OSError("no network in tests")):
            self.fetchers({("lever", "acme"): [posting("Corporate Counsel", "Welcome to Acme. We make pet collars.")]})
            self.assertEqual(S.detect_counts("https://acme.example/careers", page=page), [])
            self.fetchers({("lever", "acme"): [posting("Backend Engineer", "Apply on acme.example/careers.")]})
            self.assertEqual([(c.ats, c.token) for c, _n in S.detect_counts("https://acme.example/careers", page=page)],
                             [("lever", "acme")])

    def test_a_linked_board_needs_no_vouching_and_a_vendor_host_is_never_guessed(self):
        vouch = mock.Mock(return_value=5)
        with mock.patch("jobwatch.net.http_get", side_effect=OSError("no network in tests")):
            got = S.detect_counts("https://careers.kula.ai/acme", page="", probe=lambda ats, tok: 3, vouch=vouch)
            self.assertEqual([(c.ats, c.token, n) for c, n in got], [("kula", "acme", 3)])
            self.assertEqual(S.detect_counts("https://careers.kula.ai/acme", page="", probe=lambda ats, tok: 0, vouch=vouch), [])
        vouch.assert_not_called()


def links(html, base="https://www.acme.example/careers"):
    return [(r.url.replace("https://www.acme.example", ""), r.title) for r in cp.job_links(html, base)]


class PlainPagePrecision(unittest.TestCase):
    def test_department_section_and_policy_links_are_not_roles(self):
        html = ('<a href="/careers/job-openings/?department=Engineering">Engineering</a>'
                '<a href="/careers/job-openings/?department=Product">Product Management</a>'
                '<a href="/careers/job-openings/?department=Sales">Business Development &amp; Sales</a>'
                '<a href="/careers/why-join">Why Join?</a><a href="/careers/technology">Technology</a>'
                '<a href="/careers/policies">Read All Policies</a><a href="/careers/notice">Public notice from the team</a>'
                '<a href="/careers/teams/engineering">Explore Opportunities</a><a href="/careers/journey">Journey</a>'
                '<a href="/careers/for-developers">For Developers</a>'
                '<a href="/careers/store-opening">Store opening and readiness</a>')
        self.assertEqual(links(html), [])

    def test_news_course_blog_and_audio_pages_are_not_roles(self):
        html = ('<a href="/skills/jobs/state-agency-consultant-recruitment-2027">'
                'SKILLS State Agency Consultant Recruitment 2027: Eligibility, Salary &amp; VacanciesRead Full StoryDec 29, '
                '2026, 12:58 PM</a>'
                '<a href="/skills/jobs/state-agency-internship">State Agency Internship 2027: Eligibility, Application Process'
                'Read Full Story</a><a href="/jobs/state-govt-exams">State Govt Jobs Exams</a>'
                '<a href="/blog/chief-innovation-officer-job-description/">Chief Innovation Officer Job Description: Salary, Top '
                'Companies, and Future</a><a href="/free-courses/career-planning/">Free Career Planning Courses Online</a>'
                '<a href="/blog/data-engineer-career-path/">Data Engineer Career Path 2026: Skills, Roles, Salary &amp; '
                'Roadmap</a>'
                '<a href="/discover/genres/career">Career Crush</a><a href="/show/jobs-visits-india">Jobs Visits India</a>'
                '<a href="/resources/careers-summit">Context in Practice Summit · On demandWatch how teams build</a>'
                '<a href="/news/careers-week">Acme opens a new office for engineers</a>')
        self.assertEqual(links(html), [])

    def test_links_in_the_nav_header_or_footer_are_not_roles(self):
        html = ('<header><a href="/careers/jobs/101">Backend Engineer</a></header><nav><a href="/careers/jobs/102">Data '
                'Engineer</a></nav><footer><a href="/careers/jobs/103">Platform Engineer</a></footer>'
                '<main><a href="/careers/jobs/104">Site Reliability Engineer</a></main>')
        self.assertEqual(links(html), [("/careers/jobs/104", "Site Reliability Engineer")])

    def test_real_roles_are_kept(self):
        html = ('<a href="/careers/roles/elixir-ai-engineer">Elixir/Rust AI Fullstack Engineer Engineering · Mumbai · 10 '
                'positions →</a><a href="/careers/jobs/77">Posted 11 months ago Entrepreneur in Residence(EIR) - '
                'GTM Marketing - Bengaluru - Full time</a><a href="/careers/jobs/78">GTM recruiter</a>')
        self.assertEqual([t for _u, t in links(html)],
                         ["Elixir/Rust AI Fullstack Engineer Engineering · Mumbai · 10 positions →",
                          "Posted 11 months ago Entrepreneur in Residence(EIR) - GTM Marketing - "
                          "Bengaluru - Full time", "GTM recruiter"])

    def test_the_heading_inside_a_card_link_is_its_title(self):
        card = ('<div class="js-card"><a href="/jobs/{0}/"><div class="row"><h3 class="opening-name">{1}</h3>'
                '<div class="loc">Pune, Maharashtra, India</div><div>Apply by Feb. 28, 2027 Engineering Full-time Feb. 28, 2027 '
                'Hybrid Senior level role with travel</div></div></a></div>')
        html = card.format("fk0zcnq", "Account Executive - Seek (Acme Labs)") + card.format("fk0zfub", "Senior Software Engineer")
        self.assertEqual(links(html, "https://acme.hire.trakstar.com/"), [
            ("https://acme.hire.trakstar.com/jobs/fk0zcnq/", "Account Executive - Seek (Acme Labs)"),
            ("https://acme.hire.trakstar.com/jobs/fk0zfub/", "Senior Software Engineer")])

    def test_three_or_more_id_links_of_one_shape_are_roles_without_a_role_word(self):
        cards = "".join(f'<a href="/careers/jobs/{i}">{t}</a>' for i, t in ((5101, "Backend (Go)"), (5102, "Payments Platform"),
                                                                            (5103, "Data Infrastructure")))
        self.assertEqual(len(links(cards)), 3)
        two = '<a href="/careers/jobs/5101">Backend (Go)</a><a href="/careers/jobs/5102">Payments Platform</a>'
        self.assertEqual(links(two), [])


class ListElsewhere(unittest.TestCase):
    BASE = "https://www.acme.example/careers"

    def test_a_fund_page_a_news_story_and_a_powered_by_link_are_not_the_job_list(self):
        fund = "https://www.acmemoney.example/mutual-funds/scheme/acme-mid-cap-opportunities-direct-plan-growth/inf1"
        for href, text in ((fund,
                            "Acme Mid Cap Opportunities Fund"),
                           ("https://hospitality.news.example/news/hotels/globex-plans-38-new-hotel-openings/131307092",
                            "Globex plans 38 new hotel openings"),
                           ("https://boardvendor.example?utm_source=acme", "Job board by Board Vendor")):
            with self.subTest(href=href):
                self.assertEqual(cp.list_elsewhere(f'<a href="{href}">{text}</a>', self.BASE), "")

    def test_a_job_list_on_another_site_is_found(self):
        for href, text in (("https://acme.listvendor.example/careerpage/4d75", "Jobs"),
                           ("https://acme.hire.trakstar.com/", "See open jobs"),
                           ("https://jobs.globex.example/", "Careers at Globex"),
                           ("https://www.globex.example/careers", "Join us")):
            with self.subTest(href=href):
                self.assertEqual(cp.list_elsewhere(f'<a href="{href}">{text}</a>', self.BASE), href)


class TrakstarList(unittest.TestCase):
    def test_a_careers_page_that_links_its_trakstar_list_is_read_as_a_plain_page(self):
        home = cp.Scan("ok", [], kind="script_only", html='<a href="https://acme.hire.trakstar.com/">See open jobs</a>',
                       company="Acme Corp", url="https://www.acme.example/careers")
        roles = [cp.Role(url=f"https://acme.hire.trakstar.com/jobs/fk0zc{i}q/", title=f"Engineer {i}") for i in range(3)]
        listed = cp.Scan("ok", roles, etag='"v1"', kind="page", url="https://acme.hire.trakstar.com/")
        src = mock.Mock(spec=["detect_counts"])
        src.detect_counts.return_value = []
        with mock.patch.object(cp, "read", side_effect=lambda url, *a: home if "acme.example" in url else listed) as read, \
                mock.patch.object(cp, "robots_allowed", return_value=True):
            v = cp.verdict("https://www.acme.example/careers", src)
        self.assertEqual((v["kind"], v["roles"], v["url"], v["etag"]), ("page", 3, "https://acme.hire.trakstar.com/", '"v1"'))
        self.assertEqual(v["name"], "Acme Corp")
        self.assertEqual([c.args[0] for c in read.call_args_list],
                         ["https://www.acme.example/careers", "https://acme.hire.trakstar.com/"])


class GetOnly(unittest.TestCase):
    def test_the_one_post_is_the_workday_jobs_search(self):
        posts = []
        for f in sorted(SOURCES_DIR.glob("*.py")):
            for line in f.read_text(encoding="utf-8").splitlines():
                if re.search(r"\bjpost\b|post_json|http_post|method\s*=\s*[\"']POST|net\._request|urlopen", line):
                    posts.append((f.name, line.strip()))
        self.assertEqual(posts, [("ats_workday.py", "d = net.post_json(url, search_body(text, facets, p * PAGE), "
                                                    "timeout=TIMEOUT, retries=RETRIES)")])

    def test_no_source_reads_a_closed_path(self):
        for f in sorted(SOURCES_DIR.glob("*.py")):
            text = f.read_text(encoding="utf-8")
            with self.subTest(file=f.name):
                self.assertNotIn("hire/widgets/jobs.json", text)
                self.assertNotIn("apply.workable.com/api/", text)

    def test_workable_reads_its_documented_list_after_robots_txt(self):
        seen = allow_all(self)
        with mock.patch.object(ats_workable, "jget", return_value=load("workable_widget.json")) as get:
            jobs = S.fetch_company(Company("Acme Corp", "workable", "acme"))
        self.assertEqual(get.call_args_list, [mock.call("https://www.workable.com/api/accounts/acme?details=true")])
        self.assertEqual(seen, ["https://www.workable.com/api/accounts/acme?details=true"])
        self.assertEqual(len(jobs), 2)

    def test_workday_searches_like_its_career_page_with_a_body_that_only_lists(self):
        from jobwatch.sources import ats_workday
        seen = allow_all(self)
        with mock.patch.object(ats_workday.net, "post_json", return_value=load("workday.json")) as post, \
                mock.patch.object(ats_workday, "tget") as get:
            jobs = S.fetch_company(Company("Acme", "workday", "acme/wd5/External"))
        url = "https://acme.wd5.myworkdayjobs.com/wday/cxs/acme/External/jobs"
        self.assertEqual(len(jobs), 3)
        self.assertEqual({c.args[0] for c in post.call_args_list}, {url})
        for c in post.call_args_list:
            self.assertEqual(set(c.args[1]), {"appliedFacets", "limit", "offset", "searchText"})
        self.assertEqual(post.call_args_list[0].args[1],
                         {"appliedFacets": {}, "limit": 20, "offset": 0, "searchText": "software engineer"})
        self.assertEqual(post.call_args_list[1].args[1]["appliedFacets"], {"locationCountry": ["id-in"]})
        self.assertEqual(set(seen), {url})
        get.assert_not_called()

    def test_workday_falls_back_to_the_sitemap_when_the_search_answers_an_error(self):
        from jobwatch import net
        from jobwatch.sources import ats_workday
        seen = allow_all(self)
        with mock.patch.object(ats_workday.net, "post_json", side_effect=net.HttpError(500, "x")), \
                mock.patch.object(ats_workday, "tget", return_value=load("workday_sitemap.xml")) as get:
            jobs = S.fetch_company(Company("Acme", "workday", "acme/wd5/External"))
        self.assertEqual(get.call_args_list, [mock.call("https://acme.wd5.myworkdayjobs.com/External/siteMap.xml")])
        self.assertEqual(seen, ["https://acme.wd5.myworkdayjobs.com/wday/cxs/acme/External/jobs",
                                "https://acme.wd5.myworkdayjobs.com/External/siteMap.xml"])
        self.assertEqual(len(jobs), 3)

    def test_workday_reads_nothing_robots_txt_closes(self):
        from jobwatch.sources import ats_workday
        with mock.patch.object(robots, "can_fetch", return_value=False), \
                mock.patch.object(ats_workday.net, "post_json") as post, mock.patch.object(ats_workday, "tget") as get:
            with self.assertRaises(S.SourceError):
                S.fetch_company(Company("Acme", "workday", "acme/wd5/External"))
        post.assert_not_called()
        get.assert_not_called()

    def test_the_new_readers_are_registered_alert_only(self):
        for name in ("kula", "oraclecloud"):
            self.assertIn(name, S.ATS)
            self.assertFalse(S.ATS[name].INFO.applyable)
        self.assertNotIn("kula", S._SLUG_ATS)
        self.assertNotIn("oraclecloud", S._SLUG_ATS)


if __name__ == "__main__":
    unittest.main()
