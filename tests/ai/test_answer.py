"""AI answers for the questions jobs wait on in Needs you (ai/answer.py): the owner's own data answers first with no request
(their years with each skill, their own saved answers, "tell us about yourself" from a plain sentence of clean stated facts);
every other question that is not sensitive goes to the owner's AI model with their facts, their own texts and their resume
and LinkedIn profile text without contact details or private lines; code checks every answer before it is used; where
answers are saved and which jobs then go out. The model is a fake (FakeModel); nothing is sent anywhere and nothing is
submitted. Fictional companies and the test identity only."""
from __future__ import annotations

import json
import os
import time
from types import SimpleNamespace
from unittest import mock

from jobwatch import engine, record
from jobwatch.ai import answer
from jobwatch.apply import answers as answers_mod
from jobwatch.apply import resolver
from jobwatch.apply.forms import Question
from jobwatch.models import Profile

from tests.web.helpers import Base

YN = ["Yes", "No"]
PG = ("Do you have experience with PostgreSQL?", "select", YN)
PG_2 = ("Experience with PostgreSQL", "select", YN)
K8S = ("Do you have experience with Kubernetes?", "select", YN)
GO = ("Do you have experience with Go?", "select", YN)
RUST = ("Do you have experience with Rust?", "select", YN)
SCALA = ("Do you have experience with Scala?", "select", YN)
HASKELL = ("Do you have experience with Haskell?", "select", YN)
PY_YEARS = ("How many years of experience do you have with Python?", "text", [])
PY_TEXT = ("Python, how long", "text", [])
K8S_LEVEL = ("Rate your proficiency in Kubernetes", "select", ["Beginner", "Intermediate", "Expert"])
SPONSOR = ("Will you now or in the future require visa sponsorship to work here?", "select", YN)
ABOUT = ("Tell us about yourself", "textarea", [])
WHY_US = ("Why do you want to work at Initech?", "textarea", [])
MOTIVE = ("What motivates you in your work?", "textarea", [])
TEAM = ("Describe your ideal team", "textarea", [])
STACK = "Python, Go, PostgreSQL, Kubernetes"
SKILL_YEARS = "Python: 4; Go: 1; PostgreSQL: 3; Kubernetes: 2"
TEMPLATE = ("Backend Engineer with 4 years of experience, most recently at Acme Corp. I work with Python, PostgreSQL, "
            "Kubernetes and Go.")
MOTIVE_TEXT = "I like building Python services on Kubernetes with a small team."
MOTIVE_QUOTE = "built Python services on Kubernetes"

RESUME = ("Test User\n"
          "test@example.com | +1 555 0100 | https://example.com/in/testuser\n"
          "12 Main Street, Springfield\n"
          "Summary\n"
          "Backend engineer with 4 years of experience in Python and Kubernetes. Learning Rust in the evenings.\n"
          "Experience\n"
          "Acme Corp, 2020 - present: built Python services on Kubernetes for 4 years.\n"
          "Skills\n"
          "Python, Go, PostgreSQL, Kubernetes, Scala, Rust\n")
# What one request carries about the person for the setup below: the facts, then the resume without the name, the contact
# line and the address.
TEXTS = ("FACTS\n"
         "Current title: Backend Engineer\n"
         "Current employer: Acme Corp\n"
         "Other employers: Globex\n"
         "Years of experience: 4\n"
         "Skills with years: Python (4 years), Go (1 year), PostgreSQL (3 years), Kubernetes (2 years)\n"
         "Education: B.Tech, Computer Science, Example University\n"
         "Languages: English\n"
         "\n"
         "RESUME\n"
         "Summary\n"
         "Backend engineer with 4 years of experience in Python and Kubernetes. Learning Rust in the evenings.\n"
         "Experience\n"
         "Acme Corp, 2020 - present: built Python services on Kubernetes for 4 years.\n"
         "Skills\n"
         "Python, Go, PostgreSQL, Kubernetes, Scala, Rust")


class FakeModel:
    """client.available / ask_json: replies[question] = (value, quote); a value that is a choice's text (or a list of them)
    goes back as that choice's id, as the model is told. A question without a reply gets null. Every request is kept in
    `requests` with the texts it carried."""

    def __init__(self, replies=None, ok=True, wait_until=None, available=True, token_limit=None):
        self.replies, self.ok, self.wait_until = dict(replies or {}), ok, wait_until
        self._available, self._token_limit = available, token_limit
        self.requests = []

    def available(self, store):
        return self._available

    def token_limit(self, store):
        return self._token_limit

    def ask_json(self, store, system, user, schema, *, max_tokens=1200, deadline=None):
        qs = json.loads(user.split(answer.QUESTIONS_BEGIN + "\n", 1)[1].split("\n" + answer.QUESTIONS_END, 1)[0])
        texts = user.split(answer.TEXTS_BEGIN + "\n", 1)[1].split("\n" + answer.TEXTS_END, 1)[0]
        self.requests.append({"system": system, "user": user, "questions": qs, "texts": texts, "max_tokens": max_tokens,
                              "schema": schema, "deadline": deadline})
        if not self.ok:
            return SimpleNamespace(ok=False, data=None, provider="test", model="test-model", error="no", calls=1,
                                   wait_until=self.wait_until)
        out = []
        for x in qs:
            value, quote = self.replies.get(x["question"], (None, None))
            ids = {c["text"]: c["id"] for c in x.get("choices") or []}
            if isinstance(value, list):
                value = ",".join(ids.get(v, v) for v in value)
            elif value in ids:
                value = ids[value]
            out.append({"id": x["id"], "value": value, "quote": quote})
        return SimpleNamespace(ok=True, data={"answers": out}, provider="test", model="test-model", error="", calls=1,
                               wait_until=None)

    def asked(self):
        return [x["question"] for r in self.requests for x in r["questions"]]


class AiBase(Base):
    """Temp home, real Store, the web tests' fake apply facade; Auto mode on, the apply queue's submit a fake, a resume and
    the owner's own fields."""

    def setUp(self):
        super().setUp()
        p = Profile(current_title="Backend Engineer", yoe=4, max_apply_per_day=20)
        engine.set_auto_mode(p, "auto")
        engine.save_profile(p)
        self.resume = os.path.join(self.tmp, "resume.txt")
        with open(self.resume, "w", encoding="utf-8") as f:
            f.write(RESUME)
        self.apply.answers.update(first_name="Test", last_name="User", email="test@example.com", phone="+1 555 0100",
                                  city="Springfield", resume_path=self.resume, yoe=4, current_title="Backend Engineer",
                                  current_company="Acme Corp", former_employers="Globex", skill_years=SKILL_YEARS,
                                  degree="B.Tech", field_of_study="Computer Science", university="Example University",
                                  languages="English")
        self.sent = []
        submit = mock.patch.object(engine.APPLY, "submit", side_effect=self._submit)
        submit.start()
        self.addCleanup(submit.stop)
        answer._MEMO.clear()
        answer._TICK.update(thread=None, last=0.0, waiting=frozenset(), not_before=0.0)
        self.model = FakeModel()
        fake = mock.patch.object(answer, "_client", lambda: self.model)
        fake.start()
        self.addCleanup(fake.stop)

    def _submit(self, store, job_id, **kw):
        self.sent.append(job_id)
        store.set_application(job_id, "QUEUED", "")
        return True

    def park(self, i, company, questions, title="Backend Engineer"):
        jid = self.add_job(i, title, company=company, token=company.lower().replace(" ", ""))
        rows = [dict(record.missing_row(label, "unknown question"), kind=kind, options=list(opts))
                for label, kind, opts in questions]
        self.store.add_application_event(jid, "server", "opened", "", {})
        self.store.add_application_event(jid, "server", "answer_summary", "0 of 1", {"rows": rows})
        self.store.set_application(jid, "NEEDS_HUMAN", "missing: %s [unknown question]" % "; ".join(q[0] for q in questions))
        return jid

    def facts(self):
        return answer.facts_of(engine.load_profile(), self.apply.answers)

    def status_of(self, jid):
        return self.store.get_job(jid)["app_status"]

    def ai_rules(self):
        return [r for r in self.apply.answers.get("rules") or [] if answers_mod.AI in r]

    def job_rules(self, jid):
        return [r for r in (self.apply.answers.get(answers_mod.JOB_ANSWERS) or {}).get(str(jid)) or [] if answers_mod.AI in r]

    def own_rule(self, label, ans, kind="bool"):
        rule = {"match": answers_mod.label_regex(label), "answer": ans, "kind": kind, "exact": True}
        self.apply.answers.setdefault("rules", []).append(rule)
        answer._MEMO.clear()


def q(label, kind="select", options=YN):
    return {"label": label, "kind": kind, "options": list(options)}


class Eligible(Base):
    POSITIVE = [(PG, "yesno"), (PG_2, "yesno"), (K8S, "yesno"), (("Have you used Kubernetes?", "bool", []), "yesno"),
                (PY_YEARS, "years"), (("Years of experience with Rust", "select", ["0-1", "1-3", "3-5", "5+"]), "years"),
                (("Which of the following technologies have you used?", "multiselect", ["Python", "Go", "Java", "None of these"]),
                 "list"), (ABOUT, "about"), (("Tell us a bit about yourself", "textarea", []), "about")]
    NOT_CODE = ["Python experience", "Rust total", "How much Python do you know", "Python skills", "Python tool used",
                "Rust used yes no", "Rust work", "Python, how long"]
    MODEL = [K8S_LEVEL, ("Rate your Python", "select", ["1", "2", "3", "4", "5"]), WHY_US, MOTIVE, TEAM, PY_TEXT,
             ("Why are you interested in this role?", "textarea", []), ("Introduce yourself", "textarea", []),
             ("Describe your experience with Kafka", "textarea", []), ("Describe your background", "textarea", []),
             ("Describe a project you are proud of", "textarea", []), ("Tell us about a recent project", "textarea", []),
             ("Which of these have you used for more than 5 years", "multiselect", ["Python", "Java", "None of these"]),
             ("Which programming languages do you know?", "multiselect", ["Python", "Go", "Java"]),
             ("Are you willing to work night shifts?", "select", YN), ("What is your favourite design pattern?", "text", []),
             ("Highest level of education", "select", ["Bachelor's degree", "Master's degree"])]
    NEVER = [SPONSOR, ("Years of AWS", "select", ["18-25", "26-35", "36-45", "46+"]),
             ("Have you worked with AWS GovCloud", "bool", []), ("Do you use Python at home", "bool", []),
             ("What is your expected salary?", "text", []), ("Have you worked here before?", "bool", []),
             ("Please upload your resume", "file", []), ("Email", "text", []), ("I agree to the terms", "checkbox", [])]

    def test_the_shapes_jobwatch_answers_by_code(self):
        for (label, kind, opts), form in self.POSITIVE:
            with self.subTest(label=label):
                self.assertTrue(answer.eligible(q(label, kind, opts), "Initech"))
                self.assertEqual(answer.shape(q(label, kind, opts), "Initech")[0], form)
        for label in self.NOT_CODE:
            with self.subTest(label=label):
                self.assertIsNone(answer.shape(q(label, "text", []), "Initech"), "the model's, never code's")

    def test_every_other_question_that_is_not_sensitive_goes_to_the_model(self):
        for label, kind, opts in self.MODEL:
            with self.subTest(label=label):
                self.assertTrue(answer.eligible(q(label, kind, opts), "Initech"))
        for label, kind, opts in self.NEVER:
            with self.subTest(label=label):
                self.assertFalse(answer.eligible(q(label, kind, opts), "Initech"))

    def test_a_question_about_the_asking_company_is_never_eligible(self):
        for label, company in (("Have you worked in Oracle?", "Oracle"), ("Have you used Grafana?", "Grafana Labs"),
                               ("Do you have experience with Kafka at Initech?", "Initech"),
                               ("Have you used MongoDB?", "MongoDB")):
            with self.subTest(label=label):
                self.assertFalse(answer.eligible(q(label, "bool", []), company))
                self.assertTrue(answer.eligible(q(label.replace(" at Initech", ""), "bool", []), "Example Bank"))
        lst = q("Which of these have you used?", "multiselect", ["Oracle", "MySQL", "None of these"])
        self.assertFalse(answer.eligible(lst, "Oracle"))
        self.assertTrue(answer.eligible(lst, "Initech"))
        self.assertTrue(answer.eligible(q(*WHY_US), "Initech"), "why this company: an essay")
        self.assertFalse(answer.eligible(q("Have you worked at Initech before?", "textarea", []), "Initech"))

    def test_files_single_checkboxes_follow_ups_and_odd_input(self):
        for x in ({"label": "Resume", "kind": "file"}, {"label": "I confirm the above is accurate", "kind": "checkbox"},
                  {"label": "If yes, please explain", "kind": "text"}, {}, {"label": None}, {"label": "x" * 400}, None, 5):
            self.assertFalse(answer.eligible(x))


class OwnerFacts(AiBase):
    def test_only_what_the_owner_stated_and_never_the_resume(self):
        f = self.facts()
        self.assertEqual(list(f.skills.items()), [("python", 4.0), ("go", 1.0), ("postgresql", 3.0), ("kubernetes", 2.0)])
        self.assertNotIn("scala", f.skills, "listed in the resume's skills section: the resume never answers by code")
        self.assertEqual((f.title, f.employer, f.years_total), ("Backend Engineer", "Acme Corp", 4.0))
        self.assertEqual((f.former, f.education, f.languages),
                         (["Globex"], ["B.Tech", "Computer Science", "Example University"], ["English"]))
        self.assertEqual(f.shown, {"python": "Python", "go": "Go", "postgresql": "PostgreSQL", "kubernetes": "Kubernetes"})

    def test_skill_years_of_zero_is_no_fact_and_years_stay_within_the_experience(self):
        f = answer.facts_of(None, {"yoe": 5, "skill_years": "Kafka: 0; Go: 2; Java: 9"})
        self.assertEqual(f.skills, {"go": 2.0}, "9 years of Java is above the experience + 1: dropped whole")

    def test_owner_fields_are_plain_names_or_nothing(self):
        for title in ("Engineer laid off", "Engineer (on H-1B)", "Imam", "Army Captain", "Caregiver", "Fired Engineer",
                      "RSS Pracharak", "Engineer + Caregiver", "Senior Engineer at Globex, Bengaluru 560034", "Mother of two",
                      "N/A", "None", "TBD", "No Title", "Open To Work", "Seeking Opportunities", "Furloughed Engineer",
                      "Retrenched Engineer", "On Bench", "Former Backend Engineer", "Diversity Fellow"):
            with self.subTest(title=title):
                self.assertEqual(answer.facts_of(None, {"current_title": title}).title, "")
        for company in ("Acme Corp, Bengaluru 560001", "Acme Corp Pune", "Central Jail", "Church of Example",
                        "Example Narcotics Anonymous", "Family business", "Self", "Myself", "Freelance for Jo Example",
                        "Globex; laid off", "Unemployed", "Between Jobs", "Last Company", "Current Company", "Confidential",
                        "Stealth Startup", "Acme Corp Until 2025"):
            with self.subTest(company=company):
                self.assertEqual(answer.facts_of(None, {"current_company": company}).employer, "")
        for title in ("Backend Engineer", "Head of Engineering", "SDE II", "Senior Data Engineer"):
            self.assertEqual(answer.facts_of(None, {"current_title": title}).title, title)
        self.assertEqual(answer.facts_of(None, {"current_company": "Example Bank"}).employer, "Example Bank")

    def test_the_owners_own_answers_are_kept_by_wording_and_field(self):
        self.own_rule("Have you used Kafka?", True)
        self.own_rule("Have you used Go?", "No", "select")
        from jobwatch.apply import resume_infer
        self.apply.answers["rules"].append({"match": resume_infer.skill_rule_regex("rust"), "answer": "2", "kind": "text"})
        answer._MEMO.clear()
        f = self.facts()
        self.assertEqual(f.owned, {"have you used kafka|bool|": True, "have you used go|select|": "No"})
        self.assertNotIn("kafka", f.skills, "the sentence and lists use the skill years only")

    def test_the_fingerprint_follows_the_facts_own_texts_resume_and_linkedin_profile(self):
        fp = answer.profile_fingerprint(self.apply.answers)
        self.assertRegex(fp, r"^[0-9a-f]{16}$")
        self.assertEqual(answer.profile_fingerprint(dict(self.apply.answers)), fp)
        with open(self.resume, "a", encoding="utf-8") as f:
            f.write("Kafka: 2 years\n")
        answer._MEMO.clear()
        changed = answer.profile_fingerprint(self.apply.answers)
        self.assertNotEqual(changed, fp)
        linkedin = os.path.join(self.tmp, "linkedin.txt")
        with open(linkedin, "w", encoding="utf-8") as f:
            f.write("Experience\nGlobex: Go services\n")
        for more in ({"skill_years": "Kafka: 2"}, {"about_me": "I build things."}, {"why_looking": "Smaller teams."},
                     {"projects": "A ledger."}, {"linkedin_pdf": linkedin}):
            with self.subTest(more=more):
                self.assertNotEqual(answer.profile_fingerprint(dict(self.apply.answers, **more)), changed)


class CodeAnswers(AiBase):
    def code(self, label, kind="select", opts=YN, company="Initech"):
        return answer.code_answer(q(label, kind, opts), self.facts(), company)

    def test_yes_from_the_owners_skill_years_and_never_a_no_of_its_own(self):
        self.assertEqual(self.code(PG[0]), "Yes")
        self.assertIs(self.code("Have you used Kubernetes?", "bool", []), True)
        self.assertIsNone(self.code(SCALA[0]), "only on the resume: the model's question, never code's")
        self.assertIsNone(self.code(RUST[0]))

    def test_the_owners_own_answer_wins_for_its_own_wording_only(self):
        self.own_rule(SCALA[0], "No", "select")
        self.own_rule(GO[0], "No", "select")
        self.assertEqual(self.code(SCALA[0]), "No")
        self.assertEqual(self.code(GO[0]), "No", "over the skill years")
        self.own_rule("Have you used Rust?", True)
        self.assertIsNone(self.code(RUST[0]), "another wording")
        self.own_rule("Years of experience with Rust", "2", "text")
        self.assertEqual(self.code("Years of experience with Rust", "text", []), "2")
        self.assertIsNone(self.code("How many years of experience do you have with Rust?", "text", []))

    def test_years_only_from_the_owners_statements_and_never_zero_of_its_own(self):
        self.assertEqual(self.code(PY_YEARS[0], "text", []), "4")
        self.assertEqual(self.code("Years of experience with Go", "text", []), "1")
        self.assertIsNone(self.code("Years of experience with Scala", "text", []))
        self.assertEqual(self.code("Months of experience with Python", "text", []), "48")
        self.assertEqual(self.code("Years of experience with Python", "select", ["0-1", "2-3", "4-5", "6+"]), "4-5")
        self.assertIsNone(self.code("Years of experience with Python", "select", ["0-2", "2-4", "4-6"]), "4 is in two")

    def test_the_answer_must_fit_the_field(self):
        f = self.facts()
        self.assertIsNone(answer._code("yesno", "python", q("Python experience", "text", []), f), "Yes in a text box")
        self.assertEqual(answer._code("years", "python", q(*PY_TEXT), f), "4")
        self.assertIsNone(answer._code("years", "python", q("Python", "select", ["Beginner", "Expert"]), f))

    def test_which_of_these_selects_the_skill_years_and_never_none_of_these(self):
        label = "Which of the following technologies have you used?"
        self.assertEqual(self.code(label, "multiselect", ["Python", "Go", "Scala", "None of these"]), ["Python", "Go"])
        self.assertIsNone(self.code(label, "multiselect", ["Scala", "Haskell", "None of these"]))
        self.assertEqual(self.code(label, "select", ["Scala", "Go", "Haskell"]), "Go")

    def test_tell_us_about_yourself_is_one_plain_sentence_from_stated_facts_most_years_first(self):
        self.assertEqual(self.code(*ABOUT), TEMPLATE)
        self.apply.answers["current_company"] = "Acme Corp Pune"
        answer._MEMO.clear()
        self.assertEqual(self.code(*ABOUT), "Backend Engineer with 4 years of experience. I work with Python, PostgreSQL, "
                                            "Kubernetes and Go.")
        self.apply.answers["current_title"] = "Open To Work"
        engine.update_profile(lambda p: setattr(p, "current_title", ""))
        answer._MEMO.clear()
        self.assertEqual(self.code(*ABOUT), "I work with Python, PostgreSQL, Kubernetes and Go.")
        self.assertIsNone(answer.code_answer(q(*ABOUT), answer.facts_of(None, {}), "Initech"))

    def test_a_question_naming_the_company_gets_no_answer(self):
        f = answer.facts_of(None, {"yoe": 7, "skill_years": "Oracle: 3; Redis: 2"})
        self.assertIsNone(answer.code_answer(q("Have you used Oracle?", "bool", []), f, "Oracle"))
        self.assertIs(answer.code_answer(q("Have you used Oracle?", "bool", []), f, "Initech"), True)


class Passes(AiBase):
    def test_technology_questions_are_answered_without_any_request_and_the_job_leaves_needs_you(self):
        jid = self.park(1, "Acme Corp", [PG, K8S, PY_YEARS])
        out = answer.answer_waiting(self.store)
        self.assertEqual((out["asked"], out["answered"], out["unknown"], out["calls"]), (2, 2, 0, 0),
                         "the Python years come from the owner's own skill years through the resolver itself")
        self.assertEqual(self.model.requests, [])
        self.assertEqual((out["jobs_ready"], self.sent, self.status_of(jid)), ([jid], [jid], "QUEUED"))
        rule = next(r for r in self.ai_rules() if r["match"] == answers_mod.label_regex(PG[0]))
        self.assertEqual((rule["answer"], rule["kind"], rule["exact"], rule["options"]), ("Yes", "select", True, ["no", "yes"]))
        self.assertEqual((rule["ai"]["source"], rule["ai"]["quote"]), ("code", answer.CODE_QUOTE))
        self.assertEqual(rule["ai"]["profile_fp"], answer.profile_fingerprint(self.apply.answers))

    def test_the_model_answers_the_rest_and_the_job_goes_out_unattended(self):
        jid = self.park(1, "Acme Corp", [PG, MOTIVE, PY_TEXT, SCALA])
        self.model.replies = {MOTIVE[0]: (MOTIVE_TEXT, MOTIVE_QUOTE), PY_TEXT[0]: ("4 years", "Python (4 years)"),
                              SCALA[0]: ("Yes", "Python, Go, PostgreSQL, Kubernetes, Scala, Rust")}
        out = answer.answer_waiting(self.store)
        self.assertEqual(self.model.asked(), [SCALA[0], PY_TEXT[0], MOTIVE[0]], "PostgreSQL: the owner's skill years")
        self.assertEqual((out["answered"], out["unknown"], out["calls"]), (4, 0, 1))
        self.assertEqual((out["jobs_ready"], self.sent, self.status_of(jid)), ([jid], [jid], "QUEUED"))
        motive = next(r for r in self.ai_rules() if r["ai"]["question"] == MOTIVE[0])
        self.assertEqual((motive["answer"], motive["ai"]["source"], motive["ai"]["quote"], motive["ai"]["model"]),
                         (MOTIVE_TEXT, "model", MOTIVE_QUOTE, "test-model"))
        logged = [e for e in self.store.recent_events(20) if "your AI model answered" in str(e.get("message"))]
        self.assertTrue(logged)

    def test_a_job_with_a_sensitive_open_question_stays_and_the_question_is_never_sent(self):
        jid = self.park(1, "Acme Corp", [MOTIVE, SPONSOR])
        other = self.park(2, "Globex", [HASKELL])
        out = answer.answer_waiting(self.store)
        self.assertEqual(self.model.asked(), [HASKELL[0]], "the first job would stay anyway: nothing of it is asked")
        self.assertNotIn("sponsorship", json.dumps([r["user"] for r in self.model.requests]))
        self.assertEqual((out["answered"], out["unknown"], self.sent), (0, 1, []))
        self.assertEqual((self.status_of(jid), self.status_of(other)), ("NEEDS_HUMAN", "NEEDS_HUMAN"))
        self.assertEqual(answer.answer_waiting(self.store)["asked"], 0, "handled once for this profile")

    def test_tell_us_about_yourself_gets_the_plain_sentence_with_no_request(self):
        jid = self.park(1, "Acme Corp", [ABOUT])
        out = answer.answer_waiting(self.store)
        self.assertEqual((out["answered"], out["calls"], out["jobs_ready"]), (1, 0, [jid]))
        self.assertEqual(self.model.requests, [])
        rule = self.ai_rules()[0]
        self.assertEqual((rule["answer"], rule["ai"]["source"], rule["ai"]["quote"]),
                         (TEMPLATE, "template", answer.TEMPLATE_QUOTE))

    def test_why_this_company_is_answered_for_that_job_alone_with_its_title_and_company(self):
        jid = self.park(1, "Initech", [WHY_US])
        why = "I want to bring my 4 years of Python and Kubernetes work to Initech."
        self.model.replies = {WHY_US[0]: (why, "4 years of experience in Python and Kubernetes")}
        out = answer.answer_waiting(self.store)
        (req,) = self.model.requests
        self.assertIn('JOBS [{"id":"j1","title":"Backend Engineer","company":"Initech"}]', req["user"])
        self.assertEqual(req["questions"], [{"id": "q1", "question": WHY_US[0], "type": "essay", "job": "j1"}])
        self.assertEqual((out["jobs_ready"], self.ai_rules()), ([jid], []))
        (rule,) = self.job_rules(jid)
        self.assertEqual((rule["answer"], rule["ai"]["job"]), (why, {"title": "Backend Engineer", "company": "Initech"}))

    def test_an_answer_the_checks_refuse_counts_for_nothing(self):
        jid = self.park(1, "Acme Corp", [K8S_LEVEL, PY_TEXT, MOTIVE])
        self.model.replies = {K8S_LEVEL[0]: ("Master", "Kubernetes (2 years)"), PY_TEXT[0]: ("9 years", "Python (4 years)"),
                              MOTIVE[0]: ("I led the Firm 2 migration.", MOTIVE_QUOTE)}
        out = answer.answer_waiting(self.store)
        self.assertEqual((out["answered"], out["unknown"], self.sent, self.status_of(jid)), (0, 3, [], "NEEDS_HUMAN"))
        self.assertEqual(self.ai_rules(), [])

    def test_a_failed_request_counts_and_no_key_waits(self):
        self.park(1, "Acme Corp", [PY_TEXT])
        self.model.ok, self.model.wait_until = False, time.time() + 3600
        answer.answer_waiting(self.store)
        self.assertGreater(answer._TICK["not_before"], time.time() + 3000)
        answer._TICK["not_before"] = 0.0
        answer.answer_waiting(self.store)
        self.assertEqual(next(iter(answer._asked(self.store).values()))["state"], "unknown", "two failures: the person's")

    def test_nothing_happens_without_a_usable_key(self):
        self.park(1, "Acme Corp", [PG])
        self.model._available = False
        self.assertEqual(answer.answer_waiting(self.store)["asked"], 0)

    def test_the_tick_runs_a_pass_in_the_background_when_one_is_due(self):
        self.park(1, "Acme Corp", [PY_TEXT])
        now = time.time()
        self.assertTrue(answer.tick(self.store, now))
        answer._TICK["thread"].join(10)
        self.assertEqual(len(self.model.requests), 1)
        self.assertTrue(answer.tick(self.store, now + 5))
        answer._TICK["thread"].join(10)
        self.assertEqual(len(self.model.requests), 1, "not due")
        self.model._available = False
        self.assertFalse(answer.tick(self.store, now + answer.PERIOD_S * 2))

    def test_apply_tick_starts_the_pass_in_auto_mode_only(self):
        with mock.patch.object(answer, "tick") as t:
            engine.apply_tick(self.store)
        t.assert_called_once()
        engine.update_profile(lambda p: engine.set_auto_mode(p, "review"))
        with mock.patch.object(answer, "tick") as t:
            engine.apply_tick(self.store)
        t.assert_not_called()

    def pending(self):
        answer._MEMO.pop("pending", None)
        return answer.pending_ids(self.store)

    def test_may_answer_and_pending_ids(self):
        mapped = self.park(1, "Acme Corp", [PY_TEXT])
        person = self.park(2, "Globex", [PY_TEXT, SPONSOR])
        job = self.store.get_job(mapped)
        self.assertTrue(answer.may_answer(self.store, job, q(*PY_TEXT)))
        self.assertFalse(answer.may_answer(self.store, job, q(*SPONSOR)))
        answer.answer_waiting(self.store, max_calls=0)
        self.assertEqual(self.pending(), {mapped}, "Needs you counts it out: the AI will answer it")
        self.assertTrue(person)
        answer.answer_waiting(self.store)
        self.assertEqual(self.pending(), set(), "it came back without an answer: the person's now")


class RequestBody(AiBase):
    def test_the_exact_request_for_three_questions(self):
        self.park(1, "Initech", [PY_TEXT, K8S_LEVEL, WHY_US])
        answer.answer_waiting(self.store)
        (req,) = self.model.requests
        self.assertEqual(req["system"], answer.SYSTEM)
        self.assertEqual(req["schema"], answer.SCHEMA)
        self.assertEqual(req["user"], answer.TEXTS_BEGIN + "\n" + TEXTS + "\n" + answer.TEXTS_END + "\n"
                         'JOBS [{"id":"j1","title":"Backend Engineer","company":"Initech"}]\n' + answer.QUESTIONS_BEGIN +
                         '\n[{"id":"q1","question":"Python, how long","type":"short text"},'
                         '{"id":"q2","question":"Rate your proficiency in Kubernetes","type":"one choice","choices":'
                         '[{"id":"o1","text":"Beginner"},{"id":"o2","text":"Intermediate"},{"id":"o3","text":"Expert"}]},'
                         '{"id":"q3","question":"Why do you want to work at Initech?","type":"essay","job":"j1"}]\n'
                         + answer.QUESTIONS_END)
        self.assertLess(len(req["system"]) + len(req["user"]), 1700)
        self.assertEqual(req["max_tokens"], 80 + 60 + 60 + 320)
        for secret in ("Test User", "test@example.com", "555 0100", "example.com/in", "12 Main Street", "Springfield"):
            self.assertNotIn(secret, req["user"])

    def test_the_linkedin_profile_and_the_owners_texts_are_sent_without_contact_details_or_private_lines(self):
        linkedin = os.path.join(self.tmp, "linkedin.txt")
        with open(linkedin, "w", encoding="utf-8") as f:
            f.write("Test User\nTest User | test@example.com | +1 555 0100 | example.com/in/testuser\n"
                    "Summary\nPlatform engineer who likes clear on-call runbooks.\n"
                    "Experience\nGlobex, 2018 - 2020: wrote Go services for payments.\n"
                    "Date of birth: 01/01/1990\nMarital status: Married\nNationality: Examplish\nReligion: Example\n"
                    "Current CTC: 18 LPA\nPassport number: X1234567\nGender: Female\n"
                    "Personal details\nFather's name: Sam Example\nHobbies: chess\n")
        self.apply.answers.update(linkedin_pdf=linkedin, about_me="I am Test User. I build payment systems in Go.",
                                  why_looking="I want a smaller product team.", projects="Payments ledger: rebuilt settlement.")
        self.park(1, "Acme Corp", [MOTIVE])
        answer.answer_waiting(self.store)
        texts = self.model.requests[0]["texts"]
        self.assertTrue(texts.endswith("LINKEDIN PROFILE\nSummary\nPlatform engineer who likes clear on-call runbooks.\n"
                                       "Experience\nGlobex, 2018 - 2020: wrote Go services for payments."), texts)
        self.assertIn("\nTHEIR OWN WORDS\nAbout me: I build payment systems in Go.\n"
                      "Why I am looking: I want a smaller product team.\nProjects: Payments ledger: rebuilt settlement.\n",
                      texts)
        for secret in ("Test User", "test@example.com", "555 0100", "testuser", "1990", "Married", "Examplish", "Religion",
                       "CTC", "LPA", "X1234567", "Female", "Father", "Sam Example", "chess", "Springfield"):
            self.assertNotIn(secret, texts)

    def test_the_texts_are_cut_to_the_most_useful_parts_within_the_limit(self):
        with open(self.resume, "w", encoding="utf-8") as f:
            f.write("Hobbies\nchess\nCertifications\nExample Cloud Certified\nEducation\nB.Tech, Example University\n"
                    "Skills\nPython, Go\nExperience\n" + "".join("Acme Corp: built service %d in Python.\n" % i
                                                               for i in range(400)) + "Summary\nBackend engineer.\n")
        texts, _fp, _local = answer.context(engine.load_profile(), self.apply.answers)
        self.assertLessEqual(len(texts), answer.CONTEXT_CHARS)
        resume = texts.split("RESUME\n", 1)[1]
        self.assertTrue(resume.startswith("Summary\nBackend engineer.\nExperience\nAcme Corp: built service 0 in Python."))
        self.assertNotIn("chess", texts)

    def test_the_texts_are_made_once_per_fingerprint(self):
        made = []
        real = answer.clean_text
        with mock.patch.object(answer, "clean_text", side_effect=lambda *a, **k: made.append(1) or real(*a, **k)):
            first = answer.context(engine.load_profile(), self.apply.answers)
            self.assertEqual(answer.context(engine.load_profile(), self.apply.answers), first)
            self.assertEqual(len(made), 2, "the resume and the LinkedIn profile, once")
            with open(self.resume, "a", encoding="utf-8") as f:
                f.write("Kafka for 2 years\n")
            self.assertNotEqual(answer.context(engine.load_profile(), self.apply.answers)[1], first[1])
            self.assertEqual(len(made), 4)

    def test_ten_questions_and_three_essays_a_request_within_the_token_budget(self):
        items = [answer._item(q("Have you used tool %d?" % i, "bool", []), 1, "Acme Corp", {"id": 1}) for i in range(14)]
        items += [answer._item(q("Essay %d" % i, "textarea", []), 1, "Acme Corp", {"id": 1}) for i in range(5)]
        got = answer.batches(items, len(answer.SYSTEM) + len(TEXTS) + 300)
        self.assertEqual([len(b) for b in got], [10, 7, 2])
        self.assertTrue(all(sum(1 for x in b if x.kind == "textarea") <= answer.MAX_LONG for b in got))
        self.assertEqual(answer._max_tokens(got[1]), answer.MAX_TOKENS, "80 + 4 * 60 + 3 * 320, at most MAX_TOKENS")
        self.assertEqual(answer._max_tokens(got[2]), 80 + 2 * 320)
        self.assertEqual(answer.batches(items, 30000, 6000), [], "nothing fits: nothing is sent")

    def test_a_group_is_never_asked_twice_for_one_fingerprint(self):
        self.park(1, "Acme Corp", [MOTIVE])
        answer.answer_waiting(self.store)
        answer.answer_waiting(self.store)
        self.assertEqual(len(self.model.requests), 1)
        self.apply.answers["about_me"] = "I build payment systems."
        answer._MEMO.clear()
        answer.answer_waiting(self.store)
        self.assertEqual(len(self.model.requests), 2, "the owner's data changed: asked again")


class Checks(AiBase):
    def setUp(self):
        super().setUp()
        self.texts, _fp, self.local = answer.context(engine.load_profile(), self.apply.answers)

    def check(self, question, value, quote, company="Acme Corp"):
        it = answer._item(q(*question), 1, company, {"id": 1, "title": "Backend Engineer", "company": company})
        ids = dict((t, i) for i, t in it.choices)
        if isinstance(value, list):
            value = ",".join(ids.get(v, v) for v in value)
        else:
            value = ids.get(value, value)
        return answer.check(it, value, quote, self.texts, self.local)

    def test_a_choice_is_one_of_the_options_by_id(self):
        self.assertEqual(self.check(K8S_LEVEL, "Expert", "Kubernetes (2 years)"), "Expert")
        self.assertIsNone(self.check(K8S_LEVEL, "Master", "Kubernetes (2 years)"))
        self.assertIsNone(self.check(K8S_LEVEL, "o9", "Kubernetes (2 years)"))
        it = answer._item(q(*K8S_LEVEL), 1, "Acme Corp", {"id": 1})
        self.assertIsNone(answer.check(it, "Expert", "Kubernetes (2 years)", self.texts, self.local), "a text, not an id")
        self.assertIs(self.check(("Have you used Kubernetes?", "bool", []), "Yes", "Kubernetes (2 years)"), True)

    def test_every_answer_rests_on_a_quote_of_the_texts_sent(self):
        for quote in (None, "", "  ", "Kubernetes expert since 2010", "Python (9 years)", 5):
            with self.subTest(quote=quote):
                self.assertIsNone(self.check(K8S_LEVEL, "Expert", quote))
        self.assertEqual(self.check(MOTIVE, MOTIVE_TEXT, "BUILT python services on   Kubernetes"), MOTIVE_TEXT)

    def test_a_yes_about_a_technology_needs_a_quote_naming_it_and_a_no_its_absence_everywhere(self):
        self.assertIsNone(self.check(SCALA, "Yes", "Python (4 years)"))
        self.assertEqual(self.check(SCALA, "Yes", "Python, Go, PostgreSQL, Kubernetes, Scala, Rust"), "Yes")
        self.assertIsNone(self.check(RUST, "No", "Learning Rust in the evenings"), "Rust is in the resume")
        self.assertEqual(self.check(HASKELL, "No", "Python, Go, PostgreSQL, Kubernetes, Scala, Rust"), "No")
        self.assertIsNone(self.check(("Years of experience with Rust", "select", ["0", "1-2", "3+"]), "0", "Rust"))
        self.assertIsNone(self.check(("Rust, how long", "text", []), "none", "Learning Rust in the evenings"))
        self.apply.answers["about_me"] = "I wrote a Haskell parser once."
        answer._MEMO.clear()
        self.texts, _fp, self.local = answer.context(engine.load_profile(), self.apply.answers)
        self.assertIsNone(self.check(HASKELL, "No", "Python (4 years)"), "the owner's own words name it")

    def test_a_multi_select_never_leaves_out_a_technology_the_owner_names(self):
        x = ("Which of the following technologies have you used?", "multiselect",
             ["Python", "Go", "Rust", "Haskell", "None of these"])
        quote = "Python, Go, PostgreSQL, Kubernetes, Scala, Rust"
        self.assertEqual(self.check(x, ["Python", "Go", "Rust"], quote), ["Python", "Go", "Rust"])
        self.assertIsNone(self.check(x, ["Python", "Go"], quote), "Rust left out")
        self.assertIsNone(self.check(x, ["None of these"], quote))
        self.assertIsNone(self.check(x, ["Python", "Go", "Rust", "Haskell"], quote), "Haskell was never sent")

    def test_numbers_and_names_in_text_must_be_in_the_texts_sent(self):
        self.assertEqual(self.check(PY_TEXT, "4 years", "Python (4 years)"), "4 years")
        self.assertIsNone(self.check(PY_TEXT, "9 years", "Python (4 years)"))
        self.assertIsNone(self.check(MOTIVE, "I led the Firm 2 migration for 4 years.", MOTIVE_QUOTE))
        self.assertIsNone(self.check(MOTIVE, "I built 12 services at Acme Corp.", MOTIVE_QUOTE))
        self.assertEqual(self.check(MOTIVE, "I built Python services at Acme Corp and Globex.", MOTIVE_QUOTE),
                         "I built Python services at Acme Corp and Globex.")
        why = "I want to bring Python work to Initech."
        self.assertEqual(self.check(WHY_US, why, MOTIVE_QUOTE, "Initech"), why, "the asking company")
        self.assertIsNone(self.check(WHY_US, why, MOTIVE_QUOTE, "Firm 2"))

    def test_essays_keep_the_word_limit_and_nothing_private(self):
        self.assertIsNone(self.check(MOTIVE, " ".join(["Python"] * (answer.MAX_ESSAY_WORDS + 1)), MOTIVE_QUOTE))
        for value in ("Write to test@example.com about Python.", "Call +1 555 0100 about Python.",
                      "See https://example.com for my Python work.", "I am married and work in Python.",
                      "My current CTC is 18 LPA."):
            with self.subTest(value=value):
                self.assertIsNone(self.check(MOTIVE, value, MOTIVE_QUOTE))


class FillTime(AiBase):
    def rule(self, label, ans, kind="select", source="code", **extra):
        r = {"match": answers_mod.label_regex(label), "answer": ans, "kind": kind, "exact": True,
             "ai": dict({"source": source, "profile_fp": answer.profile_fingerprint(self.apply.answers), "question": label},
                        **extra)}
        if kind == "select":
            r["options"] = answers_mod.option_key(YN)
        return r

    def resolve(self, label, rule, kind="select", options=YN, company="Initech", **more):
        return resolver.resolve(Question(label=label, required=True, kind=kind, options=options),
                                dict(self.apply.answers, rules=[rule], **more), company)

    def test_a_code_answer_is_used_only_while_the_owners_data_still_gives_it(self):
        self.assertEqual(self.resolve(PG[0], self.rule(PG[0], "Yes")).option, "Yes")
        self.assertIsNone(self.resolve(PG[0], self.rule(PG[0], "No")), "the data says Yes")
        self.assertIsNone(self.resolve(SCALA[0], self.rule(SCALA[0], "No")), "never a No of its own")
        self.assertIsNone(self.resolve(RUST[0], self.rule(RUST[0], "Yes")), "the data gives no answer")

    def test_a_model_answer_is_used_while_its_fingerprint_is_current(self):
        rule = self.rule(MOTIVE[0], MOTIVE_TEXT, "textarea", "model", quote=MOTIVE_QUOTE)
        self.assertEqual(self.resolve(MOTIVE[0], rule, "textarea", []).value, MOTIVE_TEXT)
        level = self.rule(K8S_LEVEL[0], "Expert", "select", "model", quote="Kubernetes (2 years)")
        level["options"] = answers_mod.option_key(K8S_LEVEL[2])
        self.assertEqual(self.resolve(K8S_LEVEL[0], level, options=K8S_LEVEL[2]).option, "Expert")
        stale = dict(rule, ai=dict(rule["ai"], profile_fp="0" * 16))
        jid = self.add_job(1, "Backend Engineer", company="Initech")
        a = answers_mod.answers_for_job(dict(self.apply.answers, rules=[stale]), self.store.get_job(jid))
        self.assertEqual(a["rules"], [], "another profile's answer is left out")

    def test_a_model_answer_never_fills_a_sensitive_question(self):
        rule = self.rule(SPONSOR[0], "No", "select", "model", quote="Python (4 years)")
        self.assertIsNone(self.resolve(SPONSOR[0], rule))

    def test_the_template_is_used_while_it_is_the_current_one_and_the_owners_text_wins(self):
        rule = self.rule(ABOUT[0], TEMPLATE, "textarea", "template")
        self.assertEqual(self.resolve(ABOUT[0], rule, "textarea", []).value, TEMPLATE)
        self.assertIsNone(self.resolve(ABOUT[0], self.rule(ABOUT[0], TEMPLATE + " I was born in Pune.", "textarea",
                                                           "template"), "textarea", []))
        mine = "I build payment systems and like small teams."
        self.assertEqual(self.resolve(ABOUT[0], rule, "textarea", [], about_me=mine).value, mine)

    def test_an_answer_of_an_older_kind_is_never_used(self):
        self.assertIsNone(self.resolve(ABOUT[0], self.rule(ABOUT[0], "I am a backend engineer.", "textarea", "essay"),
                                       "textarea", []))
        self.assertIsNone(self.resolve(WHY_US[0], self.rule(WHY_US[0], "Initech is great.", "textarea", "essay"),
                                       "textarea", []))

    def test_the_owners_why_text_answers_why_questions_word_for_word(self):
        mine = "I want to build developer tools with a small product team."
        f = resolver.resolve(Question(label=WHY_US[0], required=True, kind="textarea", options=[]),
                             dict(self.apply.answers, why_looking=mine), "Initech")
        self.assertEqual((f.value, f.how), (mine, "profile: why_looking"))
        self.assertIsNone(resolver.resolve(Question(label=WHY_US[0], required=True, kind="textarea", options=[]),
                                           dict(self.apply.answers, why_looking=mine), "Globex"), "another company's name")


class Storage(AiBase):
    def test_answers_for_job_leaves_out_ai_answers_of_another_profile_and_keeps_the_persons(self):
        mine = {"match": answers_mod.label_regex(RUST[0]), "answer": "No", "kind": "select", "exact": True}
        old = dict(mine, match=answers_mod.label_regex(K8S[0]), ai={"profile_fp": "0" * 16, "quote": "x"})
        fp = answer.profile_fingerprint(dict(self.apply.answers, rules=[mine]))
        new = dict(mine, match=answers_mod.label_regex(PG[0]), ai={"profile_fp": fp, "quote": "x"})
        jid = self.add_job(1, "Backend Engineer")
        a = dict(self.apply.answers, rules=[mine, old, new], job_answers={str(jid): [dict(old, match="own")]})
        self.assertEqual(answers_mod.answers_for_job(a, self.store.get_job(jid))["rules"], [mine, new])
        self.assertEqual(answers_mod.without_stale_ai(a)["job_answers"], {str(jid): []})

    def test_the_runs_answers_carry_the_models_answers_for_the_bank_and_for_the_job(self):
        a = self.park(1, "Initech", [MOTIVE, WHY_US])
        why = "I want to bring Python work to Initech."
        self.model.replies = {MOTIVE[0]: (MOTIVE_TEXT, MOTIVE_QUOTE), WHY_US[0]: (why, MOTIVE_QUOTE)}
        answer.answer_waiting(self.store)
        job = self.store.get_job(a)
        run = answers_mod.answers_for_job(self.apply.load_answers(), job)
        plan = resolver.build_plan(job, run, questions=[Question(label=x[0], required=True, kind=x[1], name=str(i))
                                                        for i, x in enumerate((MOTIVE, WHY_US))])
        self.assertEqual(([f.value for f in plan.fills], plan.missing), ([MOTIVE_TEXT, why], []))

    def test_add_rule_carries_the_ai_marker_and_uses_the_store_given(self):
        store = {"rules": []}
        answers_mod.add_rule(answers_mod.label_regex(PG[0]), "Yes", "select", YN, exact=True, ai={"quote": "q"},
                             load=lambda: dict(store), save=store.update)
        self.assertEqual(store["rules"], [{"match": answers_mod.label_regex(PG[0]), "answer": "Yes", "kind": "select",
                                           "options": ["no", "yes"], "exact": True, "ai": {"quote": "q"}}])

    def test_one_group_is_answered_once_for_every_job(self):
        a = self.park(1, "Acme Corp", [PG])
        b = self.park(2, "Globex", [PG_2])
        c = self.park(3, "Initech", [PG])
        out = answer.answer_waiting(self.store)
        self.assertEqual(sorted(out["jobs_ready"]), sorted([a, b, c]))
        self.assertEqual([r["ai"]["question"] for r in self.ai_rules()], [PG[0]])

    def test_remove_one_and_remove_all(self):
        self.park(1, "Acme Corp", [PG, K8S, ABOUT])
        answer.answer_waiting(self.store)
        found = answer.entries(self.store)
        self.assertEqual(sorted(e["question"] for e in found), sorted([PG[0], K8S[0], ABOUT[0]]))
        pg = next(e for e in found if e["question"] == PG[0])
        self.assertFalse(answer.remove("bank", pg["index"], "something else"))
        self.assertTrue(answer.remove("bank", pg["index"], pg["match"]))
        self.apply.answers["rules"].append({"match": "pets", "answer": "No"})
        self.assertFalse(answer.remove("bank", len(self.apply.answers["rules"]) - 1, "pets"), "never a person's own rule")
        self.assertEqual(answer.remove_all(), 2)
        self.assertEqual(answer.entries(self.store), [])


class LogRows(AiBase):
    def test_each_answer_says_where_it_came_from(self):
        jid = self.park(1, "Acme Corp", [PG, ABOUT, MOTIVE])
        self.model.replies = {MOTIVE[0]: (MOTIVE_TEXT, MOTIVE_QUOTE)}
        answer.answer_waiting(self.store)
        rows = [record.answer_row(PG[0], "Yes", "saved rule", True), record.answer_row(ABOUT[0], TEMPLATE, "saved rule", True),
                record.answer_row(MOTIVE[0], MOTIVE_TEXT, "saved rule", True),
                record.answer_row("Pets?", "No", "saved rule", True)]
        out = answer.mark_rows(self.store, jid, rows)
        self.assertEqual((out[0]["source"], out[0]["basis"]), (answer.SOURCE_CODE, answer.CODE_QUOTE))
        self.assertEqual((out[1]["source"], out[1]["basis"]), (answer.SOURCE_TEMPLATE, answer.TEMPLATE_QUOTE))
        self.assertEqual(out[2]["source"], answer.SOURCE)
        self.assertIn(MOTIVE_QUOTE, out[2]["basis"])
        self.assertEqual(out[3], rows[3])

    def test_the_apply_queue_logs_the_marked_rows(self):
        from jobwatch import applyqueue
        jid = self.park(1, "Acme Corp", [PG])
        answer.answer_waiting(self.store)
        applyqueue._log_answers(self.store, jid, lambda: [record.answer_row(PG[0], "Yes", "saved rule", True)])
        ev = [e for e in self.store.application_events(jid) if e["kind"] == "answer_summary"][-1]
        self.assertEqual(ev["data"]["rows"][0]["source"], "your skill years and answers")


class PlanTime(AiBase):
    def plan(self, job, answers, questions=None):
        return resolver.build_plan(job, answers, questions=questions)

    def test_missing_questions_are_answered_and_the_form_planned_again_in_the_same_run(self):
        from jobwatch import applyqueue
        self.apply.answers["skill_years"] = SKILL_YEARS + "; Terraform: 2"
        jid = self.add_job(1, "Backend Engineer", company="Acme Corp")
        job = self.store.get_job(jid)
        tf = "Do you have experience with Terraform?"
        qs = [Question(label=tf, required=True, kind="select", options=YN, name="tf"),
              Question(label=MOTIVE[0], required=True, kind="textarea", name="motive"),
              Question(label=HASKELL[0], required=True, kind="select", options=YN, name="haskell"),
              Question(label=SPONSOR[0], required=True, kind="select", options=YN, name="visa")]
        self.model.replies = {MOTIVE[0]: (MOTIVE_TEXT, MOTIVE_QUOTE)}
        api = SimpleNamespace(build_plan=self.plan)
        answers = answers_mod.answers_for_job(self.apply.load_answers(), job)
        plan = self.plan(job, answers, qs)
        self.assertEqual([x.label for x in plan.missing], [tf, MOTIVE[0], HASKELL[0], SPONSOR[0]])
        again, more = applyqueue._ai_first(self.store, api, job, plan, answers)
        self.assertEqual([x.label for x in again.missing], [HASKELL[0], SPONSOR[0]], "Haskell: no answer came back")
        self.assertEqual([(f.label, f.option or f.value) for f in again.fills], [(tf, "Yes"), (MOTIVE[0], MOTIVE_TEXT)])
        self.assertEqual(self.model.asked(), [MOTIVE[0], HASKELL[0]], "one request; Terraform by code, the visa never")
        self.assertTrue(any(r["match"] == answers_mod.label_regex(tf) for r in more["rules"]))

    def test_nothing_changes_without_a_key_or_while_a_pass_runs(self):
        from jobwatch import applyqueue
        jid = self.add_job(1, "Backend Engineer", company="Acme Corp")
        job = self.store.get_job(jid)
        plan = self.plan(job, self.apply.load_answers(), [Question(label=GO[0], required=True, kind="select",
                                                                  options=YN, name="go")])
        self.model._available = False
        self.assertEqual(applyqueue._ai_first(self.store, SimpleNamespace(build_plan=self.plan), job, plan, {}), (plan, {}))
        self.model._available = True
        with answer._RUN:
            self.assertEqual(applyqueue._ai_first(self.store, SimpleNamespace(build_plan=self.plan), job, plan, {}),
                             (plan, {}))


class Backlog(AiBase):
    def test_the_groups_blocking_the_most_jobs_go_first_up_to_ten_a_request(self):
        favourite = ("What is your favourite design pattern?", "text", [])
        for i, company in enumerate(("Acme Corp", "Globex", "Initech")):
            self.park(10 + i, company, [MOTIVE])
        for i, company in enumerate(("Example Bank", "Firm 1")):
            self.park(20 + i, company, [TEAM])
        self.park(30, "Firm 2", [favourite])
        with mock.patch.object(answer, "BATCH", 2):
            out = answer.answer_waiting(self.store)
        self.assertEqual([[x["question"] for x in r["questions"]] for r in self.model.requests],
                         [[MOTIVE[0], TEAM[0]], [favourite[0]]])
        self.assertEqual(out["calls"], 2)

    def test_a_pass_stops_at_the_first_failed_request_and_the_rest_waits(self):
        for i, company in enumerate(("Acme Corp", "Globex", "Initech")):
            self.park(10 + i, company, [(MOTIVE, TEAM, PY_TEXT)[i]])
        self.model.ok, self.model.wait_until = False, time.time() + 600
        with mock.patch.object(answer, "BATCH", 1):
            out = answer.answer_waiting(self.store)
        self.assertEqual(out["calls"], 1)
        self.assertGreater(answer._TICK["not_before"], time.time() + 500)


if __name__ == "__main__":
    import unittest
    unittest.main()
