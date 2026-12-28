"""Practice mode (setting rehearsal): the unattended pool runs the whole pipeline with auto_submit off, every form it would have
sent ends FILLED "Practice run: filled, nothing was sent", nothing is submitted, the daily limit is not used, and a practice row
never blocks the real application later. Also /api/status and the Limits summary. Fake apply API; no browser, no network."""
from __future__ import annotations

import threading
from unittest import mock

from jobwatch import engine, notify
from jobwatch.ext import queue as ext_queue
from jobwatch.models import Profile
from jobwatch.web.views import _limits

from tests.ext.test_plan import PlanBase
from tests.web.test_applyqueue import QueueBase, wait_for


class FakeRunner:
    """run_apply with the full keyword set: it would click Submit only when asked to (auto_submit), and counts every click."""

    def __init__(self):
        self.lock = threading.Lock()
        self.calls, self.submit_clicks = [], 0

    def __call__(self, job, answers, *, auto_submit=False, on_event=lambda l, m: None, headless=False, unattended=False,
                 strict_captcha=False, should_stop=None, on_record=None, pre_submit=None):
        with self.lock:
            self.calls.append({"job_id": job["id"], "auto_submit": auto_submit, "unattended": unattended})
        on_event("info", "filled 5/5 fields; screenshot: /tmp/shots/job.png")
        if auto_submit:
            if on_record:
                on_record("submitting", {"url": "https://example.com/apply"})
            with self.lock:
                self.submit_clicks += 1
            return "SUBMITTED", "auto-submitted"
        return "FILLED", "filled, not submitted; screenshot: /tmp/shots/job.png"


class PracticeBase(QueueBase):
    def setUp(self):
        super().setUp()
        self.profile = self.auto_profile(cap=3)
        engine.save_profile(self.profile)
        self.runner = FakeRunner()
        self.apply.run_apply = self.runner
        for p in (mock.patch.object(engine, "setup_checklist", return_value=[]),):
            p.start()
            self.addCleanup(p.stop)

    def practice(self, on):
        engine.save_pacing(self.store, self.profile, rehearsal=1 if on else 0)

    def kick(self):
        r = engine.kick_auto_apply(self.store, self.profile, wait=None)
        self.assertTrue(engine.APPLY.wait_idle(10))
        return r


class Setting(PracticeBase):
    def test_off_by_default_saved_as_a_switch_and_logged(self):
        self.assertEqual(engine.get_pacing(self.store)["rehearsal"], 0)
        self.assertFalse(engine.practice_on(self.store))
        self.assertEqual(engine.save_pacing(self.store, self.profile, rehearsal="on")["rehearsal"], 1)
        self.assertTrue(engine.practice_on(self.store))
        with self.assertRaises(ValueError) as e:
            engine.save_pacing(self.store, self.profile, rehearsal=2)
        self.assertEqual(str(e.exception), "Practice mode must be on (1) or off (0).")
        self.practice(False)
        msgs = [e["message"] for e in self.store.recent_events(50)]
        self.assertIn(engine.PRACTICE_ON_TEXT, msgs)
        self.assertIn(engine.PRACTICE_OFF_TEXT, msgs)

    def test_a_store_that_cannot_be_read_counts_as_practice(self):
        broken = mock.Mock()
        broken.get_setting.side_effect = RuntimeError("database is locked")
        self.assertTrue(engine.practice_on(broken))

    def test_status_says_practice_is_on(self):
        from jobwatch.web.server import App
        app = App(self.store, scheduler=None)
        self.assertEqual(app.status()["practice"], {"on": False, "text": ""})
        self.practice(True)
        self.assertEqual(app.status()["practice"], {"on": True, "text": engine.PRACTICE_TEXT})


class PracticeRun(PracticeBase):
    def test_the_pool_fills_everything_and_never_clicks_submit(self):
        ids = [self.strong(i, co, source=src) for i, (co, src) in
               enumerate((("Acme Corp", "greenhouse"), ("Globex", "ashby"), ("Initech", "greenhouse")), start=1)]
        self.practice(True)
        self.assertEqual(self.kick()["queued"], 3)
        self.assertEqual(sorted(c["job_id"] for c in self.runner.calls), sorted(ids))
        self.assertTrue(all(c["unattended"] and not c["auto_submit"] for c in self.runner.calls))
        self.assertEqual(self.runner.submit_clicks, 0)
        for jid in ids:
            row = self.store.get_job(jid)
            self.assertEqual(row["app_status"], "FILLED")
            self.assertTrue(row["app_note"].startswith(engine.PRACTICE_NOTE), row["app_note"])
            self.assertNotIn("UNCONFIRMED", [h["status"] for h in self.store.application_history(jid)])
        self.assertEqual(engine.applied_today(self.store, self.profile), 0)
        self.assertFalse(engine.daily_cap_reached(self.store), "practice fills do not use the daily limit")
        titles = [a["title"] for a in notify.alerts_since(0)]
        self.assertTrue(any(t.startswith("Practice run:") for t in titles))
        self.assertFalse(any(t.startswith("Ready to submit") for t in titles), "no call to go and click Submit")

    def test_practice_rows_cool_no_company_and_are_no_duplicate(self):
        a = self.strong(1, "Acme Corp")
        self.practice(True)
        self.kick()
        self.assertTrue(engine.is_practice({"status": "FILLED", "note": self.store.get_job(a)["app_note"]}))
        b = self.strong(2, "Acme Corp", score=80)
        twin = self.strong(3, "Acme Corp", score=70, source="ashby")         # the same opening as job a on another board
        pacer = engine._Pacer(self.store)
        self.assertEqual(pacer.company_why_not(self.store.get_job(b)), "")
        self.assertEqual(pacer.why_not(self.store.get_job(twin)), "")
        self.assertEqual(engine.practice_ids(self.store), {a})

    def test_once_practice_is_off_the_practised_jobs_are_applied_to_for_real(self):
        ids = [self.strong(i, co) for i, co in enumerate(("Acme Corp", "Globex"), start=1)]
        self.practice(True)
        self.kick()
        self.assertEqual(self.runner.submit_clicks, 0)
        self.assertEqual(self.kick()["queued"], 0, "a practised job is not practised again")
        self.practice(False)
        self.assertEqual(self.kick()["queued"], 2)
        self.assertEqual(self.runner.submit_clicks, 2)
        self.assertEqual([self.status_of(j) for j in ids], ["SUBMITTED", "SUBMITTED"])
        self.assertEqual(engine.applied_today(self.store, self.profile), 2)
        self.assertEqual(engine.practice_ids(self.store), set())
        engine._released(self.store, self.profile, "auto")
        self.assertFalse(self.store.get_setting(engine.PRACTICE_ROWS_KEY, False))

    def test_a_job_you_start_yourself_is_not_changed(self):
        jid = self.strong(1, "Acme Corp")
        self.practice(True)
        self.assertTrue(engine.APPLY.submit(self.store, jid, auto_submit=False, origin="ui"))
        self.assertTrue(engine.APPLY.wait_idle(10))
        row = self.store.get_job(jid)
        self.assertEqual(row["app_status"], "FILLED")
        self.assertFalse(row["app_note"].startswith(engine.PRACTICE_NOTE))


class ExtensionPractice(PlanBase):
    def test_the_plan_of_a_routed_job_never_allows_submit(self):
        jid = self.jobs["ashby"]
        self.store.set_application(jid, "QUEUED", engine.EXT_QUEUED_NOTE)
        ext_queue.add(self.store, jid)
        self.assertTrue(self.plan("ashby")["submit_allowed"])
        self.store.set_setting("rehearsal", 1)
        b = self.plan("ashby")
        self.assertFalse(b["submit_allowed"])
        self.assertIn("practice mode is on", b["reason"])


class LimitsSummary(PracticeBase):
    def test_the_sentences_are_the_settings_page_ones_plus_practice(self):
        self.store.set_setting("apply_hours_start", 22)
        self.store.set_setting("apply_hours_end", 7)
        got = engine.limits_summary(self.store, self.profile)
        labels = [x["label"] for x in got["lines"]]
        self.assertEqual(labels, ["Applications per day", "Per company", "Applying hours", "At the same time",
                                  "Per application site", "Posting age", "Signed-in sites"])   # the signed-in sites' daily limits
        self.assertIn("At most 3 applications per night, counted from 22:00.", got["lines"][0]["text"])
        self.assertIn("between 22:00 and 07:00", got["lines"][2]["text"])
        self.assertIn("up to 10 applications at the same time", got["lines"][3]["text"])
        self.assertEqual(got["lines"][0]["href"], _limits.PACING)
        self.assertIsInstance(got["now"], str)
        self.practice(True)
        self.assertEqual(engine.limits_summary(self.store, self.profile)["lines"][-1],
                         {"label": "Practice mode", "text": engine.PRACTICE_TEXT, "href": _limits.PACING})

    def test_it_never_raises(self):
        broken = mock.Mock()
        broken.get_setting.side_effect = RuntimeError("database is locked")
        got = engine.limits_summary(broken, Profile())
        self.assertEqual(set(got), {"lines", "now"})
        with mock.patch("jobwatch.web.routes.settings.limits_vm", side_effect=RuntimeError("boom")):
            self.assertEqual(engine.limits_summary(self.store, self.profile), {"lines": [], "now": ""})
