"""Remembered answers carry to the same question on other jobs and sites: other wording, punctuation, kind of control and choices,
while legal, consent, pay and demographic questions are only ever answered from the exact wording or the declared facts."""
from __future__ import annotations

import unittest

from jobwatch.apply import answers as A
from jobwatch.apply import resolver
from jobwatch.apply.forms import Question

from tests.apply._common import HomeTestCase

YN = ["Yes", "No"]


def q(label, kind="select", options=None, required=True):
    if options is None:
        options = YN if kind == "select" else []
    return Question(label=label, required=required, kind=kind, name="f", options=list(options))


def remembered(label, answer, kind):
    return {"match": A.label_regex(label), "answer": answer, "kind": kind}


class RememberedAnswers(HomeTestCase):
    def ans(self, *rules, **over):
        a = self.answers(**over)
        a["rules"] = list(rules)
        return a

    def value(self, question, answers, company=""):
        f = resolver.resolve(question, answers, company)
        return None if f is None else (f.option if f.option is not None else f.value)

    def test_a_yes_no_answer_carries_between_a_checkbox_style_and_a_radio_style_question(self):
        a = self.ans(remembered("Do you have a valid driving licence?", True, "bool"))
        self.assertEqual(self.value(q("Do you have a valid driving licence?"), a), "Yes")
        b = self.ans(remembered("Do you have a valid driving licence?", "No", "select"))
        self.assertIs(self.value(q("Do you have a valid driving licence?", "bool"), b), False)

    def test_punctuation_quotes_and_optional_marks_do_not_hide_the_same_question(self):
        a = self.ans(remembered("Do you have a valid driver's license?", "Yes", "select"))
        for label in ("Do you have a valid driver\u2019s license? *", "Do you have a valid driver's license (optional)",
                      "Do you hold a valid driving licence?", "Valid driver's license?"):
            self.assertEqual(self.value(q(label), a), "Yes", label)

    def test_the_same_plain_question_in_other_words_reuses_the_answer(self):
        a = self.ans(remembered("Are you open to working night shifts?", "Yes", "select"),
                     remembered("GitHub URL", "https://example.com/test-user", "text"),
                     remembered("Preferred shift", "Day", "select"))
        self.assertEqual(self.value(q("Are you willing to work night shifts?"), a), "Yes")
        self.assertEqual(self.value(q("Can you work night shifts?", "bool"), a), True)
        self.assertEqual(self.value(q("Link to your GitHub", "text"), a), "https://example.com/test-user")
        self.assertEqual(self.value(q("Shift preference", options=["Day", "Night"]), a), "Day")
        f = resolver.resolve(q("Are you willing to work night shifts?"), a)
        self.assertTrue(f.how.startswith("saved rule"))

    def test_other_numbers_negations_and_extra_concepts_are_other_questions(self):
        a = self.ans(remembered("Are you willing to travel up to 25% of the time?", "Yes", "select"),
                     remembered("Are you willing to work weekends?", "Yes", "select"),
                     remembered("Do you have a valid driver's license?", "Yes", "select"))
        self.assertEqual(self.value(q("Willing to travel (up to 25%)?"), a), "Yes")
        self.assertIsNone(self.value(q("Are you willing to travel up to 50% of the time?"), a))
        self.assertIsNone(self.value(q("Are you not willing to work weekends?"), a))
        self.assertIsNone(self.value(q("Do you have a valid driver's license and your own car?"), a))
        self.assertIsNone(self.value(q("Do you have a commercial driver's license?"), a))

    def test_legal_work_authorisation_pay_and_consent_questions_are_never_matched_by_similarity(self):
        a = self.ans(remembered("Are you legally authorized to work in the United States?", "Yes", "select"),
                     remembered("Do you consent to a background check?", "Yes", "select"),
                     remembered("Have you ever been convicted of a felony?", "No", "select"),
                     remembered("Desired annual salary in USD", "150000", "text"),
                     remembered("Are you subject to a non-compete agreement?", "No", "select"),
                     remembered("Do you agree to our privacy notice?", True, "checkbox"),
                     country="India", authorized_to_work=True, consent=False)
        self.assertIsNone(self.value(q("Do you have the right to work in the United States?"), a))
        self.assertIsNone(self.value(q("Do you consent to background checks?"), a))
        self.assertIsNone(self.value(q("Have you been convicted of a felony?"), a))
        self.assertIsNone(self.value(q("Annual salary desired in USD", "text"), a))
        self.assertIsNone(self.value(q("Are you bound by a non-compete agreement?"), a))
        self.assertIsNone(self.value(q("Do you agree to the privacy notice?", "checkbox"), a))
        self.assertIsNone(self.value(q("Do you agree to our privacy notice? *", "checkbox", []), self.ans(
            remembered("Do you agree to our privacy notice", True, "text"), consent=False)))

    def test_essays_are_reused_only_for_the_same_wording_and_never_across_employers(self):
        a = self.ans(remembered("Tell us about a project you are proud of.", "A paragraph.", "textarea"),
                     remembered("Why do you want to work at Acme Corp?", "Acme paragraph.", "textarea"))
        self.assertEqual(self.value(q("Tell us about a project you're proud of", "textarea"), a), "A paragraph.")
        self.assertIsNone(self.value(q("Describe a project you led", "textarea"), a))
        self.assertIsNone(self.value(q("Describe a project you are proud of", "textarea"), a))
        self.assertIsNone(self.value(q("Why do you want to work at Globex?", "textarea"), a, company="Globex"))

    def test_skip_rules_and_unfit_answers_never_carry_to_another_wording(self):
        a = self.ans(remembered("Are you open to working night shifts?", A.SKIP, "select"), remembered("GitHub URL", A.SKIP, "text"))
        plan = resolver.build_plan({"company": "Acme Corp"}, a, questions=[q("Are you willing to work night shifts?"),
                                                                           q("Link to your GitHub", "text")])
        self.assertEqual([x.label for x in plan.missing], ["Are you willing to work night shifts?", "Link to your GitHub"])
        self.assertEqual(plan.fills, [])
        b = self.ans(remembered("Preferred shift", "Weekend", "select"))
        self.assertIsNone(self.value(q("Shift preference", options=["Day", "Night"]), b))

    def test_two_similar_rules_that_disagree_give_no_answer(self):
        a = self.ans(remembered("Are you open to working night shifts?", "Yes", "select"),
                     remembered("Are you able to work night shifts?", "No", "select"))
        self.assertIsNone(self.value(q("Can you work night shifts?"), a))

    def test_learned_choices_carry_to_yes_no_wordings_and_fewer_choices(self):
        rule = {"match": A.label_regex("Do you have a valid driving licence?"), "answer": "No", "kind": "select",
                "options": A.option_key(YN)}
        a = self.ans(rule)
        self.assertEqual(self.value(q("Do you have a valid driving licence?", options=["Yes, I do", "No, I do not"]), a),
                         "No, I do not")
        self.assertEqual(self.value(q("Do you have a valid driving licence?", options=["Yes", "No", "Prefer not to say"]), a), "No")
        shift = {"match": A.label_regex("Preferred shift"), "answer": "Day", "kind": "select",
                 "options": A.option_key(["Day", "Evening", "Night"])}
        self.assertEqual(self.value(q("Preferred shift", options=["Day", "Night"]), self.ans(shift)), "Day")


class UnitedStatesNamedInCapitals(HomeTestCase):
    def test_a_question_about_the_us_is_not_answered_from_the_home_country_answers(self):
        a = self.answers(country="India", authorized_to_work=True, needs_sponsorship=False)
        for label in ("Are you legally authorized to work in the US?", "Work authorization (US)",
                      "Will you require sponsorship to work in the US?", "Are you a US citizen or permanent resident?"):
            self.assertIsNone(resolver.resolve(q(label), a), label)
        self.assertEqual(resolver.resolve(q("Are you legally authorized to work in India?"), a).option, "Yes")
        us = self.answers(country="United States", authorized_to_work=True, needs_sponsorship=False)
        self.assertEqual(resolver.resolve(q("Are you legally authorized to work in the US?"), us).option, "Yes")
        self.assertIsNone(resolver.resolve(q("Can you tell us if you are legally authorized to work?"), a))   # not a known wording


if __name__ == "__main__":
    unittest.main()
