"""Keep Windows awake while jobwatch applies by itself, and notice when the computer was asleep.

While Auto mode has applications running, or waiting while the applying hours are open and the daily limit is not reached
(wanted), one long-lived daemon thread asks Windows to stay awake with SetThreadExecutionState(ES_CONTINUOUS |
ES_SYSTEM_REQUIRED). The request belongs to the thread that made it, so every call is made from that one thread, and it is
cleared (ES_CONTINUOUS alone) when the work is done and when jobwatch stops. The display may still turn off, and closing the lid
or pressing the power button still puts the computer to sleep: Windows does not let a program prevent that. On other systems
nothing is asked (no subprocess, no other tool).

The same thread wakes every TICK_S seconds; a wait that lasted far longer (asleep_for) means the computer was asleep or paused,
and that is written to the event log once, with when it started. The apply watchdog uses asleep_for too, so a sleep never counts
as a job's time.

Heartbeat (what report.coverage_of_period reads): `beat(store)` writes the time to the settings key ALIVE_KEY at most every
BEAT_S seconds (this thread and the scheduler's minute tick both call it), and a beat that finds the previous one more than
GAP_MIN_S old logs GAP_TEXT ("jobwatch was not running or the computer was asleep from <a> to <b>"). `run_started` and
`run_stopped` log the start and stop of each run (STARTED_TEXT, STOPPED_TEXT); SINCE_KEY holds the first beat ever, so a period
before it is not called "not running".
"""
from __future__ import annotations

import os
import threading
import time
from datetime import datetime
from typing import Callable, Optional

ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001
TICK_S = 20.0
GAP_MIN_S = 180.0
AWAKE_TEXT = "Keeping this computer awake while applying"
RELEASED_TEXT = "No longer keeping the computer awake"
REFUSED_TEXT = "Windows did not accept the request to stay awake, so it may sleep while jobwatch applies"
SLEEP_TEXT = "The computer was asleep or paused for about {minutes} minutes, from {start:%H:%M} to {end:%H:%M}"
GAP_TEXT = "jobwatch was not running or the computer was asleep from {start:%Y-%m-%d %H:%M} to {end:%Y-%m-%d %H:%M}"
STARTED_TEXT = "jobwatch started"
STOPPED_TEXT = "jobwatch stopped"
ALIVE_KEY = "alive_at"            # settings: the latest heartbeat (local ISO time)
SINCE_KEY = "alive_since"         # settings: the first heartbeat ever (local ISO time)
BEAT_S = 60.0
_beat_lock = threading.Lock()
_last_beat: dict = {}             # id(store) -> the time of its latest beat written


def _iso(t: float) -> str:
    return datetime.fromtimestamp(t).isoformat(timespec="seconds")


def beat(store, now: Optional[float] = None, force: bool = False) -> None:
    """One heartbeat at `now` (default time.time()): ALIVE_KEY, written at most every BEAT_S seconds unless `force`; a previous
    beat more than GAP_MIN_S older logs GAP_TEXT once. Never raises."""
    t = time.time() if now is None else float(now)
    try:
        with _beat_lock:
            last = _last_beat.get(id(store))
            if not force and last is not None and 0 <= t - last < BEAT_S:
                return
            prev = store.get_setting(ALIVE_KEY)
            try:
                prev_t = datetime.fromisoformat(str(prev)).timestamp() if prev else None
            except ValueError:
                prev_t = None
            if prev_t is not None and t - prev_t > GAP_MIN_S:
                store.log_event("info", GAP_TEXT.format(start=datetime.fromtimestamp(prev_t), end=datetime.fromtimestamp(t)))
            store.set_setting(ALIVE_KEY, _iso(t))
            if not store.get_setting(SINCE_KEY):
                store.set_setting(SINCE_KEY, _iso(t))
            _last_beat[id(store)] = t
    except Exception:
        pass


def run_started(store, now: Optional[float] = None) -> None:
    """The start of a run: a GAP_TEXT line for the time since the last beat of the previous run (when longer than GAP_MIN_S),
    STARTED_TEXT and a fresh beat. Never raises."""
    t = time.time() if now is None else float(now)
    beat(store, t, force=True)
    try:
        store.log_event("info", STARTED_TEXT)
    except Exception:
        pass


def run_stopped(store, now: Optional[float] = None) -> None:
    """The end of a run: a last beat and STOPPED_TEXT. Never raises."""
    beat(store, now, force=True)
    try:
        store.log_event("info", STOPPED_TEXT)
    except Exception:
        pass


def asleep_for(elapsed: float, tick: float) -> float:
    """Seconds the computer was asleep or paused during a wait meant to last `tick` seconds that took `elapsed` seconds of wall
    clock time: elapsed - tick when elapsed is over 3 ticks and over GAP_MIN_S, else 0."""
    return elapsed - tick if elapsed > max(3.0 * tick, GAP_MIN_S) else 0.0


def windows_call(flags: int) -> int:
    """SetThreadExecutionState(flags) for the calling thread; the previous state, 0 when Windows refused."""
    import ctypes
    fn = ctypes.windll.kernel32.SetThreadExecutionState
    fn.argtypes = [ctypes.c_uint32]
    fn.restype = ctypes.c_uint32
    return int(fn(flags))


def default_call() -> Optional[Callable[[int], int]]:
    return windows_call if os.name == "nt" else None


def wanted(store) -> bool:
    """Auto mode, and an application is running, or one waits while the applying hours are open and the daily limit is not
    reached. Never raises (False)."""
    try:
        from . import engine
        profile = engine.load_profile() if engine.profile_exists() else engine.Profile()
        if engine.auto_mode(profile) != "auto":
            return False
        st = engine.APPLY.status()
        if st["running"]:
            return True
        return bool(st["queued"]) and engine.apply_window_open(store) and not engine.daily_cap_reached(store)
    except Exception:
        return False


class Keeper:
    """The keep-awake thread. `call(flags) -> previous state` is the operating system call (None: nothing is asked, as on every
    system but Windows); `want(store)` says whether the computer should stay awake now; `wall` is the wall clock."""

    def __init__(self, store, *, call: Optional[Callable[[int], int]] = None, want: Callable = wanted,
                 wall: Callable[[], float] = time.time, tick: float = TICK_S):
        self.store, self.call, self.want, self.wall, self.tick = store, call, want, wall, tick
        self.awake = False
        self._refused = False
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        run_started(self.store, self.wall())
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="jobwatch-power", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout)
            run_stopped(self.store, self.wall())

    def _loop(self) -> None:
        try:
            while not self._stop.is_set():
                before = self.wall()
                if self._stop.wait(self.tick):
                    break
                self.step(self.wall() - before)
        finally:
            self.set_awake(False)

    def step(self, elapsed: float) -> None:
        """One tick after a wait that took `elapsed` seconds: report a sleep, then ask for or release the keep-awake state."""
        gap = asleep_for(elapsed, self.tick)
        if gap:
            end = self.wall()
            self._log("info", SLEEP_TEXT.format(minutes=max(1, int(round(gap / 60.0))), start=datetime.fromtimestamp(end - gap),
                                                end=datetime.fromtimestamp(end)))
        beat(self.store, self.wall())
        try:
            on = bool(self.want(self.store))
        except Exception:
            on = False
        self.set_awake(on)

    def set_awake(self, on: bool) -> None:
        if self.call is None or on == self.awake:
            return
        try:
            ok = self.call(ES_CONTINUOUS | ES_SYSTEM_REQUIRED if on else ES_CONTINUOUS) != 0
        except Exception:
            ok = False
        if on and not ok:
            if not self._refused:
                self._refused = True
                self._log("warn", REFUSED_TEXT)
            return
        self.awake = on
        self._log("info", AWAKE_TEXT if on else RELEASED_TEXT)

    def _log(self, level: str, text: str) -> None:
        try:
            self.store.log_event(level, text)
        except Exception:
            pass


KEEPER: Optional[Keeper] = None


def start(store) -> Keeper:
    """Start the process's keep-awake thread (cli.main)."""
    global KEEPER
    if KEEPER is None:
        KEEPER = Keeper(store, call=default_call())
    KEEPER.start()
    return KEEPER


def stop() -> None:
    """Release the keep-awake state and end the thread (cli.main, at shutdown)."""
    global KEEPER
    if KEEPER is not None:
        KEEPER.stop()
        KEEPER = None
