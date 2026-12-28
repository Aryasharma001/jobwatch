"""One jobwatch per data folder: an operating-system lock on JOBWATCH_HOME/jobwatch.lock held for the whole life of the process.

The lock is released by the operating system when the process ends in any way (a crash included), so a stale lock file never
blocks a start. Windows: msvcrt.locking on one byte at LOCK_OFFSET, past the text, so another process can still read the file
(Windows byte locks are mandatory). Elsewhere: fcntl.flock on the whole file. The file holds {"pid", "port"} as JSON: the port
is written once the web page is listening (record), so a second start can say where the first one is (holder).
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Callable, Optional

LOCK_NAME = "jobwatch.lock"
LOCK_OFFSET = 1 << 16
_HELD: set = set()           # the lock files this process holds (held_here)


def _lock_posix(fd: int) -> None:
    import fcntl
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


def _unlock_posix(fd: int) -> None:
    import fcntl
    fcntl.flock(fd, fcntl.LOCK_UN)


def _lock_windows(fd: int) -> None:
    import msvcrt
    os.lseek(fd, LOCK_OFFSET, os.SEEK_SET)
    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)


def _unlock_windows(fd: int) -> None:
    import msvcrt
    os.lseek(fd, LOCK_OFFSET, os.SEEK_SET)
    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)


def _platform_locks(windows: Optional[bool] = None):
    if os.name == "nt" if windows is None else windows:
        return _lock_windows, _unlock_windows
    return _lock_posix, _unlock_posix


class InstanceLock:
    """acquire() -> True when this process is now the only jobwatch on `home`; False when another one holds it."""

    def __init__(self, home, *, windows: Optional[bool] = None, lock: Optional[Callable[[int], None]] = None,
                 unlock: Optional[Callable[[int], None]] = None):
        self.path = Path(home) / LOCK_NAME
        default_lock, default_unlock = _platform_locks(windows)
        self._lock, self._unlock = lock or default_lock, unlock or default_unlock
        self._fd: Optional[int] = None

    def acquire(self) -> bool:
        fd = os.open(str(self.path), os.O_RDWR | os.O_CREAT, 0o644)
        try:
            self._lock(fd)
        except OSError:
            os.close(fd)
            return False
        self._fd = fd
        _HELD.add(str(self.path.resolve()))
        self._write({"pid": os.getpid(), "port": None})
        return True

    def record(self, port: int) -> None:
        """Write the port the web page listens on, for a second start to report."""
        if self._fd is not None:
            self._write({"pid": os.getpid(), "port": int(port)})

    def release(self) -> None:
        if self._fd is None:
            return
        fd, self._fd = self._fd, None
        _HELD.discard(str(self.path.resolve()))
        try:
            os.ftruncate(fd, 0)
            self._unlock(fd)
        except OSError:
            pass
        finally:
            os.close(fd)

    def _write(self, data: dict) -> None:
        try:
            os.ftruncate(self._fd, 0)
            os.lseek(self._fd, 0, os.SEEK_SET)
            os.write(self._fd, json.dumps(data).encode("utf-8"))
        except OSError:
            pass


def held_here(home) -> bool:
    """This process holds the lock on `home`: no other jobwatch can own that data folder (or its port) now."""
    try:
        return str((Path(home) / LOCK_NAME).resolve()) in _HELD
    except OSError:
        return False


def holder(home) -> dict:
    """{"pid", "port"} written by the jobwatch that holds the lock on `home` ({} when unknown or unreadable)."""
    try:
        data = json.loads((Path(home) / LOCK_NAME).read_text(encoding="utf-8") or "{}")
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}
