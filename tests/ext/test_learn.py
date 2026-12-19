"""POST /api/ext/learn: what the user typed into a form is remembered for plain questions, waits for approval when it changes a
remembered answer, and is never learned for sensitive questions."""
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

    def test_a_typed_plain_answer_is_remembered_at_once(self):
        b = self.learn(item("Do you have a valid driving licence?", "radio", ["Yes"], ["Yes", "No"]),
                       item("Preferred pronunciation of your name", "text", ["Test"]))
        self.assertEqual(b["queued"], 2)
        rules = self.apply.answers["rules"]
        self.assertEqual([r["answer"] for r in rules], ["Yes", "Test"])
        self.assertEqual((rules[0]["kind"], rules[0]["options"], rules[0]["label"]),
                         ("select", ["no", "yes"], "Do you have a valid driving licence?"))
        self.assertEqual(self.pending(), [])
        q = Question("Do you hold a valid driver's license?", True, "select", "q", ["Yes, I do", "No, I do not"])
        self.assertEqual(resolver.resolve(q, self.apply.answers).option, "Yes, I do")

    def test_a_different_answer_to_a_remembered_question_waits_for_approval(self):
        self.learn(item("Preferred shift", "select", ["Day"], ["Day", "Evening"]))
        b = self.learn(item("Preferred shift", "select", ["Evening"], ["Day", "Evening"]))
        self.assertEqual(b["queued"], 1)
        self.assertEqual([r["answer"] for r in self.apply.answers["rules"]], ["Day"])
        self.assertEqual([c["answer"] for c in self.pending()], ["Evening"])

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

    def test_legal_attestation_and_signature_answers_are_never_learned(self):
        b = self.learn(item("I attest that the statements above are complete", "radio", ["Yes"], ["Yes", "No"]),
                       item("Have you ever been terminated or dismissed from employment?", "radio", ["No"], ["Yes", "No"]),
                       item("Electronic signature: type your full name", "text", ["Test User"]),
                       item("Are you bound by a non-compete agreement?", "radio", ["No"], ["Yes", "No"]),
                       item("Please sign here", "text", ["Test User"]),
                       item("Are you 18 years of age or older?", "radio", ["Yes"], ["Yes", "No"]),
                       item("Have you previously worked here?", "radio", ["No"], ["Yes", "No"]))
        self.assertEqual(b["queued"], 0)
        self.assertEqual(self.apply.answers.get("rules") or [], [])
        self.assertEqual(self.pending(), [])

    def test_learn_block_refuses_every_question_that_is_not_plainly_reusable(self):
        for label, kind, opts in (("I attest that the statements above are complete", "select", ["Yes", "No"]),
                                  ("Have you ever been terminated or dismissed from employment?", "select", ["Yes", "No"]),
                                  ("Electronic signature: type your full name", "text", []),
                                  ("Are you bound by a non-compete agreement?", "select", ["Yes", "No"])):
            with self.subTest(label=label):
                q = Question(label, True, kind, "q", opts)
                self.assertNotEqual(resolver._reuse_class(q, resolver._norm_label(label), "Acme Corp"), "plain")
                self.assertTrue(resolver.learn_block(q, "Acme Corp"))
        self.assertEqual(resolver.learn_block(Question("Preferred shift", True, "select", "q", ["Day", "Evening"]), "Acme Corp"), "")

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
        self.assertEqual((len(self.apply.answers["rules"]), self.pending()), (1, []))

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
