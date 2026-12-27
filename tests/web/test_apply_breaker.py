"""The vendor circuit breaker of the unattended apply lane: BREAKER_FAILS runs in a row that end ERROR pause that vendor's waiting
jobs for BREAKER_HOLD_S while the other vendors go on, then exactly one probe job decides whether the vendor resumes. Fake apply
API and fake clock; no browser, no network, nothing is submitted anywhere. Fictional companies only."""
from __future__ import annotations

import json
import unittest
from datetime import datetime
from unittest import mock

from jobwatch import applyqueue, engine
from jobwatch.web.routes import dashboard as dash_route

from tests.web.helpers import WebBase
from tests.web.test_applyqueue import QueueBase, ago, wait_for

FAIL = ("ERROR", "the application form did not load (posting closed or page changed); screenshot: /tmp/form.png")
GREENHOUSE_TEXT = "Applications to Greenhouse failed 5 times in a row and are paused for 30 min. Other sites keep going."


class BreakerBase(QueueBase):
    """One worker, Auto mode, a fake clock, no refill pass; every job gets the same score, so jobs run in the order they were made."""

    def setUp(self):
        super().setUp()
        engine.save_profile(self.auto_profile(cap=500))
        self.store.set_setting("apply_workers", 1)
        self.t = datetime.now().timestamp()
        self.posted = ago(2)
        self.n = 0
        self.plan = {}                                    # job id -> the (status, note) its run returns
        self.rec.hook = lambda job: self.plan.get(job["id"])
        for target, name, value in ((engine, "clock", lambda: self.t), (engine, "refill_queue", lambda store, lane: {})):
            patch = mock.patch.object(target, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.assertEqual(engine.APPLY.breakers(), {})

    def jobs(self, n, source="greenhouse", result=None):
        out = []
        for _ in range(n):
            self.n += 1
            jid = self.strong(self.n, "Firm %d" % self.n, source=source, posted=self.posted)
            if result:
                self.plan[jid] = result
            out.append(jid)
        return out

    def queue(self, ids):
        self.assertTrue(all(self.auto(j) for j in ids))

    def hold(self):
        return engine.APPLY.status()["lanes"]["unattended"]["hold"]

    def open_breaker(self, source="greenhouse", waiting=1):
        """Five failures in a row on `source`, then `waiting` more jobs of it that stay queued; -> (failed ids, waiting ids)."""
        bad = self.jobs(applyqueue.BREAKER_FAILS, source, FAIL)
        late = self.jobs(waiting, source)
        self.queue(bad + late)
        self.assertTrue(wait_for(lambda: engine.APPLY.breakers().get(source, {}).get("until", 0) > self.t))
        self.assertTrue(wait_for(lambda: "Applications to %s failed" % source.title() in self.hold()))
        return bad, late


class Constants(unittest.TestCase):
    def test_five_failures_and_thirty_minutes(self):
        self.assertEqual((applyqueue.BREAKER_FAILS, applyqueue.BREAKER_HOLD_S), (5, 30 * 60))


class Opening(BreakerBase):
    def test_five_failures_in_a_row_pause_the_vendor_and_the_other_vendor_goes_on(self):
        bad = self.jobs(6, "greenhouse", FAIL)
        other = self.jobs(1, "ashby")
        self.queue(bad + other)
        self.assertTrue(wait_for(lambda: self.status_of(other[0]) == "SUBMITTED"))
        self.assertEqual(self.rec.order(), bad[:5] + other, "the sixth Greenhouse job did not start; the Ashby one did")
        self.assertEqual([self.status_of(j) for j in bad[:5]], ["ERROR"] * 5)
        self.assertEqual(self.status_of(bad[5]), "QUEUED")
        self.assertEqual(engine.APPLY.breakers(), {"greenhouse": {"fails": 5, "until": self.t + applyqueue.BREAKER_HOLD_S}})

    def test_four_failures_do_not_open_it(self):
        bad = self.jobs(4, "greenhouse", FAIL)
        last = self.jobs(1)
        self.queue(bad + last)
        self.assertTrue(engine.APPLY.wait_idle(10))
        self.assertEqual(self.rec.order(), bad + last)
        self.assertEqual(self.status_of(last[0]), "SUBMITTED")
        self.assertEqual(engine.APPLY.breakers(), {})

    def test_vendors_are_counted_apart(self):
        a, b = self.jobs(3, "greenhouse", FAIL), self.jobs(3, "ashby", FAIL)
        late = self.jobs(1, "greenhouse") + self.jobs(1, "ashby")
        self.queue(a + b + late)
        self.assertTrue(engine.APPLY.wait_idle(10))
        self.assertEqual(self.rec.order(), a + b + late)
        self.assertEqual(engine.APPLY.breakers(), {})
        self.assertEqual(self.status_of(late[0]), "SUBMITTED")

    def test_paused_jobs_stay_queued_and_are_not_released_as_orphans(self):
        bad, late = self.open_breaker(waiting=3)
        self.assertEqual([self.status_of(j) for j in late], ["QUEUED"] * 3)
        self.assertEqual(engine.APPLY.release_orphans(self.store), [])
        self.assertEqual(engine.recover_interrupted(self.store), [])
        self.assertTrue(set(late) <= engine.APPLY.live_ids())
        lane = engine.APPLY.status()["lanes"]["unattended"]
        self.assertEqual((lane["queued"], lane["running"]), (3, 0))
        self.assertEqual(self.rec.order(), bad)

    def test_a_paused_vendor_does_not_use_up_the_lookahead(self):
        bad, late = self.open_breaker(waiting=applyqueue.LOOKAHEAD + 10)
        other = self.jobs(1, "ashby")
        self.queue(other)
        self.assertTrue(wait_for(lambda: self.status_of(other[0]) == "SUBMITTED"))
        self.assertEqual(self.rec.order(), bad + other)
        self.assertEqual({self.status_of(j) for j in late}, {"QUEUED"})

    def test_a_job_you_answered_is_held_too(self):
        bad = self.jobs(5, "greenhouse", FAIL)
        mine = self.jobs(1)
        self.queue(bad)
        self.assertTrue(wait_for(lambda: engine.APPLY.breakers().get("greenhouse", {}).get("until", 0) > self.t))
        self.assertTrue(engine.APPLY.submit(self.store, mine[0], auto_submit=True, origin="answered", priority=True))
        self.assertTrue(wait_for(lambda: "Applications to Greenhouse" in self.hold()))
        self.assertEqual((self.status_of(mine[0]), self.rec.order()), ("QUEUED", bad))


class NotFailures(BreakerBase):
    def test_a_success_resets_the_count(self):
        for status, note in (("SUBMITTED", "auto-submitted"), ("UNCONFIRMED", "no confirmation"), ("FILLED", "form filled")):
            with self.subTest(status=status):
                source = "vendor-" + status.lower()
                first, ok, second = self.jobs(4, source, FAIL), self.jobs(1, source, (status, note)), self.jobs(4, source, FAIL)
                self.queue(first + ok + second)
                self.assertTrue(engine.APPLY.wait_idle(10))
                self.assertEqual(self.rec.order()[-9:], first + ok + second)
                self.assertEqual(engine.APPLY.breakers()[source], {"fails": 4, "until": 0}, "four since the success, not eight")
                last = self.jobs(1, source)
                self.queue(last)
                self.assertTrue(engine.APPLY.wait_idle(10))
                self.assertEqual((self.status_of(last[0]), engine.APPLY.breakers().get(source)), ("SUBMITTED", None))

    def test_a_question_for_you_or_a_skipped_job_is_not_a_failure(self):
        for status, note in (("NEEDS_HUMAN", "missing: a question [unknown question]"), ("SKIPPED", "not one jobwatch fills")):
            with self.subTest(status=status):
                source = "vendor-" + status.lower()
                ids = self.jobs(8, source, (status, note))
                self.queue(ids)
                self.assertTrue(engine.APPLY.wait_idle(10))
                self.assertEqual(self.rec.order()[-8:], ids, "all eight ran")
                self.assertEqual(engine.APPLY.breakers().get(source), None)

    def test_they_neither_count_nor_reset(self):
        fails = self.jobs(3, "greenhouse", FAIL)
        quiet = self.jobs(2, "greenhouse", ("NEEDS_HUMAN", "missing: a question [unknown question]")) \
            + self.jobs(2, "greenhouse", ("SKIPPED", "not one jobwatch fills"))
        self.queue(fails + quiet)
        self.assertTrue(engine.APPLY.wait_idle(10))
        self.assertEqual(engine.APPLY.breakers(), {"greenhouse": {"fails": 3, "until": 0}})
        more = self.jobs(2, "greenhouse", FAIL)
        late = self.jobs(1)
        self.queue(more + late)
        self.assertTrue(wait_for(lambda: engine.APPLY.breakers()["greenhouse"]["until"] > self.t))
        self.assertTrue(wait_for(lambda: "Applications to Greenhouse" in self.hold()))
        self.assertEqual(self.status_of(late[0]), "QUEUED")

    def test_a_form_that_never_answers_counts(self):
        self.addCleanup(setattr, engine.APPLY, "job_timeout_s", engine.APPLY.job_timeout_s)
        engine.APPLY.job_timeout_s = 0.1
        self.rec.hook = lambda job: self.gate.wait(5) and None
        ids = self.jobs(5, "greenhouse")
        self.queue(ids)
        self.assertTrue(wait_for(lambda: engine.APPLY.breakers().get("greenhouse", {}).get("until", 0) > self.t, 10))
        self.assertEqual(self.store.application_history(ids[4], 1)[0]["status"], "ERROR")
        self.assertIn("stopped after", self.store.application_history(ids[4], 1)[0]["note"])


SITE_NOTES = ("could not read the application form: URLError: <urlopen error timed out>",
              "could not read the form: HTTPError",
              "the application form did not load (posting closed or page changed); screenshot: /tmp/form.png",
              "stopped after 5 min without finishing (the page did not respond)",
              "stopped: the apply watchdog gave up on this job (the page did not respond in time)",
              "TimeoutError: Page.goto: Timeout 60000ms exceeded.",
              "TargetClosedError: Target page, context or browser has been closed",
              "Error: Page.goto: net::ERR_NAME_NOT_RESOLVED at https://jobs.example.com/")
OUR_NOTES = ("RuntimeError: boom", "AttributeError: 'NoneType' object has no attribute 'locator'", "KeyError: 'id'",
             "PermissionError: [Errno 13] Permission denied", "OperationalError: database is locked",
             "ValueError: not enough values to unpack", "not started: applying was stopped", "Chrome crashed", "")


class OnlyTheSitesFailuresCount(BreakerBase):
    def test_an_exception_in_jobwatch_itself_never_counts(self):
        def crash(job):
            raise RuntimeError("boom")

        self.rec.hook = crash
        ids = self.jobs(8, "greenhouse")
        self.queue(ids)
        self.assertTrue(engine.APPLY.wait_idle(10))
        self.assertEqual([self.status_of(j) for j in ids], ["ERROR"] * 8)
        self.assertEqual(self.store.application_history(ids[0], 1)[0]["note"], "RuntimeError: boom")
        self.assertEqual(engine.APPLY.breakers(), {}, "eight local crashes paused nobody")
        self.assertEqual(self.hold(), "")

    def test_the_notes_of_a_failure_on_the_site_side_count(self):
        for i, note in enumerate(SITE_NOTES):
            with self.subTest(note=note):
                source = "vendor-%d" % i
                self.queue(self.jobs(applyqueue.BREAKER_FAILS, source, ("ERROR", note)))
                self.assertTrue(engine.APPLY.wait_idle(10))
                self.assertEqual(engine.APPLY.breakers()[source]["fails"], applyqueue.BREAKER_FAILS)

    def test_the_notes_of_a_fault_of_ours_do_not(self):
        for i, note in enumerate(OUR_NOTES):
            with self.subTest(note=note):
                source = "vendor-%d" % i
                self.queue(self.jobs(applyqueue.BREAKER_FAILS + 1, source, ("ERROR", note)))
                self.assertTrue(engine.APPLY.wait_idle(10))
                self.assertNotIn(source, engine.APPLY.breakers())

    def test_it_is_the_latest_row_of_this_run_that_counts(self):
        jid = self.jobs(1)[0]
        self.assertEqual(applyqueue._counted_result(self.store, jid), "")
        for status, note, want in (("SUBMITTED", "auto-submitted", "SUBMITTED"), ("NEEDS_HUMAN", "missing: x", "NEEDS_HUMAN"),
                                   ("ERROR", SITE_NOTES[2], "ERROR"), ("ERROR", "KeyError: 'x'", ""), ("NO_BROWSER", "no", "NO_BROWSER")):
            self.store.set_application(jid, status, note)
            self.assertEqual(applyqueue._counted_result(self.store, jid), want, (status, note))

    def test_a_probe_that_dies_of_our_own_fault_gives_no_verdict_and_the_next_job_tries(self):
        bad, late = self.open_breaker(waiting=2)
        self.plan[late[0]] = ("ERROR", "RuntimeError: boom")
        self.t += applyqueue.BREAKER_HOLD_S + 1
        engine.APPLY.poke()
        self.assertTrue(wait_for(lambda: self.status_of(late[0]) == "ERROR"))
        self.assertTrue(wait_for(lambda: self.status_of(late[1]) == "SUBMITTED"))
        self.assertEqual(engine.APPLY.breakers(), {})


class ProbeAfterTheHold(BreakerBase):
    def setUp(self):
        super().setUp()
        engine.APPLY.cap_poll_s = 60.0              # only poke() (or a probe finishing) re-evaluates, never the poll

    def probe_phase(self, waiting, probe_result):
        """Open the breaker with `waiting` jobs queued, let the hold pass with three workers ready; -> (failed, waiting ids)."""
        bad, late = self.open_breaker(waiting=waiting)
        self.plan[late[0]] = probe_result
        self.rec.hook = lambda job: (self.gate.wait(5), self.plan.get(job["id"]))[1]
        self.gate.clear()
        self.store.set_setting("apply_workers", 3)
        engine.APPLY.set_workers(3)
        self.t += applyqueue.BREAKER_HOLD_S - 60
        engine.APPLY.poke()
        self.assertTrue(wait_for(lambda: "are paused for 1 min" in self.hold()))
        self.assertEqual(self.rec.order(), bad, "still paused one minute before the end")
        self.assertEqual(engine.APPLY.paused_vendors(), {"greenhouse"})
        self.t += 61
        engine.APPLY.poke()
        self.assertTrue(wait_for(lambda: self.hold() == applyqueue.VENDOR_REASON))
        self.assertEqual(engine.APPLY.paused_vendors(), {"greenhouse"}, "its probe is running")
        return bad, late

    def test_exactly_one_job_goes_through_and_a_success_closes_the_breaker(self):
        bad, late = self.probe_phase(4, ("SUBMITTED", "auto-submitted"))
        self.assertTrue(wait_for(lambda: self.rec.active == 1))
        self.assertEqual(self.rec.order(), bad + late[:1], "one probe, not three")
        self.assertEqual([self.status_of(j) for j in late[1:]], ["QUEUED"] * 3)
        self.assertEqual(engine.APPLY.breakers()["greenhouse"], {"fails": 5, "until": 0})
        self.gate.set()
        self.assertTrue(engine.APPLY.wait_idle(10))
        self.assertEqual(engine.APPLY.breakers(), {})
        self.assertEqual(sorted(self.rec.order()), sorted(bad + late))
        self.assertEqual([self.status_of(j) for j in late], ["SUBMITTED"] * 4)

    def test_a_failed_probe_pauses_the_vendor_for_another_hold(self):
        bad, late = self.probe_phase(3, FAIL)
        self.assertTrue(wait_for(lambda: self.rec.active == 1))
        self.assertEqual(self.rec.order(), bad + late[:1])
        self.gate.set()
        self.assertTrue(wait_for(lambda: engine.APPLY.breakers().get("greenhouse", {}).get("until", 0) > self.t))
        self.assertEqual(engine.APPLY.breakers(), {"greenhouse": {"fails": 6, "until": self.t + applyqueue.BREAKER_HOLD_S}})
        self.assertTrue(wait_for(lambda: self.hold() == GREENHOUSE_TEXT.replace("failed 5", "failed 6")))
        self.assertEqual([self.status_of(j) for j in late], ["ERROR", "QUEUED", "QUEUED"])
        self.assertEqual(self.rec.order(), bad + late[:1])
        self.t += applyqueue.BREAKER_HOLD_S + 1
        engine.APPLY.poke()
        self.assertTrue(wait_for(lambda: self.status_of(late[1]) == "SUBMITTED"))
        self.assertTrue(engine.APPLY.wait_idle(10))
        self.assertEqual(engine.APPLY.breakers(), {})
        self.assertEqual(self.rec.order(), bad + late[:1] + late[1:], "one probe, it succeeded, the rest followed")

    def test_a_probe_that_ends_without_a_verdict_lets_the_next_job_try(self):
        bad, late = self.probe_phase(3, ("NEEDS_HUMAN", "missing: a question [unknown question]"))
        self.assertTrue(wait_for(lambda: self.rec.active == 1))
        self.gate.set()
        self.assertTrue(engine.APPLY.wait_idle(10))
        self.assertEqual(self.status_of(late[0]), "NEEDS_HUMAN")
        self.assertEqual(self.rec.order(), bad + late)
        self.assertEqual(engine.APPLY.breakers(), {})


class AFullQueue(BreakerBase):
    """A paused vendor's waiting jobs must not use up the 50 places the other vendors' jobs need."""

    def setUp(self):
        super().setUp()
        checklist = mock.patch.object(engine, "setup_checklist", return_value=[])
        checklist.start()
        self.addCleanup(checklist.stop)

    def test_vendor_b_is_queued_and_runs_while_vendor_a_fills_fifty_places(self):
        bad, late = self.open_breaker(waiting=engine.AUTO_QUEUE_CAP)
        self.assertEqual(engine.APPLY.status()["lanes"]["unattended"]["queued"], engine.AUTO_QUEUE_CAP)
        self.assertEqual((engine.APPLY.lane_load("unattended"), engine.APPLY.paused_vendors()), (0, {"greenhouse"}))
        other, more = self.jobs(8, "ashby"), self.jobs(6, "greenhouse")
        r = engine.kick_auto_apply(self.store, wait=None)
        self.assertEqual(r["queued"], 8, r)
        self.assertTrue(wait_for(lambda: {self.status_of(j) for j in other} == {"SUBMITTED"}))
        self.assertEqual(self.rec.order(), bad + other)
        self.assertEqual([self.status_of(j) for j in more], [""] * 6, "no new job of the paused site was queued")
        self.assertEqual({self.status_of(j) for j in late}, {"QUEUED"})
        self.assertEqual(engine.APPLY.lane_load("unattended"), 0)

    def test_without_the_breaker_fifty_waiting_jobs_do_fill_the_queue(self):
        late = self.jobs(engine.AUTO_QUEUE_CAP, "greenhouse")
        engine.APPLY.cap_poll_s = 60.0
        self.rec.hook = lambda job: self.gate.wait(5) and None
        self.queue(late)
        self.assertEqual(engine.APPLY.lane_load("unattended"), engine.AUTO_QUEUE_CAP)
        other = self.jobs(2, "ashby")
        self.assertEqual(engine.kick_auto_apply(self.store, wait=None)["queued"], 0)
        self.assertEqual([self.status_of(j) for j in other], [""] * 2)

    def test_a_job_that_failed_is_not_queued_again_while_its_site_is_paused(self):
        bad, late = self.open_breaker(waiting=2)
        other = self.jobs(2, "ashby")
        self.t += 700                                        # past the retry backoff, inside the pause
        r = engine.kick_auto_apply(self.store, wait=None)
        self.assertEqual(r["queued"], 2, r)
        self.assertTrue(wait_for(lambda: {self.status_of(j) for j in other} == {"SUBMITTED"}))
        self.assertEqual([self.status_of(j) for j in bad], ["ERROR"] * 5)
        self.t += applyqueue.BREAKER_HOLD_S                   # the pause is over: they are candidates again
        self.assertEqual(engine.kick_auto_apply(self.store, wait=None)["queued"], 5)

    def test_when_only_the_paused_site_has_candidates_the_pass_says_so(self):
        self.open_breaker(waiting=1)
        self.jobs(3, "greenhouse")
        r = engine.kick_auto_apply(self.store, wait=None)
        self.assertEqual(r["queued"], 0)
        self.assertIn("3 job(s) wait because applications to their site keep failing", r["reason"])
        self.assertEqual(self.store.get_setting(engine.LAST_KICK_KEY)["reason"], r["reason"])

    def test_review_mode_does_not_look_at_breakers(self):
        self.open_breaker(waiting=1)
        self.rec.result = ("FILLED", "form filled")
        more = self.jobs(2, "greenhouse")
        r = engine.kick_auto_apply(self.store, self.auto_profile(mode="review"), wait=None)
        self.assertEqual(r["queued"], 2, r)
        self.assertTrue(wait_for(lambda: {self.status_of(j) for j in more} == {"FILLED"}))


class PausedWhileItWaited(BreakerBase):
    def test_a_job_picked_before_its_vendor_was_paused_goes_back_when_its_pause_ends(self):
        first, target = self.jobs(1, "ashby"), self.jobs(1, "greenhouse")

        def sleeping(wait):
            self.slept.append(wait)
            if len(self.slept) == 1:
                with engine.APPLY._lock:
                    for i in range(applyqueue.BREAKER_FAILS):
                        engine.APPLY._note_locked("greenhouse", 900 + i, "ERROR", self.t)

        engine.APPLY.sleep = sleeping
        self.queue(first + target)
        self.assertTrue(wait_for(lambda: self.status_of(first[0]) == "SUBMITTED"))
        self.assertTrue(wait_for(lambda: self.hold() == GREENHOUSE_TEXT))
        self.assertEqual((self.rec.order(), self.status_of(target[0])), (first, "QUEUED"), "picked, paused, not started")
        lane = engine.APPLY.status()["lanes"]["unattended"]
        self.assertEqual((lane["queued"], lane["running"], engine.APPLY.status()["workers"]), (1, 0, []))
        self.assertEqual(engine.APPLY.release_orphans(self.store), [])
        self.t += applyqueue.BREAKER_HOLD_S + 1
        engine.APPLY.poke()
        self.assertTrue(engine.APPLY.wait_idle(10))
        self.assertEqual((self.rec.order(), self.status_of(target[0])), (first + target, "SUBMITTED"))
        self.assertEqual(engine.APPLY.breakers(), {})


class Probe(unittest.TestCase):
    def test_putting_a_job_back_frees_its_slot_and_its_place_as_probe(self):
        w = applyqueue.ApplyWorker()
        entry = ((1, 0), 0, ("store", 7, True, [], "auto"))
        with w._lock:
            w._vendor[7] = "v"
            w._breakers["v"] = {"fails": 5, "until": 0.0, "probe": 7}
            w._slots["unattended-1"] = {"lane": "unattended"}
            w._put_back_locked(entry, "unattended-1", "why")
        self.assertEqual((w._heap, w._slots, w._breakers["v"]["probe"], w._hold), ([entry], {}, None, "why"))


class SayingIt(BreakerBase):
    def test_the_hold_is_the_sentence_from_the_brief(self):
        self.open_breaker()
        self.assertEqual(self.hold(), GREENHOUSE_TEXT)

    def test_it_counts_down(self):
        self.open_breaker()
        self.t += 10 * 60
        self.assertEqual(engine.APPLY.status()["lanes"]["unattended"]["breakers"][0]["text"],
                         "Applications to Greenhouse failed 5 times in a row and are paused for 20 min.")

    def test_two_vendors_are_joined_with_one_closing_sentence(self):
        self.open_breaker("greenhouse")
        bad = self.jobs(5, "ashby", FAIL)
        late = self.jobs(1, "ashby")
        self.queue(bad + late)
        self.assertTrue(wait_for(lambda: len(engine.APPLY.breakers()) == 2 and all(b["until"] for b in engine.APPLY.breakers().values())))
        want = ("Applications to Greenhouse failed 5 times in a row and are paused for 30 min. "
                "Applications to Ashby failed 5 times in a row and are paused for 30 min. Other sites keep going.")
        self.assertTrue(wait_for(lambda: self.hold() == want), self.hold())

    def test_the_hold_names_the_paused_vendor_while_another_vendor_still_runs(self):
        self.open_breaker()
        self.rec.hook = lambda job: self.gate.wait(5) and None
        other = self.jobs(1, "ashby")
        self.queue(other)
        self.assertTrue(wait_for(lambda: self.rec.active == 1))
        self.assertEqual(self.hold(), GREENHOUSE_TEXT)

    def test_nothing_is_said_without_waiting_jobs_of_the_paused_vendor(self):
        bad = self.jobs(5, "greenhouse", FAIL)
        self.queue(bad)
        self.assertTrue(engine.APPLY.wait_idle(10))
        self.assertEqual(self.hold(), "")
        self.assertEqual(len(engine.APPLY.status()["lanes"]["unattended"]["breakers"]), 1)

    def test_stopping_clears_it(self):
        self.open_breaker()
        engine.APPLY.stop(5)
        self.assertEqual((engine.APPLY.breakers(), engine.APPLY.status()["lanes"]["unattended"]["breakers"]), ({}, []))


class OnThePages(BreakerBase, WebBase):
    def setUp(self):
        super().setUp()
        checklist = mock.patch.object(engine, "setup_checklist", return_value=[])
        checklist.start()
        self.addCleanup(checklist.stop)

    def test_status_api_status_lines_and_pages_carry_it(self):
        self.open_breaker()
        applying = json.loads(self.get("/api/status")[2])["applying"]
        self.assertEqual(applying["hold"], GREENHOUSE_TEXT)
        self.assertEqual([(b["vendor"], b["label"], b["fails"], b["until"]) for b in applying["breakers"]],
                         [("greenhouse", "Greenhouse", 5, self.t + applyqueue.BREAKER_HOLD_S)])
        self.assertEqual(applying["breakers"][0]["text"], GREENHOUSE_TEXT.replace(" Other sites keep going.", ""))
        self.assertEqual(engine.queue_blockers(self.store), {"code": "hold", "text": GREENHOUSE_TEXT})
        self.assertEqual(dash_route.build(self.app, engine.load_profile()).apply.hold, GREENHOUSE_TEXT)
        for path in ("/", "/applications", "/needs-you"):
            status, _h, body = self.get(path)
            self.assertEqual(status, 200, path)
            self.assertIn(GREENHOUSE_TEXT, body, path)

    def test_nothing_is_said_when_no_breaker_is_open(self):
        applying = json.loads(self.get("/api/status")[2])["applying"]
        self.assertEqual((applying["hold"], applying["breakers"]), ("", []))


class TheAssistLaneIsNeverHeld(BreakerBase):
    def test_a_job_you_start_runs_while_its_vendor_is_paused_and_does_not_count(self):
        self.rec.result = ("FILLED", "form filled")
        self.open_breaker()
        mine = self.jobs(2)
        self.plan[mine[1]] = FAIL
        self.assertTrue(engine.APPLY.submit(self.store, mine[0], auto_submit=False, origin="ui"))
        self.assertTrue(wait_for(lambda: self.status_of(mine[0]) == "FILLED"))
        self.assertTrue(engine.APPLY.submit(self.store, mine[1], auto_submit=True, origin="ui"))
        self.assertTrue(wait_for(lambda: self.status_of(mine[1]) == "ERROR"))
        calls = [c for c in self.rec.calls if c["job_id"] in mine]
        self.assertTrue(calls and all(not c["unattended"] and c["thread"] == "jobwatch-apply" for c in calls))
        self.assertEqual(engine.APPLY.breakers(), {"greenhouse": {"fails": 5, "until": self.t + applyqueue.BREAKER_HOLD_S}},
                         "the assist lane's ERROR is not counted, its success does not close the breaker")

    def test_review_mode_is_not_held(self):
        self.open_breaker()
        self.rec.result = ("FILLED", "form filled")
        ids = self.jobs(2)
        with mock.patch.object(engine, "setup_checklist", return_value=[]):
            r = engine.kick_auto_apply(self.store, self.auto_profile(mode="review"), wait=None)
        self.assertEqual(r["queued"], 2, r)
        self.assertTrue(wait_for(lambda: {self.status_of(j) for j in ids} == {"FILLED"}))


class StateMachine(unittest.TestCase):
    """The counting rules on their own, without a queue."""

    def setUp(self):
        self.w = applyqueue.ApplyWorker()

    def note(self, vendor, job, status, now=1000.0):
        with self.w._lock:
            self.w._note_locked(vendor, job, status, now)

    def state(self, vendor="v"):
        return self.w._breakers.get(vendor)

    def test_only_error_counts_and_only_the_three_successes_reset(self):
        for status in ("NEEDS_HUMAN", "SKIPPED", "NO_BROWSER", "QUEUED", "NOT_INTERESTED", ""):
            self.note("v", 1, status)
        self.assertIsNone(self.state())
        for i in range(3):
            self.note("v", i, "ERROR")
        for status in ("NEEDS_HUMAN", "SKIPPED", "NO_BROWSER", "QUEUED", "NOT_INTERESTED", ""):
            self.note("v", 9, status)
            self.assertEqual(self.state()["fails"], 3, status)
        for status in ("SUBMITTED", "UNCONFIRMED", "FILLED"):
            self.note("v", 9, status)
            self.assertIsNone(self.state(), status)
            for i in range(3):
                self.note("v", i, "ERROR")

    def test_the_fifth_failure_opens_it_for_the_hold(self):
        for i in range(4):
            self.note("v", i, "ERROR", 1000.0 + i)
        self.assertEqual(self.state()["until"], 0.0)
        self.note("v", 4, "ERROR", 2000.0)
        self.assertEqual((self.state()["fails"], self.state()["until"]), (5, 2000.0 + applyqueue.BREAKER_HOLD_S))

    def test_a_job_that_was_already_running_does_not_extend_the_pause(self):
        for i in range(5):
            self.note("v", i, "ERROR", 1000.0)
        self.note("v", 99, "ERROR", 1500.0)
        self.assertEqual((self.state()["fails"], self.state()["until"]), (6, 1000.0 + applyqueue.BREAKER_HOLD_S))

    def test_the_probe_decides(self):
        for i in range(5):
            self.note("v", i, "ERROR", 1000.0)
        later = 1000.0 + applyqueue.BREAKER_HOLD_S + 1
        self.state()["probe"] = 77
        self.note("v", 5, "NEEDS_HUMAN", later)
        self.assertEqual(self.state()["probe"], 77, "another job ending does not free the probe's place")
        self.note("v", 77, "ERROR", later)
        self.assertEqual((self.state()["probe"], self.state()["fails"], self.state()["until"]),
                         (None, 6, later + applyqueue.BREAKER_HOLD_S))
        self.state()["probe"] = 78
        before = dict(self.state())
        self.note("v", 78, "NEEDS_HUMAN", later + 5)
        self.assertEqual(self.state(), dict(before, probe=None), "no verdict: the next job may try")
        self.state()["probe"] = 79
        self.note("v", 79, "SUBMITTED", later + 6)
        self.assertIsNone(self.state())

    def test_vendors_are_independent_and_an_empty_vendor_is_ignored(self):
        for i in range(5):
            self.note("a", i, "ERROR")
            self.note("", i, "ERROR")
        self.assertEqual((self.state("a")["fails"], self.state("b"), self.w._breakers.get("")), (5, None, None))

    def test_paused_means_open_or_a_probe_in_flight(self):
        for i in range(5):
            self.note("v", i, "ERROR", 1000.0)
        until = 1000.0 + applyqueue.BREAKER_HOLD_S
        with self.w._lock:
            self.assertTrue(self.w._paused_locked("v", until - 1))
            self.assertFalse(self.w._paused_locked("v", until + 1), "half-open: one job may try")
            self.state()["probe"] = 5
            self.assertTrue(self.w._paused_locked("v", until + 1), "the probe is running: no second one")
            self.assertFalse(self.w._paused_locked("other", until - 1))
            self.assertFalse(self.w._paused_locked("", until - 1))


if __name__ == "__main__":
    unittest.main()
