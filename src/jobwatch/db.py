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
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

from . import paths
from .matching import TIER_RANK, location_variants, parse_posted
from .models import APP_STATUSES, JOB_STATES, TIERS, Company, Fit, Job

SCHEMA_VERSION = 1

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
        description TEXT)""",
    """CREATE TABLE IF NOT EXISTS applications(
        id INTEGER PRIMARY KEY AUTOINCREMENT, job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
        status TEXT NOT NULL, note TEXT NOT NULL DEFAULT '', screenshot TEXT NOT NULL DEFAULT '', time TEXT NOT NULL)""",
    "CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY AUTOINCREMENT, time TEXT NOT NULL, level TEXT NOT NULL, "
    "message TEXT NOT NULL)",
]
# Columns added after the first release go here: (table, column, definition). Applied only when missing.
_ADDED_COLUMNS: List[tuple] = []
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
    "CREATE INDEX IF NOT EXISTS ix_apps_job ON applications(job_id, id)",
    "CREATE INDEX IF NOT EXISTS ix_apps_time ON applications(time)",
]
_JOB_FIELDS = ("id, key, source, company, token, job_id, title, location, url, apply_url, posted, remote, salary, description, "
               "tier, score, level, families, required_yoe, reasons, needs_description, state, first_seen, last_seen, "
               "app_status, app_note")
_DEFAULT_TIERS = ("strong", "stretch", "other")  # "excluded" (not an engineering role) is shown only when asked for
_REMOTE_RX = re.compile(r"\bremote\b|work from home|\bwfh\b|anywhere", re.I)
_MAX_EVENTS = 5000


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _as_list(v: Any) -> Optional[List[str]]:
    if v is None or v == "":
        return None
    return [v] if isinstance(v, str) else list(v)


def _like(s: str) -> str:
    return "%" + s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def _sort_date(posted: str, first_seen: str) -> str:
    d = parse_posted(posted)
    return d.strftime("%Y-%m-%d") if d else (first_seen or _now())[:10]


class Store:
    def __init__(self, path: Optional[Path] = None):
        self.path = Path(path) if path else paths.db_path()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False, timeout=30, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            try:
                self._conn.execute("PRAGMA journal_mode=WAL")
            except sqlite3.DatabaseError:
                pass
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.execute("PRAGMA foreign_keys=ON")
            self._migrate()

    # ------------------------------------------------------------------------------------------------ plumbing
    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def _migrate(self) -> None:
        c = self._conn
        c.execute("BEGIN IMMEDIATE")
        try:
            for ddl in _TABLES:
                c.execute(ddl)
            for table, col, definition in _ADDED_COLUMNS:
                have = {r["name"] for r in c.execute(f"PRAGMA table_info({table})")}
                if col not in have:
                    c.execute(f"ALTER TABLE {table} ADD COLUMN {col} {definition}")
            for ddl in _INDEXES:
                c.execute(ddl)
            c.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
            c.execute("COMMIT")
        except BaseException:
            c.execute("ROLLBACK")
            raise

    def _tx(self):
        return _Tx(self)

    def _row(self, r: sqlite3.Row) -> Dict[str, Any]:
        d = dict(r)
        d["families"] = json.loads(d.get("families") or "[]")
        d["reasons"] = json.loads(d.get("reasons") or "[]")
        d["remote"] = bool(d.get("remote"))
        d["needs_description"] = bool(d.get("needs_description"))
        return d

    # ------------------------------------------------------------------------------------------------ companies
    def add_company(self, c: Company) -> int:
        """Insert (ats, token) if new; an existing entry keeps its enabled flag. Returns the row id."""
        with self._tx() as db:
            db.execute("INSERT OR IGNORE INTO companies(name, ats, token, enabled, tier) VALUES(?,?,?,?,?)",
                       (c.name, c.ats, c.token, int(c.enabled), c.tier))
            return db.execute("SELECT id FROM companies WHERE ats=? AND token=?", (c.ats, c.token)).fetchone()["id"]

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
        with self._tx() as db:
            db.execute("DELETE FROM companies WHERE ats=? AND token=?", (ats, token))

    def set_company_enabled(self, ats: str, token: str, enabled: bool) -> None:
        with self._tx() as db:
            db.execute("UPDATE companies SET enabled=? WHERE ats=? AND token=?", (int(bool(enabled)), ats, token))

    # ------------------------------------------------------------------------------------------------ jobs
    @staticmethod
    def _fit_params(fit: Fit) -> tuple:
        if fit.tier not in TIERS:
            raise ValueError(f"unknown tier {fit.tier!r}")
        return (fit.tier, int(fit.score), fit.level, json.dumps(list(fit.families)), fit.required_yoe,
                json.dumps(list(fit.reasons)), int(bool(fit.needs_description)))

    def upsert_jobs(self, jobs: List[Job], fits: List[Fit]) -> List[int]:
        """Insert unseen jobs (by job.key) with their fit and first_seen; return the ids of NEWLY inserted rows only.

        Rows that already exist only get last_seen refreshed (and a description filled in when they had none). Their fit is
        replaced only when the new tier is strictly higher. State and application data are never touched."""
        if len(jobs) != len(fits):
            raise ValueError("jobs and fits must have the same length")
        now, new_ids = _now(), []
        with self._tx() as db:
            for j, f in zip(jobs, fits):
                fp = self._fit_params(f)
                remote = int(bool(j.remote or _REMOTE_RX.search(j.location or "")))
                cur = db.execute(
                    "INSERT OR IGNORE INTO jobs(key, source, company, token, job_id, title, location, url, apply_url, posted, "
                    "sort_date, remote, salary, description, tier, score, level, families, required_yoe, reasons, "
                    "needs_description, state, first_seen, last_seen) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'new',?,?)",
                    (j.key, j.source, j.company, j.token, j.id, j.title, j.location, j.url, j.apply_url or j.url, j.posted,
                     _sort_date(j.posted, now), remote, j.salary, j.description) + fp + (now, now))
                if cur.rowcount:
                    new_ids.append(cur.lastrowid)
                    continue
                row = db.execute("SELECT id, tier, description FROM jobs WHERE key=?", (j.key,)).fetchone()
                db.execute("UPDATE jobs SET last_seen=? WHERE id=?", (now, row["id"]))
                if row["description"] is None and j.description is not None:
                    db.execute("UPDATE jobs SET description=? WHERE id=?", (j.description, row["id"]))
                if TIER_RANK.get(f.tier, 0) > TIER_RANK.get(row["tier"], 0):
                    db.execute("UPDATE jobs SET tier=?, score=?, level=?, families=?, required_yoe=?, reasons=?, "
                               "needs_description=? WHERE id=?", fp + (row["id"],))
        return new_ids

    def known_keys(self, source: str, token: str) -> Set[str]:
        with self._lock:
            rows = self._conn.execute("SELECT key FROM jobs WHERE source=? AND token=?", (source, token)).fetchall()
        return {r["key"] for r in rows}

    def get_job(self, job_id: int) -> Optional[Dict[str, Any]]:
        with self._lock:
            r = self._conn.execute(f"SELECT {_JOB_FIELDS} FROM jobs WHERE id=?", (job_id,)).fetchone()
            if r is None:
                return None
            a = self._conn.execute("SELECT id, status, note, screenshot, time FROM applications WHERE job_id=? "
                                   "ORDER BY id DESC LIMIT 1", (job_id,)).fetchone()
        d = self._row(r)
        d["app_screenshot"] = a["screenshot"] if a else ""
        d["app_time"] = a["time"] if a else ""
        if a:  # the application table is the source of truth
            d["app_status"], d["app_note"] = a["status"], a["note"]
        return d

    def _where(self, tiers=None, states=None, q=None, company=None, source=None, location=None, level=None, family=None,
               remote=None, since=None, **_ignored) -> tuple:
        where, args = [], []
        tl = _as_list(tiers) or list(_DEFAULT_TIERS)
        where.append("tier IN (%s)" % ",".join("?" * len(tl)))
        args += tl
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
            args.append(str(since)[:10])
        return " AND ".join(where), args

    def list_jobs(self, *, tiers=None, states=None, q=None, company=None, source=None, location=None, level=None,
                  family=None, remote=None, since=None, sort: str = "newest", limit: int = 100, offset: int = 0
                  ) -> List[Dict[str, Any]]:
        """Filtered, sorted, paginated job rows. `tiers=None` means strong+stretch+other (not 'excluded'). `since` is an ISO
        date: jobs posted on/after it (first_seen when the posting date is unknown). sort 'newest' = posting date then
        discovery order; 'score' = fit score then newest."""
        where, args = self._where(tiers, states, q, company, source, location, level, family, remote, since)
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

    def set_job_state(self, job_id: int, state: str) -> None:
        if state not in JOB_STATES:
            raise ValueError(f"state must be one of {JOB_STATES}, got {state!r}")
        with self._tx() as db:
            db.execute("UPDATE jobs SET state=? WHERE id=?", (state, job_id))

    def update_description(self, job_id: int, text: str, fit: Optional[Fit] = None) -> None:
        """Store a fetched description. When `fit` is given it replaces the stored fit (an explicit re-score)."""
        with self._tx() as db:
            db.execute("UPDATE jobs SET description=? WHERE id=?", (text, job_id))
            if fit is not None:
                db.execute("UPDATE jobs SET tier=?, score=?, level=?, families=?, required_yoe=?, reasons=?, "
                           "needs_description=? WHERE id=?", self._fit_params(fit) + (job_id,))
            else:
                db.execute("UPDATE jobs SET needs_description=0 WHERE id=?", (job_id,))

    def rescore_all(self, score_fn) -> int:
        """Re-score every stored job with `score_fn(Job) -> Fit` (e.g. after the profile changed). Keeps state, applications
        and first_seen. Returns the number of rows updated."""
        with self._lock:
            rows = self._conn.execute("SELECT id, source, company, token, job_id, title, location, url, apply_url, posted, "
                                      "description, remote, salary FROM jobs").fetchall()
        n = 0
        with self._tx() as db:
            for r in rows:
                j = Job(source=r["source"], company=r["company"], token=r["token"], id=r["job_id"], title=r["title"],
                        location=r["location"], url=r["url"], apply_url=r["apply_url"], posted=r["posted"],
                        description=r["description"], remote=bool(r["remote"]), salary=r["salary"])
                db.execute("UPDATE jobs SET tier=?, score=?, level=?, families=?, required_yoe=?, reasons=?, "
                           "needs_description=? WHERE id=?", self._fit_params(score_fn(j)) + (r["id"],))
                n += 1
        return n

    # ------------------------------------------------------------------------------------------------ applications
    def set_application(self, job_id: int, status: str, note: str = "", screenshot: str = "") -> None:
        """Append a history row for the job's application and refresh the tracker CSV (next to the database file)."""
        if status not in APP_STATUSES:
            raise ValueError(f"status must be one of {APP_STATUSES}, got {status!r}")
        with self._tx() as db:
            if db.execute("SELECT 1 FROM jobs WHERE id=?", (job_id,)).fetchone() is None:
                raise ValueError(f"unknown job id {job_id}")
            db.execute("INSERT INTO applications(job_id, status, note, screenshot, time) VALUES(?,?,?,?,?)",
                       (job_id, status, (note or "")[:2000], screenshot or "", _now()))
            db.execute("UPDATE jobs SET app_status=?, app_note=? WHERE id=?", (status, (note or "")[:2000], job_id))
        try:
            self.export_tracker_csv()
        except OSError:
            pass  # the tracker file is a convenience (it can be locked by a spreadsheet); the database row is saved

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

    def applications_today(self) -> int:
        """Jobs filled or submitted today (local date): what the daily auto-apply cap counts."""
        today = datetime.now().strftime("%Y-%m-%d")
        with self._lock:
            return self._conn.execute("SELECT COUNT(DISTINCT job_id) FROM applications WHERE time >= ? "
                                      "AND status IN ('FILLED','SUBMITTED')", (today,)).fetchone()[0]

    def export_tracker_csv(self, path: Optional[Path] = None) -> Path:
        """Write every application event (oldest first) as CSV: time, company, title, location, url, fit, status, note."""
        out = Path(path) if path else self.path.parent / paths.tracker_csv_path().name
        with self._lock:
            rows = self._conn.execute(
                "SELECT a.time, j.company, j.title, j.location, COALESCE(NULLIF(j.apply_url,''), j.url) AS url, j.tier, a.status, "
                "a.note FROM applications a JOIN jobs j ON j.id = a.job_id ORDER BY a.id").fetchall()
        out.parent.mkdir(parents=True, exist_ok=True)
        tmp = out.with_name(out.name + ".tmp")
        with open(tmp, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            w.writerow(["time", "company", "title", "location", "url", "fit", "status", "note"])
            for r in rows:
                # neutralise spreadsheet formula injection from job titles/notes written by third parties
                w.writerow([("'" + c) if isinstance(c, str) and c[:1] in ("=", "+", "-", "@", "\t", "\r") else c for c in r])
        tmp.replace(out)
        return out

    # ------------------------------------------------------------------------------------------------ settings + events
    def get_setting(self, key: str, default: Any = None) -> Any:
        with self._lock:
            r = self._conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        if r is None:
            return default
        try:
            return json.loads(r["value"])
        except ValueError:
            return default

    def set_setting(self, key: str, value: Any) -> None:
        with self._tx() as db:
            db.execute("INSERT INTO settings(key, value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                       (key, json.dumps(value)))

    def log_event(self, level: str, message: str) -> None:
        with self._tx() as db:
            cur = db.execute("INSERT INTO events(time, level, message) VALUES(?,?,?)", (_now(), level, str(message)[:2000]))
            if cur.lastrowid % 500 == 0:
                db.execute("DELETE FROM events WHERE id <= ?", (cur.lastrowid - _MAX_EVENTS,))

    def recent_events(self, n: int = 100) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute("SELECT id, time, level, message FROM events ORDER BY id DESC LIMIT ?",
                                      (max(0, int(n)),)).fetchall()
        return [dict(r) for r in rows]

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
            apps = {}
            for r in c.execute("SELECT a.status, COUNT(*) n FROM applications a WHERE a.id = "
                               "(SELECT MAX(id) FROM applications WHERE job_id = a.job_id) GROUP BY a.status"):
                apps[r["status"]] = r["n"]
            companies = c.execute("SELECT COUNT(*) FROM companies WHERE enabled=1").fetchone()[0]
        total = sum(by_tier.values())
        return {"total": total, "total_visible": total - by_tier["excluded"], "by_tier": by_tier, "by_state": by_state,
                "new_today": sum(new_today_by_tier.values()), "new_today_by_tier": new_today_by_tier,
                "applications_by_status": apps, "needs_you": apps.get("NEEDS_HUMAN", 0), "companies": companies,
                "applications_today": self.applications_today(), "last_cycle": self.get_setting("last_cycle")}


class _Tx:
    """`with store._tx() as db:` -> lock held, BEGIN IMMEDIATE ... COMMIT (ROLLBACK on error)."""

    def __init__(self, store: Store):
        self._s = store

    def __enter__(self) -> sqlite3.Connection:
        self._s._lock.acquire()
        try:
            self._s._conn.execute("BEGIN IMMEDIATE")
        except BaseException:
            self._s._lock.release()
            raise
        return self._s._conn

    def __exit__(self, et, ev, tb) -> None:
        try:
            self._s._conn.execute("COMMIT" if et is None else "ROLLBACK")
        finally:
            self._s._lock.release()
