"""Answers learned from typing answer only their own wording and only plain questions; sensitive wordings are never learned or
reused in other words; letters that tell grades apart keep two questions apart."""
from __future__ import annotations

import unittest

from jobwatch.apply import answers as A
from jobwatch.apply import resolver
from jobwatch.apply.forms import Question
from jobwatch.ext import questions as Q

YN = ["Yes", "No"]


def q(label, kind="select", options=None):
    return Question(label=label, required=True, kind=kind, name="x", options=list(YN if options is None and kind == "select"
                                                                                 else options or []))


def learned(label, answer, kind="select", options=None):
    opts = YN if options is None and kind == "select" else options or []
    return {"match": A.label_regex(label), "answer": answer, "kind": kind, "options": A.option_key(opts) if opts else [],
            "label": label, "company": "Acme Corp", "learned": "2026-12-01"}


def value(question, rules):
    f = resolver.resolve(question, {"rules": rules})
    return None if f is None else (f.option if f.option is not None else f.value)


class LearnedRulesAnswerOnlyTheirOwnWording(unittest.TestCase):
    PROBES = [
        ("Full legal name", "text", "Test User", "Electronic signature: type your full legal name to certify the statements above are true"),
        ("Do you have any conflicts of interest", "select", "No",
         "Do you have any conflicts of interest with Acme employees, including relatives at Acme?"),
        ("Are you a member of a union", "select", "No", "Are you a member of a union or have you been dismissed for union activity?"),
        ("Military service", "select", "No", "Military service: are you a protected veteran?"),
    ]

    def test_a_learned_answer_never_reaches_a_longer_sensitive_question(self):
        for saved, kind, ans, asked in self.PROBES:
            with self.subTest(asked=asked):
                self.assertIsNone(value(q(asked, kind), [learned(saved, ans, kind)]))
                self.assertTrue(resolver.learn_block(q(asked, kind), "Acme"))

    def test_a_learned_plain_answer_still_answers_its_own_wording(self):
        self.assertEqual(value(q("Full legal name", "text"), [learned("Full legal name", "Test User", "text")]), "Test User")
        self.assertEqual(value(q("Full legal name:*", "text"), [learned("Full legal name", "Test User", "text")]), "Test User")
        self.assertEqual(value(q("Are you willing to relocate?"), [learned("Are you willing to relocate?", "Yes")]), "Yes")

    def test_a_learned_answer_never_answers_a_sensitive_question_even_with_its_own_wording(self):
        rule = learned("Do you have any conflicts of interest?", "No")
        self.assertIsNone(value(q("Do you have any conflicts of interest?"), [rule]))

    def test_a_learned_answer_reaches_other_wordings_only_through_the_guarded_similar_path(self):
        rule = learned("Are you open to working night shifts?", "Yes")
        f = resolver.resolve(q("Can you work night shifts?"), {"rules": [rule]})
        self.assertEqual(f.option, "Yes")
        self.assertTrue(f.how.startswith("saved rule for the same question"))

    def test_rules_saved_through_the_needs_you_form_answer_a_sensitive_question_only_with_its_wording(self):
        rule = {"match": A.label_regex("Do you have any conflicts of interest"), "answer": "No", "kind": "select"}
        self.assertEqual(value(q("Do you have any conflicts of interest?"), [rule]), "No")
        self.assertIsNone(value(q("Do you have any conflicts of interest with Acme employees, including relatives at Acme?"), [rule]))


SENSITIVE = [
    "Type your full legal name to sign", "Please list any pending charges", "Health conditions we should know about",
    "Are you a current or former government official?", "Military service", "Have you been in an armed forces?",
    "Are you a member of a union?", "Do you have any conflicts of interest?", "Are you currently on garden leave?",
    "Do you hold an active security clearance?", "Are you subject to a non-compete agreement?",
    "Are you bound by any restrictive covenants?", "Do you have any notice period restrictions?",
    "Electronic signature (type your full name)", "E-signature", "Signed by", "Are you a public official?",
    "Are you a politically exposed person?", "Are you a trade union member?", "Have you served in the military?",
    "Do you have any criminal charges pending?", "Have you ever been charged with an offence?",
    "Do you have a medical condition?", "Do you have any illness or impairment we should know about?",
    "Have you ever been convicted of a crime?", "Gender", "Do you have a disability?", "Preferred pronouns",
    "What are your salary expectations?", "Will you now or in the future require sponsorship?", "Date of birth",
    "Passport number", "Do you have friends or family who work here?", "I certify that the information provided is true",
    "Have you ever been terminated from a job?", "Do you consent to a background check?", "Are you a civil servant?",
    "Do you hold public office?", "Have you been dismissed for union activity?", "Initials (to sign)",
]
PLAIN = [
    "LinkedIn URL", "Portfolio URL", "GitHub URL", "What is your notice period?", "How did you hear about us?",
    "Are you willing to relocate?", "Preferred start date", "Full legal name", "Current employer",
    "Do you have experience with Figma?", "Do you hold a Class B CDL?",
]


class SensitiveWordings(unittest.TestCase):
    def test_sensitive_wordings_are_never_learned_or_reused(self):
        for label in SENSITIVE:
            for kind in ("text", "select"):
                with self.subTest(label=label, kind=kind):
                    question = q(label, kind)
                    self.assertTrue(resolver.learn_block(question, "Acme Corp"))
                    self.assertNotEqual(resolver._reuse_class(question, resolver._norm_label(label), "Acme Corp"), "plain")

    def test_plain_wordings_stay_learnable(self):
        for label in PLAIN:
            with self.subTest(label=label):
                question = q(label, "text")
                self.assertEqual(resolver.learn_block(question, "Acme Corp"), "")
                self.assertEqual(resolver._reuse_class(question, resolver._norm_label(label), "Acme Corp"), "plain")

    def test_years_of_a_skill_is_a_self_rating_and_pronouns_are_demographic(self):
        self.assertEqual(resolver.learn_block(q("Years of Python experience", "text"), "Acme Corp"), "essay or self-rating")
        self.assertEqual(resolver.learn_block(q("Preferred pronouns?", "text"), "Acme Corp"), "demographic question")

    def test_the_probe_lists_total_at_least_forty(self):
        self.assertGreaterEqual(len(SENSITIVE) + len(PLAIN), 40)


class GradeLetters(unittest.TestCase):
    PAIRS = [("Do you have a Class B CDL?", "Do you have a Class A CDL?"),
             ("Do you hold a UK driving licence category B?", "Do you hold a UK driving licence category C?"),
             ("Tier 1 or Tier 2 support experience?", "Tier 1 or Tier 3 support experience?"),
             ("Which grade A certification do you hold?", "Which grade B certification do you hold?"),
             ("Do you hold a level 2 award?", "Do you hold a level 3 award?"),
             ("Do you hold an H1B visa?", "Do you hold an L1 visa?")]

    def test_letters_and_numbers_after_a_grade_word_keep_questions_apart(self):
        for saved, asked in self.PAIRS:
            with self.subTest(asked=asked):
                self.assertNotEqual(A.concept_tokens(saved), A.concept_tokens(asked))
                self.assertIsNone(value(q(asked), [learned(saved, "Yes")]))

    def test_the_same_grade_in_other_words_still_matches(self):
        self.assertEqual(A.concept_tokens("Do you have a Class B CDL?"), A.concept_tokens("Do you currently hold a class-B CDL?"))
        self.assertIn("b", A.concept_tokens("Do you have a Class B CDL?"))

    def test_the_question_queue_groups_them_apart(self):
        a = Q.signature({"label": "Do you have a Class B CDL?", "kind": "select", "options": YN}, "Acme Corp")
        b = Q.signature({"label": "Do you have a Class A CDL?", "kind": "select", "options": YN}, "Acme Corp")
        self.assertNotEqual(a[0], b[0])

    def test_single_letters_elsewhere_are_still_dropped(self):
        self.assertEqual(A.concept_tokens("Are you a team player?"), A.concept_tokens("Are you team player?"))


if __name__ == "__main__":
    unittest.main()
