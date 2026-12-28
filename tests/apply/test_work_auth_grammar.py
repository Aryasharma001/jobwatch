"""Work authorisation and sponsorship are answered only when the WHOLE question is one known wording (resolver._wa_read): a
place other than a country the person declared, a word the grammar does not know, two facts in one question, a Yes / No with a
statement after it that says otherwise, or a question asked the other way round with a bare Yes / No all go to the person."""
from __future__ import annotations

import time

from jobwatch.apply import options as _opt
from jobwatch.apply import resolver
from jobwatch.apply.answers import label_regex
from jobwatch.apply.forms import Question
from jobwatch.ext import questions as asked_mod
from tests.apply._common import HomeTestCase

from jobwatch.apply import places
from jobwatch.apply import resolver as _resolver


# These tests are about wordings. A question naming no country is answered only for a job known to be in the profile country,
# so the job is put there (before, an unknown job country was guessed to be the profile country).
def resolve_scored(q, answers, *args, job_country=None, **kw):
    home = places.country_key(str(answers.get("country") or "")) or ""
    return _resolver.resolve_scored(q, answers, *args, job_country=home if job_country is None else job_country, **kw)


def build_plan(job, answers, questions=None):
    if isinstance(job, dict) and "location" not in job:
        job = dict(job, location=str(answers.get("country") or ""))
    return _resolver.build_plan(job, answers, questions=questions)

YN, TF = ["Yes", "No"], ["True", "False"]
SPONSOR_S = ["I will require sponsorship", "I will not require sponsorship"]
STYLES = ((YN, "select"), (TF, "select"), ([], "bool"), ([], "checkbox"), (SPONSOR_S, "select"),
          (["Yes - I require sponsorship", "No - sponsorship is not required"], "select"),
          (["I am authorized to work in this country", "I am not authorized to work in this country"], "select"))

# Not the declared fact, two facts, or a place the declared facts do not cover: never answered on their own.
NEVER = [
    "Are you authorized to work in California?", "Are you authorized to work in London?",
    "Do you require sponsorship to work in Toronto?", "Are you authorized to work in Springfield?",
    "Is your work authorization temporary?", "Does your work authorization expire?",
    "Are you only authorized to work for a specific employer?", "Has your employer sponsored your visa before?",
    "Have you previously required sponsorship?", "Do you know whether you will require sponsorship?",
    "Do you require relocation sponsorship?", "Will you refrain from requiring sponsorship?",
    "Would you decline sponsorship if offered?", "Are you a US citizen, green card holder, or do you require sponsorship?",
    "Are you authorized to work in India or require sponsorship?", "Will you require sponsorship, or are you authorized to work?",
    "Are you eligible to work from our Seattle office?", "Do you have work authorization for our Seattle office?",
    "Are you authorized to work in India without restrictions or sponsorship?",
    "Are you authorised to work in India and do not require sponsorship?",
    "Are you authorized to work in India? Note: we do not offer sponsorship.",
    "Will you now or in the future require immigration sponsorship to work in India? Please select No if you are a citizen.",
    "Are you eligible to work in India? If no, please explain.",
    "Are you authorized to work in India without sponsorship and without sponsorship?",
    "Do you not require sponsorship? Do you not require a visa?",
    "Do you n\u043et require sponsorship?", "Are you auth\u043erized to work in India?",
    "Do you not require sponsorship (\u043d\u0435\u0442)?", "Do you not not require sponsorship?", "Do you require no sponsorship?",
    "Do you need visa sponsorship? Now, or in the future?",
    "Are you authorized to work in India" + " really" * 60 + "?",
]
# (label, options, kind, free to work in India, needs sponsorship in the United States); None: the person decides.
REGRESSION = [
    ("Are you legally authorized to work in India?", YN, "select", "Yes", None),
    ("Are you legally authorized to work in India?", [], "bool", True, None),
    ("Are you legally authorized to work in the United States?", YN, "select", None, "No"),
    ("Are you authorised to work in the United States?", YN, "select", None, "No"),
    ("Are you authorised to work in the United States?", ["I am authorised to work in the United States",
                                                          "I am not authorised to work in the United States"], "select",
     None, "I am not authorised to work in the United States"),
    ("Do you require sponsorship?", YN, "select", "No", "Yes"),
    ("Do you require sponsorship?", [], "bool", False, True),
    ("Do you require sponsorship?", ["I require sponsorship", "I do not require sponsorship"], "select",
     "I do not require sponsorship", "I require sponsorship"),
    ("Do you require sponsorship?", ["Yes - I require sponsorship", "No - sponsorship is not required"], "select",
     "No - sponsorship is not required", "Yes - I require sponsorship"),
    ("Will you now or in the future require visa sponsorship?", YN, "select", "No", "Yes"),
    ("Will you now or in the future require visa sponsorship?", SPONSOR_S, "select", "I will not require sponsorship",
     "I will require sponsorship"),
    ("Do you need visa sponsorship to work in India?", YN, "select", "No", None),
    ("Do you need visa sponsorship to work in the United States?", YN, "select", None, "Yes"),
    ("Will you now or in the future require sponsorship for employment visa status (e.g., H-1B visa status)?", YN, "select",
     None, "Yes"),
    ("Do you have the legal right to work in India?", YN, "select", "Yes", None),
    ("Are you legally eligible to work in India?", YN, "select", "Yes", None),
    ("Are you legally eligible to work in the United States?", [], "bool", None, False),
    ("Are you authorized to work in the United States? (Yes/No)", YN, "select", None, "No"),
    ("Are you authorized to work in India? (Yes/No)", YN, "select", "Yes", None),
    ("Are you authorized to work in the States?", YN, "select", None, "No"),
    ("Authorized to work here without requiring sponsorship?", YN, "select", "Yes", "No"),
    ("Authorized to work here without requiring sponsorship?", [], "bool", True, False),
    ("Are you authorized to work in India without needing a work visa?", YN, "select", "Yes", None),
    ("Are you legally able to work in India without a visa?", YN, "select", "Yes", None),
    ("Are you authorized to work in the United States without sponsorship?", YN, "select", None, "No"),
    ("Do you not require sponsorship?", ["I do not require sponsorship", "I will require sponsorship"], "select",
     "I do not require sponsorship", "I will require sponsorship"),
    ("Don&#39;t you need sponsorship?", ["I need sponsorship", "I do not need sponsorship"], "select",
     "I do not need sponsorship", "I need sponsorship"),
    ("Don\u2019t you need sponsorship?", ["I need sponsorship", "I do not need sponsorship"], "select",
     "I do not need sponsorship", "I need sponsorship"),
]


class Profiles(HomeTestCase):
    def free(self, **over):
        return self.answers(**dict(dict(country="India", authorized_to_work=True, needs_sponsorship=False,
                                        work_authorised_in="India"), **over))

    def needs(self, **over):
        return self.answers(**dict(dict(country="United States", city="Seattle", authorized_to_work=False,
                                        needs_sponsorship=True, work_authorised_in=""), **over))

    def got(self, label, opts, answers, kind="select"):
        f = resolve_scored(Question(label=label, required=True, kind=kind, name="q", options=list(opts)), answers)
        if f is None or _opt.band(f.confidence) != "high":
            return None
        return f.option if kind == "select" else f.value

    def assert_person_decides(self, label, opts, answers, kind="select"):
        self.assertIsNone(self.got(label, opts, answers, kind))
        q = Question(label=label, required=True, kind=kind, name="q", options=list(opts))
        plan = build_plan({"company": "Acme Corp"}, answers, questions=[q])
        self.assertEqual(([f.value for f in plan.fills], [m.name for m in plan.missing]), ([], ["q"]))


class WholeQuestionGrammar(Profiles):
    def test_the_regression_table_is_answered_for_both_profiles(self):
        for label, opts, kind, free, needs in REGRESSION:
            for answers, want in ((self.free(), free), (self.needs(), needs)):
                with self.subTest(label=label, options=opts, kind=kind, want=want):
                    self.assertEqual(self.got(label, opts, answers, kind), want)

    def test_everything_else_goes_to_the_person(self):
        for label in NEVER:
            for opts, kind in STYLES:
                for answers in (self.free(), self.needs()):
                    with self.subTest(label=label, options=opts, kind=kind):
                        self.assert_person_decides(label, opts, answers, kind)

    def test_a_question_asked_the_other_way_round_with_a_bare_yes_or_no_goes_to_the_person(self):
        for label in ("Do you not require sponsorship?", "Will you not need visa sponsorship?", "Don't you need sponsorship?",
                      "Are you not authorised to work in India?", "DO YOU NOT REQUIRE SPONSORSHIP?"):
            for opts, kind in ((YN, "select"), (TF, "select"), ([], "bool"), ([], "checkbox"), (["Yes", "No", "Not sure"], "select")):
                for answers in (self.free(), self.needs()):
                    with self.subTest(label=label, options=opts, kind=kind):
                        self.assert_person_decides(label, opts, answers, kind)

    def test_the_same_sentence_in_another_encoding_gets_the_same_answer(self):
        opts = ["I need sponsorship", "I do not need sponsorship"]
        for answers in (self.free(), self.needs()):
            got = {self.got(label, opts, answers) for label in
                   ("Don't you need sponsorship?", "Don&#39;t you need sponsorship?", "Don\u2019t you need sponsorship?",
                    "Don\u2018t you need sponsorship?")}
            self.assertEqual(len(got), 1, got)
            self.assertIsNotNone(got.pop())

    def test_a_yes_or_no_lead_must_agree_with_the_statement_after_it(self):
        for answers in (self.free(), self.needs()):
            self.assert_person_decides("Will you require sponsorship?", ["Yes, I do not need it", "No, I need it"], answers)
            self.assert_person_decides("Without requiring sponsorship, are you authorized to work in India?",
                                       ["Yes - I require sponsorship", "No - sponsorship is not required"], answers)
            self.assert_person_decides("Authorized to work here without requiring sponsorship?",
                                       ["Yes - I require sponsorship", "No - sponsorship is not required"], answers)
        self.assertEqual(self.got("Will you require sponsorship?", ["Yes, I will", "No, I will not"], self.needs()), "Yes, I will")

    def test_a_city_in_a_status_question_or_a_question_asked_the_other_way_round_with_statuses_goes_to_the_person(self):
        statuses = ["I am a citizen", "I am a permanent resident", "I require sponsorship"]
        a = self.answers(country="Canada", work_status="Canada: citizen", authorized_to_work=True, needs_sponsorship=False)
        self.assertEqual(self.got("What is your work authorization status in Canada?", statuses, a), "I am a citizen")
        self.assert_person_decides("Are you not authorised to work in Canada?", statuses, a)
        self.assert_person_decides("What is your work authorization status in Toronto?", statuses, a)

    def test_a_place_that_may_be_a_region_or_a_country_goes_to_the_person(self):
        a = self.answers(country="Georgia", authorized_to_work=True, needs_sponsorship=False)
        self.assertEqual(self.got("Are you authorized to work here?", YN, a), "Yes")
        self.assert_person_decides("Are you authorized to work in Georgia?", YN, a)

    def test_a_long_or_hostile_label_is_read_quickly(self):
        for label in ("do you not" + " ?" * 10000, "Are you authorized " + "to work " * 2500 + "?", "(" * 20000,
                      "without sponsorship " * 1000, "(yes/no) " * 2300, "Do you require sponsorship" + " " * 20000 + "?",
                      "in the " * 3000 + "States", "e.g. (" * 4000):
            with self.subTest(label=label[:20], size=len(label)):
                start = time.perf_counter()
                resolver._wa_read(label)
                resolver._tail_conflict("No, " + label, "needs_sponsorship")
                resolve_scored(Question(label=label, required=True, kind="select", name="q", options=YN), self.free())
                self.assertLess(time.perf_counter() - start, 0.25)


class LocationAndReuse(Profiles):
    def test_an_office_question_about_eligibility_is_never_answered_from_where_the_person_lives(self):
        for label in ("Are you eligible to work from our Seattle office?", "Do you have work authorization for our Seattle office?",
                      "Are you permitted to work onsite in Seattle?", "Are you allowed to work in our Seattle office?",
                      "Are you entitled to work in-office in Seattle?"):
            for opts, kind in ((YN, "select"), ([], "bool")):
                with self.subTest(label=label, kind=kind):
                    self.assert_person_decides(label, opts, self.needs(), kind)
                    q = Question(label=label, required=True, kind=kind, name="q", options=list(opts))
                    self.assertEqual(resolver._location_rule(q, resolver._norm_label(label), self.needs()), (False, None))
                    self.assertEqual(resolver._reuse_class(q, resolver._norm_label(label)), "")
        for label in ("Are you located in Seattle with a valid residency status?", "Are you eligible for our Seattle office?"):
            q = Question(label=label, required=True, kind="bool", name="q")
            self.assertEqual(resolver._location_rule(q, resolver._norm_label(label), self.needs()), (False, None))


class SavedAnswers(Profiles):
    def rule(self, label, answer):
        return {"match": label_regex(label), "answer": answer, "kind": "select", "exact": True}

    def test_a_saved_yes_or_no_that_is_one_of_the_options_or_leads_one_without_contradicting_it_is_used(self):
        rows = [("Have you ever been terminated from a job?", ["Yes (please explain below)", "No"], "No", "No"),
                ("Have you ever been terminated from a job?", ["Yes, please explain", "No"], "Yes", "Yes, please explain"),
                ("Do you require sponsorship?", ["Yes", "No - I am a citizen"], "No", "No - I am a citizen"),
                ("Are you authorized to work in India?", ["Yes", "No, I will need sponsorship"], "Yes", "Yes"),
                ("Are you not subject to a non-compete?", ["Yes", "No, I have one"], "Yes", "Yes")]
        for label, opts, saved, want in rows:
            with self.subTest(label=label, options=opts):
                a = self.free(rules=[self.rule(label, saved)])
                self.assertEqual(self.got(label, opts, a), want)
                self.assertTrue(asked_mod.answerable({"label": label, "kind": "select", "options": opts}, a, "Acme Corp"))

    def test_a_saved_yes_or_no_never_lands_on_a_statement_that_contradicts_it(self):
        rows = [("Do you not require sponsorship?", ["Yes, I require sponsorship", "No, I do not require sponsorship"], "Yes"),
                ("Will you require sponsorship?", ["Yes, I do not need it", "No, I need it"], "No"),
                ("Will you require sponsorship?", ["Yes, I do not need it", "No, I need it"], "Yes")]
        for label, opts, saved in rows:
            with self.subTest(label=label, saved=saved):
                self.assertIsNone(self.got(label, opts, self.free(rules=[self.rule(label, saved)])))


class DeclaredProfiles(Profiles):
    def visa(self):
        return self.answers(country="United States", city="Seattle", authorized_to_work=True, needs_sponsorship=True,
                            work_status="United States: work visa", needs_sponsorship_in="United States", work_authorised_in="")

    def resident(self):
        return self.answers(country="United States", city="Seattle", authorized_to_work=True, needs_sponsorship=False,
                            work_status="United States: permanent resident")

    def citizen(self):
        return self.answers(country="India", authorized_to_work=True, needs_sponsorship=False, work_status="India: citizen",
                            work_authorised_in="India")

    def everyone(self):
        return (self.free(), self.needs(), self.visa(), self.resident(), self.citizen())


class Parentheticals(DeclaredProfiles):
    def test_a_parenthetical_that_says_more_than_a_visa_type_goes_to_the_person(self):
        for label in ("Are you authorized to work in the United States (i.e. without any visa sponsorship now or in the future)?",
                      "Are you authorized to work in the United States (i.e., not requiring sponsorship)?",
                      "Are you authorized to work here (e.g. in the United States or Canada)?",
                      "Do you require sponsorship (e.g. to work in the United States)?",
                      "Are you authorized to work in India (i.e. not on a dependent visa)?",
                      "Do you require sponsorship (i.e., H-1B transfer)?", "Do you not require sponsorship (now or in the future)?",
                      "Are you authorized to work in India (for example, as a citizen)?"):
            for opts, kind in ((YN, "select"), ([], "bool"), (SPONSOR_S, "select")):
                for answers in self.everyone():
                    with self.subTest(label=label, kind=kind, options=opts):
                        self.assert_person_decides(label, opts, answers, kind)

    def test_a_parenthetical_naming_only_visa_types_is_read_past_as_a_question_about_the_united_states(self):
        for label in ("Will you now or in the future require sponsorship for employment visa status (e.g. H-1B visa status)?",
                      "Do you require sponsorship (e.g. OPT, CPT, F-1, J-1, L-1)?"):
            with self.subTest(label=label):
                self.assertEqual(self.got(label, YN, self.needs()), "Yes")
                self.assert_person_decides(label, YN, self.free())
        self.assert_person_decides("Do you require sponsorship (e.g., H-1B, TN, E-3, or O-1) to work in India?", YN, self.free())


LONG_FORMS = [("the United States of America", "United States"), ("the U.S.A.", "United States"), ("the USA", "United States"),
              ("the U.S.", "United States"), ("the US", "United States"),
              ("the United Kingdom of Great Britain and Northern Ireland", "United Kingdom"), ("the Republic of India", "India"),
              ("the Republic of Ireland", "Ireland"), ("the Commonwealth of Australia", "Australia"),
              ("the Kingdom of the Netherlands", "Netherlands"), ("the People's Republic of China", "China"),
              ("the Federal Republic of Germany", "Germany"), ("the United Arab Emirates", "United Arab Emirates")]


class CountryNames(DeclaredProfiles):
    def test_a_long_country_name_is_one_country(self):
        for form, short in LONG_FORMS:
            home = self.answers(country=short, authorized_to_work=True, needs_sponsorship=False)
            other = self.answers(country="Canada" if short != "Canada" else "India", authorized_to_work=True, needs_sponsorship=False)
            for label, want in ((f"Are you legally authorized to work in {form}?", "Yes"),
                                (f"Do you require sponsorship to work in {form}?", "No")):
                with self.subTest(label=label):
                    self.assertEqual(self.got(label, YN, home), want)
                    self.assert_person_decides(label, YN, other)


class MoreWordings(DeclaredProfiles):
    def test_more_plain_wordings_of_the_same_two_facts_are_answered(self):
        rows = [("Sponsorship required?", "No", "Yes"), ("Visa sponsorship required?", "No", "Yes"),
                ("Do you require an employment visa sponsorship?", "No", "Yes"), ("Do you require a work visa sponsorship?", "No", "Yes"),
                ("Will you require us to sponsor your visa?", "No", "Yes"),
                ("Will you now or in the future require us to sponsor you?", "No", "Yes"),
                ("Do you need sponsorship for a work permit?", "No", "Yes"), ("Do you need sponsorship for a work visa?", "No", "Yes"),
                ("Would you require sponsorship?", "No", "Yes"),
                ("Will you require visa sponsorship to work for us in India, now or at any time in the future?", "No", None),
                ("Are you authorized to work in India lawfully?", "Yes", None), ("Are you authorized to work in India legally?", "Yes", None),
                ("Are you authorized to work in India? Yes/No", "Yes", None), ("Are you authorized to work in India yes or no", "Yes", None),
                ("Are you authorized to work in the US? yes or no", None, "No"),
                ("Are you legally authorized to work in this country?", "Yes", "No"),   # the job is in the profile country
                ("Are you authorized to work in the US?", None, "No"),
                ("Are you legally authorized to work for any employer?", "Yes", "No"),
                ("Can you work in India without sponsorship?", "Yes", None)]
        for label, free, needs in rows:
            for answers, want in ((self.free(), free), (self.needs(), needs)):
                with self.subTest(label=label, want=want):
                    self.assertEqual(self.got(label, YN, answers), want)

    def test_these_stay_with_the_person(self):
        # "the country in which this role is based" left this list: it is the job's country, now known (tests above).
        for label in ("Are you authorised to work in India on a full-time basis?", "Do you hold a valid work permit?",
                      "Are you authorized to work in India? Note: we do not sponsor.", "Do you require sponsorship? If yes, which visa?",
                      "Yes/No: are you authorized to work in India?", "Are you authorized to work in India, yes or no, please?",
                      "Did you require sponsorship?", "Did you work in India without sponsorship?", "Didn't you need sponsorship?",
                      "Did you not require sponsorship?", "Would you work in India without sponsorship?",
                      "Would you be able to work in India without sponsorship?",
                      "Do you work in the United States without sponsorship?", "Are you not authorized to work in India without sponsorship?",
                      "Are you not a work authorization status?", "Do you require sponsorship \u043d\u0435\u0442?"):
            for opts, kind in ((YN, "select"), ([], "bool"), (SPONSOR_S, "select"),
                               (["I am a citizen", "I am a permanent resident", "I hold a work visa", "I require sponsorship"], "select")):
                for answers in self.everyone():
                    with self.subTest(label=label, kind=kind, options=opts):
                        self.assert_person_decides(label, opts, answers, kind)


class OptionsAreChecked(DeclaredProfiles):
    def test_a_yes_or_no_followed_by_a_status_goes_to_the_person(self):
        rows = [("Do you require sponsorship to work in the United States?", ["Yes", "No, I am a U.S. citizen"]),
                ("Do you require sponsorship to work in the United States?", ["Yes", "No, I am a green card holder"]),
                ("Are you authorized to work in the United States?", ["Yes, I am a U.S. citizen", "No"]),
                ("Are you authorized to work in the United States?", ["Yes, I have a green card", "No"]),
                ("Are you authorized to work in the United States?", ["Yes - permanent resident", "No"]),
                ("Do you require sponsorship?", ["Yes, I need H-1B sponsorship", "No, I have a green card"]),
                ("Do you require sponsorship?", ["Yes", "No - I am a citizen"]),
                ("Are you authorized to work in India?", ["Yes, as a citizen", "No"]),
                ("Do you now or will you in the future require immigration sponsorship to work in Singapore?",
                 ["No, I'm a Singapore Citizen.", "No, I'm a Permanent resident.", "Yes, I will require sponsorship"]),
                ("Do you require sponsorship?", ["I am a citizen", "I am a permanent resident", "I hold a work visa", "I require sponsorship"])]
        for label, opts in rows:
            for answers in self.everyone():
                with self.subTest(label=label, options=opts):
                    self.assert_person_decides(label, opts, answers)

    def test_a_status_question_uses_the_declared_status_only(self):
        label, opts = "What is your work authorization status in the United States?", ["U.S. citizen", "Green card holder", "Other"]
        self.assertEqual(self.got(label, opts, self.resident()), "Green card holder")
        self.assert_person_decides(label, opts, self.needs())
        self.assert_person_decides("What is your work authorization status?", ["Yes, I am a U.S. citizen", "No"], self.resident())

    def test_an_option_naming_another_country_or_a_city_goes_to_the_person(self):
        us_auth = ["Yes, I am authorized to work in the US", "No, I am not authorized to work in the US"]
        us_sp = ["Yes, I will require sponsorship to work in the US", "No, I will not require sponsorship to work in the US"]
        for label, opts in (("Are you legally authorized to work?", us_auth), ("Do you require sponsorship?", us_sp),
                            ("Are you authorized to work in India?", ["Yes, I am authorized to work in the United States", "No"]),
                            ("Are you authorized to work in India?", ["Yes, in Bengaluru", "No"])):
            for answers in (self.free(), self.citizen()):
                with self.subTest(label=label, options=opts):
                    self.assert_person_decides(label, opts, answers)
        self.assertEqual(self.got("Are you legally authorized to work?", us_auth, self.needs()), us_auth[1])
        self.assertEqual(self.got("Do you require sponsorship?", us_sp, self.needs()), us_sp[0])
        self.assertEqual(self.got("Are you authorized to work in India?",
                                  ["Yes, I am authorized to work in India", "No, I am not authorized to work in India"], self.free()),
                         "Yes, I am authorized to work in India")


class StricterReadings(DeclaredProfiles):
    def undeclared(self):
        return self.answers(country="United States", authorized_to_work=True, needs_sponsorship=False, work_authorised_in="United States")

    def test_a_visa_type_named_outside_a_parenthetical_goes_to_the_person(self):
        for label in ("Do you require H-1B sponsorship?", "Do you require H1B sponsorship?", "Do you require H-1B visa sponsorship?",
                      "Do you require an H-1B visa sponsorship?"):
            for answers in self.everyone():
                with self.subTest(label=label):
                    self.assert_person_decides(label, YN, answers)

    def test_a_visa_type_in_a_parenthetical_means_the_united_states(self):
        for label in ("Sponsorship required (H-1B)?", "Do you require sponsorship (H-1B, TN or OPT)?", "Do you require sponsorship (H-1B/TN)?",
                      "Do you require sponsorship (OPT)?", "Do you require sponsorship (TN visa)?"):
            with self.subTest(label=label):
                self.assert_person_decides(label, YN, self.free())
                self.assert_person_decides(label, YN, self.citizen())
        for answers in self.everyone():
            self.assert_person_decides("Do you require sponsorship (not H-1B)?", YN, answers)

    def test_an_upper_case_us_is_the_country_or_goes_to_the_person(self):
        for label in ("Visa sponsorship required for US?", "Sponsorship required for US?", "Do you require sponsorship for US?"):
            with self.subTest(label=label):
                self.assert_person_decides(label, YN, self.free())
                self.assertEqual(self.got(label, YN, self.needs()), "Yes")
        for label in ("Will you require US to sponsor your visa?", "Do you require US sponsorship?",
                      "WILL YOU REQUIRE SPONSORSHIP TO WORK IN THE US?", "DO YOU REQUIRE SPONSORSHIP (US)?"):
            for answers in self.everyone():
                with self.subTest(label=label):
                    self.assert_person_decides(label, YN, answers)
        self.assertEqual(self.got("Will you require us to sponsor your visa?", YN, self.free()), "No")
        self.assertEqual(self.got("Will you require us to sponsor your visa?", YN, self.needs()), "Yes")

    def test_a_statement_with_words_the_grammar_does_not_know_goes_to_the_person(self):
        label = "Are you authorized to work in the United States?"
        for yes in ("Yes, I am a U.S. person", "Yes, as a protected individual", "Yes, naturalized",
                    "Yes, with an employment authorization document", "Yes, as an asylee", "Yes, under DACA", "Yes, on an O-1",
                    "Yes, on E-3", "Yes, through CPT", "Yes, temporarily", "Yes, but only for my current employer",
                    "Yes, for a limited time", "I am authorized to work in the United States for any employer"):
            for answers in (self.resident(), self.visa(), self.undeclared(), self.needs(),
                            self.answers(country="United States", work_status="United States: citizen", authorized_to_work=True,
                                         needs_sponsorship=False)):
                with self.subTest(option=yes):
                    self.assert_person_decides(label, [yes, "No"], answers)
        for yes in ("Yes, O-1 visa", "Yes, immigrant petition", "Yes, in the future"):
            with self.subTest(option=yes):
                self.assert_person_decides("Do you require sponsorship?", [yes, "No"], self.needs())

    def test_known_statements_are_still_answered(self):
        label = "Are you authorized to work in the United States?"
        for opts, want in ((["I am authorized to work in the United States", "I am not authorized"], "I am not authorized"),
                           (["I am authorized to work in the United States of America",
                             "I am not authorized to work in the United States of America"],
                            "I am not authorized to work in the United States of America"),
                           (["Yes, I am authorized to work in the US", "No, I am not authorized to work in the US"],
                            "No, I am not authorized to work in the US")):
            with self.subTest(options=opts):
                self.assertEqual(self.got(label, opts, self.needs()), want)
        self.assertEqual(self.got("Will you require sponsorship to work in the US?", ["Yes, now", "Not now, but in the future", "No, never"],
                                  self.undeclared()), "No, never")

    def test_other_widenings_stay_closed(self):
        self.assert_person_decides("Are you authorized to work in the United States?", ["Yes", "No", "EAD"], self.undeclared())
        self.assert_person_decides("Could you work in India without sponsorship?", YN, self.free())
        for answers in (self.resident(), self.citizen()):
            self.assert_person_decides("What is your work authorization status?", ["Citizen", "Permanent resident", "Work visa"], answers,
                                       "multiselect")

    def test_a_visa_type_parenthetical_is_read_quickly(self):
        for unit in ("tn visa status ", "opt visa status ", "h1b visa status ", "tn visa status, ", "e3 visa status ", "o1 visa status/"):
            for size in (299, 20000):
                label = ("Do you require sponsorship (" + unit * (size // len(unit) + 1))[:size]
                with self.subTest(unit=unit, size=size):
                    start = time.perf_counter()
                    resolver._wa_read(label)
                    resolve_scored(Question(label=label, required=True, kind="select", name="q", options=YN), self.needs())
                    self.assertLess(time.perf_counter() - start, 0.25)
