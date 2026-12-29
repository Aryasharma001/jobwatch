"""Applying never waits for you: a job that needs you is parked and the next one starts at once, a parked job you answered goes
out next to the new ones, and applying starts by itself when jobwatch starts. Fake apply API; nothing is submitted anywhere.
Fictional companies only."""
from __future__ import annotations

import re
import threading
import time
from unittest import mock

from jobwatch import applyqueue, engine
from jobwatch.models import Profile
from jobwatch.scheduler import Scheduler

from tests.ext.test_routing import pair_store
from jobwatch.ext import queue as ext_queue
from tests.web.test_applyqueue import COMPANIES, QueueBase, wait_for
from tests.web.test_linkedin_lane import LaneBase
from tests.web.test_question_queue import NIGHT, NIGHT_2, TRAVEL
from tests.web.test_question_queue import QuestionQueueBase

APPLYABLE = ("greenhouse", "ashby")
HUMAN = ("NEEDS_HUMAN", "missing: Are you willing to work night shifts? [question]")


class ParkedJobsDoNotDelay(QueueBase):
    def setUp(self):
        super().setUp()
        engine.save_profile(self.auto_profile())

    def test_a_job_that_needs_you_costs_the_next_job_no_pause(self):
        self.store.set_setting("apply_workers", 1)
        ids = [self.strong(i, co, score=95 - i * 5, source=APPLYABLE[i % 2]) for i, co in enumerate(COMPANIES[:4])]
        parked = set(ids[:2])
        self.rec.hook = lambda job: HUMAN if job["id"] in parked else None
        for jid in ids:
            self.assertTrue(self.auto(jid))
        self.assertTrue(engine.APPLY.wait_idle(10))
        self.assertEqual(self.rec.order(), ids)
        self.assertEqual([self.status_of(j) for j in ids], ["NEEDS_HUMAN"] * 2 + ["SUBMITTED"] * 2)
        self.assertEqual(len(self.slept), 1, "only the pause between the two jobs that really submitted")

    def test_a_skipped_or_failed_job_costs_the_next_job_no_pause(self):
        self.store.set_setting("apply_workers", 1)
        ids = [self.strong(i, co, score=95 - i * 5, source=APPLYABLE[i % 2]) for i, co in enumerate(COMPANIES[:3])]
        results = {ids[0]: ("SKIPPED", "apply yourself"), ids[1]: ("ERROR", "the page crashed")}
        self.rec.hook = lambda job: results.get(job["id"])
        for jid in ids:
            self.auto(jid)
        self.assertTrue(engine.APPLY.wait_idle(10))
        self.assertEqual(self.slept, [])

    def test_a_submitted_job_still_gets_the_pause_before_the_next_one(self):
        self.store.set_setting("apply_workers", 1)
        ids = [self.strong(i, co, score=95 - i * 5, source=APPLYABLE[i % 2]) for i, co in enumerate(COMPANIES[:3])]
        for jid in ids:
            self.auto(jid)
        self.assertTrue(engine.APPLY.wait_idle(10))
        self.assertEqual(len(self.slept), 2)


class AnsweredJobsRunNextToNewOnes(QueueBase):
    def setUp(self):
        super().setUp()
        engine.save_profile(self.auto_profile())
        self.store.set_setting("apply_workers", 2)
        self.running = [self.strong(i, co, score=90, source=APPLYABLE[i % 2]) for i, co in enumerate(COMPANIES[:2])]
        self.waiting = self.strong(5, COMPANIES[5], score=99, source="ashby")
        self.parked = self.strong(3, COMPANIES[3], score=70, source="greenhouse")
        self.store.set_application(self.parked, "NEEDS_HUMAN", "missing: Are you willing to work night shifts? [question]")
        self.rec.hook = lambda job: (self.gate.wait(8), None)[1] if job["id"] in self.running else None

    def test_an_answered_job_starts_at_once_while_every_worker_is_busy_and_the_queue_is_full(self):
        for jid in self.running:
            self.assertTrue(self.auto(jid))
        self.assertTrue(wait_for(lambda: self.rec.active == 2))
        with mock.patch.object(engine, "AUTO_QUEUE_CAP", 2):
            self.assertEqual(engine._room(self.store, self.auto_profile()), 0)
            res = engine.requeue_answered(self.store, [(self.parked, [])])
        self.assertEqual(res, {"queued": [self.parked], "waiting": [], "kept": [], "skipped": []})
        self.assertTrue(wait_for(lambda: self.parked in self.rec.order()), "the answered job did not wait for a free worker")
        self.assertEqual(self.rec.max_active, 3, "it ran next to the two jobs that are still busy")
        self.assertEqual(self.slept, [], "and without the pause between applications")
        call = next(c for c in self.rec.calls if c["job_id"] == self.parked)
        self.assertTrue(call["unattended"] and call["auto_submit"] and call["headless"])
        self.gate.set()
        self.assertTrue(engine.APPLY.wait_idle(10))
        self.assertEqual(self.status_of(self.parked), "SUBMITTED")

    def test_new_jobs_still_wait_for_a_free_worker_and_never_more_than_one_extra_runs(self):
        for jid in self.running:
            self.auto(jid)
        self.assertTrue(wait_for(lambda: self.rec.active == 2))
        self.assertTrue(self.auto(self.waiting))
        engine.requeue_answered(self.store, [(self.parked, [])])
        self.assertTrue(wait_for(lambda: self.parked in self.rec.order()))
        time.sleep(0.2)
        self.assertNotIn(self.waiting, self.rec.order(), "a new job does not take the answered job's extra place")
        self.assertEqual(self.rec.max_active, 3)
        self.gate.set()
        self.assertTrue(engine.APPLY.wait_idle(10))
        self.assertEqual(self.status_of(self.waiting), "SUBMITTED")
        self.assertEqual(self.rec.max_active, 3)

    def test_the_extra_place_is_given_back_when_the_answered_job_ends(self):
        self.gate.set()
        for jid in self.running:
            self.auto(jid)
        engine.requeue_answered(self.store, [(self.parked, [])])
        self.assertTrue(engine.APPLY.wait_idle(10))
        self.assertTrue(wait_for(lambda: engine.APPLY.status()["lanes"]["unattended"]["threads"] <= 2))
        self.assertLessEqual(engine.APPLY.status()["lanes"]["unattended"]["max_threads"], 2)

    def test_an_answered_job_never_goes_past_the_daily_cap(self):
        engine.save_profile(self.auto_profile(cap=1))
        self.store.set_setting("max_apply_per_day", 1)
        done = self.strong(7, "Contoso", score=80)
        self.store.set_application(done, "SUBMITTED", "")
        res = engine.requeue_answered(self.store, [(self.parked, [])])
        self.assertTrue(wait_for(lambda: engine.APPLY.status()["lanes"]["unattended"]["hold"] != "" or
                                 self.parked in self.rec.order()))
        self.assertNotIn(self.parked, self.rec.order())
        self.assertEqual(res["queued"], [self.parked])


class SingleJobFormAppliesLikeTheGroupedOne(QuestionQueueBase):
    def test_answering_one_job_in_auto_mode_applies_it_unattended_next_to_the_others(self):
        jid = self.park(1, "Acme Corp", [("Are you willing to work night shifts?", "select", ["Yes", "No"])], ext=False)
        body = self.get("/needs-you")[2]
        self.assertIn("/needs-you/%d" % jid, body)
        status, _h, _b = self.post("/needs-you/%d" % jid, {"n": "1", "label_0": "Are you willing to work night shifts?",
                                                          "kind_0": "select", "q_0": "Yes"})
        self.assertEqual(status, 303)
        self.assertEqual(len(self.sent), 1)
        sent_id, kw = self.sent[0]
        self.assertEqual(sent_id, jid)
        self.assertTrue(kw["auto_submit"], "answered in Auto mode: submitted when every answer is known, no window waits for you")
        self.assertEqual(kw["origin"], "auto")
        self.assertTrue(kw.get("priority"))
        self.assertNotIn("extra_rules", kw, "the answer is saved for this job, not carried for one run")
        self.assertEqual([r["answer"] for r in self.apply.answers["job_answers"][str(jid)]], ["Yes"])

    def test_a_job_that_needs_a_person_anyway_still_opens_the_visible_browser(self):
        jid = self.park(1, "Acme Corp", [("Are you willing to work night shifts?", "select", ["Yes", "No"])], ext=False)
        self.store.set_verdict(jid, "assist", "the form has a visible CAPTCHA checkbox (recaptcha): you tick it and click Submit")
        status, _h, _b = self.post("/needs-you/%d" % jid, {"n": "1", "label_0": "Are you willing to work night shifts?",
                                                          "kind_0": "select", "q_0": "Yes"})
        self.assertEqual(status, 303)
        self.assertEqual([(i, kw["auto_submit"], kw["origin"]) for i, kw in self.sent], [(jid, False, applyqueue.PERSON)])

    def test_review_mode_keeps_the_visible_window(self):
        p = engine.load_profile()
        engine.set_auto_mode(p, "review")
        engine.save_profile(p)
        jid = self.park(1, "Acme Corp", [("Are you willing to work night shifts?", "select", ["Yes", "No"])], ext=False)
        self.post("/needs-you/%d" % jid, {"n": "1", "label_0": "Are you willing to work night shifts?", "kind_0": "select",
                                         "q_0": "Yes"})
        self.assertEqual([(i, kw["auto_submit"], kw["origin"]) for i, kw in self.sent], [(jid, False, applyqueue.PERSON)])


class StartsByItself(QueueBase):
    def test_applying_starts_when_jobwatch_starts_without_any_click(self):
        engine.save_profile(self.auto_profile())
        ids = [self.strong(i, co, score=95 - i, source=APPLYABLE[i % 2]) for i, co in enumerate(COMPANIES[:3])]
        ran = threading.Event()

        def idle(store, profile, should_stop=None, on_progress=None):
            ran.set()
            return "nothing new"
        sched = Scheduler(self.store, load_profile=Profile, watch_fn=idle, market_fn=idle, market_enabled=lambda: False,
                          jitter=0, tick=0.02)
        self.addCleanup(sched.stop)
        sched.start(run_immediately=True)
        self.assertTrue(wait_for(lambda: len(self.rec.calls) == 3, 5), "no application started on its own")
        self.assertTrue(engine.APPLY.wait_idle(10))
        self.assertEqual(sorted(self.rec.order()), sorted(ids))
        self.assertTrue(all(c["unattended"] and c["auto_submit"] for c in self.rec.calls))

    def test_applying_does_not_wait_for_a_long_first_watch_cycle(self):
        engine.save_profile(self.auto_profile())
        self.strong(1, "Acme Corp", score=95)
        release = threading.Event()
        self.addCleanup(release.set)

        def slow(store, profile, should_stop=None, on_progress=None):
            release.wait(8)
            return "done"
        sched = Scheduler(self.store, load_profile=Profile, watch_fn=slow, market_fn=slow, market_enabled=lambda: False,
                          jitter=0, tick=0.02)
        self.addCleanup(sched.stop)
        sched.start(run_immediately=True)
        self.assertTrue(wait_for(lambda: len(self.rec.calls) == 1, 5), "applying waited for the first watch cycle to end")
        release.set()


class WithTheExtensionPaired(QueueBase):
    def setUp(self):
        super().setUp()
        engine.save_profile(self.auto_profile())
        pair_store(self.store, seen_ago=5)
        only_ext = mock.patch.object(engine, "pool_can_apply", return_value=False)   # sites only the extension fills
        only_ext.start()
        self.addCleanup(only_ext.stop)
        self.busy = self.strong(1, COMPANIES[0], score=90)
        self.parked = self.strong(2, COMPANIES[1], score=80)
        self.store.set_application(self.parked, "NEEDS_HUMAN", "missing: Are you willing to work night shifts? [question]")

    def test_an_answered_job_runs_in_jobwatchs_browsers_while_the_extension_is_busy(self):
        self.assertEqual(engine._send(self.store, self.store.get_job(self.busy), "auto"), "queued")
        self.assertEqual(ext_queue.list(self.store), [self.busy])
        res = engine.requeue_answered(self.store, [(self.parked, [{"match": "night", "answer": "Yes", "exact": True}])])
        self.assertEqual(res["queued"], [self.parked])
        self.assertTrue(engine.APPLY.wait_idle(10))
        self.assertEqual(ext_queue.list(self.store), [self.busy], "the extension keeps its own job")
        self.assertEqual(self.rec.order(), [self.parked])
        self.assertTrue(self.rec.calls[0]["unattended"] and self.rec.calls[0]["auto_submit"])

    def test_an_answered_job_goes_to_the_extension_when_it_has_nothing_else_to_do(self):
        res = engine.requeue_answered(self.store, [(self.parked, [])])
        self.assertEqual(res["queued"], [self.parked])
        self.assertEqual(ext_queue.list(self.store), [self.parked])
        self.assertEqual(self.rec.order(), [])

    def test_without_a_browser_for_jobwatch_the_answered_job_waits_in_the_extension_queue(self):
        engine._send(self.store, self.store.get_job(self.busy), "auto")
        with mock.patch.object(engine, "browser_missing", return_value=True):
            res = engine.requeue_answered(self.store, [(self.parked, [])])
        self.assertEqual(res["queued"], [self.parked])
        self.assertEqual(ext_queue.list(self.store), [self.busy, self.parked])


class RestartKeepsApplying(QueueBase):
    def restart(self):
        engine.recover_interrupted(self.store)
        sched = Scheduler(self.store, load_profile=Profile, watch_fn=lambda *a, **k: "idle", market_fn=lambda *a, **k: "idle",
                          market_enabled=lambda: False, jitter=0, tick=0.02)
        self.addCleanup(sched.stop)
        sched.start(run_immediately=True)
        return sched

    def test_jobs_that_were_only_waiting_when_jobwatch_closed_start_again_at_once(self):
        engine.save_profile(self.auto_profile())
        ids = [self.strong(i, co, score=95 - i, source=APPLYABLE[i % 2]) for i, co in enumerate(COMPANIES[:3])]
        for jid in ids:
            self.store.set_application(jid, "QUEUED", "waiting to start")
        self.restart()
        self.assertTrue(wait_for(lambda: len(self.rec.calls) == 3, 5), "the jobs of the previous run waited out the retry backoff")
        self.assertTrue(engine.APPLY.wait_idle(10))
        self.assertEqual([self.status_of(j) for j in ids], ["SUBMITTED"] * 3)

    def test_closing_jobwatch_again_and_again_never_uses_up_the_attempts_of_a_waiting_job(self):
        engine.save_profile(self.auto_profile())
        jid = self.strong(1, COMPANIES[0], score=95)
        for _ in range(6):
            self.store.set_application(jid, "QUEUED", "waiting to start")
            engine.recover_interrupted(self.store)
        rows = self.store.apply_candidates(["greenhouse"], 10, retry_before="2000-01-01T00:00:00", max_attempts=3, min_score=0)
        self.assertEqual([r["id"] for r in rows], [jid])

    def test_a_job_that_really_failed_still_waits_out_the_backoff_and_runs_out_of_attempts(self):
        jid = self.strong(1, COMPANIES[0], score=95)
        self.store.set_application(jid, "QUEUED", "")
        self.store.set_application(jid, "ERROR", "the page crashed")
        now = "2999-01-01T00:00:00"
        self.assertEqual(self.store.apply_candidates(["greenhouse"], 10, retry_before="2000-01-01T00:00:00", max_attempts=3), [])
        self.assertEqual([r["id"] for r in self.store.apply_candidates(["greenhouse"], 10, retry_before=now, max_attempts=3)], [jid])
        for _ in range(2):
            self.store.set_application(jid, "QUEUED", "")
            self.store.set_application(jid, "ERROR", "the page crashed")
        self.assertEqual(self.store.apply_candidates(["greenhouse"], 10, retry_before=now, max_attempts=3), [])


class AnAnswerYouSavedFreesTheOtherJobs(QuestionQueueBase):
    NIGHT_RULE = {"match": re.escape("are you willing to work night shifts?"), "answer": "Yes", "kind": "select"}

    def test_every_job_waiting_on_that_question_goes_out_again_and_the_others_stay(self):
        a = self.park(1, "Acme Corp", [NIGHT])
        b = self.park(2, "Globex", [NIGHT_2], ext=False)
        c = self.park(3, "Initech", [TRAVEL])
        self.assertEqual(engine.unpark_answered(self.store), [])
        self.apply.answers["rules"] = [dict(self.NIGHT_RULE)]
        self.assertEqual(sorted(engine.unpark_answered(self.store)), sorted([a, b]))
        self.assertEqual(sorted(j for j, _kw in self.sent), sorted([a, b]))
        self.assertTrue(all(kw["priority"] and kw["auto_submit"] for _j, kw in self.sent))
        self.assertEqual(self.status_of(c), "NEEDS_HUMAN")

    def test_a_job_is_tried_once_per_state_of_the_answers_and_again_after_they_change(self):
        a = self.park(1, "Acme Corp", [NIGHT], ext=False)
        self.apply.answers["rules"] = [dict(self.NIGHT_RULE)]
        self.assertEqual(engine.unpark_answered(self.store), [a])
        self.store.set_application(a, "NEEDS_HUMAN", "missing: Are you willing to work night shifts? [unknown question]")
        self.assertEqual(engine.unpark_answered(self.store), [], "it parked again for the same answers: not sent round and round")
        self.apply.answers["rules"].append({"match": "travel", "answer": "Yes", "kind": "select"})
        self.assertEqual(engine.unpark_answered(self.store), [a])

    def test_the_minute_tick_does_the_sweep(self):
        a = self.park(1, "Acme Corp", [NIGHT], ext=False)
        self.apply.answers["rules"] = [dict(self.NIGHT_RULE)]
        with mock.patch.object(engine, "setup_checklist", return_value=[]):
            engine.apply_tick(self.store)
        self.assertTrue(wait_for(lambda: a in [j for j, _kw in self.sent]))

    def test_review_mode_never_opens_windows_by_itself(self):
        p = engine.load_profile()
        engine.set_auto_mode(p, "review")
        engine.save_profile(p)
        self.park(1, "Acme Corp", [NIGHT], ext=False)
        self.apply.answers["rules"] = [dict(self.NIGHT_RULE)]
        self.assertEqual(engine.unpark_answered(self.store), [])
        self.assertEqual(self.sent, [])

    def test_a_job_waiting_on_a_captcha_is_left_alone(self):
        a = self.park(1, "Acme Corp", [NIGHT])
        self.store.set_application(a, "NEEDS_HUMAN", "browser extension: a CAPTCHA is showing")
        self.apply.answers["rules"] = [dict(self.NIGHT_RULE)]
        self.assertEqual(engine.unpark_answered(self.store), [])

    def test_a_job_you_skipped_stays_with_you_even_when_other_answers_would_free_it(self):
        a = self.park(1, "Acme Corp", [NIGHT], ext=False)
        engine.hold_unparking(self.store, [a])
        self.apply.answers["rules"] = [dict(self.NIGHT_RULE)]
        self.assertEqual(engine.unpark_answered(self.store), [])
        engine.hold_unparking(self.store, [a], on=False)
        self.assertEqual(engine.unpark_answered(self.store), [a])


class BatchesAreStillPaced(QueueBase):
    def setUp(self):
        super().setUp()
        engine.save_profile(self.auto_profile())
        self.store.set_setting("apply_workers", 1)

    def test_a_batch_of_answered_jobs_runs_at_most_three_at_once_and_the_rest_keep_the_pace(self):
        ids = [self.strong(i, co, score=90 - i, source=APPLYABLE[i % 2]) for i, co in enumerate(COMPANIES[:5])]
        engine.APPLY.stop(1)
        for jid in ids:
            self.assertTrue(engine.APPLY.submit(self.store, jid, auto_submit=True, origin="auto", priority=True))
        self.assertTrue(engine.APPLY.wait_idle(10))
        self.assertEqual([self.status_of(j) for j in ids], ["SUBMITTED"] * 5)
        self.assertLessEqual(self.rec.max_active, 3)
        self.assertGreaterEqual(len(self.slept), 1, "answered jobs behind an answered job that submitted keep the pause")

    def test_only_rows_you_answered_are_sent_ahead_when_the_queue_picks_up_set_aside_jobs(self):
        ids = [self.strong(i, co, score=90 - i, source=APPLYABLE[i % 2]) for i, co in enumerate(COMPANIES[:3])]
        notes = [engine.ANSWERED_NOTE, engine.NO_RUNNER_NOTE, engine.NO_RUNNER_NOTE]
        for jid, note in zip(ids, notes):
            self.store.set_application(jid, "NEEDS_HUMAN", note)
        sent = {}

        def record(store, job_id, **kw):
            sent[job_id] = kw.get("priority", False)
            store.set_application(job_id, "QUEUED", "")
            return True
        with mock.patch.object(engine.APPLY, "submit", side_effect=record):
            engine.kick_auto_apply(self.store, wait=None)
        self.assertEqual(sent, {ids[0]: True, ids[1]: False, ids[2]: False})


class ExtraPlacesAreForAnsweredJobs(QueueBase):
    def test_a_normal_job_never_takes_the_extra_place_when_the_answered_job_waits_for_its_vendor(self):
        limit = mock.patch.object(applyqueue, "VENDOR_LIMIT", 2)
        limit.start()
        self.addCleanup(limit.stop)
        engine.save_profile(self.auto_profile())
        self.store.set_setting("apply_workers", 2)
        running = [self.strong(i, co, score=90, source="greenhouse") for i, co in enumerate(COMPANIES[:2])]
        normal = self.strong(5, COMPANIES[5], score=99, source="ashby")
        parked = self.strong(3, COMPANIES[3], score=70, source="greenhouse")
        self.store.set_application(parked, "NEEDS_HUMAN", "missing: Are you willing to work night shifts? [question]")
        self.rec.hook = lambda job: (self.gate.wait(8), None)[1] if job["id"] in running else None
        for jid in running:
            self.auto(jid)
        self.assertTrue(wait_for(lambda: self.rec.active == 2))
        self.auto(normal)
        engine.requeue_answered(self.store, [(parked, [])])
        time.sleep(0.3)
        self.assertEqual(sorted(self.rec.order()), sorted(running),           # two workers: either may start first
                         "two same-vendor jobs run: the answered one waits, the normal one waits too")
        self.gate.set()
        self.assertTrue(engine.APPLY.wait_idle(10))
        self.assertEqual(self.rec.max_active, 2)
        self.assertEqual({self.status_of(j) for j in running + [normal, parked]}, {"SUBMITTED"})


class RestartTellsStartedFromWaiting(QueueBase):
    def test_a_job_that_was_running_is_retried_after_the_backoff_and_counts_as_an_attempt(self):
        jid = self.strong(1, COMPANIES[0], score=95)
        for _ in range(3):
            self.store.set_application(jid, "QUEUED", "waiting to start")
            self.store.add_application_event(jid, "server", "started", "started working on this application")
            self.assertEqual(engine.recover_interrupted(self.store), [jid])
        self.assertTrue(self.store.get_job(jid)["app_note"].startswith("interrupted"))
        far = "2999-01-01T00:00:00"
        self.assertEqual(self.store.apply_candidates(["greenhouse"], 10, retry_before="2000-01-01T00:00:00", max_attempts=3), [])
        self.assertEqual(self.store.apply_candidates(["greenhouse"], 10, retry_before=far, max_attempts=3), [],
                         "three attempts used: it is not started again and again on every launch")

    def test_a_job_that_only_waited_still_comes_back_at_once(self):
        jid = self.strong(1, COMPANIES[0], score=95)
        self.store.set_application(jid, "QUEUED", "waiting to start")
        engine.recover_interrupted(self.store)
        self.assertEqual(self.store.get_job(jid)["app_note"], "not started: jobwatch was closed or restarted")
        rows = self.store.apply_candidates(["greenhouse"], 10, retry_before="2000-01-01T00:00:00", max_attempts=3)
        self.assertEqual([r["id"] for r in rows], [jid])


class JobsInTheExtensionQueueKeepTheStartUpGrace(QueueBase):
    def test_a_job_the_extension_may_be_filling_is_not_taken_back_at_start_up_even_with_a_browser(self):
        engine.save_profile(self.auto_profile())
        pair_store(self.store)
        jid = self.strong(1, COMPANIES[0], score=95)
        self.store.set_application(jid, "QUEUED", engine.EXT_QUEUED_NOTE)
        ext_queue.add(self.store, jid)
        engine.ext_startup(self.store)
        self.assertEqual(ext_queue.list(self.store), [jid])
        self.assertEqual(self.rec.order(), [])
        with mock.patch.object(engine, "clock", lambda: engine.time.time() + engine.EXT_SILENT_S + 5):
            self.assertEqual(engine.reroute_ext_jobs(self.store), [jid])
        self.assertTrue(engine.APPLY.wait_idle(10))
        self.assertEqual(self.rec.order(), [jid])

    def test_a_new_job_does_not_wait_for_an_extension_nobody_has_heard(self):
        engine.save_profile(self.auto_profile())
        pair_store(self.store)
        engine.ext_startup(self.store)
        jid = self.strong(1, COMPANIES[0], score=95)
        self.assertEqual(engine.kick_auto_apply(self.store, wait=None)["queued"], 1)
        self.assertTrue(engine.APPLY.wait_idle(10))
        self.assertEqual((ext_queue.list(self.store), self.rec.order()), ([], [jid]))


class AnswersOnTheSingleJobFormMustBeComplete(QuestionQueueBase):
    def test_a_form_that_is_only_partly_answered_keeps_the_visible_window(self):
        jid = self.park(1, "Acme Corp", [NIGHT, TRAVEL], ext=False)
        status, _h, _b = self.post("/needs-you/%d" % jid, {"n": "2", "label_0": NIGHT[0], "kind_0": "select", "q_0": "Yes",
                                                          "label_1": TRAVEL[0], "kind_1": "select"})
        self.assertEqual(status, 303)
        self.assertEqual([(i, kw["auto_submit"], kw["origin"]) for i, kw in self.sent], [(jid, False, applyqueue.PERSON)])


class AnsweredLinkedInJobs(LaneBase):
    def test_an_answered_linkedin_job_goes_to_the_lane_first_even_when_the_apply_queue_is_full(self):
        self.on()
        jid = self.linkedin_job(5)
        self.store.set_application(jid, "NEEDS_HUMAN", "missing: Years of experience [question]")
        with mock.patch.object(engine, "AUTO_QUEUE_CAP", 0), mock.patch.object(engine.APPLY, "submit", return_value=True) as sub:
            res = engine.requeue_answered(self.store, [(jid, [])])
        self.assertEqual(res["queued"], [jid])
        self.assertEqual((sub.call_args.kwargs["priority"], sub.call_args.kwargs["origin"]), (True, "auto"))
