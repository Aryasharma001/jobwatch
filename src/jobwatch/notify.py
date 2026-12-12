"""Alerts: an in-memory feed that the browser UI polls (and plays a sound for) plus best-effort OS level notifications.

`notify()` never raises. OS part: Windows beeps + always-on-top popup, macOS afplay/osascript/say, Linux notify-send.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
import time
from collections import deque
from typing import Optional

# Tests (and users who only want the browser tab to make noise) switch this off.
OS_ENABLED = not os.environ.get("JOBWATCH_NO_OS_NOTIFY")

_feed: "deque[dict]" = deque(maxlen=200)
_lock = threading.Lock()
_sound_lock = threading.Lock()
_seq = [0]


def _clean(s, limit=200) -> str:
    return " ".join(str(s).split())[:limit]


def push_alert(title: str, message: str, loud: bool = False, link: str = "", job_id: Optional[int] = None,
               kind: str = "job") -> dict:
    """Add an entry to the feed the browser polls. Returns the entry."""
    with _lock:
        _seq[0] += 1
        entry = {"id": _seq[0], "ts": time.time(), "title": _clean(title), "message": _clean(message, 400),
                 "loud": bool(loud), "link": link or "", "job_id": job_id, "kind": kind}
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


def _win_popup(title: str, msg: str) -> None:
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(0, msg, title, 0x1000 | 0x40 | 0x40000)  # system-modal, info icon, topmost
    except Exception:
        pass


def _win_beeps(loud: bool) -> None:
    try:
        import winsound
        for f in ([880, 1175, 880, 1175, 880, 1175] if loud else [1000]):
            winsound.Beep(f, 280)
    except Exception:
        pass


def _os_alert(title: str, message: str, loud: bool, speak: str) -> None:
    try:
        title, message = _clean(title, 100), _clean(message)
        if os.name == "nt":
            if loud:
                threading.Thread(target=_win_popup, args=(title, message), daemon=True).start()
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
    try:
        entry = push_alert(title, message, loud, link, job_id, kind)
    except Exception:
        entry = {}
    try:
        if os_level and OS_ENABLED:
            threading.Thread(target=_os_alert, args=(title, message, loud, speak), daemon=True).start()
    except Exception:
        pass
    return entry
