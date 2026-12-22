"""The last 24 hours in numbers (the dashboard panel) and the two quiet local notifications a day may bring: the daily summary
(setting `daily_summary`, default on) and the applications that newly passed `followup_days` with no reply (outcomes.py).

Each is decided once per local day, at the first scheduler step on or after DAY_START_HOUR, and the day is remembered in settings
(DAY_KEY, NUDGE_DAY_KEY) so a restart never repeats it. Both are soft alerts with no speech, through notify (which honours
JOBWATCH_NO_OS_NOTIFY and the os_alerts setting). Time comes from engine.clock, so tests use a fake clock. `tick` never raises.
"""
from __future__ import annotations

import re
from collections import Counter
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from . import notify, outcomes, record

SETTING = "daily_summary"
DAY_KEY = "daily_summary_day"
NUDGE_DAY_KEY = "followup_notified_day"
NUDGE_CUTOFF_KEY = "followup_cutoff"
FIRST_RUN_DAYS = 7
DAY_START_HOUR = 8
WINDOW_S = 24 * 3600
TOP_REASONS = 3
HIDDEN_STATES = ("dismissed", "applied_manually")
GROUPS = (("submitted", "Submitted"), ("needs_you", "Still need you"), ("skipped", "Skipped"),
          ("errors", "Errors or not confirmed"), ("queued", "Queued"))
_GROUP_OF = {"SUBMITTED": "submitted", "NEEDS_HUMAN": "needs_you", "FILLED": "needs_you", "SKIPPED": "skipped",
             "ERROR": "errors", "NO_BROWSER": "errors", "UNCONFIRMED": "errors", "QUEUED": "queued"}
_REASONS = ((re.compile(r"closed|no longer (accepting|available|open)|expired|has been filled", re.I), "the posting was closed"),
            (re.compile(r"apply yourself|open the posting yourself", re.I), "a site jobwatch cannot fill"),
            (re.compile(r"already applied", re.I), "already applied"),
            (re.compile(r"not interested in", re.I), "a company you turned down"),
            (re.compile(r"no longer (matches|a strong match)|fit score is now", re.I), "no longer a close enough fit"))


def _clock() -> float:
    from . import engine
    return engine.clock()


def plain_reason(note: Any) -> str:
    """A skip note in a few plain words: the known reasons by name, anything else as its first clause."""
    text = record.clean(note)
    for rx, words in _REASONS:
        if rx.search(text):
            return words
    first = re.split(r"\s*[(:;]\s*", text, maxsplit=1)[0].strip(" .")
    return first[:80] or "no reason given"


def last_24h(store: Any, now: Optional[float] = None) -> Dict[str, Any]:
    """Jobs whose latest application row was written in the 24 hours before `now`, grouped by where they stand now (GROUPS keys),
    plus "skip_reasons" [(plain words, jobs)] (the TOP_REASONS most common) and "total"."""
    t = _clock() if now is None else float(now)
    since = datetime.fromtimestamp(t - WINDOW_S).isoformat(timespec="seconds")
    out: Dict[str, Any] = {k: 0 for k, _ in GROUPS}
    reasons: Counter = Counter()
    for r in store.latest_since(since):
        group = _GROUP_OF.get(str(r.get("status") or ""))
        if group is None or (group == "needs_you" and r.get("state") in HIDDEN_STATES):
            continue
        out[group] += 1
        if group == "skipped":
            reasons[plain_reason(r.get("note"))] += 1
    out["skip_reasons"] = sorted(reasons.items(), key=lambda kv: (-kv[1], kv[0]))[:TOP_REASONS]
    out["total"] = sum(out[k] for k, _ in GROUPS)
    return out


def summary_message(d: Dict[str, Any]) -> str:
    line = ", ".join("%s %d" % (label, int(d.get(k, 0))) for k, label in GROUPS)
    why = "; ".join("%s (%d)" % (w, n) for w, n in d.get("skip_reasons") or [])
    return line + "." + (" Skipped because: " + why + "." if why else "")


def enabled(store: Any) -> bool:
    try:
        return bool(store.get_setting(SETTING, True))
    except Exception:
        return True


def _today_if_due(store: Any, key: str, t: float) -> str:
    """Today's local date when it is DAY_START_HOUR or later and `key` does not hold it yet, else ""."""
    local = datetime.fromtimestamp(t)
    day = local.date().isoformat()
    if local.hour < DAY_START_HOUR or store.get_setting(key) == day:
        return ""
    return day


def summary_tick(store: Any, now: Optional[float] = None) -> bool:
    """The daily summary, once per local day: True when it was sent (quiet when nothing happened in the last 24 hours)."""
    t = _clock() if now is None else float(now)
    if not enabled(store):
        return False
    day = _today_if_due(store, DAY_KEY, t)
    if not day:
        return False
    store.set_setting(DAY_KEY, day)
    d = last_24h(store, t)
    if not d["total"]:
        return False
    notify.notify("jobwatch: the last 24 hours", summary_message(d), loud=False, speak="", link="/", kind="summary")
    return True


def nudge_tick(store: Any, now: Optional[float] = None) -> bool:
    """Once per local day while `followup_days` is on: the applications that passed the threshold with no reply since the cutoff
    used last time (NUDGE_CUTOFF_KEY, which never moves back), and at most FIRST_RUN_DAYS days of them. True when it was sent
    (only when that count is not 0); the cutoff advances on a quiet day too."""
    t = _clock() if now is None else float(now)
    days = outcomes.followup_days(store)
    if days <= 0:
        return False
    day = _today_if_due(store, NUDGE_DAY_KEY, t)
    if not day:
        return False
    store.set_setting(NUDGE_DAY_KEY, day)
    cut = outcomes.cutoff(days, t)
    prev = str(store.get_setting(NUDGE_CUTOFF_KEY) or "")
    after = max(prev, outcomes.cutoff(days + FIRST_RUN_DAYS, t))
    store.set_setting(NUDGE_CUTOFF_KEY, max(prev, cut))
    n = int(store.count_no_reply(cut, after)) if after < cut else 0
    if not n:
        return False
    notify.notify("jobwatch: " + outcomes.NO_REPLY_LABEL.lower(), outcomes.nudge_message(n, days), loud=False, speak="",
                  link="/applications?outcome=" + outcomes.NO_REPLY, kind="followup")
    return True


def tick(store: Any) -> List[Tuple[str, bool]]:
    """Both daily checks, each on its own; an error in one is logged and never raised."""
    out: List[Tuple[str, bool]] = []
    for name, fn in (("summary", summary_tick), ("followup", nudge_tick)):
        try:
            out.append((name, bool(fn(store))))
        except Exception as e:
            out.append((name, False))
            try:
                store.log_event("error", f"daily {name}: {type(e).__name__}")
            except Exception:
                pass
    return out
