"""The hours the owner is usually awake (Settings, Pacing: "I'm usually awake from / to", whole hours of this computer's clock).
Inside them an unattended Greenhouse run that reaches the emailed security-code step keeps its window open for the owner
(runner.GH_HOLD_S); outside them it closes at once and the job waits for Clear checks. Equal hours mean all day; from > to
crosses midnight."""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Optional, Tuple

FROM_KEY, TO_KEY = "awake_from", "awake_to"
DEFAULT = (8, 23)


def _hour(v: Any, default: int) -> int:
    try:
        n = int(v)
    except (TypeError, ValueError):
        return default
    return n if 0 <= n <= 23 and not isinstance(v, bool) else default


def hours(store: Any) -> Tuple[int, int]:
    """(from, to), the defaults when nothing usable is saved. Never raises."""
    try:
        return (_hour(store.get_setting(FROM_KEY, DEFAULT[0]), DEFAULT[0]),
                _hour(store.get_setting(TO_KEY, DEFAULT[1]), DEFAULT[1]))
    except Exception:
        return DEFAULT


def now(store: Any, when: Optional[datetime] = None) -> bool:
    """The owner is usually awake at `when` (default: now). Never raises."""
    start, end = hours(store)
    h = (when or datetime.now()).hour
    if start == end:
        return True
    return start <= h < end if start < end else (h >= start or h < end)


def save(store: Any, start: Any, end: Any) -> Tuple[int, int]:
    """Store both hours; ValueError with a plain sentence (nothing saved) when one is not a whole hour from 0 to 23."""
    out = []
    for v in (start, end):
        try:
            n = int(str(v).strip())
        except (TypeError, ValueError):
            raise ValueError("The awake hours must be whole hours from 0 to 23.") from None
        if not 0 <= n <= 23:
            raise ValueError("The awake hours must be whole hours from 0 to 23.")
        out.append(n)
    store.set_setting(FROM_KEY, out[0])
    store.set_setting(TO_KEY, out[1])
    return out[0], out[1]


def period(store: Any, when: Optional[datetime] = None) -> str:
    """Which awake period `when` belongs to ("<first day>@<from hour>"): one key per stretch of awake hours, so something done
    once per period can be told apart from the next day's. Never raises."""
    start, end = hours(store)
    when = when or datetime.now()
    day = when.date() - timedelta(days=1) if start > end and when.hour < end else when.date()
    return "%s@%d" % (day.isoformat(), start)


FOLLOW_UP_KEY = "awake_follow_up"


def follow_up_on(store: Any) -> bool:
    """The owner turned on (Settings, Advanced) the awake-hours window for Greenhouse's emailed code: off by default.
    Never raises."""
    try:
        return store.get_setting(FOLLOW_UP_KEY, False) is True
    except Exception:
        return False


def set_follow_up(store: Any, on: bool) -> bool:
    store.set_setting(FOLLOW_UP_KEY, bool(on))
    return bool(on)
