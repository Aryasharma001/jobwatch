"""The AI answers page (GET /ai-answers, Remove one, Remove all) and the job page's "What was sent" rows for AI answers. The
model is a fake; the server binds 127.0.0.1 only. Fictional companies and the test identity only."""
from __future__ import annotations

import os
from unittest import mock

from jobwatch import applyqueue, engine, record
from jobwatch.ai import answer
from jobwatch.apply import answers as answers_mod
from jobwatch.models import Profile

from tests.ai.test_answer import ABOUT, K8S, PG, RESUME, SKILL_YEARS, FakeModel
from tests.web.helpers import HOSTILE, WebBase
from tests.web.pages.test_needs import assert_classes_styled, form_fields
from tests.web.ui.lint import assert_clean_page


class PageBase(WebBase):
    def setUp(self):
        super().setUp()
        p = Profile(current_title="Backend Engineer", yoe=4, max_apply_per_day=20)
        engine.set_auto_mode(p, "auto")
        engine.save_profile(p)
        resume = os.path.join(self.tmp, "resume.txt")
        with open(resume, "w", encoding="utf-8") as f:
            f.write(RESUME)
        self.apply.answers.update(first_name="Test", last_name="User", email="test@example.com", resume_path=resume, yoe=4,
                                  current_title="Backend Engineer", current_company="Acme Corp", skill_years=SKILL_YEARS)
        submit = mock.patch.object(engine.APPLY, "submit", return_value=False)
        submit.start()
        self.addCleanup(submit.stop)
        answer._MEMO.clear()
        self.model = FakeModel()
        fake = mock.patch.object(answer, "_client", lambda: self.model)
        fake.start()
        self.addCleanup(fake.stop)

    def park(self, i, company, questions, title="Backend Engineer"):
        jid = self.add_job(i, title, company=company, token=company.lower().replace(" ", ""))
        rows = [dict(record.missing_row(label, "unknown question"), kind=kind, options=list(opts))
                for label, kind, opts in questions]
        self.store.add_application_event(jid, "server", "opened", "", {})
        self.store.add_application_event(jid, "server", "answer_summary", "0 of 1", {"rows": rows})
        self.store.set_application(jid, "NEEDS_HUMAN", "missing: %s [unknown question]" % "; ".join(q[0] for q in questions))
        return jid

    def ai_questions(self):
        return sorted(e["question"] for e in answer.entries(self.store))


class Page(PageBase):
    def test_the_page_lists_each_answer_with_its_quote_and_links_to_the_settings(self):
        self.park(1, "Acme Corp", [PG, K8S])
        self.park(2, "Initech", [ABOUT], title="Python Engineer")
        answer.answer_waiting(self.store)
        status, _h, body = self.get("/ai-answers")
        self.assertEqual(status, 200)
        assert_clean_page(body)
        assert_classes_styled(self, body)
        for text in ("AI answers", PG[0], answer.CODE_QUOTE, answer.TEMPLATE_QUOTE, K8S[0], ABOUT[0],
                     "every job that asks this", "not used yet", "Remove all AI answers"):
            self.assertIn(text, body)
        self.assertIn('href="/settings#ai"', body)
        self.assertIn('action="/ai-answers/bank/0/remove"', body)

    def test_the_empty_page_says_what_to_do(self):
        body = self.get("/ai-answers")[2]
        assert_clean_page(body)
        self.assertIn("No AI answers yet.", body)
        self.assertNotIn("Remove all AI answers", body)

    def test_what_a_page_or_the_model_sent_is_escaped(self):
        label = "Do you have experience with Kubernetes? " + HOSTILE
        self.apply.answers["rules"].append({"match": answers_mod.label_regex(label), "answer": HOSTILE, "kind": "select",
                                            "exact": True, "ai": {"question": label, "quote": HOSTILE, "profile_fp": "x"}})
        self.assertEqual(self.ai_questions(), [label])
        body = self.get("/ai-answers")[2]
        assert_clean_page(body)
        self.assertNotIn(HOSTILE, body)

    def test_remove_one_needs_the_pattern_shown_and_the_form_token(self):
        self.park(1, "Acme Corp", [PG, K8S])
        answer.answer_waiting(self.store)
        night = next(e for e in answer.entries(self.store) if e["question"] == PG[0])
        path = "/ai-answers/bank/%d/remove" % night["index"]
        self.assertEqual(self.post(path, {"match": night["match"]}, token=False)[0], 403)
        self.assertEqual(self.ai_questions(), sorted([PG[0], K8S[0]]))
        fields = form_fields(self.get("/ai-answers")[2], path)
        self.assertEqual(fields["match"], [night["match"]])
        status, headers, _b = self.post(path, {"match": "something else"})
        self.assertEqual((status, headers["Location"]), (303, "/ai-answers"))
        self.assertIn("Nothing was removed", self.app._flash[0])
        self.post(path, {"match": night["match"]})
        self.assertIn("Removed.", self.app._flash[0])
        self.assertEqual(self.ai_questions(), [K8S[0]])

    def test_remove_all(self):
        self.park(1, "Acme Corp", [PG, K8S])
        self.park(2, "Initech", [ABOUT], title="Python Engineer")
        answer.answer_waiting(self.store)
        self.apply.answers["rules"].append({"match": "pets", "answer": "No"})
        status, _h, _b = self.post("/ai-answers/remove-all", {})
        self.assertEqual(status, 303)
        self.assertIn("Removed 3 AI answer(s).", self.app._flash[0])
        self.assertEqual(self.ai_questions(), [])
        self.assertEqual([r["match"] for r in self.apply.answers["rules"]], ["pets"])
        self.post("/ai-answers/remove-all", {})
        self.assertIn("There were no AI answers to remove.", self.app._flash[0])


class LinkedInProfile(PageBase):
    def test_the_profile_saves_the_linkedin_pdf_and_its_text_goes_with_the_resume(self):
        body = self.get("/profile")[2]
        assert_clean_page(body)
        self.assertIn('name="ans_linkedin_pdf"', body)
        self.assertIn("On your LinkedIn profile page use More, Save to PDF, then choose that file here.", body)
        path = os.path.join(self.tmp, "linkedin.txt")
        with open(path, "w", encoding="utf-8") as f:
            f.write("Test User\ntest@example.com\nExperience\nGlobex, 2018 - 2020: wrote Go services for payments.\n")
        status, _h, _b = self.post("/profile", {"yoe": "4", "ans_present": "1", "ans_linkedin_pdf": '"%s"' % path})
        self.assertEqual(status, 303)
        self.assertEqual(self.apply.answers["linkedin_pdf"], path)
        self.assertIn("Globex, 2018 - 2020: wrote Go services for payments.", answer.linkedin_text(self.apply.answers))
        texts = answer.context(None, self.apply.answers)[0]
        self.assertIn("LINKEDIN PROFILE\nExperience\nGlobex, 2018 - 2020: wrote Go services for payments.", texts)
        self.assertNotIn("test@example.com", texts)
        self.post("/profile", {"yoe": "4", "ans_present": "1", "ans_linkedin_pdf": "/definitely/missing.pdf"})
        self.assertIn("Your LinkedIn PDF was not found at that path.", self.app._flash[0])

    def test_the_linkedin_text_never_answers_by_itself(self):
        path = os.path.join(self.tmp, "linkedin.txt")
        with open(path, "w", encoding="utf-8") as f:
            f.write("Skills\nKafka: 5 years\n")
        self.apply.answers["linkedin_pdf"] = path
        from jobwatch.apply import resolver
        from jobwatch.apply.forms import Question
        f = resolver.resolve(Question(label="Years of experience with Kafka", required=True, kind="text"),
                             dict(self.apply.answers, resume_auto=True), "Initech")
        self.assertIsNone(f)
        self.assertIsNone(answer.code_answer({"label": "Years of experience with Kafka", "kind": "text", "options": []},
                                             answer.facts_of(None, self.apply.answers)))


class JobLog(PageBase):
    def test_the_job_page_says_where_an_answer_came_from(self):
        jid = self.park(1, "Acme Corp", [PG])
        answer.answer_waiting(self.store)
        applyqueue._log_answers(self.store, jid, lambda: [record.answer_row(PG[0], "Yes", "saved rule", True),
                                                         record.answer_row("Email", "x", "profile: email", True)])
        body = self.get("/job/%d" % jid)[2]
        sent = body[body.index("What was sent"):]
        self.assertRegex(sent, r"%s</td><td[^>]*>%s" % (answer.SOURCE_CODE, answer.CODE_QUOTE))
        self.assertNotIn(answer.SOURCE_CODE, sent[sent.index("Email"):sent.index("Email") + 200])
        self.assertIn("1 job", self.get("/ai-answers")[2])
        self.assertTrue(any(answers_mod.AI in r for r in self.apply.answers["rules"]))


if __name__ == "__main__":
    import unittest
    unittest.main()
