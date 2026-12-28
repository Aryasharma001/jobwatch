"""Work authorisation and sponsorship asked the other way round ("Do you not require sponsorship?"). A bare Yes / No (or a
checkbox) to such a question goes to the person: which way it is meant is too easy to misread. A statement option ("I do not
require sponsorship") says the fact itself, so it is matched against the unflipped fact; anything that cannot be decided goes to
the person."""
from __future__ import annotations

from jobwatch.apply import options as _opt
from jobwatch.apply.forms import Question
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

YN = ["Yes", "No"]
NEED_S = ["I require sponsorship", "I do not require sponsorship"]
WILL_S = ["I will require sponsorship", "I will not require sponsorship"]
NEED_V = ["I need visa sponsorship", "I do not need visa sponsorship"]
AUTH_S = ["I am authorised to work in India", "I am not authorised to work in India"]
BOTH_S = ["I am authorised to work without sponsorship", "I will need sponsorship"]

# (label, options, answer for a person free to work here, answer for a person who needs sponsorship); None: the person decides.
ROWS = [
    ("Do you require sponsorship?", YN, "No", "Yes"),
    ("Do you require sponsorship?", NEED_S, "I do not require sponsorship", "I require sponsorship"),
    ("Do you not require sponsorship?", YN, None, None),
    ("Do you not require sponsorship?", ["I do not require sponsorship", "I will require sponsorship"],
     "I do not require sponsorship", "I will require sponsorship"),
    ("Will you not need visa sponsorship?", YN, None, None),
    ("Will you not need visa sponsorship?", ["I will not need sponsorship", "I will need sponsorship"],
     "I will not need sponsorship", "I will need sponsorship"),
    ("Will you require sponsorship now or in the future?", YN, "No", "Yes"),
    ("Will you require sponsorship now or in the future?", WILL_S, "I will not require sponsorship", "I will require sponsorship"),
    ("Will you not require sponsorship now or in the future?", YN, None, None),
    ("Will you not require sponsorship now or in the future?", WILL_S, "I will not require sponsorship",
     "I will require sponsorship"),
    ("Do you require visa sponsorship to work in India?", YN, "No", "Yes"),
    ("Do you require visa sponsorship to work in India?", NEED_S, "I do not require sponsorship", "I require sponsorship"),
    ("Do you not require visa sponsorship to work in India?", YN, None, None),
    ("Do you not require visa sponsorship to work in India?", NEED_S, "I do not require sponsorship", "I require sponsorship"),
    ("Don't you need visa sponsorship?", YN, None, None),
    ("Don't you need visa sponsorship?", NEED_V, "I do not need visa sponsorship", "I need visa sponsorship"),
    ("Won't you require sponsorship now or in the future?", YN, None, None),
    ("Won't you require sponsorship now or in the future?", WILL_S, "I will not require sponsorship",
     "I will require sponsorship"),
    ("Don't you need a visa?", YN, None, None),
    ("Don't you need a visa?", ["I need a visa", "I do not need a visa"], None, None),
    ("Are you authorised to work in India?", YN, "Yes", "No"),
    ("Are you authorised to work in India?", AUTH_S, AUTH_S[0], AUTH_S[1]),
    ("Are you not authorised to work in India?", YN, None, None),
    ("Are you not authorised to work in India?", AUTH_S, AUTH_S[0], AUTH_S[1]),
    ("Aren't you authorised to work in India?", YN, None, None),
    ("Aren't you authorised to work in India?", AUTH_S, AUTH_S[0], AUTH_S[1]),
    ("Are you authorised to work in India without sponsorship?", YN, "Yes", "No"),
    ("Are you authorised to work in India without sponsorship?", BOTH_S, None, None),
    ("Are you not authorised to work in India without sponsorship?", YN, None, None),
    ("Are you not authorised to work in India without sponsorship?", BOTH_S, None, None),
    ("Can you work in India without sponsorship?", YN, "Yes", "No"),
    ("Can you work in India without sponsorship?", BOTH_S, None, None),
    ("Can't you work in India without sponsorship?", YN, None, None),
    ("Can't you work in India without sponsorship?", BOTH_S, None, None),
    ("Do you not require sponsorship?", ["Yes, I do not require sponsorship", "No, I require sponsorship"], None, None),
    ("Do you not require sponsorship?", ["Yes, I require sponsorship", "No, I do not require sponsorship"], None, None),
    ("Do you not require sponsorship?", ["Yes", "No", "Prefer not to say"], None, None),
]


def _q(label, opts, name="q"):
    return Question(label=label, required=True, kind="select", name=name, options=list(opts))


class NegatedWorkAuthTests(HomeTestCase):
    def free(self):
        return self.answers(country="India", authorized_to_work=True, needs_sponsorship=False, work_authorised_in="India")

    def needs(self):
        return self.answers(country="India", authorized_to_work=False, needs_sponsorship=True, needs_sponsorship_in="India")

    def test_every_wording_and_option_style(self):
        self.assertGreaterEqual(len({r[0] for r in ROWS}), 12)
        for label, opts, free, needs in ROWS:
            for answers, want in ((self.free(), free), (self.needs(), needs)):
                with self.subTest(label=label, options=opts, want=want):
                    f = resolve_scored(_q(label, opts), answers)
                    got = None if f is None or _opt.band(f.confidence) != "high" else f.option
                    self.assertEqual(got, want)

    def test_a_checkbox_asked_the_other_way_round_goes_to_the_person(self):
        for kind in ("bool", "checkbox"):
            q = Question(label="Do you not require sponsorship?", required=True, kind=kind, name="q")
            self.assertIsNone(resolve_scored(q, self.free()))
            self.assertIsNone(resolve_scored(q, self.needs()))

    def test_a_saved_yes_never_picks_a_statement_for_a_question_asked_the_other_way_round(self):
        rule = {"match": "sponsorship", "answer": "Yes"}
        q = _q("Do you not require sponsorship?", ["I do not require sponsorship", "I will require sponsorship"])
        self.assertIsNone(resolve_scored(q, self.answers(rules=[rule])))
        self.assertIsNone(resolve_scored(_q("Do you not require sponsorship?", YN), self.answers(rules=[rule])),
                          "a hand-written pattern cannot tell which way a negated wording asks")

    def test_a_wrong_statement_never_reaches_the_plan_as_a_high_confidence_fill(self):
        for answers, col in ((self.free(), 2), (self.needs(), 3)):
            qs = [_q(r[0], r[1], name=f"q{i}") for i, r in enumerate(ROWS)]
            plan = build_plan({"company": "Acme Corp"}, answers, questions=qs)
            by_name = {f.name: f for f in plan.fills}
            missing = {q.name for q in plan.missing}
            for i, row in enumerate(ROWS):
                with self.subTest(label=row[0], options=row[1]):
                    f = by_name.get(f"q{i}")
                    if row[col] is None:
                        self.assertIn(f"q{i}", missing, f and f.option)
                    else:
                        self.assertEqual(f.option, row[col])
                        self.assertNotIn(f"q{i}", missing)


# Wordings with a negation the narrow shapes do not cover: the person decides, whatever the option style.
OTHER_NEGATIONS = [
    "Is sponsorship not required for you?", "Is visa sponsorship not needed for this role?",
    "Is it correct that you do not require sponsorship?", "Can you confirm you will not require sponsorship?",
    "Do you currently not require sponsorship?", "Do you require no sponsorship?",
    "Are you unable to work in India without sponsorship?", "Are you ineligible to work in India?",
    "Do you lack the right to work in India?", "Are you without the right to work in India?",
    "No sponsorship is offered. Can you start without it?", "Have you never needed sponsorship?",
    "Do you not require sponsorship, unless you relocate?", "Are you exempt from needing a work permit in India?",
]
SPONSOR_STATEMENTS = ["I will require sponsorship", "I will not require sponsorship"]
# (label, options, kind, free to work, needs sponsorship): clean wordings that must stay answered.
REGRESSION = [
    ("Are you legally authorized to work in India?", YN, "select", "Yes", "No"),
    ("Are you legally authorized to work in India?", [], "bool", True, False),
    ("Are you legally authorized to work in India?", ["I am legally authorized to work in India",
                                                       "I am not legally authorized to work in India"], "select",
     "I am legally authorized to work in India", "I am not legally authorized to work in India"),
    ("Are you authorised to work in the United States?", YN, "select", None, None),
    ("Are you authorised to work in the United States?", AUTH_S, "select", None, None),
    ("Do you require sponsorship?", YN, "select", "No", "Yes"),
    ("Do you require sponsorship?", [], "bool", False, True),
    ("Do you require sponsorship?", NEED_S, "select", "I do not require sponsorship", "I require sponsorship"),
    ("Will you now or in the future require visa sponsorship?", YN, "select", "No", "Yes"),
    ("Will you now or in the future require visa sponsorship?", WILL_S, "select", "I will not require sponsorship",
     "I will require sponsorship"),
    ("Do you need visa sponsorship to work in India?", YN, "select", "No", "Yes"),
    ("Do you need visa sponsorship to work in India?", NEED_V, "select", "I do not need visa sponsorship",
     "I need visa sponsorship"),
    ("Authorized to work here without requiring sponsorship?", YN, "select", "Yes", "No"),
    ("Authorized to work here without requiring sponsorship?", [], "bool", True, False),
    ("Authorized to work here without requiring sponsorship?", BOTH_S, "select", None, None),
    ("Do you not require sponsorship?", YN, "select", None, None),
    ("Do you not require sponsorship?", [], "bool", None, None),
    ("Do you not require sponsorship?", ["I do not require sponsorship", "I will require sponsorship"], "select",
     "I do not require sponsorship", "I will require sponsorship"),
    ("Will you not need visa sponsorship?", YN, "select", None, None),
    ("Will you not need visa sponsorship?", ["I will not need sponsorship", "I will need sponsorship"], "select",
     "I will not need sponsorship", "I will need sponsorship"),
]


class WorkAuthFailsClosed(HomeTestCase):
    free, needs = NegatedWorkAuthTests.free, NegatedWorkAuthTests.needs

    def got(self, label, opts, answers, kind="select"):
        q = Question(label=label, required=True, kind=kind, name="q", options=list(opts))
        f = resolve_scored(q, answers)
        if f is None or _opt.band(f.confidence) != "high":
            return None
        return f.option if kind == "select" else f.value

    def test_other_negated_wordings_go_to_the_person(self):
        for label in OTHER_NEGATIONS:
            for opts, kind in ((YN, "select"), (["True", "False"], "select"), ([], "bool"), ([], "checkbox")):
                for answers in (self.free(), self.needs()):
                    with self.subTest(label=label, options=opts, kind=kind):
                        self.assertIsNone(self.got(label, opts, answers, kind))
                        plan = build_plan({"company": "Acme Corp"}, answers,
                                          questions=[Question(label=label, required=True, kind=kind, name="q", options=list(opts))])
                        self.assertEqual(([f.value for f in plan.fills], [q.name for q in plan.missing]), ([], ["q"]))

    def test_a_sponsorship_fact_never_picks_an_authorisation_statement_and_the_other_way_round(self):
        rows = [("Would you not require a work permit for India?", AUTH_S), ("Do you require sponsorship to work in India?", AUTH_S),
                ("Do you need a work permit to work in India?", AUTH_S), ("Do you require sponsorship?", AUTH_S),
                ("Are you authorised to work in India?", SPONSOR_STATEMENTS),
                ("Are you legally authorized to work in India?", NEED_V)]
        for label, opts in rows:
            for answers in (self.free(), self.needs()):
                with self.subTest(label=label, options=opts):
                    self.assertIsNone(self.got(label, opts, answers))
                    plan = build_plan({"company": "Acme Corp"}, answers, questions=[_q(label, opts)])
                    self.assertEqual(([f.value for f in plan.fills], [q.name for q in plan.missing]), ([], ["q"]))
        self.assertIsNone(self.got("Would you not require a work permit for India?", YN, self.free()))

    def test_a_saved_yes_or_no_never_lands_on_a_statement_it_could_contradict(self):
        exact = {"match": r"do\ you\ not\ require\ sponsorship\?", "answer": "Yes", "exact": True}
        label = "Do you not require sponsorship?"
        for opts in (["Yes, I require sponsorship", "No, I do not require sponsorship"],
                     ["Yes, I do not require sponsorship", "No, I require sponsorship"],
                     ["I do not require sponsorship", "I will require sponsorship"]):
            with self.subTest(options=opts):
                self.assertIsNone(self.got(label, opts, self.answers(rules=[exact])))
        self.assertEqual(self.got(label, YN, self.answers(rules=[exact])), "Yes")
        picked = dict(exact, answer="No, I do not require sponsorship")
        self.assertEqual(self.got(label, ["Yes, I require sponsorship", "No, I do not require sponsorship"],
                                  self.answers(rules=[picked])), "No, I do not require sponsorship")
        pattern = {"match": "sponsorship", "answer": "No"}
        self.assertIsNone(self.got("Is sponsorship not required for you?", YN, self.answers(rules=[pattern])))
        self.assertIsNone(self.got("Do you not require sponsorship?", YN, self.answers(rules=[pattern])))
        self.assertEqual(self.got("Do you require sponsorship?", YN, self.answers(rules=[pattern])), "No")
        self.assertEqual(self.got("Do you require sponsorship?", ["Yes, I require sponsorship", "No, I do not require sponsorship"],
                                  self.answers(rules=[pattern])), "No, I do not require sponsorship")
        self.assertIsNone(self.got("Do you require sponsorship?", ["Yes, I do not require sponsorship", "No, I require sponsorship"],
                                   self.answers(rules=[pattern])))

    def test_clean_wordings_are_still_answered(self):
        for label, opts, kind, free, needs in REGRESSION:
            for answers, want in ((self.free(), free), (self.needs(), needs)):
                with self.subTest(label=label, options=opts, kind=kind, want=want):
                    self.assertEqual(self.got(label, opts, answers, kind), want)
