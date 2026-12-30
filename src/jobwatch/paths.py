"""Where user data lives. Override with JOBWATCH_HOME (tests must always set it to a temp dir). Owner: lead.

Disk hygiene for a long unattended run: sweep_screenshots (old screenshots, folder size cap) and sweep_temp_profiles (throwaway
browser profiles an unattended run could not remove). Both never raise; apply.runner.housekeeping runs them. The screenshot of
each sent application lives in screenshots/sent for SENT_SCREENSHOT_DAYS (sweep_sent_screenshots, run by proof.capture).
"""
from __future__ import annotations

import os
import shutil
import tempfile
import time
from pathlib import Path
from typing import Dict, Iterable, Optional

SCREENSHOT_KEEP_DAYS = 3                 # screenshots not in `keep` live this long
SCREENSHOT_MAX_BYTES = 500 * 1024 * 1024
SCREENSHOT_FRESH_S = 3600                # never deleted while this young (a run may still be writing or showing it)
SENT_SCREENSHOT_DAYS = 60                # screenshots/sent/: one per sent application (proof.py), this long
SENT_SCREENSHOT_MAX_BYTES = 2 * 1024 * 1024 * 1024    # small JPEGs: 60 days at a few hundred a day fit
TEMP_PROFILE_PREFIX = "jobwatch-run-"    # tempfile.mkdtemp prefix of an unattended run's browser profile
TEMP_PROFILE_MAX_AGE_S = 3600
_REPARSE_POINT = 0x400                   # Windows: symlink or junction


def home() -> Path:
    p = Path(os.environ.get("JOBWATCH_HOME", str(Path.home() / ".jobwatch")))
    p.mkdir(parents=True, exist_ok=True)
    return p


def db_path() -> Path:
    return home() / "jobwatch.db"


def profile_path() -> Path:
    return home() / "profile.json"


def answers_path() -> Path:
    return home() / "answers.json"


def ai_path() -> Path:
    """The owner's AI keys (jobwatch.ai.keys); stays in place only on --new-profile --keep-history."""
    return home() / "ai.json"


TRACKER_CSV_NAME = "applications.csv"


def tracker_csv_path() -> Path:
    return home() / TRACKER_CSV_NAME


def logs_dir() -> Path:
    d = home() / "logs"
    d.mkdir(parents=True, exist_ok=True)
    return d


def screenshots_dir() -> Path:
    d = home() / "screenshots"
    d.mkdir(parents=True, exist_ok=True)
    return d


def sent_screenshots_dir() -> Path:
    """screenshots/sent: the one screenshot of each sent application (proof.py). sweep_screenshots never looks inside it;
    sweep_sent_screenshots keeps each file SENT_SCREENSHOT_DAYS."""
    d = screenshots_dir() / "sent"
    d.mkdir(parents=True, exist_ok=True)
    return d


def browser_profile_dir() -> Path:
    d = home() / "browser"
    d.mkdir(parents=True, exist_ok=True)
    return d


def linkedin_profile_dir() -> Path:
    d = home() / "linkedin-browser"
    d.mkdir(parents=True, exist_ok=True)
    return d


def site_profile_dir(name: str) -> Path:
    """jobwatch's own browser profile for one signed-in site (sessions.profile_dir makes `name` a safe folder name)."""
    d = home() / "site-browsers" / name
    d.mkdir(parents=True, exist_ok=True)
    return d


def _gone(p: Path) -> bool:
    try:
        p.unlink()
        return True
    except FileNotFoundError:
        return True
    except OSError:
        return False


def sweep_screenshots(keep: Iterable[str] = (), now: Optional[float] = None, folder: Optional[Path] = None,
                      max_age_s: float = SCREENSHOT_KEEP_DAYS * 86400, max_bytes: int = SCREENSHOT_MAX_BYTES) -> Dict[str, int]:
    """Delete the .png files of the screenshots folder whose names are not in `keep` (the screenshots of jobs that wait for a
    person, were not confirmed or failed) once they are older than max_age_s; then, while the folder holds more than max_bytes,
    the oldest files, those not in `keep` first. A file younger than SCREENSHOT_FRESH_S is never deleted, nor is anything that is
    not a plain file. -> {deleted, freed, left} (bytes). Never raises."""
    out = {"deleted": 0, "freed": 0, "left": 0}
    try:
        d = Path(folder) if folder is not None else home() / "screenshots"
        if not d.is_dir():
            return out
        now = time.time() if now is None else float(now)
        keep = {str(k) for k in keep}
        files = []
        with os.scandir(d) as it:
            for e in it:
                try:
                    if e.name.lower().endswith(".png") and e.is_file(follow_symlinks=False):
                        st = e.stat(follow_symlinks=False)
                        files.append((st.st_mtime, st.st_size, e.name, Path(e.path)))
                except OSError:
                    continue
        files.sort()
        left = []
        for f in files:
            if f[2] not in keep and now - f[0] > max(max_age_s, SCREENSHOT_FRESH_S) and _gone(f[3]):
                out["deleted"] += 1
                out["freed"] += f[1]
            else:
                left.append(f)
        total = sum(f[1] for f in left)
        for kept in (False, True):
            for f in list(left):
                if total <= max_bytes:
                    break
                if (f[2] in keep) != kept or now - f[0] < SCREENSHOT_FRESH_S or not _gone(f[3]):
                    continue
                left.remove(f)
                total -= f[1]
                out["deleted"] += 1
                out["freed"] += f[1]
        out["left"] = total
    except Exception:
        pass
    return out


def sweep_sent_screenshots(now: Optional[float] = None, folder: Optional[Path] = None,
                           max_age_s: float = SENT_SCREENSHOT_DAYS * 86400,
                           max_bytes: int = SENT_SCREENSHOT_MAX_BYTES) -> Dict[str, int]:
    """Delete the plain files of screenshots/sent (or `folder`) older than max_age_s, then the oldest while the folder holds more
    than max_bytes; nothing younger than SCREENSHOT_FRESH_S. -> {deleted, freed, left} (bytes). Never raises."""
    out = {"deleted": 0, "freed": 0, "left": 0}
    try:
        d = Path(folder) if folder is not None else home() / "screenshots" / "sent"
        if not d.is_dir():
            return out
        now = time.time() if now is None else float(now)
        files = []
        with os.scandir(d) as it:
            for e in it:
                try:
                    if e.is_file(follow_symlinks=False):
                        st = e.stat(follow_symlinks=False)
                        files.append((st.st_mtime, st.st_size, Path(e.path)))
                except OSError:
                    continue
        files.sort()
        total = sum(f[1] for f in files)
        for mtime, size, p in files:
            young = now - mtime < SCREENSHOT_FRESH_S
            if not young and (now - mtime > max_age_s or total > max_bytes) and _gone(p):
                total -= size
                out["deleted"] += 1
                out["freed"] += size
        out["left"] = total
    except Exception:
        pass
    return out


def _newest_change(entry: "os.DirEntry") -> float:
    newest = entry.stat(follow_symlinks=False).st_mtime
    try:
        with os.scandir(entry.path) as it:
            for e in it:
                try:
                    newest = max(newest, e.stat(follow_symlinks=False).st_mtime)
                except OSError:
                    continue
    except OSError:
        pass
    return newest


def sweep_temp_profiles(now: Optional[float] = None, skip: Iterable[str] = (), tmp_dir: Optional[str] = None,
                        max_age_s: float = TEMP_PROFILE_MAX_AGE_S) -> int:
    """Remove the throwaway browser profiles of unattended runs: folders named TEMP_PROFILE_PREFIX* directly inside the system
    temp folder (or `tmp_dir`) whose newest entry is older than max_age_s, except those in `skip` (runs still going). Symlinks and
    junctions are never followed or removed; nothing else is touched. Returns how many folders went. Never raises."""
    n = 0
    try:
        base = tmp_dir or tempfile.gettempdir()
        now = time.time() if now is None else float(now)
        skipped = {os.path.normcase(os.path.abspath(str(s))) for s in skip if s}
        with os.scandir(base) as it:
            entries = [e for e in it if e.name.startswith(TEMP_PROFILE_PREFIX)]
        for e in entries:
            try:
                st = e.stat(follow_symlinks=False)
                if e.is_symlink() or not e.is_dir(follow_symlinks=False) or getattr(st, "st_file_attributes", 0) & _REPARSE_POINT:
                    continue
                if os.path.normcase(os.path.abspath(e.path)) in skipped or now - _newest_change(e) < max_age_s:
                    continue
                shutil.rmtree(e.path, ignore_errors=True)
                if not os.path.lexists(e.path):
                    n += 1
            except OSError:
                continue
    except Exception:
        pass
    return n
