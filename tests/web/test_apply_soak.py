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


class Overnight(SoakBase):
    def test_three_hundred_jobs_keep_ten_workers_busy_and_each_is_processed_once(self):
        ids = self.jobs(300)
        violations, samples = [], []

        def run(job):
            """While this job runs, every free worker must take a waiting job: the jobs being applied (one worker each) reach
            min(10, running + waiting) within 2 s, unless the queue states a hold."""
            end = time.monotonic() + 2.0
            while True:
                lane = engine.APPLY.status()["lanes"]["unattended"]
                need = min(10, lane["running"] + lane["queued"])
                if lane["running"] >= need or lane["hold"]:
                    samples.append(lane["running"])
                    break
                if time.monotonic() > end:
                    violations.append({"job": job["id"], "running": lane["running"], "could run": need, "lane": lane})
                    break
                time.sleep(0.002)
            return outcome(job["id"])

        self.rec.hook = run
        later = time.time() + engine.RETRY_BACKOFF_S + 5
        with mock.patch.object(engine, "clock", lambda: later):
            res = self.kick()
            self.assertGreater(res["queued"], 0, res)
            done = engine.APPLY.wait_idle(120)
            self.assertTrue(done, "the queue did not drain: %s" % engine.APPLY.status())
        self.assertEqual(violations, [], "workers sat idle while jobs waited")
        self.assertLessEqual(self.rec.max_active, 10)
        self.assertEqual(max(samples), 10, "ten never ran at once")
        for jid in ids:
            n = self.calls_of(jid)
            if outcome(jid)[0] == "ERROR":
                self.assertTrue(1 <= n <= engine.APPLY_RETRIES + 1, (jid, n))
            else:
                self.assertEqual(n, 1, jid)
            self.assertEqual(self.status_of(jid), outcome(jid)[0], jid)
        self.assertTrue(engine.APPLY.stop(10))
        self.assertTrue(wait_for(lambda: not [t for t in threading.enumerate()
                                              if t.name.startswith(("jobwatch-apply", "jobwatch-kick")) and t.is_alive()]))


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

    def test_the_cap_stops_with_a_reason_and_raising_it_resumes_at_once(self):
        engine.APPLY.cap_poll_s = 30.0
        self.cap(5)
        ids = self.jobs(20)
        self.assertEqual(self.kick()["queued"], 20)
        self.assertTrue(wait_for(lambda: self.store.applications_today() == 5 and self.hold() == engine.cap_reason(self.store)))
        self.assertEqual(self.hold(), "Daily limit reached: 5 of 5 applications today. jobwatch carries on at midnight, or raise "
                                      "Applications per day in your profile.")
        time.sleep(0.2)
        self.assertEqual(len(self.rec.calls), 5)
        self.assertEqual(sorted(self.status_of(j) for j in ids).count("QUEUED"), 15)
        self.assertEqual(self.get_status_hold(), self.hold())
        for page in ("/applications", "/needs-you", "/"):
            self.assertIn(self.hold(), self.get(page)[2], page)
        began = time.monotonic()
        self.profile_form(100)
        self.assertTrue(wait_for(lambda: all(self.status_of(j) == "SUBMITTED" for j in ids), 5),
                        "the raised cap was not seen before cap_poll_s")
        self.assertLess(time.monotonic() - began, 5)
        self.assertEqual([self.calls_of(j) for j in ids], [1] * 20)

    def get_status_hold(self):
        return self.app.status()["applying"]["hold"]

    def test_filled_forms_do_not_use_up_the_auto_mode_cap(self):
        self.cap(10)
        for i in range(8):
            jid = self.strong(500 + i, "Earlier %d" % i, title="Platform Engineer")
            self.store.set_application(jid, "FILLED", "filled for you to check")
        self.assertEqual(self.store.applications_today(), 8)
        self.assertEqual(engine.applied_today(self.store), 0)
        ids = self.jobs(15)
        self.kick()
        self.assertTrue(wait_for(lambda: self.hold() == engine.cap_reason(self.store) and len(self.rec.calls) == 10))
        time.sleep(0.2)
        self.assertEqual(len(self.rec.calls), 10)
        self.assertEqual(sorted(self.status_of(j) for j in ids).count("SUBMITTED"), 10)
        self.assertIn("10 of 10", self.hold())

    def test_review_mode_still_counts_filled_forms(self):
        engine.save_profile(self.auto_profile(cap=10, mode="review"))
        jid = self.strong(900, "Earlier Co", title="Platform Engineer")
        self.store.set_application(jid, "FILLED", "filled for you to check")
        self.assertEqual(engine.applied_today(self.store), 1)
        self.cap(10)
        self.assertEqual(engine.applied_today(self.store), 0)
