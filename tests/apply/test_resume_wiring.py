from __future__ import annotations

import io
import os
import shutil
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from jobwatch.apply import resume_infer as ri
from jobwatch.apply.answers import default_answers
from jobwatch.apply.forms import Question
from jobwatch.apply.resolver import build_plan

RESUME = """Test User
Software Engineer
Bengaluru, India | test@example.com

SUMMARY
Open to relocation. No visa sponsorship needed and authorized to work in India. Notice period 30 days, salary negotiable.
Gender and ethnicity on request; I consent to background checks and subscribe to the Acme Corp newsletter.

EXPERIENCE
Senior Software Engineer, Acme Corp          Jan 2021 - Dec 2023
- Built services in Python and Kafka on AWS.

EDUCATION
Bachelor of Technology in Computer Science
Acme University, 2014 - 2018

SKILLS
Languages: Python (6 years), Java, Docker
"""

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


def make_docx(text: str) -> bytes:
    paras = "".join(f'<w:p><w:r><w:t xml:space="preserve">{ln}</w:t></w:r></w:p>' for ln in text.split("\n"))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", "<Types/>")
        z.writestr("word/document.xml", f'<?xml version="1.0" encoding="UTF-8"?><w:document xmlns:w="{W_NS}"><w:body>{paras}'
                                        "</w:body></w:document>")
    return buf.getvalue()


def Q(label, kind="text", required=True, options=None, name=""):
    return Question(label=label, required=required, kind=kind, name=name or label, options=list(options or []))


def _no_network(*_a, **_k):
    raise AssertionError("network access attempted")


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="jobwatch-wiring-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        for target in ("socket.socket.connect", "socket.create_connection", "socket.getaddrinfo"):
            p = mock.patch(target, _no_network)
            p.start()
            self.addCleanup(p.stop)
        ri._FACTS_CACHE.clear()
        self.addCleanup(ri._FACTS_CACHE.clear)

    def resume(self, name="resume.txt", text=RESUME) -> Path:
        p = self.tmp / name
        p.write_bytes(make_docx(text) if name.endswith(".docx") else text.encode("utf-8"))
        return p

    def answers(self, path, **over):
        a = default_answers()
        a["resume_path"] = str(path)
        a.update(over)
        return a


class BuildPlanFromResumeTests(Base):
    def test_required_questions_answered_from_txt_and_docx(self):
        qs = [Q("Years of experience with Python"),
              Q("How many years of Python experience?", "select", options=["0-2 years", "3-5 years", "6+ years"]),
              Q("Do you have experience with Java?", "bool"), Q("Graduation year"), Q("University"), Q("Degree")]
        for name in ("resume.txt", "resume.docx"):
            with self.subTest(name):
                plan = build_plan({}, self.answers(self.resume(name), resume_auto=True), questions=qs)
                fills = {f.label: f for f in plan.fills}
                self.assertEqual(plan.missing, [])
                self.assertEqual(fills["Years of experience with Python"].value, "6")
                self.assertEqual(fills["How many years of Python experience?"].option, "6+ years")
                self.assertIs(fills["Do you have experience with Java?"].value, True)
                self.assertEqual(fills["Graduation year"].value, "2018")
                self.assertEqual(fills["University"].value, "Acme University")
                self.assertEqual(fills["Degree"].value, "Bachelor of Technology in Computer Science")
                self.assertTrue(all(f.how.startswith("resume:") for f in plan.fills))
        self.assertEqual(ri.facts_for_answers(self.answers(self.tmp / "resume.txt")).skills["python"].years_confidence, 0.9)

    def test_weak_evidence_stays_missing_with_confirm_reason(self):
        q = Q("Years of experience with Kafka")
        plan = build_plan({}, self.answers(self.resume()), questions=[q])
        self.assertEqual(plan.missing, [q])
        self.assertEqual(plan.why[q.label], "confirm resume suggestion: rule:kafka")
        self.assertEqual(plan.categories(), {"confirm resume suggestion: rule:kafka": [q.label]})

    def test_saved_rule_and_profile_beat_resume(self):
        a = self.answers(self.resume(), rules=[{"match": "python", "answer": "2", "kind": "text"}], university="Example University")
        plan = build_plan({}, a, questions=[Q("Years of experience with Python"), Q("University", "select",
                                                                                      options=["Acme University", "Other"])])
        fills = {f.label: f for f in plan.fills}
        self.assertEqual((fills["Years of experience with Python"].value, fills["Years of experience with Python"].how),
                         ("2", "saved rule"))
        self.assertEqual([q.label for q in plan.missing], ["University"])
        self.assertEqual(plan.why["University"], "no option matches your answer")

    def test_optional_unknowns_stay_blank(self):
        qs = [Q("Years of experience with Python", required=False), Q("University", required=False),
              Q("Years of experience with Kafka", required=False)]
        plan = build_plan({}, self.answers(self.resume()), questions=qs)
        self.assertEqual((plan.fills, plan.missing, plan.why), ([], [], {}))

    def test_excluded_categories_stay_missing(self):
        qs = [Q("Will you now or in the future require visa sponsorship?", "bool"),
              Q("Are you authorized to work in India?", "bool"), Q("Notice period"), Q("Expected salary"),
              Q("Are you willing to relocate?", "bool"), Q("Gender", "select", options=["Male", "Female"]),
              Q("Ethnicity"), Q("I consent to the processing of my data", "checkbox"),
              Q("Send me the Acme Corp marketing newsletter", "checkbox"),
              Q("Why Acme Corp? Describe your Python experience"), Q("Tell us about your Python projects", "textarea"),
              Q("Are you willing to work on-site with Python teams?", "bool")]
        for name in ("resume.txt", "resume.docx"):
            with self.subTest(name):
                plan = build_plan({}, self.answers(self.resume(name)), questions=qs)
                self.assertEqual(plan.fills, [])
                self.assertEqual([q.label for q in plan.missing], [q.label for q in qs])
                self.assertFalse([w for w in plan.why.values() if w.startswith("confirm resume")])

    def test_unreadable_resume_gives_the_old_plan(self):
        qs = [Q("Years of experience with Python"), Q("University"), Q("Do you have experience with Java?", "bool"),
              Q("Phone"), Q("Email")]
        fake = self.tmp / "resume.pdf"
        fake.write_bytes(b"%PDF-1.4 fake")
        os.mkdir(self.tmp / "dir.txt")
        baseline = build_plan({}, self.answers("", email="test@example.com"), questions=qs).asdict()
        for path in (self.tmp / "absent.txt", self.tmp / "dir.txt", fake):
            with self.subTest(path.name):
                self.assertEqual(build_plan({}, self.answers(path, email="test@example.com"), questions=qs).asdict(), baseline)
        self.assertEqual(baseline["why"]["Years of experience with Python"], "skill-specific experience")


class FactsCacheTests(Base):
    def test_cached_until_mtime_changes(self):
        p = self.resume()
        a = self.answers(p)
        first = ri.facts_for_answers(a)
        self.assertIs(ri.facts_for_answers(a), first)
        p.write_text(RESUME.replace("2014 - 2018", "2015 - 2019"), encoding="utf-8")
        st = os.stat(p)
        os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
        second = ri.facts_for_answers(a)
        self.assertIsNot(second, first)
        self.assertEqual(second.education[0].graduation_year, 2019)
        self.assertEqual(len([k for k in ri._FACTS_CACHE if k[0] == str(p)]), 1)

    def test_bounded_and_never_raises(self):
        for i in range(ri._FACTS_MAX + 4):
            ri.facts_for_answers(self.answers(self.resume(f"r{i}.txt")))
        self.assertLessEqual(len(ri._FACTS_CACHE), ri._FACTS_MAX)
        for bad in (None, [], {}, {"resume_path": 12}, {"resume_path": ""}, {"resume_path": str(self.tmp)},
                    {"resume_path": "\x00bad"}):
            self.assertIsNone(ri.facts_for_answers(bad))

    def test_pending_suggestions_only_need_confirmation(self):
        a = self.answers(self.resume(), resume_auto=True)
        keys = {s.key for s in ri.pending_suggestions(a)}
        self.assertIn("rule:kafka", keys)
        self.assertNotIn("rule:python", keys)
        self.assertTrue(all(s.needs_confirmation for s in ri.pending_suggestions(a)))
        self.assertEqual(ri.pending_suggestions(self.answers(self.tmp / "absent.txt")), [])


if __name__ == "__main__":
    unittest.main()
