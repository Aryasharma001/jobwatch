"""ext/reasons.py: the closed set of reason codes, coverage, the extension and server-runner paths into apply_attempts, and the
aggregate. Fake data only."""
from __future__ import annotations

import json
import unittest
from types import SimpleNamespace
from typing import Any, Dict, List

from jobwatch.ext import queue, reasons
from jobwatch.ext.reasons import Observed

from jobwatch import engine

from tests.ext.base import ExtBase
from tests.ext.fields import fixture_fields
from tests.web.helpers import Q
from tests.web.test_applyqueue import QueueBase

JOB = {"id": 1, "source": "greenhouse", "url": "https://boards.greenhouse.io/acme/jobs/1", "apply_url": ""}
ESSAY = "essay / free text (never invented)"
LONG = "What is the favourite colour of your pet? " * 10


def field(ref: str, required: bool = True, label: str = "") -> Dict[str, Any]:
    return {"ref": ref, "kind": "text", "label": label or ref, "required": required, "signals": {}, "options": []}


def observed(body_extra: Dict[str, Any] = None, missing: List[Dict[str, str]] = (), fills: List[str] = (), verdict: str = "assist",
             mode: str = "auto", job: Dict[str, Any] = JOB, fields: List[Dict[str, Any]] = None) -> Observed:
    obs = Observed()
    body = {"url": "https://boards.greenhouse.io/acme/jobs/1/apply", "fields": fields if fields is not None else
            [field("a"), field("b", required=False)]}
    body.update(body_extra or {})
    response = {"fills": [{"ref": r, "action": "fill"} for r in fills], "missing": list(missing), "verdict": verdict}
    obs.plan(job, body, response, mode)
    return obs


class Store:
    def __init__(self):
        self.rows: List[tuple] = []

    def add_attempt(self, *row):
        self.rows.append(row)


class Mapping(unittest.TestCase):
    def test_categories_become_codes(self):
        cases = {ESSAY: "missing_required:essay / free text", "unknown question": "missing_required:unknown question",
                 "profile answer missing: yoe": "missing_required:profile answer missing: yoe",
                 "confirm resume suggestion: degree": "missing_required:confirm resume suggestion: degree",
                 "consent box (turn on consent in your answers)": "missing_required:consent box",
                 "unsupported field type (<script>)": "missing_required:unsupported field type",
                 "demographic question without a decline option": "missing_required:demographic question without a decline option",
                 "no option matches your answer": "no_matching_option", "file upload": "file_missing",
                 "file upload (set the resume / cover-letter path)": "file_missing", "": "missing_required:unknown question"}
        for category, code in cases.items():
            with self.subTest(category=category):
                self.assertEqual(reasons.category_code(category), code)
                self.assertTrue(reasons.is_code(code))

    def test_hostile_category_text_never_makes_an_invalid_code(self):
        for text in ("x" * 500, "<b>\n", "missing_required:" * 20, "A\u0000B"):
            self.assertTrue(reasons.is_code(reasons.category_code(text)), text)
        for bad in ("", "nope", "missing_required:", "missing_required:" + "a" * 81, "captcha ", None, 5):
            self.assertFalse(reasons.is_code(bad), repr(bad))

    def test_extension_plan_flags(self):
        miss = [{"ref": "a", "label": "Why Acme Corp?", "category": ESSAY}]
        cases = [
            ("captcha", observed({"captcha": True}), "", "captcha"),
            ("code", observed({"code_gate": True}), "", "emailed_code"),
            ("off limits", observed({"url": "https://www.linkedin.com/jobs/view/1"}), "", "off_limits_site"),
            ("workday", observed({"url": "https://acme.wd1.myworkdayjobs.com/en/job/1"}, job=dict(JOB, source="workday")), "",
             "site_not_automated"),
            ("review", observed(verdict="auto", mode="review"), "", "review_mode"),
            ("missing", observed(missing=miss), "", "missing_required:essay / free text"),
            ("unconfirmed", observed(verdict="auto"), "", "unconfirmed_fill"),
        ]
        for name, obs, note, code in cases:
            detail = {"unconfirmed": 2} if name == "unconfirmed" else {}
            with self.subTest(name):
                self.assertIn(code, obs.reasons(note, detail))

    def test_review_mode_is_only_named_when_nothing_else_stopped_the_run(self):
        self.assertEqual(observed(verdict="auto", mode="review").reasons("", {}), ["review_mode"])
        both = observed({"captcha": True}, verdict="auto", mode="review")
        self.assertEqual(both.reasons("", {}), ["captcha"])
        self.assertEqual(observed(verdict="auto", mode="auto").reasons("", {}), [])

    def test_extension_notes_name_the_stop_when_the_plan_did_not(self):
        cases = {"Refused: this site is on the helper's deny list.": "off_limits_site",
                 "Only https job pages are supported.": "site_not_automated",
                 "No application form was found on the page. It may need you to click Apply first.": "no_form_found",
                 "No form fields in this frame.": "no_form_found",
                 "Filled 5 field(s). No submit button was found.": "no_submit_button",
                 "The page did not finish in time.": "timeout", "Site access was not granted in time.": "timeout",
                 "A visible CAPTCHA challenge is on the page.": "captcha",
                 "Submitted, then The page asks to verify you are human.": "captcha",
                 "The page asks for a code sent to you.": "emailed_code",
                 "A visible CAPTCHA challenge is on the page. The page asks for a code sent to you.": "emailed_code"}
        for note, code in cases.items():
            with self.subTest(note=note):
                self.assertIn(code, Observed().reasons(note, {}))

    def test_a_question_label_cannot_fake_a_reason(self):
        note = "Filled 2 field(s). Needs your answer: Do you mind a CAPTCHA? The page asks for a code sent to you."
        self.assertEqual(Observed().reasons(note, {}), [])

    def test_runner_outcomes(self):
        plan = SimpleNamespace(missing=[SimpleNamespace(label="Q")], why={"Q": ESSAY}, categories=lambda: {ESSAY: ["Q"]})
        cases = [
            (("SUBMITTED", "auto-submitted", None, True), []),
            (("SUBMITTED", "submitted by you", None, False), ["review_mode"]),
            (("SUBMITTED", "finished by hand", None, True), ["unconfirmed_fill"]),
            (("SKIPPED", "apply yourself (x)", None, True), ["site_not_automated"]),
            (("NEEDS_HUMAN", "missing: Q [essay / free text (never invented)]", plan, True), ["missing_required:essay / free text"]),
            (("NEEDS_HUMAN", "missing: a CAPTCHA page is showing [captcha]", None, True), ["captcha"]),
            (("NEEDS_HUMAN", "missing: an emailed security code step showed after Submit [code]", None, True), ["emailed_code"]),
            (("NEEDS_HUMAN", "missing: x [unfilled field]", None, True), ["unconfirmed_fill"]),
            (("NEEDS_HUMAN", "missing: Workable's layout is not verified [needs review]", None, True), ["site_not_automated"]),
            (("NEEDS_HUMAN", "missing: Q [no option matches your answer, file upload]", None, True), ["no_matching_option", "file_missing"]),
            (("NEEDS_HUMAN", "no Submit button found; screenshot: x", None, True), ["no_submit_button"]),
            (("NEEDS_HUMAN", "submit not confirmed: the form is still showing", None, True), ["no_confirmation"]),
            (("NEEDS_HUMAN", "a CAPTCHA page is showing and the browser is headless", None, True), ["captcha"]),
            (("NEEDS_HUMAN", "unfilled: Phone", None, True), ["unconfirmed_fill"]),
            (("UNCONFIRMED", "submitted but no confirmation page was detected", None, True), ["no_confirmation"]),
            (("NO_BROWSER", "install playwright", None, True), ["no_browser"]),
            (("ERROR", "stopped: the apply watchdog gave up", None, True), ["timeout"]),
            (("ERROR", "stopped after 5 min without finishing", None, True), ["timeout"]),
            (("ERROR", "the application form did not load", None, True), ["no_form_found"]),
            (("ERROR", "could not read the form", None, True), ["no_form_found"]),
            (("ERROR", "ValueError: boom", None, True), ["other"]),
            (("FILLED", "filled, not submitted", None, False), ["review_mode"]),
            (("FILLED", "filled, not submitted (assist)", None, True), ["site_not_automated"]),
        ]
        for args, want in cases:
            status, note, p, auto = args
            with self.subTest(status=status, note=note):
                self.assertEqual(reasons.run_reasons(JOB, status, note, p, auto), want)

    def test_runner_off_limits_job(self):
        job = dict(JOB, url="https://www.linkedin.com/jobs/view/1")
        self.assertEqual(reasons.run_reasons(job, "SKIPPED", "never automated"), ["off_limits_site"])

    def test_every_code_is_reachable(self):
        seen = set()
        samples = [observed({"captcha": True, "code_gate": True}), observed(verdict="auto", mode="review"),
                   observed({"url": "https://www.linkedin.com/jobs/view/1"}),
                   observed({"url": "https://acme.wd1.myworkdayjobs.com/x"}, job=dict(JOB, source="workday")),
                   observed(missing=[{"ref": "a", "label": "Q", "category": "no option matches your answer"},
                                     {"ref": "b", "label": "F", "category": "file upload"},
                                     {"ref": "c", "label": "E", "category": ESSAY}])]
        for obs in samples:
            seen.update(obs.reasons("", {"unconfirmed": 1}))
        seen.update(samples[1].reasons("", {}))
        for note in ("No application form was found", "No submit button was found.", "The page did not finish in time.",
                     "Submitted, but the page showed no confirmation."):
            seen.update(Observed().reasons(note, {}))
        store = Store()
        reasons.ext_attempt(store, SimpleNamespace(observed={}), JOB, "unconfirmed", "", False, None)
        seen.update(store.rows[0][4])
        seen.update(reasons.run_reasons(JOB, "NO_BROWSER", ""))
        seen.update(reasons.run_reasons(JOB, "ERROR", "boom"))
        self.assertEqual(sorted(set(reasons.FIXED_CODES) - seen), [])
        self.assertTrue(any(c.startswith(reasons.MISSING) for c in seen))
        self.assertTrue(all(reasons.is_code(c) for c in seen), sorted(c for c in seen if not reasons.is_code(c)))


class Coverage(unittest.TestCase):
    def test_extension_counts_required_and_all_fields(self):
        fields = [field("a"), field("b"), field("c", required=False), field("d", required=False)]
        miss = [{"ref": "b", "label": "B", "category": ESSAY}]
        obs = observed(fields=fields, fills=["a", "c"], missing=miss)
        self.assertEqual(obs.coverage({}), (1, 2, 2, 4))

    def test_the_extensions_filled_count_wins_over_the_plan(self):
        obs = observed(fields=[field("a"), field("b")], fills=["a", "b"])
        self.assertEqual(obs.coverage({"filled": 1}), (2, 2, 1, 2))
        self.assertEqual(obs.coverage({"filled": 99}), (2, 2, 2, 2))

    def test_a_skip_action_is_not_an_answer(self):
        obs = observed(fields=[field("a")], fills=[])
        obs.plan(JOB, {"url": "https://example.com/x", "fields": [field("a")]},
                 {"fills": [{"ref": "a", "action": "skip"}], "missing": []}, "auto")
        self.assertEqual(obs.coverage({}), (0, 1, 0, 1))

    def test_runner_plan_counts(self):
        fill = lambda required: SimpleNamespace(required=required)  # noqa: E731
        plan = SimpleNamespace(fills=[fill(True), fill(False)], missing=[SimpleNamespace(label="Q")], skipped=[],
                               questions=[object()] * 4)
        self.assertEqual(reasons.run_coverage(plan), (1, 2, 2, 4))
        self.assertEqual(reasons.run_coverage(None), (0, 0, 0, 0))


class Recording(unittest.TestCase):
    def test_unknown_question_labels_are_cut_and_only_those_are_kept(self):
        miss = [{"ref": "a", "label": LONG, "category": "unknown question"},
                {"ref": "b", "label": "Describe yourself", "category": ESSAY}]
        st = SimpleNamespace(observed={1: observed(missing=miss)})
        store = Store()
        reasons.ext_attempt(store, st, JOB, "needs_human", "", False, {})
        labels = store.rows[0][5]
        self.assertEqual(len(labels), 1)
        self.assertEqual(len(labels[0]), reasons.MAX_QUESTION)
        self.assertTrue(LONG.startswith(labels[0]))

    def test_a_confirmed_submission_is_a_clean_completion(self):
        store = Store()
        reasons.ext_attempt(store, SimpleNamespace(observed={}), JOB, "submitted", "", True, None)
        self.assertEqual(store.rows[0][:5], (1, "extension", "greenhouse", True, []))

    def test_a_hand_finish_after_a_hand_off_adds_no_row(self):
        store = Store()
        for step in ("submitted", "unconfirmed"):
            reasons.ext_attempt(store, SimpleNamespace(observed={}), JOB, step, "", True, None, prev="needs_human")
        self.assertEqual(store.rows, [])

    def test_recording_never_raises(self):
        reasons.ext_attempt(None, None, JOB, "failed", "", False, None)
        reasons.run_attempt(None, JOB, "ERROR", "x")
        reasons.observe(None, JOB, {}, {}, "auto")

    def test_vendor_comes_from_the_page_then_the_job(self):
        self.assertEqual(reasons.vendor_of({"source": "lever"}, "https://boards.greenhouse.io/acme/jobs/9"), "greenhouse")
        self.assertEqual(reasons.vendor_of({"source": "Lever"}, "https://example.com/x"), "lever")
        self.assertEqual(reasons.vendor_of({"source": ""}), "other")


class Summary(unittest.TestCase):
    def row(self, codes, completed=False, vendor="greenhouse", req=(1, 2), every=(2, 4), questions=()):
        return {"reasons": list(codes), "completed": completed, "vendor": vendor, "questions": list(questions),
                "req_done": req[0], "req_total": req[1], "all_done": every[0], "all_total": every[1]}

    def test_aggregate(self):
        rows = [self.row(["captcha"]), self.row(["captcha", "review_mode"], vendor="lever", questions=["Q1"]),
                self.row([], completed=True, req=(2, 2), every=(4, 4)), self.row(["other"], req=(0, 0), every=(0, 0), questions=["Q1"])]
        s = reasons.summarize(rows)
        self.assertEqual((s["attempts"], s["completed"]), (4, 1))
        self.assertEqual(s["reasons"][0], ("captcha", 2))
        self.assertAlmostEqual(s["required_avg"], (0.5 + 0.5 + 1.0) / 3)
        self.assertAlmostEqual(s["all_avg"], (0.5 + 0.5 + 1.0) / 3)
        self.assertEqual(s["vendors"][0], ("greenhouse", 3, 1, "captcha"))
        self.assertEqual(s["vendors"][1], ("lever", 1, 0, "captcha"))
        self.assertEqual(s["questions"], [("Q1", 2)])

    def test_no_rows(self):
        s = reasons.summarize([])
        self.assertEqual((s["attempts"], s["required_avg"], s["all_avg"], s["reasons"], s["vendors"], s["questions"]),
                         (0, None, None, [], [], []))

    def test_invalid_codes_from_a_damaged_row_are_ignored(self):
        self.assertEqual(reasons.summarize([self.row(["captcha", "not a code"])])["reasons"], [("captcha", 1)])


class ExtReport(ExtBase):
    """The real /api/ext/plan and /api/ext/result handlers record one attempt row per finished run."""

    def setUp(self):
        super().setUp()
        self.pair()
        self.set_mode("auto")
        self.jid = self.add_job(1, "Backend Engineer", source="greenhouse")
        queue.add(self.store, self.jid)

    def plan(self, fields=None, jid=None, **extra):
        body = {"job_id": jid or self.jid, "url": "https://job-boards.greenhouse.io/acme/jobs/1", "captcha": False,
                "code_gate": False, "fields": fixture_fields("greenhouse") if fields is None else fields}
        body.update(extra)
        s, _h, b = self.ext("POST", "/api/ext/plan", body)
        self.assertEqual(s, 200, b)
        return b

    def result(self, stage, note="", confirmation=False, detail=None, jid=None):
        body = {"job_id": jid or self.jid, "stage": stage, "note": note, "confirmation": confirmation}
        if detail is not None:
            body["detail"] = detail
        return self.ext("POST", "/api/ext/result", body)[2]

    def rows(self):
        return self.store.attempts_since("")

    def test_needs_human_after_a_plan_records_reasons_vendor_and_coverage(self):
        self.result("opened")
        plan = self.plan()
        self.result("filled", "Filled 3 field(s).")
        self.assertEqual(self.rows(), [])
        self.result("needs_human", "Needs your answer.", detail={"filled": 3, "unconfirmed": 0})
        (row,) = self.rows()
        self.assertEqual((row["via"], row["vendor"], row["completed"]), ("extension", "greenhouse", 0))
        self.assertIn("missing_required:essay / free text", row["reasons"])
        self.assertIn("missing_required:consent box", row["reasons"])
        required = sum(1 for f in fixture_fields("greenhouse") if f.get("required") is True)
        self.assertEqual(row["req_total"], required)
        self.assertEqual(row["req_total"] - row["req_done"], len(plan["missing"]))
        self.assertEqual((row["all_total"], row["all_done"]), (len(fixture_fields("greenhouse")), 3))

    def test_unknown_question_label_is_stored_cut_and_nothing_else_from_the_page(self):
        fields = [field("q1", label=LONG), dict(field("q2", label="Phone"), signals={"autocomplete": "tel"})]
        self.plan(fields=fields)
        self.result("needs_human", "Needs your answer.")
        (row,) = self.rows()
        self.assertIn("missing_required:unknown question", row["reasons"])
        self.assertEqual(row["questions"], [LONG[:reasons.MAX_QUESTION].strip()])
        stored = json.dumps(row)
        for private in ("test@example.com", "Test", "+91 90000", "Example University", "Bengaluru"):
            self.assertNotIn(private, stored)

    def test_review_mode_run_is_recorded_as_review_mode(self):
        self.set_mode("review")
        self.plan(fields=[field("n", label="Full name")])
        self.result("needs_human", "Not submitted because Jobwatch did not allow submitting this one.")
        self.assertEqual(self.rows()[0]["reasons"], ["review_mode"])

    def test_captcha_flag_from_the_page_is_recorded(self):
        self.plan(fields=[field("n", label="Full name")], captcha=True)
        self.result("needs_human", "Not submitted because a CAPTCHA is on the page.")
        self.assertEqual(self.rows()[0]["reasons"], ["captcha"])

    def test_confirmed_submission_counts_as_finished_without_you(self):
        self.plan(fields=[field("n", label="Full name")])
        self.result("submitted", "Submitted and the page confirmed it.", confirmation=True)
        (row,) = self.rows()
        self.assertEqual((row["completed"], row["reasons"], row["req_total"], row["req_done"]), (1, [], 1, 1))

    def test_unconfirmed_submission_is_no_confirmation(self):
        self.plan(fields=[field("n", label="Full name")])
        self.result("submitted", "Submitted, but the page showed no confirmation.")
        self.assertEqual((self.rows()[0]["completed"], self.rows()[0]["reasons"]), (0, ["no_confirmation"]))

    def test_failed_without_a_plan_uses_the_note(self):
        self.result("failed", "Refused: this site is on the helper's deny list.")
        self.assertEqual(self.rows()[0]["reasons"], ["off_limits_site"])

    def test_repeated_or_hand_finished_reports_add_no_row(self):
        self.plan(fields=[field("n", label="Full name")])
        self.result("needs_human", "x")
        self.assertTrue(self.result("needs_human", "x")["ignored"])
        self.result("submitted", "by hand", confirmation=True)
        self.assertEqual(len(self.rows()), 1)

    def test_opened_clears_what_an_earlier_run_observed(self):
        self.plan(fields=[field("q", label=LONG)])
        self.result("opened")
        self.assertEqual(self.st.observed, {})

    def test_a_malformed_detail_is_harmless(self):
        for n, detail in enumerate(("x", 5, [1], {"filled": "a", "unconfirmed": {}})):
            jid = self.add_job(10 + n, "Backend Engineer", source="lever")
            self.result("needs_human", "x", detail=detail, jid=jid)
        self.assertEqual(len(self.rows()), 4)


class ServerRun(unittest.TestCase):
    def test_runner_attempt_row(self):
        store = Store()
        fill = SimpleNamespace(required=True)
        plan = SimpleNamespace(fills=[fill], missing=[SimpleNamespace(label=LONG)], skipped=[], questions=[1, 2, 3],
                               why={LONG: "unknown question"}, categories=lambda: {"unknown question": [LONG]})
        reasons.run_attempt(store, JOB, "NEEDS_HUMAN", "missing: x [unknown question]", plan)
        job_id, via, vendor, completed, codes, labels, *cov = store.rows[0]
        self.assertEqual((job_id, via, vendor, completed, codes), (1, "server", "greenhouse", False, ["missing_required:unknown question"]))
        self.assertEqual(labels, [LONG[:reasons.MAX_QUESTION].strip()])
        self.assertEqual(cov, [1, 2, 1, 3])

    def test_clean_auto_submit_is_a_completion(self):
        store = Store()
        reasons.run_attempt(store, JOB, "SUBMITTED", "auto-submitted")
        self.assertEqual((store.rows[0][3], store.rows[0][4]), (True, []))


class ServerQueue(QueueBase):
    """The apply queue records one row per finished job, whichever way the runner ended."""

    def attempts(self, result=None, missing=()):
        if result is not None:
            self.rec.result = result
        self.apply.missing = list(missing)
        jid = self.strong(1, "Acme Corp")
        self.assertTrue(self.auto(jid))
        self.assertTrue(engine.APPLY.wait_idle(10))
        return self.store.attempts_since("")

    def test_clean_auto_submit(self):
        (row,) = self.attempts()
        self.assertEqual((row["via"], row["vendor"], row["completed"], row["reasons"]), ("server", "greenhouse", 1, []))

    def test_runner_needs_human_note_becomes_a_reason(self):
        (row,) = self.attempts(("NEEDS_HUMAN", "missing: a CAPTCHA page is showing (only a person may solve it) [captcha]"))
        self.assertEqual((row["completed"], row["reasons"]), (0, ["captcha"]))

    def test_missing_questions_before_the_browser_opens(self):
        # only complete forms are attempted: an incomplete one is parked for you, no browser and no attempt row
        self.assertEqual(self.attempts(missing=[Q("What is the favourite colour of your pet?")]), [])
        self.assertEqual(self.rec.calls, [])
        (latest,) = self.store.latest_applications()
        self.assertEqual(latest["status"], "NEEDS_HUMAN")
        self.assertTrue(latest["note"].startswith("missing: What is the favourite colour of your pet?"), latest["note"])

    def test_an_error_is_recorded_as_other(self):
        (row,) = self.attempts(("ERROR", "ValueError: boom"))
        self.assertEqual(row["reasons"], ["other"])


if __name__ == "__main__":
    unittest.main()
