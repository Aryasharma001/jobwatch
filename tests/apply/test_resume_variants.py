"""Resume variants chosen by role family or title words (answers.answers_for_job and friends): which file is sent, the fallbacks,
the Profile validation and what the resolver and the application log say. Tiny fake resumes in a temp dir only."""
from __future__ import annotations

import os
from unittest import mock

from jobwatch import record
from jobwatch.apply import answers, resolver, resume_infer
from jobwatch.apply.forms import Question
from tests.apply._common import HomeTestCase


class VariantBase(HomeTestCase):
    def setUp(self):
        super().setUp()
        self.files = {name: self.fake(name) for name in ("backend.pdf", "ml.pdf", "data.pdf", "frontend.pdf")}

    def fake(self, name, data=b"%PDF-1.4 fake"):
        p = self.home / name
        p.write_bytes(data)
        return str(p)

    def bank(self, *variants, **over):
        a = {"first_name": "Test", "last_name": "User", "email": "test@example.com", "resume_path": str(self.resume), "rules": []}
        a["resume_variants"] = [dict(label=label, path=self.files.get(path, path), families=list(fams), keywords=list(kws))
                                for label, path, fams, kws in variants]
        a.update(over)
        return a

    @staticmethod
    def job(title="Software Engineer", families=("backend",), **over):
        return dict({"id": 1, "title": title, "company": "Acme Corp", "families": list(families), "source": "greenhouse"}, **over)


class Selection(VariantBase):
    def test_a_family_of_the_job_picks_that_variant(self):
        a = self.bank(("Backend", "backend.pdf", ["backend"], []), ("ML", "ml.pdf", ["ml"], []))
        got = answers.answers_for_job(a, self.job("Machine Learning Engineer", ["ml"]))
        self.assertEqual((got["resume_path"], got[answers.VARIANT_KEY]), (self.files["ml.pdf"], "ML"))

    def test_a_keyword_matches_only_a_whole_word_of_the_title(self):
        a = self.bank(("Data", "data.pdf", [], ["data"]))
        self.assertEqual(answers.answers_for_job(a, self.job("Senior Data Engineer", []))["resume_path"], self.files["data.pdf"])
        for title in ("Database Engineer", "Metadata Platform Engineer", "Big-Datastore Engineer"):
            got = answers.answers_for_job(a, self.job(title, []))
            self.assertEqual((got["resume_path"], got[answers.VARIANT_KEY]), (str(self.resume), answers.DEFAULT_RESUME), title)

    def test_a_keyword_phrase_matches_across_hyphens_and_case(self):
        a = self.bank(("ML", "ml.pdf", [], ["machine learning"]), ("C++", "backend.pdf", [], ["c++"]))
        self.assertEqual(answers.answers_for_job(a, self.job("Machine-Learning Engineer", []))[answers.VARIANT_KEY], "ML")
        self.assertEqual(answers.answers_for_job(a, self.job("Senior C++ Developer", []))[answers.VARIANT_KEY], "C++")
        self.assertEqual(answers.answers_for_job(a, self.job("Machine Operator", []))[answers.VARIANT_KEY], answers.DEFAULT_RESUME)

    def test_the_first_matching_variant_in_the_persons_order_wins(self):
        a = self.bank(("Data", "data.pdf", ["data"], []), ("ML", "ml.pdf", ["ml"], ["engineer"]), ("Backend", "backend.pdf", ["backend"], []))
        self.assertEqual(answers.answers_for_job(a, self.job("ML Data Engineer", ["ml", "data"]))[answers.VARIANT_KEY], "Data")
        self.assertEqual(answers.answers_for_job(a, self.job("Backend Engineer", ["backend"]))[answers.VARIANT_KEY], "ML")
        a["resume_variants"].reverse()
        self.assertEqual(answers.answers_for_job(a, self.job("ML Data Engineer", ["ml", "data"]))[answers.VARIANT_KEY], "ML")
        self.assertEqual(answers.answers_for_job(a, self.job("Backend Engineer", ["backend"]))[answers.VARIANT_KEY], "Backend")

    def test_no_match_keeps_the_default_resume(self):
        a = self.bank(("Frontend", "frontend.pdf", ["frontend"], ["react"]))
        got = answers.answers_for_job(a, self.job("Backend Engineer", ["backend"]))
        self.assertEqual((got["resume_path"], got[answers.VARIANT_KEY]), (str(self.resume), answers.DEFAULT_RESUME))

    def test_a_missing_unreadable_or_wrong_kind_of_file_falls_back_to_the_default(self):
        exe = self.fake("backend.exe")
        bad = self.fake("locked.pdf")
        big = self.fake("big.pdf", b"x" * (8 * 1024 * 1024 + 1))
        os.chmod(bad, 0)
        try:
            for path in (str(self.home / "gone.pdf"), exe, bad, big, str(self.home)):
                a = self.bank(("Backend", path, ["backend"], []), ("Also backend", "backend.pdf", ["backend"], []))
                got = answers.answers_for_job(a, self.job())
                self.assertEqual((got["resume_path"], got[answers.VARIANT_KEY]), (str(self.resume), answers.DEFAULT_RESUME), path)
        finally:
            os.chmod(bad, 0o600)

    def test_a_variant_without_a_file_path_is_passed_over(self):
        a = self.bank(("Backend", "", ["backend"], []), ("Also backend", "backend.pdf", ["backend"], []))
        self.assertEqual(answers.answers_for_job(a, self.job())[answers.VARIANT_KEY], "Also backend")

    def test_a_file_removed_after_saving_falls_back_at_that_moment(self):
        a = self.bank(("Backend", "backend.pdf", ["backend"], []))
        self.assertEqual(answers.answers_for_job(a, self.job())["resume_path"], self.files["backend.pdf"])
        os.unlink(self.files["backend.pdf"])
        self.assertEqual(answers.answers_for_job(a, self.job())["resume_path"], str(self.resume))

    def test_only_the_first_six_variants_count(self):
        a = self.bank(*[("V%d" % i, "frontend.pdf", ["frontend"], []) for i in range(6)], ("Backend", "backend.pdf", ["backend"], []))
        self.assertEqual(len(answers.saved_variants(a)), 6)
        self.assertEqual(answers.answers_for_job(a, self.job())[answers.VARIANT_KEY], answers.DEFAULT_RESUME)
        a["resume_variants"] = a["resume_variants"][1:]
        self.assertEqual(answers.answers_for_job(a, self.job())[answers.VARIANT_KEY], "Backend")

    def test_the_bank_itself_is_never_changed(self):
        a = self.bank(("Backend", "backend.pdf", ["backend"], []))
        before = {k: (list(v) if isinstance(v, list) else v) for k, v in a.items()}
        got = answers.answers_for_job(a, self.job())
        self.assertIsNot(got, a)
        self.assertEqual(a, before)
        self.assertNotIn(answers.VARIANT_KEY, a)


class NoVariants(VariantBase):
    def test_without_variants_the_copy_is_identical(self):
        for a in (answers.default_answers(), dict(self.bank(), resume_variants=[]), {"resume_path": str(self.resume)},
                  {"resume_path": str(self.resume), "resume_variants": ["junk", 3]}):
            got = answers.answers_for_job(a, self.job())
            self.assertEqual(got, a)
            self.assertIsNot(got, a)
            self.assertNotIn(answers.VARIANT_KEY, got)

    def test_defaults_and_a_saved_bank_have_no_variants_key(self):
        self.assertNotIn("resume_variants", answers.default_answers())
        self.assertNotIn("resume_variants", answers.load_answers())

    def test_the_resume_row_reads_as_before(self):
        plan = resolver.build_plan(self.job(), answers.answers_for_job(self.answers(), self.job()), questions=[self.question()])
        self.assertEqual([(f.value, f.how) for f in plan.fills], [(str(self.resume), "resume file")])

    @staticmethod
    def question():
        return Question(label="Resume/CV", required=True, kind="file", name="resume")


class NeverRaises(VariantBase):
    def test_garbage_in_gives_a_copy_and_no_error(self):
        nul = str(self.home / "a\x00b.pdf")
        good = ("Backend", "backend.pdf", ["backend"], [])
        banks = [None, [], "text", 7, {"resume_variants": "backend"}, {"resume_variants": [None, 3, "x", [], {}]},
                 {"resume_variants": [{"path": 5, "families": "backend"}, {"path": nul, "families": ["backend"]}]},
                 {"resume_variants": [{"label": ["x"], "path": self.files["backend.pdf"], "families": [None, 3, "backend"]}]},
                 {"resume_variants": [{"path": self.files["backend.pdf"], "keywords": [None, 5, "", "  ", "engineer"]}]},
                 self.bank(good)]
        jobs = [None, "job", 3, {}, {"title": None, "families": "backend"}, {"title": 42, "families": [None, 1]},
                {"title": "Backend Engineer", "families": ("backend",)}, self.job("((["), self.job("\\b.*")]
        for a in banks:
            for j in jobs:
                got = answers.answers_for_job(a, j)
                self.assertIsInstance(got, dict)
                self.assertTrue(got.get("resume_path") in (None, str(self.resume), self.files["backend.pdf"]), (a, j))
        self.assertEqual(answers.answers_for_job(banks[7], self.job())[answers.VARIANT_KEY], "['x']")
        self.assertEqual(answers.answers_for_job(banks[8], self.job(families=()))["resume_path"], self.files["backend.pdf"])


class Validation(VariantBase):
    def add(self, existing=(), label="Backend", path=None, families=("backend",), keywords=()):
        return answers.new_resume_variant(list(existing), label, self.files["backend.pdf"] if path is None else path,
                                          list(families), list(keywords))

    def test_a_good_variant_is_cleaned(self):
        v, why = self.add(label="  Data   and ML ", families=("ml", "bogus", "data"), keywords=("Machine Learning", "  Data ", "data"))
        self.assertEqual(why, "")
        self.assertEqual(v, {"label": "Data and ML", "path": self.files["backend.pdf"], "families": ["ml", "data"],
                             "keywords": ["machine learning", "data"]})

    def test_a_quoted_home_relative_path_is_stored_expanded(self):
        with mock.patch.dict(os.environ, {"HOME": str(self.home), "USERPROFILE": str(self.home)}):
            v, why = self.add(path='"' + os.path.join("~", "backend.pdf") + '"')
        self.assertEqual((v["path"], why), (self.files["backend.pdf"], ""))

    def test_refusals_say_why_in_plain_words(self):
        six = [{"label": "V%d" % i} for i in range(6)]
        exe = self.fake("cv.exe")
        cases = [
            (dict(existing=six), "You can keep up to 6 resume variants. Remove one first."),
            (dict(label="  "), "Give the resume a short name, for example Backend."),
            (dict(label="x" * 41), "Keep the name to 40 characters or fewer."),
            (dict(existing=[{"label": "backend"}]), "You already have a resume called Backend. Pick another name."),
            (dict(label="Default Resume"), "You already have a resume called Default Resume. Pick another name."),
            (dict(path=""), "Type the full path to the resume file."),
            (dict(path=str(self.home / "gone.pdf")), "Not added: the resume file does not exist."),
            (dict(path=exe), "Not added: the resume must be a .pdf, .doc, .docx, .txt or .rtf file."),
            (dict(path=str(self.home)), "Not added: the resume path is not a regular file."),
            (dict(families=("bogus",)), "Pick at least one kind of work or type a title word, otherwise this resume is never chosen."),
            (dict(families=(), keywords=["w%d" % i for i in range(11)]), "Use at most 10 title words, each under 40 characters."),
            (dict(families=(), keywords=["x" * 41]), "Use at most 10 title words, each under 40 characters."),
        ]
        for kw, msg in cases:
            self.assertEqual(self.add(**kw), (None, msg), kw)
        self.assertEqual(self.add(label="x" * 40)[1], "")
        self.assertEqual(self.add(existing=six[:5])[1], "")


class ResolverAndLog(VariantBase):
    def plan(self, a, job):
        q = Question(label="Resume/CV", required=True, kind="file", name="resume")
        return resolver.build_plan(job, answers.answers_for_job(a, job), questions=[q])

    def test_the_resume_question_gets_the_variant_and_the_log_names_it(self):
        a = self.bank(("ML resume", "ml.pdf", ["ml"], []))
        plan = self.plan(a, self.job("ML Engineer", ["ml"]))
        self.assertEqual([(f.value, f.how) for f in plan.fills], [(self.files["ml.pdf"], "resume file (ML resume)")])
        row = record.fill_rows(plan.fills, None, filled_default=True)[0]
        self.assertEqual((row["source"], row["basis"], row["answer"]), ("resume", "resume file (ML resume)", "ml.pdf"))

    def test_with_variants_and_none_fitting_the_log_says_default_resume(self):
        plan = self.plan(self.bank(("ML resume", "ml.pdf", ["ml"], [])), self.job())
        row = record.fill_rows(plan.fills, None, filled_default=True)[0]
        self.assertEqual((row["basis"], row["answer"]), ("resume file (default resume)", "resume.pdf"))

    def test_resume_facts_are_read_from_the_variant_that_is_sent(self):
        main = self.fake("main.txt", b"Test User\ntest@example.com\n\nSkills\nJava, Spring\n")
        ml = self.fake("ml.txt", b"Test User\ntest@example.com\n\nSkills\nPython, PyTorch\n")
        a = self.bank(("ML", ml, ["ml"], []), resume_path=main)
        sent = answers.answers_for_job(a, self.job("ML Engineer", ["ml"]))
        self.assertEqual(sent["resume_path"], ml)
        self.assertIn("python", resume_infer.facts_for_answers(sent).skills)
        self.assertNotIn("java", resume_infer.facts_for_answers(sent).skills)
        self.assertIn("java", resume_infer.facts_for_answers(answers.answers_for_job(a, self.job())).skills)
