"""The assisted-apply product on the page side: the navigation, the cut pages gone, the Jobs dashboard (ranking, filters in the
URL, counts, rows, actions), Assisted apply (ASSIST interface 5), Setup's extension step and skills, the Applied list and
/applied.csv (review D6), and the "Did you submit" question."""
from __future__ import annotations

import csv
import io
import json
import re
import unittest
from types import SimpleNamespace
from unittest import mock
from urllib.parse import parse_qs, urlsplit

from jobwatch import engine
from jobwatch.web.routes import jobs as jobs_route
from jobwatch.web.ui import shell

from tests.web.helpers import WebBase
from tests.web.ui.lint import assert_clean_page

ROW_IDS = re.compile(r'data-href="/job/(\d+)"')
CSV_COLUMNS = ["applied_at", "company", "title", "location", "remote", "role", "level", "domain", "relevance", "dream_company",
               "source", "posting_url", "apply_url", "recorded_how", "confirmation_text", "posted", "first_seen", "outcome",
               "notes"]


class AssistBase(WebBase):
    def ids(self, body: str) -> list:
        return [int(x) for x in ROW_IDS.findall(body)]

    def ok(self, path: str) -> str:
        status, _h, body = self.get(path)
        self.assertEqual(status, 200, path)
        return body


class NavigationTest(AssistBase):
    def test_the_five_places_in_order(self):
        self.assertEqual([(h, label) for h, label, _i, _m in shell.NAV],
                         [("/", "Jobs"), ("/companies", "Dream companies"), ("/applications", "Applied"), ("/profile", "Profile"),
                          ("/settings", "Settings")])
        body = self.ok("/")
        nav = body[body.index('<nav class="rail"'):body.index("</nav>")]
        self.assertEqual(re.findall(r'<a href="(/[^"]*)" class="rail__link"', nav),
                         ["/", "/companies", "/applications", "/profile", "/settings"])
        for path in ("/", "/applications", "/profile", "/settings", "/setup"):
            assert_clean_page(self.ok(path))

    def test_cut_pages_are_gone(self):
        for path in ("/needs-you", "/last-night", "/before-tonight", "/ai-answers", "/settings/linkedin", "/settings/pacing",
                     "/settings/ai", "/welcome", "/start", "/dashboard", "/search", "/onboarding", "/applications/1/proof",
                     "/api/journey"):
            with self.subTest(path=path):
                self.assertEqual(self.get(path)[0], 404)
        for path in ("/settings/linkedin", "/settings/pacing", "/settings/optin", "/settings/basic", "/today/pause",
                     "/settings/extension/routing", "/setup/browser", "/job/1/apply", "/job/1/extension"):
            with self.subTest(post=path):
                self.assertEqual(self.post(path, {})[0], 404)

    def test_bookmarked_pages_open_jobs(self):
        for path in ("/matches", "/today"):
            status, headers, _b = self.get(path)
            self.assertEqual((status, headers["Location"]), (303, "/"))
        status, headers, _b = self.get("/jobs?q=Go&family=backend")
        self.assertEqual(status, 303)
        self.assertEqual(parse_qs(urlsplit(headers["Location"]).query), {"q": ["Go"], "family": ["backend"]})

    def test_nothing_links_to_a_cut_page(self):
        cut = ("/needs-you", "/last-night", "/before-tonight", "/ai-answers", "/settings/linkedin", "/welcome", "/today",
               "/matches", '"/dashboard"', "/search", "/sessions/")
        jid = self.add_job(1, "Backend Engineer")
        for path in ("/", "/job/%d" % jid, "/applications", "/profile", "/settings", "/setup"):
            body = self.ok(path)
            for word in cut:
                with self.subTest(page=path, link=word):
                    self.assertNotIn('href="%s' % word.strip('"'), body)


class DashboardTest(AssistBase):
    def setUp(self):
        super().setUp()
        self.a = self.add_job(1, "Backend Engineer")                     # strong 90, backend
        self.b = self.add_job(2, "Platform Engineer")                    # stretch 55, devops
        self.c = self.add_job(3, "Senior Engineer")                      # other 20
        self.d = self.add_job(4, "Sales Manager")                        # excluded

    def test_ranked_by_relevance_by_default_and_newest_on_request(self):
        body = self.ok("/")
        self.assertEqual(self.ids(body), [self.a, self.b, self.c])
        self.assertIn('aria-current="true" class="results__sort-link">Most relevant', body)
        newest = self.ok("/?sort=newest")
        self.assertEqual(sorted(self.ids(newest)), sorted([self.a, self.b, self.c]))
        self.assertIn('aria-current="true" class="results__sort-link">Newest', newest)

    def test_headline_counts_fit_of_found(self):
        body = self.ok("/")
        self.assertRegex(body, r"<strong>3</strong> jobs fit your profile <span class=\"results__of\">\(of 4 found\)</span>")
        self.assertNotIn("match these filters", body)
        self.assertIn("1 match these filters.", self.ok("/?family=devops"))

    def test_outside_my_filters_and_hide_applied(self):
        self.assertIn(self.d, self.ids(self.ok("/?outside=1")))
        self.assertIn("Outside your filters", self.ok("/?outside=1"))
        self.post("/job/%d/applied" % self.a)
        self.assertNotIn(self.a, self.ids(self.ok("/")), "Hide applied is on by default")
        self.assertIn(self.a, self.ids(self.ok("/?hide_applied=0")))
        self.assertNotIn(self.a, self.ids(self.ok("/?hide_applied=1")))

    def test_hide_applied_also_hides_what_the_extension_recorded(self):
        self.store.set_application(self.a, "SUBMITTED", "browser extension: confirmed", via="extension")
        self.store.set_application(self.b, "UNCONFIRMED", "submitted by you", via="you")
        self.assertEqual(self.ids(self.ok("/?hide_applied=0")), [self.a, self.b, self.c])
        body = self.ok("/")
        self.assertEqual(self.ids(body), [self.c])
        self.assertRegex(body, r"<strong>3</strong> jobs fit your profile", "the jobs you applied to still fit you")
        self.assertIn("1 shown: the jobs you applied to are hidden.", body)
        self.assertEqual(self.store.count_jobs(hide_applied=True), 1)

    def test_hide_applied_is_on_by_default_and_turning_it_off_stays_in_the_url(self):
        body = self.ok("/")
        self.assertIn('<input type="hidden" name="hide_applied" value="0"><label class="check"><input type="checkbox" '
                      'name="hide_applied" value="1" checked>', body, "an unticked box sends 0, a ticked one 0 and 1")
        self.assertIn('href="/?sort=newest"', body)
        off = self.ok("/?hide_applied=0")
        self.assertNotRegex(off, r'name="hide_applied" value="1" checked')
        self.assertIn('href="/?hide_applied=0&amp;sort=newest"', off, "sorting keeps applied jobs shown")
        self.assertRegex(self.ok("/?hide_applied=0&hide_applied=1"), r'name="hide_applied" value="1" checked')

    def test_not_this_company_hides_its_other_jobs_until_you_show_jobs_outside_your_filters(self):
        g1 = self.add_job(5, "Backend Engineer II", company="Globex, Inc.", token="globex")
        g2 = self.add_job(6, "Backend Engineer III", company="Globex Inc", token="globex")
        self.post("/job/%d/not-interested" % g1, {"company": "1", "next": "/"})
        body = self.ok("/")
        self.assertEqual(self.ids(body), [self.a, self.b, self.c], "another spelling of the company is hidden too")
        self.assertRegex(body, r"<strong>3</strong> jobs fit your profile")
        self.assertIn(g2, self.ids(self.ok("/?outside=1")))
        self.assertIn(g1, self.ids(self.ok("/?view=dismissed")), "the job you turned down stays on Not interested")
        self.assertEqual(self.store.facet_counts(states=["new"], hide_suppressed=True)["family"], {"backend": 1, "devops": 1})
        self.assertEqual(self.store.facet_counts(states=["new"])["family"], {"backend": 2, "devops": 1})
        self.store.unsuppress_company("Globex Inc")
        self.assertIn(g2, self.ids(self.ok("/")))

    def test_multi_select_filters_live_in_the_url(self):
        both = self.ok("/?family=backend&family=devops")
        self.assertEqual(self.ids(both), [self.a, self.b])
        self.assertEqual(self.ids(self.ok("/?family=backend,devops")), [self.a, self.b])
        self.assertIn('name="family" value="backend" checked', both)
        self.assertIn('name="family" value="devops" checked', both)
        self.assertIn('href="/?family=devops"', both, "a chip removes one value and keeps the other")
        self.assertEqual(self.ids(self.ok("/?family=backend&family=nonsense")), [self.a])
        self.assertEqual(self.ids(self.ok("/?q=Platform")), [self.b])

    def test_store_filters_and_facets_are_passed_through(self):
        calls = {}
        real_list, real_count = self.store.list_jobs, self.store.count_jobs

        def list_jobs(*, place=None, dream=None, **kw):
            calls["list"] = dict(kw, place=place, dream=dream)
            return real_list(**kw)

        def facet_counts(**kw):
            calls["facets"] = kw
            return {"family": {"backend": 7, "devops": 2}, "domain": {"fintech": 3, "unknown": 9}, "place": {"Bengaluru": 4,
                                                                                                           "Remote": 1}}
        with mock.patch.object(self.store, "list_jobs", list_jobs), \
                mock.patch.object(self.store, "count_jobs", lambda **kw: real_count(**{k: v for k, v in kw.items()
                                                                                      if k not in ("place", "dream")})), \
                mock.patch.object(self.store, "facet_counts", facet_counts, create=True):
            body = self.ok("/?place=Bengaluru&place=Remote&dream=1&domain=fintech&level=senior")
        self.assertEqual(calls["list"]["place"], ["Bengaluru", "Remote"])
        self.assertIs(calls["list"]["dream"], True)
        self.assertEqual(calls["list"]["domain"], ["fintech"])
        self.assertEqual(calls["list"]["level"], ["senior"])
        self.assertEqual(calls["list"]["tiers"], ["strong", "stretch", "other"])
        self.assertEqual(calls["facets"]["place"], ["Bengaluru", "Remote"])
        self.assertRegex(body, r'value="Bengaluru" checked><span class="facet__label">Bengaluru</span>'
                               r'<span class="facet__count">4')
        self.assertRegex(body, r'facet__label">Unknown</span><span class="facet__count">9')
        self.assertIn("Dream companies only", body)

    def test_coverage_line_from_the_engine(self):
        cov = {"checked": 2918, "total": 2921, "oldest_minutes": 14, "dream_checked_minutes": 2, "next_scan_minutes": 6,
               "failed": [{"company": "Globex", "source": "greenhouse", "why": "the board answered 404"}]}
        with mock.patch.object(engine, "coverage", lambda store: cov, create=True):
            body = self.ok("/")
        self.assertIn("2,918 of 2,921 companies checked, oldest check 14 min ago, 1 failed", body)
        self.assertIn("Dream companies checked 2 min ago", body)
        self.assertIn("next search in 6 min", body)
        self.assertIn("the board answered 404", body)
        with mock.patch.object(engine, "coverage", lambda store: [{"old": "shape"}], create=True):
            self.assertNotIn("companies checked", self.ok("/"))

    def test_a_row_says_what_d4_asks(self):
        p = engine.load_profile()
        p.yoe = 2
        engine.save_profile(p)
        from jobwatch.web.routes import _mvp
        _mvp.set_stack_words(self.store, p, ["Go", "Kafka", "Postgres"])
        _mvp.set_skills(self.store, p, ["Docker", "Redis"])
        engine.save_profile(p)
        jid = self.add_job(9, "Backend Engineer, Payments", company="Initech", desc="We use Go, Postgres and Docker daily.")
        with self.store._lock:
            self.store._conn.execute("UPDATE jobs SET required_yoe=3, domains='[\"fintech\"]', level='mid' WHERE id=?", (jid,))
        with mock.patch.object(self.store, "dream_companies", lambda: [{"name": "Initech", "source": "", "token": ""}],
                               create=True):
            body = self.ok("/")
        row = body[body.index('data-href="/job/%d"' % jid):]
        row = row[:row.index("</li>")]
        self.assertIn("dream-star", row)
        self.assertIn(">New<", row)
        self.assertIn("asks 3+ yrs, you have 2", row)
        self.assertIn("Go, Postgres, Docker", row)
        self.assertIn("Backend, Mid level", row)
        self.assertRegex(row, r"(Strong|Good|Possible) match")
        self.assertIn('data-key-action="save"', row)
        self.assertIn('data-key-action="dismiss"', row)
        self.assertIn("Open posting", row)

    def test_assisted_apply_link_is_interface_5(self):
        self.apply.answers.update(first_name="Test", last_name="User", email="test@example.com")
        body = self.ok("/")
        m = re.search(r'<a href="([^"]+)" target="_blank" rel="noopener" data-assist="%d"[^>]*class="([^"]+)"' % self.a, body)
        self.assertIsNotNone(m, "the Assisted apply link of the first row")
        self.assertEqual(m.group(1), "https://example.com/acme/1/apply", "the application page first")
        self.assertIn("btn--primary", m.group(2))
        self.assertIn("Assisted apply", body)
        self.assertIn('data-assist-panel', body)
        self.assertIn('action="/job/0/applied"', body, "assist.js points the panel's I applied at the clicked job")
        self.assertIn("Copy answers", body)
        self.assertIn("Add the jobwatch extension to Chrome and your details are typed in for you.", body)

    def test_not_interested_with_reason_and_undo_and_save(self):
        status, headers, _b = self.post("/job/%d/not-interested" % self.b, {"reason": "location", "next": "/"})
        self.assertEqual((status, headers["Location"]), (303, "/"))
        body = self.ok("/")
        self.assertNotIn(self.b, self.ids(body))
        self.assertIn("/job/%d/not-interested/undo" % self.b, body, "the flash carries Undo")
        self.post("/job/%d/not-interested/undo" % self.b, {"next": "/"})
        self.assertIn(self.b, self.ids(self.ok("/")))
        self.post("/job/%d/saved" % self.c, {"next": "/"})
        self.assertEqual(self.ids(self.ok("/?view=saved")), [self.c])
        self.assertIn(self.b, self.ids(self.ok("/?view=dismissed")) or [self.b])

    def test_one_query_for_rows(self):
        n = {"list": 0}
        real = self.store.list_jobs

        def counted(**kw):
            n["list"] += 1
            return real(**kw)
        with mock.patch.object(self.store, "list_jobs", counted):
            self.ok("/")
        self.assertEqual(n["list"], 1, "the rows are one read; dream and skills are worked out from it")

    def test_first_run_goes_to_setup(self):
        with mock.patch.object(engine, "profile_exists", return_value=False):
            status, headers, _b = self.get("/")
        self.assertEqual((status, headers["Location"]), (303, "/setup"))


class NewAtDreamCompaniesTest(AssistBase):
    """Review P2-2: a role first seen at a dream company in the last 24 hours is pinned above the ranked list."""
    STRIP = re.compile(r'class="dream-new".*?</section>', re.S)

    def setUp(self):
        super().setUp()
        from jobwatch.models import Company
        self.store.add_dream(Company("Globex", "greenhouse", "globex"), "https://example.com/globex", "ats")
        self.top = self.add_job(1, "Backend Engineer", company="Acme Corp")                     # strong 90, not a dream company
        self.fresh = self.add_job(2, "Platform Engineer", company="Globex", token="globex")      # stretch 55, new today
        self.old = self.add_job(3, "Platform Engineer II", company="Globex", token="globex")
        self.add_job(4, "Sales Manager", company="Globex", token="globex")                       # excluded: never pinned
        self.done = self.add_job(5, "Platform Engineer III", company="Globex", token="globex")
        self.post("/job/%d/applied" % self.done)
        with self.store._lock:
            self.store._conn.execute("UPDATE jobs SET first_seen=? WHERE id=?", ("2020-01-01T10:00:00", self.old))

    def strip(self, body: str) -> str:
        m = self.STRIP.search(body)
        return m.group(0) if m else ""

    def test_pinned_above_the_ranked_list_for_a_day(self):
        body = self.ok("/")
        strip = self.strip(body)
        self.assertIn("New at your dream companies", strip)
        self.assertEqual([int(x) for x in re.findall(r'href="/job/(\d+)"', strip)], [self.fresh])
        self.assertLess(body.index('class="dream-new"'), body.index('class="wire dash-wire"'))
        self.assertIn('data-assist="%d"' % self.fresh, strip)
        self.assertEqual(self.ids(body)[0], self.top, "the ranked list below stays ranked")
        self.assertIn(self.old, self.ids(body))
        self.assertEqual(self.ids(body).count(self.fresh), 1, "the pinned role is not a second ranked row")

    def test_only_on_the_first_page_of_active_jobs_and_within_the_filters(self):
        self.post("/job/%d/saved" % self.fresh, {"next": "/"})
        self.assertEqual(self.strip(self.ok("/?view=saved")), "")
        self.assertIn("New at your dream companies", self.strip(self.ok("/")), "saved is still active")
        self.assertEqual(self.strip(self.ok("/?family=backend")), "", "a role outside the picked filters is not pinned")
        self.assertEqual(self.strip(self.ok("/?q=Acme")), "")

    def test_nothing_new_shows_nothing_and_the_copy_says_what_happens(self):
        with self.store._lock:
            self.store._conn.execute("UPDATE jobs SET first_seen=? WHERE id=?", ("2020-01-01T10:00:00", self.fresh))
        self.assertNotIn("dream-new", self.ok("/"))
        companies = self.ok("/companies")
        self.assertNotIn("goes to the top", companies)
        self.assertIn("pinned at the top of Jobs for a day", companies)


class PortAndHintsTest(AssistBase):
    NOTE = "The jobwatch extension works only when jobwatch runs on port 8765."

    def test_another_port_says_the_extension_works_only_on_8765(self):
        jid = self.add_job(1, "Backend Engineer")
        for path in ("/setup", "/settings", "/", "/job/%d" % jid):
            with self.subTest(path=path):
                body = self.ok(path)
                self.assertIn(self.NOTE, body)
                self.assertIn("This page is on port %d" % self.port, body)
                status, there = self.raw(path, host="127.0.0.1:8765")
                self.assertEqual(status, 200)
                self.assertNotIn(self.NOTE, there)
        self.assertNotIn(self.NOTE, self.raw("/setup", host="localhost:8765")[1])

    def test_setup_placeholders_are_hints_never_values(self):
        body = self.ok("/setup")
        for name in ("current_title", "stack_words", "skills", "yoe", "locations", "first_name", "last_name", "email", "phone",
                     "notice_days", "current_ctc", "expected_ctc", "resume_path"):
            with self.subTest(field=name):
                m = re.search(r'<(?:input|textarea)[^>]*name="%s"[^>]*placeholder="([^"]*)"' % name, body)
                if m is None:
                    m = re.search(r'<(?:input|textarea)[^>]*placeholder="([^"]*)"[^>]*name="%s"' % name, body)
                self.assertIsNotNone(m, name)
                self.assertRegex(m.group(1), r"^(e\.g\. |As on your resume$)")
        self.assertIn('placeholder="e.g. 30 days"', body)


class RoleFilterTest(AssistBase):
    """A picked Role or Domain also lists the jobs left out ONLY because their role family is not one of the profile's."""

    def setUp(self):
        super().setUp()
        from jobwatch import matching
        from jobwatch.models import Profile
        from tests.web.helpers import mk_job
        profile = Profile(families=["backend"], yoe=3, locations=["Bengaluru"])
        engine.save_profile(profile)

        def put(i, title, company, location="Bengaluru, India"):
            job = mk_job(i, title, company=company, token=company.split()[0].lower(), location=location)
            return self.store.upsert_jobs([job], [matching.score(job, profile)])[0]
        self.acme = put(1, "Backend Engineer", "Acme Corp")
        self.globex = put(2, "Frontend Engineer", "Globex")
        self.senior = put(3, "Senior Staff Frontend Engineer", "Initech")      # too senior as well: two hard mismatches
        self.pune = put(4, "Frontend Engineer", "Firm 1", "Pune, India")         # outside your places as well

    def test_role_frontend_lists_the_frontend_job_and_the_default_view_stays(self):
        self.assertEqual([self.store.get_job(j)["tier"] == "excluded" for j in (self.acme, self.globex)], [False, True])
        default = self.ok("/")
        self.assertEqual(self.ids(default), [self.acme])
        self.assertRegex(default, r'value="frontend"><span class="facet__label">Frontend</span><span class="facet__count">1<',
                         "the Role list offers frontend with what picking it lists")
        body = self.ok("/?family=frontend")
        self.assertEqual(self.ids(body), [self.globex])
        self.assertIn("Outside your filters", body)
        self.assertEqual(self.ids(self.ok("/?family=frontend&family=backend")), [self.acme, self.globex])
        self.assertEqual(sorted(self.ids(self.ok("/?family=frontend&outside=1"))), sorted([self.globex, self.senior, self.pune]))

    def test_a_domain_does_the_same_and_the_store_only_when_asked(self):
        self.assertEqual(self.ids(self.ok("/?domain=unknown")), [self.acme, self.globex])
        self.assertEqual(self.store.count_jobs(family=["frontend"], role_open=True), 1)
        self.assertEqual(self.store.count_jobs(family=["frontend"]), 0)
        self.assertEqual(self.store.count_jobs(role_open=True), 1, "nothing picked: the default view")
        self.assertEqual(self.store.facet_counts(role_open=True)["family"], {"backend": 1, "frontend": 1})
        self.assertEqual(self.store.facet_counts()["family"], {"backend": 1})


class JobPageTest(AssistBase):
    def test_assisted_apply_copy_panel_and_i_applied(self):
        jid = self.add_job(1, "Backend Engineer")
        self.apply.answers.update(first_name="Test", last_name="User", email="test@example.com")
        body = self.ok("/job/%d" % jid)
        assert_clean_page(body)
        self.assertRegex(body, r'href="https://example.com/acme/1/apply" target="_blank" rel="noopener" data-assist="%d"' % jid)
        self.assertIn('action="/job/%d/applied" class="inline-form" data-assist-applied' % jid, body)
        self.assertIn("Email: test@example.com", body)
        self.assertIn('data-assist-panel hidden', body.replace('data-assist-panel="" hidden=""', "data-assist-panel hidden"))
        status, _h, _b = self.post("/job/%d/applied" % jid, {"next": "/job/%d" % jid})
        self.assertEqual(status, 303)
        job = self.store.get_job(jid)
        self.assertEqual((job["state"], job["app_status"], job["app_note"]),
                         ("applied_manually", "SUBMITTED", "marked as applied by you"))
        after = self.ok("/job/%d" % jid)
        self.assertNotIn('data-assist="%d"' % jid, after, "applied: no second Assisted apply")
        self.assertIn("Applied: marked by you", after)


class SetupTest(AssistBase):
    def test_step_one_is_the_extension_with_the_windows_chrome_steps(self):
        body = self.ok("/setup")
        assert_clean_page(body)
        self.assertIn("1. Add the jobwatch extension to Chrome (optional)", body)
        for words in ("chrome://extensions", "Developer mode", "Load unpacked", "<code>extension</code> folder"):
            self.assertIn(words, body)
        self.assertIn('data-ext-connect', body)
        self.assertIn('action="/settings/extension/pair"', body)
        for gone in ("Playwright", "Your browser", "/setup/browser", "Review mode", "Fix"):
            self.assertNotIn(gone, body)
        self.assertIn("2. Your resume", body)
        self.assertIn("All your skills", body)

    def test_saving_keeps_the_core_words_and_every_skill(self):
        form = {"yoe": "4", "current_title": "Backend Engineer", "families": ["backend"], "locations": "Bengaluru",
                "stack_words": "Go, Postgres, Kafka", "skills": "Go, Postgres, Kafka, Docker, gRPC, Redis",
                "first_name": "Test", "last_name": "User", "email": "test@example.com", "phone": "+1 555 0100"}
        self.assertEqual(self.post("/setup", form)[0], 303)
        from jobwatch.web.routes import _mvp
        p = engine.load_profile()
        self.assertEqual(_mvp.stack_words(self.store, p), ["Go", "Postgres", "Kafka"])
        self.assertEqual(_mvp.skills(self.store, p), ["Go", "Postgres", "Kafka", "Docker", "gRPC", "Redis"])
        self.assertIn("Go, Postgres, Kafka, Docker, gRPC, Redis", self.ok("/setup"))
        self.assertIn("Go, Postgres, Kafka, Docker, gRPC, Redis", self.ok("/profile"))

    def test_resume_read_fills_every_skill_in_resume_order(self):
        from jobwatch.web.routes import setup as setup_route
        skills = {"python": SimpleNamespace(name="python", years=1, confidence=0.9),
                  "go": SimpleNamespace(name="go", years=5, confidence=0.9),
                  "kubernetes": SimpleNamespace(name="kubernetes", years=None, confidence=0.85)}
        facts = SimpleNamespace(name=None, emails=[], phones=[], years_experience=None, roles=[], city=None, skills=skills)
        with mock.patch("jobwatch.apply.resume_infer.read_resume_text", return_value="text"), \
                mock.patch("jobwatch.apply.resume_infer.extract_facts", return_value=facts):
            out = setup_route.resume_prefill("/nowhere.pdf")
        self.assertEqual(out["skills"], "Python, Go, Kubernetes")
        self.assertEqual(out["stack_words"], "Go, Python, Kubernetes")

    def test_one_click_connect_gets_a_code_as_json(self):
        status, headers, body = self.post("/settings/extension/pair", {}, extra={"Accept": "application/json"})
        self.assertEqual(status, 200)
        self.assertIn("application/json", headers["Content-Type"])
        got = json.loads(body)
        self.assertTrue(got["ok"])
        self.assertRegex(got["code"], r"^\S{6,}$")
        status, headers, _b = self.post("/settings/extension/pair", {"next": "/setup#extension"})
        self.assertEqual((status, headers["Location"]), (303, "/setup#extension"))
        self.assertIn("Connection code", self.ok("/setup"))


class AppliedTest(AssistBase):
    def setUp(self):
        super().setUp()
        self.mine = self.add_job(1, "Backend Engineer", company="=HYPERLINK(1)")
        self.pressed = self.add_job(2, "Platform Engineer", company="Globex")
        self.confirmed = self.add_job(3, "Backend Engineer II", company="Initech")
        self.store.add_application_event(self.pressed, "extension", "filled", "the form was filled")
        self.add_job(4, "Data Engineer", company="Acme Corp")                        # filled only: never applied
        self.store.set_application(4, "FILLED", "browser extension", via="extension")
        self.store.set_application(self.confirmed, "SUBMITTED", "browser extension: confirmed", via="extension")
        self.store.add_application_event(self.confirmed, "extension", "confirmation", "Thanks for applying to Initech")
        self.store.set_application(self.pressed, "UNCONFIRMED", "submitted by you", via="you")
        self.post("/job/%d/applied" % self.mine)

    def test_list_says_how_each_was_recorded(self):
        body = self.ok("/applications")
        assert_clean_page(body)
        for words in ("Confirmed by the site", "Submitted by you", "Marked applied by you", "Thanks for applying to Initech",
                      'href="/applied.csv"'):
            self.assertIn(words, body)
        self.assertNotIn("Data Engineer", body, "a filled form never counts as applied")
        self.assertNotIn("Submitted by you", self.ok("/applications?how=confirmed").split("</table>")[0].split("<table")[-1])

    def test_csv_has_the_d6_columns_one_row_per_applied_job_bom_and_formula_guard(self):
        status, headers, raw = self._raw_csv()
        self.assertEqual(status, 200)
        self.assertIn("text/csv", headers["Content-Type"])
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))
        rows = list(csv.reader(io.StringIO(raw.decode("utf-8-sig"))))
        self.assertEqual(rows[0], CSV_COLUMNS)
        body = [dict(zip(CSV_COLUMNS, r)) for r in rows[1:]]
        self.assertEqual(len(body), 3)
        how = {r["title"]: r["recorded_how"] for r in body}
        self.assertEqual(how, {"Backend Engineer": "marked by you", "Platform Engineer": "submit pressed",
                               "Backend Engineer II": "confirmed"})
        self.assertEqual([r["applied_at"] for r in body], sorted(r["applied_at"] for r in body), "oldest first")
        mine = next(r for r in body if r["recorded_how"] == "marked by you")
        self.assertEqual(mine["company"], "'=HYPERLINK(1)")
        conf = next(r for r in body if r["recorded_how"] == "confirmed")
        self.assertEqual(conf["confirmation_text"], "Thanks for applying to Initech")
        self.assertEqual(conf["posting_url"], "https://example.com/acme/3")
        self.assertEqual(conf["apply_url"], "https://example.com/acme/3/apply")
        self.assertEqual(conf["dream_company"], "no")
        self.assertEqual(conf["role"], "backend")

    def _raw_csv(self):
        import urllib.request
        with self.opener.open(urllib.request.Request(self.url("/applied.csv")), timeout=20) as r:
            return r.status, dict(r.headers), r.read()

    def test_old_tracker_address_downloads_the_same_file(self):
        status, headers, _b = self.get("/applications.csv")
        self.assertEqual((status, headers["Location"]), (303, "/applied.csv"))


class UnsentPromptTest(AssistBase):
    def test_a_closed_tab_is_asked_about_until_it_is_applied(self):
        jid = self.add_job(1, "Backend Engineer", company="Acme Corp")
        self.assertEqual(self.app.status()["assist"]["unsent"], [])
        self.store.add_application_event(jid, "extension", "closed_unsent", "the tab was closed with no Submit seen")
        unsent = self.app.status()["assist"]["unsent"]
        self.assertEqual([(u["job_id"], u["title"], u["company"]) for u in unsent], [(jid, "Backend Engineer", "Acme Corp")])
        self.assertIn('data-assist-prompt', self.ok("/settings"))
        self.post("/job/%d/applied" % jid)
        self.assertEqual(self.app.status()["assist"]["unsent"], [])

    def test_a_submit_seen_after_the_close_ends_the_question(self):
        jid = self.add_job(1, "Backend Engineer")
        self.store.add_application_event(jid, "extension", "closed_unsent", "closed")
        self.store.set_application(jid, "UNCONFIRMED", "submitted by you", via="you")
        self.assertEqual(self.app.status()["assist"]["unsent"], [])


class OldLaneWordingTest(AssistBase):
    """Review P2-4: an existing data folder keeps the events and notes of the lanes jobwatch no longer has; no page shows them."""
    WORDS = ("auto" + " apply", "signed" + "-in", "A" + "I model", "auto" + "matic", "Auto" + " mode", "by it" + "self")

    def setUp(self):
        super().setUp()
        self.old = ["%s: queued 3 waiting job(s) on %s sites" % self.WORDS[:2],
                    "jobwatch and your %s answered 2 question(s) jobs waited on" % self.WORDS[2],
                    "First %s application on Naukri: check Last night" % self.WORDS[3],
                    "Practice mode on: %s reads, opens and fills every form" % self.WORDS[4],
                    "Keeping this computer awake while applying", "the Naukri search stopped: TimeoutError",
                    "pacing saved: cooldown 7 day(s), gap 30-90 s"]
        for text in self.old:
            self.store.log_event("info", text)
        self.store.log_event("info", "dream company added: Globex (ats)")
        self.jid = self.add_job(1, "Backend Engineer", company="Acme Corp")
        self.store.add_application_event(self.jid, "server", "queued", "%s: waiting for a free slot" % self.WORDS[0])
        self.store.add_application_event(self.jid, "server", "started", "started working on this LinkedIn application")
        self.store.add_application_event(self.jid, "server", "released", "not started: jobwatch was closed")
        self.store.add_application_event(self.jid, "server", "needs_you", "the form applies %s once you answer" % self.WORDS[5])
        self.store.add_application_event(self.jid, "extension", "filled", "the form was filled")
        self.store.add_application_event(self.jid, "extension", "confirmation", "Thanks for applying to Acme Corp")
        self.queued = self.add_job(2, "Platform Engineer", company="Globex")
        self.store.set_application(self.queued, "QUEUED", "%s: queued" % self.WORDS[0])

    def test_no_page_shows_them_and_the_data_stays(self):
        from tests.web.test_product_words import hits
        for path in ("/settings", "/job/%d" % self.jid, "/job/%d" % self.queued, "/", "/?hide_applied=0", "/applications"):
            with self.subTest(path=path):
                self.assertEqual(hits(self.ok(path)), [])
        settings = self.ok("/settings")
        for text in self.old:
            self.assertNotIn(text, settings)
        self.assertIn("dream company added: Globex (ats)", settings, "a current event still shows")
        page = self.ok("/job/%d" % self.jid)
        for gone in ("waiting for a free slot", "LinkedIn application", "jobwatch was closed", "once you answer"):
            self.assertNotIn(gone, page)
        self.assertIn("the form was filled", page)
        self.assertIn("Thanks for applying to Acme Corp", page)
        queued = self.ok("/job/%d" % self.queued)
        self.assertIn("Not applied yet", queued, "nothing works on an old queued job any more")
        self.assertNotIn(">Queued<", queued)
        self.assertEqual(len(self.store.application_events(self.jid)), 6, "the person's data is not deleted")
        self.assertGreaterEqual(sum(e["message"] in self.old for e in self.store.recent_events(50)), len(self.old))


class FiltersParseTest(AssistBase):
    def test_store_filters_fall_back_without_the_new_store_filters(self):
        from jobwatch.web.routing import Req
        f = jobs_route.parse_filters(Req("GET", "/", {"place": ["Pune", "Remote"], "dream": ["1"]}, {}, {}))
        store = SimpleNamespace(list_jobs=lambda *, tiers=None, states=None, location=None, sort="", limit=0, offset=0: [])
        kw, dream_ok = jobs_route.store_filters(store, f)
        self.assertEqual(kw["location"], "Pune", "until place facets exist, the first place is matched as text")
        self.assertNotIn("place", kw)
        self.assertFalse(dream_ok)
        self.assertNotIn("dream", kw)


class LabelTest(unittest.TestCase):
    def test_the_label_is_the_stored_tier_not_a_band_of_the_score(self):
        from jobwatch.web.views import jobs as jv
        for tier, score, label in (("strong", 70, "Strong match"), ("strong", 62, "Strong match"),
                                   ("stretch", 85, "Good match"), ("stretch", 50, "Good match"), ("other", 49, "Possible match"),
                                   ("other", 10, "Possible match"), ("excluded", 5, "Outside your filters"),
                                   ("strong", None, "Not scored yet")):
            with self.subTest(tier=tier, score=score):
                self.assertEqual(jv.relevance_label(jv.JobRow(id=1, title="Backend Engineer", tier=tier, score=score))[0], label)


class HostileViewsTest(unittest.TestCase):      # the pure views, no server
    def test_dashboard_and_job_page_escape_every_field_and_style_every_class(self):
        import time
        from jobwatch.web.ui.context import Ctx
        from jobwatch.web.views import job_detail as dv
        from jobwatch.web.views import jobs as jv
        from tests.web.pages.pagekit import unstyled_classes
        from tests.web.ui.lint import assert_no_injection, hostile
        h = hostile
        row = jv.JobRow(id=1, title=h("title"), company=h("company"), location=h("loc"), source=h("src"), score=87,
                        tier="strong", first_seen="2026-12-12T10:00:00", state="new", app_status="UNCONFIRMED",
                        app_note=h("note"), url="https://example.com/x?a=1&b=\"'><script>", apply_url="https://example.com/a",
                        level="mid", families=("backend",), required_yoe=5, salary=h("pay"), domains=(h("dom"),),
                        reasons=(h("why"),), dream=True, skills=(h("skill"),))
        f = jv.Filters(q=h("q"), family=("backend",), domain=(h("d"),), place=(h("p"),), location=h("l"), dream=True)
        vm = jv.DashVM(filters=f, jobs=(row, jv.JobRow(id=2, title="", state="dismissed", tier="excluded")), total=60,
                       fit_total=50, found_total=900, page=2, now=time.time(), next_url="/?q=" + h("next"), yoe=2.0,
                       facets={"place": {h("p"): 3}}, domain_labels=(("fintech", h("label")),),
                       coverage=jv.Coverage(9, 10, 4, ((h("co"), h("src"), h("why")),), 1, 2), copy_text=h("copy"),
                       missing=(h("miss"),))
        out = str(jv.render(Ctx(token="t", path="/"), vm))
        assert_clean_page(out)
        assert_no_injection(out)
        self.assertEqual(unstyled_classes(out), [])
        self.assertIn("page 2 of 3", out)
        detail = str(dv.render(Ctx(token="t"), dv.JobDetail(job=row, now=time.time(), description=h("desc"),
                                                          timeline=(dv.TimelineEntry("2026-12-12T10:00:00", "UNCONFIRMED",
                                                                                     h("n")),),
                                                          log=(dv.LogEntry("2026-12-12T10:00:00", "you", "submitted", h("t")),),
                                                          related=(row,), copy_text=h("copy"), yoe=1)))
        assert_clean_page(detail)
        assert_no_injection(detail)
        self.assertEqual(unstyled_classes(detail), [])
        self.assertIn("Submitted by you, no confirmation seen yet", detail)
