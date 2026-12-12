"""Parse tests: recorded response SHAPES (fake data) -> normalised Job objects. No network."""
from __future__ import annotations

import unittest

from tests.sources._util import load
from jobwatch.sources import (ats_amazon, ats_ashby, ats_bamboohr, ats_breezy, ats_gem, ats_greenhouse, ats_lever, ats_personio, ats_radancy,
                              ats_recruitee, ats_rippling, ats_smartrecruiters, ats_teamtailor, ats_workable, ats_workday,
                              feed_himalayas, feed_hn, feed_jobicy, feed_remoteok, feed_remotive, feed_workingnomads, feed_wwr)
from jobwatch.sources._common import clean, iso, looks_engineering, relative_posted, remote_location


class AtsParse(unittest.TestCase):
    def test_greenhouse(self):
        jobs = ats_greenhouse.parse(load("greenhouse.json"), "acme", "Acme Corp")
        self.assertEqual([j.id for j in jobs], ["1001", "1002", "1003"])
        j = jobs[0]
        self.assertEqual((j.source, j.company, j.token, j.location), ("greenhouse", "Acme Corp", "acme", "Bengaluru, India"))
        self.assertEqual(j.apply_url, "https://job-boards.greenhouse.io/acme/jobs/1001")
        self.assertEqual(j.url, "https://boards.greenhouse.io/acme/jobs/1001")
        self.assertTrue(j.posted.startswith("2026-11-20"))      # first_published wins over updated_at
        self.assertEqual(j.key, "greenhouse:acme:1001")
        self.assertTrue(jobs[1].remote)
        self.assertEqual(jobs[2].location, "")                  # location: null must not crash

    def test_lever(self):
        jobs = ats_lever.parse(load("lever.json"), "acme", "Acme")
        self.assertEqual(len(jobs), 2)
        self.assertEqual(jobs[0].apply_url, "https://jobs.lever.co/acme/aaaa-1111/apply")
        self.assertEqual(jobs[1].apply_url, "https://jobs.lever.co/acme/bbbb-2222/apply")   # derived when applyUrl absent
        self.assertIn("3+ years", jobs[0].description)
        self.assertIn("Python", jobs[0].description)
        self.assertTrue(jobs[1].remote and not jobs[0].remote)
        self.assertEqual(jobs[0].location, "Hyderabad")
        self.assertTrue(jobs[0].posted.startswith("2026-"))

    def test_ashby_hides_unlisted_and_builds_apply_url(self):
        jobs = ats_ashby.parse(load("ashby.json"), "acme", "Acme")
        self.assertEqual(len(jobs), 1)
        j = jobs[0]
        self.assertEqual(j.location, "Bengaluru; Pune")
        self.assertEqual(j.apply_url, j.url + "/application")
        self.assertEqual(j.salary, "INR 20L - 35L")
        self.assertIn("2+ years", j.description)

    def test_rippling_merges_locations(self):
        jobs = ats_rippling.parse(load("rippling.json"), "acme", "Acme")
        self.assertEqual(len(jobs), 2)
        self.assertEqual(jobs[0].location, "Bengaluru, India; Pune, India")

    def test_radancy(self):
        jobs = ats_radancy.parse(load("radancy.xml"), "https://careers.example.com", "Example")
        self.assertEqual([j.id for j in jobs], ["REQ-77", "REF-1"])
        self.assertEqual(jobs[0].location, "Hyderabad, Telangana, India")
        self.assertEqual(jobs[0].posted, "2026-12-04T10:11:12")
        self.assertIn("5+ years", jobs[0].description)

    def test_smartrecruiters(self):
        jobs = ats_smartrecruiters.parse(load("smartrecruiters.json"), "acme", "Acme")
        self.assertEqual(jobs[0].location, "Pune, IN")
        self.assertEqual(jobs[0].url, "https://jobs.smartrecruiters.com/acme/7440001")
        self.assertTrue(jobs[1].remote and jobs[1].location.endswith("(remote)"))

    def test_amazon(self):
        jobs = ats_amazon.parse(load("amazon.json"), "software development engineer", "Amazon")
        self.assertEqual(jobs[0].url, "https://www.amazon.jobs/en/jobs/2900001/software-development-engineer-ii")
        self.assertEqual(jobs[0].posted, "2026-12-08")
        self.assertIn("3+ years", jobs[0].description)

    def test_workable(self):
        jobs = ats_workable.parse(load("workable.json"), "acme", "Acme")
        self.assertEqual(len(jobs), 1)                          # isInternal postings are hidden
        j = jobs[0]
        self.assertEqual(j.url, "https://apply.workable.com/acme/j/ABC123DEF4/")
        self.assertTrue(j.remote)
        self.assertIn("India", j.location)

    def test_recruitee_hides_drafts(self):
        jobs = ats_recruitee.parse(load("recruitee.json"), "acme", "Acme")
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0].id, "2861327")
        self.assertIn("4 years", jobs[0].description)
        self.assertEqual(jobs[0].apply_url, "https://acme.recruitee.com/o/backend-engineer/c/new")

    def test_teamtailor(self):
        jobs = ats_teamtailor.parse(load("teamtailor.xml"), "acme", "Acme")
        self.assertEqual(len(jobs), 2)
        self.assertEqual(jobs[0].location, "Pune, India (remote)")
        self.assertTrue(jobs[0].remote and not jobs[1].remote)
        self.assertEqual(jobs[0].posted, "2026-12-07T11:31:06")

    def test_personio(self):
        jobs = ats_personio.parse(load("personio.xml"), "acme", "Acme")
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0].location, "Berlin; Munich")
        self.assertEqual(jobs[0].url, "https://acme.jobs.personio.de/job/555")
        self.assertIn("Build things", jobs[0].description)

    def test_breezy(self):
        jobs = ats_breezy.parse(load("breezy.json"), "acme", "Acme")
        self.assertEqual(jobs[0].location, "Bengaluru, IN; Remote (remote)")
        self.assertTrue(jobs[0].remote)

    def test_gem(self):
        jobs = ats_gem.parse(load("gem.json"), "acme", "Acme")
        self.assertEqual(jobs[0].url, "https://jobs.gem.com/acme/gem-1")
        self.assertEqual(jobs[0].posted, "2026-12-02T00:00:00")
        self.assertIn("2+ years", jobs[0].description)

    def test_bamboohr(self):
        jobs = ats_bamboohr.parse(load("bamboohr.json"), "acme", "Acme")
        self.assertEqual(jobs[0].location, "Pune, Maharashtra, India")
        self.assertEqual(jobs[0].url, "https://acme.bamboohr.com/careers/27")
        self.assertTrue(jobs[1].remote and jobs[1].location == "(remote)".strip() or jobs[1].remote)

    def test_workday(self):
        tok = "acme/wd5/External"
        jobs = ats_workday.parse(load("workday.json"), tok, "Acme", today=__import__("datetime").datetime(2026, 12, 12))
        self.assertEqual([j.id for j in jobs], ["Software-Engineer-2_JR100", "Sr-Software-Engineer_JR101", "Staff-Engineer_JR102"])
        self.assertEqual(jobs[0].url, "https://acme.wd5.myworkdayjobs.com/External/job/India---Hyderabad/Software-Engineer-2_JR100")
        self.assertEqual([j.posted for j in jobs], ["2026-12-09", "2026-11-12", "2026-12-12"])
        self.assertEqual(ats_workday.india_facet(load("workday.json")), {"locationCountry": ["id-in"]})
        self.assertIsNone(ats_workday.india_facet({"facets": []}))
        with self.assertRaises(Exception):
            ats_workday.split_token("not-a-token")


class FeedParse(unittest.TestCase):
    def test_remoteok_skips_legal_row_and_non_engineering(self):
        jobs = feed_remoteok.parse(load("remoteok.json"))
        self.assertEqual([j.title for j in jobs], ["Backend Engineer"])
        self.assertEqual(jobs[0].location, "Remote - Anywhere")
        self.assertTrue(jobs[0].remote)
        self.assertEqual(jobs[0].salary, "$90000-$120000")

    def test_remotive(self):
        jobs = feed_remotive.parse(load("remotive.json"))
        self.assertEqual([j.title for j in jobs], ["Full-Stack Developer"])

    def test_himalayas(self):
        jobs = feed_himalayas.parse(load("himalayas.json"))
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0].location, "Remote - India")
        self.assertTrue(jobs[0].posted.startswith("2026-12"))

    def test_jobicy(self):
        jobs = feed_jobicy.parse(load("jobicy.json"))
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0].location, "Remote - APAC, EMEA, USA")

    def test_wwr(self):
        jobs = feed_wwr.parse(load("wwr.xml"))
        self.assertEqual(len(jobs), 1)
        self.assertEqual((jobs[0].company, jobs[0].title, jobs[0].location), ("Acme", "Senior Python Developer", "Remote - Anywhere"))

    def test_workingnomads(self):
        jobs = feed_workingnomads.parse(load("workingnomads.json"))
        self.assertEqual([j.title for j in jobs], ["Senior Vue Developer"])
        self.assertEqual(jobs[0].id, "2087212")

    def test_hn_thread_picking_and_parsing(self):
        self.assertEqual(feed_hn.latest_thread_id(load("hn_search.json")), "50716606")
        jobs = feed_hn.parse(load("hn_thread.json"))
        self.assertEqual([j.company for j in jobs], ["Acme", "Initech"])      # marketing, deleted and header-less comments dropped
        a, b = jobs
        self.assertEqual(a.title, "Senior Backend Engineer")
        self.assertTrue(a.remote and not b.remote)
        self.assertEqual(b.location, "Bengaluru, India; ONSITE")
        self.assertEqual(a.url, "https://news.ycombinator.com/item?id=50716612")
        self.assertIn("5+ years", a.description)


class Helpers(unittest.TestCase):
    def test_clean(self):
        self.assertEqual(clean("&lt;p&gt;Hello&amp;nbsp;<b>world</b>&lt;/p&gt;<script>x()</script>"), "Hello world")
        self.assertEqual(clean(None), "")

    def test_iso(self):
        self.assertEqual(iso("2026-12-02T23:54:11.102Z"), "2026-12-02T23:54:11")
        self.assertEqual(iso("2026-12-09 10:27:30 UTC"), "2026-12-09T10:27:30")
        self.assertEqual(iso("December  8, 2026"), "2026-12-08")
        self.assertEqual(iso("1797091565"), "2026-12-12T16:06:05Z")
        self.assertEqual(iso(""), "")
        self.assertEqual(iso("garbage"), "")

    def test_relative_posted(self):
        import datetime
        now = datetime.datetime(2026, 12, 12)
        self.assertEqual(relative_posted("Posted Today", now), "2026-12-12")
        self.assertEqual(relative_posted("Posted Yesterday", now), "2026-12-11")
        self.assertEqual(relative_posted("Posted 30+ Days Ago", now), "2026-11-12")
        self.assertEqual(relative_posted("", now), "")

    def test_remote_location(self):
        self.assertEqual(remote_location(""), "Remote - Anywhere")
        self.assertEqual(remote_location("Worldwide"), "Remote - Anywhere")
        self.assertEqual(remote_location("US Only"), "Remote - US Only")
        self.assertEqual(remote_location("Brazil"), "Remote - Brazil")

    def test_looks_engineering(self):
        for t in ("Senior Software Engineer", "SDE-2", "Backend Developer", "Member of Technical Staff", "Forward Deployed Engineer",
                  "Sales Engineer", "DevOps Lead", "Machine Learning Scientist"):
            self.assertTrue(looks_engineering(t), t)
        for t in ("Account Executive", "Content Marketing Manager", "Customer Support Agent", "Recruiter", "Office Manager"):
            self.assertFalse(looks_engineering(t), t)


if __name__ == "__main__":
    unittest.main()
