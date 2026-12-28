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
        self.assertIs(resolve(Q("Do you have at least 5 years of professional experience?", "bool"), self.a).value, False)
        # A threshold about a skill is answered only from the years declared for it, never from the total (this used to say
        # False for Python from the total 4 years; Python is not declared, so it now stays for the person).
        self.assertIsNone(resolve(Q("Do you have at least 5 years of experience in Python?", "bool"), self.a))
        self.assertIsNone(resolve(Q("Do you have 3+ years of experience with distributed systems?", "bool"),
                                  self.answers(skill_years="")))
        f = resolve(Q("Do you have 3+ years of experience with distributed systems?", "bool"), self.a)
        self.assertEqual((f.value, f.how), (True, "profile: your years with distributed systems (5) vs 3+"))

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
        # A question naming no country is answered only for a job known to be in the profile country (it used to be guessed).
        q = Q("Will you now or in the future require visa sponsorship?", "select", options=YN)
        self.assertIsNone(resolve(q, self.a))
        self.assertEqual(resolve(q, self.a, job_country="india").option, "No")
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
        self.assertEqual(f.option, "Other")                                               # never a source the user did not give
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

    def test_race_conditions_in_code_are_not_a_demographic_question(self):
        for label in ("Have you worked with race conditions or deadlocks in concurrent code?", "Experience debugging race conditions",
                      "Experience with thread race detectors", "Race-free design experience", "Have you fixed a race bug?"):
            with self.subTest(label=label):
                self.assertIsNone(resolver._EEO_RE.search(label))
        a = self.answers(rules=[{"match": "race conditions", "answer": True}])
        f = resolve(Q("Do you have experience debugging race conditions?", "select", options=YN), a)
        self.assertEqual((f.option, f.how), ("Yes", "saved rule"))

    def test_real_race_questions_stay_demographic(self):
        for label in ("Race", "Race/Ethnicity", "What is your race?", "Select your race (check all that apply)", "Race: Asian, White",
                      "Race - Free Text", "Race Free-Form", "Race - freeform", "Please select your race - free text",
                      "Your race - Freeform", "Please describe your race - free form", "Race and ethnicity", "Demographic data race",
                      "Race (free text)", "Race: condition of employment"):
            with self.subTest(label=label):
                self.assertTrue(resolver._EEO_RE.search(label))
        a = self.answers(rules=[{"match": "race", "answer": "Asian"}])
        self.assertIsNone(resolve(Q("Race", "select", options=["Asian", "White"]), a))
        self.assertIsNone(resolve(Q("Race - Free Text", "text"), a))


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
        return build_plan({"location": "Bengaluru, India"}, self.answers(**over), questions=qs)       # a job in the profile country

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
        plan = build_plan({"location": "Bengaluru, India"}, self.answers(), questions=qs)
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


class Round3RuleTests(HomeTestCase):
    """Deterministic rules for questions seen on real Lever / Workable / Recruitee forms."""

    def setUp(self):
        super().setUp()
        self.a = self.answers()

    def test_lpa_bands_from_rupees(self):
        bands = ["< 10 LPA", "10 - 15 LPA", "15 - 20 LPA", "20 - 25 LPA", "> 25 LPA"]
        self.assertEqual(resolve(Q("Expected CTC", "select", options=bands), self.a).option, "20 - 25 LPA")   # 2400000 INR
        self.assertEqual(resolve(Q("Current CTC", "select", options=bands), self.a).option, "15 - 20 LPA")    # 1800000 INR
        self.assertIsNone(resolve(Q("Expected CTC", "select", options=bands), self.answers(expected_ctc="1500000")))  # 15: two bands
        self.assertEqual(resolve(Q("Expected CTC", "select", options=bands), self.answers(expected_ctc="2500000")).option, "20 - 25 LPA")
        self.assertEqual(resolve(Q("Expected CTC", "select", options=bands), self.answers(expected_ctc="18 LPA")).option, "15 - 20 LPA")
        self.assertIsNone(resolve(Q("Expected CTC", "select", options=["$100k-$150k"]), self.a))         # no LPA bands: no conversion

    def test_salary_wording(self):
        self.assertEqual(resolve(Q("What are your salary requirements?"), self.a).value, "2400000")
        self.assertEqual(resolve(Q("Expected salary"), self.a).value, "2400000")

    def test_where_do_you_live(self):
        self.assertEqual(resolve(Q("Where do you live?"), self.a).value, "Bengaluru")
        self.assertEqual(resolve(Q("What country do you currently live in?"), self.a).value, "India")

    def test_how_did_you_find_out(self):
        self.assertEqual(resolve(Q("How did you find out about Acme Corp?"), self.a).value, "LinkedIn")

    def test_more_demographics_only_decline(self):
        ages = ["18-24", "25-34", "35-44", "Decline to self-identify"]
        self.assertEqual(resolve(Q("What is your age range?", "select", options=ages), self.a).option, "Decline to self-identify")
        self.assertIsNone(resolve(Q("Religion", "select", options=["A", "B"]), self.a))
        self.assertIsNone(resolve(Q("Marital status", "text"), self.a))

    def test_truth_and_consent_acknowledgements_need_consent(self):
        q = Q("Can you confirm that everything in this application is true and your own?", "bool")
        self.assertIs(resolve(q, self.a).value, True)
        self.assertIsNone(resolve(q, self.answers(consent=False)))
        box = Q("I hereby provide my consent to Acme Corp to retain my personal data for 90 days.", "checkbox")
        self.assertIs(resolve(box, self.a).value, True)
        self.assertIsNone(resolve(box, self.answers(consent=False)))
        self.assertIs(resolve(Q("I have read and agree to the privacy policy", "checkbox"), self.a).value, True)
        self.assertIsNone(resolve(Q("Yes, Acme Corp can contact me about future job opportunities", "checkbox"), self.a))   # marketing

    def test_previously_worked_here_but_not_partner_or_relatives(self):
        self.assertEqual(resolve(Q("Have you previously worked at Acme Corp?", "bool"), self.a).value, False)
        self.assertIsNone(resolve(Q("Are you currently employed by an Acme Corp partner?", "select", options=YN), self.a))
        self.assertIsNone(resolve(Q("Do any of your relatives currently work for Acme Corp?", "select", options=YN), self.a))

    def test_sponsorship_checkbox_group(self):
        opts = ["Yes, I will need sponsorship", "No, I do not need sponsorship"]
        f = resolve(Q("Will you now or in the future require visa sponsorship?", "multiselect", options=opts), self.a,
                    job_country="india")                                                   # a job in the profile country
        self.assertEqual(f.options, ["No, I do not need sponsorship"])

    def test_fill_carries_the_widget(self):
        q = Question("Are you legally authorized to work in India?", True, "bool", "", widget="group")
        self.assertEqual(resolve(q, self.a).widget, "group")
        self.assertEqual(resolve({"label": "Email", "kind": "text", "widget": "x"}, self.a).widget, "x")


class WrongFillGuardTests(HomeTestCase):
    """Wordings that a looser profile rule used to answer wrongly; each must now be left to the human or answered correctly."""

    def setUp(self):
        super().setUp()
        self.a = self.answers()

    def test_requiring_a_visa_is_the_sponsorship_answer_not_authorisation(self):
        q = Q("Do you require a work permit to work in India?", "select", options=YN)
        self.assertEqual(resolve(q, self.a).option, "No")
        self.assertEqual(resolve(q, self.answers(needs_sponsorship=True)).option, "Yes")
        self.assertIsNone(resolve(q, self.answers(needs_sponsorship=None)))
        self.assertIsNone(resolve(Q("Do you require a work permit, visa or additional right to work support?", "select", options=YN),
                                  self.a))                                                             # several things in one

    def test_work_authorisation_for_another_country_is_not_answered_from_the_profile(self):
        for label in ("Are you legally authorized to work in the United States?", "Are you authorized to work in Canada?",
                      "Will you now or in the future require sponsorship to work in the UK?"):
            self.assertIsNone(resolve(Q(label, "select", options=YN), self.a), label)
        self.assertEqual(resolve(Q("Are you legally authorized to work in India?", "select", options=YN), self.a).option, "Yes")
        # "this country" is the job's country: without one it stays for the person (it used to mean the profile country).
        self.assertIsNone(resolve(Q("Are you legally authorized to work in this country?", "select", options=YN), self.a))
        self.assertEqual(resolve(Q("Are you legally authorized to work in this country?", "select", options=YN), self.a,
                                 job_country="india").option, "Yes")

    def test_a_right_to_work_notice_is_not_the_yes_no_question(self):
        notice = "Please note you may be required to provide proof of your right to work later"
        self.assertIsNone(resolve(Q(notice, "checkbox"), self.a))
        self.assertIs(resolve(Q("Are you legally authorized to work in India?", "checkbox"), self.a).value, True)

    def test_residence_question_is_not_the_onsite_question(self):
        q = Q("This is a hybrid role, do you currently reside in Costa Rica?", "select", options=YN)
        self.assertIsNone(resolve(q, self.answers(country="", city="")))             # willing_onsite never answers it
        f = resolve(q, self.a)
        self.assertEqual((f.option, f.how), ("No", "profile: location"))              # the profile lives in India
        self.assertEqual(resolve(Q("Are you able to work in a hybrid arrangement?", "select", options=YN), self.a).option, "Yes")

    def test_accommodation_questions_are_never_answered(self):
        for label in ("Will you require a reasonable accommodation to complete the hiring process?",
                      "Do you need an accommodation for the in-person interview?"):
            self.assertIsNone(resolve(Q(label, "select", options=YN), self.a), label)

    def test_yes_no_is_never_typed_into_a_details_box(self):
        self.assertIsNone(resolve(Q("If you were referred by a current employee, please provide their full name"), self.a))
        self.assertIsNone(resolve(Q("Will you require sponsorship? If yes, please explain.", "textarea"), self.a))
        self.assertIsNone(resolve(Q("Visa sponsorship details"), self.a))
        self.assertEqual(resolve(Q("Do you require visa sponsorship?"), self.a, job_country="india").value, "No")

    def test_skill_specific_experience_in_any_wording_is_not_the_total(self):
        for label in ("How many years of experience do you have securing cloud environments?",
                      "Work Experience: Current/Previous Employer", "Years of experience managing a team"):
            self.assertIsNone(resolve(Q(label), self.a), label)
        self.assertEqual(resolve(Q("How many years of experience do you have?"), self.a).value, "4")

    def test_pay_in_another_currency_or_of_another_kind_is_left_alone(self):
        self.assertIsNone(resolve(Q("Expected annual salary (USD)"), self.a))
        self.assertIsNone(resolve(Q("Desired compensation in $"), self.a))
        self.assertIsNone(resolve(Q("Current Variable Compensation"), self.a))
        self.assertIsNone(resolve(Q("Current Fixed Compensation"), self.a))
        self.assertEqual(resolve(Q("Current Total Compensation"), self.a).value, "1800000")
        self.assertEqual(resolve(Q("Current CTC"), self.a).value, "1800000")

    def test_how_did_you_hear_never_claims_a_source_the_user_did_not_give(self):
        opts = ["Referral", "LinkedIn", "University Recruiting (Career Fair, Job Board)", "Other"]
        f = resolve(Q("How did you hear about this job?", "select", options=opts), self.answers(how_heard="Company website"))
        self.assertEqual(f.option, "Other")
        none = ["Referral", "LinkedIn", "Indeed"]
        self.assertIsNone(resolve(Q("How did you hear about this job?", "select", options=none), self.answers(how_heard="Company website")))

    def test_consent_does_not_cover_recording_background_checks_or_ai(self):
        self.assertIs(resolve(Q("I consent to the privacy policy", "checkbox"), self.a).value, True)
        for label in ("I consent to my interview being recorded", "I consent to an AI note taker joining my interviews",
                      "I consent to a background check", "I agree to biometric data processing",
                      "Interviews may use a note-taking assistant; I consent"):
            self.assertIsNone(resolve(Q(label, "checkbox"), self.a), label)

    def test_value_that_does_not_fit_the_wanted_format_or_meaning(self):
        self.assertIsNone(resolve(Q("Expected graduation date (MM/YYYY)"), self.a))
        self.assertEqual(resolve(Q("Graduation year"), self.a).value, "2020")
        self.assertIsNone(resolve(Q("Country where you first obtained citizenship"), self.a))
        self.assertIsNone(resolve(Q("Country of birth"), self.a))
        self.assertIsNone(resolve(Q("City and state"), self.a))
        self.assertIsNone(resolve(Q("Links to pages you built and tell us what you did"), self.a))
        self.assertEqual(resolve(Q("Personal website"), self.answers(website="https://example.com")).value, "https://example.com")


class MissingReasonTests(HomeTestCase):
    def test_categories(self):
        from jobwatch.apply.answers import default_answers
        a = default_answers()
        r = resolver.missing_reason
        self.assertEqual(r(Q("Why do you want to work at Acme Corp?", "textarea"), a), "essay / free text (never invented)")
        self.assertTrue(r(Q("Resume/CV", "file"), a).startswith("file upload"))
        self.assertEqual(r(Q("Gender", "select", options=["Male", "Female"]), a), "demographic question without a decline option")
        self.assertTrue(r(Q("I agree to the privacy policy", "checkbox"), a).startswith("consent box"))
        self.assertEqual(r(Q("Phone"), a), "profile answer missing: phone")
        self.assertEqual(r(Q("Years of experience with Kubernetes"), self.answers()), "skill-specific experience")
        self.assertTrue(r(Q("Video intro", "other"), a).startswith("unsupported field type"))
        self.assertEqual(r(Q("Your favourite colour?", "select", options=["Red"]), a), "unknown question")

    def test_plan_groups_missing_by_category(self):
        from jobwatch.apply.forms import parse_lever
        from tests.apply.test_adapters import LEVER_HTML
        plan = build_plan({"location": "Bengaluru, India"}, self.answers(), questions=parse_lever(LEVER_HTML))   # a job in the profile country
        cats = plan.categories()
        self.assertEqual(cats, {"profile answer missing: current_company": ["Current company"]})
        self.assertEqual(plan.captcha, "hcaptcha-invisible")


class NewSourcePlanTests(HomeTestCase):
    def test_lever_plan(self):
        from jobwatch.apply.forms import parse_lever
        from tests.apply.test_adapters import LEVER_HTML
        plan = build_plan({"location": "Bengaluru, India"}, self.answers(current_company="Example Labs"), questions=parse_lever(LEVER_HTML))
        fills = {f.label: f for f in plan.fills}
        self.assertTrue(plan.ready)
        self.assertEqual(fills["Full name"].value, "Test User")
        self.assertEqual((fills["Current location"].value, fills["Current location"].widget), ("Bengaluru", "lever-location"))
        self.assertEqual(fills["Expected CTC"].option, "20 - 25 LPA")
        self.assertEqual(fills["Notice Period"].option, "15 - 30 days")
        self.assertEqual(fills["Are you able to work from our Bengaluru office 3 days a week?"].option, "Yes")
        self.assertNotIn("Why do you want to work at Acme Corp?", fills)          # optional essay: left blank, never invented

    def test_workable_plan(self):
        from jobwatch.apply.forms import parse_workable
        plan = build_plan({"location": "Bengaluru, India"}, self.answers(github="https://example.com/gh/test"),    # "the country you
                          questions=parse_workable(load_fixture("workable_form.json")))                        # are applying" needs it
        fills = {f.label: f for f in plan.fills}
        self.assertEqual(fills["Github profile"].value, "https://example.com/gh/test")
        self.assertEqual(fills["Linkedin"].value, "https://example.com/in/test")
        self.assertEqual(fills["Notice period / availability"].option, "1 month")
        self.assertIs(fills["I have read and agree to the privacy policy"].value, True)
        self.assertIs(fills["Can you confirm that everything in this application is true and your own?"].value, True)
        self.assertEqual({q.label for q in plan.missing},
                         {"Experience", "Why Acme Corp, and where would you make the biggest difference in this role?"})

    def test_recruitee_plan(self):
        from jobwatch.apply.forms import parse_recruitee
        plan = build_plan({}, self.answers(), questions=parse_recruitee(load_fixture("recruitee_offers.json"), "4000001"))
        fills = {f.label: f for f in plan.fills}
        self.assertTrue(plan.ready)
        self.assertEqual(fills["Full name"].value, "Test User")
        self.assertIs(fills["Are you legally authorized to work in India?"].value, True)
        self.assertEqual(fills["What is your notice period?"].option, "Up to 30 days")
        self.assertEqual(fills["Where do you live?"].value, "Bengaluru")
        self.assertIs(fills["Are you willing and able to work from our Bengaluru office at least 2 days per week?"].value, True)



def H(label, kind="text", options=None, **hints):
    return Question(label=label, required=True, kind=kind, name="h", options=list(options or []), hints=hints)


class PageHintTests(HomeTestCase):
    def setUp(self):
        super().setUp()
        self.a = self.answers(current_company="Acme Corp", current_title="Software Engineer", website="https://example.com")

    def value(self, q, a=None):
        f = resolve(q, self.a if a is None else a)
        return None if f is None else (f.option if f.kind == "select" else f.value)

    def test_autocomplete_fills_an_unrecognised_label(self):
        f = resolve(H("Prénom", autocomplete="given-name"), self.a)
        self.assertEqual((f.value, f.how), ("Test", "profile: first_name (page autocomplete given-name)"))
        for label, token, want in (("Nom de famille", "family-name", "User"), ("Courriel", "email", "test@example.com"),
                                   ("Téléphone", "tel", "+911234567890"), ("Nom complet", "name", "Test User"),
                                   ("Entreprise", "organization", "Acme Corp"), ("Poste", "organization-title", "Software Engineer"),
                                   ("Ville", "address-level2", "Bengaluru"), ("Page", "url", "https://example.com")):
            with self.subTest(token=token):
                self.assertEqual(self.value(H(label, autocomplete=token)), want)
        self.assertEqual(self.value(H("Pays", "select", ["India", "Indonesia"], autocomplete="country")), "India")
        self.assertEqual(self.value(H("Pays", "select", ["India", "Indonesia"], autocomplete="country-name")), "India")

    def test_label_and_hint_disagree_means_no_answer(self):
        self.assertIsNone(resolve(H("Email", autocomplete="tel"), self.a))
        self.assertIsNone(resolve(H("Full name", autocomplete="given-name"), self.a))
        plan = build_plan({}, self.a, questions=[H("Email", autocomplete="tel")])
        self.assertEqual((plan.fills, [q.label for q in plan.missing]), ([], ["Email"]))

    def test_agreeing_hint_keeps_the_label_answer(self):
        self.assertEqual(resolve(H("Email", autocomplete="email"), self.a).how, "profile: email")
        self.assertEqual(resolve(H("LinkedIn profile", autocomplete="url"), self.a).value, "https://example.com/in/test")

    def test_a_bare_name_label_gives_way_to_a_first_or_last_name_hint(self):
        self.assertEqual(self.value(H("Name", autocomplete="given-name")), "Test")
        self.assertEqual(self.value(H("Name *", autocomplete="family-name")), "User")
        self.assertEqual(self.value(H("Name", autocomplete="name")), "Test User")

    def test_private_and_unmapped_tokens_are_ignored(self):
        for token in ("bday", "bday-year", "sex", "honorific-prefix", "cc-name", "cc-number", "transaction-amount", "one-time-code",
                      "current-password", "new-password", "username", "impp", "photo", "nickname", "off", "on", "street-address",
                      "postal-code", "address-level1", "", "given-name email"):
            with self.subTest(token=token):
                self.assertIsNone(resolve(H("Feld", autocomplete=token), self.a))
        self.assertEqual(self.value(H("Email", autocomplete="off")), "test@example.com")
        self.assertEqual(self.value(H("Email", autocomplete="username")), "test@example.com")

    def test_section_and_contact_prefixes_follow_the_spec(self):
        for token in ("section-apply given-name", "Section-A Given-Name", "section- given-name", "given-name webauthn"):
            with self.subTest(token=token):
                self.assertEqual(self.value(H("Prénom", autocomplete=token)), "Test")
        self.assertEqual(self.value(H("Téléphone", autocomplete="section-x mobile tel")), "+911234567890")
        self.assertEqual(self.value(H("Courriel", autocomplete="home email")), "test@example.com")
        for token in ("billing given-name", "shipping email", "section-x billing tel", "shipping home tel", "work email",
                      "fax tel", "home given-name", "given-name section-x", "mobile section-x tel"):
            with self.subTest(token=token):
                self.assertIsNone(resolve(H("Prénom", autocomplete=token), self.a))

    def test_national_number_and_country_code_need_a_matching_value(self):
        self.assertIsNone(resolve(H("Téléphone", autocomplete="tel-national"), self.a))
        self.assertEqual(self.value(H("Téléphone", autocomplete="tel-national"), self.answers(phone="9000000000")), "9000000000")
        self.assertIsNone(resolve(H("Pays", autocomplete="country"), self.a))

    def test_lever_automation_ids_and_conflicting_hints(self):
        self.assertEqual(self.value(H("Nom complet", automation="name-input")), "Test User")
        self.assertEqual(self.value(H("Entreprise actuelle", automation="org-input")), "Acme Corp")
        self.assertEqual(self.value(H("Courriel", autocomplete="email", automation="email-input")), "test@example.com")
        self.assertIsNone(resolve(H("Courriel", autocomplete="email", automation="phone-input"), self.a))
        self.assertIsNone(resolve(H("Courriel", automation="location-input"), self.a))
        self.assertIsNone(resolve(H("Email", automation="phone-input"), self.a))

    def test_hints_never_beat_saved_rules_eeo_or_legal_questions(self):
        a = self.answers(rules=[{"match": "prénom", "answer": "Testy"}])
        self.assertEqual(resolve(H("Prénom", autocomplete="given-name"), a).how, "saved rule")
        self.assertEqual(self.value(H("Prénom", autocomplete="tel"), a), "Testy")
        eeo = ["Male", "Female", "Decline to self-identify"]
        self.assertEqual(self.value(H("Gender", "select", eeo, autocomplete="sex")), "Decline to self-identify")
        self.assertEqual(self.value(H("Gender", "select", eeo, autocomplete="given-name")), "Decline to self-identify")
        self.assertIsNone(resolve(H("Gender", "select", ["Male", "Female"], autocomplete="given-name"), self.a))
        self.assertIsNone(resolve(H("Nationality", "select", ["India", "Indonesia"], autocomplete="country-name"), self.a))
        self.assertIsNone(resolve(H("Passport country", "select", ["India"], autocomplete="country-name"), self.a))
        self.assertIsNone(resolve(H("Expected salary", autocomplete="organization"), self.a))
        self.assertIsNone(resolve(H("Newsletter", "checkbox", autocomplete="email"), self.a))
        self.assertIsNone(resolve(H("Adresse", "textarea", autocomplete="email"), self.a))
        self.assertIsNone(resolve(H("Prénom", autocomplete="given-name"), self.answers(first_name="")))


if __name__ == "__main__":
    unittest.main()
