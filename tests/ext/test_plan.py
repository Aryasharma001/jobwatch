"""POST /api/ext/plan against fields read from the recorded Greenhouse/Ashby/Lever/Recruitee forms."""
from __future__ import annotations

import json
import os
import unittest

from unittest import mock

from jobwatch import engine
from jobwatch.ext import health, queue
from jobwatch.ext import plan as ext_plan
from jobwatch.models import Profile
from jobwatch.web.routes import ext as ext_routes

from tests.ext.base import ExtBase
from tests.ext.fields import fixture_fields


def by_ref(items):
    return {x["ref"]: x for x in items}


VENDOR_PAGES = {"greenhouse": "https://job-boards.greenhouse.io/acme/jobs/1", "ashby": "https://jobs.ashbyhq.com/acme/1/application",
                "lever": "https://jobs.lever.co/acme/1/apply", "recruitee": "https://acme.recruitee.com/o/engineer/c/new",
                "workable": "https://apply.workable.com/acme/j/ABC123/apply/"}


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

    def plan(self, src, fields=None, url=None, **extra):
        body = {"job_id": self.jobs[src], "url": url or VENDOR_PAGES[src], "captcha": False, "code_gate": False,
                "fields": fixture_fields(src) if fields is None else fields}
        body.update(extra)
        s, _h, b = self.ext("POST", "/api/ext/plan", body)
        self.assertEqual(s, 200, b)
        return b


class Mapping(PlanBase):
    def test_a_form_on_any_other_site_is_never_submittable_by_the_extension(self):
        on_vendor = self.plan("ashby")
        self.assertTrue(on_vendor["submit_allowed"])
        for url in ("https://careers.acme.example/jobs/1/apply", "https://example.com/acme/ashby/apply",
                    "https://jobs.lever.co/acme/1/apply"):
            with self.subTest(url=url):
                other = self.plan("ashby", url=url)
                self.assertFalse(other["submit_allowed"])
                self.assertEqual(other["verdict"], "assist")
                self.assertIn(ext_plan.OFF_VENDOR_REASON, other["reason"])

    def test_response_shape(self):
        b = self.plan("ashby")
        self.assertEqual(set(b), {"fills", "missing", "verdict", "reason", "submit_allowed"})
        for f in b["fills"]:
            self.assertEqual(set(f) - {"context"}, {"ref", "action", "value", "option_value", "source", "confidence"})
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

    def test_city_fill_carries_the_profile_place_for_suggestion_lists(self):
        fills = by_ref(self.plan("lever")["fills"])
        loc = fills["location-input"]
        self.assertEqual((loc["action"], loc["value"], loc["context"]), ("fill", "Bengaluru", {
            "city": "Bengaluru", "country": "India", "queries": ["Bengaluru", "Bangalore", "Bengaluru, India", "Bangalore, India"]}))
        self.assertEqual([r for r, f in fills.items() if "context" in f], ["location-input"])
        self.assertEqual(by_ref(self.plan("greenhouse")["fills"])["candidate-location"]["context"],
                         {"city": "Bengaluru", "country": "India", "queries": ["Bengaluru", "Bangalore", "Bengaluru, India", "Bangalore, India"]})
        self.apply.answers["region"] = " Karnataka "
        self.assertEqual(by_ref(self.plan("lever")["fills"])["location-input"]["context"],
                         {"city": "Bengaluru", "country": "India", "region": "Karnataka",
                          "queries": ["Bengaluru", "Bangalore", "Bengaluru, Karnataka", "Bangalore, Karnataka", "Bengaluru, India", "Bangalore, India"]})
        self.apply.answers["country"] = ""
        self.assertNotIn("context", by_ref(self.plan("lever")["fills"])["location-input"])   # a region alone is not enough

    def test_a_place_chosen_before_on_this_site_travels_with_the_city_fill(self):
        self.apply.answers["place_choices"] = [{"host": "jobs.lever.co", "query": "Bengaluru", "option": "Bengaluru, Karnataka, India"},
                                               {"host": "other.example.com", "query": "Bengaluru", "option": "Bengaluru Rural"}]
        ctx = by_ref(self.plan("lever")["fills"])["location-input"]["context"]
        self.assertEqual(ctx["remembered"], {"Bengaluru": "Bengaluru, Karnataka, India"})

    def test_a_remembered_place_naming_another_region_or_country_is_not_reused(self):
        self.apply.answers["region"] = "Karnataka"
        self.apply.answers["place_choices"] = [
            {"host": "jobs.lever.co", "query": "Bengaluru", "option": "Bengaluru, Maharashtra, India"},
            {"host": "jobs.lever.co", "query": "Bengaluru, Karnataka", "option": "Bengaluru, Karnataka, India"},
            {"host": "jobs.lever.co", "query": "Bengaluru, India", "option": "Bengaluru, Ontario, Canada"}]
        ctx = by_ref(self.plan("lever")["fills"])["location-input"]["context"]
        self.assertEqual(ctx["remembered"], {"Bengaluru, Karnataka": "Bengaluru, Karnataka, India"})
        self.apply.answers["place_choices"] = [{"host": "jobs.lever.co", "query": "Bengaluru", "option": "Bengaluru, Ontario, Canada"}]
        self.assertNotIn("remembered", by_ref(self.plan("lever")["fills"])["location-input"]["context"])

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


class PageHints(PlanBase):
    def field(self, ref, label, **signals):
        return {"ref": ref, "label": label, "kind": "text", "required": True, "signals": signals}

    def test_hints_are_the_lowercased_autocomplete_and_automation_values_only(self):
        fd = ext_plan._field(self.field("a", "Prénom", autocomplete="  Section-A Given-Name ", automation=" Name-Input ",
                                        name="first", placeholder="Prénom", section="About you"))
        self.assertEqual(ext_plan.to_question(fd).hints, {"autocomplete": "section-a given-name", "automation": "name-input"})
        self.assertEqual(ext_plan.to_question(ext_plan._field(self.field("b", "Prénom", name="first"))).hints, {})

    def test_oversized_and_odd_automation_values_are_bounded(self):
        long = ext_plan._field(self.field("a", "Code", automation="Q" * 500))
        self.assertEqual(long["signals"]["automation"], "Q" * ext_plan.MAX_AUTOMATION)
        for odd in ({"x": 1}, ["email-input"], True, None):
            with self.subTest(odd=odd):
                fd = ext_plan._field(self.field("a", "Courriel", automation=odd))
                self.assertEqual((fd["signals"]["automation"], ext_plan.to_question(fd).hints), ("", {}))

    def test_autocomplete_fills_a_translated_label_and_a_conflict_goes_to_the_human(self):
        b = self.plan("ashby", fields=[self.field("fn", "Prénom", autocomplete="given-name"),
                                       self.field("em", "Email", autocomplete="tel"),
                                       self.field("bd", "Date de naissance", autocomplete="bday")])
        fill = by_ref(b["fills"])["fn"]
        self.assertEqual((fill["value"], fill["source"], fill["confidence"]), ("Test", "profile", 1.0))
        self.assertEqual(set(by_ref(b["fills"])), {"fn"})
        self.assertEqual(set(by_ref(b["missing"])), {"em", "bd"})


class NotAnApplicationPage(PlanBase):
    CAREERS = "https://careers.acme.example/jobs"
    CAREERS_FIELDS = [
        {"ref": "id:cookie-analytics", "label": "Analytics cookies", "kind": "checkbox", "type": "checkbox", "required": False,
         "signals": {"name": "cookie_analytics", "id": "cookie-analytics"}, "options": [{"value": "on", "text": "Analytics cookies"}]},
        {"ref": "id:search-input", "label": "Search jobs", "kind": "text", "type": "search", "required": False,
         "signals": {"name": "q", "id": "search-input", "placeholder": "Search jobs"}},
        {"ref": "id:footer-form-name", "label": "Name", "kind": "text", "type": "text", "required": False,
         "signals": {"name": "name", "id": "footer-form-name"}},
        {"ref": "id:footer-form-email", "label": "Email", "kind": "text", "type": "email", "required": False,
         "signals": {"name": "email", "id": "footer-form-email"}},
    ]

    def test_a_careers_page_off_the_job_site_gets_no_fills_and_no_submit(self):
        b = self.plan("greenhouse", fields=self.CAREERS_FIELDS, url=self.CAREERS)
        self.assertEqual((b["verdict"], b["submit_allowed"], b["fills"], b["missing"]), ("assist", False, [], []))
        self.assertEqual(b["reason"], ext_plan.NOT_APPLICATION_REASON)

    def test_application_fields_off_the_job_site_still_plan(self):
        for url in (self.CAREERS, "https://boards.greenhouse.io/embed/job_app?for=acme&token=1"):
            with self.subTest(url=url):
                b = self.plan("greenhouse", url=url)
                self.assertNotEqual(b["reason"], ext_plan.NOT_APPLICATION_REASON)
                self.assertEqual(by_ref(b["fills"])["email"]["value"], "test@example.com")
        visa = {"ref": "id:visa", "label": "Which visa do you hold?", "kind": "text", "type": "text", "required": True, "signals": {}}
        self.assertNotEqual(self.plan("greenhouse", fields=[visa], url=self.CAREERS)["reason"], ext_plan.NOT_APPLICATION_REASON)

    def test_the_job_site_itself_is_not_second_guessed(self):
        b = self.plan("greenhouse", fields=self.CAREERS_FIELDS)
        self.assertNotEqual(b["reason"], ext_plan.NOT_APPLICATION_REASON)


class SubmitGate(PlanBase):
    """A job resumed after an Allow click is never submitted for you, and a queued job is held once the day's cap is used up."""
    def cap(self, n):
        p = Profile(current_title="Engineer", max_apply_per_day=n)
        engine.set_auto_mode(p, "auto")
        engine.save_profile(p)

    def test_a_job_resumed_after_an_allow_click_is_filled_and_left_for_you(self):
        jid = self.jobs["ashby"]
        self.store.set_application(jid, "NEEDS_HUMAN", "Needs site access for example.com")
        b = self.plan("ashby", resumed=True)
        self.assertFalse(b["submit_allowed"])
        self.assertTrue(b["fills"])
        self.assertIn(ext_routes.WAITS_FOR_YOU_REASON, b["reason"])

    def test_a_job_you_sent_yourself_is_still_submitted_in_auto_mode(self):
        b = self.plan("ashby")
        self.assertEqual((b["verdict"], b["submit_allowed"]), ("auto", True))

    def test_the_submit_time_check_still_runs_for_a_job_that_waits_for_you(self):
        jid = self.jobs["ashby"]
        self.store.set_application(jid, "NEEDS_HUMAN", "x")
        with self.store._tx() as db:
            db.execute("UPDATE jobs SET state='applied_manually' WHERE id=?", (jid,))
        b = self.plan("ashby", resumed=True)
        self.assertEqual((b["verdict"], b["submit_allowed"], b["fills"]), ("alert", False, []))

    def test_a_queued_job_is_submitted_while_the_cap_has_room(self):
        self.cap(1)
        self.store.set_application(self.jobs["ashby"], "QUEUED", "waiting for the extension")
        b = self.plan("ashby")
        self.assertEqual((b["verdict"], b["submit_allowed"], b["reason"]), ("auto", True, ""))

    def test_a_queued_job_is_not_submitted_once_other_applications_used_up_the_cap(self):
        self.cap(1)
        self.store.set_application(self.add_job(9, "Backend Engineer", token="globex", company="Globex"), "SUBMITTED", "ok")
        self.store.set_application(self.jobs["ashby"], "QUEUED", "waiting for the extension")
        b = self.plan("ashby")
        self.assertFalse(b["submit_allowed"])
        self.assertTrue(b["fills"])
        self.assertIn(ext_routes.CAP_REASON, b["reason"])

    def test_a_queued_job_is_not_submitted_while_server_jobs_running_now_fill_the_cap(self):
        self.cap(2)
        self.store.set_application(self.add_job(9, "Backend Engineer", token="globex", company="Globex"), "SUBMITTED", "ok")
        self.store.set_application(self.jobs["ashby"], "QUEUED", "waiting for the extension")
        busy = {"lanes": {"unattended": {"running": 1}}}
        with mock.patch.object(engine.APPLY, "status", return_value=busy):
            b = self.plan("ashby")
        self.assertFalse(b["submit_allowed"])
        self.assertIn(ext_routes.CAP_REASON, b["reason"])

    def test_the_job_itself_does_not_count_against_the_cap(self):
        self.cap(1)
        jid = self.jobs["ashby"]
        self.store.set_application(jid, "FILLED", "filled earlier today")
        self.store.set_application(jid, "QUEUED", "waiting for the extension")
        self.assertTrue(self.plan("ashby")["submit_allowed"])

    def test_review_mode_is_unchanged_by_the_cap(self):
        p = Profile(current_title="Engineer", max_apply_per_day=1)
        engine.set_auto_mode(p, "review")
        engine.save_profile(p)
        self.store.set_application(self.add_job(9, "Backend Engineer", token="globex", company="Globex"), "SUBMITTED", "ok")
        self.store.set_application(self.jobs["ashby"], "QUEUED", "waiting for the extension")
        b = self.plan("ashby")
        self.assertEqual((b["verdict"], b["submit_allowed"], b["reason"]), ("auto", False, ext_plan.REVIEW_REASON))


class FillOnly(PlanBase):
    """A job auto mode would not apply to by itself, answered on Needs you and handed to the extension, is filled and left for
    the person (ext.queue fill_only); a job the person sent with the per-job button, or one the engine queued, is not held."""

    def plan_job(self, jid):
        body = {"job_id": jid, "url": VENDOR_PAGES["ashby"], "captcha": False, "code_gate": False,
                "fields": fixture_fields("ashby")}
        s, _h, b = self.ext("POST", "/api/ext/plan", body)
        self.assertEqual(s, 200, b)
        return b

    def test_a_marked_job_is_filled_and_left_for_you_where_the_same_job_sent_by_hand_is_submitted(self):
        jid = self.jobs["ashby"]
        self.store.set_application(jid, "NEEDS_HUMAN", "x")
        queue.add(self.store, jid, fill_only=True)
        b = self.plan("ashby")
        self.assertFalse(b["submit_allowed"])
        self.assertTrue(b["fills"])
        self.assertIn(ext_routes.WAITS_FOR_YOU_REASON, b["reason"])
        queue.add(self.store, jid)
        self.assertEqual((self.plan("ashby")["verdict"], self.plan("ashby")["submit_allowed"]), ("auto", True))

    def test_a_stale_mark_never_holds_a_job_the_engine_queued(self):
        jid = self.jobs["ashby"]
        self.store.set_setting(queue.FILL_ONLY_KEY, [jid])
        self.store.set_application(jid, "QUEUED", "waiting for the extension")
        self.assertTrue(self.plan("ashby")["submit_allowed"])
        self.store.set_application(jid, "NEEDS_HUMAN", "x")
        self.assertEqual(engine._send_ext(self.store, self.store.get_job(jid)), "queued")
        self.assertEqual(queue.fill_only(self.store), [])
        self.assertTrue(self.plan("ashby")["submit_allowed"])

    def test_a_job_below_the_fit_answered_on_needs_you_is_never_submitted_by_the_extension(self):
        engine.update_profile(lambda p: setattr(p, "auto_scope", "strong"))
        missing = mock.patch.object(engine, "browser_missing", return_value=True)   # with a browser it runs in jobwatch's own
        missing.start()
        self.addCleanup(missing.stop)
        self.store.set_setting(health.SEEN_KEY, engine.clock())
        answered = self.add_job(20, "Platform Engineer", source="ashby")
        by_hand = self.add_job(21, "Platform Engineer", source="ashby", token="globex", company="Globex")
        self.assertNotEqual(self.store.get_job(answered)["tier"], "strong")
        for jid in (answered, by_hand):
            self.store.set_application(jid, "NEEDS_HUMAN", "browser extension: Needs your answer: Night shifts?")
        res = engine.requeue_answered(self.store, [(answered, [])])
        self.assertEqual(res["queued"], [answered])
        self.assertEqual((queue.fill_only(self.store), self.store.get_job(answered)["app_status"]), ([answered], "NEEDS_HUMAN"))
        b = self.plan_job(answered)
        self.assertFalse(b["submit_allowed"])
        self.assertIn(ext_routes.WAITS_FOR_YOU_REASON, b["reason"])
        queue.add(self.store, by_hand)
        self.assertTrue(self.plan_job(by_hand)["submit_allowed"])


class ConfidenceBands(PlanBase):
    def field(self, ref, label, texts, required=True, kind="select"):
        return {"ref": ref, "label": label, "kind": kind, "required": required,
                "options": [{"value": str(i), "text": t} for i, t in enumerate(texts)]}

    def test_a_closest_match_is_filled_marked_review_and_holds_submit(self):
        self.apply.answers["field_of_study"] = "Computer Science Engineering"
        b = self.plan("greenhouse", fields=[self.field("fos", "Field of study", ["Engineering in Computer Science Technology", "Design"])])
        fill = by_ref(b["fills"])["fos"]
        self.assertEqual((fill["value"], fill["option_value"], fill.get("review")), ("Engineering in Computer Science Technology", "0", True))
        self.assertAlmostEqual(fill["confidence"], 0.6)
        miss = by_ref(b["missing"])["fos"]
        self.assertTrue(miss["category"].startswith("check the closest match"))
        self.assertFalse(b["submit_allowed"])
        self.assertIn("Field of study", b["reason"])

    def test_a_clear_match_has_no_review_key(self):
        self.apply.answers["field_of_study"] = "Computer Science"
        b = self.plan("greenhouse", fields=[self.field("fos", "Field of study", ["Computer Science", "Design"])])
        fill = by_ref(b["fills"])["fos"]
        self.assertNotIn("review", fill)
        self.assertEqual(fill["confidence"], 1.0)
        self.assertEqual(b["missing"], [])

    def test_an_optional_closest_match_is_left_alone(self):
        self.apply.answers["field_of_study"] = "Computer Science Engineering"
        b = self.plan("greenhouse", fields=[self.field("fos", "Field of study", ["Engineering in Computer Science Technology", "Design"],
                                                       required=False),
                                            {"ref": "em", "label": "Email", "kind": "text", "required": True, "options": []}])
        self.assertNotIn("fos", by_ref(b["fills"]))
        self.assertEqual(b["missing"], [])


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
