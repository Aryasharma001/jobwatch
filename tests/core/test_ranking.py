"""Ranking for MVP v2: stack words, the Auto gate (matching.auto_ok), checkable facts (matching.explain), the years parser and the
new-graduate rule. Pure functions, no I/O."""
from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone

from jobwatch import matching
from jobwatch.matching import auto_ok, explain, has_hard_mismatch, parse_required_yoe, score, stack_hits
from jobwatch.models import Job, Profile

NOW = datetime.now(timezone.utc).replace(microsecond=0)
GO_DESC = "3-5 years of experience building services in Go with PostgreSQL. Code reviews, REST APIs, production systems."


def days_ago(n):
    return (NOW - timedelta(days=n)).strftime("%Y-%m-%dT%H:%M:%SZ")


def job(title="Backend Engineer", location="Bengaluru, India", desc=GO_DESC, posted=None, **kw):
    return Job(source="greenhouse", company="Acme Corp", token="acme", id="1", title=title, location=location,
               posted=days_ago(2) if posted is None else posted, description=desc, **kw)


def prof(**kw):
    base = dict(yoe=4.0, families=["backend"], locations=["India"], allow_remote=True, stack_words=["Go", "Postgres", "Java"])
    base.update(kw)
    return Profile(**base)


class TestYearsParser(unittest.TestCase):
    def test_years_without_the_word_experience(self):
        for text, want in [("Requirements: 5+ years of backend development.", (5, None)),
                           ("3+ years of Go, gRPC and Kubernetes.", (3, None)),
                           ("2+ years building backend systems in Go.", (2, None)),
                           ("2+ years with React and Node.js.", (2, None)),
                           ("You bring 4 years writing production Java.", (4, None))]:
            self.assertEqual(parse_required_yoe(text), want, text)

    def test_a_requirement_after_we_is_not_company_history(self):
        for text, want in [("We are looking for a backend engineer with 2+ years of experience building RESTful APIs.",
                            (2, None)),
                           ("We have an opening for someone with 5+ years of experience in Go.", (5, None)),
                           ("We are hiring engineers who have 3+ years of experience.", (3, None))]:
            self.assertEqual(parse_required_yoe(text), want, text)

    def test_company_history_and_bare_numbers_still_ignored(self):
        for text in ["We have been operating for over 20 years and value experience.",
                     "We've been building software for over 10 years.",
                     "With over 10 years in business, we are a leader.",
                     "minimum of 5 years", "The contract runs 2 years.",
                     "We have been helping candidates for over 15 years in the industry. You will build APIs.",
                     "Your equity vests over 4 years with a one year cliff.",
                     "Our company has served customers like you for 20 years with pride.",
                     "We offer 2 years of paid tuition support.", "Join a team that has grown for 10 years in a row.",
                     "Our clients have trusted us for 8 years in a row."]:
            self.assertIsNone(parse_required_yoe(text), text)

    def test_a_match_that_names_experience_beats_an_earlier_blurb(self):
        for text, want in [("For over 15 years, we have helped teams ship. You have 3+ years of experience with Go.", (3, None)),
                           ("Acme Corp has been in business for 25 years. Requirements: 3+ years of experience.", (3, None)),
                           ("Named a best place to work 5 years in a row. You have 3+ years of experience in backend.",
                            (3, None)),
                           ("A 2 years warranty on hardware we sell. 3+ years of experience required.", (3, None)),
                           ("Parental leave of 2 years. 4+ years of backend development.", (4, None)),
                           ("We've been building developer tools for 12 years. You bring 2+ years of experience.", (2, None))]:
            self.assertEqual(parse_required_yoe(text), want, text)


class TestNewGraduate(unittest.TestCase):
    def test_new_grad_words_are_too_junior_from_two_years(self):
        for title in ["Software Engineer, New Grad 2027", "Graduate Software Engineer", "Fresher - Backend Developer",
                      "Campus Hire - Software Engineer", "New Graduate Backend Engineer"]:
            for yoe in (2.0, 3.0):
                f = score(job(title, desc=None), prof(yoe=yoe))
                self.assertEqual(f.tier, "excluded", (title, yoe))
                self.assertTrue(f.reasons[0].startswith("too junior: "), (title, f.reasons))
                self.assertTrue(has_hard_mismatch(f.reasons), title)

    def test_below_two_years_and_other_entry_words_are_unchanged(self):
        self.assertNotEqual(score(job("New Grad Software Engineer", desc=None), prof(yoe=1.0)).tier, "excluded")
        f = score(job("Junior Backend Engineer", desc=None), prof(yoe=3.0))
        self.assertFalse(has_hard_mismatch(f.reasons), f.reasons)


class TestStackHits(unittest.TestCase):
    def test_words_found_in_the_owner_order_and_spelling(self):
        self.assertEqual(stack_hits("2+ years of Go, gRPC and PostgreSQL", ["Java", "Postgres", "Go"]), ["Postgres", "Go"])

    def test_aliases_from_the_resume_skill_list(self):
        for text, word in [("Services in Golang", "Go"), ("We use node.js", "Node"), ("k8s and Helm", "Kubernetes"),
                           ("Python3 services", "Python"), ("Spring Boot microservices", "Spring"), ("In Go or Java.", "Go"),
                           ("C/C++ on Linux", "C"), ("TypeScript and React", "react"), ("Java, Spring Boot", "springboot"),
                           ("Java and springboot", "Spring Boot"), ("React and React Native", "React")]:
            self.assertEqual(stack_hits(text, [word]), [word], (text, word))

    def test_free_words_match_whole_words_and_plurals(self):
        self.assertEqual(stack_hits("Build Microservices and distributed systems", ["microservice", "Distributed Systems"]),
                         ["microservice", "Distributed Systems"])
        self.assertEqual(stack_hits("A microservicesque idea", ["microservice"]), [])

    def test_lookalikes_are_not_hits(self):
        for text, word in [("Go beyond what is asked", "Go"), ("JavaScript and HTML", "Java"), ("Meet C-level executives", "C"),
                           ("We react quickly", "React"), ("R&D budget", "R"), ("Series C funding", "C"),
                           ("Go to market with sales", "Go"), ("React Native apps", "React"), ("react native apps", "React")]:
            self.assertEqual(stack_hits(text, [word]), [], (text, word))

    def test_blank_and_duplicate_words(self):
        self.assertEqual(stack_hits("Go and Go", ["", " Go ", "go", None]), ["Go"])
        self.assertEqual(stack_hits("", ["Go"]), [])
        self.assertEqual(stack_hits(None, ["Go"]), [])


class TestRankOrder(unittest.TestCase):
    def test_core_skills_then_freshness_then_a_language_gap_then_a_related_role(self):
        p = prof()
        two = score(job(desc="3+ years of experience with Go and Postgres, code reviews."), p)
        one = score(job(desc="3+ years of experience with Go, code reviews."), p)
        one_b = score(job(desc="3+ years of experience with Go, code reviews.", posted=days_ago(9)), p)
        none = score(job(desc="3+ years of experience with Rust, code reviews."), p)
        related = score(job(title="Full Stack Engineer", desc="3+ years with Go, Java and Postgres."), p)
        self.assertEqual([two.tier, one.tier], ["strong", "strong"])
        self.assertEqual([f.score for f in (two, one, one_b, none, related)],
                         sorted((f.score for f in (two, one, one_b, none, related)), reverse=True))
        self.assertGreater(two.score, one.score)
        self.assertGreater(one.score, one_b.score)      # the same skills: the fresher posting first
        self.assertGreater(one_b.score, none.score)     # the job's language is not one of yours
        self.assertGreater(none.score, related.score)   # a related role counts less than a language gap

    def test_without_stack_words_closeness_still_ranks_inside_the_tier(self):
        desc = "3+ years of experience with Go, code reviews."
        fresh, old = score(job(desc=desc, posted=days_ago(1)), prof(stack_words=[])), score(job(desc=desc, posted=days_ago(25)),
                                                                                           prof(stack_words=[]))
        self.assertEqual((fresh.tier, old.tier), ("strong", "strong"))
        self.assertGreater(fresh.score, old.score)


class TestAutoOk(unittest.TestCase):
    def ok(self, j, p=None, **kw):
        return auto_ok(j, p or prof(), now=NOW, **kw)

    def test_a_strong_described_fresh_located_job_with_a_stack_word(self):
        self.assertEqual(self.ok(job()), (True, "found: Go, Postgres"))

    def test_stretch_only_when_the_owner_opts_in(self):
        j = job(title="Full Stack Engineer", desc="3+ years with Go and Postgres, REST APIs.")
        ok, why = self.ok(j)
        self.assertFalse(ok)
        self.assertIn("stretch", why)
        self.assertFalse(self.ok(j, prof(auto_scope="all"))[0])
        self.assertEqual(self.ok(j, prof(auto_scope="stretch")), (True, "found: Go, Postgres"))

    def test_other_tiers_say_the_first_reason(self):
        ok, why = self.ok(job(title="Senior Backend Engineer"), prof(yoe=1.0))
        self.assertFalse(ok)
        self.assertEqual(why, "not a match: asks 3+ yrs, you have 1")

    def test_needs_a_description(self):
        self.assertEqual(self.ok(job(desc=None)), (False, "description not read yet"))
        self.assertEqual(self.ok(job(desc="   ")), (False, "description not read yet"))

    def test_needs_a_stated_location(self):
        anywhere = prof(locations=[])
        self.assertEqual(self.ok(job(location=""), anywhere), (False, "location not stated"))
        self.assertTrue(self.ok(job(location="", remote=True), anywhere)[0])

    def test_posted_21_days_ago_or_less(self):
        self.assertTrue(self.ok(job(posted=days_ago(21)))[0])
        self.assertEqual(self.ok(job(posted=days_ago(22))), (False, "posted 22 days ago (Auto takes jobs up to 21 days old)"))
        self.assertEqual(self.ok(job(posted="")), (False, "posting date unknown"))

    def test_needs_stack_words_and_a_hit(self):
        strong = score(job(), prof())
        self.assertEqual(self.ok(job(), prof(stack_words=[]), fit=strong), (False, "add your stack words in Setup"))
        self.assertEqual(self.ok(job(), prof(stack_words=["Rust", "Elixir", "Scala"]), fit=strong),
                         (False, "none of your stack words in the job text"))

    def test_a_stored_row_uses_its_stored_fit(self):
        row = {"title": "Backend Engineer", "location": "Bengaluru", "description": GO_DESC, "posted_ts": days_ago(3),
               "posted": "", "remote": 0, "tier": "strong", "reasons": ["role: backend"], "first_seen": ""}
        self.assertEqual(self.ok(row), (True, "found: Go, Postgres"))
        self.assertEqual(self.ok(dict(row, tier="stretch"))[0], False)
        self.assertEqual(self.ok(dict(row, tier="other", reasons=["location: Paris"])), (False, "not a match: location: Paris"))

    def test_a_given_fit_is_used(self):
        f = score(job(), prof())
        f.tier = "stretch"
        self.assertFalse(self.ok(job(), fit=f)[0])


class TestExplain(unittest.TestCase):
    def test_checkable_facts(self):
        self.assertEqual(explain(job(), prof(), now=NOW),
                         ["found: Go, Postgres", "asks 3-5 years, you have 4", "Bengaluru, India", "posted 2 days ago"])

    def test_level_open_years_and_misses(self):
        j = job(title="Senior Backend Engineer", desc="6+ years of experience with Rust.", posted=days_ago(0))
        self.assertEqual(explain(j, prof(yoe=3.5), now=NOW),
                         ["none of your skills found", "asks 6+ years, you have 3.5", "title level: senior",
                          "Bengaluru, India", "posted today"])

    def test_unknowns(self):
        self.assertEqual(explain(job(location="", desc=None, posted=""), prof(stack_words=[]), now=NOW),
                         ["years not stated", "location not stated", "posting date unknown"])
        self.assertEqual(explain(job(desc=None), prof(), now=NOW)[0], "description not read yet")
        self.assertEqual(explain(job(title="Golang Engineer", desc=None), prof(), now=NOW)[0], "found: Go")

    def test_every_resume_skill_core_words_first(self):
        j = job(desc="Go, PostgreSQL, Docker and Kubernetes in production. 3+ years of experience.")
        self.assertEqual(explain(j, prof(skills=["Kubernetes", "Docker", "Python"]), now=NOW)[0],
                         "found: Go, Postgres, Kubernetes, Docker")
        self.assertEqual(explain(job(location="", remote=True, posted=days_ago(1)), prof(), now=NOW)[2:],
                         ["Remote", "posted 1 day ago"])

    def test_a_stored_row_without_a_posting_date_uses_first_seen(self):
        seen = (NOW - timedelta(days=4)).astimezone().replace(tzinfo=None).isoformat(timespec="seconds")
        row = {"title": "Backend Engineer", "location": "Pune", "description": None, "posted": "", "posted_ts": "",
               "remote": 0, "first_seen": seen}
        self.assertEqual(explain(row, prof(), now=NOW)[-1], "first seen 4 days ago")

    def test_limits_are_published(self):
        self.assertEqual(matching.STACK_WORDS_LIMITS, (3, 8))
        self.assertEqual(matching.AUTO_MAX_AGE_DAYS, 21)
        self.assertEqual(Profile().stack_words, [])


if __name__ == "__main__":
    unittest.main()
