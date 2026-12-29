"""Where a page's time goes, for the "slow pages" and "database speed" sections of Copy diagnostics (GET /diagnostics).

* TimedLock: the store's reentrant lock. It knows who holds it (thread, the Store method that took it, the SQL that runs now,
  since when) and adds the time a thread waits for it to that thread's Timing.
* Timing: one request's numbers (wait for the lock, time inside SQLite, SQL calls), filled by TimedLock and db._Locked while
  `with measure():` runs on the request's thread; Server-Timing gives them to the browser.
* SlowPages: the 30 slowest pages of the last hour and how many pages were slow, per page. A page is named by its route and
  the names of its query fields, never their values; nothing personal is kept.
* save_speed: how long one small write and its save to disk take (synchronous=FULL), measured once per process.
"""
from __future__ import annotations

import os
import re
import sys
import threading
import time
from collections import deque
from datetime import datetime
from typing import Any, Deque, Dict, List, Optional, Tuple

WAIT_NOTE_S = 0.2       # a wait for the lock at least this long records what the holder was doing
SLOW_S = 1.0            # a page at least this slow counts as slow
KEEP = 30
WINDOW_S = 3600.0
SIZES_EVERY_S = 60.0
_TL = threading.local()
_DB_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "db.py")
_PLUMBING = frozenset(("call", "__getattr__", "__enter__", "__exit__", "__next__", "__del__", "__setattr__", "acquire"))


class Timing:
    __slots__ = ("start", "lock", "db", "sql", "waits")

    def __init__(self) -> None:
        self.start = time.perf_counter()
        self.lock = 0.0
        self.db = 0.0
        self.sql = 0
        self.waits: List[Dict[str, Any]] = []

    def split(self, total: float) -> Dict[str, float]:
        """{lock, db, render, total} in seconds; render is the rest of the request (Python work, building the page)."""
        return {"lock": self.lock, "db": self.db, "render": max(0.0, total - self.lock - self.db), "total": total}


def current() -> Optional[Timing]:
    return getattr(_TL, "timing", None)


class measure:
    """`with measure() as t:` collects this thread's lock waits and SQLite time into t until the block ends."""

    def __enter__(self) -> Timing:
        self._outer = current()
        self.timing = _TL.timing = Timing()
        return self.timing

    def __exit__(self, *exc: Any) -> None:
        _TL.timing = self._outer


def server_timing(split: Dict[str, float]) -> str:
    return ", ".join("%s;dur=%.1f" % (k, split[k] * 1000) for k in ("lock", "db", "render", "total"))


class TimedLock:
    """threading.RLock with the holder's label. Uncontended cost: one extra frame lookup per first acquire."""
    __slots__ = ("_lock", "_depth", "_thread", "_frame", "_since", "sql", "writes")

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._depth = 0
        self._thread: Any = None
        self._frame: Any = None
        self._since = 0.0
        self.sql = ""           # the statement the holder runs now (db._Locked sets it)
        self.writes = 0         # statements other than SELECT run under this lock (db._Locked counts them; Store.memo reads it)

    def acquire(self, blocking: bool = True, timeout: float = -1) -> bool:
        if not self._lock.acquire(False):
            if not blocking:
                return False
            held = self.holder()
            t0 = time.perf_counter()
            got = self._lock.acquire(True, timeout)
            _waited(time.perf_counter() - t0, held)
            if not got:
                return False
        self._depth += 1
        if self._depth == 1:
            self._thread, self._frame = threading.current_thread(), sys._getframe(1)
            self._since, self.sql = time.perf_counter(), ""
        return True

    def release(self) -> None:
        self._depth -= 1
        if self._depth == 0:
            self._thread = self._frame = None
            self.sql = ""
        self._lock.release()

    def __enter__(self) -> "TimedLock":
        self.acquire()
        return self

    def __exit__(self, *exc: Any) -> None:
        self.release()

    def holder(self) -> Optional[Dict[str, Any]]:
        """{thread, what (the Store method or other function that took the lock), sql, since} of the holder now, or None."""
        thread, frame, since, sql = self._thread, self._frame, self._since, self.sql
        if thread is None or frame is None:
            return None
        what = ""
        f = frame
        while f is not None:
            code = f.f_code
            if not (code.co_name in _PLUMBING and code.co_filename in (_DB_FILE, __file__)):
                what = code.co_name
                break
            f = f.f_back
        return {"thread": thread.name, "what": what, "sql": " ".join(str(sql or "").split())[:60], "since": since}


def _waited(seconds: float, held: Optional[Dict[str, Any]]) -> None:
    t = current()
    if t is None:
        return
    t.lock += seconds
    if seconds >= WAIT_NOTE_S and held is not None:
        t.waits.append({"thread": held["thread"], "what": held["what"], "sql": held["sql"], "waited": seconds,
                        "held": time.perf_counter() - held["since"]})


def thread_words(name: str) -> str:
    """A thread's name in plain words."""
    n = str(name or "")
    m = re.fullmatch(r"jobwatch-apply-(?:job-)?(\d+)", n)
    if m:
        return "apply worker %s" % m.group(1)
    known = {"jobwatch-scheduler": "the job check", "jobwatch-events": "the live status updates",
             "jobwatch-apply": "the assist lane", "jobwatch-apply-refill": "the apply queue refill",
             "jobwatch-kick": "a queueing pass", "MainThread": "jobwatch's start-up"}
    if n in known:
        return known[n]
    if "process_request_thread" in n:
        return "another page or request"
    return n.replace("jobwatch-", "") or "another task"


# ------------------------------------------------------------------------------------------------------------ slow pages
def route_name(path: str, query: Dict[str, Any], routes: List[Any], method: str = "GET") -> str:
    """The page's route (a regex route as its pattern with each group shown as <...>) and its query field names, sorted."""
    name = path
    for r in routes:
        if r.method != method:
            continue
        if isinstance(r.pattern, str):
            if r.pattern == path:
                name = path
                break
        elif r.pattern.fullmatch(path):
            name = re.sub(r"\((?:[^()\\]|\\.)*\)", "<...>", r.pattern.pattern)
            break
    else:
        name = "(unknown page)"
    names = sorted(k for k in (query or {}) if re.fullmatch(r"[A-Za-z0-9_.-]{1,40}", str(k)))
    return name + ("?" + "&".join(names) if names else "")


class SlowPages:
    def __init__(self, keep: int = KEEP, window_s: float = WINDOW_S, slow_s: float = SLOW_S, clock=time.time):
        self.keep, self.window_s, self.slow_s, self.clock = keep, window_s, slow_s, clock
        self._lock = threading.Lock()
        self._worst: List[Dict[str, Any]] = []
        self._seen: Dict[str, Deque[Tuple[float, bool]]] = {}
        self._sizes: Tuple[float, Any] = (float("-inf"), None)

    def _prune(self, now: float) -> None:
        cut = now - self.window_s
        self._worst = [r for r in self._worst if r["at"] >= cut]
        for name in list(self._seen):
            q = self._seen[name]
            while q and q[0][0] < cut:
                q.popleft()
            if not q:
                del self._seen[name]

    def wants(self, total: float) -> bool:
        """Would a page this slow be kept (the list is not full, or it is slower than the fastest kept)?"""
        with self._lock:
            self._prune(self.clock())
            return len(self._worst) < self.keep or total > self._worst[-1]["split"]["total"]

    def note(self, name: str, split: Dict[str, float], sql: int, size: int, waits: List[Dict[str, Any]],
             context: Optional[Dict[str, Any]] = None) -> None:
        now = self.clock()
        with self._lock:
            self._prune(now)
            self._seen.setdefault(name, deque()).append((now, split["total"] >= self.slow_s))
            if len(self._worst) >= self.keep and split["total"] <= self._worst[-1]["split"]["total"]:
                return
            rec = {"at": now, "page": name, "split": dict(split), "sql": int(sql), "size": int(size),
                   "waits": sorted(waits, key=lambda w: -w["waited"])[:3], "context": dict(context or {})}
            self._worst.append(rec)
            self._worst.sort(key=lambda r: -r["split"]["total"])
            del self._worst[self.keep:]

    def sizes(self, read) -> Any:
        """read() (the store's job and application counts) at most once a minute."""
        now = time.monotonic()
        with self._lock:
            at, value = self._sizes
        if now - at < SIZES_EVERY_S:
            return value
        try:
            value = read()
        except Exception:
            value = None
        with self._lock:
            self._sizes = (now, value)
        return value

    def snapshot(self) -> Tuple[List[Dict[str, Any]], Dict[str, Tuple[int, int]]]:
        with self._lock:
            self._prune(self.clock())
            per = {n: (len(q), sum(1 for _t, slow in q if slow)) for n, q in self._seen.items()}
            return [dict(r) for r in self._worst], per

    def text(self) -> List[str]:
        worst, per = self.snapshot()
        lines = ["The slowest pages of the last hour, slowest first. For each: when, the page, how long jobwatch took for it, "
                 "and where that time went (waiting for the database while something else used it, inside the database, "
                 "building the page). A page counts as slow from %.1f s." % self.slow_s]
        if not worst:
            lines.append("No page was shown in the last hour.")
        for r in worst:
            lines.append(_record_line(r))
        slow = sorted(((n, c) for n, c in per.items() if c[1]), key=lambda x: (-x[1][1], x[0]))
        lines.append("Slow pages per page in the last hour: " + (
            "; ".join("%s %d of %d" % (n, c[1], c[0]) for n, c in slow) if slow else "none"))
        return lines


def _s(seconds: float) -> str:
    if seconds >= 1:
        return "%.2f s" % seconds
    return "%.1f ms" % (seconds * 1000) if seconds < 0.01 else "%d ms" % round(seconds * 1000)


def _record_line(r: Dict[str, Any]) -> str:
    sp, ctx = r["split"], r.get("context") or {}
    when = datetime.fromtimestamp(r["at"]).strftime("%H:%M:%S")
    parts = ["waited %s for the database" % _s(sp["lock"]), "%s inside the database (%d queries)" % (_s(sp["db"]), r["sql"]),
             "%s building the page" % _s(sp["render"])]
    line = "%s %s took %s: %s; %d KB." % (when, r["page"], _s(sp["total"]), ", ".join(parts), round(r["size"] / 1024))
    for w in r.get("waits") or []:
        line += (" It waited %s while %s used the database (%s%s) for %s." %
                 (_s(w["waited"]), thread_words(w["thread"]), w["what"] or "unknown", (': "%s"' % w["sql"]) if w["sql"] else "",
                  _s(w["held"])))
    busy = []
    if ctx.get("checking"):
        busy.append("a job check was running")
    if ctx.get("applying"):
        busy.append("%d %s being applied to" % (ctx["applying"], "job was" if ctx["applying"] == 1 else "jobs were"))
    if busy:
        line += " Meanwhile " + " and ".join(busy) + "."
    if ctx.get("jobs") is not None:
        line += " The database then held {:,} jobs and {:,} applications.".format(ctx["jobs"], ctx["applications"])
    return line


# ------------------------------------------------------------------------------------------------------- database speed
_SAVE: Dict[str, Any] = {}
_SAVE_LOCK = threading.Lock()


def save_speed(store) -> Optional[Dict[str, float]]:
    """{write, save, waited} in seconds for one small write in a transaction and its COMMIT (synchronous=FULL: on disk), measured
    once per process on the store's own connection (a settings key no page reads). None when it could not be measured."""
    with _SAVE_LOCK:
        if "result" in _SAVE:
            return _SAVE["result"]
        out = None
        try:
            t0 = time.perf_counter()
            tx = store._tx()
            db = tx.__enter__()
            t1 = time.perf_counter()
            try:
                db.execute("INSERT INTO settings(key, value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                           ("diagnostics_save_probe", "%.0f" % time.time()))
                t2 = time.perf_counter()
            except BaseException:
                tx.__exit__(*sys.exc_info())
                raise
            tx.__exit__(None, None, None)
            t3 = time.perf_counter()
            out = {"waited": t1 - t0, "write": t2 - t1, "save": t3 - t2}
        except Exception:
            out = None
        _SAVE["result"] = out
        return out


def speed_text(store) -> List[str]:
    s = save_speed(store)
    lines = []
    if s is None:
        lines.append("The time of a database save could not be measured.")
    else:
        lines.append("A database save takes %s on this computer (the write %s, putting it safely on disk %s). Every save "
                     "holds the database, so pages wait behind saves of the apply workers and the job check; on a computer "
                     "where a save takes more than about 50 ms, an antivirus scanning the database files is a likely cause."
                     % (_s(s["write"] + s["save"]), _s(s["write"]), _s(s["save"])))
    try:
        path = str(store.path)
        sizes = [(label, os.path.getsize(p)) for label, p in (("database", path), ("its write log", path + "-wal"))
                 if os.path.exists(p)]
        lines.append("File sizes: " + ", ".join("%s %.1f MB" % (label, n / 1e6) for label, n in sizes) + ".")
    except Exception:
        pass
    return lines
