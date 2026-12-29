"""Wrong answers and legal ticks found by an adversarial review, each now left for the person: consent boxes only for an
allow-list of understood wordings, the background-check acknowledgement only in its short form, work authorisation only for the
job's own country, job locations with an unknown part, years in a months box, skill thresholds from the total, limits read as
thresholds, crore and bracketed lakh pay labels, and answers landing in questions about someone else."""
from __future__ import annotations

import unittest

from jobwatch.apply import pay, places
from jobwatch.apply.forms import Question
from jobwatch.apply.resolver import build_plan, resolve, resolve_scored
from tests.apply._common import HomeTestCase

YN = ["Yes", "No"]


def Q(label, kind="text", opts=None):
    return Question(label=label, required=True, kind=kind, name="q", options=list(opts if opts is not None else
                                                                                 (YN if kind == "select" else [])))


def val(fill):
    return None if fill is None else fill.option if fill.kind in ("select", "multiselect") else fill.value


CONSENT_TICKED = [
    "I have read and agree to the privacy policy", "I agree to the Privacy Policy", "I have read the privacy notice",
    "I acknowledge the Privacy Notice", "I acknowledge that I have read the Privacy Notice", "I consent to the privacy policy",
    "I have read and understood the Acme Corp Candidate Privacy Notice", "I read and understood the privacy policy",
    "I accept the Terms of Use", "I agree to the Terms and Conditions and the Privacy Policy", "I have read the data protection notice",
    "I agree to the processing of my personal data for this application",
    "I consent to the processing of my personal data for the purposes of the recruitment process",
    "I consent to Acme Corp processing my personal data in accordance with the Privacy Policy",
    "Do you agree to our privacy notice?", "Have you read the applicant privacy notice?",
    "Do you consent to us processing your personal data in accordance with our privacy notice?",
    "Please acknowledge that you have read the candidate privacy notice.",
    "I confirm I have read, understood and accept the Globex Candidate Privacy Notice and I consent to Globex processing my personal "
    "data.",
    "I confirm the information I provided is accurate", "I confirm that the information provided in this application is true and complete",
    "Can you confirm that everything in this application is true and your own?",
    "By checking this box, I acknowledge that I have read the Recruitment Privacy Notice",
    "Privacy Notice", "Applicant Privacy Policy", "Data protection notice", "GDPR consent", "Candidate Privacy Statement Acknowledgement",
    "I hereby provide my consent to Acme Corp to retain my personal data for 90 days.",
    "I understand that a background check will be performed if I receive an offer.",
    "I understand that a background check will be performed",
]
CONSENT_NEVER = [
    "I certify that I have never been convicted of a felony", "I certify that I am a U.S. citizen", "I agree to a pay of $40,000 per year",
    "I certify that the information I provided is true and complete", "I agree", "I have read and agree", "I do not agree", "Agree to all",
    "I agree to the terms", "I understand a background check will be conducted, and I release the company from all claims arising from it",
    "I acknowledge that a background check will be performed and that any offer is contingent on its results",
    "Employment is conditional on a background check. I acknowledge that my employment depends on completing this step.",
    "I authorize Acme Corp to obtain a consumer report for employment purposes",
    "I understand that a background verification will be done by a third party in accordance with the FCRA",
    "I acknowledge that this application will be stored and used to train machine learning models",
    "I agree to the privacy policy and consent to the use of automated decision-making in screening",
    "I acknowledge that the information is accurate and that I hold a valid driver's license",
    "I agree to the privacy policy and to share my data with third parties", "I consent to my data being kept for 10 years and sold",
    "I consent to Acme Corp considering me for, and contacting me about, future vacancies in the group.",
    "I consent to my interview being recorded", "I agree that interviews may be transcribed by a note-taking tool",
    "I agree to the Mutual Arbitration Agreement", "I waive my right to a jury trial", "I agree to receive SMS messages about my application",
    "I certify that I am not subject to any non-compete", "I agree to relocate to New York", "I agree to sign a non-disclosure agreement",
    "I agree to undergo a medical examination", "I represent and warrant that the information above is true",
    "I declare under penalty of perjury that my answers are true", "I confirm I am authorized to work in this country",
    "I agree to the privacy policy and confirm that I do not need sponsorship", "I consent to a credit check", "I consent to a drug test",
    "I acknowledge that my employment is at will and may be terminated", "I agree to indemnify the company",
    "I agree to the privacy policy. " + "Please read it carefully before you continue with this application. " * 4,
    "I confirm that upon accepting an offer this role will be my sole employment",
    "Do you acknowledge that providing false information will permanently disqualify you?",
    "I consent to the transfer of my data outside the EU", "I agree to an identity verification during interviews",
    "Interview Recording Consent", "consent[store]", "Learn more and manage consent", "missing: Privacy Notice", "View our privacy notice",
    "I consent to Acme Screening AI processing my personal data", "I consent to Globex Marketing processing my personal data",
    "I have read the Credit Bureau privacy notice",
]


class ConsentAllowListTests(HomeTestCase):
    def ticked(self, label, kind, answers):
        f = resolve_scored(Q(label, kind, [] if kind == "checkbox" else YN), answers)
        return f is not None and (f.value is True or f.option == "Yes")

    def test_only_understood_wordings_are_ticked(self):
        self.assertGreaterEqual(len(CONSENT_TICKED) + len(CONSENT_NEVER), 40)
        a = self.answers()
        for kind in ("checkbox", "select"):
            for label in CONSENT_TICKED:
                self.assertTrue(self.ticked(label, kind, a), (kind, label))
                self.assertFalse(self.ticked(label, kind, self.answers(consent=False)), (kind, label))
            for label in CONSENT_NEVER:
                self.assertFalse(self.ticked(label, kind, a), (kind, label))

    def test_a_never_ticked_box_is_listed_for_the_person(self):
        job = {"company": "Acme Corp", "location": "Seattle, WA"}
        for label in ("I certify that I have never been convicted of a felony", "I certify that I am a U.S. citizen",
                      "I agree to a pay of $40,000 per year"):
            plan = build_plan(job, self.answers(), [Q(label, "checkbox")])
            self.assertEqual((plan.fills, [q.label for q in plan.missing]), ([], [label]))

    def test_a_notice_with_one_option_needs_an_option_that_only_says_yes(self):
        a = self.answers()
        for label, opt in (("Privacy Policy", "I agree and consent to sharing my data with third parties for marketing"),
                           ("GDPR consent", "I consent to my data being kept for 10 years and sold"),
                           ("Privacy notice", "Accept and allow transfer of my data outside the EU"),
                           ("Recruiting Privacy Policy Notice", "I have read and agree to the arbitration agreement.")):
            for kind in ("select", "multiselect"):
                self.assertIsNone(resolve_scored(Q(label, kind, [opt]), a), (label, opt))
        for label, opt in (("Recruiting Privacy Policy Notice", "I have read and agree to the terms above."),
                           ("Privacy Notice", "Acknowledge/ Confirm"), ("Candidate Privacy Statement Acknowledgement", "Acknowledge"),
                           ("I read and understood the privacy policy", "Yes")):
            self.assertEqual(val(resolve(Q(label, "select", [opt]), a)), opt, label)

    def test_a_long_notice_before_the_consent_is_not_counted(self):
        label = ("We value your privacy. The personal data that you provide for your application will be processed in accordance "
                 "with our Job Applicant Privacy Policy and retained for 90 days. I hereby provide my consent to Acme Corp to retain "
                 "my personal data for 90 days.")
        self.assertIs(val(resolve(Q(label, "checkbox"), self.answers())), True)
        self.assertIsNone(resolve(Q(label.replace("90 days.", "90 days and share it with our partners."), "checkbox"), self.answers()))

    def test_the_chosen_option_must_only_say_yes(self):
        a = self.answers()
        self.assertEqual(val(resolve(Q("I agree to the privacy policy", "select", ["I agree", "I do not agree"]), a)), "I agree")
        for opts in (["Yes, and you may share my data with third parties", "No"], ["Yes, keep me posted about future roles", "No"]):
            self.assertIsNone(resolve_scored(Q("I agree to the privacy policy", "select", opts), a), opts)


class BackgroundCheckTests(HomeTestCase):
    def test_only_the_short_acknowledgement(self):
        a = self.answers()
        for label in ("I understand that a background check will be performed",
                      "I understand that a background check will be performed if I receive an offer.",
                      "I acknowledge that a background check may be conducted"):
            self.assertIs(val(resolve(Q(label, "checkbox"), a)), True, label)
        for label in ("I understand a background check will be conducted, and I release the company from all claims arising from it",
                      "I acknowledge that a background check will be performed and that any offer is contingent on its results",
                      "I understand that a background check will be performed and I waive any claims",
                      "I understand that a background check will be performed by a consumer reporting agency",
                      "I understand that a background check will be performed and I authorize Acme Corp to obtain it",
                      "I understand that a background check will be performed; Acme Corp has no liability for its results",
                      "I understand that if I receive an offer from Acme Consumer Reporting a background check will be performed"):
            for kind in ("checkbox", "bool", "select"):
                self.assertIsNone(resolve(Q(label, kind), a), (kind, label))


class WorkAuthorisationCountryTests(HomeTestCase):
    def a(self, **over):
        return self.answers(**dict(dict(work_status="India: citizen", work_authorised_in="India"), **over))

    def plan(self, label, location):
        return build_plan({"company": "Acme Corp", "location": location}, self.a(), [Q(label, "select")])

    def test_this_country_without_a_job_country_stays_for_the_person(self):
        for label in ("Are you legally authorized to work in this country?",
                      "Do you require sponsorship to work in the country you are applying to?",
                      "Are you authorized to work in the country you're applying for?"):
            for loc in ("Remote", "New York; Bengaluru", ""):
                p = self.plan(label, loc)
                self.assertEqual((p.fills, [q.label for q in p.missing]), ([], [label]), (label, loc))
            self.assertIsNone(resolve_scored(Q(label, "select"), self.a()), label)
        self.assertEqual(val(self.plan("Are you legally authorized to work in this country?", "Bengaluru, India").fills[0]), "Yes")
        self.assertEqual(val(self.plan("Do you require sponsorship to work in the country you are applying to?",
                                       "Pune, Maharashtra").fills[0]), "No")

    def test_a_question_naming_no_country_is_not_answered_for_a_job_elsewhere(self):
        for label in ("Are you authorized to work without restriction?", "Are you legally authorized to work?",
                      "Do you require visa sponsorship?"):
            self.assertIsNone(resolve_scored(Q(label, "select"), self.a(), job_country="us"), label)
            self.assertEqual(self.plan(label, "Seattle, WA").missing[0].label, label)
            self.assertIsNotNone(resolve_scored(Q(label, "select"), self.a(), job_country="india"), label)
        self.assertEqual(val(resolve(Q("Are you authorized to work without restriction?", "select"), self.a(), job_country="india")),
                         "Yes")
        self.assertEqual(val(resolve(Q("Are you authorized to work in India without restriction?", "select"), self.a(),
                                     job_country="us")), "Yes")       # the question names the country itself


class UnknownJobCountryTests(HomeTestCase):
    """A work-authorisation question naming no country is about the job's country: answered only when that is known and is
    the profile country. A question naming a declared country is answered wherever the job is."""
    NO_COUNTRY = (("Are you legally authorized to work?", YN, "Yes"), ("Do you require visa sponsorship?", YN, "No"),
                  ("Are you authorized to work without restriction?", YN, "Yes"),
                  ("Will you now or in the future require sponsorship?", ["I will require sponsorship", "I will not require sponsorship"],
                   "I will not require sponsorship"),
                  ("What is your work authorization status?", ["Citizen", "Permanent resident", "Work visa"], "Citizen"))

    def a(self, **over):
        return self.answers(**dict(dict(work_status="India: citizen\nCanada: permanent resident", work_authorised_in="India"), **over))

    def test_a_question_naming_no_country(self):
        for label, opts, want in self.NO_COUNTRY:
            for job_country, expected in (("", None), ("india", want), ("us", None), ("canada", None)):
                with self.subTest(label=label, job_country=job_country):
                    self.assertEqual(val(resolve(Q(label, "select", opts), self.a(), job_country=job_country)), expected)
            for location, expected in (("Remote", None), ("Remote (anywhere)", None), ("", None), ("Bengaluru, India", want),
                                       ("Seattle, WA", None)):
                with self.subTest(label=label, location=location):
                    plan = build_plan({"company": "Acme Corp", "location": location}, self.a(), [Q(label, "select", opts)])
                    self.assertEqual(val(plan.fills[0]) if plan.fills else None, expected)
                    self.assertEqual(len(plan.missing), 0 if expected else 1)

    def test_a_question_naming_a_declared_country(self):
        for label, want in (("Are you legally authorized to work in India?", "Yes"), ("Do you require sponsorship to work in India?", "No"),
                            ("Are you authorized to work in Canada?", "Yes"), ("Will you require sponsorship to work in Canada?", "No")):
            for job_country in ("", "india", "us", "canada"):
                with self.subTest(label=label, job_country=job_country):
                    self.assertEqual(val(resolve(Q(label, "select"), self.a(), job_country=job_country)), want)

    def test_the_persons_saved_rule_still_wins(self):
        a = self.a(rules=[{"match": "require visa sponsorship", "answer": "No"}])
        self.assertEqual(val(resolve(Q("Do you require visa sponsorship?", "select"), a)), "No")
        self.assertEqual(val(resolve(Q("Do you require visa sponsorship?", "select"), a, job_country="us")), "No")


class JobLocationCountryTests(unittest.TestCase):
    def test_an_unknown_part_or_two_countries_give_none(self):
        for loc in ("Hyderabad, Sindh", "Victoria, Seychelles", "Ontario, CA", "Gurgaon, Haryana, Unknownland", "Seattle, XY",
                    "Hyderabad, Sindh, Pakistan", "Kingston, Jamaica", "Pune, Nashik, Maharashtra"):
            self.assertIsNone(places.country_of(loc), loc)

    def test_known_parts_still_give_the_country(self):
        for loc, want in (("Bengaluru, Karnataka, IND", "india"), ("Bengaluru, Bengaluru Urban, Karnataka, IND", "india"),
                          ("Bengaluru, Karnataka, India", "india"), ("Chennai, Tamil Nadu, Remote", "india"),
                          ("Pune, Maharashtra (Hybrid)", "india"), ("Seattle, WA", "us"), ("San Francisco, CA", "us"),
                          ("Austin, TX, USA", "us"), ("Toronto, ON", "canada"), ("Remote, India", "india"), ("NYC", "us")):
            self.assertEqual(places.country_of(loc), want, loc)


class MonthsBoxTests(HomeTestCase):
    def test_years_become_months_only_when_the_box_asks_for_months_alone(self):
        a = self.answers(yoe=6, skill_years="Python: 4")
        self.assertEqual(val(resolve(Q("How many months of experience do you have with Python?"), a)), "48")
        self.assertIsNone(resolve(Q("Total or overall experience in IT (in months)"), a))
        self.assertEqual(val(resolve(Q("Total experience (months)"), a)), "72")
        self.assertEqual(val(resolve(Q("Total years of experience"), a)), "6")
        self.assertEqual(val(resolve(Q("How many years of experience do you have with Python?"), a)), "4")
        for label in ("Total experience (years and months)", "Total experience in weeks",
                      "How many years of experience do you have with Python? (in months)"):
            self.assertIsNone(resolve(Q(label), a), label)
        self.assertIsNone(resolve(Q("Total experience (months)", "select", ["0-12", "12-36", "36+"]), a))
        self.assertIsNone(resolve(Q("How many months of experience with Python?", "select", ["0-12", "12-36", "36+"]), a))
        self.assertIsNone(resolve(Q("Total experience (months)"), self.answers(yoe=4.3)))      # not whole months


class ThresholdTests(HomeTestCase):
    def test_a_skill_threshold_is_never_answered_from_the_total(self):
        a = self.answers(yoe=8, skill_years="Python: 4")
        for label in ("Do you have 5+ years of experience with Kubernetes?", "Do you have 5+ years of Kubernetes experience?",
                      "Do you have 5+ years of experience with Python and Django?",
                      "Do you have 3+ years of experience in a Series C startup?", "Do you have 3+ years as a team lead?",
                      "How many years have you used Python professionally vs. Java?"):
            self.assertIsNone(resolve(Q(label, "select" if label.startswith("Do") else "text"), a), label)
        plan = build_plan({}, self.answers(yoe=8, skill_years="Python: 4", resume_path=""),
                          [Q("Do you have 5+ years of experience with Kubernetes?", "select")])
        self.assertEqual((plan.fills, plan.why[plan.missing[0].label]), ([], "skill-specific experience"))

    def test_a_threshold_about_the_total_still_uses_the_total(self):
        a = self.answers(yoe=8)
        self.assertEqual(val(resolve(Q("Do you have 5+ years of professional experience?", "select"), a)), "Yes")
        self.assertEqual(val(resolve(Q("Do you have at least 10 years of total work experience?", "select"), a)), "No")
        self.assertIs(val(resolve(Q("Do you have more than 3 years of software engineering experience?", "bool"), a)), True)

    def test_limits_and_negations_stay_for_the_person(self):
        a = self.answers(yoe=8, skill_years="Python: 4")
        for limit in ("no more than 5", "not more than 10", "at most 5", "up to 5", "less than 2", "fewer than 5", "under 3",
                      "a maximum of 5"):
            for label in (f"Do you have {limit} years of experience?", f"Do you have {limit} years of experience with Python?"):
                for kind in ("select", "bool", "text"):
                    self.assertIsNone(resolve(Q(label, kind), a), (kind, label))
        for label in ("Have you used Python in the last 5+ years?", "Do you not have 5+ years of experience?",
                      "Do you have at least 3 years of experience with Python in the last 5 years?",
                      "Don't you have 3+ years of experience?"):
            self.assertIsNone(resolve(Q(label, "select"), a), label)


class PayScaleTests(HomeTestCase):
    def test_crore_and_bracketed_lakh_labels(self):
        a = self.answers(country="India", expected_ctc="2400000", current_ctc="1800000")
        for label, want in (("Expected CTC in Crores", "0.24"), ("Expected CTC (in Cr)", "0.24"), ("Expected CTC (INR crore)", "0.24"),
                            ("Expected CTC (in crores)", "0.24"), ("Expected CTC [Lakhs]", "24"), ("Expected CTC - Lakhs", "24"),
                            ("Expected CTC (\u20b9 in Lakhs)", "24"), ("Current CTC (in lakhs)", "18"), ("Expected CTC", "2400000")):
            self.assertEqual(val(resolve(Q(label), a)), want, label)
        for label in ("Expected CTC (in lakhs or crores)", "Expected CTC (lakhs or thousands)"):
            self.assertIsNone(resolve(Q(label), a), label)
        self.assertIsNone(resolve(Q("Expected CTC (in crores)"), self.answers(country="India", expected_ctc="2450000")))   # 0.245
        self.assertEqual(pay.label_scale("CTC (in crores)"), 1e7)
        self.assertEqual(pay.label_scale("CTC (lakhs or crores)"), 0.0)
        self.assertIsNone(pay.in_label_scale("Salary (in crores)", 24000000, "USD"))


class SomeoneElsesAnswerTests(HomeTestCase):
    def test_answers_stay_out_of_questions_about_someone_else(self):
        a = self.answers(current_company="Globex", notice_days=60, phone="+1 555 0100", email="test@example.com")
        for label in ("Can we contact your current employer?", "Is your current employer aware of your application?",
                      "Current organization's total headcount", "Name of your current company's manager",
                      "Most recent employer phone number", "Most recent employer contact email", "Reference phone number",
                      "Do you currently work at a company that is a competitor of ours? Name your current company",
                      "If serving notice, last working day"):
            self.assertIsNone(resolve(Q(label), a), label)
        # a notice period asked in months or weeks gets the owner's days as a whole number only, never rounded
        self.assertEqual(val(resolve(Q("Notice period (in months)"), a)), "2")
        self.assertIsNone(resolve(Q("Notice period (weeks)"), a))                                  # 60 days: not whole weeks
        self.assertEqual(val(resolve(Q("Notice period (weeks)"), self.answers(notice_days=56))), "8")
        self.assertIsNone(resolve(Q("Notice period (in months)"), self.answers(notice_days=45)))   # not whole months
        self.assertIsNone(resolve(Q("Expected take-home salary (in lakhs)"), self.answers(country="India")))
        self.assertIsNone(resolve(Q("Expected in-hand salary"), self.answers(country="India")))
        self.assertEqual(val(resolve(Q("Current company"), a)), "Globex")
        self.assertEqual(val(resolve(Q("Phone"), a)), "+1 555 0100")
        self.assertEqual(val(resolve(Q("Email"), a)), "test@example.com")
        self.assertEqual(val(resolve(Q("Notice period"), a)), "60 days")
        self.assertEqual(val(resolve(Q("Possible start date / Notice period"), a)), "60 days")
        self.assertEqual(val(resolve(Q("Notice period", "select", ["1 month", "2 months", "3 months"]), a)), "2 months")


if __name__ == "__main__":
    unittest.main()
