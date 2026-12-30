"""The two-lane apply queue (jobwatch.applyqueue) and engine.kick_auto_apply, with the fake apply API: no browser, no network,
nothing is ever submitted anywhere. Fictional companies only."""
from __future__ import annotations

import os
import sqlite3
import threading
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest import mock

from jobwatch import engine
from jobwatch.models import Company, Profile

from tests.web.helpers import Base, mk_job

COMPANIES = ["Acme Corp", "Globex", "Initech", "Example Labs", "Sample Co", "Vandelay Industries"]
VENDORS = ["greenhouse", "ashby", "workable", "rippling", "smartrecruiters", "teamtailor"]    # one form vendor per job
CHECKBOX = "the form has a visible CAPTCHA checkbox (recaptcha): you tick it and click Submit"


def ago(days=0, hours=0):
    return (datetime.now(timezone.utc) - timedelta(days=days, hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")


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
        self._saved_apply = (engine.APPLY.sleep, engine.APPLY.rng, engine.APPLY.idle_exit_s, engine.APPLY.cap_poll_s)
        self.slept = []
        engine.APPLY.sleep = self.slept.append
        engine.APPLY.idle_exit_s = 0.05
        engine.APPLY.cap_poll_s = 0.05
        self.rec = Recorder()
        self.apply.run_apply = self.rec
        self.apply.answers = ready_answers(self.tmp)
        self.store.set_setting("apply_gap_min", 5)
        self.store.set_setting("apply_gap_max", 7)
        self.gate = threading.Event()
        self.addCleanup(self.gate.set)                     # never leave a worker blocked

    def tearDown(self):
        self.gate.set()
        engine.APPLY.stop(5)                               # drops anything the daily cap or a vendor limit still holds back
        engine.APPLY.wait_idle(10)
        leaked = wait_for(lambda: not apply_threads(), 8)
        engine.APPLY.sleep, engine.APPLY.rng, engine.APPLY.idle_exit_s, engine.APPLY.cap_poll_s = self._saved_apply
        super().tearDown()
        self.assertTrue(leaked, f"apply threads still running: {apply_threads()}")

    def strong(self, i, company, score=90, title="Backend Engineer", posted="2026-12-10", source="greenhouse"):
        j = mk_job(i, title, source=source, token=company.lower().replace(" ", ""), company=company)
        j.posted = posted
        f = self.match.score(j, Profile())
        f.score = score
        return self.store.upsert_jobs([j], [f])[0]

    def auto(self, jid):
        return engine.APPLY.submit(self.store, jid, auto_submit=True, origin="auto")

    def status_of(self, jid):
        return self.store.get_job(jid)["app_status"]

    def auto_profile(self, cap=10, mode="auto", scope=None):
        p = Profile(max_apply_per_day=cap) if scope is None else Profile(max_apply_per_day=cap, auto_scope=scope)
        engine.set_auto_mode(p, mode)
        return p


class UnattendedLaneTests(QueueBase):
    def test_n_jobs_run_concurrently_on_n_threads(self):
        self.store.set_setting("apply_workers", 3)
        barrier = threading.Barrier(3, timeout=5)
        self.rec.hook = lambda job: (barrier.wait(), self.gate.wait(5), None)[2]
        ids = [self.strong(i, co, source=VENDORS[i]) for i, co in enumerate(COMPANIES[:3])]
        self.assertTrue(all(self.auto(j) for j in ids))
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

    def test_newer_job_queued_mid_run_starts_before_older_waiting_ones(self):
        self.store.set_setting("apply_workers", 1)
        blocker = self.strong(1, "Acme Corp", posted=ago(20))
        self.rec.hook = lambda job: (self.gate.wait(5) if job["id"] == blocker else None) and None
        self.auto(blocker)
        self.assertTrue(wait_for(lambda: self.rec.active == 1))
        older = [self.strong(2, "Globex", posted=ago(9)), self.strong(3, "Initech", posted=ago(5))]
        for j in older:
            self.auto(j)
        newer = self.strong(4, "Example Labs", posted=ago(0, hours=2))
        self.auto(newer)
        self.gate.set()
        engine.APPLY.wait_idle(10)
        self.assertEqual(self.rec.order(), [blocker, newer, older[1], older[0]])

    def test_order_is_score_then_posting_time_with_first_seen_fallback(self):
        self.store.set_setting("apply_workers", 1)
        blocker = self.strong(1, "Acme Corp", posted=ago(25))
        self.rec.hook = lambda job: (self.gate.wait(5) if job["id"] == blocker else None) and None
        self.auto(blocker)
        self.assertTrue(wait_for(lambda: self.rec.active == 1))
        day = (datetime.now(timezone.utc) - timedelta(days=2)).strftime("%Y-%m-%d")
        late = self.strong(2, "Globex", score=60, posted=f"{day}T15:00:00Z")
        early_best = self.strong(3, "Initech", score=99, posted=f"{day}T09:00:00Z")
        early_tie = self.strong(4, "Example Labs", score=80, posted=f"{day}T09:00:00Z")
        date_only = self.strong(5, "Sample Co", score=99, posted=day)
        seen_now = self.strong(6, "Vandelay Industries", score=10, posted="")
        seen_long_ago = self.strong(7, "Soylent Corp", title="Backend Developer", score=99, posted="")
        with self.store._tx() as db:
            db.execute("UPDATE jobs SET first_seen=? WHERE id=?",
                       ((datetime.now() - timedelta(days=10)).isoformat(timespec="seconds"), seen_long_ago))
        for j in (seen_long_ago, date_only, early_tie, late, seen_now, early_best):
            self.auto(j)
        self.gate.set()
        engine.APPLY.wait_idle(10)
        self.assertEqual(self.rec.order(), [blocker, early_best, date_only, seen_long_ago, early_tie, late, seen_now])

    def test_slow_job_does_not_block_the_others(self):
        self.store.set_setting("apply_workers", 2)
        slow = self.strong(1, "Acme Corp", title="Backend Engineer Slow")
        self.rec.hook = lambda job: (self.gate.wait(5) if "Slow" in job["title"] else None) and None
        quick = [self.strong(i + 2, co) for i, co in enumerate(COMPANIES[1:4])]
        for j in [slow] + quick:
            self.auto(j)
        self.assertTrue(wait_for(lambda: all(self.status_of(j) == "SUBMITTED" for j in quick)))
        self.assertEqual(self.status_of(slow), "QUEUED")
        self.gate.set()
        engine.APPLY.wait_idle(10)
        self.assertEqual(self.status_of(slow), "SUBMITTED")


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

    def test_survives_exceptions_in_preflight_run_apply_and_store_writes(self):
        self.store.set_setting("apply_workers", 1)
        names = [("Pre", "Acme Corp"), ("Run", "Globex"), ("Store", "Initech"), ("Fine", "Example Labs")]
        jobs = {n: self.strong(i, co, title=f"Backend Engineer {n}", posted=ago(i)) for i, (n, co) in enumerate(names)}
        real_preflight, real_set = engine._preflight, self.store.set_application
        failed = []

        def preflight(api, job, plan=None):
            if "Pre" in job["title"]:
                raise RuntimeError("preflight broke")
            return real_preflight(api, job, plan)

        def flaky_set(job_id, status, note="", screenshot=""):
            if job_id == jobs["Store"] and status == "SUBMITTED" and not failed:
                failed.append(job_id)
                raise sqlite3.OperationalError("database is locked")
            return real_set(job_id, status, note, screenshot)
        self.store.set_application = flaky_set
        self.addCleanup(vars(self.store).pop, "set_application", None)
        self.rec.hook = lambda job: (_ for _ in ()).throw(RuntimeError("browser died")) if "Run" in job["title"] else None
        with mock.patch.object(engine, "_preflight", preflight):
            for j in jobs.values():
                self.assertTrue(self.auto(j))
            self.assertTrue(engine.APPLY.wait_idle(10))
        rows = {n: self.store.get_job(j) for n, j in jobs.items()}
        self.assertEqual({n: r["app_status"] for n, r in rows.items()},
                         {"Pre": "ERROR", "Run": "ERROR", "Store": "ERROR", "Fine": "SUBMITTED"})
        self.assertEqual((rows["Pre"]["app_note"], rows["Run"]["app_note"], rows["Store"]["app_note"]),
                         ("RuntimeError: preflight broke", "RuntimeError: browser died", "OperationalError: database is locked"))

    def test_watchdog_frees_the_slot_of_a_hung_job(self):
        self.store.set_setting("apply_workers", 1)
        saved = engine.APPLY.job_timeout_s
        engine.APPLY.job_timeout_s = 0.3
        self.addCleanup(setattr, engine.APPLY, "job_timeout_s", saved)
        hung = self.strong(1, "Acme Corp", title="Backend Engineer Hung", posted=ago(0))
        fine = self.strong(2, "Globex", posted=ago(1))
        self.rec.hook = lambda job: (self.gate.wait(10) if "Hung" in job["title"] else None) and None
        self.auto(hung)
        self.auto(fine)
        self.assertTrue(wait_for(lambda: self.status_of(fine) == "SUBMITTED"))
        row = self.store.get_job(hung)
        self.assertEqual(row["app_status"], "ERROR")
        self.assertIn("without finishing", row["app_note"])
        self.assertTrue(wait_for(lambda: engine.APPLY.status()["running"] == 0))
        self.assertFalse(self.auto(hung))                  # its abandoned thread is still running
        self.assertEqual(engine.APPLY.pending(), 1)
        self.gate.set()
        self.assertTrue(wait_for(lambda: engine.APPLY.pending() == 0))
        self.assertTrue(wait_for(lambda: not apply_threads()))

    def test_pool_grows_and_shrinks_with_the_setting(self):
        p = Profile(max_apply_per_day=10)
        self.store.set_setting("apply_workers", 1)
        ids = [self.strong(i, co, posted=ago(i), source=VENDORS[i]) for i, co in enumerate(COMPANIES)]
        active_at_start = {}

        def hook(job):
            active_at_start[job["id"]] = self.rec.active
            self.gate.wait(5)
        self.rec.hook = hook
        for j in ids:
            self.auto(j)
        self.assertTrue(wait_for(lambda: self.rec.active == 1))
        time.sleep(0.1)
        self.assertEqual(self.rec.active, 1)
        engine.save_pacing(self.store, p, apply_workers=3)
        self.assertTrue(wait_for(lambda: self.rec.active == 3))
        time.sleep(0.1)
        self.assertEqual((self.rec.active, self.rec.max_active), (3, 3))
        started = set(active_at_start)
        engine.save_pacing(self.store, p, apply_workers=1)
        self.gate.set()
        self.assertTrue(engine.APPLY.wait_idle(10))
        late = [j for j in ids if j not in started]
        self.assertEqual(len(late), 3)
        self.assertEqual([active_at_start[j] for j in late], [1, 1, 1])
        self.assertEqual(self.rec.max_active, 3)
        self.assertTrue(wait_for(lambda: engine.APPLY.status()["lanes"]["unattended"]["threads"] == 0))

    def test_stop_drains_waiting_jobs_lets_running_ones_finish_and_leaks_no_threads(self):
        self.store.set_setting("apply_workers", 1)
        running = self.strong(1, "Acme Corp", posted=ago(0))
        waiting = [self.strong(i, co, posted=ago(i)) for i, co in enumerate(COMPANIES[1:4], 2)]
        mine = self.strong(9, "Sample Co", title="Backend Engineer Mine")
        self.rec.hook = lambda job: (self.gate.wait(5) if job["id"] in (running, mine) else None) and None
        for j in [running] + waiting:
            self.auto(j)
        engine.APPLY.submit(self.store, mine, origin="ui")
        self.assertTrue(wait_for(lambda: self.rec.active == 2))
        timer = threading.Timer(0.2, self.gate.set)
        timer.start()
        self.assertTrue(engine.APPLY.stop(5))
        timer.join()
        self.assertEqual(apply_threads(), [])
        self.assertEqual((self.status_of(running), self.status_of(mine)), ("SUBMITTED", "SUBMITTED"))
        self.assertEqual([self.status_of(j) for j in waiting], ["ERROR"] * 3)
        self.assertEqual(sorted(self.rec.order()), sorted([running, mine]))
        self.assertEqual((engine.APPLY.pending(), engine.APPLY.status()["queued"]), (0, 0))
        again = self.strong(20, "Vandelay Industries")
        self.assertTrue(self.auto(again))                  # accepts work again
        self.assertTrue(engine.APPLY.wait_idle(10))
        self.assertEqual(self.status_of(again), "SUBMITTED")

    def test_assist_lane_waiting_for_a_human_never_blocks_the_auto_lane(self):
        self.store.set_setting("apply_workers", 1)
        human = self.strong(1, "Acme Corp", title="Backend Engineer Human")
        self.rec.hook = lambda job: (self.gate.wait(10) if "Human" in job["title"] else None) and None
        self.assertTrue(engine.APPLY.submit(self.store, human, origin="ui"))
        self.assertTrue(wait_for(lambda: engine.APPLY.status()["lanes"]["assist"]["running"] == 1))
        autos = [self.strong(i, co, posted=ago(i)) for i, co in enumerate(COMPANIES[1:4], 2)]
        for j in autos:
            self.auto(j)
        self.assertTrue(wait_for(lambda: all(self.status_of(j) == "SUBMITTED" for j in autos)))
        self.assertEqual(self.status_of(human), "QUEUED")
        self.gate.set()
        self.assertTrue(engine.APPLY.wait_idle(10))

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
        self.auto(busy)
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


class TriggerTests(QueueBase):
    def setUp(self):
        super().setUp()
        self.store.add_company(Company("Acme Corp", "greenhouse", "acme"))
        self.src.boards[("greenhouse", "acme")] = [mk_job(0, "Seed Platform")]
        engine.run_watch_cycle(self.store, Profile())                     # baseline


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
        self.assertEqual(engine.save_pacing(self.store, p, apply_workers=10)["apply_workers"], 10)
        engine.save_pacing(self.store, p, apply_workers=6)
        for bad in ({"apply_workers": 0}, {"apply_workers": 11}, {"apply_headless": 2}, {"strict_captcha": "maybe"},
                    {"apply_workers": "two"}):
            with self.assertRaises(ValueError, msg=bad):
                engine.save_pacing(self.store, p, **bad)
        self.assertEqual(engine.get_pacing(self.store, p)["apply_workers"], 6)          # nothing saved on error
        self.store.set_setting("apply_workers", 99)                                        # bad stored value -> default
        self.assertEqual(engine.get_pacing(self.store, p)["apply_workers"], 10)
