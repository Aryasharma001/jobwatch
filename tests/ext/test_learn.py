"""POST /api/ext/learn: what the user typed into a form becomes a pending rule, never an active one, and never for sensitive questions."""
from __future__ import annotations

import unittest

from jobwatch.apply import answers as answers_mod
from jobwatch.apply import resolver
from jobwatch.apply.forms import Question
from jobwatch.ext import learn as ext_learn

from tests.ext.base import ExtBase


def item(label, kind="text", values=(), options=()):
    return {"label": label, "kind": kind, "options": list(options), "values": list(values)}


class LearnEndpoint(ExtBase):
    def setUp(self):
        super().setUp()
        self.pair()
        self.job = self.add_job(1, "Backend Engineer", source="greenhouse")

    def learn(self, *items, job=None):
        s, _h, b = self.ext("POST", "/api/ext/learn", {"job_id": job or self.job, "answers": list(items)})
        self.assertEqual(s, 200, b)
        return b

    def pending(self):
        return self.apply.answers.get("pending_rules") or []

    def test_a_typed_choice_and_text_answer_are_queued_not_activated(self):
        b = self.learn(item("Do you have a valid driving licence?", "radio", ["Yes"], ["Yes", "No"]),
                       item("Preferred pronunciation of your name", "text", ["Test"]))
        self.assertEqual(b["queued"], 2)
        p = self.pending()
        self.assertEqual([c["answer"] for c in p], ["Yes", "Test"])
        self.assertEqual(p[0]["kind"], "select")
        self.assertEqual(p[0]["options"], ["no", "yes"])
        self.assertEqual(self.apply.answers["rules"], [])

    def test_sensitive_and_legal_questions_are_never_queued(self):
        b = self.learn(item("Gender", "select", ["Male"], ["Male", "Female", "Decline to self-identify"]),
                       item("Are you legally authorized to work in Canada?", "radio", ["Yes"], ["Yes", "No"]),
                       item("Do you require visa sponsorship?", "radio", ["No"], ["Yes", "No"]),
                       item("Expected salary", "text", ["30 LPA"]),
                       item("Date of birth", "text", ["01/01/2000"]),
                       item("I consent to my interview being recorded", "checkbox", ["on"], ["I agree"]),
                       item("Why do you want to work here?", "text", ["Because"]),
                       item("How many years of experience do you have with Kubernetes?", "text", ["2"]),
                       item("Do you have relatives working at the company?", "radio", ["No"], ["Yes", "No"]),
                       item("Will you require a reasonable accommodation?", "radio", ["No"], ["Yes", "No"]))
        self.assertEqual(b["queued"], 0)
        self.assertEqual(self.pending(), [])

    def test_a_question_that_names_the_employer_is_not_learned(self):
        b = self.learn(item("Which Acme Corp product do you use most?", "text", ["None"]))
        self.assertEqual(b["queued"], 0)

    def test_answers_the_profile_already_gives_are_not_learned(self):
        self.apply.answers.update(first_name="Test", last_name="User", city="Pune")
        b = self.learn(item("First name", "text", ["Someone else"]), item("City", "text", ["Elsewhere"]))
        self.assertEqual(b["queued"], 0)

    def test_value_outside_the_choices_or_too_long_is_dropped(self):
        b = self.learn(item("Preferred shift", "select", ["Night"], ["Day", "Evening"]), item("Nickname", "text", ["x" * 300]))
        self.assertEqual(b["queued"], 0)

    def test_same_question_is_queued_once(self):
        it = item("Do you have a valid driving licence?", "radio", ["Yes"], ["Yes", "No"])
        self.learn(it)
        self.assertEqual(self.learn(it)["queued"], 0)
        self.assertEqual(len(self.pending()), 1)

    def test_bad_requests(self):
        s, _h, _b = self.ext("POST", "/api/ext/learn", {"job_id": 99999, "answers": []})
        self.assertEqual(s, 404)
        s, _h, _b = self.ext("POST", "/api/ext/learn", {"job_id": self.job, "answers": "no"})
        self.assertEqual(s, 400)
        s, _h, _b = self.ext("POST", "/api/ext/learn", {"job_id": self.job, "answers": [item("x")] * 61})
        self.assertEqual(s, 400)
        s, _h, _b = self.ext("POST", "/api/ext/learn", {"job_id": self.job, "answers": []}, token="nope")
        self.assertEqual(s, 401)

    def test_malformed_items_do_not_crash(self):
        b = self.learn("text", {"label": 5, "kind": ["x"]}, {"label": "Q", "options": "no", "values": 7}, None)
        self.assertEqual(b["queued"], 0)


class LearnedRulesApplyOnlyToTheSameChoices(unittest.TestCase):
    def test_option_set_must_match(self):
        rules = [{"match": "shift", "kind": "select", "answer": "Day", "options": answers_mod.option_key(["Day", "Evening"])}]
        a = {"rules": rules}
        same = Question("Preferred shift", True, "select", "q", ["Evening", "Day"])
        other = Question("Preferred shift", True, "select", "q", ["Day", "Evening", "Night"])
        self.assertEqual(resolver.resolve(same, a).option, "Day")
        self.assertIsNone(resolver.resolve(other, a))


class LearnCandidates(unittest.TestCase):
    def test_multiselect_answer_is_a_list_of_choices(self):
        found, _s = ext_learn.candidates({"company": "Acme Corp"}, {"answers": [
            item("Which tools have you used?", "checkbox", ["Git", "Docker"], ["Git", "Docker", "Make"])]}, {"rules": []})
        self.assertEqual(found[0]["answer"], ["Git", "Docker"])
        self.assertEqual(found[0]["kind"], "multiselect")

    def test_page_signals_never_reach_a_learned_rule(self):
        it = dict(item("Pseudonyme", "text", ["Testy"]), signals={"autocomplete": "given-name", "automation": "name-input"})
        found, _s = ext_learn.candidates({"company": "Acme Corp"}, {"answers": [it]}, {"rules": []})
        self.assertEqual(set(found[0]), {"match", "answer", "kind", "options", "label", "company", "learned"})
        self.assertNotIn("name-input", repr(found))
        self.assertNotIn("given-name", repr(found))


if __name__ == "__main__":
    unittest.main()
