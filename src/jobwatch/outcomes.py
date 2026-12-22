"""What happened after applying, as the person records it: Interview, Offer, Rejected or Withdrawn (jobs.outcome, set
through Store.set_outcome), and "No reply yet" for an application sent at least `followup_days` days ago with nothing
recorded.

jobwatch never reads a mailbox and never contacts anyone: an outcome is only ever what the person typed in. Pure, standard library only.
"""
from __future__ import annotations

import math
from datetime import datetime, timedelta
from typing import Any, Dict, Iterable, Mapping, Optional

OUTCOMES = ("interview", "offer", "rejected", "withdrawn")
LABELS = {"interview": "Interview", "offer": "Offer", "rejected": "Rejected", "withdrawn": "Withdrawn"}
NO_REPLY = "noreply"
NO_REPLY_LABEL = "No reply yet"
FILTERS = OUTCOMES + (NO_REPLY,)
APPLIED_STATUSES = ("SUBMITTED", "UNCONFIRMED")
NOTE_MAX = 200
FOLLOWUP_KEY = "followup_days"
FOLLOWUP_DEFAULT = 10
FOLLOWUP_MAX = 90
NOT_APPLIED = "You can record what happened only for a job you applied to."


def followup_days(store: Any) -> int:
    """The setting `followup_days` (0 = off), clamped to 0..FOLLOWUP_MAX; the default when unset or unreadable."""
    try:
        v = int(store.get_setting(FOLLOWUP_KEY, FOLLOWUP_DEFAULT))
    except Exception:
        return FOLLOWUP_DEFAULT
    return min(FOLLOWUP_MAX, max(0, v))


def parse_followup_days(raw: Any) -> int:
    """A whole number of days 0..FOLLOWUP_MAX from a form value; ValueError with a plain sentence otherwise."""
    try:
        v = float(str(raw).strip())
    except (TypeError, ValueError):
        v = math.nan
    if not math.isfinite(v) or v != int(v) or not 0 <= v <= FOLLOWUP_MAX:
        raise ValueError(f"the follow-up days must be a whole number from 0 to {FOLLOWUP_MAX}")
    return int(v)


def cutoff(days: int, now: float) -> str:
    """Local ISO time `days` days before `now`; "" when the follow-up is off."""
    if days <= 0:
        return ""
    return (datetime.fromtimestamp(now) - timedelta(days=days)).isoformat(timespec="seconds")


def is_no_reply(row: Mapping[str, Any], cut: str) -> bool:
    """A tracker row (latest application row of a job) sent at or before `cut` with no outcome, not marked not interested."""
    return bool(cut) and str(row.get("status") or "") in APPLIED_STATUSES and not row.get("outcome") \
        and row.get("state") != "dismissed" and str(row.get("time") or "") <= cut


def matches(row: Mapping[str, Any], key: str, cut: str) -> bool:
    """Whether a tracker row belongs under one outcome filter (an OUTCOMES key or NO_REPLY)."""
    if key == NO_REPLY:
        return is_no_reply(row, cut)
    return str(row.get("outcome") or "") == key


def counts(rows: Iterable[Mapping[str, Any]], cut: str) -> Dict[str, int]:
    """{"applied": jobs applied to, each OUTCOMES key, NO_REPLY} over tracker rows."""
    out = dict({"applied": 0, NO_REPLY: 0}, **{k: 0 for k in OUTCOMES})
    for r in rows:
        if str(r.get("status") or "") in APPLIED_STATUSES:
            out["applied"] += 1
        o = str(r.get("outcome") or "")
        if o in OUTCOMES:
            out[o] += 1
        if is_no_reply(r, cut):
            out[NO_REPLY] += 1
    return out


def summary_line(c: Mapping[str, int], followup_on: bool) -> str:
    """"Applied 42 · Interview 3 · Offer 1 · Rejected 4 · No reply yet 18": Withdrawn only when there is one, No reply yet only
    while the follow-up is on."""
    parts = [("Applied", c.get("applied", 0)), ("Interview", c.get("interview", 0)), ("Offer", c.get("offer", 0)),
             ("Rejected", c.get("rejected", 0))]
    if c.get("withdrawn"):
        parts.append(("Withdrawn", c["withdrawn"]))
    if followup_on:
        parts.append((NO_REPLY_LABEL, c.get(NO_REPLY, 0)))
    return " · ".join("%s %d" % (label, int(n or 0)) for label, n in parts)


def nudge_message(n: int, days: int) -> str:
    """The follow-up notification: `n` applications newly passed `days` days with no reply recorded."""
    what = "application" if n == 1 else "applications"
    return (f"{n} {what} passed {days} days with no reply recorded. jobwatch has not sent anything to anyone. "
            "You can record a reply on each job's page.")


def label(key: Optional[str]) -> str:
    return LABELS.get(str(key or ""), "")
