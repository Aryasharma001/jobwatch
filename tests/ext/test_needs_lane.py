"""A job the extension handed back as needs_human: Needs you offers the same answer-and-remember form for each question the
extension could not answer, sends the job back to the extension, and the remembered answers fill later forms on other sites."""
from __future__ import annotations

import re

from jobwatch.ext import queue

from tests.ext.base import ExtBase
from tests.ext.test_record import field
from tests.web.pages.test_needs import form_fields

YN = [{"value": "y", "text": "Yes"}, {"value": "n", "text": "No"}]


class ExtensionJobsCanBeAnsweredOnNeedsYou(ExtBase):
    def setUp(self):
        super().setUp()
        self.pair()
        self.set_mode("auto")
        self.jid = self.add_job(1, "Backend Engineer", source="workday")
        queue.add(self.store, self.jid)

    def plan(self, jid, fields, url="https://example.com/acme/apply"):
        s, _h, b = self.ext("POST", "/api/ext/plan", {"job_id": jid, "url": url, "captcha": False, "code_gate": False,
                                                      "fields": fields})
        self.assertEqual(s, 200, b)
        return b

    def hand_back(self):
        b = self.plan(self.jid, [field("fn", "First name"), field("lic", "Do you have a valid driving licence?", "radio", options=YN),
                                 field("gh", "GitHub URL")])
        self.assertEqual(sorted(m["label"] for m in b["missing"]), ["Do you have a valid driving licence?", "GitHub URL"])
        s, _h, r = self.ext("POST", "/api/ext/result", {"job_id": self.jid, "stage": "needs_human", "confirmation": False,
                                                        "note": "Filled 1 field(s). Needs your answer: Do you have a valid driving "
                                                                "licence?; GitHub URL; Portfolio link."})
        self.assertEqual(s, 200, r)
        self.assertNotIn(self.jid, queue.list(self.store))

    def test_the_missing_questions_get_an_answer_form_with_remember(self):
        self.hand_back()
        body = self.get("/needs-you")[2]
        fields = form_fields(body, "/needs-you/%d" % self.jid)
        labels = {fields[k][0]: fields["kind_" + k.split("_")[1]][0] for k in fields if k.startswith("label_")}
        self.assertEqual(labels, {"Do you have a valid driving licence?": "select", "GitHub URL": "text", "Portfolio link": ""})
        self.assertIn("remember this answer", body)
        self.assertNotIn("Could not read the form", body)
        self.assertIn('value="Yes"', body)

    def test_answering_sends_the_job_back_to_the_extension_and_later_forms_reuse_the_answers(self):
        self.hand_back()
        fields = form_fields(self.get("/needs-you")[2], "/needs-you/%d" % self.jid)
        data = {k: v for k, v in fields.items() if k != "csrf"}
        for k, v in list(fields.items()):
            if k.startswith("label_"):
                i = k.split("_")[1]
                data["q_" + i] = {"Do you have a valid driving licence?": "Yes", "GitHub URL": "https://example.com/test-user",
                                  "Portfolio link": "https://example.com/work"}[v[0]]
        s, h, _ = self.post("/needs-you/%d" % self.jid, data)
        self.assertEqual(s, 303)
        self.assertIn(self.jid, queue.list(self.store))
        self.assertEqual(self.app._flash[1], "ok")
        self.assertEqual(self.apply.runs, [])
        added = {m for m, _a, _k in self.apply.rules_added}
        self.assertIn(re.escape("do you have a valid driving licence?"), added)
        other = self.add_job(2, "Platform Engineer", source="smartrecruiters")
        queue.add(self.store, other)
        b = self.plan(other, [field("a", "Do you hold a valid driver\u2019s license? *", "radio", options=YN),
                              field("b", "Link to your GitHub profile")], url="https://example.org/globex/apply")
        self.assertEqual(b["missing"], [])
        self.assertEqual({f["ref"]: f["value"] for f in b["fills"]}, {"a": "Yes", "b": "https://example.com/test-user"})

    def test_questions_answered_since_are_not_asked_again(self):
        self.hand_back()
        self.apply.answers["rules"] = [{"match": "github url", "answer": "https://example.com/test-user", "kind": "text"}]
        fields = form_fields(self.get("/needs-you")[2], "/needs-you/%d" % self.jid)
        self.assertNotIn("GitHub URL", [v[0] for k, v in fields.items() if k.startswith("label_")])
