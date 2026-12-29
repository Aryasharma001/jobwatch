"""Tonight's forecast and the questions that unblock the most jobs: pure data for the dashboard, /start and Settings (no HTML).

`tonight(store, profile, now)` says how many applications Auto mode can make in the coming applying window and which single
limit binds that number: the daily limit, the applying hours, the jobs that are ready, or the one-per-company cooldown; and,
from the measured share of recent tries that finished without a person (fillable_share), how many of them will likely go out by
themselves and how many will stop on a question and need you. "ready" means what counts.py's READY says. Every
eligibility rule is the engine's own (Store.apply_candidates with engine._scope_args, engine.excluded_word, engine.submit_clicked,
engine._Pacer, the vendor breakers), in the order a queueing pass applies them; nothing is written. `unblockers(store, limit)`
ranks the unanswered questions that hold jobs in Needs you by how many jobs each one holds (engine.question_groups, the grouping
the Needs you page shows).
"""
from __future__ import annotations

import math
from datetime import datetime, timedelta
from statistics import median
from typing import Any, Dict, List, Optional

from . import engine
from .applyqueue import UNATTENDED, VENDOR_LIMIT

DEFAULT_RUN_S = 180.0        # one application when none was measured yet (conservative: most take one to three minutes)
RUN_SAMPLE = 50              # recent attempts read to measure how long one application takes
RUN_DAYS = 14                # ... from the last this many days
RUN_LIMITS = (5.0, 3600.0)   # measured durations outside this range are left out
CANDIDATES = 5000            # best-fit candidates read (the forecast says "at least" when there are more)
HISTORY_ROWS = 1000          # the rows sessionlane.maybe_sent reads of each job
NEEDS_HREF = "/needs-you"
SHARE_MIN = 20               # fewer recent tries than this: the share of forms that finish without you is "not measured yet"
SHARE_DAYS = 14
SHARE_SAMPLE = 500
_NO_PERSON_CODES = {"review_mode", "no_confirmation"}    # the form was filled completely (Submit off, or sent unconfirmed)
CATEGORIES = {"demographic question": "demographics", "legal, work authorisation or identity question": "work authorisation or legal",
              "legal question, attestation or signature": "legal", "consent or declaration": "consent", "pay question": "pay",
              "essay or self-rating": "essay", "question about relationships with the employer": "relationships"}


def _plural(n: int, one: str, many: str = "") -> str:
    return f"{n} {one if n == 1 else (many or one + 's')}"


def _span(seconds: float) -> str:
    mins = max(0, int(round(seconds / 60.0)))
    h, m = divmod(mins, 60)
    return " ".join(p for p in (f"{h} h" if h else "", f"{m} min" if m or not h else "") if p)


def window(store, now: datetime) -> Dict[str, Any]:
    """The applying window the forecast is for: the one open now (from now to its end), else the next one. {"open_now", "begin",
    "end" (naive local datetimes), "seconds", "all_day"}. With the default all-day hours the window ends at midnight, when the
    daily limit starts again."""
    p = engine._pacing(store)
    start, end, days = p["apply_hours_start"], p["apply_hours_end"], p["apply_days"]
    open_now = engine._window_open_at(start, end, days, now)
    if start == end:
        begin = now if open_now else engine._next_start(start, end, days, now)
        finish = datetime.combine(begin.date() + timedelta(days=1), datetime.min.time())
    else:
        length = timedelta(hours=(end - start) % 24)
        if open_now:
            first = now.replace(hour=start, minute=0, second=0, microsecond=0)
            first = first if first <= now else first - timedelta(days=1)
            begin, finish = now, first + length
        else:
            begin = engine._next_start(start, end, days, now)
            finish = begin + length
    return {"open_now": open_now, "begin": begin, "end": finish, "seconds": max(0.0, (finish - begin).total_seconds()),
            "all_day": start == end}


def run_seconds(store, now: datetime) -> tuple:
    """(seconds one application of jobwatch's own browser takes, measured): the median from the latest RUN_SAMPLE attempts of the
    last RUN_DAYS days (from the job's "started" log entry to the attempt), else (DEFAULT_RUN_S, False). Never raises."""
    took: List[float] = []
    try:
        since = (now - timedelta(days=RUN_DAYS)).isoformat(timespec="seconds")
        for a in store.attempts_since(since, limit=RUN_SAMPLE):
            if a.get("via") != "server":
                continue
            ended = datetime.fromisoformat(str(a["time"]))
            starts = [datetime.fromisoformat(str(e["time"])) for e in store.application_events(int(a["job_id"]))
                      if e.get("kind") == "started" and str(e.get("time") or "") <= str(a["time"])]
            if starts:
                s = (ended - max(starts)).total_seconds()
                if RUN_LIMITS[0] <= s <= RUN_LIMITS[1]:
                    took.append(s)
    except Exception:
        took = []
    return (float(median(took)), True) if took else (DEFAULT_RUN_S, False)


def fillable_share(store, now: datetime) -> Dict[str, Any]:
    """The share of the latest SHARE_SAMPLE apply attempts of the last SHARE_DAYS days that finished without a person: completed,
    or filled completely and left unsent by a setting (Review mode, practice) or sent without a confirmation. Attempts that
    found no browser are left out (no form was tried). -> {"share" (0..1, None when fewer than SHARE_MIN attempts), "attempts",
    "finished"}. Never raises."""
    n = done = 0
    try:
        since = (now - timedelta(days=SHARE_DAYS)).isoformat(timespec="seconds")
        for a in store.attempts_since(since, limit=SHARE_SAMPLE):
            codes = set(a.get("reasons") or ())
            if "no_browser" in codes:
                continue
            n += 1
            done += 1 if a.get("completed") or (codes and codes <= _NO_PERSON_CODES) else 0
    except Exception:
        n = done = 0
    return {"share": (done / n) if n >= SHARE_MIN else None, "attempts": n, "finished": done}


def by_itself(tries: int, cap_left: Optional[int], share: Optional[float]) -> tuple:
    """(about how many will go out by themselves, about how many will need you) when `tries` jobs can be tried and the daily
    limit leaves `cap_left` (None: no limit, practice): the measured share of the tries, rounded down so it never over-promises,
    at most cap_left; once the limit is reached nothing more is tried. (None, None) when the share is not measured."""
    if share is None:
        return None, None
    tries = 0 if cap_left == 0 else max(0, int(tries))
    ok = int(tries * share)
    used = tries
    if cap_left is not None and ok >= cap_left:
        ok = cap_left
        used = min(tries, int(math.ceil(cap_left / share)))
    return ok, max(0, used - ok)


def _cap_left(store, profile, now: datetime, begin: datetime) -> int:
    """What the daily limit leaves for a window starting at `begin`: the rest of this cap day when the window is in it, else the
    whole limit (the count starts again before the window opens)."""
    cap = int(profile.max_apply_per_day)
    night_now, night_then = engine.cap_day_start(store, now), engine.cap_day_start(store, begin)
    same = night_now == night_then if night_now is not None else begin.date() == now.date()
    if not same:
        return max(0, cap)
    try:
        done = engine.applied_today(store, profile)
    except Exception:
        done = 0
    return max(0, cap - int(done))


def _ready(store, profile, mode: str, begin: datetime) -> Dict[str, Any]:
    """The candidates a queueing pass would send, by the engine's rules and in its order, without writing anything."""
    out = {"ready": [], "alert": 0, "assist": 0, "cooldown": 0, "suppressed": 0, "duplicate": 0, "paused": 0, "more": False}
    # rows with an app_status are retries (tried before, ERROR or NO_BROWSER with tries left); the others are READY (counts.py)
    retry_before = (begin - timedelta(seconds=engine.RETRY_BACKOFF_S)).isoformat(timespec="seconds")
    rows = store.apply_candidates(engine._applyable_sources(), CANDIDATES, retry_before=retry_before,
                                  max_attempts=engine.APPLY_RETRIES + 1, **engine._scope_args(profile))
    out["more"] = len(rows) >= CANDIDATES
    prefetch = getattr(store, "prefetch_histories", None)
    if prefetch is not None:        # the histories submit_clicked (sessionlane.maybe_sent) reads, in one read
        prefetch([r["id"] for r in rows if r.get("app_status")], HISTORY_ROWS)
    rows = [r for r in rows if not engine.excluded_word(profile, r.get("title"))
            and not (r.get("app_status") and engine.submit_clicked(store, r["id"]))]
    api, pacer = engine.apply_api(), engine._Pacer(store)
    paused = engine.APPLY.paused_vendors() if mode == "auto" else set()
    for row in sorted(rows, key=engine.apply_order_key):
        if not row.get("apply_verdict"):
            row = dict(row, apply_verdict=engine._preflight(api, row)[0])
        if paused and engine.reasons.vendor_of(row) in paused:
            out["paused"] += 1
            continue
        why = pacer.why_not(row)
        if why:
            out[why] += 1
            continue
        pacer.take(row)
        if mode == "auto" and row.get("apply_verdict") == "assist":
            out["assist"] += 1
        else:
            out["ready"].append(row)
    return out


def _signed_in(store, profile, mode: str, seconds: float, run_s: float, now: datetime) -> Dict[str, Any]:
    """The signed-in sites' lanes in the window (Auto mode only; docs/SESSIONS.md): per site that is on, the jobs Auto mode's
    candidate selection would queue there (engine.session_candidates, the same rules and order), what waits or runs in its
    lane, its own daily limit (sessions.cap minus sessions.today, the cap day's count), whether it is paused or signed out, and
    how many can go out there: at most its limit's rest, its jobs, and what one window fits in the time (one job at a time
    with the pacing gap; LinkedIn's lane its own gap); every site but LinkedIn shares sessionlane.SITES_AT_ONCE windows.
    {"sites": [...], "ready", "in_flight", "expected"}. Writes nothing; never raises (nothing counted then)."""
    out: Dict[str, Any] = {"sites": [], "ready": 0, "in_flight": 0, "expected": 0}
    if mode != "auto":
        return out
    try:
        from . import linkedinlane, sessionlane, sessions
        keys = set(sessions.on_keys(store))
        if not keys:
            return out
        pacer, ready = engine._Pacer(store), {}
        for key, row in engine.session_candidates(store, profile, keys, pacer):
            pacer.take(row)
            ready[key] = ready.get(key, 0) + 1
        pacing = engine._pacing(store)
        gap = (pacing["apply_gap_min"] + pacing["apply_gap_max"]) / 2.0
        epoch = now.timestamp()
        shared = 0
        for key in sorted(keys, key=lambda k: (k not in sessions.SITES, sessions.label_of(k).lower())):
            d = sessions.get(store, key)
            li = key == linkedinlane.LANE_KEY
            lane = len(linkedinlane.LANE.live_ids()) if li else sessionlane.LANES.load(key)
            cap, done = int(d["cap"]), sessions.today(store, key)
            left = max(0, cap - done)
            fits = int(seconds // max(1.0, run_s + (sum(linkedinlane.GAP_S) / 2.0 if li else gap)))
            paused = d["paused_until"] > epoch
            out_now = sessions._out(d)
            n = 0 if paused or out_now else min(left, ready.get(key, 0) + lane, fits)
            out["sites"].append({"key": key, "label": sessions.label_of(key), "ready": ready.get(key, 0), "in_flight": lane,
                                 "cap": cap, "left": left, "paused_until": d["paused_until"] if paused else 0,
                                 "signed_out": out_now, "fits": fits, "expected": n})
            out["ready"] += ready.get(key, 0)
            out["in_flight"] += lane
            if li:
                out["expected"] += n
            else:
                shared += n
        per_window = max([s["fits"] for s in out["sites"] if s["key"] != linkedinlane.LANE_KEY] or [0])
        out["expected"] += min(shared, sessionlane.SITES_AT_ONCE * per_window)
    except Exception:
        return {"sites": [], "ready": 0, "in_flight": 0, "expected": 0}
    return out


def _signed_in_sentence(site: Dict[str, Any], when: str) -> str:
    label = site["label"]
    n = int(site["ready"])      # counted in the first sentence's ready jobs too
    held = f"; {_plural(n, 'job')} ready there {'waits' if n == 1 else 'wait'} for that" if n else ""
    if site["paused_until"]:
        return (f"{label} showed a security check: nothing goes out there until "
                f"{datetime.fromtimestamp(site['paused_until']):%H:%M}{held}.")
    if site["signed_out"]:
        return (f"jobwatch's {label} window is signed out: nothing goes out there until you sign in again (Settings, "
                f"Signed-in sites){held}.")
    lane = f" and {site['in_flight']} waiting or running" if site["in_flight"] else ""
    return (f"{label}, where jobwatch applies in your signed-in session: {_plural(site['ready'], 'job')} ready{lane}; its own "
            f"daily limit leaves {site['left']} of {site['cap']}, so up to {site['expected']} can go out there {when}.")


def _parallel(workers: int, rows: List[dict]) -> int:
    """Applications that can run at once: the workers, but at most VENDOR_LIMIT per application site."""
    if not rows:
        return workers
    per: Dict[str, int] = {}
    for r in rows:
        v = engine.reasons.vendor_of(r)
        per[v] = per.get(v, 0) + 1
    return max(1, min(workers, sum(min(VENDOR_LIMIT, n) for n in per.values())))


def tonight(store, profile=None, now=None) -> Dict[str, Any]:
    """The forecast for the applying window open now, else the next one (see `window`):
    {"mode", "practice", "window": {"open_now", "begin", "end" (ISO local time), "hours_left", "all_day"},
     "ready" (jobs a queueing pass would send by themselves), "in_flight" (waiting or running in the pool and the extension),
     "eligible" (ready + in_flight), "more" (more candidates than were read), "needs_person": {"total", "alert" (sites jobwatch
     cannot fill: apply yourself), "assist" (sites where a person checks and submits)}, "waiting": {"cooldown", "duplicate",
     "suppressed", "paused"}, "companies" (distinct companies among the ready jobs), "cap": {"limit", "left"} ("left" None in
     practice mode, which sends nothing), "throughput": {"workers", "parallel", "run_seconds", "measured", "gap_seconds",
     "ceiling"}, "expected", "binding" ("off" | "review" | "cap" | "hours" | "cooldown" | "ready"), "limit_text", "headline",
     "sentences" (plain sentences, one per figure above; the first counts the signed-in sites' ready jobs with "ready" and
     says how many of them are theirs)}, "signed_in" (_signed_in: the signed-in sites' lanes, whose
    "expected" is part of "expected" and of the jobs the share is taken of, and one sentence per site). Also: "retries" (jobs
    tried before that may run again: ERROR or
    NO_BROWSER with tries left; "ready" counts only jobs never tried, READY in counts.py, and eligible = ready + retries +
    in_flight), "fillable_share" (fillable_share's share, None: not measured yet), "share_attempts", "expected_by_itself" and
    "expected_need_you" (by_itself: about how many of the tries will go out by themselves and how many will stop and need you;
    None when not measured; 0 in Off and Review mode). "expected" stays the applications the limits allow to go out.
    `now`: epoch seconds or a datetime (default engine.clock()). Writes nothing."""
    if profile is None:
        profile = engine.load_profile() if engine.profile_exists() else engine.Profile()
    now_dt = engine._local(now)
    mode, practice = engine.auto_mode(profile), engine.practice_on(store)
    win = window(store, now_dt)
    pacing = engine._pacing(store)
    found = _ready(store, profile, mode, win["begin"])
    ready = found.pop("ready")
    retries = sum(1 for r in ready if r.get("app_status"))
    fresh = len(ready) - retries
    try:
        st = engine.APPLY.status()["lanes"][UNATTENDED]
        in_flight = int(st["running"]) + int(st["queued"]) + engine._ext_load(store)
    except Exception:
        in_flight = 0
    cap = int(profile.max_apply_per_day)
    cap_left = None if practice else _cap_left(store, profile, now_dt, win["begin"])
    workers = int(pacing["apply_workers"])
    parallel = _parallel(workers, ready)
    run_s, measured = run_seconds(store, now_dt)
    gap_s = (pacing["apply_gap_min"] + pacing["apply_gap_max"]) / 2.0
    ceiling = int(parallel * win["seconds"] // max(1.0, run_s + gap_s))
    eligible = len(ready) + in_flight
    companies = len({str(r.get("company") or "").lower() for r in ready})
    cooldown_days = int(pacing["company_cooldown_days"])

    limits = [(ceiling, "hours")] + ([] if cap_left is None else [(cap_left, "cap")])
    by_company = eligible if cooldown_days <= 0 else min(eligible, companies + in_flight)
    limits.append((by_company, "cooldown" if cooldown_days > 0 and (found["cooldown"] or by_company < eligible) else "ready"))
    expected, binding = min(limits, key=lambda x: (x[0], ("cap", "hours", "cooldown", "ready").index(x[1])))
    signed = _signed_in(store, profile, mode, win["seconds"], run_s, now_dt)
    if signed["expected"]:
        expected += signed["expected"]
        if cap_left is not None and expected >= cap_left:
            expected, binding = cap_left, "cap"
    measured_share = fillable_share(store, now_dt)
    share = measured_share["share"]
    n_self, n_need = by_itself(min(ceiling, by_company) + signed["expected"], cap_left, share)
    if mode == "off":
        expected, binding = 0, "off"
    elif mode == "review":
        expected, binding = 0, "review"
    if mode in ("off", "review"):
        n_self, n_need = 0, 0
    span = _span(win["seconds"])
    when = (f"from now until {win['end']:%H:%M}" if win["open_now"] else
            f"from {win['begin']:%H:%M} to {win['end']:%H:%M}" + (f" on {win['begin']:%A}" if win["begin"].date() != now_dt.date()
                                                                    and not win["all_day"] else ""))
    limit_text = {
        "off": "applying is off",
        "review": "Review mode, where each form waits for you to check and submit it",
        "cap": f"the daily limit of {cap}",
        "hours": "the applying hours",
        "cooldown": (f"one application per company every {_plural(cooldown_days, 'day')}, and "
                     f"{_plural(by_company, 'company has', 'companies have')} a job ready"),
        "ready": (f"only {_plural(eligible + signed['ready'] + signed['in_flight'], 'job is', 'jobs are')} ready"
                  if eligible == fresh else
                  f"only {_plural(eligible + signed['ready'] + signed['in_flight'], 'job')} can be tried"),
    }[binding]
    if binding == "off":
        headline = "Applying is off, so jobwatch applies to nothing by itself tonight."
    elif binding == "review":
        headline = "Review mode fills each form for you to check, so nothing goes out while you are away."
    elif practice and n_self is not None:
        headline = (f"Practice run: about {_plural(n_self, 'form')} will be filled completely {when} and nothing sent; about "
                    f"{n_need} will stop on a question (limited by {limit_text}).")
    elif practice:
        headline = (f"Practice run: jobwatch can fill up to {_plural(expected, 'form')} {when} and send nothing, limited by "
                    f"{limit_text}; how many will stop on a question is not measured yet.")
    elif n_self is not None:
        headline = (f"About {_plural(n_self, 'application')} will go out by themselves {when}; about {n_need} will need you "
                    f"(limited by {limit_text}).")
    else:
        headline = (f"jobwatch may send up to {_plural(expected, 'application')} {when}, limited by {limit_text}; how many "
                    "forms will stop on a question and need you is not measured yet.")
    alert, assist = found["alert"], found["assist"]
    needs = alert + assist
    lanes_ready = int(signed["ready"])
    total = fresh + lanes_ready         # the signed-in sites' own sentences below count the same jobs "ready"
    sentences = [f"{_plural(total, 'job')} {'is' if total == 1 else 'are'} ready to apply to"
                 + (f" ({lanes_ready} of them on your signed-in sites)" if lanes_ready else "")
                 + (f", and {_plural(retries, 'job')} tried before may be tried again" if retries else "")
                 + (f" ({in_flight} already waiting or running)" if in_flight else "") + (" (and more not counted)" if found["more"]
                                                                                       else "") + "."]
    if needs:
        sentences.append(f"{_plural(needs, 'job')} in your scope need you: {alert} on sites jobwatch cannot fill and {assist} on "
                         "sites where you check the form and submit it.")
    if found["cooldown"] and cooldown_days > 0:
        sentences.append(f"{_plural(found['cooldown'], 'job')} wait for the company cooldown (one application per company every "
                         f"{_plural(cooldown_days, 'day')}).")
    if found["paused"]:
        sentences.append(f"{_plural(found['paused'], 'job')} wait because their application site keeps failing and is paused.")
    sentences += [_signed_in_sentence(site, when) for site in signed["sites"]
                  if site["ready"] or site["in_flight"] or site["paused_until"] or site["signed_out"]]
    sentences.append("Practice mode sends nothing, so the daily limit is not used." if cap_left is None else
                     f"The daily limit leaves {cap_left} of {cap} applications for this window.")
    sentences.append(f"The applying hours give {span} {when}." if not win["all_day"] else
                     f"jobwatch applies all day; {span} are left until the daily limit starts again at midnight.")
    sentences.append(f"{_plural(parallel, 'application')} at a time at about {_span(run_s + gap_s)} each "
                     + ("(measured on recent applications)" if measured else "(an estimate: nothing was measured yet)")
                     + f" fit about {ceiling} in that time.")
    if mode in ("off", "review"):
        pass
    elif share is None:
        sentences.append(f"Not measured yet: fewer than {SHARE_MIN} tries in the last {SHARE_DAYS} days, so how many forms will "
                         "stop on a question and need you is not known.")
    else:
        sentences.append(f"{int(round(share * 100))}% of the last {measured_share['attempts']} tries finished without you, so "
                         f"about {n_self} will go out by themselves and about {n_need} will need you."
                         if not practice else
                         f"{int(round(share * 100))}% of the last {measured_share['attempts']} tries finished without you, so "
                         f"about {n_self} forms will be filled completely and about {n_need} will stop on a question.")
    sentences.append(headline)
    return {"mode": mode, "practice": practice,
            "window": {"open_now": win["open_now"], "begin": win["begin"].isoformat(timespec="seconds"),
                       "end": win["end"].isoformat(timespec="seconds"), "hours_left": round(win["seconds"] / 3600.0, 2),
                       "all_day": win["all_day"]},
            "ready": fresh, "retries": retries, "in_flight": in_flight, "eligible": eligible, "more": found["more"],
            "fillable_share": None if share is None else round(share, 3), "share_attempts": measured_share["attempts"],
            "expected_by_itself": n_self, "expected_need_you": n_need,
            "needs_person": {"total": needs, "alert": alert, "assist": assist},
            "waiting": {k: found[k] for k in ("cooldown", "duplicate", "suppressed", "paused")}, "companies": companies,
            "cap": {"limit": cap, "left": cap_left},
            "throughput": {"workers": workers, "parallel": parallel, "run_seconds": round(run_s, 1), "measured": measured,
                           "gap_seconds": gap_s, "ceiling": ceiling},
            "expected": int(expected), "binding": binding, "limit_text": limit_text, "headline": headline, "sentences": sentences,
            "signed_in": signed}


def _category(label: str, options) -> str:
    try:
        from .apply import resolver
        from .apply.forms import Question
        why = resolver.learn_block(Question(label=label, required=True, kind="text", options=list(options or [])), "")
    except Exception:
        why = ""
    return CATEGORIES.get(why, "question")


def unblockers(store, limit: int = 20) -> List[Dict[str, Any]]:
    """The unanswered required questions that hold jobs in Needs you, grouped as the Needs you page groups them
    (engine.question_groups), the one that holds the most jobs first, at most `limit`: [{"key", "label", "kind", "options",
    "jobs" (distinct jobs it holds), "job_ids", "category" (demographics, work authorisation or legal, legal, consent, pay, essay,
    relationships or question), "sensitive", "href" (where it is answered: its form on Needs you), "text" (a plain sentence)}].
    Never raises ([])."""
    try:
        groups = engine.question_groups(store)
    except Exception:
        return []
    out: List[Dict[str, Any]] = []
    for g in groups[:max(0, int(limit))]:
        n = len(g.job_ids)
        out.append({"key": g.key, "label": g.label, "kind": g.kind, "options": list(g.options), "jobs": n,
                    "job_ids": list(g.job_ids), "category": _category(g.label, g.options), "sensitive": bool(g.sensitive),
                    "href": f"{NEEDS_HREF}?ask={g.key}#asked-q-{g.key}",
                    "text": f"\"{g.label}\" holds {_plural(n, 'job')}: answer it once in Needs you and "
                            f"{'it goes' if n == 1 else 'they go'} out again."})
    return out
