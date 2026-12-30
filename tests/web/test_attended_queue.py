"""The assist lane hands a run the person started on one job (origin applyqueue.PERSON, auto_submit False) to the runner as
attended, so a form with questions jobwatch cannot answer still opens in the visible window, and goes back to Needs you with its
note OPENED_NOTE when it ends with nothing seen. Every other run (Review mode's own, a grouped save's, any "ui" or
auto-submitting one) still stops at those questions without opening anything. Needs you's cap leaves out the jobs the AI model
is still answering."""
from __future__ import annotations

from types import SimpleNamespace
from unittest import mock

from jobwatch import engine, notify
from jobwatch.applyqueue import OPENED_NOTE, PERSON
from jobwatch.models import Profile
from tests.web.helpers import Base, Q

WHY = Q("Why do you want to work with us?", "textarea")
BEFORE = "missing: Why do you want to work with us? [essay / free text (never invented)]"


class AttendedQueueTest(Base):
    def setUp(self):
        super().setUp()
        self.calls = []

        def run_apply(job, answers, *, auto_submit, on_event=lambda lvl, msg: None, headless=False, attended=False, **kw):
            self.calls.append({"job_id": job["id"], "auto_submit": auto_submit, "headless": headless, "attended": attended})
            return self.result
        self.result = ("FILLED", "filled, not submitted")
        self.apply.run_apply = run_apply
        self.apply.missing = [WHY]

    def test_a_run_you_start_opens_with_the_question_left_for_you(self):
        jid = self.add_job(1, "Backend Engineer")
        self.store.set_application(jid, "NEEDS_HUMAN", BEFORE)
        self.assertTrue(engine.APPLY.submit(self.store, jid, auto_submit=False, origin=PERSON))
        engine.APPLY.wait_idle(10)
        self.assertEqual(self.calls, [{"job_id": jid, "auto_submit": False, "headless": False, "attended": True}])
        job = self.store.get_job(jid)          # closed or timed out with the question left and nothing seen: the person decides
        self.assertEqual((job["app_status"], job["app_note"]), ("NEEDS_HUMAN", OPENED_NOTE))
        self.assertFalse([a for a in notify.alerts_since(0) if "Ready to submit" in str(a.get("title"))])

    def test_a_field_left_for_you_and_nothing_seen_gets_the_same_note(self):
        self.apply.missing = []
        self.result = ("NEEDS_HUMAN", "unfilled: Location (field not found); screenshot: x.png")
        jid = self.add_job(1, "Backend Engineer")
        engine.APPLY.submit(self.store, jid, auto_submit=False, origin=PERSON)
        engine.APPLY.wait_idle(10)
        self.assertEqual(self.store.get_job(jid)["app_note"], OPENED_NOTE)

    def test_a_complete_form_left_unsent_is_filled_as_before(self):
        self.apply.missing = []
        jid = self.add_job(1, "Backend Engineer")
        engine.APPLY.submit(self.store, jid, auto_submit=False, origin=PERSON)
        engine.APPLY.wait_idle(10)
        self.assertEqual((self.calls[0]["attended"], self.store.get_job(jid)["app_status"]), (False, "FILLED"))

    def test_a_grouped_save_opens_no_window_for_a_job_still_missing_an_answer(self):
        engine.save_profile(Profile(current_title="Engineer", auto_apply=True, auto_submit=False))     # Review mode
        done, left = self.add_job(1, "Backend Engineer"), self.add_job(2, "Backend Engineer", token="globex", company="Globex")
        for jid in (done, left):
            self.store.set_application(jid, "NEEDS_HUMAN", BEFORE)
        self.apply.build_plan = lambda job, answers, **kw: SimpleNamespace(
            fills=[], missing=[WHY] if job["id"] == left else [], questions=[WHY] if job["id"] == left else [])
        with mock.patch.object(engine.APPLY, "sleep", lambda seconds: None):      # no pause between Review mode's runs
            engine.requeue_answered(self.store, [(done, []), (left, [])])
            self.assertTrue(engine.APPLY.wait_idle(10))
        self.assertEqual([c["job_id"] for c in self.calls], [done])          # only the complete one reached a window
        self.assertFalse(any(c["attended"] for c in self.calls))
        self.assertEqual(self.store.get_job(left)["app_status"], "NEEDS_HUMAN")
        self.assertTrue(engine.APPLY.submit(self.store, left, auto_submit=False, origin="ui"))       # any other "ui" run
        engine.APPLY.wait_idle(10)
        self.assertEqual([c["job_id"] for c in self.calls], [done])

    def test_automatic_and_auto_submitting_runs_still_stop_at_the_question(self):
        for i, (auto_submit, origin) in enumerate(((False, "auto"), (True, PERSON), (False, "ui")), 1):
            with self.subTest(auto_submit=auto_submit, origin=origin):
                jid = self.add_job(i, "Backend Engineer")
                self.assertTrue(engine.APPLY.submit(self.store, jid, auto_submit=auto_submit, origin=origin))
                engine.APPLY.wait_idle(10)
                self.assertEqual(self.calls, [])
                job = self.store.get_job(jid)
                self.assertEqual(job["app_status"], "NEEDS_HUMAN")
                self.assertTrue(job["app_note"].startswith("missing: Why do you want to work with us?"), job["app_note"])


class NeedsCapTest(Base):
    def test_jobs_the_ai_model_answers_do_not_fill_needs_you(self):
        from jobwatch.ai import answer
        engine.save_profile(Profile(current_title="Engineer", auto_apply=True, auto_submit=False))
        ids = [self.add_job(i, "Backend Engineer", token="t%d" % i) for i in (1, 2)]
        for jid in ids:                 # a question of the inbox (a question only its own job has would be Manual)
            self.store.set_application(jid, "NEEDS_HUMAN", "missing: Notice period [question]")
        with mock.patch.object(engine, "NEEDS_QUEUE_CAP", 2), mock.patch.object(engine, "setup_checklist", lambda: []):
            with mock.patch.object(answer, "pending_ids", lambda store: set()):
                self.assertEqual(engine._needs_count(self.store), 2)
                self.assertEqual(engine.queue_blockers(self.store)["code"], "needs_full")
            with mock.patch.object(answer, "pending_ids", lambda store: {ids[0]}):
                self.assertEqual(engine._needs_count(self.store), 1)
                self.assertNotEqual((engine.queue_blockers(self.store) or {}).get("code"), "needs_full")
