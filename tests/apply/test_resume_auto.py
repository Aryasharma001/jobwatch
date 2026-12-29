"""The resume answers required questions by itself only when the owner turned on "Use answers from my resume without asking
me" (answers key resume_auto, off by default): off, build_plan leaves them missing and every resume answer waits as a
suggestion to confirm; on, high-confidence ones fill as before. The Settings checkbox saves it (CSRF like every form).
Fictional companies and the test identity only."""
from __future__ import annotations

import os
import re
from unittest import mock

from jobwatch import engine
from jobwatch.apply import answers as answers_mod
from jobwatch.apply import resume_infer as ri
from jobwatch.apply.answers import default_answers
from jobwatch.apply.forms import Question
from jobwatch.apply.resolver import build_plan, resolve
from jobwatch.web.views import _resume

from tests.apply._common import HomeTestCase
from tests.web.helpers import WebBase

RESUME = ("Test User\nSenior Backend Engineer\n\nSUMMARY\nBackend engineer. Less than 1 year of Kubernetes. Java (2 years ago). "
          "2-3 years of Scala.\n\nTECHNICAL SKILLS\nPython, SQL, Docker\n\nSkills I want to learn\nRust, Kafka, Haskell\n\n"
          "EXPERIENCE\nAcme Corp, Backend Engineer, 2018 - present\n")
QUESTIONS = [Question(label=label, required=True, kind=kind, options=opts, name="q%d" % i) for i, (label, kind, opts) in
             enumerate([("Do you have experience with Rust?", "bool", []), ("Have you used Kafka?", "bool", []),
                        ("Do you have experience with Haskell?", "select", ["Yes", "No"]),
                        ("Years of experience with Kubernetes", "text", []), ("Years of experience with Scala", "text", [])])]


class ResumeAutoPlan(HomeTestCase):
    def setUp(self):
        super().setUp()
        ri._FACTS_CACHE.clear()
        self.addCleanup(ri._FACTS_CACHE.clear)
        self.path = os.path.join(str(self.home), "resume.txt")
        with open(self.path, "w", encoding="utf-8") as f:
            f.write(RESUME)

    def answers(self, **over):
        return dict(default_answers(), resume_path=self.path, yoe=7, **over)

    def test_off_by_default_the_resume_answers_nothing_by_itself(self):
        self.assertIs(default_answers()["resume_auto"], False)
        plan = build_plan({"company": "Initech"}, self.answers(), QUESTIONS)
        self.assertEqual(plan.fills, [])
        self.assertEqual([q.label for q in plan.missing], [q.label for q in QUESTIONS])

    def test_on_high_confidence_resume_answers_fill_as_before(self):
        plan = build_plan({"company": "Initech"}, self.answers(resume_auto=True), QUESTIONS)
        fills = {f.label: f.value for f in plan.fills}
        self.assertEqual(fills["Do you have experience with Rust?"], True, "the misread this setting warns about")
        self.assertEqual((fills["Years of experience with Kubernetes"], fills["Years of experience with Scala"]), ("1", "3"))
        self.assertTrue(all(f.how.startswith("resume:") for f in plan.fills))

    def test_off_every_resume_answer_waits_as_a_suggestion(self):
        off = {s.key for s in ri.pending_suggestions(self.answers())}
        on = {s.key for s in ri.pending_suggestions(self.answers(resume_auto=True))}
        self.assertLess(on, off)
        self.assertIn("rule:scala", off - on, "a confident one is a suggestion too while the setting is off")

    def test_on_the_resume_never_answers_no(self):
        def plan(label, kind="bool", opts=()):
            q = Question(label=label, required=True, kind=kind, options=list(opts), name="x")
            return build_plan({"company": "Initech"}, self.answers(resume_auto=True), [q])
        self.assertEqual(plan("Do you have 2+ years of experience with Scala?").fills[0].value, True)
        for label, kind, opts in (("Do you have 5+ years of experience with Scala?", "bool", ()),
                                  ("Do you have more than 3 years of experience with Scala?", "select", ("Yes", "No"))):
            p = plan(label, kind, opts)
            with self.subTest(label=label):
                self.assertEqual((p.fills, [q.label for q in p.missing]), ([], [label]))

    def test_on_resume_employers_give_yes_only_and_the_owners_list_gives_no(self):
        with open(self.path, "w", encoding="utf-8") as f:
            f.write("Test User\nBackend Engineer\n\nEXPERIENCE\nGlobex Corporation | Backend Engineer | Jan 2019 - Present\n"
                    "Built payment services.\nUmbrella Labs | Software Engineer | Jun 2016 - Dec 2018\nBuilt search.\n")
        ri._FACTS_CACHE.clear()
        a = self.answers(resume_auto=True, former_employers="", current_company="", worked_here_before=None)

        def worked(label, company, answers=a):
            f = resolve(Question(label=label, required=True, kind="bool"), answers, company)
            return None if f is None else f.value
        self.assertIs(worked("Have you ever worked for Globex Corporation?", "Initech"), True)
        self.assertIs(worked("Have you ever been employed by Umbrella Labs?", "Initech"), True)
        for label in ("Have you previously worked at Initech?", "Are you currently employed by Umbrella Labs?",
                      "Have you worked for us before?"):
            with self.subTest(label=label):
                self.assertIsNone(worked(label, "Initech"), "never a No from the resume")
        self.assertIs(worked("Have you previously worked at Initech?", "Initech", dict(a, former_employers="Example Bank")),
                      False, "the owner's own list")

    def test_the_setting_survives_save_and_load(self):
        a = answers_mod.load_answers()
        self.assertIs(a["resume_auto"], False)
        answers_mod.save_answers(dict(a, resume_auto=True))
        self.assertIs(answers_mod.load_answers()["resume_auto"], True)


class ResumeAutoSetting(WebBase):
    def section(self):
        with mock.patch.object(engine, "resume_suggestions", return_value={"has_resume": True, "items": []}, create=True):
            body = self.get("/settings")[2]
        return body.split('id="%s"' % _resume.ANCHOR, 1)[1].split("</section>", 1)[0]

    def box(self):
        return re.search(r'<input type="checkbox" name="resume_auto"[^>]*>', self.section()).group(0)

    def test_the_checkbox_is_off_saves_both_ways_and_needs_the_form_token(self):
        self.assertIn(_resume.AUTO_LABEL, self.section())
        self.assertIn(_resume.AUTO_HINT, self.section())
        self.assertNotIn("checked", self.box())
        self.assertEqual(self.post(_resume.AUTO_ACTION, {"resume_auto": "1"}, token=False)[0], 403)
        self.assertNotIn("resume_auto", self.apply.answers)
        s, h, _ = self.post(_resume.AUTO_ACTION, {"resume_auto": "1", "resume_auto_form": "1"})
        self.assertEqual((s, h["Location"]), (303, _resume.HREF))
        self.assertIs(self.apply.answers["resume_auto"], True)
        self.assertIn("checked", self.box())
        self.post(_resume.AUTO_ACTION, {"resume_auto_form": "1"})
        self.assertIs(self.apply.answers["resume_auto"], False)
        self.assertNotIn("checked", self.box())

    def test_the_notes_are_true_either_way(self):
        for text in (_resume.AUTO_NOTE, _resume.NEVER_NOTE):
            self.assertNotIn("used automatically", text)
        self.assertIn("need your OK first", _resume.AUTO_NOTE)
        self.assertIn(_resume.AUTO_LABEL, _resume.AUTO_NOTE)


if __name__ == "__main__":
    import unittest
    unittest.main()
