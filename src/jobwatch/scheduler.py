"""Background scheduler: watch cycles every profile.interval_minutes (+/- jitter), market sweeps on their own slower interval.

`status()` feeds the live countdown in the UI ("kind" is "watch"/"market" while checking, else ""). The thread never dies on
exceptions and stops gracefully.
"""
from __future__ import annotations

import random
import threading
import time
from typing import Callable, Optional

from . import daily, diagnostics, engine, power

FIRST_MARKET_DELAY = 45.0   # seconds after start before the first market sweep
EXT_SWEEP_S = 60.0          # how often jobs the browser extension can no longer take are sent elsewhere and the apply queues are topped up


class Scheduler:
    def __init__(self, store, *, load_profile: Callable = None, watch_fn: Callable = None, market_fn: Callable = None,
                 market_enabled: Optional[Callable[[], bool]] = None, jitter: float = 30.0,
                 first_market_delay: float = FIRST_MARKET_DELAY, tick: float = 0.5):
        self.store = store
        self._load_profile = load_profile or engine.load_profile
        self._watch = watch_fn or engine.run_watch_cycle
        self._market = market_fn or engine.run_market_sweep
        self._market_enabled = market_enabled or (lambda: bool(store.get_setting("market_enabled", True)))
        self.jitter, self.tick = jitter, tick
        self._first_market_delay = first_market_delay
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self._force: set = set()
        self._ext_sweep_at = 0.0
        now = time.time()
        self._st = {"state": "idle", "what": "", "kind": "", "progress": None, "next_watch_at": None, "next_market_at": None,
                    "last_watch": None, "last_market": None, "last_error": "", "running": False, "started_at": now}

    # ------------------------------------------------------------------------------------------ lifecycle
    def start(self, run_immediately: bool = True) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        now = time.time()
        with self._lock:
            self._st.update(running=True, state="waiting", started_at=now,
                            next_watch_at=now + (0 if run_immediately else self._interval("watch")),
                            next_market_at=now + self._first_market_delay)
        self._thread = threading.Thread(target=self._loop, name="jobwatch-scheduler", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread:
            self._thread.join(timeout)
        with self._lock:
            self._st.update(running=False, state="idle", what="", kind="", progress=None)

    def run_now(self, kind: str = "watch") -> None:
        """Ask for an immediate watch cycle or market sweep."""
        with self._lock:
            self._force.add("market" if kind == "market" else "watch")
        self._wake.set()

    def status(self) -> dict:
        with self._lock:
            st = dict(self._st)
        st["server_time"] = time.time()
        return st

    # ----------------------------------------------------------------------------------------------- loop
    def _profile(self):
        try:
            return self._load_profile()
        except Exception:
            return engine.Profile()

    def _interval(self, kind: str) -> float:
        p = self._profile()
        minutes = p.market_interval_minutes if kind == "market" else p.interval_minutes
        return max(0.005, float(minutes)) * 60.0

    def _next(self, kind: str) -> float:
        j = random.uniform(-self.jitter, self.jitter) if self.jitter else 0.0
        return time.time() + max(1.0 if self.jitter else 0.0, self._interval(kind) + j)

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self._step()
            except Exception as e:  # never die
                diagnostics.log_exception("scheduler", e)
                with self._lock:
                    self._st["last_error"] = f"{type(e).__name__}: {str(e)[:120]}"
                    self._st.update(state="waiting", what="", kind="", progress=None)
                try:
                    self.store.log_event("error", f"scheduler: {type(e).__name__}")
                except Exception:
                    pass
            self._wake.wait(self.tick)
            self._wake.clear()

    def _heal(self, now: float) -> None:
        """Once a minute, also while a long watch cycle or market sweep runs: take back jobs the extension cannot take and ask for
        a queueing pass, so the apply queues never sit empty while jobs wait. Then the once-a-day summary and follow-up checks
        (daily.tick, which never raises), after the apply work, and the hourly sweep of old screenshots and throwaway browser
        profiles (runner.maybe_housekeeping, which never raises and runs at most hourly). Each minute tick is also a heartbeat
        (power.beat, which never raises)."""
        with self._lock:
            if now < self._ext_sweep_at:
                return
            self._ext_sweep_at = now + EXT_SWEEP_S
        power.beat(self.store, now)
        try:
            engine.reroute_ext_jobs(self.store, wait=False)
            engine.apply_tick(self.store)
        finally:
            daily.tick(self.store)
            from .apply import runner
            runner.maybe_housekeeping(self.store)

    def _step(self) -> None:
        now = time.time()
        self._heal(now)
        with self._lock:
            force, self._force = set(self._force), set()
            nw, nm = self._st["next_watch_at"], self._st["next_market_at"]
        if "watch" in force or (nw is not None and now >= nw):
            self._run("watch")
        if self._stop.is_set():
            return
        market_due = "market" in force or (nm is not None and time.time() >= nm)
        if market_due and ("market" in force or self._market_enabled()):
            self._run("market")
        elif market_due:
            with self._lock:
                self._st["next_market_at"] = self._next("market")

    def _run(self, kind: str) -> None:
        fn = self._watch if kind == "watch" else self._market
        with self._lock:
            self._st.update(state="checking", what="your watchlist" if kind == "watch" else "the whole market",
                            kind=kind, progress=None, last_error="")

        def progress(done, total):
            with self._lock:
                self._st["progress"] = [done, total]
            try:
                self._heal(time.time())
            except Exception:
                pass

        try:
            res = fn(self.store, self._profile(), should_stop=self._stop.is_set, on_progress=progress)
            summary = res.asdict() if hasattr(res, "asdict") else {"summary": str(res)}
            summary["summary"] = res.summary() if hasattr(res, "summary") else str(res)
            with self._lock:
                self._st["last_" + kind] = summary
        except Exception as e:
            diagnostics.log_exception("scheduler", e)
            with self._lock:
                self._st["last_error"] = f"{type(e).__name__}: {str(e)[:120]}"
            try:
                self.store.log_event("error", f"{kind} run failed: {type(e).__name__}")
            except Exception:
                pass
        finally:
            nxt = self._next(kind)
            with self._lock:
                self._st["next_watch_at" if kind == "watch" else "next_market_at"] = nxt
                self._st.update(state="waiting", what="", kind="", progress=None)
