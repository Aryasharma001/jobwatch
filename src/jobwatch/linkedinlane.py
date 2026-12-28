"""The LINKEDIN lane: LinkedIn Easy Apply jobs, opt-in (Settings, LinkedIn; apply.linkedin.enabled). Independent of both lanes of
jobwatch.applyqueue: it has its own single thread and never shares a worker, a browser or a pause with them, and they never wait
for it.

One thread, one visible window on jobwatch's own LinkedIn browser profile (paths.linkedin_profile_dir, where the person signed
in themselves), one job at a time, first come first served. It never waits for a person in Auto mode: a sign-in page, a question
nobody can answer, an unknown page or a security check ends the job as NEEDS_HUMAN at once and the lane goes on with the next
one. A security check also pauses the whole lane for apply.linkedin.PAUSE_S. Review mode fills the steps and waits for the person
to press Submit in that window.

Pacing: a random GAP_S gap only after an application that was really submitted, a LinkedIn-only daily cap
(`linkedin_max_per_day`) on top of the global daily cap, never headless. While a cap or the pause holds, jobs stay QUEUED.

How jobs get here: add_link (a pasted LinkedIn job link, queued while applying is on) and `submit`, which applyqueue.ApplyWorker
calls for a LinkedIn job that reached one of its lanes (see ApplyWorker._do). The job is read on its first open, re-scored and
re-checked (fit, company rules, the same opening applied to elsewhere) before anything is filled.

`sleep`, `rng`, `runner`, `idle_exit_s`, `poll_s`, `job_timeout_s` and `grace_s` are replaceable so tests never wait and never
open a browser. Each job runs in its own thread under a time limit (`apply_job_timeout_s`, as in the apply queue; while a filled
form waits for the person, that wait plus WAIT_MARGIN_S); a job that does not end after being told to stop is abandoned, and while
its thread is still alive no LinkedIn window opens (no job, no sign-in) and that job is not queued again. The gap between jobs
ends when applying stops or the waiting job is cancelled.
"""
from __future__ import annotations

import random
import re
import threading
import time
from datetime import datetime
from typing import Any, Callable, Dict, List, NamedTuple, Optional

from . import guards as _guards
from . import paths
from . import record as _record
from .apply import linkedin as _li
from .apply.answers import answers_for_job
from .ext import reasons as _reasons
from .models import FINAL_APP_STATUSES

LANE_KEY = "linkedin"
GAP_S = (60.0, 180.0)
IDLE_EXIT_S = 5.0
POLL_S = 30.0
CAP_REASON = "LinkedIn's daily limit is reached; waiting LinkedIn jobs start again after midnight"
CAP_OFF_REASON = ("LinkedIn's daily limit is set to 0 (Settings, LinkedIn), so waiting LinkedIn jobs do not start until you "
                  "raise it")
GLOBAL_CAP_REASON = "daily cap reached, resumes at midnight"
SIGNIN_REASON = "jobwatch's LinkedIn window is open for you to sign in"
QUEUED_NOTE = "waiting for jobwatch's LinkedIn window"
PRACTICE_REASON = "practice mode is on: LinkedIn jobs of Auto mode wait until it is off (LinkedIn applications have no practice run)"
_COUNTED = ("FILLED", "SUBMITTED", "UNCONFIRMED")
TIMEOUT_NOTE = "stopped: the LinkedIn job took longer than %d s (Settings, apply time limit); press Try again"
GRACE_S = 30.0          # after the time limit, how long a stopped job may take to end before it counts as hung
WAIT_MARGIN_S = 60.0    # extra time on top of apply.linkedin.HUMAN_WAIT_S while a filled form waits for the person
HANG_REASON = ("jobwatch's last LinkedIn window stopped answering; LinkedIn jobs start again once it has closed (usually a few "
               "minutes; restarting jobwatch closes it)")
HANG_SIGNIN = ("jobwatch's last LinkedIn window stopped answering and may still be open. Wait until it closes (usually a few "
               "minutes; restarting jobwatch closes it), then press Sign in to LinkedIn again.")
DUPLICATE_NOTE = "the same opening was already applied to or dismissed on another board (job %s)"
_RESENDABLE = ("", "ERROR", "SKIPPED", "NO_BROWSER")
_COMPANY_SUFFIX_RE = re.compile(r"\b(inc|incorporated|corp|corporation|co|company|ltd|limited|llc|llp|plc|pvt|private|gmbh)\b")


def _engine():
    from . import engine
    return engine


def _aq():
    from . import applyqueue
    return applyqueue


def _stale_note() -> str:
    """A job that never started because applying stopped: the note the bounded retry does not count as an attempt."""
    from .db import STALE_QUEUED_NOTE
    return STALE_QUEUED_NOTE


def claims(store, job: Optional[Dict[str, Any]]) -> bool:
    """This job belongs to the LinkedIn lane: a LinkedIn job while LinkedIn applying is on (off: it stays alert only)."""
    return bool(job) and str(job.get("source") or "") == _li.SOURCE and _li.enabled(store)


def linkedin_today(store) -> int:
    """LinkedIn jobs with any application row today (local date) that was filled, submitted or maybe submitted, whatever their
    latest row says now (a job submitted and later re-run and skipped still counts; one job counts once)."""
    today = datetime.now().strftime("%Y-%m-%d")
    try:
        ids = [int(r["job_id"]) for r in store.latest_applications()
               if r.get("source") == _li.SOURCE and str(r.get("time") or "") >= today]
        return sum(1 for jid in ids if any(h.get("status") in _COUNTED and str(h.get("time") or "") >= today
                                           for h in store.application_history(jid, 500)))
    except Exception:
        return 0


class LinkedInLane:
    """Public API: submit, cancel, skip_waiting, live_ids, status, stop, wait_idle, sign_in, sleep, rng, runner, idle_exit_s,
    poll_s."""

    def __init__(self):
        self._cond = threading.Condition()
        self._queue: List[tuple] = []
        self._ids: set = set()
        self._slot: Optional[dict] = None
        self._stops: Dict[int, threading.Event] = {}
        self._thread: Optional[threading.Thread] = None
        self._signin: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._idle = threading.Event()
        self._idle.set()
        self._hold = ""
        self._next_at = 0.0
        self.sleep: Callable[[float], Any] = self._gap_wait
        self.rng = random.Random()
        self.runner: Callable[..., Any] = _li.run
        self.signer: Callable[..., Any] = _li.sign_in_window
        self.idle_exit_s = IDLE_EXIT_S
        self.poll_s = POLL_S
        self.job_timeout_s: Optional[float] = None     # None: the apply queue's default (applyqueue.JOB_TIMEOUT_S)
        self.grace_s = GRACE_S
        self._abandoned: Optional[tuple] = None        # (job id, thread) of a run the watchdog gave up on

    def _gap_wait(self, seconds: float) -> None:
        """Wait out the gap; it ends early when applying stops or the job waiting it out is cancelled."""
        end = time.monotonic() + max(0.0, float(seconds))
        with self._cond:
            while not self._stop.is_set() and not self._cut_locked():
                left = end - time.monotonic()
                if left <= 0:
                    return
                self._cond.wait(left)

    def _cut_locked(self) -> bool:
        ev = self._stops.get((self._slot or {}).get("job_id"))
        return ev is not None and ev.is_set()

    def _hung_locked(self) -> Optional[int]:
        """The id of the abandoned job whose thread is still alive (it may still own the profile), else None."""
        if self._abandoned is not None and not self._abandoned[1].is_alive():
            self._abandoned = None
        return None if self._abandoned is None else self._abandoned[0]

    # ------------------------------------------------------------------------------------------------ public API
    def submit(self, store, job_id: int, *, auto_submit: bool = False, extra_rules=None, origin: str = "ui",
               priority: bool = False) -> bool:
        """Queue one LinkedIn job (`priority`, a job you just answered: before the waiting ones); False when it is already here or
        its abandoned run is still alive, applying is stopping, the job is not interested, or it was already submitted or maybe
        submitted (nothing is written then)."""
        job_id = int(job_id)
        if _aq()._rejected(store, job_id):
            return False
        try:
            if (store.get_job(job_id) or {}).get("app_status") in ("SUBMITTED", "UNCONFIRMED"):
                return False
        except Exception:
            return False
        with self._cond:
            if self._stop.is_set() or job_id in self._ids or self._hung_locked() == job_id:
                return False
            self._ids.add(job_id)           # reserved: a second submit of the job is refused from here
            self._idle.clear()
        try:                                # QUEUED before the thread can see the job, so it never overwrites its outcome
            store.set_application(job_id, "QUEUED", QUEUED_NOTE)
        except Exception:
            pass
        with self._cond:
            refused = self._stop.is_set()
            if refused:
                self._done_locked(job_id)
            else:
                item = (store, job_id, bool(auto_submit), list(extra_rules or []), origin)
                self._queue.insert(0, item) if priority else self._queue.append(item)
                if self._thread is None or not self._thread.is_alive():
                    self._thread = threading.Thread(target=self._loop, name="jobwatch-apply-linkedin", daemon=True)
                    self._thread.start()
                self._cond.notify_all()
        if refused:
            try:
                store.set_application(job_id, "ERROR", _stale_note())
            except Exception:
                pass
            return False
        return True

    def cancel(self, job_id: int) -> bool:
        job_id = int(job_id)
        with self._cond:
            waiting = [it for it in self._queue if it[1] == job_id]
            self._queue = [it for it in self._queue if it[1] != job_id]
            if waiting:
                self._done_locked(job_id)
            running = self._stops.get(job_id)
            if running is not None:
                running.set()
            self._cond.notify_all()
        return bool(waiting) or running is not None

    def skip_waiting(self) -> int:
        """LinkedIn applying was switched off: every waiting job (not the running one, which stops by itself) is recorded as
        SKIPPED with OFF_NOTE and leaves the lane. How many."""
        with self._cond:
            dropped, self._queue = list(self._queue), []
            for it in dropped:
                self._done_locked(it[1])
            self._cond.notify_all()
        for store, job_id, *_ in dropped:
            try:
                url = (store.get_job(job_id) or {}).get("url") or ""
                store.set_application(job_id, "SKIPPED", f"{_li.OFF_NOTE}: {url}".rstrip(": "))
            except Exception:
                pass
        return len(dropped)

    def live_ids(self) -> set:
        with self._cond:
            hung = self._hung_locked()
            return set(self._ids) | ({hung} if hung is not None else set())

    def _running_locked(self) -> bool:
        """A job's window is open or about to open (not a job only waiting out the gap between applications)."""
        return self._slot is not None and self._slot.get("phase") != "gap"

    def status(self) -> dict:
        with self._cond:
            slot = dict(self._slot) if self._slot else None
            return {"running": 1 if slot else 0, "queued": max(0, len(self._ids) - (1 if slot else 0)), "worker": slot,
                    "hold": self._hold, "signing_in": self._signin is not None and self._signin.is_alive()}

    def wait_idle(self, timeout: float = 60.0) -> bool:
        return self._idle.wait(timeout)

    def begin_stop(self) -> None:
        """Start stopping at once (no wait): no new job starts, the running one and the gap are told to end."""
        self._stop.set()
        with self._cond:
            for ev in self._stops.values():
                ev.set()
            self._cond.notify_all()

    def stop(self, timeout: float = 30.0) -> bool:
        """Drop waiting jobs (recorded as ERROR so they can be started again), let the running one end, wait for the thread."""
        self._stop.set()
        with self._cond:
            dropped, self._queue = list(self._queue), []
            for it in dropped:
                self._done_locked(it[1])
            for ev in self._stops.values():
                ev.set()
            self._cond.notify_all()
            t = self._thread
        for store, job_id, *_ in dropped:
            try:
                store.set_application(job_id, "ERROR", _stale_note())
            except Exception:
                pass
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(max(0.0, float(timeout)))
        ok = t is None or not t.is_alive()
        self._stop.clear()
        return ok

    def sign_in(self, store) -> str:
        """Open jobwatch's LinkedIn window on LinkedIn's sign-in page for the person to sign in, in the background, until they
        close it. "" when it opens, else why not (plain sentence)."""
        if _engine().browser_missing():
            return "No browser is installed for jobwatch yet: install Playwright first (see Dashboard)."
        with self._cond:
            if self._hung_locked() is not None:
                return HANG_SIGNIN
            if self._running_locked():
                return ("jobwatch's LinkedIn window is busy with an application right now. Wait until it finishes, then press "
                        "Sign in to LinkedIn again.")
            if self._signin is not None and self._signin.is_alive():
                return "jobwatch's LinkedIn window is already open. Sign in there, then close it."
            t = threading.Thread(target=self._sign_in, args=(store,), name="jobwatch-linkedin-signin", daemon=True)
            self._signin = t
            t.start()
        return ""

    # --------------------------------------------------------------------------------------------- bookkeeping
    def _done_locked(self, job_id: int) -> None:
        self._ids.discard(job_id)
        if not self._ids:
            self._idle.set()

    def _sign_in(self, store) -> None:
        try:
            ok, msg = self.signer(str(paths.linkedin_profile_dir()), should_stop=self._stop.is_set)
            store.log_event("info" if ok else "warn", f"LinkedIn sign-in window: {msg}"[:300])
        except Exception as e:
            try:
                store.log_event("warn", f"LinkedIn sign-in window failed: {type(e).__name__}")
            except Exception:
                pass
        finally:
            with self._cond:
                self._cond.notify_all()

    def _why_held(self, store) -> str:
        eng = _engine()
        with self._cond:
            if self._hung_locked() is not None:
                return HANG_REASON
        until = _li.paused_until(store)
        if until > time.time():
            return "LinkedIn showed a security check: LinkedIn applying is paused until %s" % datetime.fromtimestamp(until).strftime("%H:%M")
        with self._cond:
            if self._signin is not None and self._signin.is_alive():
                return SIGNIN_REASON
        cap = _li.max_per_day(store)
        if cap <= 0:
            return CAP_OFF_REASON
        if linkedin_today(store) >= cap:
            return CAP_REASON
        if eng.daily_cap_reached(store):
            return GLOBAL_CAP_REASON
        return ""

    def _take(self):
        """The next job to run (item, slot), or None when the thread ends. Deciding to end and clearing `_thread` happen in one
        critical section, so a submit() right after sees no thread and starts one. Jobs of Auto mode that auto_hold holds (the
        applying hours are closed, practice mode) stay in place while a job you started yourself behind them may go."""
        deadline = time.monotonic() + self.idle_exit_s
        while True:
            with self._cond:
                head = self._queue[0] if self._queue and not self._stop.is_set() else None
                if head is None:
                    left = deadline - time.monotonic()
                    if self._stop.is_set() or left <= 0:
                        return self._exit_locked()
                    self._cond.wait(left)
                    continue
                waiting = list(self._queue)
            why, item = self._why_held(head[0]), head
            if not why:
                auto_why = auto_hold(head[0]) if any(_automatic(it) for it in waiting) else ""
                item = next((it for it in waiting if not (auto_why and _automatic(it))), None)
                why = "" if item is not None else auto_why
            with self._cond:
                self._hold = why
                if self._stop.is_set():
                    return self._exit_locked()
                if why:
                    self._cond.wait(self.poll_s)
                    deadline = time.monotonic() + self.idle_exit_s
                    continue
                if not any(it is item for it in self._queue):
                    continue
                if self._signin is not None and self._signin.is_alive():    # opened since _why_held looked
                    continue
                self._queue = [it for it in self._queue if it is not item]
                slot = {"lane": LANE_KEY, "worker": 0, "job_id": item[1], "label": "", "since": time.time(), "detail": "starting",
                        "phase": "gap"}
                self._slot = slot
                self._stops[item[1]] = threading.Event()
                return item, slot

    def _exit_locked(self):
        if self._thread is threading.current_thread():
            self._thread = None
        if not self._ids:
            self._idle.set()
        return None

    def _loop(self) -> None:
        while True:
            got = self._take()
            if got is None:
                return
            item, slot = got
            store, job_id, auto_submit, rules, origin = item
            submitted, again = False, ""
            try:
                wait = self._next_at - time.time()
                if wait > 0:
                    with self._cond:
                        slot["detail"] = f"pausing {int(round(wait))} s between LinkedIn applications"
                        slot["resume_at"] = time.time() + wait
                    self.sleep(wait)
                    with self._cond:
                        slot.pop("resume_at", None)
                        if not self._stops[job_id].is_set():    # a cancelled job leaves the rest of the gap to the next one
                            self._next_at = 0.0
                if self._stop.is_set():
                    store.set_application(job_id, "ERROR", _stale_note())
                    continue
                if self._stops[job_id].is_set():
                    continue
                again = self._why_held(store) or (auto_hold(store) if _automatic(item) else "")   # changed during the gap
                if not again:
                    with self._cond:
                        if self._signin is not None and self._signin.is_alive():
                            again = SIGNIN_REASON
                        else:
                            slot["phase"] = "running"   # from here sign_in is refused until the job ends
                if again:
                    continue
                submitted = self._do(store, job_id, auto_submit, rules, origin, slot, self._stops[job_id])
            except Exception as e:
                _aq()._record_error(store, job_id, e)
            finally:
                with self._cond:
                    if submitted:
                        lo, hi = GAP_S
                        self._next_at = time.time() + self.rng.uniform(lo, hi)
                    self._stops.pop(job_id, None)
                    self._slot = None
                    if again and not self._stop.is_set():
                        self._queue.insert(0, item)
                        self._hold = again
                    else:
                        self._done_locked(job_id)
                    self._cond.notify_all()

    # ------------------------------------------------------------------------------------------------- one job
    def _do(self, store, job_id: int, auto_submit: bool, extra_rules, origin: str, slot: dict, stop: threading.Event) -> bool:
        """One job; True when Submit was really clicked (the gap applies after it)."""
        aq, eng = _aq(), _engine()
        job = store.get_job(job_id)
        if not job or job.get("state") == "dismissed":
            return False
        if not _li.enabled(store):
            note = f"{_li.OFF_NOTE}: {job.get('url') or ''}".rstrip(": ")
            store.set_application(job_id, "SKIPPED", note)
            return False
        with self._cond:
            slot.update(label=": ".join(x for x in (job.get("company") or "", job.get("title") or "") if x),
                        detail="opening the LinkedIn job")
        aq._event(store, job_id, "started", "started working on this LinkedIn application")

        def set_detail(msg: str) -> None:
            with self._cond:
                slot["detail"] = str(msg)[:160]

        def on_event(level, msg):
            set_detail(msg)
            try:
                store.log_event(level, str(msg)[:300])
            except Exception:
                pass

        proof: Dict[str, Any] = {}
        limit = aq._job_timeout(store, aq.JOB_TIMEOUT_S if self.job_timeout_s is None else self.job_timeout_s)
        deadline = {"at": time.monotonic() + limit}
        run = {"abandoned": False}      # set by _hung: from then on this run writes nothing but a late Submit click

        def on_record(kind, data):
            if run["abandoned"] and kind != "submitting":
                return
            if kind == "opened":
                url = _record.safe_url(data.get("url"))
                aq._event(store, job_id, "opened", f"opened {url}" if url else "opened the LinkedIn job", {"url": url})
                return
            if kind == "waiting":       # only the person is awaited now: the time limit makes room for them
                deadline["at"] = max(deadline["at"], time.monotonic() + _li.HUMAN_WAIT_S + WAIT_MARGIN_S)
                return
            proof[kind] = data
            if kind == "submitting":
                store.set_application(job_id, "UNCONFIRMED", aq.SUBMIT_CLICKED_NOTE)

        def stopped() -> bool:
            return stop.is_set() or aq._rejected(store, job_id) or not _li.enabled(store)

        api = eng.apply_api()
        answers = answers_for_job(api.load_answers() or {}, job)
        if extra_rules:
            answers["rules"] = list(extra_rules) + list(answers.get("rules") or [])
        profile = _guards.fresh_profile()
        submit, auto = bool(auto_submit), origin == "auto"     # as ApplyWorker: a job you started is yours to decide
        if submit and auto and (eng.auto_mode(profile) != "auto" or eng.practice_on(store)):
            submit = False      # Auto mode's job after a switch to Review or Off, or with practice on: filled, never sent
        held: Dict[str, bool] = {}

        def check_job(details: Dict[str, str], text: str):
            if run["abandoned"]:
                return "ERROR", "stopped: the LinkedIn window stopped answering"
            set_detail("reading the LinkedIn job and checking that it still fits")
            v = self._check(store, job_id, details, text, answers, profile, auto)
            if v is None:
                return None
            held["yes"] = True
            return v

        timed_out = threading.Event()
        box: Dict[str, Any] = {}

        def work() -> None:
            try:
                box["result"] = self.runner(job, answers, submit=submit, profile_dir=str(paths.linkedin_profile_dir()),
                                            on_event=on_event, on_record=on_record, should_stop=stopped, check_job=check_job)
            except BaseException as e:      # handed to the lane thread below
                box["error"] = e
            finally:
                with self._cond:            # an abandoned run that ended frees the lane
                    self._cond.notify_all()

        # Watchdog, as ApplyWorker._guarded: the run has its own thread; past the time limit it is told to stop, and one that
        # does not end within grace_s is abandoned and the lane holds (the hung browser may still own the profile).
        t = threading.Thread(target=work, name="jobwatch-linkedin-job", daemon=True)
        t.start()
        grace_end = None
        while True:
            t.join(0.05)
            if not t.is_alive():
                break
            now = time.monotonic()
            if grace_end is None and now >= deadline["at"]:
                timed_out.set()
                stop.set()
                grace_end = now + self.grace_s
            elif grace_end is not None and now >= grace_end:
                return self._hung(store, job_id, proof, limit, t, run)
        if "error" in box:
            raise box["error"]
        result = box["result"]
        status, note = result.status, result.note
        if result.pause:
            _li.pause(store, time.time())
            store.log_event("warn", "LinkedIn showed a security check: LinkedIn applying is paused for %d hours" % (_li.PAUSE_S // 3600))
        if held:
            return False
        job = store.get_job(job_id) or job
        if result.external:
            if stopped():
                if not _li.enabled(store) and not aq._rejected(store, job_id):
                    store.set_application(job_id, "SKIPPED", f"{_li.OFF_NOTE}: {job.get('url') or ''}".rstrip(": "))
                return False
            self._external(store, job, result.external, profile, origin, auto_submit, stopped)
            return False
        clicked = "submitting" in proof
        if clicked and status in ("ERROR", "NO_BROWSER"):
            status, note = "UNCONFIRMED", aq.SUBMIT_CLICKED_NOTE
        if status == "ERROR" and not clicked and not _li.enabled(store) and not aq._rejected(store, job_id):
            status, note = "SKIPPED", f"{_li.OFF_NOTE}: {job.get('url') or ''}".rstrip(": ")
        elif status == "ERROR" and timed_out.is_set():
            note = TIMEOUT_NOTE % int(limit)
        elif status == "ERROR" and stopped():
            return False
        if status not in FINAL_APP_STATUSES and aq._rejected(store, job_id):
            return False
        if "answers" in proof:
            aq._log_answers(store, job_id, lambda: proof["answers"])
        store.set_application(job_id, status, note or "")
        if status == "SKIPPED" and note == _li.CLOSED_NOTE:
            store.set_job_state(job_id, "dismissed")
        if status == "SUBMITTED" and isinstance(proof.get("confirmation"), dict):
            aq._log_confirmation(store, job_id, proof["confirmation"])
        if status != "SKIPPED":
            _reasons.run_attempt(store, job, status, note or "", None, submit)
        aq._notify_outcome(job, job_id, status, note)
        return clicked and status in ("SUBMITTED", "UNCONFIRMED")

    def _hung(self, store, job_id: int, proof: dict, limit: float, thread: threading.Thread, run: dict) -> bool:
        with self._cond:
            run["abandoned"] = True
            clicked = "submitting" in proof
        try:
            store.log_event("warn", f"LinkedIn job {job_id}: the window stopped answering; LinkedIn jobs wait until it closes")
            if not clicked:     # a clicked job keeps its UNCONFIRMED row: it may have been sent
                store.set_application(job_id, "ERROR", (TIMEOUT_NOTE % int(limit)) + "; the LinkedIn window stopped answering")
        except Exception:
            pass
        with self._cond:        # the lane holds only once the row says why: whoever sees the hold sees the recorded outcome
            self._abandoned = (job_id, thread)
        return clicked

    def _check(self, store, job_id: int, details: Dict[str, str], text: str, answers: dict, profile,
               auto: bool = True) -> Optional[tuple]:
        """Store what the page says about the job and score it again, then: still open, and for a job jobwatch queued itself
        (`auto`) the queueing rules too: a fit in the profile's scope (guards.recheck), the company rules, not the same opening
        applied to elsewhere. (status, note) when it must not be applied to (already recorded), else None. `text` is the job's
        top card (never its description)."""
        eng, aq = _engine(), _aq()
        try:
            store.set_job_details(job_id, title=details.get("title", ""), company=details.get("company", ""),
                                  location=details.get("location", ""))
            row = store.get_job(job_id) or {}
            desc = details.get("description") or row.get("description") or ""
            fit = eng.refit(store, profile, dict(row, description=desc or None))
            store.update_description(job_id, desc, fit)
        except Exception as e:
            store.log_event("warn", f"could not store the LinkedIn job's details: {type(e).__name__}")
        row = store.get_job(job_id) or {}
        if _li.is_closed(text):
            v = _guards.Verdict(False, _guards.POSTING_CLOSED, _li.CLOSED_NOTE)
            return aq._block(store, job_id, row, v)
        v = _guards.recheck(row, profile, answers, eng.clock(), store=store, auto=auto, page_text=text or " ")
        if not v.ok:
            return aq._block(store, job_id, row, v)
        if not auto:
            return None
        try:
            twins = eng._Pacer(store).seen.get(eng._identity(row), set()) - {job_id}
        except Exception:
            twins = set()
        twin = min(twins) if twins else _applied_twin(store, job_id, row, _Posting(row.get("company"), row.get("title")))
        if twin is not None:
            note = DUPLICATE_NOTE % twin
            store.set_application(job_id, "SKIPPED", note)
            return "SKIPPED", note
        return None

    def _external(self, store, job: dict, there: str, profile, origin: str, auto_submit: bool = False,
                  stopped: Optional[Callable[[], bool]] = None) -> None:
        """The Apply button leads to a form vendor jobwatch fills: record the address, add that posting as its own job and send it
        to the apply queue (with this job's own origin and Submit choice), which fills it like any other job of that vendor.
        Never when that posting, or the same opening under a slightly different name, was already applied to, filled, applied
        to by hand or marked not interested: then this job is SKIPPED and the other one is left as it is."""
        eng, aq = _engine(), _aq()
        job_id = int(job["id"])
        try:
            store.set_job_details(job_id, apply_url=there)
        except Exception:
            pass
        found = []
        try:
            found = list(eng.sources().resolve_lead(there) or [])
        except Exception as e:
            store.log_event("warn", f"could not read the employer's posting behind a LinkedIn job: {type(e).__name__}")
        if not found:
            note = (f"LinkedIn sends this job to the employer's own form, which jobwatch could not read just now: open {there} "
                    "and apply there, or add that link under Add leads")
            store.set_application(job_id, "NEEDS_HUMAN", note)
            aq._notify_outcome(job, job_id, "NEEDS_HUMAN", note)
            return
        j = found[0]
        j.apply_url = j.apply_url or there
        board = str(j.source or "the employer's board").capitalize()
        if not _same_opening(job, j):
            note = (f"LinkedIn's Apply button leads to {there}, which does not look like the same job ({j.company}: {j.title}); "
                    "open it and apply there yourself if it is")
            store.set_application(job_id, "NEEDS_HUMAN", note)
            aq._notify_outcome(job, job_id, "NEEDS_HUMAN", note)
            return
        try:
            known = store.job_id_for_key(j.key)
        except Exception:
            known = None
        twin = known if known is not None and _applied_before(store, known) else _applied_twin(store, job_id, job, j)
        if twin is not None:
            store.set_application(job_id, "SKIPPED", f"already applied to this opening on {board} (job {twin})")
            return
        if known is not None and _vendor_busy(store, known):
            store.set_application(job_id, "SKIPPED", f"the employer's posting (job {known}) is {_vendor_busy(store, known)}; "
                                                     "jobwatch did not send it again")
            return
        try:
            fit = eng._scorer(profile, eng.company_domain_map(store))(j)
            store.upsert_jobs([j], [fit])
            vid = store.job_id_for_key(j.key)
        except Exception as e:
            aq._record_error(store, job_id, e)
            return
        if vid is None:
            aq._record_error(store, job_id, RuntimeError("the employer's posting could not be stored"))
            return
        if _applied_before(store, vid):
            store.set_application(job_id, "SKIPPED", f"already applied to this opening on {board} (job {vid})")
            return
        busy = _vendor_busy(store, vid)
        if busy:
            store.set_application(job_id, "SKIPPED", f"the employer's posting (job {vid}) is {busy}; jobwatch did not send it "
                                                     "again")
            return
        try:
            v, why = eng._preflight(eng.apply_api(), store.get_job(vid) or {})
            if v:
                store.set_verdict(vid, v, why)
        except Exception:
            pass
        if stopped is not None and stopped():      # cancelled, not interested or switched off while the posting was read
            return
        store.set_application(job_id, "SKIPPED", f"LinkedIn sends this job to the employer's own form: jobwatch added it as job "
                                                 f"{vid} and applies there")
        aq._event(store, vid, "queued", "added from a LinkedIn job whose Apply button leads here")
        mode = eng.auto_mode(profile)
        if origin == "auto" and mode == "off":
            return
        eng.APPLY.submit(store, vid, auto_submit=bool(auto_submit) and (origin != "auto" or mode == "auto"), origin=origin)


_APPLIED = ("SUBMITTED", "UNCONFIRMED", "FILLED")


def _automatic(item: tuple) -> bool:
    """A queue item Auto mode sent by itself (auto_submit, origin "auto"), not one you started."""
    return bool(item[2]) and item[4] == "auto"


def auto_hold(store) -> str:
    """Why jobs Auto mode sent wait in this lane now, "" when they may start: in Auto mode the applying hours are closed
    (engine.apply_window_text, the apply queue's own hold) or practice mode is on (PRACTICE_REASON; nothing is sent then). A
    profile that cannot be read holds them too (engine.PROFILE_UNREADABLE_TEXT). Outside Auto mode they are released, and _do
    then runs them with Submit off (filled for you to check, as in Review mode). Never raises."""
    eng = _engine()
    try:
        profile = eng.load_profile(strict=True) if eng.profile_exists() else eng.Profile()
    except Exception:
        return eng.PROFILE_UNREADABLE_TEXT
    try:
        if eng.auto_mode(profile) != "auto":
            return ""
        return eng.apply_window_text(store) or (PRACTICE_REASON if eng.practice_on(store) else "")
    except Exception:
        return eng.WINDOW_CHECK_FAILED


def _applied_before(store, job_id: int) -> bool:
    """Any application row of the job was submitted, maybe submitted or filled, or you applied by hand or are not interested.
    True when it cannot be told (never apply twice)."""
    try:
        row = store.get_job(int(job_id)) or {}
        if row.get("state") in ("dismissed", "applied_manually"):
            return True
        return any(r.get("status") in _APPLIED for r in store.application_history(int(job_id), 500))
    except Exception:
        return True


def _vendor_busy(store, job_id: int) -> str:
    """Why the employer's posting must not be sent now ("" when it may): it waits for or is filled by the browser extension, it
    is in an apply lane, or its latest row is still in progress (queued, waiting in Needs you, filled). Unknown counts as busy."""
    try:
        from .ext import queue as ext_queue
        if int(job_id) in set(ext_queue.list(store)) | set(ext_queue.fill_only(store)):
            return "waiting for the browser extension"
        if int(job_id) in _engine().APPLY.live_ids():
            return "in jobwatch's apply queue"
        status = str((store.get_job(int(job_id)) or {}).get("app_status") or "")
    except Exception:
        return "in an unknown state"
    if status in _RESENDABLE:
        return ""
    return "waiting in Needs you" if status == "NEEDS_HUMAN" else f"already {status.lower()}"


class _Posting(NamedTuple):
    company: Any
    title: Any


def _same_opening(job: dict, posting) -> bool:
    """The employer's posting is this LinkedIn job by loose name: the same company (suffixes dropped) and titles where one holds
    the other as whole words. A LinkedIn job without a company never matches."""
    c1, t1 = _loose(job.get("company"), job.get("title"))
    c2, t2 = _loose(posting.company, posting.title)
    return bool(c1 and t1 and c2 and t2) and c1 == c2 and (f" {t1} " in f" {t2} " or f" {t2} " in f" {t1} ")


def _loose(company: Any, title: Any) -> tuple:
    """Company (common suffixes such as Inc, Corp, Ltd, LLC dropped) and title, lower case, punctuation as spaces."""
    def words(s: Any) -> str:
        return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", " ", str(s or "").lower())).strip()
    return re.sub(r"\s+", " ", _COMPANY_SUFFIX_RE.sub(" ", words(company))).strip(), words(title)


def _applied_twin(store, linkedin_id: int, job: dict, posting) -> Optional[int]:
    """The id of a job already applied to that is this opening by loose name (company and title, location ignored), else None."""
    keys = {k for k in (_loose(job.get("company"), job.get("title")), _loose(posting.company, posting.title)) if k[0] and k[1]}
    if not keys:
        return None
    try:
        rows = store.applied_job_identities()
    except Exception:
        return None
    for r in rows:
        rid = int(r.get("id") or 0)
        if rid != int(linkedin_id) and _loose(r.get("company"), r.get("title")) in keys and _applied_before(store, rid):
            return rid
    return None


LANE = LinkedInLane()


# ------------------------------------------------------------------------------------------------------ pasted links
def add_link(store, profile, lead: str) -> dict:
    """One pasted LinkedIn lead -> the add_leads result dict. A job link is stored as a LinkedIn job (canonical address, title and
    company from the link until the page is read) and, while applying is on, queued in this lane. Nothing is fetched here."""
    eng = _engine()
    r = {"lead": lead, "status": "off_limits", "site": "LinkedIn", "message": "", "jobs": []}
    link = _li.parse_job_link(lead)
    if not link.ok:
        r["message"] = link.error
        return r
    from .models import Job
    # No placeholder company: a shared one would put every unread LinkedIn job in one company cooldown.
    job = Job(source=_li.SOURCE, company=link.company, token=_li.SOURCE, id=link.job_id, title=link.title,
              location="", url=link.url, apply_url="")
    try:
        fit = eng._scorer(profile, eng.company_domain_map(store))(job)
        store.upsert_jobs([job], [fit])
        jid = store.job_id_for_key(job.key)
        row = store.get_job(jid) if jid is not None else None
    except Exception as e:
        r.update(status="error", message=f"Could not add this LinkedIn job ({type(e).__name__}).")
        return r
    if not row:
        r.update(status="error", message="Could not add this LinkedIn job.")
        return r
    r["status"] = "found"
    r["jobs"] = [{"id": row["id"], "title": row.get("title", ""), "company": row.get("company", ""), "url": row.get("url", ""),
                  "tier": row.get("tier", ""), "score": int(row.get("score") or 0), "verdict": row.get("apply_verdict") or ""}]
    mode = eng.auto_mode(profile)
    if mode == "off":
        r["message"] = ("Added the LinkedIn job. Applying is off, so jobwatch does not open it; choose Review or Auto in your "
                        "profile to apply.")
    elif row.get("state") in ("dismissed", "applied_manually") or row.get("app_status") in ("SUBMITTED", "UNCONFIRMED"):
        r["message"] = "This LinkedIn job is already in your jobs."
    elif LANE.submit(store, int(row["id"]), auto_submit=mode == "auto", origin="auto"):
        r["message"] = ("Added the LinkedIn job. jobwatch opens it in its own LinkedIn window, reads it, and applies if it is a "
                        "job you apply to automatically.")
    else:
        r["message"] = "This LinkedIn job is already waiting for jobwatch's LinkedIn window."
    return r


__all__ = ["GAP_S", "LANE", "LANE_KEY", "LinkedInLane", "add_link", "claims", "linkedin_today"]
