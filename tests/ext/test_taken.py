"""The extension may not work on a job that jobwatch's own browser is applying to, that was applied to, or that was rejected."""
from __future__ import annotations

import unittest

from jobwatch import engine

from tests.ext.base import ExtBase
from tests.ext.fields import fixture_fields


class Taken(ExtBase):
    def setUp(self):
        super().setUp()
        self.pair()
        self.set_mode("auto")
        self.jid = self.add_job(1, "Backend Engineer", source="greenhouse")

    def plan(self):
        body = {"job_id": self.jid, "url": "https://example.com/acme/apply", "captcha": False, "code_gate": False,
                "fields": fixture_fields("greenhouse")}
        return self.ext("POST", "/api/ext/plan", body)

    def result(self, stage="needs_human"):
        return self.ext("POST", "/api/ext/result", {"job_id": self.jid, "stage": stage, "note": "x"})

    def test_a_free_job_is_planned_and_reported(self):
        self.assertEqual(self.plan()[0], 200)
        self.assertEqual(self.result()[0], 200)

    def test_plan_and_result_are_refused_while_the_server_browser_has_the_job(self):
        engine.APPLY._queued_ids.add(self.jid)
        self.addCleanup(engine.APPLY._queued_ids.discard, self.jid)
        for s, _h, b in (self.plan(), self.result()):
            self.assertEqual(s, 409)
            self.assertIn("own browser", b["error"])
        self.assertNotEqual(self.store.get_job(self.jid)["app_status"], "NEEDS_HUMAN")

    def test_plan_is_refused_for_a_job_already_applied_to(self):
        self.store.set_application(self.jid, "SUBMITTED", "sent")
        s, _h, b = self.plan()
        self.assertEqual(s, 409)
        self.assertIn("already applied", b["error"])

    def test_a_late_result_cannot_overwrite_a_submitted_job(self):
        self.store.set_application(self.jid, "SUBMITTED", "sent")
        self.result("needs_human")
        self.assertEqual(self.store.get_job(self.jid)["app_status"], "SUBMITTED")

    def test_plan_and_result_are_refused_for_a_job_marked_not_interested(self):
        self.store.set_job_state(self.jid, "dismissed")
        for s, _h, b in (self.plan(), self.result()):
            self.assertEqual(s, 409)
            self.assertIn("not interested", b["error"])


if __name__ == "__main__":
    unittest.main()
