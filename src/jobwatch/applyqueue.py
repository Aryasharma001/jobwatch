"""The apply queue: applications run in background threads, in two independent lanes that never wait for each other.

UNATTENDED lane, the AUTO queue (Auto mode: origin "auto" or "answered" with auto_submit=True)
    A pool of up to `apply_workers` threads (setting, 1-MAX_WORKERS, default DEFAULT_WORKERS = 10, read again after every job:
    lowering it shrinks the pool, raising it grows it). Origin "answered" is a job you answered in Needs you that auto mode would
    not pick by itself (not strong, below the minimum score): it runs here like the others, but the fit rules are
    not checked again (it is your choice), and neither is the company cooldown; the user-state, exclude-word, not-interested-company,
    posting-closed, CAPTCHA, missing-answer and daily-cap rules are. Every job gets its own throwaway browser (headless unless the
    setting `apply_headless` is 0) and NEVER
    waits for a human: a CAPTCHA / human-verification challenge, an emailed security code step, a required question without an
    answer, a field that could not be filled, or a form the preflight calls "assist" (visible CAPTCHA checkbox, Workable, ...)
    ends the job at once as NEEDS_HUMAN and the worker goes on with the next job; the human finishes it later from the job page
    or Needs you (that runs in the assist lane). Submit is clicked only when the verdict is "auto" and nothing is missing or
    failed. With the setting `strict_captcha` = 1 a form that embeds ANY CAPTCHA (also an invisible one) is never submitted
    unattended; with the default 0 an invisible / score-based CAPTCHA that never shows a challenge does not block.
    Order: best fit score first, then the newest posting (first_seen when it is unknown) (engine.apply_order_key). A job queued
    while the lane is busy is placed by that order, so a new 98 starts before a waiting 87. At most AUTO_QUEUE_CAP jobs wait or run
    in this lane. The daily cap is checked when a worker is about to take a job: over it, the jobs stay QUEUED and start again
    after midnight. It is read again at the Submit marker (linkedinlane.refuse_submit, under the SUBMIT_LOCK every lane takes
    for its marker, never while this queue's own lock is held): a job refused there presses nothing and goes back to waiting
    with no attempt spent (linkedinlane.unsent). Why waiting jobs do not start (daily cap, vendor limit) is
    status()["lanes"]["unattended"]["hold"]. heal()
    (the scheduler's minute tick) starts workers again when jobs wait and no thread is left to take them. At most VENDOR_LIMIT jobs of the same form vendor run at once; the worker looks LOOKAHEAD entries deep for one
    whose vendor has room.
    Applying hours (settings apply_hours_start, apply_hours_end, apply_days; engine.apply_window_open): outside them no unattended job
    starts. Running jobs finish, waiting ones stay QUEUED (the hold is engine.apply_window_text) and start when the window opens. The
    assist lane is never held by them. A worker that picked a job looks again after the pause between applications: a window that
    closed meanwhile, or a vendor paused meanwhile, puts the job back in the heap (_held_after_gap).
    Circuit breaker, per form vendor (the key of the vendor limit): BREAKER_FAILS runs in a row that ended ERROR because of the site
    (FORM_FAILURES: the note says the form could not be read or did not load, or the page did not respond; an ERROR that is jobwatch's
    own counts neither way) pause that vendor's waiting jobs for BREAKER_HOLD_S (engine.clock; the other vendors keep going, the jobs
    stay QUEUED, and they do not count toward the queue's room: paused_vendors(), lane_load()). Then exactly one job of the vendor is
    let through as a probe: SUBMITTED, UNCONFIRMED or FILLED closes the breaker, a failure of the site pauses the vendor again. Only
    unattended runs count; NEEDS_HUMAN, SKIPPED, a cancel and NO_BROWSER count neither way. State is in memory (breakers());
    stop() and a restart clear it. The assist lane is never held by it.
    Watchdog: each job runs in its own daemon thread; one that runs longer than JOB_TIMEOUT_S (setting `apply_job_timeout_s`,
    30-3600) is recorded as ERROR and its slot goes to the next job. The hung thread is abandoned (Python cannot kill it), but
    its stop flag is set: run_apply(should_stop=...) checks it between steps and in every wait loop, closes the browser and
    returns. A real result (e.g. UNCONFIRMED after a Submit click) is still recorded; the job is not queued again until it ended.
    Refill: whenever a slot frees (a job ends, or request_refill after a dismiss) one background pass (engine.refill_queue) queues
    the best eligible jobs up to AUTO_QUEUE_CAP. Rows left QUEUED by a process that ended are released as ERROR by release_orphans.
ASSIST lane, the NEEDS-HUMAN queue (Review mode, every apply the user starts from the UI, and jobs that need a person)
    One thread and the user's own visible browser (persistent profile): fills the form and waits for the human, first come first
    served. After an automatic (Review mode) job it refills the same way; in Auto mode it only runs what the user starts.

A random gap of apply_gap_min..apply_gap_max seconds separates consecutive automatic applications of the same thread (each
unattended worker, and the assist lane). In the unattended lane only a job that ended SUBMITTED, UNCONFIRMED or FILLED starts that
gap: a job parked for you, skipped or failed costs the next job nothing. A job you just answered (submit(priority=True), sent by
engine.requeue_answered) goes before every waiting job, starts without the gap (unless the job before it on that thread was an
answered one that submitted: a batch is paced) and may use one of RESUME_EXTRA places beyond the pool, which only answered jobs
may take, so it runs next to the new jobs at once. `sleep` and `rng` are replaceable so tests never wait. Threads are daemons and exit
after `idle_exit_s` seconds without work; `stop()` drains both lanes and waits for running jobs.

The engine helpers used here (apply_api, _preflight, _pacing, apply_order_key, refill_queue, ...) are looked up on the engine
module at call time, so tests that swap engine.apply_api keep working.
"""
from __future__ import annotations

import heapq
import itertools
import math
import queue
import random
import threading
import time
from typing import Callable, Dict, List, Optional

from . import awake as _awake
from . import diagnostics
from . import guards as _guards
from . import notify as _notify
from . import power as _power
from . import record as _record
from .apply import learned as _learned
from .apply.answers import answers_for_job
from .apply.forms import PostingGone
from .ext import reasons as _reasons
from .models import FINAL_APP_STATUSES

UNATTENDED, ASSIST = "unattended", "assist"
PERSON = "person"            # origin of a run the person started on one job (its card, its page): attended
SITTING = "sitting"          # origin of a Clear checks run (jobwatch.sitting): attended like PERSON
FOLLOW_UP = "code-follow-up"  # the one visible run started for a headless run's Greenhouse code step (awake hours): as SITTING
PERSONAL = (PERSON, SITTING, FOLLOW_UP)
FOLLOW_UP_KEY = "gh_follow_ups"   # settings: {job id: awake.period} of the visible follow-ups started, one per job and period
# A form open for the person that ended with no clear outcome: they may have sent it unseen, so only they decide what is next.
OPENED_NOTE = ("Opened for you and closed without a confirmation. If you sent it, press Mark applied; otherwise press "
               "Reopen.")
IDLE_EXIT_S = 5.0
MAX_WORKERS = 10             # most unattended applications at the same time (setting apply_workers)
DEFAULT_WORKERS = 10
JOB_TIMEOUT_S = 300.0
JOB_TIMEOUT_LIMITS = (30, 3600)
AUTO_QUEUE_CAP = 50          # jobs waiting or running in the unattended lane
NEEDS_QUEUE_CAP = 50         # jobs waiting in Needs you before nothing more is queued
RESUME_EXTRA = 2             # places beyond the pool for jobs you just answered, so they run next to the new ones at once
PACED = ("SUBMITTED", "UNCONFIRMED", "FILLED")   # outcomes that count for the pause between applications
VENDOR_LIMIT = 5             # unattended jobs of the same form vendor running at once
LOOKAHEAD = 30               # waiting jobs looked at (best first) to find one whose vendor has room
CAP_POLL_S = 30.0            # how often a worker looks again while the daily cap or a vendor limit holds the queue
CAP_REASON = "daily cap reached, resumes at midnight"
GONE_NOTE = "the employer has taken this posting down"
VENDOR_REASON = "waiting for other applications to the same site to finish"
BREAKER_FAILS = 5            # failed runs in a row after which a vendor's jobs are paused
BREAKER_HOLD_S = 30 * 60     # how long they are paused, then one job of that vendor is let through to try again
FORM_FAILURES = ("could not read the", "the application form did not load", "stopped", "TimeoutError", "TargetClosedError",
                 "Error:")      # the notes of an ERROR that is the site's, not ours (see _form_failure)
SUBMIT_CLICKED_NOTE = ("Submit was clicked but jobwatch stopped before the result was seen: check the employer's confirmation "
                       "email before applying again")
STATE_POLL_S = 0.2           # how often a running application looks again at whether the job was marked not interested
CANCEL_POLL_S = 0.1          # how often the watchdog loop looks for a cancel
CANCEL_GRACE_S = 2.0         # how long a cancelled application gets to end by itself before its thread is left behind
QUIET_RECHECK_S = 30.0       # how old a quiet-alerts check (engine.update_quiet) a worker reuses before it starts a job
ABANDONED_HOLD = "{n} applications stopped answering and their browsers are still open: new applications wait until they close."
LAUNCH_FAILED = "could not start Chrome/Chromium"     # the runner's note when no browser would start (runner.launch_browser)
LAUNCH_FAILS = 3             # browser starts that failed in a row after which the unattended lane holds
LAUNCH_RETRY_S = 5 * 60      # while it holds, one job tries again this often
LAUNCH_HOLD = "jobwatch could not start Chrome: {why}; applying waits and tries one job again every 5 minutes."


def _engine():
    from . import engine
    return engine


def _linkedin_lane():
    from . import linkedinlane
    return linkedinlane


def _session_lanes():
    from . import sessionlane
    return sessionlane


class ApplyWorker:
    """Queued applications with status for the UI. Public API: submit, pending, auto_pending, live_ids, lane_load, breakers,
    paused_vendors, release_orphans, request_refill, status, wait_idle, set_workers, poke, heal, stop, cancel, current, detail, sleep, rng, idle_exit_s, cap_poll_s,
    job_timeout_s."""

    def __init__(self):
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._queued_ids: set = set()            # every job queued or running, both lanes
        self._auto_pending = 0
        self._idle = threading.Event()
        self._idle.set()
        self._stop = threading.Event()
        self._slots: Dict[str, dict] = {}         # running jobs: "assist" | "unattended-<n>" -> {lane, job_id, label, since, detail}
        # assist lane
        self._q: "queue.Queue" = queue.Queue()
        self._thread: Optional[threading.Thread] = None
        self._assist_ids: set = set()
        self._assist_waiting: Dict[int, tuple] = {}   # job id -> its entry in self._q while it waits (gone = cancelled)
        self._stops: Dict[int, threading.Event] = {}  # job id -> the Event a running job's runner polls (set by cancel)
        self._streak = False                      # an assist run finished and the assist lane has not been idle since
        self._last_end = 0.0
        # unattended lane
        self._heap: list = []                     # (apply_order_key, seq, item)
        self._seq = itertools.count()
        self._workers: Dict[int, threading.Thread] = {}
        self._wnum = itertools.count(1)
        self._max_workers = DEFAULT_WORKERS
        self._gh_holder: Optional[int] = None     # the follow-up job holding runner._GH_HOLD (_gh_follow_up), freed once
        self._abandoned: Dict[int, threading.Thread] = {}   # job id -> hung job thread the watchdog gave up on
        self._prio: set = set()                   # waiting or running unattended jobs the person just answered
        self._vendor: Dict[int, str] = {}         # waiting or running unattended job id -> form vendor
        self._hold = ""                           # why waiting jobs are not starting (daily cap, vendor limit), "" when they are
        self._breakers: Dict[str, dict] = {}      # form vendor -> {"fails": failed runs in a row, "until": epoch, "probe": job id or None}
        self._launch = _no_launch_failures()      # browser starts that failed in a row (LAUNCH_FAILS), the lane's hold for them
        # refill
        self._refill_lanes: set = set()
        self._refilling = False
        self._wakes = 0                            # poke()/heal() count: a wake-up while a worker reads the window is not lost
        self._refill_thread: Optional[threading.Thread] = None
        # replaceable so tests never really wait
        self.sleep: Callable[[float], None] = time.sleep
        self.rng = random.Random()
        self.idle_exit_s = IDLE_EXIT_S
        self.cap_poll_s = CAP_POLL_S
        self.job_timeout_s = JOB_TIMEOUT_S
        self.wall_clock: Callable[[], float] = time.time
        self.mono_clock: Callable[[], float] = time.monotonic

    # ------------------------------------------------------------------------------------------------ public API
    def submit(self, store, job_id: int, *, auto_submit: bool = False, extra_rules=None, origin: str = "ui",
               priority: bool = False) -> bool:
        """Queue one job; False when it is already queued or running (or applying is stopping) or when the user is not interested
        in it. origin "auto" or "answered" + auto_submit -> the unattended lane (best fit first); everything else -> the assist
        lane. "answered" skips the fit and the company cooldown re-check (a job you answered yourself) but not the words you exclude
        and a company you are not interested in; it is "auto" for the LinkedIn lane.
        `priority` (unattended lane only): a job you just answered. It goes before every waiting job, starts without the pause
        between applications and may use one of RESUME_EXTRA places beyond the pool, so it runs next to the new jobs at once."""
        lane = UNATTENDED if auto_submit and origin in ("auto", "answered") else ASSIST
        if _rejected(store, job_id):
            return False
        job = store.get_job(job_id)
        if _linkedin_lane().claims(store, job):
            return _linkedin_lane().LANE.submit(store, job_id, auto_submit=auto_submit, extra_rules=extra_rules,
                                                origin=_li_origin(origin), priority=priority)
        if _session_lanes().claims(store, job):     # a signed-in site's own lane and window (sessionlane.py)
            return _session_lanes().LANES.submit(store, job_id, auto_submit=auto_submit, extra_rules=extra_rules,
                                                 origin=_li_origin(origin), priority=priority)
        with self._lock:
            if self._stop.is_set() or job_id in self._queued_ids or job_id in self._abandoned:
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
            with self._lock:
                self._assist_waiting[job_id] = item
            self._q.put(item)
            return True
        key, vendor, workers = _order_key(store, job_id), _vendor_of(store, job_id), _workers_setting(store)
        with self._cond:
            if self._stop.is_set():
                self._done_locked(job_id, origin)
                return False
            self._vendor[job_id] = vendor
            if priority:
                self._prio.add(job_id)
            heapq.heappush(self._heap, ((0 if priority else 1,) + key, next(self._seq), item))
            self._max_workers = workers
            self._spawn_locked()
            self._cond.notify_all()
        return True

    def set_workers(self, n: int) -> None:
        """Resize the unattended pool now (the setting is also read again after every job)."""
        with self._cond:
            self._max_workers = max(1, min(MAX_WORKERS, int(n)))
            self._spawn_locked()
            self._cond.notify_all()

    def poke(self) -> None:
        """Wake every waiting worker, so a raised daily cap or a freed vendor slot is seen at once (not after cap_poll_s)."""
        with self._cond:
            self._wakes += 1
            self._cond.notify_all()

    def heal(self) -> int:
        """Start the threads waiting jobs need when none is left to take them (a worker or the assist thread that died or exited
        while jobs waited), and wake every waiting worker, so a raised daily cap, a freed vendor slot or an applying window that just
        opened is seen at once. -> how many threads it started. Never raises."""
        try:
            with self._cond:
                if self._stop.is_set():
                    return 0
                before = set(self._workers)
                self._spawn_locked()
                started = len(set(self._workers) - before)
                if self._assist_ids and (self._thread is None or not self._thread.is_alive()):
                    self._thread = threading.Thread(target=self._assist_loop, name="jobwatch-apply", daemon=True)
                    self._thread.start()
                    started += 1
                self._wakes += 1
                self._cond.notify_all()
                return started
        except Exception:
            return 0

    def cancel(self, job_id: int) -> bool:
        """The user is not interested in this job any more: a job still waiting in either lane is dropped on the spot (its place,
        its vendor slot and its auto count are released, nothing is recorded), and one that is running gets its stop Event set, so
        the runner closes the browser before it clicks Submit and the worker moves on to the next job. True when the job was
        waiting or running here."""
        job_id = int(job_id)
        with self._cond:
            dropped = [e for e in self._heap if e[-1][1] == job_id]
            if dropped:
                self._heap = [e for e in self._heap if e[-1][1] != job_id]
                heapq.heapify(self._heap)
            waiting = self._assist_waiting.pop(job_id, None)
            hit = bool(dropped) or waiting is not None
            for entry in dropped:
                self._done_locked(job_id, entry[-1][4])
            if not self._heap:
                self._hold = ""
            if waiting is not None:
                self._done_locked(job_id, waiting[4])
            running = self._stops.get(job_id)
            if running is not None:
                running.set()
                hit = True
            self._cond.notify_all()
        li = _linkedin_lane().LANE.cancel(job_id)
        return _session_lanes().LANES.cancel(job_id) or li or hit

    def stop(self, timeout: float = 30.0) -> bool:
        """Graceful shutdown: drop every waiting job (recorded as ERROR with db.STALE_QUEUED_NOTE: it comes back at once and the
        wait is not an attempt), let running jobs finish and wait up to `timeout` seconds for every apply thread to end. True when all ended. Accepts work again
        afterwards."""
        _linkedin_lane().LANE.begin_stop()      # the LinkedIn lane starts stopping now, not after these lanes drained
        _session_lanes().LANES.begin_stop()
        self._stop.set()
        dropped = []
        with self._cond:
            dropped += [e[-1] for e in self._heap]
            self._heap.clear()
            self._hold = ""
            self._breakers.clear()
            self._launch = _no_launch_failures()
            while True:
                try:
                    item = self._q.get_nowait()
                except queue.Empty:
                    break
                if item is not None:
                    dropped.append(item)
            for _, job_id, _, _, origin in dropped:
                self._done_locked(job_id, origin)
            self._assist_waiting.clear()
            self._refill_lanes.clear()
            self._cond.notify_all()
        self._q.put(None)
        from .db import STALE_QUEUED_NOTE
        for store, job_id, *_ in dropped:
            try:
                store.set_application(job_id, "ERROR", STALE_QUEUED_NOTE)
            except Exception:
                pass
        end = time.monotonic() + max(0.0, float(timeout))
        for t in self._threads():
            t.join(max(0.0, end - time.monotonic()))
        ok = not self._threads()
        ok = _linkedin_lane().LANE.stop(max(0.0, end - time.monotonic())) and ok
        ok = _session_lanes().LANES.stop(max(0.0, end - time.monotonic())) and ok
        with self._cond:
            self._breakers.clear()          # a run that finished after the clear above must not leave a half-counted failure
        self._stop.clear()
        return ok

    def auto_pending(self) -> int:
        with self._lock:
            return self._auto_pending

    def pending(self) -> int:
        """Jobs queued or being applied right now (both lanes, and hung jobs the watchdog gave up on)."""
        with self._lock:
            mine = self._queued_ids | set(self._abandoned)
        return len(mine | _linkedin_lane().LANE.live_ids() | _session_lanes().LANES.live_ids())

    def live_ids(self) -> set:
        """Ids of the jobs this process is working on: waiting or running in either lane, and hung ones the watchdog gave up on.
        A job whose latest application row is QUEUED and that is not in this set is not being worked on."""
        with self._lock:
            mine = set(self._queued_ids) | set(self._abandoned)
        return mine | _linkedin_lane().LANE.live_ids() | _session_lanes().LANES.live_ids()

    def lane_load(self, lane: str) -> int:
        """Jobs waiting or running in `lane`: the number the lane's cap (AUTO_QUEUE_CAP) is measured against. The waiting jobs of a
        vendor its breaker pauses are left out: they cannot start, and must not use up the room the other vendors' jobs need."""
        now = _engine().clock()
        with self._lock:
            return self._load_locked(now) if lane == UNATTENDED else len(self._assist_ids)

    def paused_vendors(self) -> set:
        """The form vendors whose waiting jobs cannot start now: their breaker is open, or its one probe job is running."""
        now = _engine().clock()
        with self._lock:
            return {v for v in self._breakers if self._paused_locked(v, now)}

    def breakers(self) -> Dict[str, dict]:
        """{vendor: {"fails": failed runs in a row, "until": epoch the pause ends, 0 when the vendor is not paused now}} for every
        vendor whose latest runs failed. A vendor whose pause ended stays here (until 0) while its probe has not succeeded."""
        now = _engine().clock()
        with self._lock:
            return {v: {"fails": b["fails"], "until": b["until"] if b["fails"] >= BREAKER_FAILS and b["until"] > now else 0}
                    for v, b in self._breakers.items() if b["fails"] > 0}

    def release_orphans(self, store, older_than_s: float = 0.0) -> List[int]:
        """Mark QUEUED rows nothing in this process is working on as ERROR (see Store.reset_stale_queued); returns the job ids."""
        return store.reset_stale_queued(self.live_ids(), older_than_s)

    def request_refill(self, store) -> None:
        """Ask for one background pass that queues eligible jobs into whatever room the lanes have (a dismissed job frees room in
        Needs you). Passes asked for while one runs are folded into it."""
        with self._lock:
            start = self._refill_locked(UNATTENDED)
            start = self._refill_locked(ASSIST) or start
        if start:
            self._start_refill(store)

    def status(self) -> dict:
        """{"current", "detail", "queued"} as before, plus "running" (jobs being applied now), "workers" (one dict per running job:
        lane, worker, job_id, label, since, detail) and "lanes" ({lane: {"running", "queued", ...}}). The unattended lane's "hold"
        also says which vendors a breaker pauses while their jobs wait, and "breakers" lists the open ones."""
        now = _engine().clock()
        with self._lock:
            workers = [dict(s) for s in sorted(self._slots.values(), key=lambda s: (s["lane"] != ASSIST, s["since"]))]
            running_u = self._running(UNATTENDED)
            assist_running = 1 if ASSIST in self._slots else 0
            waiting = [self._vendor.get(e[-1][1], "") for e in self._heap]
            lanes = {UNATTENDED: {"running": running_u, "queued": len(self._heap), "threads": len(self._workers),
                                  "max_threads": self._max_workers, "refilling": self._refilling, "cap": AUTO_QUEUE_CAP,
                                  "hold": self._hold or self._breaker_text_locked(waiting, now),
                                  "breakers": [{"vendor": v, "label": _vendor_label(v), "fails": b["fails"], "until": b["until"],
                                                "text": _breaker_sentence(v, b, now)}
                                               for v, b in sorted(self._breakers.items())
                                               if b["fails"] >= BREAKER_FAILS and b["until"] > now]},
                     ASSIST: {"running": assist_running, "queued": max(0, len(self._assist_ids) - assist_running)}}
            queued = max(0, len(self._queued_ids) - len(workers))
        li = _linkedin_lane().LANE.status()
        lanes[_linkedin_lane().LANE_KEY] = {k: li[k] for k in ("running", "queued", "hold", "signing_in")}
        if li["worker"]:
            workers.append(li["worker"])
        queued += li["queued"]
        for site, st in _session_lanes().LANES.status()["lanes"].items():
            lanes["session:" + site] = {k: st[k] for k in ("running", "queued", "hold", "signing_in")}
            if st["worker"]:
                workers.append(st["worker"])
            queued += st["queued"]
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

    def _threads(self) -> List[threading.Thread]:
        with self._lock:
            ts = list(self._workers.values()) + list(self._abandoned.values()) + [self._thread, self._refill_thread]
        return [t for t in ts if t is not None and t.is_alive() and t is not threading.current_thread()]

    def _done_locked(self, job_id: int, origin: str) -> None:
        if origin == FOLLOW_UP and self._gh_holder == job_id:
            self._gh_holder = None      # the follow-up held the one code-step window from its start: freed exactly once
            _release_gh_slot()
        self._queued_ids.discard(job_id)
        self._assist_ids.discard(job_id)
        self._vendor.pop(job_id, None)
        self._prio.discard(job_id)
        if origin == "auto":
            self._auto_pending = max(0, self._auto_pending - 1)
        if not self._queued_ids and not self._refilling:
            self._idle.set()

    def _run_one(self, store, job_id, auto_submit, rules, *, unattended, slot, stop=None, origin="") -> None:
        try:
            self._do(store, job_id, auto_submit, rules, unattended=unattended, slot=slot, stop=stop, origin=origin)
        except Exception as e:  # never die
            _record_error(store, job_id, e)

    def _gh_follow_up(self, store, job: dict) -> bool:
        """A headless unattended run ended at Greenhouse's code step (nothing sent): in the awake hours (awake.now), in Auto mode,
        inside the applying hours and never in practice mode, start ONE visible run of the job (origin FOLLOW_UP: filled, its
        first Submit pressed when nothing is missing, then the code-step hold for the person). It takes the one code-step slot
        (runner._GH_HOLD) now and _done_locked frees it when that run ends, so no other held window opens meanwhile; at most
        once per job and awake period (FOLLOW_UP_KEY). Otherwise the job waits for Clear checks. -> whether it was started."""
        eng = _engine()
        jid = int(job["id"])
        try:
            profile = eng.load_profile() if eng.profile_exists() else None
            if profile is None or not _follow_up_ok(store, profile) or _linkedin_lane().claims(store, job) \
                    or _session_lanes().claims(store, job):
                return False
            period = _awake.period(store)
            done = store.get_setting(FOLLOW_UP_KEY, {})
            done = dict(done) if isinstance(done, dict) else {}
            if done.get(str(jid)) == period:
                return False
        except Exception:
            return False
        from .apply import runner as _runner
        if not _runner._GH_HOLD.acquire(blocking=False):
            return False                # another code-step window is open: this job waits for Clear checks
        with self._lock:
            self._gh_holder = jid
        started = False
        try:
            done.pop(str(jid), None)
            done[str(jid)] = period
            store.set_setting(FOLLOW_UP_KEY, dict(list(done.items())[-200:]))
            started = self.submit(store, jid, auto_submit=False, origin=FOLLOW_UP)
        except Exception:
            started = False
        if not started:
            with self._lock:
                mine = self._gh_holder == jid
                if mine:
                    self._gh_holder = None
            if mine:
                _release_gh_slot()
        return started

    def _gap(self, store, last_end: float, slot: dict) -> None:
        """Random gap in [apply_gap_min, apply_gap_max] seconds since this thread's previous automatic application."""
        try:
            p = _engine()._pacing(store)
            lo, hi = p["apply_gap_min"], p["apply_gap_max"]
            wait = (self.rng.uniform(lo, hi) if hi > 0 else 0.0) - (time.time() - last_end)
            if wait > 0:
                with self._lock:
                    slot["detail"] = f"pausing {int(round(wait))} s between applications"
                    slot["resume_at"] = time.time() + wait
                self.sleep(wait)
                with self._lock:
                    slot.pop("resume_at", None)
        except Exception:
            pass

    # ------------------------------------------------------------------------------------------------ refill
    def _refill_locked(self, lane: str) -> bool:
        """Ask for a refill of `lane`; True when the caller must start the (single) refill thread."""
        if self._stop.is_set():
            return False
        self._refill_lanes.add(lane)
        self._idle.clear()
        if self._refilling:
            return False
        self._refilling = True
        return True

    def _start_refill(self, store) -> None:
        t = threading.Thread(target=self._refill_loop, args=(store,), name="jobwatch-apply-refill", daemon=True)
        with self._lock:
            self._refill_thread = t
        try:
            t.start()
        except Exception:
            with self._lock:
                self._refilling = False
                self._refill_lanes.clear()
                if not self._queued_ids:
                    self._idle.set()

    def _refill_loop(self, store) -> None:
        while True:
            with self._lock:
                lanes, self._refill_lanes = self._refill_lanes, set()
                if not lanes or self._stop.is_set():
                    self._refilling = False
                    if not self._queued_ids:
                        self._idle.set()
                    return
            for lane in sorted(lanes):
                try:
                    _engine().refill_queue(store, lane)
                except Exception:
                    pass

    # ------------------------------------------------------------------------------------------------ assist lane
    def _assist_loop(self) -> None:
        while True:
            try:
                item = self._q.get(timeout=self.idle_exit_s)
            except queue.Empty:
                item = None
            if item is None:
                with self._lock:
                    if self._stop.is_set() or not self._assist_ids:
                        if self._thread is threading.current_thread():
                            self._thread = None
                        return
                continue
            store, job_id, auto_submit, rules, origin = item
            if origin in ("auto", "answered") and _engine().paused(store):
                with self._lock:
                    waiting = self._assist_waiting.get(job_id) is item and not self._stop.is_set()
                if waiting:                 # Pause holds what Auto sent (still QUEUED): back in line, your own runs go first
                    self._q.put(item)
                    self._stop.wait(min(float(self.cap_poll_s), 1.0))
                continue
            slot = {"lane": ASSIST, "worker": 0, "job_id": job_id, "label": "", "since": time.time(), "detail": "starting"}
            stop = threading.Event()
            with self._lock:
                if self._assist_waiting.get(job_id) is not item:
                    continue                    # cancelled while it waited: cancel() already released its place
                del self._assist_waiting[job_id]
                self._slots[ASSIST] = slot
                self._stops[job_id] = stop
                streak, last = self._streak, self._last_end
            start = False
            try:
                if origin == "auto" and streak:
                    self._gap(store, last, slot)
                self._run_one(store, job_id, auto_submit, rules, unattended=False, slot=slot, stop=stop, origin=origin)
            except Exception as e:
                _record_error(store, job_id, e)
            finally:
                with self._lock:
                    self._stops.pop(job_id, None)
                    self._slots.pop(ASSIST, None)
                    if origin == "auto" and not (self._assist_ids - {job_id}):
                        start = self._refill_locked(ASSIST)
                    self._done_locked(job_id, origin)
                    self._last_end, self._streak = time.time(), bool(self._assist_ids)
            if start:
                self._start_refill(store)

    # --------------------------------------------------------------------------------------------- unattended lane
    def _places_locked(self) -> int:
        """Jobs the unattended lane may run at once: the pool, plus the places of jobs you just answered (at most RESUME_EXTRA)."""
        return self._max_workers + min(RESUME_EXTRA, len(self._prio))

    def _spawn_locked(self) -> None:
        for n in [n for n, t in self._workers.items() if not t.is_alive()]:
            del self._workers[n]
        need = min(self._places_locked(), len(self._heap) + self._running(UNATTENDED))
        while len(self._workers) < need and not self._stop.is_set():
            n = next(self._wnum)
            t = threading.Thread(target=self._worker, args=(n,), name=f"jobwatch-apply-{n}", daemon=True)
            self._workers[n] = t
            t.start()

    def _vendor_running_locked(self, vendor: str) -> int:
        return sum(1 for sl in self._slots.values() if sl["lane"] == UNATTENDED and sl.get("vendor") == vendor)

    def _pick_locked(self, only_answered: bool = False, closed: str = ""):
        """(heap entry, "") for the best waiting job that may start now, else (None, why not). Over the daily cap or outside the
        applying hours (`closed`: their text, read by the caller without the lock) nothing starts (the rows stay QUEUED); otherwise
        the best of the first LOOKAHEAD entries whose vendor has fewer than VENDOR_LIMIT running and is not paused by its breaker
        (a paused vendor's entries do not use up the lookahead). A vendor whose pause is over lets exactly one job through as its
        probe. `only_answered`: the pool is full, so only a job you just answered may use the extra places."""
        store = self._heap[0][-1][0]
        eng = _engine()
        if eng.daily_cap_reached(store, self._running(UNATTENDED) + self._ext_unmarked_locked(store)):
            return None, _cap_reason(store)
        if closed:
            return None, closed
        if only_answered and self._heap[0][-1][1] not in self._prio:
            return None, ""
        now = eng.clock()
        skipped, pick, looked, paused = [], None, 0, []
        try:
            while self._heap and looked < LOOKAHEAD:
                entry = heapq.heappop(self._heap)
                if only_answered and entry[-1][1] not in self._prio:
                    skipped.append(entry)
                    break
                vendor = self._vendor.get(entry[-1][1], "")
                if self._paused_locked(vendor, now):
                    skipped.append(entry)
                    paused.append(vendor)
                    continue
                if not vendor or self._vendor_running_locked(vendor) < (1 if _learned.probing(vendor) else VENDOR_LIMIT):
                    pick = entry
                    break
                skipped.append(entry)
                looked += 1
        finally:
            for entry in skipped:
                heapq.heappush(self._heap, entry)
        if pick is None:
            return None, self._breaker_text_locked(paused, now) or VENDOR_REASON
        breaker = self._breakers.get(self._vendor.get(pick[-1][1], ""))
        if breaker and breaker["fails"] >= BREAKER_FAILS:
            breaker["probe"] = pick[-1][1]
        return pick, ""

    def _ext_unmarked_locked(self, store) -> int:
        """The jobs waiting for the browser extension that hold a place of the daily cap before any Submit marker of theirs, as
        the Submit marker counts them (linkedinlane.pool_unmarked; the running unattended jobs are counted by the caller). Reads
        the store only, never this queue's status (its lock is held). 0 when it cannot be read: the marker still refuses."""
        eng = _engine()
        running = {sl.get("job_id") for sl in self._slots.values() if sl["lane"] == UNATTENDED}
        try:
            return sum(1 for i in {int(x) for x in eng.ext_waiting_ids(store)} - running if not eng.submit_clicked(store, i))
        except Exception:
            return 0

    def _paused_locked(self, vendor: str, now: float) -> bool:
        """The vendor's breaker is open (its pause has not ended) or its one probe job is still running."""
        b = self._breakers.get(vendor)
        return bool(b) and b["fails"] >= BREAKER_FAILS and (b["until"] > now or b["probe"] is not None)

    def _note_locked(self, vendor: str, job_id: int, status: str, now: float) -> str:
        """Count one finished unattended run for its vendor: ERROR is a failure; SUBMITTED, UNCONFIRMED and FILLED reset the count;
        anything else (a question for you, SKIPPED, a cancel, no browser, an ERROR that is not the site's, see _counted_result)
        counts neither way and frees a probe slot. -> the breaker sentence when this run opened (or reopened) the vendor's
        breaker, else ""."""
        if not vendor:
            return ""
        b = self._breakers.get(vendor)
        if status in PACED:
            self._breakers.pop(vendor, None)
        elif status == "ERROR":
            b = self._breakers.setdefault(vendor, {"fails": 0, "until": 0.0, "probe": None})
            probing = b["probe"] == job_id
            b["fails"] += 1
            if probing:
                b["probe"] = None
            if b["fails"] >= BREAKER_FAILS and (probing or b["until"] <= now):
                b["until"] = now + BREAKER_HOLD_S
                return _breaker_sentence(vendor, b, now)
        elif b and b["probe"] == job_id:
            b["probe"] = None
        return ""

    def _launch_note_locked(self, slot: dict, job_id: int, now: float) -> str:
        """Count one finished unattended job for the browser-start hold: a browser that would not start (slot "launch_failed")
        is one more failure in a row, LAUNCH_FAILS of them hold the lane (one job tries again every LAUNCH_RETRY_S); a run whose
        browser opened (slot "opened") clears it. -> the hold sentence when this job opened the hold, else "" (said once)."""
        st = self._launch
        if st["probe"] == job_id:
            st["probe"] = None
        why = slot.get("launch_failed")
        if not why:
            if slot.get("opened"):
                self._launch = _no_launch_failures()
            return ""
        st["fails"] += 1
        st["text"] = LAUNCH_HOLD.format(why=_launch_reason(why))
        if st["fails"] < LAUNCH_FAILS:
            return ""
        was_open = st["until"] > 0
        st["until"] = now + LAUNCH_RETRY_S
        return "" if was_open else st["text"]

    def _launch_hold_locked(self, now: float) -> str:
        """The browser-start hold ("" when the browser started lately, or when its retry is due and no job is trying)."""
        st = self._launch
        if st["fails"] < LAUNCH_FAILS or (st["until"] <= now and st["probe"] is None):
            return ""
        return st["text"]

    def _breaker_text_locked(self, vendors, now: float) -> str:
        """One sentence per vendor of `vendors` whose breaker is open, joined; "" when none is."""
        parts = [_breaker_sentence(v, self._breakers[v], now) for v in dict.fromkeys(vendors)
                 if v in self._breakers and self._breakers[v]["fails"] >= BREAKER_FAILS and self._breakers[v]["until"] > now]
        return " ".join(parts) + " Other sites keep going." if parts else ""

    def _load_locked(self, now: float) -> int:
        waiting = sum(1 for e in self._heap if not self._paused_locked(self._vendor.get(e[-1][1], ""), now))
        return waiting + self._running(UNATTENDED)

    def _window_hold(self, store) -> str:
        """The applying-hours hold ("" while open), else the hold of too many hung runs (ABANDONED_HOLD). It is a handful of
        database reads, so the queue lock is released while they run: status() and the other workers must not wait for them."""
        eng = _engine()
        self._lock.release()
        try:
            return eng.pause_text(store) or eng.apply_window_text(store) or _abandoned_hold(store)
        finally:
            self._lock.acquire()

    def _put_back_locked(self, entry, key: str, why: str) -> None:
        """A picked job that must not start after all (the window closed or its vendor was paused while this worker paused between
        applications): back in the heap with its place, its slot released. It stays QUEUED; nothing is recorded."""
        job_id = entry[-1][1]
        heapq.heappush(self._heap, entry)
        self._slots.pop(key, None)
        b = self._breakers.get(self._vendor.get(job_id, ""))
        if b and b["probe"] == job_id:
            b["probe"] = None
        self._hold = why
        self._cond.notify_all()

    def _held_after_gap(self, store, entry, key: str) -> bool:
        """After the pause between applications: when the applying hours have closed or the job's vendor was paused meanwhile, the job
        goes back in the heap and True is returned (the pause can be minutes long)."""
        eng = _engine()
        closed = eng.pause_text(store) or eng.apply_window_text(store) or _abandoned_hold(store)
        now = eng.clock()
        job_id = entry[-1][1]
        with self._cond:
            vendor = self._vendor.get(job_id, "")
            b = self._breakers.get(vendor)
            paused = bool(b) and b["fails"] >= BREAKER_FAILS and (b["until"] > now or b["probe"] not in (None, job_id))
            if not closed and not paused:
                return False
            self._put_back_locked(entry, key, closed or self._breaker_text_locked([vendor], now) or VENDOR_REASON)
            return True

    def _take_locked(self, wnum: int):
        """The next heap entry for this worker, or None when it must exit (stopping, pool too big, idle too long). A worker
        never exits while jobs wait: it looks again every cap_poll_s when the daily cap or a vendor limit holds them."""
        deadline = time.monotonic() + self.idle_exit_s
        while True:
            if self._stop.is_set() or len(self._workers) > self._places_locked():
                break
            if self._heap and self._running(UNATTENDED) < self._places_locked():
                wakes = self._wakes
                closed = self._window_hold(self._heap[0][-1][0])
                if self._stop.is_set() or not self._heap or self._running(UNATTENDED) >= self._places_locked():
                    continue                    # the queue changed while the lock was released
                closed = closed or self._launch_hold_locked(_engine().clock())
                entry, why = self._pick_locked(self._running(UNATTENDED) >= self._max_workers, closed)
                self._hold = why
                if entry is not None:
                    if self._launch["fails"] >= LAUNCH_FAILS:
                        self._launch["probe"] = entry[-1][1]     # the one job that tries the browser again
                    return entry
                deadline = time.monotonic() + self.idle_exit_s
                if self._wakes == wakes:            # a poke while the window was read (lock released) looks again at once
                    self._cond.wait(self.cap_poll_s)
                continue
            left = deadline - time.monotonic()
            if left <= 0:
                break
            self._cond.wait(left)
        self._workers.pop(wnum, None)
        return None

    def _worker(self, wnum: int) -> None:
        key = f"{UNATTENDED}-{wnum}"
        last_end: Optional[float] = None
        after_answered = False
        try:
            while True:
                with self._cond:
                    entry = self._take_locked(wnum)
                    if entry is None:
                        return
                    store, job_id, auto_submit, rules, origin = entry[-1]
                    answered = job_id in self._prio
                    slot = {"lane": UNATTENDED, "worker": wnum, "job_id": job_id, "label": "", "since": time.time(),
                            "detail": "starting", "vendor": self._vendor.get(job_id, "")}
                    self._slots[key] = slot
                back = False
                try:
                    _engine().update_quiet(store, max_age=QUIET_RECHECK_S)
                    if last_end is not None and not (answered and not after_answered):
                        self._gap(store, last_end, slot)
                        back = self._held_after_gap(store, entry, key)
                    if not back:
                        self._guarded(store, job_id, auto_submit, rules, slot, wnum, origin)
                except Exception as e:
                    _record_error(store, job_id, e)
                finally:
                    if back:
                        continue
                    workers = _workers_setting(store)
                    result = "" if slot.get("slept") else _counted_result(store, job_id)   # a sleep, not the site, broke it
                    now = _engine().clock()
                    with self._cond:
                        self._slots.pop(key, None)
                        opened = self._note_locked(slot["vendor"], job_id, result, now)
                        opened = self._launch_note_locked(slot, job_id, now) or opened
                        free = AUTO_QUEUE_CAP - self._load_locked(now)
                        start = free > 0 and self._refill_locked(UNATTENDED)
                        self._done_locked(job_id, origin)
                        self._max_workers = workers
                        self._spawn_locked()
                        self._cond.notify_all()
                    if opened:
                        _warn(store, opened)
                    if slot.get("gh_follow_up"):
                        self._gh_follow_up(store, store.get_job(job_id) or {"id": job_id})
                    paced = _paced(store, job_id)
                    if paced:
                        last_end = time.time()
                    after_answered = answered and paced
                if start:
                    self._start_refill(store)
        finally:
            with self._cond:
                if self._workers.get(wnum) is threading.current_thread():
                    del self._workers[wnum]
                self._cond.notify_all()

    def _guarded(self, store, job_id: int, auto_submit: bool, rules, slot: dict, wnum: int, origin: str = "") -> None:
        box = {"done": False}
        stop = threading.Event()
        with self._lock:
            self._stops[job_id] = stop

        def body():
            try:
                self._run_one(store, job_id, auto_submit, rules, unattended=True, slot=slot, stop=stop, origin=origin)
            finally:
                with self._lock:
                    box["done"] = True
                    if self._abandoned.get(job_id) is threading.current_thread():
                        del self._abandoned[job_id]

        t = threading.Thread(target=body, name=f"jobwatch-apply-job-{wnum}", daemon=True)
        t.start()
        limit = _job_timeout(store, self.job_timeout_s)
        wall, mono = self.wall_clock(), self.mono_clock()
        end = mono + limit
        try:
            while t.is_alive():
                now_wall, now_mono = self.wall_clock(), self.mono_clock()
                slept = _power.asleep_for(now_wall - wall, CANCEL_POLL_S)
                if slept:                               # the computer slept: that time is not the job's (at most a full limit from now)
                    end = min(end + min(slept, max(0.0, now_mono - mono)), now_mono + limit)
                    with self._lock:
                        slot["slept"] = True
                wall, mono = now_wall, now_mono
                with self._lock:
                    end = max(end, float(slot.get("hold_until") or 0.0))     # a code step held open for the person
                if now_mono >= end:
                    break
                t.join(min(CANCEL_POLL_S, end - now_mono))
                if stop.is_set():                       # cancelled: the runner is closing its browser; do not wait for it
                    t.join(CANCEL_GRACE_S)
                    with self._lock:
                        if not box["done"]:
                            self._abandoned[job_id] = t
                    return
        finally:
            with self._lock:
                self._stops.pop(job_id, None)
        with self._lock:
            if box["done"]:
                return
            self._abandoned[job_id] = t
        stop.set()
        mins = max(1, int(round(limit / 60.0))) if limit >= 60 else 0
        took = f"{mins} min" if mins else f"{limit:g} s"
        try:
            note = f"stopped after {took} without finishing (the page did not respond)"
            if _clicked(store, job_id):
                return
            store.set_application(job_id, "ERROR", note)
            _reasons.run_attempt(store, store.get_job(job_id) or {"id": job_id}, "ERROR", note)
            store.log_event("warn", f"apply watchdog: job {job_id} took longer than {took}, its slot goes to the next job")
        except Exception:
            pass

    # ------------------------------------------------------------------------------------------------- one job
    def _do(self, store, job_id: int, auto_submit: bool, extra_rules, *, unattended: bool = False,
            slot: Optional[dict] = None, stop: Optional[threading.Event] = None, origin: str = "") -> None:
        eng = _engine()
        slot = slot if slot is not None else {}
        job = store.get_job(job_id)
        if not job:
            return
        if job.get("state") == "dismissed":
            _log(store, f"skipped a waiting application: you marked job {job_id} not interested")
            return
        if origin == FOLLOW_UP and not _follow_up_ok(store):
            from .apply import runner as _runner          # Auto mode, the hours or practice changed while it waited
            store.set_application(job_id, "NEEDS_HUMAN", _runner.GH_CODE_NOTE)
            return
        if _linkedin_lane().claims(store, job):     # LinkedIn Easy Apply has its own lane and window (linkedinlane.py)
            _linkedin_lane().LANE.submit(store, job_id, auto_submit=auto_submit, extra_rules=extra_rules,
                                         origin=_li_origin(origin))
            return
        if _session_lanes().claims(store, job):     # so has every signed-in site (sessionlane.py)
            _session_lanes().LANES.submit(store, job_id, auto_submit=auto_submit, extra_rules=extra_rules,
                                          origin=_li_origin(origin))
            return
        label = f"{job.get('company', '')}: {job.get('title', '')}"
        with self._lock:
            slot.update(job_id=job_id, label=label, since=time.time(), detail="reading the form")
        _event(store, job_id, "started", "started working on this application")

        def set_detail(msg: str) -> None:
            with self._lock:
                slot["detail"] = str(msg)[:160]

        polled = {"at": 0.0, "gone": False}

        def stopped() -> bool:
            if stop is not None and stop.is_set():
                return True
            now = time.monotonic()
            if not polled["gone"] and now - polled["at"] >= STATE_POLL_S:
                polled["at"], polled["gone"] = now, _rejected(store, job_id)
            return polled["gone"]

        def on_event(level, msg):
            set_detail(msg)
            try:
                store.log_event(level, str(msg)[:300])
            except Exception:
                pass

        proof: Dict[str, object] = {}
        refused: Dict[str, str] = {}

        def on_record(kind, data):
            if kind == "opened":
                with self._lock:
                    slot["opened"] = True
            if kind == "opened" and not _rejected(store, job_id):
                url = _record.safe_url(data.get("url"))
                _event(store, job_id, "opened", f"opened {url}" if url else "opened the application page", {"url": url})
            elif kind == "waiting":         # the runner keeps a code step open for the person: the watchdog waits for it
                with self._lock:
                    slot["hold_until"] = self.mono_clock() + float((data or {}).get("seconds") or 0) + 60.0
                if unattended or origin == FOLLOW_UP:
                    _notify.notify(f"Needs you now: {job.get('company', '')}",
                                   f"Greenhouse emailed you a code for {job.get('title', '')}: type it in the open window and "
                                   "press Submit application.", True, "Type the emailed code now.", link=f"/job/{job_id}",
                                   job_id=job_id, kind="needs")
            elif kind == "submitting":      # the daily cap read again and the marker written under the lanes' one lock
                lane = _linkedin_lane()
                why = lane.refuse_submit(store, job_id, False)
                if why:
                    refused["why"] = why
                    raise lane.SubmitRefused(lane.UNSENT_WHY.get(why, why))     # runner._emit: False, Submit is not pressed
                proof[kind] = data
            else:
                proof[kind] = data

        api = eng.apply_api()
        verdict, why = eng._preflight(api, job)
        if verdict:
            store.set_verdict(job_id, verdict, why)
        if verdict == "alert":       # a site we cannot fill: never open a browser, send the user the link
            store.set_application(job_id, "SKIPPED", why)
            _reasons.run_attempt(store, job, "SKIPPED", why)
            if job.get("tier") == "strong":
                eng._apply_now_alert(dict(job, apply_reason=why))
            return
        answers = answers_for_job(api.load_answers() or {}, job)
        if extra_rules:
            answers = dict(answers)
            answers["rules"] = list(extra_rules) + list(answers.get("rules") or [])
        set_detail("checking that the job still fits and is still open")
        found = _recheck(store, job_id, origin == "auto", answers, eng.clock(), answered=origin == "answered")
        if not found.ok:
            _block(store, job_id, job, found)
            return
        try:
            plan = api.build_plan(job, answers)
        except PostingGone:
            _block(store, job_id, job, _guards.Verdict(False, _guards.POSTING_CLOSED, GONE_NOTE))
            return
        except Exception as e:
            diagnostics.log_exception("read form", e)
            store.set_application(job_id, "ERROR", f"could not read the form: {type(e).__name__}")
            _reasons.run_attempt(store, job, "ERROR", "could not read the form")
            on_event("error", f"could not read the form for {label}: {type(e).__name__}")
            return
        plan, answers = _ai_first(store, api, job, plan, answers)
        if _rejected(store, job_id):
            return
        verdict, why = eng._preflight(api, job, plan)
        if verdict:
            store.set_verdict(job_id, verdict, why)
        missing = list(getattr(plan, "missing", None) or [])
        # a run the person started in the visible window opens with questions left for them (runner.run_apply attended)
        attended = bool(missing) and not unattended and not auto_submit and origin in PERSONAL and eng._accepts(api.run_apply,
                                                                                                                  "attended")
        if missing and not attended:
            cats = ", ".join(sorted(eng._plan_categories(plan, missing)))
            labels = "; ".join(str(getattr(q, "label", q))[:50] for q in missing)
            _log_answers(store, job_id, lambda: _planned_rows(plan))
            # Only complete forms are attempted: an incomplete one is parked without a browser, an attempt or an alert; it waits
            # in the capped inbox when one of its questions is there (engine.inbox), else it is Manual (engine.bucket).
            store.set_application(job_id, "NEEDS_HUMAN", f"missing: {labels} [{cats}]")
            return
        note = ""
        practice = promoted = probe = headless_run = False
        if unattended:
            pacing = eng._pacing(store)
            strict = bool(pacing.get("strict_captcha", 0))
            practice = auto_submit and eng.practice_on(store)
            note = unattended_block(plan, verdict, why, strict)
            if note:
                status = "NEEDS_HUMAN"
                on_event("warn", f"left for you ({label}): {note}")
        if not note:
            set_detail("filling the form in a background browser" if unattended else "filling the form in your browser")
            kw = {"auto_submit": auto_submit and not practice, "on_event": on_event, "headless": False}
            if unattended:
                kw["headless"] = headless_run = bool(pacing.get("apply_headless", 1))
                if eng._accepts(api.run_apply, "unattended"):
                    kw["unattended"] = True
                if eng._accepts(api.run_apply, "strict_captcha"):
                    kw["strict_captcha"] = strict
            if eng._accepts(api.run_apply, "code_wait"):
                if origin in (SITTING, FOLLOW_UP) and not missing and not unattended and not eng.practice_on(store) \
                        and _auto_mode_now(eng) and _gh_code_job(store, job_id):
                    # Clear checks presses Greenhouse's first Submit; you type the code
                    kw["auto_submit"] = kw["code_wait"] = True
                elif unattended and kw["auto_submit"] and not kw["headless"] and _awake.now(store) \
                        and _awake.follow_up_on(store):
                    kw["code_wait"] = True       # awake hours: Greenhouse's code step stays open for you (one window at a time)
            if stopped():
                return
            if eng._accepts(api.run_apply, "should_stop"):
                kw["should_stop"] = stopped
            held: Dict[str, bool] = {}

            def pre_submit(page_text: str):
                nonlocal practice
                if unattended and auto_submit and not practice and eng.practice_on(store):    # switched on while it ran
                    practice = True
                    return "FILLED", eng.PRACTICE_NOTE
                if promoted and not _still_promoted(store, source):
                    note = (f"missing: {_learned.label(source)} waits for you to submit: trusting the sites you completed by "
                            "hand is off or this site was dropped back [needs review]")
                    held["blocked"] = True
                    try:
                        store.set_application(job_id, "NEEDS_HUMAN", note)
                        store.log_event("warn", f"not submitted ({label}): {note}")
                    except Exception:
                        pass
                    _notify_outcome(job, job_id, "NEEDS_HUMAN", note)
                    return "NEEDS_HUMAN", note
                again = _recheck(store, job_id, origin == "auto", answers, eng.clock(), page_text, origin == "answered")
                if again.ok:
                    return None
                held["blocked"] = True
                return _block(store, job_id, job, again)

            if eng._accepts(api.run_apply, "pre_submit"):
                kw["pre_submit"] = pre_submit
            if eng._accepts(api.run_apply, "on_record"):
                kw["on_record"] = on_record
            if attended:
                kw["attended"] = True
            source = str(job.get("source") or "")
            promoted = bool(unattended and kw["auto_submit"] and verdict == "auto" and _learned.promoted_on(source))
            probe = promoted and _learned.probing(source)
            status, note = api.run_apply(job, answers, **kw)
            if (attended and status == "FILLED") or (origin in PERSONAL and status == "NEEDS_HUMAN"
                                                     and str(note or "").startswith("unfilled: ")):
                status, note = "NEEDS_HUMAN", OPENED_NOTE     # the window waited for the person and nothing was seen
            if held:
                return              # pre_submit stopped the run before the Submit click and recorded why
            if refused and "submitting" not in proof:      # back to waiting: nothing was pressed and this run is no attempt
                if not _rejected(store, job_id):
                    store.log_event("info", f"job {job_id}: {_linkedin_lane().unsent(store, job_id, refused['why'])}"[:300])
                return
            if "submitting" in proof and status in ("ERROR", "NO_BROWSER"):
                status, note = "UNCONFIRMED", SUBMIT_CLICKED_NOTE
            if status in PACED:
                with self._lock:
                    slot["opened"] = True
            if unattended and status == "NO_BROWSER" and str(note or "").startswith(LAUNCH_FAILED):
                from .db import STALE_QUEUED_NOTE
                with self._lock:
                    slot["launch_failed"] = str(note)
                store.set_application(job_id, "ERROR", STALE_QUEUED_NOTE)     # back to waiting; not an attempt
                return
            if status == "ERROR" and stopped():
                return              # the watchdog already recorded this job as ERROR, or you are not interested in it any more
            if practice and status == "FILLED":
                shot = str(note or "").rpartition("screenshot: ")[2] if "screenshot: " in str(note or "") else ""
                note = eng.PRACTICE_NOTE + (f"; screenshot: {shot}" if shot else "")
                eng.practice_written(store)
        if status not in FINAL_APP_STATUSES and _rejected(store, job_id):
            return
        if "answers" in proof:
            _log_answers(store, job_id, lambda: proof["answers"])
        elif status in ("FILLED", "SUBMITTED", "UNCONFIRMED"):
            _log_answers(store, job_id, lambda: _record.fill_rows(getattr(plan, "fills", None) or [], None, filled_default=True))
        if (status == "NEEDS_HUMAN" and "submitting" not in proof and origin in ("auto", "answered")
                and _passing_fill_failure(note)):
            if _retry_left(store, job_id):
                status, note = "ERROR", eng.RETRY_ONCE_PREFIX + str(note or "")    # Submit never clicked: one more try later
            else:
                note = eng.manual_note(note)    # the one retry failed too: Manual (you open it and apply)
        if status == "NEEDS_HUMAN" and "submitting" in proof and _gh_not_sent(note):
            from .sessionlane import NOTHING_SENT_NOTE      # Greenhouse took nothing: the marker before it is no press
            store.set_application(job_id, "ERROR", NOTHING_SENT_NOTE)
        store.set_application(job_id, status, note or "")
        if status == "SUBMITTED" and isinstance(proof.get("confirmation"), dict):
            _log_confirmation(store, job_id, proof["confirmation"])
        if status in ("SUBMITTED", "UNCONFIRMED"):
            from . import proof as _proof
            _proof.capture(store, job_id, (proof.get("sent_screenshot") or {}).get("screenshot", ""))
        _learn(store, job, status, note or "", proof, promoted, probe)
        if status != "SKIPPED":
            _reasons.run_attempt(store, job, status, note or "", plan, auto_submit and not practice)
        if practice and status == "FILLED":
            _notify.notify(f"Practice run: {job.get('company', '')}", f"{job.get('title', '')}: filled, nothing was sent.", False,
                           link=f"/job/{job_id}", job_id=job_id, kind="apply")
            return
        if not str(note or "").startswith((eng.RETRY_ONCE_PREFIX, eng.MANUAL_PREFIX)):    # a retry or Manual: no alert
            _notify_outcome(job, job_id, status, note)
        if unattended and headless_run and status == "NEEDS_HUMAN" and _gh_code_note(note):
            with self._lock:
                slot["gh_follow_up"] = True     # the worker starts the visible follow-up once this job has left the lane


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


def _recheck(store, job_id: int, auto: bool, answers: dict, now: float, page_text: str = "",
             answered: bool = False) -> "_guards.Verdict":
    """guards.recheck of the job as the store holds it now, with the profile as it is saved now. For a job jobwatch applies to by
    itself (`auto`, `answered`) a check that cannot run (the profile file cannot be read, the store fails) holds the job
    (guards.CHECK_FAILED) instead of letting it through."""
    try:
        job = store.get_job(job_id)
        if not job:
            return _guards.OK
        eng = _engine()
        profile = eng.load_profile(strict=True) if eng.profile_exists() else _guards.Profile()
        return _guards.recheck(job, profile, answers, now, store=store, auto=auto, page_text=page_text, answered=answered)
    except Exception as e:
        if not (auto or answered):
            return _guards.OK
        _log(store, f"could not re-check job {job_id} before applying ({type(e).__name__}): left for later")
        return _guards.Verdict(False, _guards.CHECK_FAILED, _guards.CHECK_FAILED_NOTE)


def _block(store, job_id: int, job: dict, v: "_guards.Verdict") -> tuple:
    """A failed recheck ends the job without submitting it: the reason becomes the application's note (SKIPPED, or NEEDS_HUMAN where a
    person may still decide), a closed posting leaves every list (dismissed), a job that already has its final say keeps it. Returns
    the (status, note) the runner hands back."""
    status = _guards.status_for(v.code)
    try:
        if status:
            store.set_application(job_id, status, v.reason)
            if v.code == _guards.POSTING_CLOSED:
                store.set_job_state(job_id, "dismissed")
        why = {_guards.AUTO_WAIT: "its description is not read yet: it waits for it",
               _guards.SETUP_WAIT: "Setup is not complete: it waits until it is",
               _guards.SETUP_HOLD: "Setup is not complete: your answers wait until it is"}.get(v.code, v.reason)
        store.log_event("info", f"not applied to {job.get('company', '')}: {job.get('title', '')}: {why}")
    except Exception:
        pass
    if status == "NEEDS_HUMAN" and v.code != _guards.SETUP_HOLD:
        _notify_outcome(job, job_id, status, v.reason)
    return status or "SKIPPED", v.reason


def _gh_not_sent(note: str) -> bool:
    """The run ended at Greenhouse's code step or reCAPTCHA rejection (runner.gh_step): Greenhouse accepted nothing."""
    from .apply import runner as _runner
    return note in (_runner.GH_CODE_NOTE, _runner.GH_CAPTCHA_NOTE)


def _auto_mode_now(eng) -> bool:
    """Auto mode is on in the profile as it is saved now (read when a run starts, not when it was queued)."""
    try:
        return eng.auto_mode(eng.load_profile()) == "auto" if eng.profile_exists() else False
    except Exception:
        return False


def _follow_up_ok(store, profile=None) -> bool:
    """A visible follow-up for a Greenhouse code step may run now: Auto mode, the awake hours, the applying hours, no practice."""
    eng = _engine()
    try:
        auto = (eng.auto_mode(profile) == "auto") if profile is not None else _auto_mode_now(eng)
        return auto and _awake.follow_up_on(store) and _awake.now(store) and eng.apply_window_open(store) \
            and not eng.practice_on(store)
    except Exception:
        return False


def _passing_fill_failure(note: object) -> bool:
    """A run that stopped before any Submit for a field that did not fill or keep its value, or a Submit that could not be
    clicked: worth one more try (the page may have been slow)."""
    from .apply import runner as _runner
    n = str(note or "")
    return "[unfilled field]" in n or n.startswith("unfilled: ") or n == _runner.SUBMIT_NOT_CLICKED_NOTE


def _retry_left(store, job_id: int) -> bool:
    """The job has not had its one retry for a passing fill failure (engine.RETRY_ONCE_PREFIX) and the bounded retry would still
    take it (fewer than engine.APPLY_RETRIES + 1 attempts, the waits a restart released aside)."""
    from .db import STALE_QUEUED_NOTE
    try:
        eng = _engine()
        hist = store.application_history(int(job_id), 200)
        if any(str(h.get("note") or "").startswith(eng.RETRY_ONCE_PREFIX) for h in hist):
            return False
        tries = sum(1 for h in hist if h.get("status") == "QUEUED") - \
            sum(1 for h in hist if h.get("status") == "ERROR" and h.get("note") == STALE_QUEUED_NOTE)
        return tries < eng.APPLY_RETRIES + 1
    except Exception:
        return False


def _gh_code_note(note: str) -> bool:
    from .apply import runner as _runner
    return note == _runner.GH_CODE_NOTE


def _release_gh_slot() -> None:
    from .apply import runner as _runner
    try:
        _runner._GH_HOLD.release()
    except RuntimeError:
        pass


def _gh_code_job(store, job_id: int) -> bool:
    """The job's last row before this run was queued is Greenhouse's code step (runner.GH_CODE_NOTE)."""
    from .apply import runner as _runner
    try:
        before = next((h for h in store.application_history(int(job_id), 20) if h.get("status") != "QUEUED"), None)
    except Exception:
        return False
    return bool(before) and before.get("status") == "NEEDS_HUMAN" and before.get("note") == _runner.GH_CODE_NOTE


def _rejected(store, job_id: int) -> bool:
    """True when the user marked the job not interested (the store refuses every row but a final one for it)."""
    try:
        return store.job_state(job_id) == "dismissed"
    except Exception:
        return False


def _event(store, job_id: int, kind: str, text: str, data: Optional[dict] = None) -> None:
    try:
        store.add_application_event(job_id, "server", kind, text, data)
    except Exception:
        pass


def _planned_rows(plan) -> List[dict]:
    """The log lines of a plan that stopped before the browser: each planned answer (not filled) and each unanswered question."""
    return (_record.fill_rows(getattr(plan, "fills", None) or [])
            + [dict(_record.missing_row(getattr(q, "label", q), (getattr(plan, "why", None) or {}).get(getattr(q, "label", q), "")),
                    **_asked(q))
               for q in getattr(plan, "missing", None) or []])


def _asked(q) -> dict:
    """The kind and choices of an unanswered question, so Needs you can ask it again as the form did (ext.questions)."""
    kind = getattr(q, "kind", "")
    if not isinstance(kind, str) or not kind:
        return {}
    return {"kind": kind, "options": [str(o)[:120] for o in list(getattr(q, "options", None) or [])[:60]]}


def _log_answers(store, job_id: int, make: Callable[[], List[dict]]) -> None:
    try:
        rows = make()
        if rows:
            rows = _ai_rows(store, job_id, rows)
            _event(store, job_id, "answer_summary", _record.summary_text(rows), _record.summary_data(rows))
    except Exception:
        pass


def _ai_rows(store, job_id: int, rows: List[dict]) -> List[dict]:
    """The rows with the answers the owner's AI model gave marked as its own (ai.answer.mark_rows)."""
    try:
        from .ai import answer as _ai
        return _ai.mark_rows(store, job_id, rows)
    except Exception:
        return rows


def _ai_first(store, api, job: dict, plan, answers: dict):
    """Required questions the plan misses that the owner's AI model may answer are asked first (ai.answer.answer_missing: at
    most one request), their answers added to this run's and the form planned again from the questions already read.
    -> (plan, answers), unchanged when nothing was answered. Never raises."""
    try:
        if not getattr(plan, "missing", None):
            return plan, answers
        from .ai import answer as _ai
        rules = _ai.answer_missing(store, job, list(plan.missing))
        if not rules:
            return plan, answers
        more = dict(answers, rules=list(rules) + list(answers.get("rules") or []))
        if getattr(plan, "questions", None) and _engine()._accepts(api.build_plan, "questions"):
            again = api.build_plan(job, more, questions=list(plan.questions))
            again.captcha = getattr(plan, "captcha", "")
        else:
            again = api.build_plan(job, more)
        return again, more
    except Exception:
        return plan, answers


def _learn(store, job: dict, status: str, note: str, proof: dict, promoted: bool, probe: bool) -> None:
    """Learned confirmations (apply/learned.py). An application the person completed by hand (SUBMITTED "submitted by you" /
    "finished by hand") teaches the vendor's confirmation. An automatic run of a promoted vendor that clicked Submit: its probe is
    said in a plain event, a confirmed one ends the probe, an UNCONFIRMED one or one that ended NEEDS_HUMAN after the click (a
    CAPTCHA, code step, form error or the form still showing) drops the vendor back to assist. Never raises."""
    source = str(job.get("source") or "")
    try:
        name = _learned.label(source)
        conf = proof.get("confirmation")
        if status == "SUBMITTED" and note in _learned.BY_HAND_NOTES and isinstance(conf, dict):
            sig, first = _learned.capture(store, source, conf)
            if sig is not None:
                now = " It now applies by itself." if _learned.promoted_on(source) else ""
                _log(store, (f"Learned how {name} confirms an application, from the one you completed by hand.{now}" if first else
                             f"Saw {name}'s confirmation again in an application you completed ({sig['count']} so far).{now}"))
            return
        if not promoted or "submitting" not in proof:
            return
        if probe:
            _log(store, f"First automatic application on {name}: check Last night")
        if status == "SUBMITTED":
            _learned.auto_confirmed(store, source)
        elif status == "UNCONFIRMED":
            _learned.demote(store, source)
            _warn(store, f"{name} is back to filling the form for you to submit: an automatic application there showed no "
                         "confirmation. Complete one there by hand to let it apply by itself again.")
        elif status == "NEEDS_HUMAN":
            _learned.demote(store, source)
            _warn(store, f"{name} is back to filling the form for you to submit: after Submit an automatic application there "
                         "showed a CAPTCHA, a code step, a form error or the form again. Complete one there by hand to let it "
                         "apply by itself again.")
    except Exception:
        pass


def _still_promoted(store, source: str) -> bool:
    """The vendor is promoted by the settings as they are now (trust on, not dropped back); False when they cannot be read."""
    try:
        _learned.load(store)
        return bool(_learned.promoted_on(source))
    except Exception:
        return False


def _log_confirmation(store, job_id: int, proof: dict) -> None:
    url = _record.safe_url(proof.get("url"))
    shot = str(proof.get("screenshot") or "").replace("\\", "/").rpartition("/")[2]    # runner._confirmed's picture (proof.py)
    _event(store, job_id, "confirmation", _record.confirmation_text(proof.get("text")) or "the page confirmed the application",
           dict({"url": url} if url else {}, **({"screenshot": shot} if shot else {})))


def _log(store, message: str) -> None:
    try:
        store.log_event("info", message)
    except Exception:
        pass


def _warn(store, message: str) -> None:
    try:
        store.log_event("warn", message)
    except Exception:
        pass


_abandoned_told = {"on": False}


def _abandoned_hold(store) -> str:
    """ABANDONED_HOLD while runner.too_many_abandoned() (hung runs whose browsers are still open), "" otherwise; logged once each
    time it starts. Never raises ("")."""
    try:
        from .apply import runner
        if not runner.too_many_abandoned():
            _abandoned_told["on"] = False
            return ""
        text = ABANDONED_HOLD.format(n=len(runner.abandoned_runs()))
    except Exception:
        return ""
    if not _abandoned_told["on"]:
        _abandoned_told["on"] = True
        _warn(store, text)
    return text


def _clicked(store, job_id: int) -> bool:
    """The latest row is the mark written right before the Submit click: an ERROR now would be retried and could apply twice."""
    last = (store.application_history(job_id, 1) or [{}])[0]
    return last.get("status") == "UNCONFIRMED" and last.get("note") == SUBMIT_CLICKED_NOTE


def _record_error(store, job_id: int, e: Exception) -> None:
    diagnostics.log_exception(f"apply job {job_id}", e)
    try:
        if _clicked(store, job_id):
            return
        store.set_application(job_id, "ERROR", f"{type(e).__name__}: {str(e)[:120]}")
        store.log_event("error", f"apply failed: {type(e).__name__}")
    except Exception:
        pass


def _order_key(store, job_id: int) -> tuple:
    try:
        row = store.get_job(job_id)
        if row:
            return tuple(_engine().apply_order_key(row))
    except Exception:
        pass
    return (0.0, 0.0, int(job_id))


def _paced(store, job_id: int) -> bool:
    """The job's latest outcome is a submitted (or filled) application: only those count for the pause between applications,
    so a job that was parked for you, skipped or failed costs the next job nothing."""
    try:
        row = store.get_job(job_id)
        return bool(row) and row.get("app_status") in PACED
    except Exception:
        return True


def _vendor_of(store, job_id: int) -> str:
    try:
        row = store.get_job(job_id)
        return _reasons.vendor_of(row) if row else ""
    except Exception:
        return ""


def _counted_result(store, job_id: int) -> str:
    """The job's latest application status as the vendor's breaker counts it. An ERROR counts only when the site is the reason (its
    note starts with one of FORM_FAILURES: the form could not be read or did not load, the page did not respond in time, a
    browser timeout or page error). An ERROR that is jobwatch's own (an exception it recorded itself, a local crash) comes back as
    "", like a status that cannot be read, so a bug here never pauses a vendor."""
    try:
        last = (store.application_history(job_id, 1) or [{}])[0]
    except Exception:
        return ""
    status = str(last.get("status") or "")
    if status == "ERROR" and not str(last.get("note") or "").startswith(FORM_FAILURES):
        return ""
    return status


def _no_launch_failures() -> dict:
    return {"fails": 0, "until": 0.0, "probe": None, "text": ""}


def _launch_reason(note: str) -> str:
    """The browser's own error from the runner's launch note, one line."""
    inner = note[len(LAUNCH_FAILED):].strip()
    if inner.startswith("("):
        inner = inner[1:].rpartition(")")[0] or inner[1:]
    return (inner.splitlines() or ["the browser did not start"])[0].strip()[:160] or "the browser did not start"


def _vendor_label(vendor: str) -> str:
    try:
        from .sites import label_of
        return label_of(vendor)
    except Exception:
        return vendor


def _breaker_sentence(vendor: str, breaker: dict, now: float) -> str:
    mins = max(1, int(math.ceil((breaker["until"] - now) / 60.0)))
    return f"Applications to {_vendor_label(vendor)} failed {breaker['fails']} times in a row and are paused for {mins} min."


def _job_timeout(store, default: float) -> float:
    try:
        v = int(store.get_setting("apply_job_timeout_s", 0) or 0)
    except Exception:
        v = 0
    lo, hi = JOB_TIMEOUT_LIMITS
    return float(v) if lo <= v <= hi else float(default)


def _workers_setting(store) -> int:
    try:
        return max(1, min(MAX_WORKERS, int(_engine()._pacing(store)["apply_workers"])))
    except Exception:
        return DEFAULT_WORKERS


def _li_origin(origin: str) -> str:
    """The LinkedIn lane knows "auto" and the user's own origins; a job you answered is checked there as auto mode's."""
    return "auto" if origin == "answered" else origin


def _cap_reason(store) -> str:
    """The daily cap hold text with today's numbers (engine.cap_reason), CAP_REASON when the engine cannot give it."""
    try:
        return str(_engine().cap_reason(store)) or CAP_REASON
    except Exception:
        return CAP_REASON


APPLY = ApplyWorker()

__all__: List[str] = ["APPLY", "AUTO_QUEUE_CAP", "ApplyWorker", "ASSIST", "JOB_TIMEOUT_S", "MAX_WORKERS", "NEEDS_QUEUE_CAP",
                      "FOLLOW_UP", "OPENED_NOTE", "PERSON", "PERSONAL", "SITTING", "UNATTENDED", "unattended_block"]
