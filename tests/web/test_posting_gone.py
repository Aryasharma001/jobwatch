"""A posting the vendor no longer has is closed: skipped and dismissed at once, never read again as an error to retry."""
from __future__ import annotations

from jobwatch import applyqueue, engine
from jobwatch.apply.forms import PostingGone

from tests.web.test_applyqueue import QueueBase, wait_for

LATER = "9999-12-31T23:59:59"


class PostingGoneQueueTests(QueueBase):
    def run_job(self, build_plan):
        self.apply.build_plan = build_plan
        jid = self.strong(1, "Acme Corp")
        self.auto(jid)
        engine.APPLY.wait_idle(10)
        return jid

    def test_a_posting_the_vendor_no_longer_has_is_skipped_and_dismissed(self):
        def gone(job, answers):
            raise PostingGone("the vendor says this posting does not exist (HTTP 404)")
        jid = self.run_job(gone)
        row = self.store.get_job(jid)
        self.assertEqual((row["app_status"], row["app_note"], row["state"]), ("SKIPPED", applyqueue.GONE_NOTE, "dismissed"))
        self.assertEqual(self.rec.calls, [])

    def test_a_gone_posting_is_never_retried(self):
        def gone(job, answers):
            raise PostingGone("gone")
        jid = self.run_job(gone)
        self.assertEqual([r["id"] for r in self.store.apply_candidates(["greenhouse"], retry_before=LATER)], [])
        self.assertEqual(self.status_of(jid), "SKIPPED")

    def test_an_unreadable_form_is_still_an_error_that_is_retried(self):
        def broken(job, answers):
            raise RuntimeError("the vendor answered with something unreadable")
        jid = self.run_job(broken)
        row = self.store.get_job(jid)
        self.assertEqual((row["app_status"], row["app_note"]), ("ERROR", "could not read the form: RuntimeError"))
        self.assertNotEqual(row["state"], "dismissed")
        self.assertEqual([r["id"] for r in self.store.apply_candidates(["greenhouse"], retry_before=LATER)], [jid])

    def test_a_gone_posting_does_not_cost_the_next_job_a_pause(self):
        calls = []

        def plan(job, answers):
            calls.append(job["id"])
            if job["id"] == a:          # by id, not by call order: the pool may start either job first
                raise PostingGone("gone")
            return type("P", (), {"fills": [], "missing": [], "questions": []})()
        a, b = self.strong(1, "Acme Corp"), self.strong(2, "Globex")
        self.apply.build_plan = plan
        self.auto(a)
        self.assertTrue(wait_for(lambda: a in calls))      # the gone posting first, so b is the next job
        self.auto(b)
        engine.APPLY.wait_idle(10)
        self.assertEqual((self.status_of(a), self.status_of(b)), ("SKIPPED", "SUBMITTED"))
        self.assertEqual(calls, [a, b])
        self.assertEqual(self.slept, [])
