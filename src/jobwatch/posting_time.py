"""Posting time: one normaliser for every date a job board hands us, plus the shared recency decay and sort key.

Standard library only and free of jobwatch imports, so sources, matching, db and engine can all depend on it.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone, tzinfo
from email.utils import parsedate_to_datetime
from typing import Any, Optional

EXACT, DATE_ONLY, INFERRED, UNKNOWN = "exact", "date_only", "inferred", "unknown"
CONFIDENCES = (EXACT, DATE_ONLY, INFERRED, UNKNOWN)
RECENCY_WINDOW_DAYS = 30
UNKNOWN_RECENCY = 0.3
FUTURE_SKEW = timedelta(days=1)
MAX_AGE = timedelta(days=5 * 365 + 1)
_FLOOR = datetime(2000, 1, 1, tzinfo=timezone.utc)


@dataclass(frozen=True)
class PostedTime:
    dt: Optional[datetime]
    confidence: str


_UNKNOWN = PostedTime(None, UNKNOWN)

_EPOCH_RX = re.compile(r"\d{9,13}(\.\d+)?")
_DATE_RX = re.compile(r"(\d{4})-(\d{2})-(\d{2})")
_ISO_RX = re.compile(r"(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})(?::(\d{2})(?:[.,](\d+))?)?\s*(Z|UTC|GMT|[+-]\d{2}(?::?\d{2})?)?",
                     re.I)
_LONG_FORMATS = ("%B %d, %Y", "%b %d, %Y", "%B %d %Y", "%b %d %Y", "%d %B %Y", "%d %b %Y", "%b. %d, %Y")
_UNITS = {"sec": 1, "second": 1, "min": 60, "minute": 60, "hr": 3600, "hour": 3600, "day": 86400, "week": 7 * 86400,
          "wk": 7 * 86400, "month": 30 * 86400, "mo": 30 * 86400, "year": 365 * 86400, "yr": 365 * 86400}
_REL_RX = re.compile(r"\b(\d+|an?|one)\s*\+?\s*(seconds?|secs?|minutes?|mins?|hours?|hrs?|days?|weeks?|wks?|months?|mos?|years?|yrs?)"
                     r"\.?\s+ago\b")
_JUST_NOW_RX = re.compile(r"\b(just now|moments? ago|a few (seconds|minutes) ago|today)\b")


def _utc(dt: datetime, source_tz: Optional[tzinfo] = None) -> datetime:
    if dt.tzinfo is None or dt.tzinfo.utcoffset(dt) is None:
        dt = dt.replace(tzinfo=source_tz or timezone.utc)
    return dt.astimezone(timezone.utc)


def _epoch(n: float) -> PostedTime:
    if n != n or n <= 0:
        return _UNKNOWN
    if n > 1e11:
        n /= 1000.0
    return PostedTime(datetime.fromtimestamp(n, tz=timezone.utc), EXACT)


def _midnight(y: int, m: int, d: int) -> PostedTime:
    return PostedTime(datetime(y, m, d, tzinfo=timezone.utc), DATE_ONLY)


def _iso(m, source_tz: Optional[tzinfo]) -> PostedTime:
    y, mo, d, hh, mm, ss, frac, zone = m.groups()
    dt = datetime(int(y), int(mo), int(d), int(hh), int(mm), int(ss or 0), int((frac or "0")[:6].ljust(6, "0")))
    if not zone:
        return PostedTime(_utc(dt, source_tz), EXACT)
    z = zone.upper()
    if z in ("Z", "UTC", "GMT"):
        return PostedTime(dt.replace(tzinfo=timezone.utc), EXACT)
    digits = z[1:].replace(":", "")
    offset = timedelta(hours=int(digits[:2]), minutes=int(digits[2:4] or 0))
    return PostedTime(_utc(dt.replace(tzinfo=timezone(-offset if z[0] == "-" else offset))), EXACT)


def _relative(t: str, now: datetime) -> Optional[PostedTime]:
    low = re.sub(r"\s+", " ", t.lower())
    m = _REL_RX.search(low)
    if m:
        qty = 1 if m.group(1) in ("a", "an", "one") else int(m.group(1))
        return PostedTime(now - timedelta(seconds=qty * _UNITS[m.group(2).rstrip("s")]), INFERRED)
    if "yesterday" in low:
        return PostedTime(now - timedelta(days=1), INFERRED)
    if _JUST_NOW_RX.search(low):
        return PostedTime(now, INFERRED)
    return None


def _parse_text(s: str, now: datetime, source_tz: Optional[tzinfo]) -> PostedTime:
    if _EPOCH_RX.fullmatch(s):
        return _epoch(float(s))
    m = _ISO_RX.fullmatch(s)
    if m:
        return _iso(m, source_tz)
    m = _DATE_RX.fullmatch(s)
    if m:
        return _midnight(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    one_space = re.sub(r"\s+", " ", s)
    for fmt in _LONG_FORMATS:
        try:
            d = datetime.strptime(one_space, fmt)
        except ValueError:
            continue
        return _midnight(d.year, d.month, d.day)
    rel = _relative(s, now)
    if rel is not None:
        return rel
    try:
        d = parsedate_to_datetime(one_space)
    except (TypeError, ValueError, IndexError):
        d = None
    if d is not None:
        return PostedTime(_utc(d, source_tz), EXACT)
    m = _ISO_RX.match(s)
    if m:
        return _iso(m, source_tz)
    m = _DATE_RX.match(s)
    if m:
        return _midnight(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    return _UNKNOWN


def _parse(value: Any, now: datetime, source_tz: Optional[tzinfo]) -> PostedTime:
    if value is None or isinstance(value, bool):
        return _UNKNOWN
    if isinstance(value, PostedTime):
        return value
    if isinstance(value, datetime):
        return PostedTime(_utc(value, source_tz), EXACT)
    if isinstance(value, date):
        return _midnight(value.year, value.month, value.day)
    if isinstance(value, (int, float)):
        return _epoch(float(value))
    if isinstance(value, str):
        s = value.strip()
        return _parse_text(s, now, source_tz) if s else _UNKNOWN
    return _UNKNOWN


def _clamp(pt: PostedTime, now: datetime) -> PostedTime:
    if pt.dt is None:
        return _UNKNOWN
    if pt.dt > now + FUTURE_SKEW or pt.dt < _FLOOR or pt.dt < now - MAX_AGE:
        return _UNKNOWN
    if pt.dt > now and pt.confidence != DATE_ONLY:
        return PostedTime(now, pt.confidence)
    return pt


def _now(now: Optional[datetime]) -> datetime:
    return datetime.now(timezone.utc) if now is None else _utc(now)


def normalize(value: Any, *, now: Optional[datetime] = None, source_tz: Optional[tzinfo] = None) -> PostedTime:
    """Any posting-date value a board returns -> PostedTime (dt aware UTC, or None with confidence 'unknown'). Never raises.

    A naive `now` and naive input datetimes are read as UTC unless `source_tz` says otherwise."""
    try:
        n = _now(now)
        return _clamp(_parse(value, n, source_tz), n)
    except Exception:
        return _UNKNOWN


def to_iso(pt: PostedTime) -> str:
    """'YYYY-MM-DDTHH:MM:SSZ' (exact, inferred), 'YYYY-MM-DD' (date_only), '' (unknown)."""
    if pt.dt is None or pt.confidence == UNKNOWN:
        return ""
    if pt.confidence == DATE_ONLY:
        return pt.dt.strftime("%Y-%m-%d")
    return pt.dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def age_days(pt: PostedTime, now: Optional[datetime] = None) -> Optional[float]:
    if pt.dt is None:
        return None
    return max(0.0, (_now(now) - pt.dt).total_seconds() / 86400.0)


def recency(pt: PostedTime, now: Optional[datetime] = None, window: float = RECENCY_WINDOW_DAYS) -> float:
    """1.0 for a job posted now, falling linearly to 0.0 at `window` days; UNKNOWN_RECENCY when the date is unknown."""
    age = age_days(pt, now)
    if age is None:
        return UNKNOWN_RECENCY
    return min(1.0, max(0.0, 1.0 - age / float(window)))


def sort_key(pt: PostedTime, first_seen: Any = "") -> float:
    """Unix timestamp to sort newest first: the posting time, else `first_seen` (a naive value is local time), else 0.0."""
    if pt.dt is not None:
        return pt.dt.timestamp()
    try:
        if isinstance(first_seen, datetime):
            return first_seen.timestamp()
        s = str(first_seen or "").strip()
        if not s:
            return 0.0
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        return datetime.fromisoformat(s).timestamp()
    except (TypeError, ValueError, OverflowError, OSError):
        return 0.0
