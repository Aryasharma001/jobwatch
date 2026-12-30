"""A job that was applied to, or that you turned down, gets no fills: the tab shows the reason. A late report never moves an
applied job back, and your own Submit press is recorded whatever the job's state."""
from __future__ import annotations

import unittest

from tests.ext.base import ExtBase
from tests.ext.fields import fixture_fields


class Taken(ExtBase):
    def setUp(self):
        super().setUp()
        self.pair()
        self.jid = self.add_job(1, "Backend Engineer", source="greenhouse")

    def plan(self):
        body = {"job_id": self.jid, "url": "https://example.com/acme/apply", "captcha": False, "code_gate": False,
                "fields": fixture_fields("greenhouse")}
        return self.ext("POST", "/api/ext/plan", body)

    def result(self, stage="needs_human"):
        return self.ext("POST", "/api/ext/result", {"job_id": self.jid, "stage": stage, "note": "x"})

    def test_a_free_job_is_planned_and_reported(self):
        s, _h, b = self.plan()
        self.assertEqual((s, b["verdict"], b["submit_allowed"]), (200, "assist", False))
        self.assertTrue(b["fills"])
        self.assertEqual(self.result()[0], 200)

    def test_a_job_already_applied_to_gets_no_fills_and_the_reason(self):
        self.store.set_application(self.jid, "SUBMITTED", "sent")
        s, _h, b = self.plan()
        self.assertEqual((s, b["verdict"], b["fills"]), (200, "alert", []))
        self.assertIn("already applied", b["reason"])

    def test_a_late_result_cannot_overwrite_a_submitted_job(self):
        self.store.set_application(self.jid, "SUBMITTED", "sent")
        for stage in ("needs_human", "filled", "submitted_by_you"):
            self.result(stage)
        self.assertEqual(self.store.get_job(self.jid)["app_status"], "SUBMITTED")

    def test_a_job_marked_not_interested_gets_no_fills_and_its_fill_reports_change_nothing(self):
        self.store.set_job_state(self.jid, "dismissed")
        s, _h, b = self.plan()
        self.assertEqual((s, b["verdict"], b["fills"]), (200, "alert", []))
        self.assertIn("not interested", b["reason"])
        self.assertEqual(self.result("needs_human")[0], 200)
        self.assertNotEqual(self.store.get_job(self.jid)["app_status"], "NEEDS_HUMAN")
        self.result("submitted_by_you")
        self.assertEqual(self.store.get_job(self.jid)["app_status"], "UNCONFIRMED", "your own press is real")


if __name__ == "__main__":
    unittest.main()
