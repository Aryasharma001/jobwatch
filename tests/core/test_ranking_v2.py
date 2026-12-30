"""Ranking v2: pairwise rules a person would agree with (synthetic Acme Corp / Globex jobs), place facets, the company signal
(companysignal) and the store side (places column, place/dream/list filters, facet counts, set_fit, rescoring)."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from jobwatch import companysignal, matching
from jobwatch.db import UNKNOWN_DOMAIN, Store
from jobwatch.matching import place_facets, score
from jobwatch.models import Company, Fit, Job, Profile

NOW = datetime.now(timezone.utc).replace(microsecond=0)
JAVA = ("3+ years of experience building microservices in Java with Spring Boot, Kafka and PostgreSQL on AWS. "
        "Code reviews and production systems.")
PYTHON = ("3+ years of experience building services in Python with Django and PostgreSQL on AWS. "
          "Code reviews and production systems.")


def days_ago(n):
    return (NOW - timedelta(days=n)).strftime("%Y-%m-%dT%H:%M:%SZ")


def job(title="Backend Engineer", location="Bengaluru, India", desc=JAVA, posted=None, company="Acme Corp", **kw):
    return Job(source="greenhouse", company=company, token=company.lower().replace(" ", ""), id="1", title=title,
               location=location, posted=days_ago(3) if posted is None else posted, description=desc, **kw)


def backend(**kw):
    base = dict(yoe=3.0, families=["backend"], locations=["Bengaluru", "India"], allow_remote=True,
                stack_words=["Java", "Go", "PostgreSQL", "Kafka", "AWS"], current_title="Backend Engineer")
    base.update(kw)
    return Profile(**base)


def s(j, p=None, **kw):
    return score(j, p or backend(), **kw).score


class TestRelevanceOrder(unittest.TestCase):
    def test_your_main_language_beats_another_language(self):
        self.assertGreater(s(job(desc=JAVA)), s(job(desc=PYTHON)))

    def test_more_of_your_core_skills_rank_higher(self):
        two = job(desc="3+ years of experience with Java and Kafka. Code reviews.")
        one = job(desc="3+ years of experience with Java. Code reviews.")
        self.assertGreater(s(two), s(one))

    def test_every_resume_skill_counts_and_core_words_count_more(self):
        p = backend(skills=["Redis", "Docker"])
        named = job(desc="3+ years of experience with Rust, Redis and Docker. Code reviews.")
        bare = job(desc="3+ years of experience with Rust. Code reviews.")
        core = job(desc="3+ years of experience with Rust, Kafka and AWS. Code reviews.")
        self.assertGreater(s(named, p), s(bare, p))
        self.assertGreater(s(core, p), s(named, p))
        self.assertEqual(matching.matched_skills(named, p), ["Redis", "Docker"])

    def test_a_close_sibling_counts_partly(self):
        p = Profile(yoe=2.0, families=["frontend"], locations=["India"], stack_words=["React", "TypeScript", "CSS"])
        js = job(title="Frontend Engineer", desc="2+ years of experience with JavaScript and Vue. Code reviews.")
        ruby = job(title="Frontend Engineer", desc="2+ years of experience with Ruby and Elm. Code reviews.")
        self.assertGreater(s(js, p), s(ruby, p))

    def test_an_unread_description_is_neutral_not_last(self):
        unread = job(desc=None)
        f = score(unread, backend())
        self.assertIn("description not read yet", f.reasons)
        self.assertTrue(f.needs_description)
        self.assertGreater(f.score, s(job(desc=PYTHON.replace("3+", "5+"))))     # known: another language, two bands up
        self.assertLess(f.score, s(job(desc=JAVA)))

    def test_seniority_is_continuous(self):
        asks = [s(job(desc=f"{n}+ years of experience with Java, Kafka and AWS. Code reviews.")) for n in (3, 4, 5, 6)]
        self.assertEqual(asks, sorted(asks, reverse=True))
        self.assertGreater(asks[0], asks[1])
        self.assertGreater(asks[2], asks[3])
        f = score(job(desc="8+ years of experience with Java. Code reviews."), backend())
        self.assertEqual((f.tier, f.reasons[0]), ("excluded", "asks 8+ yrs, you have 3"))

    def test_a_title_naming_two_levels_is_read_at_the_lower_one(self):
        self.assertNotEqual(score(job("Senior/Principal Backend Engineer", desc=None), backend(yoe=5)).tier, "excluded")
        self.assertEqual(score(job("Principal Backend Engineer", desc=None), backend(yoe=5)).tier, "excluded")

    def test_preferred_cities_in_order_then_the_country(self):
        p = Profile(yoe=2.0, families=["frontend"], locations=["Pune", "Hyderabad", "India"], allow_remote=True)
        d = "2+ years of experience with React. Code reviews."
        first, second, country, remote = (s(job("Frontend Engineer", loc, d), p) for loc in ("Pune", "Hyderabad", "Chennai",
                                                                                              "Remote - India"))
        self.assertGreater(first, second)
        self.assertGreater(second, country)
        self.assertGreater(remote, country)

    def test_fresher_postings_first_and_first_seen_when_undated(self):
        self.assertGreater(s(job(posted=days_ago(1))), s(job(posted=days_ago(20))))
        recent, stale = job(posted=""), job(posted="")
        recent.first_seen = (datetime.now() - timedelta(days=1)).isoformat(timespec="seconds")
        stale.first_seen = (datetime.now() - timedelta(days=25)).isoformat(timespec="seconds")
        self.assertGreater(s(recent), s(stale))

    def test_a_generic_title_is_read_from_its_description(self):
        mine = job("Software Engineer", desc=JAVA)
        other = job("Software Engineer", desc="3+ years with React, CSS, HTML and Redux building the front-end. Code reviews.")
        self.assertIn("role: backend (from the description)", score(mine, backend()).reasons)
        self.assertGreater(s(mine), s(other) + 15)

    def test_a_description_mostly_about_other_work_counts_less(self):
        ops = ("3+ years running Kubernetes, Terraform, Helm, Prometheus and Grafana; on-call and incident response; "
               "site reliability and CI/CD for our backend.")
        f = score(job("Backend Engineer", desc=ops), backend())
        self.assertIn("the description reads more like devops work", f.reasons)
        self.assertLess(f.score, s(job("Backend Engineer", desc=JAVA)))

    def test_an_off_target_title_with_your_kind_of_work_is_shown_as_related(self):
        data = Profile(yoe=6.0, families=["data"], locations=["India"], stack_words=["Python", "Spark", "Airflow", "SQL"])
        d = ("5+ years building data pipelines and ETL with Spark, Airflow and dbt into a data warehouse on Snowflake; "
             "data modeling for our data platform.")
        f = score(job("Forward Deployed Engineer", desc=d), data)
        self.assertNotEqual(f.tier, "excluded")
        self.assertTrue(any("reads like data work" in r for r in f.reasons), f.reasons)
        self.assertEqual(score(job("Forward Deployed Engineer", desc=JAVA), data).tier, "excluded")

    def test_a_test_role_stays_a_test_role(self):
        data = Profile(yoe=6.0, families=["data"], locations=["India"])
        self.assertEqual(score(job("Senior SDET - Kafka/Spark", desc=None), data).tier, "excluded")

    def test_a_related_role_ranks_below_your_role_with_a_language_gap(self):
        self.assertGreater(s(job("Backend Engineer", desc=PYTHON)), s(job("Full Stack Engineer", desc=JAVA)))

    def test_domains_prefer_never_demotes_and_focus_stays_below_strong(self):
        fin = job(desc=JAVA + " Payments, lending and credit card processing for banks.")
        plain = s(fin, backend())
        self.assertGreaterEqual(s(fin, backend(domains=["fintech"])), plain)
        self.assertGreaterEqual(s(job(desc=JAVA), backend(domains=["fintech"])), s(job(desc=JAVA), backend()))
        health = job(desc=JAVA + " Patients, clinical trials, hospitals and electronic health records.")
        self.assertLess(s(health, backend(domains=["fintech"], domain_mode="focus")), matching.TIER_FLOORS[0][1])


MERN = ("3+ years building products with TypeScript, Node.js, Express, React and MongoDB. Strong React and Node.js skills, "
        "TypeScript everywhere. Nice to have: Kafka, Docker and microservices.")


class TestTestRoles(unittest.TestCase):
    def test_a_testing_word_anywhere_in_the_title_makes_a_test_role(self):
        for t in ("Agent Developer Test III", "QA Engineer", "Software Engineer, Testing Infrastructure", "Quality Engineer",
                  "Software Engineer in Test", "Senior SDET - Kafka/Spark", "Test Automation Engineer"):
            self.assertEqual(matching.title_families(t), ["qa"], t)
            self.assertEqual(score(job(t, desc=JAVA), backend()).tier, "excluded", t)
        self.assertEqual(matching.title_families("Data Quality Engineer"), ["data"])

    def test_a_generic_title_whose_description_says_test_role_is_a_test_role(self):
        qa = ("We are seeking a skilled QA Automation Engineer to own our test suites. 3+ years with Java, Selenium and "
              "Kafka. Mobile test automation (Mandatory).")
        f = score(job("Senior Software Development Engineer", company="Globex", desc=qa), backend(yoe=5))
        self.assertEqual((f.families, f.tier), (["qa"], "excluded"))
        self.assertIn("the description says this is a test role", f.reasons)
        ok = score(job("Senior Software Development Engineer", company="Globex", desc=JAVA), backend(yoe=5))
        self.assertNotEqual(ok.tier, "excluded")
        works_with_qa = job("Software Engineer", desc="You will work closely with QA engineers. " + JAVA)
        self.assertEqual(score(works_with_qa, backend()).families, ["generic"])


class TestMainStack(unittest.TestCase):
    def test_another_main_stack_keeps_skills_low_even_when_secondary_words_match(self):
        f = score(job("Software Engineer", desc=MERN), backend())
        self.assertTrue(any(r.startswith("main stack javascript") for r in f.reasons), f.reasons)
        self.assertNotIn("role: backend (from the description)", f.reasons)
        self.assertLess(f.score + 20, s(job("Software Engineer", desc=JAVA)))
        self.assertLessEqual(matching._skill_fit("Software Engineer", MERN, backend())[0], matching.OFF_STACK_SKILLS)

    def test_vendor_platform_stacks(self):
        mule = ("Build integrations on MuleSoft Anypoint: MuleSoft APIs, MuleSoft connectors, DataWeave. Some Java, Kafka "
                "and AWS. 3+ years of experience.")
        azure = ("Azure integration developer: Logic Apps, Azure Functions, Service Bus and API Management in C#; Logic Apps "
                 "workflows, C# functions. 3+ years of experience.")
        for d in (mule, azure):
            self.assertTrue(matching._skill_fit("Integration Engineer", d, backend())[3], d[:30])
            self.assertLess(s(job("Backend Engineer", desc=d)), s(job("Backend Engineer", desc=JAVA)) - 10)

    def test_your_language_or_a_close_sibling_is_not_another_stack(self):
        both = "3+ years with Java and Python; Java services, Python scripts. Code reviews."
        kotlin = "3+ years writing Kotlin services; Kotlin and Spring. Code reviews."
        for d in (JAVA, both, kotlin):
            self.assertEqual(matching._skill_fit("Backend Engineer", d, backend())[3], "", d[:30])
        p2 = Profile(yoe=2.0, families=["frontend"], locations=["India"], stack_words=["React", "TypeScript", "CSS"])
        js = "JavaScript, React and Redux; JavaScript everywhere."
        self.assertEqual(matching._skill_fit("Frontend Engineer", js, p2)[3], "")

    def test_the_title_names_the_main_stack(self):
        self.assertEqual(matching._skill_fit("Ruby on Rails Engineer", None, backend())[3], "ruby")
        self.assertGreater(s(job("Java Developer", desc=None)), s(job("Ruby on Rails Engineer", desc=None)))

    def test_an_off_stack_description_does_not_rescue_an_off_target_title(self):
        rails = ("Build backend microservices and REST APIs in Ruby on Rails; Rails, Ruby, PostgreSQL, Redis and Kafka; "
                 "distributed systems, server-side work. 3+ years of experience.")
        self.assertEqual(score(job("Forward Deployed Engineer", desc=rails), backend()).tier, "excluded")


class TestCompanyBoosts(unittest.TestCase):
    def test_a_dream_job_ranks_above_an_equal_job(self):
        j = job(company="Globex")
        self.assertGreater(s(j, signal={"dream": True}), s(j))
        self.assertIn("one of your dream companies", score(j, backend(), signal={"dream": True}).reasons)

    def test_a_dream_company_does_not_lift_a_job_of_the_wrong_kind_above_a_fitting_one(self):
        wrong = job("Software Engineer", company="Globex",
                    desc="3+ years with React, CSS, HTML and Redux building the front-end. Code reviews.")
        self.assertGreater(s(job(desc=JAVA)), s(wrong, signal={"dream": True}))

    def test_the_built_in_signal_is_small_and_never_above_a_dream_boost(self):
        j = job(company="Globex", desc=PYTHON, posted=days_ago(20))
        base = s(j)
        best = s(j, signal={"tier": 1, "rating": 5.0, "community": "positive"})
        worst = s(j, signal={"tier": 3, "rating": 1.5, "community": "negative"})
        dream = s(j, signal={"dream": True, "tier": 3, "rating": 1.5})
        self.assertGreater(best, base)
        self.assertLess(worst, base)
        self.assertLessEqual(best - base, matching.SIGNAL_LIMITS[1])
        self.assertLessEqual(base - worst, -matching.SIGNAL_LIMITS[0] + 1)
        self.assertGreater(dream, best)
        self.assertEqual(s(j, signal=companysignal.lookup(None, "Unknown Firm 1")), base)
        self.assertEqual(s(j, signal={"tier": None, "rating": None, "community": "unknown"}), base)

    def test_a_gated_job_gets_no_boost(self):
        j = job(location="London, UK")
        self.assertEqual(score(j, backend(), signal={"dream": True}).tier, "excluded")
        self.assertEqual(s(j, signal={"dream": True}), s(j))


class TestPlaceFacets(unittest.TestCase):
    def test_cities_countries_regions_and_remote(self):
        cases = {"Bengaluru, Karnataka, India": ["Bengaluru", "India"], "Bangalore": ["Bengaluru", "India"],
                 "Remote - India": ["Remote", "Remote (India)", "India"], "Remote (US)": ["Remote", "United States"],
                 "San Francisco, CA": ["San Francisco", "United States"], "Hybrid - Pune": ["Pune", "India"],
                 "London, UK": ["London", "United Kingdom"], "Remote - EMEA": ["Remote", "EMEA"],
                 "Gurgaon": ["Gurugram", "India"], "Toronto, ON": ["Toronto", "Canada"], "Karnataka": ["India"],
                 "Mumbai or Bengaluru": ["Mumbai", "India", "Bengaluru"],
                 "Reykjavik": ["Reykjavik"], "Bangalore/Remote": ["Remote", "Remote (India)", "Bengaluru", "India"],
                 "Singapore": ["Singapore"]}
        for loc, want in cases.items():
            self.assertEqual(place_facets(loc), want, loc)

    def test_nothing_named_and_the_remote_flag(self):
        for loc in ("", "N/A", "Multiple Locations", "TBD"):
            self.assertEqual(place_facets(loc), [], loc)
        self.assertEqual(place_facets("", True), ["Remote"])


class TestCompanySignal(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "company_signals.json"
        self.write([{"name": "Acme Corp", "aliases": ["Acme Labs"], "tier": 1, "rating": 4.3, "rating_source": None,
                     "community": "positive", "note": "", "sources": ["https://example.com/acme"]},
                    {"name": "Globex Technologies Pvt Ltd", "aliases": [], "tier": 3, "rating": 3.1, "rating_source": None,
                     "community": "unknown", "note": "", "sources": []},
                    {"name": "Initech", "aliases": [], "tier": 7, "rating": "high", "community": "great", "sources": "x"},
                    {"tier": 1}])
        patcher = mock.patch.object(companysignal, "DATA_PATH", self.path)
        patcher.start()
        self.addCleanup(patcher.stop)
        companysignal.invalidate()
        self.addCleanup(companysignal.invalidate)

    def write(self, companies):
        self.path.write_text(json.dumps({"version": 1, "generated": "2026-12-30", "companies": companies}), encoding="utf-8")

    def test_lookup_by_normalised_name_and_alias(self):
        for name in ("Acme Corp", "ACME CORP.", "Acme  Corp, Inc", "acme labs"):
            got = companysignal.lookup(None, name)
            self.assertEqual((got["tier"], got["rating"], got["community"]), (1, 4.3, "positive"), name)
            self.assertEqual(got["sources"], ["https://example.com/acme"])
        self.assertEqual(companysignal.lookup(None, "Globex")["tier"], 3)
        self.assertEqual(companysignal.lookup(None, "Globex")["community"], "")

    def test_bad_values_are_dropped_and_unknown_is_empty(self):
        got = companysignal.lookup(None, "Initech")
        self.assertEqual((got["tier"], got["rating"], got["community"], got["sources"]), (None, None, "", []))
        self.assertEqual(companysignal.lookup(None, "Firm 1"),
                         {"dream": False, "tier": None, "rating": None, "community": "", "sources": []})
        self.assertEqual(len(companysignal.entries()), 3)

    def test_dream_from_the_store_and_invalidate(self):
        class Fake:
            calls = 0
            dreams = [{"name": "Globex", "ats": "lever", "token": "globex"}]

            def dream_companies(self):
                Fake.calls += 1
                return list(Fake.dreams)
        store = Fake()
        self.assertTrue(companysignal.lookup(store, "Globex Technologies Pvt Ltd", "lever", "GLOBEX")["dream"])
        self.assertTrue(companysignal.lookup(store, " globex ")["dream"])
        self.assertFalse(companysignal.lookup(store, "Acme Corp", "greenhouse", "acme")["dream"])
        self.assertEqual(Fake.calls, 1)
        Fake.dreams = []
        self.assertTrue(companysignal.lookup(store, "Globex")["dream"])      # cached
        companysignal.invalidate()
        self.assertFalse(companysignal.lookup(store, "Globex")["dream"])

    def test_the_store_is_dream_is_used_when_present_and_errors_never_escape(self):
        class Fake:
            def is_dream(self, company="", source="", token=""):
                return company == "Acme Corp"
        self.assertTrue(companysignal.lookup(Fake(), "Acme Corp")["dream"])

        class Broken:
            def is_dream(self, **kw):
                raise RuntimeError("boom")
        self.assertEqual(companysignal.lookup(Broken(), "Acme Corp")["dream"], False)

    def test_a_changed_file_is_read_again_and_a_missing_one_is_empty(self):
        self.assertEqual(companysignal.lookup(None, "Acme Corp")["tier"], 1)
        self.write([{"name": "Acme Corp", "aliases": [], "tier": 2, "rating": None, "community": "mixed", "sources": []}])
        os.utime(self.path, (1, 1))
        with mock.patch.object(companysignal, "RECHECK_S", 0.0):
            self.assertEqual(companysignal.lookup(None, "Acme Corp")["tier"], 2)
            self.path.unlink()
            self.assertEqual(companysignal.lookup(None, "Acme Corp")["tier"], None)

    def test_the_shipped_list_loads(self):
        with mock.patch.object(companysignal, "DATA_PATH", companysignal.Path(matching.__file__).parent / "data"
                               / "company_signals.json"):
            companysignal.invalidate()
            self.assertGreater(len(companysignal.entries()), 0)


class StoreCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = mock.patch.dict(os.environ, {"JOBWATCH_HOME": tmp.name})
        env.start()
        self.addCleanup(env.stop)
        self.s = Store()
        self.addCleanup(self.s.close)

    def add(self, i, location="Bengaluru, India", families=("backend",), domains=(), tier="strong", sc=80, company="Acme Corp",
            source="greenhouse", token="acme", remote=False):
        j = Job(source=source, company=company, token=token, id=str(i), title="Backend Engineer", location=location,
                url=f"https://example.com/{token}/{i}", remote=remote)
        return self.s.upsert_jobs([j], [Fit(tier=tier, score=sc, families=list(families), domains=list(domains))])[0]

    def ids(self, **filters):
        return sorted(r["id"] for r in self.s.list_jobs(limit=1000, **filters))


class TestStorePlaces(StoreCase):
    def test_places_are_stored_and_filtered_any_of_a_list(self):
        a = self.add(1, "Bengaluru, Karnataka")
        b = self.add(2, "Remote - India")
        c = self.add(3, "San Francisco, CA")
        self.assertEqual(self.s.get_job(a)["places"], ["Bengaluru", "India"])
        self.assertEqual(self.ids(place="India"), [a, b])
        self.assertEqual(self.ids(place=["Remote", "United States"]), [b, c])
        self.assertEqual(self.s.count_jobs(place="Bengaluru"), 1)
        self.assertEqual(self.ids(place="Ind"), [])

    def test_rows_stored_before_the_column_get_their_places_on_open(self):
        a = self.add(1, "Pune, India")
        with self.s._tx() as db:
            db.execute("UPDATE jobs SET places='' WHERE id=?", (a,))
        self.s.close()
        self.s = Store()
        self.assertEqual(self.s.get_job(a)["places"], ["Pune", "India"])


class TestStoreFilters(StoreCase):
    def test_family_and_domain_lists_and_the_unknown_domain(self):
        a = self.add(1, families=["backend"], domains=["fintech"])
        b = self.add(2, families=["frontend"], domains=["health"])
        c = self.add(3, families=["data"])
        self.assertEqual(self.ids(family=["backend", "data"]), [a, c])
        self.assertEqual(self.ids(domain=["fintech", "health"]), [a, b])
        self.assertEqual(self.ids(domain=UNKNOWN_DOMAIN), [c])
        self.assertEqual(self.ids(domain=[UNKNOWN_DOMAIN, "fintech"]), [a, c])
        self.assertEqual(self.ids(family=["backend", "frontend"], domain="health"), [b])      # AND across filters

    def test_the_default_hides_excluded_jobs(self):
        a = self.add(1, tier="other", sc=20)
        self.add(2, tier="excluded", sc=4)
        self.assertEqual(self.ids(), [a])
        self.assertEqual(len(self.ids(tiers=["strong", "stretch", "other", "excluded"])), 2)

    def test_dream_filter_by_board_or_name(self):
        a = self.add(1, company="Globex", source="lever", token="globex")
        b = self.add(2, company="globex")
        self.add(3, company="Acme Corp")
        self.assertEqual(self.ids(dream=True), [])
        self.s.add_company(Company("Globex", "lever", "GLOBEX", tier="watch"))
        with self.s._tx() as db:
            db.execute("UPDATE companies SET dream=1 WHERE ats='lever'")
        self.assertEqual(self.ids(dream=True), [a, b])
        self.assertEqual(self.ids(dream=True, place="India"), [a, b])
        self.assertEqual(len(self.ids(dream=False)), 3)

    def test_facet_counts_leave_out_their_own_selection(self):
        self.add(1, "Bengaluru", families=["backend"], domains=["fintech"])
        self.add(2, "Pune", families=["backend"])
        self.add(3, "Pune", families=["frontend"], domains=["fintech"])
        self.add(4, "London, UK", families=["backend"], tier="excluded", sc=3)
        got = self.s.facet_counts(family="backend", place="Pune")
        self.assertEqual(got["family"], {"backend": 1, "frontend": 1})       # place=Pune applies, family does not
        self.assertEqual(got["place"], {"India": 2, "Bengaluru": 1, "Pune": 1})
        self.assertEqual(got["domain"], {UNKNOWN_DOMAIN: 1})
        self.assertEqual(self.s.facet_counts()["domain"], {"fintech": 2, UNKNOWN_DOMAIN: 1})


class TestStoreRescore(StoreCase):
    def test_set_fit_overwrites_a_higher_tier_and_writes_places(self):
        a = self.add(1, "Pune", tier="strong", sc=90)
        self.s.set_fit(a, Fit(tier="excluded", score=3, reasons=["location: Pune"]))
        r = self.s.get_job(a)
        self.assertEqual((r["tier"], r["score"], r["places"]), ("excluded", 3, ["Pune", "India"]))
        self.s.set_fit(a, Fit(tier="other", score=20), places=["Remote"])
        self.assertEqual(self.s.get_job(a)["places"], ["Remote"])
        self.s.set_fit(999, Fit(tier="other", score=20))

    def test_rescore_all_writes_every_fit_and_reads_first_seen(self):
        a = self.add(1, "Bengaluru", tier="strong", sc=95)
        seen = []

        def fn(j):
            seen.append(getattr(j, "first_seen", None))
            return score(j, backend(locations=["Pune"]))
        self.assertEqual(self.s.rescore_all(fn), 1)
        r = self.s.get_job(a)
        self.assertEqual(r["tier"], "excluded")
        self.assertEqual(r["places"], ["Bengaluru", "India"])
        self.assertTrue(seen[0])
        self.assertIsInstance(matching.SCORE_VERSION, int)


if __name__ == "__main__":
    unittest.main()
