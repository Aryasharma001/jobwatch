"""Assisted apply, server side: GET /api/ext/job for the tab the extension opens, plans that never allow a submit, and the three
recording stages (submitted_by_you, confirmed, closed). Filling alone never counts as applied."""
from __future__ import annotations

import os
import re
import unittest
from pathlib import Path

from jobwatch import engine
from jobwatch.ext import outcome
from jobwatch.ext import plan as ext_plan
from jobwatch.models import Profile

from tests.ext.direct import DirectBase
from tests.ext.fields import fixture_fields

SRC = Path(__file__).resolve().parents[2] / "src" / "jobwatch"
ASHBY_PAGE = "https://jobs.ashbyhq.com/acme/1/application"


class JobEndpoint(DirectBase):
    def setUp(self):
        super().setUp()
        self.jid = self.add_job(1, "Backend Engineer", source="ashby")

    def test_the_job_the_tab_opens_with_its_application_page(self):
        status, body = self.call("GET", "/api/ext/job?id=%d" % self.jid)
        self.assertEqual(status, 200, body)
        self.assertEqual(body, {"id": self.jid, "title": "Backend Engineer", "company": "Acme Corp",
                                "url": "https://example.com/acme/1", "apply_url": "https://jobs.ashbyhq.com/acme/1/application"})

    def test_a_job_without_a_known_form_page_gives_its_own_apply_address(self):
        jid = self.add_job(2, "Backend Engineer", source="careers", token="acme-careers")
        body = self.call("GET", "/api/ext/job?id=%d" % jid)[1]
        self.assertEqual((body["url"], body["apply_url"]),
                         ("https://example.com/acme-careers/2", "https://example.com/acme-careers/2/apply"))

    def test_unknown_or_malformed_ids_are_404(self):
        for q in ("", "?id=", "?id=0", "?id=-1", "?id=abc", "?id=1e3", "?id=%d" % (self.jid + 99), "?id=" + "9" * 40, "?id=5_0"):
            with self.subTest(q=q):
                self.assertEqual(self.call("GET", "/api/ext/job" + q)[0], 404)

    def test_it_needs_the_pairing_token_and_only_answers_get(self):
        self.assertEqual(self.call("GET", "/api/ext/job?id=%d" % self.jid, token="wrong")[0], 401)
        self.assertEqual(self.call("GET", "/api/ext/job?id=%d" % self.jid, token="")[0], 401)
        self.assertEqual(self.call("POST", "/api/ext/job", {"id": self.jid})[0], 405)

    def test_asking_for_a_job_counts_as_hearing_from_the_extension(self):
        self.store.set_setting("ext_seen_at", None)
        self.clock.t += 100
        self.call("GET", "/api/ext/job?id=%d" % self.jid)
        self.assertEqual(self.store.get_setting("ext_seen_at"), self.clock.t)


class NoQueue(DirectBase):
    def test_the_one_job_long_poll_is_gone(self):
        self.assertEqual(self.call("GET", "/api/ext/next?wait=0")[0], 404)

    def test_the_ping_says_nothing_about_a_mode(self):
        status, body = self.call("GET", "/api/ext/ping?phase=idle")
        self.assertEqual((status, set(body)), (200, {"ok", "version", "paired"}))


class NeverSubmits(DirectBase):
    def setUp(self):
        super().setUp()
        p = os.path.join(self.tmp, "resume.pdf")
        with open(p, "wb") as f:
            f.write(b"%PDF-1.4 test")
        self.apply.answers["resume_path"] = p
        self.jid = self.add_job(1, "Backend Engineer", source="ashby")

    def plan(self, **extra):
        body = {"job_id": self.jid, "url": ASHBY_PAGE, "captcha": False, "code_gate": False, "fields": fixture_fields("ashby")}
        body.update(extra)
        status, b = self.call("POST", "/api/ext/plan", body)
        self.assertEqual(status, 200, b)
        return b

    def test_a_fully_answered_form_is_filled_and_never_allowed_to_submit(self):
        b = self.plan()
        self.assertEqual((b["verdict"], b["submit_allowed"], b["missing"]), ("assist", False, []))
        self.assertTrue(any(f["action"] == "fill" for f in b["fills"]))

    def test_no_daily_limit_practice_pause_or_applying_hours_touch_a_plan(self):
        self.store.set_application(self.jid, "QUEUED", "waiting for the extension")
        engine.save_profile(Profile(current_title="Engineer"))
        for name in ("daily_cap", "applied_today", "practice_on", "pause_text", "apply_window_text", "auto_mode", "load_profile"):
            if hasattr(engine, name):
                self.patch(engine, name, side_effect=AssertionError(name))
        b = self.plan()
        self.assertEqual((b["verdict"], b["submit_allowed"]), ("assist", False))
        self.assertTrue(b["fills"])
        self.assertNotRegex(b["reason"], re.compile(r"limit|practice|hours|review mode|pause", re.I))

    def test_a_captcha_or_code_step_is_named_and_still_never_submittable(self):
        b = self.plan(captcha=True, code_gate=True)
        self.assertFalse(b["submit_allowed"])
        self.assertIn(ext_plan.CAPTCHA_REASON, b["reason"])
        self.assertIn(ext_plan.CODE_REASON, b["reason"])

    def test_a_job_already_applied_to_gets_no_fills(self):
        self.store.set_application(self.jid, "SUBMITTED", "you applied", via="you")
        b = self.plan()
        self.assertEqual((b["verdict"], b["fills"], b["submit_allowed"]), ("alert", [], False))
        self.assertIn("already applied", b["reason"])

    def test_plan_and_outcome_never_use_a_model_or_capture_proof(self):
        for name in ("ext/plan.py", "ext/outcome.py", "web/routes/ext.py"):
            text = (SRC / name).read_text(encoding="utf-8")
            with self.subTest(name=name):
                self.assertNotRegex(text, r"from \.+ai\b|import ai\b|plan_again|mark_rows|_proof|AI_DEADLINE")
                values = re.findall(r"submit_allowed[\"']?\s*[:=]\s*([^,}\s)]+)", text)
                self.assertEqual(set(values) - {"False"}, set(), "the server never allows a submit")


class Recording(DirectBase):
    def setUp(self):
        super().setUp()
        self.jid = self.add_job(1, "Backend Engineer", source="ashby")

    def result(self, stage, **extra):
        body = {"job_id": self.jid, "stage": stage, "note": extra.pop("note", ""), **extra}
        return self.call("POST", "/api/ext/result", body)

    def job(self):
        return self.store.get_job(self.jid)

    def kinds(self):
        return [(e["via"], e["kind"]) for e in self.store.application_events(self.jid)]

    def test_filling_alone_never_counts_as_applied(self):
        self.assertEqual(self.result("opened")[0], 200)
        self.assertEqual(self.result("filled", note="Filled 5 field(s).")[0], 200)
        self.assertEqual(self.job()["app_status"], "FILLED")
        self.assertNotIn(self.job()["app_status"], ("SUBMITTED", "UNCONFIRMED"))

    def test_your_submit_press_is_submitted_by_you_then_the_confirmation_makes_it_submitted(self):
        self.result("opened")
        self.result("filled", note="Filled 5 field(s).")
        self.assertEqual(self.result("submitted_by_you"), (200, {"ok": True}))
        self.assertEqual(self.job()["app_status"], "UNCONFIRMED")
        self.assertEqual(self.kinds()[-1], ("you", "unconfirmed"))
        self.assertEqual(self.result("confirmed", confirmation_text="Thank you for applying to Acme Corp!",
                                     final_url="https://jobs.ashbyhq.com/acme/1/thanks?token=SECRET")[0], 200)
        self.assertEqual(self.job()["app_status"], "SUBMITTED")
        conf = [e for e in self.store.application_events(self.jid) if e["kind"] == "confirmation"]
        self.assertEqual((conf[-1]["text"], conf[-1]["data"]), ("Thank you for applying to Acme Corp!",
                                                                 {"url": "jobs.ashbyhq.com/acme/1/thanks"}))
        self.assertEqual(self.kinds()[-2], ("extension", "submitted"))

    def test_a_confirmation_without_a_press_seen_is_still_submitted(self):
        self.result("filled")
        self.result("confirmed", confirmation_text="Application received")
        self.assertEqual(self.job()["app_status"], "SUBMITTED")

    def test_a_tab_closed_with_no_submit_seen_is_an_event_only(self):
        self.result("filled", note="Filled 3 field(s).")
        self.assertEqual(self.result("closed")[0], 200)
        self.assertEqual(self.job()["app_status"], "FILLED")
        self.assertEqual(self.kinds()[-1], ("extension", "closed_unsent"))

    def test_closed_after_a_press_or_a_confirmation_is_ignored(self):
        self.result("submitted_by_you")
        self.assertEqual(self.result("closed")[1], {"ok": True, "ignored": True})
        self.assertNotIn(("extension", "closed_unsent"), self.kinds())
        self.assertEqual(self.job()["app_status"], "UNCONFIRMED")

    def test_a_late_fill_report_never_moves_an_applied_job_back(self):
        self.result("confirmed", confirmation_text="Thanks for applying")
        for stage in ("filled", "needs_human", "failed", "submitted_by_you"):
            self.assertEqual(self.result(stage)[1], {"ok": True, "ignored": True}, stage)
        self.assertEqual(self.job()["app_status"], "SUBMITTED")

    def test_a_new_assisted_apply_after_a_stop_records_its_own_fill(self):
        self.result("filled")
        self.result("needs_human", note="Needs your answer: Notice period.")
        self.result("opened")
        self.result("filled", note="Filled 6 field(s).")
        self.assertEqual(self.job()["app_status"], "FILLED")

    def test_your_press_is_recorded_even_on_a_job_you_had_turned_down(self):
        self.store.reject_job(self.jid)
        self.result("filled")
        self.result("submitted_by_you")
        self.assertEqual(self.job()["app_status"], "UNCONFIRMED")

    def test_the_old_stage_of_a_helper_submit_is_refused(self):
        status, body = self.result("submitted", confirmation=True)
        self.assertEqual(status, 400, body)
        self.assertIsNone(self.job()["app_status"] or None)

    def test_a_result_never_asks_the_engine_for_more_work(self):
        if hasattr(engine, "ext_refill"):
            self.patch(engine, "ext_refill", side_effect=AssertionError("refill"))
        self.store.set_application(self.jid, "QUEUED", "waiting for the extension")
        for stage in ("opened", "filled", "needs_human"):
            self.assertEqual(self.result(stage)[0], 200, stage)

    def test_record_rejects_stages_outside_the_contract(self):
        self.assertEqual(outcome.STAGES, ("opened", "filled", "needs_human", "failed", "submitted_by_you", "confirmed", "closed"))
        with self.assertRaises(outcome.BadRequest):
            outcome.record(self.store, self.st, self.job(), "submitted", "x")


if __name__ == "__main__":
    unittest.main()
