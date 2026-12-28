"""Coverage rules found by the live coverage audit (scripts/coverage_audit.py), rewritten with invented names: web-address fields,
"the country where this job is located", notice / experience / pay wordings, declared years per skill, and consent
acknowledgements. Each rule answers only from the person's declared facts; every near miss stays for the person."""
from __future__ import annotations

import importlib.util
import json
import os
import socket
import unittest
from pathlib import Path
from unittest import mock

from jobwatch.apply import forms, options, pay, places, resume_infer
from jobwatch.apply.forms import Question
from jobwatch.apply.resolver import NEVER_TICK_RE, build_plan, resolve
from tests.apply._common import HomeTestCase

YN = ["Yes", "No"]
ROOT = Path(__file__).resolve().parents[2]


def Q(label, kind="text", opts=None, ftype="", required=True):
    return Question(label=label, required=required, kind=kind, name="q", options=list(opts or (YN if kind == "select" else [])),
                    ftype=ftype)


def val(fill):
    return None if fill is None else fill.option if fill.kind in ("select", "multiselect") else fill.value


def job(location=""):
    return {"source": "greenhouse", "token": "acme", "job_id": "1", "company": "Acme Corp", "location": location}


class Base(HomeTestCase):
    def a(self, **over):
        return self.answers(**dict(dict(work_status="India: citizen", work_authorised_in="India", preferred_work_mode=["hybrid"],
                                        current_company="Acme Corp", current_title="Software Engineer"), **over))

    def plan_one(self, q, location="", answers=None):
        plan = build_plan(job(location), answers or self.a(), [q])
        return (plan.fills[0] if plan.fills else None), plan


# ---------------------------------------------------------------------------------------------------------- 1. web addresses
class UrlFieldTests(Base):
    def test_ashby_url_fields_are_text(self):
        d = {"data": {"jobPosting": {"applicationForm": {"sections": [{"fieldEntries": [
            {"isRequired": True, "field": {"title": "LinkedIn Profile", "type": "Url", "path": "_systemfield_linkedin"}},
            {"isRequired": False, "field": {"title": "Something new", "type": "Hologram", "path": "x"}}]}]}}}}
        qs = forms.parse_ashby(d)
        self.assertEqual((qs[0].kind, qs[0].ftype), ("text", "Url"))
        self.assertEqual(qs[1].kind, "other")

    def test_link_labels_take_the_persons_own_addresses(self):
        a = self.a(github="https://example.com/testuser", website="example.com/test")
        self.assertEqual(val(resolve(Q("LinkedIn Profile", ftype="Url"), a)), "https://example.com/in/test")
        self.assertEqual(val(resolve(Q("GitHub", ftype="Url"), a)), "https://example.com/testuser")
        self.assertEqual(val(resolve(Q("Portfolio", ftype="Url"), a)), "https://example.com/test")
        self.assertEqual(val(resolve(Q("Personal website", ftype="url"), a)), "https://example.com/test")

    def test_any_other_web_address_stays_for_the_person(self):
        a = self.a(github="https://example.com/testuser", website="https://example.com/test")
        for label in ("Link to a project you built", "Company website", "Website of your current employer", "Twitter",
                      "Link to a writing sample", "Referral link", "Email"):
            self.assertIsNone(resolve(Q(label, ftype="Url"), a), label)
        self.assertIsNone(resolve(Q("LinkedIn", ftype="Url"), self.a(linkedin="")))
        f, plan = self.plan_one(Q("Your best demo", ftype="Url"))
        self.assertIsNone(f)
        self.assertEqual(len(plan.missing), 1)


# ------------------------------------------------------------------------------------------------- 2. work authorisation
class JobCountryTests(Base):
    def test_country_of_a_job_location(self):
        for loc, want in (("Bengaluru, Karnataka, India", "india"), ("Remote - India", "india"), ("Hyderabad, India | Hybrid", "india"),
                          ("Pune; Mumbai", "india"), ("India (Hybrid)", "india"), ("Seattle, WA", "us"),
                          ("Bangalore; EU Remote", None), ("Remote", None), ("APAC - India", None), ("London, UK / Bengaluru", None),
                          ("Bengaluru or Remote (US)", None), ("EMEA", None), ("Remote (Europe)", None), ("", None), ("Springfield", None), ("x" * 400, None)):
            self.assertEqual(places.country_of(loc), want, loc)

    def test_the_job_country_answers_the_job_wordings(self):
        cases = [("Are you lawfully authorized to work in the country where this job is located?", "Yes"),
                 ("Are you legally authorized to work in the country this job is located in?", "Yes"),
                 ("Are you eligible to work in the country in which this role is located?", "Yes"),
                 ("Are you legally authorized to work in the country in which you are applying?", "Yes"),
                 ("Are you legally authorized to work in the country which you are applying?", "Yes"),
                 ("Do you now or will you in the future need sponsorship for employment visa status in the country in which you "
                  "are applying?", "No"),
                 ("Will you now or at any point in the future require sponsorship to maintain lawful employment in the country where "
                  "this job is located?", "No")]
        for label, want in cases:
            f, _ = self.plan_one(Q(label, "select"), "Bengaluru, Karnataka, India")
            self.assertEqual(val(f), want, label)
            self.assertEqual(f.label, label)
            self.assertIn("the job is in India", f.how)
        f, _ = self.plan_one(Q("Are you eligible to work in the country where you are applying?", "bool"), "Remote - India")
        self.assertIs(val(f), True)

    def test_an_unknown_or_foreign_job_country_leaves_it_for_the_person(self):
        label = "Are you legally authorized to work in the country where this role is located?"
        for loc in ("", "Remote", "Bangalore; EU Remote", "Seattle, WA"):
            f, plan = self.plan_one(Q(label, "select"), loc)
            self.assertIsNone(f, loc)
            self.assertEqual(len(plan.missing), 1)
        f, _ = self.plan_one(Q("Are you legally authorised to work in the country you are applying for?", "select"), "Seattle, WA")
        self.assertIsNone(f)
        self.assertIsNone(resolve(Q(label, "select"), self.a()))

    def test_option_wordings_outside_the_vocabulary_stay_for_the_person(self):
        label = "Are you legally authorized to work in the country where this job is located?"
        for opts in (["Yes, temporarily", "No"], ["Yes, I am a citizen", "No"], ["Yes, in Bengaluru", "No"]):
            f, _ = self.plan_one(Q(label, "select", opts), "India")
            self.assertIsNone(f, opts)

    def test_without_restriction_needs_a_declared_citizen_or_no_right(self):
        label = "Are you legally authorized to work in India without restriction?"
        self.assertEqual(val(resolve(Q(label, "select"), self.a())), "Yes")
        self.assertEqual(val(resolve(Q(label, "select"), self.a(work_status="India: no right to work yet", work_authorised_in="",
                                                                authorized_to_work=False, needs_sponsorship=True))), "No")
        for status in ("India: permanent resident", "India: work visa", "India: student visa with work rights", ""):
            self.assertIsNone(resolve(Q(label, "select"), self.a(work_status=status)), status)
        self.assertIsNone(resolve(Q(label, "select"), self.a(authorized_to_work=False)))
        self.assertIsNone(resolve(Q(label, "select", ["I am authorized to work in India", "I am not authorized to work in India"]),
                                  self.a()))
        self.assertIsNone(resolve(Q(label), self.a()))
        for other in ("Are you authorized to work in India without restrictions or sponsorship?",
                      "Are you authorized to work in India without any restrictions on your employment?",
                      "Are you not authorized to work in India without restriction?"):
            self.assertIsNone(resolve(Q(other, "select"), self.a()), other)

    def test_sponsorship_wordings(self):
        label = "Will you now or in the future require sponsorship for employment (e.g., work visa, visa transfer) in India?"
        self.assertEqual(val(resolve(Q(label, "select"), self.a())), "No")
        self.assertIsNone(resolve(Q("Will you now or in the future require sponsorship (i.e. visa application, transfer, etc.) in "
                                    "India?", "select"), self.a()))


# -------------------------------------------------------------------------------------------- 3. numbers, notice, experience
class NumberOptionTests(unittest.TestCase):
    def test_nested_and_touching_ranges(self):
        join = ["Immediately", "Within 1 month", "Within 2 months", "More than 2 months"]
        self.assertEqual(options.pick_number(30, join, "days")[0], "Within 1 month")
        self.assertEqual(options.pick_number(0, join, "days")[0], "Immediately")
        self.assertEqual(options.pick_number(45, join, "days")[0], "Within 2 months")
        self.assertEqual(options.pick_number(90, join, "days")[0], "More than 2 months")
        self.assertEqual(options.pick_number(9, ["5+", "8+", "10+", "15+"])[0], "8+")
        self.assertIsNone(options.pick_number(4, ["5+", "8+", "10+", "15+"])[0])
        self.assertIsNone(options.pick_number(30, ["0-30 Days", "30-60 Days", "60-90 days"], "days")[0])
        self.assertIsNone(options.pick_number(30, ["Under 30 days", "31 - 59 days", "60 - 89 days", "90+ days"], "days")[0])
        self.assertIsNone(options.pick_number(30, ["Within 30 days", "Up to 30 days"], "days")[0])
        self.assertIsNone(options.pick_number(5, ["0-5 years", "5+ years"], "years")[0])

    def test_number_words(self):
        words = ["Less than one year", "One year", "Two years", "Three plus years"]
        self.assertEqual(options.pick_number(4, words, "years")[0], "Three plus years")
        self.assertEqual(options.pick_number(1, words, "years")[0], "One year")
        self.assertEqual(options.number_range("One to two years", "years"), (1.0, 2.0, True, True))
        self.assertIsNone(options.number_range("One of our offices", "years"))


class NoticeAndExperienceTests(Base):
    def test_notice_period_wordings(self):
        days = [str(n) for n in range(0, 91)]
        self.assertEqual(val(resolve(Q("Current Company Notice Period (number of days)", "select", days), self.a())), "30")
        self.assertEqual(val(resolve(Q("Possible start date / Notice period"), self.a())), "30 days")
        self.assertEqual(val(resolve(Q("What is your notice period / earliest joining date?"), self.a())), "30 days")
        self.assertEqual(val(resolve(Q("When can you join?", "select", ["Immediately", "Within 1 month", "Within 2 months",
                                                                        "More than 2 months"]), self.a())), "Within 1 month")
        self.assertIsNone(resolve(Q("What is your Notice Period", "select", ["0-30 Days", "30-60 Days", "60-90 days"]), self.a()))
        self.assertIsNone(resolve(Q("Possible start date / Notice period"), self.a(notice_days="")))

    def test_total_experience_wordings(self):
        ranges = ["0-5 yrs", "5-8 yrs", "9- 12 yrs", "13-20 yrs", "20+ yrs"]
        self.assertEqual(val(resolve(Q("Overall Exp", "select", ranges), self.a())), "0-5 yrs")
        self.assertIsNone(resolve(Q("Overall Exp", "select", ranges), self.a(yoe=5)))
        self.assertEqual(val(resolve(Q("What's the Total or Overall Experience in IT? (in Yrs)"), self.a())), "4")
        self.assertIsNone(resolve(Q("How many years of experience in IT security do you have?"), self.a()))
        self.assertIsNone(resolve(Q("How many total years of professional Data & Analytics experience do you have?", "select",
                                    ["Less than one year", "One year", "Two years", "Three plus years"]), self.a()))
        self.assertIsNone(resolve(Q("How many years of Java experience do you have?"), self.a()))
        self.assertEqual(val(resolve(Q("How many years of hands-on software engineering experience do you have?"), self.a())), "4")

    def test_employer_and_name_wordings(self):
        for label in ("Current/Previous Company: Please add previous company if you are currently unemployed", "Current Organization:",
                      "Please list your most recent Employer here.", "Current company"):
            self.assertEqual(val(resolve(Q(label), self.a())), "Acme Corp", label)
        for label in ("Reason for leaving your current company", "How long have you been at your most recent employer?",
                      "Current company CTC", "Current company location", "Why do you want to leave your current employer?"):
            self.assertNotEqual(val(resolve(Q(label), self.a())), "Acme Corp", label)
        for label in ("Full Legal Name", "Please enter your full name"):
            self.assertEqual(val(resolve(Q(label), self.a())), "Test User", label)

    def test_plain_office_willingness(self):
        self.assertEqual(val(resolve(Q("Are you comfortable working from office premises?", "select"), self.a())), "Yes")
        self.assertIsNone(resolve(Q("Are you open to WFO 5 days/week?"), self.a()))
        self.assertEqual(val(resolve(Q("Are you open to WFO 5 days/week?"), self.a(preferred_work_mode=["onsite"]))), "Yes")
        self.assertEqual(val(resolve(Q("Are you comfortable working from office premises?", "select"),
                                     self.a(willing_onsite=False, preferred_work_mode=[]))), "No")


class PayWordingTests(Base):
    def test_lakhs_and_lpa(self):
        a = self.a()
        self.assertEqual(val(resolve(Q("What is your current CTC (in lakhs)"), a)), "18")
        self.assertEqual(val(resolve(Q("What is your expected CTC (in lakhs)"), a)), "24")
        self.assertEqual(val(resolve(Q("Current annual salary (INR lakhs per annum)."), a)), "18")
        nums = [str(n) for n in range(1, 71)]
        self.assertEqual(val(resolve(Q("What is your current salary in LPA?", "select", nums), a)), "18")
        self.assertIsNone(resolve(Q("What is your current salary in LPA?", "select", nums), self.a(current_ctc="1850000")))
        self.assertIsNone(resolve(Q("What is the total CTC (INR or LPA) you are seeking?"), a))
        self.assertIsNone(resolve(Q("What is your current CTC (in lakhs)"), self.a(current_ctc="1834567")))
        self.assertIsNone(resolve(Q("What is your expected monthly CTC?"), a))

    def test_seeking_is_the_expected_pay(self):
        f = resolve(Q("What total CTC are you seeking for this role?"), self.a())
        self.assertEqual(val(f), "2400000")

    def test_fixed_part_only_from_the_declared_fixed_amount(self):
        for label in ("What is your current CTC (Fixed Component)?", "Current Comp (fixed)", "Current Base / Fixed Salary",
                      "What is your Current Fixed CTC?", "Current Base Compensation"):
            self.assertIsNone(resolve(Q(label), self.a()), label)
            self.assertEqual(val(resolve(Q(label), self.a(current_fixed_ctc="1500000"))), "1500000", label)
        for label in ("Current Variable Compensation", "What is your current CTC? (Split it in Fixed + variable + stocks)",
                      "Current bonus"):
            self.assertIsNone(resolve(Q(label), self.a(current_fixed_ctc="1500000")), label)
        self.assertEqual(val(resolve(Q("Current fixed salary (in lakhs)"), self.a(current_fixed_ctc="1500000"))), "15")

    def test_a_multiselect_of_bands_gets_the_one_band(self):
        bands = ["1-13 Lacs per year", "14-17 Lacs per year", "18 - 25 Lacs per year", "26-32 Lacs per year", "33-42 Lacs per year",
                 "42+ Lacs per year"]
        f = resolve(Q("What are your salary expectations for this role (lac(s)/year)?", "multiselect", bands), self.a())
        self.assertEqual(f.options, ["18 - 25 Lacs per year"])
        self.assertIsNone(resolve(Q("Expected salary", "multiselect", ["Negotiable", "Fixed"]), self.a()))

    def test_in_label_scale(self):
        self.assertEqual(pay.in_label_scale("CTC (in lakhs)", 1850000, "INR"), "18.5")
        self.assertIsNone(pay.in_label_scale("CTC (in lakhs)", 1850000, "USD"))
        self.assertEqual(pay.in_label_scale("Salary (in thousands)", 120000, "USD"), "120")
        self.assertIsNone(pay.in_label_scale("Salary", 120000, "USD"))


# ---------------------------------------------------------------------------------------------------------- 4. skill years
class SkillYearsTests(Base):
    def test_parse(self):
        good, bad = resume_infer.parse_skill_years("Python: 4; AWS: 3 years\nk8s: 1.5\nCobol: 2\nRuby on Rails: 0")
        self.assertEqual(good, {"python": 4.0, "aws": 3.0, "kubernetes": 1.5, "cobol": 2.0, "rails": 0.0})
        self.assertEqual(bad, [])
        good, bad = resume_infer.parse_skill_years("Python 4; Java: lots; Go: 61; : 3; 4: 4; Rust: 2: 3; SQL: 2; sql: 5")
        self.assertEqual(good, {"sql": 2.0})
        self.assertEqual(bad, ["Python 4", "Java: lots", "Go: 61", ": 3", "4: 4", "Rust: 2: 3", "sql: 5"])
        self.assertEqual(resume_infer.parse_skill_years(None), ({}, []))

    def test_declared_years_answer_one_named_skill(self):
        a = self.a(skill_years="Python: 3; Kubernetes: 2; Cobol: 2; Cucumber: 0", yoe=8)
        self.assertEqual(val(resolve(Q("How many years of experience do you have with Python?"), a)), "3")
        self.assertEqual(val(resolve(Q("Total Years of experience in Python"), a)), "3")
        self.assertEqual(val(resolve(Q("How many years have you worked with Cobol?"), a)), "2")
        self.assertEqual(val(resolve(Q("How many years of Python experience?", "select", ["0-2 years", "3-5 years", "6+ years"]), a)),
                         "3-5 years")
        self.assertEqual(val(resolve(Q("Do you have 5+ years of experience with Kubernetes?", "select"), a)), "No")
        self.assertEqual(val(resolve(Q("How many years of experience with Cucumber?"), a)), "0")

    def test_undeclared_or_several_skills_are_never_guessed(self):
        a = self.a(skill_years="Python: 3; Java: 4")
        for label in ("How many years of experience do you have with Rust?", "How many years of experience in Java with Selenium?",
                      "How many years of relevant experience in Backend - NodeJS or Python?",
                      "Describe your years of experience with Python", "What is your experience in Python?"):
            self.assertIsNone(resolve(Q(label), a), label)
        self.assertIsNone(resolve(Q("How many years of experience do you have with Rust?"), self.a()))
        f, plan = self.plan_one(Q("How many years of experience do you have with Rust?"), answers=a)
        self.assertIsNone(f)
        self.assertEqual(plan.why[plan.missing[0].label], "skill-specific experience")


# --------------------------------------------------------------------------------------------------------------- 5. consent
class ConsentTests(Base):
    def test_privacy_notice_with_one_acknowledgement(self):
        q = Q("Recruiting Privacy Policy Notice", "multiselect", ["I have read and agree to the terms above."])
        self.assertEqual(resolve(q, self.a()).options, ["I have read and agree to the terms above."])
        self.assertIsNone(resolve(q, self.a(consent=False)))
        self.assertIsNone(resolve(Q("Privacy notice and your rights", "multiselect", ["I have read and agree to the above."]),
                                  self.a()))
        self.assertIsNone(resolve(Q("Recruiting privacy notice", "multiselect", ["I have read the notice",
                                                                                 "I have read and agree to the terms above."]), self.a()))
        self.assertEqual(val(resolve(Q("Applicant privacy notice", "select", ["I agree", "I do not agree"]), self.a())), "I agree")
        self.assertIs(val(resolve(Q("I agree to the privacy policy", "checkbox"), self.a())), True)

    def test_background_check_acknowledgement(self):
        # A condition of the offer is not a plain acknowledgement: this one used to be ticked and now stays for the person.
        label = ("Employment is conditional on a background check, which includes verification of identity. I acknowledge that "
                 "if I move forward to an offer, my employment depends on completing this step.")
        self.assertIsNone(resolve(Q(label, "bool"), self.a()))
        short = "I understand that a background check will be performed if I receive an offer."
        self.assertEqual(val(resolve(Q(short, "select"), self.a())), "Yes")
        self.assertIs(val(resolve(Q(short, "bool"), self.a())), True)
        self.assertIsNone(resolve(Q(short, "bool"), self.a(consent=False)))
        for other in ("I authorize Acme Corp to run a background check.", "I consent to a background check.",
                      "I understand and authorize that a background check will be performed.",
                      "I acknowledge and agree to a background check.",
                      "I understand that a background check and a drug screen will be performed.",
                      "A background check will be performed. Do you agree?"):
            self.assertIsNone(resolve(Q(other, "bool"), self.a()), other)

    def test_never_tick_list(self):
        for label in ("Interview recording consent", "I consent to the use of an AI note-taker during interviews",
                      "I agree that interviews may be transcribed", "I agree to the arbitration agreement",
                      "I agree to waive my right to a jury trial", "I certify under penalty of perjury that my answers are true",
                      "I represent and warrant that this information is accurate"):
            self.assertTrue(NEVER_TICK_RE.search(label.lower()), label)
            for kind, opts in (("checkbox", []), ("bool", []), ("select", ["Yes, I consent", "No"])):
                self.assertIsNone(resolve(Q(label, kind, opts), self.a()), (label, kind))


# ------------------------------------------------------------------------------------------------------------ audit script
class CoverageAuditScriptTests(HomeTestCase):
    def test_saved_forms_are_planned_without_the_network(self):
        spec = importlib.util.spec_from_file_location("coverage_audit", ROOT / "scripts" / "coverage_audit.py")
        audit = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(audit)
        saved = [{"job": {"source": "ashby", "token": "acme", "job_id": "1", "company": "Acme Corp", "location": "Bengaluru, India",
                          "url": "", "apply_url": "", "title": "Software Engineer", "salary": ""}, "meta": {},
                  "questions": [Question("LinkedIn", True, "other", "a", ftype="Url").asdict(),
                                Question("Why Acme?", True, "textarea", "b", ftype="LongText").asdict()]},
                 {"job": {"source": "lever", "token": "x", "job_id": "2"}, "error": "PostingGone: gone"}]
        src = self.home / "forms.json"
        src.write_text(json.dumps(saved), encoding="utf-8")
        out = self.home / "out.json"

        def no_net(*_a, **_k):
            raise AssertionError("network access attempted")
        with mock.patch.object(socket, "create_connection", no_net), mock.patch.object(socket.socket, "connect", no_net), \
                mock.patch("sys.stdout"), mock.patch.dict(os.environ):
            self.assertEqual(audit.main(["--from-forms", str(src), "--home", str(self.home / "audit"), "--out", str(out)]), 0)
        res = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual([m["label"] for m in res[0]["missing"]], ["Why Acme?"])
        self.assertEqual(res[0]["fills"][0]["value"], "https://example.com/in/test-user")
        self.assertIn("error", res[1])
        text = audit.summary(res)
        self.assertIn("essay / free text", text)
        self.assertTrue((self.home / "audit" / "resume.pdf").read_bytes().startswith(b"%PDF-"))
        facts = resume_infer.facts_for_answers({"resume_path": str(self.home / "audit" / "resume.pdf")})
        self.assertIn("python", facts.skills)


if __name__ == "__main__":
    unittest.main()
