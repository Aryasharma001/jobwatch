"""The round-7 review of AI answers and the resolver: a job opened for the person and closed without a confirmation is never
sent again by itself, an owner's saved answer counts only for its own wording, distinct technologies behind one alias stay
apart, "are you proficient in X" waits, "more than N" is strict, two-letter company names count, more status words and
company suffixes, skill years above the experience or at 0 answer nothing in the resolver either, and a failed read of the
store's companies is tried again. Fictional companies and the test identity only."""
from __future__ import annotations

from unittest import mock

from jobwatch import engine, record
from jobwatch.ai import answer
from jobwatch.applyqueue import OPENED_NOTE
from jobwatch.apply import answers as answers_mod
from jobwatch.apply import resolver
from jobwatch.apply.answers import STORE_COMPANIES, label_regex
from jobwatch.apply.forms import Question
from jobwatch.ext import questions as asked_mod

from tests.ai.test_answer import AiBase
from tests.web.helpers import Base

YN = ["Yes", "No"]
KAFKA = "How many years of experience do you have with Kafka?"
OWNER = {"yoe": 7, "first_name": "Test", "last_name": "User", "current_title": "Backend Engineer",
         "current_company": "Acme Corp", "former_employers": "Globex, EA", "rules": []}


def q(label, kind="select", options=YN):
    return {"label": label, "kind": kind, "options": list(options)}


def code(label, answers, kind="select", options=YN, company="Initech"):
    return answer.code_answer(q(label, kind, options), answer.facts_of(None, answers), company)


def fill(label, answers, kind="select", options=YN, company="Initech"):
    f = resolver.resolve_scored(Question(label=label, required=True, kind=kind, options=list(options)), answers, company)
    return None if f is None else f.value


class OpenedForThePerson(AiBase):
    def opened(self):
        jid = self.add_job(1, "Backend Engineer", company="Initech", token="initech")
        self.store.add_application_event(jid, "server", "started", "started working on this application")
        self.store.set_verdict(jid, "assist", "1 required question(s) need you (skill-specific experience: %s)" % KAFKA)
        self.store.add_application_event(jid, "server", "opened", "opened the application page", {})
        rows = [dict(record.missing_row(KAFKA, "skill-specific experience"), kind="text", options=[])]
        self.store.add_application_event(jid, "server", "answer_summary", record.summary_text(rows), record.summary_data(rows))
        self.store.set_application(jid, "NEEDS_HUMAN", OPENED_NOTE)
        self.apply.answers["skill_years"] = "Kafka: 3"
        return jid

    def test_it_is_no_question_job_and_never_waits_for_an_answer(self):
        jid = self.opened()
        job = self.store.get_job(jid)
        self.assertEqual(asked_mod.category(job.get("app_note"), job.get("apply_reason")), "other")
        self.assertNotIn(jid, [j["id"] for j in asked_mod.waiting_jobs(self.store, engine.queue_sets(self.store))])
        self.assertTrue(engine.opened_unconfirmed(self.store, jid))
        self.assertFalse(answer.may_answer(self.store, job, q(KAFKA, "text", [])))

    def test_no_automatic_path_sends_it_again(self):
        jid = self.opened()
        with mock.patch.object(engine, "requeue_answered", wraps=engine.requeue_answered) as rq:
            self.assertEqual(engine.unpark_answered(self.store), [])
        rq.assert_not_called()
        self.assertEqual(answer.answer_waiting(self.store)["asked"], 0)
        answer._MEMO.pop("pending", None)
        self.assertNotIn(jid, answer.pending_ids(self.store))
        with mock.patch.object(engine.APPLY, "submit") as submit:
            out = engine.requeue_answered(self.store, [(jid, [])])
        self.assertEqual(out["kept"], [jid])
        submit.assert_not_called()
        self.assertEqual(self.store.get_job(jid)["app_status"], "NEEDS_HUMAN")

    def test_only_the_persons_choice_to_apply_again_moves_it(self):
        jid = self.opened()
        auto = lambda store, row: row.update(apply_verdict="auto") or row
        with mock.patch.object(engine, "fresh_verdict", auto), mock.patch.object(engine.APPLY, "submit", return_value=True):
            self.assertEqual(engine.requeue_answered(self.store, [(jid, [])])["kept"], [jid])
            self.assertNotIn(jid, engine.requeue_answered(self.store, [(jid, [])], apply_again=[jid])["kept"])


class OwnedOnlyForItsWording(Base):
    def owner(self, label, ans, kind="select"):
        return dict(OWNER, skill_years="Python: 4",
                    rules=[{"match": label_regex(label), "answer": ans, "kind": kind, "exact": True}])

    def test_review7_an_owners_answer_never_answers_another_wording(self):
        a = self.owner("Are you proficient in Python?", "No")
        for label in ("Have you ever used Python?", "Do you have experience with Python?", "Do you know Python?"):
            with self.subTest(label=label):
                self.assertEqual(code(label, a), "Yes", "from the skill years, not the No to another wording")
        a = self.owner("Have you used Kafka?", "Yes")
        for label in ("Do you have professional experience with Kafka?", "Do you have production experience with Kafka?"):
            with self.subTest(label=label):
                self.assertIsNone(code(label, a))

    def test_the_same_wording_and_field_get_the_owners_answer_even_a_no(self):
        a = self.owner("Do you have experience with Python?", "No")
        self.assertEqual(code("Do you have experience with Python?", a), "No")
        self.assertIs(code("Do you have experience with Python?", a, "bool", []), True, "another field: the skill years")
        rule = {"match": label_regex("Do you have experience with Python?"), "answer": "Yes", "kind": "select", "exact": True,
                "options": ["no", "yes"], "ai": {"source": "code", "profile_fp": "x", "question": "x"}}
        self.assertEqual(fill("Do you have experience with Python?", dict(a, rules=[rule] + a["rules"])), "No")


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
            a = dict(OWNER, skill_years=sy)
            opts = YN if kind == "select" else []
            with self.subTest(skill_years=sy, label=label):
                self.assertIsNone(code(label, a, kind, opts))
                self.assertIsNone(fill(label, a, kind, opts))

    def test_each_still_answers_itself(self):
        a = dict(OWNER, skill_years="AngularJS: 3; Spring Boot: 5; PySpark: 2; Angular: 4")
        self.assertEqual(code("How many years of experience do you have with AngularJS?", a, "text", []), "3")
        self.assertEqual(fill("How many years of experience do you have with Spring Boot?", a, "text", []), "5")
        self.assertEqual(code("Do you have experience with PySpark?", a), "Yes")
        self.assertEqual(fill("How many years of experience do you have with Angular?", a, "text", []), "4")


class SubjectiveYesNoAndStrictThresholds(Base):
    def test_proficient_skilled_experienced_or_expert_is_never_answered_by_code(self):
        a = dict(OWNER, skill_years="Python: 0.5")
        for label in ("Are you proficient in Python?", "Are you skilled in Python?", "Are you experienced with Python?",
                      "Are you an expert in Python?"):
            for kind, opts in (("select", YN), ("bool", [])):
                with self.subTest(label=label, kind=kind):
                    self.assertTrue(answer.eligible(q(label, kind, opts), "Initech"), "the model's, checked")
                    self.assertIsNone(code(label, a, kind, opts))

    def test_more_than_over_greater_than_and_exceeding_are_strict(self):
        for label in ("Do you have more than 3 years of experience with Python?",
                      "Do you have over 3 years of experience with Python?",
                      "Do you have greater than 3 years of experience with Python?",
                      "Do you have exceeding 3 years of experience with Python?"):
            with self.subTest(label=label):
                self.assertEqual(fill(label, dict(OWNER, skill_years="Python: 3")), "No")
                self.assertEqual(fill(label, dict(OWNER, skill_years="Python: 4")), "Yes")
        self.assertEqual(fill("Do you have 3+ years of experience with Python?", dict(OWNER, skill_years="Python: 3")), "Yes")
        self.assertEqual(fill("Do you have at least 3 years of experience with Python?", dict(OWNER, skill_years="Python: 3")),
                         "Yes")
        for label in ("Do you have more than 7 years of professional experience?", "Do you have over 7 years of experience?",
                      "Do you have greater than 7 years of experience?"):
            with self.subTest(label=label):
                self.assertEqual(fill(label, {"yoe": 7, "rules": []}), "No")
                self.assertEqual(fill(label, {"yoe": 8, "rules": []}), "Yes")

    def test_skill_years_at_zero_or_above_the_experience_answer_nothing_in_the_resolver(self):
        self.assertIsNone(fill("How many years of experience do you have with Rust?",
                               dict(OWNER, skill_years="Rust: 0"), "text", []))
        self.assertIsNone(fill("Do you have 1+ years of experience with Rust?", dict(OWNER, skill_years="Rust: 0")))
        self.assertIsNone(fill("How many years of experience do you have with Python?", dict(OWNER, skill_years="Python: 15"),
                               "text", []))


class CompaniesInOwnerTexts(Base):
    STORE = ["Initech", "Hooli", "EA", "HP", "Umbrella", "Vandelay"]

    def why(self, text, store=None):
        a = dict(OWNER, why_looking=text, **{STORE_COMPANIES: self.STORE if store is None else store})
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


class MoreStatusWords(Base):
    def test_review7_titles_and_employers_that_are_no_facts(self):
        for title in ("On Leave", "Parental Leave", "Maternity Leave", "Paternity Leave", "Sick Leave", "Medical Leave", "Leave",
                      "Job Hunting", "Out Of Work", "Not Working", "In Transition", "Taking Time Off", "Sabbatical",
                      "Career Break", "Exploring Opportunities"):
            with self.subTest(title=title):
                self.assertEqual(answer._name_like(title), "")
        for company in ("No Company", "Past Company", "Contract Ended", "Own Business", "Personal Projects", "Self Employed"):
            with self.subTest(company=company):
                self.assertEqual(answer._name_like(company), "")
        self.assertEqual(answer._name_like("Backend Engineer"), "Backend Engineer")


if __name__ == "__main__":
    import unittest
    unittest.main()
