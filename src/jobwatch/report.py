"""What happened in one applying period ("Last night"), from the stored data. Pure data, no HTML.

last_night(store, since, until=None) counts the jobs whose application rows were written in the period (each job once, by its
last row in the period, in the buckets of counts.classify), groups the ones that need a person, failed or were skipped, ranks the
unanswered questions by the jobs they blocked, splits the attempts per form vendor and picks the window, cap, sleep, restart and
stall events out of the event log (a sleep or a time jobwatch was not running counts when it overlaps the period, also when it
ended after it). coverage_of_period(store, since, until) is how much of the period jobwatch was demonstrably running (the
heartbeat of power.beat). period_for_night(now, start, end) is the most recent applying period for the applying hours start-end.

Privacy: only statuses, reason categories, vendor names, question labels (the form's own words) and event texts leave here, never
an answer, a resume, an e-mail address or the free text of a note.
"""
from __future__ import annotations

import re
from collections import Counter
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple, Union

from . import counts as _counts
from . import diagnostics

PRACTICE_PREFIX = "Practice run:"       # the start of engine.PRACTICE_NOTE: a FILLED job with this note was a practice fill

TOP_QUESTIONS = 10
TOP_GROUPS = 10
EVENTS_PER_KIND = 20
APPLIED = ("SUBMITTED", "UNCONFIRMED")
MAIN_STATUSES = ("SUBMITTED", "UNCONFIRMED", "FILLED", "NEEDS_HUMAN", "ERROR", "NO_BROWSER", "SKIPPED")
# (kind, texts or a pattern): event-log lines that matter for the morning. Texts are matched as written by applyqueue, engine and
# the keep-awake / stall checks.
EVENT_KINDS: Tuple[Tuple[str, Any], ...] = (
    ("sleep", ("The computer was asleep or paused for about",)),
    ("awake", ("Keeping this computer awake",)),
    ("stall", ("Applying looks stalled",)),
    ("restart", ("jobwatch was closed or restarted",)),
    ("not_running", ("jobwatch was not running or the computer was asleep from",)),
    ("watchdog", ("apply watchdog:",)),
    ("cap", ("Daily limit reached", "daily cap reached")),
    ("window", ("Applying hours",)),
    ("breaker", re.compile(r"Applications to (.+?) failed \d+ times in a row and are paused")),
    ("learned", ("First automatic application on",)),
    ("demoted", ("is back to filling the form for you to submit",)),
)
_NON_QUESTION_TAGS = {"captcha", "code", "needs review", "unfilled field"}
_MISSING_RX = re.compile(r"^missing: (.*) \[([^\]]*)\]\s*$", re.S)
_CODE_LABELS = {
    "captcha": "a CAPTCHA or human check", "emailed_code": "an emailed code step", "review_mode": "Review mode (you submit)",
    "unconfirmed_fill": "a field that could not be checked", "no_matching_option": "no option matches your answer",
    "file_missing": "a file to upload", "off_limits_site": "a site jobwatch does not apply on",
    "site_not_automated": "a form that needs a person", "no_form_found": "the form did not load",
    "no_submit_button": "no Submit button found", "no_confirmation": "no confirmation shown",
    "timeout": "the page stopped responding", "no_browser": "no browser available", "other": "other",
}

When = Union[datetime, str, None]
DOWN_KINDS = ("sleep", "not_running")    # events that stand for a stretch of time; read by overlap with the period
_SLEEP_RX = re.compile(r"asleep or paused for about (\d+) minutes")
_GAP_RX = re.compile(r"asleep from (\d{4}-\d\d-\d\d \d\d:\d\d) to (\d{4}-\d\d-\d\d \d\d:\d\d)")
GAP_MIN_S = 180.0


def _iso(when: When) -> str:
    if when is None or when == "":
        return ""
    if isinstance(when, datetime):
        if when.tzinfo is not None:
            when = when.astimezone().replace(tzinfo=None)
        return when.isoformat(timespec="seconds")
    return str(when)


def _dt(when: When) -> Optional[datetime]:
    try:
        return datetime.fromisoformat(_iso(when)) if _iso(when) else None
    except ValueError:
        return None


def down_span(event: Dict[str, Any]) -> Optional[Tuple[datetime, datetime]]:
    """(start, end) of a lifecycle event that stands for time jobwatch did not run (a sleep: it is logged when the computer wakes,
    for about N minutes before; a gap between two heartbeats or two runs), None for any other event."""
    msg = str(event.get("message") or "")
    m = _GAP_RX.search(msg)
    if m:
        try:
            return datetime.fromisoformat(m.group(1)), datetime.fromisoformat(m.group(2))
        except ValueError:
            return None
    m = _SLEEP_RX.search(msg)
    end = _dt(event.get("time"))
    if m and end is not None:
        return end - timedelta(minutes=int(m.group(1))), end
    return None


def _span(seconds: float) -> str:
    mins = max(0, int(round(seconds / 60.0)))
    h, m = divmod(mins, 60)
    return " ".join(p for p in (f"{h} h" if h else "", f"{m} min" if m or not h else "") if p)


def coverage_of_period(store, since: When, until: When = None, now: Any = None) -> Optional[Dict[str, Any]]:
    """How much of [since, until) (until None or later than `now`: up to now) jobwatch was demonstrably running, from the heartbeat
    (power.beat: settings alive_at and alive_since, and the lifecycle events): the period minus every sleep and every gap between
    two heartbeats or two runs longer than GAP_MIN_S (3 min), minus the time before the first heartbeat ever and, when the latest
    heartbeat is older than GAP_MIN_S, the time since it. -> {"minutes_total", "minutes_running", "gaps": [{"from", "to"} ISO,
    clipped to the period], "complete" (running all of it, within a minute), "headline" ("" when complete)}, None when there is no
    heartbeat for the period at all (an older version ran, or nothing ever started the heartbeat). `now`: epoch seconds or a
    datetime (default engine.clock()). Never raises (None)."""
    try:
        from . import engine, power
        now_dt = engine._local(now)
        lo, hi = _dt(since), _dt(until)
        hi = now_dt if hi is None or hi > now_dt else hi
        first = _dt(store.get_setting(power.SINCE_KEY))
        if lo is None or hi <= lo or first is None or first >= hi:
            return None
        downs: List[Tuple[datetime, datetime]] = [(lo, first)] if first > lo else []
        for e in store.lifecycle_events(_iso(lo)):
            span = down_span(e)
            if span is not None:
                downs.append(span)
        alive = _dt(store.get_setting(power.ALIVE_KEY))
        if alive is not None and (now_dt - alive).total_seconds() > GAP_MIN_S and alive < hi:
            downs.append((alive, hi))
        merged: List[List[datetime]] = []
        for a, b in sorted((max(a, lo), min(b, hi)) for a, b in downs):
            if b <= a:
                continue
            if merged and a <= merged[-1][1]:
                merged[-1][1] = max(merged[-1][1], b)
            else:
                merged.append([a, b])
        total = (hi - lo).total_seconds()
        running = max(0.0, total - sum((b - a).total_seconds() for a, b in merged))
        complete = total - running < 60.0
        return {"minutes_total": int(round(total / 60.0)), "minutes_running": int(round(running / 60.0)),
                "gaps": [{"from": _iso(a), "to": _iso(b)} for a, b in merged], "complete": complete,
                "headline": "" if complete else (f"jobwatch was running for {_span(running)} of the {_span(total)} window: the "
                                                 "rest it was not running or the computer was asleep.")}
    except Exception:
        return None


def period_for_night(now: datetime, apply_hours_start: int, apply_hours_end: int) -> Tuple[datetime, datetime]:
    """(since, until) of the most recent applying period that is running or finished at `now` (naive local time): the last 24
    hours when the hours are the whole day (start == end); otherwise from the last start to `now` while the window is open, or to
    the end of the last window once it closed. A window that crosses midnight (start > end) belongs to the day it started."""
    s, e = int(apply_hours_start) % 24, int(apply_hours_end) % 24
    if s == e:
        return now - timedelta(hours=24), now
    day = now.replace(hour=0, minute=0, second=0, microsecond=0)
    start_today = day.replace(hour=s)
    if s < e:
        if now >= start_today:
            return start_today, min(now, day.replace(hour=e))
        return start_today - timedelta(days=1), day.replace(hour=e) - timedelta(days=1)
    if now >= start_today:
        return start_today, now
    end_today = day.replace(hour=e)
    return start_today - timedelta(days=1), min(now, end_today)


def code_label(code: str) -> str:
    """A reason code of ext.reasons in plain words."""
    if code.startswith("missing_required:"):
        return "a question: " + code.split(":", 1)[1]
    return _CODE_LABELS.get(code, code.replace("_", " "))


def _short(note: str) -> str:
    """The kind of a free-text note without its particulars: cut at the first colon or semicolon, nothing in brackets or quotes,
    digits as N and a trailing company or place name left out."""
    s = re.split(r"[:;]", str(note or ""), maxsplit=1)[0]
    s = re.sub(r"\([^)]*\)|'[^']*'|\"[^\"]*\"", "", s)
    s = re.sub(r"\b(at|in|to) [A-Z][^,]*$", r"\1 ...", s)
    s = re.sub(r"\d+", "N", " ".join(s.split()))
    return s[:80].strip() or "no reason given"


def _reason_codes(row: Dict[str, Any], status: str) -> List[str]:
    try:
        from .ext import reasons
        return reasons.run_reasons(row, status, row.get("note") or "")
    except Exception:
        return ["other"]


def _vendor(row: Dict[str, Any]) -> str:
    try:
        from .ext import reasons
        return reasons.vendor_of(row)
    except Exception:
        return str(row.get("source") or "other")


def _questions(note: str) -> List[str]:
    """The labels of the unanswered questions in a NEEDS_HUMAN note ("missing: <label>; <label> [<categories>]"), [] when the
    note names a CAPTCHA, a code step or a form that needs review instead."""
    m = _MISSING_RX.match(str(note or ""))
    if not m:
        return []
    tags = {t.strip() for t in m.group(2).split(",")}
    if tags & _NON_QUESTION_TAGS:
        return []
    return list(dict.fromkeys(q.strip() for q in m.group(1).split("; ") if q.strip()))


def _kind_of(message: str) -> Tuple[str, str]:
    """(kind, detail) of an event-log line, ("", "") when it is none of EVENT_KINDS. detail: the vendor of a breaker pause."""
    for kind, what in EVENT_KINDS:
        if isinstance(what, tuple):
            if any(t in message for t in what):
                return kind, ""
        else:
            m = what.search(message)
            if m:
                return kind, m.group(1)
    return "", ""


def _top(c: Counter, n: int = TOP_GROUPS) -> List[Tuple[Any, int]]:
    return sorted(c.items(), key=lambda kv: (-kv[1], str(kv[0])))[:n]


def _hm(iso: str) -> str:
    return iso[11:16] if len(iso) >= 16 else iso


def last_night(store, since: When, until: When = None, now: Any = None) -> Dict[str, Any]:
    """The report of the period [since, until) (until None: up to now). See the module docstring; every list is sorted biggest
    first. Keys: since, until, jobs, counts (per status), buckets (counts.classify: every job in exactly one, so they add up to
    jobs), confirmed (sent by jobwatch, confirmed by the site), marked_by_you (SUBMITTED by you: never called confirmed by the
    site), submitted (both: every SUBMITTED job), unconfirmed, filled, practice, went_out, no_browser {total, by_vendor},
    queued, needs_you {total, by_reason}, errors {total, by_vendor, by_reason}, skipped {total, by_reason}, questions [{label,
    jobs}], unanswered_questions, jobs_waiting_on_questions, vendors [{vendor, attempts, completed, submitted, confirmed,
    marked_by_you, unconfirmed, filled, needs_you, errors, no_browser, skipped, paused}], breaker_pauses, events {kind: [{time,
    text}]}, event_counts, coverage (coverage_of_period, None without a heartbeat), first_application, last_application,
    headlines. `filled` counts every FILLED job; `practice` is how many of them were practice runs (engine.is_practice)."""
    lo, hi = _iso(since), _iso(until)
    rows = store.report_rows(lo, hi)
    counts: Counter = Counter(r["status"] for r in rows)
    buckets = _counts.classify(rows)
    practice = buckets["practice"]
    no_browser: Counter = Counter()
    needs: Counter = Counter()
    err_vendor: Counter = Counter()
    err_reason: Counter = Counter()
    skipped: Counter = Counter()
    questions: Counter = Counter()
    asked = 0
    per_vendor: Dict[str, Counter] = {}
    for r in rows:
        status, vendor = r["status"], _vendor(r)
        per_vendor.setdefault(vendor, Counter())[status] += 1
        per_vendor[vendor][_counts.bucket_of(r)] += 1
        if status == "NO_BROWSER":
            no_browser[vendor] += 1
        if status == "NEEDS_HUMAN":
            for code in _reason_codes(r, status):
                needs[code_label(code) if code != "other" else _short(r.get("note"))] += 1
            labels = _questions(r.get("note") or "")
            questions.update(labels)
            asked += 1 if labels else 0
        elif status == "ERROR":
            err_vendor[vendor] += 1
            for code in _reason_codes(r, status):
                err_reason[(vendor, code_label(code) if code != "other" else _short(r.get("note")))] += 1
        elif status == "SKIPPED":
            skipped[_short(r.get("note"))] += 1

    attempts: Dict[str, List[int]] = {}
    try:
        for a in store.attempts_since(lo, hi, limit=1_000_000):
            v = attempts.setdefault(str(a.get("vendor") or "other"), [0, 0])
            v[0] += 1
            v[1] += 1 if a.get("completed") else 0
    except Exception:
        pass

    events: Dict[str, List[Dict[str, str]]] = {}
    paused: Counter = Counter()
    life = getattr(store, "lifecycle_events", None)
    try:
        for e in store.events_between(lo, hi):
            kind, detail = _kind_of(str(e["message"]))
            if not kind or (kind in DOWN_KINDS and life is not None):
                continue
            if kind == "breaker":
                paused[detail] += 1
            bucket = events.setdefault(kind, [])
            bucket.append({"time": e["time"], "text": diagnostics.scrub(" ".join(str(e["message"]).split()))[:300]})
    except Exception:
        pass
    try:
        lo_dt, hi_dt = _dt(lo), _dt(hi)
        for e in (life(lo) if life is not None else ()):
            kind, _detail = _kind_of(str(e["message"]))
            span = down_span(e) if kind in DOWN_KINDS else None
            if span is None or (lo_dt is not None and span[1] <= lo_dt) or (hi_dt is not None and span[0] >= hi_dt):
                continue
            events.setdefault(kind, []).append({"time": e["time"],
                                                "text": diagnostics.scrub(" ".join(str(e["message"]).split()))[:300]})
    except Exception:
        pass
    event_counts = {k: len(v) for k, v in events.items()}
    events = {k: sorted(v, key=lambda e: str(e["time"]))[-EVENTS_PER_KIND:] for k, v in events.items()}

    vendors = []
    for name in sorted(set(per_vendor) | set(attempts)):
        c = per_vendor.get(name, Counter())
        tries = attempts.get(name, [0, 0])
        vendors.append({"vendor": name, "attempts": tries[0], "completed": tries[1], "submitted": c["SUBMITTED"],
                        "confirmed": c["sent_confirmed"], "marked_by_you": c["marked_by_you"],
                        "unconfirmed": c["UNCONFIRMED"], "filled": c["FILLED"], "needs_you": c["NEEDS_HUMAN"],
                        "errors": c["ERROR"], "no_browser": c["NO_BROWSER"], "skipped": c["SKIPPED"],
                        "paused": sum(n for label, n in paused.items() if label.lower() == name.lower())})
    vendors.sort(key=lambda v: (-(v["attempts"] or sum(v[k] for k in ("submitted", "unconfirmed", "filled", "needs_you",
                                                                          "errors", "no_browser", "skipped"))), v["vendor"]))
    try:
        first, last = store.applied_times(lo, hi)
    except Exception:
        first, last = "", ""
    out = {
        "since": lo, "until": hi, "jobs": len(rows), "counts": dict({s: 0 for s in MAIN_STATUSES}, **counts),
        "buckets": buckets, "confirmed": buckets["sent_confirmed"], "marked_by_you": buckets["marked_by_you"],
        "went_out": _counts.summary(buckets)["went_out"], "queued": buckets["queued"],
        "submitted": counts["SUBMITTED"], "unconfirmed": counts["UNCONFIRMED"], "filled": counts["FILLED"],
        "practice": practice, "no_browser": {"total": counts["NO_BROWSER"], "by_vendor": _top(no_browser)},
        "needs_you": {"total": counts["NEEDS_HUMAN"], "by_reason": _top(needs)},
        "errors": {"total": counts["ERROR"], "by_vendor": _top(err_vendor),
                   "by_reason": [(v, why, n) for (v, why), n in _top(err_reason)]},
        "skipped": {"total": counts["SKIPPED"], "by_reason": _top(skipped)},
        "questions": [{"label": q, "jobs": n} for q, n in _top(questions, TOP_QUESTIONS)],
        "unanswered_questions": len(questions), "jobs_waiting_on_questions": asked,
        "vendors": vendors, "breaker_pauses": _top(paused), "events": events, "event_counts": event_counts,
        "first_application": first, "last_application": last,
        "coverage": coverage_of_period(store, since, until, now),
    }
    out["headlines"] = headlines(out)
    return out


def _n(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def headlines(r: Dict[str, Any]) -> List[str]:
    """A few plain sentences that sum up a last_night report, most important first."""
    out: List[str] = []
    cov = r.get("coverage") or {}
    if cov.get("headline"):
        out.append(str(cov["headline"]))
    sent = r["submitted"] + r["unconfirmed"]
    marked = min(int(r.get("marked_by_you") or 0), r["submitted"])
    if not r["jobs"]:
        out.append("Nothing was applied to in this period.")
    elif sent:
        line = f"Sent {_n(sent, 'application', 'applications')}: {r['submitted'] - marked} confirmed by the site"
        line += f", {marked} marked as applied by you" if marked else ""
        out.append(line + (f", {r['unconfirmed']} sent but not confirmed (check your e-mail)." if r["unconfirmed"] else "."))
    else:
        out.append("No application was sent in this period.")
    practice = min(int(r.get("practice") or 0), r["filled"])
    if practice:
        out.append(f"{_n(practice, 'form was', 'forms were')} filled for practice; nothing was sent.")
    if r["filled"] - practice:
        out.append(f"{_n(r['filled'] - practice, 'form is', 'forms are')} filled and waiting for you to submit.")
    needs = r["needs_you"]["total"]
    if needs:
        line = f"{_n(needs, 'job needs', 'jobs need')} you"
        if r["questions"]:
            top = r["questions"][0]
            line += (f"; {r['jobs_waiting_on_questions']} of them wait on "
                     f"{_n(r['unanswered_questions'], 'question', 'questions')} you have not answered yet, the top one "
                     f"('{top['label']}') blocks {_n(top['jobs'], 'job', 'jobs')}")
        elif r["needs_you"]["by_reason"]:
            line += f", mostly for {r['needs_you']['by_reason'][0][0]}"
        out.append(line + ".")
    errors = r["errors"]["total"]
    if errors:
        vendor, n = r["errors"]["by_vendor"][0]
        out.append(f"{_n(errors, 'application', 'applications')} failed, {n} of them on {vendor}.")
    nb = (r.get("no_browser") or {}).get("total") or 0
    if nb:
        vendor, n = r["no_browser"]["by_vendor"][0]
        out.append(f"{_n(nb, 'job', 'jobs')} could not run because no browser could start for jobwatch, {n} of them on "
                   f"{vendor}.")
    if r["skipped"]["total"]:
        out.append(f"{_n(r['skipped']['total'], 'job was', 'jobs were')} skipped.")
    if r.get("queued"):
        out.append(f"{_n(r['queued'], 'job was', 'jobs were')} still waiting or running when the period ended.")
    ec = r["event_counts"]
    if ec.get("sleep"):
        out.append(f"The computer was asleep or paused {_n(ec['sleep'], 'time', 'times')}.")
    if ec.get("restart"):
        out.append(f"jobwatch was closed or restarted {_n(ec['restart'], 'time', 'times')}.")
    if ec.get("stall"):
        out.append(f"Applying looked stalled {_n(ec['stall'], 'time', 'times')}.")
    if ec.get("cap"):
        out.append(f"The daily limit was reached at {_hm(r['events']['cap'][0]['time'])}.")
    if r["breaker_pauses"]:
        out.append("Paused after repeated failures: " + ", ".join(f"{v} ({_n(n, 'time', 'times')})" for v, n in r["breaker_pauses"])
                   + ".")
    if r["first_application"]:
        out.append(f"First application at {_hm(r['first_application'])}, last at {_hm(r['last_application'])}.")
    return out
