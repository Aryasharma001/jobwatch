"""Work authorisation and sponsorship asked the other way round ("Do you not require sponsorship?"). A bare Yes / No answers the
question as asked, so the declared fact is flipped; a statement option ("I do not require sponsorship") says the fact itself, so
it is matched against the unflipped fact; anything that cannot be decided goes to the person."""
from __future__ import annotations

from jobwatch.apply import options as _opt
from jobwatch.apply.forms import Question
from jobwatch.apply.resolver import build_plan, resolve_scored
from tests.apply._common import HomeTestCase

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
    ("Do you not require sponsorship?", YN, "Yes", "No"),
    ("Do you not require sponsorship?", ["I do not require sponsorship", "I will require sponsorship"],
     "I do not require sponsorship", "I will require sponsorship"),
    ("Will you not need visa sponsorship?", YN, "Yes", "No"),
    ("Will you not need visa sponsorship?", ["I will not need sponsorship", "I will need sponsorship"],
     "I will not need sponsorship", "I will need sponsorship"),
    ("Will you require sponsorship now or in the future?", YN, "No", "Yes"),
    ("Will you require sponsorship now or in the future?", WILL_S, "I will not require sponsorship", "I will require sponsorship"),
    ("Will you not require sponsorship now or in the future?", YN, "Yes", "No"),
    ("Will you not require sponsorship now or in the future?", WILL_S, "I will not require sponsorship",
     "I will require sponsorship"),
    ("Do you require visa sponsorship to work in India?", YN, "No", "Yes"),
    ("Do you require visa sponsorship to work in India?", NEED_S, "I do not require sponsorship", "I require sponsorship"),
    ("Do you not require visa sponsorship to work in India?", YN, "Yes", "No"),
    ("Do you not require visa sponsorship to work in India?", NEED_S, "I do not require sponsorship", "I require sponsorship"),
    ("Don't you need visa sponsorship?", YN, "Yes", "No"),
    ("Don't you need visa sponsorship?", NEED_V, "I do not need visa sponsorship", "I need visa sponsorship"),
    ("Won't you require sponsorship now or in the future?", YN, "Yes", "No"),
    ("Won't you require sponsorship now or in the future?", WILL_S, "I will not require sponsorship",
     "I will require sponsorship"),
    ("Don't you need a visa?", YN, None, None),
    ("Don't you need a visa?", ["I need a visa", "I do not need a visa"], None, None),
    ("Are you authorised to work in India?", YN, "Yes", "No"),
    ("Are you authorised to work in India?", AUTH_S, AUTH_S[0], AUTH_S[1]),
    ("Are you not authorised to work in India?", YN, "No", "Yes"),
    ("Are you not authorised to work in India?", AUTH_S, AUTH_S[0], AUTH_S[1]),
    ("Aren't you authorised to work in India?", YN, "No", "Yes"),
    ("Aren't you authorised to work in India?", AUTH_S, AUTH_S[0], AUTH_S[1]),
    ("Are you authorised to work in India without sponsorship?", YN, "Yes", "No"),
    ("Are you authorised to work in India without sponsorship?", BOTH_S, None, None),
    ("Are you not authorised to work in India without sponsorship?", YN, "No", "Yes"),
    ("Are you not authorised to work in India without sponsorship?", BOTH_S, None, None),
    ("Can you work in India without sponsorship?", YN, "Yes", "No"),
    ("Can you work in India without sponsorship?", BOTH_S, None, None),
    ("Can't you work in India without sponsorship?", YN, "No", "Yes"),
    ("Can't you work in India without sponsorship?", BOTH_S, None, None),
    ("Do you not require sponsorship?", ["Yes, I do not require sponsorship", "No, I require sponsorship"], None, None),
    ("Do you not require sponsorship?", ["Yes, I require sponsorship", "No, I do not require sponsorship"], None, None),
    ("Do you not require sponsorship?", ["Yes", "No", "Prefer not to say"], "Yes", "No"),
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

    def test_a_checkbox_asked_the_other_way_round_is_flipped(self):
        q = Question(label="Do you not require sponsorship?", required=True, kind="bool", name="q")
        self.assertIs(resolve_scored(q, self.free()).value, True)
        self.assertIs(resolve_scored(q, self.needs()).value, False)

    def test_a_saved_yes_never_picks_a_statement_for_a_question_asked_the_other_way_round(self):
        rule = {"match": "sponsorship", "answer": "Yes"}
        q = _q("Do you not require sponsorship?", ["I do not require sponsorship", "I will require sponsorship"])
        self.assertIsNone(resolve_scored(q, self.answers(rules=[rule])))
        self.assertEqual(resolve_scored(_q("Do you not require sponsorship?", YN), self.answers(rules=[rule])).option, "Yes")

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
