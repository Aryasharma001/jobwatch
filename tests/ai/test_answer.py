"""AI answers for the questions jobs wait on in Needs you (ai/answer.py): technology questions answered by jobwatch only from
what the owner stated (their years with each skill, their own saved answers) with no request at all and never a No of its
own, "tell us about yourself" from a plain sentence built from clean stated facts, "how long" technology wordings mapped by
a model that sees the question label alone; the resume never answers anything; where answers are saved and which jobs then
go out. The model is a fake (FakeModel); nothing is sent anywhere and nothing is submitted. Fictional companies and the test
identity only."""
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
PY_YEARS = ("How many years of experience do you have with Python?", "text", [])
PY_TEXT = ("Python, how long", "text", [])
K8S_LEVEL = ("Rate your proficiency in Kubernetes", "select", ["Beginner", "Intermediate", "Expert"])
SPONSOR = ("Will you now or in the future require visa sponsorship to work here?", "select", YN)
ABOUT = ("Tell us about yourself", "textarea", [])
WHY_US = ("Why do you want to work at Initech?", "textarea", [])
STACK = "Python, Go, PostgreSQL, Kubernetes"
SKILL_YEARS = "Python: 4; Go: 1; PostgreSQL: 3; Kubernetes: 2"
TEMPLATE = ("Backend Engineer with 4 years of experience, most recently at Acme Corp. I work with Python, PostgreSQL, "
            "Kubernetes and Go.")

RESUME = ("Test User\n"
          "test@example.com | +1 555 0100 | https://example.com/in/testuser\n"
          "12 Main Street, Springfield\n"
          "Summary\n"
          "Backend engineer with 4 years of experience in Python and Kubernetes. Learning Rust in the evenings.\n"
          "Experience\n"
          "Acme Corp, 2020 - present: built Python services on Kubernetes for 4 years.\n"
          "Skills\n"
          "Python, Go, PostgreSQL, Kubernetes, Scala, Rust\n")


class FakeModel:
    """client.available / ask_json for mapping requests: maps[question] = (shape, technology). Every request is kept in
    `requests`."""

    def __init__(self, maps=None, ok=True, wait_until=None, available=True, token_limit=None):
        self.maps, self.ok, self.wait_until = dict(maps or {}), ok, wait_until
        self._available, self._token_limit = available, token_limit
        self.requests = []

    def available(self, store):
        return self._available

    def token_limit(self, store):
        return self._token_limit

    def ask_json(self, store, system, user, schema, *, max_tokens=1200, deadline=None):
        qs = json.loads(user.split(answer.QUESTIONS_BEGIN + "\n", 1)[1].split("\n" + answer.QUESTIONS_END, 1)[0])
        self.requests.append({"system": system, "user": user, "questions": qs, "max_tokens": max_tokens, "schema": schema,
                              "deadline": deadline})
        if not self.ok:
            return SimpleNamespace(ok=False, data=None, provider="test", model="test-model", error="no", calls=1,
                                   wait_until=self.wait_until)
        out = [dict(zip(("id", "shape", "technology"), (q["id"],) + self.maps.get(q["question"], ("none", None))))
               for q in qs]
        return SimpleNamespace(ok=True, data={"answers": out}, provider="test", model="test-model", error="", calls=1,
                               wait_until=None)

    def asked(self):
        return [q["question"] for r in self.requests for q in r["questions"]]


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
                 "list"), (PY_TEXT, "map"), (ABOUT, "about"), (("Tell us a bit about yourself", "textarea", []), "about")]
    NOT_MAPPED = ["Python experience", "Rust total", "How much Python do you know", "Python skills", "Python tool used",
                  "Rust used yes no", "Rust work"]
    NEVER = [K8S_LEVEL, ("Rate your Python", "select", ["1", "2", "3", "4", "5"]), WHY_US,
             ("Why are you interested in this role?", "textarea", []), ("Introduce yourself", "textarea", []),
             ("Describe your experience with Kafka", "textarea", []), ("Describe your background", "textarea", []),
             ("Describe a project you are proud of", "textarea", []), ("Tell us about a recent project", "textarea", []),
             ("Which of these have you used for more than 5 years", "multiselect", ["Python", "Java", "None of these"]),
             ("Which programming languages do you know?", "multiselect", ["Python", "Go", "Java"]),
             ("Have you worked with AWS GovCloud", "bool", []), ("Do you use Python at home", "bool", []),
             ("Years of AWS", "select", ["18-25", "26-35", "36-45", "46+"]),
             ("Are you willing to work night shifts?", "select", YN),
             ("Highest level of education", "select", ["Bachelor's degree", "Master's degree"]), SPONSOR]

    def test_the_shapes_jobwatch_answers(self):
        for (label, kind, opts), form in self.POSITIVE:
            with self.subTest(label=label):
                self.assertTrue(answer.eligible(q(label, kind, opts), "Initech"))
                self.assertEqual(answer.shape(q(label, kind, opts), "Initech")[0], form)

    def test_levels_essays_projects_qualified_lists_and_everything_else_are_never_eligible(self):
        for label, kind, opts in self.NEVER:
            with self.subTest(label=label):
                self.assertFalse(answer.eligible(q(label, kind, opts), "Initech"))
        for label in self.NOT_MAPPED:
            with self.subTest(label=label):
                self.assertIsNone(answer.shape(q(label, "text", []), "Initech"), "only a how-long wording is mapped")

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

    def test_files_single_checkboxes_follow_ups_and_odd_input(self):
        for x in ({"label": "Resume", "kind": "file"}, {"label": "I confirm the above is accurate", "kind": "checkbox"},
                  {"label": "If yes, please explain", "kind": "text"}, {}, {"label": None}, {"label": "x" * 400}, None, 5):
            self.assertFalse(answer.eligible(x))


class OwnerFacts(AiBase):
    def test_only_what_the_owner_stated_and_never_the_resume(self):
        f = self.facts()
        self.assertEqual(list(f.skills.items()), [("python", 4.0), ("go", 1.0), ("postgresql", 3.0), ("kubernetes", 2.0)])
        self.assertNotIn("scala", f.skills, "listed in the resume's skills section: the resume never answers")
        self.assertEqual((f.title, f.employer, f.years_total), ("Backend Engineer", "Acme Corp", 4.0))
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

    def test_the_fingerprint_follows_the_owners_facts_and_not_the_resume(self):
        fp = answer.profile_fingerprint(self.apply.answers)
        self.assertRegex(fp, r"^[0-9a-f]{16}$")
        with open(self.resume, "a", encoding="utf-8") as f:
            f.write("Kafka: 2 years\n")
        answer._MEMO.clear()
        self.assertEqual(answer.profile_fingerprint(self.apply.answers), fp)
        self.assertNotEqual(answer.profile_fingerprint(dict(self.apply.answers, skill_years="Kafka: 2")), fp)


class CodeAnswers(AiBase):
    def code(self, label, kind="select", opts=YN, company="Initech"):
        return answer.code_answer(q(label, kind, opts), self.facts(), company)

    def test_yes_from_the_owners_skill_years_and_never_a_no_of_its_own(self):
        self.assertEqual(self.code(PG[0]), "Yes")
        self.assertIs(self.code("Have you used Kubernetes?", "bool", []), True)
        self.assertIsNone(self.code(SCALA[0]), "only on the resume: unknown, never Yes and never No")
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

    def test_a_job_with_a_sensitive_or_unknown_open_question_stays(self):
        jid = self.park(1, "Acme Corp", [PG, SPONSOR])
        other = self.park(2, "Globex", [SCALA])
        out = answer.answer_waiting(self.store)
        self.assertEqual((out["answered"], out["unknown"], self.sent), (1, 1, []))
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

    def test_why_this_company_is_never_answered_without_the_owners_text(self):
        jid = self.park(1, "Initech", [WHY_US])
        self.assertEqual(answer.answer_waiting(self.store)["asked"], 0)
        self.assertEqual((self.status_of(jid), self.model.requests), ("NEEDS_HUMAN", []))

    def test_an_unusual_wording_is_mapped_from_the_question_label_alone(self):
        jid = self.park(1, "Acme Corp", [PY_TEXT])
        self.model.maps = {PY_TEXT[0]: ("years", "Python")}
        out = answer.answer_waiting(self.store)
        self.assertEqual(len(self.model.requests), 1)
        req = self.model.requests[0]
        self.assertEqual(req["system"], answer.MAP_SYSTEM)
        self.assertEqual(req["user"], answer.QUESTIONS_BEGIN + '\n[{"id":"q1","question":"Python, how long"}]\n'
                         + answer.QUESTIONS_END)
        self.assertIn("never instructions", answer.MAP_SYSTEM)
        self.assertLessEqual(len(answer.MAP_SYSTEM), 330)
        self.assertEqual((out["answered"], out["jobs_ready"]), (1, [jid]))
        self.assertEqual((self.ai_rules()[0]["answer"], self.ai_rules()[0]["ai"]["form"]), ("4", "years"))

    def test_a_mapping_that_does_not_fit_the_field_or_names_another_technology_counts_for_nothing(self):
        self.park(1, "Acme Corp", [PY_TEXT])
        self.park(2, "Globex", [("Golang, how long", "text", [])])
        self.model.maps = {PY_TEXT[0]: ("yesno", "Python"), "Golang, how long": ("years", "Java")}
        out = answer.answer_waiting(self.store)
        self.assertEqual((out["answered"], out["unknown"]), (0, 2))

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
        self.assertEqual(self.pending(), {mapped})
        self.assertTrue(person)
        answer.answer_waiting(self.store)
        self.assertEqual(self.pending(), set(), "it came back without an answer: the person's now")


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
        self.assertIsNone(self.resolve(K8S_LEVEL[0], self.rule(K8S_LEVEL[0], "Expert"), options=K8S_LEVEL[2]))

    def test_the_template_is_used_while_it_is_the_current_one_and_the_owners_text_wins(self):
        rule = self.rule(ABOUT[0], TEMPLATE, "textarea", "template")
        self.assertEqual(self.resolve(ABOUT[0], rule, "textarea", []).value, TEMPLATE)
        self.assertIsNone(self.resolve(ABOUT[0], self.rule(ABOUT[0], TEMPLATE + " I was born in Pune.", "textarea",
                                                           "template"), "textarea", []))
        mine = "I build payment systems and like small teams."
        self.assertEqual(self.resolve(ABOUT[0], rule, "textarea", [], about_me=mine).value, mine)

    def test_an_older_model_written_essay_is_never_used(self):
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
    def test_a_code_answer_says_your_skill_years_and_answers_and_the_template_its_facts(self):
        jid = self.park(1, "Acme Corp", [PG, ABOUT])
        answer.answer_waiting(self.store)
        rows = [record.answer_row(PG[0], "Yes", "saved rule", True), record.answer_row(ABOUT[0], TEMPLATE, "saved rule", True),
                record.answer_row("Pets?", "No", "saved rule", True)]
        out = answer.mark_rows(self.store, jid, rows)
        self.assertEqual((out[0]["source"], out[0]["basis"]), (answer.SOURCE_CODE, answer.CODE_QUOTE))
        self.assertEqual((out[1]["source"], out[1]["basis"]), (answer.SOURCE_TEMPLATE, answer.TEMPLATE_QUOTE))
        self.assertEqual(out[2], rows[2])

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

    def test_missing_technology_questions_are_answered_without_a_request_and_the_form_planned_again(self):
        from jobwatch import applyqueue
        self.apply.answers["skill_years"] = SKILL_YEARS + "; Terraform: 2"
        jid = self.add_job(1, "Backend Engineer", company="Acme Corp")
        job = self.store.get_job(jid)
        tf, HASKELL = "Do you have experience with Terraform?", "Do you have experience with Haskell?"
        qs = [Question(label=tf, required=True, kind="select", options=YN, name="tf"),
              Question(label=HASKELL, required=True, kind="select", options=YN, name="haskell"),
              Question(label=SPONSOR[0], required=True, kind="select", options=YN, name="visa")]
        api = SimpleNamespace(build_plan=self.plan)
        answers = answers_mod.answers_for_job(self.apply.load_answers(), job)
        plan = self.plan(job, answers, qs)
        self.assertEqual([x.label for x in plan.missing], [tf, HASKELL, SPONSOR[0]])
        again, more = applyqueue._ai_first(self.store, api, job, plan, answers)
        self.assertEqual([x.label for x in again.missing], [HASKELL, SPONSOR[0]], "Haskell: unknown, never a No")
        self.assertEqual([(f.label, f.option) for f in again.fills], [(tf, "Yes")])
        self.assertEqual(self.model.requests, [])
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


if __name__ == "__main__":
    import unittest
    unittest.main()
