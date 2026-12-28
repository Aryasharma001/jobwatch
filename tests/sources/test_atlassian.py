"""Atlassian's public careers list: recorded page SHAPES (neutral data, recorded 2026-12-28) -> Job rows, the descriptions, the
registry entry, pasted links, and the alert-only answer. No network unless JOBWATCH_LIVE=1."""
from __future__ import annotations

import json
import os
import re
import unittest
from pathlib import Path
from unittest import mock

import jobwatch.sources as S
from jobwatch import engine, matching, net, sessions, sites
from jobwatch.apply import forms, runner
from jobwatch.models import Company, Job, Profile
from jobwatch.sources import ats_atlassian, leads
from tests.sources._util import load
from tests.web.test_sessions_engine import Wiring

BOARD = Company("Atlassian", "atlassian", "atlassian")
LIVE = unittest.skipUnless(os.environ.get("JOBWATCH_LIVE"), "set JOBWATCH_LIVE=1 to hit the real careers page")
ROOT = Path(__file__).resolve().parents[2]


def board_jobs():
    return ats_atlassian.parse(load("atlassian_careers.html"), "atlassian", "Atlassian")


class ListParse(unittest.TestCase):
    def test_rows_become_jobs(self):
        jobs = board_jobs()
        self.assertEqual([j.id for j in jobs], ["10001", "10002", "10003", "10004", "10005"])   # the repeated row is read once
        j = jobs[0]
        self.assertEqual((j.source, j.company, j.token), ("atlassian", "Atlassian", "atlassian"))
        self.assertEqual((j.title, j.location), ("Senior Backend Engineer", "Bengaluru or Remote"))
        self.assertEqual(j.url, "https://www.atlassian.com/company/careers/details/10001")
        self.assertEqual(j.apply_url, j.url)
        self.assertEqual((j.posted, j.description), ("", None))

    def test_titles_are_plain_text(self):
        self.assertEqual(board_jobs()[1].title, "Staff Software Engineer & Tech Lead")

    def test_locations_stay_readable_and_repeats_collapse(self):
        loc = {j.id: (j.location, j.remote) for j in board_jobs()}
        self.assertEqual(loc["10001"], ("Bengaluru or Remote", True))
        self.assertEqual(loc["10002"], ("Remote", True))
        self.assertEqual(loc["10003"], ("Remote", True))
        self.assertEqual(loc["10004"], ("", False))
        self.assertEqual(loc["10005"], ("Sydney or Remote", True))

    def test_a_page_without_rows_has_no_jobs(self):
        self.assertEqual(ats_atlassian.parse("", "atlassian", "Atlassian"), [])
        self.assertEqual(ats_atlassian.parse("<html><body>Hello</body></html>", "atlassian", "Atlassian"), [])

    def test_the_matcher_reads_both_places_of_an_or_location(self):
        job = board_jobs()[0]
        for remote_ok in (True, False):
            status, _ = matching._location_status(job, Profile(locations=["India"], allow_remote=remote_ok))
            self.assertEqual(status, "ok", remote_ok)
        sydney = board_jobs()[4]
        self.assertEqual(matching._location_status(sydney, Profile(locations=["India"], allow_remote=True))[0], "ok")
        self.assertEqual(matching._location_status(sydney, Profile(locations=["India"], allow_remote=False))[0], "mismatch")
        self.assertEqual(matching._location_status(sydney, Profile(locations=["Sydney"], allow_remote=False))[0], "ok")


class WhereItApplies(unittest.TestCase):
    """The careers page sends each application to an iCIMS tenant: that address is the job's apply address once it is known."""
    DATA = ('<script>{"careersGallery":[{"fields":{"applyUrl":"https://careers-americas.icims.com/jobs/10001/senior-backend-'
            'engineer/job?mode=apply","category":"Engineering","id":"10001"}},{"fields":{"applyUrl":"https://globalcareers-'
            'acme.icims.com/jobs/10003/principal-frontend-engineer/job?mode=apply","id":"10003"}}]}</script>')

    def test_the_lists_page_data_gives_the_apply_address(self):
        jobs = {j.id: j for j in ats_atlassian.parse(load("atlassian_careers.html") + self.DATA, "atlassian", "Atlassian")}
        self.assertEqual(jobs["10001"].apply_url,
                         "https://careers-americas.icims.com/jobs/10001/senior-backend-engineer/job?mode=apply")
        self.assertEqual(jobs["10003"].apply_url,
                         "https://globalcareers-acme.icims.com/jobs/10003/principal-frontend-engineer/job?mode=apply")
        self.assertEqual(jobs["10002"].apply_url, jobs["10002"].url)    # not in the data: the posting itself

    def test_reading_the_posting_finds_it_inside_the_outage_forms_link(self):
        job = board_jobs()[0]
        self.assertEqual(job.apply_url, job.url)
        with mock.patch.object(ats_atlassian, "tget", return_value=load("atlassian_detail.html")):
            S.get_description(job)
        self.assertEqual(job.apply_url, "https://careers-americas.icims.com/jobs/10001/senior-backend-engineer/job?mode=apply")
        encoded = ('<a href="https://forms.example.com/viewform?entry.1=https%3A%2F%2Fcareers-americas.icims.com%2Fjobs%2F10001'
                   '%2Fsenior-backend-engineer%2Fjob%3Fmode%3Dapply">Apply for this job</a>')
        self.assertEqual(ats_atlassian.apply_urls(encoded)["10001"],
                         "https://careers-americas.icims.com/jobs/10001/senior-backend-engineer/job?mode=apply")

    def test_another_postings_address_is_not_taken(self):
        job = board_jobs()[1]                       # 10002: the detail page names 10001 only
        with mock.patch.object(ats_atlassian, "tget", return_value=load("atlassian_detail.html")):
            S.get_description(job)
        self.assertEqual(job.apply_url, job.url)

    def test_a_careers_page_that_applies_elsewhere_is_no_site_until_the_real_address_is_known(self):
        careers = "https://www.atlassian.com/company/careers/details/10001"
        icims = "https://careers-americas.icims.com/jobs/10001/senior-backend-engineer/job?mode=apply"
        job = {"source": "atlassian", "url": careers, "apply_url": careers}
        self.assertEqual((sessions.site_for_job(job), sessions.address(job)), ("", ""))
        job["apply_url"] = icims
        self.assertEqual((sessions.site_for_job(job), sessions.address(job)), ("host:careers-americas.icims.com", icims))
        job["apply_url"] = "https://jobs.acme.example/apply/1"          # not where that careers page sends applications
        self.assertEqual(sessions.site_for_job(job), "")

    def test_then_its_site_is_that_tenant_and_until_then_none(self):
        job = board_jobs()[0]
        self.assertEqual(sessions.site_for_job(job), "")
        with mock.patch.object(ats_atlassian, "tget", return_value=load("atlassian_detail.html")):
            S.get_description(job)
        self.assertEqual(sessions.site_for_job(job), "host:careers-americas.icims.com")


class NoSignInToTheCareersPage(Wiring):
    """Its jobs are alert only until the real application address is known: nobody is asked to sign in to the careers page."""

    def test_its_jobs_ask_nobody(self):
        for i in range(1, 4):
            url = "https://www.atlassian.com/company/careers/details/%d" % (10000 + i)
            j = Job("atlassian", "Acme Corp", "atlassian", str(10000 + i), "Backend Engineer", "Bengaluru", url, url)
            self.store.upsert_jobs([j], [self.match.score(j, None)])
        self.assertEqual(sessions.pending(self.store, every=True), [])
        self.assertEqual(engine.session_alerts(self.store, force=True), [])


class Fetch(unittest.TestCase):
    def test_one_request_to_the_public_list(self):
        with mock.patch.object(ats_atlassian, "tget", return_value=load("atlassian_careers.html")) as get:
            jobs = S.fetch_company(BOARD)
        self.assertEqual(get.call_args_list, [mock.call("https://www.atlassian.com/company/careers/all-jobs")])
        self.assertEqual(len(jobs), 5)
        self.assertTrue(all(j.company == "Atlassian" and j.apply_url for j in jobs))

    def test_a_list_with_no_rows_is_an_error_not_an_empty_board(self):
        with mock.patch.object(ats_atlassian, "tget", return_value="<html>changed</html>"):
            with self.assertRaises(S.SourceError) as cm:
                S.fetch_company(BOARD)
        self.assertIn("layout", str(cm.exception))

    def test_an_http_error_is_a_plain_source_error(self):
        with mock.patch.object(ats_atlassian, "tget", side_effect=net.HttpError(503, "u")):
            with self.assertRaises(S.SourceError) as cm:
                S.fetch_company(BOARD)
        self.assertIn("503", str(cm.exception))

    def test_the_big_page_fits_the_response_cap(self):
        self.assertGreaterEqual(net.MAX_RESPONSE_BYTES, 4_000_000)   # the real page is about 1.8 MB


class Description(unittest.TestCase):
    def job(self):
        return board_jobs()[0]

    def text(self):
        with mock.patch.object(ats_atlassian, "tget", return_value=load("atlassian_detail.html")) as get:
            text = S.get_description(self.job())
        self.assertEqual(get.call_args_list, [mock.call("https://www.atlassian.com/company/careers/details/10001")])
        return text

    def test_the_posting_text_only(self):
        text = self.text()
        self.assertTrue(text.startswith("Acme Corp builds tools for teams."))
        self.assertIn("We're looking for a backend engineer to design & ship services.", text)
        self.assertIn("Design and build Java services.", text)
        self.assertIn("5+ years of backend experience.", text)
        self.assertIn("Experience with Kubernetes.", text)
        self.assertNotIn("<", text)

    def test_no_notice_header_or_trailer(self):
        text = self.text()
        for noise in ("outage", "Apply for this job", "Talent Community", "Footer text", "icims", "Engineering | Bengaluru"):
            self.assertNotIn(noise, text)

    def test_a_page_without_the_body_gives_nothing(self):
        with mock.patch.object(ats_atlassian, "tget", return_value="<main><h1>Title</h1></main>"):
            self.assertEqual(S.get_description(self.job()), "")

    def test_gone_and_blocked_answers_reach_the_caller(self):
        for status in (403, 404, 410, 429):
            with self.subTest(status=status), mock.patch.object(ats_atlassian, "tget", side_effect=net.HttpError(status, "u")):
                with self.assertRaises(net.HttpError) as cm:
                    S.get_description(self.job())
                self.assertEqual(cm.exception.status, status)

    def test_other_failures_give_an_empty_text(self):
        with mock.patch.object(ats_atlassian, "tget", side_effect=net.HttpError(500, "u")):
            self.assertEqual(S.get_description(self.job()), "")

    def test_a_fetched_description_is_not_fetched_again(self):
        job = self.job()
        job.description = "already here"
        with mock.patch.object(ats_atlassian, "tget") as get:
            self.assertEqual(S.get_description(job), "already here")
        get.assert_not_called()


class Registration(unittest.TestCase):
    def test_registered_alert_only(self):
        self.assertIn("atlassian", S.ATS)
        self.assertEqual((ats_atlassian.INFO.kind, ats_atlassian.INFO.applyable), ("ats", False))
        self.assertNotIn("atlassian", S.APPLYABLE)
        self.assertNotIn("atlassian", forms.APPLY_SOURCES)
        self.assertIn("atlassian", S.list_sources())

    def test_the_company_name_finds_the_board_without_probing(self):
        for text in ("Atlassian", " atlassian "):
            with self.subTest(text=text), mock.patch.object(net, "http_get", side_effect=AssertionError("no request")):
                found = S.detect(text)
            self.assertEqual([(c.name, c.ats, c.token) for c in found], [("Atlassian", "atlassian", "atlassian")])

    def test_resolve_company_reads_the_list(self):
        with mock.patch.object(ats_atlassian, "tget", return_value=load("atlassian_careers.html")):
            found = S.resolve_company("Atlassian")
        self.assertEqual([(c.ats, c.token) for c in found], [("atlassian", "atlassian")])

    def test_a_title_at_the_company_resolves_to_its_posting(self):
        with mock.patch.object(ats_atlassian, "tget", return_value=load("atlassian_careers.html")):
            got = S.resolve_lead("Senior Backend Engineer at Atlassian")
        self.assertEqual(got[0].id, "10001")

    def test_pasted_links_are_recognised(self):
        cases = {"https://www.atlassian.com/company/careers/details/10001": ("atlassian", "atlassian", "10001"),
                 "https://atlassian.com/company/careers/details/10001/": ("atlassian", "atlassian", "10001"),
                 "www.atlassian.com/company/careers/details/10001": ("atlassian", "atlassian", "10001"),
                 "https://www.atlassian.com/company/careers/all-jobs": ("atlassian", "atlassian", "")}
        for url, want in cases.items():
            with self.subTest(url=url):
                self.assertEqual(leads.parse_job_url(url), want)

    def test_other_links_are_not_taken_for_the_board(self):
        for url in ("https://www.atlassian.com/company/careers", "https://www.atlassian.com/company/careers/details/",
                    "https://www.atlassian.com/company/careers/details/abc", "https://www.atlassian.com/software",
                    "https://example.com/atlassian.com/company/careers/details/10001"):
            with self.subTest(url=url):
                self.assertIsNone(leads.parse_job_url(url))

    def test_a_pasted_posting_link_resolves_to_that_posting(self):
        with mock.patch.object(ats_atlassian, "tget", return_value=load("atlassian_careers.html")):
            got = S.resolve_lead("https://www.atlassian.com/company/careers/details/10003")
            gone = S.resolve_lead("https://www.atlassian.com/company/careers/details/99999")
            board = S.resolve_lead("https://www.atlassian.com/company/careers/all-jobs")
        self.assertEqual([(j.id, j.title) for j in got], [("10003", "Principal Frontend Engineer")])
        self.assertEqual(gone, [])
        self.assertTrue(board and all(j.source == "atlassian" for j in board))

    def test_the_url_pattern_finds_the_board_in_a_page_that_links_to_it(self):
        page = '<a href="https://www.atlassian.com/company/careers/details/10001">Apply</a>'
        with mock.patch.object(net, "http_get", return_value=page), \
                mock.patch.object(ats_atlassian, "tget", return_value=load("atlassian_careers.html")):
            found = S.detect("https://careers.example.com/jobs/1")
        self.assertIn(("atlassian", "atlassian"), [(c.ats, c.token) for c in found])


class RegistryEntry(unittest.TestCase):
    def test_the_registry_lists_it_with_matching_header_counts(self):
        data = json.loads(S.REGISTRY_PATH.read_text(encoding="utf-8"))
        self.assertIn({"name": "Atlassian", "ats": "atlassian", "token": "atlassian", "tier": "market"}, data["companies"])
        self.assertEqual(data["count"], len(data["companies"]))
        per_ats = {}
        for e in data["companies"]:
            per_ats[e["ats"]] = per_ats.get(e["ats"], 0) + 1
        self.assertEqual(data["per_ats"], dict(sorted(per_ats.items())))
        self.assertEqual(data["per_ats"]["atlassian"], 1)
        self.assertIn(("Atlassian", "atlassian", "atlassian"), [(c.name, c.ats, c.token) for c in S.market_companies()])

    def test_a_registry_rebuild_keeps_the_entry(self):
        lines = (ROOT / "scripts" / "candidates.txt").read_text(encoding="utf-8").splitlines()
        self.assertIn("Atlassian = atlassian:atlassian", [ln.strip() for ln in lines])


class AlertOnly(unittest.TestCase):
    JOB = Job("atlassian", "Atlassian", "atlassian", "10001", "Senior Backend Engineer", "Bengaluru or Remote",
              "https://www.atlassian.com/company/careers/details/10001", "https://www.atlassian.com/company/careers/details/10001")

    def test_the_runner_never_opens_a_form_and_says_why(self):
        verdict, why = runner.preflight(self.JOB)
        self.assertEqual(verdict, "alert")
        self.assertIn("iCIMS", why)
        self.assertIn(self.JOB.url, why)
        self.assertTrue(re.search(r"apply yourself", why))

    def test_the_where_jobwatch_applies_table_names_it(self):
        self.assertEqual(sites.label_of("atlassian"), "Atlassian careers")
        row = next(r for r in sites.site_levels() if "atlassian" in r.sources)
        self.assertEqual((row.label, row.level), ("Atlassian careers", sites.ALERT))
        self.assertIn("iCIMS", row.notes)
        self.assertEqual(sites.for_job(self.JOB.asdict()).level, sites.ALERT)


@LIVE
class Live(unittest.TestCase):
    def test_the_public_list_and_one_posting(self):
        jobs = S.fetch_company(BOARD)
        eng = [j for j in jobs if re.search(r"engineer|developer", j.title, re.I)]
        india = [j for j in eng if re.search(r"india|bengaluru|bangalore|remote", j.location, re.I)]
        print(f"\n  live atlassian {len(jobs)} postings, {len(eng)} engineer/developer titles, {len(india)} of them India or remote", end="")
        self.assertGreater(len(jobs), 20)
        self.assertEqual(len({j.id for j in jobs}), len(jobs))
        self.assertTrue(all(j.id.isdigit() and j.title and j.url.endswith("/details/" + j.id) for j in jobs))
        text = S.get_description(eng[0] if eng else jobs[0])
        print(f"; description {len(text)} characters", end="")
        self.assertGreater(len(text), 200)
        self.assertNotIn("<", text)


if __name__ == "__main__":
    unittest.main()
