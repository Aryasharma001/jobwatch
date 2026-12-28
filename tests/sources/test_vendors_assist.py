"""Pinpoint, Keka, Freshteam, Jobvite, JazzHR and Zoho Recruit listings: recorded answer SHAPES (neutral data, recorded 2026-12-28)
-> Job rows, the public address each adapter reads, links recognised when pasted, and Zoho Recruit staying alert only. No network."""
from __future__ import annotations

import unittest
from unittest import mock

import jobwatch.sources as S
from jobwatch import sites
from jobwatch.apply import forms, runner
from jobwatch.models import Company
from jobwatch.sources import ats_freshteam, ats_jazzhr, ats_jobvite, ats_keka, ats_pinpoint, ats_zohorecruit, leads
from tests.sources._util import load

ACME = Company("Acme Corp", "x", "acme")


class ListingParse(unittest.TestCase):
    def test_pinpoint(self):
        jobs = ats_pinpoint.parse(load("pinpoint.json"), "acme", "Acme Corp")
        self.assertEqual([j.id for j in jobs], ["00000000-0000-4000-8000-00000000000%d" % i for i in (1, 2, 3)])
        j = jobs[0]
        self.assertEqual((j.source, j.title, j.location), ("pinpoint", "Software Engineer", "Springfield, UK"))
        self.assertEqual(j.url, "https://acme.pinpointhq.com/en/postings/00000000-0000-4000-8000-000000000001")
        self.assertEqual(forms.apply_url(j), j.url + "/applications/new")
        self.assertIn("placeholder description", j.description)
        self.assertIn("Python or Go", j.description)
        self.assertEqual((jobs[1].location, jobs[1].remote), ("London, UK (remote)", True))
        self.assertFalse(jobs[2].remote)

    def test_keka(self):
        jobs = ats_keka.parse(load("keka.json"), "acme", "Acme Corp")
        self.assertEqual([j.id for j in jobs], ["20001", "20002"])
        j = jobs[0]
        self.assertEqual((j.title, j.location, j.posted), ("Senior Software Engineer", "Pune, India", "2026-12-15T09:11:51Z"))
        self.assertEqual(j.url, "https://acme.keka.com/careers/jobdetails/20001")
        self.assertEqual(forms.apply_url(j), "https://acme.keka.com/careers/applyjob/20001")
        self.assertEqual(j.salary, "INR 10,00,000.00 - 20,00,000.00")
        self.assertEqual(jobs[1].location, "Bengaluru, India; Remote office")
        self.assertEqual((jobs[1].posted, jobs[1].salary), ("", ""))        # the year-1 placeholder date and a 0 - 0 range

    def test_freshteam(self):
        jobs = ats_freshteam.parse(load("freshteam.json"), "acme", "Acme Corp")
        self.assertEqual([j.id for j in jobs], ["TESTJOB0001", "TESTJOB0002"])  # the deleted posting is dropped
        j = jobs[0]
        self.assertEqual((j.location, j.remote, j.posted), ("Pune, India (remote)", True, "2025-07-04T15:35:02Z"))
        self.assertEqual(j.url, "https://acme.freshteam.com/jobs/TESTJOB0001/software-engineer-remote")
        self.assertEqual(forms.apply_url(j), j.url + "#applicant-form")
        self.assertEqual(jobs[1].location, "Pune, India")

    def test_jobvite(self):
        jobs = ats_jobvite.parse(load("jobvite.html"), "acme", "Acme Corp")
        self.assertEqual([(j.id, j.title, j.location) for j in jobs], [
            ("TESTJOB1", "Software Engineer", "Springfield, New Jersey"), ("TESTJOB2", "Senior AI Engineer", "Remote"),
            ("TESTJOB3", "Sr. DevOps Engineer", "Springfield, New Jersey"), ("TESTJOB4", "Finance Analyst", "Springfield, Ohio")])
        self.assertEqual(jobs[0].url, "https://jobs.jobvite.com/acme/job/TESTJOB1")
        self.assertEqual(forms.apply_url(jobs[0]), jobs[0].url + "/apply")
        self.assertTrue(jobs[1].remote)
        self.assertEqual(ats_jobvite.parse(load("jobvite.html"), "other", "Other"), [])     # links of another career site

    def test_jazzhr(self):
        jobs = ats_jazzhr.parse(load("jazzhr.html"), "acme", "Acme Corp")
        self.assertEqual([(j.id, j.title, j.location) for j in jobs], [
            ("TESTJOB001", "Software Engineer", "Austin, TX"), ("TESTJOB002", "Software Engineer", "Remote"),
            ("TESTJOB003", "Accounting Specialist", "Springfield, ST")])           # another board's link is not this board's job
        self.assertEqual(jobs[0].url, "https://acme.applytojob.com/apply/TESTJOB001/Software-Engineer")
        self.assertEqual(forms.apply_url(jobs[0]), jobs[0].url)
        self.assertTrue(jobs[1].remote)

    def test_zohorecruit(self):
        jobs = ats_zohorecruit.parse(load("zohorecruit.xml"), "acme", "Acme Corp")
        self.assertEqual([j.id for j in jobs], ["100000000000000001", "100000000000000002", "100000000000000003"])
        j = jobs[0]
        self.assertEqual(j.url, "https://acme.zohorecruit.com/jobs/Careers/100000000000000001/Senior-Software-Developer")
        self.assertEqual((j.location, j.remote, j.posted), ("Remote Ontario Canada", True, "2026-12-22T20:00:00Z"))
        self.assertIn("placeholder description", j.description)
        self.assertEqual(jobs[2].location, "")
        self.assertEqual(ats_zohorecruit.parse(load("zohorecruit_empty.txt"), "acme", "Acme Corp"), [])
        self.assertEqual(forms.apply_url(j), "")


class Endpoints(unittest.TestCase):
    def test_each_adapter_reads_one_public_address(self):
        cases = [(ats_pinpoint, "jget", "https://acme.pinpointhq.com/postings.json", {"data": []}),
                 (ats_keka, "jget", "https://acme.keka.com/careers/api/jobs/default/active", []),
                 (ats_freshteam, "jget", "https://acme.freshteam.com/hire/widgets/jobs.json", {"jobs": []}),
                 (ats_jobvite, "tget", "https://jobs.jobvite.com/acme/jobs", ""),
                 (ats_jazzhr, "tget", "https://acme.applytojob.com/apply", ""),
                 (ats_zohorecruit, "tget", "https://acme.zohorecruit.com/jobs/Careers/rss", "")]
        for mod, fn, url, empty in cases:
            with self.subTest(source=mod.NAME), mock.patch.object(mod, fn, return_value=empty) as get:
                self.assertEqual(mod.fetch(ACME), [])
            self.assertEqual(get.call_args_list, [mock.call(url)])

    def test_an_unknown_board_is_a_plain_source_error(self):
        with mock.patch.object(ats_freshteam, "jget", side_effect=ValueError("Expecting value")):
            with self.assertRaises(S.SourceError) as cm:
                S.fetch_company(Company("Acme Corp", "freshteam", "acme"))
        self.assertIn("freshteam/acme", str(cm.exception))


class Registration(unittest.TestCase):
    def test_registered_with_applyable_flags_matching_the_fillers(self):
        for name in ("pinpoint", "keka", "freshteam", "jobvite", "jazzhr", "zohorecruit"):
            self.assertIn(name, S.ATS)
        self.assertEqual(set(S.APPLYABLE), set(forms.APPLY_SOURCES))
        self.assertFalse(ats_zohorecruit.INFO.applyable)
        for name in ("pinpoint", "keka", "freshteam", "zohorecruit"):
            self.assertIn(name, S._SLUG_ATS)
        for name in ("jobvite", "jazzhr"):
            self.assertNotIn(name, S._SLUG_ATS)

    def test_pasted_links_are_recognised(self):
        cases = {"https://acme.pinpointhq.com/en/postings/00000000-0000-4000-8000-000000000001": "pinpoint",
                 "https://acme.keka.com/careers/jobdetails/20001": "keka",
                 "https://acme.freshteam.com/jobs/TESTJOB0001/software-engineer": "freshteam",
                 "https://jobs.jobvite.com/acme/job/TESTJOB1": "jobvite",
                 "https://acme.applytojob.com/apply/TESTJOB001/Software-Engineer": "jazzhr",
                 "https://acme.zohorecruit.com/jobs/Careers/100000000000000001/Senior-Software-Developer": "zohorecruit"}
        for url, ats in cases.items():
            with self.subTest(url=url):
                got = leads.parse_job_url(url)
                self.assertEqual(got[:2], (ats, "acme"))
                self.assertTrue(got[2])

    def test_a_pasted_posting_link_resolves_to_that_posting(self):
        board = ats_keka.parse(load("keka.json"), "acme", "Acme Corp")
        with mock.patch.object(S, "fetch_company", return_value=board):
            got = S.resolve_lead("https://acme.keka.com/careers/applyjob/20002")
        self.assertEqual([j.id for j in got], ["20002"])


class ZohoRecruitIsAlertOnly(unittest.TestCase):
    JOB = {"source": "zohorecruit", "token": "acme", "job_id": "100000000000000001",
           "url": "https://acme.zohorecruit.com/jobs/Careers/100000000000000001/Senior-Software-Developer"}

    def test_the_runner_never_opens_its_form(self):
        verdict, why = runner.preflight(self.JOB)
        self.assertEqual(verdict, "alert")
        self.assertIn("opens only after a click on the company's page; jobwatch does not click Apply", why)
        self.assertIn(self.JOB["url"], why)
        self.assertNotIn("zohorecruit", forms.APPLY_SOURCES)

    def test_the_where_jobwatch_applies_table_says_alert_only_with_the_reason(self):
        row = next(r for r in sites.site_levels() if "zohorecruit" in r.sources)
        self.assertEqual((row.label, row.level), ("Zoho Recruit", sites.ALERT))
        self.assertIn("jobwatch does not click Apply", row.notes)
        self.assertEqual(sites.for_job(self.JOB).level, sites.ALERT)


if __name__ == "__main__":
    unittest.main()
