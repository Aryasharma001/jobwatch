"""Learned confirmations through the apply queue and the engine: an application the person completed by hand teaches the vendor's
confirmation, the owner's trust setting (pacing `trust_seen_vendors`, off by default) promotes Workable, Breezy and Jobvite only,
the first automatic application is a probe (one at a time, a plain event), and an automatic run that ends UNCONFIRMED drops the
vendor back to assist. Fake runner and fake apply API with the real preflight; no browser, no network, nothing is sent."""
from __future__ import annotations

import threading
from datetime import date, timedelta
from types import SimpleNamespace

from jobwatch import engine
from jobwatch.apply import learned, runner
from jobwatch.models import Profile

from tests.web.test_applyqueue import QueueBase, wait_for

FORM = "https://acme.breezy.hr/p/0c0000000001-software-engineer/apply"
DONE = "https://acme.breezy.hr/p/0c0000000001-software-engineer/apply/done"
CONFIRMATION = {"text": "Thank you for applying, Test User!", "url": DONE, "start_url": FORM, "form_gone": True, "check": "",
                "posted": True}


class FakeRunner:
    """run_apply with the full keyword set. A person's run (auto_submit False) ends SUBMITTED "submitted by you" with the
    confirmation record; an automatic one marks Submit and ends with `auto_result`."""

    def __init__(self):
        self.lock = threading.Lock()
        self.calls, self.active, self.max_active = [], 0, 0
        self.auto_result = ("SUBMITTED", "auto-submitted")
        self.by_hand = ("SUBMITTED", "submitted by you")
        self.confirmation = dict(CONFIRMATION)
        self.hook = None

    def __call__(self, job, answers, *, auto_submit=False, on_event=lambda l, m: None, headless=False, unattended=False,
                 strict_captcha=False, should_stop=None, on_record=None, pre_submit=None):
        with self.lock:
            self.calls.append({"job_id": job["id"], "source": job["source"], "auto_submit": auto_submit, "unattended": unattended})
            self.active += 1
            self.max_active = max(self.max_active, self.active)
        try:
            if self.hook:
                self.hook(job)
            status, note = self.auto_result if auto_submit else self.by_hand
            if auto_submit and on_record:
                on_record("submitting", {"url": FORM})
            if status == "SUBMITTED" and on_record:
                on_record("confirmation", dict(self.confirmation))
            return status, note
        finally:
            with self.lock:
                self.active -= 1


class LearnedQueueBase(QueueBase):
    def setUp(self):
        super().setUp()
        learned.reset()
        self.addCleanup(learned.reset)
        self.runner = FakeRunner()
        self.apply.run_apply = self.runner
        self.apply.preflight = runner.preflight
        self.apply.build_plan = lambda job, answers: SimpleNamespace(fills=[], missing=[], questions=[], captcha="", why={})
        sources = self.src.list_sources()
        sources.update({k: SimpleNamespace(name=k, applyable=True) for k in ("breezy", "teamtailor", "workable")})
        self.src.list_sources = lambda: sources
        self.profile = self.auto_profile(cap=20)
        engine.save_profile(self.profile)

    def trust(self, on=True):
        return engine.save_pacing(self.store, self.profile, trust_seen_vendors=1 if on else 0)

    def by_hand(self, jid):
        self.assertTrue(engine.APPLY.submit(self.store, jid, auto_submit=False, origin="ui"))
        self.assertTrue(engine.APPLY.wait_idle(10))

    def auto_run(self, jid):
        self.assertTrue(self.auto(jid))
        self.assertTrue(engine.APPLY.wait_idle(10))
        return self.store.get_job(jid)

    def events(self):
        return [e["message"] for e in self.store.recent_events(200)]

    def learn_breezy(self):
        jid = self.strong(1, "Acme Corp", source="breezy")
        self.by_hand(jid)
        return jid


class Setting(LearnedQueueBase):
    def test_off_by_default_a_switch_logged_and_in_the_status(self):
        self.assertEqual(engine.get_pacing(self.store)["trust_seen_vendors"], 0)
        self.assertEqual(self.trust(True)["trust_seen_vendors"], 1)
        self.assertEqual(engine.save_pacing(self.store, self.profile, trust_seen_vendors="off")["trust_seen_vendors"], 0)
        with self.assertRaises(ValueError) as e:
            engine.save_pacing(self.store, self.profile, trust_seen_vendors=2)
        self.assertEqual(str(e.exception), "Trust the sites you completed by hand must be on (1) or off (0).")
        self.assertIn(engine.trust_text(True), self.events())
        self.assertIn(engine.trust_text(False), self.events())
        self.assertIn("Breezy and Workable", engine.trust_text(True))
        from jobwatch.web.server import App
        app = App(self.store, scheduler=None)
        self.assertEqual(app.status()["learned"], {"trust": False, "promoted": []})
        self.learn_breezy()
        self.trust(True)
        self.assertEqual(app.status()["learned"], {"trust": True, "promoted": [{"source": "breezy", "label": "Breezy",
                                                                                  "since": date.today().isoformat()}]})


class Capture(LearnedQueueBase):
    def test_an_application_you_completed_teaches_the_confirmation(self):
        jid = self.learn_breezy()
        self.assertEqual(self.store.get_job(jid)["app_status"], "SUBMITTED")
        sig = self.store.get_setting(learned.SEEN_PREFIX + "breezy")
        self.assertEqual({k: sig[k] for k in ("count", "shape", "same_page", "phrase", "form_gone", "auto")},
                         {"count": 1, "shape": "*.breezy.hr/p/{id}/apply/done", "same_page": False,
                          "phrase": "thank you for applying", "form_gone": True, "auto": 0})
        self.assertNotIn("Test User", str(sig))
        self.assertIn("Learned how Breezy confirms an application, from the one you completed by hand.", self.events())
        jid2 = self.strong(2, "Globex", source="breezy")
        self.by_hand(jid2)
        self.assertEqual(self.store.get_setting(learned.SEEN_PREFIX + "breezy")["count"], 2)
        self.assertIn("Saw Breezy's confirmation again in an application you completed (2 so far).", self.events())

    def test_only_a_submission_by_hand_teaches(self):
        jid = self.strong(1, "Acme Corp", source="greenhouse")
        self.runner.auto_result = ("SUBMITTED", "auto-submitted")
        self.auto_run(jid)
        self.assertIsNone(self.store.get_setting(learned.SEEN_PREFIX + "greenhouse"))
        jid2 = self.strong(2, "Globex", source="breezy")
        self.runner.by_hand = ("FILLED", "filled, not submitted")
        self.by_hand(jid2)
        self.assertIsNone(self.store.get_setting(learned.SEEN_PREFIX + "breezy"))

    def test_a_vendor_that_applies_by_itself_already_is_seen_but_not_promoted(self):
        self.trust(True)
        self.by_hand(self.strong(1, "Acme Corp", source="greenhouse"))
        self.assertTrue(self.store.get_setting(learned.SEEN_PREFIX + "greenhouse"))
        self.assertEqual(learned.promoted_on("greenhouse"), "")


class Promotion(LearnedQueueBase):
    def test_trust_off_leaves_a_learned_vendor_for_you_without_a_browser(self):
        self.learn_breezy()
        jid = self.strong(2, "Globex", source="breezy")
        row = self.auto_run(jid)
        self.assertEqual(row["app_status"], "NEEDS_HUMAN")
        self.assertIn("confirmation page", row["app_note"])
        self.assertEqual([c for c in self.runner.calls if c["job_id"] == jid], [])

    def test_trust_on_submits_the_first_as_a_probe_then_as_usual(self):
        self.learn_breezy()
        self.trust(True)
        self.assertTrue(learned.probing("breezy"))
        jid = self.strong(2, "Globex", source="breezy")
        row = self.auto_run(jid)
        self.assertEqual((row["app_status"], row["app_note"]), ("SUBMITTED", "auto-submitted"))
        self.assertEqual(self.runner.calls[-1], {"job_id": jid, "source": "breezy", "auto_submit": True, "unattended": True})
        self.assertIn("First automatic application on Breezy: check Last night", self.events())
        self.assertEqual(self.store.get_setting(learned.SEEN_PREFIX + "breezy")["auto"], 1)
        self.assertFalse(learned.probing("breezy"))
        self.auto_run(self.strong(3, "Initech", source="breezy"))
        self.assertEqual(self.events().count("First automatic application on Breezy: check Last night"), 1)

    def test_an_unconfirmed_automatic_run_drops_the_vendor_back_until_you_complete_one(self):
        self.learn_breezy()
        self.trust(True)
        self.runner.auto_result = ("UNCONFIRMED", "submitted but no confirmation page was detected")
        row = self.auto_run(self.strong(2, "Globex", source="breezy"))
        self.assertEqual(row["app_status"], "UNCONFIRMED")
        self.assertEqual(self.store.get_setting(learned.DEMOTED_PREFIX + "breezy"), date.today().isoformat())
        self.assertTrue(any(m.startswith("Breezy is back to filling the form for you to submit") for m in self.events()))
        self.assertEqual(runner.preflight({"source": "breezy"})[0], "assist")
        before = len(self.runner.calls)
        self.assertEqual(self.auto_run(self.strong(3, "Initech", source="breezy"))["app_status"], "NEEDS_HUMAN")
        self.assertEqual(len(self.runner.calls), before)
        self.by_hand(self.strong(4, "Example Labs", source="breezy"))
        self.assertFalse(self.store.get_setting(learned.DEMOTED_PREFIX + "breezy"))
        self.assertEqual(runner.preflight({"source": "breezy"})[0], "auto")

    def test_a_vendor_that_is_never_promotable_stays_with_you(self):
        self.trust(True)
        self.by_hand(self.strong(1, "Acme Corp", source="teamtailor"))
        self.assertTrue(self.store.get_setting(learned.SEEN_PREFIX + "teamtailor"))
        row = self.auto_run(self.strong(2, "Globex", source="teamtailor"))
        self.assertEqual(row["app_status"], "NEEDS_HUMAN")
        self.assertFalse([c for c in self.runner.calls if c["auto_submit"]])

    def test_a_stale_signature_is_shown_and_not_used(self):
        old = (date.today() - timedelta(days=learned.STALE_DAYS + 1)).isoformat()
        self.store.set_setting(learned.SEEN_PREFIX + "breezy", {"first_seen": old, "last_seen": old, "count": 3, "shape": "", "same_page": True,
                                                                "phrase": "application submitted", "form_gone": True, "panel": True,
                                                                "check": "", "auto": 2})
        self.trust(True)
        self.assertEqual(self.auto_run(self.strong(1, "Acme Corp", source="breezy"))["app_status"], "NEEDS_HUMAN")
        rows = engine.seen_vendors(self.store)
        self.assertEqual([(r["source"], r["stale"], r["promoted"]) for r in rows], [("breezy", True, False)])

    def test_the_probe_runs_one_job_of_the_vendor_at_a_time(self):
        self.learn_breezy()
        self.trust(True)
        release = threading.Event()
        self.addCleanup(release.set)
        self.runner.hook = lambda job: release.wait(5) if job["source"] == "breezy" else None
        self.runner.auto_result = ("NEEDS_HUMAN", "missing: a CAPTCHA challenge showed after Submit [captcha]")
        ids = [self.strong(i, co, source="breezy") for i, co in ((2, "Globex"), (3, "Initech"), (4, "Example Labs"))]
        for jid in ids:
            self.assertTrue(self.auto(jid))
        self.assertTrue(wait_for(lambda: self.runner.active == 1))
        self.assertFalse(wait_for(lambda: self.runner.active > 1, 0.5))
        release.set()
        self.assertTrue(engine.APPLY.wait_idle(10))
        self.assertEqual(self.runner.max_active, 1)
        self.assertFalse(learned.promoted_on("breezy"))         # a CAPTCHA after its Submit dropped the vendor back
        self.assertEqual(len([c for c in self.runner.calls if c["auto_submit"]]), 1)

    def test_other_vendors_are_not_held_by_a_probe(self):
        self.learn_breezy()
        self.trust(True)
        self.store.set_setting("apply_workers", 3)
        barrier = threading.Barrier(3, timeout=5)
        self.runner.hook = lambda job: barrier.wait()
        self.runner.calls.clear()
        for i, (co, src) in enumerate((("Globex", "breezy"), ("Initech", "greenhouse"), ("Example Labs", "ashby")), start=2):
            self.assertTrue(self.auto(self.strong(i, co, source=src)))
        self.assertTrue(engine.APPLY.wait_idle(10))
        self.assertEqual(self.runner.max_active, 3)


class Verdicts(LearnedQueueBase):
    def test_a_stored_site_verdict_follows_promotion_and_drop_back(self):
        jid = self.strong(1, "Acme Corp", source="breezy")
        self.store.set_verdict(jid, "assist", runner.ASSIST_ONLY_SOURCES["breezy"])
        self.by_hand(self.strong(2, "Globex", source="breezy"))
        row = engine.fresh_verdict(self.store, self.store.get_job(jid))
        self.assertEqual(row["apply_verdict"], "assist")              # trust is off
        self.trust(True)
        row = engine.fresh_verdict(self.store, self.store.get_job(jid))
        self.assertEqual((row["apply_verdict"], self.store.get_job(jid)["apply_verdict"]), ("auto", "auto"))
        learned.demote(self.store, "breezy")
        row = engine.fresh_verdict(self.store, self.store.get_job(jid))
        self.assertEqual((row["apply_verdict"], row["apply_reason"]), ("assist", runner.ASSIST_ONLY_SOURCES["breezy"]))

    def test_a_verdict_from_the_form_is_kept(self):
        jid = self.strong(1, "Acme Corp", source="breezy")
        checkbox = "the form has a visible CAPTCHA checkbox (recaptcha): you tick it and click Submit"
        self.store.set_verdict(jid, "assist", checkbox)
        self.by_hand(self.strong(2, "Globex", source="breezy"))
        self.trust(True)
        self.assertEqual(engine.fresh_verdict(self.store, self.store.get_job(jid))["apply_reason"], checkbox)

    def test_kick_queues_a_promoted_vendor_for_the_unattended_pool(self):
        self.by_hand(self.strong(1, "Acme Corp", source="breezy"))
        self.trust(True)
        jid = self.strong(2, "Globex", source="breezy")
        self.store.set_verdict(jid, "assist", runner.ASSIST_ONLY_SOURCES["breezy"])
        learned.reset()                                         # a fresh process: the queueing pass reads the store again
        engine.kick_auto_apply(self.store, self.profile, wait=None)
        self.assertTrue(engine.APPLY.wait_idle(10))
        self.assertEqual(self.store.get_job(jid)["app_status"], "SUBMITTED")
        self.assertIn({"job_id": jid, "source": "breezy", "auto_submit": True, "unattended": True}, self.runner.calls)


if __name__ == "__main__":
    import unittest
    unittest.main()
