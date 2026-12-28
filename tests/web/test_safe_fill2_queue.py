"""The unattended pool re-reads practice mode and the trust setting right before the Submit click, drops a promoted vendor back
when an automatic run met a CAPTCHA, a code step or a form error after its Submit click, and holds (without using up any job's
attempts) while the browser will not start. Fake runners and the real preflight; no browser, no network, nothing is sent."""
from __future__ import annotations

import threading
from datetime import date

from jobwatch import applyqueue, engine
from jobwatch.apply import learned, runner
from jobwatch.db import STALE_QUEUED_NOTE

from tests.web.test_apply_breaker import BreakerBase
from tests.web.test_applyqueue import wait_for
from tests.web.test_learned_confirmation_queue import FORM, LearnedQueueBase


class PreSubmitRunner:
    """run_apply that fills, lets the test change a setting (`during`), asks pre_submit and only then "clicks" Submit."""

    def __init__(self, during=None, after_click=("SUBMITTED", "auto-submitted")):
        self.during, self.after_click = during, after_click
        self.clicks, self.lock = [], threading.Lock()

    def __call__(self, job, answers, *, auto_submit=False, on_event=lambda l, m: None, headless=False, unattended=False,
                 strict_captcha=False, should_stop=None, on_record=None, pre_submit=None):
        if on_record:
            on_record("opened", {"url": FORM})
        if not auto_submit:
            return "FILLED", "filled, not submitted; screenshot: /tmp/x.png"
        if self.during:
            self.during()
        held = pre_submit("Software Engineer application") if pre_submit else None
        if held:
            return held
        with self.lock:
            self.clicks.append(job["id"])
        if on_record:
            on_record("submitting", {"url": FORM})
        return self.after_click


class PreSubmitRecheck(LearnedQueueBase):
    def test_practice_switched_on_while_a_job_runs_stops_its_submit(self):
        r = PreSubmitRunner(during=lambda: engine.save_pacing(self.store, self.profile, rehearsal=1))
        self.apply.run_apply = r
        row = self.auto_run(self.strong(1, "Acme Corp"))
        self.assertEqual(r.clicks, [])
        self.assertEqual((row["app_status"], row["app_note"]), ("FILLED", engine.PRACTICE_NOTE))

    def test_practice_off_submits_as_usual(self):
        r = PreSubmitRunner()
        self.apply.run_apply = r
        jid = self.strong(1, "Acme Corp")
        self.assertEqual(self.auto_run(jid)["app_status"], "SUBMITTED")
        self.assertEqual(r.clicks, [jid])

    def test_trust_switched_off_while_a_promoted_vendor_runs_stops_its_submit(self):
        self.learn_breezy()
        self.trust(True)
        r = PreSubmitRunner(during=lambda: self.trust(False))
        self.apply.run_apply = r
        row = self.auto_run(self.strong(2, "Globex", source="breezy"))
        self.assertEqual(r.clicks, [])
        self.assertEqual(row["app_status"], "NEEDS_HUMAN")
        self.assertIn("Breezy waits for you to submit", row["app_note"])

    def test_trust_still_on_submits_the_promoted_vendor(self):
        self.learn_breezy()
        self.trust(True)
        r = PreSubmitRunner()
        self.apply.run_apply = r
        jid = self.strong(2, "Globex", source="breezy")
        self.assertEqual(self.auto_run(jid)["app_status"], "SUBMITTED")
        self.assertEqual(r.clicks, [jid])


class DropBackAfterSubmit(LearnedQueueBase):
    def test_a_captcha_code_or_form_error_after_submit_drops_the_vendor_back(self):
        for n, result in enumerate((
                ("NEEDS_HUMAN", "missing: a CAPTCHA challenge showed after Submit; open the posting and finish the application "
                                "yourself [captcha]"),
                ("NEEDS_HUMAN", "missing: an emailed security code step showed after Submit; open the posting and finish the "
                                "application yourself [code]"),
                ("NEEDS_HUMAN", "submit not confirmed: the form shows an error after Submit (fix the errors); check the "
                                "browser/screenshot: /tmp/x.png"))):
            with self.subTest(result=result[1][:40]):
                self.store.set_setting(learned.DEMOTED_PREFIX + "breezy", None)
                self.by_hand(self.strong(10 + 2 * n, "Firm %d" % n, source="breezy"))
                self.trust(True)
                self.assertTrue(learned.promoted_on("breezy"))
                self.apply.run_apply = PreSubmitRunner(after_click=result)
                row = self.auto_run(self.strong(11 + 2 * n, "Other %d" % n, source="breezy"))
                self.apply.run_apply = self.runner
                self.assertEqual(row["app_status"], "NEEDS_HUMAN")
                self.assertEqual(self.store.get_setting(learned.DEMOTED_PREFIX + "breezy"), date.today().isoformat())
                self.assertEqual(runner.preflight({"source": "breezy"})[0], "assist")
                self.assertTrue(any("after Submit an automatic application there showed a CAPTCHA" in m for m in self.events()))

    def test_a_hold_before_the_click_does_not_drop_the_vendor_back(self):
        self.learn_breezy()
        self.trust(True)
        self.apply.run_apply = PreSubmitRunner(after_click=("SUBMITTED", "auto-submitted"),
                                               during=lambda: self.store.set_setting("rehearsal", 1))
        row = self.auto_run(self.strong(2, "Globex", source="breezy"))
        self.assertEqual(row["app_status"], "FILLED")
        self.assertFalse(self.store.get_setting(learned.DEMOTED_PREFIX + "breezy"))


LAUNCH = ("NO_BROWSER", "could not start Chrome/Chromium (boom: the profile is in use). Close any other jobwatch browser window, "
                        "install Chrome, or run: python -m playwright install chromium")
HOLD = ("jobwatch could not start Chrome: boom: the profile is in use; applying waits and tries one job again every 5 minutes.")


class BrowserWillNotStart(BreakerBase):
    def latest(self, jid):
        return self.store.application_history(jid, 1)[0]

    def test_three_failed_starts_hold_the_lane_without_using_attempts(self):
        ids = self.jobs(5, result=LAUNCH)
        self.queue(ids)
        self.assertTrue(wait_for(lambda: self.hold() == HOLD))
        self.assertEqual(self.rec.order(), ids[:3])
        for jid in ids[:3]:
            self.assertEqual((self.latest(jid)["status"], self.latest(jid)["note"]), ("ERROR", STALE_QUEUED_NOTE))
        self.assertEqual([self.status_of(j) for j in ids[3:]], ["QUEUED", "QUEUED"])
        self.assertEqual(engine.APPLY.breakers(), {})
        warns = lambda: [e["message"] for e in self.store.recent_events(200) if e["message"] == HOLD]
        self.assertEqual(len(warns()), 1)

        self.t += applyqueue.LAUNCH_RETRY_S + 1            # one job tries again; it fails: still held, said only once
        engine.APPLY.poke()
        self.assertTrue(wait_for(lambda: len(self.rec.order()) == 4))
        self.assertTrue(wait_for(lambda: self.latest(ids[3])["note"] == STALE_QUEUED_NOTE))
        self.assertEqual(self.status_of(ids[4]), "QUEUED")
        self.assertTrue(wait_for(lambda: self.hold() == HOLD))
        self.assertEqual(len(warns()), 1)

        self.plan[ids[4]] = None                           # the browser starts again: the lane goes on
        self.t += applyqueue.LAUNCH_RETRY_S + 1
        engine.APPLY.poke()
        self.assertTrue(wait_for(lambda: self.status_of(ids[4]) == "SUBMITTED"))
        self.assertTrue(wait_for(lambda: self.hold() == ""))

    def test_two_failed_starts_do_not_hold(self):
        bad, good = self.jobs(2, result=LAUNCH), self.jobs(1)
        self.queue(bad + good)
        self.assertTrue(wait_for(lambda: self.status_of(good[0]) == "SUBMITTED"))
        self.assertEqual(self.hold(), "")

    def test_the_constants(self):
        self.assertEqual((applyqueue.LAUNCH_FAILS, applyqueue.LAUNCH_RETRY_S), (3, 300))
