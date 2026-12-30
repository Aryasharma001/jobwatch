"""Alerts: an in-memory feed that the browser UI polls (and plays a sound for) plus best-effort OS level notifications.

`notify()` never raises. OS part: Windows beeps + always-on-top popup, macOS afplay/osascript/say, Linux notify-send.
Every alert goes to the feed. OS alerts are limited: at most LOUD_LIMIT loud ones (sound and popup) per LOUD_WINDOW_S, then the
rest are counted and sent as one summary at most every SUMMARY_EVERY_S; on Windows only one popup is open at a time; quiet mode
(set_quiet) keeps everything in the feed only, and when it ends one summary ("N alerts arrived while alerts were quiet since
HH:MM: ...") goes to the feed and as an OS alert. Loud alerts are new strong matches and new roles at dream companies. The feed
keeps the newest FEED_MAX alerts (the oldest go first).

Opening what an alert mentions: a feed entry's `pop` is true when the alert is one to show outside the page (loud, meant for
the OS, not in quiet mode); a jobwatch page that shows alerts as Chrome notifications shows those. Once serve_at() knows the
server's port, the Windows popup asks "Open in jobwatch?" and Yes opens the alert's page; while such a page is connected the
popup is left out (the sound stays). A summary alert's jobs carry its told_key(); its link is told_link(key).
"""
from __future__ import annotations

import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
import webbrowser
from collections import deque
from datetime import datetime
from typing import Callable, Optional

# Tests (and users who only want the browser tab to make noise) switch this off.
OS_ENABLED = not os.environ.get("JOBWATCH_NO_OS_NOTIFY")

FEED_MAX = 1000
_feed: "deque[dict]" = deque(maxlen=FEED_MAX)
_lock = threading.Lock()
_sound_lock = threading.Lock()
_seq = [0]

LOUD_LIMIT = 3
LOUD_WINDOW_S = 600.0
SUMMARY_EVERY_S = 900.0
_clock = time.time
_limits_lock = threading.Lock()
_popup_lock = threading.Lock()      # held while a Windows popup is on screen
_state: dict = {}
_server: dict = {"port": None, "pages": None}
_TOLD = re.compile(r"(\d{14})[0-9a-f]{4}")
IDYES = 6


def serve_at(port: int, pages: Optional[Callable[[], bool]] = None) -> None:
    """The port the jobwatch page is served on (0 = none) and `pages()`: is a jobwatch page that shows alerts as Chrome
    notifications connected (web/events.Hub.notifying)."""
    _server.update(port=int(port) if port else None, pages=pages)


def page_shows_alerts() -> bool:
    try:
        return bool(_server["pages"] and _server["pages"]())
    except Exception:
        return False


def page_url(link: str = "", job_id: Optional[int] = None) -> str:
    """http://127.0.0.1:<port><link> for a local link (else the job's page, else Jobs); "" while the port is not known."""
    if not _server["port"]:
        return ""
    if not (link.startswith("/") and not link.startswith(("//", "/\\"))):
        link = "/job/%s" % job_id if isinstance(job_id, int) and job_id > 0 else "/"
    return "http://127.0.0.1:%d%s" % (_server["port"], link)


def told_key(now: Optional[float] = None) -> str:
    """A new key for one summary alert: its local time (YYYYMMDDHHMMSS) and 4 random hex digits."""
    return time.strftime("%Y%m%d%H%M%S", time.localtime(time.time() if now is None else now)) + secrets.token_hex(2)


def told_time(key) -> Optional[datetime]:
    """The local time a told_key was made, None for anything that is not one."""
    m = _TOLD.fullmatch(key) if isinstance(key, str) else None
    try:
        return datetime.strptime(m.group(1), "%Y%m%d%H%M%S") if m else None
    except ValueError:
        return None


def told_link(key: str) -> str:
    """The Jobs page listing exactly the jobs a summary alert told about ("/" without a key)."""
    return "/?told=" + key if key else "/"


def reset_limits() -> None:
    """Forget the rate-limit history, held alerts and counters (quiet mode included)."""
    with _limits_lock:
        t = _state.get("timer")
        if t is not None:
            try:
                t.cancel()
            except Exception:
                pass
        _state.update(quiet=False, loud_at=deque(), held=0, held_since=0.0, last_summary=None, timer=None,
                      popups_skipped=0, quiet_skipped=0, summaries=0, quiet_since=0.0, missed=0, missed_loud=0,
                      quiet_summaries=0)


reset_limits()


def set_quiet(on: bool) -> None:
    """Quiet mode: no sound and no popup, alerts go to the feed only. When it ends and alerts arrived meanwhile,
    one summary of them (quiet_summary_text) goes to the feed and, when OS alerts are on, as
    one OS alert (loud when one of them was loud)."""
    with _limits_lock:
        was = bool(_state["quiet"])
        _state["quiet"] = bool(on)
        if on and not was:
            _state.update(quiet_since=_clock(), missed=0, missed_loud=0)
        due = was and not on and _state["missed"] > 0
        n, loud, since = _state["missed"], _state["missed_loud"], _state["quiet_since"]
        if due:
            _state.update(missed=0, missed_loud=0)
            _state["quiet_summaries"] += 1
    if due:
        try:
            text = quiet_summary_text(n, loud, since)
            push_alert("jobwatch: alerts while quiet", text, bool(loud), "/" if loud else "", None, "quiet_summary",
                       pop=bool(loud))
            if OS_ENABLED:                      # one alert that stands for many: not held back by the loud limit
                with _limits_lock:
                    _state["loud_at"].append(_clock())
                _spawn(_os_alert, *_os_args("jobwatch: alerts while quiet", text, bool(loud), "", page_url("/")))
        except Exception:
            pass


def quiet_summary_text(n: int, loud: int, since: float) -> str:
    """The quiet-mode summary: "N alerts arrived while alerts were quiet since HH:MM: M are new strong matches or dream company
    roles. Every one is in jobwatch's alert list." """
    at = time.strftime("%H:%M", time.localtime(since)) if since else "they were turned quiet"
    head = ("1 alert arrived" if n == 1 else f"{n} alerts arrived") + f" while alerts were quiet since {at}"
    if loud >= n:
        about = ": it is a new strong match or dream company role" if n == 1 else (
            ": all are new strong matches or dream company roles")
    else:
        about = f": {loud} {'is a' if loud == 1 else 'are'} new strong match{'' if loud == 1 else 'es'} or dream company " \
                f"role{'' if loud == 1 else 's'}" if loud else ""
    return head + about + ". Every one is in jobwatch's alert list."


def is_quiet() -> bool:
    with _limits_lock:
        return bool(_state["quiet"])


def limit_stats() -> dict:
    """{quiet, held (loud alerts waiting for the next summary), popups_skipped, quiet_skipped, summaries}."""
    with _limits_lock:
        return {k: _state[k] for k in ("quiet", "held", "popups_skipped", "quiet_skipped", "summaries", "missed",
                                       "quiet_summaries")}


def _clean(s, limit=200) -> str:
    return " ".join(str(s).split())[:limit]


def push_alert(title: str, message: str, loud: bool = False, link: str = "", job_id: Optional[int] = None,
               kind: str = "job", pop: bool = False) -> dict:
    """Add an entry to the feed the browser polls. Returns the entry."""
    with _lock:
        _seq[0] += 1
        entry = {"id": _seq[0], "ts": time.time(), "title": _clean(title), "message": _clean(message, 400),
                 "loud": bool(loud), "link": link or "", "job_id": job_id, "kind": kind, "pop": bool(pop)}
        _feed.append(entry)
    return entry


def alerts_since(after: int = 0, limit: int = 50) -> list:
    with _lock:
        out = [dict(e) for e in _feed if e["id"] > after]
    return out[-limit:]


def latest_id() -> int:
    with _lock:
        return _seq[0]


def clear_feed() -> None:
    with _lock:
        _feed.clear()


# ---------------------------------------------------------------------------------------------- OS level
def _run(cmd) -> None:
    subprocess.run(cmd, check=False, timeout=30, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _win_popup(title: str, msg: str, url: str = "") -> None:
    """With `url`: "Open in jobwatch?" with Yes and No, and Yes opens it in the browser. Without: OK only."""
    try:
        import ctypes
        text, buttons = (msg + "\n\nOpen in jobwatch?", 0x4) if url else (msg, 0)
        answer = ctypes.windll.user32.MessageBoxW(0, text, title, 0x1000 | 0x40 | 0x40000 | buttons)  # system-modal, topmost
        if url and answer == IDYES:
            webbrowser.open(url)
    except Exception:
        pass


def _win_beeps(loud: bool) -> None:
    try:
        import winsound
        for f in ([880, 1175, 880, 1175, 880, 1175] if loud else [1000]):
            winsound.Beep(f, 280)
    except Exception:
        pass


def _popup_once(title: str, msg: str, *url: str) -> None:
    try:
        _win_popup(title, msg, *url)
    finally:
        _popup_lock.release()


def _os_args(title: str, message: str, loud: bool, speak: str, url: str) -> tuple:
    """_os_alert's arguments; the url only when there is one."""
    return (title, message, loud, speak) + ((url,) if url else ())


def _os_alert(title: str, message: str, loud: bool, speak: str, url: str = "") -> None:
    try:
        title, message = _clean(title, 100), _clean(message)
        if os.name == "nt":
            if loud and not page_shows_alerts():             # a jobwatch page shows it as a Chrome notification instead
                if _popup_lock.acquire(blocking=False):      # never a second popup while one waits for a click
                    try:
                        threading.Thread(target=_popup_once, args=(title, message) + ((url,) if url else ()),
                                         daemon=True).start()
                    except Exception:
                        _popup_lock.release()
                else:
                    with _limits_lock:
                        _state["popups_skipped"] += 1
            with _sound_lock:
                _win_beeps(loud)
        elif sys.platform == "darwin":
            q = lambda s: s.replace("\\", " ").replace('"', "'")  # noqa: E731
            _run(["osascript", "-e", f'display notification "{q(message)}" with title "{q(title)}"'])
            with _sound_lock:
                snd = "/System/Library/Sounds/%s.aiff" % ("Sosumi" if loud else "Glass")
                for _ in range(3 if loud else 1):
                    _run(["afplay", snd])
                if loud and speak:
                    _run(["say", _clean(speak, 80)])
        else:
            if shutil.which("notify-send"):
                _run(["notify-send", title, message])
            with _sound_lock:
                for _ in range(3 if loud else 1):
                    print("\a", end="", flush=True)
                    time.sleep(0.4)
    except Exception:
        pass


def notify(title: str, message: str, loud: bool = True, speak: str = "", link: str = "",
           job_id: Optional[int] = None, os_level: bool = True, kind: str = "job") -> dict:
    """Push to the browser feed and fire the OS notification (in a thread, so callers never wait). Never raises."""
    quiet = False
    try:
        with _limits_lock:
            quiet = bool(_state["quiet"])
            if os_level and quiet:
                _state["missed"] += 1
                _state["missed_loud"] += 1 if loud else 0
    except Exception:
        pass
    try:
        entry = push_alert(title, message, loud, link, job_id, kind, pop=bool(loud and os_level and not quiet))
    except Exception:
        entry = {}
    try:
        if os_level and OS_ENABLED:
            _route(title, message, loud, speak, page_url(link or "", job_id))
    except Exception:
        pass
    return entry


def _spawn(fn, *args) -> None:
    threading.Thread(target=fn, args=args, daemon=True).start()


def _schedule(delay: float, fn):
    t = threading.Timer(max(0.0, delay), fn)
    t.daemon = True
    t.start()
    return t


def _route(title: str, message: str, loud: bool, speak: str, url: str = "") -> None:
    """Send one OS alert now, hold it for the next summary (loud alerts over the limit), or drop it (quiet mode)."""
    now = _clock()
    with _limits_lock:
        if _state["quiet"]:
            _state["quiet_skipped"] += 1
            return
        if loud:
            q = _state["loud_at"]
            while q and now - q[0] >= LOUD_WINDOW_S:
                q.popleft()
            last = _state["last_summary"]
            coalescing = _state["held"] > 0 or (last is not None and now - last < SUMMARY_EVERY_S)
            if coalescing or len(q) >= LOUD_LIMIT:
                if not _state["held"]:
                    _state["held_since"] = now
                _state["held"] += 1
                if _state["timer"] is None:
                    due = max(q[0] + LOUD_WINDOW_S if len(q) >= LOUD_LIMIT else now,
                              last + SUMMARY_EVERY_S if last is not None else now)
                    _state["timer"] = _schedule(due - now, _send_summary)
                return
            q.append(now)
    _spawn(_os_alert, *_os_args(title, message, loud, speak, url))


def _send_summary() -> None:
    """The one loud alert that stands for every loud alert held since the last one."""
    with _limits_lock:
        _state["timer"] = None
        n, since = _state["held"], _state["held_since"]
        _state["held"] = 0
        if not n:
            return
        if _state["quiet"] or not OS_ENABLED:
            _state["quiet_skipped"] += 1
            if _state["quiet"]:                 # told in the summary when quiet mode ends
                _state["missed"] += n
                _state["missed_loud"] += n
            return
        now = _clock()
        _state["last_summary"] = now
        _state["loud_at"].append(now)
        _state["summaries"] += 1
    try:
        at = time.strftime("%H:%M", time.localtime(since))
        what = "1 more new job" if n == 1 else f"{n} more new jobs"
        _spawn(_os_alert, *_os_args("jobwatch: new jobs", f"{what} since {at}. They are at the top of your jobs in jobwatch.",
                                    True, "New jobs.", page_url("/")))
    except Exception:
        pass
