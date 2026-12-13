"""The two-lane apply queue (jobwatch.applyqueue) and engine.kick_auto_apply, with the fake apply API: no browser, no network,
nothing is ever submitted anywhere. Fictional companies only."""
from __future__ import annotations

import os
import threading
import time
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest import mock

from jobwatch import engine
from jobwatch.models import Company, Profile

from tests.web.helpers import Base, mk_job

COMPANIES = ["Acme Corp", "Globex", "Initech", "Example Labs", "Sample Co", "Vandelay Industries"]
CHECKBOX = "the form has a visible CAPTCHA checkbox (recaptcha): you tick it and click Submit"


def wait_for(cond, timeout=8.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.01)
    return False


def apply_threads():
    return [t for t in threading.enumerate() if t.name.startswith(("jobwatch-apply", "jobwatch-kick")) and t.is_alive()]


class Recorder:
    """Stand-in for runner.run_apply with the unattended/strict keywords; records calls, thread names and concurrency."""

    def __init__(self, result=("SUBMITTED", "auto-submitted")):
        self.lock = threading.Lock()
        self.calls, self.active, self.max_active = [], 0, 0
        self.result, self.hook = result, None

    def __call__(self, job, answers, *, auto_submit, on_event=lambda l, m: None, headless=False, unattended=False,
                 strict_captcha=False):
        with self.lock:
            self.active += 1
            self.max_active = max(self.max_active, self.active)
            self.calls.append({"job_id": job["id"], "title": job["title"], "auto_submit": auto_submit, "headless": headless,
                               "unattended": unattended, "strict": strict_captcha, "thread": threading.current_thread().name})
        try:
            on_event("info", "filling")
            r = self.hook(job) if self.hook else None
            return r or self.result
        finally:
            with self.lock:
                self.active -= 1

    def order(self):
        with self.lock:
            return [c["job_id"] for c in self.calls]


def ready_answers(tmp, **over):
    resume = os.path.join(tmp, "resume.pdf")
    with open(resume, "wb") as f:
        f.write(b"%PDF-1.4 fake")
    a = {"first_name": "Test", "last_name": "User", "email": "test@example.com", "phone": "+1 555 0100", "resume_path": resume,
         "rules": []}
    a.update(over)
    return a


class QueueBase(Base):
    def setUp(self):
        super().setUp()
        self._saved_apply = (engine.APPLY.sleep, engine.APPLY.rng, engine.APPLY.idle_exit_s)
        self.slept = []
        engine.APPLY.sleep = self.slept.append
        engine.APPLY.idle_exit_s = 0.05
        self.rec = Recorder()
        self.apply.run_apply = self.rec
        self.apply.answers = ready_answers(self.tmp)
        self.store.set_setting("apply_gap_min", 5)
        self.store.set_setting("apply_gap_max", 7)
        self.gate = threading.Event()
        self.addCleanup(self.gate.set)                     # never leave a worker blocked

    def tearDown(self):
        self.gate.set()
        engine.APPLY.wait_idle(10)
        leaked = wait_for(lambda: not apply_threads(), 8)
        engine.APPLY.sleep, engine.APPLY.rng, engine.APPLY.idle_exit_s = self._saved_apply
        super().tearDown()
        self.assertTrue(leaked, f"apply threads still running: {apply_threads()}")

    def strong(self, i, company, score=90, title="Backend Engineer", posted="2026-12-10"):
        j = mk_job(i, title, token=company.lower().replace(" ", ""), company=company)
        j.posted = posted
        f = self.match.score(j, Profile())
        f.score = score
        return self.store.upsert_jobs([j], [f])[0]

    def auto(self, jid, stage=1):
        return engine.APPLY.submit(self.store, jid, auto_submit=True, origin="auto", stage=stage)

    def status_of(self, jid):
        return self.store.get_job(jid)["app_status"]

    def auto_profile(self, cap=10, mode="auto"):
        p = Profile(max_apply_per_day=cap)
        engine.set_auto_mode(p, mode)
        return p


class UnattendedLaneTests(QueueBase):
    def test_n_jobs_run_concurrently_on_n_threads(self):
        self.store.set_setting("apply_workers", 3)
        barrier = threading.Barrier(3, timeout=5)
        self.rec.hook = lambda job: (barrier.wait(), self.gate.wait(5), None)[2]
        ids = [self.strong(i, co) for i, co in enumerate(COMPANIES[:3])]
        self.assertTrue(all(self.auto(j, stage=0) for j in ids))
        self.assertFalse(self.auto(ids[0]))                               # already queued
        self.assertTrue(wait_for(lambda: self.rec.active == 3))         # all three inside run_apply at once
        st = engine.APPLY.status()
        self.assertEqual(sorted(w["job_id"] for w in st["workers"]), sorted(ids))
        self.assertTrue(all(w["lane"] == "unattended" and w["label"] for w in st["workers"]))
        self.assertEqual((st["queued"], st["running"], st["lanes"]["unattended"]["running"]), (0, 3, 3))
        self.assertEqual(st["lanes"]["assist"], {"running": 0, "queued": 0})
        self.assertIn(st["current"]["job_id"], ids)
        self.assertEqual(engine.APPLY.pending(), 3)
        self.assertEqual(engine.APPLY.auto_pending(), 3)
        self.gate.set()
        self.assertTrue(engine.APPLY.wait_idle(10))
        self.assertEqual([self.status_of(j) for j in ids], ["SUBMITTED"] * 3)
        threads = {c["thread"] for c in self.rec.calls}
        self.assertEqual(len(threads), 3)
        self.assertTrue(all(t.startswith("jobwatch-apply-") for t in threads))
        self.assertTrue(all(c["unattended"] and c["headless"] and c["auto_submit"] for c in self.rec.calls))
        self.assertEqual(self.slept, [])                    # each worker ran one job: no gap needed
        st = engine.APPLY.status()
        self.assertEqual((st["current"], st["running"], st["queued"], st["workers"]), (None, 0, 0, []))

    def test_pool_size_follows_the_setting(self):
        self.store.set_setting("apply_workers", 1)
        ids = [self.strong(i, co) for i, co in enumerate(COMPANIES[:3])]
        for j in ids:
            self.auto(j)
        engine.APPLY.wait_idle(10)
        self.assertEqual(self.rec.max_active, 1)
        self.assertEqual(len({c["thread"] for c in self.rec.calls}), 1)
        self.assertEqual(len(self.slept), 2)                # gap between one worker's consecutive jobs
        self.assertTrue(all(4 <= s <= 7 for s in self.slept), self.slept)

    def test_headless_setting_is_passed(self):
        self.store.set_setting("apply_headless", 0)
        self.auto(self.strong(1, "Acme Corp"))
        engine.APPLY.wait_idle(10)
        self.assertEqual((self.rec.calls[0]["headless"], self.rec.calls[0]["unattended"]), (False, True))

    def test_stage_0_finishes_before_stage_1_starts(self):
        self.store.set_setting("apply_workers", 2)
        events, lock = [], threading.Lock()
        first = self.strong(1, "Acme Corp")

        def hook(job):
            with lock:
                events.append(("start", job["id"]))
            if job["id"] == first:
                self.gate.wait(5)
            with lock:
                events.append(("end", job["id"]))
        self.rec.hook = hook
        self.auto(first, stage=0)
        self.assertTrue(wait_for(lambda: ("start", first) in events))
        late = self.strong(2, "Globex")
        self.auto(late, stage=1)                        # submitted before the other stage 0 jobs
        s0 = [self.strong(3, "Initech"), self.strong(4, "Example Labs")]
        for j in s0:
            self.auto(j, stage=0)
        time.sleep(0.2)
        self.assertNotIn(("start", late), events)       # a stage 0 job is still running
        self.gate.set()
        engine.APPLY.wait_idle(10)
        stage0_ends = [events.index(("end", j)) for j in [first] + s0]
        self.assertGreater(events.index(("start", late)), max(stage0_ends), events)

    def test_rank_order_inside_a_stage_then_fifo(self):
        self.store.set_setting("apply_workers", 1)
        blocker = self.strong(1, "Acme Corp")
        self.rec.hook = lambda job: (self.gate.wait(5) if job["id"] == blocker else None) and None
        self.auto(blocker, stage=0)
        self.assertTrue(wait_for(lambda: engine.APPLY.status()["running"] == 1))
        low = self.strong(2, "Globex", score=60)
        high = self.strong(3, "Initech", score=95)
        tie_a = self.strong(4, "Example Labs", score=80)
        tie_b = self.strong(5, "Sample Co", score=80)
        s0 = self.strong(6, "Vandelay Industries", score=10)
        for j in (low, high, tie_a, tie_b):
            self.auto(j, stage=1)
        self.auto(s0, stage=0)
        self.gate.set()
        engine.APPLY.wait_idle(10)
        self.assertEqual(self.rec.order(), [blocker, s0, high, tie_a, tie_b, low])

    def test_slow_job_does_not_block_the_others(self):
        self.store.set_setting("apply_workers", 2)
        slow = self.strong(1, "Acme Corp", title="Backend Engineer Slow")
        self.rec.hook = lambda job: (self.gate.wait(5) if "Slow" in job["title"] else None) and None
        quick = [self.strong(i + 2, co) for i, co in enumerate(COMPANIES[1:4])]
        for j in [slow] + quick:
            self.auto(j, stage=0)
        self.assertTrue(wait_for(lambda: all(self.status_of(j) == "SUBMITTED" for j in quick)))
        self.assertEqual(self.status_of(slow), "QUEUED")
        self.gate.set()
        engine.APPLY.wait_idle(10)
        self.assertEqual(self.status_of(slow), "SUBMITTED")

    def test_assist_verdict_and_needs_human_never_reach_the_browser(self):
        from jobwatch.web.views import needs as needs_view
        self.apply.preflight = lambda job, plan=None: ("assist", CHECKBOX) if "Box" in job["title"] and plan is not None \
            else ("auto", "")
        boxed = self.strong(1, "Acme Corp", title="Backend Engineer Box")
        fine = self.strong(2, "Globex")
        self.auto(boxed)
        self.auto(fine)
        engine.APPLY.wait_idle(10)
        self.assertEqual(self.rec.order(), [fine])
        row = self.store.get_job(boxed)
        self.assertEqual((row["app_status"], row["apply_verdict"]), ("NEEDS_HUMAN", "assist"))
        self.assertEqual(row["app_note"], f"missing: {CHECKBOX} [captcha]")
        self.assertEqual(needs_view.needs_category(row["app_note"]), "captcha")
        self.assertEqual(self.status_of(fine), "SUBMITTED")

    def test_assist_verdict_without_captcha_is_needs_review(self):
        self.apply.preflight = lambda job, plan=None: ("assist", "layout not verified: you check and submit") \
            if plan is not None else ("auto", "")
        jid = self.strong(1, "Acme Corp")
        self.auto(jid)
        engine.APPLY.wait_idle(10)
        self.assertEqual(self.rec.calls, [])
        self.assertEqual(self.store.get_job(jid)["app_note"], "missing: layout not verified: you check and submit [needs review]")

    def test_runner_needs_human_result_is_stored_with_its_note(self):
        note = "missing: a CAPTCHA / human verification page is showing (only a person may solve it) [captcha]"
        self.rec.result = ("NEEDS_HUMAN", note)
        jid = self.strong(1, "Acme Corp")
        self.auto(jid)
        engine.APPLY.wait_idle(10)
        self.assertEqual((self.status_of(jid), self.store.get_job(jid)["app_note"]), ("NEEDS_HUMAN", note))

    def test_strict_captcha_setting(self):
        self.apply.build_plan = lambda job, answers: SimpleNamespace(fills=[], missing=[], questions=[],
                                                                      captcha="hcaptcha-invisible")
        a, b = self.strong(1, "Acme Corp"), self.strong(2, "Globex")
        self.auto(a)
        engine.APPLY.wait_idle(10)
        self.assertEqual((self.status_of(a), self.rec.calls[0]["strict"]), ("SUBMITTED", False))   # invisible: no block
        self.store.set_setting("strict_captcha", 1)
        self.auto(b)
        engine.APPLY.wait_idle(10)
        self.assertEqual(len(self.rec.calls), 1)                                                 # never opened
        row = self.store.get_job(b)
        self.assertEqual(row["app_status"], "NEEDS_HUMAN")
        self.assertTrue(row["app_note"].startswith("missing: the form embeds a CAPTCHA (hcaptcha-invisible)"))
        self.assertTrue(row["app_note"].endswith("[captcha]"))

    def test_old_run_apply_without_unattended_keyword_still_works(self):
        seen = []
        self.apply.run_apply = lambda job, answers, *, auto_submit, on_event=None, headless=False: (
            seen.append(headless), ("SUBMITTED", "ok"))[1]
        jid = self.strong(1, "Acme Corp")
        self.auto(jid)
        engine.APPLY.wait_idle(10)
        self.assertEqual((seen, self.status_of(jid)), ([True], "SUBMITTED"))

    def test_exception_in_a_worker_is_an_error_and_the_pool_survives(self):
        self.rec.hook = lambda job: (_ for _ in ()).throw(RuntimeError("boom")) if "Bad" in job["title"] else None
        bad, good = self.strong(1, "Acme Corp", title="Backend Engineer Bad"), self.strong(2, "Globex")
        self.auto(bad)
        self.auto(good)
        engine.APPLY.wait_idle(10)
        self.assertEqual((self.status_of(bad), self.status_of(good)), ("ERROR", "SUBMITTED"))

    def test_ui_apply_uses_the_visible_lane_while_the_pool_is_busy(self):
        self.store.set_setting("apply_workers", 1)
        self.rec.hook = lambda job: (self.gate.wait(5) if "Slow" in job["title"] else None) and None
        busy = self.strong(1, "Acme Corp", title="Backend Engineer Slow")
        self.auto(busy, stage=0)
        self.assertTrue(wait_for(lambda: engine.APPLY.status()["running"] == 1))
        self.rec.result = ("FILLED", "form filled")
        mine = self.strong(2, "Globex")
        self.assertTrue(engine.APPLY.submit(self.store, mine, origin="ui"))
        self.assertTrue(wait_for(lambda: self.status_of(mine) == "FILLED"))
        call = [c for c in self.rec.calls if c["job_id"] == mine][0]
        self.assertEqual((call["thread"], call["unattended"], call["headless"], call["auto_submit"]),
                         ("jobwatch-apply", False, False, False))
        self.assertEqual(self.status_of(busy), "QUEUED")
        self.gate.set()

    def test_threads_exit_when_idle(self):
        self.store.set_setting("apply_workers", 3)
        for i, co in enumerate(COMPANIES[:3]):
            self.auto(self.strong(i, co))
        engine.APPLY.submit(self.store, self.strong(9, "Sample Co"), origin="ui")
        self.assertTrue(engine.APPLY.wait_idle(10))
        self.assertTrue(wait_for(lambda: not apply_threads(), 5), apply_threads())
        self.assertEqual(engine.APPLY.status()["lanes"]["unattended"]["threads"], 0)


class KickTests(QueueBase):
    def test_refusals_have_reasons(self):
        self.strong(1, "Acme Corp")
        r = engine.kick_auto_apply(self.store, Profile(), wait=None)
        self.assertEqual((r["queued"], r["started"]), (0, False))
        self.assertIn("off", r["reason"].lower())
        self.apply.answers = ready_answers(self.tmp, phone="")
        r = engine.kick_auto_apply(self.store, self.auto_profile(), wait=None)
        self.assertEqual((r["queued"], r["started"]), (0, False))
        self.assertIn("Phone", r["reason"])
        self.assertEqual(self.rec.calls, [])
        self.assertFalse(self.store.get_setting("initial_apply_started", False))

    def test_nothing_waiting(self):
        r = engine.kick_auto_apply(self.store, self.auto_profile(), wait=None)
        self.assertEqual((r["queued"], r["started"]), (0, True))
        self.assertIn("No new strong matches", r["reason"])
        self.assertFalse(self.store.get_setting("initial_apply_started", False))

    def test_cap_reached(self):
        self.strong(1, "Acme Corp")
        r = engine.kick_auto_apply(self.store, self.auto_profile(cap=0), wait=None)
        self.assertEqual((r["queued"], r["started"]), (0, True))
        self.assertIn("Daily limit", r["reason"])

    def test_queues_all_waiting_strong_jobs_in_rank_order_on_the_unattended_lane(self):
        self.store.set_setting("apply_workers", 1)
        ids = [self.strong(i, co, score=50 + 10 * i) for i, co in enumerate(COMPANIES[:4])]
        self.strong(10, "Sample Co", title="Platform Engineer")           # stretch: never auto-applied
        with mock.patch.object(engine.APPLY, "submit", wraps=engine.APPLY.submit) as sub:
            r = engine.kick_auto_apply(self.store, self.auto_profile(), reason="profile saved")      # default: background
        self.assertEqual((r["queued"], r["started"]), (4, True))
        self.assertIn("never on a CAPTCHA", r["reason"])
        self.assertTrue(all(c.kwargs["stage"] == 0 and c.kwargs["origin"] == "auto" and c.kwargs["auto_submit"]
                            for c in sub.call_args_list))
        engine.APPLY.wait_idle(10)
        self.assertEqual(self.rec.order(), list(reversed(ids)))
        self.assertTrue(self.store.get_setting("initial_apply_started"))
        self.assertTrue(any("profile saved" in e["message"] for e in self.store.recent_events(20)))

    def test_idempotent_and_concurrent_calls_respect_the_daily_cap(self):
        self.store.set_setting("apply_workers", 3)
        self.rec.hook = lambda job: (self.gate.wait(5), None)[1]
        for i, co in enumerate(COMPANIES):
            self.strong(i, co)
        p = self.auto_profile(cap=3)
        start, results = threading.Barrier(4, timeout=5), []

        def call():
            start.wait()
            results.append(engine.kick_auto_apply(self.store, p, wait=None))
        ts = [threading.Thread(target=call) for _ in range(4)]
        for t in ts:
            t.start()
        for t in ts:
            t.join(10)
        self.assertEqual(sum(r["queued"] for r in results), 3)
        self.assertEqual(engine.APPLY.pending(), 3)
        self.assertEqual(engine.kick_auto_apply(self.store, p, wait=None)["queued"], 0)     # nothing queued twice
        self.gate.set()
        engine.APPLY.wait_idle(10)
        self.assertEqual(len(self.rec.calls), 3)
        self.assertEqual(len(set(self.rec.order())), 3)
        self.assertEqual(self.store.applications_today(), 3)
        r = engine.kick_auto_apply(self.store, p, wait=None)
        self.assertEqual(r["queued"], 0)
        self.assertIn("Daily limit", r["reason"])

    def test_cooldown_and_duplicates_are_skipped_with_a_reason(self):
        a1 = self.strong(1, "Acme Corp", score=95)
        self.strong(2, "Acme Corp", score=90, title="Backend Developer")        # same company: cooldown after a1
        dup = mk_job(3, "Backend Engineer", source="ashby", token="globex-ashby", company="Globex")
        self.store.set_job_state(self.store.upsert_jobs([dup], [self.match.score(dup, Profile())])[0], "applied_manually")
        g = self.strong(4, "Globex")                                             # same opening as the manual one
        r = engine.kick_auto_apply(self.store, self.auto_profile(), wait=None)
        self.assertEqual(r["queued"], 1)
        engine.APPLY.wait_idle(10)
        self.assertEqual(self.rec.order(), [a1])
        self.assertEqual(self.status_of(g), "")
        r = engine.kick_auto_apply(self.store, self.auto_profile(), wait=None)
        self.assertEqual(r["queued"], 0)
        self.assertIn("cooldown", r["reason"])

    def test_review_mode_uses_the_single_visible_lane(self):
        self.rec.result = ("FILLED", "form filled")
        for i, co in enumerate(COMPANIES[:3]):
            self.strong(i, co)
        r = engine.kick_auto_apply(self.store, self.auto_profile(mode="review"), wait=None)
        self.assertEqual(r["queued"], 3)
        engine.APPLY.wait_idle(10)
        self.assertEqual(self.rec.max_active, 1)
        self.assertEqual({(c["thread"], c["unattended"], c["headless"], c["auto_submit"]) for c in self.rec.calls},
                         {("jobwatch-apply", False, False, False)})
        self.assertEqual(len(self.slept), 2)

    def test_start_initial_apply_keeps_its_shape(self):
        self.strong(1, "Acme Corp")
        r = engine.start_initial_apply(self.store, self.auto_profile())
        self.assertEqual(set(r), {"queued", "reason"})
        self.assertEqual(r["queued"], 1)

    def test_journey_and_stats_show_live_counts(self):
        self.store.set_setting("apply_workers", 2)
        self.rec.hook = lambda job: (self.gate.wait(5), None)[1]
        for i, co in enumerate(COMPANIES[:5]):
            self.strong(i, co)
        p = self.auto_profile()
        self.assertEqual(engine.kick_auto_apply(self.store, p, wait=None)["queued"], 5)
        self.assertTrue(wait_for(lambda: engine.APPLY.status()["running"] == 2))
        j = engine.journey(self.store, p)["apply"]
        self.assertEqual((j["applying_now"], j["waiting"], j["parallel"], j["queued"]), (2, 3, 2, 5))
        st = engine.apply_stats(self.store)
        self.assertEqual((st["applying_now"], st["waiting"], st["total"]), (2, 3, 0))
        self.gate.set()


class TriggerTests(QueueBase):
    def setUp(self):
        super().setUp()
        self.store.add_company(Company("Acme Corp", "greenhouse", "acme"))
        self.src.boards[("greenhouse", "acme")] = [mk_job(0, "Seed Platform")]
        engine.run_watch_cycle(self.store, Profile())                     # baseline

    def test_switching_to_auto_applies_the_backlog_on_the_next_watch_cycle(self):
        self.store.set_setting("initial_apply_started", True)             # an older run already started once
        waiting = [self.strong(i + 1, co) for i, co in enumerate(COMPANIES[1:3])]
        res = engine.run_watch_cycle(self.store, self.auto_profile())
        engine.APPLY.wait_idle(10)
        self.assertEqual(res.queued_apply, 2)
        self.assertEqual(sorted(self.rec.order()), sorted(waiting))

    def test_new_jobs_found_in_auto_mode_are_stage_1(self):
        self.src.boards[("greenhouse", "acme")].append(mk_job(1, "Backend Engineer"))
        with mock.patch.object(engine.APPLY, "submit", wraps=engine.APPLY.submit) as sub:
            res = engine.run_watch_cycle(self.store, self.auto_profile())
        engine.APPLY.wait_idle(10)
        self.assertEqual(res.queued_apply, 1)
        self.assertEqual([c.kwargs["stage"] for c in sub.call_args_list], [1])
        self.assertTrue(self.rec.calls[0]["unattended"])

    def test_backlog_continues_after_the_daily_cap_resets(self):
        for i, co in enumerate(COMPANIES[1:4]):
            self.strong(i + 1, co)
        p = self.auto_profile(cap=1)
        self.assertEqual(engine.run_watch_cycle(self.store, p).queued_apply, 1)
        engine.APPLY.wait_idle(10)
        self.assertEqual(engine.run_watch_cycle(self.store, p).queued_apply, 0)       # cap reached today
        engine.APPLY.wait_idle(10)
        yesterday = (datetime.now() - timedelta(days=1)).isoformat(timespec="seconds")
        with self.store._tx() as db:
            db.execute("UPDATE applications SET time=?", (yesterday,))
        self.assertEqual(engine.run_watch_cycle(self.store, p).queued_apply, 1)
        engine.APPLY.wait_idle(10)
        self.assertEqual(len(self.rec.calls), 2)

    def test_every_market_sweep_kicks_in_auto_mode(self):
        p = self.auto_profile()
        engine.run_market_sweep(self.store, p)
        engine.APPLY.wait_idle(10)
        self.assertEqual(self.rec.calls, [])
        self.store.set_setting("initial_apply_started", True)
        jid = self.strong(5, "Globex")
        res = engine.run_market_sweep(self.store, p)
        engine.APPLY.wait_idle(10)
        self.assertEqual((res.queued_apply, self.rec.order()), (1, [jid]))

    def test_review_and_off_mode_cycles_never_kick(self):
        self.strong(5, "Globex")
        for mode in ("review", "off"):
            engine.run_watch_cycle(self.store, self.auto_profile(mode=mode))
            engine.run_market_sweep(self.store, self.auto_profile(mode=mode))
        engine.APPLY.wait_idle(10)
        self.assertEqual(self.rec.calls, [])


class PacingSettingsTests(Base):
    def test_new_settings_validate_and_switches_accept_words(self):
        p = Profile(max_apply_per_day=10)
        got = engine.save_pacing(self.store, p, apply_workers="6", apply_headless="off", strict_captcha=True)
        self.assertEqual((got["apply_workers"], got["apply_headless"], got["strict_captcha"]), (6, 0, 1))
        for bad in ({"apply_workers": 0}, {"apply_workers": 7}, {"apply_headless": 2}, {"strict_captcha": "maybe"},
                    {"apply_workers": "two"}):
            with self.assertRaises(ValueError, msg=bad):
                engine.save_pacing(self.store, p, **bad)
        self.assertEqual(engine.get_pacing(self.store, p)["apply_workers"], 6)          # nothing saved on error
        self.store.set_setting("apply_workers", 99)                                        # bad stored value -> default
        self.assertEqual(engine.get_pacing(self.store, p)["apply_workers"], 3)
