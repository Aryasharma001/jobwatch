"""Expected pay (the user's number, or the one band that holds it, never under their minimum) and declared work status per country
(a fixed table, exact wordings only). Questions are modelled on common form wordings with invented names."""
from __future__ import annotations

import json
import unittest
from unittest import mock

from jobwatch import paths
from jobwatch.apply import answers as answers_mod
from jobwatch.apply import pay, runner, workauth
from jobwatch.apply.forms import Question
from jobwatch.apply.resolver import build_plan, missing_reason, resolve
from tests.apply._common import HomeTestCase

YN = ["Yes", "No"]


def Q(label, kind="text", options=None, required=True):
    return Question(label=label, required=required, kind=kind, name="q", options=list(options or (YN if kind == "select" else [])))


def opt(fill):
    return None if fill is None else fill.option if fill.kind == "select" else fill.value


class Base(HomeTestCase):
    def us(self, **over):
        return self.answers(**dict(dict(city="Seattle", country="United States", region="Washington", expected_ctc="120000",
                                        current_ctc="", authorized_to_work=None, needs_sponsorship=None), **over))


class BandParsingTests(unittest.TestCase):
    def band(self, text, hint=1.0):
        b = pay.parse_band(text, hint)
        return None if b is None else (b.lo, b.hi, b.lo_inc, b.hi_inc)

    def test_shapes(self):
        self.assertEqual(self.band("$80,000 - $100,000"), (80000, 100000, True, True))
        self.assertEqual(self.band("80-100k"), (80000, 100000, True, True))
        self.assertEqual(self.band("$80k to $100k"), (80000, 100000, True, True))
        self.assertEqual(self.band("Between 80k and 100k"), (80000, 100000, True, True))
        self.assertEqual(self.band("100k+"), (100000, pay.INF, True, True))
        self.assertEqual(self.band("$150,000 or more"), (150000, pay.INF, True, True))
        self.assertEqual(self.band("Up to 60k"), (0, 60000, True, True))
        self.assertEqual(self.band("Under $60,000"), (0, 60000, True, False))
        self.assertEqual(self.band("> $150,000"), (150000, pay.INF, False, True))
        self.assertEqual(self.band("£50,000 - £60,000"), (50000, 60000, True, True))

    def test_lakhs_and_crores(self):
        self.assertEqual(self.band("10 - 15 LPA"), (1000000, 1500000, True, True))
        self.assertEqual(self.band("< 10 LPA"), (0, 1000000, True, False))
        self.assertEqual(self.band("> 25 LPA"), (2500000, pay.INF, False, True))
        self.assertEqual(self.band("8,00,000 - 12,00,000"), (800000, 1200000, True, True))
        self.assertEqual(self.band("1 - 1.5 Cr"), (10000000, 15000000, True, True))
        self.assertEqual(self.band("10 - 15", 1e5), (1000000, 1500000, True, True))                       # "(in lakhs)" on the label

    def test_unreadable_shapes_are_none(self):
        for text in ("Negotiable", "80.000 - 100.000", "80 000 - 100 000", "$80k - $90k - $100k", "100k - 80k", "Up to 60k - 80k",
                     "80x - 100x", "Prefer not to say"):
            self.assertIsNone(pay.parse_band(text), text)

    def test_own_number(self):
        for raw, code, want in (("120000", "USD", 120000), ("$120,000", "USD", 120000), ("USD 120k", "USD", 120000),
                                ("18 LPA", "INR", 1800000), ("24,00,000", "INR", 2400000), ("18", "INR", 1800000),
                                ("18", "USD", 18), ("1.5 cr", "INR", 15000000), ("95,000 a year", "GBP", 95000)):
            self.assertEqual(pay.parse_number(raw, code), want, raw)
        for raw in ("Negotiable", "50 per hour", "9000 per month", "120000 or so", "", None, True):
            self.assertIsNone(pay.parse_number(raw, "USD"), raw)


class ExpectedPayNumberTests(Base):
    def test_number_in_the_matching_currency(self):
        a = self.us(expected_pay_other="EUR 110000\nGBP 95000")
        self.assertEqual(resolve(Q("Expected annual salary (USD)"), a).value, "120000")
        self.assertEqual(resolve(Q("Expected salary in EUR"), a).value, "110000")
        self.assertEqual(resolve(Q("What are your salary expectations (£)?"), a).value, "95000")

    def test_undeclared_or_unclear_currency_is_never_answered(self):
        a = self.us(expected_pay_other="EUR 110000")
        for label in ("Expected salary (CHF)", "Desired compensation in $", "Expected salary (USD or EUR)", "Expected salary in AUD"):
            self.assertIsNone(resolve(Q(label), a), label)
        self.assertEqual(missing_reason(Q("Expected salary (CHF)"), a), "pay currency not in your answers")
        self.assertIsNone(resolve(Q("Expected salary", "select", ["$50,000 - $100,000", "$100,000 - $150,000"]), a))   # which dollar?

    def test_hourly_monthly_and_other_units_are_not_answered_with_a_yearly_number(self):
        a = self.us()
        for label in ("Expected hourly pay (USD)", "Expected monthly salary (USD)", "Desired pay per week (USD)"):
            self.assertIsNone(resolve(Q(label), a), label)
        self.assertEqual(missing_reason(Q("Expected hourly pay (USD)"), a), "pay unit unclear")
        self.assertEqual(resolve(Q("Expected annual salary (USD)"), a).value, "120000")

    def test_a_label_in_lakhs_is_answered_in_lakhs_never_with_rupees(self):
        a = self.answers(expected_ctc="2400000")
        self.assertEqual(resolve(Q("Expected CTC (in lakhs)"), a).value, "24")
        self.assertEqual(resolve(Q("Expected CTC (INR per annum)"), a).value, "2400000")
        self.assertIsNone(resolve(Q("Expected CTC (INR or LPA)"), a))
        self.assertIsNone(resolve(Q("Expected CTC (in lakhs)"), self.answers(expected_ctc="2412345")))

    def test_old_answers_still_load(self):
        paths.answers_path().write_text(json.dumps({"first_name": "Test", "country": "India", "expected_ctc": "2400000", "rules": []}),
                                        encoding="utf-8")
        a = answers_mod.load_answers()
        self.assertEqual((a["min_pay"], a["work_status"], a["expected_ctc"]), ("", "", "2400000"))
        self.assertEqual(resolve(Q("Expected CTC (INR)"), a).value, "2400000")


class ExpectedPayBandTests(Base):
    USD = ["Under $80,000", "$80,000 - $99,999", "$100,000 - $119,999", "$120,000 - $149,999", "$150,000+", "Prefer not to say"]

    def test_the_band_holding_the_number(self):
        q = Q("Expected annual salary (USD)", "select", self.USD)
        self.assertEqual(opt(resolve(q, self.us())), "$120,000 - $149,999")
        self.assertEqual(opt(resolve(q, self.us(expected_ctc="$95,000"))), "$80,000 - $99,999")
        self.assertEqual(opt(resolve(q, self.us(expected_ctc="150k"))), "$150,000+")
        self.assertEqual(opt(resolve(q, self.us(expected_ctc="70000"))), "Under $80,000")

    def test_other_band_shapes(self):
        a = self.us(expected_ctc="110000")
        self.assertEqual(opt(resolve(Q("Salary expectation (USD)", "select", ["60-80k", "80-100k", "100-130k", "130k+"]), a)), "100-130k")
        self.assertEqual(opt(resolve(Q("Salary expectation (USD)", "select", ["Up to 60k", "60k - 90k", "90k - 120k"]), a)), "90k - 120k")
        self.assertEqual(opt(resolve(Q("Salary expectation (USD)", "select", ["< $100K", "$100K - $130K", "> $130K"]), a)),
                         "$100K - $130K")
        self.assertEqual(opt(resolve(Q("Expected salary (£)", "select", ["£50,000 - £70,000", "£70,000 - £90,000", "£90,000 - £110,000"]),
                                     self.us(expected_pay_other="GBP 95000"))), "£90,000 - £110,000")

    def test_two_bands_or_none_means_no_answer(self):
        q = Q("Expected annual salary (USD)", "select", ["$80,000 - $100,000", "$100,000 - $120,000"])
        self.assertIsNone(resolve(q, self.us(expected_ctc="100000")))                              # both hold it
        self.assertEqual(missing_reason(q, self.us(expected_ctc="100000")), "no single pay band holds your pay")
        self.assertIsNone(resolve(q, self.us(expected_ctc="300000")))                              # none holds it
        self.assertEqual(opt(resolve(q, self.us(expected_ctc="100001"))), "$100,000 - $120,000")
        self.assertIsNone(resolve(Q("Expected salary (USD)", "select", ["$80,000 - $100,000", "$90,000 - $120,000"]), self.us(expected_ctc="95000")))

    def test_inr_lakh_bands(self):
        bands = ["< 10 LPA", "10 - 15 LPA", "15 - 20 LPA", "20 - 25 LPA", "> 25 LPA"]
        q = Q("Expected CTC", "select", bands)
        self.assertEqual(opt(resolve(q, self.answers(expected_ctc="2400000"))), "20 - 25 LPA")
        self.assertEqual(opt(resolve(q, self.answers(expected_ctc="18 LPA"))), "15 - 20 LPA")
        self.assertEqual(opt(resolve(q, self.answers(expected_ctc="18"))), "15 - 20 LPA")
        self.assertIsNone(resolve(q, self.answers(expected_ctc="1500000")))                         # 15 LPA: two bands
        self.assertEqual(opt(resolve(q, self.us(expected_ctc="130000", expected_pay_other="INR 2100000"))), "20 - 25 LPA")
        self.assertIsNone(resolve(q, self.us(expected_ctc="130000")))                               # no rupee figure declared
        self.assertEqual(opt(resolve(Q("Expected CTC (in lakhs)", "select", ["10 - 15", "15 - 20", "20 - 25"]),
                                     self.answers(expected_ctc="2400000"))), "20 - 25")
        self.assertEqual(opt(resolve(Q("Current CTC (in LPA)", "select", bands), self.answers())), "15 - 20 LPA")     # current pay: as before

    def test_units_per_year_per_month_and_hourly(self):
        a = self.us(expected_ctc="120000")
        monthly = ["$8,000 - $9,999 per month", "$10,000 - $11,999 per month", "$12,000+ per month"]
        self.assertEqual(opt(resolve(Q("Expected salary (USD)", "select", monthly), a)), "$10,000 - $11,999 per month")
        yearly = ["$100,000 - $119,999 per year", "$120,000 - $149,999 per year"]
        self.assertEqual(opt(resolve(Q("Expected salary (USD)", "select", yearly), a)), "$120,000 - $149,999 per year")
        self.assertEqual(opt(resolve(Q("Expected salary (USD), annual", "select", ["$100,000 - $119,999", "$120,000 - $149,999"]), a)),
                         "$120,000 - $149,999")
        for options in (["$50 - $60 per hour", "$60 - $70 per hour"], ["$40 - $60", "$60 - $80"],
                        ["$8,000 - $10,000 per month", "$100,000 - $150,000 per year"], ["$50 - $60 per hour", "$100,000 - $150,000"]):
            q = Q("Expected salary (USD)", "select", options)
            self.assertIsNone(resolve(q, a), options)
        self.assertIsNone(resolve(Q("Expected hourly rate range (USD)", "select", ["$50 - $60", "$60 - $70"]), a))
        self.assertEqual(missing_reason(Q("Expected salary (USD)", "select", ["$40 - $60", "$60 - $80"]), a), "pay unit unclear")

    def test_a_band_never_guessed_from_odd_options(self):
        a = self.us()
        self.assertIsNone(resolve(Q("Expected salary (USD)", "select", ["Band 3", "Band 4"]), a))
        self.assertIsNone(resolve(Q("Expected salary (USD)", "select", ["$80.000 - $100.000", "$100.000 - $150.000"]), a))
        self.assertIsNone(resolve(Q("Expected salary", "select", ["Negotiable", "Prefer not to say"]), a))
        self.assertIsNone(resolve(Q("Expected salary (USD)", "select", ["$80,000 - $100,000", "$100,000 - $150,000"], required=True),
                                  self.us(expected_ctc="")))

    def test_provenance_names_the_number_and_band(self):
        f = resolve(Q("Expected annual salary (USD)", "select", self.USD), self.us(min_pay="USD 100000"))
        self.assertEqual(f.how, "profile: your pay 120000 USD in band $120,000 - $149,999")
        t = resolve(Q("Expected annual salary (USD)"), self.us(min_pay="USD 100000"))
        self.assertEqual(t.how, "profile: your pay 120000 USD, minimum 100000 USD")
        self.assertEqual(resolve(Q("Expected annual salary (USD)"), self.us()).how, "profile: your pay 120000 USD")


class MinimumPayTests(Base):
    def test_a_number_under_the_minimum_is_never_answered(self):
        a = self.us(expected_ctc="90000", min_pay="USD 100000")
        self.assertIsNone(resolve(Q("Expected annual salary (USD)"), a))
        self.assertIsNone(resolve(Q("Expected annual salary (USD)", "select", ["$80,000 - $99,999", "$100,000 - $149,999"]), a))
        self.assertEqual(missing_reason(Q("Expected annual salary (USD)"), a), "your pay answer is below your minimum pay")
        self.assertEqual(resolve(Q("Expected annual salary (USD)"), self.us(expected_ctc="100000", min_pay="USD 100000")).value, "100000")

    def test_the_minimum_is_per_currency(self):
        a = self.us(expected_ctc="90000", expected_pay_other="EUR 110000", min_pay="USD 100000")
        self.assertEqual(resolve(Q("Expected salary in EUR"), a).value, "110000")
        self.assertIsNone(resolve(Q("Expected salary in USD"), a))

    def test_an_answer_that_is_not_a_number_cannot_be_checked(self):
        a = self.us(expected_ctc="negotiable", min_pay="USD 100000")
        self.assertIsNone(resolve(Q("Expected annual salary (USD)"), a))
        self.assertEqual(resolve(Q("Expected annual salary (USD)"), self.us(expected_ctc="negotiable")).value, "negotiable")

    def test_the_minimum_does_not_touch_current_pay(self):
        a = self.us(current_ctc="50000", min_pay="USD 100000")
        self.assertEqual(resolve(Q("Current annual salary (USD)"), a).value, "50000")

    def posting(self, salary, **over):
        job = {"company": "Acme Corp", "salary": salary}
        plan = build_plan(job, self.us(**dict(dict(min_pay="USD 110000"), **over)),
                          questions=[Q("Expected annual salary (USD)"), Q("Expected salary band (USD)", "select",
                                                                           ["$100,000 - $129,999", "$130,000 - $159,999"])])
        return plan

    def test_a_posting_that_tops_out_under_the_minimum_goes_to_the_human(self):
        plan = self.posting("$80K – $100K • Offers Equity")
        self.assertEqual(len(plan.missing), 2)
        self.assertEqual(plan.fills, [])
        self.assertEqual(set(plan.why.values()), {"posting maximum is below your minimum pay"})
        self.assertEqual(plan.categories(), {"posting maximum is below your minimum pay": ["Expected annual salary (USD)",
                                                                                          "Expected salary band (USD)"]})

    def test_a_posting_that_reaches_the_minimum_is_answered_with_the_users_number_not_its_maximum(self):
        plan = self.posting("$100K – $140K")
        self.assertTrue(plan.ready)
        fills = {f.label: f for f in plan.fills}
        self.assertEqual(fills["Expected annual salary (USD)"].value, "120000")
        self.assertEqual(fills["Expected salary band (USD)"].option, "$100,000 - $129,999")

    def test_postings_that_cannot_be_compared_never_block(self):
        for salary in ("", "Competitive", "$150K+", "€60K - €80K", "$40 - $60 per hour", "$40 - $60", "$80K - $90K + bonus", "Up to $200K"):
            self.assertTrue(self.posting(salary).ready, salary)
        self.assertFalse(self.posting("$5K - $8K per month").ready)                    # 96K a year at most
        self.assertTrue(self.posting("$5K - $12K per month").ready)
        self.assertFalse(self.posting("USD 90,000 - 100,000").ready)
        self.assertFalse(self.posting("€60K - €80K", min_pay="EUR 90000", expected_pay_other="EUR 95000").ready)

    def test_a_bare_dollar_in_a_posting_needs_exactly_one_dollar_minimum(self):
        self.assertFalse(self.posting("$80K - $100K").ready)
        self.assertTrue(self.posting("$80K - $100K", min_pay="USD 110000\nCAD 150000").ready)         # which dollar? left alone
        self.assertTrue(self.posting("$80K - $100K", min_pay="EUR 110000", expected_pay_other="EUR 120000").ready)

    def test_a_posting_object_with_a_salary_is_read_too(self):
        class Job:
            company, salary = "Acme Corp", "$80K - $100K"
        plan = build_plan(Job(), self.us(min_pay="USD 110000"), questions=[Q("Expected annual salary (USD)")])
        self.assertFalse(plan.ready)

    def test_no_minimum_means_the_posting_is_ignored(self):
        plan = build_plan({"salary": "$10K - $20K"}, self.us(), questions=[Q("Expected annual salary (USD)")])
        self.assertTrue(plan.ready)

    def test_an_optional_question_is_left_blank_not_stated_wrongly(self):
        plan = build_plan({"salary": "$80K - $100K"}, self.us(min_pay="USD 110000"),
                          questions=[Q("Expected annual salary (USD)", required=False)])
        self.assertEqual((plan.fills, plan.missing), ([], []))


class StatusLinesTests(unittest.TestCase):
    def test_parse(self):
        good, bad = workauth.parse_lines("USA: Citizen\ncanada : work visa holder\nGermany: no right to work\nIndia: permanent resident")
        self.assertEqual(good, {"us": "citizen", "canada": "work visa", "germany": "no right to work yet", "india": "permanent resident"})
        self.assertEqual(bad, [])
        self.assertEqual(workauth.format_lines(good), "United States: citizen\nCanada: work visa\nGermany: no right to work yet\n"
                                                     "India: permanent resident")

    def test_rejects_what_is_not_in_the_vocabulary(self):
        good, bad = workauth.parse_lines("Canada: H-1B\nNarnia: citizen\nEurope: citizen\nUK\nUK: citizen\nUnited Kingdom: work visa\n"
                                         "Spain: student visa with work rights\nPoland: nearly a citizen\n: citizen\nFrance and Spain: citizen")
        self.assertEqual(good, {"uk": "citizen", "spain": "student visa with work rights"})
        self.assertEqual(bad, ["Canada: H-1B", "Narnia: citizen", "Europe: citizen", "UK", "United Kingdom: work visa",
                               "Poland: nearly a citizen", ": citizen", "France and Spain: citizen"])


class WorkStatusYesNoTests(Base):
    def status(self, text, **over):
        return self.us(work_status=text, **over)

    def test_citizen_and_permanent_resident(self):
        for status in ("citizen", "permanent resident"):
            a = self.status(f"Canada: {status}")
            self.assertEqual(opt(resolve(Q("Are you legally authorized to work in Canada?"), a)), "Yes", status)
            self.assertEqual(opt(resolve(Q("Will you now or in the future require sponsorship to work in Canada?"), a)), "No", status)
            self.assertEqual(opt(resolve(Q("Do you have the right to work in Canada without sponsorship?"), a)), "Yes", status)

    def test_work_visa_needs_the_sponsorship_list_for_sponsorship(self):
        a = self.status("Canada: work visa")
        self.assertEqual(opt(resolve(Q("Are you legally authorized to work in Canada?"), a)), "Yes")
        self.assertIsNone(resolve(Q("Will you require sponsorship to work in Canada?"), a))
        self.assertIsNone(resolve(Q("Do you have the right to work in Canada without sponsorship?"), a))
        later = self.status("Canada: work visa", needs_sponsorship_in="Canada")
        self.assertEqual(opt(resolve(Q("Are you legally authorized to work in Canada?"), later)), "Yes")
        self.assertEqual(opt(resolve(Q("Will you require sponsorship to work in Canada?"), later)), "Yes")
        self.assertEqual(opt(resolve(Q("Do you have the right to work in Canada without sponsorship?"), later)), "No")
        listed = self.status("Canada: work visa", work_authorised_in="Canada")
        self.assertEqual(opt(resolve(Q("Will you require sponsorship to work in Canada?"), listed)), "No")   # the user's own list

    def test_student_visa_is_always_the_humans(self):
        a = self.status("Canada: student visa with work rights")
        self.assertIsNone(resolve(Q("Are you legally authorized to work in Canada?"), a))
        self.assertIsNone(resolve(Q("Will you require sponsorship to work in Canada?"), a))
        self.assertEqual(opt(resolve(Q("Will you require sponsorship to work in Canada?"),
                                     self.status("Canada: student visa with work rights", needs_sponsorship_in="Canada"))), "Yes")

    def test_no_right_to_work_yet(self):
        a = self.status("Canada: no right to work yet")
        self.assertEqual(opt(resolve(Q("Are you legally authorized to work in Canada?"), a)), "No")
        self.assertEqual(opt(resolve(Q("Will you require sponsorship to work in Canada?"), a)), "Yes")
        self.assertEqual(opt(resolve(Q("Do you have the right to work in Canada without sponsorship?"), a)), "No")

    def test_countries_not_declared_are_left_alone(self):
        a = self.status("Canada: citizen")
        self.assertIsNone(resolve(Q("Are you legally authorized to work in Japan?"), a))
        self.assertIsNone(resolve(Q("Will you require sponsorship to work in the UK or EMEA?"), a))
        self.assertIsNone(resolve(Q("Are you authorized to work in the EU?"), a))
        self.assertIsNone(resolve(Q("Are you authorized to work in Canada or Japan?"), a))

    def test_profile_country_answers_questions_naming_none(self):
        # For a job in the profile country only; an unknown job country is no longer guessed to be it.
        a = self.status("United States: permanent resident")
        self.assertEqual(opt(resolve(Q("Are you legally authorized to work for any employer?"), a, job_country="us")), "Yes")
        self.assertEqual(opt(resolve(Q("Will you now or in the future require sponsorship?"), a, job_country="us")), "No")
        self.assertIsNone(resolve(Q("Will you now or in the future require sponsorship?"), a))
        self.assertIsNone(resolve(Q("Will you now or in the future require sponsorship?"), self.status("Canada: permanent resident"),
                                  job_country="us"))

    def test_old_lists_and_status_must_agree(self):
        for text, over in (("Canada: citizen", {"needs_sponsorship_in": "Canada"}),
                           ("Canada: permanent resident", {"needs_sponsorship_in": "Canada"}),
                           ("Canada: no right to work yet", {"work_authorised_in": "Canada"}),
                           ("Canada: citizen", {"work_authorised_in": "United States"})):
            a = self.status(text, **over)
            q = Q("Are you legally authorized to work in Canada?")
            if over.get("work_authorised_in") == "United States":
                self.assertEqual(opt(resolve(q, a)), "Yes")                      # a list about another country is no conflict
                continue
            self.assertIsNone(resolve(q, a), text)
            self.assertIsNone(resolve(Q("Will you require sponsorship to work in Canada?"), a), text)
            self.assertEqual(missing_reason(q, a), "your work authorisation answers disagree", text)
        agree = self.status("Canada: citizen", work_authorised_in="Canada")
        self.assertEqual(opt(resolve(Q("Are you legally authorized to work in Canada?"), agree)), "Yes")

    def test_profile_yes_no_answers_must_agree_with_the_status(self):
        a = self.status("United States: citizen", authorized_to_work=False)
        self.assertIsNone(resolve(Q("Are you legally authorized to work in the United States?"), a))
        ok = self.status("United States: citizen", authorized_to_work=True, needs_sponsorship=False)
        self.assertEqual(opt(resolve(Q("Will you require sponsorship?"), ok, job_country="us")), "No")      # a US job
        bad = self.status("United States: citizen", needs_sponsorship=True)
        self.assertIsNone(resolve(Q("Will you require sponsorship?"), bad, job_country="us"))

    def test_the_existing_lists_still_work_without_a_status(self):
        a = self.us(work_authorised_in="United States, Canada", needs_sponsorship_in="United Kingdom")
        self.assertEqual(opt(resolve(Q("Are you legally entitled to work in Canada?"), a)), "Yes")
        self.assertEqual(opt(resolve(Q("Will you require sponsorship to work in the UK?"), a)), "Yes")

    def test_provenance_names_the_declared_status(self):
        a = self.status("Canada: permanent resident")
        self.assertEqual(resolve(Q("Are you legally authorized to work in Canada?"), a).how,
                         "profile: your declared status in Canada: permanent resident")
        self.assertEqual(resolve(Q("Do you have the right to work in Canada without sponsorship?"), a).how,
                         "profile: your declared status in Canada: permanent resident")
        both = self.status("Canada: work visa", needs_sponsorship_in="Canada")
        self.assertEqual(resolve(Q("Will you require sponsorship to work in Canada?"), both).how,
                         "profile: your declared status in Canada: work visa, and you listed it as needing sponsorship")
        self.assertEqual(resolve(Q("Are you legally authorized to work in Canada?"), self.us(work_authorised_in="Canada")).how,
                         "profile: authorized_to_work")

    def test_reasons_for_the_needs_you_card(self):
        a = self.status("Canada: work visa")
        self.assertEqual(missing_reason(Q("Will you require sponsorship to work in Canada?"), a),
                         "your declared work status does not answer this")


class WorkStatusOptionTests(Base):
    CITIZEN_FIRST = ["I am a citizen", "I am a permanent resident", "I hold a work visa", "I require sponsorship", "Other"]

    def pick(self, status, options=None, label="What is your work authorization status in Canada?", **over):
        a = self.us(work_status=f"Canada: {status}", **over)
        return opt(resolve(Q(label, "select", options or self.CITIZEN_FIRST), a))

    def test_each_status_picks_its_own_wording(self):
        self.assertEqual(self.pick("citizen"), "I am a citizen")
        self.assertEqual(self.pick("permanent resident"), "I am a permanent resident")
        self.assertEqual(self.pick("work visa"), "I hold a work visa")
        self.assertEqual(self.pick("no right to work yet"), "I require sponsorship")

    def test_unmatched_wording_goes_to_the_human(self):
        self.assertIsNone(self.pick("student visa with work rights"))
        self.assertIsNone(self.pick("citizen", ["I am authorized to work without sponsorship", "I require sponsorship", "Other"]))
        self.assertIsNone(self.pick("work visa", ["I am a citizen", "I am a permanent resident", "Other"]))      # no nearest option
        self.assertIsNone(self.pick("citizen", ["Citizen / permanent resident", "Visa holder (any type)", "Other"]))
        self.assertIsNone(self.pick("citizen", ["Citizen", "Citizen", "Other"]))                                   # twice: ambiguous
        self.assertIsNone(self.pick("no right to work yet", ["I require sponsorship", "I do not have the right to work"]))

    def test_country_names_in_options(self):
        self.assertEqual(self.pick("citizen", ["Canadian citizen", "Permanent resident of Canada", "Visa holder"]), "Canadian citizen")
        self.assertEqual(self.pick("permanent resident", ["Canadian citizen", "Permanent resident of Canada", "Visa holder"]),
                         "Permanent resident of Canada")
        self.assertIsNone(self.pick("citizen", ["US citizen", "Permanent resident", "Other"]))                     # another country
        us = self.us(work_status="United States: permanent resident")
        self.assertEqual(opt(resolve(Q("What is your work authorization status in the United States?", "select",
                                       ["U.S. citizen", "Green card holder", "Other"]), us)), "Green card holder")
        self.assertIsNone(self.pick("permanent resident", ["Citizen", "Green card holder"]))                       # a US term for Canada

    def test_a_yes_or_no_question_with_statuses_in_its_options_goes_to_the_person(self):
        options = ["No, I'm a Singapore Citizen.", "No, I'm a Permanent resident.", "Yes, I will require sponsorship"]
        label = "Do you now or will you in the future require immigration sponsorship to work in Singapore?"
        sg = lambda s: self.us(work_status=f"Singapore: {s}")                                                       # noqa: E731
        for status in ("citizen", "permanent resident", "no right to work yet", "work visa"):
            self.assertIsNone(resolve(Q(label, "select", options), sg(status)), status)
        authorised = Q("Are you authorized to work in Singapore?", "select", ["Yes, I am a citizen", "No, I am a citizen"])
        self.assertIsNone(resolve(authorised, sg("citizen")))
        status_q = Q("What is your work authorization status in Singapore?", "select",
                     ["Singapore citizen", "Permanent resident", "I will require sponsorship"])
        self.assertEqual(opt(resolve(status_q, sg("citizen"))), "Singapore citizen")
        self.assertEqual(opt(resolve(status_q, sg("permanent resident"))), "Permanent resident")

    def test_without_a_declared_status_the_old_rules_stand(self):
        status = Q("Do you now or will you in the future require immigration sponsorship to work in Singapore?", "select",
                   ["Yes", "No, I'm a Singapore Citizen.", "No, I'm a Permanent resident."])
        self.assertIsNone(resolve(status, self.us(work_authorised_in="Singapore")))
        self.assertIsNone(resolve(status, self.us(work_status="Canada: citizen")))

    def test_status_wording_questions_without_a_known_family(self):
        a = self.us(work_status="Canada: citizen")
        self.assertEqual(opt(resolve(Q("Immigration status in Canada", "select", self.CITIZEN_FIRST), a)), "I am a citizen")
        self.assertEqual(opt(resolve(Q("Visa status (Canada)", "select", self.CITIZEN_FIRST), a)), "I am a citizen")
        self.assertIsNone(resolve(Q("Preferred pronouns", "select", self.CITIZEN_FIRST), a))
        self.assertIsNone(resolve(Q("Where did you grow up?", "select", self.CITIZEN_FIRST), a))

    def test_conflicts_and_provenance(self):
        a = self.us(work_status="Canada: citizen", needs_sponsorship_in="Canada")
        self.assertIsNone(resolve(Q("Work authorization status in Canada", "select", self.CITIZEN_FIRST), a))
        f = resolve(Q("Work authorization status in Canada", "select", self.CITIZEN_FIRST), self.us(work_status="Canada: citizen"))
        self.assertEqual(f.how, "profile: your declared status in Canada: citizen")

    def test_forms_in_the_style_of_real_ones(self):
        us = self.us(work_status="United States: citizen", authorized_to_work=None)
        forms = [
            ("Are you legally authorized to work in the United States?", ["Yes", "No"], "Yes"),
            ("Do you require visa sponsorship now or in the future?", ["Yes", "No"], "No"),
            ("What is your current work authorization?", ["US Citizen", "Green Card Holder", "H-1B", "TN", "Other"], "US Citizen"),
            ("What is your work authorization status?", ["Authorized to work, no sponsorship needed", "Need sponsorship"], None),
            ("Immigration status", ["U.S. citizen or national", "Lawful permanent resident", "Visa holder", "Other"], None),
        ]
        for label, options, want in forms:      # a US job: questions naming no country are about it
            self.assertEqual(opt(resolve(Q(label, "select", options), us, job_country="us")), want, label)


class StatusMissingReasonTests(Base):
    def test_status_with_no_fitting_option_uses_the_no_matching_option_category(self):
        a = self.us(work_status="Canada: work visa")
        q = Q("What is your work authorization status in Canada?", "select", ["I am a citizen", "I am a permanent resident"])
        self.assertEqual(missing_reason(q, a), "no option matches your answer")


class RecordedBasisTests(Base):
    class Page:
        def wait_for_timeout(self, ms):
            pass

        def locator(self, sel):
            return mock.Mock(count=lambda: 0)

    def test_the_basis_of_a_pay_or_status_answer_is_logged_with_the_fill(self):
        a = self.us(work_status="United States: citizen", min_pay="USD 100000")
        fills = [resolve(Q("Expected annual salary (USD)", "select", ["$100,000 - $149,999", "$150,000+"]), a),
                 resolve(Q("Are you legally authorized to work in the United States?"), a), resolve(Q("First name"), a)]
        events = []
        with mock.patch.object(runner, "fill_one", return_value="ok"):
            runner._fill_all(self.Page(), fills, lambda lvl, msg: events.append(msg))
        logged = [m for m in events if m.startswith("answered")]
        self.assertEqual(logged, ["answered 'Expected annual salary (USD)' from your pay 120000 USD in band $100,000 - $149,999",
                                  "answered 'Are you legally authorized to work in the United S' from your declared status in "
                                  "United States: citizen"])


if __name__ == "__main__":
    unittest.main()
