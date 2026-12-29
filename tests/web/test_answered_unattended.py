"""Auto mode: a job you answered in Needs you applies on its own, in the background (unattended lane, headless, submitted only
when nothing is missing), instead of opening the visible window that waits for you. The "needs you" verdict a job got while a
question was open is worked out again once it is answered (engine.fresh_verdict), with the real apply.runner.preflight. Fake
apply API otherwise; no browser, no network, nothing is submitted anywhere. Fictional companies only."""
from __future__ import annotations

import re
import threading
from types import SimpleNamespace
from unittest import mock

from jobwatch import engine, guards, net, record
from jobwatch.apply import runner
from jobwatch.ext import queue as ext_queue
from jobwatch.ext import questions as asked
from jobwatch.models import Profile

from tests.web.helpers import Q, WebBase
from tests.web.pages.test_needs import form_fields
from tests.web.test_applyqueue import QueueBase, wait_for

NIGHT = "Are you willing to work night shifts?"
YN = ["Yes", "No"]
STALE = "1 required question(s) need you (unknown question: %s)" % NIGHT
CHECKBOX = "the form has a visible CAPTCHA checkbox (recaptcha): you tick it and click Submit"


class AnsweredBase(QueueBase, WebBase):
    """The real apply queue and web app; the fake apply API gets the real preflight and a form that asks NIGHT until a rule
    answers it."""

    def setUp(self):
        super().setUp()
        engine.save_profile(self.auto_profile(cap=20))
        self.store.set_setting("apply_workers", 3)
        self.apply.preflight = runner.preflight
        self.apply.build_plan = self.plan
        checklist = mock.patch.object(engine, "setup_checklist", return_value=[])
        checklist.start()
        self.addCleanup(checklist.stop)

    def plan(self, job, answers):
        rules = [r for r in answers.get("rules") or [] if isinstance(r, dict)]
        answered = any(re.search(str(r.get("match") or "^$"), NIGHT.lower()) for r in rules)
        missing = [] if answered else [Q(NIGHT, "select", YN)]
        return SimpleNamespace(fills=[], missing=missing, questions=list(missing), captcha="", why={NIGHT: "unknown question"},
                               categories=lambda: {"unknown question": [NIGHT]} if missing else {})

    def mode(self, mode):
        engine.save_profile(self.auto_profile(cap=20, mode=mode))

    def park_by_run(self, jid):
        """Park the job the way an unattended run does: the form asks NIGHT, so it waits in Needs you with the plan's verdict."""
        self.assertTrue(self.auto(jid))
        self.assertTrue(engine.APPLY.wait_idle(10))
        self.assertEqual(self.status_of(jid), "NEEDS_HUMAN")
        self.assertEqual(self.store.get_job(jid)["apply_verdict"], "assist")
        self.assertTrue(self.store.get_job(jid)["apply_reason"].startswith("1 required question(s) need you"))
        self.assertEqual(self.rec.calls, [], "parked before any browser")

    def park(self, jid, verdict="assist", reason=STALE):
        """A job left in Needs you for NEEDS (stored question rows), with the verdict it had then."""
        rows = [dict(record.missing_row(NIGHT, "unknown question"), kind="select", options=YN)]
        self.store.add_application_event(jid, "server", "opened", "", {})
        self.store.add_application_event(jid, "server", "answer_summary", "0 of 1", {"rows": rows})
        self.store.set_application(jid, "NEEDS_HUMAN", "missing: %s [unknown question]" % NIGHT)
        self.store.set_verdict(jid, verdict, reason)

    def answer_one(self, jid, remember=False):
        data = {"n": "1", "label_0": NIGHT, "kind_0": "select", "q_0": "Yes"}
        if remember:
            data["remember_0"] = "1"
        status, _h, _b = self.post("/needs-you/%d" % jid, data)
        self.assertEqual(status, 303)
        return self.app._flash

    def answer_grouped(self):
        fields = form_fields(self.get("/needs-you")[2], "/needs-you/questions")
        key = next(g.key for g in engine.question_groups(self.store, self.apply.load_answers()) if NIGHT in g.labels)
        fields.update({"a_" + key: ["Yes"]})
        status, _h, _b = self.post("/needs-you/questions", {k: v for k, v in fields.items() if k != "csrf"})
        self.assertEqual(status, 303)
        return self.app._flash

    def assert_ran_unattended(self, jid):
        self.assertTrue(wait_for(lambda: self.status_of(jid) == "SUBMITTED", 10), self.store.get_job(jid)["app_note"])
        calls = [c for c in self.rec.calls if c["job_id"] == jid]
        self.assertEqual(len(calls), 1, calls)
        c = calls[0]
        self.assertEqual((c["auto_submit"], c["unattended"], c["headless"]), (True, True, True), c)
        self.assertTrue(c["thread"].startswith("jobwatch-apply-job-"), c["thread"])

    def assert_ran_in_the_visible_window(self, jid):
        self.assertTrue(wait_for(lambda: any(c["job_id"] == jid for c in self.rec.calls), 10))
        c = next(c for c in self.rec.calls if c["job_id"] == jid)
        self.assertEqual((c["auto_submit"], c["unattended"], c["headless"]), (False, False, False), c)


class StaleVerdictOfAParkedJob(AnsweredBase):
    def test_answered_on_its_own_form_it_runs_unattended(self):
        jid = self.strong(1, "Acme Corp")
        self.park_by_run(jid)
        msg, _k = self.answer_one(jid)
        self.assertIn("Applying to this job now", msg)
        self.assert_ran_unattended(jid)
        self.assertEqual(self.store.get_job(jid)["apply_verdict"], "auto")

    def test_answered_on_the_grouped_form_it_runs_unattended(self):
        jid = self.strong(1, "Acme Corp")
        self.park_by_run(jid)
        msg, _k = self.answer_grouped()
        self.assertIn("1 job(s) are applying again", msg)
        self.assert_ran_unattended(jid)

    def test_a_waiting_answered_job_is_sent_by_a_queueing_pass(self):
        jid = self.strong(1, "Acme Corp")
        self.park(jid)
        self.store.set_application(jid, "NEEDS_HUMAN", engine.ANSWERED_NOTE)
        self.apply.add_rule(re.escape(NIGHT.lower()), "Yes", "select", exact=True)
        res = engine.kick_auto_apply(self.store, wait=None)
        self.assertEqual(res["queued"], 1, res)
        self.assert_ran_unattended(jid)

    def test_a_job_the_saved_answers_answer_now_is_sent_by_unpark_answered(self):
        jid = self.strong(1, "Acme Corp")
        self.park(jid)
        self.apply.add_rule(re.escape(NIGHT.lower()), "Yes", "select", exact=True)
        self.assertEqual(engine.unpark_answered(self.store), [jid])
        self.assert_ran_unattended(jid)

    def test_send_judges_a_stale_verdict_again(self):
        jid = self.strong(1, "Acme Corp")
        self.store.set_verdict(jid, "assist", STALE)
        self.apply.answers["rules"] = [{"match": re.escape(NIGHT.lower()), "answer": "Yes", "exact": True}]
        self.assertEqual(engine._send(self.store, self.store.get_job(jid), "auto"), "queued")
        self.assert_ran_unattended(jid)

    def test_a_full_needs_you_does_not_hold_back_a_job_with_a_stale_verdict(self):
        jid = self.strong(1, "Acme Corp")
        self.store.set_verdict(jid, "assist", STALE)
        self.assertFalse(engine._needs_blocked("auto", self.store.get_job(jid), engine.NEEDS_QUEUE_CAP, self.store))
        self.store.set_verdict(jid, "assist", CHECKBOX)
        self.assertTrue(engine._needs_blocked("auto", self.store.get_job(jid), engine.NEEDS_QUEUE_CAP, self.store))

    def test_a_visible_captcha_checkbox_verdict_stays(self):
        jid = self.strong(1, "Acme Corp")
        self.store.set_verdict(jid, "assist", CHECKBOX)
        row = engine.fresh_verdict(self.store, self.store.get_job(jid))
        self.assertEqual((row["apply_verdict"], row["apply_reason"]), ("assist", CHECKBOX))
        self.assertEqual(self.store.get_job(jid)["apply_verdict"], "assist")


class KickLockBusy(AnsweredBase):
    def test_the_answered_job_waits_without_a_window_and_the_next_pass_sends_it_unattended(self):
        jid = self.strong(1, "Acme Corp")
        self.park_by_run(jid)
        real = engine.requeue_answered
        self.assertTrue(engine._kick_lock.acquire(timeout=5))
        released = False
        try:
            with mock.patch.object(engine, "requeue_answered", lambda store, jobs, lock_timeout=10: real(store, jobs, 0.2)):
                msg, _k = self.answer_one(jid, remember=True)
            self.assertIn("goes out on its own as soon as the apply queue has room", msg)
            self.assertEqual(self.store.get_job(jid)["app_note"], engine.ANSWERED_NOTE)
            self.assertEqual(self.rec.calls, [], "no visible window was opened for it")
            engine._kick_lock.release()
            released = True
            self.assert_ran_unattended(jid)
        finally:
            if not released:
                engine._kick_lock.release()
        self.assertTrue(wait_for(lambda: not [t for t in threading.enumerate() if t.name == "jobwatch-kick"]))

    def test_on_the_grouped_form_too(self):
        jid = self.strong(1, "Acme Corp")
        self.park_by_run(jid)
        real = engine.requeue_answered
        self.assertTrue(engine._kick_lock.acquire(timeout=5))
        released = False
        try:
            with mock.patch.object(engine, "requeue_answered", lambda store, jobs, lock_timeout=10: real(store, jobs, 0.2)):
                msg, _k = self.answer_grouped()
            self.assertIn("1 job(s) go out on their own soon: 1 because it waits for room in the apply queue", msg)
            self.assertEqual(self.rec.calls, [])
            engine._kick_lock.release()
            released = True
            self.assert_ran_unattended(jid)
        finally:
            if not released:
                engine._kick_lock.release()
        self.assertTrue(wait_for(lambda: not [t for t in threading.enumerate() if t.name == "jobwatch-kick"]))


class JobsAutoModeWouldNotPick(AnsweredBase):
    def stretch(self, i=1, company="Globex"):
        jid = self.strong(i, company, title="Platform Engineer")
        self.assertEqual(self.store.get_job(jid)["tier"], "stretch")
        self.park(jid)
        return jid

    def test_a_stretch_job_you_answered_runs_unattended_not_through_the_extension(self):
        jid = self.stretch()
        msg, _k = self.answer_one(jid)
        self.assertIn("Applying to this job now", msg)
        self.assert_ran_unattended(jid)
        self.assertEqual(ext_queue.list(self.store), [])

    def test_a_stretch_job_answered_on_the_grouped_form_runs_unattended(self):
        jid = self.stretch()
        self.answer_grouped()
        self.assert_ran_unattended(jid)

    def test_without_a_browser_it_goes_out_as_before(self):
        jid = self.stretch()
        with mock.patch.object(engine, "browser_missing", return_value=True):
            self.answer_one(jid)
            self.assert_ran_in_the_visible_window(jid)

    def test_a_closed_posting_is_still_not_applied_to(self):
        jid = self.stretch()
        guards.clear_cache()
        self.addCleanup(guards.clear_cache)
        with mock.patch.object(net, "probe", lambda url, timeout=10: (404, url, "")):
            self.answer_one(jid)
            self.assertTrue(wait_for(lambda: self.status_of(jid) == "SKIPPED", 10), self.store.get_job(jid)["app_note"])
        self.assertEqual(self.store.job_state(jid), "dismissed")
        self.assertEqual(self.rec.calls, [])


class APersonIsStillNeeded(AnsweredBase):
    def checkbox_form(self):
        """The form asks NIGHT until a rule answers it and carries a visible CAPTCHA checkbox; every call's rules are kept."""
        self.seen_rules = []
        form = self.plan

        def plan(job, answers):
            self.seen_rules.append([r.get("match") for r in answers.get("rules") or [] if isinstance(r, dict)])
            return SimpleNamespace(**dict(vars(form(job, answers)), captcha="recaptcha-checkbox"))

        self.apply.build_plan = plan

    def test_a_visible_checkbox_with_an_open_question_is_remembered_by_the_stored_verdict(self):
        self.checkbox_form()
        jid = self.strong(1, "Acme Corp")
        self.assertTrue(self.auto(jid))
        self.assertTrue(engine.APPLY.wait_idle(10))
        row = self.store.get_job(jid)
        self.assertEqual((row["app_status"], row["apply_verdict"]), ("NEEDS_HUMAN", "assist"))
        self.assertEqual(row["apply_reason"], "%s; 1 required question(s) need you (unknown question: %s)" % (CHECKBOX, NIGHT))
        self.assertEqual(engine.fresh_verdict(self.store, dict(row))["apply_reason"], row["apply_reason"])
        self.assertTrue(row["app_note"].startswith("missing: %s" % NIGHT), row["app_note"])
        self.assertEqual(asked.category(row["app_note"], row["apply_reason"]), "question")
        self.assertEqual(asked.category("", CHECKBOX), "captcha")
        self.assertEqual(self.rec.calls, [])

    def test_answering_the_question_offers_the_visible_window_with_the_answer_not_a_second_unattended_run(self):
        self.checkbox_form()
        jid = self.strong(1, "Acme Corp")
        self.assertTrue(self.auto(jid))
        self.assertTrue(engine.APPLY.wait_idle(10))
        msg, _k = self.answer_one(jid)
        self.assertIn("Trying the application again now", msg)
        self.assert_ran_in_the_visible_window(jid)
        self.assertEqual(len([c for c in self.rec.calls if c["job_id"] == jid]), 1)
        self.assertEqual(len(self.seen_rules), 2, "the form was read once to park it and once for the visible run")
        self.assertEqual(self.seen_rules[0], [])
        self.assertEqual(len(self.seen_rules[1]), 1, "the visible run has the answer: nobody is asked the question twice")
        self.assertEqual(self.store.get_job(jid)["apply_verdict"], "assist")

    def test_preflight_keeps_both_when_a_checkbox_and_a_question_are_there(self):
        q = Q(NIGHT, "select", YN)
        job = {"source": "greenhouse", "url": "https://boards.greenhouse.io/acme/jobs/1", "apply_url": "", "title": "Backend Engineer"}
        both = SimpleNamespace(missing=[q], captcha="recaptcha-checkbox", why={NIGHT: "unknown question"},
                               categories=lambda: {"unknown question": [NIGHT]})
        verdict, why = runner.preflight(job, both)
        self.assertEqual((verdict, why), ("assist", "%s; 1 required question(s) need you (unknown question: %s)" % (CHECKBOX, NIGHT)))
        only_q = SimpleNamespace(**dict(vars(both), captcha=""))
        self.assertEqual(runner.preflight(job, only_q), ("assist", "1 required question(s) need you (unknown question: %s)" % NIGHT))
        only_box = SimpleNamespace(**dict(vars(both), missing=[]))
        self.assertEqual(runner.preflight(job, only_box), ("assist", CHECKBOX))

    def test_a_visible_captcha_checkbox_keeps_the_visible_window(self):
        jid = self.strong(1, "Acme Corp")
        self.park(jid, reason=CHECKBOX)
        self.answer_one(jid)
        self.assert_ran_in_the_visible_window(jid)

    def test_a_site_that_always_needs_a_person_keeps_the_visible_window(self):
        sources = {name: SimpleNamespace(name=name, applyable=True) for name in ("greenhouse", "ashby", "workable")}
        with mock.patch.object(self.src, "list_sources", return_value=sources):
            jid = self.strong(1, "Acme Corp", source="workable")
            self.park(jid)
            self.answer_one(jid)
            self.assert_ran_in_the_visible_window(jid)
        self.assertEqual(self.store.get_job(jid)["apply_reason"], runner.ASSIST_ONLY_SOURCES["workable"])

    def test_review_mode_keeps_the_visible_window(self):
        self.mode("review")
        jid = self.strong(1, "Acme Corp")
        self.park(jid)
        self.answer_one(jid)
        self.assert_ran_in_the_visible_window(jid)


class WhatYouExcludedOrDroppedMeanwhileStillHolds(AnsweredBase):
    """A job parked for a question runs unattended once answered even outside the profile's scope, but a word the profile excludes
    since and a company marked not interested since still stop it, when it is queued and when a worker takes it."""

    def setUp(self):
        super().setUp()
        self.exclude()

    def exclude(self, *words):
        p = self.auto_profile(cap=20, scope="strong")
        p.exclude_words = list(words)
        engine.save_profile(p)

    def assert_skipped(self, jid, why):
        self.assertEqual(self.status_of(jid), "SKIPPED")
        self.assertIn(why, self.store.get_job(jid)["app_note"])
        self.assertEqual([c for c in self.rec.calls if c["job_id"] == jid], [])
        self.assertNotIn(jid, engine.APPLY.live_ids())

    def test_an_exclude_word_added_after_parking_skips_the_job_answered_on_its_own_form(self):
        jid = self.strong(1, "Acme Corp")
        self.park(jid)
        self.exclude("backend")
        msg, kind = self.answer_one(jid)
        self.assertIn("not applied to", msg)
        self.assertEqual(kind, "warn")
        self.assert_skipped(jid, "excluded word 'backend'")
        self.assertEqual(self.rec.calls, [])

    def test_a_company_marked_not_interested_after_parking_skips_the_job_answered_on_its_own_form(self):
        jid = self.strong(1, "Acme Corp")
        self.park(jid)
        self.store.suppress_company("Acme Corp")
        msg, _k = self.answer_one(jid)
        self.assertIn("not applied to", msg)
        self.assert_skipped(jid, "you are not interested in Acme Corp")

    def test_a_job_outside_the_scope_is_skipped_too(self):
        jid = self.strong(1, "Globex", title="Platform Engineer")
        self.assertEqual(self.store.get_job(jid)["tier"], "stretch")
        self.park(jid)
        self.exclude("platform")
        self.answer_one(jid)
        self.assert_skipped(jid, "excluded word 'platform'")

    def test_on_the_grouped_form_only_the_blocked_jobs_are_skipped(self):
        fine = self.strong(1, "Acme Corp")
        word = self.strong(2, "Initech", title="Backend Engineer Contract")
        company = self.strong(3, "Globex")
        stretch = self.strong(4, "Example Labs", title="Platform Engineer")
        for jid in (fine, word, company, stretch):
            self.park(jid)
        self.exclude("contract")
        self.store.suppress_company("Globex")
        msg, kind = self.answer_grouped()
        self.assertIn("2 job(s) were not applied to", msg)
        self.assertIn("2 job(s) are applying again", msg)
        self.assertEqual(kind, "warn")
        self.assert_ran_unattended(fine)
        self.assert_ran_unattended(stretch)
        self.assert_skipped(word, "excluded word 'contract'")
        self.assert_skipped(company, "you are not interested in Globex")
        self.assertEqual(sorted(c["job_id"] for c in self.rec.calls), sorted([fine, stretch]))

    def test_a_job_waiting_for_room_that_you_exclude_or_drop_meanwhile_is_skipped_not_left_waiting(self):
        word = self.strong(1, "Acme Corp", title="Backend Engineer Contract")
        company = self.strong(2, "Globex")
        for jid in (word, company):
            self.park(jid)
            self.store.set_application(jid, "NEEDS_HUMAN", engine.ANSWERED_NOTE)
        self.exclude("contract")
        self.store.suppress_company("Globex")
        self.assertEqual(engine.kick_auto_apply(self.store, wait=None)["queued"], 0)
        self.assert_skipped(word, "excluded word 'contract'")
        self.assert_skipped(company, "you are not interested in Globex")

    def test_a_blocked_job_does_not_come_back_through_the_next_requeue_or_pass(self):
        jid = self.strong(1, "Acme Corp")
        self.park(jid)
        self.exclude("backend")
        res = engine.requeue_answered(self.store, [(jid, [])])
        self.assertEqual((res["queued"], res["waiting"], res["skipped"]), ([], [], [jid]))
        self.assertEqual(engine.requeue_answered(self.store, [(jid, [])])["kept"], [jid])
        self.apply.add_rule(re.escape(NIGHT.lower()), "Yes", "select", exact=True)
        self.assertEqual(engine.unpark_answered(self.store), [])
        self.assertEqual(engine.kick_auto_apply(self.store, wait=None)["queued"], 0)
        self.assert_skipped(jid, "excluded word 'backend'")

    def test_a_saved_answer_does_not_send_a_job_of_a_company_you_dropped(self):
        jid = self.strong(1, "Acme Corp")
        self.park(jid)
        self.store.suppress_company("Acme Corp")
        self.apply.add_rule(re.escape(NIGHT.lower()), "Yes", "select", exact=True)
        self.assertEqual(engine.unpark_answered(self.store), [])
        self.assert_skipped(jid, "you are not interested in Acme Corp")

    def test_a_job_waiting_in_the_apply_queue_is_checked_again_when_a_worker_takes_it(self):
        word = self.strong(1, "Acme Corp", title="Backend Engineer Contract")
        company = self.strong(2, "Globex")
        self.exclude("contract")
        self.store.suppress_company("Globex")
        for jid in (word, company):
            self.assertTrue(engine.APPLY.submit(self.store, jid, auto_submit=True, origin="answered", priority=True))
        self.assertTrue(engine.APPLY.wait_idle(10))
        self.assert_skipped(word, "excluded word 'contract'")
        self.assert_skipped(company, "you are not interested in Globex")

    def test_the_fit_and_the_company_cooldown_stay_yours_to_overrule(self):
        done = self.strong(1, "Globex", title="Backend Engineer")
        self.store.set_application(done, "SUBMITTED", "auto-submitted")
        jid = self.strong(2, "Globex", title="Platform Engineer")
        self.park(jid)
        self.exclude("contract")
        self.assertEqual(self.store.get_job(jid)["tier"], "stretch")
        self.answer_one(jid)
        self.assert_ran_unattended(jid)

    def test_recheck_for_an_answered_job_runs_only_the_two_rules(self):
        jid = self.strong(1, "Acme Corp", title="Platform Engineer")
        self.store.set_application(self.strong(2, "Acme Corp", title="Backend Engineer"), "SUBMITTED", "auto-submitted")

        def check(profile, **kw):
            v = guards.recheck(self.store.get_job(jid), profile, {}, engine.clock(), store=self.store, live=False, **kw)
            return v.ok, v.code

        plain = Profile()
        self.assertEqual(check(plain, answered=True), (True, ""))
        self.assertEqual(check(plain, auto=True), (False, guards.COOLDOWN))
        self.assertEqual(check(plain), (True, ""), "a job you started on the job page is not held to either rule")
        self.assertEqual(check(Profile(exclude_words=["platform"]), answered=True), (False, guards.EXCLUDED_WORD))
        self.store.suppress_company("Acme Corp")
        self.assertEqual(check(plain, answered=True), (False, guards.SUPPRESSED))
        self.assertEqual(check(plain), (True, ""))
