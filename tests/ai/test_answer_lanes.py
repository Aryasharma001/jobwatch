"""Plan time in every lane (ai.answer.plan_again): the required questions of a form that jobwatch may answer are answered from
the owner's data or by their AI model in that same run, so the job is submitted instead of waiting in Needs you: the generic
applier (the signed-in site lane reaches it through siteflows), LinkedIn Easy Apply (the LinkedIn lane), the extension's
plan; the apply queue's own step is in test_answer.PlanTime. A sensitive question still parks the job and is never sent;
with no key ready the job parks as before. The model is a fake; nothing is sent anywhere and no real site is opened.
Fictional companies and the test identity only."""
from __future__ import annotations

import os
from types import SimpleNamespace
from unittest import mock

from jobwatch import engine
from jobwatch.ai import answer
from jobwatch.apply import generic, resolver, siteflows
from jobwatch.apply import linkedin as li
from jobwatch.apply.forms import Question
from jobwatch.db import Store
from jobwatch.ext import plan as ext_plan

from tests.ai.test_answer import MOTIVE, MOTIVE_QUOTE, MOTIVE_TEXT, RESUME, SPONSOR, YN, AiBase, FakeModel
from tests.apply import linkedin_fakes as F
from tests.apply.fakes import HTML_DIR
from tests.apply.test_generic_scan import JOB, FakeCase
from tests.apply.test_siteflows import IC_JOB, IC_SITE, Flows
from tests.ext.fields import fields_from_html
from tests.web.test_linkedin_lane import LINK, LaneBase

FORM = "generic_custom_question.html"


def use_model(case, available=True):
    case.model = FakeModel({MOTIVE[0]: (MOTIVE_TEXT, MOTIVE_QUOTE)}, available=available)
    p = mock.patch.object(answer, "_client", lambda: case.model)
    p.start()
    case.addCleanup(p.stop)
    answer._MEMO.clear()
    answer._TICK.update(thread=None, last=0.0, waiting=frozenset(), not_before=0.0)


class GenericLane(FakeCase):
    def setUp(self):
        super().setUp()
        resume = self.home / "resume.txt"
        resume.write_text(RESUME, encoding="utf-8")
        self.bank = self.answers(resume_path=str(resume))
        engine.apply_api().save_answers(self.bank)
        self.store = Store()
        self.addCleanup(self.store.close)
        use_model(self)

    def run_form(self, store):
        self.fake(FORM)
        return generic.apply_page(self.page, JOB, dict(self.bank), auto_submit=True, practice=False, on_event=self.on_event,
                                  on_record=self.on_record, should_stop=None, store=store)

    def test_the_models_answer_is_filled_and_the_form_sent_in_the_same_run(self):
        self.assertEqual(self.run_form(self.store), ("SUBMITTED", generic.SENT_NOTE))
        self.assertEqual(self.page.by_id("motive").value, MOTIVE_TEXT)
        self.assertEqual((self.model.asked(), self.page.submits), ([MOTIVE[0]], 1))
        self.assertNotIn("Test User", self.model.requests[0]["user"])

    def test_without_a_store_or_a_ready_key_the_job_parks_as_before(self):
        status, note = self.run_form(None)
        self.assertEqual(status, "NEEDS_HUMAN")
        self.assertTrue(note.startswith("missing: What motivates you in your work?"), note)
        self.model._available = False
        self.assertEqual(self.run_form(self.store)[0], "NEEDS_HUMAN")
        self.assertEqual((self.model.requests, self.page.submits), ([], 0))


class SiteLane(Flows):
    def test_the_site_flow_hands_its_store_to_the_generic_applier(self):
        seen = []
        real = generic.apply_page

        def spy(*a, **kw):
            seen.append(kw.get("store"))
            return real(*a, **kw)
        store = SimpleNamespace(get_setting=lambda key, default=None: default, set_setting=lambda *a, **k: None)
        self.open("siteflows_icims_tenant_synthetic.html", IC_JOB, {IC_JOB + "?mode=apply": "generic_one_page.html"})
        with mock.patch.object(siteflows.generic, "apply_page", spy):
            status, _note, *_ = siteflows.run(self.page, dict(JOB, url=self.page.url, apply_url=""), self.answers(),
                                              site=IC_SITE, auto_submit=True, on_event=self.on_event,
                                              on_record=self.on_record, store=store)
        self.assertEqual((status, seen), ("SUBMITTED", [store]))


class LinkedInLane(LaneBase):
    STEP = {"questions": [{"id": "motive", "label": MOTIVE[0], "kind": "textarea"}], "button": "review"}

    def setUp(self):
        super().setUp()
        resume = os.path.join(self.tmp, "resume.txt")
        with open(resume, "w", encoding="utf-8") as f:
            f.write(RESUME)
        self.apply.answers["resume_path"] = resume
        use_model(self)
        self.on()
        self.use_site(lambda: F.FakeLinkedIn(steps=[F.CONTACT, self.STEP, F.REVIEW]))

    def test_easy_apply_gets_the_models_answer_and_submits(self):
        self.assertTrue(engine._accepts(li.run, "store"))
        jid = self.add()["jobs"][0]["id"]
        self.wait()
        self.assertEqual(self.app(jid), ("SUBMITTED", li.SENT_NOTE))
        self.assertEqual(dict(self.sites_run[0].filled)["motive"], MOTIVE_TEXT)
        self.assertEqual(self.model.asked(), [MOTIVE[0]])

    def test_with_no_key_ready_the_job_parks(self):
        self.model._available = False
        jid = self.add(LINK)["jobs"][0]["id"]
        self.wait()
        status, note = self.app(jid)
        self.assertEqual(status, "NEEDS_HUMAN")
        self.assertIn(MOTIVE[0], note)
        self.assertEqual(self.model.requests, [])


class ExtensionPlan(AiBase):
    def body(self):
        return {"url": "https://careers.acme.example/jobs/1/apply",
                "fields": fields_from_html((HTML_DIR / FORM).read_text(encoding="utf-8"))}

    def job(self):
        jid = self.add_job(1, "Software Engineer", company="Acme Corp")
        return dict(self.store.get_job(jid), url="https://careers.acme.example/jobs/1",
                    apply_url="https://careers.acme.example/jobs/1/apply")

    def test_the_plan_carries_the_models_answer(self):
        self.model.replies = {MOTIVE[0]: (MOTIVE_TEXT, MOTIVE_QUOTE)}
        job, body = self.job(), self.body()
        before = ext_plan.build(job, body, self.apply.load_answers(), "auto")
        self.assertIn(MOTIVE[0], [m.get("label") for m in before["missing"]])
        got = ext_plan.build(job, body, self.apply.load_answers(), "auto", store=self.store)
        self.assertIn(MOTIVE_TEXT, [f["value"] for f in got["fills"]])
        self.assertNotIn(MOTIVE[0], [m.get("label") for m in got["missing"]])
        again = ext_plan.build(job, body, self.apply.load_answers(), "auto", store=self.store)
        self.assertIn(MOTIVE_TEXT, [f["value"] for f in again["fills"]])
        self.assertEqual(len(self.model.requests), 1, "the next plan: from the saved answer, no request")

    def test_the_extension_waits_at_most_its_own_deadline(self):
        with mock.patch.object(answer, "answer_missing", return_value=[]) as ask:
            ext_plan.build(self.job(), self.body(), self.apply.load_answers(), "auto", store=self.store)
        self.assertEqual(ask.call_args[0][3], ext_plan.AI_DEADLINE_S)
        self.assertLess(ext_plan.AI_DEADLINE_S, 10, "the extension gives up on a plan after 10 s")


class PlanAgain(AiBase):
    def test_a_sensitive_question_is_never_sent_and_nothing_changes(self):
        jid = self.add_job(1, "Backend Engineer", company="Acme Corp")
        job = self.store.get_job(jid)
        qs = [Question(label=SPONSOR[0], required=True, kind="select", options=YN, name="visa")]
        plan = resolver.build_plan(job, self.apply.load_answers(), questions=qs)
        rebuilt = []
        got = answer.plan_again(self.store, job, plan, self.apply.load_answers(), lambda more: rebuilt.append(more))
        self.assertEqual((got[0], rebuilt, self.model.requests), (plan, [], []))
        self.assertEqual(answer.plan_again(None, job, plan, {}, lambda more: 1/0), (plan, {}))


if __name__ == "__main__":
    import unittest
    unittest.main()
