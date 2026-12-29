"""The round-6 review of AI answers and the owner's own texts: year-range choices in months and years, the resume's employers
only with resume_auto on, owner texts naming any other company (the job store's companies too) waiting, skill years only for
whole plain years-with-a-technology wordings, placeholder and job-status names, the total years never in a textarea, length
limits in lines, skill years above the experience dropped. Fictional companies and the test identity only."""
from __future__ import annotations

import json
import os

from jobwatch.ai import answer
from jobwatch.apply import answers as answers_mod
from jobwatch.apply import resolver
from jobwatch.apply import resume_infer as ri
from jobwatch.apply.forms import Question
from jobwatch.apply.resolver import build_plan

from tests.ai.test_answer import AiBase
from tests.web.helpers import Base

MIX = ["Less than 6 months", "6 months to 1 year", "1-3 years", "3-5 years", "5+ years"]
MIX2 = ["0-6 months", "6-12 months", "1-2 years", "2+ years"]
MON = ["0-6 months", "6-12 months", "12+ months"]
OWNER = {"yoe": 7, "first_name": "Test", "last_name": "User", "current_title": "Backend Engineer",
         "current_company": "Acme Corp", "former_employers": "Globex"}
RESUME = ("Test User\nBackend Engineer\ntest@example.com | +1 555 0100\n\nEXPERIENCE\n"
          "Globex Corporation | Backend Engineer | Jan 2019 - Present\nBuilt payment services.\n"
          "Umbrella Labs | Software Engineer | Jun 2016 - Dec 2018\nBuilt search.\n\n"
          "EDUCATION\nB.Tech in Computer Science, Example University, 2016\n")
WORKED = [("Have you ever worked for Globex Corporation?", "bool", [], "Initech"),
          ("Have you previously worked at Initech?", "bool", [], "Initech"),
          ("Have you worked for us before?", "select", ["Yes", "No"], "Initech"),
          ("Have you worked for us before?", "select", ["Yes", "No"], "Umbrella Labs"),
          ("Are you currently employed by Globex Corporation?", "bool", [], "Initech"),
          ("Have you ever been employed by Umbrella Labs?", "select", ["Yes", "No"], "Initech")]


def q(label, kind="text", options=()):
    return {"label": label, "kind": kind, "options": list(options)}


def years(skill_years, label, kind="select", options=()):
    a = {"yoe": 7, "skill_years": skill_years}
    return answer.code_answer(q(label, kind, options), answer.facts_of(None, a), "Initech")


class YearRangesInMonthsAndYears(Base):
    def test_each_choice_is_read_in_its_own_unit(self):
        label = "How many years of experience do you have with Rust?"
        self.assertEqual(years("Rust: 0.8", label, options=MIX), "6 months to 1 year")
        self.assertEqual(years("Rust: 0.5", label, options=MIX), "6 months to 1 year", "less than 6 months is under 0.5")
        self.assertEqual(years("Rust: 0.2", label, options=MIX), "Less than 6 months")
        self.assertEqual(years("Rust: 1.5", "Months of experience with Rust", options=MIX2), "1-2 years")
        self.assertEqual(years("Rust: 4", "Years of experience with Rust", options=MON), "12+ months")
        self.assertEqual(years("Rust: 0.75", "Months of experience with Rust", options=["0-6", "6-12", "12+"]), "6-12")
        self.assertEqual(years("Rust: 1.5", "Months of experience with Rust", "text"), "18")

    def test_a_number_in_no_choice_or_on_a_shared_edge_is_unknown(self):
        self.assertIsNone(years("Rust: 4.5", "Years of experience with Rust", options=["0", "1", "2", "3", "4", "5+"]))
        self.assertIsNone(years("Rust: 2.5", "Years of experience with Rust", options=["1 year", "2 years", "3 years"]))
        self.assertIsNone(years("Rust: 10", "Years of experience with Rust", options=["0-1", "1-3", "3-5", "5-10", "10+"]))

    def test_the_rule_made_fills_the_same_choice_at_fill_time(self):
        a = {"yoe": 7, "skill_years": "Rust: 0.8", "rules": []}
        d = q("Years of Rust", "select", MIX)
        f = answer.facts_of(None, a)
        ans = answer.code_answer(d, f, "Initech")
        it = answer._item(d, 1, "Initech", {"id": 1, "company": "Initech"})
        rule = answer._rule(it, d["label"], ans, answer._kept_marker(answer._LOCAL, it, answer._fingerprint(None, a), facts=f))
        fill = resolver.resolve_scored(Question(label=d["label"], required=True, kind="select", options=MIX),
                                       dict(a, rules=[rule]), "Initech")
        self.assertEqual(fill.value, "6 months to 1 year")


class ResumeEmployersNeedResumeAuto(Base):
    def answers(self, **over):
        path = os.path.join(self.tmp, "resume_emp.txt")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(RESUME)
        ri._FACTS_CACHE.clear()
        return dict({"yoe": 7, "first_name": "Test", "last_name": "User", "resume_path": path, "rules": [],
                     "former_employers": "", "current_company": "", "worked_here_before": None}, **over)

    def test_off_the_resume_never_answers_worked_here_before(self):
        a = self.answers()
        self.assertEqual(resolver._resume_employers(a), ([], False))
        for label, kind, opts, company in WORKED:
            question = Question(label=label, required=True, kind=kind, options=opts)
            with self.subTest(label=label, company=company):
                self.assertIsNone(resolver.resolve(question, a, company))
                self.assertEqual(build_plan({"company": company}, a, [question]).fills, [])

    def test_on_the_resume_employers_count_as_before(self):
        a = self.answers(resume_auto=True)
        self.assertEqual(resolver._resume_employers(a), ([("globex", True), ("umbrella labs", False)], True))
        f = resolver.resolve(Question(label=WORKED[0][0], required=True, kind="bool"), a, "Initech")
        self.assertIs(f.value, True)

    def test_the_owners_own_employer_fields_still_count(self):
        a = self.answers(former_employers="Umbrella Labs")
        f = resolver.resolve(Question(label="Have you worked for us before?", required=True, kind="select",
                                      options=["Yes", "No"]), a, "Umbrella Labs")
        self.assertEqual(f.value, "Yes")


class OwnerTextNamingAnotherCompany(Base):
    STORE = frozenset({"hooli", "umbrella", "pied piper", "initech", "globex"})

    def fill(self, text, label="Why do you want to work here?", company="Initech", store=STORE):
        a = dict(OWNER, why_looking=text, about_me=text, **({answers_mod.STORE_COMPANIES: store} if store else {}))
        return resolver.resolve_scored(Question(label=label, required=True, kind="textarea"), a, company)

    def test_review6_texts_naming_another_company_wait(self):
        for text in ("I am excited to join Hooli and work on its search product.",
                     "Hooli's mission to organise search speaks to me.",
                     "I want to work at Umbrella because of its research culture.", "I want to join Hooli Corp on search.",
                     "I want to join hooli inc on search.", "I want to join Vandelay Industries.",
                     "I want to join Pied Piper as its compression lead.", "I left Acme Corp to grow.",
                     "I loved my time at GLOBEX."):
            for label in ("Why do you want to work here?", "Tell us about yourself"):
                with self.subTest(text=text, label=label):
                    self.assertIsNone(self.fill(text, label))

    def test_a_text_naming_only_the_asking_company_is_used(self):
        self.assertEqual(self.fill("I want to work at Initech on payments.").value, "I want to work at Initech on payments.")
        self.assertEqual(self.fill("I admire Initech Labs.").value, "I admire Initech Labs.")

    def test_the_job_stores_companies_are_read_from_the_noted_store_and_never_saved(self):
        self.add_job(1, "Backend Engineer", company="Hooli", token="hooli")
        self.add_job(2, "Backend Engineer", company="Pied Piper", token="piedpiper")
        answers_mod.note_store(self.store)
        self.addCleanup(answers_mod.note_store, None)
        self.assertTrue({"Hooli", "Pied Piper"} <= answers_mod.store_companies())
        self.assertIsNone(self.fill("I want to join Pied Piper as its compression lead.", store=None))
        self.assertEqual(answers_mod.answers_for_job({"rules": []}, self.store.get_job(1)), {"rules": []})
        answers_mod.save_answers({"why_looking": "x", answers_mod.STORE_COMPANIES: ["hooli"]})
        saved = json.loads(open(answers_mod.paths.answers_path(), encoding="utf-8").read())
        self.assertEqual(saved, {"why_looking": "x"})


class SkillYearsOnlyForPlainWordings(Base):
    WAIT = ["How many years of experience do you have with Python in a team lead role?",
            "How many years of experience do you have using Python for machine learning?",
            "How many of the last 5 years have you used Python?", "How many years ago did you last use Python?",
            "How many years of experience do you have managing Python developers?",
            "How many years of professional experience do you have with Python, excluding internships?",
            "How many years of experience do you have with Python in the United States?",
            "How many years of experience teaching Python do you have?", "How many years since you last used Python?",
            "How many years of Python experience does your current team have?",
            "Years of experience with Python on Windows",
            "How many years of experience with Python do you have outside of school?",
            "Do you have 5+ years of experience with Python in the US?"]
    OWN = {"yoe": 7, "skill_years": "Python: 4; Java: 6; C: 3; Go: 2", "rules": []}

    def accepted(self):
        rules = [{"match": ri.skill_rule_regex(c), "answer": n, "kind": k} for c, n in (("python", "4"), ("java", "6"))
                 for k in ("text", "select")]
        return {"yoe": 7, "rules": rules}

    def fill(self, label, a, kind="text"):
        f = resolver.resolve_scored(Question(label=label, required=True, kind=kind), a, "Initech")
        return None if f is None else f.value

    def test_narrower_questions_wait_on_both_paths(self):
        for label in self.WAIT:
            kind = "bool" if label.startswith("Do you") else "text"
            with self.subTest(label=label):
                self.assertIsNone(self.fill(label, self.OWN, kind))
                self.assertIsNone(self.fill(label, self.accepted(), kind))

    def test_plain_wordings_still_get_the_years(self):
        for label, want in (("How many years of Java experience do you have?", "6"),
                            ("How many years of experience with Golang?", "2"), ("How many years of experience with C?", "3"),
                            ("Years of experience with Python", "4")):
            with self.subTest(label=label):
                self.assertEqual(self.fill(label, self.OWN), want)
        self.assertEqual(self.fill("How many years of Java experience do you have?", self.accepted()), "6")
        self.assertEqual(self.fill("Years of experience with Python", self.accepted()), "4")
        self.assertIs(self.fill("Do you have 5+ years of experience with Python?", self.OWN, "bool"), False)


class NamesTotalsLimits(AiBase):
    def test_placeholder_and_job_status_names_are_no_facts(self):
        for title in ("Job Seeker", "Available Immediately", "Student", "Fresher", "Senior Engineer (contract ending)",
                      "Senior Engineer - Contract Ending", "Engineer Ending Soon"):
            with self.subTest(title=title):
                self.assertEqual(answer._name_like(title), "")
        for company in ("Undisclosed", "NDA", "Various", "Multiple Clients", "Startup", "Acme Corp Acquired",
                        "Acme Corp Formerly"):
            with self.subTest(company=company):
                self.assertEqual(answer._name_like(company), "")

    def test_the_total_years_never_fill_a_textarea(self):
        a = {"yoe": 7, "rules": []}
        for kind, want in (("textarea", None), ("text", "7")):
            f = resolver.resolve_scored(Question(label="Years of experience", required=True, kind=kind), a, "Initech")
            self.assertEqual(None if f is None else f.value, want)
        f = resolver.resolve_scored(Question(label="Years of experience", required=True, kind="select",
                                             options=["0-2", "3-5", "6-10", "10+"]), a, "Initech")
        self.assertEqual(f.option, "6-10")

    def test_a_line_limit_counts_long_lines_too(self):
        text = "word " * 50
        a = dict(OWNER, about_me=text.strip())
        for limit, filled in (("in 2 lines", False), ("in 3 lines", True), ("in 1 line", False)):
            f = resolver.resolve_scored(Question(label="Tell us about yourself " + limit, required=True, kind="textarea"),
                                        a, "Initech")
            with self.subTest(limit=limit):
                self.assertEqual(f is not None, filled)

    def test_skill_years_above_the_experience_are_dropped_whole(self):
        f = answer.facts_of(None, dict(OWNER, skill_years="Python: 0.5; Go: 40; Java: 3"))
        self.assertEqual(f.skills, {"python": 0.5, "java": 3.0})
        self.assertIsNone(answer.code_answer(q("Do you have experience with Go?", "bool"), f, "Initech"))
        self.assertEqual(answer.about_text(f), "Backend Engineer with 7 years of experience, most recently at Acme Corp. "
                                               "I work with Java and Python.")

    def test_many_years_is_no_plain_technology_question(self):
        self.assertIsNone(answer.shape(q("Do you have many years of Python experience?", "bool")))

    def test_the_event_says_where_answers_come_from(self):
        self.apply.answers["skill_years"] = "Python: 4; PostgreSQL: 3"
        jid = self.park(1, "Acme Corp", [("Do you have experience with PostgreSQL?", "select", ["Yes", "No"])])
        answer.answer_waiting(self.store)
        self.assertTrue(jid)
        texts = [str(e.get("message")) for e in self.store.recent_events(50)]
        self.assertTrue(any("skill years, saved answers, Facts about me, resume and LinkedIn profile" in t for t in texts),
                        texts)


if __name__ == "__main__":
    import unittest
    unittest.main()
