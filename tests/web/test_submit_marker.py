"""The row written right before the Submit click (applyqueue on_record "submitting"): a crash after the click never re-queues or
retries the job. Fake runner only: no browser, nothing is submitted anywhere. Fictional companies only."""
from __future__ import annotations

import threading
from datetime import datetime, timedelta

from jobwatch import applyqueue, engine

from tests.web.test_applyqueue import QueueBase, wait_for


class ClickRunner:
    """Stand-in for runner.run_apply that reports the Submit click, then waits on a gate and returns (or raises) its result."""

    def __init__(self, result=("SUBMITTED", "auto-submitted"), raises=None):
        self.result, self.raises = result, raises
        self.clicked, self.gate = threading.Event(), threading.Event()

    def __call__(self, job, answers, *, auto_submit, on_event=lambda l, m: None, headless=False, unattended=False,
                 strict_captcha=False, should_stop=None, on_record=None):
        on_record("submitting", {"url": "https://boards.example.com/acme/jobs/1"})
        self.clicked.set()
        self.gate.wait(10)
        if self.raises:
            raise self.raises
        return self.result


class SubmitMarker(QueueBase):
    def setUp(self):
        super().setUp()
        self.jid = self.strong(1, "Acme Corp")

    def go(self, runner, finish=True):
        self.addCleanup(runner.gate.set)
        self.apply.run_apply = runner
        self.assertTrue(self.auto(self.jid))
        self.assertTrue(runner.clicked.wait(5))
        if finish:
            runner.gate.set()
            self.assertTrue(engine.APPLY.wait_idle(10))

    def latest(self):
        return self.store.application_history(self.jid, 1)[0]

    def retryable(self):
        later = (datetime.now() + timedelta(days=1)).isoformat(timespec="seconds")
        return [r["id"] for r in self.store.apply_candidates(["greenhouse"], retry_before=later, max_attempts=99)]

    def test_the_row_says_unconfirmed_before_the_result_and_recovery_leaves_it(self):
        runner = ClickRunner()
        self.go(runner, finish=False)
        row = self.latest()
        self.assertEqual((row["status"], row["note"]), ("UNCONFIRMED", applyqueue.SUBMIT_CLICKED_NOTE))
        self.assertEqual(self.store.reset_stale_queued(set(), 0), [])
        self.assertEqual(engine.recover_interrupted(self.store, 0), [])
        self.assertNotIn(self.jid, self.retryable())
        self.assertEqual(self.store.applications_today(), 1)
        runner.gate.set()
        self.assertTrue(engine.APPLY.wait_idle(10))

    def test_a_normal_submit_still_ends_submitted_and_counts_once(self):
        self.go(ClickRunner())
        self.assertEqual(self.latest()["status"], "SUBMITTED")
        self.assertEqual([r["status"] for r in self.store.application_history(self.jid)],
                         ["SUBMITTED", "UNCONFIRMED", "QUEUED"])
        self.assertEqual(self.store.applications_today(), 1)

    def test_the_final_result_overwrites_the_mark(self):
        self.go(ClickRunner(("NEEDS_HUMAN", "submit not confirmed: the form shows an error after Submit (required)")))
        self.assertEqual(self.latest()["status"], "NEEDS_HUMAN")

    def test_a_submit_click_that_raised_puts_the_job_back_in_needs_you(self):
        from jobwatch.apply import runner as real_runner
        self.go(ClickRunner(("NEEDS_HUMAN", real_runner.SUBMIT_NOT_CLICKED_NOTE)))
        row = self.latest()
        self.assertEqual((row["status"], row["note"]), ("NEEDS_HUMAN", real_runner.SUBMIT_NOT_CLICKED_NOTE))
        self.assertIn(self.jid, [a["job_id"] for a in self.store.list_applications("NEEDS_HUMAN")])
        self.assertEqual([r["status"] for r in self.store.application_history(self.jid)][:2], ["NEEDS_HUMAN", "UNCONFIRMED"])

    def test_an_error_after_the_click_is_never_retried(self):
        self.go(ClickRunner(("ERROR", "TargetClosedError: page closed")))
        self.assertEqual(self.latest()["status"], "UNCONFIRMED")
        self.assertNotIn(self.jid, self.retryable())

    def test_an_exception_after_the_click_is_never_retried(self):
        self.go(ClickRunner(raises=RuntimeError("browser died")))
        self.assertEqual(self.latest()["status"], "UNCONFIRMED")
        self.assertNotIn(self.jid, self.retryable())

    def test_the_watchdog_never_turns_a_clicked_job_into_an_error(self):
        saved = engine.APPLY.job_timeout_s
        engine.APPLY.job_timeout_s = 0.3
        self.addCleanup(setattr, engine.APPLY, "job_timeout_s", saved)
        runner = ClickRunner(("UNCONFIRMED", "submitted, then stopped by the apply watchdog before a confirmation page showed"))
        self.go(runner, finish=False)
        self.assertTrue(wait_for(lambda: engine.APPLY.status()["running"] == 0))
        self.assertEqual(self.latest()["status"], "UNCONFIRMED")
        self.assertNotIn(self.jid, self.retryable())
        runner.gate.set()
        self.assertTrue(wait_for(lambda: engine.APPLY.pending() == 0))
