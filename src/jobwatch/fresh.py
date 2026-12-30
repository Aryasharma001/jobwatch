"""`python run.py --new-profile`: start over with a new profile. Owner: web.

By default everything in the data folder is moved (renamed, never deleted or copied) into old-profiles/<YYYYMMDD-HHMMSS>/ except
old-profiles itself and the instance lock: profile, answers, job list and applications, settings, site sign-ins, screenshots,
logs and AI keys. jobwatch then starts empty, a raw new session that does not know which jobs were applied to before.

With keep_history (`--keep-history`) the sign-in browser folders, the screenshots and the AI keys (ai.json) stay, and a new
jobwatch.db keeps only the jobs that were sent or may have been sent (an application row SUBMITTED, UNCONFIRMED or FILLED, a
practice fill excepted, or state applied_manually) with all their application rows, attempts and application log, ids
unchanged, so jobwatch never applies to them twice, and the companies you marked not interested (jobwatch never applies there
by itself).

A failure moves everything back. cli.main calls start_over while it holds the instance lock (the lock file stays in place),
then starts as usual.
"""
from __future__ import annotations

import os
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Callable, List, Optional

from . import instance
from .db import SUPPRESSED_KEY, Store
from .engine import PRACTICE_NOTE

BACKUP_DIR = "old-profiles"
DB_NAME = "jobwatch.db"
STAY = (BACKUP_DIR, instance.LOCK_NAME)
HISTORY_STAY = STAY + ("browser", "linkedin-browser", "site-browsers", "screenshots", "ai.json")
EVERYTHING = "your profile, answers, job list and applications, settings, site sign-ins and AI keys"
STARTS_EMPTY = "jobwatch starts empty and does not know which jobs were applied to before"
SENT_STATUSES = ("SUBMITTED", "UNCONFIRMED")
KEPT_SETTINGS = (SUPPRESSED_KEY,)
COPIED = (("jobs", "id"), ("applications", "job_id"), ("apply_attempts", "job_id"), ("application_events", "job_id"),
          ("proofs", "job_id"))
BUSY_TEXT = "Close jobwatch and its browser windows, then try again."
_DB_FILES = ("", "-wal", "-shm", "-journal")


def start_over(home, *, yes: bool = False, keep_history: bool = False, ask: Optional[Callable[[str], str]] = None,
               say: Callable[[str], None] = print) -> Optional[int]:
    """None once `home` holds a new profile (jobwatch then starts as usual); otherwise the exit code: 0 when the person did not
    say yes (nothing changed), 1 when it failed (everything moved back). `ask` defaults to input()."""
    home = Path(home)
    planned = home / BACKUP_DIR / datetime.now().strftime("%Y%m%d-%H%M%S")
    if keep_history:
        question = f"Start over with a new profile? Your current profile, answers and job list move to {planned}."
    else:
        question = (f"Start over with a new profile? Everything moves to {planned}: {EVERYTHING}. {STARTS_EMPTY}: if this is "
                    "still you, stop and use --keep-history instead, or it may apply to the same jobs again.")
    if not yes:
        try:
            reply = (ask or input)(question + " [y/N] ")
        except (EOFError, OSError, RuntimeError):      # no console to ask in (pythonw): nothing changes
            reply = ""
        if reply.strip().lower() not in ("y", "yes"):
            say("Nothing changed.")
            return 0
    try:
        backup = _new_folder(planned)
    except OSError as e:
        say(f"Could not create {planned} ({e}). Nothing changed.")
        return 1
    moved: List[str] = []
    name, made_db = "", False
    try:
        for name in _to_move(home, HISTORY_STAY if keep_history else STAY):
            os.replace(home / name, backup / name)
            moved.append(name)
        if keep_history:
            made_db = True
            kept = _keep_sent(backup / DB_NAME, home / DB_NAME)
    except BaseException as e:
        left = _move_back(home, backup, moved, made_db)
        if not isinstance(e, (OSError, sqlite3.Error)):
            raise
        if made_db:
            say(f"Could not copy the jobs you applied to into a new job list ({e}).")
        else:
            say(f"Could not move {name or 'the files'} out of {home} ({getattr(e, 'strerror', None) or e}).")
        if left:
            say(f"These are still in {backup}: {', '.join(left)}. Close jobwatch, then move them back into {home}.")
        else:
            say("Nothing changed.")
        if not made_db:
            say(BUSY_TEXT)
        return 1
    say("Started over with a new profile.")
    if not keep_history:
        say(f"Everything moved to {backup}: {EVERYTHING}.")
        say(f"{STARTS_EMPTY}. If this is still you, undo this now and start over with --new-profile --keep-history "
            "instead, or it may apply to the same jobs again.")
        say(f"To undo: stop jobwatch, delete everything in {home} except the {BACKUP_DIR} folder, then move everything from "
            f"{backup} back into {home}.")
        return None
    say(f"Your old profile, answers and job list are in {backup}")
    say(f"Kept {kept} job{'' if kept == 1 else 's'} you applied to (or that may have been sent), so jobwatch never applies "
        "to them twice.")
    say("Kept your sign-ins in jobwatch's site windows, your screenshots, your AI keys and the companies you marked not "
        "interested. Turn your sites on again under Settings, Signed-in sites, and pair the browser extension again if you "
        "use it.")
    say(f"To undo: stop jobwatch, delete jobwatch.db, jobwatch.db-wal and jobwatch.db-shm in {home}, then move everything "
        f"from {backup} back into {home}.")
    return None


def _new_folder(planned: Path) -> Path:
    planned.parent.mkdir(exist_ok=True)
    n = 1
    while True:
        p = planned if n == 1 else planned.with_name(f"{planned.name}-{n}")
        try:
            p.mkdir()
            return p
        except FileExistsError:
            n += 1


def _to_move(home: Path, keep_in_place) -> List[str]:
    stay = {os.path.normcase(n) for n in keep_in_place}
    with os.scandir(home) as it:
        return sorted(e.name for e in it if os.path.normcase(e.name) not in stay)


def _move_back(home: Path, backup: Path, moved: List[str], made_db: bool) -> List[str]:
    """Undo: the new database files go, then every moved entry returns. -> the names that are still in `backup`. A new
    database file that cannot be removed keeps the old one in the backup (a stray -wal next to the old file would damage it)."""
    db_stuck = False
    if made_db:
        for suffix in _DB_FILES:
            try:
                (home / (DB_NAME + suffix)).unlink()
            except FileNotFoundError:
                pass
            except OSError:
                db_stuck = True
    left = []
    for name in reversed(moved):
        if db_stuck and (name == DB_NAME or name.startswith(DB_NAME + "-")):
            left.append(name)
            continue
        try:
            os.replace(backup / name, home / name)
        except OSError:
            left.append(name)
    for folder in (backup, backup.parent):
        try:
            folder.rmdir()          # only when empty
        except OSError:
            break
    return sorted(left)


def _keep_sent(old: Path, new: Path) -> int:
    """A new database at `new` holding the jobs of `old` that were sent or may have been sent, with their rows -> how many.
    Only the columns both databases have are copied (an older database lacks the newer ones). `old` is only read."""
    Store(new).close()
    if not old.is_file():
        return 0
    con = sqlite3.connect(str(new), isolation_level=None)
    try:
        con.execute("ATTACH DATABASE ? AS old", (str(old),))
        tables = {r[0] for r in con.execute("SELECT name FROM old.sqlite_master WHERE type = 'table'")}
        if not {"jobs", "applications"} <= tables:
            return 0
        con.execute("BEGIN")
        con.execute("CREATE TEMP TABLE kept AS SELECT id FROM old.jobs WHERE state = 'applied_manually' OR id IN "
                    "(SELECT job_id FROM old.applications WHERE status IN (?,?) OR (status = 'FILLED' AND "
                    "substr(note, 1, ?) != ?))", SENT_STATUSES + (len(PRACTICE_NOTE), PRACTICE_NOTE))
        for table, by in COPIED:
            if table not in tables:
                continue
            have = {r[1] for r in con.execute(f"PRAGMA old.table_info({table})")}
            cols = ", ".join(f'"{r[1]}"' for r in con.execute(f"PRAGMA main.table_info({table})") if r[1] in have)
            con.execute(f"INSERT INTO main.{table}({cols}) SELECT {cols} FROM old.{table} WHERE {by} IN (SELECT id FROM kept)")
            top = con.execute(f"SELECT MAX(id) FROM old.{table}").fetchone()[0]
            if top is not None and not con.execute("UPDATE main.sqlite_sequence SET seq = MAX(seq, ?) WHERE name = ?",
                                                    (top, table)).rowcount:
                con.execute("INSERT INTO main.sqlite_sequence(name, seq) VALUES(?, ?)", (table, top))   # ids are never reused
        if "settings" in tables:
            con.execute("INSERT OR REPLACE INTO main.settings(key, value) SELECT key, value FROM old.settings WHERE key IN (%s)"
                        % ",".join("?" * len(KEPT_SETTINGS)), KEPT_SETTINGS)
        n = con.execute("SELECT COUNT(*) FROM main.jobs").fetchone()[0]
        con.execute("COMMIT")
        con.execute("DETACH DATABASE old")
        return int(n)
    finally:
        con.close()
