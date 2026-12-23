"""End-to-end apply queue flows with the fake apply API: profile saved in Auto mode -> kick -> mixed outcomes -> the lane keeps
going -> a new job arrives -> refill. No browser, no network, nothing is ever submitted anywhere. Fictional companies only."""
from __future__ import annotations

import time

from jobwatch import engine
from jobwatch.models import Company, Profile

from tests.web.helpers import mk_job
from tests.web.test_applyqueue import QueueBase, ago, wait_for

BACKLOG = [("Human", "Globex", 0.2), ("Flaky", "Initech", 1), ("Skip", "Example Labs", 2), ("Fine A", "Sample Co", 3),
           ("Fine B", "Vandelay Industries", 4)]


class AutoFlowTests(QueueBase):
    def setUp(self):
        super().setUp()
        self.store.add_company(Company("Acme Corp", "greenhouse", "acme"))
        self.src.boards[("greenhouse", "acme")] = [mk_job(0, "Seed Platform")]
        engine.run_watch_cycle(self.store, Profile())                     # baseline, Off mode
        self.store.set_setting("apply_workers", 1)
        self.profile = self.auto_profile(cap=10, scope="strong")           # the stretch seed job stays out of the backlog
        engine.save_profile(self.profile)
        self.flaky_runs = 0

        def outcome(job):
            if "Human" in job["title"]:
                self.gate.wait(5)
                return "NEEDS_HUMAN", "missing: a CAPTCHA / human verification page is showing [captcha]"
            if "Flaky" in job["title"]:
                self.flaky_runs += 1
                return ("ERROR", "the page crashed") if self.flaky_runs == 1 else None
            if "Skip" in job["title"]:
                return "SKIPPED", "apply yourself on the site"
            return None
        self.rec.hook = outcome
        self.ids = {name: self.strong(i, co, title=f"Backend Engineer {name}", posted=ago(days))
                    for i, (name, co, days) in enumerate(BACKLOG, 1)}
        saved_clock = engine.clock
        self.addCleanup(setattr, engine, "clock", saved_clock)

    def test_mixed_outcomes_new_job_and_refill_keep_the_auto_lane_running(self):
        r = engine.kick_auto_apply(self.store, self.profile, reason="profile saved")
        self.assertEqual(r["queued"], 5)
        self.assertTrue(wait_for(lambda: self.rec.order() == [self.ids["Human"]]))     # newest first, waiting on the gate
        fresh = mk_job(1, "Backend Engineer Fresh")
        fresh.posted = ago(0, hours=1)
        self.src.boards[("greenhouse", "acme")].append(fresh)
        res = engine.run_watch_cycle(self.store, self.profile)
        self.assertEqual(res.queued_apply, 1)
        new_id = self.store.list_jobs(q="Fresh")[0]["id"]
        late = self.strong(20, "Contoso", title="Backend Engineer Late", posted=ago(20))   # stored without any trigger
        self.gate.set()
        self.assertTrue(engine.APPLY.wait_idle(10))
        ids = self.ids
        self.assertEqual(self.rec.order(), [ids["Human"], new_id, ids["Flaky"], ids["Skip"], ids["Fine A"], ids["Fine B"], late])
        engine.clock = lambda: time.time() + engine.RETRY_BACKOFF_S + 60          # the backoff is over: Flaky may try again
        engine.APPLY.request_refill(self.store)
        self.assertTrue(wait_for(lambda: self.status_of(ids["Flaky"]) == "SUBMITTED"))
        self.assertTrue(engine.APPLY.wait_idle(10))
        self.assertEqual(self.rec.order()[-1], ids["Flaky"])
        self.assertEqual({n: self.status_of(j) for n, j in ids.items()},
                         {"Human": "NEEDS_HUMAN", "Flaky": "SUBMITTED", "Skip": "SKIPPED", "Fine A": "SUBMITTED",
                          "Fine B": "SUBMITTED"})
        self.assertEqual((self.status_of(new_id), self.status_of(late)), ("SUBMITTED", "SUBMITTED"))
        self.assertTrue(all(c["unattended"] and c["thread"].startswith("jobwatch-apply-job-") for c in self.rec.calls))
        self.assertTrue(wait_for(lambda: engine.queue_status(self.store)["auto"] ==
                                 {"queued": 0, "running": 0, "waiting_refill": False}))
        self.assertEqual(engine.queue_status(self.store)["needs"], {"count": 1, "next_job_id": ids["Human"]})

    def test_needs_human_job_opens_in_the_visible_browser_only_when_the_user_starts_it(self):
        self.gate.set()
        engine.kick_auto_apply(self.store, self.profile, wait=None)
        self.assertTrue(engine.APPLY.wait_idle(10))
        self.assertEqual(engine.APPLY.status()["lanes"]["assist"], {"running": 0, "queued": 0})
        self.assertFalse(any(c["thread"] == "jobwatch-apply" for c in self.rec.calls))
        nxt = engine.queue_status(self.store)["needs"]["next_job_id"]
        self.assertEqual(nxt, self.ids["Human"])
        runs_before = len(self.rec.calls)
        self.rec.result = ("FILLED", "form filled")
        self.rec.hook = None
        self.assertTrue(engine.APPLY.submit(self.store, nxt, origin="ui"))
        self.assertTrue(engine.APPLY.wait_idle(10))
        self.assertEqual([(c["job_id"], c["thread"], c["unattended"]) for c in self.rec.calls[runs_before:]],
                         [(nxt, "jobwatch-apply", False)])
        self.assertEqual(engine.queue_status(self.store)["needs"], {"count": 0, "next_job_id": None})
        self.assertEqual(self.status_of(nxt), "FILLED")

    def test_jobs_stored_while_the_lane_is_busy_are_picked_up_without_a_trigger(self):
        r = engine.kick_auto_apply(self.store, self.profile, wait=None, limit=1)
        self.assertEqual(r["queued"], 1)
        self.assertTrue(wait_for(lambda: self.rec.order() == [self.ids["Human"]]))
        newest = self.strong(30, "Contoso", title="Backend Engineer Newest", posted=ago(0, hours=1))
        self.gate.set()
        self.assertTrue(engine.APPLY.wait_idle(10))
        order = self.rec.order()
        self.assertEqual(order[:2], [self.ids["Human"], newest])
        self.assertEqual(set(order), set(self.ids.values()) | {newest})
