"""Background scheduler: four lanes, each in its own thread and timed start to start.

- dream: every dream company (its ATS board or its plain careers page) every DREAM_EVERY_S (5 min), engine.run_dream_scout;
- market: the registry of company boards every 15, 30 or 60 minutes (the MARKET_SETTING the person picks on Settings, 15 by
  default; `market_every` fixes it for tests), engine.run_market_sweep (which applies review D1's rule: a full sweep, or hot
  boards and a rotating slice). The bytes each sweep used are added up per local day (scan_bytes_today);
- feeds: the public job feeds every FEEDS_EVERY_S, engine.run_feeds;
- discovery: new companies' careers boards once a day (DISCOVERY_EVERY_S, engine.run_board_discovery; first run
  FIRST_DISCOVERY_DELAY after start, or a day after the last run kept in the store), off with the setting tenants.ENABLED_KEY.
  It never overlaps a market sweep: it starts only while none runs, and before each of its requests it waits while a sweep
  runs or is due (wait_turn), so a sweep waits at most for the one request in flight. The app passes `discovery_fn` (cli.py);
  without it there is no discovery lane;
- housekeeping: every HOUSEKEEPING_TICK_S a look whether the day's full re-score is due (engine.rescore_if_stale), so the
  freshness part of every stored score stays true.

A long market sweep never holds up a dream scout. "Start to start": a lane's next run is due `interval` after its last run
STARTED, so the cadence does not drift by the run time (a run longer than its interval is followed at once by the next).
`status()` feeds the live countdown in the UI ("kind" is "watch"/"market"/"feeds" while checking, else ""). Lane threads never
die on exceptions and stop gracefully. Nothing here applies to jobs: assisted apply only.
"""
from __future__ import annotations

import random
import threading
import time
from typing import Callable, Dict, Optional

from . import diagnostics, engine

DREAM_EVERY_S = 5 * 60.0
DISCOVERY_EVERY_S = 24 * 3600.0
FIRST_DISCOVERY_DELAY = 3600.0
MARKET_EVERY_S = 15 * 60.0
MARKET_CHOICES = (15, 30, 60)          # minutes between whole-market searches the person may pick
MARKET_SETTING = "market_every_minutes"
SCAN_BYTES_KEY = "scan_bytes_day"      # {"day": "YYYY-MM-DD", "bytes": n}: what the day's market sweeps used
FEEDS_EVERY_S = 15 * 60.0
FIRST_MARKET_DELAY = 45.0   # seconds after start before the first market sweep
FIRST_FEEDS_DELAY = 30.0
HOUSEKEEPING_TICK_S = 60.0
LANES = ("dream", "market", "feeds", "discovery")
_EXCLUSIVE = {"market": "discovery", "discovery": "market"}         # never run at the same time
_KIND = {"dream": "watch", "market": "market", "feeds": "feeds"}        # CycleResult.kind / status keys of each lane
_WHAT = {"dream": "your dream companies", "market": "the whole market", "feeds": "the job feeds"}


def market_minutes(store) -> int:
    """The minutes between whole-market searches: the stored choice when it is one of MARKET_CHOICES, else 15. Never raises."""
    try:
        v = store.get_setting(MARKET_SETTING, None)
    except Exception:
        return MARKET_CHOICES[0]
    return v if isinstance(v, int) and not isinstance(v, bool) and v in MARKET_CHOICES else MARKET_CHOICES[0]


def _day(t: float) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(t))


def add_scan_bytes(store, n, when: float) -> None:
    """Add one sweep's bytes to the total of its local day. Never raises."""
    try:
        n = int(n or 0)
        if n <= 0:
            return
        day, cur = _day(when), store.get_setting(SCAN_BYTES_KEY, None)
        before = int(cur.get("bytes") or 0) if isinstance(cur, dict) and cur.get("day") == day else 0
        store.set_setting(SCAN_BYTES_KEY, {"day": day, "bytes": before + n})
    except Exception:
        pass


def scan_bytes_today(store, now: Optional[float] = None) -> int:
    """The bytes the market sweeps used on the local day of `now` (default: today). Never raises."""
    try:
        cur = store.get_setting(SCAN_BYTES_KEY, None)
        day = _day(time.time() if now is None else now)
        return int(cur.get("bytes") or 0) if isinstance(cur, dict) and cur.get("day") == day else 0
    except Exception:
        return 0


class Scheduler:
    def __init__(self, store, *, load_profile: Callable = None, watch_fn: Callable = None, market_fn: Callable = None,
                 feeds_fn: Callable = None, market_enabled: Optional[Callable[[], bool]] = None, jitter: float = 10.0,
                 first_market_delay: float = FIRST_MARKET_DELAY, first_feeds_delay: float = FIRST_FEEDS_DELAY,
                 tick: float = 0.5, dream_every: float = DREAM_EVERY_S, market_every: Optional[float] = None,
                 feeds_every: float = FEEDS_EVERY_S, clock: Callable[[], float] = time.time, rescore_at_start: bool = True,
                 rescore_every: float = engine.RESCORE_EVERY_S, housekeeping_tick: float = HOUSEKEEPING_TICK_S,
                 discovery_fn: Optional[Callable] = None, first_discovery_delay: float = FIRST_DISCOVERY_DELAY,
                 discovery_every: float = DISCOVERY_EVERY_S):
        """rescore_at_start: the score-version re-score at start and the daily re-score of the housekeeping thread (tests turn
        both off). market_every: None = the person's choice (market_minutes), read each time the market lane is scheduled.
        discovery_fn: the discovery lane's run (the app passes engine.run_board_discovery); None = no discovery lane."""
        self.store = store
        self._load_profile = load_profile or engine.load_profile
        self._fns: Dict[str, Callable] = {"dream": watch_fn or engine.run_dream_scout,
                                          "market": market_fn or engine.run_market_sweep, "feeds": feeds_fn or engine.run_feeds}
        if discovery_fn is not None:
            self._fns["discovery"] = discovery_fn
        self._market_enabled = market_enabled or (lambda: bool(store.get_setting("market_enabled", True)))
        self._every = {"dream": float(dream_every), "feeds": float(feeds_every), "discovery": float(discovery_every)}
        self._market_every = None if market_every is None else float(market_every)
        self._first = {"market": float(first_market_delay), "feeds": float(first_feeds_delay),
                       "discovery": float(first_discovery_delay)}
        self.jitter, self.tick, self._clock = jitter, tick, clock
        self._rescore_at_start = rescore_at_start
        self._rescore_every, self._housekeeping_tick = float(rescore_every), float(housekeeping_tick)
        self._stop = threading.Event()
        self._wake = {lane: threading.Event() for lane in LANES}
        self._threads: Dict[str, threading.Thread] = {}
        self._lock = threading.Lock()
        self._force: set = set()
        self._lanes = {lane: {"state": "idle", "progress": None, "next_at": None, "started": None, "last": None, "runs": 0}
                       for lane in LANES}
        self._st = {"last_error": "", "running": False, "started_at": self._clock()}

    # ------------------------------------------------------------------------------------------ lifecycle
    def start(self, run_immediately: bool = True) -> None:
        if any(t.is_alive() for t in self._threads.values()):
            return
        self._stop.clear()
        now = self._clock()
        with self._lock:
            self._st.update(running=True, started_at=now)
            for lane in LANES:
                first = (0.0 if run_immediately else self._every_s(lane)) if lane == "dream" else self._first[lane]
                at = now + first
                if lane == "discovery":
                    at = self._first_discovery(at) if lane in self._fns else None
                self._lanes[lane].update(state="waiting" if at is not None else "idle", next_at=at, progress=None)
            engine.note_next_scan("market", self._lanes["market"]["next_at"])
        if self._rescore_at_start:
            try:
                engine.rescore_on_version(self.store, now=now)
            except Exception:
                pass
            t = threading.Thread(target=self._housekeeping_loop, name="jobwatch-housekeeping", daemon=True)
            self._threads["housekeeping"] = t
            t.start()
        for lane in (x for x in LANES if x in self._fns):
            t = threading.Thread(target=self._loop, args=(lane,), name=f"jobwatch-{lane}", daemon=True)
            self._threads[lane] = t
            t.start()

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        for ev in self._wake.values():
            ev.set()
        for t in list(self._threads.values()):
            t.join(timeout)
        with self._lock:
            self._st["running"] = False
            for st in self._lanes.values():
                st.update(state="idle", progress=None)

    @property
    def _thread(self) -> Optional[threading.Thread]:
        return self._threads.get("dream")

    def run_now(self, kind: str = "watch") -> None:
        """Ask for an immediate run: "watch"/"dream" (dream companies), "market", "feeds" or "discovery"."""
        lane = {"watch": "dream", "dream": "dream", "market": "market", "feeds": "feeds",
                "discovery": "discovery"}.get(kind, "dream")
        if lane not in self._fns:
            return
        with self._lock:
            self._force.add(lane)
        self._wake[lane].set()

    def status(self) -> dict:
        with self._lock:
            lanes = {k: dict(v) for k, v in self._lanes.items()}
            st = dict(self._st)
        running = [lane for lane in ("market", "dream", "feeds") if lanes[lane]["state"] == "checking"]
        top = running[0] if running else ""
        st.update(state="checking" if running else ("waiting" if st["running"] else "idle"),
                  what=_WHAT.get(top, ""), kind=_KIND.get(top, ""), progress=lanes[top]["progress"] if top else None,
                  next_watch_at=lanes["dream"]["next_at"], next_dream_at=lanes["dream"]["next_at"],
                  next_market_at=lanes["market"]["next_at"], next_feeds_at=lanes["feeds"]["next_at"],
                  last_watch=lanes["dream"]["last"], last_dream=lanes["dream"]["last"], last_market=lanes["market"]["last"],
                  last_feeds=lanes["feeds"]["last"], next_discovery_at=lanes["discovery"]["next_at"],
                  last_discovery=lanes["discovery"]["last"], server_time=time.time(),
                  lanes={k: {"state": v["state"], "next_at": v["next_at"], "started": v["started"], "runs": v["runs"],
                             "progress": v["progress"]} for k, v in lanes.items()})
        return st

    # ----------------------------------------------------------------------------------------------- loop
    def housekeeping(self) -> None:
        """The day's full re-score when it is due (engine.rescore_if_stale, timed by this scheduler's clock). Never raises."""
        try:
            engine.rescore_if_stale(self.store, self._clock(), self._rescore_every)
        except Exception as e:
            diagnostics.log_exception("scheduler", e)

    def _housekeeping_loop(self) -> None:
        while not self._stop.is_set():
            self.housekeeping()
            self._stop.wait(self._housekeeping_tick)

    def _profile(self):
        try:
            return self._load_profile()
        except Exception:
            return engine.Profile()

    def _every_s(self, lane: str) -> float:
        if lane == "market":
            return self._market_every if self._market_every is not None else market_minutes(self.store) * 60.0
        return self._every.get(lane, DREAM_EVERY_S)

    def _interval(self, kind: str) -> float:
        return self._every_s({"watch": "dream"}.get(kind, kind))

    def reschedule(self, lane: str = "market") -> None:
        """After the person changed the lane's interval: the next run is due that interval after the last run started (at once
        when that time has passed). A lane that has not run yet keeps its first start."""
        with self._lock:
            started = self._lanes[lane]["started"]
            if started is None or self._lanes[lane]["state"] == "checking":
                return
        self._schedule(lane, started)

    def _jitter(self) -> float:
        return random.uniform(-self.jitter, self.jitter) if self.jitter else 0.0

    def _next(self, kind: str) -> float:
        """The next start of a lane whose run starts now (start to start, with jitter)."""
        return self._clock() + max(0.0, self._interval(kind) + self._jitter())

    def _loop(self, lane: str) -> None:
        while not self._stop.is_set():
            try:
                self._step(lane)
            except Exception as e:  # never die
                diagnostics.log_exception("scheduler", e)
                with self._lock:
                    self._st["last_error"] = f"{type(e).__name__}: {str(e)[:120]}"
                    self._lanes[lane].update(state="waiting", progress=None)
                try:
                    self.store.log_event("error", f"scheduler: {type(e).__name__}")
                except Exception:
                    pass
            self._wake[lane].wait(self.tick)
            self._wake[lane].clear()

    def _first_discovery(self, at: float) -> float:
        """The first discovery run: `at`, or a day after the last run kept in the store when that is later (a restart does not
        bring the daily run forward)."""
        from .discovery import tenants
        try:
            last = tenants.last_run(self.store)
        except Exception:
            last = None
        return max(at, last + self._every_s("discovery")) if last is not None and last <= self._clock() else at

    def _step(self, lane: str) -> None:
        now = self._clock()
        other = _EXCLUSIVE.get(lane)
        with self._lock:
            forced = lane in self._force
            nxt = self._lanes[lane]["next_at"]
            if not forced and (nxt is None or now < nxt):
                return
            if other and self._lanes[other]["state"] == "checking":
                return                      # due: it starts once the other lane's request or sweep ends
            self._force.discard(lane)
            if other:
                self._lanes[lane]["state"] = "checking"     # claimed before the lock is let go
        if lane == "market" and not forced and not self._market_enabled():
            self._schedule(lane, now)
            return
        if lane == "discovery" and not forced and not self._discovery_enabled():
            self._schedule(lane, now)
            return
        self._run(lane)

    def _discovery_enabled(self) -> bool:
        from .discovery import tenants
        return tenants.enabled(self.store)

    def wait_turn(self) -> bool:
        """The discovery lane's gate before each request: it waits while a market sweep runs, is due or was asked for (the two
        never overlap), then holds the turn until its next call. False once the scheduler stops."""
        while not self._stop.is_set():
            enabled = self._market_enabled()
            with self._lock:
                m = self._lanes["market"]
                due = enabled and m["next_at"] is not None and self._clock() >= m["next_at"]
                if m["state"] != "checking" and "market" not in self._force and not due:
                    self._lanes["discovery"]["state"] = "checking"
                    return True
                self._lanes["discovery"]["state"] = "paused"
            self._wake["discovery"].wait(self.tick)
            self._wake["discovery"].clear()
        return False

    def _schedule(self, lane: str, started: float) -> None:
        nxt = started + max(0.0, self._every_s(lane) + self._jitter())
        with self._lock:
            self._lanes[lane].update(next_at=nxt, state="waiting", progress=None)
        if lane in ("market", "dream"):
            engine.note_next_scan(lane, nxt)

    def _run(self, lane: str) -> None:
        started = self._clock()
        with self._lock:
            self._lanes[lane].update(state="checking", progress=None, started=started)
            self._st["last_error"] = ""

        def progress(done, total):
            with self._lock:
                self._lanes[lane]["progress"] = [done, total]

        try:
            extra = {"wait_turn": self.wait_turn} if lane == "discovery" else {}
            res = self._fns[lane](self.store, self._profile(), should_stop=self._stop.is_set, on_progress=progress, **extra)
            summary = res.asdict() if hasattr(res, "asdict") else {"summary": str(res)}
            summary["summary"] = res.summary() if hasattr(res, "summary") else str(res)
            with self._lock:
                self._lanes[lane]["last"] = summary
            if lane == "market":
                add_scan_bytes(self.store, getattr(res, "bytes", 0), started)
        except Exception as e:
            diagnostics.log_exception("scheduler", e)
            with self._lock:
                self._st["last_error"] = f"{type(e).__name__}: {str(e)[:120]}"
            try:
                self.store.log_event("error", f"{lane} run failed: {type(e).__name__}")
            except Exception:
                pass
        finally:
            with self._lock:
                self._lanes[lane]["runs"] += 1
            self._schedule(lane, started)
