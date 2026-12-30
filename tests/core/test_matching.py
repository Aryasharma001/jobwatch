"""matching.py tests (ranking v2: hard gates -> excluded, tiers from score bands): pure functions, no I/O."""
from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone

from jobwatch import matching
from jobwatch.matching import (hard_reason_gate, has_hard_mismatch, is_engineering_title, location_variants, parse_posted,
                               parse_required_yoe, score, tier_for_score, title_families, title_level)
from jobwatch.models import FAMILIES, LEVELS, TIERS, Fit, Job, Profile


def job(title, location="Bengaluru, India", desc=None, **kw):
    return Job(source="greenhouse", company="Acme Corp", token="acme", id="1", title=title, location=location, description=desc, **kw)


def prof(**kw):
    base = dict(yoe=2.0, families=["backend"], locations=["India"], allow_remote=True)
    base.update(kw)
    return Profile(**base)


class TestTitleLevel(unittest.TestCase):
    def test_numbered_levels(self):
        for t, lvl in [("SDE 1", "entry"), ("SDE-1", "entry"), ("SDE I", "entry"), ("Software Engineer I", "entry"),
                       ("Software Engineer 1", "entry"), ("Software Development Engineer I", "entry"),
                       ("SDE 2", "mid"), ("SDE II", "mid"), ("Software Engineer II", "mid"), ("Software Engineer - 2", "mid"),
                       ("Backend Engineer II", "mid"), ("SDE 3", "senior"), ("Software Engineer III", "senior"),
                       ("SDE IV", "staff"), ("Software Engineer IV", "staff"), ("SDE 5", "staff"), ("Software Engineer V", "staff")]:
            self.assertEqual(title_level(t), lvl, t)

    def test_entry_words(self):
        for t in ["Associate Software Engineer", "Graduate Software Engineer", "New Grad Software Engineer", "Junior Developer",
                  "Software Engineer, Early Career", "Fresher Engineer", "Software Engineer (College Hire)",
                  "Graduate Engineer Trainee"]:
            self.assertEqual(title_level(t), "entry", t)

    def test_senior_and_staff(self):
        self.assertEqual(title_level("Senior Software Engineer"), "senior")
        self.assertEqual(title_level("Sr. Backend Engineer"), "senior")
        for t in ["Staff Software Engineer", "Principal Engineer", "Lead Software Engineer", "Tech Lead", "Distinguished Engineer",
                  "Software Architect", "Senior Staff Engineer"]:
            self.assertEqual(title_level(t), "staff", t)

    def test_member_of_technical_staff_is_not_staff(self):
        self.assertIsNone(title_level("Member of Technical Staff"))
        self.assertIsNone(title_level("Member of Technical Staff, Backend"))
        self.assertEqual(title_level("Senior Member of Technical Staff"), "senior")
        self.assertEqual(title_level("Member of Technical Staff 2"), "mid")
        self.assertEqual(title_level("Principal Member of Technical Staff"), "staff")

    def test_management(self):
        for t in ["Engineering Manager", "Director of Engineering", "VP Engineering", "Head of Engineering", "Senior Engineering Manager",
                  "Tech Lead Manager"]:
            self.assertEqual(title_level(t), "management", t)

    def test_intern(self):
        for t in ["Software Engineer Intern", "Software Engineering Internship", "SDE Intern", "Engineering Apprentice"]:
            self.assertEqual(title_level(t), "intern", t)
        self.assertIsNone(title_level("Internal Tools Engineer"))

    def test_unstated(self):
        for t in ["Software Engineer", "Backend Engineer", "Software Engineer in Test", "Software Engineer, Backend"]:
            self.assertIsNone(title_level(t), t)

    def test_levels_are_in_contract(self):
        for t in ["SDE 1", "Staff Engineer", "Engineering Manager", "Intern", "Senior Developer"]:
            self.assertIn(title_level(t), LEVELS)


class TestFamilies(unittest.TestCase):
    def test_families(self):
        cases = {"Backend Engineer": ["backend"], "Software Engineer, Frontend": ["frontend"], "Full Stack Developer": ["fullstack"],
                 "Forward Deployed Engineer": ["fde"], "Machine Learning Engineer": ["ml"], "Data Engineer": ["data"],
                 "Site Reliability Engineer": ["devops"], "DevOps Engineer": ["devops"], "Android Developer": ["mobile"],
                 "iOS Engineer": ["mobile"], "React Native Developer": ["mobile"], "Security Engineer": ["security"],
                 "Firmware Engineer": ["embedded"], "Software Engineer": ["generic"], "Member of Technical Staff": ["generic"],
                 "Java Developer": ["backend"], "Software Engineer in Test": ["qa"]}
        for t, fams in cases.items():
            self.assertEqual(title_families(t), fams, t)

    def test_sdet_and_qa_are_their_own_family(self):
        for t in ["SDET", "SDET II", "QA Engineer", "Software Development Engineer in Test", "Test Automation Engineer",
                  "Quality Assurance Engineer"]:
            self.assertEqual(title_families(t), ["qa"], t)

    def test_multi_family(self):
        fams = title_families("Machine Learning Platform Engineer")
        self.assertIn("ml", fams)
        self.assertIn("backend", fams)
        self.assertEqual([f for f in FAMILIES if f in fams], fams)  # canonical order

    def test_non_engineering(self):
        for t in ["Sales Engineer", "Recruiter", "Technical Recruiter", "Marketing Manager", "Account Executive", "Product Manager",
                  "Technical Program Manager", "Product Designer", "Customer Support Engineer", "Mechanical Engineer",
                  "Solutions Architect", "Financial Analyst", "Technical Writer", "Developer Advocate", "HR Business Partner",
                  "Office Manager", "Hardware Engineer", "Data Analyst", "Chief of Staff", ""]:
            self.assertEqual(title_families(t), [], t)
            self.assertFalse(is_engineering_title(t), t)

    def test_context_words_do_not_exclude_software_roles(self):
        for t in ["Software Engineer, Sales Platform", "Software Engineer - Customer Support Tools", "Backend Engineer, Finance"]:
            self.assertTrue(is_engineering_title(t), t)

    def test_engineering_titles(self):
        for t in ["Software Engineer", "Engineering Manager", "SDE 2", "Member of Technical Staff", "Platform Engineer",
                  "Senior Staff Software Engineer", "Developer"]:
            self.assertTrue(is_engineering_title(t), t)


class TestParseRequiredYoe(unittest.TestCase):
    def test_plus(self):
        self.assertEqual(parse_required_yoe("We need 2+ years of experience in Python."), (2, None))
        self.assertEqual(parse_required_yoe("3 plus years experience"), (3, None))
        self.assertEqual(parse_required_yoe("5+ yrs of experience"), (5, None))

    def test_range(self):
        self.assertEqual(parse_required_yoe("Requirements: 2-4 years of experience building services"), (2, 4))
        self.assertEqual(parse_required_yoe("3 to 5 years of professional experience"), (3, 5))
        self.assertEqual(parse_required_yoe("0-2 years of experience"), (0, 2))
        self.assertEqual(parse_required_yoe("2–4 years of experience"), (2, 4))

    def test_minimum_phrasing(self):
        self.assertEqual(parse_required_yoe("A minimum of 5 years of experience is required"), (5, None))
        self.assertEqual(parse_required_yoe("At least 3 years' experience with Go"), (3, None))
        self.assertEqual(parse_required_yoe("minimum of 5 years"), None)  # no 'experience' context at all

    def test_number_words(self):
        self.assertEqual(parse_required_yoe("Three to five years of experience"), (3, 5))
        self.assertEqual(parse_required_yoe("two years of relevant experience"), (2, None))

    def test_company_history_is_ignored(self):
        for s in ["With over 10 years in business, we are a leader in experience management.",
                  "Founded 15 years ago, our team has deep experience.",
                  "We have been operating for over 20 years and value experience.",
                  "Acme has 12 years of history and a culture of experience sharing."]:
            self.assertIsNone(parse_required_yoe(s), s)

    def test_company_history_then_real_requirement(self):
        s = "We've been building software for over 10 years. You bring 3+ years of experience with distributed systems."
        self.assertEqual(parse_required_yoe(s), (3, None))

    def test_preferred_is_skipped(self):
        s = "Preferred: 8 years experience with Kubernetes. Required: 3 years of experience in backend development."
        self.assertEqual(parse_required_yoe(s), (3, None))
        self.assertIsNone(parse_required_yoe("Nice to have: 6 years of experience with Rust"))

    def test_up_to_is_a_ceiling(self):
        self.assertEqual(parse_required_yoe("Up to 2 years of experience"), (0, 2))

    def test_none_and_junk(self):
        self.assertIsNone(parse_required_yoe(""))
        self.assertIsNone(parse_required_yoe(None))  # type: ignore[arg-type]
        self.assertIsNone(parse_required_yoe("Great team, great pay, great benefits."))
        self.assertIsNone(parse_required_yoe("Salary 40 years experience"))  # >25 is noise, and 40 not matched as 1-2 digits +

    def test_first_requirement_wins(self):
        self.assertEqual(parse_required_yoe("4+ years of experience in Java. 2+ years of experience with AWS."), (4, None))


def passes(f):
    """The job passes the profile's hard gates (it is listed on the dashboard by default)."""
    return f.tier != "excluded"


def gated(f, text=""):
    """The job breaks a hard gate: tier excluded, a hard reason first (starting with `text` when given)."""
    return f.tier == "excluded" and has_hard_mismatch(f.reasons) and f.reasons[0].startswith(text)


class TestLocation(unittest.TestCase):
    def tier(self, location, **p):
        return score(job("Backend Engineer II", location), prof(**p))

    def has(self, fit, text):
        return any(text in r for r in fit.reasons)

    def test_remote_brazil_fails_india_profile(self):
        f = self.tier("Remote - Brazil", yoe=4)
        self.assertTrue(gated(f, "location: Remote - Brazil"), f.reasons)

    def test_remote_india_and_plain_remote_pass(self):
        for loc in ["Remote - India", "Remote (India)", "India - Remote", "Remote", "Remote - Global", "Anywhere (Remote)",
                    "Work from home", "Remote, Worldwide"]:
            f = self.tier(loc, yoe=4)
            self.assertTrue(passes(f), f"{loc}: {f.tier} {f.reasons}")

    def test_remote_other_regions_fail(self):
        for loc in ["Remote - US", "Remote, Germany", "Remote - EMEA", "Remote (Americas)", "Remote - United Kingdom"]:
            self.assertTrue(gated(self.tier(loc, yoe=4), "location: "), loc)

    def test_remote_disallowed(self):
        self.assertTrue(gated(self.tier("Remote", yoe=4, allow_remote=False), "location: remote only"))
        self.assertTrue(passes(self.tier("Remote - India", yoe=4, allow_remote=False)))  # names an allowed place

    def test_multi_location_any_match(self):
        self.assertTrue(passes(self.tier("London; Pune; Remote - Brazil", yoe=4)))
        self.assertTrue(passes(self.tier("Remote - Brazil | Bengaluru", yoe=4)))

    def test_bengaluru_equals_bangalore(self):
        for loc, prof_loc in [("Bengaluru, Karnataka", "Bangalore"), ("Bangalore", "Bengaluru"), ("Gurugram", "Gurgaon"),
                              ("Bombay", "Mumbai"), ("New Delhi", "Delhi")]:
            f = self.tier(loc, yoe=4, locations=[prof_loc])
            self.assertTrue(passes(f), f"{loc} vs {prof_loc}")
            self.assertTrue(self.has(f, "location ok"), f.reasons)

    def test_india_matches_indian_cities_and_states(self):
        for loc in ["Pune", "Hyderabad, Telangana", "Noida", "Chennai", "Kochi", "Karnataka", "Mumbai, Maharashtra, India"]:
            self.assertTrue(passes(self.tier(loc, yoe=4)), loc)

    def test_other_countries_do_not_match_india(self):
        for loc in ["London, UK", "San Francisco, CA", "Indiana, USA", "Singapore", "Toronto"]:
            self.assertTrue(gated(self.tier(loc, yoe=4), "location: "), loc)

    def test_city_profile_does_not_match_other_city(self):
        self.assertTrue(gated(self.tier("Pune", yoe=4, locations=["Bangalore"]), "location: Pune"))

    def test_empty_profile_locations_means_anywhere(self):
        self.assertTrue(passes(self.tier("Reykjavik", yoe=4, locations=[])))

    def test_unknown_location_is_a_soft_gap(self):
        f, located = self.tier("", yoe=4), self.tier("Pune", yoe=4)
        self.assertTrue(passes(f))
        self.assertTrue(self.has(f, "location not stated"))
        self.assertLess(f.score, located.score)

    def test_a_placeholder_location_is_not_stated(self):
        for loc in ("N/A", "n/a", "TBD", "Not specified", "-"):
            f = self.tier(loc, yoe=4)
            self.assertTrue(passes(f), loc)
            self.assertIn("location not stated", f.reasons, loc)

    def test_remote_flag_without_location(self):
        f = score(job("Backend Engineer II", "", remote=True), prof(yoe=4))
        self.assertTrue(passes(f))
        self.assertIn("remote", f.reasons)

    def test_location_variants(self):
        self.assertIn("bangalore", location_variants("Bengaluru"))
        self.assertIn("bengaluru", location_variants("Bangalore"))
        self.assertIn("pune", location_variants("india"))
        self.assertEqual(location_variants(""), [])


class TestGates(unittest.TestCase):
    def test_staff_and_principal_are_out_of_reach_for_three_years_a_lead_is_a_stretch(self):
        for t in ["Staff Software Engineer", "Principal Engineer", "Principal Software Engineer"]:
            f = score(job(t), prof(yoe=3))
            self.assertTrue(gated(f, "too senior: "), (t, f.reasons))
            self.assertEqual(f.level, "staff")
        lead, mid = score(job("Lead Backend Engineer"), prof(yoe=3)), score(job("Backend Engineer II"), prof(yoe=3))
        self.assertTrue(passes(lead))
        self.assertLess(lead.score, mid.score)

    def test_staff_for_a_senior_profile(self):
        self.assertEqual(score(job("Staff Software Engineer, Backend", desc="8+ years of experience"), prof(yoe=11)).tier, "strong")
        self.assertTrue(passes(score(job("Staff Software Engineer, Backend"), prof(yoe=7.5))))
        self.assertTrue(gated(score(job("Staff Software Engineer, Backend"), prof(yoe=3)), "too senior: "))

    def test_member_of_technical_staff_is_not_staff(self):
        f = score(job("Member of Technical Staff", desc="1+ years of experience"), prof(yoe=2))
        self.assertIsNone(f.level)
        self.assertTrue(passes(f))
        self.assertFalse(any("too senior" in r for r in f.reasons))

    def test_sdet_is_its_own_family(self):
        f = score(job("SDET II"), prof(yoe=3, families=["backend"]))
        self.assertEqual(f.families, ["qa"])
        self.assertTrue(gated(f, "role family qa not in your targets"), f.reasons)
        self.assertTrue(passes(score(job("SDET II", desc="2+ years of experience"), prof(yoe=3, families=["qa"]))))
        self.assertEqual(score(job("Senior SDET - Backend Automation (Kafka/Spark)"), prof(yoe=6, families=["data"])).families,
                         ["qa"])

    def test_frontend_is_gated_for_a_backend_only_profile_with_reason(self):
        f = score(job("Frontend Engineer II", desc="3+ years of experience"), prof(yoe=3))
        self.assertTrue(gated(f, "role family frontend not in your targets"), f.reasons)
        fe = prof(yoe=3, families=["frontend"])
        self.assertTrue(passes(score(job("Frontend Engineer II", desc="3+ years of experience"), fe)))

    def test_fullstack_is_a_related_role_for_a_backend_profile(self):
        f = score(job("Full Stack Engineer II", desc="3+ years of experience"), prof(yoe=3))
        self.assertTrue(passes(f))
        self.assertTrue(any("related role" in r for r in f.reasons))
        self.assertLess(f.score, score(job("Backend Engineer II", desc="3+ years of experience"), prof(yoe=3)).score)

    def test_non_engineering_is_excluded(self):
        for t in ["Sales Engineer", "Recruiter", "Marketing Manager", "Learning & Development Partner - Data Engineering"]:
            f = score(job(t), prof())
            self.assertEqual((f.tier, f.score, f.families), ("excluded", 0, []), t)
            self.assertFalse(f.needs_description)
            self.assertTrue(f.reasons)

    def test_level_synonyms(self):
        p = prof(yoe=2)
        for t in ["SDE 1", "Software Engineer I", "Associate Software Engineer", "Software Engineer II"]:
            self.assertTrue(passes(score(job(t, desc=" "), p)), t)
        for t in ["Graduate Software Engineer", "New Grad Software Engineer"]:
            self.assertTrue(passes(score(job(t, desc=" "), prof(yoe=1))), t)
        three, two = score(job("Software Engineer III", desc=" "), p), score(job("Software Engineer II", desc=" "), p)
        self.assertLess(three.score, two.score)
        self.assertTrue(gated(score(job("Software Engineer IV", desc=" "), p), "too senior: "))
        self.assertTrue(passes(score(job("SDE 2", desc=" "), prof(yoe=4))))
        self.assertTrue(passes(score(job("SDE 3", desc=" "), prof(yoe=7))))
        self.assertTrue(gated(score(job("SDE 1", desc=" "), prof(yoe=8)), "too junior: "))

    def test_intern(self):
        self.assertTrue(gated(score(job("Software Engineer Intern"), prof(yoe=1)), "internship"))
        f = score(job("Software Engineer Intern", desc=" "), prof(yoe=1, allow_intern=True))
        self.assertTrue(passes(f))
        self.assertEqual(f.level, "intern")
        older = score(job("Software Engineer Intern", desc=" "), prof(yoe=5, allow_intern=True))
        self.assertTrue(passes(older))
        self.assertLess(older.score, f.score)

    def test_management_is_level_management_and_gated(self):
        for t in ["Engineering Manager", "Director of Engineering", "VP of Engineering"]:
            f = score(job(t), prof(yoe=12, families=["backend", "generic"]))
            self.assertEqual(f.level, "management", t)
            self.assertTrue(gated(f, "management role"), t)

    def test_exclude_words(self):
        f = score(job("Software Engineer I, Payments", desc=" "), prof(yoe=1, exclude_words=["payments"]))
        self.assertTrue(gated(f, "excluded word 'payments'"), f.reasons)

    def test_generic_title_depends_on_targets(self):
        j = job("Software Engineer I", desc=" ")
        backend, ml = score(j, prof(yoe=1, families=["backend"])), score(j, prof(yoe=1, families=["ml"]))
        self.assertIn("role: software engineer (no specialty in title)", backend.reasons)
        self.assertIn("role: software engineer (no specialty in title)", score(j, prof(yoe=1, families=["fullstack"])).reasons)
        self.assertIn("generic engineer title, your targets are specific", ml.reasons)
        self.assertLess(ml.score, backend.score)
        self.assertIn("role: engineer", score(j, prof(yoe=1, families=["generic"])).reasons)

    def test_wildcard_target(self):
        self.assertTrue(passes(score(job("Frontend Engineer I", desc=" "), prof(yoe=1, families=["generic"]))))

    def test_level_and_years_give_one_seniority_reason(self):
        f = score(job("Software Engineer II", desc="3+ years of experience"), prof(yoe=2))
        self.assertTrue(passes(f))
        self.assertEqual([r for r in f.reasons if "yrs" in r], ["asks 3+ yrs (stretch for 2)"])

    def test_level_unstated_no_years(self):
        f = score(job("Software Engineer", desc="We build great things."), prof(yoe=2))
        self.assertTrue(passes(f))
        self.assertIn("no level or years stated", f.reasons)
        self.assertIsNone(f.required_yoe)
        self.assertFalse(f.needs_description)

    def test_years_decide_when_level_unstated(self):
        p = prof(yoe=2)
        fits = {d: score(job("Software Engineer", desc=d + " years of experience"), p) for d in ("1-3", "2+", "3+", "5+")}
        self.assertIn("asks 1+ yrs", fits["1-3"].reasons)
        self.assertIn("asks 2+ yrs", fits["2+"].reasons)
        self.assertIn("asks 3+ yrs (stretch for 2)", fits["3+"].reasons)
        self.assertEqual(fits["3+"].required_yoe, 3)
        self.assertLess(fits["3+"].score, fits["2+"].score)
        self.assertTrue(gated(fits["5+"], "asks 5+ yrs, you have 2"))

    def test_company_history_does_not_push_job_out(self):
        d = "With over 10 years in business we ship fast. You have 1+ years of experience."
        self.assertEqual(score(job("Software Engineer", desc=d), prof(yoe=2)).required_yoe, 1)


class TestNeedsDescription(unittest.TestCase):
    def test_true_when_title_and_location_pass_but_description_missing(self):
        f = score(job("Software Engineer"), prof(yoe=2))
        self.assertTrue(f.needs_description)
        self.assertTrue(passes(f))
        self.assertTrue(score(job("Backend Engineer I"), prof(yoe=2)).needs_description)

    def test_false_once_description_is_present(self):
        self.assertFalse(score(job("Software Engineer", desc="Join our team."), prof(yoe=2)).needs_description)
        self.assertFalse(score(job("Software Engineer", desc=""), prof(yoe=2)).needs_description)  # fetched, empty

    def test_false_when_a_hard_gate_already_decides(self):
        self.assertFalse(score(job("Staff Engineer"), prof(yoe=2)).needs_description)           # too senior
        self.assertFalse(score(job("Software Engineer", "London"), prof(yoe=2)).needs_description)  # location
        self.assertFalse(score(job("Frontend Engineer"), prof(yoe=2)).needs_description)       # family
        self.assertFalse(score(job("Sales Engineer"), prof(yoe=2)).needs_description)          # excluded

    def test_unusual_title_asks_for_the_description_and_title_families_is_unchanged(self):
        for t in ("Technologist", "Support Engineer", "Code Wrangler"):
            self.assertEqual(title_families(t), [], t)
            self.assertFalse(is_engineering_title(t), t)
            f = score(job(t), prof(yoe=2))
            self.assertEqual((f.tier, f.needs_description), ("other", True), t)
        j = job("Technologist")
        j.description = "Write code in Python, review pull requests and build microservices with unit tests."
        f = score(j, prof(yoe=2))
        self.assertIn(f.tier, ("stretch", "other"))
        self.assertFalse(f.needs_description)

    def test_rescoring_with_description_upgrades(self):
        j = job("Software Engineer")
        before = score(j, prof(yoe=2))
        j.description = "1+ years of experience with Python"
        after = score(j, prof(yoe=2))
        self.assertTrue(passes(before) and passes(after))
        self.assertGreater(after.score, before.score)


class TestHardMismatch(unittest.TestCase):
    """A job breaks the user's own filters exactly when the first of its reasons (hard ones come first) is a hard one."""

    def mine(self, **kw):
        return prof(**dict(dict(yoe=3, families=["backend"], locations=["Bangalore"], allow_remote=False, allow_intern=False,
                                exclude_words=["contract"]), **kw))

    def test_every_hard_reason_the_scorer_gives_is_hard(self):
        cases = [
            ("excluded", job("Backend Engineer Contract", "Bangalore", desc=" "), self.mine(), "excluded word 'contract'"),
            ("role", job("Frontend Engineer", "Bangalore", desc=" "), self.mine(), "role family frontend not in your targets"),
            ("location", job("Backend Engineer", "San Francisco, CA", desc=" "), self.mine(), "location: San Francisco, CA"),
            ("location", job("Backend Engineer", "Remote", desc=" "), self.mine(), "location: remote only (you excluded remote)"),
            ("seniority", job("Engineering Manager", "Bangalore", desc=" "), self.mine(), "management role"),
            ("seniority", job("Software Engineering Intern", "Bangalore", desc=" "), self.mine(), "internship/apprenticeship"),
            ("seniority", job("Principal Software Engineer", "Bangalore", desc=" "), self.mine(), "too senior: level staff for 3 yrs"),
            ("seniority", job("Associate Software Engineer", "Bangalore", desc=" "), self.mine(yoe=8), "too junior: level entry for 8 yrs"),
            ("seniority", job("Backend Engineer", "Bangalore", desc="Requires 8+ years of experience in backend systems."),
             self.mine(), "asks 8+ yrs, you have 3"),
            ("seniority", job("Backend Engineer", "Bangalore", desc="0-2 years of experience in backend systems."),
             self.mine(yoe=10), "too junior: asks 0-2 yrs, you have 10"),
        ]
        for gate, j, p, text in cases:
            f = score(j, p)
            self.assertEqual(f.tier, "excluded", text)
            self.assertTrue(1 <= f.score <= 9, (text, f.score))
            self.assertTrue(f.reasons[0].startswith(text), (text, f.reasons))
            self.assertTrue(has_hard_mismatch(f.reasons), text)
            self.assertEqual(hard_reason_gate(f.reasons[0]), gate, text)

    def test_the_soft_lookalikes_are_not(self):
        cases = [
            (job("Backend Engineer", "Bangalore", desc="Requires 5+ years of experience."), self.mine(yoe=3.5),
             "asks 5+ yrs (stretch for 3.5)"),
            (job("Software Engineering Intern", "Bangalore", desc=" "), self.mine(allow_intern=True), "internship, you have 3 yrs"),
            (job("Backend Engineer", "", desc=" "), self.mine(), "location not stated"),
            (job("Backend Engineer", "Bangalore", desc=" "), self.mine(), "location ok: Bangalore"),
            (job("Backend Engineer", "Bangalore", desc=" "), self.mine(locations=[]), "any location"),
            (job("Backend Engineer", "", desc=" ", remote=True), self.mine(allow_remote=True), "remote"),
            (job("Backend Engineer", "Remote", desc=" "), self.mine(allow_remote=True), "remote role"),
            (job("Code Wrangler", "Bangalore"), self.mine(), "unusual title: description needed"),
            (job("Software Engineer", "", desc=None), self.mine(), "location not stated"),
            (job("Backend Engineer", "Bangalore", desc="0-1 years of experience."), self.mine(), ""),
        ]
        for j, p, text in cases:
            f = score(j, p)
            self.assertFalse(has_hard_mismatch(f.reasons), (text, f.reasons))
            self.assertEqual([r for r in f.reasons if hard_reason_gate(r)], [], (text, f.reasons))
            self.assertNotEqual(f.tier, "excluded", (text, f.reasons))
            if text:
                self.assertIn(text, f.reasons)

    def test_a_job_with_several_soft_gaps_still_passes(self):
        f = score(job("Software Engineer", "", desc=None), Profile())
        self.assertTrue(passes(f) and f.needs_description)
        self.assertFalse(has_hard_mismatch(f.reasons))

    def test_reason_texts_and_lists(self):
        for text, gate in (("location: Berlin, Germany", "location"), ("management role", "seniority"),
                           ("asks 12+ yrs, you have 2.5", "seniority"), ("too junior: level entry for 8 yrs", "seniority"),
                           ("role family ml not in your targets (backend, fullstack)", "role"), ("excluded word 'x y'", "excluded"),
                           ("location ok: Pune", ""), ("location not stated", ""), ("asks 5+ yrs (stretch for 3)", ""),
                           ("internship, you have 4 yrs", ""), ("role: backend", ""), ("related role: fullstack", ""),
                           ("level senior is a stretch for 3 yrs", ""), ("", ""), (None, "")):
            self.assertEqual(hard_reason_gate(text), gate, text)
        self.assertTrue(has_hard_mismatch(["management role", "role: backend"]))
        self.assertFalse(has_hard_mismatch(["role: backend", "management role"]))      # only the first reason decides
        self.assertFalse(has_hard_mismatch([]))
        self.assertFalse(has_hard_mismatch(None))
        self.assertFalse(has_hard_mismatch("management role"))


class TestScore(unittest.TestCase):
    def test_fit_is_well_formed(self):
        f = score(job("SDE 1", desc="1+ years of experience"), prof(yoe=1))
        self.assertIsInstance(f, Fit)
        self.assertIn(f.tier, TIERS)
        self.assertTrue(0 <= f.score <= 100)
        self.assertIn(f.level, LEVELS)
        self.assertTrue(set(f.families) <= set(FAMILIES))
        self.assertTrue(f.reasons and all(isinstance(r, str) for r in f.reasons))
        self.assertEqual(f.required_yoe, 1)

    def test_tiers_come_from_score_bands(self):
        p = prof(yoe=2)
        for t in ("SDE 1", "Software Engineer II", "Software Engineer III", "Backend Engineer", "Full Stack Engineer"):
            f = score(job(t, desc="2+ years of experience with Python"), p)
            self.assertTrue(passes(f), t)
            self.assertEqual(f.tier, tier_for_score(f.score), t)
            self.assertGreaterEqual(f.score, matching.PASS_FLOOR, t)
        self.assertEqual([tier_for_score(v) for v in (100, 70, 69, 50, 49, 10)],
                         ["strong", "strong", "stretch", "stretch", "other", "other"])

    def test_every_passing_job_outranks_every_gated_job_and_gated_outranks_non_software(self):
        today = datetime.now().strftime("%Y-%m-%d")
        best_gated = score(job("Backend Engineer", "London", desc="2 years of experience", posted=today), prof(yoe=2))
        worst_pass = score(job("Software Engineer", "", desc="1+ years of experience"), prof(yoe=2, families=["ml"]))
        excl = score(job("Recruiter"), prof(yoe=2))
        self.assertTrue(gated(best_gated) and passes(worst_pass))
        self.assertLess(best_gated.score, worst_pass.score)
        self.assertGreater(best_gated.score, excl.score)

    def test_closeness_of_level(self):
        p = prof(yoe=3.5)
        entry = score(job("Software Engineer I", desc=" "), p)   # level centre about 1 yr
        mid = score(job("Software Engineer II", desc=" "), p)    # 2-5 yrs: fits 3.5
        self.assertGreater(mid.score, entry.score)

    def test_family_match_scores_higher_than_generic(self):
        p = prof(yoe=2)
        exact, generic = score(job("Backend Engineer I", desc=" "), p), score(job("Software Engineer I", desc=" "), p)
        self.assertGreater(exact.score, generic.score)

    def test_years_gap_closeness(self):
        p = prof(yoe=3)
        near = score(job("Software Engineer", desc="3+ years of experience"), p)
        far = score(job("Software Engineer", desc="0-1 years of experience"), p)
        self.assertTrue(passes(near) and passes(far))
        self.assertGreater(near.score, far.score)

    def test_recent_posting_scores_higher(self):
        p = prof(yoe=2)
        today = datetime.now().strftime("%Y-%m-%d")
        old = (datetime.now() - timedelta(days=90)).strftime("%Y-%m-%d")
        new, stale = score(job("SDE 1", desc=" ", posted=today), p), score(job("SDE 1", desc=" ", posted=old), p)
        self.assertGreater(new.score, stale.score)

    def test_deterministic_and_does_not_mutate_inputs(self):
        j, p = job("SDE 2", desc="3+ years of experience"), prof(yoe=3)
        before = (j.asdict(), p.asdict())
        a, b = score(j, p), score(j, p)
        self.assertEqual(a, b)
        self.assertEqual(before, (j.asdict(), p.asdict()))

    def test_every_title_gets_a_tier_never_raises(self):
        for t in ["", "   ", "???", "Software Engineer – नमस्ते", "x" * 5000, "SDE 99"]:
            self.assertIn(score(job(t), prof()).tier, TIERS)
        self.assertEqual(score(Job("s", "c", "t", "1", "Software Engineer I", description=None), Profile()).tier in TIERS, True)


class TestParsePosted(unittest.TestCase):
    def test_formats(self):
        utc = timezone.utc
        self.assertEqual(parse_posted("2026-12-10"), datetime(2026, 12, 10, tzinfo=utc))
        self.assertEqual(parse_posted("2026-12-10T08:30:00Z"), datetime(2026, 12, 10, 8, 30, tzinfo=utc))   # time of day kept
        self.assertEqual(parse_posted("2026-12-10T08:30:00-08:00"), datetime(2026, 12, 10, 16, 30, tzinfo=utc))
        self.assertEqual(parse_posted("Wed, 09 Dec 2026 10:00:00 +0000"), datetime(2026, 12, 9, 10, 0, tzinfo=utc))
        self.assertEqual(parse_posted("1765324800000").year, 2025)
        self.assertIsNone(parse_posted(""))
        self.assertIsNone(parse_posted("sometime-ish"))
        self.assertAlmostEqual((datetime.now(timezone.utc) - parse_posted("yesterday")).total_seconds(), 86400, delta=60)
        self.assertIsNone(parse_posted("2099-01-01"))                     # a future date would pin a job on top forever

    def test_recency_uses_the_shared_30_day_window(self):
        from jobwatch import matching
        now = datetime.now(timezone.utc)
        self.assertAlmostEqual(matching._recency((now - timedelta(days=15)).strftime("%Y-%m-%dT%H:%M:%SZ")), 0.5, places=3)
        self.assertEqual(matching._recency((now - timedelta(days=31)).strftime("%Y-%m-%dT%H:%M:%SZ")), 0.0)
        self.assertEqual(matching._recency(""), 0.3)


if __name__ == "__main__":
    unittest.main()
