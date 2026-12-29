"""Needs you, "Questions blocking N jobs": the open questions of every waiting job grouped, one answer unblocks every job that
asks the same thing, and those jobs go out again through the normal queueing path. Fictional companies; nothing is submitted."""
from __future__ import annotations

import re
from unittest import mock

from jobwatch import engine, record
from jobwatch.ext import queue
from jobwatch.ext import questions as asked_mod
from jobwatch.models import Profile

from tests.ext.test_routing import pair_store
from tests.web.helpers import WebBase
from tests.web.helpers import HOSTILE
from tests.web.pages.test_needs import assert_classes_styled, form_fields
from tests.web.ui.lint import assert_clean_page

YN = ["Yes", "No"]
NIGHT = ("Are you willing to work night shifts?", "select", YN)
NIGHT_2 = ("Can you work night shifts?", "select", YN)
TRAVEL = ("Are you able to travel for work up to 25% of the time?", "select", YN)
SPONSOR = ("Will you now or in the future require visa sponsorship to work here?", "select", YN)
CONSENT = ("I consent to the processing of my personal data", "checkbox", [])
WHY_US = ("Why do you want to work at Initech?", "textarea", [])


class QuestionQueueBase(WebBase):
    def setUp(self):
        super().setUp()
        p = Profile(current_title="Engineer", max_apply_per_day=20)
        engine.set_auto_mode(p, "auto")
        engine.save_profile(p)
        self.sent = []
        submit = mock.patch.object(engine.APPLY, "submit", side_effect=self._submit)
        submit.start()
        self.addCleanup(submit.stop)

    def _submit(self, store, job_id, **kw):
        self.sent.append((job_id, kw))
        store.set_application(job_id, "QUEUED", "")
        return True

    def strong_only(self):
        engine.update_profile(lambda p: setattr(p, "auto_scope", "strong"))

    def park(self, i, company, questions, ext=True, title="Backend Engineer"):
        jid = self.add_job(i, title, company=company, token=company.lower().replace(" ", ""))
        rows = [dict(record.missing_row(label, "unknown question"), kind=kind, options=list(opts)) for label, kind, opts in questions]
        self.store.add_application_event(jid, "extension" if ext else "server", "opened", "", {})
        self.store.add_application_event(jid, "extension" if ext else "server", "answer_summary", "0 of 1", {"rows": rows})
        labels = "; ".join(label for label, _k, _o in questions)
        note = ("browser extension: Filled 2 field(s). Needs your answer: %s." % labels if ext
                else "missing: %s [unknown question]" % labels)
        self.store.set_application(jid, "NEEDS_HUMAN", note)
        return jid

    def groups(self):
        return engine.question_groups(self.store, self.apply.load_answers())

    def group_of(self, label):
        return next(g for g in self.groups() if label in g.labels)

    def answer(self, data):
        body = self.get("/needs-you")[2]
        fields = form_fields(body, "/needs-you/questions")
        fields.update(data)
        status, _h, _b = self.post("/needs-you/questions", {k: v for k, v in fields.items() if k != "csrf"})
        self.assertEqual(status, 303)
        return self.app._flash

    def status_of(self, jid):
        return self.store.get_job(jid)["app_status"]


class Grouping(QuestionQueueBase):
    def test_the_same_question_in_other_words_is_one_entry_listing_every_job(self):
        a = self.park(1, "Acme Corp", [NIGHT])
        b = self.park(2, "Globex", [NIGHT_2, TRAVEL])
        c = self.park(3, "Initech", [NIGHT], ext=False)
        groups = self.groups()
        self.assertEqual([sorted(g.job_ids) for g in groups], [sorted([a, b, c]), [b]], "most jobs unblocked first")
        self.assertEqual(groups[0].kind, "select")
        self.assertFalse(groups[0].sensitive)

    def test_the_page_shows_the_section_with_counts_companies_and_remember_on(self):
        self.park(1, "Acme Corp", [NIGHT])
        self.park(2, "Globex", [NIGHT_2])
        body = self.get("/needs-you")[2]
        self.assertIn("Questions blocking 2 jobs", body)
        self.assertRegex(body, r"Blocks <strong>2 jobs</strong>: Acme Corp, Globex")
        fields = form_fields(body, "/needs-you/questions")
        key = self.group_of(NIGHT[0]).key
        self.assertEqual(fields["g"], [key])
        self.assertEqual(fields["rem_" + key], ["1"], "remember is on by default for a plain question")

    def test_the_section_is_clean_styled_and_escapes_what_a_page_sent(self):
        self.park(1, HOSTILE, [(HOSTILE + " night shifts?", "select", [HOSTILE, "No"]), NIGHT])
        body = self.get("/needs-you")[2]
        assert_clean_page(body)
        assert_classes_styled(self, body)
        self.assertNotIn(HOSTILE, body)

    def test_sensitive_questions_show_with_remember_on_and_consents_without_it(self):
        self.park(1, "Acme Corp", [SPONSOR, CONSENT])
        sponsor, consent = self.group_of(SPONSOR[0]), self.group_of(CONSENT[0])
        self.assertTrue(sponsor.sensitive and not sponsor.consent)
        self.assertTrue(consent.consent)
        body = self.get("/needs-you")[2]
        fields = form_fields(body, "/needs-you/questions")
        self.assertEqual(fields["rem_" + sponsor.key], ["1"])              # the owner's own answer, saved for this wording
        self.assertIn('id="asked-rem-%s"' % sponsor.key, body)
        self.assertNotIn('id="asked-rem-%s"' % consent.key, body)

    def test_a_question_naming_the_employer_stays_on_its_job(self):
        jid = self.park(3, "Initech", [WHY_US])
        self.park(4, "Globex", [("Why are you interested in this role?", "textarea", [])])
        self.assertEqual(self.groups(), [])
        self.assertIn('action="/needs-you/%d"' % jid, self.get("/needs-you")[2])

    def test_questions_the_bank_answers_now_are_not_listed(self):
        self.park(1, "Acme Corp", [NIGHT])
        self.apply.answers["rules"] = [{"match": re.escape("are you willing to work night shifts?"), "answer": "Yes", "kind": "select"}]
        self.assertEqual(self.groups(), [])
        self.assertNotIn("Questions blocking", self.get("/needs-you")[2])

    def test_jobs_waiting_on_a_captcha_are_not_asked(self):
        jid = self.park(1, "Acme Corp", [NIGHT])
        self.store.set_application(jid, "NEEDS_HUMAN", "browser extension: a CAPTCHA is showing")
        self.assertEqual(self.groups(), [])


class Answering(QuestionQueueBase):
    def test_one_remembered_answer_saves_a_rule_and_sends_every_job_out_again(self):
        a = self.park(1, "Acme Corp", [NIGHT])
        b = self.park(2, "Globex", [NIGHT_2])
        c = self.park(3, "Initech", [NIGHT], ext=False)
        key = self.group_of(NIGHT[0]).key
        msg, kind = self.answer({"a_" + key: ["Yes"]})
        self.assertEqual(self.apply.rules_added[0], (re.escape("are you willing to work night shifts?"), "Yes", "select"))
        self.assertEqual(sorted(j for j, _kw in self.sent), sorted([a, b, c]))
        self.assertTrue(all(kw == {"auto_submit": True, "origin": "auto", "priority": True} for _j, kw in self.sent), self.sent)
        self.assertEqual(kind, "ok", msg)
        self.assertIn("3 job(s) are applying again", msg)
        self.assertNotIn("Questions blocking", self.get("/needs-you")[2])

    def test_a_job_still_missing_another_answer_stays_with_what_is_left(self):
        a = self.park(1, "Acme Corp", [NIGHT])
        b = self.park(2, "Globex", [NIGHT, TRAVEL])
        msg, _k = self.answer({"a_" + self.group_of(NIGHT[0]).key: ["No"]})
        self.assertEqual([j for j, _kw in self.sent], [a])
        self.assertEqual(self.status_of(b), "NEEDS_HUMAN")
        self.assertIn("1 job(s) still miss an answer", msg)
        self.assertEqual([g.labels for g in self.groups()], [[TRAVEL[0]]])

    def test_skip_this_job_leaves_that_job_waiting(self):
        a = self.park(1, "Acme Corp", [NIGHT])
        b = self.park(2, "Globex", [NIGHT])
        key = self.group_of(NIGHT[0]).key
        self.answer({"a_" + key: ["Yes"], "skip_" + key: [str(b)]})
        self.assertEqual([j for j, _kw in self.sent], [a])
        self.assertEqual(self.status_of(b), "NEEDS_HUMAN")

    def own(self, jid):
        return self.apply.load_answers().get("job_answers", {}).get(str(jid), [])

    def test_an_answer_not_remembered_is_kept_for_those_jobs_only(self):
        jid = self.park(1, "Acme Corp", [SPONSOR], ext=False)
        key = self.group_of(SPONSOR[0]).key
        self.answer({"a_" + key: ["No"], "rem_" + key: []})
        self.assertEqual(self.apply.rules_added, [])
        self.assertEqual(self.sent, [(jid, {"auto_submit": True, "origin": "auto", "priority": True})])
        self.assertEqual(self.own(jid),
                         [{"match": re.escape(SPONSOR[0].lower()), "answer": "No", "kind": "select", "exact": True}])

    def test_a_consent_is_never_remembered_even_when_asked_to(self):
        jid = self.park(1, "Acme Corp", [CONSENT], ext=False)
        key = self.group_of(CONSENT[0]).key
        self.answer({"a_" + key: ["yes"], "rem_" + key: ["1"]})
        self.assertEqual(self.apply.rules_added, [])
        self.assertIs(self.own(jid)[0]["answer"], True)

    def test_an_answer_that_is_not_one_of_the_choices_is_refused(self):
        jid = self.park(1, "Acme Corp", [NIGHT])
        msg, kind = self.answer({"a_" + self.group_of(NIGHT[0]).key: ["Maybe"]})
        self.assertEqual((self.apply.rules_added, self.sent), ([], []))
        self.assertEqual(self.status_of(jid), "NEEDS_HUMAN")
        self.assertEqual(kind, "warn")
        self.assertIn("Not one of the choices", msg)

    def test_a_rule_that_cannot_be_saved_is_named_and_the_jobs_still_get_the_answer(self):
        jid = self.park(1, "Acme Corp", [NIGHT], ext=False)
        with mock.patch.object(self.apply, "add_rule", side_effect=OSError("disk full")):
            msg, kind = self.answer({"a_" + self.group_of(NIGHT[0]).key: ["Yes"]})
        self.assertEqual(kind, "warn")
        self.assertIn("Could not remember for later jobs, so kept for the jobs listed only: " + NIGHT[0], msg)
        self.assertEqual(self.sent[0][0], jid)
        self.assertEqual(self.own(jid)[0]["answer"], "Yes")

    def test_a_job_marked_not_interested_meanwhile_is_not_sent(self):
        jid = self.park(1, "Acme Corp", [NIGHT])
        body = self.get("/needs-you")[2]
        self.store.reject_job(jid, "other")
        fields = form_fields(body, "/needs-you/questions")
        key = fields["g"][0]
        self.post("/needs-you/questions", {"g": key, "a_" + key: "Yes", "rem_" + key: "1"})
        self.assertEqual(self.sent, [])

    def test_auto_mode_sends_an_answered_job_even_when_the_queue_is_full(self):
        jid = self.park(1, "Acme Corp", [NIGHT], ext=False)
        with mock.patch.object(engine, "_room", return_value=0):
            msg, _k = self.answer({"a_" + self.group_of(NIGHT[0]).key: ["Yes"]})
        self.assertEqual([j for j, _kw in self.sent], [jid])
        self.assertTrue(self.sent[0][1]["priority"])
        self.assertNotIn("wait for room", msg)

    def test_with_no_room_the_job_waits_and_the_next_pass_sends_it(self):
        p = engine.load_profile()
        engine.set_auto_mode(p, "review")
        engine.save_profile(p)
        jid = self.park(1, "Acme Corp", [NIGHT], ext=False)
        with mock.patch.object(engine, "_room", return_value=0):
            msg, _k = self.answer({"a_" + self.group_of(NIGHT[0]).key: ["Yes"]})
        self.assertEqual(self.sent, [])
        self.assertEqual((self.status_of(jid), self.store.get_job(jid)["app_note"]), ("NEEDS_HUMAN", engine.ANSWERED_NOTE))
        self.assertIn("waits for room", msg)
        self.assertNotIn("Questions blocking", self.get("/needs-you")[2])
        with mock.patch.object(engine, "setup_checklist", return_value=[]):
            engine.kick_auto_apply(self.store, wait=None)
        self.assertEqual([j for j, _kw in self.sent], [jid])

    def test_a_job_auto_mode_would_not_pick_runs_unattended_as_the_one_you_answered(self):
        self.strong_only()
        jid = self.park(1, "Acme Corp", [NIGHT], ext=False, title="Platform Engineer")
        self.assertNotEqual(self.store.get_job(jid)["tier"], "strong")
        msg, _k = self.answer({"a_" + self.group_of(NIGHT[0]).key: ["Yes"]})
        self.assertEqual(self.sent, [(jid, {"auto_submit": True, "extra_rules": [], "origin": "answered", "priority": True})])
        self.assertNotIn("on their own", msg)

    def test_without_a_browser_a_job_auto_mode_would_not_pick_goes_out_like_the_per_job_form(self):
        self.strong_only()
        jid = self.park(1, "Acme Corp", [NIGHT], ext=False, title="Platform Engineer")
        with mock.patch.object(engine, "browser_missing", return_value=True):
            msg, _k = self.answer({"a_" + self.group_of(NIGHT[0]).key: ["Yes"]})
        self.assertEqual(self.sent, [(jid, {"auto_submit": False, "extra_rules": [], "origin": "ui"})])
        self.assertNotIn("on their own", msg)

    def test_the_same_opening_on_two_boards_waiting_for_room_goes_out_once(self):
        self.store.set_setting("company_cooldown_days", 0)
        a = self.add_job(1, "Backend Engineer", company="Acme Corp", token="acme")
        b = self.add_job(2, "Backend Engineer", company="Acme Corp", token="acmecareers")
        for jid in (a, b):
            self.store.set_application(jid, "NEEDS_HUMAN", engine.ANSWERED_NOTE)
        with mock.patch.object(engine, "setup_checklist", return_value=[]):
            engine.kick_auto_apply(self.store, wait=None)
        self.assertEqual(len(self.sent), 1, self.sent)
        self.assertEqual(sorted([self.status_of(a), self.status_of(b)]), ["NEEDS_HUMAN", "QUEUED"])

    def test_the_same_opening_on_two_boards_answered_together_goes_out_once(self):
        self.store.set_setting("company_cooldown_days", 0)
        a = self.park(1, "Acme Corp", [NIGHT], ext=False)
        b = self.add_job(2, "Backend Engineer", company="Acme Corp", token="acmecareers")
        rows = [dict(record.missing_row(NIGHT[0], "unknown question"), kind="select", options=YN)]
        self.store.add_application_event(b, "server", "opened", "", {})
        self.store.add_application_event(b, "server", "answer_summary", "0 of 1", {"rows": rows})
        self.store.set_application(b, "NEEDS_HUMAN", "missing: %s [unknown question]" % NIGHT[0])
        msg, _k = self.answer({"a_" + self.group_of(NIGHT[0]).key: ["Yes"]})
        self.assertEqual(len(self.sent), 1, self.sent)
        self.assertIn("1 job(s) stay in Needs you", msg)

    def test_a_job_auto_mode_would_not_pick_goes_back_to_a_paired_extension_as_your_own_without_a_browser(self):
        self.strong_only()
        pair_store(self.store, seen_ago=5)
        jid = self.park(1, "Acme Corp", [NIGHT], title="Platform Engineer")
        with mock.patch.object(engine, "browser_missing", return_value=True):
            self.answer({"a_" + self.group_of(NIGHT[0]).key: ["Yes"]})
        self.assertEqual(queue.list(self.store), [jid])
        self.assertEqual(self.status_of(jid), "NEEDS_HUMAN", "not QUEUED: the extension's plan must not re-check it as auto mode's")
        self.assertEqual(self.sent, [])

    def test_with_no_room_and_no_browser_a_job_auto_mode_would_not_pick_stays_in_needs_you_without_a_false_promise(self):
        self.strong_only()
        jid = self.park(1, "Acme Corp", [NIGHT], ext=False, title="Platform Engineer")
        with mock.patch.object(engine, "_room", return_value=0), mock.patch.object(engine, "browser_missing", return_value=True):
            msg, kind = self.answer({"a_" + self.group_of(NIGHT[0]).key: ["Yes"]})
        self.assertEqual(self.sent, [])
        self.assertEqual(self.status_of(jid), "NEEDS_HUMAN")
        self.assertNotEqual(self.store.get_job(jid)["app_note"], engine.ANSWERED_NOTE)
        self.assertNotIn("on their own", msg)
        self.assertIn("stay in Needs you", msg)
        self.assertEqual(kind, "warn")

    def test_with_no_room_and_nothing_to_run_it_a_strong_job_is_not_promised_either(self):
        jid = self.park(1, "Acme Corp", [NIGHT], ext=False)
        with mock.patch.object(engine, "_room", return_value=0), mock.patch.object(engine, "browser_missing", return_value=True):
            msg, _k = self.answer({"a_" + self.group_of(NIGHT[0]).key: ["Yes"]})
        self.assertNotEqual(self.store.get_job(jid)["app_note"], engine.ANSWERED_NOTE)
        self.assertNotIn("on their own", msg)

    def test_a_paired_extension_gets_the_jobs_back_with_remembered_answers(self):
        pair_store(self.store, seen_ago=5)
        jid = self.park(1, "Acme Corp", [NIGHT])
        with mock.patch.object(engine, "pool_can_apply", return_value=False):      # a site only the extension fills
            self.answer({"a_" + self.group_of(NIGHT[0]).key: ["Yes"]})
        self.assertEqual(queue.list(self.store), [jid])
        self.assertEqual(self.status_of(jid), "QUEUED")
        self.assertEqual(self.sent, [])

    def test_an_answer_kept_for_the_job_is_a_saved_answer_so_the_extension_takes_the_job_back(self):
        pair_store(self.store, seen_ago=5)
        jid = self.park(1, "Acme Corp", [SPONSOR])
        with mock.patch.object(engine, "browser_missing", return_value=True):
            msg, kind = self.answer({"a_" + self.group_of(SPONSOR[0]).key: ["No"]})
        self.assertEqual((queue.list(self.store), self.status_of(jid)), ([jid], "QUEUED"))
        self.assertEqual(self.sent, [])
        self.assertEqual(kind, "ok", msg)

    def test_an_answer_that_could_not_be_kept_cannot_go_to_the_extension_so_without_a_browser_the_job_stays(self):
        pair_store(self.store, seen_ago=5)
        jid = self.park(1, "Acme Corp", [SPONSOR])
        key = self.group_of(SPONSOR[0]).key
        with mock.patch.object(engine, "browser_missing", return_value=True), \
                mock.patch("jobwatch.apply.answers.keep_job_rules", side_effect=OSError("disk full")):
            msg, kind = self.answer({"a_" + key: ["No"], "rem_" + key: []})
        self.assertEqual((queue.list(self.store), self.status_of(jid)), ([], "NEEDS_HUMAN"))
        self.assertIn("an answer kept for this job alone cannot go to the browser extension", msg)
        self.assertIn("Could not save the answers for 1 job(s)", msg)
        self.assertEqual(kind, "warn")

    def test_an_answer_that_could_not_be_kept_goes_to_jobwatchs_own_browser_unattended_when_the_extension_would_take_it(self):
        pair_store(self.store, seen_ago=5)
        jid = self.park(1, "Acme Corp", [SPONSOR])
        key = self.group_of(SPONSOR[0]).key
        with mock.patch("jobwatch.apply.answers.keep_job_rules", side_effect=OSError("disk full")):
            msg, _k = self.answer({"a_" + key: ["No"], "rem_" + key: []})
        self.assertEqual(queue.list(self.store), [])
        self.assertEqual([(j, kw["auto_submit"], kw["origin"], kw["priority"], bool(kw["extra_rules"])) for j, kw in self.sent],
                         [(jid, True, "auto", True, True)])
        self.assertIn("1 job(s) are applying again", msg)

    def test_applying_off_keeps_the_jobs(self):
        p = engine.load_profile()
        engine.set_auto_mode(p, "off")
        engine.save_profile(p)
        jid = self.park(1, "Acme Corp", [NIGHT])
        self.answer({"a_" + self.group_of(NIGHT[0]).key: ["Yes"]})
        self.assertEqual((self.sent, self.status_of(jid)), ([], "NEEDS_HUMAN"))
        self.assertEqual(len(self.apply.rules_added), 1)


class SkippingAJob(QuestionQueueBase):
    """"Skip this job" on a grouped question means the answer is not for that job: it is not remembered for later jobs (that
    rule would answer the skipped job too), the other jobs get it for their next run only, and the skipped job stays."""

    def night_rule(self):
        return {"match": re.escape(NIGHT[0].lower()), "answer": "Yes", "kind": "select", "exact": True}

    def test_a_skipped_job_stays_in_needs_you_and_the_answer_is_not_remembered(self):
        a = self.park(1, "Acme Corp", [NIGHT])
        b = self.park(2, "Globex", [NIGHT, TRAVEL])
        night, travel = self.group_of(NIGHT[0]).key, self.group_of(TRAVEL[0]).key
        msg, kind = self.answer({"a_" + night: ["Yes"], "skip_" + night: [str(b)], "a_" + travel: ["No"], "rem_" + travel: ["1"]})
        self.assertEqual([r[0] for r in self.apply.rules_added], [re.escape(TRAVEL[0].lower())], "no rule for the skipped group")
        self.assertEqual(self.sent, [(a, {"auto_submit": True, "origin": "auto", "priority": True})])
        self.assertEqual(self.apply.answers["job_answers"], {str(a): [self.night_rule()]}, "kept for the job not skipped only")
        self.assertEqual(self.status_of(b), "NEEDS_HUMAN")
        self.assertEqual([(g.labels, g.job_ids) for g in self.groups()], [([NIGHT[0]], [b])])
        self.assertIn("Not remembered for later jobs because you skipped a job for it: " + NIGHT[0], msg)
        self.assertIn("You skipped 1 job, so it stays in Needs you: Globex (Backend Engineer). The answers on this form that "
                      "were not remembered were not applied to it either: answer it on its own form.", msg)
        self.assertEqual(kind, "warn")

    def test_skipping_the_other_job_sends_the_one_that_is_fully_answered(self):
        a = self.park(1, "Acme Corp", [NIGHT])
        b = self.park(2, "Globex", [NIGHT, TRAVEL])
        night, travel = self.group_of(NIGHT[0]).key, self.group_of(TRAVEL[0]).key
        msg, _k = self.answer({"a_" + night: ["Yes"], "skip_" + night: [str(a)], "a_" + travel: ["No"], "rem_" + travel: ["1"]})
        self.assertEqual([r[0] for r in self.apply.rules_added], [re.escape(TRAVEL[0].lower())])
        self.assertEqual(self.sent, [(b, {"auto_submit": True, "origin": "auto", "priority": True})])
        self.assertEqual(self.apply.answers["job_answers"], {str(b): [self.night_rule()]})
        self.assertEqual(self.status_of(a), "NEEDS_HUMAN")
        self.assertEqual([(g.labels, g.job_ids) for g in self.groups()], [([NIGHT[0]], [a])])
        self.assertIn("because you skipped a job", msg)

    def test_a_job_skipped_for_one_question_gets_none_of_the_answers_not_remembered_and_the_flash_says_so(self):
        a = self.park(1, "Acme Corp", [NIGHT, TRAVEL])
        b = self.park(2, "Globex", [NIGHT, TRAVEL], title="Platform Engineer")
        night, travel = self.group_of(NIGHT[0]).key, self.group_of(TRAVEL[0]).key
        msg, _k = self.answer({"a_" + night: ["Yes"], "skip_" + night: [str(b)], "a_" + travel: ["No"], "rem_" + travel: []})
        self.assertEqual(self.apply.rules_added, [])
        self.assertEqual([j for j, _kw in self.sent], [a])
        self.assertEqual(self.status_of(b), "NEEDS_HUMAN")
        self.assertEqual(sorted((tuple(g.labels), tuple(g.job_ids)) for g in self.groups()),
                         sorted([((NIGHT[0],), (b,)), ((TRAVEL[0],), (b,))]), "its travel answer was not applied either")
        self.assertIn("You skipped 1 job, so it stays in Needs you: Globex (Platform Engineer).", msg)
        self.assertIn("were not applied to it either", msg)

    def test_a_group_without_a_skip_is_remembered_as_before(self):
        a = self.park(1, "Acme Corp", [NIGHT])
        b = self.park(2, "Globex", [NIGHT, TRAVEL])
        night, travel = self.group_of(NIGHT[0]).key, self.group_of(TRAVEL[0]).key
        msg, kind = self.answer({"a_" + night: ["Yes"], "a_" + travel: ["No"], "rem_" + travel: ["1"]})
        self.assertEqual(sorted(r[0] for r in self.apply.rules_added),
                         sorted([re.escape(NIGHT[0].lower()), re.escape(TRAVEL[0].lower())]))
        self.assertEqual(sorted(j for j, _kw in self.sent), sorted([a, b]))
        self.assertNotIn("skipped", msg)
        self.assertEqual(kind, "ok", msg)

    def test_a_rule_saved_by_another_group_in_the_same_answer_never_sends_a_skipped_job(self):
        a = self.park(1, "Acme Corp", [NIGHT])
        b = self.park(2, "Globex", [NIGHT, TRAVEL])
        night, travel = self.group_of(NIGHT[0]).key, self.group_of(TRAVEL[0]).key
        real = self.apply.add_rule

        def also_night(match, answer, kind_hint=None, options=None, exact=False):
            real(match, answer, kind_hint, options, exact)
            self.apply.answers["rules"].append({"match": re.escape(NIGHT[0].lower()), "answer": "Yes", "exact": True})
        with mock.patch.object(self.apply, "add_rule", side_effect=also_night):
            self.answer({"a_" + night: ["Yes"], "skip_" + night: [str(b)], "a_" + travel: ["No"], "rem_" + travel: ["1"]})
        self.assertNotIn(b, [j for j, _kw in self.sent])
        self.assertEqual(self.status_of(b), "NEEDS_HUMAN")
        self.assertIn(a, [j for j, _kw in self.sent])


class StoredQuestions(QuestionQueueBase):
    def test_a_server_note_names_questions_the_rows_did_not(self):
        jid = self.park(1, "Acme Corp", [NIGHT], ext=False)
        self.store.set_application(jid, "NEEDS_HUMAN", "missing: %s; Preferred pronouns [unknown question]" % NIGHT[0][:30])
        got = asked_mod.asked(self.store, self.store.get_job(jid))
        self.assertEqual([q["label"] for q in got], [NIGHT[0], "Preferred pronouns"])

    def test_the_status_line_says_how_many_jobs_wait_for_answers(self):
        self.park(1, "Acme Corp", [NIGHT])
        self.park(2, "Globex", [NIGHT_2, TRAVEL])
        with mock.patch.object(engine, "setup_checklist", return_value=[]):
            b = engine.queue_blockers(self.store)
        self.assertEqual(b["code"], "questions")
        self.assertEqual(b["text"], "2 job(s) in Needs you wait for your answer to 2 question(s): answer each once there and "
                                    "jobwatch applies to all of them.")

    def test_applications_and_needs_you_show_the_same_line(self):
        self.park(1, "Acme Corp", [NIGHT])
        want = "1 job(s) in Needs you wait for your answer to 1 question(s)"
        with mock.patch.object(engine, "setup_checklist", return_value=[]):
            self.assertRegex(self.get("/applications")[2], r'id="apps-status">' + re.escape(want))
            self.assertIn(want, self.get("/needs-you")[2])
            with mock.patch.object(engine, "browser_missing", return_value=True):
                apps = self.get("/applications")[2]
        self.assertIn("No browser is available to fill forms: pair the browser extension", apps)

    def test_a_server_run_that_stops_before_the_browser_keeps_each_question_kind_and_choices(self):
        from types import SimpleNamespace
        from jobwatch import applyqueue
        q = SimpleNamespace(label=NIGHT[0], kind="select", options=YN)
        rows = applyqueue._planned_rows(SimpleNamespace(fills=[], missing=[q], why={NIGHT[0]: "unknown question"}))
        self.assertEqual((rows[0]["source"], rows[0]["kind"], rows[0]["options"]), ("needs you", "select", YN))
