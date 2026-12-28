"""apply/sitesearch.py without a browser: search addresses, job link rules, blocks, sign-in walls, queries and collect() over a
stub page whose evaluate() returns what the page script would read from the fixture (tests/apply/fixtures/html/sitesearch_*)."""
from __future__ import annotations

import re
import unittest
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin, urlsplit

from jobwatch.apply import sitesearch as ss
from jobwatch.models import Profile

HTML = Path(__file__).parent / "fixtures" / "html"
# The address each fixture was seen at (relative links resolve against it).
BASE = {"glassdoor": "https://www.glassdoor.co.in/Job/bengaluru-software-engineer-jobs-SRCH_IL.0,9_IC2940587_KO10,27.htm",
        "instahyre": "https://www.instahyre.com/search-jobs/?skills=Software%20Engineer&location=Bangalore&page=2",
        "wellfound": "https://wellfound.com/role/software-engineer",
        "cutshort": "https://cutshort.io/jobs/startup-jobs-in-bangalore-bengaluru",
        "linkedin": "https://www.linkedin.com/",
        "naukri": "https://www.naukri.com/software-engineer-jobs-in-bengaluru",
        "indeed": "https://in.indeed.com/jobs?q=software%20engineer&l=Bengaluru"}
IDS = {"glassdoor": ["1000000031676", "1000000039595", "1000000063352", "1000000071271", "1000000079190", "1000000095028",
                     "1000000134623", "1000000229651"],
       "instahyre": ["345489", "353408", "361327", "369246", "377165", "385084"],
       "wellfound": ["1419707", "1427626", "1435545", "1443464", "1451383", "1459302", "1467221", "1475140", "1483059",
                     "1490978", "1498897"],
       "cutshort": ["JAVUbbbb", "KbWXcccc", "LcXYdddd", "MdYZeeee", "NeZAffff"]}
SIGN_IN_NAME = re.compile(r"^\s*(sign ?in|log ?in)\s*$", re.I)


class _Page(HTMLParser):
    """What the lane reads from a page: anchors, JSON-LD, the title, short headings and alerts, sign-in controls, password
    fields."""

    def __init__(self, base: str):
        super().__init__(convert_charrefs=True)
        self.base, self.anchors, self.ld, self.notice = base, [], [], []
        self.title, self.sign_in, self.passwords = "", 0, 0
        self._open = []          # [tag, attrs, text]

    def handle_starttag(self, tag, attrs):
        a = {k: v or "" for k, v in attrs}
        if tag == "input" and a.get("type") == "password":
            self.passwords += 1
        if tag in ("a", "button", "title", "h1", "h2", "h3", "script") or a.get("role") == "alert":
            self._open.append([tag, a, ""])

    def handle_endtag(self, tag):
        for i in range(len(self._open) - 1, -1, -1):
            if self._open[i][0] == tag:
                t, a, text = self._open.pop(i)
                text_1 = " ".join(text.split())
                if t == "a" and a.get("href") is not None:
                    self.anchors.append([urljoin(self.base, a["href"]), text_1])
                if t in ("a", "button") and SIGN_IN_NAME.match(text_1):
                    self.sign_in += 1
                if t == "title":
                    self.title = text_1
                if t in ("h1", "h2", "h3") or a.get("role") == "alert":
                    if text_1 and len(text_1) <= 120:
                        self.notice.append(text_1)
                if t == "script" and a.get("type") == "application/ld+json":
                    self.ld.append(text)
                return

    def handle_data(self, data):
        for o in self._open:
            o[2] += data

    def notice_text(self) -> str:
        return "\n".join([self.title] + self.notice)


def read(name: str, key: str) -> _Page:
    p = _Page(BASE[key])
    p.feed((HTML / name).read_text(encoding="utf-8"))
    return p


class StubPage:
    """page.evaluate(script, cfg) -> the snapshot collect() asks for; no cards (the stub has no CSS engine)."""

    def __init__(self, snapshot=None, raises=False):
        self.snapshot, self.raises, self.calls = snapshot, raises, []

    def evaluate(self, script, arg=None):
        self.calls.append((script, arg))
        if self.raises:
            raise RuntimeError("page closed")
        return self.snapshot


def stub_for(key: str) -> StubPage:
    p = read("sitesearch_%s_search.html" % key, key)
    return StubPage({"anchors": p.anchors, "cards": [], "ld": p.ld})


# ------------------------------------------------------------------------------------------------------- the registry
class RegistryTests(unittest.TestCase):
    def test_every_known_board_has_an_adapter(self):
        self.assertEqual(set(ss.ADAPTERS), {"linkedin", "naukri", "indeed", "glassdoor", "instahyre", "wellfound", "cutshort"})
        for k, a in ss.ADAPTERS.items():
            self.assertEqual(a.key, k)
            self.assertIn("id", a.job_link_re.groupindex)

    def test_verified_only_where_the_result_page_was_seen(self):
        self.assertEqual({k for k, a in ss.ADAPTERS.items() if a.verified}, {"glassdoor", "instahyre", "wellfound", "cutshort"})
        self.assertEqual(ss.UNVERIFIED, frozenset({"linkedin", "naukri", "indeed"}))
        self.assertIn("{label}", ss.LAYOUT_NOTE)

    def test_bounds(self):
        self.assertEqual((ss.MAX_QUERIES, ss.MAX_PAGES, ss.MAX_PER_PAGE, ss.MORE_PRESSES, ss.MIN_GAP_S, ss.RUNS_PER_DAY),
                         (4, 3, 50, 2, 20, 4))
        for a in ss.ADAPTERS.values():
            self.assertTrue(1 <= a.max_pages <= ss.MAX_PAGES)
        self.assertEqual(ss.ADAPTERS["glassdoor"].max_pages, 1)
        self.assertEqual(ss.ADAPTERS["glassdoor"].more_button, 'button[data-test="load-more"]')
        self.assertEqual([k for k, a in ss.ADAPTERS.items() if a.more_button], ["glassdoor"])

    def test_module_neither_fetches_nor_clicks(self):
        src = Path(ss.__file__).read_text(encoding="utf-8")
        for word in ("urlopen", "http.client", "import requests", "urllib.request", "from .. import net", ".click(", ".press(", ".fill(", ".type(",
                     ".goto(", "dispatchEvent", ".submit("):
            self.assertNotIn(word, src)


# ------------------------------------------------------------------------------------------------------- search addresses
class SearchUrlTests(unittest.TestCase):
    def test_each_site(self):
        cases = {
            ("linkedin", "backend engineer", "Bengaluru", 1):
                "https://www.linkedin.com/jobs/search/?keywords=backend%20engineer&location=Bengaluru&f_TPR=r86400",
            ("naukri", "backend engineer", "Bengaluru", 1): "https://www.naukri.com/backend-engineer-jobs-in-bengaluru",
            ("naukri", "backend engineer", "", 1): "https://www.naukri.com/backend-engineer-jobs",
            ("naukri", "backend engineer", "Remote", 1): "https://www.naukri.com/backend-engineer-remote-jobs",
            ("indeed", "backend engineer", "Pune", 1): "https://in.indeed.com/jobs?q=backend%20engineer&l=Pune&sort=date",
            ("indeed", "backend engineer", "Remote", 1): "https://in.indeed.com/jobs?q=backend%20engineer%20remote&sort=date",
            ("glassdoor", "software engineer", "Bengaluru", 1):
                "https://www.glassdoor.co.in/Job/bengaluru-software-engineer-jobs-SRCH_IL.0,9_IC2940587_KO10,27.htm",
            ("glassdoor", "Backend Engineer", "bangalore", 1):
                "https://www.glassdoor.co.in/Job/bengaluru-backend-engineer-jobs-SRCH_IL.0,9_IC2940587_KO10,26.htm",
            ("instahyre", "Software Engineer", "Bangalore", 1):
                "https://www.instahyre.com/search-jobs/?skills=Software%20Engineer&location=Bangalore",
            ("instahyre", "Software Engineer", "Bangalore", 2):
                "https://www.instahyre.com/search-jobs/?skills=Software%20Engineer&location=Bangalore&page=2",
            ("instahyre", "Software Engineer", "", 3): "https://www.instahyre.com/search-jobs/?skills=Software%20Engineer&page=3",
            ("wellfound", "Software Engineer", "Bengaluru", 1): "https://wellfound.com/role/software-engineer",
            ("wellfound", "software engineer", "", 2): "https://wellfound.com/role/software-engineer?page=2",
            ("wellfound", "android developer", "Remote", 1): "https://wellfound.com/role/r/android-developer",
            ("cutshort", "backend engineer", "Bengaluru", 1): "https://cutshort.io/jobs/backend-developer-jobs",
            ("cutshort", "Full Stack Engineer", "", 1): "https://cutshort.io/jobs/fullstack-developer-jobs",
            ("cutshort", "machine learning engineer", "", 1): "https://cutshort.io/jobs/datascience-jobs",
            ("cutshort", "DevOps engineer", "", 1): "https://cutshort.io/jobs/devops-jobs",
        }
        for (key, words, place, page), want in cases.items():
            with self.subTest(key=key, words=words, place=place, page=page):
                self.assertEqual(ss.search_url(key, words, place, page), want)

    def test_not_searchable_gives_nothing(self):
        for key, words, place, page in (("glassdoor", "software engineer", "Pune", 1),      # no place id seen
                                        ("glassdoor", "software engineer", "", 1),
                                        ("glassdoor", "software engineer", "Bengaluru", 2),  # more needs the button
                                        ("instahyre", "software engineer", "Remote", 1),
                                        ("wellfound", "software engineer", "Remote", 2),
                                        ("cutshort", "software engineer", "Bengaluru", 1),   # no category for it
                                        ("cutshort", "backend engineer", "", 2),
                                        ("linkedin", "software engineer", "", 2),
                                        ("naukri", "software engineer", "", 2), ("indeed", "software engineer", "", 2),
                                        ("instahyre", "software engineer", "", 4), ("instahyre", "software engineer", "", 0),
                                        ("instahyre", "software engineer", "", "2"), ("instahyre", "", "Pune", 1),
                                        ("instahyre", "   ", "Pune", 1), ("nosuchsite", "software engineer", "", 1)):
            with self.subTest(key=key, place=place, page=page):
                self.assertEqual(ss.search_url(key, words, place, page), "")

    def test_owner_words_are_encoded_and_stay_inside_the_site(self):
        hostile = ["c++ & go?", "a/b#frag", "x\r\nSet-Cookie: y", "https://evil.example/", "' onmouseover=1", "q=1&page=9",
                   "../../admin", "\u202eevil", "%2e%2e/%2f"]
        for key, a in ss.ADAPTERS.items():
            for w in hostile:
                for place in ("", w, "Bengaluru"):
                    with self.subTest(key=key, w=w, place=place):
                        url = a.search_url(w, place, 1)
                        if not url:
                            continue
                        p = urlsplit(url)
                        self.assertEqual(p.scheme, "https")
                        self.assertIsNone(p.port)
                        self.assertNotIn("@", p.netloc)
                        self.assertFalse(re.search(r"\s|[<>\"'#]", url), url)
                        self.assertNotIn("evil.example/", p.path)
                        self.assertNotIn("..", p.path)
                        self.assertEqual(p.hostname, urlsplit(a.search_url("software engineer", "Bengaluru", 1)
                                                              or a.search_url("backend engineer", "Bengaluru", 1)).hostname)
                        self.assertEqual(ss.ADAPTERS[key].site_id(url), "")   # a search page is never a job page

    def test_recency_only_where_known(self):
        self.assertIn("f_TPR=r86400", ss.search_url("linkedin", "software engineer", "Pune"))
        for key in ("naukri", "indeed", "glassdoor", "instahyre", "wellfound", "cutshort"):
            self.assertEqual(ss.ADAPTERS[key].recency, "none")
            url = ss.search_url(key, "backend engineer", "Bengaluru")
            self.assertFalse(re.search(r"fromage|jobAge|fromAge|f_TPR|datePosted", url, re.I), url)


# ------------------------------------------------------------------------------------------------------- job links
GOOD = {
    "linkedin": [("https://www.linkedin.com/jobs/view/4012345678/", "4012345678"),
                 ("https://www.linkedin.com/jobs/view/backend-engineer-at-acme-corp-4012345678?refId=x&trackingId=y", "4012345678"),
                 ("https://in.linkedin.com/jobs/view/4012345678", "4012345678"),
                 ("https://www.linkedin.com/jobs/search/?currentJobId=4012345678&keywords=x", "4012345678"),
                 ("HTTPS://WWW.LINKEDIN.COM/jobs/view/4012345678/#top", "4012345678")],
    "naukri": [("https://www.naukri.com/job-listings-software-engineer-acme-corp-bengaluru-3-to-5-years-101224000001",
                "101224000001"),
               ("https://www.naukri.com/job-listings-backend-dev-globex-pune-2-to-4-years-261224000099?src=srp", "261224000099")],
    "indeed": [("https://in.indeed.com/viewjob?jk=0123456789abcdef", "0123456789abcdef"),
               ("https://www.indeed.com/viewjob?from=serp&jk=fedcba9876543210&vjs=3", "fedcba9876543210")],
    "glassdoor": [("https://www.glassdoor.co.in/job-listing/engineer-software-globex-JV_IC2940587_KO0,17_KE18,29.htm"
                   "?jl=1000000031676", "1000000031676"),
                  ("https://www.glassdoor.com/job-listing/software-engineer-acme-corp-JV_IC1147401_KO0,17_KE18,27.htm"
                   "?pos=101&jl=1000000000001&cs=1", "1000000000001")],
    "instahyre": [("https://www.instahyre.com/job-345489-staff-software-engineer-at-globex-bangalore/", "345489"),
                  ("https://www.instahyre.com/job-1234567-backend-developer-at-initech-pune/?src=x", "1234567")],
    "wellfound": [("https://wellfound.com/jobs/1427626-software-engineer", "1427626"),
                  ("https://wellfound.com/jobs/5378912-software-engineer?autoOpenApplication=true", "5378912")],
    "cutshort": [("https://cutshort.io/job/Backend-Engineer-Bengaluru-Bangalore-initech-JAVUbbbb", "JAVUbbbb"),
                 ("https://cutshort.io/job/Backend-Engineer-Pune-Acme-Corp-Inc--SddiWEKe?ref=x", "SddiWEKe")],
}
# Addresses that must never count as a job page of any site.
HOSTILE = [
    "javascript:location='https://www.linkedin.com/jobs/view/4012345678/'", "data:text/html,<a href=x>",
    "http://www.linkedin.com/jobs/view/4012345678/", "https://www.linkedin.com.evil.example/jobs/view/4012345678/",
    "https://evil-linkedin.com/jobs/view/4012345678/", "https://www.linkedin.com@evil.example/jobs/view/4012345678/",
    "https://user:pw@www.linkedin.com/jobs/view/4012345678/", "https://www.linkedin.com:8443/jobs/view/4012345678/",
    "https://evil.example/https://www.linkedin.com/jobs/view/4012345678/", "/jobs/view/4012345678/",
    "//www.linkedin.com/jobs/view/4012345678/", "https://www.linkedin.com/jobs/view/12345/",
    "https://www.linkedin.com/jobs/view/123456789012345678901/", "https://www.linkedin.com/jobs/view/4012345678-x/",
    "https://www.linkedin.com/jobs/search/?keywords=backend", "https://www.linkedin.com/in/test-user-4012345678/",
    "https://www.linkedin.com/jobs/view/%34%30%31%32%33%34%35%36/", "https://www.linkedin.com/jobs/view/4012345678/\\x",
    "https://www.linkedin.com/jobs/view/40123 45678/", "https://www.linkedin.com./jobs/view/4012345678/",
    "https://www.naukri.com/job-listings-software-engineer-acme-1012240000", "https://www.naukri.com/job-listings-101224000001",
    "https://naukri.com/job-listings-software-engineer-acme-101224000001", "https://www.naukri.com.evil.example/job-listings-a-101224000001",
    "https://in.indeed.com/viewjob?jk=1", "https://in.indeed.com/viewjob?jk=0123456789abcdeg",
    "https://in.indeed.com/viewjob?jk=0123456789abcdef0", "https://in.indeed.com/rc/clk?jk=0123456789abcdef",
    "https://in.indeed.com.evil.example/viewjob?jk=0123456789abcdef", "https://evil.example/viewjob?jk=0123456789abcdef",
    "https://www.glassdoor.co.in/job-listing/engineer-globex-JV_IC2940587_KO0,17_KE18,29.htm?jl=100000003167",
    "https://www.glassdoor.co.in/job-listing/engineer-globex-JV_IC2940587_KO0,17_KE18,29.htm?jl=10000000316761",
    "https://www.glassdoor.co.in/partner/jobListing.htm?pos=101&jobListingId=1000000031676",
    "https://www.glassdoor.co.in/Job/bengaluru-software-engineer-jobs-SRCH_IL.0,9_IC2940587_KO10,27.htm?jl=1000000031676",
    "https://www.glassdoor.co.uk/job-listing/engineer-globex-JV_IC2940587_KO0,17_KE18,29.htm?jl=1000000031676",
    "https://glassdoor.co.in/job-listing/engineer-globex-JV_IC2940587_KO0,17_KE18,29.htm?jl=1000000031676",
    "https://www.instahyre.com/job-123-backend-at-globex-pune/", "https://www.instahyre.com/jobs-in-bangalore/",
    "https://www.instahyre.com/job-345489/", "https://evil.example/www.instahyre.com/job-345489-a-at-b/",
    "https://www.instahyre.com.evil.example/job-345489-a-at-b/", "https://instahyre.com/job-345489-a-at-b/",
    "https://wellfound.com/jobs/12-software-engineer", "https://wellfound.com/jobs/1427626",
    "https://wellfound.com/jobs/12345678901-software-engineer", "https://wellfound.com/company/acme-corp",
    "https://wellfound.com/role/software-engineer?page=2", "https://wellfound.com.evil.example/jobs/1427626-software-engineer",
    "https://www.wellfound.com/jobs/1427626-software-engineer", "https://angel.co/jobs/1427626-software-engineer",
    "https://cutshort.io/job/Backend-Engineer-JAVUbbb", "https://cutshort.io/job/Backend-Engineer-JAVUbbbbX",
    "https://cutshort.io/jobs/backend-developer-jobs", "https://cutshort.io/company/acme-corp-UPmVbbbb",
    "https://cutshort.io/job/Backend-Engineer-JAVU_bbb", "https://cutshort.io.evil.example/job/Backend-Engineer-JAVUbbbb",
    "", "   ", "not a url", "https://", "mailto:test@example.com", "tel:+15550100", "about:blank",
]


class JobLinkTests(unittest.TestCase):
    def test_good_links(self):
        for key, cases in GOOD.items():
            for url, want in cases:
                with self.subTest(key=key, url=url):
                    self.assertEqual(ss.ADAPTERS[key].site_id(url), want)
                    for other, a in ss.ADAPTERS.items():
                        if other != key:
                            self.assertEqual(a.site_id(url), "", other)

    def test_hostile_links_never_match(self):
        for url in HOSTILE:
            for key, a in ss.ADAPTERS.items():
                with self.subTest(key=key, url=url):
                    self.assertEqual(a.site_id(url), "")

    def test_linkedin_rule_agrees_with_the_pasted_link_rule(self):
        from jobwatch.apply import linkedin
        for url, want in GOOD["linkedin"]:
            self.assertEqual(linkedin.parse_job_link(url).job_id, want)
        self.assertEqual(ss.ADAPTERS["linkedin"].site_id("https://www.linkedin.com/jobs/view/4012345678/apply/"), "4012345678")

    def test_canonical_job_pages(self):
        cases = {
            ("linkedin", GOOD["linkedin"][1][0]): "https://www.linkedin.com/jobs/view/4012345678/",
            ("linkedin", GOOD["linkedin"][3][0]): "https://www.linkedin.com/jobs/view/4012345678/",
            ("naukri", GOOD["naukri"][1][0]): "https://www.naukri.com/job-listings-backend-dev-globex-pune-2-to-4-years-261224000099",
            ("indeed", GOOD["indeed"][1][0]): "https://www.indeed.com/viewjob?jk=fedcba9876543210",
            ("glassdoor", GOOD["glassdoor"][1][0]):
                "https://www.glassdoor.com/job-listing/software-engineer-acme-corp-JV_IC1147401_KO0,17_KE18,27.htm?jl=1000000000001",
            ("instahyre", GOOD["instahyre"][1][0]): "https://www.instahyre.com/job-1234567-backend-developer-at-initech-pune/",
            ("wellfound", GOOD["wellfound"][1][0]): "https://wellfound.com/jobs/5378912-software-engineer",
            ("cutshort", GOOD["cutshort"][1][0]): "https://cutshort.io/job/Backend-Engineer-Pune-Acme-Corp-Inc--SddiWEKe",
        }
        for (key, url), want in cases.items():
            with self.subTest(key=key):
                sid = ss.ADAPTERS[key].site_id(url)
                self.assertEqual(ss.job_page_url(key, sid, url), want)
                self.assertEqual(ss.ADAPTERS[key].site_id(want), sid)

    def test_job_page_from_the_id_alone_only_where_the_address_needs_nothing_else(self):
        self.assertEqual(ss.job_page_url("linkedin", "4012345678"), "https://www.linkedin.com/jobs/view/4012345678/")
        self.assertEqual(ss.job_page_url("indeed", "0123456789abcdef"), "https://in.indeed.com/viewjob?jk=0123456789abcdef")
        for key in ("naukri", "glassdoor", "instahyre", "wellfound", "cutshort"):
            self.assertEqual(ss.job_page_url(key, IDS.get(key, ["101224000001"])[0]), "")
        for bad in ("", "12", "4012345678/../x", "abc", None):
            self.assertEqual(ss.job_page_url("linkedin", bad), "")
            self.assertEqual(ss.job_page_url("indeed", bad), "")

    def test_job_page_refuses_another_id_or_site(self):
        url = GOOD["wellfound"][0][0]
        self.assertEqual(ss.job_page_url("wellfound", "1427627", url), "")
        self.assertEqual(ss.job_page_url("cutshort", "1427626", url), "")
        self.assertEqual(ss.job_page_url("nosuchsite", "1427626", url), "")


# ------------------------------------------------------------------------------------------------------- blocks, sign-in
class ChallengeTests(unittest.TestCase):
    def test_blocked_fixtures_are_challenges(self):
        for key, url in (("naukri", BASE["naukri"]), ("indeed", BASE["indeed"]),
                         ("glassdoor", "https://www.glassdoor.co.in/job-listing/x-JV_IC2940587_KO0,1_KE2,3.htm?jl=1000000031676")):
            p = read("sitesearch_%s_blocked.html" % key, key)
            with self.subTest(key=key):
                self.assertTrue(ss.ADAPTERS[key].challenge(url, p.title, p.notice_text()))
                self.assertTrue(ss.ADAPTERS[key].challenge(url, "", p.notice_text()))      # the wording alone
                self.assertEqual(ss.page_state(key, url, p.title, p.notice_text(), 0, p.sign_in), "challenge")

    def test_indeed_block_page_is_not_read_as_signed_out(self):
        p = read("sitesearch_indeed_blocked.html", "indeed")
        self.assertGreater(p.sign_in, 0)                       # the block page still shows "Sign in"
        self.assertEqual(ss.page_state("indeed", BASE["indeed"], p.title, p.notice_text(), 0, p.sign_in), "challenge")

    def test_linkedin_search_redirected_to_the_guest_home_is_a_block(self):
        a = ss.ADAPTERS["linkedin"]
        p = read("sitesearch_linkedin_blocked.html", "linkedin")
        asked = ss.search_url("linkedin", "software engineer", "Bengaluru")
        self.assertTrue(a.challenge("https://www.linkedin.com/", p.title, p.notice_text(), requested=asked))
        self.assertEqual(ss.page_state("linkedin", "https://www.linkedin.com/", p.title, p.notice_text(), 0, p.sign_in,
                                       requested=asked), "challenge")
        # without the search it is only a signed-out home page, and a search that stays on its page is no block
        self.assertFalse(a.challenge("https://www.linkedin.com/", p.title, p.notice_text()))
        self.assertTrue(a.signed_out("https://www.linkedin.com/", p.notice_text(), 0, p.sign_in))
        self.assertTrue(a.signed_out("https://www.linkedin.com/", p.notice_text()))       # wording alone
        self.assertFalse(a.challenge(asked, "Software Engineer jobs", "", requested=asked))
        self.assertFalse(a.challenge("https://www.linkedin.com/", "LinkedIn", "", requested="https://www.linkedin.com/"))
        self.assertFalse(ss.ADAPTERS["glassdoor"].challenge("https://www.glassdoor.co.in/", "Glassdoor", "",
                                                            requested=BASE["glassdoor"]))

    def test_status_titles_wording_and_addresses(self):
        a = ss.ADAPTERS["wellfound"]
        for status in (403, 429):
            self.assertTrue(a.challenge(BASE["wellfound"], "Software Engineer Jobs", "", status=status))
        for title in ("Just a moment...", "Access Denied", "Blocked - Indeed.com", "Attention Required! | Cloudflare",
                      "429 Too Many Requests", "403 Forbidden", "Request Blocked", "Security Check", "hCaptcha check"):
            self.assertTrue(a.challenge(BASE["wellfound"], title, ""), title)
        for text in ("Humans only", "You have been blocked", "Verify you are human", "Checking if the site connection is "
                     "secure", "We noticed unusual traffic", "Press & Hold to confirm you are a human"):
            self.assertTrue(a.challenge(BASE["wellfound"], "Wellfound", text), text)
        for url in ("https://wellfound.com/cdn-cgi/challenge-platform/h/b", "https://www.linkedin.com/checkpoint/challenge/x"):
            self.assertTrue(a.challenge(url, "", ""), url)

    def test_result_pages_are_not_blocks(self):
        for key in IDS:
            p = read("sitesearch_%s_search.html" % key, key)
            with self.subTest(key=key):
                self.assertFalse(ss.ADAPTERS[key].challenge(BASE[key], p.title, p.notice_text(), requested=BASE[key],
                                                            status=200))
        for title in ("Security Engineer jobs", "Blockchain Developer", "Access Management Engineer - Globex",
                      "4030 jobs in Pune", "Moments Engineer"):
            self.assertFalse(ss.ADAPTERS["cutshort"].challenge(BASE["cutshort"], title, title), title)


class SignedOutTests(unittest.TestCase):
    def test_signed_out_result_pages(self):
        for key in IDS:
            p = read("sitesearch_%s_search.html" % key, key)
            with self.subTest(key=key):
                self.assertTrue(ss.ADAPTERS[key].signed_out(BASE[key], p.notice_text(), p.passwords, p.sign_in) or
                                key == "cutshort")
                self.assertEqual(ss.page_state(key, BASE[key], p.title, p.notice_text(), p.passwords, p.sign_in),
                                 "" if key == "cutshort" else "signed_out")
        # Cutshort's "Candidate login" is not a plain "Sign in" control: its wording and its selector carry it
        self.assertTrue(ss.ADAPTERS["cutshort"].signed_out(BASE["cutshort"], "Candidate login"))

    def test_glassdoor_sign_in_to_apply_wording(self):
        self.assertTrue(ss.ADAPTERS["glassdoor"].signed_out(BASE["glassdoor"], "Sign in to apply"))

    def test_signed_in_looking_page_is_not_signed_out(self):
        for key, a in ss.ADAPTERS.items():
            with self.subTest(key=key):
                self.assertFalse(a.signed_out(BASE[key], "Software Engineer jobs\n42 results\nSign-in Engineer at Globex"))
                self.assertFalse(a.signed_out("https://example.com/jobs/login-engineer-1", ""))

    def test_sign_in_addresses_and_fields(self):
        a = ss.ADAPTERS["naukri"]
        for url in ("https://www.naukri.com/nlogin/login", "https://secure.indeed.com/account/login?x=1",
                    "https://www.linkedin.com/authwall?trk=x", "https://wellfound.com/login"):
            self.assertTrue(a.signed_out(url, ""), url)
        self.assertTrue(a.signed_out(BASE["naukri"], "", password_fields=1))
        self.assertTrue(a.signed_out(BASE["naukri"], "", sign_in_buttons=1))
        self.assertTrue(a.signed_out(BASE["naukri"], "Please log in to continue"))
        self.assertFalse(a.signed_out(BASE["naukri"] + "?next=/login", ""))

    def test_markers(self):
        for key in ss.ADAPTERS:
            m = ss.signed_in_markers(key)
            self.assertEqual(set(m), {"signed_in", "signed_out"})
            self.assertEqual(m["signed_in"], ())
        self.assertEqual(ss.signed_in_markers("nosuchsite"), {"signed_in": (), "signed_out": ()})
        for key in UNVERIFIED_KEYS:
            self.assertEqual(ss.signed_in_markers(key)["signed_out"], ())
        for key in IDS:
            html = (HTML / ("sitesearch_%s_search.html" % key)).read_text(encoding="utf-8")
            sels = ss.signed_in_markers(key)["signed_out"]
            self.assertTrue(sels, key)
            for sel in sels:
                m = re.match(r'^#([\w-]+)$', sel) or re.search(r'\[data-test="([^"]+)"\]', sel) or \
                    re.search(r':has-text\("([^"]+)"\)', sel)
                self.assertTrue(m, sel)
                self.assertIn(m.group(1), html, (key, sel))


UNVERIFIED_KEYS = ("linkedin", "naukri", "indeed")


# ------------------------------------------------------------------------------------------------------- queries, plans
class QueryTests(unittest.TestCase):
    def test_roles_and_places_in_the_owners_words(self):
        p = Profile(families=["backend", "fullstack"], locations=["Bengaluru", "Pune"], allow_remote=False,
                    current_title="Senior Software Engineer")
        self.assertEqual(ss.queries(p), [("backend engineer", "Bengaluru"), ("backend engineer", "Pune"),
                                         ("full stack engineer", "Bengaluru"), ("full stack engineer", "Pune")])

    def test_at_most_four(self):
        p = Profile(families=list(ss.ROLE_TERMS), locations=["Bengaluru", "Pune", "Chennai", "Hyderabad", "Mumbai"],
                    allow_remote=True, current_title="Staff Engineer")
        q = ss.queries(p)
        self.assertEqual(len(q), ss.MAX_QUERIES)
        self.assertEqual(len(set(q)), len(q))

    def test_remote_only_when_allowed(self):
        self.assertNotIn("Remote", [s for _, s in ss.queries(Profile(locations=["Pune"], allow_remote=False))])
        self.assertIn(("backend engineer", "Remote"), ss.queries(Profile(locations=["Pune"], allow_remote=True)))
        self.assertEqual(ss.queries(Profile(locations=["Remote"], allow_remote=False)), [("backend engineer", "Remote")])
        self.assertEqual(ss.queries(Profile(locations=["remote", "Pune"], allow_remote=False)),
                         [("backend engineer", "Pune"), ("backend engineer", "Remote")])

    def test_no_location_filter_means_no_place(self):
        self.assertEqual(ss.queries(Profile(locations=[], allow_remote=True)), [("backend engineer", "")])
        self.assertEqual(ss.queries(Profile(locations=["", "  "], allow_remote=False)), [("backend engineer", "")])

    def test_never_wider_than_the_role_filter(self):
        self.assertEqual(ss.queries(Profile(families=[], current_title="", locations=["Pune"])), [])
        self.assertEqual(ss.queries(Profile(families=["nosuch"], current_title="", locations=["Pune"])), [])
        q = ss.queries(Profile(families=["generic"], current_title="Software Engineer", locations=["Pune"], allow_remote=False))
        self.assertEqual(q, [("software engineer", "Pune")])                  # the same words once
        roles = {r for r, _ in ss.queries(Profile(families=["ml", "data"], locations=["Pune"], allow_remote=False))}
        self.assertEqual(roles, {"machine learning engineer", "data engineer"})

    def test_owner_words_are_cleaned(self):
        q = ss.queries(Profile(families=[], current_title="  Senior\tBackend\x00 Engineer ", locations=["Bengaluru\n"],
                               allow_remote=False))
        self.assertEqual(q, [("Senior Backend Engineer", "Bengaluru")])


class PlanTests(unittest.TestCase):
    def test_bounds_and_hosts(self):
        p = Profile(families=["backend", "fullstack", "frontend"], locations=["Bengaluru", "Pune", "Remote"],
                    allow_remote=True, current_title="Senior Software Engineer")
        for key, a in ss.ADAPTERS.items():
            urls = ss.plan_pages(key, p)
            with self.subTest(key=key):
                self.assertLessEqual(len(urls), ss.MAX_QUERIES * a.max_pages)
                self.assertEqual(len(urls), len(set(urls)))
                for u in urls:
                    self.assertTrue(u.startswith("https://"), u)
                    self.assertEqual(urlsplit(u).hostname, urlsplit(urls[0]).hostname)
        self.assertEqual(ss.plan_pages("nosuchsite", p), [])

    def test_pages_in_order(self):
        p = Profile(families=["backend"], locations=["Pune"], allow_remote=False)
        self.assertEqual(ss.plan_pages("instahyre", p), [
            "https://www.instahyre.com/search-jobs/?skills=backend%20engineer&location=Pune",
            "https://www.instahyre.com/search-jobs/?skills=backend%20engineer&location=Pune&page=2",
            "https://www.instahyre.com/search-jobs/?skills=backend%20engineer&location=Pune&page=3"])
        self.assertEqual(ss.plan_pages("glassdoor", p), [])                        # no place id for Pune
        self.assertEqual(ss.plan_pages("cutshort", Profile(families=["backend"], locations=["Pune", "Chennai"])),
                         ["https://cutshort.io/jobs/backend-developer-jobs"])      # places are not carried: once


# ------------------------------------------------------------------------------------------------------- collect (stub)
class CollectStubTests(unittest.TestCase):
    def test_each_result_fixture(self):
        for key, ids in IDS.items():
            with self.subTest(key=key):
                page = stub_for(key)
                found = ss.collect(page, key)
                self.assertEqual([f.site_id for f in found], ids)
                self.assertEqual(len(page.calls), 1)                              # one page.evaluate
                self.assertEqual(page.calls[0][1], ss.ADAPTERS[key].js_config())
                for f in found:
                    self.assertEqual(ss.ADAPTERS[key].site_id(f.url), f.site_id)
                    self.assertEqual(f.url, ss.job_page_url(key, f.site_id, f.url))
                    self.assertTrue(f.title)

    def test_titles_from_links_and_json_ld(self):
        found = {f.site_id: f for f in ss.collect(stub_for("glassdoor"), "glassdoor")}
        self.assertEqual(found["1000000031676"].title, "Engineer, Software")
        found = {f.site_id: f for f in ss.collect(stub_for("instahyre"), "instahyre")}
        self.assertEqual((found["353408"].title, found["353408"].company), ("Principal Software Engineer", "Acme Corp"))
        found = {f.site_id: f for f in ss.collect(stub_for("cutshort"), "cutshort")}
        self.assertEqual(found["JAVUbbbb"].title, "Backend Engineer")

    def test_blocked_pages_hold_no_jobs(self):
        for key in ("linkedin", "naukri", "indeed", "glassdoor"):
            p = read("sitesearch_%s_blocked.html" % key, key)
            self.assertEqual(ss.collect(StubPage({"anchors": p.anchors, "cards": [], "ld": []}), key), [], key)

    def test_hostile_anchor_list(self):
        anchors = [[u, "Software Engineer"] for u in HOSTILE]
        for key in ss.ADAPTERS:
            with self.subTest(key=key):
                self.assertEqual(ss.collect(StubPage({"anchors": anchors, "cards": [], "ld": []}), key), [])
        # another site's job links on this site's page are not this site's jobs
        other = [[u, "x"] for cases in GOOD.values() for u, _ in cases]
        for key in ss.ADAPTERS:
            got = ss.collect(StubPage({"anchors": other, "cards": [], "ld": []}), key)
            self.assertEqual({f.site_id for f in got}, {sid for _, sid in GOOD[key]}, key)

    def test_once_per_id_and_at_most_fifty(self):
        anchors = [["https://wellfound.com/jobs/%d-software-engineer" % (1000000 + i), "Engineer %d" % i] for i in range(80)]
        anchors.insert(1, ["https://wellfound.com/jobs/1000000-software-engineer?x=1", "again"])
        got = ss.collect(StubPage({"anchors": anchors, "cards": [], "ld": []}), "wellfound")
        self.assertEqual(len(got), ss.MAX_PER_PAGE)
        self.assertEqual(got[0], ss.Found("https://wellfound.com/jobs/1000000-software-engineer", "1000000", "Engineer 0",
                                          "", "", ""))
        self.assertEqual(len({f.site_id for f in got}), ss.MAX_PER_PAGE)

    def test_broken_pages(self):
        for snap in (None, [], "x", {"anchors": "x"}, {"anchors": [["https://wellfound.com/jobs/1427626-a"]]},
                     {"anchors": [[None, None], 5, ["a", "b", "c"]]}, {"cards": "x", "ld": 7}):
            self.assertEqual(ss.collect(StubPage(snap), "wellfound"), [], snap)
        self.assertEqual(ss.collect(StubPage(raises=True), "wellfound"), [])
        self.assertEqual(ss.collect(StubPage({"anchors": []}), "nosuchsite"), [])

    def test_linkedin_titles_and_company_from_the_slug(self):
        anchors = [["https://www.linkedin.com/jobs/view/backend-engineer-at-acme-corp-4012345678/?refId=1", ""],
                   ["https://www.linkedin.com/jobs/view/4012345679/", "Backend Engineer Backend Engineer"],
                   ["https://www.linkedin.com/jobs/view/4012345680/", ""]]
        got = ss.collect(StubPage({"anchors": anchors}), "linkedin")
        self.assertEqual([(f.url, f.title, f.company) for f in got], [
            ("https://www.linkedin.com/jobs/view/4012345678/", "Backend Engineer", "Acme Corp"),
            ("https://www.linkedin.com/jobs/view/4012345679/", "Backend Engineer", ""),
            ("https://www.linkedin.com/jobs/view/4012345680/", "", "")])


class CardFieldTests(unittest.TestCase):
    def test_cards_and_json_ld_merge(self):
        base = "https://www.glassdoor.co.in/job-listing/"
        snap = {"anchors": [[base + "engineer-software-globex-JV_IC2940587_KO0,17_KE18,29.htm?jl=1000000031676", "Engineer, Software"],
                            [base + "full-stack-developer-globex-JV_IC2940587_KO0,20_KE21,27.htm?jl=1000000039595", "Full Stack"]],
                "cards": [{"hrefs": ["https://www.glassdoor.co.in/partner/jobListing.htm?jobListingId=1000000031676",
                                     base + "engineer-software-globex-JV_IC2940587_KO0,17_KE18,29.htm?jl=1000000031676"],
                           "title": "Engineer, Software", "company": "Globex", "location": ["Bengaluru"], "posted": "20d"},
                          {"hrefs": ["https://evil.example/x"], "title": "Not a job", "company": "Initech"}, "junk"],
                "ld": ['{"@type": "ItemList", "itemListElement": [{"@type": "ListItem", "name": "Full Stack Developer", "url": "%s"}]}'
                       % (base + "full-stack-developer-globex-JV_IC2940587_KO0,20_KE21,27.htm?jl=1000000039595"),
                       "not json", '{"@graph": [{"@type": "JobPosting", "url": "%s", "title": "Ignored", '
                       '"hiringOrganization": {"name": "Globex"}, "jobLocation": [{"address": {"addressLocality": "Pune"}}], '
                       '"datePosted": "2026-12-20"}]}' % (base + "full-stack-developer-globex-JV_IC2940587_KO0,20_KE21,27.htm"
                                                         "?jl=1000000039595")]}
        page = StubPage(snap)
        fields = ss.ADAPTERS["glassdoor"].card_fields(page)
        self.assertEqual(fields["1000000031676"], {"title": "Engineer, Software", "company": "Globex", "location": "Bengaluru",
                                                   "posted": "20d"})
        self.assertEqual(fields["1000000039595"]["title"], "Full Stack Developer")       # the list name came first
        found = ss.collect(StubPage(snap), "glassdoor")
        self.assertEqual([(f.title, f.company, f.location, f.posted) for f in found],
                         [("Engineer, Software", "Globex", "Bengaluru", "20d"), ("Full Stack Developer", "", "", "")])

    def test_job_posting_fields(self):
        url = "https://cutshort.io/job/Backend-Engineer-Bengaluru-Bangalore-initech-JAVUbbbb"
        snap = {"anchors": [[url, "Backend Engineer"]], "ld": ['[{"@type": "JobPosting", "url": "%s", "title": "Backend Engineer", '
                                                             '"hiringOrganization": {"name": "Initech"}, "jobLocation": '
                                                             '{"address": {"addressLocality": "Bengaluru"}}, "datePosted": '
                                                             '"2026-12-23"}]' % url]}
        f = ss.collect(StubPage(snap), "cutshort")[0]
        self.assertEqual((f.company, f.location, f.posted), ("Initech", "Bengaluru", "2026-12-23"))

    def test_site_refinements(self):
        ih = "https://www.instahyre.com/job-345489-staff-software-engineer-at-globex-bangalore/"
        snap = {"anchors": [[ih, "Globex - Staff Software Engineer Bangalore Founded in 2010 View job"]],
                "cards": [{"hrefs": [ih], "title": "Globex - Staff Software Engineer", "location": ["Bangalore"]}]}
        f = ss.collect(StubPage(snap), "instahyre")[0]
        self.assertEqual((f.title, f.company, f.location), ("Staff Software Engineer", "Globex", "Bangalore"))
        cs = "https://cutshort.io/job/Backend-Engineer-Bengaluru-Bangalore-initech-JAVUbbbb"
        snap = {"anchors": [[cs, "Backend Engineer"]],
                "cards": [{"hrefs": [cs], "title": "Backend Engineer", "company": "Initech",
                           "location": ["Bengaluru (Bangalore), Pune · 3 - 8 years · ₹13L - ₹20L / yr · Raised funding · "
                                        "Posted 25 Dec 2026"]}]}
        f = ss.collect(StubPage(snap), "cutshort")[0]
        self.assertEqual((f.location, f.posted), ("Bengaluru (Bangalore), Pune", "Posted 25 Dec 2026"))
        wf = "https://wellfound.com/jobs/1427626-software-engineer"
        snap = {"anchors": [[wf, "Software Engineer"]],
                "cards": [{"hrefs": [wf], "company": "Initech", "location": ["$151k – $170k", "2 years of exp", "New York"],
                           "text": "Software Engineer Full-time $151k – $170k New York 6 days ago Save Apply"}]}
        f = ss.collect(StubPage(snap), "wellfound")[0]
        self.assertEqual((f.company, f.location, f.posted), ("Initech", "New York", "6 days ago"))


# ------------------------------------------------------------------------------------------------------- found -> Job
class FoundToJobTests(unittest.TestCase):
    def test_job_fields(self):
        f = ss.Found("https://wellfound.com/jobs/1427626-software-engineer", "1427626", "  Software   Engineer ", "Initech",
                     "New York", "Posted 25 Dec 2026")
        job = ss.found_to_job(f, "wellfound")
        self.assertEqual((job.source, job.token, job.id, job.key), ("wellfound", "wellfound", "1427626",
                                                                    "wellfound:wellfound:1427626"))
        self.assertEqual((job.url, job.apply_url), (f.url, f.url))
        self.assertEqual((job.title, job.company, job.location), ("Software Engineer", "Initech", "New York"))
        self.assertEqual((job.posted, job.posted_conf), ("2026-12-25", "date_only"))

    def test_posted_forms(self):
        url = "https://cutshort.io/job/Backend-Engineer-JAVUbbbb"
        for posted, conf in (("8d", "inferred"), ("30d+", "inferred"), ("24h", "inferred"), ("5 days ago", "inferred"),
                             ("2026-12-20", "date_only"), ("", ""), ("Easy Apply", "")):
            job = ss.found_to_job(ss.Found(url, "JAVUbbbb", "Backend Engineer", "", "", posted), "cutshort")
            self.assertEqual(job.posted_conf, conf, posted)
            self.assertEqual(bool(job.posted), bool(conf), posted)

    def test_unknown_fields_stay_empty(self):
        job = ss.found_to_job(ss.Found("https://www.linkedin.com/jobs/view/4012345678/", "4012345678", "", "", "", ""),
                              "linkedin")
        self.assertEqual((job.title, job.company, job.location, job.posted), ("", "", "", ""))

    def test_refuses_foreign_links(self):
        for f, key in ((ss.Found("https://evil.example/jobs/1427626-a", "1427626", "x", "", "", ""), "wellfound"),
                       (ss.Found("https://wellfound.com/jobs/1427626-a", "1427627", "x", "", "", ""), "wellfound"),
                       (ss.Found("https://wellfound.com/jobs/1427626-a", "1427626", "x", "", "", ""), "cutshort"),
                       (ss.Found("https://wellfound.com/jobs/1427626-a", "1427626", "x", "", "", ""), "nosuchsite")):
            with self.assertRaises(ValueError):
                ss.found_to_job(f, key)


if __name__ == "__main__":
    unittest.main()
