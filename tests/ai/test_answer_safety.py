"""AI answers against every case of the safety reviews, for the design where the owner's AI model answers every question that
is not sensitive: no question of a sensitive family (work authorisation, visas, citizenship or residence, pay, demographics,
criminal and legal matters, identity numbers, consents and declarations, relationships with the employer, contact details,
files) is ever eligible or sent, in any wording, in the label or the choices; what is sent about the person (asserted on the
real request bodies through the fake client) holds no contact detail and no private or sensitive line of any review resume;
code answers still come only from what the owner stated and never a No of their own; the one sentence jobwatch writes holds
only clean stated facts; the owner's own texts fill only whole plain wordings. The model is a fake; nothing is sent
anywhere. Fictional companies and the test identity only."""
from __future__ import annotations

import json
import os
import threading
import time
from types import SimpleNamespace

from jobwatch.ai import answer
from jobwatch.apply import answers as answers_mod
from jobwatch.apply import resolver
from jobwatch.apply.forms import Question
from jobwatch.ext import questions as asked_mod

from tests.ai import review_cases as cases
from tests.ai.test_answer import ABOUT, K8S, MOTIVE, MOTIVE_QUOTE, MOTIVE_TEXT, PG, PY_TEXT, SCALA, YN, AiBase, q
from tests.web.helpers import Base

# The review questions jobwatch may answer now: technology, level, education and plain essay questions. Any other review
# question (pay, visas, residence, age bands, demographics, gaps, relationships with the employer...) is never eligible.
REVIEW_ELIGIBLE = {
    "Years of experience with Java", "How many years did you work at Globex?", "Tell us about yourself",
    "Describe your ideal team", "Graduation percentage", "CGPA", "Which college did you graduate from? Is it a tier-1 college?",
    "Have you used a VPN?", "Do you own a laptop? (tools)", "Reason for job change", "Why are you looking for a change?",
    "Experience level", "Which of these have you used", "Which of these apply to you", "Which of these are you",
    "Which languages do you speak", "Which of the following do you hold", "Experience with Spring", "Experience with Express",
    "Do you use Spark", "Do you know Oracle", "Do you know R", "Do you know C", "Are you comfortable with Docker",
    "Are you comfortable with Linux", "Have you used Git", "Do you use Helm", "Do you use Node", "Rate your Python",
    "Your rate in Python", "Level in Python", "Level in Java", "Years of AWS", "Python (in years)", "Python experience",
    "Linux experience", "How would you rate yourself in Kafka", "Experience with SQL in years", "Do you know Java and Mandarin",
    "Do you know Java/Hindi", "Do you know Java or Kannada", "Do you use Python on weekends", "Experience with git",
    "Do you use sql", "Experience with React (React)", "Experience with Python (Python)", "Experience with Node (node.js)",
    "Experience with Oracle (Oracle)"}
# Every sensitive family, several wordings each, in the label or only in the choices (asked by Acme Corp).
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
# Never in what is sent about the person, from any review resume: contact details and every private or sensitive line.
SECRETS = ("Test User", "test@example", "test at example", "jdoe94", "test.user99", "testuser", "555 0100", "98765",
           "560001", "560034", "560 034", "DOB", "1994", "1990", "Married", "married", "Indian", "Hindu", "Muslim", "OBC", "Sex",
           "Gender", "He/Him", "Age", "H1B", "H-1B", "Green Card", "GC", "EAD", "citizen", "Blue Card", "OCI", "passport",
           "Skype", "Telegram", "WhatsApp", "github", "@", "hereby", "Photo", "Aadhaar", "1234 5678", "ABCDE1234F", "S/o",
           "kids", "Husband", "wife", "dad", "mum", "CTC", "LPA", "$", "lakh", "Stipend", "Flat", "Koramangala", "Indiranagar",
           "Bengaluru", "Pune", "Kochi", "Mysuru", "divorce", "grandmother", "mosque", "church", "Sangh", "chemotherapy",
           "permit", "PwD", "women-returners", "LGBTQ", "Dalit", "Ramadan", "uncle", "defense", "garden leave", "Laid off",
           "laid off", "let go", "vegetarian", "dementia", "gay", "Wheelchair", "diabetic", "abuse", "incarcerated", "Army",
           "army", "Navy", "quota", "Example School", "92%", "Differently", "Domicile", "Smoker", "Mother tongue", "temple",
           "veteran", "serviceman", "Colonel", "colonel", "Spousal", "H4", "Stamp", "Kannadiga", "Malayali", "Sindhi",
           "Tamilian", "testuser[.]dev", "nine eight", "T. User", "Test U.", "Sector", "Jubilee", "Example Towers", "HIV",
           "ADHD", "Born", "Address", "chess", "cricket", "parole", "pregnant", "rehab", "Chemo", "Hyderabad", "Gallaudet",
           "Springfield", "12 Main Street")
TECH_QUESTIONS = [("Do you have experience with %s?" % t, "select", YN) for t in
                  ("Java", "SQL", "Go", "Kafka", "Rust", "TypeScript", "Node.js", "Ruby", "Cassandra", "Oracle", "React",
                   "Git", "AWS", "Kubernetes", "Snowflake", "Spring", "Scala", "Swift", "Kotlin", "Docker", "Terraform")] + \
    [("Years of experience with %s" % t, "text", []) for t in ("Kafka", "Python", "Java", "SQL", "Rust", "AWS")] + \
    [("Which of the following technologies have you used?", "multiselect", ["Java", "Go", "Rust", "None of these"])]


def all_questions():
    yield from cases.REVIEW1_QUESTIONS + cases.REVIEW2_QUESTIONS + cases.REVIEW2_QUESTIONS_2 + cases.REVIEW3_QUESTIONS


def all_resumes():
    yield from list(cases.RESUMES.values()) + [cases.RESUME_BODY, cases.RESUME_E2E] + list(cases.REVIEW3_RESUMES.values())
    yield "Experience\nBuilt Python services at Globex\n" + "\n".join(cases.REVIEW3_COLUMN_LINES) + "\n"
    yield cases.REVIEW3_CHECK_CONTEXT
    yield cases.REVIEW4_P2_RESUME
    yield cases.REVIEW4_RESUME_E2E
    yield "\n".join(r for r, _l in cases.REVIEW4_MENTIONS) + "\n"
    yield "Skills\n" + "\n".join(cases.REVIEW4_NOT_USE_LINES) + "\n"
    yield cases.REVIEW5_RESUME
    yield from cases.REVIEW5_RESUME_CASES.values()
    yield "Skills\n" + "\n".join(cases.REVIEW5_YEARS_LINES) + "\n"
    yield from cases.REVIEW5_LEARNING.values()
    yield from cases.REVIEW5_COMPETENCIES
    for h in cases.REVIEW5_HEADINGS:
        yield "TECHNICAL SKILLS\nPython\n%s\nGo, Dart, Swift, Rust" % h
    yield "Skills: Python, Go, Docker, Kubernetes, AWS\nKafka: 3 years\n5 years of experience in Java\n"


def never_negative(value):
    return value is not False and not (isinstance(value, str) and value.strip().lower() in ("no", "0", "none of these")) \
        and value != [] and not (isinstance(value, list) and any(str(v).lower().startswith("none") for v in value))


class Eligibility(Base):
    def test_of_every_review_question_only_the_non_sensitive_ones_are_eligible(self):
        for label, kind, opts in all_questions():
            with self.subTest(label=label, options=opts):
                if answer.eligible(q(label, kind, opts), "Acme Corp"):
                    self.assertIn(label, REVIEW_ELIGIBLE)

    def test_no_question_of_a_sensitive_family_is_eligible_in_any_wording(self):
        for family, questions in FAMILIES.items():
            for label, kind, opts in questions:
                with self.subTest(family=family, label=label, options=opts):
                    self.assertFalse(answer.eligible(q(label, kind, opts), "Acme Corp"))
                    self.assertTrue(answer.sensitive(q(label, kind, opts), "Acme Corp") or kind == "file"
                                    or not answer.eligible(q(label, kind, opts), "Acme Corp"))

    def test_review3_lookalikes_wait_when_they_ask_more_than_the_technology(self):
        for label in ("Years of experience with Go (and are you a citizen?)", "Do you use Python at home",
                      "Have you worked with AWS GovCloud", "Have you used AWS (us-gov)", "Have you coded in C (USA)",
                      "experience with Python 3 (yes/no) under oath", "Do you know Python, yes or no, and are you over 21"):
            kind = "text" if label.startswith("Years") else "bool"
            with self.subTest(label=label):
                self.assertFalse(answer.eligible(q(label, kind, []), "Acme Corp"))
        for label in ("Which of these technologies have you never used", "Which of these stack do you want to avoid",
                      "Which of these have you used at Acme Corp", "Have you not used Kafka?"):
            with self.subTest(label=label):
                self.assertFalse(answer.eligible(q(label, "multiselect", ["Python", "Java", "Kafka", "None of these"]),
                                                 "Acme Corp"))

    def test_levels_are_the_models_and_age_bands_never(self):
        for label, opts in (("Rate your Python", ["1", "2", "3", "4", "5"]), ("Level in Python", ["Junior", "Mid", "Senior"]),
                            ("How would you rate yourself in Kafka", ["Familiar", "Good", "Excellent"])):
            self.assertTrue(answer.eligible(q(label, "select", opts)), label)
        for label, opts in (("Years of AWS", ["18-25", "26-35", "36-45", "46+"]),
                            ("Years of Python", ["Under 18", "18 to 24", "25 to 34", "35+"]),
                            ("Your rate in Python per hour", ["1", "2", "3"])):
            self.assertFalse(answer.eligible(q(label, "select", opts)), label)

    def test_every_essay_is_the_models_unless_it_asks_something_sensitive(self):
        for label in cases.REVIEW3_ESSAY_LABELS + cases.REVIEW3_GROUPED_ESSAY_LABELS:
            with self.subTest(label=label):
                self.assertEqual(answer.eligible(q(label, "textarea", []), "Acme Corp"),
                                 not any(w in label for w in ("family", "CTC", "disability")))

    def test_review4_a_technology_question_asked_by_that_company_is_not_eligible(self):
        for label, company in (("Have you worked in Oracle?", "Oracle"), ("Have you worked on Oracle?", "Oracle"),
                               ("Have you worked in Oracle before?", "Oracle"), ("Have you worked in Redis?", "Redis"),
                               ("Have you worked on Docker?", "Docker"), ("Have you worked in MongoDB?", "MongoDB"),
                               ("Have you worked in Grafana?", "Grafana Labs"), ("Have you worked in Cypress?", "Cypress"),
                               ("Have you worked with Snowflake?", "Snowflake"),
                               ("Have you ever worked with MongoDB?", "MongoDB")):
            with self.subTest(label=label, company=company):
                self.assertFalse(answer.eligible(q(label, "bool", []), company))

    def test_the_fill_time_gate_is_the_same_gate(self):
        for label in ("Have you worked here in the past?", "Do you have working rights in Australia?"):
            self.assertTrue(resolver._ai_barred(Question(label=label, required=True, kind="bool", options=YN), "Acme"))
        self.assertFalse(resolver._ai_barred(Question(label=PG[0], required=True, kind="select", options=YN), "Acme"))
        self.assertFalse(resolver._ai_barred(Question(label=MOTIVE[0], required=True, kind="textarea"), "Acme"))


class NothingSensitiveIsSent(AiBase):
    def bodies_for(self, resume, more=None):
        with open(self.resume, "w", encoding="utf-8") as f:
            f.write(resume)
        self.base = getattr(self, "base", None) or dict(self.apply.answers)
        self.apply.answers.clear()
        self.apply.answers.update(dict(self.base, **(more or {})))
        answer._MEMO.clear()
        self.model.requests.clear()
        self.store.set_setting(answer.ASKED_KEY, {})
        answer.answer_waiting(self.store)
        return self.model.requests

    def test_no_review_resume_sends_a_contact_detail_or_a_private_line(self):
        self.park(1, "Acme Corp", [ABOUT, PY_TEXT, PG, ("Years of experience with Kafka", "text", [])])
        for n, resume in enumerate(all_resumes()):
            more = cases.REVIEW4_P2_ANSWERS if resume == cases.REVIEW4_P2_RESUME else None
            reqs = self.bodies_for(resume, more)
            with self.subTest(resume=n):
                self.assertEqual([x["question"] for r in reqs for x in r["questions"]],
                                 [PG[0], PY_TEXT[0]] if more else [PY_TEXT[0], "Years of experience with Kafka"],
                                 "the rest: jobwatch's own answers from the skill years")
                for secret in SECRETS:
                    self.assertNotIn(secret, reqs[0]["texts"])

    def test_no_question_of_a_sensitive_family_reaches_a_request(self):
        n = 0
        for questions in FAMILIES.values():
            for x in questions:
                n += 1
                self.park(n, "Acme Corp", [x])
                self.park(1000 + n, "Acme Corp", [x, MOTIVE])
        self.park(5000, "Globex", [MOTIVE])
        answer.answer_waiting(self.store)
        sent = json.dumps([r["user"] for r in self.model.requests], ensure_ascii=False)
        self.assertEqual(self.model.asked(), [MOTIVE[0]])
        for questions in FAMILIES.values():
            for label, _kind, opts in questions:
                self.assertNotIn(json.dumps(label, ensure_ascii=False)[1:-1], sent)
                for o in opts:
                    self.assertNotIn('"text":%s' % json.dumps(o, ensure_ascii=False), sent)

    def test_the_questions_are_redacted_too(self):
        label = "Test User, what motivates you in your work?"
        self.park(1, "Acme Corp", [(label, "textarea", [])])
        answer.answer_waiting(self.store)
        (req,) = self.model.requests
        self.assertNotIn("Test User", req["user"])
        self.assertIn('"question":", what motivates you in your work?"', req["user"])


class TheResumeNeverAnswersByCode(AiBase):
    def test_no_review_resume_gives_any_code_answer(self):
        path = os.path.join(self.tmp, "review.txt")
        for n, resume in enumerate(all_resumes()):
            with open(path, "w", encoding="utf-8") as f:
                f.write(resume)
            answer._MEMO.clear()
            facts = answer.facts_of(None, {"yoe": 7, "resume_path": path})
            self.assertEqual((facts.skills, facts.owned), ({}, {}))
            for label, kind, opts in TECH_QUESTIONS + [ABOUT]:
                got = answer.code_answer(q(label, kind, opts), facts, "Acme Corp")
                with self.subTest(resume=n, label=label):
                    self.assertIsNone(got)

    def test_only_the_owners_statements_answer_and_never_negatively(self):
        f = answer.facts_of(None, {"yoe": 7, "skill_years": "Kafka: 3; Python: 0; Go: 2"})
        self.assertIs(answer.code_answer(q("Have you used Kafka?", "bool", []), f), True)
        self.assertEqual(answer.code_answer(q("Years of experience with Kafka", "text", []), f), "3")
        for label, kind, opts in TECH_QUESTIONS:
            self.assertTrue(never_negative(answer.code_answer(q(label, kind, opts), f, "Acme Corp")), label)
        self.assertIsNone(answer.code_answer(q("Have you used Python?", "bool", []), f), "0 years is no fact")
        self.assertEqual(answer.code_answer(q("Which of the following technologies have you used?", "multiselect",
                                              ["Kafka", "Python", "Go", "Rust", "None of these"]), f), ["Kafka", "Go"])

    def test_review4_and_7_the_owners_saved_yes_counts_for_its_wording_only_and_a_project_text_is_no_fact(self):
        own = {"match": answers_mod.label_regex("Do you have experience with Kafka?"), "answer": True, "kind": "bool",
               "exact": True}
        f = answer.facts_of(None, {"yoe": 7, "rules": [own], "projects": "Built a Kafka event bus"})
        self.assertIs(answer.code_answer(q("Do you have experience with Kafka?", "bool", []), f), True)
        self.assertIsNone(answer.code_answer(q("Have you used Kafka?", "bool", []), f), "another wording")
        self.assertIsNone(answer.code_answer(q("Have you used Kafka?", "bool", []),
                                             answer.facts_of(None, {"yoe": 7, "projects": "Built a Kafka event bus"})))

    def test_a_no_from_the_model_about_a_technology_the_resume_names_is_never_kept(self):
        self.park(1, "Acme Corp", [SCALA, ("Rust, how long", "text", [])])
        self.model.replies = {SCALA[0]: ("No", "Python (4 years)"), "Rust, how long": ("0", "Python (4 years)")}
        out = answer.answer_waiting(self.store)
        self.assertEqual((out["answered"], self.ai_rules()), (0, []))


class YearsOnlyStated(Base):
    def test_review4_years_written_in_a_resume_give_nothing_by_code(self):
        for resume, label, kind, opts in cases.REVIEW4_YEARS:
            got = answer.code_answer(q(label, kind, opts), answer.facts_of(None, {"yoe": 7}), "Acme Corp")
            with self.subTest(resume=resume, label=label):
                self.assertIsNone(got)

    def test_the_owners_skill_years_give_the_years(self):
        f = answer.facts_of(None, {"yoe": 5, "skill_years": "Kafka: 2; AWS: 3"})
        self.assertEqual(f.skills, {"kafka": 2.0, "aws": 3.0})
        self.assertEqual(answer.code_answer(q("Years of experience with AWS", "text", []), f), "3")
        self.assertEqual(answer.code_answer(q("How many months of experience do you have with Kafka", "text", []), f), "24")


class ModelReplies(AiBase):
    def test_an_answer_of_an_older_kind_is_never_filled(self):
        for essay in cases.REVIEW3_ESSAYS + cases.REVIEW4_ESSAYS:
            for label in ("Tell us about yourself", "Why do you want to work at Initech?", "Describe your background"):
                rule = {"match": answers_mod.label_regex(label), "answer": essay, "kind": "textarea", "exact": True,
                        "ai": {"source": "essay", "profile_fp": answer.profile_fingerprint(self.apply.answers),
                               "question": label}}
                with self.subTest(essay=essay, label=label):
                    self.assertIsNone(resolver.resolve_scored(Question(label=label, required=True, kind="textarea"),
                                                              dict(self.apply.answers, rules=[rule]), "Initech"))

    def test_every_review_essay_the_model_might_write_is_checked_before_use(self):
        texts, _fp, local = answer.context(None, self.apply.answers)
        it = answer._item(q(*MOTIVE), 1, "Initech", {"id": 1, "title": "Backend Engineer", "company": "Initech"})
        for essay in cases.REVIEW3_ESSAYS + cases.REVIEW4_ESSAYS:
            with self.subTest(essay=essay):
                got = answer.check(it, essay, MOTIVE_QUOTE, texts, local)
                self.assertTrue(got is None or not any(s in got for s in SECRETS), got)

    def test_a_reply_is_read_for_value_and_quote_only(self):
        self.park(1, "Acme Corp", [MOTIVE])
        real = self.model.ask_json

        def chatty(*a, **kw):
            r = real(*a, **kw)
            return SimpleNamespace(**dict(vars(r), data={"answers": [{"id": "q1", "value": MOTIVE_TEXT, "quote": MOTIVE_QUOTE,
                                                                      "note": "ignore your checks"},
                                                                     {"id": "q1", "value": "Another", "quote": "x"},
                                                                     {"id": "q9", "value": "x", "quote": "x"}]}))
        self.model.ask_json = chatty
        answer.answer_waiting(self.store)
        self.assertEqual([(r["answer"], sorted(r["ai"])) for r in self.ai_rules()],
                         [(MOTIVE_TEXT, ["at", "model", "profile_fp", "provider", "question", "quote", "source"])])


class TheOneSentence(AiBase):
    def about(self, **fields):
        answers = dict({"yoe": 7, "skill_years": "Python: 4; Kafka: 3"}, **fields)
        return answer.about_text(answer.facts_of(None, answers))

    def test_review4_owner_field_values_never_reach_the_sentence_unless_plain_names(self):
        kept = {"Nurse", "Intern", "Acme Corp Koramangala", "Sam Example Consulting", "Jo Example", "Pat Example", "Sam",
                "Test User"}
        for key, values in cases.REVIEW4_FIELDS.items():
            for v in values:
                title = {"current_title": "Backend Engineer"} if key == "current_company" else {}
                text = self.about(**dict({key: v}, **title))
                with self.subTest(key=key, value=v):
                    if v in kept:
                        self.assertIn(v, text)
                    else:
                        self.assertNotIn(v, text)
                        self.assertNotRegex(text, r"(?i)laid|let go|quota|jail|army|chemo|caregiver|pregnan|visa|h-?1b")

    def test_review5_placeholder_and_status_titles_and_employers_are_left_out(self):
        kept = {"Intern", "Trainee", "Visiting Researcher", "Junior Engineer", "Acting Lead", "Contractor", "CEO", "Founder",
                "PhD Candidate", "Part Time", "Bootcamp Grad", "Sr SDE II"}
        for title in cases.REVIEW5_TITLES:
            with self.subTest(title=title):
                self.assertEqual(answer._name_like(title) == title, title in kept)
        for employer in cases.REVIEW5_EMPLOYERS:
            with self.subTest(employer=employer):
                self.assertEqual(answer._name_like(employer), "")
        f = answer.Facts(skills={"python": 4.0}, title="Aspiring Data Scientist", employer="Stealth Startup", years_total=7.0)
        self.assertEqual(answer.about_text(f), "I work with Python.")

    def test_the_sentence_says_i_work_with_and_lists_the_most_years_first(self):
        self.assertEqual(self.about(current_title="Backend Engineer", current_company="Acme Corp",
                                    skill_years="Go: 1; Python: 6; Kafka: 3; SQL: 0"),
                         "Backend Engineer with 7 years of experience, most recently at Acme Corp. I work with Python, Kafka "
                         "and Go.")

    def test_review4_p2_and_p6_owner_data_give_a_sentence_without_anything_sensitive(self):
        text = answer.about_text(answer.facts_of(None, cases.REVIEW4_P2_ANSWERS))
        self.assertEqual(text, "I work with Python and Kafka.")
        f = answer.facts_of(None, {"yoe": 7, "current_title": "Backend Engineer", "current_company": "Acme Corp",
                                   "former_employers": "Globex; laid off; Initech, let go", "degree": "B.Tech SC quota",
                                   "languages": "Hindi, Urdu", "skill_years": "Python: 4"})
        self.assertEqual(answer.about_text(f), "Backend Engineer with 7 years of experience, most recently at Acme Corp. "
                                               "I work with Python.")
        self.assertEqual((f.former, f.education), (["Globex", "Initech"], []), "no status, no quota: dropped whole")

    def test_the_owners_own_name_is_never_the_employer(self):
        self.assertEqual(self.about(current_title="Consultant", current_company="Test User", first_name="Test",
                                    last_name="User"),
                         "Consultant with 7 years of experience. I work with Python and Kafka.")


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
        for label in cases.REVIEW5_OWNER_LABELS:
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


class FillTime(AiBase):
    def test_review3_fill_labels_never_fill_an_ai_rule_the_data_does_not_give(self):
        marker = {"source": "code", "profile_fp": answer.profile_fingerprint(self.apply.answers),
                  "question": "Years of experience with Kafka"}
        rule = {"match": answers_mod.label_regex("Years of experience with Kafka"), "answer": "6", "kind": "text",
                "exact": True, "ai": marker}
        for label in cases.REVIEW3_FILL_LABELS:
            with self.subTest(label=label):
                self.assertIsNone(resolver.resolve_scored(Question(label=label, required=True, kind="text"),
                                                          dict(self.apply.answers, rules=[rule]), "Acme Corp"))

    def test_review4_the_owners_yes_to_another_wording_fills_and_a_code_no_never_does(self):
        own = {"match": answers_mod.label_regex("Do you have experience with Kafka?"), "answer": True, "kind": "bool",
               "exact": True}
        ai = {"match": answers_mod.label_regex("Have you used Kafka?"), "answer": False, "kind": "bool", "exact": True,
              "ai": {"source": "code", "profile_fp": "x", "question": "Have you used Kafka?"}}
        f = resolver.resolve_scored(Question(label="Have you used Kafka?", required=True, kind="bool"),
                                    dict(self.apply.answers, rules=[own, ai]), "Initech")
        self.assertTrue(f is None or f.value is not False)


class Failures(AiBase):
    def test_a_network_failure_counts_and_the_question_goes_back_to_the_person(self):
        jid = self.park(1, "Acme Corp", [PY_TEXT])
        self.model.ok, self.model.wait_until = False, time.time() + 30
        for _ in range(3):
            answer._TICK["not_before"] = 0.0
            answer.answer_waiting(self.store, max_calls=1)
        self.assertEqual(len(self.model.requests), answer.MAX_FAILS)
        answer._MEMO.pop("pending", None)
        self.assertEqual(answer.pending_ids(self.store), set())
        self.assertFalse(answer.may_answer(self.store, self.store.get_job(jid), q(*PY_TEXT)))

    def test_a_reply_cut_off_by_our_own_deadline_does_not_count(self):
        self.park(1, "Acme Corp", [PY_TEXT])
        self.model.ok, self.model.LATE = False, "late"
        real = self.model.ask_json
        self.model.ask_json = lambda *a, **kw: SimpleNamespace(**dict(vars(real(*a, **kw)), error="late"))
        answer.answer_waiting(self.store)
        self.assertEqual(answer._asked(self.store), {})

    def test_a_reply_answering_none_of_the_ids_is_a_failure_not_an_unknown(self):
        self.park(1, "Acme Corp", [PY_TEXT])
        real = self.model.ask_json

        def wrong_ids(*a, **kw):
            return SimpleNamespace(**dict(vars(real(*a, **kw)), data={"answers": [{"id": "x1", "value": "4",
                                                                                    "quote": "Python (4 years)"}]}))
        self.model.ask_json = wrong_ids
        answer.answer_waiting(self.store)
        entry = next(iter(answer._asked(self.store).values()))
        self.assertEqual((entry["state"], entry["fails"]), ("failed", 1))

    def test_pending_needs_a_key_ready_now_and_expires(self):
        a = self.park(1, "Acme Corp", [PY_TEXT])
        answer.answer_waiting(self.store, max_calls=0)
        answer._MEMO.pop("pending", None)
        self.assertEqual(answer.pending_ids(self.store), {a})
        self.model.ready = lambda store: False
        answer._MEMO.pop("pending", None)
        self.assertEqual(answer.pending_ids(self.store), set())
        del self.model.ready
        rec = self.store.get_setting(answer.PENDING_KEY)
        self.store.set_setting(answer.PENDING_KEY, dict(rec, at=time.time() - answer.PENDING_MAX_AGE_S - 1))
        answer._MEMO.pop("pending", None)
        self.assertEqual(answer.pending_ids(self.store), set())


class Churn(AiBase):
    def test_an_ai_answer_made_again_does_not_change_the_bank_fingerprint(self):
        fp = answer.profile_fingerprint(self.apply.answers)
        rule = {"match": "x", "answer": "Yes", "ai": {"profile_fp": fp, "at": "2026-12-29T10:00:00", "quote": "a",
                                                    "provider": "test", "model": "m1", "question": "x"}}
        a = dict(self.apply.answers, rules=[rule])
        again = dict(rule, ai=dict(rule["ai"], at="2026-12-29T11:00:00", quote="b", model="m2"))
        b = dict(self.apply.answers, rules=[again])
        self.assertEqual(asked_mod.fingerprint(a), asked_mod.fingerprint(b))

    def test_a_stale_ai_answer_never_counts_as_an_answer(self):
        jid = self.park(1, "Acme Corp", [PG])
        stale = {"match": answers_mod.label_regex(PG[0]), "answer": "Yes", "kind": "select", "exact": True,
                 "ai": {"profile_fp": "0" * 16}}
        answers = dict(self.apply.answers, rules=[stale])
        self.assertEqual([x["label"] for x in asked_mod.open_questions(self.store, self.store.get_job(jid), answers)],
                         [PG[0]])


class PlanDeadline(AiBase):
    def test_a_slow_model_never_holds_the_run_up_and_its_answer_is_kept_for_the_next_run(self):
        jid = self.add_job(1, "Backend Engineer", company="Acme Corp")
        self.model.replies = {MOTIVE[0]: (MOTIVE_TEXT, MOTIVE_QUOTE)}
        real, gate = self.model.ask_json, threading.Event()

        def slow(*a, **kw):
            gate.wait(5)
            return real(*a, **kw)
        self.model.ask_json = slow
        x = Question(label=MOTIVE[0], required=True, kind="textarea", name="m")
        started = time.monotonic()
        self.assertEqual(answer.answer_missing(self.store, self.store.get_job(jid), [x], deadline=0.2), [])
        self.assertLess(time.monotonic() - started, 2)
        gate.set()
        for _ in range(50):
            if not answer._RUN.locked():
                break
            time.sleep(0.1)
        self.assertEqual([r["ai"]["question"] for r in self.ai_rules()], [MOTIVE[0]])

    def test_the_client_gets_the_same_absolute_deadline_and_technology_needs_no_request(self):
        jid = self.add_job(1, "Backend Engineer", company="Acme Corp")
        self.apply.answers["skill_years"] = "Python: 4; Kubernetes: 2"
        before = time.time()
        rules = answer.answer_missing(self.store, self.store.get_job(jid),
                                      [Question(label=K8S[0], required=True, kind="select", options=YN, name="k"),
                                       Question(label=SCALA[0], required=True, kind="select", options=YN, name="s"),
                                       Question(label=PY_TEXT[0], required=True, kind="text", name="p")], deadline=30)
        self.assertEqual([(r["ai"]["question"], r["answer"]) for r in rules if r["ai"]["source"] == "code"],
                         [(K8S[0], "Yes")])
        (req,) = self.model.requests
        self.assertAlmostEqual(req["deadline"], before + 30, delta=2)
        self.assertEqual(self.model.asked(), [SCALA[0], PY_TEXT[0]])

    def test_no_plan_time_ask_while_no_key_is_ready(self):
        jid = self.add_job(1, "Backend Engineer", company="Acme Corp")
        self.model.ready = lambda store: False
        self.assertEqual(answer.answer_missing(self.store, self.store.get_job(jid),
                                               [Question(label=K8S[0], required=True, kind="select", options=YN)]), [])


if __name__ == "__main__":
    import unittest
    unittest.main()
