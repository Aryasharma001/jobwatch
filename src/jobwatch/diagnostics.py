"""Diagnostics: a rotating plain-text log file and the text behind a "Copy diagnostics" button. Standard library only.

log_line(level, message) receives what Store.log_event keeps: warn, alert and error always, info unless it is a per-field progress
line of a form fill (is_progress). log_exception(where, exc) adds a traceback for a broad `except` around the apply path. The file
is paths.home()/logs/jobwatch.log, 1 MB x 5 files, opened only while a line is written (a spreadsheet or a second process never
finds it locked for long). Before anything is written or copied, e-mail addresses, phone numbers, the user's home folder and
document file names (resumes) are replaced (scrub). Nothing here ever raises.
"""
from __future__ import annotations

import json
import logging
import logging.handlers
import os
import platform
import re
import sys
import threading
import traceback
from pathlib import Path
from typing import Any, Iterable, List, Optional

from . import paths

LOG_NAME = "jobwatch.log"
MAX_BYTES = 1_000_000
BACKUPS = 5
BUNDLE_EVENTS = 100
_PROGRESS_RX = re.compile(r"^(filled '|answered '|ticked '|opening https?://|opened the application form at |"
                          r"filled \d+/\d+ fields)")
_EMAIL_RX = re.compile(r"[\w.+%-]+(?:@|%40)[\w-]+(?:\.[\w-]+)+", re.I)
_PHONE_RX = re.compile(r"(?<![\w/=&?#.:-])\+?\(?\d[\d ().-]{7,}\d(?![\w/])")
_PHONE_KEY_RX = re.compile(r"(?<![a-z])((?:phone|mobile|tel|telephone|cell)(?:[_ -]?(?:number|no))?[\"']?\s*[=:]\s*[\"']?)"
                           r"(?:\+|%2B)?[\d ().%-]{6,}\d", re.I)
_DATE_RX = re.compile(r"\d{4}-\d{2}-\d{2}|\d{1,2}:\d{2}")
_USER_DIR_RX = re.compile(r"([A-Za-z]:[\\/]+Users[\\/]+|/Users/|/home/)([^\\/'\"\n<>]+?(?=[\\/])|[^\\/\s'\"]+)", re.I)
_DOC_EXT = r"\.(?:pdf|docx?|rtf|odt|pages)\b"
_QUOTED_DOC_RX = re.compile(r"(['\"])[^'\"\n]*?" + _DOC_EXT + r"\1", re.I)
_PATH_DOC_RX = re.compile(r"(?<=[/\\])[^/\\'\"<>\n]+?" + _DOC_EXT, re.I)
_DOC_RX = re.compile(r"[^\s/\\'\"<>()]+" + _DOC_EXT, re.I)
_PRIVATE_TTL_S = 30.0
_private_cache: dict = {"at": None, "home": None, "values": []}
_SECRET_KEY_RX = re.compile(r"token|code|secret|key|hash|pair|origin|cookie|password|email|phone|name|resume|path|lead", re.I)
_lock = threading.Lock()
_handler: dict = {"path": None, "h": None}


def is_progress(level: str, message: str) -> bool:
    """True for an info line that only reports one step of filling a form ("filled 'Email' (...)", "opening https://...")."""
    return level == "info" and bool(_PROGRESS_RX.match(str(message)))


def _phone(m: "re.Match") -> str:
    s = m.group(0)
    digits = sum(c.isdigit() for c in s)
    enough = digits >= (8 if s.startswith("+") else 10)
    return "<phone>" if enough and digits <= 15 and not _DATE_RX.search(s) else s


def _value_rx(v: str) -> str:
    """`v` as a whole token: no word character may touch either end that is itself a word character."""
    return (r"(?<!\w)" if v[0].isalnum() or v[0] == "_" else "") + re.escape(v) + (r"(?!\w)" if v[-1].isalnum() or v[-1] == "_"
                                                                                  else "")


def scrub(text: Any, extra: Iterable[str] = ()) -> str:
    """`text` without e-mail addresses (also percent-encoded), phone numbers (also after phone=, mobile: ...), the user's home
    folder or user name in a path, document file names (quoted or after a folder, spaces included) and the literal values in
    `extra` (the person's own name, e-mail, phone, resume path): each as a whole token only (case-insensitive), so a name inside
    another word stays; a value of two characters only after "=" or ":" (key=value); one character never."""
    s = _EMAIL_RX.sub("<email>", str(text))
    for v in sorted({str(x).strip() for x in extra if x and len(str(x).strip()) >= 2}, key=len, reverse=True):
        if len(v) >= 3:
            s = re.sub(_value_rx(v), "<private>", s, flags=re.I)
        else:
            s = re.sub(r"([=:]\s*[\"']?)" + _value_rx(v), lambda m: m.group(1) + "<private>", s, flags=re.I)
    home = str(Path.home())
    if len(home) > 3:
        s = re.sub(re.escape(home), "~", s, flags=re.I)
        s = re.sub(re.escape(home.replace("\\", "/")), "~", s, flags=re.I)
    s = _USER_DIR_RX.sub(lambda m: m.group(1) + "<user>", s)
    s = _QUOTED_DOC_RX.sub(lambda m: m.group(1) + "<file>" + m.group(1), s)
    s = _PATH_DOC_RX.sub("<file>", s)
    s = _DOC_RX.sub("<file>", s)
    s = _PHONE_KEY_RX.sub(lambda m: m.group(1) + "<phone>", s)
    return _PHONE_RX.sub(_phone, s)


class _Handler(logging.handlers.RotatingFileHandler):
    """Closes the file after every line, so it is never held open between events (Windows locks open files)."""

    def emit(self, record: logging.LogRecord) -> None:
        try:
            super().emit(record)
        finally:
            if self.stream is not None:
                try:
                    self.stream.close()
                except Exception:
                    pass
                self.stream = None  # type: ignore[assignment]

    def handleError(self, record: logging.LogRecord) -> None:
        pass


def log_path(folder: Optional[Path] = None) -> Path:
    """The log file: <folder>/logs/jobwatch.log, folder defaulting to paths.home() (the database's folder)."""
    return Path(folder if folder is not None else paths.home()) / "logs" / LOG_NAME


def _get_handler(folder: Optional[Path] = None):
    p = log_path(folder)
    with _lock:
        if _handler["path"] != p:
            p.parent.mkdir(parents=True, exist_ok=True)
            h = _Handler(str(p), maxBytes=MAX_BYTES, backupCount=BACKUPS, encoding="utf-8", delay=True)
            h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%Y-%m-%d %H:%M:%S"))
            _handler.update(path=p, h=h)
        return _handler["h"]


def _write(level: str, text: str, folder: Optional[Path] = None) -> None:
    try:
        h = _get_handler(folder)
        rec = logging.LogRecord("jobwatch", logging.INFO, "", 0, text, None, None)
        rec.levelname = str(level or "info").upper()[:8]
        h.handle(rec)
    except Exception:
        pass


def log_line(level: str, message: Any, folder: Optional[Path] = None) -> None:
    """One event in the log file under `folder` (default paths.home()): warn, alert, error; info unless is_progress."""
    try:
        if is_progress(level, str(message)):
            return
        _write(level, scrub(" ".join(str(message).split())[:2000], _private_cached()), folder)
    except Exception:
        pass


def log_exception(where: str, exc: BaseException) -> None:
    """A caught exception with its traceback, for a broad `except` around the apply path: `where` is a short place name such as
    "apply job" or "scheduler". Never raises."""
    try:
        tb = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))[-8000:]
        _write("error", scrub(f"{where}: {type(exc).__name__}: {str(exc)[:300]}\n{tb}".rstrip(), _private_cached()))
    except Exception:
        pass


# ------------------------------------------------------------------------------------------------------------- bundle
def _private_values() -> List[str]:
    """The person's own values from the answers bank (name, e-mail, phone, links, resume paths) and the saved AI keys and
    account ids, to blank out of the bundle and the log file."""
    out: List[str] = []
    try:
        from .apply import answers as _answers
        a = _answers.load_answers() or {}
        for k in ("first_name", "last_name", "email", "phone", "linkedin", "github", "website", "resume_path",
                  "cover_letter_path", "current_company"):
            v = a.get(k)
            if isinstance(v, str) and v.strip():
                out.append(v.strip())
                if k.endswith("_path"):
                    out.append(os.path.basename(v.strip()))
        for v in a.get("resume_variants") or []:
            if isinstance(v, dict) and isinstance(v.get("path"), str):
                out += [v["path"], os.path.basename(v["path"])]
        full = " ".join(str(a.get(k) or "").strip() for k in ("first_name", "last_name")).strip()
        if " " in full:
            out.append(full)
    except Exception:
        pass
    try:
        from .ai import keys as _ai_keys
        out += _ai_keys.secrets()          # the AI keys, should one ever reach a message
    except Exception:
        pass
    return out


def _private_cached() -> List[str]:
    """_private_values, read at most every _PRIVATE_TTL_S seconds per home folder (the log file gets them on every line)."""
    try:
        import time
        home, now = str(paths.home()), time.monotonic()
        c = _private_cache
        if c["home"] != home or c["at"] is None or now - c["at"] > _PRIVATE_TTL_S:
            c.update(home=home, at=now, values=[])       # a read that logs never recurses into another read
            c["values"] = _private_values()
        return list(c["values"])
    except Exception:
        return []


def _safe_settings(store) -> List[str]:
    """Settings whose values are numbers or true/false and whose names say nothing private: no tokens, codes or names."""
    lines = []
    try:
        with store._lock:
            rows = store._conn.execute("SELECT key, value FROM settings ORDER BY key").fetchall()
        for r in rows:
            key = str(r[0])
            if _SECRET_KEY_RX.search(key):
                continue
            try:
                v = json.loads(r[1])
            except ValueError:
                continue
            if isinstance(v, (bool, int, float)) or v is None:
                lines.append(f"{key} = {json.dumps(v)}")
    except Exception:
        return ["(settings could not be read)"]
    return lines


def bundle(store) -> str:
    """Plain text for a "Copy diagnostics" button: versions, platform, settings without personal data (numbers and on/off
    values only), the last BUNDLE_EVENTS events, counts and the apply queue state. Scrubbed (scrub) with the person's own values
    from the answers bank. Never raises."""
    try:
        return _bundle(store)
    except Exception as e:
        return f"jobwatch diagnostics\n(could not be read: {type(e).__name__})"


def _bundle(store) -> str:
    private = _private_values()
    out = ["jobwatch diagnostics"]

    def section(title: str, lines: Iterable[str]) -> None:
        out.append("")
        out.append(f"== {title}")
        out.extend(lines)

    try:
        from . import __version__
    except Exception:
        __version__ = "?"
    try:
        import importlib.util
        pw = "installed" if importlib.util.find_spec("playwright") else "not installed"
    except Exception:
        pw = "unknown"
    section("versions", [f"jobwatch {__version__}", f"python {sys.version.split()[0]} ({platform.python_implementation()})",
                         f"platform {platform.platform()}", f"playwright {pw}"])
    section("settings", _safe_settings(store))
    try:
        st = store.stats()
        try:
            from . import counts
            day = counts.today_counts(store)
            today = [f"applications this cap day (since {day['since'][:16].replace('T', ' ')}) {day['applied']} of {day['cap']}",
                     f"this cap day by outcome {_dumps({k: n for k, n in day['buckets'].items() if n})}"]
        except Exception as e:
            today = [f"applications this cap day (could not be read: {type(e).__name__})"]
        section("counts", [f"jobs {st.get('total', 0)} ({st.get('total_visible', 0)} shown)",
                           f"applications by latest status {_dumps(st.get('applications_by_status', {}))}"] + today
                + [f"companies {st.get('companies', 0)}"])
    except Exception as e:
        section("counts", [f"(could not be read: {type(e).__name__})"])
    try:
        from .applyqueue import APPLY
        s = APPLY.status()
        lines = [f"running {s.get('running', 0)}, waiting {s.get('queued', 0)}"]
        for lane, v in sorted((s.get("lanes") or {}).items()):
            lines.append(f"{lane}: running {v.get('running', 0)}, queued {v.get('queued', 0)}"
                         + (f", hold: {v['hold']}" if v.get("hold") else ""))
            for b in v.get("breakers") or []:
                lines.append(f"  paused: {b.get('text', '')}")
        section("apply queue", lines)
    except Exception as e:
        section("apply queue", [f"(could not be read: {type(e).__name__})"])
    try:
        from .apply import runner
        section("browser runs", [f"left running after the watchdog gave up: {len(runner.abandoned_runs())}"])
    except Exception:
        pass
    try:
        from . import notify
        section("alerts", [_dumps(notify.limit_stats())])
    except Exception:
        pass
    try:
        ev = store.recent_events(BUNDLE_EVENTS)
        section(f"last {BUNDLE_EVENTS} events (newest first)",
                [f"{e['time']} {str(e['level']).upper()} {' '.join(str(e['message']).split())}" for e in ev])
    except Exception as e:
        section("events", [f"(could not be read: {type(e).__name__})"])
    section("log file", [str(log_path(Path(store.path).parent) if getattr(store, "path", None) else log_path())])
    return scrub("\n".join(out), private)


def _dumps(v: Any) -> str:
    try:
        return json.dumps(v, sort_keys=True, default=str)
    except Exception:
        return str(v)
