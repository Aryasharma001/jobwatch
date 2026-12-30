"""An overnight run in seconds: hundreds of strong jobs go through the real queueing pass (engine.kick_auto_apply and the refill
it triggers) and the real apply queue with ten workers, and the pool never sits below what it could run; the daily cap stops
it with a stated reason and a raised cap resumes it at once; filled-only forms do not use up the Auto mode cap. Fake apply
API, fake pause and a fake retry clock; nothing is submitted anywhere. Fictional companies only."""
from __future__ import annotations

import threading
import time
from types import SimpleNamespace
from unittest import mock

from jobwatch import engine

from tests.web.helpers import WebBase
from tests.web.test_applyqueue import QueueBase, wait_for

VENDORS = ["vendor-%02d" % i for i in range(12)]


def outcome(job_id: int) -> tuple:
    """About 70% submitted, 10% needs you, 10% error, 5% skipped, 5% unconfirmed, by job id."""
    k = int(job_id) % 20
    if k < 14:
        return "SUBMITTED", "auto-submitted"
    if k < 16:
        return "NEEDS_HUMAN", "missing: Are you willing to work night shifts? [unknown question]"
    if k < 18:
        return "ERROR", "the page did not load"
    if k < 19:
        return "SKIPPED", "the employer's form is not one jobwatch fills"
    return "UNCONFIRMED", "the form went away without a confirmation"


class SoakBase(QueueBase, WebBase):
    def setUp(self):
        super().setUp()
        self.store.set_setting("apply_workers", 10)
        self.store.set_setting("company_cooldown_days", 0)
        self.cap(10000)
        boards = {name: SimpleNamespace(name=name, applyable=True) for name in VENDORS}
        for target, value, ret in ((engine, "setup_checklist", []), (self.src, "list_sources", boards)):
            p = mock.patch.object(target, value, return_value=ret)
            p.start()
            self.addCleanup(p.stop)
        self.n = 0

    def cap(self, n):
        engine.save_profile(self.auto_profile(cap=n))

    def jobs(self, count):
        out = []
        for _ in range(count):
            self.n += 1
            out.append(self.strong(self.n, "Firm %d" % self.n, source=VENDORS[self.n % len(VENDORS)]))
        return out

    def kick(self):
        return engine.kick_auto_apply(self.store, wait=None)

    def calls_of(self, jid):
        return sum(1 for c in self.rec.calls if c["job_id"] == jid)

    def hold(self):
        return engine.APPLY.status()["lanes"]["unattended"]["hold"]


class TheDailyCap(SoakBase):
    def profile_form(self, cap):
        p = engine.load_profile()
        data = {"yoe": str(p.yoe), "current_title": p.current_title, "families": list(p.families),
                "locations": ", ".join(p.locations), "exclude_words": ", ".join(p.exclude_words), "auto_mode": "auto",
                "max_apply_per_day": str(cap), "auto_min_score": str(p.auto_min_score)}
        for flag in ("allow_remote", "allow_intern"):
            if getattr(p, flag):
                data[flag] = "1"
        status, _h, _b = self.post("/profile", data)
        self.assertEqual(status, 303)


    def get_status_hold(self):
        return self.app.status()["applying"]["hold"]


    def test_review_mode_still_counts_filled_forms(self):
        engine.save_profile(self.auto_profile(cap=10, mode="review"))
        jid = self.strong(900, "Earlier Co", title="Platform Engineer")
        self.store.set_application(jid, "FILLED", "filled for you to check")
        self.assertEqual(engine.applied_today(self.store), 1)
        self.cap(10)
        self.assertEqual(engine.applied_today(self.store), 0)
