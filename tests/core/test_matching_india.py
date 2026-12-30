"""Indian postings read as well as US ones: SDE / MTS / trainee titles, experience wording ("2-4 Yrs", "Exp: 3-6 Years"), years in
the title, Indian city aliases, state and country codes, India-wide and India-remote locations, and their place facets."""
from __future__ import annotations

import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from jobwatch import matching
from jobwatch.db import Store
from jobwatch.matching import explain, parse_required_yoe, place_facets, score, title_families, title_level
from jobwatch.models import Fit, Job, Profile

JAVA = "Build microservices in Java with Spring Boot, Kafka and PostgreSQL on AWS. Code reviews and production systems."
RECENT = (datetime.now(timezone.utc) - timedelta(days=3)).strftime("%Y-%m-%dT%H:%M:%SZ")


def job(title="Backend Engineer", location="Bengaluru, India", desc=JAVA, company="Acme Corp", **kw):
    return Job(source="greenhouse", company=company, token=company.lower().replace(" ", ""), id="1", title=title,
               location=location, posted=RECENT, description=desc, **kw)


def prof(**kw):
    base = dict(yoe=3.0, families=["backend"], locations=["Bengaluru", "India"], allow_remote=True,
                stack_words=["Java", "PostgreSQL", "Kafka", "AWS"])
    base.update(kw)
    return Profile(**base)


def gated(f):
    return f.tier == "excluded" and matching.has_hard_mismatch(f.reasons)


class TestTitles(unittest.TestCase):
    def test_sde_and_sde_numbers_in_every_spelling(self):
        cases = {"entry": ("SDE-1", "SDE 1", "SDE I", "SDE-I", "SDE1", "Software Development Engineer I"),
                 "mid": ("SDE-2", "SDE II", "SDE2 - Backend", "Software Development Engineer II", "Software Engineer II"),
                 "senior": ("SDE-3", "SDE III", "SDE3", "Software Development Engineer III")}
        for lvl, titles in cases.items():
            for t in titles:
                self.assertEqual(title_level(t), lvl, t)
                self.assertTrue(title_families(t), t)

    def test_member_of_technical_staff_ladder(self):
        for t in ("Member of Technical Staff", "MTS", "MTS - Backend"):
            self.assertIsNone(title_level(t), t)
        for t in ("Senior MTS", "SMTS", "SMTS - Platform", "Senior Member of Technical Staff"):
            self.assertEqual(title_level(t), "senior", t)
        for t in ("Lead MTS", "LMTS", "PMTS", "Principal Member of Technical Staff"):
            self.assertEqual(title_level(t), "staff", t)
        for t in ("SMTS", "LMTS", "PMTS", "MTS"):
            self.assertEqual(title_families(t), ["generic"], t)

    def test_entry_titles(self):
        for t in ("Associate Software Engineer", "Software Engineer Trainee", "Trainee Software Engineer",
                  "Graduate Engineer Trainee"):
            self.assertEqual(title_level(t), "entry", t)
            self.assertTrue(title_families(t), t)

    def test_a_senior_associate_is_one_step_above_an_associate(self):
        self.assertEqual(title_level("Senior Associate, Software Engineering"), "mid")
        self.assertEqual(title_level("Sr. Associate - Software Engineer"), "mid")
        p = prof(yoe=3)
        senior_assoc = score(job("Senior Associate - Software Engineer", company="Globex", desc=None), p)
        assoc = score(job("Associate Software Engineer", desc=None), p)
        self.assertGreater(senior_assoc.score, assoc.score)

    def test_lead_principal_architect_and_manager(self):
        self.assertEqual(title_families("Tech Lead"), ["generic"])
        self.assertEqual(title_families("Technical Lead - Backend"), ["backend"])
        self.assertEqual(title_families("Technical Lead - Sales Operations"), [])
        for t in ("Tech Lead", "Lead Software Engineer", "Principal Engineer", "Software Architect"):
            self.assertEqual(title_level(t), "staff", t)
        self.assertEqual(title_level("Engineering Manager"), "management")
        self.assertTrue(gated(score(job("Engineering Manager", desc=None), prof(yoe=10))))
        lead = score(job("Tech Lead", desc=None), prof(yoe=4))
        principal = score(job("Principal Engineer", company="Globex", desc=None), prof(yoe=4))
        self.assertFalse(gated(lead))
        self.assertTrue(gated(principal))

    def test_years_in_a_title_are_not_a_level(self):
        for t in ("Java Developer - 5+ Years", "Software Engineer 2-4 yrs", "Backend Engineer 3 years", "Developer 2 to 4 Years"):
            self.assertIsNone(title_level(t), t)
        self.assertEqual(title_level("SDE 2 | 3-5 Years"), "mid")
        self.assertEqual(title_level("SDE-2 - 3-5 Yrs"), "mid")
        self.assertEqual(title_level("Software Engineer II - 3+ yrs"), "mid")

    def test_software_engineer_ii_reads_with_the_years_it_asks(self):
        j = job("Software Engineer II", company="Globex", desc="Experience: 2-4 Yrs. " + JAVA)
        fits, far = score(j, prof(yoe=3)), score(j, prof(yoe=8))
        self.assertIn("asks 2+ yrs", fits.reasons)
        self.assertGreater(fits.score, far.score)


class TestExperienceWording(unittest.TestCase):
    def test_indian_experience_lines(self):
        cases = {"Experience: 2-4 Yrs": (2, 4), "2 - 4 years of experience": (2, 4), "Exp: 3-6 Years": (3, 6),
                 "Experience: 4 to 7 yrs": (4, 7), "3+ yrs of experience": (3, None), "0-2 years of experience": (0, 2),
                 "Experience: 1 year+": (1, None), "Experience: Min 5 years": (5, None), "Min 5 years of experience": (5, None),
                 "Experience: 5 years and above": (5, None), "Experience Required: 2-4 Years": (2, 4),
                 "Years of Experience: 3-5": (3, 5), "Experience: 5+": (5, None), "Experience (Years): 4-6": (4, 6),
                 "Total Experience - 3 to 5": (3, 5), "Bengaluru | 2-4 Yrs | Full time": (2, 4),
                 "Location: Pune\n0-2 years\nFull time": (0, 2), "Role: Backend\n3+ yrs\n": (3, None),
                 "Location: Pune\n1 year+\n": (1, None)}
        for text, want in cases.items():
            self.assertEqual(parse_required_yoe(text), want, text)

    def test_the_false_positive_guards_stay(self):
        for text in ("minimum of 5 years", "Experience: 6 months", "Experience: 3-6 months", "CTC: 10-15 LPA",
                     "a 2-3 years contract", "Contract duration\n2-3 years\n", "Age\n21-25 years\n", "Experience: 3",
                     "Our customer experience - 3-4 day delivery", "Founded 15 years ago, we value experience.",
                     "Bengaluru | 2 years | Full time"):
            self.assertIsNone(parse_required_yoe(text), text)

    def test_the_first_requirement_still_wins(self):
        self.assertEqual(parse_required_yoe("Experience: 3-5\nYou bring 4+ years of experience in Java."), (3, 5))
        self.assertEqual(parse_required_yoe("You bring 4+ years of experience in Java.\nExperience: 3-5"), (4, None))

    def test_years_in_the_title(self):
        p = prof(yoe=3)
        near = score(job("Backend Engineer (2-4 yrs)", desc=None), p)
        far = score(job("Backend Engineer (8-10 yrs)", company="Globex", desc=None), p)
        self.assertEqual(near.required_yoe, 2)
        self.assertIn("asks 2+ yrs", near.reasons)
        self.assertEqual(far.reasons[0], "asks 8+ yrs, you have 3")
        self.assertTrue(gated(far))
        self.assertGreater(near.score, far.score)
        self.assertEqual(score(job("Software Engineer (Exp: 2-4 Years)", desc=None), p).required_yoe, 2)
        self.assertIn("asks 2-4 years, you have 3", explain(job("Backend Engineer (2-4 yrs)", desc=" "), p))

    def test_a_title_term_is_not_experience(self):
        for t in ("Software Engineer - 2 Year Contract", "Backend Engineer (Fixed Term, 1 year)"):
            self.assertIsNone(score(job(t, desc=None), prof()).required_yoe, t)


class TestPlaceFacets(unittest.TestCase):
    def test_one_facet_per_city_and_alias(self):
        groups = {"Bengaluru": ("Bengaluru", "Bangalore", "Bengaluru Urban", "BLR", "Bengaluru, KA", "Bengaluru, Karnataka, IN",
                                "Bangalore, IND", "Hybrid - Bengaluru"),
                  "Gurugram": ("Gurgaon", "Gurugram, Haryana"), "Delhi NCR": ("Delhi", "New Delhi", "Delhi NCR", "NCR"),
                  "Noida": ("Noida, Uttar Pradesh", "Greater Noida"),
                  "Mumbai": ("Mumbai", "Bombay", "Navi Mumbai", "Thane", "Mumbai, MH"),
                  "Hyderabad": ("Hyderabad, Telangana", "Secunderabad"),
                  "Chennai": ("Madras", "Chennai, Tamil Nadu", "Chennai, TN"),
                  "Pune": ("Pune, Maharashtra", "Pune, IN"), "Kolkata": ("Kolkata", "Calcutta"), "Ahmedabad": ("Ahmedabad",),
                  "Kochi": ("Kochi", "Cochin"), "Thiruvananthapuram": ("Thiruvananthapuram", "Trivandrum"),
                  "Mysuru": ("Mysuru", "Mysore"), "Coimbatore": ("Coimbatore",), "Jaipur": ("Jaipur",), "Indore": ("Indore",),
                  "Chandigarh": ("Chandigarh", "Mohali")}
        for city, locs in groups.items():
            for loc in locs:
                self.assertEqual(place_facets(loc), [city, "India"], loc)

    def test_india_wide_and_india_remote(self):
        for loc in ("Pan India", "PAN India", "Multiple locations (India)", "India", "IND", "Karnataka"):
            self.assertEqual(place_facets(loc), ["India"], loc)
        for loc in ("Remote - India", "India (Remote)", "Remote, IN", "Remote (IN)", "Work from home - India", "WFH (India)",
                    "Anywhere in India"):
            self.assertEqual(place_facets(loc), ["Remote", "Remote (India)", "India"], loc)
        self.assertEqual(place_facets("Bengaluru, India", True), ["Remote", "Remote (India)", "Bengaluru", "India"])
        self.assertEqual(place_facets("Remote; Bengaluru"), ["Remote", "Remote (India)", "Bengaluru", "India"])

    def test_remote_elsewhere_is_not_india_remote(self):
        self.assertEqual(place_facets("Remote - US; Bengaluru"), ["Remote", "United States", "Bengaluru", "India"])
        self.assertEqual(place_facets("Bengaluru; London", True), ["Remote", "Bengaluru", "India", "London", "United Kingdom"])
        for loc in ("WFH", "Work from home"):
            self.assertEqual(place_facets(loc), ["Remote"], loc)

    def test_a_city_name_shared_with_another_country(self):
        cases = {"Delhi, Ontario, Canada": ["Delhi", "Canada"], "Hyderabad, Sindh, Pakistan": ["Hyderabad", "Pakistan"],
                 "Kochi, Japan": ["Kochi", "Japan"], "Delhi, NY, USA": ["Delhi", "United States"],
                 "Kochi, Japan; Bengaluru, India": ["Kochi", "Japan", "Bengaluru", "India"]}
        for loc, want in cases.items():
            self.assertEqual(place_facets(loc), want, loc)

    def test_us_state_codes_are_untouched(self):
        self.assertEqual(place_facets("Indianapolis, IN"), ["Indianapolis", "United States"])
        self.assertEqual(place_facets("Nashville, TN"), ["Nashville", "United States"])
        self.assertEqual(place_facets("Gurgaon, NCR"), ["Gurugram", "Delhi NCR", "India"])


class TestLocationMatch(unittest.TestCase):
    def loc(self, location, **p):
        return score(job(location=location), prof(**p))

    def test_a_profile_city_matches_its_aliases(self):
        pairs = [("Bengaluru", "BLR"), ("Bangalore", "Bengaluru Urban"), ("Bengaluru", "Bangalore, IND"),
                 ("Gurugram", "Gurgaon, Haryana"), ("Delhi", "Delhi NCR"), ("New Delhi", "NCR"), ("Delhi NCR", "New Delhi"),
                 ("Noida", "Greater Noida"), ("Mumbai", "Thane"), ("Mumbai", "Navi Mumbai"), ("Bombay", "Mumbai, MH"),
                 ("Thane", "Mumbai"), ("Hyderabad", "Secunderabad"), ("Chennai", "Madras"), ("Kolkata", "Calcutta"),
                 ("Kochi", "Cochin"), ("Trivandrum", "Thiruvananthapuram"), ("Mysuru", "Mysore"), ("Chandigarh", "Mohali"),
                 ("Pune", "Pune, IN")]
        for mine, theirs in pairs:
            f = self.loc(theirs, locations=[mine])
            self.assertTrue(any(r.startswith("location ok") for r in f.reasons), (mine, theirs, f.reasons))

    def test_delhi_ncr_covers_its_cities_and_other_cities_stay_apart(self):
        for loc in ("Gurugram", "Noida", "Faridabad"):
            self.assertFalse(gated(self.loc(loc, locations=["Delhi NCR"])), loc)
        for mine, theirs in (("Delhi", "Pune"), ("Mumbai", "Pune"), ("Hyderabad", "Bengaluru"), ("Gurugram", "Noida")):
            self.assertTrue(gated(self.loc(theirs, locations=[mine])), (mine, theirs))

    def test_a_city_only_profile_accepts_india_wide_and_india_remote_jobs(self):
        for loc in ("Remote - India", "India (Remote)", "Remote, IN", "Pan India", "Anywhere in India",
                    "Multiple locations (India)"):
            self.assertFalse(gated(self.loc(loc, locations=["Bengaluru"])), loc)
        for loc in ("Remote - US", "Remote - Germany", "India", "Indianapolis, IN"):
            self.assertTrue(gated(self.loc(loc, locations=["Bengaluru"])), loc)
        self.assertTrue(gated(self.loc("Remote - India", locations=["Bengaluru"], allow_remote=False)))
        self.assertFalse(gated(self.loc("Pan India", locations=["Bengaluru"], allow_remote=False)))
        self.assertFalse(gated(score(job(location="India", remote=True), prof(locations=["Bengaluru"]))))

    def test_a_city_in_another_country_is_not_your_city(self):
        for loc, mine in (("Hyderabad, Sindh, Pakistan", ["Hyderabad", "India"]), ("Kochi, Japan", ["India"]),
                          ("Delhi, Ontario, Canada", ["Delhi"]), ("Delhi, NY, USA", ["Delhi NCR"])):
            self.assertTrue(gated(self.loc(loc, locations=mine)), (loc, mine))
        self.assertFalse(gated(self.loc("Kochi, Japan; Bengaluru, India", locations=["India"])))
        self.assertFalse(gated(self.loc("Hyderabad, Telangana, India", locations=["Hyderabad"])))

    def test_the_same_rule_for_other_countries(self):
        self.assertFalse(gated(self.loc("Remote - US", locations=["San Francisco"])))
        self.assertTrue(gated(self.loc("Remote - Canada", locations=["San Francisco"])))
        self.assertFalse(gated(self.loc("Multiple Locations (United States)", locations=["Austin"], allow_remote=False)))

    def test_closeness_order(self):
        s = {loc: self.loc(loc).score for loc in ("Bengaluru", "Hybrid - Bengaluru", "BLR", "Pan India", "Remote - India",
                                                   "Chennai", "Remote, IN")}
        self.assertEqual(s["Bengaluru"], s["Hybrid - Bengaluru"])
        self.assertEqual(s["Bengaluru"], s["BLR"])
        self.assertGreater(s["Bengaluru"], s["Pan India"])
        self.assertGreater(s["Pan India"], s["Chennai"])
        self.assertGreater(s["Remote - India"], s["Chennai"])
        self.assertEqual(s["Remote - India"], s["Remote, IN"])

    def test_an_india_profile_reads_country_codes(self):
        self.assertFalse(gated(self.loc("Remote, IN", locations=["India"])))
        self.assertFalse(gated(self.loc("IND", locations=["India"])))
        self.assertTrue(gated(self.loc("Indianapolis, IN", locations=["India"])))
        self.assertTrue(gated(self.loc("Indiana, USA", locations=["India"])))


class TestStoredRowsGetTheNewFacets(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = mock.patch.dict(os.environ, {"JOBWATCH_HOME": tmp.name})
        env.start()
        self.addCleanup(env.stop)
        self.s = Store()
        self.addCleanup(self.s.close)

    def test_the_version_bump_and_the_rescore_refresh_places(self):
        self.assertEqual(matching.SCORE_VERSION, 3)
        j = Job(source="greenhouse", company="Acme Corp", token="acme", id="1", title="Backend Engineer", location="Thane",
                url="https://example.com/acme/1")
        (i,) = self.s.upsert_jobs([j], [Fit(tier="other", score=20)])
        self.assertEqual(self.s.get_job(i)["places"], ["Mumbai", "India"])
        with self.s._tx() as db:
            db.execute("UPDATE jobs SET places='[\"Thane\"]' WHERE id=?", (i,))
        self.s.rescore_all(lambda job_: score(job_, prof(locations=["Mumbai"])))
        row = self.s.get_job(i)
        self.assertEqual(row["places"], ["Mumbai", "India"])
        self.assertNotEqual(row["tier"], "excluded")
        self.assertEqual(self.s.count_jobs(place="Mumbai"), 1)


if __name__ == "__main__":
    unittest.main()
