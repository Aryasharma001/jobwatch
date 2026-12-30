"""The extension path into the application log: /api/ext/plan builds what was sent, /api/ext/result writes the events.
Fictional data only; sentinel values prove that no sensitive answer reaches the database."""
from __future__ import annotations

import json
from typing import Any, Dict, List

from tests.ext.base import ExtBase

CITY = "SENTINEL-CITY-" + "z" * 200
DISABILITY = "SENTINEL-DISABILITY"
PAY = "SENTINEL-PAY"
RESUME_BYTES = b"%PDF-1.4 SENTINEL-RESUME-CONTENTS"


def field(ref: str, label: str, kind: str = "text", required: bool = True, options: List[Dict[str, str]] = None, **sig) -> Dict[str, Any]:
    return {"ref": ref, "kind": kind, "label": label, "required": required, "signals": sig, "options": options or []}


class LogBase(ExtBase):
    def setUp(self):
        super().setUp()
        self.pair()
        self.jid = self.add_job(1, "Backend Engineer", source="greenhouse")
        self.resume = self.write("resume.pdf", RESUME_BYTES)

    def write(self, name: str, data: bytes) -> str:
        import os
        p = os.path.join(self.tmp, name)
        with open(p, "wb") as f:
            f.write(data)
        return p

    def plan(self, fields, **extra):
        body = {"job_id": self.jid, "url": "https://job-boards.greenhouse.io/acme/jobs/1", "captcha": False, "code_gate": False,
                "fields": fields}
        body.update(extra)
        s, _h, b = self.ext("POST", "/api/ext/plan", body)
        self.assertEqual(s, 200, b)
        return b

    def result(self, stage, note="", detail=None, **extra):
        body = {"job_id": self.jid, "stage": stage, "note": note}
        if detail is not None:
            body["detail"] = detail
        body.update(extra)
        s, _h, b = self.ext("POST", "/api/ext/result", body)
        self.assertEqual(s, 200, b)
        return b

    def events(self):
        return self.store.application_events(self.jid)

    def kinds(self):
        return [(e["via"], e["kind"]) for e in self.events()]

    def raw_log(self) -> str:
        rows = self.store._conn.execute("SELECT job_id, time, via, kind, text, data FROM application_events").fetchall()
        return json.dumps([list(r) for r in rows])

    def summary(self):
        found = [e for e in self.events() if e["kind"] == "answer_summary"]
        self.assertEqual(len(found), 1, self.kinds())
        return {r["label"]: r for r in found[0]["data"]["rows"]}


class Run(LogBase):
    def setUp(self):
        super().setUp()
        self.apply.answers.update(resume_path=self.resume, city=CITY, expected_ctc=PAY, current_ctc=PAY)

    def test_a_confirmed_application_is_logged_step_by_step(self):
        self.result("opened")
        self.plan([field("fn", "First name"), field("em", "Email")])
        self.result("filled", "Filled 2 field(s).", {"filled": 2, "unconfirmed": 0})
        self.result("submitted_by_you")
        self.result("confirmed", confirmation_text="Thank you for applying to Acme Corp!",
                    final_url="https://jobs.example.com/acme/thanks?id=SECRET#x")
        self.assertEqual(self.kinds(), [("extension", "opened"), ("extension", "answer_summary"), ("extension", "filled"),
                                        ("you", "unconfirmed"), ("extension", "submitted"), ("extension", "confirmation")])
        conf = self.events()[-1]
        self.assertEqual(conf["text"], "Thank you for applying to Acme Corp!")
        self.assertEqual(conf["data"], {"url": "jobs.example.com/acme/thanks"})
        self.assertNotIn("SECRET", self.raw_log())
        rows = self.summary()
        self.assertEqual((rows["First name"]["answer"], rows["First name"]["filled"], rows["First name"]["verified"]),
                         ("Test", True, True))
        self.assertEqual(rows["Email"]["answer"], "test@example.com")
        self.assertEqual(self.store.get_job(self.jid)["app_status"], "SUBMITTED")

    def test_confirmation_text_is_cut_to_300_and_falls_back_to_the_plan_address(self):
        self.plan([field("fn", "First name")])
        self.result("confirmed", "", {"filled": 1, "unconfirmed": 0}, confirmation_text="Thanks " * 100)
        conf = [e for e in self.events() if e["kind"] == "confirmation"][0]
        self.assertEqual(len(conf["text"]), 300)
        self.assertEqual(conf["data"], {"url": "job-boards.greenhouse.io/acme/jobs/1"})

    def test_a_confirmation_without_text_still_says_what_it_is(self):
        self.result("confirmed")
        conf = [e for e in self.events() if e["kind"] == "confirmation"][0]
        self.assertEqual(conf["text"], "the page confirmed the application")

    def test_your_press_without_a_confirmation_says_no_confirmation_seen_and_logs_no_confirmation(self):
        self.plan([field("fn", "First name")])
        self.result("submitted_by_you", "", {"filled": 1, "unconfirmed": 0}, confirmation_text="Thanks, but not really",
                    final_url="https://example.com/a?x=1")
        self.assertEqual(self.kinds(), [("extension", "answer_summary"), ("you", "unconfirmed")])
        self.assertTrue(self.events()[-1]["text"].startswith("no confirmation seen"))
        self.assertIn("you pressed Submit", self.events()[-1]["text"])
        self.assertNotIn("not really", self.raw_log())

    def test_a_closed_tab_is_one_event_and_no_status(self):
        self.result("filled", "Filled 1 field(s).")
        self.result("closed")
        self.assertEqual(self.kinds()[-1], ("extension", "closed_unsent"))
        self.assertEqual(self.store.get_job(self.jid)["app_status"], "FILLED")

    def test_needs_human_is_logged_with_the_missing_questions(self):
        self.plan([field("fn", "First name"), field("why", "Why do you want to work here?", "textarea")])
        self.result("needs_human", "Needs your answer.", detail={"filled": 1, "unconfirmed": 0})
        self.assertEqual([k for _v, k in self.kinds()], ["answer_summary", "needs_you"])
        rows = self.summary()
        self.assertEqual((rows["Why do you want to work here?"]["filled"], rows["Why do you want to work here?"]["source"]),
                         (False, "needs you"))
        self.assertTrue(rows["First name"]["filled"])

    def test_unconfirmed_fields_leave_verification_unknown_only_for_filled_rows(self):
        self.plan([field("fn", "First name"), field("why", "Why?", "textarea")])
        self.result("needs_human", "x", detail={"filled": 1, "unconfirmed": 1})
        rows = self.summary()
        self.assertEqual((rows["First name"]["verified"], rows["Why?"]["verified"]), (False, None))

    def test_one_summary_per_run_and_a_new_run_starts_clean(self):
        self.plan([field("fn", "First name")])
        self.result("filled", "x")
        self.result("needs_human", "stop", detail={"filled": 1, "unconfirmed": 0})
        self.result("failed", "later noise", detail={"filled": 1, "unconfirmed": 0})
        self.assertEqual([k for _v, k in self.kinds()].count("answer_summary"), 1)

    def test_failed_and_ignored_results(self):
        self.result("failed", "The page did not finish in time.")
        self.assertEqual(self.kinds(), [("extension", "failed")])
        self.result("filled", "late")
        self.assertEqual(len(self.events()), 1, "a stage that does not move forward writes nothing")


class Dismissed(LogBase):
    def test_a_dismissed_job_logs_nothing_for_a_run_that_was_still_going(self):
        from jobwatch.ext import outcome
        self.plan([field("fn", "First name")])
        self.store.reject_job(self.jid)
        before = self.events()
        job = self.store.get_job(self.jid)
        for stage in ("opened", "filled", "needs_human", "failed"):
            outcome.record(self.store, self.st, job, stage, "late", {"filled": 1, "unconfirmed": 0})
        self.assertEqual(self.events(), before)
        outcome.record(self.store, self.st, job, "confirmed", "it went through", {"filled": 1, "unconfirmed": 0})
        self.assertEqual([e["kind"] for e in self.events()][-2:], ["submitted", "confirmation"])


class Sensitive(LogBase):
    def setUp(self):
        super().setUp()
        self.apply.answers.update(resume_path=self.resume, city=CITY, expected_ctc=PAY, current_ctc=PAY, consent=True,
                                  authorized_to_work=True, needs_sponsorship=False, linkedin="https://example.com/in/" + "q" * 300,
                                  rules=[{"match": "disability", "answer": DISABILITY}])

    def test_sensitive_answers_never_reach_the_database(self):
        fields = [field("fn", "First name"), field("ctc", "Expected salary"), field("auth", "Are you legally authorized to work in India?"),
                  field("spon", "Will you require visa sponsorship?"), field("dis", "Do you have a disability?"),
                  field("city", "City"), field("li", "LinkedIn URL"), field("cv", "Resume", "file")]
        self.plan(fields)
        self.result("needs_human", "stopped", detail={"filled": 5, "unconfirmed": 0})
        raw = self.raw_log()
        for secret in (DISABILITY, PAY, "SENTINEL-RESUME-CONTENTS", "2400000", "2000000"):
            self.assertNotIn(secret, raw)
        rows = self.summary()
        for label in ("Expected salary", "Are you legally authorized to work in India?", "Will you require visa sponsorship?",
                      "Do you have a disability?"):
            self.assertEqual((rows[label]["answer"], rows[label]["sensitive"]), ("", True), label)
        self.assertTrue(rows["Expected salary"]["filled"], "the pay answer was sent; only its value is not kept")

    def test_ordinary_values_are_truncated_and_files_keep_only_their_name(self):
        self.plan([field("city", "City"), field("li", "LinkedIn URL"), field("cv", "Resume", "file")])
        self.result("needs_human", "stopped", detail={"filled": 3, "unconfirmed": 0})
        rows = self.summary()
        for label in ("City", "LinkedIn URL"):
            self.assertLessEqual(len(rows[label]["answer"]), 120, label)
        self.assertEqual(rows["City"]["answer"], CITY[:120])
        self.assertEqual((rows["Resume"]["answer"], rows["Resume"]["source"], rows["Resume"]["filled"]), ("resume file", "resume", True))
        self.assertNotIn("SENTINEL-RESUME-CONTENTS", self.raw_log())
        self.assertNotIn(self.resume, self.raw_log())
