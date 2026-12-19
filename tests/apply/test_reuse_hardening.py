"""Remembered answers stay with their own question: skill experience only for a known tool or skill, rules saved for a label
answer only that whole label, generic follow-ups ("If yes, please explain") are never shared or remembered, rules the person saved
come before learned ones, approved answers are never evicted, and hostile labels cannot stall the resolver."""
from __future__ import annotations

import time
import unittest
from unittest import mock

from jobwatch.apply import answers as A
from jobwatch.apply import resolver
from jobwatch.apply.forms import Question
from jobwatch.ext import learn as L
from jobwatch.ext import questions as Q

YN = ["Yes", "No"]

SENSITIVE_OBJECTS = [
    "cocaine", "heroin", "opioids", "opiates", "steroids", "narcotics", "methamphetamine", "meth", "tobacco", "nicotine", "alcohol",
    "LSD", "ecstasy", "MDMA", "psychedelics", "ketamine", "vapes", "vaping", "amphetamines", "benzodiazepines", "fentanyl", "crack",
    "painkillers", "ADHD", "autism", "depression", "anxiety", "dyslexia", "epilepsy", "chemotherapy", "pregnancy", "miscarriage",
    "abortion", "HIV", "AIDS", "cancer", "diabetes", "schizophrenia", "bipolar", "PTSD", "OCD", "dementia", "homelessness",
    "bankruptcy", "foreclosure", "unionizing", "unionization", "discrimination", "harassment", "incarceration", "rehab",
    "alcoholism", "addiction", "gambling", "deportation", "asylum", "refugees", "menopause", "transitioning", "strikes",
    "picketing", "whistleblowing", "sobriety", "therapy", "counselling", "divorce", "adoption", "fertility", "IVF", "surrogacy",
    "Islam", "Christianity", "Hinduism", "Judaism", "Sharia", "the Quran", "Zionism", "Scientology", "socialism", "Marxism", "Wicca",
    "Buddhism", "Sikhism", "atheism", "Catholicism", "Mormonism", "fascism", "anarchism", "feminism", "lobbying", "activism",
    "protests", "Hebrew", "German", "Arabic", "Urdu", "Yiddish", "Spanish", "Mandarin",
]
SENSITIVE_FRAMES = ["Have you used {}?", "Experience with {}", "Knowledge of {}", "Familiar with {}", "Familiarity with {}",
                    "Proficiency in {}", "Expertise in {}", "Do you have experience with {}?", "Are you proficient in {}?"]

SKILLS = [
    "Python", "Java", "JavaScript", "TypeScript", "Go", "Rust", "C", "C++", "C#", "F#", "Ruby", "PHP", "Kotlin", "Swift", "Scala",
    "R", "SQL", "Bash", "React", "Angular", "Vue", "Django", "Flask", "Spring", "Rails", "Node.js", "PostgreSQL", "MySQL",
    "MongoDB", "Redis", "AWS", "GCP", "Azure", "Docker", "Kubernetes", "Terraform", "Ansible", "Jenkins", "Git", "Linux", "Kafka",
    "Spark", "Airflow", "Pandas", "NumPy", "PyTorch", "TensorFlow", "scikit-learn", "Selenium", "Cypress", "Jest", "Pytest",
    "Playwright", "Figma", "Sketch", "Photoshop", "Agile", "Scrum", "Kanban", "GraphQL", "Tableau", "Excel", "Salesforce",
    "python3", "ES6", "HTML5", "Snowflake", "Elasticsearch", "machine learning", "Spring Boot", "React Native", "Google Cloud",
    "GitHub Actions", "Ruby on Rails",
]
SKILL_FRAMES = ["Do you have experience with {}?", "Have you used {}?", "Proficiency in {}", "Are you familiar with {}?",
                "Knowledge of {}"]


def q(label, kind="select", options=None):
    return Question(label=label, required=True, kind=kind, name="x", options=list(YN if options is None and kind == "select"
                                                                                 else options or []))


def cls(question, company="Acme Corp"):
    return resolver._reuse_class(question, resolver._norm_label(question.label), company)


def learned(label, answer, kind="select", options=None, company="Globex"):
    opts = YN if options is None and kind == "select" else options or []
    return {"match": A.label_regex(label), "answer": answer, "kind": kind, "options": A.option_key(opts) if opts else [],
            "label": label, "company": company, "learned": "2026-12-01"}


def person(label, answer, kind="select", **extra):
    return dict({"match": A.label_regex(label), "answer": answer, "kind": kind}, **extra)


def value(question, rules, company="Initech"):
    f = resolver.resolve(question, {"rules": rules}, company)
    return None if f is None else (f.option if f.option is not None else f.value)


class Store:
    """answers.load_answers / save_answers on a dict, for add_rule / add_pending / resolve_pending."""

    def __init__(self, test):
        self.a = A.default_answers()
        for name, fn in (("load_answers", self.load), ("save_answers", self.save)):
            p = mock.patch.object(A, name, fn)
            p.start()
            test.addCleanup(p.stop)

    def load(self):
        return {k: (list(v) if isinstance(v, list) else v) for k, v in self.a.items()}

    def save(self, a):
        self.a = a


class SkillExperienceNeedsAKnownTool(unittest.TestCase):
    def test_the_tables_are_big_enough(self):
        self.assertGreaterEqual(len(SENSITIVE_OBJECTS), 80)
        self.assertGreaterEqual(len(SKILLS), 40)

    def test_a_sensitive_object_is_never_skill_experience(self):
        for obj in SENSITIVE_OBJECTS:
            for frame in SENSITIVE_FRAMES:
                label = frame.format(obj)
                with self.subTest(label=label):
                    self.assertEqual(resolver._plain_concept(label), "")
                    self.assertNotEqual(cls(q(label)), "plain")
                    self.assertNotEqual(cls(q(label, "text")), "plain")
                    self.assertTrue(resolver.learn_block(q(label), "Acme Corp"))
                    self.assertTrue(resolver.learn_block(q(label, "text"), "Acme Corp"))

    def test_a_known_tool_or_skill_stays_plain(self):
        for obj in SKILLS:
            for frame in SKILL_FRAMES:
                label = frame.format(obj)
                with self.subTest(label=label):
                    self.assertEqual(resolver._plain_concept(label), "skill experience")
                    self.assertEqual(cls(q(label)), "plain")
                    self.assertEqual(resolver.learn_block(q(label), "Acme Corp"), "")

    def test_a_versioned_or_symbol_token_counts_as_a_tool_and_a_plain_word_does_not(self):
        for label in ("Experience with Vue3", "Experience with EC2", "Have you used S3?", "Proficiency in J#"):
            with self.subTest(label=label):
                self.assertEqual(resolver._plain_concept(label), "skill experience")
        for label in ("Experience with sharp", "Experience with 1000", "Have you used plusplus?", "Experience with zzz"):
            with self.subTest(label=label):
                self.assertEqual(resolver._plain_concept(label), "")

    def test_a_spoken_language_is_the_languages_concept_only(self):
        for label in ("Proficiency in Hebrew", "Knowledge of German", "Experience with Arabic", "Have you used Spanish?"):
            with self.subTest(label=label):
                self.assertNotEqual(resolver._plain_concept(label), "skill experience")
        self.assertEqual(resolver._plain_concept("Languages spoken"), "languages")

    def test_a_typed_answer_about_drugs_or_health_is_never_learned_or_carried_to_another_employer(self):
        for label, other in (("Have you used cocaine?", "Used cocaine"),
                             ("Experience with depression", "Do you have experience with depression?"),
                             ("Knowledge of Islam", "Do you have knowledge of Islam?")):
            with self.subTest(label=label):
                got, skipped = L.candidates({"company": "Globex"}, {"answers": [{"label": label, "kind": "radio", "options": YN,
                                                                                  "values": ["No"]}]}, {"rules": []})
                self.assertEqual(got, [])
                self.assertTrue(skipped)
                self.assertIsNone(value(q(other), [learned(label, "No")]))
                self.assertIsNone(value(q(label), [learned(label, "No")]))

    def test_a_typed_skill_answer_is_still_learned_and_reused(self):
        got, _skipped = L.candidates({"company": "Globex"}, {"answers": [{"label": "Have you used Kubernetes?", "kind": "radio",
                                                                           "options": YN, "values": ["Yes"]}]}, {"rules": []})
        self.assertEqual([c["answer"] for c in got], ["Yes"])
        self.assertEqual(value(q("Do you have experience with Kubernetes?"), [learned("Do you have experience with Kubernetes", "Yes")]),
                         "Yes")


SUBSTRING_CASES = [
    ("Age", "34", "text", "Expected wage", "text", []),
    ("Age", "34", "text", "Languages", "text", []),
    ("Age", "34", "text", "Percentage of time you can travel", "text", []),
    ("Travel", True, "bool", "Have you travelled to Iran, Cuba, Syria or North Korea in the last 5 years?", "select", YN),
    ("Travel", "Yes", "select", "Have you travelled to Iran, Cuba, Syria or North Korea in the last 5 years?", "select", YN),
    ("Travel", "Yes", "select", "Have you travelled to Iran, Cuba, Syria or North Korea in the last 5 years?", "bool", []),
    ("Relocation", "Yes", "select", "Do you require relocation assistance and visa sponsorship?", "select", YN),
    ("Full-time", "Yes", "select", "Are you a full-time student on an F-1 visa?", "select", YN),
    ("Full-time", True, "bool", "Are you a full-time student on an F-1 visa?", "checkbox", []),
    ("Name", "Test User", "text", "Name of any relative employed by us", "text", []),
    ("Name", "Test User", "text", "Name of your current manager", "text", []),
    ("Name", "Test User", "text", "Full name as signature", "text", []),
    ("Languages", "English", "text", "Languages spoken at home by your parents", "text", []),
    ("Overtime", "Yes", "select", "Have you ever been disciplined for refusing overtime?", "select", YN),
    ("Shift", "Yes", "select", "Will your shift pattern be affected by a medical condition?", "select", YN),
    ("Notice period", "30 days", "text", "Notice period restrictions in your current contract", "text", []),
]


class RulesSavedForALabelAnswerOnlyThatLabel(unittest.TestCase):
    def saved(self, label, answer, kind, options=None):
        store = Store(self)
        A.add_rule(A.label_regex(label), answer, kind, options=options, exact=True)
        return store.a["rules"]

    def test_add_rule_marks_a_rule_saved_for_a_label(self):
        rules = self.saved("Age", "34", "text")
        self.assertEqual(rules, [{"match": "age", "answer": "34", "kind": "text", "exact": True}])

    def test_a_saved_label_never_answers_a_longer_question_that_contains_it(self):
        for label, answer, kind, other, okind, oopts in SUBSTRING_CASES:
            with self.subTest(label=label, other=other, kind=okind):
                rules = self.saved(label, answer, kind)
                self.assertIsNone(value(q(other, okind, oopts), rules))

    def test_a_saved_label_still_answers_its_own_wording_with_marks_and_punctuation(self):
        rules = self.saved("Age", "34", "text")
        for label in ("Age", "Age *", "age:", "Age (optional)", "AGE?", "* Age", "Age (required)"):
            with self.subTest(label=label):
                self.assertEqual(value(q(label, "text"), rules), "34")
        rules = self.saved("Do you require relocation assistance?", "No", "select")
        self.assertEqual(value(q("Do you require relocation assistance? *"), rules), "No")
        self.assertIsNone(value(q("Do you require relocation assistance and visa sponsorship?"), rules))

    def test_the_per_job_extra_rules_of_needs_you_are_marked_too(self):
        from jobwatch.web.routes import needs
        self.assertIn("exact", needs._job_rule("Age", "34", "text"))
        self.assertIsNone(value(q("Expected wage", "text"), [needs._job_rule("Age", "34", "text")]))
        self.assertEqual(value(q("Age *", "text"), [needs._job_rule("Age", "34", "text")]), "34")

    def test_an_old_multi_word_label_rule_without_the_mark_answers_its_whole_label_only(self):
        old = person("Are you willing to travel", "Yes")
        self.assertEqual(value(q("Are you willing to travel?"), [old]), "Yes")
        self.assertIsNone(value(q("Are you willing to travel to Iran, Cuba or North Korea?"), [old]))

    def test_a_hand_written_pattern_keeps_matching_inside_a_longer_question(self):
        rules = [{"match": "pets", "answer": "No", "kind": "select"}]
        self.assertEqual(value(q("Do you have pets?"), rules), "No")
        rules = [{"match": "notice period", "answer": "30 days", "kind": "text"}]
        self.assertEqual(value(q("What is your notice period in days?", "text"), rules), "30 days")


FOLLOW_UPS = ["If yes, please explain", "If other, please specify", "Please provide details", "Please explain",
              "Other (please specify)", "Additional information", "Anything else?", "Comments", "If so, please describe",
              "If no, why not?", "Please specify", "Please elaborate", "Details", "If applicable, please provide details",
              "Additional comments", "If you answered yes, please explain", "Other", "Is there anything else you would like us to know?"]
NOT_FOLLOW_UPS = ["Cover letter", "Why do you want to work here?", "Describe a project you are proud of", "Notice period",
                  "Other languages spoken", "Are you willing to relocate?", "Yes", "Explain your experience with Kubernetes",
                  "Why us", "Why us?", "Why?"]


class FollowUpsStayOnTheirOwnJob(unittest.TestCase):
    def test_the_follow_up_wordings_are_recognised_and_ordinary_questions_are_not(self):
        for label in FOLLOW_UPS:
            with self.subTest(label=label):
                self.assertTrue(resolver.follow_up(label))
        for label in NOT_FOLLOW_UPS + [None, 12, ""]:
            with self.subTest(label=label):
                self.assertFalse(resolver.follow_up(label))

    def test_a_follow_up_is_never_grouped_learned_or_carried_to_another_wording(self):
        for label in FOLLOW_UPS:
            for kind, opts in (("text", []), ("textarea", []), ("select", YN)):
                with self.subTest(label=label, kind=kind):
                    self.assertIsNone(Q.signature({"label": label, "kind": kind, "options": opts}, "Acme Corp"))
                    self.assertEqual(cls(q(label, kind, opts)), "")
                    self.assertTrue(resolver.learn_block(q(label, kind if kind != "textarea" else "text", opts), "Acme Corp"))
        old = person("If yes, please explain", "I was a contractor", "text")
        self.assertIsNone(value(q("If yes, explain", "text"), [old]))

    def test_two_jobs_asking_the_same_follow_up_get_no_shared_group(self):
        job_q = {1: [{"label": "If yes, please explain", "kind": "text", "options": []}],
                 2: [{"label": "If yes, please explain", "kind": "text", "options": []}]}
        store = mock.Mock()
        store.application_events.return_value = []
        jobs = [{"id": 1, "company": "Acme Corp", "app_note": ""}, {"id": 2, "company": "Globex", "app_note": ""}]
        self.assertEqual(Q.groups(store, jobs, {"rules": []}, job_q), [])

    def test_add_rule_refuses_to_remember_a_follow_up_label(self):
        store = Store(self)
        self.assertFalse(A.add_rule(A.label_regex("If yes, please explain"), "x", "text", exact=True))
        self.assertEqual(store.a["rules"], [])
        self.assertTrue(A.add_rule(A.label_regex("Notice period"), "30 days", "text", exact=True))

    def test_cover_letter_and_why_here_behave_as_before(self):
        self.assertEqual(cls(q("Cover letter", "textarea")), "essay")
        self.assertIsNone(Q.signature({"label": "Why do you want to work here?", "kind": "textarea", "options": []}, "Acme Corp"))
        self.assertIsNotNone(Q.signature({"label": "Cover letter", "kind": "textarea", "options": []}, "Acme Corp"))


class PersonRulesComeFirst(unittest.TestCase):
    def test_a_learned_rule_never_overrides_the_persons_rule(self):
        for p in (person("Are you willing to relocate?", "No"), person("Are you willing to relocate?", "No", exact=True)):
            with self.subTest(exact=p.get("exact")):
                self.assertEqual(value(q("Are you willing to relocate?"), [learned("Are you willing to relocate?", "Yes"), p]), "No")
        rules = [learned("Notice period", "30 days", "text"), person("Notice period", "90 days", "text", exact=True)]
        self.assertEqual(value(q("Notice period", "text"), rules), "90 days")

    def test_a_learned_rule_does_not_shadow_the_persons_rule_in_other_words(self):
        rules = [learned("Are you willing to relocate?", "Yes"), person("Willing to relocate", "No", exact=True)]
        self.assertEqual(value(q("Would you be willing to relocate?"), rules), "No")

    def test_saving_an_answer_replaces_a_learned_rule_for_the_same_question_whatever_its_options(self):
        store = Store(self)
        store.a["rules"] = [learned("Are you willing to relocate?", "Yes"),
                            learned("Are you willing to relocate?", "Yes", options=["Yes", "No", "Maybe"]),
                            learned("Notice period", "30 days", "text")]
        A.add_rule(A.label_regex("Are you willing to relocate?"), "No", "select", exact=True)
        self.assertEqual([(r.get("label"), r["answer"]) for r in store.a["rules"]],
                         [("Notice period", "30 days"), (None, "No")])


class ApprovedAnswersAreNeverEvicted(unittest.TestCase):
    def test_an_approved_answer_survives_more_than_the_learned_cap(self):
        store = Store(self)
        A.add_pending([dict(learned("Preferred shift", "Night", options=["Day", "Night"]), pending=True)])
        self.assertTrue(A.resolve_pending(0, True))
        approved = [r for r in store.a["rules"] if r.get("answer") == "Night"]
        self.assertEqual(len(approved), 1)
        self.assertNotIn("learned", approved[0])
        A.add_pending([learned("Question %d" % i, "a", "text") for i in range(A.MAX_LEARNED + 5)])
        rules = store.a["rules"]
        self.assertEqual(sum(1 for r in rules if r.get("learned")), A.MAX_LEARNED)
        self.assertEqual([r["answer"] for r in rules if r.get("label") == "Preferred shift"], ["Night"])
        self.assertEqual(value(q("Preferred shift", "select", ["Day", "Night"]), rules), "Night")


def _tokens():
    return ["job posting ", "job opening or ", "profile url ", "portfolio website or ", "remote or hybrid ", "full time or ",
            "experience ", "experience with ", "night shifts ", "name ", "or ", "and ", "a ", "(optional) ", "e.g. ", "# ", "& ",
            "/ ", "'s ", "how did you hear ", "where did you find ", "linkedin ", "languages spoken ", "notice period ",
            "start date ", "willing to ", "travel up to 25% ", "driving licence ", "class b ", "highest degree ", "university ",
            "years of experience ", "preferred method of contact ", "employment type ", "contract ", "used python ",
            "terminat ", "sign ", "union ", "background check ", "record ", "race ", "gender ", "describe ", "rate yourself ",
            "why ", "explain ", "if yes ", "please specify ", "other ", "salary ", "visa ", "sponsor ", "citizen ", "passport number ",
            "attest ", "consent ", "1 2 3 ", "us ", "the us ", "u.s. ", "acme ", "a" * 50 + " ", "x", "? ", "- ", "* ", "  "]


class HostileLabelsFinishQuickly(unittest.TestCase):
    LIMIT_S = 0.05

    def labels(self):
        for t in _tokens():
            for size in (290, 5000):
                for head in ("", "How did you hear about "):
                    yield (head + t * (size // max(1, len(t)) + 1))[:size]

    def test_every_check_on_a_hostile_label_finishes_in_time(self):
        bank = {"rules": [learned("How did you hear about us?", "LinkedIn", "text"), person("Notice period", "30 days", "text",
                                                                                           exact=True),
                          {"match": "pets", "answer": "No", "kind": "select"}], "city": "Pune"}
        slow = []
        for label in self.labels():
            for kind in ("text", "select"):
                question = q(label, kind)
                for name, fn in (("plain", lambda: resolver._plain_concept(label)),
                                 ("reuse", lambda: cls(question)),
                                 ("learn", lambda: resolver.learn_block(question, "Acme Corp")),
                                 ("resolve", lambda: resolver.resolve(question, bank, "Acme Corp"))):
                    t = time.perf_counter()
                    fn()
                    dt = time.perf_counter() - t
                    if dt >= self.LIMIT_S:
                        slow.append((name, kind, label[:40], len(label), round(dt, 3)))
        self.assertEqual(slow, [])

    def test_no_concept_pattern_backtracks_on_repeated_words_even_without_the_length_cap(self):
        slow = []
        for head, words in (("how hear", " job posting"), ("how hear", " job opening or"), ("how hear", " position or job ad"),
                            ("linkedin", " profile url"), ("linkedin", " or portfolio website"), ("remote", " or hybrid"),
                            ("fulltime", " or contract"), ("experience", " python"), ("preferred", " name"),
                            ("notice", " period"), ("prefer contacted", " email or phone")):
            text = head + words * (500 // len(words)) + " zzz"
            for concept, rx in resolver._PLAIN_RXS:
                t = time.perf_counter()
                rx.fullmatch(text)
                if time.perf_counter() - t >= self.LIMIT_S:
                    slow.append((concept, head, words))
        self.assertEqual(slow, [])

    def test_a_long_label_is_never_plain(self):
        self.assertEqual(resolver._plain_concept("How did you hear about " + "job posting " * 24 + "zzz"), "")
        self.assertEqual(resolver._plain_concept("How did you hear about the " + "job " * 20), "")
        self.assertEqual(resolver._plain_concept("How did you hear about this job posting?"), "how you heard")
        self.assertEqual(resolver._plain_concept("How did you hear about the job opening or job ad?"), "how you heard")


class NonStringLabels(unittest.TestCase):
    def test_reuse_class_and_signature_take_any_label(self):
        for bad in (None, b"Religion", 12, ["Age"], 3.5):
            with self.subTest(label=bad):
                self.assertEqual(resolver._reuse_class(Question(label="x", required=False, kind="text"), bad), "")
                self.assertEqual(resolver._reuse_class(Question(label=bad, required=False, kind="text"), bad), "")
                sig = Q.signature({"label": bad, "kind": "text"}, "Acme Corp")
                self.assertTrue(sig is None or sig[0][0] == "exact")


if __name__ == "__main__":
    unittest.main()
