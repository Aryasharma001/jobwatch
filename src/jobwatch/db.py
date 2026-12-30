"""SQLite store shared by the scheduler, engine, web server and CLI. Standard library only. Owner: core.

One connection guarded by an RLock (WAL mode, so other processes such as `--once` can read/write at the same time). Migrations are
idempotent: tables are `CREATE IF NOT EXISTS`, missing columns are added, `PRAGMA user_version` records the schema version.
User state (jobs.state) and application rows are never touched by `upsert_jobs`.
"""
from __future__ import annotations

import csv
import json
import re
import sqlite3
import threading
import time
import types
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

from . import dedupe as _dedupe
from . import diagnostics as _diagnostics
from . import paths, perf as _perf, posting_time, record
from .matching import HARD_FIRST_REASON_LIKES, TIER_RANK, location_variants, place_facets
from .models import (APP_STATUSES, FINAL_APP_STATUSES, JOB_STATES, NOT_INTERESTED_REASONS, TIERS, Company, Fit, Job)

SCHEMA_VERSION = 9
SUPPRESSED_KEY = "suppressed_companies"

_TABLES = [
    """CREATE TABLE IF NOT EXISTS companies(
        id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, ats TEXT NOT NULL, token TEXT NOT NULL COLLATE NOCASE,
        enabled INTEGER NOT NULL DEFAULT 1, tier TEXT NOT NULL DEFAULT 'watch', UNIQUE(ats, token))""",
    """CREATE TABLE IF NOT EXISTS jobs(
        id INTEGER PRIMARY KEY AUTOINCREMENT, key TEXT NOT NULL UNIQUE, source TEXT NOT NULL, company TEXT NOT NULL DEFAULT '',
        token TEXT NOT NULL DEFAULT '', job_id TEXT NOT NULL DEFAULT '', title TEXT NOT NULL DEFAULT '',
        location TEXT NOT NULL DEFAULT '', url TEXT NOT NULL DEFAULT '', apply_url TEXT NOT NULL DEFAULT '',
        posted TEXT NOT NULL DEFAULT '', sort_date TEXT NOT NULL DEFAULT '', remote INTEGER NOT NULL DEFAULT 0,
        salary TEXT NOT NULL DEFAULT '', tier TEXT NOT NULL DEFAULT 'other', score INTEGER NOT NULL DEFAULT 0, level TEXT,
        families TEXT NOT NULL DEFAULT '[]', required_yoe INTEGER, reasons TEXT NOT NULL DEFAULT '[]',
        needs_description INTEGER NOT NULL DEFAULT 0, state TEXT NOT NULL DEFAULT 'new', first_seen TEXT NOT NULL DEFAULT '',
        last_seen TEXT NOT NULL DEFAULT '', app_status TEXT NOT NULL DEFAULT '', app_note TEXT NOT NULL DEFAULT '',
        description TEXT, domains TEXT NOT NULL DEFAULT '[]', apply_verdict TEXT NOT NULL DEFAULT '',
        apply_reason TEXT NOT NULL DEFAULT '', posted_ts TEXT NOT NULL DEFAULT '', posted_conf TEXT NOT NULL DEFAULT '')""",
    """CREATE TABLE IF NOT EXISTS applications(
        id INTEGER PRIMARY KEY AUTOINCREMENT, job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
        status TEXT NOT NULL, note TEXT NOT NULL DEFAULT '', screenshot TEXT NOT NULL DEFAULT '', time TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS apply_attempts(
        id INTEGER PRIMARY KEY AUTOINCREMENT, job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
        time TEXT NOT NULL, via TEXT NOT NULL DEFAULT '', vendor TEXT NOT NULL DEFAULT '', completed INTEGER NOT NULL DEFAULT 0,
        reasons TEXT NOT NULL DEFAULT '[]', questions TEXT NOT NULL DEFAULT '[]', req_done INTEGER NOT NULL DEFAULT 0,
        req_total INTEGER NOT NULL DEFAULT 0, all_done INTEGER NOT NULL DEFAULT 0, all_total INTEGER NOT NULL DEFAULT 0)""",
    """CREATE TABLE IF NOT EXISTS application_events(
        id INTEGER PRIMARY KEY AUTOINCREMENT, job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
        time TEXT NOT NULL, via TEXT NOT NULL, kind TEXT NOT NULL, text TEXT NOT NULL DEFAULT '', data TEXT NOT NULL DEFAULT '{}')""",
    """CREATE TABLE IF NOT EXISTS proofs(
        id INTEGER PRIMARY KEY AUTOINCREMENT, job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
        time TEXT NOT NULL, status TEXT NOT NULL, data TEXT NOT NULL DEFAULT '{}')""",
    "CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY AUTOINCREMENT, time TEXT NOT NULL, level TEXT NOT NULL, "
    "message TEXT NOT NULL)",
    # one row per board or careers page read (market sweep, dream lane): the coverage line and the sweep plan read these
    """CREATE TABLE IF NOT EXISTS board_checks(
        key TEXT PRIMARY KEY, source TEXT NOT NULL, token TEXT NOT NULL, company TEXT NOT NULL DEFAULT '',
        last_try REAL NOT NULL DEFAULT 0, last_ok REAL NOT NULL DEFAULT 0, first_ok REAL NOT NULL DEFAULT 0,
        error TEXT NOT NULL DEFAULT '', jobs INTEGER NOT NULL DEFAULT 0)""",
]
VERDICTS = ("auto", "assist", "alert")
STALE_QUEUED_NOTE = "not started: jobwatch was closed or restarted"
INTERRUPTED_NOTE = "interrupted: jobwatch was closed or restarted while this application ran"
# Statuses that mean "jobwatch is applying / has applied to this company" (company cooldown).
_ACTIVE_APP_STATUSES = ("QUEUED", "NEEDS_HUMAN", "FILLED", "SUBMITTED", "UNCONFIRMED")
# Columns added after the first release go here: (table, column, definition). Applied only when missing.
_ADDED_COLUMNS: List[tuple] = [("jobs", "domains", "TEXT NOT NULL DEFAULT '[]'"),       # v2: industry domains (JSON list)
                               ("jobs", "apply_verdict", "TEXT NOT NULL DEFAULT ''"),    # v3: apply preflight auto|assist|alert
                               ("jobs", "apply_reason", "TEXT NOT NULL DEFAULT ''"),     # v3: why (plain sentence)
                               ("jobs", "posted_ts", "TEXT NOT NULL DEFAULT ''"),        # v4: posting time, UTC text or ''
                               ("jobs", "posted_conf", "TEXT NOT NULL DEFAULT ''"),      # v4: posting_time confidence
                               ("jobs", "dismiss_reason", "TEXT NOT NULL DEFAULT ''"),   # v6: why the job was marked not interested
                               ("jobs", "dismissed_from", "TEXT NOT NULL DEFAULT ''"),   # v6: the state to restore it to
                               ("jobs", "outcome", "TEXT NOT NULL DEFAULT ''"),          # v8: what the person says happened
                               ("jobs", "outcome_at", "TEXT NOT NULL DEFAULT ''"),       # v8: when they recorded it
                               ("jobs", "outcome_note", "TEXT NOT NULL DEFAULT ''"),     # v8: their short note
                               ("companies", "dream", "INTEGER NOT NULL DEFAULT 0"),     # a dream company (scouted every 5 min)
                               ("companies", "careers_url", "TEXT"),                     # the link the person pasted
                               ("companies", "page_kind", "TEXT"),                       # ats | page | script_only | ""
                               ("companies", "last_scout", "TEXT"),                      # ISO time of the last read
                               ("companies", "scout_note", "TEXT"),                      # why the last read failed, "" when fine
                               ("board_checks", "base_jobs", "INTEGER NOT NULL DEFAULT -1"),   # jobs stored by its first read
                               ("jobs", "places", "TEXT NOT NULL DEFAULT ''"),           # location facets (JSON), '' = not set
                               ("jobs", "notified_at", "TEXT NOT NULL DEFAULT ''"),      # its one score alert was given ('' = no)
                               ("jobs", "told", "TEXT NOT NULL DEFAULT ''")]             # the summary alert it was in (a key)
_INDEXES = [
    "CREATE INDEX IF NOT EXISTS ix_jobs_newest ON jobs(sort_date DESC, id DESC)",
    "CREATE INDEX IF NOT EXISTS ix_jobs_score ON jobs(score DESC, sort_date DESC, id DESC)",
    "CREATE INDEX IF NOT EXISTS ix_jobs_tier_score ON jobs(tier, score DESC)",
    "CREATE INDEX IF NOT EXISTS ix_jobs_state ON jobs(state)",
    "CREATE INDEX IF NOT EXISTS ix_jobs_company ON jobs(company COLLATE NOCASE)",
    "CREATE INDEX IF NOT EXISTS ix_jobs_source_token ON jobs(source, token)",
    "CREATE INDEX IF NOT EXISTS ix_jobs_first_seen ON jobs(first_seen)",
    "CREATE INDEX IF NOT EXISTS ix_jobs_level ON jobs(level)",
    "CREATE INDEX IF NOT EXISTS ix_jobs_appstatus ON jobs(app_status) WHERE app_status != ''",
    "CREATE INDEX IF NOT EXISTS ix_jobs_verdict ON jobs(apply_verdict) WHERE apply_verdict != ''",
    "CREATE INDEX IF NOT EXISTS ix_apps_job ON applications(job_id, id)",
    "CREATE INDEX IF NOT EXISTS ix_apps_time ON applications(time)",
    "CREATE INDEX IF NOT EXISTS ix_attempts_time ON apply_attempts(time)",
    "CREATE INDEX IF NOT EXISTS ix_appevents_job ON application_events(job_id, id)",
    "CREATE INDEX IF NOT EXISTS ix_proofs_job ON proofs(job_id, id)",
]
_JOB_FIELDS = ("id, key, source, company, token, job_id, title, location, url, apply_url, posted, remote, salary, description, "
               "tier, score, level, families, required_yoe, reasons, needs_description, state, first_seen, last_seen, "
               "app_status, app_note, domains, apply_verdict, apply_reason, posted_ts, posted_conf, outcome, outcome_at, "
               "outcome_note, places")
_FIT_UPDATE = ("UPDATE jobs SET tier=?, score=?, level=?, families=?, required_yoe=?, reasons=?, needs_description=?, domains=? "
               "WHERE id=?")
_FIT_PLACES_UPDATE = ("UPDATE jobs SET tier=?, score=?, level=?, families=?, required_yoe=?, reasons=?, needs_description=?, "
                      "domains=?, places=? WHERE id=?")
_DEFAULT_TIERS = ("strong", "stretch", "other")  # "excluded" (a hard mismatch or not software) is shown only when asked for
UNKNOWN_DOMAIN = "unknown"                       # the Domain filter's option for jobs with no domain found
_REMOTE_RX = re.compile(r"\bremote\b|work from home|\bwfh\b|anywhere", re.I)
_MAX_EVENTS = 5000
# Lifecycle events (sleep, keep-awake, restart, start, stop, not running) are what the morning report and report.coverage_of_period
# read; they are kept apart from the night's info lines, newest _MAX_LIFE_EVENTS of them, whatever their level.
LIFECYCLE_TEXTS = ("The computer was asleep or paused for about", "Keeping this computer awake", "No longer keeping the computer awake",
                   "jobwatch was closed or restarted", "jobwatch started", "jobwatch stopped", "jobwatch was not running or the computer was asleep from")
_MAX_LIFE_EVENTS = 2000
_LIFE_SQL = "(" + " OR ".join("instr(message, ?) > 0" for _ in LIFECYCLE_TEXTS) + ")"
_MAX_ATTEMPTS = 50000              # rows kept; attempts_since reads at most _ATTEMPTS_READ unless asked for more
_ATTEMPTS_READ = 5000
# Application log: newest 200 rows per job; every _APP_EVENTS_PRUNE_EVERY rows, finished jobs' rows older than
# _APP_EVENTS_KEEP_DAYS go, and above _APP_EVENTS_SOFT_CAP rows the oldest rows of finished jobs go first; _MAX_APP_EVENTS is
# the hard ceiling (newest rows by id) checked on every insert.
_MAX_APP_EVENTS = 400000
_APP_EVENTS_SOFT_CAP = 360000
_APP_EVENTS_KEEP_DAYS = 60
_APP_EVENTS_PRUNE_EVERY = 500
_OPEN_APP_STATUSES = ("QUEUED", "NEEDS_HUMAN", "FILLED", "NO_BROWSER")
_MAX_APP_EVENTS_PER_JOB = 200
TRACKER_DELAY_S = 5.0              # the tracker CSV is rewritten at most once per this many seconds (flush_tracker: now)
_MAX_EVENT_DATA = 40000
_WAITING_WHERE = "tier='other' AND needs_description=1 AND description IS NULL AND state != 'dismissed'"
_HARD_SQL = "(" + " OR ".join("reasons LIKE ?" for _ in HARD_FIRST_REASON_LIKES) + ")"
_UTC_TEXT_GLOB = "[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z"   # the shape of jobs.sort_date


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _as_list(v: Any) -> Optional[List[str]]:
    if v is None or v == "":
        return None
    return [v] if isinstance(v, str) else list(v)


def _like(s: str) -> str:
    return "%" + s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def _places_json(location: Any, remote: Any) -> str:
    """jobs.places: the job's location facets as JSON (a job whose location text says remote is remote)."""
    loc = str(location or "")
    return json.dumps(place_facets(loc, bool(remote) or bool(_REMOTE_RX.search(loc))))


def norm_company(name: Any) -> str:
    """A company name as compared for suppression: lower case, letters and digits only, one space between words."""
    return " ".join(re.findall(r"[a-z0-9]+", str(name or "").lower()))


def _utc_text(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _local_to_utc_text(text: str) -> str:
    """ISO date/date-time -> UTC text; a naive value (first_seen, the web `since`) is local time. '' when unusable."""
    s = str(text or "").strip()
    try:
        return _utc_text(datetime.fromisoformat(s[:-1] + "+00:00" if s.endswith("Z") else s))
    except (ValueError, OverflowError, OSError):
        return ""


DATE_ONLY_SEEN_HOURS = 36


def _sort_date(ts: str, conf: str, first_seen: str) -> str:
    """jobs.sort_date: posted_ts, else first_seen, both UTC text so they compare as strings. A posting that gives only its date
    sorts by first_seen when jobwatch first saw it within DATE_ONLY_SEEN_HOURS after the start of that date, so a Posted window
    in hours keeps a job first seen in that window."""
    seen = _local_to_utc_text(first_seen)
    if ts and seen and conf == posting_time.DATE_ONLY:
        try:
            end = _utc_text(datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
                            + timedelta(hours=DATE_ONLY_SEEN_HOURS))
        except ValueError:
            end = ""
        if ts <= seen <= end:
            return seen
    return ts or seen or _utc_text(datetime.now(timezone.utc))


def _posted_cols(posted: str, first_seen: str, conf: str = "") -> tuple:
    """(posted_ts, posted_conf, sort_date) (sort_date: see _sort_date).
    `conf` (Job.posted_conf) replaces the inferred confidence when the adapter knows it; "unknown" drops the time."""
    pt = posting_time.normalize(posted)
    if conf == posting_time.UNKNOWN:
        pt = posting_time.PostedTime(None, posting_time.UNKNOWN)
    elif conf in posting_time.CONFIDENCES and pt.dt is not None:
        pt = posting_time.PostedTime(pt.dt, conf)
    ts = _utc_text(pt.dt) if pt.dt else ""
    return ts, pt.confidence, _sort_date(ts, pt.confidence, first_seen)


# Settings of removed features (search and job-feed API keys, scheduled search state): deleted on open so no old key stays on disk.
RETIRED_SETTINGS = ("brave_api_key", "adzuna_app_id", "adzuna_app_key", "discovery_enabled", "discovery_budget", "discovery_last",
                    "discovery_watch_at")


_SQL_CALLS = frozenset(("execute", "executemany", "executescript"))


def _is_select(sql: Any) -> bool:
    return str(sql).lstrip()[:6].upper() == "SELECT"


class _Locked:
    """The store's connection, or one of its cursors, behind the store's lock: every call that reaches SQLite holds it. The
    SQLite library may be built for one thread per connection at a time (THREADSAFE=2, as on macOS): a call from a second
    thread while another is inside SQLite can crash the whole process, so nothing that reads the connection, not even a test
    or a cursor read after its query's lock was released, can skip the lock. The lock is reentrant (the store's own methods
    already hold it)."""
    __slots__ = ("_obj", "_lock", "_main")

    def __init__(self, obj: Any, lock: Any, main: Any = None):
        object.__setattr__(self, "_obj", obj)
        object.__setattr__(self, "_lock", lock)
        object.__setattr__(self, "_main", main)     # the reader's main connection: every statement but a SELECT runs there

    def __getattr__(self, name: str) -> Any:
        # a bound method keeps its cursor alive: it is looked up and dropped behind the lock at each call, so the cursor is
        # freed only by __del__ below, never by a method object freed elsewhere
        with self._lock:
            value = getattr(self._obj, name)
            if isinstance(value, (sqlite3.Connection, sqlite3.Cursor)):
                return _Locked(value, self._lock, self._main)   # cursor.connection
            if not isinstance(value, (types.BuiltinMethodType, types.MethodType)):
                return value                                    # row_factory, text_factory, lastrowid, rowcount ...
            del value

        def call(*args: Any, **kwargs: Any) -> Any:
            if self._main is not None and name in _SQL_CALLS and not _is_select(args[0] if args else ""):
                return getattr(self._main, name)(*args, **kwargs)
            with self._lock:
                if name in _SQL_CALLS and args and hasattr(self._lock, "sql"):
                    self._lock.sql = args[0]                    # what the holder runs now (perf.TimedLock.holder)
                    if not _is_select(args[0]):
                        self._lock.writes += 1                  # every write path, for Store.memo
                t = _perf.current()
                if t is None:
                    out = getattr(self._obj, name)(*args, **kwargs)
                else:
                    t0 = time.perf_counter()
                    try:
                        out = getattr(self._obj, name)(*args, **kwargs)
                    finally:
                        t.db += time.perf_counter() - t0
                        t.sql += name in _SQL_CALLS
                return _Locked(out, self._lock, self._main) if isinstance(out, sqlite3.Cursor) else out
        return call

    def __setattr__(self, name: str, value: Any) -> None:
        with self._lock:
            setattr(self._obj, name, value)

    def __iter__(self) -> "_Locked":
        return self

    def __enter__(self) -> "_Locked":
        with self._lock:
            self._obj.__enter__()
        return self

    def __exit__(self, *exc: Any) -> Any:
        with self._lock:
            return self._obj.__exit__(*exc)

    def __next__(self) -> Any:
        with self._lock:
            t = _perf.current()
            if t is None:
                return next(self._obj)
            t0 = time.perf_counter()
            try:
                return next(self._obj)
            finally:
                t.db += time.perf_counter() - t0

    def __del__(self) -> None:
        # a cursor resets its statement when it is freed: that, too, happens behind the lock
        try:
            with self._lock:
                object.__setattr__(self, "_obj", None)
        except Exception:
            pass


_SCOPE = threading.local()


class ReadScope:
    """`with ReadScope():` one page render, or one live-status computation, on this thread: inside it Store.memo reads once and
    hands every caller its own copy. Other threads (apply workers, the scheduler) never see it; a nested scope joins the
    outer one. `reader=True` (a GET page, the live-status poll): the store's SELECTs also go through its second connection,
    which never waits for another thread's save (Store._reads_aside)."""

    def __init__(self, reader: bool = False):
        self._reader = reader

    def __enter__(self) -> "ReadScope":
        self._outer = getattr(_SCOPE, "memo", None) is not None
        if not self._outer:
            _SCOPE.memo = {}
            _SCOPE.reader = self._reader
        return self

    def __exit__(self, *exc: Any) -> None:
        if not self._outer:
            _SCOPE.memo = None
            _SCOPE.reader = False

    @staticmethod
    def active() -> bool:
        return getattr(_SCOPE, "memo", None) is not None


class Store:
    def __init__(self, path: Optional[Path] = None):
        self.path = Path(path) if path else paths.db_path()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._wlock = _perf.TimedLock()     # reentrant; knows its holder for Copy diagnostics (perf.py)
        self._csv_lock = threading.Lock()
        self._csv_state = threading.Lock()
        self._csv_due: Dict[str, Any] = {"dirty": False, "timer": None, "last": float("-inf"), "closed": False}
        self.desc_retry: Dict[str, float] = {}   # in memory only (engine._desc_retry_later): job key -> time it may be asked again
        self._rlock = _perf.TimedLock()
        self._rconn: Optional[_Locked] = None
        self._wconn = _Locked(sqlite3.connect(str(self.path), check_same_thread=False, timeout=30, isolation_level=None),
                              self._wlock)
        self._wconn.row_factory = sqlite3.Row
        with self._wlock:
            try:
                wal = str(self._wconn.execute("PRAGMA journal_mode=WAL").fetchone()[0]).lower() == "wal"
            except sqlite3.DatabaseError:
                wal = False
            self._wconn.execute("PRAGMA synchronous=FULL")   # every commit on disk: the Submit mark must survive a power cut
            self._wconn.execute("PRAGMA foreign_keys=ON")
            self._migrate()
        self._rconn = self._open_reader() if wal else None

    def _open_reader(self) -> Optional[_Locked]:
        """The second connection, for SELECTs of GET pages and the live-status poll (WAL: a reader never waits for the writer's
        COMMIT). None when it cannot open: everything then uses the one connection, as before."""
        try:
            conn = sqlite3.connect(str(self.path), check_same_thread=False, timeout=30, isolation_level=None)
        except sqlite3.Error:
            return None
        try:
            conn.row_factory = sqlite3.Row
            for pragma in ("synchronous=FULL", "foreign_keys=ON", "query_only=ON"):    # query_only: a stray write fails here
                conn.execute("PRAGMA " + pragma)
        except sqlite3.Error:
            conn.close()
            return None
        return _Locked(conn, self._rlock, self._wconn)       # nobody else has it yet: wrapped once it is set up

    def _reads_aside(self) -> bool:
        """This thread's reads go through the second connection: inside a ReadScope(reader=True), while this thread does not hold
        the main lock (inside a transaction it reads what it wrote)."""
        return (self._rconn is not None and getattr(_SCOPE, "reader", False)
                and self._wlock._thread is not threading.current_thread())

    @property
    def _conn(self) -> "_Locked":
        return self._rconn if self._reads_aside() else self._wconn

    @property
    def _lock(self) -> Any:
        return self._rlock if self._reads_aside() else self._wlock

    # ------------------------------------------------------------------------------------------------ plumbing
    def close(self) -> None:
        """Write a pending tracker CSV change, then close the connection."""
        self.flush_tracker()
        with self._csv_state:
            self._csv_due["closed"] = True
        with self._csv_lock:            # an export a timer thread is still writing ends first
            pass
        with self._wlock:
            self._wconn.close()
        if self._rconn is not None:
            with self._rlock:
                self._rconn.close()

    def _migrate(self) -> None:
        c = self._conn
        c.execute("BEGIN IMMEDIATE")
        try:
            before = int(c.execute("PRAGMA user_version").fetchone()[0])
            for ddl in _TABLES:
                c.execute(ddl)
            had_dream = "dream" in {r["name"] for r in c.execute("PRAGMA table_info(companies)")}
            for table, col, definition in _ADDED_COLUMNS:     # jobs stored before score alerts: one summary (engine.alert_due)
                have = {r["name"] for r in c.execute(f"PRAGMA table_info({table})")}
                if col not in have:
                    c.execute(f"ALTER TABLE {table} ADD COLUMN {col} {definition}")
            self._backfill_places(c)
            if not had_dream:       # the old watchlist is the dream list now
                c.execute("UPDATE companies SET dream=1, page_kind='ats' WHERE tier='watch'")
            rows = c.execute("SELECT id, posted, first_seen FROM jobs WHERE posted_conf = ''").fetchall()
            c.executemany("UPDATE jobs SET posted_ts=?, posted_conf=?, sort_date=? WHERE id=?",
                          [_posted_cols(r["posted"], r["first_seen"]) + (r["id"],) for r in rows])
            for ddl in _INDEXES:
                c.execute(ddl)
            if before < 6:
                self._backfill_not_interested(c)
            if before < 9:          # date-only postings first seen on their day sort by first_seen (_sort_date)
                rows = c.execute("SELECT id, posted_ts, first_seen FROM jobs WHERE posted_conf = 'date_only'").fetchall()
                c.executemany("UPDATE jobs SET sort_date=? WHERE id=?",
                              [(_sort_date(r["posted_ts"], posting_time.DATE_ONLY, r["first_seen"]), r["id"]) for r in rows])
            c.execute("DELETE FROM settings WHERE key IN (%s)" % ",".join("?" * len(RETIRED_SETTINGS)), RETIRED_SETTINGS)
            c.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
            c.execute("COMMIT")
        except BaseException:
            c.execute("ROLLBACK")
            raise

    @staticmethod
    def _backfill_places(c: sqlite3.Connection) -> None:
        """Location facets (matching.place_facets) for rows stored before the places column, or written without it."""
        rows = c.execute("SELECT id, location, remote FROM jobs WHERE places = ''").fetchall()
        c.executemany("UPDATE jobs SET places=? WHERE id=?", [(_places_json(r["location"], r["remote"]), r["id"]) for r in rows])

    @staticmethod
    def _backfill_not_interested(c: sqlite3.Connection) -> None:
        """v6: a job dismissed while its latest row was QUEUED or NEEDS_HUMAN gets a NOT_INTERESTED row, so it leaves every queue."""
        now = _now()
        rows = c.execute("SELECT a.job_id FROM applications a JOIN jobs j ON j.id = a.job_id WHERE j.state = 'dismissed' "
                         "AND a.status IN ('QUEUED','NEEDS_HUMAN') "
                         "AND a.id = (SELECT MAX(id) FROM applications WHERE job_id = a.job_id)").fetchall()
        for r in rows:
            c.execute("INSERT INTO applications(job_id, status, note, screenshot, time) VALUES(?,?,?,?,?)",
                      (r["job_id"], "NOT_INTERESTED", "marked not interested", "", now))
            c.execute("UPDATE jobs SET app_status='NOT_INTERESTED', app_note='marked not interested' WHERE id=?", (r["job_id"],))

    def _tx(self):
        return _Tx(self)

    def memo(self, key: Any, read: Any, copy: Any) -> Any:
        """Inside a ReadScope on this thread: `read()` once and `copy(value)` to every caller, read again after any write through
        this store's connection (perf.TimedLock.writes counts every statement but a SELECT, of every path and thread, without
        taking the lock: a memo hit never waits behind another thread's save). Outside a scope: `read()`."""
        memo = getattr(_SCOPE, "memo", None)
        if memo is None:
            return read()
        changes = self._wlock.writes
        hit = memo.get((self, key))
        if hit is None or hit[0] != changes:
            hit = memo[(self, key)] = (changes, read())
        return copy(hit[1])

    def _row(self, r: sqlite3.Row) -> Dict[str, Any]:
        d = dict(r)
        d["families"] = json.loads(d.get("families") or "[]")
        d["reasons"] = json.loads(d.get("reasons") or "[]")
        d["remote"] = bool(d.get("remote"))
        d["needs_description"] = bool(d.get("needs_description"))
        d["domains"] = json.loads(d.get("domains") or "[]")
        if "places" in d:
            d["places"] = json.loads(d.get("places") or "[]")
        return d

    # ------------------------------------------------------------------------------------------------ companies
    def add_company(self, c: Company) -> int:
        """Insert (ats, token) if new; an existing entry keeps its enabled flag. Returns the row id. A "watch" company is a dream
        company (the watchlist became the dream list)."""
        self._dream_cache = None
        with self._tx() as db:
            db.execute("INSERT OR IGNORE INTO companies(name, ats, token, enabled, tier, dream, page_kind) VALUES(?,?,?,?,?,?,?)",
                       (c.name, c.ats, c.token, int(c.enabled), c.tier, int(c.tier == "watch"),
                        "ats" if c.tier == "watch" else ""))
            return db.execute("SELECT id FROM companies WHERE ats=? AND token=?", (c.ats, c.token)).fetchone()["id"]

    def add_found_boards(self, companies: List[Company]) -> int:
        """The boards the discovery lane found: inserted enabled with tier "found" (never dream rows; a board already in the
        table, any tier, is left as it is). Returns how many were new."""
        n = 0
        with self._tx() as db:
            for c in companies or ():
                n += db.execute("INSERT OR IGNORE INTO companies(name, ats, token, enabled, tier, dream, page_kind) "
                                "VALUES(?,?,?,1,'found',0,'ats')", (str(c.name)[:200], c.ats, c.token)).rowcount
        return n

    def add_dream(self, c: Company, careers_url: str = "", page_kind: str = "ats") -> int:
        """Add or update one dream company row (enabled, tier "watch", dream=1) with the link pasted and the page kind
        ("ats" | "page" | "script_only" | ""). Returns the row id."""
        self._dream_cache = None
        kind = page_kind if page_kind in ("ats", "page", "script_only") else ""
        with self._tx() as db:
            db.execute("INSERT INTO companies(name, ats, token, enabled, tier, dream, careers_url, page_kind) "
                       "VALUES(?,?,?,1,'watch',1,?,?) ON CONFLICT(ats, token) DO UPDATE SET name=excluded.name, enabled=1, "
                       "tier='watch', dream=1, careers_url=COALESCE(NULLIF(excluded.careers_url, ''), careers_url), "
                       "page_kind=excluded.page_kind", (c.name[:200], c.ats, c.token, str(careers_url or "")[:2000], kind))
            return db.execute("SELECT id FROM companies WHERE ats=? AND token=?", (c.ats, c.token)).fetchone()["id"]

    def dream_companies(self, enabled_only: bool = False) -> List[Dict[str, Any]]:
        """Every dream company row: {name, ats, token, enabled, careers_url, page_kind, last_scout, scout_note, open_roles (in its
        last read), new_roles (jobs stored since its first read), last_ok (epoch, 0 = never read)}, by name."""
        q = ("SELECT c.name, c.ats, c.token, c.enabled, c.careers_url, c.page_kind, c.last_scout, c.scout_note, "
             "b.jobs AS open_roles, b.last_ok, b.base_jobs FROM companies c LEFT JOIN board_checks b "
             "ON b.key = c.ats || ':' || c.token WHERE c.dream = 1" + (" AND c.enabled = 1" if enabled_only else "")
             + " ORDER BY c.name COLLATE NOCASE, c.id")
        with self._lock:
            rows = [dict(r) for r in self._conn.execute(q).fetchall()]
            for r in rows:
                base = r.pop("base_jobs")
                stored = int(self._conn.execute("SELECT COUNT(*) FROM jobs WHERE source=? AND token=?",
                                                (r["ats"], r["token"])).fetchone()[0]) if base is not None and base >= 0 else 0
                r["new_roles"] = max(0, stored - int(base)) if base is not None and base >= 0 else 0
        for r in rows:
            r["enabled"] = bool(r["enabled"])
            r["open_roles"] = int(r["open_roles"] or 0)
            r["last_ok"] = float(r["last_ok"] or 0)
            for k in ("careers_url", "page_kind", "last_scout", "scout_note"):
                r[k] = str(r[k] or "")
        return rows

    def _dream_set(self) -> tuple:
        hit = getattr(self, "_dream_cache", None)
        if hit is not None:
            return hit
        with self._lock:
            rows = self._conn.execute("SELECT name, ats, token FROM companies WHERE dream = 1").fetchall()
        hit = ({(str(r["ats"]), str(r["token"]).lower()) for r in rows},
               {" ".join(str(r["name"]).split()).casefold() for r in rows if str(r["name"]).strip()})
        self._dream_cache = hit
        return hit

    def is_dream(self, company: str = "", source: str = "", token: str = "") -> bool:
        """True when a dream company row has this source + token, or its name equals `company` (case-insensitive). Cached until
        the companies table changes through this store."""
        boards, names = self._dream_set()
        if source and token and (str(source), str(token).lower()) in boards:
            return True
        name = " ".join(str(company or "").split()).casefold()
        return bool(name) and name in names

    def set_scout(self, ats: str, token: str, note: str = "", when: Optional[str] = None) -> None:
        """Record one read of a dream company: the time (ISO, local; now when None, "" for a row that is not read) and why it
        failed or is not read ("" when it worked)."""
        with self._tx() as db:
            db.execute("UPDATE companies SET last_scout=?, scout_note=? WHERE ats=? AND token=?",
                       (_now() if when is None else str(when), str(note or "")[:300], ats, token))

    def list_companies(self, enabled_only: bool = True, tier: Optional[str] = None) -> List[Company]:
        q, args = "SELECT name, ats, token, enabled, tier FROM companies WHERE 1=1", []
        if enabled_only:
            q += " AND enabled=1"
        if tier:
            q += " AND tier=?"
            args.append(tier)
        with self._lock:
            rows = self._conn.execute(q + " ORDER BY name COLLATE NOCASE, id", args).fetchall()
        return [Company(r["name"], r["ats"], r["token"], bool(r["enabled"]), r["tier"]) for r in rows]

    def remove_company(self, ats: str, token: str) -> None:
        self._dream_cache = None
        with self._tx() as db:
            db.execute("DELETE FROM companies WHERE ats=? AND token=?", (ats, token))

    def set_company_enabled(self, ats: str, token: str, enabled: bool) -> None:
        with self._tx() as db:
            db.execute("UPDATE companies SET enabled=? WHERE ats=? AND token=?", (int(bool(enabled)), ats, token))

    # ------------------------------------------------------------------------------------------------ board checks (coverage)
    def record_board_checks(self, rows: List[Dict[str, Any]]) -> None:
        """One read per row: {source, token, company, at (epoch), ok (bool), error ("" when ok), jobs (roles read)}. A failed
        read keeps the last good time and count."""
        params = []
        for r in rows or ():
            at, ok = float(r.get("at") or time.time()), bool(r.get("ok"))
            params.append((f"{r['source']}:{r['token']}", str(r["source"]), str(r["token"]), str(r.get("company") or "")[:200],
                           at, at if ok else 0.0, at if ok else 0.0, "" if ok else str(r.get("error") or "failed")[:300],
                           int(r.get("jobs") or 0) if ok else 0))
        if not params:
            return
        with self._tx() as db:
            db.executemany(
                "INSERT INTO board_checks(key, source, token, company, last_try, last_ok, first_ok, error, jobs) "
                "VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(key) DO UPDATE SET company=excluded.company, last_try=excluded.last_try, "
                "last_ok=CASE WHEN excluded.last_ok > 0 THEN excluded.last_ok ELSE board_checks.last_ok END, "
                "first_ok=CASE WHEN board_checks.first_ok > 0 THEN board_checks.first_ok ELSE excluded.first_ok END, "
                "error=excluded.error, jobs=CASE WHEN excluded.last_ok > 0 THEN excluded.jobs ELSE board_checks.jobs END",
                params)
            firsts = [p[0] for p in params if p[6] > 0]
            for i in range(0, len(firsts), 500):
                part = firsts[i:i + 500]
                db.execute("UPDATE board_checks SET base_jobs = (SELECT COUNT(*) FROM jobs WHERE jobs.source = "
                           "board_checks.source AND jobs.token = board_checks.token) WHERE base_jobs < 0 AND first_ok > 0 "
                           "AND key IN (%s)"
                           % ",".join("?" * len(part)), part)

    def board_checks(self) -> Dict[str, Dict[str, Any]]:
        """{"source:token": {source, token, company, last_try, last_ok, first_ok, error, jobs}} of every board ever read."""
        with self._lock:
            rows = self._conn.execute("SELECT * FROM board_checks").fetchall()
        return {r["key"]: dict(r) for r in rows}

    def hot_boards(self, fit_days: int = 60, new_days: int = 7) -> Set[tuple]:
        """{(source, lower-cased token)} of the boards a sliced market sweep reads every time: a job that passed the profile's
        filters (strong or stretch, or other without a hard mismatch and not waiting for its description) first seen in the last
        `fit_days` days, or a job new in the last `new_days` days (stored after the board's first read)."""
        fit_since = (datetime.now() - timedelta(days=max(0, int(fit_days)))).isoformat(timespec="seconds")
        new_since = (datetime.now() - timedelta(days=max(0, int(new_days)))).isoformat(timespec="seconds")
        with self._lock:
            rows = self._conn.execute(
                f"SELECT DISTINCT source, token FROM jobs WHERE first_seen >= ? AND (tier IN ('strong','stretch') OR "
                f"(tier = 'other' AND needs_description = 0 AND NOT {_HARD_SQL}))",
                [fit_since] + list(HARD_FIRST_REASON_LIKES)).fetchall()
            fresh = self._conn.execute(
                "SELECT DISTINCT j.source, j.token FROM jobs j JOIN board_checks b ON b.key = j.source || ':' || j.token "
                "WHERE j.first_seen >= ? AND b.first_ok > 0 AND replace(j.first_seen, 'T', ' ') > "
                "datetime(b.first_ok, 'unixepoch', 'localtime')", (new_since,)).fetchall()
        return {(str(r[0]), str(r[1]).lower()) for r in list(rows) + list(fresh)}

    # ------------------------------------------------------------------------------------------------ jobs
    @staticmethod
    def _fit_params(fit: Fit) -> tuple:
        if fit.tier not in TIERS:
            raise ValueError(f"unknown tier {fit.tier!r}")
        return (fit.tier, int(fit.score), fit.level, json.dumps(list(fit.families)), fit.required_yoe,
                json.dumps(list(fit.reasons)), int(bool(fit.needs_description)),
                json.dumps(list(getattr(fit, "domains", None) or [])))

    def upsert_jobs(self, jobs: List[Job], fits: List[Fit]) -> List[int]:
        """Insert unseen jobs (by job.key) with their fit and first_seen; return the ids of NEWLY inserted rows only.

        Rows that already exist only get last_seen refreshed (and a description filled in when they had none). Their fit is
        replaced only when the new tier is strictly higher; their posting time only when it was unknown and now is known.
        State and application data are never touched."""
        if len(jobs) != len(fits):
            raise ValueError("jobs and fits must have the same length")
        now, new_ids = _now(), []
        with self._tx() as db:
            for j, f in zip(jobs, fits):
                fp = self._fit_params(f)
                remote = int(bool(j.remote or _REMOTE_RX.search(j.location or "")))
                pc = _posted_cols(j.posted, now, getattr(j, "posted_conf", "") or "")
                cur = db.execute(
                    "INSERT OR IGNORE INTO jobs(key, source, company, token, job_id, title, location, url, apply_url, posted, "
                    "posted_ts, posted_conf, sort_date, remote, salary, description, tier, score, level, families, required_yoe, "
                    "reasons, needs_description, domains, state, first_seen, last_seen, places) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'new',?,?,?)",
                    (j.key, j.source, j.company, j.token, j.id, j.title, j.location, j.url, j.apply_url or j.url, j.posted)
                    + pc + (remote, j.salary, j.description) + fp + (now, now, _places_json(j.location, remote)))
                if cur.rowcount:
                    new_ids.append(cur.lastrowid)
                    continue
                row = db.execute("SELECT id, tier, description, posted_conf FROM jobs WHERE key=?", (j.key,)).fetchone()
                db.execute("UPDATE jobs SET last_seen=? WHERE id=?", (now, row["id"]))
                if row["posted_conf"] in ("", posting_time.UNKNOWN) and pc[1] != posting_time.UNKNOWN:
                    db.execute("UPDATE jobs SET posted=?, posted_ts=?, posted_conf=?, sort_date=? WHERE id=? "
                               "AND posted_conf IN ('', 'unknown')", (j.posted,) + pc + (row["id"],))
                if row["description"] is None and j.description is not None:
                    db.execute("UPDATE jobs SET description=? WHERE id=?", (j.description, row["id"]))
                if TIER_RANK.get(f.tier, 0) > TIER_RANK.get(row["tier"], 0):
                    db.execute(_FIT_UPDATE, fp + (row["id"],))
        return new_ids

    def known_keys(self, source: str, token: str) -> Set[str]:
        with self._lock:
            rows = self._conn.execute("SELECT key FROM jobs WHERE source=? AND token=?", (source, token)).fetchall()
        return {r["key"] for r in rows}

    def get_job(self, job_id: int) -> Optional[Dict[str, Any]]:
        raw = self.memo(("job", job_id), lambda: self._read_job(job_id), lambda v: v)     # prefetch_jobs: one read for many
        if raw is None:
            return None
        r, a = raw
        d = self._row(r)
        d["app_screenshot"] = a["screenshot"] if a else ""
        d["app_time"] = a["time"] if a else ""
        if a:  # the application table is the source of truth
            d["app_status"], d["app_note"] = a["status"], a["note"]
        return d

    def _read_job(self, job_id: int) -> Optional[tuple]:
        with self._lock:
            r = self._conn.execute(f"SELECT {_JOB_FIELDS} FROM jobs WHERE id=?", (job_id,)).fetchone()
            if r is None:
                return None
            a = self._conn.execute("SELECT id, status, note, screenshot, time FROM applications WHERE job_id=? "
                                   "ORDER BY id DESC LIMIT 1", (job_id,)).fetchone()
        return dict(r), (dict(a) if a else None)

    def _prefetch_parts(self, job_ids):
        """(ids, put) per 500 distinct ids inside a ReadScope (nothing outside one): put(key, value) stores what the single
        call would read under that call's memo key, so a loop over the ids reads once; a write before a call drops it as usual."""
        memo = getattr(_SCOPE, "memo", None)
        if memo is None:
            return
        ids = [int(i) for i in dict.fromkeys(job_ids or ())]
        changes = self._wlock.writes

        def put(key: tuple, value: Any) -> None:
            memo[(self, key)] = (changes, value)
        for at in range(0, len(ids), 500):
            yield ids[at:at + 500], put

    def prefetch_jobs(self, job_ids) -> None:
        """get_job of these ids from two reads instead of two per id (see _prefetch_parts)."""
        for part, put in self._prefetch_parts(job_ids):
            marks = ",".join("?" * len(part))
            with self._lock:
                jobs = {int(r["id"]): dict(r) for r in self._conn.execute(
                    f"SELECT {_JOB_FIELDS} FROM jobs WHERE id IN ({marks})", part).fetchall()}
                apps = {int(r["job_id"]): dict(r) for r in self._conn.execute(
                    "SELECT a.job_id, a.id, a.status, a.note, a.screenshot, a.time FROM applications a WHERE a.job_id IN (%s) "
                    "AND a.id = (SELECT MAX(id) FROM applications WHERE job_id = a.job_id)" % marks, part).fetchall()}
            for jid in part:
                app = apps.get(jid)
                if app is not None:
                    del app["job_id"]
                put(("job", jid), (jobs[jid], app) if jid in jobs else None)

    def _hidden_companies(self) -> List[str]:
        """The company names, as stored on jobs, whose normalised name is on the suppressed list (Not this company)."""
        with self._lock:
            have = set(self._suppressed_locked(self._conn))
            if not have:
                return []
            rows = self._conn.execute("SELECT DISTINCT company FROM jobs").fetchall()
        return [str(r[0]) for r in rows if norm_company(r[0]) in have]

    def _where(self, tiers=None, states=None, q=None, company=None, source=None, location=None, level=None, family=None,
               remote=None, since=None, domain=None, verdict=None, place=None, dream=None, hide_applied=None,
               hide_suppressed=None, role_open=None, _role_pick=False, told=None, **_ignored) -> tuple:
        where, args = [], []
        tl = _as_list(tiers) or list(_DEFAULT_TIERS)
        tier_sql = "tier IN (%s)" % ",".join("?" * len(tl))
        args += tl
        if role_open and (_as_list(family) or _as_list(domain) or _role_pick) and "excluded" not in tl:
            # hard reasons come first in the stored JSON and the role family one holds no quote: the first reason is that one
            # and the second (from just after the first '", "') is not a hard one
            second = "substr(reasons, instr(reasons, '\", \"') + 3)"
            tier_sql = ("(%s OR (tier = 'excluded' AND reasons LIKE ? AND (instr(reasons, '\", \"') = 0 OR NOT (%s))))"
                        % (tier_sql, " OR ".join(second + " LIKE ?" for _ in HARD_FIRST_REASON_LIKES)))
            args += ['["role family %'] + [p[1:] for p in HARD_FIRST_REASON_LIKES]
        where.append(tier_sql)
        if hide_applied:
            where.append("state != 'applied_manually' AND app_status NOT IN ('SUBMITTED','UNCONFIRMED')")
        if hide_suppressed:
            hidden = list(hide_suppressed) if isinstance(hide_suppressed, (list, tuple)) else self._hidden_companies()
            if hidden:
                where.append("company NOT IN (%s)" % ",".join("?" * len(hidden)))
                args += hidden
        sl = _as_list(states)
        if sl:
            where.append("state IN (%s)" % ",".join("?" * len(sl)))
            args += sl
        for word in (q or "").split():
            where.append("(title LIKE ? ESCAPE '\\' OR company LIKE ? ESCAPE '\\' OR location LIKE ? ESCAPE '\\')")
            args += [_like(word)] * 3
        if company:
            where.append("company = ? COLLATE NOCASE")
            args.append(company)
        if source:
            where.append("source = ?")
            args.append(source)
        if location:
            variants = location_variants(location) or [location.lower()]
            where.append("(" + " OR ".join("location LIKE ? ESCAPE '\\'" for _ in variants) + ")")
            args += [_like(v) for v in variants]
        ll = _as_list(level)
        if ll:
            where.append("level IN (%s)" % ",".join("?" * len(ll)))
            args += ll
        fl = _as_list(family)
        if fl:
            where.append("(" + " OR ".join("families LIKE ?" for _ in fl) + ")")
            args += ['%"' + f + '"%' for f in fl]
        if remote is not None and remote != "":
            where.append("remote = ?")
            args.append(1 if remote in (True, 1, "1", "true", "yes", "on") else 0)
        if since:
            where.append("sort_date >= ?")
            args.append(_local_to_utc_text(str(since)) or str(since)[:10])
        dl = _as_list(domain)
        if dl:
            parts = ["domains = '[]'" if d == UNKNOWN_DOMAIN else "domains LIKE ? ESCAPE '\\'" for d in dl]
            where.append("(" + " OR ".join(parts) + ")")
            args += [_like('"' + d.replace('"', "") + '"') for d in dl if d != UNKNOWN_DOMAIN]
        vl = _as_list(verdict)
        if vl:
            where.append("apply_verdict IN (%s)" % ",".join("?" * len(vl)))
            args += vl
        pl = _as_list(place)
        if pl:
            where.append("(" + " OR ".join("places LIKE ? ESCAPE '\\'" for _ in pl) + ")")
            args += [_like('"' + str(p).replace('"', "") + '"') for p in pl]
        if dream in (True, 1, "1", "true", "yes", "on"):
            where.append("EXISTS (SELECT 1 FROM companies c WHERE c.dream = 1 AND ((c.ats = jobs.source AND "
                         "c.token = jobs.token) OR (c.name != '' AND c.name = jobs.company COLLATE NOCASE)))")
        if told:
            where.append("told = ?")
            args.append(str(told))
        return " AND ".join(where), args

    def list_jobs(self, *, tiers=None, states=None, q=None, company=None, source=None, location=None, level=None,
                  family=None, remote=None, since=None, domain=None, verdict=None, place=None, dream=None, hide_applied=None,
                  hide_suppressed=None, role_open=None, told=None, sort: str = "newest", limit: int = 100,
                  offset: int = 0) -> List[Dict[str, Any]]:
        """Filtered, sorted, paginated job rows. `tiers=None` means strong+stretch+other (not 'excluded': a hard mismatch or not
        a software job). `since` is an ISO date or date-time (naive = local time): jobs posted at/after that instant
        (first_seen when the posting time is unknown). sort 'newest' = posting time (else first_seen) then id; 'score' = fit
        score then newest. `family`, `domain` and `place` each take one value or a list (any of them; filters combine with
        AND): a models.FAMILIES key, a domains.DOMAINS key or UNKNOWN_DOMAIN (no domain found), a matching.place_facets string.
        `dream=True`: only jobs of a dream company (Store.is_dream's rule). `verdict` = an apply preflight verdict.
        `hide_applied=True`: no job you applied to (state applied_manually, or app_status SUBMITTED or UNCONFIRMED).
        `hide_suppressed=True`: no job of a company on the suppressed list (Not this company, compared as norm_company).
        `role_open=True`: once a `family` or `domain` is picked, also the 'excluded' jobs whose ONLY hard mismatch is their
        role family (matching's "role family X not in your targets"). `told`: only the jobs of that summary alert (mark_notified).
        """
        where, args = self._where(tiers, states, q, company, source, location, level, family, remote, since, domain, verdict,
                                  place, dream, hide_applied, hide_suppressed, role_open, told=told)
        order = ("score DESC, sort_date DESC, id DESC" if sort == "score" else "sort_date DESC, id DESC")
        sql = f"SELECT {_JOB_FIELDS} FROM jobs WHERE {where} ORDER BY {order} LIMIT ? OFFSET ?"
        args += [max(0, int(limit)), max(0, int(offset))]
        with self._lock:
            rows = self._conn.execute(sql, args).fetchall()
        return [self._row(r) for r in rows]

    def count_jobs(self, **filters: Any) -> int:
        where, args = self._where(**{k: v for k, v in filters.items() if k not in ("sort", "limit", "offset")})
        with self._lock:
            return self._conn.execute(f"SELECT COUNT(*) FROM jobs WHERE {where}", args).fetchone()[0]

    def new_dream_jobs(self, since: str, limit: int = 6, **filters: Any) -> List[Dict[str, Any]]:
        """The jobs at a dream company (list_jobs' `dream` rule) first seen at or after `since` (a naive local ISO time, the
        form first_seen is stored in) that pass list_jobs' other `filters`, newest first. Read only."""
        where, args = self._where(**dict({k: v for k, v in filters.items() if k not in ("sort", "limit", "offset")}, dream=True))
        sql = f"SELECT {_JOB_FIELDS} FROM jobs WHERE {where} AND first_seen >= ? ORDER BY first_seen DESC, id DESC LIMIT ?"
        with self._lock:
            rows = self._conn.execute(sql, args + [str(since)[:19], max(0, int(limit))]).fetchall()
        return [self._row(r) for r in rows]

    def facet_counts(self, **filters: Any) -> Dict[str, Dict[str, int]]:
        """{"family": {key: n}, "domain": {key: n}, "place": {facet: n}} for the dashboard's option lists, largest first. Each
        facet counts the jobs that match every other filter (its own selection is left out, so its other options stay
        choosable); "domain" also counts UNKNOWN_DOMAIN, the jobs with no domain found. With `role_open`, a Role or Domain option
        counts what picking it would list (list_jobs)."""
        base = {k: v for k, v in filters.items() if k not in ("sort", "limit", "offset")}
        if base.get("hide_suppressed") is True:
            base["hide_suppressed"] = tuple(self._hidden_companies()) or False
        out: Dict[str, Dict[str, int]] = {}
        for facet, col in (("family", "families"), ("domain", "domains"), ("place", "places")):
            where, args = self._where(**{k: v for k, v in base.items() if k != facet}, _role_pick=facet != "place")
            with self._lock:
                rows = self._conn.execute(f"SELECT {col}, COUNT(*) FROM jobs WHERE {where} GROUP BY {col}", args).fetchall()
            counts: Dict[str, int] = {}
            for value, n in rows:
                try:
                    keys = json.loads(value or "[]")
                except ValueError:
                    keys = []
                if facet == "domain" and not keys:
                    keys = [UNKNOWN_DOMAIN]
                for key in dict.fromkeys(str(k) for k in keys if isinstance(k, str) and k):
                    counts[key] = counts.get(key, 0) + int(n)
            out[facet] = dict(sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])))
        return out

    def set_job_state(self, job_id: int, state: str) -> None:
        if state not in JOB_STATES:
            raise ValueError(f"state must be one of {JOB_STATES}, got {state!r}")
        with self._tx() as db:
            db.execute("UPDATE jobs SET state=? WHERE id=?", (state, job_id))

    def job_state(self, job_id: int) -> str:
        """The user's state of one job ("" for an unknown id): a single indexed read, cheap enough to poll."""
        with self._lock:
            r = self._conn.execute("SELECT state FROM jobs WHERE id=?", (int(job_id),)).fetchone()
        return str(r["state"]) if r else ""

    def _reject_locked(self, db: sqlite3.Connection, job_id: int, reason: str) -> Optional[bool]:
        """Mark one job not interested inside an open transaction. None for an unknown job, else whether its state changed."""
        job = db.execute("SELECT state, dismiss_reason FROM jobs WHERE id=?", (job_id,)).fetchone()
        if job is None:
            return None
        changed = job["state"] != "dismissed"
        if changed:
            db.execute("UPDATE jobs SET state='dismissed', dismissed_from=?, dismiss_reason=? WHERE id=?",
                       (job["state"], reason, job_id))
            self._add_event_locked(db, job_id, "you", "not_interested",
                                   "marked not interested" + (": " + dict(NOT_INTERESTED_REASONS)[reason].lower() if reason else ""),
                                   {"reason": reason})
        elif reason and not job["dismiss_reason"]:
            db.execute("UPDATE jobs SET dismiss_reason=? WHERE id=?", (reason, job_id))
        last = db.execute("SELECT status FROM applications WHERE job_id=? ORDER BY id DESC LIMIT 1", (job_id,)).fetchone()
        if last is not None and last["status"] not in FINAL_APP_STATUSES:
            note = "marked not interested" + (": " + dict(NOT_INTERESTED_REASONS)[reason].lower() if reason else "")
            db.execute("INSERT INTO applications(job_id, status, note, screenshot, time) VALUES(?,?,?,?,?)",
                       (job_id, "NOT_INTERESTED", note, "", _now()))
            db.execute("UPDATE jobs SET app_status='NOT_INTERESTED', app_note=? WHERE id=?", (note, job_id))
        return changed

    def reject_job(self, job_id: int, reason: str = "") -> bool:
        """The user is not interested in this job: one transaction saves the state to come back to and the reason (one of
        models.NOT_INTERESTED_REASONS, else ""), sets the state to dismissed and, when the job has an application row that is not
        final (submitted, not confirmed, not interested), appends a NOT_INTERESTED row so it leaves every queue. True when the state
        changed (False for a job that was dismissed already, and for an unknown id)."""
        reason = reason if reason in dict(NOT_INTERESTED_REASONS) else ""
        with self._tx() as db:
            changed = self._reject_locked(db, int(job_id), reason)
        if changed is not None:
            self._export_quietly()
        return bool(changed)

    def restore_job(self, job_id: int) -> bool:
        """Undo reject_job: the job gets its previous state back and, when the latest row is the NOT_INTERESTED one, its previous
        application row again. A job dismissed the old way (no saved state) comes back as seen. False when it was not dismissed."""
        with self._tx() as db:
            job = db.execute("SELECT state, dismissed_from FROM jobs WHERE id=?", (int(job_id),)).fetchone()
            if job is None or job["state"] != "dismissed":
                return False
            back = job["dismissed_from"] if job["dismissed_from"] in JOB_STATES and job["dismissed_from"] != "dismissed" else "seen"
            db.execute("UPDATE jobs SET state=?, dismissed_from='', dismiss_reason='' WHERE id=?", (back, int(job_id)))
            self._add_event_locked(db, int(job_id), "you", "restored", f"restored to {back}", {"state": back})
            last = db.execute("SELECT status FROM applications WHERE job_id=? ORDER BY id DESC LIMIT 1", (int(job_id),)).fetchone()
            if last is not None and last["status"] == "NOT_INTERESTED":
                prev = db.execute("SELECT status, note, screenshot FROM applications WHERE job_id=? AND status != 'NOT_INTERESTED' "
                                  "ORDER BY id DESC LIMIT 1", (int(job_id),)).fetchone()
                if prev is not None:
                    db.execute("INSERT INTO applications(job_id, status, note, screenshot, time) VALUES(?,?,?,?,?)",
                               (int(job_id), prev["status"], prev["note"], prev["screenshot"], _now()))
                    db.execute("UPDATE jobs SET app_status=?, app_note=? WHERE id=?", (prev["status"], prev["note"], int(job_id)))
                else:
                    db.execute("UPDATE jobs SET app_status='', app_note='' WHERE id=?", (int(job_id),))
        self._export_quietly()
        return True

    def suppressed_companies(self) -> List[str]:
        """Normalised names of the companies jobwatch never applies to by itself (setting `suppressed_companies`)."""
        v = self.get_setting(SUPPRESSED_KEY, [])
        return [str(n) for n in v if str(n)] if isinstance(v, list) else []

    def suppress_company(self, name: str) -> bool:
        """Add a company to the suppressed list. True when it was not on it yet."""
        norm = norm_company(name)
        with self._tx() as db:
            return self._suppress_locked(db, norm)

    def unsuppress_company(self, name: str) -> bool:
        """Remove a company from the suppressed list (any spelling of its name). True when it was on it."""
        norm = norm_company(name)
        with self._tx() as db:
            have = self._suppressed_locked(db)
            if norm not in have:
                return False
            db.execute("INSERT INTO settings(key, value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                       (SUPPRESSED_KEY, json.dumps([n for n in have if n != norm])))
            return True

    @staticmethod
    def _suppressed_locked(db: sqlite3.Connection) -> List[str]:
        r = db.execute("SELECT value FROM settings WHERE key=?", (SUPPRESSED_KEY,)).fetchone()
        try:
            v = json.loads(r["value"]) if r else []
        except ValueError:
            v = []
        return [str(n) for n in v if str(n)] if isinstance(v, list) else []

    def _suppress_locked(self, db: sqlite3.Connection, norm: str) -> bool:
        have = self._suppressed_locked(db)
        if not norm or norm in have:
            return False
        db.execute("INSERT INTO settings(key, value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                   (SUPPRESSED_KEY, json.dumps(have + [norm])))
        return True

    def reject_company(self, job_id: int, reason: str = "") -> Dict[str, Any]:
        """Not interested in this job's whole company, in one transaction: the job is rejected (reject_job), the company joins the
        suppressed list and every OTHER job of that company whose latest row is QUEUED or NEEDS_HUMAN is rejected too.
        -> {"changed": the job's state changed, "added": the company was not suppressed before, "company": the stored name,
        "others": ids of the other jobs rejected}."""
        reason = reason if reason in dict(NOT_INTERESTED_REASONS) else ""
        out: Dict[str, Any] = {"changed": False, "added": False, "company": "", "others": []}
        with self._tx() as db:
            row = db.execute("SELECT company FROM jobs WHERE id=?", (int(job_id),)).fetchone()
            if row is None:
                return out
            out["company"] = row["company"]
            out["changed"] = bool(self._reject_locked(db, int(job_id), reason))
            norm = norm_company(row["company"])
            out["added"] = self._suppress_locked(db, norm)
            if norm:
                waiting = db.execute("SELECT j.id, j.company FROM applications a JOIN jobs j ON j.id = a.job_id "
                                     "WHERE a.status IN ('QUEUED','NEEDS_HUMAN') AND j.state != 'dismissed' AND j.id != ? "
                                     "AND a.id = (SELECT MAX(id) FROM applications WHERE job_id = a.job_id)",
                                     (int(job_id),)).fetchall()
                for w in waiting:
                    if norm_company(w["company"]) == norm and self._reject_locked(db, int(w["id"]), "company"):
                        out["others"].append(int(w["id"]))
        self._export_quietly()
        return out

    def _export_quietly(self) -> None:
        """The tracker CSV is out of date: written now when nothing was written in the last TRACKER_DELAY_S, else once by a timer
        thread when that time is up, so a burst of status writes costs one export per TRACKER_DELAY_S (flush_tracker: now)."""
        with self._csv_state:
            st = self._csv_due
            if st["closed"]:
                return
            st["dirty"] = True
            if st["timer"] is not None:
                return
            wait = st["last"] + TRACKER_DELAY_S - time.monotonic()
            if wait > 0:
                t = threading.Timer(wait, self._tracker_timer)
                t.daemon = True
                try:
                    t.start()
                    st["timer"] = t
                except RuntimeError:
                    pass                # no thread to spare: the next change or flush_tracker writes it
                return
        self.flush_tracker()

    def _tracker_timer(self) -> None:
        with self._csv_state:
            self._csv_due["timer"] = None
        self.flush_tracker()

    def flush_tracker(self) -> bool:
        """Write the tracker CSV now when a change is not in it yet (call at shutdown). True when written. Never raises: a file
        locked by a spreadsheet stays pending for the next change or flush; a home folder that is gone is left alone."""
        with self._csv_state:
            st = self._csv_due
            if st["timer"] is not None:
                st["timer"].cancel()
                st["timer"] = None
            if not st["dirty"] or st["closed"]:
                return False
            st["dirty"], st["last"] = False, time.monotonic()
        out = self.path.parent / paths.TRACKER_CSV_NAME
        try:
            if out.parent.is_dir():
                self.export_tracker_csv(out, make_dir=False)
                return True
        except (OSError, sqlite3.Error):
            with self._csv_state:
                st["dirty"] = True
        return False

    def update_description(self, job_id: int, text: str, fit: Optional[Fit] = None) -> None:
        """Store a fetched description. When `fit` is given it replaces the stored fit (an explicit re-score)."""
        with self._tx() as db:
            db.execute("UPDATE jobs SET description=? WHERE id=?", (text, job_id))
            if fit is not None:
                db.execute(_FIT_UPDATE, self._fit_params(fit) + (job_id,))
            else:
                db.execute("UPDATE jobs SET needs_description=0 WHERE id=?", (job_id,))

    def set_job_details(self, job_id: int, *, title: str = "", company: str = "", location: str = "", apply_url: str = "") -> None:
        """Replace the title, company, location or apply address of a job added from a pasted link with what its own page says
        (blank keeps)."""
        sets = {k: str(v)[:300] for k, v in (("title", title), ("company", company), ("location", location)) if str(v or "").strip()}
        if str(apply_url or "").strip():
            sets["apply_url"] = str(apply_url).strip()[:2000]
        if not sets:
            return
        with self._tx() as db:
            db.execute("UPDATE jobs SET " + ", ".join(f"{k}=?" for k in sets) + " WHERE id=?", list(sets.values()) + [int(job_id)])

    def rescore_all(self, score_fn, chunk: int = 500) -> int:
        """Re-score every stored job with `score_fn(Job) -> Fit` (e.g. after the profile changed or a new matching.SCORE_VERSION)
        and refresh its location facets. Keeps state, applications and first_seen; the Job gets the stored posting time and a
        `first_seen` attribute (freshness of an undated job). Fits are computed outside the lock and written in chunks, so the UI
        stays responsive meanwhile. Every fit is written, whatever tier was stored. Returns the number of rows updated."""
        with self._lock:
            ids = [r[0] for r in self._conn.execute("SELECT id FROM jobs ORDER BY id").fetchall()]
        n, step = 0, max(1, int(chunk))
        for i in range(0, len(ids), step):
            part = ids[i:i + step]
            with self._lock:
                rows = self._conn.execute("SELECT id, source, company, token, job_id, title, location, url, apply_url, posted, "
                                          "posted_ts, first_seen, description, remote, salary FROM jobs WHERE id IN (%s)"
                                          % ",".join("?" * len(part)), part).fetchall()
            params = []
            for r in rows:
                j = Job(source=r["source"], company=r["company"], token=r["token"], id=r["job_id"], title=r["title"],
                        location=r["location"], url=r["url"], apply_url=r["apply_url"], posted=r["posted_ts"] or r["posted"],
                        description=r["description"], remote=bool(r["remote"]), salary=r["salary"])
                j.first_seen = r["first_seen"]
                params.append(self._fit_params(score_fn(j)) + (_places_json(r["location"], r["remote"]), r["id"]))
            with self._tx() as db:
                db.executemany(_FIT_PLACES_UPDATE, params)
            n += len(params)
        return n

    def set_fit(self, job_id: int, fit: Fit, places: Optional[List[str]] = None) -> None:
        """Write one job's fit whatever tier was stored (a rescore), and its location facets (`places`; None = from the stored
        location)."""
        with self._tx() as db:
            if places is None:
                r = db.execute("SELECT location, remote FROM jobs WHERE id=?", (int(job_id),)).fetchone()
                if r is None:
                    return
                text = _places_json(r["location"], r["remote"])
            else:
                text = json.dumps([str(p) for p in places])
            db.execute(_FIT_PLACES_UPDATE, self._fit_params(fit) + (text, int(job_id)))

    # ------------------------------------------------------------------------------------------------ score alerts
    def notify_candidates(self, min_score: int, ids=None) -> List[int]:
        """Ids of the jobs whose one score alert is not given yet (notified_at '') that score at least `min_score`: not
        excluded, not applied to or dismissed, no application row, not at a company on the suppressed list. Only `ids` when
        given. Best score first."""
        base = ("SELECT id, company, score FROM jobs WHERE notified_at = '' AND score >= ? AND tier != 'excluded' "
                "AND state NOT IN ('dismissed','applied_manually') AND app_status = ''")
        wanted = None if ids is None else [int(i) for i in dict.fromkeys(ids)]
        parts = [None] if wanted is None else [wanted[at:at + 500] for at in range(0, len(wanted), 500)]
        rows = []
        with self._lock:
            skip = set(self._suppressed_locked(self._conn))
            for part in parts:
                sql, args = (base, [int(min_score)]) if part is None else (
                    base + " AND id IN (%s)" % ",".join("?" * len(part)), [int(min_score)] + part)
                rows += self._conn.execute(sql, args).fetchall()
        keep = [r for r in rows if norm_company(r["company"]) not in skip]
        return [int(r["id"]) for r in sorted(keep, key=lambda r: (-int(r["score"]), int(r["id"])))]

    def mark_notified(self, ids, told: str = "") -> List[int]:
        """Record that these jobs' score alert was given. -> the ids that were not marked before (each job is told once, also
        when two threads try at the same time). `told`: the key of the summary alert that tells about them (list_jobs(told=))."""
        now, out = _now(), []
        with self._tx() as db:
            for i in dict.fromkeys(int(x) for x in ids or ()):
                if db.execute("UPDATE jobs SET notified_at=?, told=? WHERE id=? AND notified_at=''",
                              (now, told or "", i)).rowcount:
                    out.append(i)
        return out

    def set_told(self, ids, told: str) -> None:
        """These jobs, already told about one by one, are in the summary alert `told` too."""
        with self._tx() as db:
            db.executemany("UPDATE jobs SET told=? WHERE id=?", [(told, int(i)) for i in dict.fromkeys(ids or ())])

    # ------------------------------------------------------------------------------------------------ domains support
    def company_names(self) -> List[str]:
        """Distinct non-empty company names of stored jobs."""
        with self._lock:
            rows = self._conn.execute("SELECT DISTINCT company FROM jobs WHERE company != ''").fetchall()
        return sorted({r[0] for r in rows}, key=str.lower)

    def company_job_sample(self, company: str, limit: int = 200, max_chars: int = 0) -> List[Dict[str, Any]]:
        """Newest jobs of one company: [{company, title, description, location}]. `max_chars` > 0 truncates descriptions."""
        desc = "substr(description, 1, %d)" % int(max_chars) if max_chars and int(max_chars) > 0 else "description"
        with self._lock:
            rows = self._conn.execute(f"SELECT company, title, {desc} AS description, location FROM jobs "
                                      "WHERE company = ? COLLATE NOCASE ORDER BY id DESC LIMIT ?",
                                      (company, max(0, int(limit)))).fetchall()
        return [dict(r) for r in rows]

    def engaged_domains(self, limit: int = 300) -> List[List[str]]:
        """Stored domains of jobs the user engaged with (saved / applied manually / has an application row), newest first."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT domains FROM jobs WHERE state IN ('saved','applied_manually') OR "
                "EXISTS (SELECT 1 FROM applications a WHERE a.job_id = jobs.id AND a.status IN ('FILLED','SUBMITTED')) "
                "ORDER BY id DESC LIMIT ?", (max(0, int(limit)),)).fetchall()
        out = []
        for r in rows:
            try:
                v = json.loads(r[0] or "[]")
            except ValueError:
                v = []
            out.append([str(x) for x in v] if isinstance(v, list) else [])
        return out

    @staticmethod
    def _scope_where(srcs: Optional[List[str]], tiers, min_score: int, exclude_words, posted_since: Optional[str] = None) -> tuple:
        """(SQL condition, args): a job auto mode may apply to by its fit: one of `tiers` (never 'excluded'), from `srcs` (None:
        any source), scoring at least `min_score`, not an 'other' job still waiting for its description check, and no exclude
        word in the title (SQLite matches ASCII case-insensitively; engine.excluded_word is the exact check), and no 'other' job
        that breaks one of the user's own location, level or role filters (matching.has_hard_mismatch: its first stored reason
        is a hard one; every scope leaves those alone). `posted_since` (UTC text of jobs.sort_date, engine.posted_since): nothing
        sorted before it (a sort_date that is not UTC text counts as recent; engine.too_old is the Python test). (None, []) when
        nothing can match."""
        tiers = [t for t in dict.fromkeys(tiers or ()) if t in TIERS and t != "excluded"]
        if not tiers or (srcs is not None and not srcs):
            return None, []
        parts, args = ["tier IN (%s)" % ",".join("?" * len(tiers))], list(tiers)
        if srcs is not None:
            parts.append("source IN (%s)" % ",".join("?" * len(srcs)))
            args += list(srcs)
        parts += ["score >= ?", "NOT (tier = 'other' AND needs_description = 1 AND description IS NULL)"]
        args.append(int(min_score or 0))
        if "other" in tiers:
            parts.append("NOT (tier = 'other' AND %s)" % _HARD_SQL)
            args += HARD_FIRST_REASON_LIKES
        for w in dict.fromkeys(str(w).strip() for w in (exclude_words or ()) if str(w).strip()):
            parts.append("title NOT LIKE ? ESCAPE '\\'")
            args.append(_like(w))
        if posted_since:
            parts.append("(sort_date >= ? OR sort_date NOT GLOB ?)")
            args += [str(posted_since), _UTC_TEXT_GLOB]
        return " AND ".join(parts), args

    def apply_candidates(self, sources: List[str], limit: Optional[int] = None, *, retry_before: Optional[str] = None,
                         max_attempts: int = 3, min_score: int = 0, tiers=("strong",), exclude_words=(),
                         posted_since: Optional[str] = None) -> List[Dict[str, Any]]:
        """Jobs of `tiers` (default strong only; 'excluded' is never one) from `sources` (applyable boards) scoring at least
        `min_score`, without one of `exclude_words` in the title and not an 'other' job still waiting for its description check,
        not posted before `posted_since` (see _scope_where), that the user has not dismissed or applied to and that have no
        application row yet: best fit score first, then newest posting (posting time, else first_seen).

        With `retry_before` (ISO local time) also jobs whose latest row is ERROR or NO_BROWSER written at or before that time
        and that were queued (QUEUED rows) fewer than `max_attempts` times. NEEDS_HUMAN and SKIPPED are never retried.
        A job a closed or restarted jobwatch only had waiting (latest row ERROR with STALE_QUEUED_NOTE) is back at once, and
        that wait is not an attempt."""
        scope, args = self._scope_where([s for s in (sources or []) if s], tiers, min_score, exclude_words, posted_since)
        if scope is None:
            return []
        fresh = "NOT EXISTS (SELECT 1 FROM applications a WHERE a.job_id = jobs.id)"
        if retry_before is not None:
            fresh = (f"({fresh} OR (EXISTS (SELECT 1 FROM applications a WHERE a.id = (SELECT MAX(id) FROM applications "
                     "WHERE job_id = jobs.id) AND a.status IN ('ERROR','NO_BROWSER') AND (a.time <= ? OR a.note = ?)) "
                     "AND (SELECT COUNT(*) FROM applications q WHERE q.job_id = jobs.id AND q.status = 'QUEUED') - "
                     "(SELECT COUNT(*) FROM applications r WHERE r.job_id = jobs.id AND r.status = 'ERROR' AND r.note = ?) < ?))")
            args += [str(retry_before), STALE_QUEUED_NOTE, STALE_QUEUED_NOTE, max(0, int(max_attempts))]
        sql = (f"SELECT {_JOB_FIELDS} FROM jobs WHERE {scope} AND state NOT IN ('dismissed','applied_manually') AND {fresh} "
               "ORDER BY score DESC, sort_date DESC, id DESC")
        if limit is not None:
            sql += " LIMIT ?"
            args.append(max(0, int(limit)))
        with self._lock:
            rows = self._conn.execute(sql, args).fetchall()
        return [self._row(r) for r in rows]

    def count_apply_candidates(self, sources: List[str], *, min_score: int = 0, tiers=("strong",), exclude_words=(),
                               posted_since: Optional[str] = None) -> int:
        """How many jobs apply_candidates (without retries) would return, without loading them."""
        scope, args = self._scope_where([s for s in (sources or []) if s], tiers, min_score, exclude_words, posted_since)
        if scope is None:
            return 0
        sql = (f"SELECT COUNT(*) FROM jobs WHERE {scope} AND state NOT IN ('dismissed','applied_manually') "
               "AND NOT EXISTS (SELECT 1 FROM applications a WHERE a.job_id = jobs.id)")
        with self._lock:
            return int(self._conn.execute(sql, args).fetchone()[0])

    def _open_where(self, sources: List[str], tiers, min_score: int, exclude_words, posted_since: Optional[str]) -> tuple:
        """(in scope, its args, fillable, its args) of coverage_counts: SQL conditions ("0" when nothing can match)."""
        in_scope, sargs = self._scope_where(None, tiers, min_score, exclude_words, posted_since)
        srcs = [s for s in (sources or []) if s]
        fillable = "apply_verdict != 'alert' AND source IN (%s)" % ",".join("?" * len(srcs)) if srcs else "0"
        return in_scope or "0", sargs, fillable, srcs

    def coverage_counts(self, sources: List[str], *, tiers, min_score: int = 0, exclude_words=(), own_notes=(),
                        posted_since: Optional[str] = None) -> List[tuple]:
        """Every stored software job the user has not dismissed or applied to by hand (tier not 'excluded', state not dismissed
        or applied_manually), in exactly one group by the first that fits: "auto_submitted" (latest row SUBMITTED with a note
        starting with one of `own_notes`), "by_you" (other SUBMITTED), "unconfirmed", "queued", "needs_you" (NEEDS_HUMAN),
        "filled", "errors" (ERROR, NO_BROWSER), "skipped" (SKIPPED and any other status), then, for jobs with no application
        status: "undecided" ('other' and waiting for its description check), "filters" ('other' and breaking the
        user's own location, level or role filters, see _scope_where: never applied to in any scope), "outside" (not in the scope
        of `tiers`, `min_score`, `exclude_words` and `posted_since`, see _scope_where), "unfillable" (apply verdict alert, or not from `sources`) and "open".
        -> [(group, detail, count)]: detail is the lower-cased company for "open", the address part after the scheme (up to the
        first "/") for "unfillable", else None. One query over the jobs table (jobs.app_status mirrors the latest application
        row)."""
        in_scope, sargs, fillable, srcs = self._open_where(sources, tiers, min_score, exclude_words, posted_since)
        own = [str(n) for n in (own_notes or ()) if str(n)]
        own_sql = " OR ".join("app_note LIKE ? ESCAPE '\\'" for _ in own) or "0"
        group = ("CASE WHEN app_status = 'SUBMITTED' AND (%s) THEN 'auto_submitted' WHEN app_status = 'SUBMITTED' THEN 'by_you' "
                 "WHEN app_status = 'UNCONFIRMED' THEN 'unconfirmed' WHEN app_status = 'QUEUED' THEN 'queued' "
                 "WHEN app_status = 'NEEDS_HUMAN' THEN 'needs_you' WHEN app_status = 'FILLED' THEN 'filled' "
                 "WHEN app_status IN ('ERROR','NO_BROWSER') THEN 'errors' WHEN app_status != '' THEN 'skipped' "
                 "WHEN tier = 'other' AND needs_description = 1 AND description IS NULL THEN 'undecided' "
                 "WHEN tier = 'other' AND %s THEN 'filters' "
                 "WHEN NOT (%s) THEN 'outside' WHEN NOT (%s) THEN 'unfillable' ELSE 'open' END"
                 % (own_sql, _HARD_SQL, in_scope, fillable))
        args: List[Any] = [_like(n)[1:] for n in own] + list(HARD_FIRST_REASON_LIKES) + sargs + srcs
        sql = ("SELECT k, CASE k WHEN 'open' THEN lower(company) WHEN 'unfillable' THEN (CASE WHEN instr(rest, '/') > 0 THEN "
               "substr(rest, 1, instr(rest, '/') - 1) ELSE rest END) END AS detail, COUNT(*) AS n FROM ("
               f"SELECT {group} AS k, company, CASE WHEN instr(u, '://') > 0 THEN substr(u, instr(u, '://') + 3) ELSE u END "
               "AS rest FROM (SELECT *, CASE WHEN apply_url != '' THEN apply_url ELSE url END AS u FROM jobs "
               "WHERE tier != 'excluded' AND state NOT IN ('dismissed','applied_manually'))) GROUP BY k, detail")
        with self._lock:
            rows = self._conn.execute(sql, args).fetchall()
        return [(r["k"], r["detail"], int(r["n"])) for r in rows]

    def coverage_open_jobs(self, sources: List[str], companies, *, tiers, min_score: int = 0, exclude_words=(),
                           posted_since: Optional[str] = None) -> List[Dict[str, Any]]:
        """{id, company, title, location} of the "open" jobs of coverage_counts whose lower-cased company is in `companies` (NOCASE
        folds ASCII like lower() and uses ix_jobs_company)."""
        names = sorted({str(c) for c in (companies or ())})
        in_scope, sargs, fillable, srcs = self._open_where(sources, tiers, min_score, exclude_words, posted_since)
        out: List[Dict[str, Any]] = []
        for i in range(0, len(names), 500):
            part = names[i:i + 500]
            sql = ("SELECT id, company, title, location FROM jobs INDEXED BY ix_jobs_company WHERE tier != 'excluded' "
                   "AND state NOT IN ('dismissed','applied_manually') AND app_status = '' "
                   f"AND NOT (tier = 'other' AND needs_description = 1 AND description IS NULL) AND ({in_scope}) AND ({fillable}) AND company COLLATE NOCASE IN (%s) "
                   "ORDER BY score DESC, sort_date DESC, id DESC" % ",".join("?" * len(part)))
            with self._lock:
                out += [dict(r) for r in self._conn.execute(sql, sargs + srcs + part).fetchall()]
        return out

    # ------------------------------------------------------------------------------------------------ apply verdicts
    def set_verdict(self, job_id: int, verdict: str, reason: str = "") -> None:
        """Store the apply preflight verdict ("auto" | "assist" | "alert") and its reason for one job."""
        if verdict not in VERDICTS:
            raise ValueError(f"verdict must be one of {VERDICTS}, got {verdict!r}")
        with self._tx() as db:
            db.execute("UPDATE jobs SET apply_verdict=?, apply_reason=? WHERE id=?", (verdict, (reason or "")[:1000], job_id))

    def set_verdicts_by_key(self, items: Dict[str, tuple]) -> None:
        """{job key: (verdict, reason)} -> stored verdicts (unknown verdicts are ignored)."""
        params = [(v, (r or "")[:1000], k) for k, (v, r) in (items or {}).items() if v in VERDICTS]
        if params:
            with self._tx() as db:
                db.executemany("UPDATE jobs SET apply_verdict=?, apply_reason=? WHERE key=?", params)

    def identity_index(self, days: int = 120) -> Dict[Any, Any]:
        cutoff = (datetime.now() - timedelta(days=max(0, int(days)))).isoformat(timespec="seconds")
        with self._lock:
            rows = self._conn.execute("SELECT id, key, source, company, title, location, url, apply_url, remote, posted, posted_conf "
                                      "FROM jobs WHERE last_seen >= ? ORDER BY id", (cutoff,)).fetchall()
        return _dedupe.index_rows(dict(r) for r in rows)

    def upgrade_job(self, job_id: int, *, url: Optional[str] = None, apply_url: Optional[str] = None,
                    posted: Optional[str] = None, posted_ts: Optional[str] = None, posted_conf: Optional[str] = None,
                    description: Optional[str] = None, source_rank: Optional[int] = None) -> bool:
        """Guarded so a stored row only gains information: the key stays, known values are never blanked or downgraded."""
        with self._tx() as db:
            row = db.execute("SELECT source, url, apply_url, posted_conf, description, first_seen FROM jobs WHERE id=?",
                             (job_id,)).fetchone()
            if row is None:
                return False
            sets: Dict[str, Any] = {}
            better = source_rank is not None and int(source_rank) > _dedupe.job_rank(dict(row))
            if url and (better or not row["url"]):
                sets["url"] = url
            if apply_url and (better or not row["apply_url"]):
                sets["apply_url"] = apply_url
            if posted:
                ts, conf, sort = _posted_cols(posted, row["first_seen"], posted_conf or "")
                if posted_ts and conf != posting_time.UNKNOWN:
                    ts, sort = posted_ts, _sort_date(posted_ts, conf, row["first_seen"])
                rank = _dedupe.CONF_RANK
                if ts and rank.get(conf, 0) > rank.get(row["posted_conf"] or "", 0):
                    sets.update(posted=posted, posted_ts=ts, posted_conf=conf, sort_date=sort)
            if description and len(description) > len(row["description"] or ""):
                sets["description"] = description
            sets = {k: v for k, v in sets.items() if k not in ("url", "apply_url") or v != row[k]}
            if not sets:
                return False
            db.execute("UPDATE jobs SET " + ", ".join(f"{k}=?" for k in sets) + " WHERE id=?", list(sets.values()) + [job_id])
            return True

    def unusual_pending(self, limit: Optional[int] = None, *, skip_sources=(), skip_keys=()) -> List[Dict[str, Any]]:
        """The rows waiting for a description check (not dismissed, no description yet: an 'other' job flagged needs_description,
        whether its title is unusual or it has two soft gaps; engine.undecided), newest first, at most `limit` of them. Rows from
        `skip_sources` are left out by the query, rows whose key is in `skip_keys` while reading."""
        sql = f"SELECT {_JOB_FIELDS} FROM jobs WHERE {_WAITING_WHERE}"
        args: List[Any] = [s for s in (skip_sources or ()) if s]
        if args:
            sql += " AND source NOT IN (%s)" % ",".join("?" * len(args))
        sql += " ORDER BY sort_date DESC, id DESC"
        skip, out = set(skip_keys or ()), []
        if limit is not None and int(limit) <= 0:
            return out
        with self._lock:
            cur = self._conn.execute(sql, args)
            for r in cur:
                if r["key"] in skip:
                    continue
                out.append(self._row(r))
                if limit is not None and len(out) >= int(limit):
                    break
            cur.close()
        return out

    def count_unusual_pending(self) -> int:
        """How many rows unusual_pending would return without limit and skips."""
        with self._lock:
            return self._conn.execute(f"SELECT COUNT(*) FROM jobs WHERE {_WAITING_WHERE}").fetchone()[0]

    def fits_without_description(self, sources, limit: Optional[int] = None, *, skip_keys=()) -> List[Dict[str, Any]]:
        """Strong and stretch rows of `sources` with no description yet, not dismissed or applied to by hand and with no
        application (or one released unstarted, STALE_QUEUED_NOTE: Auto sends a job back to wait for its description), newest
        first, at most `limit` of them; rows whose key is in `skip_keys` are left out while reading."""
        names = [s for s in (sources or ()) if s]
        if not names or (limit is not None and int(limit) <= 0):
            return []
        sql = (f"SELECT {_JOB_FIELDS} FROM jobs WHERE tier IN ('strong','stretch') AND description IS NULL "
               "AND state NOT IN ('dismissed','applied_manually') "
               "AND (app_status = '' OR (app_status = 'ERROR' AND app_note = ?)) "
               "AND source IN (%s) ORDER BY sort_date DESC, id DESC" % ",".join("?" * len(names)))
        skip, out = set(skip_keys or ()), []
        with self._lock:
            cur = self._conn.execute(sql, [STALE_QUEUED_NOTE] + names)
            for r in cur:
                if r["key"] in skip:
                    continue
                out.append(self._row(r))
                if limit is not None and len(out) >= int(limit):
                    break
            cur.close()
        return out

    def unread_best(self, sources, limit: Optional[int] = None, *, skip_keys=()) -> List[Dict[str, Any]]:
        """The market sweep's description budget: rows of `sources` with no description yet, not excluded, not a hard mismatch of
        the profile's filters, not waiting for the unusual-title check (unusual_pending has its own budget), not dismissed or
        applied to, best ranked first (score, then newest), at most `limit`; rows whose key is in `skip_keys` are left out."""
        names = [s for s in (sources or ()) if s]
        if not names or (limit is not None and int(limit) <= 0):
            return []
        sql = (f"SELECT {_JOB_FIELDS} FROM jobs WHERE description IS NULL AND tier IN ('strong','stretch','other') "
               f"AND NOT (tier = 'other' AND ({_HARD_SQL} OR needs_description = 1)) "
               "AND state NOT IN ('dismissed','applied_manually') "
               "AND source IN (%s) ORDER BY score DESC, sort_date DESC, id DESC" % ",".join("?" * len(names)))
        skip, out = set(skip_keys or ()), []
        with self._lock:
            cur = self._conn.execute(sql, list(HARD_FIRST_REASON_LIKES) + names)
            for r in cur:
                if r["key"] in skip:
                    continue
                out.append(self._row(r))
                if limit is not None and len(out) >= int(limit):
                    break
            cur.close()
        return out

    def job_id_for_key(self, key: str) -> Optional[int]:
        with self._lock:
            r = self._conn.execute("SELECT id FROM jobs WHERE key=?", (key,)).fetchone()
        return r["id"] if r else None

    def recent_application_companies(self, since: str) -> Set[str]:
        """Lower-cased company names with an active application (queued, needs you, filled, submitted, unconfirmed: the
        job's latest application row) whose latest row is at or after the ISO time `since`."""
        sql = ("SELECT DISTINCT lower(j.company) FROM applications a JOIN jobs j ON j.id = a.job_id "
               "WHERE a.id = (SELECT MAX(id) FROM applications WHERE job_id = a.job_id) AND a.time >= ? "
               "AND a.status IN (%s)" % ",".join("?" * len(_ACTIVE_APP_STATUSES)))
        with self._lock:
            rows = self._conn.execute(sql, [since] + list(_ACTIVE_APP_STATUSES)).fetchall()
        return {r[0] for r in rows if r[0]}

    def applied_job_identities(self) -> List[Dict[str, Any]]:
        """(id, company, title, location) of jobs that already have an application row, that the user applied to by hand or that
        the user is not interested in: used to recognise the same opening posted on another board."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, company, title, location FROM jobs WHERE state IN ('applied_manually', 'dismissed') OR "
                "EXISTS (SELECT 1 FROM applications a WHERE a.job_id = jobs.id)").fetchall()
        return [dict(r) for r in rows]

    def latest_applications(self) -> List[Dict[str, Any]]:
        """The latest application row of every job joined with the job's own state and fit: {job_id, id (the job id), app_id,
        status, note, time, state, company, title, location, url, apply_url, tier, score, needs_description, no_description (1: no
        description stored), hard_mismatch (1: an 'other' job whose first reason is a hard one, see _scope_where), source, posted,
        posted_ts, posted_conf, first_seen, apply_verdict, apply_reason, outcome, outcome_at}. The one query every queue count and
        list is built from (jobwatch.queuesets). Read once per ReadScope (memo)."""
        return self.memo("latest_applications", self._read_latest_applications, lambda rows: [dict(r) for r in rows])

    def _read_latest_applications(self) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT a.id AS app_id, a.job_id, j.id, a.status, a.note, a.time, j.state, j.company, j.title, j.tier, j.score, "
                "j.needs_description, j.description IS NULL AS no_description, (j.tier = 'other' AND %s) AS hard_mismatch, "
                "j.source, j.location, j.url, j.apply_url, j.posted, j.posted_ts, j.posted_conf, j.first_seen, j.apply_verdict, "
                "j.apply_reason, j.outcome, j.outcome_at "
                "FROM applications a JOIN jobs j ON j.id = a.job_id "
                "WHERE a.id = (SELECT MAX(id) FROM applications WHERE job_id = a.job_id)" % _HARD_SQL,
                list(HARD_FIRST_REASON_LIKES)).fetchall()
        return [dict(r) for r in rows]

    def reset_stale_queued(self, live_ids, older_than_s: float = 0.0, note: str = STALE_QUEUED_NOTE) -> List[int]:
        """Jobs whose latest application row is QUEUED, was written at least `older_than_s` seconds ago and whose id is not in
        `live_ids` (waiting or running in an apply queue of this process) get an ERROR row: nothing is working on them any more,
        and ERROR is what the bounded retry picks up. A job that never started gets `note` (it comes back at once and the wait
        is no attempt); one whose log shows it started gets INTERRUPTED_NOTE and counts as an attempt after the usual backoff.
        Returns the job ids."""
        live = {int(i) for i in (live_ids or ())}
        cutoff = (datetime.now() - timedelta(seconds=max(0.0, float(older_than_s)))).isoformat(timespec="seconds")
        released: List[int] = []
        with self._tx() as db:
            rows = db.execute("SELECT a.job_id, a.time AS queued_at FROM applications a WHERE a.status = 'QUEUED' AND a.time <= ? "
                              "AND a.id = (SELECT MAX(id) FROM applications WHERE job_id = a.job_id)", (cutoff,)).fetchall()
            for r in rows:
                jid = int(r["job_id"])
                if jid in live:
                    continue
                ran = db.execute("SELECT 1 FROM application_events WHERE job_id = ? AND kind = 'started' AND time >= ? LIMIT 1",
                                 (jid, r["queued_at"])).fetchone() is not None
                why = INTERRUPTED_NOTE if ran else note
                db.execute("INSERT INTO applications(job_id, status, note, screenshot, time) VALUES(?,?,?,?,?)",
                           (jid, "ERROR", why, "", _now()))
                db.execute("UPDATE jobs SET app_status='ERROR', app_note=? WHERE id=?", (why, jid))
                self._add_event_locked(db, jid, "server", "failed" if ran else "released", why, {"status": "ERROR"})
                released.append(jid)
        if released:
            self._export_quietly()
        return released

    def alert_jobs(self, limit: int = 50) -> List[Dict[str, Any]]:
        """Strong jobs on sites jobwatch cannot fill (apply verdict "alert") that the user can still act on: state new, seen or
        saved and no application row. Best fit first. Nothing is ever written for these; dismissing or marking one applied
        removes it from the list."""
        with self._lock:
            rows = self._conn.execute(
                f"SELECT {_JOB_FIELDS} FROM jobs WHERE tier = 'strong' AND apply_verdict = 'alert' "
                "AND state IN ('new','seen','saved') AND NOT EXISTS (SELECT 1 FROM applications a WHERE a.job_id = jobs.id) "
                "ORDER BY score DESC, sort_date DESC, id DESC LIMIT ?", (max(0, int(limit)),)).fetchall()
        return [self._row(r) for r in rows]

    def latest_status_counts(self) -> Dict[str, int]:
        """{status: number of jobs whose latest application row has that status}."""
        with self._lock:
            rows = self._conn.execute("SELECT a.status, COUNT(*) n FROM applications a WHERE a.id = "
                                      "(SELECT MAX(id) FROM applications WHERE job_id = a.job_id) GROUP BY a.status").fetchall()
        return {r["status"]: r["n"] for r in rows}

    def count_alert_only(self) -> int:
        """Strong/stretch jobs whose apply verdict is "alert" (the user must apply on the site) and that have no application row."""
        with self._lock:
            return self._conn.execute(
                "SELECT COUNT(*) FROM jobs WHERE tier IN ('strong','stretch') AND apply_verdict = 'alert' "
                "AND NOT EXISTS (SELECT 1 FROM applications a WHERE a.job_id = jobs.id)").fetchone()[0]

    # ------------------------------------------------------------------------------------------------ applications
    def set_application(self, job_id: int, status: str, note: str = "", screenshot: str = "", via: str = "server") -> None:
        """Append a history row for the job's application, record it in the application log (`via`: server, extension or you)
        and mark the tracker CSV (next to the database file) for its next refresh (_export_quietly)."""
        if status not in APP_STATUSES:
            raise ValueError(f"status must be one of {APP_STATUSES}, got {status!r}")
        with self._tx() as db:
            job = db.execute("SELECT state FROM jobs WHERE id=?", (job_id,)).fetchone()
            if job is None:
                raise ValueError(f"unknown job id {job_id}")
            if job["state"] == "dismissed" and status not in FINAL_APP_STATUSES:
                return          # not interested: a worker that was still on the job cannot bring it back into a queue
            db.execute("INSERT INTO applications(job_id, status, note, screenshot, time) VALUES(?,?,?,?,?)",
                       (job_id, status, (note or "")[:2000], screenshot or "", _now()))
            db.execute("UPDATE jobs SET app_status=?, app_note=? WHERE id=?", (status, (note or "")[:2000], job_id))
            self._add_event_locked(db, job_id, via, record.status_kind(status, note), record.status_text(status, note),
                                   {"status": status})
        self._export_quietly()

    def list_applications(self, status: Optional[str] = None) -> List[Dict[str, Any]]:
        """Latest application per job (newest first), joined with the job. `status` filters on that latest status."""
        sql = ("SELECT a.id AS app_id, a.job_id, a.status, a.note, a.screenshot, a.time, j.company, j.title, j.location, j.url, "
               "j.apply_url, j.tier, j.score, j.source FROM applications a JOIN jobs j ON j.id = a.job_id "
               "WHERE a.id = (SELECT MAX(id) FROM applications WHERE job_id = a.job_id)")
        args: List[Any] = []
        if status:
            sql += " AND a.status = ?"
            args.append(status)
        with self._lock:
            rows = self._conn.execute(sql + " ORDER BY a.id DESC", args).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["app_status"], d["app_note"] = d["status"], d["note"]
            out.append(d)
        return out

    def application_history(self, job_id: int, limit: int = 50) -> List[Dict[str, Any]]:
        """Every application row of one job, newest first: {status, note, screenshot, time}. Empty for an unknown job."""
        limit = max(0, int(limit))
        rows = self.memo(("history", int(job_id), limit), lambda: self._read_history(job_id, limit), lambda v: v)
        return [dict(r) for r in rows]

    def _read_history(self, job_id: int, limit: int) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute("SELECT status, note, screenshot, time FROM applications WHERE job_id=? ORDER BY id DESC "
                                      "LIMIT ?", (int(job_id), limit)).fetchall()
        return [dict(r) for r in rows]

    def prefetch_histories(self, job_ids, limit: int = 50) -> None:
        """application_history(id, limit) of these ids from one read instead of one per id (see _prefetch_parts)."""
        limit = max(0, int(limit))
        for part, put in self._prefetch_parts(job_ids):
            with self._lock:
                rows = self._conn.execute("SELECT job_id, status, note, screenshot, time FROM applications WHERE job_id IN (%s) "
                                          "ORDER BY id DESC" % ",".join("?" * len(part)), part).fetchall()
            by_job: Dict[int, List[Dict[str, Any]]] = {}
            for r in rows:
                d = dict(r)
                by_job.setdefault(int(d.pop("job_id")), []).append(d)
            for jid in part:
                put(("history", jid, limit), by_job.get(jid, [])[:limit])

    @staticmethod
    def _add_event_locked(db: sqlite3.Connection, job_id: int, via: str, kind: str, text: str = "",
                          data: Optional[Dict[str, Any]] = None) -> None:
        """One application-log row inside an open transaction; the log keeps the newest _MAX_APP_EVENTS_PER_JOB rows per job, at
        most _MAX_APP_EVENTS overall, and is pruned by age and size every _APP_EVENTS_PRUNE_EVERY rows (_prune_app_events_locked).
        `via` and `kind` must come from record.VIAS and record.KINDS."""
        if via not in record.VIAS:
            raise ValueError(f"via must be one of {record.VIAS}, got {via!r}")
        if kind not in record.KINDS:
            raise ValueError(f"kind must be one of {record.KINDS}, got {kind!r}")
        blob = json.dumps(data or {}, ensure_ascii=False, separators=(",", ":"))
        if len(blob) > _MAX_EVENT_DATA:
            blob = '{"truncated":true}'
        cur = db.execute("INSERT INTO application_events(job_id, time, via, kind, text, data) VALUES(?,?,?,?,?,?)",
                         (job_id, _now(), via, kind, record.clean(text), blob))
        db.execute("DELETE FROM application_events WHERE id <= ?", (cur.lastrowid - _MAX_APP_EVENTS,))
        db.execute("DELETE FROM application_events WHERE job_id = ? AND id <= (SELECT id FROM application_events WHERE job_id = ? "
                   "ORDER BY id DESC LIMIT 1 OFFSET ?)", (job_id, job_id, _MAX_APP_EVENTS_PER_JOB))
        if cur.lastrowid % _APP_EVENTS_PRUNE_EVERY == 0:
            Store._prune_app_events_locked(db)

    @staticmethod
    def _prune_app_events_locked(db: sqlite3.Connection, now: Optional[datetime] = None) -> None:
        """Rows of finished jobs (latest status not one of _OPEN_APP_STATUSES) older than _APP_EVENTS_KEEP_DAYS go; above
        _APP_EVENTS_SOFT_CAP rows, the oldest rows of finished jobs go until 90% of it is left. Open jobs keep their log."""
        open_ids = "SELECT id FROM jobs WHERE app_status IN (%s)" % ",".join("?" * len(_OPEN_APP_STATUSES))
        cutoff = ((now or datetime.now()) - timedelta(days=_APP_EVENTS_KEEP_DAYS)).isoformat(timespec="seconds")
        first = db.execute("SELECT time FROM application_events ORDER BY id LIMIT 1").fetchone()
        if first is not None and first[0] < cutoff:
            edge = db.execute("SELECT id FROM application_events WHERE time >= ? ORDER BY id LIMIT 1", (cutoff,)).fetchone()
            bound = edge[0] if edge else db.execute("SELECT MAX(id) + 1 FROM application_events").fetchone()[0]
            db.execute(f"DELETE FROM application_events WHERE id < ? AND job_id NOT IN ({open_ids})",
                       (bound, *_OPEN_APP_STATUSES))
        lo, hi = db.execute("SELECT MIN(id), MAX(id) FROM application_events").fetchone()
        if lo is None or hi - lo + 1 <= _APP_EVENTS_SOFT_CAP:
            return
        n = db.execute("SELECT COUNT(*) FROM application_events").fetchone()[0]
        if n > _APP_EVENTS_SOFT_CAP:
            db.execute(f"DELETE FROM application_events WHERE id IN (SELECT id FROM application_events WHERE job_id NOT IN "
                       f"({open_ids}) ORDER BY id LIMIT ?)", (*_OPEN_APP_STATUSES, n - int(_APP_EVENTS_SOFT_CAP * 0.9)))

    def add_application_event(self, job_id: int, via: str, kind: str, text: str = "", data: Optional[Dict[str, Any]] = None) -> None:
        """Append one row to a job's application log (what happened, newest last). `via` is server, extension or you; `kind` is
        one of record.KINDS; `text` is one plain sentence; `data` a small JSON object (answer rows, a confirmation address).
        Nothing sensitive may be passed in: see record.py. Raises ValueError for an unknown job, via or kind."""
        with self._tx() as db:
            if db.execute("SELECT 1 FROM jobs WHERE id=?", (int(job_id),)).fetchone() is None:
                raise ValueError(f"unknown job id {job_id}")
            self._add_event_locked(db, int(job_id), via, kind, text, data)

    def application_events(self, job_id: int) -> List[Dict[str, Any]]:
        """The application log of one job, oldest first: {id, time, via, kind, text, data}. Empty for an unknown job."""
        rows = self.memo(("events", int(job_id)), lambda: self._read_events(job_id), lambda v: v)    # see prefetch_events
        out = []
        for r in rows:
            d = dict(r)
            try:
                d["data"] = json.loads(d["data"])
            except ValueError:
                d["data"] = {}
            out.append(d)
        return out

    def add_proof(self, job_id: int, status: str, data: Dict[str, Any]) -> int:
        """One permanent record of a sent application, built by proof.py (record.py's privacy rule applies). Never pruned: it
        leaves only with its job. -> its id."""
        blob = json.dumps(data or {}, ensure_ascii=False, separators=(",", ":"))
        with self._tx() as db:
            return int(db.execute("INSERT INTO proofs(job_id, time, status, data) VALUES(?,?,?,?)",
                                  (int(job_id), _now(), str(status), blob)).lastrowid)

    def proofs_for(self, job_ids) -> Dict[int, Dict[str, Any]]:
        """{job id: its newest proof {id, job_id, time, status, data}} for these ids."""
        ids = sorted({int(i) for i in job_ids or ()})
        out: Dict[int, Dict[str, Any]] = {}
        for at in range(0, len(ids), 500):
            part = ids[at:at + 500]
            with self._lock:
                rows = self._conn.execute("SELECT id, job_id, time, status, data FROM proofs WHERE id IN (SELECT MAX(id) FROM "
                                          "proofs WHERE job_id IN (%s) GROUP BY job_id)" % ",".join("?" * len(part)),
                                          part).fetchall()
            for r in rows:
                d = dict(r)
                try:
                    d["data"] = json.loads(d["data"])
                except ValueError:
                    d["data"] = {}
                out[int(d["job_id"])] = d
        return out

    def started_since(self, since: str) -> List[Dict[str, Any]]:
        """{job_id, source, url, apply_url} of every application run started at or after the local ISO time `since` (one
        "started" application-log row each; Copy diagnostics' funnel). Nothing about the job beyond where it is."""
        with self._lock:
            rows = self._conn.execute("SELECT e.job_id, j.source, j.url, j.apply_url FROM application_events e JOIN jobs j "
                                      "ON j.id = e.job_id WHERE e.kind = 'started' AND e.time >= ?", (str(since),)).fetchall()
        return [dict(r) for r in rows]

    def jobs_with_events(self, job_ids, kinds) -> Set[int]:
        """Those of `job_ids` with at least one application-log row of one of `kinds`."""
        ids, kinds = [int(i) for i in dict.fromkeys(job_ids or ())], list(kinds)
        out: Set[int] = set()
        for at in range(0, len(ids), 500):
            part = ids[at:at + 500]
            with self._lock:
                rows = self._conn.execute("SELECT DISTINCT job_id FROM application_events WHERE job_id IN (%s) AND kind IN (%s)"
                                          % (",".join("?" * len(part)), ",".join("?" * len(kinds))), part + kinds).fetchall()
            out.update(int(r[0]) for r in rows)
        return out

    def _read_events(self, job_id: int) -> List[Dict[str, Any]]:
        with self._lock:
            return [dict(r) for r in self._conn.execute("SELECT id, time, via, kind, text, data FROM application_events "
                                                        "WHERE job_id=? ORDER BY id", (int(job_id),)).fetchall()]

    def prefetch_events(self, job_ids) -> None:
        """application_events of these ids from one read instead of one per id (see _prefetch_parts)."""
        for part, put in self._prefetch_parts(job_ids):
            with self._lock:
                rows = self._conn.execute("SELECT job_id, id, time, via, kind, text, data FROM application_events "
                                          "WHERE job_id IN (%s) ORDER BY id" % ",".join("?" * len(part)), part).fetchall()
            by_job: Dict[int, List[Dict[str, Any]]] = {}
            for r in rows:
                d = dict(r)
                by_job.setdefault(int(d.pop("job_id")), []).append(d)
            for jid in part:
                put(("events", jid), by_job.get(jid, []))

    def latest_since(self, since: str) -> List[Dict[str, Any]]:
        """{job_id, status, note, state} of the jobs whose latest application row was written at or after the local ISO time
        `since` (an index range on the row time, so it stays cheap on a large tracker)."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT a.job_id, a.status, a.note, j.state FROM applications a JOIN jobs j ON j.id = a.job_id WHERE a.time >= ? "
                "AND a.id = (SELECT MAX(id) FROM applications WHERE job_id = a.job_id)", (str(since),)).fetchall()
        return [dict(r) for r in rows]

    def applications_today(self, statuses=("FILLED", "SUBMITTED", "UNCONFIRMED"), since: Optional[str] = None,
                           not_note_prefix: str = "") -> int:
        """Jobs with an application row of one of `statuses` today (local date), or at or after `since` (ISO local time) when
        given; by default filled, submitted or submitted unconfirmed. `not_note_prefix`: FILLED rows whose note starts with it are
        not counted (the practice fills). counts.cap_count picks the statuses and the start of the day the daily cap counts."""
        start = str(since) if since else datetime.now().strftime("%Y-%m-%d")
        marks = ",".join("?" * len(statuses))
        skip = " AND NOT (status = 'FILLED' AND substr(note, 1, ?) = ?)" if not_note_prefix else ""
        args = (start, *statuses) + ((len(not_note_prefix), not_note_prefix) if not_note_prefix else ())
        with self._lock:
            return self._conn.execute("SELECT COUNT(DISTINCT job_id) FROM applications WHERE time >= ? "
                                      f"AND status IN ({marks}){skip}", args).fetchone()[0]

    def add_attempt(self, job_id: int, via: str, vendor: str, completed: bool, reasons: List[str], questions: List[str],
                    req_done: int, req_total: int, all_done: int, all_total: int) -> None:
        """One apply attempt: why it needed the user (reason codes) and how much of its form was answered. No answers are kept."""
        with self._tx() as db:
            cur = db.execute("INSERT INTO apply_attempts(job_id, time, via, vendor, completed, reasons, questions, req_done, "
                             "req_total, all_done, all_total) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                             (job_id, _now(), via, vendor, int(bool(completed)), json.dumps(list(reasons)),
                              json.dumps(list(questions)), req_done, req_total, all_done, all_total))
            if cur.lastrowid % 500 == 0:
                db.execute("DELETE FROM apply_attempts WHERE id <= ?", (cur.lastrowid - _MAX_ATTEMPTS,))

    def attempts_since(self, since: str, until: str = "", limit: int = 0) -> List[Dict[str, Any]]:
        """Apply attempts at or after `since` (local ISO time) and before `until` when given, newest first, at most `limit`
        (default _ATTEMPTS_READ), with `reasons` and `questions` as lists."""
        with self._lock:
            rows = self._conn.execute("SELECT job_id, time, via, vendor, completed, reasons, questions, req_done, req_total, "
                                      "all_done, all_total FROM apply_attempts WHERE time >= ? AND (? = '' OR time < ?) "
                                      "ORDER BY id DESC LIMIT ?",
                                      (since, until, until, int(limit) or _ATTEMPTS_READ)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["reasons"], d["questions"] = (json.loads(d[k]) for k in ("reasons", "questions"))
            out.append(d)
        return out

    def export_tracker_csv(self, path: Optional[Path] = None, make_dir: bool = True) -> Path:
        """Write every application row (oldest first) as CSV: time, company, title, location, url, fit, status, note, last_event (the
        text of the job's newest application-log entry).
        Status writes do not call this directly any more: they mark the file for the debounced refresh (_export_quietly)."""
        out = Path(path) if path else self.path.parent / paths.TRACKER_CSV_NAME
        with self._csv_lock:    # one export at a time: the newest snapshot is always the one left on disk
            with self._lock:
                rows = self._conn.execute(
                    "SELECT a.time, j.company, j.title, j.location, COALESCE(NULLIF(j.apply_url,''), j.url) AS url, j.tier, "
                    "a.status, a.note, COALESCE((SELECT text FROM application_events e WHERE e.job_id = a.job_id "
                    "ORDER BY e.id DESC LIMIT 1), '') AS last_event "
                    "FROM applications a JOIN jobs j ON j.id = a.job_id ORDER BY a.id").fetchall()
            if make_dir:
                out.parent.mkdir(parents=True, exist_ok=True)
            tmp = out.with_name(f"{out.name}.{threading.get_ident()}.tmp")
            try:
                with open(tmp, "w", newline="", encoding="utf-8-sig") as f:
                    w = csv.writer(f)
                    w.writerow(["time", "company", "title", "location", "url", "fit", "status", "note", "last_event"])
                    for r in rows:
                        # neutralise spreadsheet formula injection from job titles/notes written by third parties
                        w.writerow([("'" + c) if isinstance(c, str) and c[:1] in ("=", "+", "-", "@", "\t", "\r") else c
                                    for c in r])
                tmp.replace(out)
            finally:
                try:
                    tmp.unlink()
                except OSError:
                    pass
        return out

    APPLIED_CSV_COLUMNS = ("applied_at", "company", "title", "location", "remote", "role", "level", "domain", "relevance",
                           "dream_company", "source", "posting_url", "apply_url", "recorded_how", "confirmation_text", "posted",
                           "first_seen", "outcome", "notes")

    def export_applied_csv(self) -> bytes:
        """/applied.csv: one row per job you applied to (its latest status Submitted or Unconfirmed, or marked applied), oldest
        first, as UTF-8 with a BOM (so Excel reads it) and every text cell a spreadsheet could run as a formula neutralised.
        recorded_how: "confirmed" (the site's confirmation page was seen), "submit pressed" (your Submit press was seen, no
        confirmation) or "marked by you" (I applied)."""
        sql = ("SELECT j.id, j.company, j.title, j.location, j.remote, j.families, j.level, j.domains, j.score, j.source, "
               "j.token, j.url, j.apply_url, j.app_status, j.app_note, j.state, j.posted, j.first_seen, j.outcome, "
               "j.outcome_note, "
               "(SELECT MIN(a.time) FROM applications a WHERE a.job_id = j.id AND a.status IN ('SUBMITTED', 'UNCONFIRMED')), "
               "(SELECT e.text FROM application_events e WHERE e.job_id = j.id AND e.kind = 'confirmation' ORDER BY e.id DESC "
               "LIMIT 1) FROM jobs j WHERE j.app_status IN ('SUBMITTED', 'UNCONFIRMED') OR j.state = 'applied_manually'")
        with self._lock:
            rows = self._conn.execute(sql).fetchall()
        dream = getattr(self, "is_dream", None)

        def how(status: str, note: str) -> str:
            if status == "UNCONFIRMED":
                return "submit pressed"
            if status == "SUBMITTED" and not str(note or "").startswith("marked as applied by you"):
                return "confirmed"
            return "marked by you"

        def guard(v: Any) -> Any:
            return ("'" + v) if isinstance(v, str) and v[:1] in ("=", "+", "-", "@", "\t", "\r") else v

        out = []
        for r in rows:
            try:
                is_dream = bool(dream(company=r[1] or "", source=r[9] or "", token=r[10] or "")) if dream else False
            except Exception:
                is_dream = False
            out.append([r[20] or r[17] or "", r[1], r[2], r[3], "yes" if r[4] else "no", ", ".join(json.loads(r[5] or "[]")),
                        r[6] or "", ", ".join(json.loads(r[7] or "[]")), r[8], "yes" if is_dream else "no", r[9], r[11], r[12],
                        how(r[13] or "", r[14] or ""), r[21] or "", r[16], r[17], r[18] or "", r[19] or ""])
        out.sort(key=lambda row: (str(row[0]), str(row[2])))
        import io
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(self.APPLIED_CSV_COLUMNS)
        for row in out:
            w.writerow([guard(c) for c in row])
        return buf.getvalue().encode("utf-8-sig")

    # ------------------------------------------------------------------------------------------------ settings + events
    def get_setting(self, key: str, default: Any = None) -> Any:
        raw = self.memo(("setting", key), lambda: self._read_setting(key), lambda v: v)     # a page reads each key once
        if raw is None:
            return default
        try:
            return json.loads(raw)
        except ValueError:
            return default

    def _read_setting(self, key: str) -> Optional[str]:
        with self._lock:
            r = self._conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return None if r is None else r["value"]

    def set_setting(self, key: str, value: Any) -> None:
        with self._tx() as db:
            db.execute("INSERT INTO settings(key, value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                       (key, json.dumps(value)))

    def log_event(self, level: str, message: str) -> None:
        """One row in the events log, also written to the diagnostics log file (diagnostics.log_line). Per-field progress lines of
        a form fill (diagnostics.is_progress) are not kept: the job's application log has its answers. info rows and the other
        levels are each pruned to their newest _MAX_EVENTS, so a night of info lines never pushes out a warning; the lifecycle
        events (LIFECYCLE_TEXTS, any level) are pruned on their own to the newest _MAX_LIFE_EVENTS, so neither pushes them out."""
        message = str(message)
        if _diagnostics.is_progress(level, message):
            return
        with self._tx() as db:
            cur = db.execute("INSERT INTO events(time, level, message) VALUES(?,?,?)", (_now(), level, message[:2000]))
            if cur.lastrowid % 500 == 0:
                for which, keep in ((f"level = 'info' AND NOT {_LIFE_SQL}", _MAX_EVENTS),
                                    (f"level != 'info' AND NOT {_LIFE_SQL}", _MAX_EVENTS), (_LIFE_SQL, _MAX_LIFE_EVENTS)):
                    db.execute(f"DELETE FROM events WHERE {which} AND id <= (SELECT id FROM events WHERE {which} "
                               "ORDER BY id DESC LIMIT 1 OFFSET ?)", LIFECYCLE_TEXTS + LIFECYCLE_TEXTS + (keep,))
        _diagnostics.log_line(level, message, self.path.parent)

    def lifecycle_events(self, since: str, until: str = "") -> List[Dict[str, Any]]:
        """The lifecycle events (LIFECYCLE_TEXTS) written at or after `since` and before `until` (when given), oldest first, at
        most _MAX_LIFE_EVENTS."""
        with self._lock:
            rows = self._conn.execute(f"SELECT id, time, level, message FROM events WHERE time >= ? AND (? = '' OR time < ?) "
                                      f"AND {_LIFE_SQL} ORDER BY id DESC LIMIT ?",
                                      (str(since), str(until), str(until)) + LIFECYCLE_TEXTS + (_MAX_LIFE_EVENTS,)).fetchall()
        return [dict(r) for r in reversed(rows)]

    def events_between(self, since: str, until: str = "", limit: int = 2 * _MAX_EVENTS) -> List[Dict[str, Any]]:
        """Events written at or after the local ISO time `since` and before `until` (when given), oldest first."""
        with self._lock:
            rows = self._conn.execute("SELECT id, time, level, message FROM events WHERE time >= ? AND (? = '' OR time < ?) "
                                      "ORDER BY id DESC LIMIT ?", (str(since), str(until), str(until),
                                                                  max(0, int(limit)))).fetchall()
        return [dict(r) for r in reversed(rows)]

    def report_rows(self, since: str, until: str = "") -> List[Dict[str, Any]]:
        """For each job with an application row written in [since, until): its last such row {job_id, status, note, time} and
        the job's {source, url, apply_url}, oldest first. What report.last_night counts (an index range on the row time)."""
        until = str(until or "9999")
        with self._lock:
            rows = self._conn.execute(
                "SELECT a.job_id, a.status, a.note, a.time, j.source, j.url, j.apply_url FROM applications a "
                "JOIN jobs j ON j.id = a.job_id WHERE a.time >= ? AND a.time < ? AND a.id = (SELECT MAX(b.id) FROM applications b "
                "WHERE b.job_id = a.job_id AND b.time >= ? AND b.time < ?) ORDER BY a.id",
                (str(since), until, str(since), until)).fetchall()
        return [dict(r) for r in rows]

    def applied_times(self, since: str, until: str = "") -> tuple:
        """(first, last) time of a FILLED, SUBMITTED or UNCONFIRMED row in [since, until), ("", "") when none."""
        with self._lock:
            r = self._conn.execute("SELECT MIN(time), MAX(time) FROM applications WHERE time >= ? AND time < ? AND status IN "
                                   "('FILLED','SUBMITTED','UNCONFIRMED')", (str(since), str(until or "9999"))).fetchone()
        return (r[0] or "", r[1] or "")

    def recent_events(self, n: int = 100) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute("SELECT id, time, level, message FROM events ORDER BY id DESC LIMIT ?",
                                      (max(0, int(n)),)).fetchall()
        return [dict(r) for r in rows]

    def jobs_found_per_day(self, days: int = 14, today: Optional[date] = None) -> List[int]:
        """Jobs first seen on each of the last `days` local days (today included), oldest first. Excluded jobs are not counted."""
        days = max(0, int(days))
        end = today or date.today()
        start = end - timedelta(days=max(days - 1, 0))
        with self._lock:
            rows = self._conn.execute("SELECT substr(first_seen, 1, 10) d, COUNT(*) n FROM jobs WHERE first_seen >= ? "
                                      "AND tier != 'excluded' GROUP BY d", (start.isoformat(),)).fetchall()
        by_day = {str(r["d"]): int(r["n"]) for r in rows}
        return [by_day.get((start + timedelta(days=i)).isoformat(), 0) for i in range(days)]

    def stats(self) -> Dict[str, Any]:
        today = datetime.now().strftime("%Y-%m-%d")
        with self._lock:
            c = self._conn
            by_tier = {t: 0 for t in TIERS}
            for r in c.execute("SELECT tier, COUNT(*) n FROM jobs GROUP BY tier"):
                by_tier[r["tier"]] = r["n"]
            new_today_by_tier = {t: 0 for t in TIERS}
            for r in c.execute("SELECT tier, COUNT(*) n FROM jobs WHERE first_seen >= ? GROUP BY tier", (today,)):
                new_today_by_tier[r["tier"]] = r["n"]
            by_state = {}
            for r in c.execute("SELECT state, COUNT(*) n FROM jobs WHERE tier != 'excluded' GROUP BY state"):
                by_state[r["state"]] = r["n"]
            apps = self.latest_status_counts()
            companies = c.execute("SELECT COUNT(*) FROM companies WHERE enabled=1").fetchone()[0]
        total = sum(by_tier.values())
        return {"total": total, "total_visible": total - by_tier["excluded"], "by_tier": by_tier, "by_state": by_state,
                "new_today": sum(new_today_by_tier.values()), "new_today_by_tier": new_today_by_tier,
                "applications_by_status": apps, "companies": companies,
                "applications_today": self.applications_today(), "last_cycle": self.get_setting("last_cycle")}


class _Tx:
    """`with store._tx() as db:` -> lock held, BEGIN IMMEDIATE ... COMMIT (ROLLBACK on error)."""

    def __init__(self, store: Store):
        self._s = store

    def __enter__(self) -> sqlite3.Connection:
        self._s._wlock.acquire()            # always the main connection: every write goes through it
        try:
            self._s._wconn.execute("BEGIN IMMEDIATE")
        except BaseException:
            self._s._wlock.release()
            raise
        return self._s._wconn

    def __exit__(self, et, ev, tb) -> None:
        try:
            self._s._wconn.execute("COMMIT" if et is None else "ROLLBACK")
        finally:
            self._s._wlock.release()
