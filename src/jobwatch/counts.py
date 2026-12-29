"""One number per label for the dashboard's two count panels. Pure, standard library only.

"Where your applications stand" (engine.apply_stats) counts applications by their latest status; "Where your jobs went"
(engine.coverage) splits the stored software jobs into rows. Both show "submitted by you", "sent but not confirmed", "on sites
jobwatch cannot fill" and more under the same words, so every shared label takes the apply_stats number: it is the one that
equals the list its link opens. Application statuses count every application by its latest row, the set the Applications
lists and Needs you show, including the jobs you marked applied by hand (coverage leaves those out). "On sites jobwatch cannot
fill" counts the strong and stretch jobs with the alert verdict and no application, the jobs /jobs?verdict=alert lists (coverage
counts every job in your apply scope on such a site, whatever its tier).

The second half is the one source of a period's numbers (bucket_of, classify, night_counts, today_counts, cap_count, cap_day):
see the table before BUCKETS.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

# (engine.coverage row key, engine.apply_stats key) of the rows both panels label the same way
SHARED: Tuple[Tuple[str, str], ...] = (("auto_submitted", "auto_submitted"), ("by_you", "by_you"), ("unconfirmed", "unconfirmed"),
                                       ("needs_you", "needs_you"), ("filled", "filled_waiting"), ("unfillable", "alert_only"))


def _int(v: Any) -> int:
    try:
        return max(0, int(v or 0))
    except (TypeError, ValueError, OverflowError):
        return 0


def shared_counts(stats: Optional[Mapping[str, Any]], coverage: Optional[Sequence[Mapping[str, Any]]],
                  ready: Optional[int] = None) -> Optional[List[Dict[str, Any]]]:
    """The coverage rows (copied) with every row in SHARED carrying the apply_stats number, so both panels say the same under the
    same label; a row whose number changes loses its "extra" per-site split. `ready` (forecast.tonight's "ready", see READY
    below) replaces the "ready" row's count when given. None stays None; without stats (the engine has no apply_stats, or it
    failed) the rows are returned unchanged but for `ready`."""
    if coverage is None:
        return None
    rows = [dict(r) for r in coverage]
    if ready is not None:
        for r in rows:
            if str(r.get("key")) == "ready":
                r["count"] = _int(ready)
    if not isinstance(stats, Mapping):
        return rows
    keys = dict(SHARED)
    for r in rows:
        k = str(r.get("key"))
        if k in keys:
            n = _int(stats.get(keys[k]))
            if n != _int(r.get("count")):
                r["extra"] = ()          # its per-site split was of the other count
            r["count"] = n
    return rows


# ---------------------------------------------------------------------------------------------------- one source of numbers
# Every page, the 08:00 summary, the daily cap, the forecast and Copy diagnostics count a period's applications with these
# functions, so the same night gives the same number under the same word everywhere.
#
# A job counts once in a period, by its LAST application row written in the period (Store.report_rows), in exactly one bucket:
#
# | bucket           | the job's last row in the period                                              | plain words               |
# |------------------|-------------------------------------------------------------------------------|---------------------------|
# | sent_confirmed   | SUBMITTED, note says jobwatch clicked Submit (engine.submitted_by_jobwatch)   | sent, confirmed by site   |
# | marked_by_you    | SUBMITTED, any other note (marked or finished by you): never site-confirmed   | marked as applied by you  |
# | sent_unconfirmed | UNCONFIRMED (Submit was clicked, no confirmation seen)                         | sent, not confirmed       |
# | practice         | FILLED with engine.PRACTICE_NOTE (practice mode: nothing was sent)            | filled for practice       |
# | filled_waiting   | FILLED, any other note (Review mode: waits for your Submit click)             | filled, waiting for you   |
# | needs_you        | NEEDS_HUMAN                                                                   | needs you                 |
# | no_browser       | NO_BROWSER (no browser could start for the job)                                | no browser could start    |
# | error            | ERROR                                                                         | failed with an error      |
# | skipped          | SKIPPED                                                                       | skipped                   |
# | queued           | QUEUED (waiting or running when the period ended)                             | waiting or running        |
# | not_interested   | NOT_INTERESTED                                                                | not interested            |
# | other            | any other status (none today; kept so that every row has a bucket)            | other                     |
#
# "applied" is a separate figure: the jobs with a row the daily cap counts (engine.cap_statuses: SUBMITTED and UNCONFIRMED in
# Auto mode, also FILLED in Review mode, practice fills never) written in the period, even when a later row replaced it (a Submit
# click followed by a watchdog ERROR still used the limit), except a Submit marker the signed-in lane's NOTHING_SENT_NOTE row
# followed right away (that press sent nothing). It is the one number behind the cap, "Applied today" and the
# forecast's "left". "Today" is the CAP DAY (cap_day): from the applying hours' start when they cross midnight
# (engine.cap_day_start), else from local midnight.
#
# READY (one meaning on every page): a job that has never been tried (no application row), inside your apply scope, on a site
# jobwatch fills by itself, that the queueing rules (engine._Pacer: companies you turned down, the one-per-company cooldown, the
# same opening on another board) and the paused sites let go now, one per company while the cooldown is on. forecast.tonight's
# "ready" is that number (its "retries" are the tried jobs that may run again); a page that shows engine.coverage's "ready" row
# passes forecast.tonight(...)["ready"] to shared_counts(ready=...) so both say the same.
BUCKETS: Tuple[str, ...] = ("sent_confirmed", "marked_by_you", "sent_unconfirmed", "practice", "filled_waiting", "needs_you",
                            "no_browser", "error", "skipped", "queued", "not_interested", "other")
LABELS: Dict[str, str] = {
    "sent_confirmed": "sent and confirmed by the site", "marked_by_you": "marked as applied by you",
    "sent_unconfirmed": "sent but not confirmed", "practice": "filled for practice (nothing sent)",
    "filled_waiting": "filled, waiting for your Submit click", "needs_you": "need you", "no_browser": "could not start a browser",
    "error": "failed with an error", "skipped": "skipped", "queued": "waiting or running", "not_interested": "not interested",
    "other": "other"}
WENT_OUT = ("sent_confirmed", "marked_by_you", "sent_unconfirmed")      # an application went out (or you say it did)
SENT_BY_JOBWATCH = ("sent_confirmed", "sent_unconfirmed")               # jobwatch clicked Submit


def bucket_of(row: Mapping[str, Any]) -> str:
    """The BUCKETS entry of one application row ({status, note}, or a job row's {app_status, app_note})."""
    from . import engine
    status = str(row.get("status", row.get("app_status")) or "")
    note = row.get("note", row.get("app_note"))
    if status == "SUBMITTED":
        return "sent_confirmed" if engine.submitted_by_jobwatch(note) else "marked_by_you"
    if status == "FILLED":
        return "practice" if engine.is_practice({"status": status, "note": note}) else "filled_waiting"
    return {"UNCONFIRMED": "sent_unconfirmed", "NEEDS_HUMAN": "needs_you", "NO_BROWSER": "no_browser", "ERROR": "error",
            "SKIPPED": "skipped", "QUEUED": "queued", "NOT_INTERESTED": "not_interested"}.get(status, "other")


def classify(rows: Sequence[Mapping[str, Any]]) -> Dict[str, int]:
    """{bucket: jobs} over rows that are already one per job (every BUCKETS key, 0 when none)."""
    out = {b: 0 for b in BUCKETS}
    for r in rows:
        out[bucket_of(r)] += 1
    return out


def _iso(when: Any) -> str:
    if when is None or when == "":
        return ""
    if isinstance(when, datetime):
        if when.tzinfo is not None:
            when = when.astimezone().replace(tzinfo=None)
        return when.isoformat(timespec="seconds")
    return str(when)


def summary(buckets: Mapping[str, int]) -> Dict[str, int]:
    """The sums every page uses, from a classify() dict: went_out, sent (by jobwatch), submitted (every SUBMITTED row: confirmed
    plus marked by you), filled (practice plus waiting), jobs."""
    b = {k: _int(buckets.get(k)) for k in BUCKETS}
    return {"went_out": sum(b[k] for k in WENT_OUT), "sent": sum(b[k] for k in SENT_BY_JOBWATCH),
            "submitted": b["sent_confirmed"] + b["marked_by_you"], "filled": b["practice"] + b["filled_waiting"],
            "jobs": sum(b.values())}


def night_counts(store, since: Any, until: Any = None) -> Dict[str, Any]:
    """The period [since, until) (until None: up to now and after): {"since", "until" (ISO, "" for none), "buckets" {bucket:
    jobs}, plus summary()'s went_out, sent, submitted, filled, jobs}. Each job once, by its last row in the period."""
    lo, hi = _iso(since), _iso(until)
    buckets = classify(store.report_rows(lo, hi))
    return dict(summary(buckets), since=lo, until=hi, buckets=buckets)


def cap_day(store, now: Any = None) -> datetime:
    """The start of the cap day `now` (default engine.clock()) is in: engine.cap_day_start, else local midnight."""
    from . import engine
    start = engine.cap_day_start(store, now)
    if start is not None:
        return start
    return engine._local(now).replace(hour=0, minute=0, second=0, microsecond=0)


def _cleared(hist: Sequence[Mapping[str, Any]], i: int) -> bool:
    """hist[i] (one job's rows, oldest first) is a Submit marker whose press sent nothing: the first row after its run of
    markers is the signed-in lane's NOTHING_SENT_NOTE row (the rule of sessionlane.maybe_sent)."""
    from .applyqueue import SUBMIT_CLICKED_NOTE
    from .sessionlane import NOTHING_SENT_NOTE

    def marker(h: Mapping[str, Any]) -> bool:
        return h.get("status") == "UNCONFIRMED" and h.get("note") == SUBMIT_CLICKED_NOTE
    if not marker(hist[i]):
        return False
    j = i + 1
    while j < len(hist) and marker(hist[j]):
        j += 1
    return j < len(hist) and hist[j].get("status") == "ERROR" and hist[j].get("note") == NOTHING_SENT_NOTE


def _counts(hist: Sequence[Mapping[str, Any]], statuses: Sequence[str], since: str, cleared: bool = True) -> bool:
    """One job's rows (oldest first) hold one the cap counts from `since`: a status of `statuses`, never a practice fill and,
    with `cleared`, never a marker whose press sent nothing (_cleared)."""
    from . import engine
    return any(h.get("status") in statuses and str(h.get("time") or "") >= since and not engine.is_practice(h)
               and not (cleared and _cleared(hist, i)) for i, h in enumerate(hist))


def counted_job(store, job_id: int, profile=None, now: Any = None) -> bool:
    """The job counts in this cap day's "applied" (cap_count's rule for one job). Raises what the store raises."""
    from . import engine
    hist = list(reversed(store.application_history(int(job_id), 500)))
    return _counts(hist, engine.cap_statuses(profile), _iso(cap_day(store, now)))


def _nothing_sent_jobs(store, since: str) -> List[int]:
    """The jobs with a NOTHING_SENT_NOTE row written at or after `since` (an index range on the row time)."""
    from .sessionlane import NOTHING_SENT_NOTE
    with store._lock:
        rows = store._conn.execute("SELECT DISTINCT job_id FROM applications WHERE time >= ? AND status = 'ERROR' AND note = ?",
                                   (since, NOTHING_SENT_NOTE)).fetchall()
    return [int(r[0]) for r in rows]


def cap_count(store, profile=None, now: Any = None) -> int:
    """This cap day's "applied" (see the table above): the one count behind the daily cap, "Applied today", the forecast and
    diagnostics. A job whose only counted rows are markers of presses that sent nothing (_cleared) takes no place. Raises what
    the store raises (the cap check fails closed on that)."""
    from . import engine
    statuses = engine.cap_statuses(profile)
    since = _iso(cap_day(store, now))
    kw = {"not_note_prefix": engine.PRACTICE_NOTE} if "FILLED" in statuses else {}
    n = int(store.applications_today(statuses, since=since, **kw))
    for job_id in _nothing_sent_jobs(store, since):
        hist = list(reversed(store.application_history(job_id, 500)))
        if _counts(hist, statuses, since, cleared=False) and not _counts(hist, statuses, since):
            n -= 1
    return n


def today_counts(store, now: Any = None, profile=None) -> Dict[str, Any]:
    """The cap day so far (cap_day to now): night_counts' keys plus "applied" (cap_count), "cap" (the daily limit) and "left"
    (cap minus applied, never below 0)."""
    from . import engine
    if profile is None:
        profile = engine.load_profile() if engine.profile_exists() else engine.Profile()
    out = night_counts(store, cap_day(store, now), None)
    out["applied"] = cap_count(store, profile, now)
    out["cap"] = int(profile.max_apply_per_day)
    out["left"] = max(0, out["cap"] - out["applied"])
    return out
