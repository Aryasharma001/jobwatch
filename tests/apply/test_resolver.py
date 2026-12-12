from __future__ import annotations

import unittest

from jobwatch.apply import resolver
from jobwatch.apply.answers import SKIP
from jobwatch.apply.forms import Question, parse_ashby, parse_greenhouse
from jobwatch.apply.resolver import build_plan, pick_option, resolve
from tests.apply._common import HomeTestCase, load_fixture

YN = ["Yes", "No"]


def Q(label, kind="text", required=True, options=None, name="q"):
    return Question(label=label, required=required, kind=kind, name=name, options=list(options or []))


class PickOptionTests(unittest.TestCase):
    def test_bool(self):
        self.assertEqual(pick_option(True, YN), "Yes")
        self.assertEqual(pick_option(False, YN), "No")
        self.assertEqual(pick_option(False, ["Yes, I do", "No, I do not"]), "No, I do not")
        self.assertIsNone(pick_option(True, ["Yes, now", "Yes, later"]))          # ambiguous -> no answer

    def test_long_employment_options(self):
        opts = ["I am currently employed by Acme Corp", "I was previously employed by Acme Corp",
                "I have never been employed by Acme Corp, nor have I performed services as a contractor"]
        self.assertTrue(pick_option(False, opts).startswith("I have never"))
        self.assertIsNone(pick_option(True, opts))                                   # currently vs previously: human decides

    def test_text_matching(self):
        self.assertEqual(pick_option("india", ["Indonesia", "India", "India (+91)"]), "India")
        self.assertEqual(pick_option("LinkedIn", ["LinkedIn Jobs", "Referral"]), "LinkedIn Jobs")
        self.assertIsNone(pick_option("Go", ["Golang", "Gopher"]))                   # too short to prefix-match
        self.assertIsNone(pick_option("x", []))

    def test_numeric_ranges(self):
        notice = ["Immediate", "Less than 30 days", "30 days", "31-60 days", "More than 60 days"]
        self.assertEqual(pick_option(30, notice, "days"), "30 days")
        self.assertEqual(pick_option("45", notice, "days"), "31-60 days")
        self.assertEqual(pick_option(0, notice, "days"), "Immediate")
        self.assertEqual(pick_option(90, notice, "days"), "More than 60 days")
        self.assertEqual(pick_option(15, notice, "days"), "Less than 30 days")
        months = ["Immediately", "15 days", "1 month", "2 months", "3 months or more"]
        self.assertEqual(pick_option(30, months, "days"), "1 month")
        self.assertEqual(pick_option(60, months, "days"), "2 months")
        self.assertEqual(pick_option(120, months, "days"), "3 months or more")
        years = ["0-1 years", "1-3 years", "3-5 years", "5+ years"]
        self.assertEqual(pick_option(2, years, "years"), "1-3 years")
        self.assertEqual(pick_option(7, years, "years"), "5+ years")
        self.assertIsNone(pick_option(3, years, "years"))                            # boundary of two ranges: ambiguous
        self.assertEqual(pick_option(0.5, ["Less than 1 year", "1-2 years"], "years"), "Less than 1 year")
        self.assertEqual(pick_option(2, ["6 months - 1 year", "1-3 years"], "years"), "1-3 years")

    def test_numeric_exact_text(self):
        self.assertEqual(pick_option("2020", ["2019", "2020", "2021"]), "2020")


class ResolveBasicsTests(HomeTestCase):
    def setUp(self):
        super().setUp()
        self.a = self.answers()

    def test_simple_profile_fields(self):
        self.assertEqual(resolve(Q("First Name"), self.a).value, "Test")
        self.assertEqual(resolve(Q("Preferred Name"), self.a).value, "Test")
        self.assertEqual(resolve(Q("Last Name *"), self.a).value, "User")
        self.assertEqual(resolve(Q("Name", name="_systemfield_name"), self.a).value, "Test User")
        self.assertEqual(resolve(Q("Email"), self.a).value, "test@example.com")
        self.assertEqual(resolve(Q("Phone"), self.a).value, "+911234567890")
        self.assertEqual(resolve(Q("LinkedIn Profile"), self.a).value, "https://example.com/in/test")
        self.assertEqual(resolve(Q("Location (City)"), self.a).value, "Bengaluru")
        self.assertEqual(resolve(Q("Country", "select", options=["India", "Indonesia"]), self.a).option, "India")

    def test_blank_answers_are_not_guessed(self):
        self.assertIsNone(resolve(Q("GitHub"), self.a))                                # empty in the bank
        self.assertIsNone(resolve(Q("Website"), self.answers(website="")))

    def test_resume_and_cover_letter(self):
        f = resolve(Q("Resume/CV", "file"), self.a)
        self.assertEqual(f.value, str(self.resume))
        self.assertIsNone(resolve(Q("Cover Letter", "file"), self.a))                  # no cover letter path set
        self.assertIsNone(resolve(Q("Resume", "file"), self.answers(resume_path=str(self.home / "gone.pdf"))))   # file must exist
        self.assertIsNone(resolve(Q("Resume", "text"), self.a))                        # only file inputs get files

    def test_compensation_and_notice(self):
        self.assertEqual(resolve(Q("Expected CTC (INR per annum)"), self.a).value, "2400000")
        self.assertEqual(resolve(Q("What is your current CTC?"), self.a).value, "1800000")
        self.assertEqual(resolve(Q("Notice period"), self.a).value, "30 days")        # bare number -> "30 days" for text boxes
        self.assertEqual(resolve(Q("Notice period (in days)"), self.a).value, "30")
        f = resolve(Q("What is your notice period?", "select", options=["Immediate", "15 days", "30 days", "60 days"]), self.a)
        self.assertEqual(f.option, "30 days")

    def test_privacy_notice_is_not_notice_period(self):
        a = self.answers(consent=False)
        self.assertIsNone(resolve(Q("Privacy Notice", "select", options=["I acknowledge the Privacy Notice"]), a))   # needs consent
        f = resolve(Q("Privacy Notice", "select", options=["I acknowledge the Privacy Notice"]), self.a)
        self.assertEqual(f.option, "I acknowledge the Privacy Notice")
        self.assertIn("consent", f.how)
        self.assertNotIn("notice", f.how.lower().replace("privacy notice", ""))
        t = resolve(Q("Privacy Notice", "text"), self.a)                                # free text is never "consent"
        self.assertIsNone(t)

    def test_consent_checkbox_only_when_allowed(self):
        q = Q("I confirm the information I provided is accurate", "bool")
        self.assertTrue(resolve(q, self.a).value)
        self.assertIsNone(resolve(q, self.answers(consent=False)))

    def test_marketing_consent_is_never_ticked(self):
        for label in ("Do you consent to be contacted about future opportunities by text message?",
                      "I agree to receive marketing emails", "Sign me up for the newsletter"):
            self.assertIsNone(resolve(Q(label, "checkbox"), self.a), label)

    def test_worked_here_before(self):
        label = "Do you currently or have you previously worked for Acme Corp?"
        opts = ["I am currently employed by Acme Corp", "I was previously employed by Acme Corp",
                "I have never been employed by Acme Corp, nor have I performed services for Acme Corp as a contractor"]
        f = resolve(Q(label, "select", options=opts), self.a)
        self.assertTrue(f.option.startswith("I have never"))
        self.assertEqual(resolve(Q(label, "select", options=YN), self.a).option, "No")
        self.assertIsNone(resolve(Q(label, "select", options=YN), self.answers(worked_here_before=None)))
        self.assertEqual(resolve(Q("Are you a current or former employee of Acme Corp?", "bool"), self.a).value, False)

    def test_years_threshold(self):
        q = Q("Do you have more than 3+ years of experience?", "select", options=YN)
        self.assertEqual(resolve(q, self.a).option, "Yes")                             # yoe 4 >= 3
        self.assertEqual(resolve(q, self.answers(yoe=2)).option, "No")
        self.assertEqual(resolve(q, self.answers(yoe=3)).option, "Yes")
        self.assertIsNone(resolve(q, self.answers(yoe=None)))
        self.assertEqual(resolve(Q("Do you have at least 5 years of experience in Python?", "bool"), self.a).value, False)
        self.assertEqual(resolve(Q("Do you have 3+ years of experience with distributed systems?", "bool"), self.a).value, True)

    def test_years_of_experience_text_and_ranges(self):
        self.assertEqual(resolve(Q("Total years of experience"), self.a).value, "4")
        self.assertEqual(resolve(Q("Years of experience", "text"), self.answers(yoe=2.5)).value, "2.5")
        f = resolve(Q("How many years of experience do you have?", "select", options=["0-2 years", "3-5 years", "6+ years"]), self.a)
        self.assertEqual(f.option, "3-5 years")
        self.assertIsNone(resolve(Q("Years of experience with Kubernetes"), self.a))   # skill-specific counts are not guessed
        self.assertEqual(resolve(Q("Years of experience in software development"), self.a).value, "4")

    def test_age_gate_not_confused_with_years_threshold(self):
        f = resolve(Q("Are you at least 18 years of age?", "select", options=YN), self.a)
        self.assertEqual(f.option, "Yes")
        self.assertIsNone(resolve(Q("Are you at least 18 years of age?", "select", options=YN), self.answers(adult=None)))

    def test_work_authorization_and_sponsorship(self):
        self.assertEqual(resolve(Q("Are you legally authorized to work in India?", "bool"), self.a).value, True)
        self.assertEqual(resolve(Q("Will you now or in the future require visa sponsorship?", "select", options=YN), self.a).option, "No")
        both = Q("Are you authorized to work in India without requiring visa sponsorship?", "select", options=YN)
        self.assertEqual(resolve(both, self.a).option, "Yes")
        self.assertEqual(resolve(both, self.answers(needs_sponsorship=True)).option, "No")
        self.assertIsNone(resolve(both, self.answers(needs_sponsorship=None)))
        self.assertIsNone(resolve(Q("Are you authorized to work here, and will you require sponsorship?", "select", options=YN), self.a))

    def test_relocation_onsite(self):
        self.assertEqual(resolve(Q("Are you willing to relocate?", "select", options=YN), self.a).option, "No")
        self.assertEqual(resolve(Q("Are you able to work from our Bengaluru office 3 days a week?", "bool"), self.a).value, True)

    def test_education(self):
        self.assertEqual(resolve(Q("University"), self.a).value, "Example University")
        self.assertEqual(resolve(Q("Graduation Year"), self.a).value, "2020")
        self.assertEqual(resolve(Q("Highest degree", "select", options=["Bachelor's degree", "Master's degree"]), self.a).option, "Bachelor's degree")
        self.assertEqual(resolve(Q("Degree"), self.a).value, "B.Tech Computer Science")
        self.assertIsNone(resolve(Q("Do you have a college degree?", "bool"), self.a))   # a text answer cannot fill a yes/no

    def test_how_did_you_hear(self):
        f = resolve(Q("How did you hear about this job?", "select", options=["Job board", "Referral", "LinkedIn", "Other"]), self.a)
        self.assertEqual(f.option, "LinkedIn")
        f = resolve(Q("How did you hear about us?", "select", options=["Careers page", "Referral", "Other"]),
                    self.answers(how_heard="Twitter"))
        self.assertEqual(f.option, "Careers page")                                        # closest generic option
        self.assertIsNone(resolve(Q("How did you hear about us?", "select", options=["Referral"]), self.answers(how_heard="")))

    def test_unknown_required_free_text_is_missing_not_guessed(self):
        self.assertIsNone(resolve(Q("Achievements you are proud of", "textarea"), self.a))
        self.assertIsNone(resolve(Q("Why do you want to work at Acme Corp?", "textarea"), self.a))


class EeoTests(HomeTestCase):
    def test_eeo_chooses_decline_only(self):
        a = self.answers()
        opts = ["Man", "Woman", "Non-binary", "Prefer not to say"]
        f = resolve(Q("What do you identify as?", "select", options=opts), a)
        self.assertEqual(f.option, "Prefer not to say")
        self.assertEqual(f.how, "declined to self-identify")
        for label, o in (("Gender", ["Male", "Female", "Decline To Self Identify"]),
                         ("Veteran Status", ["I am not a protected veteran", "I don't wish to answer"]),
                         ("Race/Ethnicity", ["Asian", "White", "I do not wish to answer"]),
                         ("Disability Status", ["Yes, I have a disability", "No", "I don't wish to answer"])):
            self.assertIn("answer" if "answer" in o[-1] else "Decline", resolve(Q(label, "select", options=o), a).option)

    def test_eeo_without_a_decline_option_is_missing_even_with_profile_data(self):
        a = self.answers()
        self.assertIsNone(resolve(Q("Gender", "select", options=["Male", "Female"]), a))
        self.assertIsNone(resolve(Q("Gender", "text"), a))
        self.assertIsNone(resolve(Q("Are you a protected veteran?", "bool"), a))

    def test_saved_rule_cannot_answer_eeo_but_can_skip(self):
        a = self.answers(rules=[{"match": "gender", "answer": "Male"}])
        self.assertIsNone(resolve(Q("Gender", "select", options=["Male", "Female"]), a))
        a = self.answers(rules=[{"match": "gender", "answer": SKIP}])
        self.assertTrue(resolve(Q("Gender", "select", options=["Male"]), a).skip)

    def test_eeo_multiselect_returns_list(self):
        f = resolve(Q("Race", "multiselect", options=["Asian", "Prefer not to say"]), self.answers())
        self.assertEqual(f.options, ["Prefer not to say"])


class RulesTests(HomeTestCase):
    def test_saved_rule_beats_profile(self):
        a = self.answers(rules=[{"match": r"visa sponsorship", "answer": True}])
        f = resolve(Q("Do you require visa sponsorship?", "select", options=YN), a)
        self.assertEqual(f.option, "Yes")
        self.assertEqual(f.how, "saved rule")

    def test_skip_rule(self):
        a = self.answers(rules=[{"match": r"if you answered yes", "answer": SKIP}])
        f = resolve(Q("If you answered yes to relocation, which city?", "text", required=True), a)
        self.assertTrue(f.skip)
        plan = build_plan({}, a, questions=[Q("If you answered yes to relocation, which city?")])
        self.assertEqual((plan.fills, plan.missing), ([], []))
        self.assertEqual(len(plan.skipped), 1)

    def test_rule_kind_filter_and_bad_regex(self):
        a = self.answers(rules=[{"match": "(broken", "answer": "x"}, {"match": "pets", "answer": "No", "kind": "select"}])
        self.assertIsNone(resolve(Q("Do you have pets?", "text"), a))
        self.assertEqual(resolve(Q("Do you have pets?", "select", options=YN), a).option, "No")

    def test_rule_multiselect_and_text(self):
        a = self.answers(rules=[{"match": "worked with", "answer": ["Go", "Python"]}, {"match": "favourite", "answer": "Go"}])
        f = resolve(Q("Which of these have you worked with?", "multiselect", options=["Go", "Python", "Rust"]), a)
        self.assertEqual(f.options, ["Go", "Python"])
        self.assertEqual(resolve(Q("Your favourite language", "text"), a).value, "Go")
        bad = self.answers(rules=[{"match": "worked with", "answer": ["Cobol"]}])
        self.assertIsNone(resolve(Q("Which of these have you worked with?", "multiselect", options=["Go"]), bad))

    def test_dict_questions_accepted(self):
        f = resolve({"label": "Email", "required": True, "kind": "text", "name": "email", "options": []}, self.answers())
        self.assertEqual(f.value, "test@example.com")


class SanctionsTests(HomeTestCase):
    def test_none_of_the_above(self):
        opts = ["I am a sanctioned individual", "I am a restricted party", "None of the above"]
        f = resolve(Q("Are you subject to any of the following sanctions or restrictions?", "multiselect", options=opts), self.answers())
        self.assertEqual(f.options, ["None of the above"])
        self.assertEqual(f.option, "None of the above")

    def test_other_multiselects_are_not_defaulted(self):
        self.assertIsNone(resolve(Q("Which of these apply to you?", "multiselect", options=["A", "None of the above"]), self.answers()))


class PlanFixtureTests(HomeTestCase):
    def gh_plan(self, **over):
        qs = parse_greenhouse(load_fixture("greenhouse_questions.json"))
        return build_plan({}, self.answers(**over), questions=qs)

    def test_greenhouse_plan(self):
        plan = self.gh_plan()
        fills = {f.label: f for f in plan.fills}
        missing = {q.label for q in plan.missing}
        self.assertEqual(missing, {"Achievements you are proud of", "Years of experience with Kubernetes"})
        self.assertNotIn("Latitude", fills)                                    # hidden geo field skipped
        self.assertNotIn("Latitude", missing)
        self.assertEqual(fills["Privacy Notice"].option, "I acknowledge that I have read the Privacy Notice")
        self.assertEqual(fills["What do you identify as?"].option, "Prefer not to say")
        self.assertEqual(fills["Veteran Status"].option, "I don't wish to answer")
        self.assertTrue(fills["Do you currently or have you previously worked for Acme Corp?"].option.startswith("I have never"))
        self.assertEqual(fills["Do you have more than 3+ years of experience?"].option, "Yes")
        self.assertEqual(fills["What is your notice period?"].option, "30 days")
        self.assertEqual(fills["Are you subject to any of the following sanctions or restrictions?"].options, ["None of the above"])
        self.assertEqual(fills["Highest degree"].option, "Bachelor's degree")
        self.assertEqual(fills["Location (City)"].value, "Bengaluru")
        self.assertEqual(fills["Resume/CV"].kind, "file")
        self.assertNotIn("Cover Letter", fills)                                # optional and nothing to upload
        self.assertNotIn("Cover Letter", missing)
        self.assertEqual(fills["Are you willing to relocate?"].option, "No")
        self.assertFalse(plan.ready)

    def test_plan_becomes_ready_with_rules(self):
        rules = [{"match": "achievements", "answer": "Shipped a payments migration."},
                 {"match": "kubernetes", "answer": "2"}]
        plan = self.gh_plan(rules=rules)
        self.assertTrue(plan.ready)
        self.assertEqual({f.label: f.value for f in plan.fills}["Achievements you are proud of"], "Shipped a payments migration.")

    def test_plan_without_consent_or_resume_goes_missing(self):
        missing = {q.label for q in self.gh_plan(consent=False, resume_path="").missing}
        self.assertIn("Privacy Notice", missing)
        self.assertIn("Resume/CV", missing)

    def test_ashby_plan(self):
        qs = parse_ashby(load_fixture("ashby_job_posting.json"))
        plan = build_plan({}, self.answers(), questions=qs)
        fills = {f.label: f for f in plan.fills}
        self.assertEqual({q.label for q in plan.missing}, {"Why do you want to work at Acme Corp?"})
        self.assertEqual(fills["Name"].value, "Test User")
        self.assertEqual(fills["Name"].name, "_systemfield_name")
        self.assertIs(fills["Are you legally authorized to work in India?"].value, True)
        self.assertIs(fills["Will you now or in the future require sponsorship for employment visa status?"].value, False)
        self.assertIs(fills["Do you have 3+ years of experience with distributed systems?"].value, True)
        self.assertEqual(fills["Notice period"].option, "1 month")
        self.assertEqual(fills["Gender"].option, "Decline to self-identify")
        self.assertIs(fills["I confirm the information I provided is accurate"].value, True)
        self.assertNotIn("Do you consent to be contacted about future opportunities by text message?", fills)
        self.assertNotIn("Which of these have you worked with?", fills)        # optional, no rule: left blank

    def test_empty_answers_everything_required_is_missing(self):
        from jobwatch.apply.answers import default_answers
        plan = build_plan({}, default_answers(), questions=parse_ashby(load_fixture("ashby_job_posting.json")))
        labels = {q.label for q in plan.missing}
        self.assertTrue({"Name", "Email", "Resume", "Are you legally authorized to work in India?"} <= labels)
        self.assertEqual([f.label for f in plan.fills if f.label != "Gender"], [])


if __name__ == "__main__":
    unittest.main()
