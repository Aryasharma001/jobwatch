"""Answers saved for one job (answers.json "job_answers"): an answer not remembered, a consent or a "leave blank" given on Needs
you is kept for that job until it is done, used only for it (every run, the extension's plan, the question groups,
unpark_answered) and never for another job; saving any subset of questions sends at once every job it completes. Fictional
companies; the apply queue's submit is a fake, nothing is submitted anywhere."""
from __future__ import annotations

import json
import re
from unittest import mock

from jobwatch import engine, paths
from jobwatch.apply import answers as answers_mod
from jobwatch.apply import resolver
from jobwatch.ext import queue
from jobwatch.ext import questions as asked_mod

from tests.apply._common import HomeTestCase
from tests.ext.base import ExtBase
from tests.ext.test_record import field
from tests.web.helpers import Q
from tests.web.test_answered_unattended import AnsweredBase
from tests.web.pages.test_needs import form_fields
from tests.web.test_question_queue import NIGHT, NIGHT_2, SPONSOR, TRAVEL, YN, QuestionQueueBase

SPONSOR_RULE = {"match": re.escape(SPONSOR[0].lower()), "answer": "No", "kind": "select", "exact": True}


def _questions_form(body: str) -> str:
    start = body.index('action="/needs-you/questions"')
    return body[start:body.index("</form>", start)]


class Base(QuestionQueueBase):
    def own(self, jid):
        return self.apply.load_answers().get("job_answers", {}).get(str(jid), [])

    def card(self, jid, answers, save_only=True):
        """POST /needs-you/<jid> with [(label, kind, answer or "__skip__", remember)]."""
        data = {"n": str(len(answers))}
        for i, (label, kind, answer, remember) in enumerate(answers):
            data.update({"label_%d" % i: label, "kind_%d" % i: kind})
            if answer == answers_mod.SKIP:
                data["skip_%d" % i] = "1"
            elif answer is not None:
                data["q_%d" % i] = answer
            if remember:
                data["remember_%d" % i] = "1"
        if save_only:
            data["save_only"] = "1"
        status, headers, _b = self.post("/needs-you/%d" % jid, data)
        self.assertEqual(status, 303)
        return self.app._flash

    def sent_ids(self):
        return [j for j, _kw in self.sent]


class GroupedForm(Base):
    def test_a_sensitive_answer_is_kept_and_the_job_goes_out_when_its_last_question_is_answered_later(self):
        jid = self.park(1, "Acme Corp", [SPONSOR, TRAVEL], ext=False)
        key = self.group_of(SPONSOR[0]).key
        msg, _k = self.answer({"a_" + key: ["No"], "rem_" + key: []})         # remember unticked: for this job only
        self.assertEqual((self.sent, self.status_of(jid)), ([], "NEEDS_HUMAN"))
        self.assertEqual(self.own(jid), [SPONSOR_RULE])
        self.assertEqual(self.apply.rules_added, [], "not remembered for later jobs")
        self.assertIn("1 job(s) still miss an answer and stay in Needs you; what you answered for them is kept.", msg)
        self.assertEqual([g.labels for g in self.groups()], [[TRAVEL[0]]], "the answered question is not asked again")
        msg, _k = self.answer({"a_" + self.group_of(TRAVEL[0]).key: ["Yes"]})
        self.assertEqual(self.sent_ids(), [jid])
        self.assertIn("1 job(s) are applying again", msg)

    def test_a_jobs_own_answer_never_answers_another_job_with_the_same_question(self):
        a = self.park(1, "Acme Corp", [SPONSOR], ext=False)
        b = self.park(2, "Globex", [SPONSOR], ext=False)
        key = self.group_of(SPONSOR[0]).key
        self.answer({"a_" + key: ["No"], "skip_" + key: [str(b)]})
        self.assertEqual(self.sent_ids(), [a])
        self.assertEqual(self.own(b), [])
        self.assertEqual([(g.labels, g.job_ids) for g in self.groups()], [([SPONSOR[0]], [b])])
        rules = answers_mod.answers_for_job(self.apply.load_answers(), self.store.get_job(b))["rules"]
        self.assertNotIn(SPONSOR_RULE, rules)
        self.assertTrue(asked_mod.open_questions(self.store, self.store.get_job(b), self.apply.load_answers()))

    def test_saving_one_question_sends_every_job_it_completes_and_the_others_keep_it(self):
        a = self.park(1, "Acme Corp", [SPONSOR], ext=False)
        b = self.park(2, "Globex", [SPONSOR, TRAVEL], ext=False)
        c = self.park(3, "Initech", [TRAVEL], ext=False)
        key = self.group_of(SPONSOR[0]).key
        msg, kind = self.answer({"a_" + key: ["No"], "rem_" + key: []})       # remember unticked: for these jobs only
        self.assertEqual(self.sent_ids(), [a])
        self.assertEqual((self.status_of(b), self.status_of(c)), ("NEEDS_HUMAN", "NEEDS_HUMAN"))
        self.assertEqual(self.own(b), [SPONSOR_RULE])
        self.assertEqual(msg, "Saved 1 answer(s). 1 job(s) are applying again. 1 job(s) still miss an answer and stay in Needs "
                              "you; what you answered for them is kept.")
        self.assertEqual(kind, "ok")
        self.assertEqual([sorted(g.job_ids) for g in self.groups()], [sorted([b, c])])

    def test_every_question_has_a_save_button_and_the_questions_come_twenty_to_a_page_with_the_totals(self):
        ids = [self.park(i, "Firm %d" % i, [("Preferred team number %d?" % i, "select", YN)], ext=False) for i in range(1, 26)]
        self.park(26, "Firm 26", [NIGHT], ext=False)
        self.park(27, "Firm 27", [NIGHT_2], ext=False)
        body = self.get("/needs-you")[2]
        form = _questions_form(body)
        self.assertEqual(form.count('class="need__q"'), 20)
        self.assertEqual(len(re.findall(r'<button[^>]*type="submit"', form)), 21, "one per question and the one at the end")
        self.assertIn("Questions blocking 27 jobs", body)
        self.assertIn(">26 questions<", body)
        self.assertLess(form.index(NIGHT[0]), form.index("Preferred team number"), "the question blocking most jobs first")
        self.assertIn('href="/needs-you?qpage=2#needs-asked"', body)
        page2 = self.get("/needs-you?qpage=2")[2]
        self.assertEqual(_questions_form(page2).count('class="need__q"'), 6)
        self.assertIn("Questions blocking 27 jobs", page2)
        self.assertIn(">26 questions<", page2)
        self.assertIn("page 2 of 2", page2)
        self.assertEqual(form_fields(page2, "/needs-you/questions")["next"], ["/needs-you?qpage=2"])
        self.assertEqual(len(ids), 25)

    def test_a_link_with_ask_opens_the_page_that_holds_that_question(self):
        for i in range(1, 26):
            self.park(i, "Firm %d" % i, [("Preferred team number %d?" % i, "select", YN)], ext=False)
        last = self.groups()[-1]
        body = self.get("/needs-you?ask=" + last.key)[2]
        self.assertIn('id="asked-q-%s"' % last.key, body)
        self.assertIn("page 2 of 2", body)
        self.assertNotIn('id="asked-q-%s"' % last.key, self.get("/needs-you")[2])
        self.assertIn('id="asked-q-%s"' % self.groups()[0].key, self.get("/needs-you?ask=unknown")[2])

    def test_after_saving_the_same_questions_page_comes_back_with_the_message_at_the_top_of_the_section(self):
        for i in range(1, 22):
            self.park(i, "Firm %d" % i, [("Preferred team number %d?" % i, "select", YN)], ext=False)
        fields = form_fields(self.get("/needs-you?qpage=2")[2], "/needs-you/questions")
        key = fields["g"][0]
        fields["a_" + key] = ["Yes"]
        status, headers, _b = self.post("/needs-you/questions", {k: v for k, v in fields.items() if k != "csrf"})
        self.assertEqual((status, headers["Location"]), (303, "/needs-you?qpage=2#needs-asked"))
        body = self.get(headers["Location"].split("#")[0])[2]
        section = body.index('id="needs-asked"')
        self.assertGreater(body.index('class="flash flash--ok"'), section)
        self.assertEqual(body.count('class="flash '), 1, "shown once, in the section")
        self.assertIn("1 job(s) are applying again", body[section:])
        self.assertNotIn('aria-label="Question pages"', body, "20 questions left: one page, shown at its first")
        self.assertEqual(_questions_form(body).count('class="need__q"'), 20)

    def test_a_job_skipped_for_one_question_keeps_none_of_this_forms_answers(self):
        a = self.park(1, "Acme Corp", [SPONSOR, TRAVEL], ext=False)
        b = self.park(2, "Globex", [SPONSOR, TRAVEL], ext=False)
        sponsor, travel = self.group_of(SPONSOR[0]).key, self.group_of(TRAVEL[0]).key
        self.answer({"a_" + sponsor: ["No"], "rem_" + sponsor: [], "a_" + travel: ["Yes"], "skip_" + travel: [str(b)]})
        travel_rule = dict(SPONSOR_RULE, match=re.escape(TRAVEL[0].lower()), answer="Yes")
        self.assertEqual(sorted(r["match"] for r in self.own(a)), sorted([SPONSOR_RULE["match"], travel_rule["match"]]))
        self.assertEqual(self.own(b), [])
        self.assertEqual(self.sent_ids(), [a])


class PerJobForm(Base):
    def test_the_card_has_a_save_button_next_to_save_and_apply(self):
        jid = self.park(1, "Acme Corp", [NIGHT, TRAVEL], ext=False)
        self.apply.missing = [Q(NIGHT[0], "select", YN)]
        body = self.get("/needs-you")[2]
        start = body.index('action="/needs-you/%d"' % jid)
        card = body[start:body.index("</form>", start)]
        self.assertIn("Save answers and apply now", card)
        self.assertRegex(card, r'<button[^>]*type="submit"[^>]*name="save_only"[^>]*value="1"')

    def test_save_answers_keeps_the_job_and_saves_and_its_last_answer_sends_it_in_auto_mode(self):
        jid = self.park(1, "Acme Corp", [NIGHT, TRAVEL], ext=False)
        msg, kind = self.card(jid, [(NIGHT[0], "select", "Yes", False), (TRAVEL[0], "select", None, False)])
        self.assertEqual((self.sent, self.status_of(jid)), ([], "NEEDS_HUMAN"))
        self.assertEqual([r["answer"] for r in self.own(jid)], ["Yes"])
        self.assertIn("stays in Needs you until its other 1 question(s) are answered", msg)
        self.assertEqual(kind, "ok")
        msg, _k = self.card(jid, [(TRAVEL[0], "select", "No", False)])
        self.assertEqual(self.sent_ids(), [jid])
        self.assertIn("so it is applying now", msg)
        self.assertEqual([r["answer"] for r in self.own(jid)], ["Yes", "No"])

    def test_save_answers_in_review_mode_opens_nothing(self):
        p = engine.load_profile()
        engine.set_auto_mode(p, "review")
        engine.save_profile(p)
        jid = self.park(1, "Acme Corp", [NIGHT], ext=False)
        msg, _k = self.card(jid, [(NIGHT[0], "select", "Yes", True)])
        self.assertEqual((self.sent, self.status_of(jid)), ([], "NEEDS_HUMAN"))
        self.assertIn("press Apply now", msg)
        self.assertEqual(len(self.apply.rules_added), 1, "a remembered answer is a rule for every job as before")
        self.assertEqual(self.own(jid), [])

    def test_save_and_apply_now_also_keeps_the_answers_not_remembered_for_the_job(self):
        jid = self.park(1, "Acme Corp", [SPONSOR], ext=False)
        self.card(jid, [(SPONSOR[0], "select", "No", False)], save_only=False)
        self.assertEqual(self.sent, [(jid, {"auto_submit": True, "origin": "auto", "priority": True})])
        self.assertEqual(self.own(jid), [SPONSOR_RULE])

    def test_leave_blank_is_kept_for_the_job(self):
        jid = self.park(1, "Acme Corp", [TRAVEL], ext=False)
        self.card(jid, [(TRAVEL[0], "select", answers_mod.SKIP, False)])
        self.assertEqual([r["answer"] for r in self.own(jid)], [answers_mod.SKIP])
        self.assertEqual(self.sent_ids(), [jid])

    def test_unpark_sends_a_job_a_later_remembered_answer_completes_once(self):
        a = self.park(1, "Acme Corp", [SPONSOR, NIGHT], ext=False)
        b = self.park(2, "Globex", [NIGHT], ext=False)
        self.answer({"a_" + self.group_of(SPONSOR[0]).key: ["No"]})
        self.assertEqual(self.sent, [])
        self.card(b, [(NIGHT[0], "select", "Yes", True)])
        self.assertEqual(sorted(self.sent_ids()), sorted([a, b]), "a was answered by b's remembered answer plus its own")
        self.store.set_application(a, "NEEDS_HUMAN", "missing: %s; %s [unknown question]" % (SPONSOR[0], NIGHT[0]))
        engine.unpark_answered(self.store)
        self.assertEqual(sorted(self.sent_ids()), sorted([a, b]), "not sent round and round")


class OwnAnswersReachEveryRun(Base):
    def test_answers_for_job_puts_the_jobs_own_rules_first_and_leaves_the_others_out(self):
        a, b = self.park(1, "Acme Corp", [SPONSOR], ext=False), self.park(2, "Globex", [SPONSOR], ext=False)
        self.apply.answers["rules"] = [{"match": "notice period", "answer": "30 days"}]
        answers_mod.keep_job_rules({a: [SPONSOR_RULE]}, None, self.apply.load_answers, self.apply.save_answers)
        mine = answers_mod.answers_for_job(self.apply.load_answers(), self.store.get_job(a))
        theirs = answers_mod.answers_for_job(self.apply.load_answers(), self.store.get_job(b))
        self.assertEqual(mine["rules"], [SPONSOR_RULE, {"match": "notice period", "answer": "30 days"}])
        self.assertEqual(theirs["rules"], [{"match": "notice period", "answer": "30 days"}])
        self.assertNotIn(answers_mod.JOB_ANSWERS, mine)
        self.assertEqual(asked_mod.open_questions(self.store, self.store.get_job(a), self.apply.load_answers()), [])

    def test_saving_one_jobs_answers_resolves_only_that_jobs_questions_again(self):
        a = self.park(1, "Acme Corp", [NIGHT], ext=False)
        self.park(2, "Globex", [TRAVEL], ext=False)
        asked_mod._SEEN.clear()
        self.groups()
        with mock.patch.object(resolver, "resolve", wraps=resolver.resolve) as calls:
            self.groups()
        self.assertEqual(calls.call_count, 0)
        answers_mod.keep_job_rules({a: [dict(SPONSOR_RULE)]}, None, self.apply.load_answers, self.apply.save_answers)
        with mock.patch.object(resolver, "resolve", wraps=resolver.resolve) as calls:
            self.groups()
        self.assertEqual([c.args[0].label for c in calls.call_args_list], [NIGHT[0]])

    def test_dismissing_a_job_drops_its_answers(self):
        a = self.park(1, "Acme Corp", [SPONSOR, TRAVEL], ext=False)
        b = self.park(2, "Globex", [SPONSOR, TRAVEL], ext=False)
        key = self.group_of(SPONSOR[0]).key
        self.answer({"a_" + key: ["No"], "rem_" + key: []})                    # remember unticked: for these jobs only
        self.assertEqual((self.own(a), self.own(b)), ([SPONSOR_RULE], [SPONSOR_RULE]))
        status, _h, _b = self.post("/job/%d/not-interested" % a, {"next": "/needs-you"})
        self.assertEqual(status, 303)
        job = self.store.get_job(a)
        self.assertNotIn(SPONSOR_RULE, answers_mod.answers_for_job(self.apply.load_answers(), job)["rules"])
        self.card(b, [(TRAVEL[0], "select", "Yes", False)])
        self.assertNotIn(str(a), self.apply.load_answers()["job_answers"], "gone from answers.json at the next save")
        self.assertEqual(self.sent_ids(), [b])

    def test_the_profile_page_does_not_list_answers_kept_for_one_job(self):
        jid = self.park(1, "Acme Corp", [SPONSOR], ext=False)
        self.apply.answers["rules"] = [{"match": re.escape("notice period"), "answer": "30 days", "exact": True}]
        answers_mod.keep_job_rules({jid: [{"match": re.escape("zeta unique wording"), "answer": "Kept for one job",
                                           "kind": "text", "exact": True}]}, None, self.apply.load_answers,
                                   self.apply.save_answers)
        body = self.get("/profile")[2]
        self.assertIn("Remembered answers (1)", body)
        self.assertNotIn("zeta unique wording", body.lower())
        self.assertNotIn("Kept for one job", body)


class TheRunGetsTheJobsOwnAnswers(AnsweredBase):
    def test_an_answer_not_remembered_reaches_the_unattended_run_as_a_saved_answer(self):
        jid = self.strong(1, "Acme Corp")
        self.park_by_run(jid)
        with mock.patch.object(engine.APPLY, "submit", wraps=engine.APPLY.submit) as submit:
            self.answer_one(jid)
        self.assertFalse(submit.call_args.kwargs.get("extra_rules"), "no one-run rules: the run reads the job's own answers")
        self.assert_ran_unattended(jid)
        self.assertEqual([r["answer"] for r in self.apply.answers["job_answers"][str(jid)]], ["Yes"])


class ExtensionPlan(ExtBase):
    def test_the_extension_plan_fills_the_jobs_own_answer_for_that_job_only(self):
        self.pair()
        self.set_mode("auto")
        a = self.add_job(1, "Backend Engineer", source="workday")
        b = self.add_job(2, "Platform Engineer", source="workday", company="Globex", token="globex")
        for jid in (a, b):
            queue.add(self.store, jid)
        self.apply.answers["job_answers"] = {str(a): [{"match": re.escape(NIGHT[0].lower()), "answer": "No", "kind": "select",
                                                        "exact": True}]}
        fields = [field("sp", NIGHT[0], "radio", options=[{"value": "y", "text": "Yes"}, {"value": "n", "text": "No"}])]

        def plan(jid):
            s, _h, body = self.ext("POST", "/api/ext/plan", {"job_id": jid, "url": "https://example.com/firm/apply",
                                                              "captcha": False, "code_gate": False, "fields": fields})
            self.assertEqual(s, 200, body)
            return body
        mine, theirs = plan(a), plan(b)
        self.assertEqual({f["ref"]: f["value"] for f in mine["fills"]}.get("sp"), "No")
        self.assertEqual([m["label"] for m in mine["missing"]], [])
        self.assertEqual([m["label"] for m in theirs["missing"]], [NIGHT[0]])


class Storage(HomeTestCase):
    def rule(self, label, answer="x"):
        return {"match": answers_mod.label_regex(label), "answer": answer, "kind": "text", "exact": True}

    def test_an_old_answers_file_without_the_key_loads_and_gains_it_on_the_first_save(self):
        paths.answers_path().write_text(json.dumps({"first_name": "Test", "rules": [{"match": "x", "answer": "y"}]}))
        a = answers_mod.load_answers()
        self.assertEqual(answers_mod.job_rules(a, {"id": 1}), [])
        self.assertEqual(answers_mod.answers_for_job(a, {"id": 1})["rules"], [{"match": "x", "answer": "y"}])
        answers_mod.keep_job_rules({1: [self.rule("Notice period")]})
        saved = json.loads(paths.answers_path().read_text())
        self.assertEqual((saved["first_name"], saved["rules"]), ("Test", [{"match": "x", "answer": "y"}]))
        self.assertEqual(saved["job_answers"], {"1": [self.rule("Notice period")]})

    def test_a_broken_value_is_no_answer_and_is_replaced(self):
        paths.answers_path().write_text(json.dumps({"job_answers": ["not", "a", "map"]}))
        self.assertEqual(answers_mod.job_rules(answers_mod.load_answers(), {"id": 1}), [])
        answers_mod.keep_job_rules({1: [self.rule("Notice period")]})
        self.assertEqual(list(answers_mod.load_answers()["job_answers"]), ["1"])

    def test_a_new_answer_replaces_the_old_one_for_the_same_wording(self):
        answers_mod.keep_job_rules({1: [self.rule("Notice period", "30 days")]})
        answers_mod.keep_job_rules({1: [self.rule("Notice period", "60 days"), self.rule("City")]})
        self.assertEqual([r["answer"] for r in answers_mod.load_answers()["job_answers"]["1"]], ["60 days", "x"])

    def test_the_bound_holds(self):
        with mock.patch.object(answers_mod, "MAX_JOB_RULES", 3), mock.patch.object(answers_mod, "MAX_JOB_ANSWER_JOBS", 2):
            answers_mod.keep_job_rules({1: [self.rule("Question %d" % i) for i in range(5)]})
            answers_mod.keep_job_rules({2: [self.rule("Other")]})
            answers_mod.keep_job_rules({3: [self.rule("Third")]})
        bank = answers_mod.load_answers()["job_answers"]
        self.assertEqual(list(bank), ["2", "3"], "the job saved longest ago goes first")
        answers_mod.keep_job_rules({4: [self.rule("Fourth")]}, keep=[3])
        self.assertEqual(list(answers_mod.load_answers()["job_answers"]), ["3", "4"], "jobs that are done are dropped")
        with mock.patch.object(answers_mod, "MAX_JOB_RULES", 3):
            answers_mod.keep_job_rules({5: [self.rule("Question %d" % i) for i in range(5)]})
        self.assertEqual(len(answers_mod.load_answers()["job_answers"]["5"]), 3)

    def test_jobs_that_are_done_are_not_kept(self):
        rows = [{"job_id": 1, "chip": "NEEDS_HUMAN", "state": "seen"}, {"job_id": 2, "chip": "QUEUED", "state": "seen"},
                {"job_id": 3, "chip": "SUBMITTED", "state": "seen"}, {"job_id": 4, "chip": "ERROR", "state": "seen"},
                {"job_id": 5, "chip": "SKIPPED", "state": "seen"}, {"job_id": 6, "chip": "NEEDS_HUMAN", "state": "dismissed"},
                {"job_id": 7, "chip": "STALLED", "state": "seen"}, {"job_id": 8, "chip": "NOT_INTERESTED", "state": "seen"}]
        self.assertEqual(asked_mod.kept_job_ids(mock.Mock(rows=rows)), {1, 2, 4, 7})


if __name__ == "__main__":
    import unittest
    unittest.main()
