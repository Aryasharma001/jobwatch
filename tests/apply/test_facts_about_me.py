"""Facts about me: every question family jobwatch never guesses (work authorisation, sponsorship, notice, pay, minimum pay,
relocation, on-site work, age, the employer, demographics) is answered from the owner's own profile field in several wordings,
left for the person when that field is empty, and never answered by a guess (another currency, a rounded unit, a part of the
pay). Wordings are modelled on common form questions with invented names."""
from __future__ import annotations

import unittest

from jobwatch.apply.forms import Question
from jobwatch.apply.resolver import missing_reason, notice_days, resolve
from tests.apply._common import HomeTestCase

YN = ["Yes", "No"]
BANDS = ["< 10 LPA", "10-20 LPA", "20-30 LPA", "> 30 LPA"]


def Q(label, kind="text", options=None):
    return Question(label=label, required=True, kind=kind, name="q", options=list(options or (YN if kind == "select" else [])))


def got(fill):
    return None if fill is None else fill.option if fill.kind == "select" else fill.value


class FactsBase(HomeTestCase):
    def facts(self, **over):
        return self.answers(**dict(dict(notice_days="60", current_ctc="18 LPA", expected_ctc="24 LPA",
                                        min_pay="INR 1800000\nUSD 100000", expected_pay_other="USD 120000",
                                        willing_to_relocate=True, willing_onsite=True,
                                        work_authorised_in="India", needs_sponsorship_in="United States"), **over))

    def table(self, answers, rows, company="Globex"):
        for kind, label, options, want in rows:
            with self.subTest(label=label, kind=kind):
                self.assertEqual(got(resolve(Q(label, kind, options), answers, company)), want)

    def empty(self, answers, rows, company="Globex"):
        for kind, label, options in rows:
            with self.subTest(label=label, kind=kind):
                self.assertIsNone(resolve(Q(label, kind, options), answers, company))


class WorkAuthorisationTests(FactsBase):
    ROWS = [("select", "Are you legally authorized to work in India?", None, "Yes"),
            ("select", "Do you have the right to work in India?", None, "Yes"),
            ("select", "Are you eligible to work in India?", None, "Yes"),
            ("select", "Are you legally authorized to work in the United States?", None, "No"),
            ("select", "Do you require visa sponsorship to work in India?", None, "No"),
            ("select", "Will you require sponsorship to work in the United States?", None, "Yes")]

    def test_answered_from_the_countries_you_listed(self):
        self.table(self.facts(), self.ROWS)

    def test_empty_facts_leave_them_for_you(self):
        a = self.facts(authorized_to_work=None, needs_sponsorship=None, work_authorised_in="", needs_sponsorship_in="")
        self.empty(a, [(k, label, o) for k, label, o, _w in self.ROWS])

    def test_a_country_in_neither_list_is_never_guessed(self):
        a = self.facts(authorized_to_work=None, needs_sponsorship=None)
        self.empty(a, [("select", "Are you legally authorized to work in Germany?", None),
                       ("select", "Do you require visa sponsorship to work in Germany?", None)])


class NoticePeriodTests(FactsBase):
    def test_days_weeks_and_months_from_the_days_you_gave(self):
        self.table(self.facts(), [
            ("text", "Notice period", None, "60 days"),
            ("text", "What is your notice period in days?", None, "60"),
            ("text", "Notice period (in months)", None, "2"),
            ("text", "Notice period in days or months", None, "60"),
            ("text", "How soon can you join?", None, "60 days"),
            ("select", "Notice period", ["Immediate", "15 days", "1 month", "2 months", "3 months"], "2 months"),
            ("select", "What is your notice period?", ["0-15 days", "30 days", "60 days", "90 days"], "60 days")])
        self.table(self.facts(notice_days="56"), [("text", "Notice period in weeks", None, "8")])
        self.table(self.facts(notice_days="0"), [("select", "Notice period", ["Immediate", "15 days", "30 days"], "Immediate")])

    def test_typed_with_a_unit_it_picks_the_same_choice(self):
        for typed in ("2 months", "60 days", "60"):
            with self.subTest(typed=typed):
                self.table(self.facts(notice_days=typed), [
                    ("select", "Notice period", ["0-15 days", "30 days", "60 days", "90 days"], "60 days"),
                    ("select", "Notice period", ["Immediate", "15 days", "1 month", "2 months", "3 months"], "2 months")])

    def test_never_rounded_into_another_unit(self):
        a = self.facts(notice_days="45")
        self.empty(a, [("text", "Notice period (in months)", None), ("text", "Notice period in weeks", None),
                       ("text", "Notice period (weeks/months)", None), ("text", "Last working day", None)])

    def test_empty_leaves_it_for_you(self):
        a = self.facts(notice_days="")
        self.empty(a, [("text", "Notice period", None), ("select", "Notice period", ["30 days", "60 days"])])
        self.assertEqual(missing_reason(Q("Notice period"), a), "profile answer missing: notice_days")

    def test_notice_days_reads_what_people_write(self):
        for typed, days in (("60", 60), ("60 days", 60), ("8 weeks", 56), ("2 months", 60), ("3 mos", 90), ("Immediate", 0),
                            ("immediately", 0), ("1.5 months", 45)):
            self.assertEqual(notice_days(typed), days, typed)
        for typed in ("30-60 days", "negotiable", "", None, "two months"):
            self.assertIsNone(notice_days(typed), typed)


class PayTests(FactsBase):
    def test_current_and_expected_ctc_in_lakhs(self):
        self.table(self.facts(), [
            ("text", "Current CTC", None, "18 LPA"),
            ("text", "Current CTC (in LPA)", None, "18"),
            ("text", "Current CTC in lakhs", None, "18"),
            ("select", "Current CTC", BANDS, "10-20 LPA"),
            ("text", "Expected CTC (in LPA)", None, "24"),
            ("text", "What are your salary expectations?", None, "24 LPA"),
            ("select", "Expected CTC", BANDS, "20-30 LPA"),
            ("text", "Expected salary (USD)", None, "120000")])

    def test_rupees_written_in_full_too(self):
        self.table(self.facts(current_ctc="18,00,000", expected_ctc="2400000"), [
            ("text", "Current CTC (in LPA)", None, "18"), ("select", "Expected CTC", BANDS, "20-30 LPA")])

    def test_minimum_pay_answers_the_lowest_you_accept(self):
        self.table(self.facts(), [
            ("text", "What is the lowest salary you would accept?", None, "1800000"),
            ("text", "Minimum expected salary", None, "1800000"),
            ("text", "Minimum acceptable CTC (in LPA)", None, "18"),
            ("text", "Minimum salary expectation (USD)", None, "100000"),
            ("select", "What is the lowest annual pay you would consider?", BANDS, "10-20 LPA")])

    def test_minimum_pay_is_never_guessed(self):
        self.empty(self.facts(), [
            ("text", "Minimum salary expectation (EUR)", None),                  # no EUR line
            ("select", "Is a minimum salary of 10 LPA acceptable?", None),       # a yes or no, not your number
            ("text", "Minimum base salary you would accept", None),              # a part of the pay
            ("text", "Minimum salary", None)])                                   # could be anyone's minimum
        a = self.facts(min_pay="")
        self.empty(a, [("text", "What is the lowest salary you would accept?", None)])
        self.assertEqual(missing_reason(Q("What is the lowest salary you would accept?"), a), "profile answer missing: min_pay")

    def test_expected_pay_under_the_minimum_is_left_for_you(self):
        a = self.facts(expected_ctc="1500000")
        self.empty(a, [("text", "Expected CTC", None), ("select", "Expected CTC", BANDS)])

    def test_empty_pay_facts_leave_them_for_you(self):
        a = self.facts(current_ctc="", expected_ctc="", expected_pay_other="", min_pay="")
        self.empty(a, [("text", "Current CTC", None), ("text", "Expected CTC (in LPA)", None), ("select", "Expected CTC", BANDS),
                       ("text", "Expected salary (USD)", None)])


class WorkingAndEmployerTests(FactsBase):
    ROWS = [("select", "Are you willing to relocate?", None, "Yes"),
            ("select", "Are you open to relocation?", None, "Yes"),
            ("select", "Are you comfortable working from office 5 days a week?", None, "Yes"),
            ("select", "Are you at least 18 years of age?", None, "Yes"),
            ("select", "Have you worked for Globex before?", None, "No")]

    def test_answered_from_your_facts(self):
        self.table(self.facts(), self.ROWS)
        self.table(self.facts(willing_to_relocate=False, willing_onsite=False),
                   [("select", "Are you willing to relocate?", None, "No"),
                    ("select", "Are you comfortable working from office 5 days a week?", None, "No")])

    def test_empty_facts_leave_them_for_you(self):
        a = self.facts(willing_to_relocate=None, willing_onsite=None, adult=None, worked_here_before=None, former_employers="",
                       preferred_work_mode=[])
        self.empty(a, [("select", label, o) for _k, label, o, _w in self.ROWS[:4]])


class DemographicsTests(FactsBase):
    def test_only_ever_decline_to_self_identify(self):
        self.table(self.facts(), [
            ("select", "Gender", ["Male", "Female", "Decline to self-identify"], "Decline to self-identify"),
            ("select", "Are you a protected veteran?", ["I am a protected veteran", "I am not a protected veteran",
                                                        "I don't wish to answer"], "I don't wish to answer"),
            ("select", "Race/Ethnicity", ["Asian", "White", "Decline to self identify"], "Decline to self identify")])

    def test_no_decline_choice_leaves_it_for_you(self):
        self.empty(self.facts(), [("select", "Gender", ["Male", "Female", "Non-binary"]), ("text", "Gender", None)])


if __name__ == "__main__":
    unittest.main()
