"""Pay amounts and bands read out of form and posting text: "$80,000 - $100,000", "80-100k", "100k+", "Up to 60k", "10 - 15 LPA".

Pure and strict. Anything that can be read two ways (a plain 40 that may be dollars an hour or lakhs a year, "80.000" with a European
thousands dot, hourly against yearly, two currencies) gives None, which the resolver turns into "ask the human".
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import places

INF = math.inf
_SCALES = {"k": 1e3, "m": 1e6, "mm": 1e6, "lpa": 1e5, "lakh": 1e5, "lakhs": 1e5, "lac": 1e5, "lacs": 1e5, "cr": 1e7,
           "crore": 1e7, "crores": 1e7}
_NUM_RE = re.compile(r"(?<![\d.,])(\d{1,3}(?:,\d{2,3})+|\d+)(\.\d+)?")
_SCALE_RE = re.compile(r"\s?(k|mm|m|lpa|lakhs?|lacs?|cr|crores?)(?![a-z])", re.I)
_DOT_THOUSANDS_RE = re.compile(r"\d\.\d{3}(?!\d)")
_SPACED_THOUSANDS_RE = re.compile(r"\d[   ]\d{3}(?!\d)")
_FILLER_RE = re.compile(r"[\s$€£₹]|\b[A-Za-z]{3}\b")

_ANNUAL_RE = re.compile(r"per (?:year|annum|yr)\b|/\s?(?:year|yr|annum)\b|\b(?:annual|annually|yearly|per annum)\b|\bp\.a\b|\ba year\b|\blpa\b", re.I)
_MONTHLY_RE = re.compile(r"per month\b|/\s?(?:month|mo)\b|\bmonthly\b|\ba month\b", re.I)
_HOURLY_RE = re.compile(r"per hour\b|/\s?(?:hour|hr|h)\b|\bhourly\b|\ban hour\b", re.I)
_OTHER_RE = re.compile(r"per (?:week|day|project|contract)\b|/\s?(?:week|wk|day)\b|\b(?:weekly|daily|per diem)\b", re.I)
_UNITS = (("annual", _ANNUAL_RE), ("monthly", _MONTHLY_RE), ("hourly", _HOURLY_RE), ("other", _OTHER_RE))

_OPEN_INCLUSIVE_RE = re.compile(r"\b(?:and|or) (?:above|over|more|up|higher|greater)\b|\bplus\b|\bat least\b|\bminimum\b|\bmin\b|\+|>=|≥", re.I)
_UPPER_INCLUSIVE_RE = re.compile(r"\bupto\b|\bmax(?:imum)?\b|\b(?:not|no) more than\b|\bwithin\b|\b(?:or|and) (?:less|below|under|lower)\b|<=|≤", re.I)
_UPPER_EXCLUSIVE_RE = re.compile(r"\b(?:less than|under|below|fewer than)\b|<", re.I)
_OPEN_EXCLUSIVE_RE = re.compile(r"\b(?:more than|over|above|exceeding|exceeds?|greater than)\b|>", re.I)
_LABEL_LAKH_RE = re.compile(r"\b(?:lakhs?|lacs?|lpa)\b", re.I)
_LABEL_CRORE_RE = re.compile(r"\b(?:crores?|cr)\b", re.I)
_BOTH_SCALES_RE = re.compile(r"\b(?:inr|rupees?|full)\s*(?:or|/)\s*(?:lakhs?|lacs?|lpa)\b|\b(?:lakhs?|lacs?|lpa)\s*(?:or|/)\s*"
                             r"(?:inr|rupees?|full)\b|\bin full\b", re.I)
_LABEL_THOUSAND_RE = re.compile(r"\bin (?:thousands?|k)\b|\(\s*(?:in )?(?:thousands?|k|000s?)\s*\)|\$\s?k\b|in '?000s?", re.I)
_PART_SPLIT_RE = re.compile(r"[•|;\n]+")
_ALLOWED_WORDS = frozenset({c.lower() for c in places.CURRENCIES} | {
    "us", "ca", "can", "au", "nz", "hk", "s", "c", "a", "p", "per", "annum", "year", "yr", "annual", "annually", "yearly", "approx",
    "about", "ctc", "rupee", "rupees", "dollar", "dollars", "euro", "euros", "pound", "pounds"})

UNIT_ANNUAL, UNIT_MONTHLY = "annual", "monthly"
UNIT_REASON = "pay unit unclear"
BAND_REASON = "no single pay band holds your pay"
OPTIONS_REASON = "pay options unclear"


@dataclass(frozen=True)
class Band:
    lo: float
    hi: float
    lo_inc: bool
    hi_inc: bool
    units: frozenset
    plain_small: bool          # a number under 1000 with no scale ("40", "10 - 15"): dollars an hour, lakhs, thousands? unknown

    def holds(self, v: float) -> bool:
        return (v >= self.lo if self.lo_inc else v > self.lo) and (v <= self.hi if self.hi_inc else v < self.hi)


@dataclass(frozen=True)
class _Amount:
    value: float
    explicit_scale: Optional[float]
    start: int
    end: int


def fmt(x: float) -> str:
    return str(int(x)) if x == int(x) else ("%.2f" % x).rstrip("0").rstrip(".")


def units_in(text: str) -> frozenset:
    return frozenset(name for name, rx in _UNITS if rx.search(text or ""))


def _amounts(s: str) -> Optional[List[_Amount]]:
    if _DOT_THOUSANDS_RE.search(s) or _SPACED_THOUSANDS_RE.search(s):
        return None
    out: List[_Amount] = []
    for m in _NUM_RE.finditer(s):
        n = float(m.group(1).replace(",", "") + (m.group(2) or ""))
        end = m.end()
        sm = _SCALE_RE.match(s, end)
        scale = _SCALES[sm.group(1).lower()] if sm else None
        if sm:
            end = sm.end()
        if end < len(s) and s[end].isalnum():
            return None
        out.append(_Amount(n * (scale or 1.0), scale, m.start(), end))
    return out


def parse_band(text: Any, scale_hint: float = 1.0) -> Optional[Band]:
    """One option or posting range -> Band, or None when it has no amount or does not read one clear way."""
    s = re.sub(r"\bup to\b", "upto", str(text or "").lower().replace("–", "-").replace("—", "-").replace("−", "-"))
    s = re.sub(r"\bbetween\s+(.+?)\s+and\s+", r"\1 - ", s)
    s = re.sub(r"\s+(?:to|through)\s+", " - ", s)
    found = _amounts(s)
    if not found or len(found) > 2:
        return None
    vals: List[float] = []
    small = False
    carry: Optional[float] = None
    for a in reversed(found):
        if a.explicit_scale is not None:
            carry = a.explicit_scale
            vals.insert(0, a.value)
        elif carry is not None and a.value < 1000:
            vals.insert(0, a.value * carry)
        elif scale_hint != 1.0 and 0 < a.value < 1000:
            vals.insert(0, a.value * scale_hint)
        else:
            vals.insert(0, a.value)
            small = small or 0 < a.value < 1000
    units = units_in(s)
    if any(a.explicit_scale == 1e5 for a in found):
        units = units | {UNIT_ANNUAL}
    if len(found) == 2:
        between = _FILLER_RE.sub("", s[found[0].end:found[1].start])
        if between != "-" or vals[0] > vals[1]:
            return None
        if any(rx.search(s) for rx in (_OPEN_INCLUSIVE_RE, _UPPER_INCLUSIVE_RE, _UPPER_EXCLUSIVE_RE, _OPEN_EXCLUSIVE_RE)):
            return None
        return Band(vals[0], vals[1], True, True, units, small)
    n = vals[0]
    if _OPEN_INCLUSIVE_RE.search(s):
        return Band(n, INF, True, True, units, small)
    if _UPPER_INCLUSIVE_RE.search(s):
        return Band(0.0, n, True, True, units, small)
    if _UPPER_EXCLUSIVE_RE.search(s):
        return Band(0.0, n, True, False, units, small)
    if _OPEN_EXCLUSIVE_RE.search(s):
        return Band(n, INF, False, True, units, small)
    return Band(n, n, True, True, units, small)


def label_scale(label: str) -> float:
    """The scale a pay label asks for: 1e5 for lakhs (any "lakh", "lac" or "LPA" in it: "(in lakhs)", "[Lakhs]", "- LPA",
    "(\u20b9 in Lakhs)"), 1e7 for crores, 1e3 for thousands, 1.0 for none, and 0.0 when it names more than one (unclear)."""
    found = {scale for rx, scale in ((_LABEL_LAKH_RE, 1e5), (_LABEL_CRORE_RE, 1e7), (_LABEL_THOUSAND_RE, 1e3)) if rx.search(label or "")}
    if found - {1e3} and re.search(r"\bthousands?\b", label or "", re.I):
        found.add(1e3)
    return found.pop() if len(found) == 1 else 0.0 if found else 1.0


def in_label_scale(label: str, number: Optional[float], code: Optional[str]) -> Optional[str]:
    """A yearly amount written in the scale a text box asks for: 1800000 -> "18" in a "(in lakhs)" or "in LPA" box (rupees only),
    120000 -> "120" in "(in thousands)". None when the box has no such scale, the scale does not fit the currency, it offers the
    amount in full as well ("INR or LPA"), it names two scales, or the number would need rounding past two decimals. Lakhs
    (1e5) and crores (1e7) only for rupees."""
    scale = label_scale(label)
    if number is None or scale in (0.0, 1.0) or (scale in (1e5, 1e7) and code != "INR") or _BOTH_SCALES_RE.search(label):
        return None
    v = number / scale
    return fmt(v) if abs(round(v, 2) - v) < 1e-9 else None


def parse_number(raw: Any, code: Optional[str] = None) -> Optional[float]:
    """The user's own pay answer ("120000", "$120,000", "18 LPA", "1.2 cr", "USD 120k") as a yearly amount, else None.
    A plain number under 1000 means lakhs only for rupees. Monthly, hourly or any other wording gives None."""
    if isinstance(raw, bool) or raw is None:
        return None
    s = str(raw).strip()
    found = _amounts(s.lower())
    if not found or len(found) != 1 or units_in(s) - {UNIT_ANNUAL}:
        return None
    a = found[0]
    low = s.lower()
    if not set(re.findall(r"[a-z]+", low[:a.start] + " " + low[a.end:])) <= _ALLOWED_WORDS:
        return None
    if a.explicit_scale is None and code == "INR" and 0 < a.value < 1000:
        return a.value * 1e5
    return a.value


def pick_band(label: str, options: Sequence[str], number: float) -> Tuple[bool, Optional[str], str]:
    """(handled, option, reason). `number` is the user's yearly pay in the question's currency. handled is False when no option is a
    pay band (the caller then treats the question as an ordinary choice). The option is chosen only when the unit is unambiguous
    (explicitly yearly, explicitly monthly for every band, or unstated with every number carrying its own scale) and exactly one
    band holds the number."""
    hint = label_scale(label) or 1.0
    bands = [(o, parse_band(o, hint)) for o in options if o is not None]
    if not any(b for _, b in bands):
        return False, None, ""
    if any(b is None and re.search(r"\d", o) for o, b in bands):
        return True, None, OPTIONS_REASON
    bands = [(o, b) for o, b in bands if b is not None]
    units = set(units_in(label)).union(*(b.units for _, b in bands))
    if units - {UNIT_ANNUAL, UNIT_MONTHLY} or len(units) > 1:
        return True, None, UNIT_REASON
    if not units and any(b.plain_small for _, b in bands):
        return True, None, UNIT_REASON
    value = number / 12 if units == {UNIT_MONTHLY} else number
    hits = [o for o, b in bands if b.holds(value)]
    if len(hits) != 1:
        return True, None, BAND_REASON
    return True, hits[0], ""


def posting_below_minimum(text: Any, minimums: Dict[str, str]) -> bool:
    """True when the posting's pay range tops out under the user's minimum in the posting's own currency. A posting that names no
    currency, an hourly or unclear one, or a currency the user gave no minimum for never counts."""
    for part in _PART_SPLIT_RE.split(str(text or "")):
        band = parse_band(part)
        if band is None:
            continue
        codes, bare = places.currencies_in(part)
        dollars = [c for c in minimums if c in places.DOLLAR_CURRENCIES]
        if len(codes) == 1 and (not bare or next(iter(codes)) in places.DOLLAR_CURRENCIES):
            code = next(iter(codes))
        elif bare and not codes and len(dollars) == 1:
            code = dollars[0]
        else:
            continue
        if code not in minimums or band.units - {UNIT_ANNUAL, UNIT_MONTHLY} or len(band.units) > 1 or (not band.units and band.plain_small):
            continue
        top = band.hi * (12 if band.units == {UNIT_MONTHLY} else 1)
        return top < float(minimums[code])
    return False

