"""The apply queue: applications run in background threads, in two lanes.

UNATTENDED lane (Auto mode: origin "auto" with auto_submit=True)
    A pool of up to `apply_workers` threads (setting, 1-6, default 3). Every job gets its own throwaway browser (headless unless
    the setting `apply_headless` is 0) and NEVER waits for a human: a CAPTCHA / human-verification challenge, an emailed security
    code step, a required question without an answer, a field that could not be filled, or a form the preflight calls "assist"
    (visible CAPTCHA checkbox, Workable, ...) ends the job at once as NEEDS_HUMAN; the human finishes it later from the job page or
    Needs you (that runs in the assist lane). Submit is clicked only when the verdict is "auto" and nothing is missing or failed.
    With the setting `strict_captcha` = 1 a form that embeds ANY CAPTCHA (also an invisible one) is never submitted unattended;
    with the default 0 an invisible / score-based CAPTCHA that never shows a challenge does not block, a visible one always does.
    Order: stage 0 (strong jobs that were already waiting when Auto mode started or was topped up, see engine.kick_auto_apply)
    strictly before stage 1 (new strong jobs found later by sweeps and watch cycles): a stage 1 job starts only when no stage 0
    job is queued or running. Inside a stage: best apply_rank first, then first come first served.
ASSIST lane (Review mode and every apply the user starts from the UI)
    One thread and the user's own visible browser (persistent profile): fills the form and waits for the human, first come first
    served. Unchanged from the single-worker design.

A random gap of apply_gap_min..apply_gap_max seconds separates consecutive automatic applications of the same thread (each
unattended worker, and the assist lane). `sleep` and `rng` are replaceable so tests never wait. Threads are daemons and exit
after `idle_exit_s` seconds without work.

The engine helpers used here (apply_api, _preflight, _pacing, ...) are looked up on the engine module at call time, so tests that
swap engine.apply_api keep working.
"""
from __future__ import annotations

import heapq
import itertools
import queue
import random
import threading
import time
from collections import Counter
from typing import Callable, Dict, List, Optional

from . import notify as _notify

UNATTENDED, ASSIST = "unattended", "assist"
IDLE_EXIT_S = 5.0
DEFAULT_WORKERS = 3


def _engine():
    from . import engine
    return engine


class ApplyWorker:
    """Queued applications with status for the UI. Public API: submit, pending, auto_pending, status, wait_idle, current, detail,
    sleep, rng."""

    def __init__(self):
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._queued_ids: set = set()            # every job queued or running, both lanes
        self._auto_pending = 0
        self._idle = threading.Event()
        self._idle.set()
        self._slots: Dict[str, dict] = {}         # running jobs: "assist" | "unattended-<n>" -> {lane, job_id, label, since, detail}
        # assist lane
        self._q: "queue.Queue" = queue.Queue()
        self._thread: Optional[threading.Thread] = None
        self._assist_ids: set = set()
        self._streak = False                      # an assist run finished and the assist lane has not been idle since
        self._last_end = 0.0
        # unattended lane
        self._heap: list = []                     # (stage, -rank, seq, item)
        self._seq = itertools.count()
        self._workers: Dict[int, threading.Thread] = {}
        self._wnum = itertools.count(1)
        self._max_workers = DEFAULT_WORKERS
        self._stage_running: Counter = Counter()
        # replaceable so tests never really wait
        self.sleep: Callable[[float], None] = time.sleep
        self.rng = random.Random()
        self.idle_exit_s = IDLE_EXIT_S

    # ------------------------------------------------------------------------------------------------ public API
    def submit(self, store, job_id: int, *, auto_submit: bool = False, extra_rules=None, origin: str = "ui",
               stage: int = 1) -> bool:
        """Queue one job; False when it is already queued or running. origin "auto" + auto_submit -> unattended lane (stage 0
        before stage 1); everything else -> the assist lane."""
        lane = UNATTENDED if origin == "auto" and auto_submit else ASSIST
        with self._lock:
            if job_id in self._queued_ids:
                return False
            self._queued_ids.add(job_id)
            if origin == "auto":
                self._auto_pending += 1
            self._idle.clear()
            if lane == ASSIST:
                self._assist_ids.add(job_id)
                if self._thread is None or not self._thread.is_alive():
                    self._thread = threading.Thread(target=self._assist_loop, name="jobwatch-apply", daemon=True)
                    self._thread.start()
        try:
            store.set_application(job_id, "QUEUED", "waiting to start")
        except Exception:
            pass
        item = (store, job_id, auto_submit, list(extra_rules or []), origin)
        if lane == ASSIST:
            self._q.put(item)
            return True
        rank, workers = _rank(store, job_id), _workers_setting(store)
        with self._cond:
            heapq.heappush(self._heap, (int(stage), -rank, next(self._seq), item))
            self._max_workers = workers
            for n in [n for n, t in self._workers.items() if not t.is_alive()]:
                del self._workers[n]
            need = min(self._max_workers, len(self._heap) + self._running(UNATTENDED))
            while len(self._workers) < need:
                n = next(self._wnum)
                t = threading.Thread(target=self._worker, args=(n,), name=f"jobwatch-apply-{n}", daemon=True)
                self._workers[n] = t
                t.start()
            self._cond.notify_all()
        return True

    def auto_pending(self) -> int:
        with self._lock:
            return self._auto_pending

    def pending(self) -> int:
        """Jobs queued or being applied right now (both lanes)."""
        with self._lock:
            return len(self._queued_ids)

    def status(self) -> dict:
        """{"current", "detail", "queued"} as before, plus "running" (jobs being applied now), "workers" (one dict per running job:
        lane, worker, job_id, label, since, detail) and "lanes" ({lane: {"running", "queued", ...}})."""
        with self._lock:
            workers = [dict(s) for s in sorted(self._slots.values(), key=lambda s: (s["lane"] != ASSIST, s["since"]))]
            running_u = self._running(UNATTENDED)
            assist_running = 1 if ASSIST in self._slots else 0
            lanes = {UNATTENDED: {"running": running_u, "queued": len(self._heap), "threads": len(self._workers),
                                  "max_threads": self._max_workers},
                     ASSIST: {"running": assist_running, "queued": max(0, len(self._assist_ids) - assist_running)}}
            queued = max(0, len(self._queued_ids) - len(workers))
        first = workers[0] if workers else None
        cur = {k: first[k] for k in ("job_id", "label", "since", "lane")} if first else None
        return {"current": cur, "detail": first["detail"] if first else "", "queued": queued, "running": len(workers),
                "workers": workers, "lanes": lanes}

    @property
    def current(self) -> Optional[dict]:
        return self.status()["current"]

    @property
    def detail(self) -> str:
        return self.status()["detail"]

    def wait_idle(self, timeout: float = 60.0) -> bool:
        return self._idle.wait(timeout)

    # --------------------------------------------------------------------------------------------- bookkeeping
    def _running(self, lane: str) -> int:
        return sum(1 for s in self._slots.values() if s["lane"] == lane)

    def _done_locked(self, job_id: int, origin: str) -> None:
        self._queued_ids.discard(job_id)
        self._assist_ids.discard(job_id)
        if origin == "auto":
            self._auto_pending = max(0, self._auto_pending - 1)
        if not self._queued_ids:
            self._idle.set()

    def _run_one(self, store, job_id, auto_submit, rules, *, unattended, slot) -> None:
        try:
            self._do(store, job_id, auto_submit, rules, unattended=unattended, slot=slot)
        except Exception as e:  # never die
            try:
                store.set_application(job_id, "ERROR", f"{type(e).__name__}: {str(e)[:120]}")
                store.log_event("error", f"apply failed: {type(e).__name__}")
            except Exception:
                pass

    def _gap(self, store, last_end: float, slot: dict) -> None:
        """Random gap in [apply_gap_min, apply_gap_max] seconds since this thread's previous automatic application."""
        try:
            p = _engine()._pacing(store)
            lo, hi = p["apply_gap_min"], p["apply_gap_max"]
            wait = (self.rng.uniform(lo, hi) if hi > 0 else 0.0) - (time.time() - last_end)
            if wait > 0:
                with self._lock:
                    slot["detail"] = f"pausing {int(round(wait))} s between applications"
                self.sleep(wait)
        except Exception:
            pass

    # ------------------------------------------------------------------------------------------------ assist lane
    def _assist_loop(self) -> None:
        while True:
            try:
                item = self._q.get(timeout=self.idle_exit_s)
            except queue.Empty:
                with self._lock:
                    if not self._assist_ids:
                        self._thread = None
                        return
                continue
            store, job_id, auto_submit, rules, origin = item
            slot = {"lane": ASSIST, "worker": 0, "job_id": job_id, "label": "", "since": time.time(), "detail": "starting"}
            with self._lock:
                self._slots[ASSIST] = slot
                streak, last = self._streak, self._last_end
            try:
                if origin == "auto" and streak:
                    self._gap(store, last, slot)
                self._run_one(store, job_id, auto_submit, rules, unattended=False, slot=slot)
            finally:
                with self._lock:
                    self._slots.pop(ASSIST, None)
                    self._done_locked(job_id, origin)
                    self._last_end, self._streak = time.time(), bool(self._assist_ids)

    # --------------------------------------------------------------------------------------------- unattended lane
    def _take_locked(self):
        """The next heap entry this worker may start, or None (empty, or a lower stage is still running)."""
        if not self._heap:
            return None
        stage = self._heap[0][0]
        if any(n > 0 and s < stage for s, n in self._stage_running.items()):
            return None
        return heapq.heappop(self._heap)

    def _worker(self, wnum: int) -> None:
        key = f"{UNATTENDED}-{wnum}"
        last_end: Optional[float] = None
        while True:
            with self._cond:
                deadline = time.monotonic() + self.idle_exit_s
                entry = None
                while entry is None:
                    if len(self._workers) > self._max_workers:      # the setting was lowered: shrink
                        self._workers.pop(wnum, None)
                        return
                    entry = self._take_locked()
                    if entry is not None:
                        break
                    if self._heap:                                   # waiting for the previous stage to finish
                        self._cond.wait(0.5)
                        deadline = time.monotonic() + self.idle_exit_s
                        continue
                    left = deadline - time.monotonic()
                    if left <= 0:
                        self._workers.pop(wnum, None)
                        return
                    self._cond.wait(left)
                stage, _, _, (store, job_id, auto_submit, rules, origin) = entry
                self._stage_running[stage] += 1
                slot = {"lane": UNATTENDED, "worker": wnum, "job_id": job_id, "label": "", "since": time.time(),
                        "detail": "starting"}
                self._slots[key] = slot
            try:
                if last_end is not None:
                    self._gap(store, last_end, slot)
                self._run_one(store, job_id, auto_submit, rules, unattended=True, slot=slot)
            finally:
                with self._cond:
                    self._slots.pop(key, None)
                    self._stage_running[stage] -= 1
                    self._done_locked(job_id, origin)
                    self._cond.notify_all()
                last_end = time.time()

    # ------------------------------------------------------------------------------------------------- one job
    def _do(self, store, job_id: int, auto_submit: bool, extra_rules, *, unattended: bool = False,
            slot: Optional[dict] = None) -> None:
        eng = _engine()
        slot = slot if slot is not None else {}
        job = store.get_job(job_id)
        if not job:
            return
        label = f"{job.get('company', '')}: {job.get('title', '')}"
        with self._lock:
            slot.update(job_id=job_id, label=label, since=time.time(), detail="reading the form")

        def set_detail(msg: str) -> None:
            with self._lock:
                slot["detail"] = str(msg)[:160]

        def on_event(level, msg):
            set_detail(msg)
            try:
                store.log_event(level, str(msg)[:300])
            except Exception:
                pass

        api = eng.apply_api()
        verdict, why = eng._preflight(api, job)
        if verdict:
            store.set_verdict(job_id, verdict, why)
        if verdict == "alert":       # a site we cannot fill: never open a browser, send the user the link
            store.set_application(job_id, "SKIPPED", why)
            if job.get("tier") == "strong":
                eng._apply_now_alert(dict(job, apply_reason=why))
            return
        answers = api.load_answers() or {}
        if extra_rules:
            answers = dict(answers)
            answers["rules"] = list(extra_rules) + list(answers.get("rules") or [])
        try:
            plan = api.build_plan(job, answers)
        except Exception as e:
            store.set_application(job_id, "ERROR", f"could not read the form: {type(e).__name__}")
            on_event("error", f"could not read the form for {label}: {type(e).__name__}")
            return
        verdict, why = eng._preflight(api, job, plan)
        if verdict:
            store.set_verdict(job_id, verdict, why)
        missing = list(getattr(plan, "missing", None) or [])
        if missing:
            cats = ", ".join(sorted(eng._plan_categories(plan, missing)))
            labels = "; ".join(str(getattr(q, "label", q))[:50] for q in missing)
            store.set_application(job_id, "NEEDS_HUMAN", f"missing: {labels} [{cats}]")
            _notify.notify(f"Needs you: {job.get('company', '')}", f"{job.get('title', '')}: {len(missing)} question(s) "
                           f"need your answer before I can apply ({cats}).", True, "A job needs your answer.",
                           link="/needs-you", job_id=job_id, kind="needs")
            return
        note = ""
        if unattended:
            pacing = eng._pacing(store)
            strict = bool(pacing.get("strict_captcha", 0))
            note = unattended_block(plan, verdict, why, strict)
            if note:
                status = "NEEDS_HUMAN"
                on_event("warn", f"left for you ({label}): {note}")
        if not note:
            set_detail("filling the form in a background browser" if unattended else "filling the form in your browser")
            kw = {"auto_submit": auto_submit, "on_event": on_event, "headless": False}
            if unattended:
                kw["headless"] = bool(pacing.get("apply_headless", 1))
                if eng._accepts(api.run_apply, "unattended"):
                    kw["unattended"] = True
                if eng._accepts(api.run_apply, "strict_captcha"):
                    kw["strict_captcha"] = strict
            status, note = api.run_apply(job, answers, **kw)
        store.set_application(job_id, status, note or "")
        _notify_outcome(job, job_id, status, note)


def unattended_block(plan, verdict: str, why: str, strict_captcha: bool) -> str:
    """The NEEDS_HUMAN note ("missing: <what> [<category>]") when an unattended run must not even open a browser, else ""."""
    captcha = str(getattr(plan, "captcha", "") or "")
    if strict_captcha and captcha:
        return f"missing: the form embeds a CAPTCHA ({captcha}) and the strict CAPTCHA setting is on [captcha]"
    if verdict == "assist":
        cat = "captcha" if captcha.endswith("-checkbox") or "captcha" in (why or "").lower() else "needs review"
        return f"missing: {why or 'this form needs a person'} [{cat}]"
    return ""


def _notify_outcome(job: dict, job_id: int, status: str, note: str) -> None:
    company, title = job.get("company", ""), str(job.get("title", ""))
    if status == "FILLED":
        _notify.notify(f"Ready to submit: {company}", f"{title}: the form is filled. Check it in your browser and click Submit.",
                       True, "Form is ready. Check and submit.", link=f"/job/{job_id}", job_id=job_id, kind="apply")
    elif status == "SUBMITTED":
        _notify.notify(f"Applied: {company}", title, False, link=f"/job/{job_id}", job_id=job_id, kind="apply")
    elif status == "UNCONFIRMED":
        _notify.notify(f"Check this application: {company}", f"{title}: the form was submitted but no confirmation was shown. "
                       "Check the confirmation email or the employer's page.", False, link=f"/job/{job_id}", job_id=job_id,
                       kind="apply")
    elif status in ("NEEDS_HUMAN", "NO_BROWSER", "ERROR"):
        _notify.notify(f"Needs you: {company}", f"{title}: {note or status}", True, "A job needs you.",
                       link="/needs-you" if status == "NEEDS_HUMAN" else f"/job/{job_id}", job_id=job_id, kind="needs")


def _rank(store, job_id: int) -> float:
    try:
        row = store.get_job(job_id)
        return float(_engine().apply_rank(row)) if row else 0.0
    except Exception:
        return 0.0


def _workers_setting(store) -> int:
    try:
        return max(1, min(6, int(_engine()._pacing(store)["apply_workers"])))
    except Exception:
        return DEFAULT_WORKERS


APPLY = ApplyWorker()

__all__: List[str] = ["APPLY", "ApplyWorker", "ASSIST", "UNATTENDED", "unattended_block"]
