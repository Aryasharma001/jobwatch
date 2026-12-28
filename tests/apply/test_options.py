"""Option matching with polarity, vocabularies and the confidence ladder (apply/options.py), and the resolver using it."""
from __future__ import annotations

import unittest

from jobwatch.apply import options, resolver
from tests.apply._common import HomeTestCase

POLARITY = [
    ("Yes", "yes"), ("No", "no"), ("Yes, I will", "yes"), ("No, I will not", "no"),
    ("I do not require sponsorship", "no"), ("I will require sponsorship", "yes"), ("I require sponsorship", "yes"),
    ("Decline to answer", "decline"), ("I prefer not to say", "decline"), ("I don't wish to answer", "decline"),
    ("I do not want to answer", "decline"), ("Not applicable", None), ("N/A", None), ("Not sure", None), ("Maybe", None),
    ("I am authorized to work without sponsorship", "no"), ("Yes - I am a US citizen", "yes"),
    ("No, I have never worked here", "no"), ("I have never been employed by Acme Corp", "no"), ("I currently work here", "yes"),
    ("Prefer not to disclose", "decline"), ("None", "no"), ("I am not authorized", "no"),
    ("I would need sponsorship in the future but not now", None), ("Agree", "yes"), ("Disagree", "no"),
    ("Not at this time", "no"), ("True", "yes"), ("False", "no"), ("I'm willing to relocate", "yes"),
    ("I can't relocate", "no"), ("Yes, but only remotely", "yes"), ("Other", None), ("I do not want to relocate", "no"),
]

SPONSOR_Q = "Will you now or in the future require visa sponsorship?"
AUTH_Q = "Are you legally authorized to work in the United States?"
BOOL = [
    (True, ["Yes", "No"], "", "Yes"), (False, ["Yes", "No"], "", "No"),
    (True, ["Yes, I will", "No, I will not"], "", "Yes, I will"), (False, ["Yes, I will", "No, I will not"], "", "No, I will not"),
    (True, ["I do not require sponsorship", "I will require sponsorship"], SPONSOR_Q, "I will require sponsorship"),
    (False, ["I do not require sponsorship", "I will require sponsorship"], SPONSOR_Q, "I do not require sponsorship"),
    (True, ["Yes", "No", "Decline to answer"], "", "Yes"), (False, ["Decline to answer", "No"], "", "No"),
    (True, ["Decline to answer", "Prefer not to say"], "", None), (False, ["Decline to answer", "Prefer not to say"], "", None),
    (True, ["Yes - citizen", "Yes - green card", "No"], AUTH_Q, None), (False, ["Yes - citizen", "Yes - green card", "No"], AUTH_Q, "No"),
    (True, ["I am authorized to work without sponsorship", "I will need sponsorship"], AUTH_Q, None),
    (True, ["I am authorized to work without sponsorship", "I will need sponsorship"], "Do you need sponsorship?",
     "I will need sponsorship"),
    (False, ["I am authorized to work without sponsorship", "I will need sponsorship"], "Do you need sponsorship?",
     "I am authorized to work without sponsorship"),
    (True, ["Not sure", "No"], "", None), (False, ["Not sure", "No"], "", "No"), (True, ["Y", "N"], "", "Y"),
    (False, ["Y", "N"], "", "N"), (True, ["Agree", "Disagree"], "", "Agree"), (False, ["Agree", "Disagree"], "", "Disagree"),
    (True, ["I have read and agree", "I do not agree"], "Do you agree to the terms?", "I have read and agree"),
    (False, ["I currently work here", "I have never worked here"], "Have you worked here before?", "I have never worked here"),
    (True, ["I currently work here", "I have never worked here"], "Have you worked here before?", "I currently work here"),
    (True, ["N/A", "No"], "", None), (False, ["Yes", "No", "N/A"], "", "No"),
]

TEXT = [
    ("United States", ["USA", "Canada"], "USA"), ("USA", ["United States of America", "Canada"], "United States of America"),
    ("India", ["Indian", "Asian", "White"], None), ("India", ["India", "Indian"], "India"),
    ("India", ["India (+91)", "Indonesia (+62)"], "India (+91)"), ("Remote", ["Remote", "Hybrid", "On-site"], "Remote"),
    ("Remote", ["Not remote", "Hybrid"], None), ("Hybrid", ["Hybrid (3 days in office)", "Remote"], "Hybrid (3 days in office)"),
    ("Bachelor's", ["Bachelor's degree", "Master's degree"], "Bachelor's degree"), ("B.Tech Computer Science", ["B.Tech", "M.Tech"], "B.Tech"),
    ("Engineer", ["Engineering", "Sales"], None), ("Software Engineering", ["Engineering, Software", "Data"], "Engineering, Software"),
    ("Computer Science", ["Computer Science and Engineering", "Computer Science"], "Computer Science"),
    ("Computer Science", ["Computer Science and Engineering", "Computer Science (Honours)"], None),
    ("LinkedIn", ["LinkedIn", "LinkedIn Ads"], "LinkedIn"), ("Prefer not to say", ["Male", "Female", "Prefer not to say"], "Prefer not to say"),
    ("Male", ["Female", "Male"], "Male"), ("Female", ["Male", "Female"], "Female"), ("Day", ["Day", "Night", "Day and Night"], "Day"),
    ("Night", ["Day", "Evening"], None), ("Bengaluru", ["Bengaluru, Karnataka, India", "Bengaluru Rural, Karnataka, India"], None),
    ("UK", ["United Kingdom", "Ukraine"], "United Kingdom"), ("Korea", ["South Korea", "North Korea"], None),
    ("Full-time", ["Full time", "Part time"], "Full time"), ("30 days", ["Immediately", "30 days", "60 days"], "30 days"),
    ("Ireland", ["Northern Ireland", "Ireland"], "Ireland"), ("Ireland", ["Northern Ireland", "Republic of Ireland"], "Republic of Ireland"),
    ("English", ["English", "English (Basic)"], "English"), ("Python", ["Python 3", "Java"], "Python 3"),
    ("Spanish", ["Spanish (native)", "Spanish (fluent)"], None), ("Other", ["Other", "Others (please specify)"], "Other"),
    ("Seattle", ["Seattle, WA", "Seattle University"], None), ("Master's", ["Masters", "Master's degree"], "Master's degree"),
    ("Remote", ["Fully remote", "Hybrid"], "Fully remote"), ("Onsite", ["Not onsite", "Onsite only"], "Onsite only"),
]


class Polarity(unittest.TestCase):
    def test_each_option_wording(self):
        for text, want in POLARITY:
            with self.subTest(text=text):
                self.assertEqual(options.polarity(text), want)

    def test_question_asked_the_other_way_round(self):
        self.assertTrue(options.question_negated("Do you not require sponsorship?"))
        self.assertTrue(options.question_negated("Have you never worked for Acme Corp?"))
        self.assertFalse(options.question_negated("Do you require sponsorship?"))
        self.assertFalse(options.question_negated("Are you authorized to work? (not required for interns)"))


class BoolOptions(unittest.TestCase):
    def test_table(self):
        for value, opts, label, want in BOOL:
            with self.subTest(value=value, options=opts, label=label):
                got, sc = options.pick_bool(value, opts, label)
                self.assertEqual(got, want)
                if want is not None:
                    self.assertGreaterEqual(sc, options.HIGH)

    def test_decline_is_never_a_yes_or_no(self):
        for value in (True, False):
            self.assertIsNone(options.pick_bool(value, ["I decline to answer", "Prefer not to say", "Maybe"])[0])


class TextOptions(unittest.TestCase):
    def test_table(self):
        for value, opts, want in TEXT:
            with self.subTest(value=value, options=opts):
                self.assertEqual(options.pick_text(value, opts)[0], want)

    def test_ladder_scores(self):
        self.assertEqual(options.score("India", "India"), 1.0)
        self.assertEqual(options.score("USA", "United States"), 1.0)
        self.assertEqual(options.score("Bachelor", "Bachelor of Science"), 0.9)
        self.assertEqual(options.score("Science", "Bachelor of Science"), 0.85)
        self.assertEqual(options.score("B.Tech Computer Science", "B.Tech"), 0.8)
        self.assertAlmostEqual(options.score("Computer Science Engineering", "Engineering in Computer Science Technology"), 0.6)
        self.assertEqual(options.score("Remote", "Not remote"), 0.0)
        self.assertEqual(options.score("United States", "Canada"), 0.0)
        self.assertEqual(options.score("Male", "Prefer not to say"), 0.0)

    def test_a_tie_is_capped_and_never_chosen(self):
        got, sc = options.pick_text("Spanish", ["Spanish (native)", "Spanish (fluent)"])
        self.assertEqual((got, sc), (None, options.TIE_CAP))

    def test_weak_overlap_is_not_chosen(self):
        got, sc = options.pick_text("Data Engineering", ["Engineering Management and Data Governance", "Design"])
        self.assertIsNone(got)
        self.assertLess(sc, options.ACCEPT)

    def test_bands(self):
        self.assertEqual([options.band(x) for x in (1.0, 0.75, 0.74, 0.55, 0.54, 0.0)],
                         ["high", "high", "review", "review", "blank", "blank"])

    def test_numeric_ranges_still_pick_the_one_band(self):
        self.assertEqual(resolver.pick_option("4", ["0-2 years", "3-5 years", "6+ years"], "years"), "3-5 years")
        self.assertEqual(resolver.pick_option("6", ["0-2 years", "3-5 years", "6+ years"], "years"), "6+ years")
        self.assertEqual(resolver.pick_option("30", ["Immediately", "Less than 30 days", "30-60 days"], "days"), "30-60 days")

    def test_pick_option_keeps_only_confident_picks(self):
        self.assertIsNone(resolver.pick_option("Computer Science Engineering",
                                               ["Engineering in Computer Science Technology", "Design"]))
        self.assertEqual(resolver.pick_option("Remote", ["Not remote", "Remote"]), "Remote")
        self.assertIsNone(resolver.pick_option("Remote", ["Not remote", "Hybrid"]))


class ResolverPolarity(HomeTestCase):
    # The job is in the profile country: a question naming no country is answered only for such a job.
    def q(self, label, kind="select", opts=("Yes", "No"), required=True):
        return {"label": label, "kind": kind, "options": list(opts), "required": required}

    def us(self, **over):
        return self.answers(**dict(dict(country="United States", city="Seattle", authorized_to_work=True), **over))

    def test_sponsorship_is_answered_from_the_profile_whatever_the_option_wording(self):
        opts = ["I do not require sponsorship", "I will require sponsorship"]
        self.assertEqual(resolver.resolve(self.q(SPONSOR_Q, opts=opts), self.us(needs_sponsorship=True), job_country="us").option,
                         "I will require sponsorship")
        self.assertEqual(resolver.resolve(self.q(SPONSOR_Q, opts=opts), self.us(needs_sponsorship=False), job_country="us").option,
                         "I do not require sponsorship")

    def test_working_without_sponsorship_is_the_combined_question(self):
        label = "Are you able to work in the US without sponsorship?"
        self.assertEqual(resolver.resolve(self.q(label), self.us(needs_sponsorship=True)).option, "No")
        self.assertEqual(resolver.resolve(self.q(label), self.us(needs_sponsorship=False)).option, "Yes")
        f = resolver.resolve(self.q("Can you work without visa sponsorship?", kind="bool", opts=()), self.us(needs_sponsorship=True),
                             job_country="us")                 # the job is in the profile country
        self.assertIs(f.value, False)

    def test_a_sponsorship_question_asked_the_other_way_round_with_a_bare_yes_or_no_goes_to_the_person(self):
        for needs in (True, False):
            self.assertIsNone(resolver.resolve(self.q("Do you not require sponsorship?"), self.us(needs_sponsorship=needs)))
        opts = ["I do not require sponsorship", "I will require sponsorship"]
        f = resolver.resolve(self.q("Do you not require sponsorship?", opts=opts), self.us(needs_sponsorship=True), job_country="us")
        self.assertEqual(f.option, "I will require sponsorship")

    def test_a_country_list_is_never_answered_with_an_ethnicity(self):
        self.assertIsNone(resolver.resolve(self.q("Country", opts=["Indian", "Asian", "White"]), self.answers()))
        self.assertIsNone(resolver.resolve(self.q("Country", opts=["Asian (Indian)", "Black", "White", "Hispanic"]), self.answers()))
        self.assertEqual(resolver.resolve(self.q("Country", opts=["India", "Indonesia"]), self.answers()).option, "India")

    def test_work_authorisation_is_never_a_hard_coded_yes(self):
        a = self.us(authorized_to_work=None, needs_sponsorship=None)
        self.assertIsNone(resolver.resolve(self.q(AUTH_Q), a))
        self.assertEqual(resolver.resolve(self.q(AUTH_Q), self.us(authorized_to_work=False)).option, "No")

    def test_exact_options_score_one_and_a_loose_option_is_review(self):
        f = resolver.resolve(self.q("Field of study", opts=["Computer Science", "Design"]), self.answers(field_of_study="Computer Science"))
        self.assertEqual((f.option, f.confidence), ("Computer Science", 1.0))
        loose = self.q("Field of study", opts=["Engineering in Computer Science Technology", "Design"])
        a = self.answers(field_of_study="Computer Science Engineering")
        f = resolver.resolve_scored(loose, a)
        self.assertEqual(f.option, "Engineering in Computer Science Technology")
        self.assertEqual(options.band(f.confidence), "review")
        self.assertIsNone(resolver.resolve(loose, a))

    def test_saved_rule_confidence_includes_the_option_score(self):
        rule = {"match": "favourite tool", "answer": "Python"}
        f = resolver.resolve(self.q("Favourite tool", opts=["Python 3", "Java"]), self.answers(rules=[rule]))
        self.assertEqual(f.option, "Python 3")
        self.assertAlmostEqual(f.confidence, 0.95 * 0.9)


class DialCodes(HomeTestCase):
    def q(self, label, kind="select", opts=()):
        return {"label": label, "kind": kind, "options": list(opts), "required": True}

    def test_the_profile_country_picks_its_dialling_code(self):
        opts = ["United States (+1)", "Canada (+1)", "India (+91)", "Indonesia (+62)"]
        self.assertEqual(resolver.resolve(self.q("Country code", opts=opts), self.answers()).option, "India (+91)")
        self.assertEqual(resolver.resolve(self.q("Phone country code", opts=opts), self.answers(country="Canada")).option, "Canada (+1)")
        self.assertEqual(resolver.resolve(self.q("Dialling code", opts=["+1", "+44", "+91"]), self.answers()).option, "+91")
        self.assertEqual(resolver.resolve(self.q("Country code", kind="text"), self.answers()).value, "+91")

    def test_no_country_or_an_unknown_code_is_no_answer(self):
        self.assertIsNone(resolver.resolve(self.q("Country code", opts=["+1", "+44"]), self.answers()))
        self.assertIsNone(resolver.resolve(self.q("Country code", opts=["+91"]), self.answers(country="")))


class PlanBands(HomeTestCase):
    def plan(self, answers, *questions):
        from jobwatch.apply.forms import Question
        return resolver.build_plan({"source": "greenhouse", "company": "Acme Corp"}, answers,
                                   questions=[Question(**q) for q in questions])

    def test_required_review_answer_is_filled_and_named_for_a_person(self):
        a = self.answers(field_of_study="Computer Science Engineering")
        p = self.plan(a, dict(label="Field of study", required=True, kind="select",
                              options=["Engineering in Computer Science Technology", "Design"], name="fos"))
        self.assertEqual([f.option for f in p.fills], ["Engineering in Computer Science Technology"])
        self.assertEqual([q.label for q in p.missing], ["Field of study"])
        self.assertEqual([f.name for f in p.review], ["fos"])
        self.assertTrue(p.why["Field of study"].startswith(resolver.REVIEW_CATEGORY))
        self.assertFalse(p.ready)

    def test_optional_review_answer_is_left_blank(self):
        a = self.answers(field_of_study="Computer Science Engineering")
        p = self.plan(a, dict(label="Field of study", required=False, kind="select",
                              options=["Engineering in Computer Science Technology", "Design"], name="fos"))
        self.assertEqual((p.fills, p.missing, p.review), ([], [], []))

    def test_high_answers_are_not_review(self):
        p = self.plan(self.answers(), dict(label="Email", required=True, kind="text", name="email"))
        self.assertEqual((len(p.fills), p.missing, p.review), (1, [], []))
        self.assertEqual(p.fills[0].confidence, 1.0)


if __name__ == "__main__":
    unittest.main()
