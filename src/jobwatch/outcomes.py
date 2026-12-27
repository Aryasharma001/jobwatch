"""What happened after applying, as the person records it: Interview, Offer, Rejected or Withdrawn (jobs.outcome, set
through Store.set_outcome), and "No reply yet" for an application sent at least `followup_days` days ago with nothing
recorded.

jobwatch never reads a mailbox and never contacts anyone: an outcome is only ever what the person typed in. Pure, standard library only.
"""
from __future__ import annotations

import math
from datetime import date, datetime, timedelta
from typing import Any, Dict, Iterable, List, Mapping, NamedTuple, Optional, Tuple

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
MIN_GROUP = 10          # fewer applications than this old enough to count: "too few to say"
MIN_APPLIED = 20        # fewer applications than this in all: no tables
POSITIVE = ("interview", "offer")
INSIGHT_TIERS = (("strong", "Strong fit"), ("stretch", "Stretch"), ("other", "Other"))
SCORE_BANDS = ((90, "90+"), (80, "80-89"), (70, "70-79"))
BELOW_BAND = "Below 70"
WEEK_BUCKETS = ((1, "1-9", "Weeks with 1-9 sent"), (10, "10-24", "Weeks with 10-24 sent"),
                (25, "25+", "Weeks with 25 or more sent"))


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


class _Item(NamedTuple):
    row: Mapping[str, Any]
    outcome: str
    new: bool
    week: Optional[Tuple[int, int]]


def _group(key: str, label: str) -> Dict[str, Any]:
    return {"key": key, "label": label, "applied": 0, "replied": 0, "positive": 0, "withdrawn": 0, "no_reply_yet": 0, "too_new": 0,
            "too_new_replied": 0}


def _tally(g: Dict[str, Any], it: _Item) -> None:
    g["applied"] += 1
    if it.new:
        g["too_new"] += 1
        if it.outcome and it.outcome != "withdrawn":
            g["too_new_replied"] += 1
    elif it.outcome == "withdrawn":
        g["withdrawn"] += 1
    elif it.outcome:
        g["replied"] += 1
        if it.outcome in POSITIVE:
            g["positive"] += 1
    else:
        g["no_reply_yet"] += 1


def _percent(n: int, of: int) -> int:
    return (200 * n + of) // (2 * of)


def _finish(g: Dict[str, Any]) -> Dict[str, Any]:
    counted = g["replied"] + g["no_reply_yet"]
    enough = counted >= MIN_GROUP
    g["counted"] = counted
    g["reply_rate"] = _percent(g["replied"], counted) if enough else None
    g["positive_rate"] = _percent(g["positive"], counted) if enough else None
    return g


def _week(when: str) -> Optional[Tuple[int, int]]:
    try:
        return date.fromisoformat(when[:10]).isocalendar()[:2]
    except ValueError:
        return None


def _week_bucket(n: int) -> Tuple[str, str]:
    return [(key, label) for low, key, label in WEEK_BUCKETS if low <= n][-1]


def _tier(it: _Item) -> Tuple[str, str]:
    tier = str(it.row.get("tier") or "")
    return next((t for t in INSIGHT_TIERS if t[0] == tier), ("unscored", "Not scored"))


def _score_band(it: _Item) -> Tuple[str, str]:
    score = it.row.get("score")
    if not isinstance(score, (int, float)) or isinstance(score, bool) or score != score:
        return "unscored", "Not scored"
    label = next((name for low, name in SCORE_BANDS if score >= low), BELOW_BAND)
    return label, label


def _source(it: _Item) -> Tuple[str, str]:
    source = str(it.row.get("source") or "").strip()
    return source, source or "Unknown source"


def _variant(it: _Item) -> Tuple[str, str]:
    variant = str(it.row.get("variant") or "").strip()
    return variant, variant or "Not recorded"


def _groups(items: List[_Item], pick: Any, order: Tuple[str, ...] = ()) -> List[Dict[str, Any]]:
    found: Dict[str, Dict[str, Any]] = {}
    for it in items:
        picked = pick(it)
        if picked:
            _tally(found.setdefault(picked[0], _group(*picked)), it)
    rank = {k: i for i, k in enumerate(order)}
    keys = sorted(found, key=lambda k: (rank.get(k, len(rank)), k in ("", "unscored"), -found[k]["applied"], found[k]["label"]))
    return [_finish(found[k]) for k in keys]


def insights(rows: Iterable[Mapping[str, Any]], now: float, followup_days: int) -> Dict[str, Any]:
    """What the person's own recorded outcomes say about which applications get answers. Pure; nothing is ranked or advised.

    `rows` are tracker rows (status, time, outcome, state, tier, score, source and optionally variant). Only APPLIED_STATUSES
    count, and a job marked not interested with nothing recorded is left out (it is not a "No reply yet" either). Cohort rule: an
    application sent less than `followup_days` days ago (after the cutoff) is too_new whatever was recorded on it, and is in none of
    replied, positive or counted. A group is {key, label, applied, too_new, too_new_replied (of those, with interview, offer or
    rejected recorded), and for the rest, sent at or before the cutoff: replied (interview, offer, rejected), positive (interview,
    offer), withdrawn, no_reply_yet (nothing recorded), counted (replied + no_reply_yet), reply_rate, positive_rate}: whole percents
    of `counted` (half up), None when counted < MIN_GROUP. `followup_days` <= 0 (the follow-up is off) waits FOLLOWUP_DEFAULT days.
    Dimensions: tier (anything but strong, stretch or other is "Not scored"), fit score band, source, resume variant (only when
    one is recorded) and volume: all applications, then the ISO weeks (Monday start) in which 1-9, 10-24 or 25 or more were sent,
    each application in the bucket of its week (with `weeks`, how many weeks); the week `now` falls in is not over, so it is left
    out of the buckets. Tier and score are the job's today, not at sending time. Returns {wait_days, applied, recorded (an outcome
    of any age, withdrawn too), dimensions: [{key, title, groups}]}."""
    days = followup_days if isinstance(followup_days, int) and followup_days > 0 else FOLLOWUP_DEFAULT
    cut = cutoff(days, now)
    items: List[_Item] = []
    for r in rows:
        if str(r.get("status") or "") not in APPLIED_STATUSES:
            continue
        outcome = str(r.get("outcome") or "")
        outcome = outcome if outcome in OUTCOMES else ""
        if not outcome and r.get("state") == "dismissed":
            continue
        when = str(r.get("time") or "")
        items.append(_Item(r, outcome, when > cut, _week(when)))

    this_week = datetime.fromtimestamp(now).isocalendar()[:2]
    sent: Dict[Tuple[int, int], int] = {}
    for it in items:
        if it.week is not None and it.week < this_week:
            sent[it.week] = sent.get(it.week, 0) + 1

    def bucket(it: _Item) -> Optional[Tuple[str, str]]:
        n = sent.get(it.week)
        return _week_bucket(n) if n else None

    volume = _groups(items, lambda it: ("all", "All applications")) + _groups(items, bucket, tuple(b[1] for b in WEEK_BUCKETS))
    for g in volume[1:]:
        g["weeks"] = sum(1 for n in sent.values() if _week_bucket(n)[0] == g["key"])
    bands = tuple(b[1] for b in SCORE_BANDS) + (BELOW_BAND,)
    dimensions = [{"key": "tier", "title": "Fit (as scored now)", "groups": _groups(items, _tier, tuple(t[0] for t in INSIGHT_TIERS))},
                  {"key": "score", "title": "Fit score (as scored now)", "groups": _groups(items, _score_band, bands)},
                  {"key": "source", "title": "Source", "groups": _groups(items, _source)}]
    if any(str(it.row.get("variant") or "").strip() for it in items):
        dimensions.append({"key": "variant", "title": "Resume", "groups": _groups(items, _variant)})
    dimensions.append({"key": "volume", "title": "Applications sent per week", "groups": volume})
    return {"wait_days": days, "applied": len(items), "recorded": sum(1 for it in items if it.outcome), "dimensions": dimensions}
