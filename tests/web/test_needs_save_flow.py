"""Needs you, end to end with the real answers bank and resolver and a fake form runner that submits once every answer is
known (Auto mode): one answer saved on the grouped form goes to the saved answers, the jobs it completes apply again at once
and the question never shows again, for those jobs or for a job parked later; sensitive questions are remembered by default
(for their exact wording), consents never; a long wording the log kept cut is one question; why a job stays is said per reason;
a job parked for questions is parked quietly (no attempt, no alert, no browser); Greenhouse goes to the owner's paired browser."""
from __future__ import annotations

import os
import re
from unittest import mock

from jobwatch import engine, notify
from jobwatch.apply import answers as answers_mod
from jobwatch.apply import resolver, runner
from jobwatch.apply.forms import Question
from jobwatch.models import Profile

from tests.web.helpers import WebBase
from tests.web.pages.test_needs import form_fields

YN = ["Yes", "No"]
US = Question("Are you legally authorized to work in the United States?", True, "select", "q_us", YN)
NOTICE = Question("Notice period", True, "text", "q_notice")
WHY = Question("Why do you want to work here?", True, "textarea", "q_why")
CONSENT = Question("I certify that the information I have provided is true and complete", True, "checkbox", "q_cert")
LONG = Question("Do you now or will you in the future require sponsorship for an employment visa (for example H-1B, TN or any "
                "other status) in order to work for this company in the country where this position is located, now or at any "
                "point during your employment?", True, "select", "q_long", YN)
BASE = [Question("First Name", True, "text", "first_name"), Question("Last Name", True, "text", "last_name"),
        Question("Email", True, "text", "email")]


class Api:
    """engine.apply_api: the real answers bank, resolver and preflight; run_apply submits when the plan misses nothing."""

    def __init__(self):
        self.qs, self.runs = {}, []
        for name in ("load_answers", "save_answers", "add_rule", "add_pending", "resolve_pending", "default_answers"):
            setattr(self, name, getattr(answers_mod, name))
        self.preflight = runner.preflight

    def build_plan(self, job, answers, questions=None):
        return resolver.build_plan(job, answers, questions=list(questions if questions is not None else
                                                                 BASE + self.qs.get(int(job["id"]), [])))

    def run_apply(self, job, answers, *, auto_submit, on_event=lambda lvl, msg: None, headless=False, unattended=False,
                  should_stop=None, on_record=None, pre_submit=None, attended=False, code_wait=False, strict_captcha=False):
        plan = self.build_plan(job, answers)
        self.runs.append(int(job["id"]))
        if plan.missing:
            return "NEEDS_HUMAN", "missing: %s [unknown question]" % "; ".join(q.label[:50] for q in plan.missing)
        if not auto_submit:
            return "FILLED", "filled, not submitted"
        if on_record:
            on_record("submitting", {"url": "https://job-boards.greenhouse.io/x"})
        return "SUBMITTED", "auto-submitted"


class SaveFlowBase(WebBase):
    def setUp(self):
        super().setUp()
        self.api = Api()
        engine.apply_api = lambda: self.api
        for target, name, value in ((engine.APPLY, "sleep", lambda s: None),):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)
        engine.save_profile(Profile(current_title="Engineer", auto_apply=True, auto_submit=True, max_apply_per_day=50))
        resume = os.path.join(self.tmp, "resume.pdf")
        with open(resume, "wb") as fh:
            fh.write(b"%PDF-1.4 fake")
        a = answers_mod.default_answers()
        a.update(first_name="Test", last_name="User", email="test@example.com", phone="+1 555 0100", resume_path=resume,
                 city="Bengaluru", country="India", yoe=4, consent=False)
        answers_mod.save_answers(a)

    def park(self, i, company, qs):
        jid = self.add_job(i, "Backend Engineer", token="t%d" % i, company=company)
        self.api.qs[jid] = qs
        self.assertTrue(engine.APPLY.submit(self.store, jid, auto_submit=True, origin="auto"))
        self.assertTrue(engine.APPLY.wait_idle(10))
        return jid

    def status(self, jid):
        return self.store.get_job(jid)["app_status"]

    def groups(self, body=None):
        body = body if body is not None else self.get("/needs-you")[2]
        return dict((label, key) for key, label in
                    re.findall(r'id="asked-q-(\w+)".*?<label[^>]*>(?:<span>)?(.*?)(?:</span>)?</label>', body, re.S))

    def answer(self, words, value, remember=None):
        """Type `value` into the one grouped question whose wording holds `words` and press its Save answers button."""
        body = self.get("/needs-you")[2]
        key = next(k for label, k in self.groups(body).items() if words in label)
        data = {k: v for k, v in form_fields(body, "/needs-you/questions").items() if k != "csrf"}
        data["a_" + key] = [value]
        if remember is False:
            data.pop("rem_" + key, None)
        s, _h, _b = self.post("/needs-you/questions", data)
        self.assertEqual(s, 303)
        self.assertTrue(engine.APPLY.wait_idle(10))
        return key, data

    def rules(self):
        return [(r.get("match"), r.get("answer")) for r in answers_mod.load_answers().get("rules") or []]


class OneAnswerTest(SaveFlowBase):
    def test_one_answer_is_saved_the_jobs_it_completes_go_out_and_it_never_shows_again(self):
        a, b = self.park(1, "Acme Corp", [US, NOTICE]), self.park(2, "Globex", [US])
        c, d = self.park(3, "Initech", [NOTICE]), self.park(4, "Umbrella", [NOTICE, WHY])
        self.assertEqual({self.status(j) for j in (a, b, c, d)}, {"NEEDS_HUMAN"})
        self.assertIn("Notice period", self.groups())
        self.answer("Notice period", "30 days")
        self.assertIn((re.escape("notice period"), "30 days"), self.rules())                 # in the saved answers
        self.assertEqual([self.status(j) for j in (a, b, c, d)], ["NEEDS_HUMAN", "NEEDS_HUMAN", "SUBMITTED", "NEEDS_HUMAN"])
        self.assertIn("1 job(s) are applying again", self.app._flash[0])
        self.assertNotIn("Notice period", self.groups())                                     # gone from Needs you
        self.assertIn("Notice period", self.get("/profile")[2])                              # Profile, Remembered answers
        e = self.park(5, "Hooli", [NOTICE])                                                  # a job parked later
        self.assertEqual(self.status(e), "SUBMITTED")

    def test_a_sensitive_answer_is_remembered_by_default_for_its_wording(self):
        a, b = self.park(1, "Acme Corp", [US]), self.park(2, "Globex", [US])
        body = self.get("/needs-you")[2]
        key = self.groups(body)[US.label]
        self.assertRegex(body, r'name="rem_%s" value="1" checked' % key)
        self.answer("authorized", "Yes")
        self.assertIn((answers_mod.label_regex(US.label), "Yes"), self.rules())
        self.assertEqual([self.status(a), self.status(b)], ["SUBMITTED", "SUBMITTED"])
        self.assertEqual(self.status(self.park(3, "Initech", [US])), "SUBMITTED")           # never asked again

    def test_unticked_it_is_kept_for_the_jobs_listed_only(self):
        a = self.park(1, "Acme Corp", [US])
        self.answer("authorized", "Yes", remember=False)
        self.assertEqual((self.status(a), self.rules()), ("SUBMITTED", []))
        self.assertEqual(self.status(self.park(2, "Globex", [US])), "NEEDS_HUMAN")

    def test_a_consent_is_never_remembered_on_the_job_s_own_form(self):
        jid = self.park(1, "Acme Corp", [CONSENT, NOTICE])
        body = self.get("/needs-you")[2]
        fields = form_fields(body, "/needs-you/%d" % jid)
        i = next(n for n in range(int(fields["n"][0])) if fields["label_%d" % n][0] == CONSENT.label)
        self.assertNotIn("remember_%d" % i, fields)
        data = {k: v for k, v in fields.items() if k != "csrf"}
        data.update({"q_%d" % i: ["yes"], "remember_%d" % i: ["1"], "save_only": ["1"]})
        self.post("/needs-you/%d" % jid, data)
        self.assertFalse(any("certify" in str(m) for m, _a in self.rules()))


class LongWordingTest(SaveFlowBase):
    def cut_only(self, i, company):
        """A job parked before whole wordings were kept: its log holds the question cut at 160 characters."""
        jid = self.park(i, company, [LONG])
        self.store.add_application_event(jid, "server", "answer_summary", "1 question needs you",
                                         {"rows": [{"label": LONG.label[:160], "source": "needs you", "basis": "unknown"}]})
        return jid

    def test_a_long_question_is_one_question_and_one_answer_sends_every_job(self):
        a, b = self.park(1, "Acme Corp", [LONG]), self.cut_only(2, "Globex")
        long_groups = [label for label in self.groups() if label.startswith("Do you now")]
        self.assertEqual(len(long_groups), 1)
        self.answer("Do you now", "No")
        self.assertEqual([self.status(a), self.status(b)], ["SUBMITTED", "SUBMITTED"])
        self.assertEqual([label for label in self.groups() if label.startswith("Do you now")], [])

    def test_a_rule_saved_for_a_cut_wording_answers_the_whole_question_and_back(self):
        cut = {"rules": [{"match": answers_mod.label_regex(LONG.label[:160]), "answer": "No", "exact": True}]}
        whole = {"rules": [{"match": answers_mod.label_regex(LONG.label), "answer": "No", "exact": True}]}
        self.assertEqual(resolver.resolve(LONG, cut).option, "No")
        self.assertEqual(resolver.resolve(Question(LONG.label[:160], True, "select", "q", YN), whole).option, "No")
        other = Question(LONG.label[:120] + " something else entirely?", True, "select", "q", YN)
        self.assertIsNone(resolver.resolve(other, cut))


class KeptReasonsTest(SaveFlowBase):
    def test_the_flash_says_why_each_job_stayed(self):
        a, b = self.park(1, "Acme Corp", [NOTICE]), self.park(2, "Globex", [NOTICE])
        self.store.set_application(b, "UNCONFIRMED", "Submit was clicked but jobwatch stopped before the result was seen: "
                                                     "check the employer's confirmation email before applying again")
        self.store.set_application(b, "NEEDS_HUMAN", "missing: Notice period [unknown question]")
        self.answer("Notice period", "30 days")
        self.assertEqual([self.status(a), self.status(b)], ["SUBMITTED", "NEEDS_HUMAN"])
        self.assertIn("1 job(s) stay in Needs you: 1 because Submit was already clicked once", self.app._flash[0])


class QuietParkTest(SaveFlowBase):
    def test_a_job_parked_for_a_question_that_holds_many_jobs_is_no_attempt_and_no_alert(self):
        for i in range(1, 4):
            self.park(i, "Firm %d" % i, [NOTICE])
        attempts = len(self.store.attempts_since("2000-01-01"))
        notify.clear_feed()
        jid = self.park(9, "Firm 9", [NOTICE])
        self.assertEqual(self.status(jid), "NEEDS_HUMAN")
        self.assertEqual(len(self.store.attempts_since("2000-01-01")), attempts)
        self.assertFalse([x for x in notify.alerts_since(0) if "Needs you" in str(x.get("title"))])
        jid2 = self.park(10, "Firm 10", [US])                        # a question no other job has: quiet as well (MVP flow)
        self.assertEqual(len(self.store.attempts_since("2000-01-01")), attempts)
        self.assertFalse([x for x in notify.alerts_since(0) if "Needs you" in str(x.get("title"))])
        self.assertEqual(self.status(jid2), "NEEDS_HUMAN")
        self.assertEqual(self.api.runs, [])                          # an incomplete form never opens a browser


class GreenhouseRoutingTest(SaveFlowBase):
    def test_greenhouse_goes_to_the_paired_browser_in_auto_mode_other_sites_stay_on_jobwatch_s(self):
        from jobwatch.ext import health
        gh, other = self.add_job(1, "Backend Engineer"), self.add_job(2, "Backend Engineer", source="ashby", token="b")
        self.store.set_setting(health.SEEN_KEY, engine.clock())
        with mock.patch.object(health, "paired", lambda store: True):
            self.assertEqual(engine.ext_route(self.store, self.store.get_job(gh)), "ext")
            self.assertEqual(engine.ext_route(self.store, self.store.get_job(other)), "")
            self.store.set_setting(health.SEEN_KEY, engine.clock() - 10 * health.SILENT_S)       # not heard lately
            self.assertEqual(engine.ext_route(self.store, self.store.get_job(gh)), "")
