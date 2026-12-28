"""What happened in one applying period ("Last night"), from the stored data. Pure data, no HTML.

last_night(store, since, until=None) counts the jobs whose application rows were written in the period (each job once, by its
last row in the period, in the buckets of counts.classify), groups the ones that need a person, failed or were skipped, ranks the
unanswered questions by the jobs they blocked, splits the attempts per form vendor and picks the window, cap, sleep, restart and
stall events and the signed-in sites' security-check pauses, sign-outs, sign-ins, sign-in asks, searches and offline holds out of
the event log (a sleep or a time jobwatch was not running counts when it overlaps the period, also when it ended after it). A
job whose site was offline, or whose run was stopped at its Submit marker (nothing sent, no attempt spent), is counted apart
from the failures. coverage_of_period(store, since,
until) is how much of the period jobwatch was demonstrably running (the heartbeat of power.beat). period_for_night(now, start, end) is the most recent applying period for the applying hours start-end.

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
    # the signed-in sites (sessionlane, sessions, linkedinlane, apply/sitesearch, apply/siteflows); the group is the site's name
    ("search", re.compile(r"^Searched (.+?):")),
    ("search_stopped", re.compile(r"^(?:the|a) (.+?) search (?:page )?(?:stopped|failed)")),
    ("layout", re.compile(r"^(.+?) search layout not recognised")),
    ("site_check", re.compile(r"^(.+?) showed a security check")),
    ("signed_out", re.compile(r"^jobwatch's (.+?) window is (?:still )?not signed in")),
    ("signed_in", re.compile(r"^jobwatch's (.+?) window is signed in")),
    ("asked", re.compile(r"^(?:asked|invited) you to sign in to (.+?)(?: \([^)]*\))?:")),
    ("resumed", re.compile(r"^(\d+) job\(s\) that waited for you to sign in or to clear a security check went back")),
    ("probe", re.compile(r"^jobwatch's first application on (.+?) by itself")),
    ("unsent", re.compile(r"^(.+?) job \d+: not sent: .+? before Submit")),
    ("hung", re.compile(r"^(.+?) job \d+: the window stopped answering")),
    ("offline", re.compile(r"^.+? job \d+: (\S+) is offline right now")),
)
SITE_KINDS = ("site_check", "signed_out", "asked", "search")     # their sites are named in the headlines
OFFLINE_WORDS = "site offline, nothing sent, no attempt spent"
UNSENT_WORDS = "stopped before Submit, nothing sent, no attempt spent"
_UNSENT_RX = re.compile(r"^not sent: (.+?) before Submit, so jobwatch did not press it")     # linkedinlane.UNSENT_NOTE
_OFFLINE_RX = re.compile(r"^(\S+) is offline right now")
_OFFLINE_EVENT_RX = re.compile(r"^.+? job (\d+): (\S+) is offline right now")
# The signed-in sites' notes (sessions.signed_out_note, sessionlane, siteflows) as a kind; {} is the site's name.
_SITE_NOTES = (
    (re.compile(r"^jobwatch's (.+?) window is not signed in"), "jobwatch's {} window was signed out"),
    (re.compile(r"^(\S+) asks you to sign in or to create your account"), "an account to sign in to or create on {}"),
    (re.compile(r"^(.+?) showed a security check"), "a security check on {}, which pauses the site"),
    (_OFFLINE_RX, OFFLINE_WORDS),
    (re.compile(r"^the Apply button on (.+?) leads to "), "an Apply button on {} that leads to another site"),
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
    """The kind of a free-text note without its particulars: its first clause (cut at the first colon, semicolon or end of a
    sentence), nothing in brackets or quotes (an apostrophe inside a word is no quote), digits as N, a trailing company or place
    name left out, at most 80 characters cut between words. A signed-in site's note (_SITE_NOTES) is its kind with the site's
    name."""
    text = str(note or "").strip()
    for rx, words in _SITE_NOTES:
        m = rx.match(text)
        if m:
            return words.format(m.group(1))
    s = re.split(r"[:;]|\.(?:\s|$)", text, maxsplit=1)[0]
    s = re.sub(r"\([^)]*\)|(?<![A-Za-z0-9])'[^']*'(?![A-Za-z0-9])|\"[^\"]*\"", "", s)
    s = re.sub(r"\b(at|in|to) [A-Z][^,]*$", r"\1 ...", s)
    s = re.sub(r"\s+([,.])(?!\.)", r"\1", re.sub(r"\d+", "N", " ".join(s.split()))).strip(" ,")
    if len(s) > 80:
        s = s[:80].rsplit(" ", 1)[0].rstrip(" ,") + " ..."
    return s or "no reason given"


def _offline_host(row: Dict[str, Any], hosts: Dict[int, str]) -> str:
    """The host of a job that was not sent because its site was offline (sessionlane's offline hold: nothing was sent and no
    attempt spent): the row's note names it, or the row is the released-job note and the lane logged that job offline in the
    period (`hosts`: job id -> host). "" for any other row."""
    from .db import STALE_QUEUED_NOTE
    note = str(row.get("note") or "")
    m = _OFFLINE_RX.match(note)
    if m:
        return m.group(1)
    try:
        return hosts.get(int(row.get("job_id")), "") if note == STALE_QUEUED_NOTE else ""
    except (TypeError, ValueError):
        return ""


def _reason_codes(row: Dict[str, Any], status: str) -> List[str]:
    try:
        from .ext import reasons
        return reasons.run_reasons(row, status, row.get("note") or "")
    except Exception:
        return ["other"]


def _vendor(row: Dict[str, Any]) -> str:
    """The application site of a row: the form vendor, or for a job stored from a link to another site (sessions.SITE_SOURCE)
    that site's host."""
    try:
        from . import sessions
        from .ext import reasons
        vendor = reasons.vendor_of(row)
        if vendor == sessions.SITE_SOURCE:
            key = sessions.site_for_job(row)
            return sessions.label_of(key) if key else vendor
        return vendor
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
    queued, needs_you {total, by_reason}, errors {total (every ERROR row), by_vendor, by_reason, failed (total minus offline
    and unsent), failed_by_vendor}, offline {total, by_site} (ERROR rows of a site that was offline: nothing sent, no attempt
    spent), unsent {total, by_reason} (ERROR rows of a run stopped at its Submit marker, linkedinlane.UNSENT_NOTE: the same),
    skipped {total, by_reason}, questions [{label, jobs}], unanswered_questions, jobs_waiting_on_questions, vendors [{vendor,
    attempts, completed, submitted, confirmed, marked_by_you, unconfirmed, filled, needs_you, errors, no_browser, skipped,
    paused, offline, unsent (errors leaves both out)}], breaker_pauses, events {kind: [{time,
    text}]}, event_counts, site_events {kind of SITE_KINDS: [(site, events)]}, coverage (coverage_of_period, None without a
    heartbeat), first_application, last_application, headlines. `filled` counts every FILLED job; `practice` is how many of
    them were practice runs (engine.is_practice)."""
    lo, hi = _iso(since), _iso(until)
    events: Dict[str, List[Dict[str, str]]] = {}
    paused: Counter = Counter()
    site_events: Dict[str, Counter] = {k: Counter() for k in SITE_KINDS}
    offline_jobs: Dict[int, str] = {}
    life = getattr(store, "lifecycle_events", None)
    try:
        for e in store.events_between(lo, hi):
            message = str(e["message"])
            kind, detail = _kind_of(message)
            if not kind or (kind in DOWN_KINDS and life is not None):
                continue
            if kind == "breaker":
                paused[detail] += 1
            elif kind in site_events:
                site_events[kind][detail] += 1
            elif kind == "offline":
                m = _OFFLINE_EVENT_RX.match(message)
                offline_jobs[int(m.group(1))] = m.group(2)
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

    rows = store.report_rows(lo, hi)
    counts: Counter = Counter(r["status"] for r in rows)
    buckets = _counts.classify(rows)
    practice = buckets["practice"]
    no_browser: Counter = Counter()
    needs: Counter = Counter()
    err_vendor: Counter = Counter()
    failed_vendor: Counter = Counter()
    err_reason: Counter = Counter()
    offline: Counter = Counter()
    unsent: Counter = Counter()
    skipped: Counter = Counter()
    questions: Counter = Counter()
    asked = 0
    per_vendor: Dict[str, Counter] = {}
    vendor_of_job: Dict[Any, str] = {}
    for r in rows:
        status, vendor = r["status"], _vendor(r)
        vendor_of_job[r.get("job_id")] = vendor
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
            host = _offline_host(r, offline_jobs)
            held = None if host else _UNSENT_RX.match(str(r.get("note") or ""))
            if host:
                offline[host] += 1
                per_vendor[vendor]["offline"] += 1
                err_reason[(vendor, OFFLINE_WORDS)] += 1
            elif held:
                unsent[held.group(1)] += 1
                per_vendor[vendor]["unsent"] += 1
                err_reason[(vendor, UNSENT_WORDS)] += 1
            else:
                failed_vendor[vendor] += 1
                for code in _reason_codes(r, status):
                    err_reason[(vendor, code_label(code) if code != "other" else _short(r.get("note")))] += 1
        elif status == "SKIPPED":
            skipped[_short(r.get("note"))] += 1

    attempts: Dict[str, List[int]] = {}
    try:
        for a in store.attempts_since(lo, hi, limit=1_000_000):
            name = str(a.get("vendor") or "other")
            v = attempts.setdefault(vendor_of_job.get(a.get("job_id"), name) if name == "site" else name, [0, 0])
            v[0] += 1
            v[1] += 1 if a.get("completed") else 0
    except Exception:
        pass

    vendors = []
    for name in sorted(set(per_vendor) | set(attempts)):
        c = per_vendor.get(name, Counter())
        tries = attempts.get(name, [0, 0])
        vendors.append({"vendor": name, "attempts": tries[0], "completed": tries[1], "submitted": c["SUBMITTED"],
                        "confirmed": c["sent_confirmed"], "marked_by_you": c["marked_by_you"],
                        "unconfirmed": c["UNCONFIRMED"], "filled": c["FILLED"], "needs_you": c["NEEDS_HUMAN"],
                        "errors": c["ERROR"] - c["offline"] - c["unsent"], "offline": c["offline"], "unsent": c["unsent"],
                        "no_browser": c["NO_BROWSER"], "skipped": c["SKIPPED"],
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
                   "by_reason": [(v, why, n) for (v, why), n in _top(err_reason)],
                   "failed": counts["ERROR"] - sum(offline.values()) - sum(unsent.values()),
                   "failed_by_vendor": _top(failed_vendor)},
        "offline": {"total": sum(offline.values()), "by_site": _top(offline)},
        "unsent": {"total": sum(unsent.values()), "by_reason": _top(unsent)},
        "skipped": {"total": counts["SKIPPED"], "by_reason": _top(skipped)},
        "questions": [{"label": q, "jobs": n} for q, n in _top(questions, TOP_QUESTIONS)],
        "unanswered_questions": len(questions), "jobs_waiting_on_questions": asked,
        "vendors": vendors, "breaker_pauses": _top(paused), "events": events, "event_counts": event_counts,
        "site_events": {k: _top(c) for k, c in site_events.items()},
        "first_application": first, "last_application": last,
        "coverage": coverage_of_period(store, since, until, now),
    }
    out["headlines"] = headlines(out)
    return out


def _n(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def _times(pairs: Any) -> str:
    return ", ".join(f"{name} ({_n(n, 'time', 'times')})" for name, n in pairs)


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
    errors = r["errors"]
    failed = int(errors.get("failed", errors["total"]) or 0)
    if failed > 0:
        vendor, n = (errors.get("failed_by_vendor") or errors["by_vendor"])[0]
        out.append(f"{_n(failed, 'application', 'applications')} failed, {n} of them on {vendor}.")
    offline = r.get("offline") or {}
    if offline.get("total"):
        hosts = ", ".join(str(h) for h, _n_ in offline["by_site"])
        out.append(f"{_n(offline['total'], 'job was', 'jobs were')} not sent because the site was offline ({hosts}): nothing "
                   "was sent and no attempt was spent; jobwatch tries again later.")
    unsent = r.get("unsent") or {}
    if unsent.get("total"):
        why = "; ".join(str(w) for w, _n_ in unsent["by_reason"])
        out.append(f"{_n(unsent['total'], 'job was', 'jobs were')} stopped before Submit and not sent ({why}): no attempt was "
                   "spent; jobwatch tries again later.")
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
    site = r.get("site_events") or {}
    if site.get("site_check"):
        out.append(f"Paused after a security check: {_times(site['site_check'])}. Open the site yourself to clear it.")
    if site.get("signed_out"):
        out.append(f"jobwatch's window was not signed in on: {_times(site['signed_out'])}. Sign in again under Settings, "
                   "Signed-in sites.")
    if site.get("asked"):
        out.append(f"Asked you to sign in: {_times(site['asked'])}.")
    if site.get("search"):
        out.append(f"Searched: {_times(site['search'])}.")
    if r["first_application"]:
        out.append(f"First application at {_hm(r['first_application'])}, last at {_hm(r['last_application'])}.")
    return out
