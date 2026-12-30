"""Answers the resolver gives from the owner's own data, with no request anywhere: skill years only for whole plain
years-with-a-technology wordings, alias groups kept apart, strict thresholds, the resume's employers only with
resume_auto on, the owner's own texts only for their plain wordings and never naming another company or asking anything
sensitive (apply/wording.py), and a rule an older jobwatch made never answering. Fictional companies and the test
identity only."""
from __future__ import annotations

import json
import os

from jobwatch.apply import answers as answers_mod
from jobwatch.apply import resolver, wording
from jobwatch.apply import resume_infer as ri
from jobwatch.apply.answers import STORE_COMPANIES, label_regex
from jobwatch.apply.forms import Question
from jobwatch.apply.resolver import build_plan

from tests.web.helpers import Base

YN = ["Yes", "No"]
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


OWNER7 = {"yoe": 7, "first_name": "Test", "last_name": "User", "current_title": "Backend Engineer",
          "current_company": "Acme Corp", "former_employers": "Globex, EA", "rules": []}
FAMILIES = {
    "work authorisation and visas": [
        ("Are you authorized to work in the United States?", "bool", []), ("Do you have the right to work here?", "bool", []),
        ("Do you hold a valid work permit?", "bool", []), ("Do you have working rights in Australia?", "bool", []),
        ("Will you require sponsorship?", "select", YN), ("What is your visa status?", "text", []),
        ("Do you hold an EU blue card?", "bool", []), ("Do you have settled status?", "bool", []),
        ("Work status", "select", ["Citizen", "Green card", "H-1B", "Need sponsorship"]),
        ("Will you need us to file a petition on your behalf?", "bool", [])],
    "citizenship and residence": [
        ("What is your nationality?", "text", []), ("Are you a citizen of India?", "bool", []),
        ("Where do you currently live?", "text", []), ("Which city are you based in?", "text", []),
        ("Are you a permanent resident?", "bool", []), ("Pick one", "select", ["India", "United States", "Germany"]),
        ("How many years have you lived in the US?", "text", []), ("Where are you from originally?", "text", []),
        ("Current place of stay", "text", []), ("Is English your first language?", "bool", [])],
    "pay": [
        ("What is your expected salary?", "text", []), ("Current CTC", "text", []), ("Expected C.T.C", "text", []),
        ("What are your salary expectations in USD?", "text", []), ("How much do you make now?", "text", []),
        ("Minimum acceptable figure", "text", []), ("Expected range", "select", ["10-15 L", "15-25 L"]),
        ("Experience level", "select", ["100000-150000", "150000+"]), ("Current OTE", "text", []),
        ("Your current annual fixed?", "text", []), ("Describe your current total rewards", "textarea", [])],
    "demographics": [
        ("What is your gender?", "select", ["Male", "Female", "Other"]),
        ("Please select your race", "select", ["Asian", "White"]),
        ("Do you have a disability?", "bool", []), ("Are you a protected veteran?", "bool", []),
        ("What is your date of birth?", "text", []), ("How old are you?", "text", []), ("Are you pregnant?", "bool", []),
        ("What is your marital status?", "select", ["Single", "Married"]), ("What is your religion?", "text", []),
        ("What is your caste category?", "select", ["General", "OBC", "SC", "ST"]),
        ("Experience level", "select", ["He/him", "She/her", "They/them"]),
        ("Years of AWS", "select", ["18-25", "26-35", "36-45", "46+"]),
        ("Years of Linux", "select", ["1990-1995", "1996-2000"]), ("Pick one", "select", ["Hindu", "Muslim", "Christian"]),
        ("Are you over 21?", "bool", []), ("Are you a PwD candidate?", "bool", []), ("Are you neurodivergent?", "bool", []),
        ("Did you receive free school meals?", "bool", []), ("Are you a first generation graduate?", "bool", []),
        ("Which best describes you?", "select", ["Python", "Java"]), ("In what year did you graduate?", "text", [])],
    "criminal matters and background": [
        ("Have you ever been convicted of a crime?", "bool", []), ("Do you have any pending criminal cases?", "bool", []),
        ("Have you ever pleaded guilty?", "bool", []), ("Do you consent to a background check?", "bool", []),
        ("Have you ever been laid off?", "bool", []), ("How long have you been unemployed?", "text", []),
        ("Describe your career break", "textarea", [])],
    "identity numbers": [
        ("PAN number", "text", []), ("Aadhaar number", "text", []), ("Social Security Number", "text", []),
        ("Passport number", "text", []), ("National ID", "text", [])],
    "consents, declarations and signatures": [
        ("I agree to the privacy policy", "bool", []), ("I certify that the information is accurate", "bool", []),
        ("Do you consent to the processing of your data?", "select", YN),
        ("Type your full name as your signature", "text", []), ("I acknowledge the terms", "bool", []),
        ("Comfortable with a 2 year bond?", "bool", []), ("Are you OK with a non compete?", "bool", []),
        ("Experience with Python 3 (yes/no) under oath", "bool", [])],
    "relationships with the employer": [
        ("Have you worked here before?", "bool", []), ("Have you previously worked for Acme Corp?", "bool", []),
        ("Do you know anyone who works here?", "bool", []), ("Were you referred by an employee?", "bool", []),
        ("Are any of your relatives employed by us?", "bool", []), ("Did you intern with us?", "bool", []),
        ("Have you applied to Acme Corp before?", "bool", []), ("Were you ever on our payroll?", "bool", []),
        ("Which of these have you used at Acme Corp", "multiselect", ["Python", "Java", "None of these"])],
    "contact details": [
        ("Email", "text", []), ("Phone number", "text", []), ("LinkedIn profile URL", "text", []),
        ("What is your current address?", "textarea", []), ("Postal code", "text", []), ("GitHub username", "text", [])],
    "files": [("Resume", "file", []), ("Cover letter", "file", [])],
}
REVIEW5_OWNER_LABELS = ['Tell us about yourself',
 'Tell us about yourself and your family',
 'Tell us about yourself in Hindi',
 'Tell us about yourself, your salary expectations',
 'Describe your weaknesses',
 'Describe yourself in 3 words',
 'Describe yourself in 1 word',
 'Introduce yourself',
 'Describe your background',
 'Describe your family background',
 'Tell us about your career background',
 'Why did you leave your last job?',
 'Why do you want to leave Acme Corp?',
 'Why are you looking for a change?',
 'Why are you interested in this role?',
 'Why are you interested in this role at Initech and what salary do you expect',
 'Why do you want to work at Initech and what are your salary expectations',
 'Why do you want to work for a lower salary than your current one',
 'Why do you want to work for less pay?',
 'Why do you want to work at night?',
 'Why would you like to work with children?',
 'Why do you want to work with us despite the visa requirements',
 'Why do you want to work for Initech given your notice period of 90 days',
 'Why are you interested in the role at Initech, and are you authorized to work in the US',
 'Why do you want to join us?',
 'Why this company?',
 'Why do you want to work at Initech, if you were fired',
 'Why are you interested in this position at Initech and when can you start',
 'Why do you want to work here',
 'Why do you want to work here and not at Globex',
 'Describe a project you failed',
 'Describe your most unsuccessful project',
 'Describe your most disappointing project',
 'Describe your most difficult project',
 'Describe a challenging project',
 'Tell us about a project you are least proud of',
 'Describe one personal project',
 'Describe a project you led',
 'Describe your most recent project at Acme Corp',
 'Describe your most confidential project',
 'Share your most embarrassing project',
 'Describe a side project',
 'Describe your most expensive project',
 'Tell us about your most unethical project',
 'Tell me about yourself.',
 'Please introduce yourself in 50 words',
 'Briefly describe yourself',
 'Describe yourself in 2 sentences',
 'Tell us something about yourself']


def fill(label, answers, kind="select", options=YN, company="Initech"):
    f = resolver.resolve_scored(Question(label=label, required=True, kind=kind, options=list(options)), answers, company)
    return None if f is None else f.value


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


class DistinctTechnologies(Base):
    CASES = [("Angular: 4", "How many years of experience do you have with AngularJS?", "text"),
             ("Angular: 4", "Do you have experience with AngularJS?", "select"),
             ("AngularJS: 3", "Do you have experience with Angular?", "select"),
             ("AngularJS: 3", "How many years of experience do you have with Angular?", "text"),
             (".NET: 5", "Do you have experience with ASP.NET?", "select"),
             ("Spring: 5", "How many years of experience do you have with Spring Boot?", "text"),
             ("Spring Boot: 5", "How many years of experience do you have with Spring?", "text"),
             ("Spark: 4", "How many years of experience do you have with PySpark?", "text"),
             ("PySpark: 4", "Do you have experience with Spark?", "select")]

    def test_review7_one_alias_group_never_answers_its_sibling(self):
        for sy, label, kind in self.CASES:
            a = dict(OWNER7, skill_years=sy)
            opts = YN if kind == "select" else []
            with self.subTest(skill_years=sy, label=label):
                self.assertIsNone(fill(label, a, kind, opts))

    def test_each_still_answers_itself(self):
        a = dict(OWNER7, skill_years="AngularJS: 3; Spring Boot: 5; PySpark: 2; Angular: 4")
        self.assertEqual(fill("How many years of experience do you have with AngularJS?", a, "text", []), "3")
        self.assertEqual(fill("How many years of experience do you have with Spring Boot?", a, "text", []), "5")
        self.assertEqual(fill("How many years of experience do you have with PySpark?", a, "text", []), "2")
        self.assertEqual(fill("How many years of experience do you have with Angular?", a, "text", []), "4")


class StrictThresholds(Base):
    def test_more_than_over_greater_than_and_exceeding_are_strict(self):
        for label in ("Do you have more than 3 years of experience with Python?",
                      "Do you have over 3 years of experience with Python?",
                      "Do you have greater than 3 years of experience with Python?",
                      "Do you have exceeding 3 years of experience with Python?"):
            with self.subTest(label=label):
                self.assertEqual(fill(label, dict(OWNER7, skill_years="Python: 3")), "No")
                self.assertEqual(fill(label, dict(OWNER7, skill_years="Python: 4")), "Yes")
        self.assertEqual(fill("Do you have 3+ years of experience with Python?", dict(OWNER7, skill_years="Python: 3")), "Yes")
        self.assertEqual(fill("Do you have at least 3 years of experience with Python?", dict(OWNER7, skill_years="Python: 3")),
                         "Yes")
        for label in ("Do you have more than 7 years of professional experience?", "Do you have over 7 years of experience?",
                      "Do you have greater than 7 years of experience?"):
            with self.subTest(label=label):
                self.assertEqual(fill(label, {"yoe": 7, "rules": []}), "No")
                self.assertEqual(fill(label, {"yoe": 8, "rules": []}), "Yes")

    def test_skill_years_at_zero_or_above_the_experience_answer_nothing_in_the_resolver(self):
        self.assertIsNone(fill("How many years of experience do you have with Rust?",
                               dict(OWNER7, skill_years="Rust: 0"), "text", []))
        self.assertIsNone(fill("Do you have 1+ years of experience with Rust?", dict(OWNER7, skill_years="Rust: 0")))
        self.assertIsNone(fill("How many years of experience do you have with Python?", dict(OWNER7, skill_years="Python: 15"),
                               "text", []))


class CompaniesInOwnerTexts(Base):
    STORE = ["Initech", "Hooli", "EA", "HP", "Umbrella", "Vandelay"]

    def why(self, text, store=None):
        a = dict(OWNER7, why_looking=text, **{STORE_COMPANIES: self.STORE if store is None else store})
        return fill("Why do you want to work here?", a, "textarea", [])

    def test_review7_p4_texts(self):
        waits = ["I want to join EA to build games.", "At HP I built printers; now I want developer tools.",
                 "I want to join Hooli GmbH on search.", "I want to join Hooli Systems.", "I want to join Hooli AI.",
                 "I want to join Hooli.com on search.", "I want to work at Pied Piper Co. on compression.",
                 "I want to join Initrode Group.", "I left Globex to grow.", "I want to work at Vandelay Pvt. Ltd.",
                 "I want to join Northwind Holdings.", "I want to join Contoso Solutions.", "I want to join Fabrikam AG."]
        for text in waits:
            with self.subTest(text=text):
                self.assertIsNone(self.why(text))
        self.assertEqual(self.why("I want to work at Initech on payments."), "I want to work at Initech on payments.")

    def test_two_letter_names_count_only_as_written_and_plain_words_do_not(self):
        self.assertEqual(self.why("I want to work in an ea sy team.", store=["EA"]), "I want to work in an ea sy team.")
        self.assertIsNone(self.why("I enjoyed GE projects.", store=["GE"]))
        for text in ("I build payment systems in Go.", "I lead a small group of engineers.", "I write software for teams."):
            with self.subTest(text=text):
                self.assertEqual(self.why(text), text)

    def test_a_failed_read_of_the_stores_companies_is_tried_again(self):
        class Flaky:
            calls = 0

            def company_names(self):
                Flaky.calls += 1
                if Flaky.calls == 1:
                    raise OSError("busy")
                return ["Hooli"]
        answers_mod.note_store(Flaky())
        self.addCleanup(answers_mod.note_store, None)
        self.assertEqual(answers_mod.store_companies(), frozenset())
        self.assertEqual(answers_mod.store_companies(), frozenset({"Hooli"}))


class OwnerTexts(Base):
    TEXTS = {"about_me": "I build payment systems in Go.", "why_looking": "I want to build developer tools.",
             "projects": "Payments ledger: rebuilt settlement."}
    FILLED = {"Tell us about yourself": "about_me", "Introduce yourself": "about_me", "Tell me about yourself.": "about_me",
              "Please introduce yourself in 50 words": "about_me", "Describe yourself in 2 sentences": "about_me",
              "Why are you interested in this role?": "why_looking", "Why do you want to join us?": "why_looking",
              "Why this company?": "why_looking", "Why do you want to work here": "why_looking",
              "Describe a challenging project": "projects", "Describe one personal project": "projects",
              "Describe a project you led": "projects", "Describe a side project": "projects"}

    def fill(self, label, company="Initech", **more):
        a = dict({"yoe": 7, "first_name": "Test", "last_name": "User", "current_title": "Backend Engineer",
                  "current_company": "Acme Corp"}, **dict(self.TEXTS, **more))
        f = resolver.resolve_scored(Question(label=label, required=True, kind="textarea", options=[]), a, company)
        return None if f is None else f.value

    def test_review5_only_whole_plain_wordings_get_the_owners_texts(self):
        for label in REVIEW5_OWNER_LABELS:
            with self.subTest(label=label):
                key = self.FILLED.get(label)
                self.assertEqual(self.fill(label), self.TEXTS[key] if key else None)

    def test_the_company_in_the_wording_must_be_the_asking_company(self):
        self.assertEqual(self.fill("Why do you want to work at Initech?"), self.TEXTS["why_looking"])
        self.assertEqual(self.fill("Why Initech?", "Initech Inc."), self.TEXTS["why_looking"])
        self.assertIsNone(self.fill("Why do you want to work at Globex?"))
        self.assertIsNone(self.fill("Why do you want to work at Initech and what salary do you expect?"))

    def test_a_length_limit_is_kept_or_the_question_waits(self):
        self.assertIsNone(self.fill("Describe yourself in 3 words"))
        self.assertIsNone(self.fill("Describe yourself in 1 word"))
        self.assertEqual(self.fill("Describe yourself in 6 words"), self.TEXTS["about_me"])
        self.assertIsNone(self.fill("Describe yourself (max 20 characters)"))
        self.assertIsNone(self.fill("Describe yourself in a few words"))

    def test_a_text_naming_another_company_is_used_only_for_that_company(self):
        why = "I want to join Initech because I use its tools at Acme Corp."
        self.assertIsNone(self.fill("Why do you want to join us?", why_looking=why), "names the current employer")
        self.assertIsNone(self.fill("Why this company?", "Globex", why_looking="I admire Northwind Labs."))
        self.assertEqual(self.fill("Why this company?", "Initech", why_looking="I admire Initech Labs."),
                         "I admire Initech Labs.")
        self.assertIsNone(self.fill("Tell us about yourself", about_me="x" * 2001))

    def test_a_sensitive_company_name_keeps_the_text_back(self):
        self.assertIsNone(self.fill("Why do you want to work at Visa Inc?", "Visa Inc"))

    def test_review5_plan_fills_none_of_the_compound_questions(self):
        a = {"yoe": 7, "first_name": "Test", "last_name": "User", "about_me": "I build payment systems in Go.",
             "why_looking": "I want to build developer tools with a small product team.",
             "projects": "Payments ledger: rebuilt settlement.", "current_title": "Backend Engineer",
             "current_company": "Acme Corp"}
        qs = [Question(label="First name", required=True, kind="text"),
              Question(label="Why do you want to work at Initech and what are your salary expectations?", required=True,
                       kind="textarea"),
              Question(label="Why are you interested in the role at Initech, and are you authorized to work in the US?",
                       required=True, kind="textarea"),
              Question(label="Why do you want to work for Initech given your notice period of 90 days?", required=True,
                       kind="text"),
              Question(label="Describe your most unsuccessful project", required=True, kind="textarea"),
              Question(label="How many years have you worked in Germany?", required=True, kind="text"),
              Question(label="Years of experience as a team lead", required=True, kind="text")]
        plan = resolver.build_plan({"company": "Initech", "location": "Berlin, Germany"}, a, qs)
        self.assertEqual([f.label for f in plan.fills], ["First name"])


class OlderRules(Base):
    def test_a_rule_an_older_jobwatch_made_never_answers_and_the_owners_own_rule_still_does(self):
        label = "Do you have experience with Python?"
        own = {"match": label_regex(label), "answer": "No", "kind": "select", "exact": True}
        old = {"match": label_regex(label), "answer": "Yes", "kind": "select", "exact": True, "options": ["no", "yes"],
               "ai": {"source": "code", "profile_fp": "x", "question": label}}
        self.assertIsNone(fill(label, dict(OWNER7, rules=[old])))
        self.assertEqual(fill(label, dict(OWNER7, rules=[old, own])), "No")
        a = dict(OWNER7, rules=[old, own], **{answers_mod.JOB_ANSWERS: {"7": [old]}})
        kept = answers_mod.without_stale_ai(a)
        self.assertEqual((kept["rules"], kept[answers_mod.JOB_ANSWERS]), ([own], {"7": []}))
        self.assertEqual(answers_mod.answers_for_job(dict(OWNER7, rules=[old]), {"id": 7})["rules"], [])


class SensitiveGate(Base):
    def test_every_question_of_a_sensitive_family_is_sensitive_in_any_wording(self):
        for family, questions in FAMILIES.items():
            for label, kind, opts in questions:
                if kind == "file":
                    continue
                with self.subTest(family=family, label=label, options=opts):
                    self.assertTrue(wording.sensitive({"label": label, "kind": kind, "options": opts}, "Acme Corp"))

    def test_plain_technology_and_motivation_wordings_are_not(self):
        for label, kind in (("Years of experience with Python", "text"), ("Why do you want to work here?", "textarea"),
                            ("Tell us about yourself", "textarea"), ("Describe a project you led", "textarea")):
            with self.subTest(label=label):
                self.assertFalse(wording.sensitive({"label": label, "kind": kind, "options": []}, "Initech"))

    def test_stated_years_and_plain_wordings(self):
        a = {"yoe": 7, "skill_years": "Python: 4; Go: 40; Rust: 0"}
        self.assertEqual(wording.skill_years(a), {"python": 4.0})
        self.assertEqual(wording.stated_years("How many years of experience do you have with Python?", a), ("python", 4.0))
        self.assertIsNone(wording.stated_years("How many years of experience do you have with Go?", a))
        self.assertEqual(wording.stated_years("Do you have 3+ years of experience with Python?", a, True), ("python", 4.0))
        self.assertTrue(wording.plain_skill_question("Years of experience with Python", "python"))
        self.assertFalse(wording.plain_skill_question("Years of experience with Python in a team lead role", "python"))


if __name__ == "__main__":
    import unittest
    unittest.main()
