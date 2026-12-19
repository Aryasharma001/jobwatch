"""POST /api/ext/learn drops the cached form plans, so Needs you stops asking a question the person just answered by typing it."""
from __future__ import annotations

import time

from tests.ext.base import ExtBase
from tests.ext.test_learn import item


class LearnClearsPlans(ExtBase):
    def setUp(self):
        super().setUp()
        self.pair()
        self.job = self.add_job(1, "Backend Engineer", source="greenhouse")
        self.app.plan_cache[self.job] = (time.time(), [{"label": "Preferred shift", "kind": "select", "options": ["Day", "Night"],
                                                        "required": True}], None)

    def learn(self, *items):
        s, _h, b = self.ext("POST", "/api/ext/learn", {"job_id": self.job, "answers": list(items)})
        self.assertEqual(s, 200, b)
        return b

    def test_a_learned_answer_clears_the_plan_cache(self):
        self.assertEqual(self.learn(item("Preferred shift", "select", ["Day"], ["Day", "Night"]))["queued"], 1)
        self.assertEqual(self.app.plan_cache, {})

    def test_nothing_learned_keeps_the_cache(self):
        self.assertEqual(self.learn(item("Gender", "select", ["Prefer not to say"], ["Female", "Male", "Prefer not to say"]))["queued"], 0)
        self.assertIn(self.job, self.app.plan_cache)
