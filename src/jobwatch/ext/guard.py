"""Per-app bridge state: injectable clock, request-rate window, bad-credential lockout, job leases, reported stages and what
the plan endpoint saw of each running form (`observed`, see reasons.Observed).

Rate and lockout are keyed by client address only (the Origin header is chosen by the caller). FAIL_LIMIT failures from every
client together within FAIL_WINDOW_S also burn the outstanding pairing code, so a new one must be minted. The per-client tables
never hold more than MAX_CLIENTS entries."""
from __future__ import annotations

import math
import threading
import time
import weakref
from collections import deque
from typing import Any, Callable, Deque, Dict, Optional, Tuple

from . import health, pairing

RATE_LIMIT = 120
RATE_WINDOW_S = 60.0
FAIL_LIMIT = 5
FAIL_WINDOW_S = 60.0
LOCKOUT_S = 60.0
LEASE_S = 120.0        # four 30 s heartbeats: the extension renews the lease of the job it works on with every ping
BEAT_WRITE_S = 30.0    # the last-heard-from time reaches the settings at most this often (a changed phase is written at once)
MAX_CLIENTS = 1024

_create_lock = threading.Lock()
_by_store: "weakref.WeakValueDictionary[int, State]" = weakref.WeakValueDictionary()


class State:
    def __init__(self, clock: Callable[[], float] = time.time, sleep: Callable[[float], None] = time.sleep, store: Any = None):
        self.clock, self.sleep, self.store = clock, sleep, store
        self.add_leads: Optional[Callable[..., Any]] = None
        self.lock = threading.Lock()
        self._hits: Dict[str, Deque[float]] = {}
        self._fails: Dict[str, Deque[float]] = {}
        self._all_fails: Deque[float] = deque()
        self._locked_until: Dict[str, float] = {}
        self.leases: Dict[int, float] = {}
        self.stages: Dict[int, str] = {}
        self.observed: Dict[int, Any] = {}
        self.seen = 0.0
        self._beat: Optional[Dict[str, Any]] = None
        self._since = 0.0
        self._beat_written = 0.0

    def heartbeat(self, store: Any, beat: Optional[Dict[str, Any]] = None) -> None:
        """The extension just made an authenticated request: remember when (`ext_seen_at`) and, for a ping that says it, what it is
        doing (`ext_beat`). Settings are written when the beat changed or BEAT_WRITE_S passed since the last write."""
        now = self.clock()
        with self.lock:
            self.seen = now
            changed = beat is not None and beat != self._beat
            if not changed and now - self._beat_written < BEAT_WRITE_S:
                return
            if beat is not None:
                self._beat = dict(beat)
                if changed:
                    self._since = now
            self._beat_written = now
            write = dict(self._beat) if self._beat is not None else None
            since = self._since
        try:
            store.set_setting(health.SEEN_KEY, now)
            if write is not None:
                store.set_setting(health.BEAT_KEY, write)
                store.set_setting(health.SINCE_KEY, since)
        except Exception:
            pass

    def renew(self, job_id: int) -> None:
        """Extend the lease of a job the extension says it is working on (a restart of jobwatch forgot the lease)."""
        with self.lock:
            self.leases[job_id] = self.clock() + LEASE_S

    def admit(self, client: str) -> Optional[int]:
        """None when the request may proceed, else the Retry-After seconds (locked out or over the rate)."""
        now = self.clock()
        with self.lock:
            until = self._locked_until.get(client, 0.0)
            if now < until:
                return max(1, math.ceil(until - now))
            self._prune(now)
            hits = self._hits.setdefault(client, deque())
            while hits and hits[0] <= now - RATE_WINDOW_S:
                hits.popleft()
            if len(hits) >= RATE_LIMIT:
                return max(1, math.ceil(hits[0] + RATE_WINDOW_S - now))
            hits.append(now)
            return None

    def failed(self, client: str) -> None:
        now = self.clock()
        burn = False
        with self.lock:
            self._prune(now)
            fails = self._fails.setdefault(client, deque())
            for q in (fails, self._all_fails):
                while q and q[0] <= now - FAIL_WINDOW_S:
                    q.popleft()
                q.append(now)
            if len(fails) >= FAIL_LIMIT:
                self._locked_until[client] = now + LOCKOUT_S
                fails.clear()
            if len(self._all_fails) >= FAIL_LIMIT:
                self._all_fails.clear()
                burn = True
        if burn and self.store is not None:
            self.store.set_setting(pairing.CODE_KEY, None)

    def _prune(self, now: float) -> None:
        """Drop expired entries once a table is full, then the oldest ones if it is still full (caller holds the lock)."""
        tables = ((self._hits, RATE_WINDOW_S), (self._fails, FAIL_WINDOW_S))
        if all(len(t) < MAX_CLIENTS for t, _w in tables) and len(self._locked_until) < MAX_CLIENTS:
            return
        for table, window in tables:
            for k in [k for k, q in table.items() if not q or q[-1] <= now - window]:
                del table[k]
        for k in [k for k, until in self._locked_until.items() if until <= now]:
            del self._locked_until[k]
        for table in (self._hits, self._fails, self._locked_until):
            while len(table) >= MAX_CLIENTS:
                del table[next(iter(table))]

    def lease(self, job_id: int) -> bool:
        """Take the job for LEASE_S seconds; False when it was already handed out within that time."""
        now = self.clock()
        with self.lock:
            if self.leases.get(job_id, 0.0) > now:
                return False
            self.leases[job_id] = now + LEASE_S
            return True

    def leased(self, job_id: int) -> bool:
        with self.lock:
            return self.leases.get(job_id, 0.0) > self.clock()

    def advance(self, job_id: int, stage: str, rank: Dict[str, int], floor: int) -> bool:
        """Record `stage` when it moves the job forward (past both the remembered stage and `floor`)."""
        with self.lock:
            prev = rank.get(self.stages.get(job_id, ""), -1)
            if rank[stage] <= max(prev, floor):
                return False
            self.stages[job_id] = stage
            return True


def state_for(app: Any) -> State:
    st = getattr(app, "ext_state", None)
    if st is None:
        with _create_lock:
            st = getattr(app, "ext_state", None)
            if st is None:
                st = State(store=getattr(app, "store", None))
                app.ext_state = st
                try:
                    _by_store[id(app.store)] = st
                except (AttributeError, TypeError):
                    pass
    return st


def leased(store: Any, job_id: int) -> bool:
    """True when the bridge serving `store` handed `job_id` to the extension and its lease is still live."""
    try:
        st = _by_store.get(id(store))
    except TypeError:
        return False
    return st is not None and st.leased(job_id)


def client_key(addr: Tuple[Any, ...], origin: str = "") -> str:
    """The client address alone: `origin` is accepted for the callers' sake and ignored, since any caller can rotate it."""
    return str(addr[0]) if addr else ""
