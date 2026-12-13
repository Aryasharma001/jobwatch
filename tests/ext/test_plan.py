"""POST /api/ext/plan against fields read from the recorded Greenhouse/Ashby/Lever/Recruitee forms."""
from __future__ import annotations

import json
import os
import unittest

from jobwatch.ext import plan as ext_plan

from tests.ext.base import ExtBase
from tests.ext.fields import fixture_fields


def by_ref(items):
    return {x["ref"]: x for x in items}


class PlanBase(ExtBase):
    def setUp(self):
        super().setUp()
        self.pair()
        self.set_mode("auto")
        self.resume = self.write_file("resume.pdf", b"%PDF-1.4 test")
        self.apply.answers["resume_path"] = self.resume
        self.jobs = {src: self.add_job(i, "Backend Engineer", source=src) for i, src in
                     enumerate(("greenhouse", "ashby", "lever", "recruitee"), start=1)}

    def write_file(self, name, data):
        p = os.path.join(self.tmp, name)
        with open(p, "wb") as f:
            f.write(data)
        return p

    def plan(self, src, fields=None, **extra):
        body = {"job_id": self.jobs[src], "url": f"https://example.com/acme/{src}/apply", "captcha": False, "code_gate": False,
                "fields": fixture_fields(src) if fields is None else fields}
        body.update(extra)
        s, _h, b = self.ext("POST", "/api/ext/plan", body)
        self.assertEqual(s, 200, b)
        return b


class Mapping(PlanBase):
    def test_response_shape(self):
        b = self.plan("ashby")
        self.assertEqual(set(b), {"fills", "missing", "verdict", "reason", "submit_allowed"})
        for f in b["fills"]:
            self.assertEqual(set(f), {"ref", "action", "value", "option_value", "source", "confidence"})
            self.assertIn(f["action"], ("fill", "check", "select", "upload", "skip"))
            self.assertIn(f["source"], ("profile", "answers", "resume", "rule"))
            self.assertTrue(0 <= f["confidence"] <= 1)

    def test_greenhouse_required_missing_is_assist(self):
        b = self.plan("greenhouse")
        self.assertEqual((b["verdict"], b["submit_allowed"]), ("assist", False))
        miss = by_ref(b["missing"])
        self.assertEqual(set(miss), {"question_9000004", "question_9000010"})
        self.assertEqual(miss["question_9000010"]["category"], "essay / free text (never invented)")
        self.assertEqual(miss["question_9000004"]["category"], "consent box (turn on consent in your answers)")
        fills = by_ref(b["fills"])
        self.assertEqual((fills["first_name"]["value"], fills["email"]["value"]), ("Test", "test@example.com"))
        self.assertEqual(fills["question_9000005"]["value"], "Yes")
        self.assertEqual(fills["question_9000008"]["value"], ["None of the above"])
        self.assertIn("2 required question(s)", b["reason"])

    def test_answering_everything_makes_greenhouse_auto(self):
        self.apply.answers["consent"] = True
        self.apply.answers["rules"] = [{"match": "achievements", "answer": "Shipped a payments service."}]
        b = self.plan("greenhouse")
        self.assertEqual((b["verdict"], b["submit_allowed"], b["missing"]), ("auto", True, []))
        fills = by_ref(b["fills"])
        self.assertEqual(fills["question_9000010"]["source"], "answers")
        self.assertEqual(fills["question_9000004"]["action"], "select")

    def test_ashby_all_answered_is_auto_and_maps_yes_no(self):
        b = self.plan("ashby")
        self.assertEqual((b["verdict"], b["submit_allowed"], b["reason"]), ("auto", True, ""))
        fills = by_ref(b["fills"])
        self.assertEqual(fills["_systemfield_name"]["value"], "Test User")
        self.assertEqual(fills["22222222-aaaa-bbbb-cccc-000000000001"]["action"], "check")
        self.assertEqual(fills["22222222-aaaa-bbbb-cccc-000000000002"]["value"], "No")
        self.assertEqual(fills["22222222-aaaa-bbbb-cccc-000000000004"]["value"], "1 month")
        self.assertNotIn("22222222-aaaa-bbbb-cccc-000000000005", fills)

    def test_recruitee_radio_option_values_and_text(self):
        fills = by_ref(self.plan("recruitee")["fills"])
        auth = fills["candidate.openQuestionAnswers.7900001.flag"]
        self.assertEqual((auth["action"], auth["value"], auth["option_value"]), ("check", "Yes", "true"))
        self.assertEqual(fills["candidate.openQuestionAnswers.7900003.content"]["value"], "Up to 30 days")

    def test_lever_lakh_bands_and_checkbox_group(self):
        fills = by_ref(self.plan("lever")["fills"])
        self.assertEqual(fills["cards[11111111-0000-4000-8000-000000000001][field1]"]["value"], "20 - 25 LPA")
        spons = fills["cards[11111111-0000-4000-8000-000000000002][field1]"]
        self.assertEqual((spons["action"], spons["value"]), ("check", ["No, I do not need sponsorship"]))

    def test_captcha_blocks_submit(self):
        b = self.plan("ashby", captcha=True)
        self.assertEqual((b["verdict"], b["submit_allowed"]), ("assist", False))
        self.assertIn("CAPTCHA", b["reason"])
        self.assertTrue(b["fills"])

    def test_code_gate_blocks_submit(self):
        b = self.plan("ashby", code_gate=True)
        self.assertEqual((b["verdict"], b["submit_allowed"]), ("assist", False))
        self.assertIn("security code", b["reason"])

    def test_captcha_on_top_of_missing_keeps_both_reasons(self):
        b = self.plan("greenhouse", captcha=True)
        self.assertEqual((b["verdict"], b["submit_allowed"]), ("assist", False))
        self.assertIn("required question", b["reason"])
        self.assertIn("CAPTCHA", b["reason"])

    def test_review_mode_never_allows_submit(self):
        self.set_mode("review")
        b = self.plan("ashby")
        self.assertEqual((b["verdict"], b["submit_allowed"]), ("auto", False))
        self.assertIn("review mode", b["reason"])

    def test_off_limits_page_gets_nothing(self):
        b = self.plan("ashby", url="https://www.linkedin.com/jobs/view/1/apply")
        self.assertEqual((b["verdict"], b["fills"], b["missing"], b["submit_allowed"]), ("alert", [], [], False))

    def test_unsupported_source_is_assist_never_auto(self):
        jid = self.add_job(9, "Backend Engineer", source="remoteok")
        s, _h, b = self.ext("POST", "/api/ext/plan", {"job_id": jid, "url": "https://example.com/apply", "fields": fixture_fields("ashby")})
        self.assertEqual((s, b["verdict"], b["submit_allowed"]), (200, "assist", False))
        self.assertTrue(b["fills"])

    def test_bad_requests(self):
        good = {"job_id": self.jobs["ashby"], "url": "https://example.com/a", "fields": []}
        self.assertEqual(self.ext("POST", "/api/ext/plan", dict(good, job_id=99999))[0], 404)
        self.assertEqual(self.ext("POST", "/api/ext/plan", dict(good, job_id="1"))[0], 404)
        self.assertEqual(self.ext("POST", "/api/ext/plan", dict(good, url="javascript:alert(1)"))[0], 400)
        self.assertEqual(self.ext("POST", "/api/ext/plan", dict(good, fields="x"))[0], 400)
        self.assertEqual(self.ext("POST", "/api/ext/plan", dict(good, fields=[{"kind": "text"}]))[0], 400)
        self.assertEqual(self.ext("POST", "/api/ext/plan", dict(good, fields=[{"ref": "a"}] * (ext_plan.MAX_FIELDS + 1)))[0], 400)

    def test_nothing_from_the_plan_is_stored(self):
        self.plan("greenhouse")
        stored = json.dumps(self.store.recent_events(500)) + json.dumps(self.store.list_applications())
        self.assertNotIn("test@example.com", stored)
        self.assertNotIn("Bengaluru", stored)


class Rules(PlanBase):
    def test_eeo_is_decline_only(self):
        for src, ref, want in (("greenhouse", "question_9000009", "Prefer not to say"),
                               ("ashby", "33333333-aaaa-bbbb-cccc-000000000001", "Decline to self-identify"),
                               ("lever", "eeo[gender]", "Decline to self-identify")):
            with self.subTest(src=src):
                self.assertEqual(by_ref(self.plan(src)["fills"])[ref]["value"], want)

    def test_eeo_without_decline_option_is_never_answered(self):
        self.apply.answers["rules"] = [{"match": "gender", "answer": "Male"}]
        field = {"ref": "g", "label": "Gender", "kind": "select", "required": True,
                 "options": [{"value": "m", "text": "Male"}, {"value": "f", "text": "Female"}]}
        b = self.plan("ashby", fields=[field])
        self.assertEqual(b["fills"], [])
        self.assertEqual(b["missing"][0]["category"], "demographic question without a decline option")
        self.assertEqual(b["verdict"], "assist")

    def test_consent_unticked_by_default(self):
        b = self.plan("recruitee")
        self.assertNotIn("candidate.agreements.0.consent", by_ref(b["fills"]))
        self.assertIn("candidate.agreements.0.consent", by_ref(b["missing"]))
        self.assertNotIn("consent[marketing]", by_ref(self.plan("lever")["fills"]))

    def test_consent_ticked_only_when_allowed_and_marketing_never(self):
        self.apply.answers["consent"] = True
        c = by_ref(self.plan("recruitee")["fills"])["candidate.agreements.0.consent"]
        self.assertEqual((c["action"], c["value"]), ("check", True))
        self.assertNotIn("consent[marketing]", by_ref(self.plan("lever")["fills"]))

    def test_placeholder_options_are_dropped(self):
        field = {"ref": "n", "label": "Notice period", "kind": "select", "required": True,
                 "options": [{"value": "", "text": "Select..."}, {"value": "30", "text": "30 days"}, {"value": "60", "text": "60 days"}]}
        f = self.plan("ashby", fields=[field])["fills"][0]
        self.assertEqual((f["value"], f["option_value"]), ("30 days", "30"))


class Files(PlanBase):
    def test_resume_and_cover_letter_routing(self):
        fills = by_ref(self.plan("greenhouse")["fills"])
        self.assertEqual((fills["resume"]["action"], fills["resume"]["value"]), ("upload", "resume"))
        self.assertEqual(fills["cover_letter"]["action"], "skip")
        self.apply.answers["cover_letter_path"] = self.write_file("cover.pdf", b"%PDF-1.4 cover")
        fills = by_ref(self.plan("greenhouse")["fills"])
        self.assertEqual((fills["cover_letter"]["action"], fills["cover_letter"]["value"]), ("upload", "cover_letter"))
        rec = by_ref(self.plan("recruitee")["fills"])
        self.assertEqual(rec["input-candidate.cv-radix-:R4:"]["value"], "resume")

    def test_no_resume_means_skip_and_missing_when_required(self):
        self.apply.answers["resume_path"] = ""
        b = self.plan("greenhouse")
        self.assertEqual(by_ref(b["fills"])["resume"]["action"], "skip")
        self.assertEqual(by_ref(b["missing"])["resume"]["category"], "file upload (set the resume / cover-letter path)")
        self.assertNotIn("upload", [f["action"] for f in b["fills"]])

    def test_resume_with_a_bad_extension_is_not_uploaded(self):
        self.apply.answers["resume_path"] = self.write_file("resume.exe", b"MZ")
        self.assertEqual(by_ref(self.plan("ashby")["fills"])["_systemfield_resume"]["action"], "skip")

    def test_several_unlabelled_file_fields_are_skipped(self):
        fields = [{"ref": "a", "label": "Attachment", "kind": "file"}, {"ref": "b", "label": "Other file", "kind": "file"}]
        fills = by_ref(self.plan("ashby", fields=fields)["fills"])
        self.assertEqual((fills["a"]["action"], fills["b"]["action"]), ("skip", "skip"))

    def test_single_file_field_gets_the_resume_and_signals_count(self):
        fills = by_ref(self.plan("ashby", fields=[{"ref": "a", "label": "Attach", "kind": "file"}])["fills"])
        self.assertEqual(fills["a"]["action"], "upload")
        fields = [{"ref": "a", "label": "Attach", "kind": "file", "signals": {"name": "cv_upload"}},
                  {"ref": "b", "label": "Attach", "kind": "file", "signals": {"id": "portfolio"}}]
        fills = by_ref(self.plan("ashby", fields=fields)["fills"])
        self.assertEqual((fills["a"]["action"], fills["b"]["action"]), ("upload", "skip"))

    def test_resume_path_never_appears_in_the_plan(self):
        self.assertNotIn(self.resume, json.dumps(self.plan("greenhouse")))


class SourceLabelTests(unittest.TestCase):
    def test_resume_inferred_answers_are_labelled_and_scored_as_resume(self):
        from jobwatch.apply import resume_infer
        how = "resume: 5 years Python"
        self.assertEqual(ext_plan._source(how), "resume")
        self.assertEqual(ext_plan._confidence(how, "resume"), resume_infer.FILL_CONFIDENCE)

    def test_other_sources_keep_their_scores(self):
        self.assertEqual(ext_plan._source("saved rule"), "answers")
        self.assertEqual(ext_plan._confidence("saved rule", "answers"), 0.95)
        self.assertEqual(ext_plan._confidence("profile: yoe", "profile"), 1.0)
        self.assertEqual(ext_plan._confidence("closest option", "rule"), 0.6)


if __name__ == "__main__":
    unittest.main()
