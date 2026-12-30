"""Orchestration: watch cycles, market sweeps, alerts and auto-apply queueing (the apply queue itself is in applyqueue.py).

Other packages (sources, matching, apply) are imported lazily through the three accessor functions below so this module
loads even when they are missing and so tests can swap them for fakes.
"""
from __future__ import annotations

import importlib.util
import copy
import inspect
import json
import os
import re
import sys
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime, timedelta, timezone
from typing import Callable, Dict, List, Optional
from urllib.parse import urlsplit

from . import domains as _domains
from . import net
from . import notify as _notify
from . import paths
from . import posting_time
from .models import (AUTO_MIN_SCORE_LIMITS, AUTO_SCOPE_DEFAULT, AUTO_SCOPES, FAMILIES, FINAL_APP_STATUSES, MAX_APPLY_PER_DAY,
                     POSTING_AGE_LIMITS, Company, Profile)

MAX_WORKERS = 12          # board reads in flight at once, at most (setting market_workers, MARKET_WORKERS by default)
MARKET_WORKERS = 12       # measured 2026-12-30: a full sweep took 8.0 min at 12 workers and 12.4 min at 6, no HTTP 429 either way
DREAM_WORKERS = 4
DESC_BUDGET = 150         # description fetches per cycle for new jobs (DESC_WORKERS at a time, per-source limits below)
EMPTY_BOARD_MIN = 3       # a board that returns nothing while this many of its jobs are stored is reported
ALERT_OS_LIMIT = 3        # at most this many OS popups per cycle, then one summary
NOTIFY_MIN_KEY = "notify_min_score"     # settings: a job scoring at least this gets one loud alert (Settings)
NOTIFY_MIN_DEFAULT = 80
NOTIFY_MIN_LIMITS = (50, 100)
DOMAIN_MODES = ("prefer", "focus", "off")
COMPANY_DOMAINS_KEY = "company_domains"      # settings cache: {company: {domain: strength}}
MAP_SAMPLE_JOBS = 40      # jobs per company used to build the company domain map
MAP_SAMPLE_CHARS = 6000   # description characters per job used for it
VERDICTS = ("auto", "assist", "alert")       # apply.runner.preflight verdicts
LEAD_DESC_BUDGET = 10     # description fetches per add_leads call
UNUSUAL_DESC_BUDGET = 300  # unusual-title description fetches per cycle (setting unusual_desc_budget)
UNUSUAL_BUDGET_LIMITS = (0, 2000)
DESC_WORKERS = 6           # description fetches in flight at once
DESC_PER_SOURCE = 3        # ... from one source
DESC_ONE_AT_A_TIME = frozenset({"workable"})     # sources that answer bursts with HTTP 429 (docs/SOURCES.md)
DESC_FAILS_IN_A_ROW = 3    # a source failing this many fetches in a row, or answering 429/403 once, is left for the cycle
DESC_GONE_STATUSES = (404, 410)   # the posting is gone: not a failure of its source
DESC_RETRY_GONE_S = 24 * 3600     # a gone posting is not asked for its description again for this long
DESC_RETRY_FAILED_S = 6 * 3600    # nor one whose fetch failed or came back empty (5xx, timeout, a source without descriptions)
DESC_RETRY_MAX = 50_000           # jobs remembered for that; the oldest are forgotten first
FIT_FETCH_ORDER = {"strong": 0, "stretch": 1}   # descriptions read first, and the only ones on a first scan (_score_new)
UNUSUAL_LAST_KEY = "unusual_last"
MAX_IMPORT_NAMES = 200
LEAD_BOARDS_KEY = "lead_boards"              # settings: boards that only hold jobs added from pasted leads (not baselined)
# apply_workers: parallel unattended applications (Auto mode); apply_headless: those run in a headless browser;
# strict_captcha: 1 = never auto-submit a form that embeds ANY CAPTCHA, even an invisible one (0: only a visible challenge blocks).
# apply_hours_start / apply_hours_end: whole hours (this computer's local time) between which jobwatch applies on its own; equal = all
# day, start > end crosses midnight. apply_days: the weekdays it applies on, a bitmask (bit 0 Monday ... bit 6 Sunday), 127 = every day.
# rehearsal: 1 = practice mode, Auto mode reads, plans, opens and fills every form and never clicks Submit (see practice_on).
# trust_seen_vendors: 1 = a vendor whose confirmation you completed by hand may apply by itself (apply/learned.py, PROMOTABLE only).
PACING_DEFAULTS = {"company_cooldown_days": 7, "apply_gap_min": 5, "apply_gap_max": 15, "apply_workers": 10, "apply_headless": 1,
                   "strict_captcha": 0, "apply_job_timeout_s": 300, "apply_hours_start": 0, "apply_hours_end": 0, "apply_days": 127,
                   "rehearsal": 0, "trust_seen_vendors": 0}
PACING_MIGRATION_KEY = "pacing_defaults_v2"   # settings: the old defaults (3 at a time, 20-60 s gap) were moved to the new ones
ORPHAN_GRACE_S = 15 * 60          # a QUEUED row nothing works on is released as ERROR once it is this old (0 at startup)
RECOVER_ORPHANS = True            # the command-line one-shot run turns this off: another process may own the queued rows
CANDIDATE_WINDOW = 200            # best-fit candidates one queueing pass looks at (cooldown and duplicates thin them out)
LAST_KICK_KEY = "last_kick"       # settings: what the latest queueing pass did, shown as the queue's status line
APPLY_RETRIES = 2                 # ERROR / NO_BROWSER: at most this many more attempts (NEEDS_HUMAN, SKIPPED: never)
RETRY_BACKOFF_S = 10 * 60         # between two attempts of the same job
APPLIED_STATUSES = tuple(x for x in FINAL_APP_STATUSES if x != "NOT_INTERESTED")   # the application went out (or may have)
clock: Callable[[], float] = time.time     # replaceable: tests move time forward for the retry backoff


# ------------------------------------------------------------------------------------ lazy module accessors
def sources():
    from . import sources as s
    return s


def matching():
    from . import matching as m
    return m


class _ApplyApi:
    """Thin facade over jobwatch.apply so the engine/UI talk to one object (replaceable in tests)."""

    def __init__(self):
        from .apply import answers, resolver, runner
        self.load_answers, self.save_answers, self.add_rule = answers.load_answers, answers.save_answers, answers.add_rule
        self.add_pending, self.resolve_pending = answers.add_pending, answers.resolve_pending
        self.build_plan, self.run_apply = resolver.build_plan, runner.run_apply
        self.default_answers = getattr(answers, "default_answers", lambda: {"rules": []})
        self.preflight = getattr(runner, "preflight", None)


def apply_api():
    return _ApplyApi()


# ----------------------------------------------------------------------------------------- profile storage
_PROFILE_FIELDS = {f.name: f for f in fields(Profile)}


def profile_exists() -> bool:
    return paths.profile_path().exists()


PROFILE_UNREADABLE_TEXT = ("Could not read your profile file (profile.json), so jobwatch uses the default settings until it "
                           "can be read")
_profile_problem = {"error": "", "told": ""}


def load_profile(strict: bool = False) -> Profile:
    """The saved profile. A file that exists but cannot be read (tried 3 times: on Windows a reader can meet the file while it is
    being replaced) or holds no settings object: `strict` raises that error; otherwise the defaults come back, which
    is the same as no profile (applying is off), and apply_tick logs PROFILE_UNREADABLE_TEXT once."""
    p = Profile()
    data, error = None, None
    for attempt in range(3):
        try:
            data = json.loads(paths.profile_path().read_text(encoding="utf-8"))
            error = None if isinstance(data, dict) else ValueError("the profile is not a settings object")
            break
        except FileNotFoundError as e:
            error = e
            break
        except Exception as e:
            error = e
            if not isinstance(e, OSError):
                break
            if attempt < 2:
                time.sleep(0.05)
    if error is not None:
        if not isinstance(error, FileNotFoundError):
            _profile_problem["error"] = type(error).__name__
        if strict:
            raise error
        return p
    _profile_problem["error"] = ""
    for k, v in data.items():
        f = _PROFILE_FIELDS.get(k)
        if f is None:
            continue
        try:
            if k == "max_posting_age_days" and isinstance(v, bool):
                continue
            cur = getattr(p, k)
            if isinstance(cur, bool):
                v = bool(v)
            elif isinstance(cur, float):
                v = float(v)
            elif isinstance(cur, int):
                v = int(v)
            elif isinstance(cur, list):
                if k == "past_employers" and isinstance(v, str):
                    v = re.split(r"[,;\n]", v)
                v = [str(x) for x in v] if isinstance(v, list) else cur
            elif isinstance(cur, str):
                v = str(v)
            setattr(p, k, v)
        except (TypeError, ValueError, OverflowError):
            continue
    if p.domain_mode not in DOMAIN_MODES:
        p.domain_mode = "prefer"
    if p.auto_scope not in AUTO_SCOPES:
        p.auto_scope = AUTO_SCOPE_DEFAULT
    p.max_posting_age_days = max_posting_age(p)
    p.domains = list(dict.fromkeys(d for d in p.domains if d in _domains.DOMAINS))
    p.past_employers = list(dict.fromkeys(e.strip() for e in p.past_employers if e.strip()))
    return p


_profile_lock = threading.RLock()


def save_profile(p: Profile) -> None:
    path = paths.profile_path()
    with _profile_lock:
        tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        try:
            tmp.write_text(json.dumps(p.asdict(), indent=2), encoding="utf-8")
            os.replace(tmp, path)
        finally:
            try:
                tmp.unlink()
            except OSError:
                pass
    _coverage_cache.clear()


def update_profile(change: Callable[[Profile], None]) -> None:
    """Read the saved profile, apply `change`, write it back: one step, so a save made in between is never overwritten."""
    with _profile_lock:
        disk = load_profile()
        change(disk)
        save_profile(disk)


def auto_mode(p: Profile) -> str:
    if not p.auto_apply:
        return "off"
    return "auto" if p.auto_submit else "review"


def set_auto_mode(p: Profile, mode: str) -> None:
    p.auto_apply = mode in ("review", "auto")
    p.auto_submit = mode == "auto"


def _accepts(fn, name: str) -> bool:
    """True when `fn` takes the keyword argument `name` (or **kwargs): older/fake implementations keep working."""
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False
    return name in params or any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())


def _takes_company_domains(fn) -> bool:
    return _accepts(fn, "company_domains")


def _companysignal():
    try:
        from . import companysignal as cs
        return cs
    except Exception:
        return None


def _signal_invalidate() -> None:
    fn = getattr(_companysignal(), "invalidate", None)
    if fn is not None:
        try:
            fn()
        except Exception:
            pass


def _scorer(profile: Profile, cmap: Optional[dict], store=None) -> Callable:
    """`score(job)` bound to the profile, the company domain map and, with a `store`, each job's company signal
    (companysignal.lookup: dream company, tier, rating). Older/fake scorers without those parameters still work."""
    fn = matching().score
    kw = {"company_domains": cmap} if cmap and _takes_company_domains(fn) else {}
    look = getattr(_companysignal(), "lookup", None) if store is not None and _accepts(fn, "signal") else None
    if look is None:
        return lambda job: fn(job, profile, **kw)

    def score(job):
        try:
            sig = look(store, job.company or "", job.source or "", job.token or "")
        except Exception:
            sig = None
        return fn(job, profile, signal=sig, **kw)
    return score


_rescore_lock = threading.Lock()
SCORE_VERSION_KEY = "score_version"     # settings: matching.SCORE_VERSION of the stored scores


def rescore_async(store, profile: Profile) -> threading.Thread:
    """Re-score every stored job after the profile, the domain map or the dream list changed, or the scorer's version
    (Store.upsert_jobs only ever upgrades tiers). Runs in a background thread (one re-score at a time); returns the thread."""
    def work():
        with _rescore_lock:
            try:
                version = getattr(matching(), "SCORE_VERSION", None)
                score = _scorer(profile, company_domain_map(store), store)
                n = store.rescore_all(score)
                if version is not None:
                    store.set_setting(SCORE_VERSION_KEY, version)
                _coverage_cache.clear()
                store.log_event("info", f"re-scored {n} job(s)")
                alert_due(store, profile)
            except Exception as e:
                try:
                    store.log_event("warn", f"re-score failed: {type(e).__name__}")
                except Exception:
                    pass
    t = threading.Thread(target=work, name="jobwatch-rescore", daemon=True)
    t.start()
    return t


def rescore_on_version(store, profile: Optional[Profile] = None, now: Optional[float] = None) -> Optional[threading.Thread]:
    """At startup: one full re-score when matching.SCORE_VERSION differs from the version the stored scores were made with
    (it counts as the day's re-score, RESCORED_AT_KEY). -> the re-score thread, None when nothing was due. Never raises."""
    try:
        version = getattr(matching(), "SCORE_VERSION", None)
        if version is None or store.get_setting(SCORE_VERSION_KEY) == version:
            return None
        store.set_setting(RESCORED_AT_KEY, time.time() if now is None else float(now))
        return rescore_async(store, profile or (load_profile() if profile_exists() else Profile()))
    except Exception:
        return None


RESCORE_EVERY_S = 24 * 3600.0     # one full re-score a day: the freshness part of a stored score falls as its posting ages
RESCORED_AT_KEY = "rescored_at"   # settings: when the latest daily (or score-version) re-score started, epoch seconds


def rescore_if_stale(store, now: Optional[float] = None, every: float = RESCORE_EVERY_S) -> Optional[threading.Thread]:
    """The scheduler's housekeeping: one full re-score when none started in the last `every` seconds (never, or a clock that
    went back counts as due). -> the re-score thread, None when nothing was due. Never raises."""
    try:
        now = time.time() if now is None else float(now)
        last = store.get_setting(RESCORED_AT_KEY)
        if isinstance(last, (int, float)) and not isinstance(last, bool) and 0 <= now - float(last) < every:
            return None
        store.set_setting(RESCORED_AT_KEY, now)
        return rescore_async(store, load_profile() if profile_exists() else Profile())
    except Exception:
        return None


def dream_changed(store) -> Optional[threading.Thread]:
    """A dream company was added or removed: the company signal forgets its cache and every stored job is scored again (a dream
    company's jobs rank higher). Never raises."""
    _signal_invalidate()
    try:
        return rescore_async(store, load_profile() if profile_exists() else Profile())
    except Exception:
        return None


# ----------------------------------------------------------------------------------------------- domains
_domains_lock = threading.Lock()


def build_company_domain_map(store) -> dict:
    """{company: {domain: strength}} aggregated over a sample of each stored company's jobs."""
    out = {}
    for name in store.company_names():
        d = _domains.company_domains(store.company_job_sample(name, MAP_SAMPLE_JOBS, MAP_SAMPLE_CHARS))
        if d:
            out[name] = d
    return out


def company_domain_map(store) -> dict:
    """The cached company domain map (settings key "company_domains"); rebuilt and saved when missing. Never raises."""
    try:
        m = store.get_setting(COMPANY_DOMAINS_KEY)
    except Exception:
        m = None
    if isinstance(m, dict):
        return m
    try:
        m = build_company_domain_map(store)
        store.set_setting(COMPANY_DOMAINS_KEY, m)
    except Exception:
        m = {}
    return m


def _map_shape(m) -> dict:
    return {c: tuple(_domains.top_domains(d, 2)) for c, d in (m or {}).items() if isinstance(d, dict)}


def refresh_domains(store, profile: Profile, *, force: bool = False, wait: bool = False) -> List[str]:
    """Rebuild the company domain map and, when profile.domains_auto (or force), re-infer the user's domains; saves the profile
    when they changed and re-scores stored jobs when the domains or the map changed (`wait` joins that re-score, max 120 s, after the
    domains lock is released).
    The map is refreshed even when domains_auto is off (it only describes companies). Thread-safe; never raises."""
    current = list(getattr(profile, "domains", None) or [])
    try:
        with _domains_lock:
            try:
                old_map = store.get_setting(COMPANY_DOMAINS_KEY)
            except Exception:
                old_map = None
            cmap = build_company_domain_map(store)
            store.set_setting(COMPANY_DOMAINS_KEY, cmap)
            new = current
            if profile.domains_auto or force:
                new = _domains.infer_user_domains(store, profile, company_map=cmap)
            changed = new != current
            if changed:
                profile.domains = list(new)
                if profile_exists():
                    def set_domains(disk: Profile) -> None:
                        if disk.domains_auto or force:
                            disk.domains = list(new)
                    update_profile(set_domains)
                try:
                    store.log_event("info", "detected domains: " + (", ".join(_domains.LABELS.get(d, d) for d in new) or "none"))
                except Exception:
                    pass
            rescore = changed or _map_shape(old_map) != _map_shape(cmap)
        if rescore:         # outside the lock: a slow re-score must never hold up a profile save that also refreshes domains
            t = rescore_async(store, profile)
            if wait:
                t.join(120)
        return list(new)
    except Exception as e:
        try:
            store.log_event("warn", f"domain detection failed: {type(e).__name__}")
        except Exception:
            pass
        return current


def clean_families(values) -> List[str]:
    out = [v for v in values if v in FAMILIES]
    return out or ["backend"]


# ------------------------------------------------------------------------------------------------ results
@dataclass
class CycleResult:
    kind: str = "watch"                 # watch | market
    started: float = 0.0
    finished: float = 0.0
    companies: int = 0
    fetched: int = 0
    new: int = 0
    strong: int = 0
    stretch: int = 0
    baselined: int = 0                  # companies whose first scan was stored silently
    errors: int = 0
    queued_apply: int = 0
    discovered: int = 0                 # new jobs found through discovery (search API results); also counted in `new`
    duplicates: int = 0
    error_messages: List[str] = field(default_factory=list)
    empty_boards: int = 0               # boards that returned no jobs although jobs of theirs are stored (changed or blocking us?)
    by_source: dict = field(default_factory=dict)   # source -> {companies, fetched, new, errors, empty}
    seconds: float = 0.0                # the whole run
    list_seconds: float = 0.0           # reading the boards (market sweep: without the description backlog)
    bytes: int = 0                      # bytes on the wire (market sweep, metered)
    boards_total: int = 0               # boards in the market registry (market sweep), dream rows read (dream lane)
    boards_ok: int = 0
    boards_failed: int = 0
    boards_skipped: int = 0             # not asked: their site answered HTTP 429 earlier (net.Meter holds)
    http_429: int = 0
    http_403: int = 0
    hosts: dict = field(default_factory=dict)       # host -> {requests, bytes, seconds, 429, 403, skipped}
    mode: str = ""                      # market sweep: "full" or "sliced" (sweep_plan)
    slice: Optional[int] = None
    workers: int = 0

    def source_stat(self, source: str) -> dict:
        return self.by_source.setdefault(str(source), {"companies": 0, "fetched": 0, "new": 0, "errors": 0, "empty": 0})

    def asdict(self):
        return asdict(self)

    def summary(self) -> str:
        label = {"market": "Market sweep", "feeds": "Job feeds"}.get(self.kind, "Dream companies check")
        s = (f"{label}: {self.companies} {'feeds' if self.kind == 'feeds' else 'companies'}, {self.fetched} jobs seen, "
             f"{self.new} new ({self.strong} strong, {self.stretch} stretch)")
        if self.baselined:
            s += f", {self.baselined} first-time scan(s) stored silently"
        if self.discovered:
            s += f", {self.discovered} found by discovery"
        if self.duplicates:
            s += f", {self.duplicates} duplicates merged"
        if self.errors:
            s += f", {self.errors} source error(s)"
        if self.boards_skipped:
            s += f", {self.boards_skipped} board(s) skipped because their site asked to slow down"
        if self.empty_boards:
            s += f", {self.empty_boards} board(s) returned no jobs"
        if self.seconds:
            s += f", {self.seconds:.0f} s"
        return s


def _redact(msg, secrets) -> str:
    msg = str(msg)
    for v in secrets or ():
        if v:
            msg = msg.replace(v, "****")
    return msg


def _emitter(store, on_event: Optional[Callable], secrets=()) -> Callable:
    """emit(level, msg) -> event log + optional callback. Any value in `secrets` (API keys) is masked first."""
    def emit(level: str, msg: str) -> None:
        msg = _redact(msg, secrets)
        try:
            store.log_event(level, msg)
        except Exception:
            pass
        if on_event:
            try:
                on_event(level, msg)
            except Exception:
                pass
    return emit


# ----------------------------------------------------------------------------------------- apply worker
# The two-lane apply queue (unattended pool for Auto mode, one visible assist lane) lives in applyqueue.py; re-exported here.
from .applyqueue import (APPLY, ASSIST, AUTO_QUEUE_CAP, JOB_TIMEOUT_LIMITS, JOB_TIMEOUT_S,  # noqa: E402,F401
                         MAX_WORKERS as APPLY_MAX_WORKERS, NEEDS_QUEUE_CAP, UNATTENDED, ApplyWorker, unattended_block)
from . import guards as _guards  # noqa: E402
from .ext import guard as _ext_guard  # noqa: E402
from .ext import health as _ext_health  # noqa: E402
from .ext import pairing as _ext_pairing  # noqa: E402
from .ext import queue as _ext_queue  # noqa: E402
from .ext import reasons  # noqa: E402
from .queuesets import QueueSets, queue_sets  # noqa: E402,F401


def _preflight(api, job, plan=None) -> tuple:
    """(verdict, reason) from apply.runner.preflight; ("", "") when unavailable or it fails (then nothing is skipped)."""
    fn = getattr(api, "preflight", None)
    if fn is None:
        return "", ""
    try:
        verdict, why = fn(job) if plan is None else fn(job, plan)
    except Exception:
        return "", ""
    return (verdict, str(why or "")) if verdict in VERDICTS else ("", "")


_PARKED_VERDICT_RE = re.compile(r"^\d+ required question\(s\) need you\b")   # apply.runner.preflight: questions, no visible checkbox


def _site_verdict(row: dict) -> bool:
    """The stored verdict of a vendor that can learn its confirmation (apply.learned.PROMOTABLE) came from the site alone: "auto",
    or "assist" with the vendor's own assist-only reason. It changes when the vendor is promoted or dropped back."""
    from .apply import learned, runner
    src = str(row.get("source") or "")
    if src not in learned.PROMOTABLE:
        return False
    return row.get("apply_verdict") == "auto" or (row.get("apply_verdict") == "assist"
                                                  and str(row.get("apply_reason") or "") == runner.ASSIST_ONLY_SOURCES.get(src))


def fresh_verdict(store, row: dict) -> dict:
    """A job parked for questions keeps the "assist" verdict its plan had then ("N required question(s) need you ..."), also once
    they are answered. That verdict is worked out again without a plan (pure, no network), so the job is judged by its site as
    it is now; so is the site-only verdict of a vendor that learns its confirmation (_site_verdict: promoted or dropped back
    since). Every other verdict stays (a visible CAPTCHA checkbox, an assist-only or alert site). Updates `row` and the store;
    returns `row`. Never raises."""
    try:
        parked = row.get("apply_verdict") == "assist" and _PARKED_VERDICT_RE.match(str(row.get("apply_reason") or ""))
        if not parked and not _site_verdict(row):
            return row
        jid = int(row["id"])
        v, why = _preflight(apply_api(), store.get_job(jid) or row)
        if v and (v, why) != (row.get("apply_verdict"), str(row.get("apply_reason") or "")):
            store.set_verdict(jid, v, why)
            row["apply_verdict"], row["apply_reason"] = v, why
    except Exception:
        pass
    return row


def _plan_categories(plan, missing) -> List[str]:
    """Why the missing questions could not be answered (captcha, code, essay, unknown question, ...)."""
    try:
        cats = plan.categories() if hasattr(plan, "categories") else {}
    except Exception:
        cats = {}
    if not cats:
        why = getattr(plan, "why", None) or {}
        cats = {why.get(getattr(q, "label", ""), "unknown question"): 1 for q in missing}
    return list(cats) or ["unknown question"]


def _deep_link(row: dict) -> str:
    link = str(row.get("apply_url") or row.get("url") or "")
    return link if re.match(r"^https?://", link, re.I) else ""


def _apply_now_alert(row: dict, os_level: bool = True) -> None:
    """Loud alert for a strong job on a site jobwatch cannot fill: open the link and apply yourself."""
    where = f" ({row['location']})" if row.get("location") else ""
    why = str(row.get("apply_reason") or "")
    tail = (why[:1].upper() + why[1:]) if why else "Open the posting and apply now."
    _notify.notify(f"NEW STRONG MATCH - APPLY NOW: {row.get('company', '')}", f"{row.get('title', '')}{where}. {tail}", True,
                   "Strong match. Apply on the site now.", link=_deep_link(row) or f"/job/{row['id']}",
                   job_id=row["id"], os_level=os_level)


# ------------------------------------------------------------------------------------------- baseline state
_baseline_lock = threading.Lock()


def _load_baselines(store) -> set:
    try:
        return set(store.get_setting("baselined", []) or [])
    except Exception:
        return set()


def _save_baselines(store, new: set) -> None:
    if not new:
        return
    with _baseline_lock:
        cur = _load_baselines(store)
        try:
            store.set_setting("baselined", sorted(cur | new))
        except Exception:
            pass


# --------------------------------------------------------------------------------------------- ingestion
def _unusual_budget(store) -> int:
    lo, hi = UNUSUAL_BUDGET_LIMITS
    try:
        return max(lo, min(hi, int(store.get_setting("unusual_desc_budget", UNUSUAL_DESC_BUDGET))))
    except Exception:
        return UNUSUAL_DESC_BUDGET


class _Ctx:
    def __init__(self, store, profile, emit, res, secrets=()):
        self.store, self.profile, self.emit, self.res = store, profile, emit, res
        self.secrets = tuple(secrets)
        self.baselines = _load_baselines(store)
        try:
            self.lead_boards = set(store.get_setting(LEAD_BOARDS_KEY, []) or [])
        except Exception:
            self.lead_boards = set()
        self.new_baselines: set = set()
        self.desc_budget = DESC_BUDGET
        self.os_alerts = 0
        self.suppressed = 0
        self.suppressed_ids: List[int] = []    # told without a popup: the "More new jobs" alert lists them
        self.src_info = None
        self.score: Optional[Callable] = None
        self.fetched_ok = 0
        self.api = None
        self.pacer: Optional[_Pacer] = None
        self.auto_rows: List[dict] = []     # new jobs cleared for auto-apply; queued in apply_order_key order at the end
        self.ident: Optional[dict] = None
        self.unusual_budget = _unusual_budget(store)
        self.unusual_fetched = 0
        self.unusual_tried: set = set()
        self.desc_fails: dict = {}          # source -> description fetches failed in a row
        self.desc_blocked: set = set()      # sources left alone for the rest of the cycle (_fetch_descriptions)
        self.empty_names: List[str] = []
        self.alerted: set = set()
        self.notify_min = notify_min(store)
        self.quiet_ids: set = set()         # stored by this cycle's first scans: their alert is the summary (_first_scan_summary)
        self.skip_names: Optional[set] = None
        self.defer_desc = False             # market sweep: no description fetch while boards are read (_fit_backlog after)
        self.meter = None                   # market sweep: net.Meter of every request

    def applyable(self, source: str) -> bool:
        if self.src_info is None:
            try:
                self.src_info = sources().list_sources()
            except Exception:
                self.src_info = {}
        info = self.src_info.get(source)
        if info is None:
            return False
        return bool(info.get("applyable") if isinstance(info, dict) else getattr(info, "applyable", False))

    def apply(self):
        if self.api is None:
            try:
                self.api = apply_api()
            except Exception:
                self.api = False
        return self.api or None


# ------------------------------------------------------------------------------------------ auto-apply rules
def _posted_time(row: dict, now: Optional[datetime] = None) -> posting_time.PostedTime:
    # posted_ts was normalised when the job was stored; re-reading `posted` would let "3 days ago" drift.
    if row.get("posted_conf"):
        return posting_time.normalize(row.get("posted_ts") or None, now=now)
    return posting_time.normalize(row.get("posted") or None, now=now)


def _num(v) -> float:
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def apply_order_key(row: dict) -> tuple:
    """Sort key (ascending) for every apply queueing decision: best fit score first, then the newest posting time (first_seen
    when it is unknown), then id."""
    return (-_num(row.get("score")), -posting_time.sort_key(_posted_time(row), row.get("first_seen") or ""),
            int(_num(row.get("id"))))


def min_score(profile: Profile) -> int:
    """The lowest fit score applied to automatically (Profile.auto_min_score), clamped to its limits."""
    lo, hi = AUTO_MIN_SCORE_LIMITS
    try:
        return max(lo, min(hi, int(profile.auto_min_score)))
    except (TypeError, ValueError, AttributeError):
        return Profile().auto_min_score


def _norm_words(s) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", str(s or "").lower()))


def _identity(row: dict) -> tuple:
    """The same opening on two boards: company + normalised title + location."""
    return (_norm_words(row.get("company")), _norm_words(row.get("title")), _norm_words(row.get("location")))


class _Pacer:
    """Skip rules shared by every auto-queueing decision: alert verdicts, companies you are not interested in, the per-company
    cooldown and cross-board duplicates."""

    def __init__(self, store, applied_besides: Optional[int] = None):
        """`applied_besides`: a job id; the cooldown then comes only from the OTHER jobs of a company that were submitted
        (the check made just before a queued job is submitted: the job's own queued row must not cool its own company)."""
        self.days = _pacing(store)["company_cooldown_days"]
        try:
            self.suppressed = set(store.suppressed_companies())
        except Exception:
            self.suppressed = set()
        self.cooling: set = set()
        practice = practice_ids(store) if applied_besides is None else set()   # a practice fill cools nothing, is no duplicate
        if self.days > 0:
            since = datetime.fromtimestamp(time.time() - self.days * 86400).isoformat(timespec="seconds")
            if applied_besides is None:
                from .apply import runner as _runner        # Greenhouse's code step: its first Submit was pressed
                self.cooling = {str(r["company"]).lower() for r in store.latest_applications()
                                if (r.get("status") in _ACTIVE_STATUSES or (r.get("status") == "NEEDS_HUMAN"
                                                                            and r.get("note") == _runner.GH_CODE_NOTE))
                                and r.get("time", "") >= since and r.get("company") and int(r["job_id"]) not in practice}
            else:
                self.cooling = {str(r["company"]).lower() for r in store.latest_applications()
                                if r.get("status") in APPLIED_STATUSES and r.get("time", "") >= since and r.get("company")
                                and int(r["job_id"]) != int(applied_besides)}
        self.seen: dict = {}              # identity -> ids of jobs with that identity (a retried job is not its own duplicate)
        for r in store.applied_job_identities():
            if r.get("id") not in practice:
                self.seen.setdefault(_identity(r), set()).add(r.get("id"))

    def company_why_not(self, row: dict) -> str:
        """"suppressed" (you are not interested in the company), "cooldown" or ""."""
        if self.suppressed and _norm_words(row.get("company")) in self.suppressed:
            return "suppressed"
        company = str(row.get("company") or "").lower()
        if self.days > 0 and company and company in self.cooling:
            return "cooldown"
        return ""

    def why_not(self, row: dict) -> str:
        if row.get("apply_verdict") == "alert":
            return "alert"
        why = self.company_why_not(row)
        if why:
            return why
        if self.seen.get(_identity(row), set()) - {row.get("id")}:
            return "duplicate"
        return ""

    def take(self, row: dict) -> None:
        if self.days > 0 and row.get("company"):
            self.cooling.add(str(row["company"]).lower())
        self.seen.setdefault(_identity(row), set()).add(row.get("id"))


# The company cooldown counts sent applications (and the ones on their way, so two roles of a company never go out together);
# a job waiting for you, a manual one or a form filled for you cools nothing.
_ACTIVE_STATUSES = ("QUEUED", "SUBMITTED", "UNCONFIRMED")


def daily_cap(store=None) -> int:
    """The most applications jobwatch makes by itself per day (the profile's max_apply_per_day)."""
    try:
        return int((load_profile() if profile_exists() else Profile()).max_apply_per_day)
    except Exception:
        return Profile().max_apply_per_day


SENT_STATUSES = ("SUBMITTED", "UNCONFIRMED")
FILLED_OR_SENT = ("FILLED",) + SENT_STATUSES
CAP_TEXT = ("Daily limit reached: {done} of {cap} applications today. jobwatch carries on at midnight, or raise Applications per "
            "day in your profile.")


def cap_statuses(profile: Optional[Profile] = None) -> tuple:
    """The application statuses the daily cap counts: in Auto mode only applications that went out (SUBMITTED, UNCONFIRMED); in
    Review mode also the forms filled for you (FILLED), because there the cap limits the forms opened for a person."""
    try:
        if profile is None:
            profile = load_profile() if profile_exists() else Profile()
        return SENT_STATUSES if auto_mode(profile) == "auto" else FILLED_OR_SENT
    except Exception:
        return FILLED_OR_SENT


CAP_NIGHT_TEXT = ("Daily limit reached: {done} of {cap} applications since {since:%H:%M}. jobwatch carries on at {at:%H:%M}, or raise "
                  "Applications per day in your profile.")
CAP_CHECK_FAILED = "Could not check the daily limit, so applications are left for later."
WINDOW_CHECK_FAILED = "Could not check the applying hours, so applications are left for later."
_failing: set = set()        # safety checks that could not run (and were logged once) since they last worked


def _check_failed(store, key: str, text: str) -> None:
    """A safety check of Auto mode could not run: logged once until it works again (_check_ok)."""
    if key in _failing:
        return
    _failing.add(key)
    try:
        store.log_event("warn", text)
    except Exception:
        pass


def _check_ok(key: str) -> None:
    _failing.discard(key)


def cap_day_start(store, when=None) -> Optional[datetime]:
    """When the applying hours cross midnight (apply_hours_start > apply_hours_end) the daily cap counts per night: the cap day
    starts at the start hour, so 22:00 to 07:00 is one cap day. -> the start of the cap day `when` (default clock()) is in, None
    for the calendar day (every other window, and the default all-day one)."""
    p = _pacing(store)
    start, end = p["apply_hours_start"], p["apply_hours_end"]
    if start <= end:
        return None
    now = _local(when)
    begin = now.replace(hour=start, minute=0, second=0, microsecond=0)
    return begin if now >= begin else begin - timedelta(days=1)


def applied_today(store, profile: Optional[Profile] = None) -> int:
    """This cap day's applications as the daily cap counts them (counts.cap_count: cap_statuses, practice fills never; the cap
    day is cap_day_start's, else today). The one count behind the cap and "Applied today"."""
    from . import counts
    return counts.cap_count(store, profile)


def cap_reason(store) -> str:
    """CAP_TEXT (CAP_NIGHT_TEXT for a cap day that starts at night) with this cap day's numbers, CAP_CHECK_FAILED while the
    check cannot run. Never raises."""
    try:
        if "daily_cap" in _failing:
            return CAP_CHECK_FAILED
        since = cap_day_start(store)
        if since is not None:
            return CAP_NIGHT_TEXT.format(done=applied_today(store), cap=daily_cap(store), since=since,
                                         at=since + timedelta(days=1))
        return CAP_TEXT.format(done=applied_today(store), cap=daily_cap(store))
    except Exception:
        return CAP_CHECK_FAILED


def daily_cap_reached(store, running: int = 0) -> bool:
    """True when this cap day's applications (applied_today) plus the `running` ones already counted on this cap reach the daily
    cap. A check that cannot run (the profile file cannot be read, the store fails) counts as reached: nothing starts, and that
    is logged once (CAP_CHECK_FAILED). Never raises, and never takes a lock of the apply queue (the queue calls it while holding
    its own)."""
    try:
        profile = load_profile(strict=True) if profile_exists() else Profile()
        reached = applied_today(store, profile) + max(0, int(running)) >= int(profile.max_apply_per_day)
    except Exception:
        _check_failed(store, "daily_cap", CAP_CHECK_FAILED)
        return True
    _check_ok("daily_cap")
    return reached


def _room(store, profile: Profile, planned: int = 0) -> int:
    """How many more jobs may be queued now. Auto mode: AUTO_QUEUE_CAP minus what waits or runs in the unattended lane and what
    waits for the browser extension (the daily cap is enforced when a worker takes a job, so a queue may hold more than one day's
    worth). Review mode: forms open one at a time in your own browser, so the daily cap still limits how many wait."""
    waiting = _ext_load(store)
    if auto_mode(profile) == "auto":
        return AUTO_QUEUE_CAP - APPLY.lane_load(UNATTENDED) - waiting - planned
    try:
        done = applied_today(store, profile)
    except Exception:
        done = 0
    return min(AUTO_QUEUE_CAP, int(profile.max_apply_per_day) - done) - APPLY.pending() - waiting - planned


def _needs_count(store) -> int:
    """Jobs in Needs you that need a person."""
    try:
        sets = queue_sets(store)
        ids = sets.needs_you_ids
    except Exception:
        return 0
    try:                            # a Manual job is yours to apply to: it takes no room in Needs you
        manual = {int(r["job_id"]) for r in sets.rows if r.get("status") == "NEEDS_HUMAN"
                  and str(r.get("note") or "").startswith(MANUAL_PREFIX)}
    except Exception:
        manual = set()
    return len(set(ids) - manual)


AUTO_TIERS = {"strong": ("strong",), "stretch": ("strong", "stretch"), "all": ("strong", "stretch", "other")}


def auto_scope(profile: Profile) -> str:
    """Which jobs auto mode applies to (Profile.auto_scope, one of models.AUTO_SCOPES; anything else is the default)."""
    s = getattr(profile, "auto_scope", AUTO_SCOPE_DEFAULT)
    return s if s in AUTO_SCOPES else AUTO_SCOPE_DEFAULT


def auto_tiers(profile: Profile) -> tuple:
    """The fit tiers auto mode applies to in the profile's scope. Never "excluded" (not a software engineering role)."""
    return AUTO_TIERS[auto_scope(profile)]


def auto_floor(profile: Profile) -> int:
    """The lowest fit score auto mode applies to: auto_min_score in scope "strong", no floor in the others."""
    return min_score(profile) if auto_scope(profile) == "strong" else 0


def max_posting_age(profile: Profile) -> int:
    """The oldest posting, in days, that auto mode applies to (Profile.max_posting_age_days, clamped to POSTING_AGE_LIMITS; a bool,
    text that is no number, or a number that is not finite is invalid and counts as 0); 0 = no limit."""
    lo, hi = POSTING_AGE_LIMITS
    days = getattr(profile, "max_posting_age_days", 0)
    try:
        return 0 if isinstance(days, bool) else max(lo, min(hi, int(days)))
    except (TypeError, ValueError, OverflowError):
        return 0


_UTC_TEXT = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
_UTC_TEXT_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


def posted_since(profile: Profile, now: float) -> Optional[str]:
    """The earliest posting date auto mode applies to, as the UTC text jobs.sort_date holds ("YYYY-MM-DDT00:00:00Z"): the start of
    the UTC day max_posting_age(profile) days before `now`, so a posting from that day still counts and age is whole days. None
    when there is no limit."""
    days = max_posting_age(profile)
    if not days:
        return None
    try:
        day = datetime.fromtimestamp(now, timezone.utc) - timedelta(days=days)
    except (TypeError, ValueError, OverflowError, OSError):
        return None
    return day.strftime("%Y-%m-%dT00:00:00Z")


def posting_dated(row: dict) -> bool:
    """The stored row has a posting time (`posted_ts`): too_old judges it by that, else by `first_seen`."""
    try:
        return bool(_UTC_TEXT.fullmatch(str(row.get("posted_ts") or "")))
    except AttributeError:
        return False


def too_old(row: dict, profile: Profile, now: float) -> bool:
    """A stored job posted before posted_since(profile, now), by the date the apply order uses (jobs.sort_date: the posting time
    `posted_ts`, else `first_seen` read as local time and turned to UTC). False without a limit, in the future, or without a usable
    date. The same test as the SQL of Store._scope_where. Never raises."""
    since = posted_since(profile, now)
    if since is None:
        return False
    try:
        when = str(row.get("posted_ts") or "")
        if not posting_dated(row):
            seen = str(row.get("first_seen") or "").strip()
            when = datetime.fromisoformat(seen[:-1] + "+00:00" if seen.endswith("Z") else seen).astimezone(timezone.utc) \
                .strftime(_UTC_TEXT_FORMAT)
    except (AttributeError, TypeError, ValueError, OverflowError, OSError):
        return False
    return when < since


def undecided(row: dict) -> bool:
    """An "other" job the scorer cannot decide without its description (an unusual title, or two soft gaps) and whose
    description is not fetched yet: it waits for the description check. `row`: a stored job, or a Store.latest_applications row
    (which says so in `no_description`, instead of carrying the description)."""
    no_description = bool(row["no_description"]) if "no_description" in row else row.get("description") is None
    return row.get("tier") == "other" and bool(row.get("needs_description")) and no_description


def hard_mismatch(row: dict) -> bool:
    """An "other" job that breaks one of the user's own filters (location, level, role, excluded word: its first reason is a
    hard one, see matching.has_hard_mismatch). `row`: a stored job, or a Store.latest_applications row (`hard_mismatch`)."""
    if "hard_mismatch" in row:
        return bool(row["hard_mismatch"])
    from .matching import has_hard_mismatch
    return row.get("tier") == "other" and has_hard_mismatch(row.get("reasons"))


def excluded_word(profile: Profile, title) -> str:
    """The first of the profile's exclude_words found in `title` (case-insensitive, as matching.score checks it), else ""."""
    t = str(title or "").lower()
    for w in getattr(profile, "exclude_words", None) or []:
        if w and str(w).lower() in t:
            return str(w)
    return ""


def auto_fit_block(profile: Profile, tier, score, pending: bool = False, hard: bool = False) -> str:
    """Why a job of this fit is not applied to automatically: "tier" (outside the profile's scope, auto_tiers), "filters"
    (`hard`: it breaks the user's own location, level or role filters, see hard_mismatch: in no scope), "undecided" (`pending`:
    the job waits for its description check, see undecided) or "score" (scope "strong" only: below the profile's auto_min_score);
    "" when it may be. The one test of queueing time (apply candidates, _may_auto_apply) and of submit time (guards.recheck).
    The exclude words are checked by excluded_word."""
    if tier not in auto_tiers(profile):
        return "tier"
    if hard:
        return "filters"
    if pending:
        return "undecided"
    return "score" if _num(score) < auto_floor(profile) else ""


def refit(store, profile: Profile, row: dict):
    """The Fit of a stored row scored again with `profile` as it is now, by the scorer the watch cycles use."""
    return _scorer(profile, company_domain_map(store) if store is not None else None, store)(_row_job(row))


def company_block(store, row: dict) -> str:
    """"suppressed", "cooldown" or "": the company rules of queueing time as they stand just before a queued job is submitted
    (the cooldown then counts only OTHER jobs of the company that were submitted)."""
    return _Pacer(store, applied_besides=int(row["id"])).company_why_not(row)


def _may_auto_apply(ctx: _Ctx, row: dict) -> bool:
    """Always False: jobwatch never queues an application from a scan (assisted apply only)."""
    return False


def _needs_blocked(mode: str, row: dict, held: int, store=None) -> bool:
    """Needs you holds its limit and this job would add to it: every job in Review mode, only assist-verdict jobs in Auto mode
    (the others are submitted without a person, so a full Needs you never holds them back) and jobs nothing can run."""
    if held < NEEDS_QUEUE_CAP:
        return False
    if store is not None:
        fresh_verdict(store, row)
    return mode != "auto" or row.get("apply_verdict") == "assist" or (store is not None and bool(_no_runner_note(store, row)))


_SENDING = False     # assisted apply only: no engine path queues or submits an application
NO_RUNNER_NOTE = "Pair the browser extension (Settings, Browser extension) or install Playwright"
NO_RUNNER_PAGE_NOTE = "The browser extension cannot take this job's page and no browser is installed for jobwatch: install Playwright"
ANSWERED_NOTE = "Your answers are saved: this job waits for room in the apply queue"


def _no_runner_note(store, row: dict) -> str:
    """The Needs you note of a job that nothing on this computer can run (no usable browser for jobwatch and no extension that
    takes it), "" when something can."""
    if not browser_missing() or ext_route(store, row):
        return ""
    try:
        paired = _ext_health.paired(store) and _ext_health.routing_on(store)
    except Exception:
        paired = False
    return NO_RUNNER_PAGE_NOTE if paired else NO_RUNNER_NOTE


def _send(store, row: dict, mode: str, extra_rules: Optional[list] = None, priority: bool = False, origin: str = "auto") -> str:
    """One cleared job -> "queued" (apply queue), "needs" (Auto mode, assist verdict, or nothing on this computer can run it:
    recorded for a person, no worker spent) or "" (already queued or running in the apply queue, or waiting in the extension's
    queue where the server's browser must not start it too). `extra_rules`: answers for this run only (the server's browser; the extension uses saved ones).
    `priority`: a job you just answered: it starts before the waiting ones, without the pause between applications, in one of the
    places the apply queue keeps for answered jobs. `origin`: the apply queue's origin for the run ("auto", or "answered").
    Assisted apply only: nothing is sent any more, so this always answers ""."""
    if not _SENDING:
        return ""
    try:
        if row["id"] in _ext_queue.list(store) or row["id"] in APPLY.live_ids():
            return ""
    except Exception:
        pass
    fresh_verdict(store, row)
    if mode == "auto" and row.get("apply_verdict") == "assist":
        why = str(row.get("apply_reason") or "")
        try:                        # a CAPTCHA box you tick: a check at the form (Clear checks); a site jobwatch fills but you
            if "captcha" in why.lower():    # submit: Manual from the start. Neither is an attempt or an inbox question.
                store.set_application(row["id"], "NEEDS_HUMAN", unattended_block(None, "assist", why, False))
            else:
                store.set_application(row["id"], "NEEDS_HUMAN", manual_note(why))
                return "manual"             # no Needs you alert: it is yours to apply to (Applications, Manual)
        except Exception:
            return ""
        return "needs"
    route = _route(store, row, priority)
    if origin == "answered" and route == "ext" and not browser_missing() and pool_can_apply(row):
        route = ""                  # the extension's plan would hold it to the fit again: jobwatch's browser runs a job you answered
    if route == "ext":
        return _send_ext(store, row)
    if route == "silent" and browser_missing():
        try:
            note = _ext_down_note(store)
            store.set_application(row["id"], "NEEDS_HUMAN", note)
            reasons.run_attempt(store, row, "NEEDS_HUMAN", note)
        except Exception:
            return ""
        return "needs"
    nowhere = _no_runner_note(store, row) if not route else ""
    if nowhere:
        try:
            store.set_application(row["id"], "NEEDS_HUMAN", nowhere)
            reasons.run_attempt(store, row, "NO_BROWSER", nowhere)
        except Exception:
            return ""
        return "needs"
    extra = {"extra_rules": list(extra_rules)} if extra_rules else {}
    return "queued" if APPLY.submit(store, row["id"], auto_submit=(mode == "auto"), origin=origin, priority=priority,
                                    **extra) else ""


# ------------------------------------------------------------------------------------- the browser extension lane
EXT_SILENT_S = _ext_health.SILENT_S
EXT_SILENT_NOTE = "the browser extension has not responded: open your browser"
EXT_PAUSED_NOTE = "the browser extension is paused: clear Pause in its popup"
EXT_ACCESS_NOTE = "the browser extension is waiting for site access: click Allow in its popup"
EXT_QUEUED_NOTE = "waiting for the extension"
EXT_REFILL_EVERY_S = 60.0
_ext_kicked_at = 0.0


def ext_waiting_ids(store) -> List[int]:
    return _ext_health.queued_ids(store)


def _ext_load(store) -> int:
    """Jobs waiting in the extension's queue (sent by you or routed by jobwatch): they count toward the queue size and the daily cap."""
    return len(ext_waiting_ids(store))


def ext_route(store, row: dict, queued: bool = False) -> str:
    """Where an automatic job goes: "ext" (the paired, recently heard extension takes it), "silent" (paired and routing is on, but
    the extension has not been heard from for EXT_SILENT_S, or it says it is paused or stuck waiting for site access) or "" (the
    server's own browser: not paired, routing off, a site the extension may not take; while this computer has a browser, in Auto
    mode every job on a site jobwatch's own browsers can fill (pool_can_apply: they run up to apply_workers at once, the
    extension one at a time), and in every mode a job on a site the extension recently parked a job for because it has no access
    there yet; without a browser such a job still goes to the extension, which sets it aside and runs it again after the Allow
    click). `queued`: the job already waits in the extension's queue, so the start-up grace of a paired extension still holds it
    there (it may be filling it right now). Never raises."""
    try:
        if not _ext_health.paired(store) or not _ext_health.routing_on(store):
            return ""
        job = store.get_job(int(row["id"]))
        if not job or _ext_queue.off_limits(job) or not _ext_queue.site_url(_ext_queue.offer_url(job)):
            return ""
        if not browser_missing() and pool_can_apply(job) and not (queued and _ext_grace(store)) \
                and auto_mode(load_profile() if profile_exists() else Profile()) == "auto" and not _ext_first(store, job):
            return ""
        if _ext_no_access(store, job) and not browser_missing():
            return ""
        heard = _ext_health.alive(store, clock()) if queued else _ext_heard(store, clock())
        if not heard or _ext_health.stalled(store, clock()):
            return "silent"
        return "ext"
    except Exception:
        return ""


def _ext_grace(store) -> bool:
    """jobwatch started less than ext.health.GRACE_S ago: a job waiting in the extension's queue may be in its hands."""
    try:
        return clock() < float(store.get_setting(_ext_health.GRACE_KEY))
    except (TypeError, ValueError):
        return False


def pool_can_apply(job: dict) -> bool:
    """jobwatch's own browser can fill this job's form (the runner's preflight does not call its site alert-only). Pure; never
    raises (True when the preflight is unavailable)."""
    try:
        return _preflight(apply_api(), job)[0] != "alert"
    except Exception:
        return True


def _ext_heard(store, now: float) -> bool:
    """The extension was heard from lately. Just after jobwatch starts it also counts as there without having been heard (for
    ext.health.GRACE_S), but only on a computer where jobwatch has no browser of its own to apply with: with one, applying starts
    at once instead of waiting for a browser that may be closed."""
    seen = _ext_health.seen_at(store)
    if seen is not None and now - seen <= _ext_health.SILENT_S:
        return True
    return _ext_health.alive(store, now) and browser_missing()


def _route(store, row: dict, priority: bool = False) -> str:
    """ext_route, except that a job you just answered goes to jobwatch's own parallel browsers when the extension (which works on
    one job at a time) already has jobs waiting and this computer has a browser for them: it then runs next to the extension's
    job instead of behind it."""
    route = ext_route(store, row)
    if route == "ext" and priority and _ext_load(store) > 0 and not browser_missing() and not _ext_first(store, row):
        return ""
    return route


EXT_FIRST_SOURCES = ("greenhouse",)    # sites whose invisible reCAPTCHA trusts the owner's own browser more (fewer code steps)


def _ext_first(store, job: dict) -> bool:
    """A job on a site where the owner's own browser (the paired extension, heard lately and not stuck) applies better than
    jobwatch's throwaway one: Greenhouse scores each Submit with reCAPTCHA and emails a code when the score is low. Never
    raises."""
    try:
        return str(job.get("source") or "") in EXT_FIRST_SOURCES and not _ext_no_access(store, job) \
            and _ext_heard(store, clock()) and not _ext_health.stalled(store, clock())
    except Exception:
        return False


def _ext_no_access(store, job: dict) -> bool:
    """The paired extension recently parked a job on this job's site because it has no access there yet."""
    try:
        return (_ext_health.paired(store) and
                _ext_queue.host(_ext_queue.offer_url(job)) in _ext_health.need_access(store, clock()))
    except Exception:
        return False


def _ext_down_note(store) -> str:
    try:
        why = _ext_health.stalled(store, clock())
    except Exception:
        why = ""
    return {"paused": EXT_PAUSED_NOTE, "permission": EXT_ACCESS_NOTE}.get(why, EXT_SILENT_NOTE)


def _send_ext(store, row: dict) -> str:
    """Hand one cleared job to the extension: "queued", or "" when it already waits there, the daily cap is used up (counting what
    waits there) or the job cannot be queued."""
    jid = int(row["id"])
    if jid in _ext_health.queued_ids(store) or daily_cap_reached(store, _ext_load(store)):
        return ""
    try:
        store.set_application(jid, "QUEUED", EXT_QUEUED_NOTE)
        if not _ext_queue.add(store, jid):
            store.set_application(jid, "ERROR", "the extension cannot take this job")
            return ""
    except Exception:
        return ""
    return "queued"


def ext_health(store) -> dict:
    """{"state", "text", "banner"}: see ext.health.health. Never raises."""
    try:
        return _ext_health.health(store, clock())
    except Exception:
        return {"state": "unpaired", "text": "Not paired", "banner": False}


def _reroute_ext(store, mode: str) -> List[int]:
    """The job a fresh beat names, or one whose lease is live, stays: the extension is filling it right now."""
    ids: List[int] = []
    working = _ext_health.working_job(store, clock())
    for jid in _ext_health.queued_ids(store):
        if jid == working or _ext_guard.leased(store, jid):
            continue
        job = store.get_job(jid)
        if not job or job.get("app_status") != "QUEUED" or ext_route(store, job, queued=True) == "ext":
            continue
        try:
            _ext_queue.remove(store, jid)
            _send(store, job, mode)
        except Exception:
            continue
        ids.append(jid)
    if ids:
        store.log_event("info", f"{len(ids)} job(s) taken back from the browser extension: it cannot take them now")
    return ids


def reroute_ext_jobs(store, *, wait: bool = True) -> List[int]:
    """Take jobs jobwatch routed to the extension (latest row QUEUED) out of its queue once it cannot take them any more (silent for
    more than EXT_SILENT_S, unpaired, routing switched off) and send them again: to the server's browser, or to Needs you when
    this computer has none. Jobs you sent yourself are not touched. `wait` False skips the pass when a queueing pass is running
    (it reroutes too). -> the rerouted job ids. Never raises. Assisted apply only: nothing is rerouted, always []."""
    if not _SENDING:
        return []
    try:
        if not _ext_health.queued_ids(store):
            return []
        mode = auto_mode(load_profile() if profile_exists() else Profile())
        if mode == "off" or not _kick_lock.acquire(blocking=wait):
            return []
        try:
            return _reroute_ext(store, mode)
        finally:
            _kick_lock.release()
    except Exception:
        return []


def ext_refill(store) -> None:
    """Assisted apply only: a finished extension job asks for nothing more. Never raises."""
    global _ext_kicked_at
    if not _SENDING:
        return
    now = clock()
    if now - _ext_kicked_at < EXT_REFILL_EVERY_S:
        return
    _ext_kicked_at = now
    try:
        kick_auto_apply(store, reason="extension queue drained", wait=0)
    except Exception:
        pass


def apply_tick(store) -> None:
    """The scheduler's minute tick: first the apply queue gets workers again if jobs wait and none is left to take them
    (APPLY.heal); then, while applying is on and today's cap is not used up, ask for a queueing pass, so a lane that ran dry (a
    retry became due, midnight passed, a job was restored) fills again without waiting for the next watch cycle. A pass already
    running makes the second step a no-op. Also writes PROFILE_UNREADABLE_TEXT to the event log once when the profile file
    cannot be read, keeps OS alerts quiet inside the applying hours (update_quiet), raises the signed-in sites' notifications
    (session_alerts), starts the signed-in sites' due searches (session_searches) in Auto mode, watches for a stalled Auto mode
    (_watch_stall), and reads the learned confirmations again
    (learned_refresh). Never raises. Assisted apply only: the scheduler no longer calls it and it only reports an unreadable
    profile file."""
    if not _SENDING:
        try:
            load_profile() if profile_exists() else Profile()
            problem = _profile_problem["error"]
            if problem and problem != _profile_problem["told"]:
                store.log_event("warn", f"{PROFILE_UNREADABLE_TEXT} ({problem}).")
            _profile_problem["told"] = problem
        except Exception:
            pass
        return
    try:
        APPLY.heal()
        learned_refresh(store)
        profile = load_profile() if profile_exists() else Profile()
        problem = _profile_problem["error"]
        if problem and problem != _profile_problem["told"]:
            store.log_event("warn", f"{PROFILE_UNREADABLE_TEXT} ({problem}).")
        _profile_problem["told"] = problem
        update_quiet(store, profile)
        expire_waiting(store)
        session_alerts(store)
        if auto_mode(profile) == "auto":
            session_searches(store)
        if auto_mode(profile) == "off" or daily_cap_reached(store):
            _stall["since"] = None
            return
        if _kick_lock.locked():
            return
        unpark_answered(store)
        kick_auto_apply(store, profile, reason="periodic check", wait=0)
        _watch_stall(store, profile)
    except Exception:
        pass


SESSION_ALERT_EVERY_S = 300.0
_session_alert = {"at": None}


def session_alerts(store, force: bool = False) -> List[str]:
    """One notification per signed-in site that waits for the owner (sessions.pending, sessions.ask_due, sessions.alert: in the
    in-app feed always, as an OS popup unless alerts are quiet), at most every SESSION_ALERT_EVERY_S unless `force`. The tenants
    of one vendor that are not on (sessions.family_of: every Workday tenant, every iCIMS tenant) share one notification
    (sessions.alert_family). The first time this runs in Auto mode, each known board jobwatch can search that was never asked
    about gets its one invitation (sessions.invite; no job needs to wait there; only the first is an OS popup), and never
    again (sessions.INVITED_KEY). -> the sites asked now. Never raises. Unhooked: always []."""
    if not _SENDING:
        return []
    now = time.monotonic()
    if not force and _session_alert["at"] is not None and now - _session_alert["at"] < SESSION_ALERT_EVERY_S:
        return []
    _session_alert["at"] = now
    asked: List[str] = []
    try:
        sess = sessions_mod()
        families: dict = {}
        for p in sess.pending(store):
            key = p["key"]
            if not sess.ask_due(store, key):
                continue
            again = sess.get(store, key)["state"] == "on"
            family = "" if again else sess.family_of(key)
            if family:
                families.setdefault(family, []).append((key, p["jobs"]))
                continue
            sess.alert(store, key, p["jobs"], again=again)
            asked.append(key)
        for family, items in families.items():
            sess.alert_family(store, family, items)
            asked += [k for k, _n in items]
        profile = load_profile() if profile_exists() else Profile()
        if auto_mode(profile) == "auto" and not store.get_setting(sess.INVITED_KEY):
            for key in [k for k in sess.SITES if k not in asked and sess.invite_due(store, k)]:
                sess.invite(store, key, os_level=not any(k in sess.SITES for k in asked))
                asked.append(key)
            sess.invites_done(store)
    except Exception:
        pass
    return asked


def session_searches(store) -> List[str]:
    """Start the searches of the signed-in sites that are due (sessionlane.Lanes.schedule_searches: a cheap check of the
    settings and the profile; a window opens only for a site that is due). -> the sites started. Never raises. Unhooked: []."""
    if not _SENDING:
        return []
    try:
        from . import sessionlane
        return sessionlane.LANES.schedule_searches(store)
    except Exception:
        return []


STALL_S = 10 * 60
STALL_TEXT = "Applying looks stalled: "
STALL_WAITS = ("window", "breaker", "cooldown", "retry", "none", "manual", "auto_ok")    # LAST_KICK_KEY waits, no stall
_stall: dict = {"since": None, "told": False}


def _watch_stall(store, profile: Profile) -> None:
    """Auto mode with the applying hours open and the daily limit not reached: when jobs are ready (count_apply_candidates) but
    nothing has waited or run in jobwatch's lanes, nor in a browser extension that answers, for STALL_S, log one event
    (STALL_TEXT and queue_blockers' sentence). Not when the last queueing pass said why it waits (a breaker, a company cooldown,
    the applying hours, retries later, nothing to apply to: STALL_WAITS). Logged again only after something ran."""
    now = clock()
    if APPLY.pending() or (_ext_load(store) and _ext_health.alive(store, now)):
        _stall.update(since=None, told=False)
        return
    last = store.get_setting(LAST_KICK_KEY)
    waits = isinstance(last, dict) and last.get("wait") in STALL_WAITS
    if auto_mode(profile) != "auto" or waits or paused(store) or APPLY.paused_vendors() or not apply_window_open(store) \
            or not store.count_apply_candidates(_applyable_sources(), **_auto_scope_args(profile)):
        _stall["since"] = None
        return
    if _stall["since"] is None:
        _stall["since"] = now
        return
    if now - _stall["since"] < STALL_S or _stall["told"]:
        return
    _stall["told"] = True
    why = queue_blockers(store, profile)
    text = str((why or {}).get("text") or "nothing says why; jobwatch keeps trying every minute.")
    store.log_event("warn", STALL_TEXT + text)


def migrate_pacing(store) -> bool:
    """Once per jobwatch home (PACING_MIGRATION_KEY): stored pacing still at the old defaults moves to the new ones, apply_workers
    3 -> 10 and a 20-60 s gap (both ends) -> 5-15 s. A value you chose yourself stays. -> True when it ran now. Never raises."""
    try:
        if store.get_setting(PACING_MIGRATION_KEY, False):
            return False

        def stored(k):
            try:
                return int(store.get_setting(k, None))
            except (TypeError, ValueError):
                return None

        if stored("apply_workers") == 3:
            store.set_setting("apply_workers", 10)
        if stored("apply_gap_min") == 20 and stored("apply_gap_max") == 60:
            store.set_setting("apply_gap_min", 5)
            store.set_setting("apply_gap_max", 15)
        store.set_setting(PACING_MIGRATION_KEY, True)
        return True
    except Exception:
        return False


def ext_startup(store) -> None:
    """At the start of jobwatch: the extension gets EXT_SILENT_S to show up before its jobs are rerouted. Unhooked: nothing."""
    if not _SENDING:
        return
    try:
        if _ext_health.paired(store):
            _ext_health.mark_grace(store, clock())
        reroute_ext_jobs(store)
    except Exception:
        pass


def _needs_notice(store, n: int) -> None:
    if n:
        _notify.notify("Needs you", f"{n} job(s) need you to finish the form.", True, "Jobs need you.",
                       link="/needs-you", kind="needs")
        try:
            store.log_event("info", f"auto apply: {n} job(s) left for you (the form needs a person)")
        except Exception:
            pass


def _queue_auto(ctx: _Ctx) -> None:
    """Send the cleared new jobs to the apply queue, best fit first (apply_order_key), while the queue has room and Needs
    you is not full; the queue places them by the same order among the waiting ones. Serialised with kick_auto_apply so two
    queueing passes never both fill the same room. Assisted apply only: nothing is queued."""
    rows, ctx.auto_rows = sorted(ctx.auto_rows, key=apply_order_key), []
    if not _SENDING or not rows or paused(ctx.store):
        return
    mode, needs = auto_mode(ctx.profile), 0
    if mode == "auto" and setup_gap(ctx.store, ctx.profile):
        return                      # Auto applies only once Setup is complete
    with _kick_lock:
        needs_now = _needs_count(ctx.store)
        for row in rows:
            if _room(ctx.store, ctx.profile) <= 0:
                break
            if _needs_blocked(mode, row, needs_now + needs, ctx.store):
                continue
            sent = _send(ctx.store, row, mode)
            needs += sent == "needs"
            ctx.res.queued_apply += sent == "queued"
    _needs_notice(ctx.store, needs)


_held_lock = threading.Lock()
_held_ids: set = set()      # jobs stored by first scans of cycles still running: their alert is that cycle's summary


def notify_min(store) -> int:
    """The score from which a job gets its one loud alert (setting NOTIFY_MIN_KEY), clamped to NOTIFY_MIN_LIMITS. Never
    raises."""
    lo, hi = NOTIFY_MIN_LIMITS
    try:
        v = store.get_setting(NOTIFY_MIN_KEY, NOTIFY_MIN_DEFAULT)
        return NOTIFY_MIN_DEFAULT if isinstance(v, bool) else max(lo, min(hi, int(v)))
    except Exception:
        return NOTIFY_MIN_DEFAULT


def _may_tell(ctx: _Ctx, row: dict) -> bool:
    """Not applied to, not dismissed, no application row, not at a company you skip."""
    if row.get("state") in ("dismissed", "applied_manually") or row.get("app_status"):
        return False
    if ctx.skip_names is None:
        try:
            ctx.skip_names = set(ctx.store.suppressed_companies())
        except Exception:
            ctx.skip_names = set()
    return _norm_words(row.get("company")) not in ctx.skip_names


def _hold_for_summary(ctx: _Ctx, ids) -> None:
    ids = {int(i) for i in ids if i is not None}
    ctx.quiet_ids |= ids
    with _held_lock:
        _held_ids.update(ids)


def _found_summary(n: int, min_score: int, key: str = "") -> None:
    """`key`: the told key its jobs carry; the alert opens the Jobs page listing exactly them."""
    what = "1 job" if n == 1 else f"{n} jobs"
    _notify.notify("Strong matches found", f"jobwatch found {what} scoring {min_score} or more. Open Jobs to see them.", True,
                   "Strong job matches found.", link=_notify.told_link(key), kind="summary")


def _first_scan_summary(ctx: _Ctx) -> None:
    """The one alert for the jobs this cycle's first scans stored at the alert score; each of them counts as told."""
    if not ctx.quiet_ids:
        return
    key = _notify.told_key()
    try:
        told = ctx.store.mark_notified(ctx.store.notify_candidates(ctx.notify_min, ids=ctx.quiet_ids), told=key)
    finally:
        with _held_lock:
            _held_ids.difference_update(ctx.quiet_ids)
    if told:
        _found_summary(len(told), ctx.notify_min, key)


def alert_due(store, profile: Optional[Profile] = None) -> int:
    """Tell about every job at the alert score that was never told about (a re-score, or a lower alert score, reached it): one
    loud alert each when there are at most ALERT_OS_LIMIT, otherwise one summary for all of them. Jobs a running first scan
    stored are left to its summary. -> how many jobs were told about. Never raises."""
    try:
        ctx = _Ctx(store, profile or Profile(), _emitter(store, None, ()), CycleResult(kind="alerts", started=time.time()), ())
        with _held_lock:
            held = set(_held_ids)
        due = [i for i in store.notify_candidates(ctx.notify_min) if i not in held]
        if len(due) > ALERT_OS_LIMIT:
            key = _notify.told_key()
            told = store.mark_notified(due, told=key)
            if told:
                _found_summary(len(told), ctx.notify_min, key)
            return len(told)
        return sum(1 for i in due if _alert_for(ctx, store.get_job(i) or {}))
    except Exception:
        return 0


def _alert_for(ctx: _Ctx, row: dict, auto: bool = False, dream: bool = False) -> bool:
    """A dream company role: its own loud alert. A job at the alert score (notify_min): "Strong match (85): Acme" with sound
    and popup. Each is given once per job (Store.mark_notified), never for a job _may_tell refuses, and a job a running first
    scan stored waits for that cycle's summary. A strong or stretch job below the score: a quiet line in the alert list only.
    At most ALERT_OS_LIMIT popups per cycle, the rest in _finish's summary. -> a loud alert was given."""
    jid = row.get("id")
    if jid is None:
        return False
    ctx.alerted.add(jid)
    score = int(_num(row.get("score")))
    where = f" ({row['location']})" if row.get("location") else ""
    with _held_lock:
        held = jid in _held_ids
    if held or not _may_tell(ctx, row):
        return False
    if not dream and (score < ctx.notify_min or row.get("tier") == "excluded"):
        if row.get("tier") in ("strong", "stretch"):
            _notify.notify(f"New match ({score}): {row.get('company', '')}", f"{row.get('title', '')}{where}. Worth a look.",
                           False, link=f"/job/{jid}", job_id=jid, os_level=False)
        return False
    if not ctx.store.mark_notified([jid]):
        return False
    os_level = ctx.os_alerts < ALERT_OS_LIMIT
    if os_level:
        ctx.os_alerts += 1
    else:
        ctx.suppressed += 1
        ctx.suppressed_ids.append(jid)
    if dream:
        _notify.notify(f"New role at your dream company: {row.get('company', '')}", f"{row.get('title', '')}{where}.", True,
                       "New role at a dream company.", link=f"/job/{jid}", job_id=jid, os_level=os_level, kind="dream")
    else:
        _notify.notify(f"Strong match ({score}): {row.get('company', '')}",
                       f"{row.get('title', '')}{where}. Open it and use Assisted apply.", True, "New strong job match.",
                       link=f"/job/{jid}", job_id=jid, os_level=os_level)
    return True


def _score_fn(ctx: _Ctx) -> Callable:
    if ctx.score is None:
        ctx.score = _scorer(ctx.profile, company_domain_map(ctx.store), ctx.store)
    return ctx.score


def _unusual_title(job) -> bool:
    fn = getattr(matching(), "title_signal", None)
    try:
        return fn is not None and fn(job.title or "") == "unknown"
    except Exception:
        return False


_desc_retry_lock = threading.Lock()


def _desc_retry_later(store, key: str, seconds: float) -> None:
    """Do not ask for the description of job `key` again for `seconds`: Store.desc_retry (job key -> clock() time, oldest
    first, at most DESC_RETRY_MAX of them) is that memory, one per database."""
    waits = getattr(store, "desc_retry", None)
    if not isinstance(waits, dict):
        return
    with _desc_retry_lock:
        waits.pop(key, None)
        waits[key] = clock() + seconds
        while len(waits) > DESC_RETRY_MAX:
            del waits[next(iter(waits))]


def _desc_retry_keys(store) -> set:
    """The keys of the jobs whose description is not asked for yet (see _desc_retry_later); the expired ones are forgotten."""
    waits = getattr(store, "desc_retry", None)
    if not isinstance(waits, dict):
        return set()
    now = clock()
    with _desc_retry_lock:
        for k in [k for k, t in waits.items() if t <= now]:
            del waits[k]
        return set(waits)


def _gone(err) -> bool:
    return getattr(err, "status", None) in DESC_GONE_STATUSES


def _description_of(src, job, meter=None) -> tuple:
    """(description, None) or (None, the error): the only part of a description fetch that runs on a pool thread (metered in a
    market sweep)."""
    try:
        with net.metering(meter):
            return src.get_description(job), None
    except Exception as e:
        return None, e


def _fetch_descriptions(ctx: _Ctx, jobs: list, start: Callable, done: Callable, should_stop: Optional[Callable] = None) -> None:
    """Fetch the descriptions of `jobs` on a small pool; done(job, text, error) gets each one on the calling thread as it
    arrives. Jobs are started in order, start(job) (calling thread, just before the fetch) spends the budget or refuses; at
    most DESC_WORKERS fetches run at once, DESC_PER_SOURCE per source, one for DESC_ONE_AT_A_TIME sources. A source that
    answers HTTP 429/403, or fails DESC_FAILS_IN_A_ROW fetches in a row, gets no further fetch this cycle (its jobs are left
    as they are); a posting that answers 404/410 is gone, which says nothing about its source. A job whose fetch ended without
    text is not asked again for DESC_RETRY_GONE_S (gone) or DESC_RETRY_FAILED_S. should_stop ends it between completions;
    fetches still running then are dropped unread."""
    from concurrent.futures import FIRST_COMPLETED, wait
    waiting = [j for j in jobs if j.source not in ctx.desc_blocked]
    if not waiting:
        return
    src = sources()
    running: dict = {}
    per: dict = {}
    ex = ThreadPoolExecutor(max_workers=DESC_WORKERS)
    try:
        while True:
            i = 0
            while i < len(waiting) and len(running) < DESC_WORKERS and not (should_stop and should_stop()):
                j = waiting[i]
                if j.source in ctx.desc_blocked:
                    waiting.pop(i)
                elif per.get(j.source, 0) >= (1 if j.source in DESC_ONE_AT_A_TIME else DESC_PER_SOURCE):
                    i += 1
                elif start(waiting.pop(i)):
                    per[j.source] = per.get(j.source, 0) + 1
                    running[ex.submit(_description_of, src, j, ctx.meter)] = j
            if not running or (should_stop and should_stop()):
                return
            finished, _ = wait(list(running), timeout=0.2, return_when=FIRST_COMPLETED)
            for fut in [f for f in running if f in finished]:
                if should_stop and should_stop():
                    return
                j = running.pop(fut)
                per[j.source] -= 1
                text, err = fut.result()
                status = getattr(err, "status", None)
                fails = ctx.desc_fails.get(j.source, 0)
                n = fails if _gone(err) else (0 if text else fails + 1)
                ctx.desc_fails[j.source] = n
                if not text and status != 429:
                    _desc_retry_later(ctx.store, j.key, DESC_RETRY_GONE_S if _gone(err) else DESC_RETRY_FAILED_S)
                if (status in (429, 403) or n >= DESC_FAILS_IN_A_ROW) and j.source not in ctx.desc_blocked:
                    ctx.desc_blocked.add(j.source)
                    why = f"HTTP {status}" if status in (429, 403) else f"{n} failures in a row"
                    ctx.emit("warn", f"description fetches from {j.source} stopped for this cycle ({why})")
                done(j, text, err)
    finally:
        ex.shutdown(wait=False, cancel_futures=True)


def _unusual_start(ctx: _Ctx, job) -> bool:
    """Spend one unusual-title budget fetch; False when none is left."""
    if ctx.unusual_budget <= 0:
        return False
    ctx.unusual_budget -= 1
    ctx.unusual_fetched += 1
    return True


def _unusual_done(ctx: _Ctx, job, text, err) -> str:
    """The fetched text of a job waiting for its description; '' (and not retried this cycle) when it failed or came back empty."""
    if err is not None and not _gone(err):
        ctx.emit("warn", f"description fetch failed for {job.company}: {type(err).__name__}")
    if not text:
        ctx.unusual_tried.add(job.key)
    return text or ""


def _score_new(ctx: _Ctx, new_jobs: list, fetch_desc: bool, should_stop: Optional[Callable] = None,
               fit_only: bool = False) -> list:
    """[(job, fit)] for unseen jobs; descriptions are fetched (within budget) only when the fit needs one, strong jobs first,
    then stretch, then the rest; with `fit_only` (the first scan of an applyable board) only strong and stretch ones. An
    unusual title (matching.title_signal 'unknown') spends the unusual-title budget, also on a first scan: its title alone says
    nothing. The fetches run together (_fetch_descriptions); every job is still scored, and listed, in input order."""
    score, first, fits = _score_fn(ctx), [], []
    for j in new_jobs:
        try:
            first.append((j, score(j)))
        except Exception as e:
            ctx.emit("error", f"scoring failed for {j.company}: {type(e).__name__}")
    unusual: set = set()
    got: dict = {}
    rank = {id(j): FIT_FETCH_ORDER.get(f.tier, len(FIT_FETCH_ORDER)) for j, f in first}

    def start(j) -> bool:
        if ctx.defer_desc:          # market sweep: the budget goes to the best-ranked unread jobs afterwards (_fit_backlog)
            return False
        if ctx.unusual_budget > 0 and _unusual_title(j):
            unusual.add(id(j))
            return _unusual_start(ctx, j)
        if fetch_desc and ctx.desc_budget > 0 and not (fit_only and rank[id(j)] >= len(FIT_FETCH_ORDER)):
            ctx.desc_budget -= 1
            return True
        return False

    _fetch_descriptions(ctx, sorted((j for j, f in first if f.needs_description and j.description is None),
                                    key=lambda j: rank[id(j)]),
                        start, lambda j, text, err: got.__setitem__(id(j), (text, err)), should_stop)
    for j, f in first:
        if id(j) in got:
            text, err = got[id(j)]
            try:
                if id(j) in unusual:
                    text = _unusual_done(ctx, j, text, err)
                    if text:
                        j.description = text
                        f = score(j)
                elif err is not None:
                    if not _gone(err):
                        ctx.emit("warn", f"description fetch failed for {j.company}: {type(err).__name__}")
                elif text:
                    j.description = text
                    f = score(j)
            except Exception as e:
                ctx.emit("error", f"scoring failed for {j.company}: {type(e).__name__}")
                continue
        fits.append((j, f))
    return fits


def _store_fits(ctx: _Ctx, fits: list) -> list:
    """Upsert (job, fit) pairs; returns the new row ids."""
    if not fits:
        return []
    return ctx.store.upsert_jobs([j for j, _ in fits], [f for _, f in fits])


def _row_job(row: dict):
    from .models import Job
    return Job(source=row.get("source") or "", company=row.get("company") or "", token=row.get("token") or "",
               id=row.get("job_id") or "", title=row.get("title") or "", location=row.get("location") or "",
               url=row.get("url") or "", apply_url=row.get("apply_url") or "", posted=row.get("posted") or "",
               description=row.get("description"), remote=bool(row.get("remote")), salary=row.get("salary") or "")


def _dedupe():
    from . import dedupe as d
    return d


def _is_dream_row(ctx: _Ctx, row: dict) -> bool:
    fn = getattr(ctx.store, "is_dream", None)
    if fn is None:
        return False
    try:
        return bool(fn(company=row.get("company") or "", source=row.get("source") or "", token=row.get("token") or ""))
    except Exception:
        return False


def _dream_alert(row: dict) -> bool:
    """A new role at a dream company is alerted when it is an engineering role that does not break your own filters."""
    return row.get("tier") in ("strong", "stretch", "other") and not hard_mismatch(row)


def _alert_new(ctx: _Ctx, rows: list) -> None:
    """Alert the strong/stretch rows not alerted yet this cycle, best fit first; at a dream company every engineering role that is
    not a hard mismatch of your filters (_dream_alert)."""
    res = ctx.res
    for row in sorted((r for r in rows if r.get("id") not in ctx.alerted), key=apply_order_key):
        dream = _is_dream_row(ctx, row)
        if row.get("tier") not in ("strong", "stretch") and not (dream and _dream_alert(row)):
            continue
        if row.get("tier") == "strong":
            res.strong += 1
        elif row.get("tier") == "stretch":
            res.stretch += 1
        _alert_for(ctx, row, False, dream=dream)


def _promoted(ctx: _Ctx, before: dict, after: Optional[dict]) -> None:
    # A stored job re-scored into strong/stretch is news once; one the user already handled is not. One that reached the alert
    # score gets its one loud alert whatever its tier was before (_alert_for tells each job once).
    if not after:
        return
    news = before.get("tier") not in ("strong", "stretch") and after.get("tier") in ("strong", "stretch")
    if news and after.get("state") == "new" and not after.get("app_status") and after.get("id") not in ctx.alerted:
        _alert_new(ctx, [after])
    elif _num(after.get("score")) >= ctx.notify_min:
        _alert_for(ctx, after)


def _rescore_stored(ctx: _Ctx, job_id: int, description: Optional[str] = None, alert: bool = True) -> Optional[dict]:
    """Re-score a stored row with its (new) description; alerts when that made it a fit. The row after, or None."""
    row = ctx.store.get_job(job_id)
    if not row:
        return None
    job = _row_job(row)
    if description:
        job.description = description
    if job.description is None:
        return row
    ctx.store.update_description(job_id, job.description, _score_fn(ctx)(job))
    after = ctx.store.get_job(job_id)
    if alert:
        _promoted(ctx, row, after)
    return after


def _dedupe_group(ctx: _Ctx, jobs: list, alert: bool) -> tuple:
    """(jobs to score and store, {dropped key: stored job id or the key of the kept copy}). Better data of a dropped copy is
    folded into the stored row. Any dedupe failure keeps the whole group (the behaviour before dedupe existed)."""
    if not jobs:
        return [], {}
    try:
        if ctx.ident is None:
            ctx.ident = ctx.store.identity_index()
        r = _dedupe().dedupe_jobs(jobs, ctx.ident)
    except Exception as e:
        ctx.emit("warn", f"duplicate check skipped for {jobs[0].company}: {type(e).__name__}")
        return list(jobs), {}
    ctx.res.duplicates += len(jobs) - len(r.kept)
    targets = {j.key: t for j, _, t in r.dropped}
    for u in r.merged:
        targets[u.job.key] = u.job_id
        try:
            if ctx.store.upgrade_job(u.job_id, **u.fields) and "description" in u.fields:
                _rescore_stored(ctx, u.job_id, alert=alert)
        except Exception as e:
            ctx.emit("warn", f"could not merge a duplicate posting of {u.job.company}: {type(e).__name__}")
    return r.kept, targets


def _index_stored(ctx: _Ctx, rows: list) -> None:
    if ctx.ident is None or not rows:
        return
    try:
        for k, v in _dedupe().index_rows(rows).items():
            ctx.ident.setdefault(k, v)
    except Exception as e:
        ctx.emit("warn", f"duplicate index not updated: {type(e).__name__}")


def _ingest(ctx: _Ctx, source: str, token: str, jobs: list, should_stop: Optional[Callable] = None) -> None:
    """Score and store the unseen jobs of one board/feed; alert for new strong/stretch ones (a first scan's jobs at the alert
    score get one summary at the end of the cycle instead). Copies of an opening already stored (from another board, feed or
    lead) are merged into that row instead of stored again."""
    store, res = ctx.store, ctx.res
    bkey = f"{source}:{token}"
    known = store.known_keys(source, token)
    stat = res.source_stat(source)
    stat["companies"] += 1
    stat["fetched"] += len(jobs)
    if not jobs and len(known) >= EMPTY_BOARD_MIN:
        res.empty_boards += 1
        stat["empty"] += 1
        ctx.empty_names.append(bkey)
    first_scan = bkey not in ctx.baselines and (not known or bkey in ctx.lead_boards)
    seen, new_jobs = set(), []
    for j in jobs:
        k = j.key
        if k in known or k in seen:
            continue
        seen.add(k)
        new_jobs.append(j)
    res.fetched += len(jobs)
    kept, targets = _dedupe_group(ctx, new_jobs, alert=not first_scan)
    ids = _store_fits(ctx, _score_new(ctx, kept, not first_scan or ctx.applyable(source), should_stop, fit_only=first_scan))
    ctx.new_baselines.add(bkey)
    rows = [r for r in (store.get_job(i) for i in ids) if r]
    _index_stored(ctx, rows)
    if first_scan:
        res.baselined += 1
        _hold_for_summary(ctx, list(ids) + [t for t in targets.values() if isinstance(t, int)])
        if new_jobs:
            ctx.emit("info", f"first scan of {new_jobs[0].company}: stored {len(ids)} job(s), no alert per job")
        return
    res.new += len(rows)
    stat["new"] += len(rows)
    _alert_new(ctx, rows)


def _fail_reason(err) -> str:
    """A board read that failed, in a few plain words for the coverage line."""
    cause = err if isinstance(err, net.HttpError) else getattr(err, "__cause__", None)
    status = getattr(cause, "status", None)
    if status == 429 and getattr(cause, "reason", "") == net.HELD_REASON:
        return "skipped: the site asked jobwatch to slow down"
    if status == 429:
        return "HTTP 429: too many requests"
    if status == 404:
        return "HTTP 404: the board is gone"
    if status:
        return f"HTTP {status}"
    text = str(err)
    if re.search(r"IncompleteRead|RemoteDisconnected|ConnectionReset|ConnectionAborted|BrokenPipe", text):
        return "the connection was cut off while reading"
    if re.search(r"timed? ?out|TimeoutError", text, re.I):
        return "no answer in time"
    text = text.split(": ", 1)[-1] if isinstance(err, Exception) else ""
    return (text or type(err).__name__)[:160]


def _held(err) -> bool:
    cause = err if isinstance(err, net.HttpError) else getattr(err, "__cause__", None)
    return getattr(cause, "status", None) == 429 and getattr(cause, "reason", "") == net.HELD_REASON


def _fetch_many(companies: list, workers: int, should_stop, on_progress, ctx: _Ctx, ingest_extra=None,
                checks: Optional[list] = None) -> None:
    """Read `companies` on `workers` threads (metered by ctx.meter) and ingest each board on this thread as it arrives. Each read
    is appended to `checks` (Store.record_board_checks rows). A board whose site is held (it answered 429 earlier in the sweep) is
    skipped, not counted as an error."""
    res = ctx.res
    src = sources()
    res.companies = len(companies)
    if not companies:
        return

    def one(c):
        try:
            with net.metering(ctx.meter):
                return c, src.fetch_company(c), None
        except Exception as e:
            return c, None, e

    done = 0
    held_told: set = set()
    with ThreadPoolExecutor(max_workers=max(1, min(workers, MAX_WORKERS, len(companies)))) as ex:
        futs = [ex.submit(one, c) for c in companies]
        try:
            for fut in as_completed(futs):
                if should_stop and should_stop():
                    break
                c, jobs, err = fut.result()
                done += 1
                if on_progress:
                    on_progress(done, len(companies))
                if err is not None:
                    why = _fail_reason(err)
                    if checks is not None:
                        checks.append({"source": c.ats, "token": c.token, "company": c.name, "ok": False, "error": why,
                                       "at": time.time()})
                    if _held(err):
                        res.boards_skipped += 1
                        host = net.host_of(getattr(getattr(err, "__cause__", None), "url", "") or "")
                        if host not in held_told:
                            held_told.add(host)
                            ctx.emit("warn", f"{host or 'a site'} asked jobwatch to slow down: its other boards wait for the "
                                             "next sweep")
                        continue
                    res.errors += 1
                    res.boards_failed += 1
                    res.source_stat(c.ats)["errors"] += 1
                    msg = f"{c.name} ({c.ats}): {type(err).__name__}: {str(err)[:100]}"
                    if len(res.error_messages) < 20:
                        res.error_messages.append(msg)
                    ctx.emit("warn", f"source error {msg}")
                    continue
                ctx.fetched_ok += 1
                res.boards_ok += 1
                try:
                    _ingest(ctx, c.ats, c.token, list(jobs or []), should_stop)
                except Exception as e:
                    res.errors += 1
                    ctx.emit("error", f"could not store jobs for {c.name}: {type(e).__name__}: {str(e)[:100]}")
                if checks is not None:
                    checks.append({"source": c.ats, "token": c.token, "company": c.name, "ok": True, "jobs": len(jobs or []),
                                   "at": time.time()})
        finally:
            for f in futs:
                f.cancel()


def _finish(ctx: _Ctx, res: CycleResult) -> CycleResult:
    res.finished = time.time()
    res.seconds = round(res.finished - res.started, 1)
    res.error_messages = [_redact(m, ctx.secrets) for m in res.error_messages]
    _save_baselines(ctx.store, ctx.new_baselines)
    if ctx.empty_names:
        more = f" and {len(ctx.empty_names) - 5} more" if len(ctx.empty_names) > 5 else ""
        ctx.emit("warn", f"{len(ctx.empty_names)} board(s) returned no jobs although jobs are stored for them "
                         f"({', '.join(ctx.empty_names[:5])}{more}): the board may have changed or be blocking jobwatch")
    if res.companies and not ctx.fetched_ok and res.errors >= res.companies:
        ctx.emit("error", f"every source failed this cycle ({res.errors} of {res.companies}): check your connection")
    try:
        _first_scan_summary(ctx)
    except Exception as e:
        ctx.emit("warn", f"first scan summary alert failed: {type(e).__name__}")
    if ctx.suppressed:
        key = _notify.told_key()
        try:
            ctx.store.set_told(ctx.suppressed_ids, key)
        except Exception:
            key = ""
        _notify.notify("More new jobs", f"{ctx.suppressed} more new matches. Open jobwatch to see them.", False,
                       link=_notify.told_link(key), kind="summary")
    try:
        d = dict(res.asdict(), summary=res.summary())
        ctx.store.set_setting("last_" + res.kind, d)
        ctx.store.set_setting("last_cycle", d)   # Store.stats() reads this
        if res.kind == "market":
            ctx.store.set_setting(UNUSUAL_LAST_KEY, {"fetched": ctx.unusual_fetched})
    except Exception:
        pass
    _coverage_line.clear()
    ctx.emit("info", res.summary())
    return res


# ------------------------------------------------------------------------------------------------- dream companies
DETAIL_READS_MAX = 20                # new roles of one careers page whose own page is read in one scout
SCOUT_HTTP_KEY = "scout_http"        # settings: {careers page token: {"etag", "last_modified"}} for conditional GETs
NAME_ONLY = "name"                   # companies.ats of a dream company known by its name only (no board or page found)


def _careers():
    from .sources import careers_page
    return careers_page


def _scouted(row: dict) -> bool:
    """A dream row the dream lane reads: an ATS board, or a plain careers page (not a name only, nor a page that shows no
    jobs until scripts run or whose robots.txt keeps jobwatch away)."""
    if row.get("ats") == NAME_ONLY:
        return False
    if row.get("ats") == "careers":
        return row.get("page_kind") == "page"
    return row.get("page_kind") != "script_only"


def _merge_detail(role, found):
    if found is None:
        return role
    role.title = found.title or role.title
    role.location = found.location or role.location
    role.description = found.description if found.description else role.description
    role.posted = found.posted or role.posted
    return role


def _scout_page(ctx: _Ctx, row: dict, checks: list, should_stop: Optional[Callable] = None) -> None:
    """One read of a dream company's plain careers page: one conditional GET; a link not stored yet is a new role whose own page
    is read (at most DETAIL_READS_MAX per scout); the first read is stored quietly."""
    cp, store, token = _careers(), ctx.store, row["token"]
    url = row.get("careers_url") or ("https://" + token)
    http = _setting(store, SCOUT_HTTP_KEY, {})
    http = dict(http) if isinstance(http, dict) else {}
    prev = http.get(token) if isinstance(http.get(token), dict) else {}
    known = store.known_keys(cp.SOURCE, token)
    first = f"{cp.SOURCE}:{token}" not in ctx.baselines and not known
    scan = cp.read(url, "" if first else str(prev.get("etag") or ""), "" if first else str(prev.get("last_modified") or ""))
    at = time.time()
    base = {"source": cp.SOURCE, "token": token, "company": row.get("name") or ""}
    if scan.status == "not_modified":
        checks.append(dict(base, ok=True, jobs=int(row.get("open_roles") or 0), at=at))
        store.set_scout(cp.SOURCE, token, "")
        return
    if scan.status != "ok":
        ctx.res.errors += 1
        ctx.res.boards_failed += 1
        checks.append(dict(base, ok=False, error=scan.note, at=at))
        store.set_scout(cp.SOURCE, token, scan.note)
        ctx.emit("warn", f"careers page of {row.get('name') or token}: {scan.note}")
        return
    ctx.fetched_ok += 1
    ctx.res.boards_ok += 1
    jobs, reads = [], 0
    for role in scan.roles:
        if should_stop and should_stop():
            break
        job = cp.to_job(role, row.get("name") or scan.company, token)
        if not first and job.key not in known and role.description is None and reads < DETAIL_READS_MAX:
            reads += 1
            job = cp.to_job(_merge_detail(role, cp.detail(role.url, role.title)), row.get("name") or scan.company, token)
        jobs.append(job)
    _ingest(ctx, cp.SOURCE, token, jobs, should_stop)
    http[token] = {"etag": scan.etag, "last_modified": scan.last_modified}
    try:
        store.set_setting(SCOUT_HTTP_KEY, http)
    except Exception:
        pass
    checks.append(dict(base, ok=True, jobs=len(scan.roles), at=time.time()))
    store.set_scout(cp.SOURCE, token, scan.note if not scan.roles else "")


def run_dream_scout(store, profile: Profile, *, on_event: Optional[Callable] = None,
                    should_stop: Optional[Callable] = None, on_progress: Optional[Callable] = None) -> CycleResult:
    """The dream lane (every 5 minutes): every enabled dream company that can be read, its ATS board or its plain careers page.
    The first read of each is stored quietly; after it every new engineering role that does not break your filters is alerted
    (_alert_new)."""
    res = CycleResult(kind="watch", started=time.time())
    ctx = _Ctx(store, profile, _emitter(store, on_event, ()), res, ())
    checks: list = []
    try:
        rows = [r for r in store.dream_companies(enabled_only=True) if _scouted(r)]
        pages = [r for r in rows if r["ats"] == "careers"]
        boards = [Company(r["name"], r["ats"], r["token"]) for r in rows if r["ats"] != "careers"]
        res.boards_total = len(rows)
        _fetch_many(boards, DREAM_WORKERS, should_stop, on_progress, ctx, checks=checks)
        res.companies = len(rows)
        for r in pages:
            if should_stop and should_stop():
                break
            try:
                _scout_page(ctx, r, checks, should_stop)
            except Exception as e:
                res.errors += 1
                ctx.emit("error", f"careers page of {r.get('name')}: {type(e).__name__}: {str(e)[:100]}")
        if res.baselined and not (should_stop and should_stop()):
            refresh_domains(store, profile)     # new companies were stored: their domains may change the picture
    except Exception as e:
        res.errors += 1
        ctx.emit("error", f"dream companies check problem: {type(e).__name__}: {str(e)[:120]}\n"
                          f"{traceback.format_exc(limit=2)[-300:]}")
    finally:
        try:
            store.record_board_checks(checks)
            for c in checks:
                if c["source"] != "careers":
                    store.set_scout(c["source"], c["token"], "" if c["ok"] else c.get("error", ""))
        except Exception:
            pass
    return _finish(ctx, res)


def run_watch_cycle(store, profile: Profile, *, on_event: Optional[Callable] = None,
                    should_stop: Optional[Callable] = None, on_progress: Optional[Callable] = None) -> CycleResult:
    """The old name of the dream lane (the watchlist became the dream list)."""
    return run_dream_scout(store, profile, on_event=on_event, should_stop=should_stop, on_progress=on_progress)


def add_dream(store, text: str) -> dict:
    """A pasted careers link or company name becomes a dream company, with the live verdict in plain words
    (sources.careers_page.verdict). -> {"kind", "text", "added": [names], "ok": True when it will be read every 5 minutes}.
    A name with no board found, a script-only page and a page robots.txt keeps jobwatch from are kept too (their jobs found
    elsewhere still count as a dream company's) but not read. Never raises."""
    from .models import Company as _Co
    text = " ".join(str(text or "").split())[:300]
    if not text:
        return {"kind": "none", "text": "Paste a careers page link or type a company name.", "added": [], "ok": False}
    try:
        v = _careers().verdict(text, sources())
    except Exception as e:
        return {"kind": "error", "text": f"Could not look that up right now ({type(e).__name__}).", "added": [], "ok": False}
    kind, added = v["kind"], []
    try:
        if kind == "ats":
            for c, _n in v["boards"]:
                store.add_dream(_Co(c.name, c.ats, c.token), v.get("url") or "", "ats")
                added.append(c.name)
        elif kind in ("page", "script_only", "robots"):
            token = _careers().page_key(v["url"])
            link = (v.get("list_url") or v["url"]) if kind == "robots" else v["url"]     # the list the person opens themselves
            store.add_dream(_Co(v.get("name") or token, "careers", token), link,
                            {"page": "page", "script_only": "script_only"}.get(kind, ""))
            store.set_scout("careers", token, "" if kind == "page" else v["text"], when="")
            added.append(v.get("name") or token)
        elif kind == "none" and not re.match(r"https?://", text, re.I):
            key = " ".join(text.lower().split())
            store.add_dream(_Co(text, NAME_ONLY, key), "", "")
            store.set_scout(NAME_ONLY, key, v["text"], when="")
            added.append(text)
    except Exception as e:
        return {"kind": "error", "text": f"Could not save it ({type(e).__name__}).", "added": [], "ok": False}
    if added:
        dream_changed(store)
        try:
            store.log_event("info", f"dream company added: {', '.join(added)} ({kind})")
        except Exception:
            pass
    return {"kind": kind, "text": v["text"], "added": added, "ok": kind in ("ats", "page")}


def remove_dream(store, ats: str, token: str) -> None:
    store.remove_company(ats, token)
    dream_changed(store)


# ---------------------------------------------------------------------------------------------------- market sweep
SWEEP_FULL_MAX_S = 600.0     # review D1: a full sweep every 15 minutes while one takes at most this long with no HTTP 429
SWEEP_SLICES = 4             # otherwise hot boards every sweep and the rest in this many rotating slices (each at least hourly)
SWEEP_STATS_KEY = "sweep_stats"
HOST_HOLD_KEY = "host_hold"  # settings: {host: epoch time} hosts that answered 429 with a Retry-After reaching past a sweep


def market_workers(store) -> int:
    try:
        return max(1, min(MAX_WORKERS, int(store.get_setting("market_workers", MARKET_WORKERS))))
    except Exception:
        return MARKET_WORKERS


def _slice_of(c) -> int:
    import zlib
    return zlib.crc32(f"{c.ats}:{str(c.token).lower()}".encode("utf-8")) % SWEEP_SLICES


def sweep_plan(store, companies: list) -> tuple:
    """(boards to read now, "full" | "sliced", slice number or None), by review D1's rule on the last sweep's numbers
    (SWEEP_STATS_KEY): a full sweep while one is estimated at SWEEP_FULL_MAX_S or less and the last one met no HTTP 429; else the
    hot boards (Store.hot_boards: a job that passed your filters in 60 days, or a board first read in 7 days) and one of
    SWEEP_SLICES rotating slices of the rest."""
    stats = _setting(store, SWEEP_STATS_KEY, {})
    stats = stats if isinstance(stats, dict) else {}
    est = stats.get("full_estimate_s")
    if not isinstance(est, (int, float)) or (est <= SWEEP_FULL_MAX_S and not int(stats.get("http_429") or 0)):
        return list(companies), "full", None
    try:
        hot = store.hot_boards()
    except Exception:
        hot = set()
    k = (int(stats.get("slice", -1) if isinstance(stats.get("slice"), int) else -1) + 1) % SWEEP_SLICES
    return [c for c in companies if (c.ats, str(c.token).lower()) in hot or _slice_of(c) == k], "sliced", k


def _held_hosts(store, now: Optional[float] = None) -> dict:
    holds = _setting(store, HOST_HOLD_KEY, {})
    t = time.time() if now is None else now
    return {str(h): float(u) - t for h, u in (holds.items() if isinstance(holds, dict) else ()) if _num(u) > t}


def _save_holds(store, held: dict, now: Optional[float] = None) -> None:
    t = time.time() if now is None else now
    keep = {h: t + s for h, s in _held_hosts(store, t).items()}
    for host, seconds in (held or {}).items():
        if _num(seconds) > 0:
            keep[host] = max(keep.get(host, 0.0), t + _num(seconds))
    try:
        store.set_setting(HOST_HOLD_KEY, keep)
    except Exception:
        pass


def _save_sweep_stats(store, res: CycleResult, total: int, stopped: bool) -> None:
    """The numbers sweep_plan decides on: the full sweep's estimated seconds (list time per board read times every board, plus
    the description backlog) and the HTTP 429 count."""
    if stopped:
        return
    old = _setting(store, SWEEP_STATS_KEY, {})
    old = old if isinstance(old, dict) else {}
    asked = res.boards_ok + res.boards_failed
    backlog = max(0.0, res.seconds - res.list_seconds)
    est = (res.list_seconds / asked * total if asked else res.list_seconds) + backlog
    try:
        store.set_setting(SWEEP_STATS_KEY, {
            "at": res.started, "seconds": res.seconds, "list_seconds": round(res.list_seconds, 1), "boards_read": asked,
            "boards_total": total, "boards_ok": res.boards_ok, "boards_failed": res.boards_failed,
            "boards_skipped": res.boards_skipped, "bytes": res.bytes, "http_429": res.http_429, "http_403": res.http_403,
            "full_estimate_s": round(est, 1), "mode": res.mode, "workers": res.workers,
            "slice": res.slice if res.mode == "sliced" else old.get("slice", -1)})
    except Exception:
        pass


FOUND_TIER = "found"         # companies rows the discovery lane added (discovery/tenants.TIER)


def found_boards(store, registry: list = (), dream=()) -> list:
    """The enabled boards the discovery lane added (companies tier "found") that are not registry boards or dream companies: the
    market lane reads them every sweep like the registry. Never raises."""
    try:
        rows = store.list_companies(tier=FOUND_TIER)
    except Exception:
        return []
    have = {(c.ats, str(c.token).lower()) for c in registry} | set(dream or ())
    return [c for c in rows if (c.ats, str(c.token).lower()) not in have]


def run_board_discovery(store, profile: Profile, *, on_event: Optional[Callable] = None,
                        should_stop: Optional[Callable] = None, on_progress: Optional[Callable] = None,
                        wait_turn: Optional[Callable] = None):
    """The discovery lane (once a day, scheduler): new companies' careers boards (discovery/tenants.run) added to the companies
    table as tier "found", so every market sweep reads them, and one summary event ("Found N new companies' careers boards
    today"). `wait_turn()` is the scheduler's gate before each request (never while a market sweep runs)."""
    from .discovery import tenants
    res = tenants.run(store, profile, should_stop=should_stop, wait_turn=wait_turn, on_progress=on_progress,
                      registry=lambda: sources().market_companies())
    _emitter(store, on_event, ())("info", res.summary())
    for msg in res.error_messages[:5]:
        _emitter(store, on_event, ())("warn", "discovery: " + msg)
    return res


def run_market_sweep(store, profile: Profile, *, on_event: Optional[Callable] = None,
                     should_stop: Optional[Callable] = None, on_progress: Optional[Callable] = None,
                     workers: Optional[int] = None, full: bool = False) -> CycleResult:
    """The market lane (every 15 minutes): the registry boards that are not dream companies (sweep_plan: all of them, or hot
    boards and a slice; `full` reads all), metered (seconds, bytes, boards ok and failed, HTTP 429/403 per host; a host that
    answers 429 is skipped for the rest of the sweep and, with a Retry-After, until it ends), then the description budget on the
    best-ranked unread jobs (_fit_backlog) and the unusual-title backlog. Records every board read (coverage)."""
    res = CycleResult(kind="market", started=time.time())
    ctx = _Ctx(store, profile, _emitter(store, on_event, ()), res, ())
    ctx.defer_desc = True
    ctx.meter = net.Meter(holds=_held_hosts(store))
    checks: list = []
    total = 0
    _sweep_begin()

    def progress(done, total_):
        _sweep_progress(done, total_)
        if on_progress:
            on_progress(done, total_)

    try:
        src = sources()
        try:
            dream = {(r["ats"], str(r["token"]).lower()) for r in store.dream_companies()}
        except Exception:
            dream = set()
        registry = [c for c in src.market_companies() if getattr(c, "enabled", True)
                    and (c.ats, str(c.token).lower()) not in dream]
        registry += found_boards(store, registry, dream)
        total = res.boards_total = len(registry)
        companies, res.mode, res.slice = (registry, "full", None) if full else sweep_plan(store, registry)
        res.workers = int(workers or market_workers(store))
        _sweep_progress(0, len(companies))
        t0 = time.time()
        _fetch_many(companies, res.workers, should_stop, progress, ctx, checks=checks)
        res.list_seconds = time.time() - t0
        if not (should_stop and should_stop()):
            try:
                _fit_backlog(ctx, should_stop)
            except Exception as e:
                ctx.emit("warn", f"descriptions of stored matches failed: {type(e).__name__}")
            try:
                _unusual_backlog(ctx, should_stop)
            except Exception as e:
                ctx.emit("warn", f"unusual-title descriptions failed: {type(e).__name__}")
            _after_sweep(ctx, res)
    except Exception as e:
        res.errors += 1
        ctx.emit("error", f"market sweep problem: {type(e).__name__}: {str(e)[:120]}")
    finally:
        _sweep_end()
        snap = ctx.meter.snapshot()
        res.bytes, res.http_429, res.http_403 = snap["bytes"], snap["http_429"], snap["http_403"]
        res.hosts = snap["hosts"]
        try:
            store.record_board_checks(checks)
        except Exception:
            pass
        _save_holds(store, snap["held"])
    res = _finish(ctx, res)
    _save_sweep_stats(store, res, total, bool(should_stop and should_stop()))
    return res


def run_feeds(store, profile: Profile, *, on_event: Optional[Callable] = None,
              should_stop: Optional[Callable] = None, on_progress: Optional[Callable] = None) -> CycleResult:
    """The feeds lane (every 15 minutes): the public job feeds (sources.fetch_market_feeds; each feed keeps its own limits,
    Remotive one request per 6 hours), stored and alerted like boards."""
    res = CycleResult(kind="feeds", started=time.time())
    ctx = _Ctx(store, profile, _emitter(store, on_event, ()), res, ())
    try:
        src = sources()
        try:
            feed_jobs = list(src.fetch_market_feeds(profile) or [])
            if feed_jobs:
                ctx.fetched_ok += 1
        except Exception as e:
            feed_jobs = []
            res.errors += 1
            ctx.emit("warn", f"job feeds failed: {type(e).__name__}: {str(e)[:100]}")
        groups: dict = {}
        for j in feed_jobs:
            groups.setdefault((j.source, j.token), []).append(j)
        res.companies = len(groups)
        for (s, t), js in groups.items():
            if should_stop and should_stop():
                break
            try:
                _ingest(ctx, s, t, js, should_stop)
            except Exception as e:
                res.errors += 1
                ctx.emit("error", f"could not store feed {s}: {type(e).__name__}: {str(e)[:100]}")
        if ctx.fetched_ok and not (should_stop and should_stop()):
            store.set_setting("first_sweep_done", True)
    except Exception as e:
        res.errors += 1
        ctx.emit("error", f"job feeds problem: {type(e).__name__}: {str(e)[:120]}")
    return _finish(ctx, res)


# --------------------------------------------------------------------------------------------------------- coverage
COVERAGE_WINDOW_S = 3600.0   # a board counts as checked when it was read in the last hour (every board at least hourly, D1)
COVERAGE_LINE_TTL_S = 20.0
COVERAGE_FAILED_MAX = 50
_NEXT_SCAN: dict = {}        # lane -> epoch time of its next start (the scheduler writes it)
_coverage_line: dict = {}


def note_next_scan(lane: str, at: Optional[float]) -> None:
    _NEXT_SCAN[lane] = at


def coverage(store, profile=None) -> dict:
    """The dashboard's coverage line: {"checked": boards read in the last COVERAGE_WINDOW_S, "total": registry and found boards
    plus dream companies that are read, "oldest_minutes": the oldest last good read among them (None before any), "failed":
    [{"company", "source", "why"}] whose latest read failed (at most COVERAGE_FAILED_MAX), "dream_checked_minutes": minutes
    since the dream company read longest ago (None before any), "next_scan_minutes": until the next market sweep (None when
    unknown)}. Kept COVERAGE_LINE_TTL_S per store. Never raises."""
    out = {"checked": 0, "total": 0, "oldest_minutes": None, "failed": [], "dream_checked_minutes": None,
           "next_scan_minutes": None}
    now = time.time()
    try:
        hit = _coverage_line.get(id(store))
        if hit is not None and 0 <= now - hit[0] < COVERAGE_LINE_TTL_S:
            res = copy.deepcopy(hit[1])
        else:
            res = _coverage_now(store, now)
            if len(_coverage_line) > 8:
                _coverage_line.clear()
            _coverage_line[id(store)] = (now, copy.deepcopy(res))
        nxt = _NEXT_SCAN.get("market")
        res["next_scan_minutes"] = max(0, int(round((nxt - now) / 60.0))) if isinstance(nxt, (int, float)) else None
        return res
    except Exception:
        return out


def _coverage_now(store, now: float) -> dict:
    checks = {k.lower(): v for k, v in store.board_checks().items()}
    boards: Dict[str, tuple] = {}
    for c in list(sources().market_companies()) + found_boards(store):
        if getattr(c, "enabled", True):
            boards[f"{c.ats}:{c.token}".lower()] = (c.name, c.ats)
    dream_ages = []
    for r in store.dream_companies(enabled_only=True):
        if not _scouted(r):
            continue
        key = f"{r['ats']}:{r['token']}".lower()
        boards[key] = (r["name"], r["ats"])
        ok = _num((checks.get(key) or {}).get("last_ok"))
        dream_ages.append((now - ok) / 60.0 if ok else None)
    checked, oldest, failed = 0, None, []
    for key, (name, ats) in boards.items():
        c = checks.get(key)
        if not c:
            continue
        ok = _num(c.get("last_ok"))
        if ok and now - ok <= COVERAGE_WINDOW_S:
            checked += 1
        if ok:
            oldest = ok if oldest is None else min(oldest, ok)
        if c.get("error") and _num(c.get("last_try")) > ok:
            failed.append({"company": name, "source": "Careers page" if ats == "careers" else ats, "why": str(c["error"])})
    failed.sort(key=lambda f: (f["company"].lower(), f["source"]))
    dream = None
    if dream_ages and all(a is not None for a in dream_ages):
        dream = int(max(dream_ages))
    return {"checked": checked, "total": len(boards), "oldest_minutes": int((now - oldest) / 60.0) if oldest else None,
            "failed": failed[:COVERAGE_FAILED_MAX], "dream_checked_minutes": dream, "next_scan_minutes": None}


WEB_FINDS = "web"            # sources/web_finds.SOURCE


def _without_descriptions(src) -> set:
    """The sources that cannot be asked for a description (no `description` function): their waiting rows would only fail. Jobs
    found on the web ("web") are built from a results page the person sent and are never fetched."""
    ats = getattr(src, "ATS", None)
    out = {name for name, mod in ats.items() if getattr(mod, "description", None) is None} if isinstance(ats, dict) else set()
    return out | {WEB_FINDS}


def _unusual_backlog(ctx: _Ctx, should_stop: Optional[Callable] = None) -> None:
    """Spend what is left of the unusual-title budget on the stored rows waiting for a description check (Store.unusual_pending:
    unusual titles and two soft gaps alike), newest first, leaving out the sources stopped this cycle, the jobs tried this
    cycle and those not due again (_desc_retry_later). The fetches run together (_fetch_descriptions); each result is re-scored
    and stored here, on the calling thread."""
    if ctx.unusual_budget <= 0:
        return
    rows = ctx.store.unusual_pending(ctx.unusual_budget, skip_sources=set(ctx.desc_blocked) | _without_descriptions(sources()),
                                     skip_keys=ctx.unusual_tried | _desc_retry_keys(ctx.store))
    promoted = 0
    ids: dict = {}
    jobs: list = []

    def rescore(row_id: int, text: str) -> None:
        nonlocal promoted
        try:
            after = _rescore_stored(ctx, row_id, text)
        except Exception as e:
            ctx.emit("warn", f"re-scoring a stored job failed: {type(e).__name__}")
            return
        promoted += bool(after and after.get("tier") in ("strong", "stretch"))

    def done(job, text, err) -> None:
        text = _unusual_done(ctx, job, text, err)
        if text:
            rescore(ids[id(job)], text)

    for row in rows:
        if should_stop and should_stop():
            break
        job = _row_job(row)
        ids[id(job)] = row["id"]
        jobs.append(job)
    _fetch_descriptions(ctx, jobs, lambda j: _unusual_start(ctx, j), done, should_stop)
    if ctx.unusual_fetched or promoted:
        ctx.emit("info", f"unusual titles: {ctx.unusual_fetched} description(s) fetched, {promoted} stored job(s) now fit")


def _fit_backlog(ctx: _Ctx, should_stop: Optional[Callable] = None) -> None:
    """Spend what is left of the cycle's description budget on the best-ranked stored jobs whose description is not read yet
    (Store.unread_best: highest score first, so the top of the dashboard is ranked on its text first), from every source that
    has descriptions (dream careers pages too). Same pool, limits and retry memory as every other fetch; re-scored here."""
    if ctx.desc_budget <= 0:
        return
    src = sources()
    skip = set(ctx.desc_blocked) | _without_descriptions(src)
    ats = getattr(src, "ATS", None)
    try:
        pool = list(ats) if isinstance(ats, dict) else list(src.list_sources())
    except Exception:
        pool = []
    names = [n for n in pool if n not in skip] + ([] if "careers" in skip else ["careers"])
    rows = ctx.store.unread_best(names, ctx.desc_budget, skip_keys=_desc_retry_keys(ctx.store)) if names else []
    ids: dict = {}
    fetched = 0

    def start(job) -> bool:
        if ctx.desc_budget <= 0:
            return False
        ctx.desc_budget -= 1
        return True

    def done(job, text, err) -> None:
        nonlocal fetched
        if err is not None and not _gone(err):
            ctx.emit("warn", f"description fetch failed for {job.company}: {type(err).__name__}")
        if text:
            fetched += 1
            try:
                _rescore_stored(ctx, ids[id(job)], text)
            except Exception as e:
                ctx.emit("warn", f"re-scoring a stored job failed: {type(e).__name__}")

    jobs = []
    for row in rows:
        job = _row_job(row)
        ids[id(job)] = row["id"]
        jobs.append(job)
    _fetch_descriptions(ctx, jobs, start, done, should_stop)
    if fetched:
        ctx.emit("info", f"descriptions read for {fetched} of the best-ranked job(s)")


def unusual_status(store) -> dict:
    """{"pending": stored rows waiting for a description check, "fetched_last_sweep": descriptions fetched for them by the latest
    market sweep}. Never raises."""
    try:
        pending = int(store.count_unusual_pending())
    except Exception:
        pending = 0
    last = _setting(store, UNUSUAL_LAST_KEY, {})
    return {"pending": pending, "fetched_last_sweep": int(_num(last.get("fetched"))) if isinstance(last, dict) else 0}


def _after_sweep(ctx: _Ctx, res: CycleResult) -> None:
    """Un-stopped sweep: mark the first sweep done (when anything was fetched) and refresh the company domains."""
    store, profile = ctx.store, ctx.profile
    if ctx.fetched_ok:
        store.set_setting("first_sweep_done", True)
    refresh_domains(store, profile)


# ------------------------------------------------------------------------------------- guided first run
_sweep_lock = threading.Lock()
_SWEEP = {"running": 0, "progress": None}


def _sweep_begin() -> None:
    with _sweep_lock:
        _SWEEP["running"] += 1
        _SWEEP["progress"] = None


def _sweep_progress(done: int, total: int) -> None:
    with _sweep_lock:
        _SWEEP["progress"] = [int(done), int(total)]


def _sweep_end() -> None:
    with _sweep_lock:
        _SWEEP["running"] = max(0, _SWEEP["running"] - 1)
        if not _SWEEP["running"]:
            _SWEEP["progress"] = None


def sweep_status() -> tuple:
    """(running, [done, total] | None) of a market sweep in this process."""
    with _sweep_lock:
        return bool(_SWEEP["running"]), (list(_SWEEP["progress"]) if _SWEEP["progress"] else None)


def _clean_path(p) -> str:
    return str(p or "").strip().strip('"').strip("'").strip()


def setup_checklist(answers: Optional[dict] = None) -> List[dict]:
    """What applying needs from the answers bank: name, email, phone, an existing resume file."""
    if answers is None:
        try:
            answers = apply_api().load_answers() or {}
        except Exception:
            answers = {}
    a = answers if isinstance(answers, dict) else {}

    def val(k):
        return str(a.get(k) or "").strip()

    resume = _clean_path(a.get("resume_path"))
    try:
        resume_ok = bool(resume) and os.path.isfile(os.path.expanduser(resume))
    except (OSError, ValueError):
        resume_ok = False
    fix = "/profile#answers"
    return [
        {"key": "name", "label": "Your first and last name", "ok": bool(val("first_name") and val("last_name")), "fix_url": fix},
        {"key": "email", "label": "Email address", "ok": "@" in val("email"), "fix_url": fix},
        {"key": "phone", "label": "Phone number", "ok": bool(val("phone")), "fix_url": fix},
        {"key": "resume", "label": "Resume file (a path to an existing file)", "ok": resume_ok, "fix_url": fix},
    ]


_SUGGESTION_LABELS = {"linkedin": "LinkedIn profile", "github": "GitHub profile", "website": "Website", "yoe": "Years of experience",
                      "graduation_year": "Graduation year", "university": "University", "degree": "Degree", "city": "City",
                      "region": "State or region", "postal_code": "Postal code", "country": "Country",
                      "current_company": "Current company", "current_title": "Current job title"}
PREVIEW_CHARS = 60


def _resume_infer():
    from .apply import resume_infer as r
    return r


def _suggestion_label(key: str) -> str:
    if key.startswith("rule:"):
        return f"Years of experience with {key[5:]}"
    return _SUGGESTION_LABELS.get(key, key.replace("_", " ").capitalize())


def _preview(value) -> str:
    if isinstance(value, list):
        value = next((r.get("answer") for r in value if isinstance(r, dict) and r.get("answer") is not None), "")
    text = re.sub(r"\s+", " ", str(value if value is not None else "")).strip()
    return text if len(text) <= PREVIEW_CHARS else text[:PREVIEW_CHARS - 3].rstrip() + "..."


def resume_suggestions(store) -> dict:
    """{"has_resume": bool, "items": [{key, label, value_preview, confidence, evidence, needs_confirmation}]}: answers the resume
    suggests but that are too uncertain to fill on their own (resume_infer.pending_suggestions). Never raises."""
    try:
        answers = apply_api().load_answers() or {}
        r = _resume_infer()
        has = r.facts_for_answers(answers) is not None
        items = [{"key": s.key, "label": _suggestion_label(s.key), "value_preview": _preview(s.value),
                  "confidence": float(s.confidence), "evidence": str(s.evidence or ""), "needs_confirmation": bool(s.needs_confirmation)}
                 for s in (r.pending_suggestions(answers) if has else [])]
    except Exception:
        return {"has_resume": False, "items": []}
    return {"has_resume": has, "items": items}


def accept_resume_suggestions(store, keys: list) -> str:
    """Save the chosen suggestions to the answers bank (never over a value that is already set). Returns a flash sentence."""
    try:
        from .apply import answers as _bank
        with _bank.LOCK:
            api = apply_api()
            answers = api.load_answers() or {}
            r = _resume_infer()
            pending = r.pending_suggestions(answers)
            known = {s.key for s in pending}
            wanted = list(dict.fromkeys(str(k) for k in ([keys] if isinstance(keys, str) else keys or [])
                                        if str(k).strip()))
            take = [k for k in wanted if k in known]
            unknown = len(wanted) - len(take)
            if not take:
                msg = "Nothing was saved: choose at least one suggestion."
            else:
                new = r.apply_suggestions(answers, pending, take)
                labels = [_suggestion_label(k) for k in take if k.startswith("rule:") or new.get(k) != answers.get(k)]
                if new != answers:
                    api.save_answers(new)
                msg = (f"Saved {len(labels)} answer(s) from your resume: {', '.join(labels)}." if labels else
                       "Nothing was saved: those answers are already filled in.")
        if unknown:
            msg += f" {unknown} unknown suggestion(s) ignored."
        try:
            store.log_event("info", f"resume suggestions accepted: {len(take)} of {len(wanted)}")
        except Exception:
            pass
        return msg
    except Exception as e:
        return f"Could not save the suggestions ({type(e).__name__})."


def _checklist_ok(items: Optional[List[dict]] = None) -> bool:
    items = setup_checklist() if items is None else items
    return all(i["ok"] for i in items)


def _applyable_sources() -> List[str]:
    try:
        info = sources().list_sources() or {}
    except Exception:
        return []
    out = []
    for name, v in info.items():
        ok = v.get("applyable") if isinstance(v, dict) else getattr(v, "applyable", False)
        if ok:
            out.append(name)
    return out


def _remaining_today(store, profile: Profile) -> int:
    """Applications still allowed to start today: the daily cap minus the finished ones, the ones running now and the ones handed
    to the browser extension. Jobs that wait in the apply queue are not subtracted: they start as this room allows."""
    try:
        done = applied_today(store, profile)
    except Exception:
        done = 0
    return max(0, int(profile.max_apply_per_day) - done - int(APPLY.status().get("running", 0)) - _ext_load(store))


def journey(store, profile: Profile, *, scheduler=None) -> dict:
    """State of the guided first run for /start and /api/journey (see docs/CONTRACTS.md, Round 2 part C)."""
    def setting(k, default=None):
        try:
            return store.get_setting(k, default)
        except Exception:
            return default

    def count(**kw):
        try:
            return int(store.count_jobs(**kw))
        except Exception:
            return 0

    profile_done = profile_exists()
    sweep_done = bool(setting("first_sweep_done", False))
    running, progress = sweep_status()
    if scheduler is not None:
        try:
            st = scheduler.status() or {}
        except Exception:
            st = {}
        if st.get("state") == "checking" and st.get("kind") == "market":
            running = True
            progress = progress or (list(st["progress"]) if st.get("progress") else None)
    try:
        applyable_strong = store.count_apply_candidates(_applyable_sources(), **_scope_args(profile))
    except Exception:
        applyable_strong = 0
    counts = {"strong": count(tiers=["strong"]), "stretch": count(tiers=["stretch"]), "applyable_strong": applyable_strong,
              "total": count()}
    mode = auto_mode(profile)
    items = setup_checklist()
    ready = _checklist_ok(items) and mode != "off"
    started = bool(setting("initial_apply_started", False))
    queued = APPLY.pending()
    ap = APPLY.status()
    try:
        done_today = applied_today(store, profile)
    except Exception:
        done_today = 0
    cap = int(profile.max_apply_per_day)
    if not profile_done:
        stage = "profile" if setting("welcome_seen", False) else "welcome"
    elif not sweep_done:
        stage = "sweep"
    elif started or queued:
        stage = "applying"
    else:
        stage = "ready"
    return {"stage": stage, "profile_done": profile_done, "sweep_running": running, "sweep_done": sweep_done,
            "progress": progress if running else None, "counts": counts, "mode": mode,
            "domains": list(profile.domains or []), "checklist": items, "ready_to_apply": ready,
            "apply": {"started": started, "queued": queued, "done_today": done_today, "cap": cap,
                      "remaining": _remaining_today(store, profile), "stats": apply_stats(store),
                      "applying_now": int(ap["running"]), "waiting": int(ap["queued"]) + _ext_load(store),
                      "parallel": _pacing(store)["apply_workers"]}}


KICK_WAIT_S = 2.0
NOTHING_QUEUED_TEXT = "jobwatch does not send applications. Open a job and press Assisted apply."
_kick_lock = threading.Lock()         # one queueing pass at a time (kick_auto_apply and _queue_auto share the daily cap)
_initial_lock = _kick_lock


def kick_auto_apply(store, profile: Optional[Profile] = None, *, reason: str = "", wait: Optional[float] = KICK_WAIT_S,
                    limit: Optional[int] = None) -> dict:
    """Start or top up applying: queue the best eligible jobs that are already waiting, best fit first. Called after every
    market sweep and watch cycle in Auto mode, by the Start page button (start_initial_apply), by the web layer when the
    profile is saved and by the apply queue itself when a lane runs dry (refill_queue). Safe to call repeatedly and
    concurrently (a lock; queued jobs get an application row, so they are never queued twice).

    Eligible: a tier of the profile's scope (auto_tiers: strong; strong and stretch; or strong, stretch and other, never
    excluded), not an "other" job that breaks your own location, level or role filters (hard_mismatch: in no scope), not an
    "other" job still waiting for its description check (undecided), no exclude word in the title
    (excluded_word), not posted before the profile's posting-age limit (too_old), an applyable board, not dismissed or applied by
    hand, no application row yet (or a retry: latest ERROR /
    NO_BROWSER, at most APPLY_RETRIES more attempts, RETRY_BACKOFF_S apart), in scope "strong" scoring at least the profile's
    auto_min_score (auto_floor), not an alert-only verdict, outside the
    per-company cooldown (given to the best-scoring role of a company), not the same opening already applied to on another
    board, best fit first (apply_order_key), up to the room left in the apply queue (AUTO_QUEUE_CAP in Auto mode; Review mode is
    also held to the daily cap) and `limit`. While Needs you holds NEEDS_QUEUE_CAP jobs nothing that would add to it is queued (every job in Review mode, only assist-verdict jobs in Auto mode). QUEUED rows that
    nothing works on any more are first released as ERROR (recover_interrupted).
    Auto mode -> the unattended lane (parallel, submits only when everything is answered, never on a CAPTCHA); a job whose
    verdict is "assist" is recorded as NEEDS_HUMAN at once (it needs a person) without spending a worker. Review mode -> the
    visible assist lane (fills, you submit); Off -> nothing. Auto mode outside the applying hours (apply_window_open) queues
    nothing: the reason is the window text.

    `wait`: seconds the caller waits for the pass, which runs in a background thread so a web request never blocks on the
    database (default 2 s); None runs it in the calling thread (sweeps and watch cycles are background work already).
    -> {"queued": int, "reason": str (a plain sentence), "started": bool}. "started" is True when the queueing pass ran or is
    still running in the background (then "queued" is 0 and the reason says so), False when it was refused up front (applying
    off, checklist incomplete). Sets settings key "initial_apply_started" when it queued anything. Never raises."""
    if not _SENDING:
        return {"queued": 0, "reason": NOTHING_QUEUED_TEXT, "started": False}
    if profile is None:
        try:
            profile = load_profile() if profile_exists() else Profile()
        except Exception:
            profile = Profile()
    mode = auto_mode(profile)
    if mode == "off":
        return {"queued": 0, "reason": "Applying is off. Choose Review or Auto in your profile first.", "started": False}
    if paused(store):
        return {"queued": 0, "reason": PAUSED_TEXT, "started": False}
    gap = setup_gap(store, profile) if mode == "auto" else []
    if gap:
        return {"queued": 0, "reason": SETUP_TEXT % ", ".join(gap), "started": False}
    missing = [i["label"] for i in setup_checklist() if not i["ok"]]
    if missing:
        return {"queued": 0, "reason": "Finish your checklist first: " + ", ".join(missing) + ".", "started": False}
    if wait is None:
        return _kick(store, profile, mode, limit, reason)
    box: dict = {}
    t = threading.Thread(target=lambda: box.update(_kick(store, profile, mode, limit, reason)), name="jobwatch-kick",
                         daemon=True)
    t.start()
    t.join(max(0.0, float(wait)))
    if box:
        return dict(box)
    return {"queued": 0, "reason": "Looking for waiting jobs to apply to in the background.", "started": True}


def _scope_args(profile: Profile) -> dict:
    """The profile's scope as Store.apply_candidates / count_apply_candidates / coverage keywords: the fit, the exclude words and
    the earliest posting date (posted_since at `clock`; None without a limit)."""
    return {"tiers": auto_tiers(profile), "min_score": auto_floor(profile), "exclude_words": list(profile.exclude_words or []),
            "posted_since": posted_since(profile, clock())}


def _session_rows(store, profile: Profile, keys) -> List[dict]:
    """The candidate rows of the signed-in sites `keys` before the company rules and the room (see _kick_sessions): every fit
    tier with the owner's filters, never tried or due for a retry, "other" jobs still waiting for their description check, and
    the forms filled for practice once practice mode is off (is_practice: applied to for real now). Best fit first."""
    from .db import STALE_QUEUED_NOTE
    sess = sessions_mod()
    wide = sess.wide(profile)
    retry_before = datetime.fromtimestamp(clock() - RETRY_BACKOFF_S).isoformat(timespec="seconds")
    rows = store.apply_candidates(sess.job_sources(), CANDIDATE_WINDOW * 4, retry_before=retry_before,
                                  max_attempts=APPLY_RETRIES + 1, **_scope_args(wide))

    def due(row: dict) -> bool:     # apply_candidates' never-tried and retry rules
        if not row.get("app_status"):
            return True
        if row.get("app_status") not in ("ERROR", "NO_BROWSER"):
            return False
        hist = store.application_history(int(row["id"]), 500)
        tries = sum(h["status"] == "QUEUED" for h in hist) - sum(h["status"] == "ERROR" and h["note"] == STALE_QUEUED_NOTE
                                                                 for h in hist)
        return tries < APPLY_RETRIES + 1 and (row.get("app_note") == STALE_QUEUED_NOTE or
                                              str(hist[0]["time"] if hist else "") <= retry_before)

    # A job the title alone leaves undecided waits for a description that nothing may fetch on these sites: it is queued
    # anyway, and the lane's check_job reads its page and checks it against the owner's filters before anything is filled.
    rows += [r for r in store.unusual_pending(CANDIDATE_WINDOW) if sess.site_for_job(r) in keys
             and r.get("state") != "applied_manually" and not too_old(r, profile, clock()) and due(r)]
    # A link you pasted while its board was off (sessions.pasted_waiting): yours, so every fit tier; its title is no fit yet,
    # and the lane reads its page and checks your filters there (check_job) before anything is filled.
    rows += [r for r in sess.pasted_waiting(store, CANDIDATE_WINDOW, keys=keys, retries=True) if due(r)]
    if store.get_setting(PRACTICE_ROWS_KEY, False) and not practice_on(store):
        for r in store.latest_applications():
            if not is_practice(r) or r.get("state") in ("dismissed", "applied_manually") or sess.site_for_job(r) not in keys:
                continue
            row = store.get_job(int(r["job_id"])) or {}
            if row and not auto_fit_block(wide, row.get("tier"), row.get("score"), undecided(row), hard_mismatch(row)) \
                    and not too_old(row, profile, clock()):
                rows.append(row)
    return rows


def session_candidates(store, profile: Profile, keys, pacer: "_Pacer"):
    """(site, row) for each job Auto mode's candidate selection would queue on the signed-in sites `keys`, in its order: no
    exclude word, never after a Submit press, not of a company you are not interested in or in its cooldown, not the same
    opening applied to elsewhere (a job whose Apply button led here is no duplicate of it), by `pacer`; the caller takes
    (pacer.take) the rows it queues, so the next row sees them; a pasted link whose page was never read (sessions.placeholder)
    has no name yet, so it is nobody's duplicate (the lane checks that once its page is read). Room and caps are the caller's."""
    from . import sessionlane
    sess = sessions_mod()
    for row in _session_rows(store, profile, keys):
        key = sess.site_for_job(row)
        if key not in keys or (key == "linkedin" and row.get("source") != "linkedin"):
            continue
        if excluded_word(profile, row.get("title")) or (row.get("app_status") and sessionlane.maybe_sent(store, row["id"])):
            continue
        twins = set() if sess.placeholder(row) else \
            {t for t in pacer.seen.get(_identity(row), set()) - {row["id"]} if not sessionlane._sent_here(store, t, row["id"])}
        if pacer.company_why_not(row) or twins:
            continue
        yield key, row


SESSION_QUEUE_MAX = 10      # jobs waiting or running in one signed-in site's lane at a time


def _kick_sessions(store, profile: Profile) -> int:
    """Auto mode: queue the jobs of every signed-in site that is on (sessions.on_keys; LinkedIn while its applying is on) in
    that site's own lane, in every fit tier (sessions.wide: the owner's location, level and role filters, exclude words and
    posting-age limit still hold; also "other" jobs still waiting for their description check, which the lane checks on their
    own page, and practice fills once practice mode is off), never tried or due for a retry, best fit first, skipping
    companies you are not interested in, the company cooldown and the same opening applied to elsewhere (session_candidates);
    per site up to its daily cap minus today's applications and SESSION_QUEUE_MAX, counting what waits there already. First the
    jobs that waited only for a sign-in or the end of a security-check pause go back (sessionlane.resume_parked). Runs inside
    _kick (the kick lock). -> how many were queued. Never raises."""
    try:
        from . import linkedinlane, sessionlane
        if not sessionlane.auto_on(store):
            return 0                # unattended applying on signed-in sites is off unless the owner turns it on (Advanced)
        sess = sessions_mod()
        keys = set(sess.on_keys(store))
        if not keys:
            return 0
        sessionlane.resume_parked(store, *sorted(keys))
        pacer, room, queued = _Pacer(store), {}, 0
        for key, row in session_candidates(store, profile, keys, pacer):
            if key not in room:
                load = len(linkedinlane.LANE.live_ids()) if key == "linkedin" else sessionlane.LANES.load(key)
                room[key] = min(SESSION_QUEUE_MAX, sess.cap(store, key) - sess.today(store, key)) - load
            if room[key] <= 0:
                continue
            if key == "linkedin":
                ok = linkedinlane.LANE.submit(store, row["id"], auto_submit=True, origin="auto", wide=True)
            else:
                ok = sessionlane.LANES.submit(store, row["id"], auto_submit=True, origin="auto")
            if ok:
                pacer.take(row)
                room[key] -= 1
                queued += 1
        if queued:
            store.log_event("info", f"auto apply: queued {queued} job(s) on signed-in sites")
        return queued
    except Exception as e:
        try:
            store.log_event("warn", f"could not queue jobs on signed-in sites: {type(e).__name__}")
        except Exception:
            pass
        return 0


def _kick(store, profile: Profile, mode: str, limit: Optional[int], why: str) -> dict:
    def out(n: int, msg: str, wait: str = "") -> dict:
        try:
            store.set_setting(LAST_KICK_KEY, {"reason": msg, "queued": n, "time": datetime.now().isoformat(timespec="seconds"),
                                              "wait": wait})
        except Exception:
            pass
        return {"queued": n, "reason": msg, "started": True}

    with _kick_lock:
        try:
            learned_refresh(store)
            if RECOVER_ORPHANS:
                recover_interrupted(store, ORPHAN_GRACE_S)
                _reroute_ext(store, mode)
            if int(profile.max_apply_per_day) <= 0:
                return out(0, "Daily limit reached (0 per day). Raise it in your profile to start applying.")
            if mode == "auto" and not apply_window_open(store):
                return out(0, apply_window_text(store), "window")
            signed_in = _kick_sessions(store, profile) if mode == "auto" else 0
            needs_now = _needs_count(store)
            if needs_now >= NEEDS_QUEUE_CAP and mode != "auto":
                return out(0, f"Needs you is full ({needs_now} of {NEEDS_QUEUE_CAP}). Nothing more is queued until you clear some.")
            room = _room(store, profile)
            if room <= 0:
                if mode == "auto":
                    return out(0, f"The apply queue is full ({AUTO_QUEUE_CAP} of {AUTO_QUEUE_CAP}). It fills again as jobs finish.")
                return out(0, f"Daily limit reached ({int(profile.max_apply_per_day)} per day). Applying continues tomorrow.")
            n = room if limit is None else min(room, max(0, int(limit)))
            if n <= 0:
                return out(0, "Nothing to queue (limit is 0).")
            queued, skipped, held, needs, pacer, api = 0, 0, 0, 0, _Pacer(store), None
            refused, first_refusal, manual_n = 0, "", 0
            paused, waiting_site = (APPLY.paused_vendors() if mode == "auto" else set()), 0
            retry_before = datetime.fromtimestamp(clock() - RETRY_BACKOFF_S).isoformat(timespec="seconds")
            window, seen = CANDIDATE_WINDOW, set()
            back = {r["id"]: r for r in _released(store, profile, mode)}
            if mode == "auto":              # a released run Auto would not take now ends Manual (one you answered stays yours);
                back = {k: r for k, r in back.items() if str(r.get("note") or "") == ANSWERED_NOTE   # judged on the stored job
                        or not _end_refused(store, r, auto_refusal(store.get_job(int(k)) or r, profile))}
            unsent = set(back)
            scope = _auto_scope_args(profile) if mode == "auto" else _scope_args(profile)
            while True:
                rows = [r for r in store.apply_candidates(_applyable_sources(), window, retry_before=retry_before,
                                                          max_attempts=APPLY_RETRIES + 1, **scope)
                        if r["id"] not in seen and r["id"] not in back]
                seen.update(r["id"] for r in rows)
                rows = [r for r in rows if not excluded_word(profile, r.get("title"))
                        and not (r.get("app_status") and submit_clicked(store, r["id"]))]    # a retry never follows a Submit click
                if mode == "auto":          # Auto takes only what matching.auto_ok accepts; new matches stay in Matches for you
                    kept = []
                    for r in rows:          # (`why` is this pass's reason, logged below: not reused here)
                        refusal = auto_refusal(r, profile)
                        if not refusal:
                            kept.append(r)
                            continue
                        refused += 1
                        first_refusal = first_refusal or refusal
                        _end_refused(store, r, refusal)
                    rows = kept
                for row in rows:
                    if not row.get("apply_verdict"):           # stored before verdicts existed, re-scored, or not strong/stretch
                        api = api or apply_api()
                        v, r = _preflight(api, row)
                        if v:
                            store.set_verdict(row["id"], v, r)
                            row["apply_verdict"], row["apply_reason"] = v, r
                for row in sorted(rows + list(back.values()), key=apply_order_key):
                    if queued >= n:
                        break
                    again = row["id"] in back
                    if paused and reasons.vendor_of(row) in paused:     # its breaker holds that site's jobs: leave the room to the others
                        skipped += 1
                        waiting_site += 1
                        continue
                    if not again and _needs_blocked(mode, row, needs_now + needs, store):
                        held += 1
                        continue
                    if (row.get("apply_verdict") == "alert" or company_block(store, row)
                            or pacer.seen.get(_identity(row), set()) - {row["id"]} - unsent) if again else pacer.why_not(row):
                        skipped += 1
                        continue
                    answered = again and str(row.get("note") or "") == ANSWERED_NOTE
                    sent = _send(store, row, mode, priority=answered, origin="answered" if answered else "auto")
                    if sent:
                        pacer.take(row)
                        unsent.discard(row["id"])
                        queued += sent == "queued"
                        needs += sent == "needs" and not again
                        manual_n += sent == "manual"
                back = {}
                if queued >= n or not (skipped or held or refused) or len(seen) < window or refused >= AUTO_REFUSED_MAX:
                    break                                      # never read on and on over jobs Auto refuses
                window *= 4                                    # the best jobs all wait for a cooldown: look further down the list
            _needs_notice(store, needs)
            queued += signed_in
            if not queued:
                if needs:
                    return out(0, f"{needs} job(s) need you to finish the form (see Needs you); nothing else can "
                                  "be applied to automatically right now.")
                if held:
                    return out(0, f"{held} job(s) need a person and wait because Needs you is full "
                                  f"({needs_now} of {NEEDS_QUEUE_CAP}). Jobs that need nobody are still queued.")
                if waiting_site:
                    return out(0, f"{waiting_site} job(s) wait because applications to their site keep failing and are paused. "
                                  "Jobs on other sites are queued as usual.", "breaker")
                if manual_n:
                    return out(0, f"{manual_n} job(s) are Manual: jobwatch cannot finish them by itself "
                                  "(see Manual in Applications).", "manual")
                if refused and not skipped:
                    return out(0, f"Nothing Auto takes right now: {refused} job(s) are not for Auto (for example: "
                                  f"{first_refusal}). They stay in Matches for you.", "auto_ok")
                if skipped:
                    return out(0, f"Nothing to queue right now: {skipped} job(s) wait for a company cooldown, were "
                                  "already applied to on another board, or must be applied to on the site itself.", "cooldown")
                try:
                    later = store.apply_candidates(_applyable_sources(), CANDIDATE_WINDOW,
                                                   retry_before=datetime.now().isoformat(timespec="seconds"),
                                                   max_attempts=APPLY_RETRIES + 1, **scope)
                    retrying = len({r["id"] for r in later} - seen)
                except Exception:
                    retrying = 0
                if retrying > 0:
                    return out(0, f"{retrying} job(s) that stopped earlier will be tried again within "
                                  f"{RETRY_BACKOFF_S // 60} minutes.", "retry")
                return out(0, "No new jobs that can be applied to automatically yet.", "none")
            store.set_setting("initial_apply_started", True)
            how = ("applying in the background and submitting only when every answer is known (never on a CAPTCHA)"
                   if mode == "auto" else "filling each form for you to check and submit")
            try:
                store.log_event("info", f"auto apply: queued {queued} waiting job(s)" + (f" ({why})" if why else ""))
            except Exception:
                pass
            return out(queued, f"Queued {queued} job(s): {how}.")
        except Exception as e:
            try:
                store.log_event("error", f"initial apply failed: {type(e).__name__}")
            except Exception:
                pass
            return out(0, f"Could not start applying: {type(e).__name__}.")


def recover_interrupted(store, older_than_s: float = 0.0) -> List[int]:
    """Release QUEUED rows that nothing in this process works on (jobwatch was closed or restarted with jobs waiting): each
    becomes an ERROR row, so the bounded retry queues it again if it is still eligible and it stops blocking its company's
    cooldown. `older_than_s`: 0 at startup, ORPHAN_GRACE_S while running. A job that waits in the extension's queue is not an
    orphan, and that queue is not touched here (reroute_ext_jobs does that). Never raises."""
    try:
        ids = store.reset_stale_queued(APPLY.live_ids() | set(_ext_health.queued_ids(store)), older_than_s)
        if ids:
            store.log_event("info", f"{len(ids)} interrupted application(s) released: jobwatch was closed or restarted")
        return ids
    except Exception:
        return []


CLICKED_STATUSES = ("SUBMITTED", "UNCONFIRMED")


def submit_clicked(store, job_id: int) -> bool:
    """True when the job's history holds a row written at or after a Submit click (SUBMITTED, or UNCONFIRMED such as the mark
    written right before the click), even when a later row (NEEDS_HUMAN after the click, an ERROR from the watchdog) replaced it.
    Such a job is never queued again by a retry or from Needs you unless you choose to apply again (requeue_answered
    apply_again). A Submit marker the signed-in lane's NOTHING_SENT_NOTE row followed right away is no click (that press sent
    nothing: sessionlane.maybe_sent). On a read error True, so it is not run again."""
    try:
        from .sessionlane import maybe_sent
    except Exception:
        return True
    return maybe_sent(store, job_id)


def opened_unconfirmed(store, job_id: int) -> bool:
    """The job's latest run opened it for the person and closed without a confirmation (applyqueue.OPENED_NOTE): they may
    have pressed Submit there, so, like a Submit click, nothing sends it again by itself (requeue_answered keeps it unless you
    choose to apply again, unpark_answered leaves it); only its card's Reopen or Mark applied moves it.
    True when it cannot be told."""
    try:
        from .applyqueue import OPENED_NOTE
        return str((store.get_job(int(job_id)) or {}).get("app_note") or "") == OPENED_NOTE
    except Exception:
        return True


PLAYWRIGHT_MISSING = "Playwright is not installed"


def _released(store, profile: Profile, mode: str) -> List[dict]:
    """Jobs set aside only because nothing could run them (no browser for jobwatch and no extension that takes them, the
    extension silent or paused, Playwright missing), answered on Needs you and waiting for room, or filled for practice
    (is_practice) while practice mode is off now: back among the queueing candidates once something on this computer can run
    them. The same eligibility as apply_candidates, except that a job you
    answered (ANSWERED_NOTE) stays eligible past the posting-age limit: _kick sends it as yours (origin "answered"). Never raises."""
    notes = {NO_RUNNER_NOTE, NO_RUNNER_PAGE_NOTE, ANSWERED_NOTE, EXT_SILENT_NOTE, EXT_PAUSED_NOTE, EXT_ACCESS_NOTE}
    out: List[dict] = []
    try:
        srcs, missing = set(_applyable_sources()), browser_missing()
        practiced = bool(store.get_setting(PRACTICE_ROWS_KEY, False)) and not practice_on(store)
        left = 0
        for r in store.latest_applications():
            st, note = r.get("status"), str(r.get("note") or "")
            if practiced and is_practice(r):
                left += 1
            elif not ((st == "NEEDS_HUMAN" and note in notes) or (st == "NO_BROWSER" and note.startswith(PLAYWRIGHT_MISSING))):
                continue
            r = fresh_verdict(store, dict(r, id=int(r["job_id"])))
            if r.get("state") not in ("dismissed", "applied_manually") and _skip_if_blocked(store, r, profile):
                continue
            if r.get("state") in ("dismissed", "applied_manually") or r.get("source") not in srcs \
                    or auto_fit_block(profile, r.get("tier"), r.get("score"), undecided(r), hard_mismatch(r)) \
                    or (note != ANSWERED_NOTE and too_old(r, profile, clock())) \
                    or (mode == "auto" and r.get("apply_verdict") == "assist"):
                continue
            if missing and ext_route(store, r) != "ext":
                continue
            out.append(r)
        if practiced and not left:
            store.set_setting(PRACTICE_ROWS_KEY, False)
    except Exception:
        return out
    return out


def question_groups(store, answers: Optional[dict] = None, cached: Optional[dict] = None) -> list:
    """The open questions of the jobs a question holds in Needs you, grouped (ext.questions.groups; each job with the answers
    saved for it alone). Never raises."""
    try:
        from .ext import questions as _asked
        if answers is None:
            answers = apply_api().load_answers() or {}
        return _asked.groups(store, _asked.waiting_jobs(store, queue_sets(store)), answers, cached)
    except Exception:
        return []


def question_blockers(store) -> dict:
    """{"jobs": how many jobs in Needs you wait for an answer, "questions": how many different questions}."""
    groups = question_groups(store)
    return {"jobs": len({j for g in groups for j in g.job_ids}), "questions": len(groups)}


def _li_claims(store, job) -> bool:
    """The job has a lane of its own: LinkedIn's (linkedinlane) or a signed-in site's (sessionlane)."""
    try:
        from . import linkedinlane, sessionlane
        return linkedinlane.claims(store, job) or sessionlane.claims(store, job)
    except Exception:
        return False


def _skip_if_blocked(store, row: dict, profile: Profile) -> bool:
    """A word the profile excludes in the job's title, or a company you are not interested in, ends it SKIPPED with that reason
    (guards.answered_block) and a log event. True when it did."""
    blocked = _guards.answered_block(row, profile, store)
    if blocked.ok:
        return False
    store.set_application(int(row["id"]), _guards.status_for(blocked.code), blocked.reason)
    store.log_event("info", f"not applied to {row.get('company', '')}: {row.get('title', '')}: {blocked.reason}")
    return True


def _mark_answered_waiting(store, jid: int) -> None:
    """NEEDS_HUMAN with ANSWERED_NOTE, unless that already is the job's latest row: a pass that again finds no room writes
    nothing (no new tracker row or log line every minute)."""
    row = store.get_job(int(jid)) or {}
    if row.get("app_status") != "NEEDS_HUMAN" or row.get("app_note") != ANSWERED_NOTE:
        store.set_application(int(jid), "NEEDS_HUMAN", ANSWERED_NOTE)


def requeue_answered(store, jobs, lock_timeout: float = 10, apply_again=(), why: Optional[dict] = None) -> dict:
    """Jobs from Needs you whose questions are all answered now go out again by the queueing path (`_send`: the extension when it
    takes them, else jobwatch's browser; the apply queue's caps, the daily cap at take time, not interested and the submit-time
    re-check all apply). `jobs`: [(job id, answers for that run only)]; those reach jobwatch's browser only, so a job
    that needs them and goes to the extension stays (answers saved for the job alone, answers.JOB_ANSWERS, are saved answers:
    every lane and the extension's plan get them through answers_for_job). With no room (or the extension's daily cap used up)
    a job waits in Needs you with ANSWERED_NOTE and the next queueing pass sends it. In Auto mode a job it applies to by itself
    never waits for
    room: it goes out at once, ahead of the waiting jobs and next to the running ones (applyqueue RESUME_EXTRA places, no pause
    between applications). In Auto mode, with a browser for jobwatch, a job on a board it applies on that auto mode would not
    pick by itself (outside the profile's scope, or waiting for its description check: auto_fit_block, or posted before the
    profile's posting-age limit: too_old) runs there too,
    unattended (origin "answered": the fit and the company cooldown are not checked again, everything else is), and so does a
    job in the scope with answers for this run only that could otherwise not go out now (the kick lock is busy, or the
    extension, which uses only saved answers, would take it). A job on a board auto mode does not apply on, a job that breaks
    your location, level or role filters, and (without a browser, or in Review mode) one auto mode would not pick, goes out as
    the per-job form sends it (the extension, marked fill only in ext.queue so its plan never allows Submit, else the assist
    lane; never submitted unattended), and with no room stays in Needs you ("kept"). A job opened for you that closed without a
    confirmation (opened_unconfirmed) is kept like a clicked one. A job whose title holds a word the profile
    now excludes, or whose company you are not interested in any more, is not sent in any of these ways: it ends SKIPPED with
    the reason ("skipped"; guards.answered_block). A job whose Submit was already clicked once (submit_clicked) stays ("kept")
    unless its id is in `apply_again` (you chose to apply again). -> {"queued", "waiting", "kept", "skipped"}: job id lists;
    `why` (a dict, when given) gets {job id: REQUEUE_WHY key} for every kept or waiting job. Never raises."""
    out: dict = {"queued": [], "waiting": [], "kept": [], "skipped": []}
    reasons = why if isinstance(why, dict) else {}

    def keep(jid, reason: str, where: str = "kept") -> None:
        out[where].append(jid)
        reasons[jid] = reason
    if not _SENDING:            # assisted apply only: an answered job waits for you to open it
        for jid, _extra in jobs:
            keep(jid, "off")
        return out
    again_ok = {int(j) for j in apply_again or ()}
    try:
        profile = load_profile() if profile_exists() else Profile()
    except Exception:
        profile = Profile()
    mode = auto_mode(profile)
    closed = mode == "auto" and not apply_window_open(store)
    locked = _kick_lock.acquire(timeout=lock_timeout)
    try:
        try:
            seen, unsent = _Pacer(store).seen, {int(j) for j, _e in jobs}
        except Exception:
            seen, unsent = {}, set()
        applyable = set(_applyable_sources())
        for jid, extra in jobs:
            try:
                row = store.get_job(int(jid))
                if row:
                    fresh_verdict(store, row)
                if not row or row.get("state") in ("dismissed", "applied_manually") or row.get("app_status") != "NEEDS_HUMAN":
                    keep(jid, "gone")
                    continue
                if str(row.get("app_note") or "").startswith(MANUAL_PREFIX):
                    keep(jid, "manual")     # yours to apply to: jobwatch never sends a Manual job by itself
                    continue
                if mode == "off" or (mode == "auto" and row.get("apply_verdict") == "assist") \
                        or seen.get(_identity(row), set()) - {int(jid)} - unsent \
                        or (int(jid) not in again_ok
                            and (submit_clicked(store, int(jid)) or opened_unconfirmed(store, int(jid)))):
                    keep(jid, "off" if mode == "off" else "person" if row.get("apply_verdict") == "assist" and mode == "auto"
                         else "duplicate" if seen.get(_identity(row), set()) - {int(jid)} - unsent else "clicked")
                    continue
                if _skip_if_blocked(store, row, profile):
                    out["skipped"].append(jid)
                    continue
                own_fit = bool(auto_fit_block(profile, row.get("tier"), row.get("score"), undecided(row), hard_mismatch(row))) \
                    or too_old(row, profile, clock())
                own_source = row.get("source") not in applyable
                own = own_fit or own_source
                li = _li_claims(store, row)
                direct = mode == "auto" and not li and not own_source and not browser_missing() and not hard_mismatch(row) \
                    and (own_fit or bool(extra and (not locked or _route(store, row, True) == "ext")))
                if extra and not direct and _route(store, row, True) == "ext":
                    keep(jid, "extension")
                    continue
                if closed and (li or (not direct and not own and _route(store, row, True) == "ext")):
                    if extra or li:         # the LinkedIn lane has no hours of its own; this run's answers are not remembered
                        keep(jid, "hours")
                    else:
                        _mark_answered_waiting(store, int(jid))
                        keep(jid, "hours", "waiting")
                    continue
                if li:
                    sent = "queued" if APPLY.submit(store, int(jid), auto_submit=(mode == "auto"), extra_rules=extra,
                                                    origin="auto", priority=True) else "kept"
                elif direct:
                    if int(jid) in _ext_queue.list(store):
                        _ext_queue.remove(store, int(jid))
                    sent = "queued" if APPLY.submit(store, int(jid), auto_submit=True, extra_rules=extra,
                                                    origin="answered" if own_fit else "auto", priority=True) else "kept"
                elif not locked or (_room(store, profile) <= 0 and (own or mode != "auto")):
                    sent = ""
                elif own:
                    sent = "queued" if (_ext_queue.add(store, int(jid), fill_only=True) if ext_route(store, row) == "ext" else
                                        APPLY.submit(store, int(jid), auto_submit=False, extra_rules=extra, origin="ui")) else "kept"
                else:
                    sent = _send(store, row, mode, extra, priority=True)
                if sent == "queued":
                    out["queued"].append(jid)
                    unsent.discard(int(jid))
                elif sent or extra or own or (browser_missing() and ext_route(store, row) != "ext") \
                        or int(jid) in APPLY.live_ids() or store.get_job(int(jid)).get("app_status") != "NEEDS_HUMAN":
                    keep(jid, "running" if int(jid) in APPLY.live_ids() else "room" if not sent and (own or extra) else "other")
                else:
                    _mark_answered_waiting(store, int(jid))
                    keep(jid, "room", "waiting")
            except Exception:
                keep(jid, "other")
    finally:
        if locked:
            _kick_lock.release()
    return out


# Why requeue_answered left a job in Needs you (its "why"), in words the Needs you flash uses.
REQUEUE_WHY = {"gone": "it is no longer waiting there", "off": "applying is off", "person": "it needs you at the form anyway "
               "(a CAPTCHA box, or a site jobwatch fills but you submit): use Clear checks", "duplicate": "the same opening "
               "went out from another board", "clicked": "Submit was already clicked once: tick Apply again anyway on it",
               "extension": "an answer kept for this job alone cannot go to the browser extension", "hours": "it waits for "
               "your applying hours", "room": "it waits for room in the apply queue or today's limit",
               "running": "it is already running", "other": "it could not be sent now",
               "manual": "it is Manual: open it and apply there yourself (then mark it applied)"}


UNPARK_SEEN_KEY = "unpark_seen"
UNPARK_HOLD_KEY = "unpark_hold"
UNPARK_SEEN_MAX = 3000      # well above ext.questions.MAX_JOBS: a pass over every waiting job never forgets part of itself


def hold_unparking(store, job_ids, on: bool = True) -> None:
    """Jobs you skipped on the grouped question form stay in Needs you for you: unpark_answered never sends them (`on` False
    gives one back, for when you act on it yourself). Never raises."""
    try:
        held = store.get_setting(UNPARK_HOLD_KEY, [])
        held = [int(j) for j in held] if isinstance(held, list) else []
        ids = {int(j) for j in job_ids}
        held = [j for j in held if j not in ids] + (sorted(ids) if on else [])
        store.set_setting(UNPARK_HOLD_KEY, held[-UNPARK_SEEN_MAX:])
    except Exception:
        pass


def unpark_answered(store) -> List[int]:
    """Auto mode: jobs parked in Needs you for questions the saved answers answer now (an answer remembered for another job, an
    edited answers bank, an accepted resume suggestion, with the answers saved for that job alone) go out again by themselves, as
    requeue_answered sends them. Each job is tried once per state of the answers bank and its own answers
    (questions.job_fingerprint), so a job that parks again for a question the bank cannot really answer is not sent round and
    round. -> the job ids sent. Never raises. Unhooked: always []."""
    if not _SENDING:
        return []
    try:
        profile = load_profile() if profile_exists() else Profile()
        if auto_mode(profile) != "auto":
            return []
        from .ext import questions as _asked
        answers = apply_api().load_answers() or {}
        fp = _asked.fingerprint(answers)
        seen = store.get_setting(UNPARK_SEEN_KEY, {})
        seen = dict(seen) if isinstance(seen, dict) else {}
        held = store.get_setting(UNPARK_HOLD_KEY, [])
        held = {int(j) for j in held} if isinstance(held, list) else set()
        applyable = set(_applyable_sources())
        closed = not apply_window_open(store)
        from . import sessionlane
        lanes_auto = sessionlane.auto_on(store)     # signed-in sites' unattended runs are off unless the owner turns them on
        ready = []
        for job in _asked.waiting_jobs(store, queue_sets(store)):
            jid = int(job["id"])
            jfp = _asked.job_fingerprint(answers, job, fp)
            if (jid in held or seen.get(str(jid)) == jfp or opened_unconfirmed(store, jid)
                    or str(job.get("app_note") or "").startswith(MANUAL_PREFIX) or not _asked.asked(store, job)
                    or _asked.open_questions(store, job, answers, None, fp)):
                continue                                            # a Manual job is yours to apply to: never sent by itself
            if too_old(job, profile, clock()):                      # the LinkedIn lane would skip it at submit time
                continue
            if (closed or not lanes_auto) and _li_claims(store, job):
                # not sent outside the applying hours: tried again when they open
                continue
            if not _li_claims(store, job) and (auto_fit_block(profile, job.get("tier"), job.get("score"), undecided(job),
                                                              hard_mismatch(job))
                                               or excluded_word(profile, job.get("title")) or job.get("source") not in applyable):
                continue
            seen.pop(str(jid), None)
            seen[str(jid)] = jfp
            ready.append((jid, []))
        if not ready:
            return []
        store.set_setting(UNPARK_SEEN_KEY, dict(list(seen.items())[-UNPARK_SEEN_MAX:]))
        sent = requeue_answered(store, ready, lock_timeout=2)["queued"]
        if sent:
            store.log_event("info", f"{len(sent)} job(s) that waited for an answer you saved are applying again")
        return [int(j) for j in sent]
    except Exception:
        return []


def refill_queue(store, lane: str) -> dict:
    """Called by the apply queue when `lane` ran dry: the unattended lane refills only in Auto mode, the assist lane only in
    Review mode (in Auto mode a visible browser opens only when the user starts it). Uses the saved profile. Never raises.
    Unhooked: nothing is refilled."""
    if not _SENDING:
        return {"queued": 0, "reason": "", "started": False}
    try:
        profile = load_profile() if profile_exists() else Profile()
    except Exception:
        return {"queued": 0, "reason": "", "started": False}
    if auto_mode(profile) != ("auto" if lane == UNATTENDED else "review"):
        return {"queued": 0, "reason": "", "started": False}
    return kick_auto_apply(store, profile, reason="queue refill", wait=None)


def queue_status(store) -> dict:
    """{"auto": {"queued", "running", "waiting_refill"}, "lanes": {"queued", "running"}, "needs": {"count", "next_job_id"}, "caps":
    {"auto", "needs"}, "stalled", "filled"}:
    what waits or runs in the unattended lane (the pool, whose AUTO_QUEUE_CAP is caps["auto"]) and, apart, in LinkedIn's lane
    and every signed-in site's lane (which do not share that cap), the jobs waiting for a person (queuesets.queue_sets: the one
    Needs you set every page agrees on, best fit first; next_job_id is what a "next" button would open in the assist lane, None
    when there is none), the QUEUED rows nothing works on, and the forms filled and waiting for your Submit click. Never raises."""
    lanes = APPLY.status()["lanes"]
    st = lanes[UNATTENDED]
    own = [v for k, v in lanes.items() if k == "linkedin" or str(k).startswith("session:")]
    try:
        sets = queue_sets(store)
        needs, stalled, filled = list(sets.needs_you_ids), len(sets.stalled_ids), len(sets.filled_ids)
    except Exception:
        needs, stalled, filled = [], 0, 0
    return {"auto": {"queued": int(st["queued"]), "running": int(st["running"]), "waiting_refill": bool(st["refilling"])},
            "lanes": {"queued": sum(int(v.get("queued") or 0) for v in own), "running": sum(int(v.get("running") or 0) for v in own)},
            "needs": {"count": len(needs), "next_job_id": needs[0] if needs else None},
            "caps": {"auto": AUTO_QUEUE_CAP, "needs": NEEDS_QUEUE_CAP}, "stalled": stalled, "filled": filled}


def browser_missing() -> bool:
    """jobwatch's own browser cannot fill forms on this computer: Playwright is not importable, or none of the browsers the runner
    starts (Chrome, a Chromium that Playwright installed) is on disk. Looks at the filesystem only; nothing is started."""
    try:
        spec = importlib.util.find_spec("playwright")
    except (ImportError, ValueError):
        return True
    return spec is None or not browser_installed(spec)


def playwright_installed() -> bool:
    """The Playwright package is importable (whether or not a browser for it is on disk). Nothing is imported or started."""
    try:
        return importlib.util.find_spec("playwright") is not None
    except (ImportError, ValueError):
        return False


def _browser_paths() -> List[str]:
    """Where Playwright looks for the Chrome channel the runner asks for (apply.runner.launch_browser). Edge is never used."""
    if sys.platform == "darwin":
        return ["/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"]
    if sys.platform.startswith("win"):
        bases = [os.environ.get(k) for k in ("LOCALAPPDATA", "PROGRAMFILES", "PROGRAMFILES(X86)")]
        return [os.path.join(b, *p) for b in bases if b
                for p in (("Google", "Chrome", "Application", "chrome.exe"),)]
    return ["/opt/google/chrome/chrome"]


def _playwright_browsers_dir(spec=None) -> str:
    env = os.environ.get("PLAYWRIGHT_BROWSERS_PATH", "")
    if env == "0":
        locs = list(getattr(spec, "submodule_search_locations", None) or [])
        return os.path.join(locs[0], "driver", "package", ".local-browsers") if locs else ""
    if env:
        return os.path.expanduser(env)
    if sys.platform == "darwin":
        return os.path.expanduser("~/Library/Caches/ms-playwright")
    if sys.platform.startswith("win"):
        return os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "ms-playwright")
    return os.path.join(os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache"), "ms-playwright")


def browser_installed(spec=None) -> bool:
    """Chrome where Playwright finds it, or a Chromium that `python -m playwright install chromium` downloaded."""
    try:
        if any(os.path.isfile(p) for p in _browser_paths()):
            return True
        where = _playwright_browsers_dir(spec)
        return bool(where) and any(n.startswith("chromium") for n in os.listdir(where))
    except OSError:
        return False


def _midnight() -> datetime:
    return datetime.combine(datetime.now().date() + timedelta(days=1), datetime.min.time())


def queue_blockers(store, profile: Optional[Profile] = None) -> Optional[dict]:
    """Why the apply queue is not moving, as one plain sentence: the first of applying off, checklist incomplete, no browser,
    daily cap reached, Needs you full, applying hours closed (Auto mode), pacing between applications, the apply queue's own hold (the
    daily cap counting the running jobs, the per-vendor limit, a vendor paused by its circuit breaker), waiting for the browser extension, or what the last
    queueing pass said. {"code", "text", "resume_at" (ISO time, when the wait ends by itself)}; None when nothing holds it back.
    Never raises."""
    try:
        if profile is None:
            profile = load_profile() if profile_exists() else Profile()
        if auto_mode(profile) == "off":
            return {"code": "off", "text": "Applying is off. Choose Review or Auto in your profile to start."}
        if paused(store):
            return {"code": "paused", "text": PAUSED_TEXT}
        gap = setup_gap(store, profile) if auto_mode(profile) == "auto" else []
        if gap:
            return {"code": "setup", "text": SETUP_TEXT % ", ".join(gap)}
        missing = [i["label"] for i in setup_checklist() if not i["ok"]]
        if missing:
            return {"code": "checklist", "text": "Finish your checklist first: " + ", ".join(missing) + "."}
        if browser_missing() and not (_ext_health.paired(store) and _ext_health.routing_on(store)):
            return {"code": "no_browser", "text": "No browser is available to fill forms: pair the browser extension (Settings, "
                                                  "Browser extension) or install Playwright (see Dashboard)."}
        if browser_missing() and not _ext_health.alive(store, clock()):
            return {"code": "no_browser", "text": "No browser is installed on this computer and the browser extension has not "
                                                  "responded: open your browser."}
        cap = int(profile.max_apply_per_day)
        done = applied_today(store, profile)
        if done >= cap:
            since = cap_day_start(store)
            at = _midnight() if since is None else since + timedelta(days=1)
            text = CAP_TEXT.format(done=done, cap=cap) if since is None else CAP_NIGHT_TEXT.format(done=done, cap=cap, since=since,
                                                                                                   at=at)
            return {"code": "daily_cap", "resume_at": at.isoformat(timespec="seconds"), "text": text}
        needs = _needs_count(store)
        if needs >= NEEDS_QUEUE_CAP and auto_mode(profile) != "auto":
            return {"code": "needs_full", "text": f"Needs you is full ({needs} of {NEEDS_QUEUE_CAP}). Nothing more is queued "
                                                   "until you clear some."}
        if auto_mode(profile) == "auto" and not apply_window_open(store):
            return {"code": "window", "text": apply_window_text(store)}
        st = APPLY.status()
        pace = [w["resume_at"] for w in st["workers"] if w["lane"] == UNATTENDED and w.get("resume_at")]
        busy = [w for w in st["workers"] if w["lane"] == UNATTENDED]
        if pace and len(pace) == len(busy) and max(pace) > time.time():
            at = datetime.fromtimestamp(min(pace))
            return {"code": "pacing", "resume_at": at.isoformat(timespec="seconds"),
                    "text": f"Pausing between applications until {at:%H:%M}."}
        hold = str(st["lanes"][UNATTENDED].get("hold") or "")
        if hold and st["lanes"][UNATTENDED]["queued"]:
            return {"code": "hold", "text": hold[:1].upper() + hold[1:] + ("" if hold.endswith(".") else ".")}
        sent = _ext_queue.list(store)
        if sent and (_ext_pairing.status(store) or {}).get("paired"):
            h = ext_health(store)
            text = (h["text"] + "." if h["state"] in ("permission", "paused", "access") else
                    f"The browser extension has {len(sent)} job(s) to work through, one at a time."
                    if _ext_health.alive(store, clock()) and h["state"] != "waiting" else
                    f"Waiting for the browser extension to pick up {len(sent)} job(s): open your browser.")
            return {"code": "extension", "text": text}
        if (_ext_pairing.status(store) or {}).get("paired"):
            h = ext_health(store)
            if h["state"] in ("permission", "access"):
                return {"code": "extension", "text": h["text"] + "."}
        asked = question_blockers(store)
        if asked["jobs"]:
            return {"code": "questions", "text": f"{asked['jobs']} job(s) in Needs you wait for your answer to {asked['questions']} "
                                                  "question(s): answer each once there and jobwatch applies to all of them."}
        last = store.get_setting(LAST_KICK_KEY)
        if isinstance(last, dict) and last.get("reason"):
            return {"code": "last_kick", "text": str(last["reason"])}
    except Exception:
        return None
    return None


def start_initial_apply(store, profile: Profile, *, limit: Optional[int] = None) -> dict:
    """The Start page button: kick_auto_apply in the calling thread. -> {"queued": int, "reason": str}."""
    r = kick_auto_apply(store, profile, reason="start button", wait=None, limit=limit)
    return {"queued": r["queued"], "reason": r["reason"]}


# ------------------------------------------------------------------------------------------- apply statistics
JOBWATCH_SUBMIT_NOTES = ("auto-submitted", "browser extension", "submitted with LinkedIn Easy Apply")


def submitted_by_jobwatch(note) -> bool:
    """A SUBMITTED row's note says jobwatch clicked Submit itself: "auto-submitted" (its own browser, apply.runner), "browser
    extension: ..." (the extension only reports a submit it clicked) or the LinkedIn lane's Easy Apply note. Every other
    SUBMITTED note ("finished by hand", "submitted by you", "marked as applied by you", ...) is a submit by you."""
    return str(note or "").startswith(JOBWATCH_SUBMIT_NOTES)


def apply_stats(store) -> dict:
    """Where the applications stand (by jobwatch, by you), from the latest application row per job plus the stored apply verdicts:
    {auto_submitted (SUBMITTED by jobwatch itself, submitted_by_jobwatch), by_you (the other SUBMITTED ones), filled_waiting,
    needs_you, alert_only, unconfirmed, total} plus the live queue: applying_now (jobs being applied right now, all lanes) and
    waiting (queued, not started); those two are not part of total. needs_you is the one set queuesets.queue_sets gives every
    page. Never raises."""
    try:
        sets = queue_sets(store)
        c, needs, filled = sets.done, len(sets.needs_you_ids), len(sets.filled_ids)
        own = sum(1 for r in sets.rows if r.get("chip") == "SUBMITTED" and submitted_by_jobwatch(r.get("note")))
    except Exception:
        c, needs, filled, own = {}, 0, 0, 0
    try:
        alert_only = int(store.count_alert_only())
    except Exception:
        alert_only = 0
    d = {"auto_submitted": own, "by_you": max(0, int(c.get("SUBMITTED", 0)) - own), "filled_waiting": filled,
         "needs_you": needs, "alert_only": alert_only, "unconfirmed": int(c.get("UNCONFIRMED", 0))}
    d["total"] = sum(d.values())
    try:
        st = APPLY.status()
        d["applying_now"], d["waiting"] = int(st["running"]), int(st["queued"]) + _ext_load(store)
    except Exception:
        d["applying_now"], d["waiting"] = 0, 0
    return d


# (key, label, href) of engine.apply_coverage, in the order a job is counted: the first row that fits it.
COVERAGE_ROWS = (("auto_submitted", "sent by jobwatch", "/applications?status=SUBMITTED"),
                 ("by_you", "submitted by you", "/applications?status=SUBMITTED"),
                 ("unconfirmed", "sent but not confirmed", "/applications?status=UNCONFIRMED"),
                 ("queued", "running or waiting in the queues", "/applications?status=QUEUED"),
                 ("needs_you", "waiting for you in Needs you", "/needs-you"),
                 ("filled", "filled, waiting for your Submit click", "/applications?status=FILLED"),
                 ("errors", "stopped with an error or without a browser", "/applications?status=ERROR"),
                 ("skipped", "skipped", "/applications?status=SKIPPED"),
                 ("undecided", "waiting for a description check", ""),
                 ("filters", "outside your location, level or role filters", ""),
                 ("outside", "outside what you apply to automatically", ""),
                 ("unfillable", "on sites jobwatch cannot fill", "/jobs?verdict=alert"),
                 ("suppressed", "at companies you are not interested in", ""),
                 ("cooldown", "waiting for the company cooldown", ""),
                 ("duplicate", "the same opening as a job already applied to on another board", ""),
                 ("ready", "ready now, not queued yet", ""))
COVERAGE_TTL_S = 30.0
COVERAGE_HOSTS = 5
_coverage_cache: dict = {}


def _host(part) -> str:
    """The site name of the address part after the scheme ("www.example.com:443?x" -> "example.com"), "" when there is none."""
    try:
        host = urlsplit("//" + str(part or "")).hostname or ""
    except ValueError:
        host = ""
    return host[4:] if host.startswith("www.") else host


def _split_open(store, profile: Profile, groups: dict, counts: dict) -> None:
    """The jobs nothing has happened to yet ({lower-cased company: count}) by what a queueing pass does with them (_Pacer, the
    same rules in the same order): the company is not of interest, it cools down, the same opening was applied to on another
    board, else ready. Of the ready ones of one company only the best goes now when the company cooldown is on; the others wait
    for it."""
    pacer = _Pacer(store)
    known = {ident[0] for ident in pacer.seen}
    detail = set()
    for company, n in groups.items():
        why = pacer.company_why_not({"company": company})
        if why:
            counts["suppressed" if why == "suppressed" else "cooldown"] += n
        elif _norm_words(company) in known or (pacer.days <= 0 and n > 1):
            detail.add(company)
        else:
            cools = pacer.days > 0 and bool(company)         # _Pacer.take never cools a job without a company name
            counts["ready"] += 1 if cools else n
            counts["cooldown"] += n - 1 if cools else 0
    if not detail:
        return
    taken: dict = {}
    for row in store.coverage_open_jobs(_applyable_sources(), detail, **_scope_args(profile)):
        ident, company = _identity(row), str(row.get("company") or "").lower()
        if pacer.days > 0 and company and taken.get(company):
            counts["cooldown"] += 1
        elif pacer.seen.get(ident) or ident in taken.get(company, ()):
            counts["duplicate"] += 1
        else:
            counts["ready"] += 1
            taken.setdefault(company, set()).add(ident)


def apply_coverage(store, profile: Optional[Profile] = None) -> List[dict]:
    """Where the stored software jobs went: every job that is not "excluded" (not a software engineering role) and that you have
    not marked not interested or applied to by hand counts in exactly one row of COVERAGE_ROWS, the first that fits it, so
    the counts add up to that number of jobs. Rows up to "skipped" go by the job's latest application row; the rest have no
    application yet: waiting for a description check (undecided), breaking your own location, level or role filters (hard_mismatch:
    never applied to, in any scope), outside the profile's scope (auto_fit_block, excluded_word, too_old),
    on a site jobwatch cannot fill (verdict alert, or a board it does not apply on), then the queueing rules (_split_open).
    -> [{"key", "label", "count", "href" ("" when no list shows exactly these), "extra"}]: "extra" is, for "unfillable", the
    COVERAGE_HOSTS sites with the most such jobs as (site, count), else (). A few SQL aggregates (Store.coverage_counts); the
    result is kept COVERAGE_TTL_S seconds per store, scope arguments, applyable sources and company cooldown (`clock`;
    save_profile and save_pacing clear it)."""
    if profile is None:
        profile = load_profile() if profile_exists() else Profile()
    args = _scope_args(profile)
    key = (store, args["tiers"], args["min_score"], tuple(args["exclude_words"]), args["posted_since"], tuple(_applyable_sources()),
           _pacing(store)["company_cooldown_days"])
    now = clock()
    hit = _coverage_cache.get(key)
    if hit is not None and 0 <= now - hit[0] < COVERAGE_TTL_S:
        return [dict(r) for r in hit[1]]
    counts = {k: 0 for k, _l, _h in COVERAGE_ROWS}
    groups: dict = {}
    hosts: dict = {}
    for k, detail, n in store.coverage_counts(_applyable_sources(), own_notes=JOBWATCH_SUBMIT_NOTES, **args):
        if k == "open":
            groups[str(detail or "")] = groups.get(str(detail or ""), 0) + n
            continue
        counts[k] = counts.get(k, 0) + n
        if k == "unfillable":
            site = _host(detail) or "no link"
            hosts[site] = hosts.get(site, 0) + n
    if groups:
        _split_open(store, profile, groups, counts)
    top = tuple(sorted(hosts.items(), key=lambda kv: (-kv[1], kv[0]))[:COVERAGE_HOSTS])
    rows = [{"key": k, "label": label, "count": counts[k], "href": href, "extra": top if k == "unfillable" else ()}
            for k, label, href in COVERAGE_ROWS]
    if len(_coverage_cache) > 16:
        _coverage_cache.clear()
    _coverage_cache[key] = (now, rows)
    return [dict(r) for r in rows]


# ----------------------------------------------------------------------------------------------------- pacing
_PACING_LIMITS = {"company_cooldown_days": (0, 60), "apply_gap_min": (0, 600), "apply_gap_max": (0, 600),
                  "max_apply_per_day": (0, MAX_APPLY_PER_DAY), "apply_workers": (1, APPLY_MAX_WORKERS), "apply_headless": (0, 1), "strict_captcha": (0, 1),
                  "apply_job_timeout_s": tuple(JOB_TIMEOUT_LIMITS), "apply_hours_start": (0, 23), "apply_hours_end": (0, 23),
                  "apply_days": (1, 127), "rehearsal": (0, 1), "trust_seen_vendors": (0, 1)}
PACING_LIMITS = _PACING_LIMITS
_PACING_CLAMPED = ("apply_job_timeout_s",)
_PACING_SWITCHES = ("apply_headless", "strict_captcha", "rehearsal", "trust_seen_vendors")   # 0/1; also booleans, on/off, true/false, yes/no
_PACING_LABELS = {"company_cooldown_days": "Company cooldown (days)", "apply_gap_min": "Shortest gap (seconds)",
                  "apply_gap_max": "Longest gap (seconds)", "max_apply_per_day": "Applications per day",
                  "apply_workers": "Applications at the same time", "apply_headless": "Background browser (headless)",
                  "strict_captcha": "Strict CAPTCHA rule", "apply_job_timeout_s": "Longest time for one application (seconds)",
                  "apply_hours_start": "Applying hours start", "apply_hours_end": "Applying hours end", "apply_days": "Applying days",
                  "rehearsal": "Practice mode", "trust_seen_vendors": "Trust the sites you completed by hand"}


def _pacing(store) -> dict:
    """Cooldown, gap and Auto-mode apply settings with defaults (bad stored values fall back to the default)."""
    out = {}
    for k, default in PACING_DEFAULTS.items():
        lo, hi = _PACING_LIMITS[k]
        try:
            v = int(store.get_setting(k, default))
            out[k] = v if lo <= v <= hi else default
        except Exception:
            out[k] = default
    if out["apply_gap_min"] > out["apply_gap_max"]:
        out["apply_gap_min"], out["apply_gap_max"] = PACING_DEFAULTS["apply_gap_min"], PACING_DEFAULTS["apply_gap_max"]
    return out


def get_pacing(store, profile: Optional[Profile] = None) -> dict:
    """{"company_cooldown_days", "apply_gap_min", "apply_gap_max", "apply_workers" (1-10: unattended applications at the same
    time in Auto mode), "apply_headless" (0/1: those run in a headless browser), "strict_captcha" (0/1: 1 = never auto-submit a
    form that embeds any CAPTCHA, even an invisible one; 0 = only a CAPTCHA that shows a challenge blocks), "apply_job_timeout_s"
    (30-3600: one application running longer is stopped), "apply_hours_start" and "apply_hours_end" (0-23: the hours jobwatch applies
    on its own, equal = all day), "apply_days" (1-127: the weekdays, bit 0 Monday ... bit 6 Sunday), "rehearsal" (0/1: practice
    mode, see practice_on), "trust_seen_vendors" (0/1: see seen_vendors), "max_apply_per_day"}."""
    d = _pacing(store)
    if profile is None:
        profile = load_profile() if profile_exists() else Profile()
    d["max_apply_per_day"] = int(profile.max_apply_per_day)
    return d


def limits_summary(store, profile: Optional[Profile] = None) -> dict:
    """The Settings "Limits" box as data, from the values in force now: {"lines": [{"label", "text", "href"}], "now": str}. One
    plain sentence per limit (applications per day, per company, applying hours, at the same time, per application site, posting
    age) built by the code the Settings page uses (web.routes.settings.limits_vm, web.views._limits.lines and now_line), plus a
    "Practice mode" line while practice mode is on. Never raises ({"lines": [], "now": ""})."""
    try:
        if profile is None:
            profile = load_profile() if profile_exists() else Profile()
        from .web.routes.settings import limits_vm
        from .web.views import _limits
        vm = limits_vm(store, profile, get_pacing(store, profile))
        if vm is None:
            return {"lines": [], "now": ""}
        lines = [{"label": label, "text": text, "href": href} for label, text, href in _limits.lines(vm)]
        if practice_on(store):
            lines.append({"label": "Practice mode", "text": PRACTICE_TEXT, "href": _limits.PACING})
        return {"lines": lines, "now": _limits.now_line(vm)}
    except Exception:
        return {"lines": [], "now": ""}


def _switch(v):
    if isinstance(v, bool):
        return int(v)
    t = str(v).strip().lower()
    return {"on": 1, "true": 1, "yes": 1, "off": 0, "false": 0, "no": 0}.get(t, v)


def save_pacing(store, profile: Profile, *, company_cooldown_days=None, apply_gap_min=None, apply_gap_max=None,
                max_apply_per_day=None, apply_workers=None, apply_headless=None, strict_captcha=None,
                apply_job_timeout_s=None, apply_hours_start=None, apply_hours_end=None, apply_days=None, rehearsal=None,
                trust_seen_vendors=None) -> dict:
    """Validate (0..60 days, 0..600 s, min <= max, 0..10000 per day, 1..10 workers, 0/1 switches (rehearsal too), applying hours
    0..23, applying days 1..127 (a weekday bitmask); apply_job_timeout_s is clamped to 30..3600 s) and persist; None (or blank)
    keeps a value, so callers that only send the older keys keep working. Raises ValueError with a plain sentence (nothing is
    saved) when a value is invalid. Returns the new get_pacing() dict."""
    cur = get_pacing(store, profile)
    given = {"company_cooldown_days": company_cooldown_days, "apply_gap_min": apply_gap_min, "apply_gap_max": apply_gap_max,
             "max_apply_per_day": max_apply_per_day, "apply_workers": apply_workers, "apply_headless": apply_headless,
             "strict_captcha": strict_captcha, "apply_job_timeout_s": apply_job_timeout_s, "apply_hours_start": apply_hours_start,
             "apply_hours_end": apply_hours_end, "apply_days": apply_days, "rehearsal": rehearsal,
             "trust_seen_vendors": trust_seen_vendors}
    new = dict(cur)
    for k, v in given.items():
        if v is None or (isinstance(v, str) and not v.strip()):
            continue
        if k in _PACING_SWITCHES:
            v = _switch(v)
        lo, hi = _PACING_LIMITS[k]
        try:
            f = float(str(v).strip())
            if f != int(f):
                raise ValueError
            n = int(f)
        except (TypeError, ValueError, OverflowError):
            if k in _PACING_SWITCHES:
                raise ValueError(f"{_PACING_LABELS[k]} must be on (1) or off (0).") from None
            raise ValueError(f"{_PACING_LABELS[k]} must be a whole number.") from None
        if k in _PACING_CLAMPED:
            n = max(lo, min(hi, n))
        if not lo <= n <= hi:
            if k in _PACING_SWITCHES:
                raise ValueError(f"{_PACING_LABELS[k]} must be on (1) or off (0).")
            if k == "apply_days":
                raise ValueError("Choose at least one day of the week for applying." if n == 0
                                 else f"{_PACING_LABELS[k]} must be between {lo} and {hi}.")
            raise ValueError(f"{_PACING_LABELS[k]} must be between {lo} and {hi}.")
        new[k] = n
    if new["apply_gap_min"] > new["apply_gap_max"]:
        raise ValueError("The shortest gap cannot be longer than the longest gap.")
    for k in PACING_DEFAULTS:
        store.set_setting(k, new[k])
    APPLY.set_workers(new["apply_workers"])
    store.set_setting("max_apply_per_day", new["max_apply_per_day"])
    if int(profile.max_apply_per_day) != new["max_apply_per_day"]:
        profile.max_apply_per_day = new["max_apply_per_day"]
        if profile_exists():
            update_profile(lambda disk: setattr(disk, "max_apply_per_day", new["max_apply_per_day"]))
    _coverage_cache.clear()
    APPLY.poke()
    if new["rehearsal"] != cur["rehearsal"]:
        try:
            store.log_event("info", PRACTICE_ON_TEXT if new["rehearsal"] else PRACTICE_OFF_TEXT)
        except Exception:
            pass
    if new["trust_seen_vendors"] != cur["trust_seen_vendors"]:
        learned_refresh(store)
        try:
            store.log_event("info", trust_text(bool(new["trust_seen_vendors"])))
        except Exception:
            pass
    try:
        store.log_event("info", "pacing saved: cooldown {company_cooldown_days} day(s), gap {apply_gap_min}-{apply_gap_max} s, "
                                "{max_apply_per_day} per day, {apply_workers} at a time, headless {apply_headless}, "
                                "strict CAPTCHA {strict_captcha}, {apply_job_timeout_s} s per application, applying hours "
                                "{apply_hours_start}-{apply_hours_end}, days {apply_days}".format(**new))
    except Exception:
        pass
    return get_pacing(store, profile)


# ------------------------------------------------------------------------------------------------------- practice mode
PRACTICE_NOTE = "Practice run: filled, nothing was sent"
PRACTICE_TEXT = "Practice is on: Auto mode reads, opens and fills every form and sends nothing."
PRACTICE_ON_TEXT = "Practice mode on: Auto mode reads, opens and fills every form and never clicks Submit."
PRACTICE_OFF_TEXT = ("Practice mode off: Auto mode submits again, and the jobs filled for practice can be applied to for real.")
PRACTICE_ROWS_KEY = "practice_rows"       # settings: a practice row may still be the latest row of a job


def practice_on(store) -> bool:
    """Practice mode (setting rehearsal = 1): the unattended pool reads, plans, opens and fills every form with auto_submit off, so
    each form it would have sent ends FILLED with PRACTICE_NOTE and Submit is never clicked; the extension's plan never allows
    Submit for a job jobwatch routed and the LinkedIn lane holds jobs of Auto mode. A store that cannot be read, or a stored
    value that is not off (0, false, off, no), counts as on (nothing is sent). Never raises."""
    try:
        v = store.get_setting("rehearsal", 0)
    except Exception:
        return True
    try:
        return int(_switch(v)) != 0
    except (TypeError, ValueError, OverflowError):
        return True


def practice_written(store) -> None:
    """A practice row was written: _Pacer and _released look for practice rows from now on. Never raises."""
    try:
        store.set_setting(PRACTICE_ROWS_KEY, True)
    except Exception:
        pass


def is_practice(row: dict) -> bool:
    """The row (latest application status and note) is a form filled in practice mode."""
    return row.get("status", row.get("app_status")) == "FILLED" and \
        str(row.get("note", row.get("app_note")) or "").startswith(PRACTICE_NOTE)


def practice_ids(store) -> set:
    """Ids of the jobs whose latest application row is a practice fill (is_practice); empty without a practice row. Never
    raises."""
    try:
        if not store.get_setting(PRACTICE_ROWS_KEY, False):
            return set()
        return {int(r["job_id"]) for r in store.latest_applications() if is_practice(r)}
    except Exception:
        return set()


def practice_status(store) -> dict:
    """{"on": bool, "text": PRACTICE_TEXT or ""}: for /api/status and the dashboard. Never raises."""
    on = practice_on(store)
    return {"on": on, "text": PRACTICE_TEXT if on else ""}


# ------------------------------------------------------------------------------------------- learned confirmations
TRUST_ON_TEXT = ("Trusting the sites you completed by hand: {names} apply by themselves once you completed one application there "
                 "yourself and jobwatch recognised its confirmation.")
TRUST_OFF_TEXT = "Not trusting the sites you completed by hand: {names} fill the form and wait for you to submit."


def trust_text(on: bool) -> str:
    """TRUST_ON_TEXT or TRUST_OFF_TEXT with the names of the sites that can be trusted (apply.learned.PROMOTABLE)."""
    from .apply import learned
    names = [learned.label(s) for s in sorted(learned.PROMOTABLE, key=lambda k: learned.label(k).lower())]
    return (TRUST_ON_TEXT if on else TRUST_OFF_TEXT).format(names=", ".join(names[:-1]) + " and " + names[-1])


def learned_refresh(store) -> dict:
    """Read the learned confirmations (apply/learned.py: signatures, drop-backs, the trust_seen_vendors setting) into the state
    the runner's preflight and the sites table use. Called by apply_tick, kick_auto_apply and save_pacing. Never raises."""
    from .apply import learned
    return learned.load(store)


def seen_vendors(store) -> list:
    """The Settings page's list of sites whose confirmation you completed by hand (apply.learned.rows): {source, label,
    first_seen, last_seen, count, shape, phrase, form_gone, panel, check, stale, demoted, promotable, promoted, text}. Never
    raises."""
    from .apply import learned
    return learned.rows(store)


def learned_status(store) -> dict:
    """{"trust": bool, "promoted": [{"source", "label", "since"}]}: for /api/status. Never raises."""
    from .apply import learned
    try:
        trust = learned.trusted(store)
    except Exception:
        trust = False
    st = learned.current()
    return {"trust": trust, "promoted": [{"source": s, "label": learned.label(s), "since": d}
                                         for s, d in sorted(st["promoted"].items())]}


# ------------------------------------------------------------------------------------------------------- quiet alerts
QUIET_ON_TEXT = ("Alerts are quiet while jobwatch applies in your applying hours: no sound and no popup, every alert still shows "
                 "in jobwatch")
QUIET_OFF_TEXT = "Alerts make sound and show popups again"
_quiet = {"on": False, "at": None}


def quiet_wanted(store, profile: Optional[Profile] = None) -> bool:
    """Auto mode inside applying hours you set (apply_hours_start != apply_hours_end) that are open now: the unattended pool
    works unattended then, so OS alerts stay quiet (notify.set_quiet). False with the default all-day hours. Never raises."""
    try:
        p = _pacing(store)
        if p["apply_hours_start"] == p["apply_hours_end"]:
            return False
        if profile is None:
            profile = load_profile() if profile_exists() else Profile()
        return auto_mode(profile) == "auto" and apply_window_open(store)
    except Exception:
        return False


def update_quiet(store, profile: Optional[Profile] = None, max_age: float = 0.0) -> bool:
    """Switch notify's quiet mode to quiet_wanted and log each change (QUIET_ON_TEXT, QUIET_OFF_TEXT). `max_age`: a check made
    less than that many seconds ago is reused (the apply workers ask before every job). -> quiet now. Never raises."""
    now = time.monotonic()
    if max_age > 0 and _quiet["at"] is not None and now - _quiet["at"] < max_age:
        return _quiet["on"]
    on = quiet_wanted(store, profile)
    _quiet["at"] = now
    try:
        _notify.set_quiet(on)
        if on != _quiet["on"]:
            _quiet["on"] = on
            store.log_event("info", QUIET_ON_TEXT if on else QUIET_OFF_TEXT)
    except Exception:
        pass
    return on


# ------------------------------------------------------------------------------------------------------ applying hours
WEEKDAY_NAMES = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


def _local(when) -> datetime:
    """`when` (a datetime, aware or naive local time, epoch seconds, or None for clock()) as naive local time on this computer."""
    if isinstance(when, datetime):
        return when.astimezone().replace(tzinfo=None) if when.tzinfo is not None else when
    return datetime.fromtimestamp(clock() if when is None else float(when))


def _window_open_at(start: int, end: int, days: int, now: datetime) -> bool:
    """start == end: the whole day. start < end: from start to end on one day. start > end: the window crosses midnight and
    belongs to the day it started on, so the weekday of its early hours is yesterday's."""
    def on(day: datetime) -> bool:
        return bool(days >> day.weekday() & 1)

    if start == end:
        return on(now)
    if start < end:
        return start <= now.hour < end and on(now)
    if now.hour >= start:
        return on(now)
    return now.hour < end and on(now - timedelta(days=1))


def _next_start(start: int, end: int, days: int, now: datetime) -> datetime:
    hour = 0 if start == end else start
    for offset in range(8):
        day = datetime.combine(now.date() + timedelta(days=offset), datetime.min.time()).replace(hour=hour)
        if day > now and days >> day.weekday() & 1:
            return day
    return now


def apply_window_open(store, when=None) -> bool:
    """True when jobwatch may start an application on its own at `when` (a datetime or epoch seconds; default clock()): inside the
    applying hours of an applying day (settings apply_hours_start, apply_hours_end, apply_days). Always True with the defaults.
    Never raises: when the check cannot run it counts as closed, logged once (WINDOW_CHECK_FAILED)."""
    try:
        p = _pacing(store)
        is_open = _window_open_at(p["apply_hours_start"], p["apply_hours_end"], p["apply_days"], _local(when))
    except Exception:
        _check_failed(store, "window", WINDOW_CHECK_FAILED)
        return False
    _check_ok("window")
    return is_open


def apply_window_text(store, when=None) -> str:
    """"" while jobwatch may apply on its own (see apply_window_open), else one plain sentence with the hours and the next start;
    WINDOW_CHECK_FAILED when the check cannot run. Never raises."""
    try:
        p = _pacing(store)
        start, end, days, now = p["apply_hours_start"], p["apply_hours_end"], p["apply_days"], _local(when)
        if _window_open_at(start, end, days, now):
            return ""
        nxt = _next_start(start, end, days, now)
        span = "all day" if start == end else f"between {start:02d}:00 and {end:02d}:00"
        names = "" if days == 127 else " on " + ", ".join(n[:3] for i, n in enumerate(WEEKDAY_NAMES) if days >> i & 1)
        gap = (nxt.date() - now.date()).days
        at = f"{nxt:%H:%M} today" if gap == 0 else f"{nxt:%H:%M} tomorrow" if gap == 1 else f"{WEEKDAY_NAMES[nxt.weekday()]} {nxt:%H:%M}"
        return f"Applying hours: jobwatch applies {span}{names}. Next start {at}."
    except Exception:
        _check_failed(store, "window", WINDOW_CHECK_FAILED)
        return WINDOW_CHECK_FAILED


# --------------------------------------------------------------------------------------------------------- discovery
DISCOVERY_DEFAULT_WINDOW = "week"
DISCOVERY_MAX_TITLES = 4
DISCOVERY_MAX_LINKS = 60


def _discovery():
    from . import discovery as d
    return d


def _setting(store, key: str, default=None):
    try:
        return store.get_setting(key, default)
    except Exception:
        return default


def _discovery_window(store, window: Optional[str] = None) -> str:
    w = window if window is not None else _setting(store, "discovery_window", DISCOVERY_DEFAULT_WINDOW)
    return w if isinstance(w, str) and w in _discovery().WINDOWS else DISCOVERY_DEFAULT_WINDOW


def _discovery_ats(store, ats=None) -> List[str]:
    D = _discovery()
    raw = ats if ats is not None else _setting(store, "discovery_ats", [])
    raw = [raw] if isinstance(raw, str) else raw
    keys = [str(k) for k in (raw if isinstance(raw, (list, tuple)) else []) if str(k) in D.ATS_DOMAINS]
    return list(dict.fromkeys(keys)) or list(D.DEFAULT_ATS)


def _discovery_titles(profile: Profile) -> List[str]:
    from .sources.feed_himalayas import QUERIES
    out: List[str] = []
    for t in [profile.current_title] + [QUERIES[f] for f in profile.families or () if f in QUERIES] + ["software engineer"]:
        t = re.sub(r"\s+", " ", str(t or "")).strip()
        if t and t.lower() not in {o.lower() for o in out}:
            out.append(t)
    return out[:DISCOVERY_MAX_TITLES]


def _discovery_location(profile: Profile) -> str:
    return next((str(x).strip() for x in profile.locations or () if str(x).strip()), "")


def discovery_status(store) -> dict:
    """The search settings the Search page and Settings share: {"window": ..., "ats": [...]}."""
    return {"window": _discovery_window(store), "ats": _discovery_ats(store)}


def save_discovery(store, *, window: str = "week", ats: Optional[list] = None) -> str:
    D = _discovery()
    notes = []
    if window in D.WINDOWS:
        store.set_setting("discovery_window", window)
    else:
        notes.append(f"Unknown time window ignored; kept {_discovery_window(store)}.")
    if ats is not None:
        given = list(dict.fromkeys(str(k).strip() for k in ([ats] if isinstance(ats, str) else ats) if str(k).strip()))
        known = [k for k in given if k in D.ATS_DOMAINS]
        if len(known) < len(given):
            notes.append(f"{len(given) - len(known)} unknown site group(s) ignored.")
        store.set_setting("discovery_ats", known)
    try:
        store.log_event("info", "search settings saved")
    except Exception:
        pass
    return " ".join(["Search settings saved."] + notes)


def discovery_links(store, profile: Optional[Profile] = None, *, window: Optional[str] = None, ats=None,
                    engines=None) -> List[dict]:
    D = _discovery()
    try:
        if profile is None:
            profile = load_profile() if profile_exists() else Profile()
        engines = [engines] if isinstance(engines, str) else engines
        engines = [e for e in (engines or D.ENGINES) if e in D.ENGINES] or list(D.ENGINES)
        links = D.link_outs(_discovery_titles(profile), ats=_discovery_ats(store, ats), window=_discovery_window(store, window),
                            location=_discovery_location(profile), engines=engines)
    except Exception:
        return []
    return [asdict(x) for x in links[:DISCOVERY_MAX_LINKS]]


def _discovery_fns(ctx: _Ctx, resolve=None, careers=None) -> tuple:
    D, src = _discovery(), sources()
    location = ", ".join(ctx.profile.locations or [])
    if resolve is None:
        fn = getattr(src, "resolve_lead", None)

        def resolve(lead):
            if fn is None:
                return []
            return fn(lead, location=location) if _accepts(fn, "location") else fn(lead)
    if careers is None:
        rc = getattr(src, "resolve_company", None) or (lambda name: [])
        fb = getattr(src, "fetch_company", None)

        def careers(company, title, domain=None):
            return D.find_careers_postings(company, title, domain=domain, location=location, resolve_company=rc,
                                           fetch_board=fb)
    return resolve, careers


def _ingest_discovered(ctx: _Ctx, jobs: list) -> int:
    # Stored like pasted leads, never as a silent first-scan baseline: a discovered job is new by definition.
    store, res = ctx.store, ctx.res
    fresh = {j.key for j in jobs if store.job_id_for_key(j.key) is None}
    rows = [r for r in _store_lead_jobs(ctx, jobs) if r.get("key") in fresh]
    res.new += len(rows)
    res.discovered += len(rows)
    _alert_new(ctx, rows)
    return len(rows)


def _discover_hits(ctx: _Ctx, hits: list, resolve=None, careers=None, now: Optional[datetime] = None) -> dict:
    D = _discovery()
    out = {"jobs": 0, "new": 0, "dead": [], "notes": [], "age_unknown": 0}
    try:
        cands = D.extract(hits)
        by_url = {c.url: c for c in cands if c.url}
        max_age = _setting(ctx.store, "discovery_max_age_hours", None)
        max_age = float(max_age) if isinstance(max_age, (int, float)) and not isinstance(max_age, bool) and max_age > 0 else None
        resolve, careers = _discovery_fns(ctx, resolve, careers)
        r = D.discover(cands, resolve=resolve, careers=careers, now=now, max_age_hours=max_age)
        out["notes"] += r.notes
        out["age_unknown"] = len(r.age_unknown)
        out["dead"] = [{"url": u, "company": by_url[u].company if u in by_url else "",
                        "title": by_url[u].title if u in by_url else ""} for u in r.dead]
        out["jobs"] = len(r.jobs)
        out["new"] = _ingest_discovered(ctx, r.jobs) if r.jobs else 0
    except Exception as e:
        out["notes"].append(f"discovery failed: {type(e).__name__}")
    return out


def discover_text(store, profile: Profile, text: str, *, resolve=None, careers=None) -> dict:
    out = {"jobs": 0, "new": 0, "dead": [], "notes": [], "age_unknown": 0}
    try:
        from .discovery.extract import URL_RE
        from .sources._common import off_limits_site
        ctx = _Ctx(store, profile, _emitter(store, None, ()), CycleResult(kind="discovery", started=time.time()), ())
        ctx.desc_budget = LEAD_DESC_BUDGET
        off = {u for u in URL_RE.findall(text or "") if off_limits_site(u)}
        out = _discover_hits(ctx, _discovery().parse_pasted(text or ""), resolve, careers)
        if off:
            out["notes"].append(f"{len(off)} link(s) to sites jobwatch never fetches were skipped.")
        _queue_auto(ctx)
        ctx.emit("info", f"pasted search results: {out['jobs']} posting(s) found, {out['new']} new")
    except Exception as e:
        out["notes"].append(f"could not read the pasted results: {type(e).__name__}")
    return out


# ------------------------------------------------------------------------------------------ leads + import
def _linkedin():
    from .apply import linkedin
    return linkedin


def sessions_mod():
    from . import sessions
    return sessions


def _session_board(site: str) -> str:
    """The sessions.SITES key of an off-limits board's name ("" for one that is not a signed-in site)."""
    return next((k for k, v in sessions_mod().SITES.items() if site and v.label == site), "")


def _real_sources_attr(name: str):
    from . import sources as real
    return getattr(real, name)


def _src_fn(src, name: str):
    """A pure helper (parse_leads / off_limits_site) from the sources facade, or from the real package when a fake lacks it."""
    fn = getattr(src, name, None)
    return fn if fn is not None else _real_sources_attr(name)


def _mark_lead_boards(store, bkeys: set) -> None:
    if not bkeys:
        return
    with _baseline_lock:
        try:
            cur = set(store.get_setting(LEAD_BOARDS_KEY, []) or [])
            if not bkeys <= cur:
                store.set_setting(LEAD_BOARDS_KEY, sorted(cur | bkeys))
        except Exception:
            pass


def _store_lead_jobs(ctx: _Ctx, jobs: list) -> List[dict]:
    """Store resolved lead jobs through the normal scoring path (no baseline silencing) and return their rows."""
    store, groups, order = ctx.store, {}, []
    for j in jobs:
        if j.key not in order:
            order.append(j.key)
            groups.setdefault((j.source, j.token), []).append(j)
    lead_boards, targets = set(), {}
    for (source, token), js in groups.items():
        known = store.known_keys(source, token)
        bkey = f"{source}:{token}"
        if not known and bkey not in ctx.baselines:
            lead_boards.add(bkey)    # the board's other jobs stay unseen: its first real scan is still a quiet baseline
        kept, dropped = _dedupe_group(ctx, [j for j in js if j.key not in known], alert=False)
        targets.update(dropped)
        ids = _store_fits(ctx, _score_new(ctx, kept, True))
        _index_stored(ctx, [r for r in (store.get_job(i) for i in ids) if r])
    _mark_lead_boards(store, lead_boards)
    rows, done = [], set()
    for k in order:
        t = targets.get(k)
        jid = t if isinstance(t, int) else store.job_id_for_key(t if isinstance(t, str) else k)
        if jid is None or jid in done:
            continue
        done.add(jid)
        row = store.get_job(jid)
        if row:
            rows.append(row)
    return rows


def add_leads(store, profile: Profile, blob: str) -> List[dict]:
    """Pasted leads (links or "Title at Company" lines) -> postings on the employer's own boards, stored and scored.
    One dict per lead: {"lead", "status": found|not_found|off_limits|error, "site", "message", "jobs": [...]}. Off-limits sites
    are never fetched and nothing is stored for them. Never raises; one bad lead does not stop the rest."""
    try:
        src = sources()
        leads = list(_src_fn(src, "parse_leads")(blob or ""))
        off = _src_fn(src, "off_limits_site")
    except Exception as e:
        try:
            store.log_event("warn", f"could not read the pasted leads: {type(e).__name__}")
        except Exception:
            pass
        return []
    ctx = _Ctx(store, profile, _emitter(store, None), CycleResult(kind="leads", started=time.time()))
    ctx.desc_budget = LEAD_DESC_BUDGET
    location = ", ".join(profile.locations or [])
    out = []
    for lead in leads:
        r = {"lead": lead, "status": "not_found", "site": "", "message": "", "jobs": []}
        try:
            site = off(lead)
            if site:
                r.update(status="off_limits", site=site,
                         message=f"{site} pages are never fetched by jobwatch. Paste the job as \"Title at Company\" or "
                                 "use the employer's own job link instead.")
                out.append(r)
                continue
            resolve = src.resolve_lead
            jobs = list((resolve(lead, location=location) if _accepts(resolve, "location") else resolve(lead)) or [])
            if not jobs:
                jobs = [j for j in _careers_fallback(src, lead, location) if not off(j.url) and not off(j.apply_url)]
            rows = _store_lead_jobs(ctx, jobs) if jobs else []
            for x in rows:
                if _num(x.get("score")) >= ctx.notify_min:
                    _alert_for(ctx, x, dream=False)
            r["jobs"] = [{"id": x["id"], "title": x.get("title", ""), "company": x.get("company", ""),
                          "url": x.get("url") or x.get("apply_url") or "", "tier": x.get("tier", ""),
                          "score": int(x.get("score") or 0), "verdict": x.get("apply_verdict") or ""} for x in rows]
            if r["jobs"]:
                companies = sorted({x["company"] for x in r["jobs"] if x["company"]})
                r.update(status="found", message=f"Found {len(r['jobs'])} posting(s)"
                         + (f" at {', '.join(companies)}" if companies else "") + " on the employer's own job board.")
            else:
                r["message"] = ("No matching posting was found on the employer's own job boards. Try the employer's own "
                                "job link.")
        except Exception as e:
            r.update(status="error", jobs=[], message=_lead_error(e))
            ctx.emit("warn", f"lead lookup failed: {type(e).__name__}")
        out.append(r)
    n = sum(1 for r in out if r["status"] == "found")
    ctx.emit("info", f"added leads: {n} of {len(out)} found")
    return out


def add_web_finds(store, profile: Profile, jobs: list) -> List[dict]:
    """Postings on sites jobwatch never reads (LinkedIn, Naukri, ...) as the person's own browser showed them on a search results
    page (sources/web_finds builds each from the result's text) -> stored and scored like any job, on title and place only: no
    page is read and no description fetched. A copy of a stored job (same key, link, or company, title and place: dedupe) is
    not stored again and never changes the stored row. One dict per distinct job, in order: {"id", "new", "site"}. Never
    raises."""
    from .sources import web_finds as _web
    try:
        ctx = _Ctx(store, profile, _emitter(store, None), CycleResult(kind="web", started=time.time()))
        where: Dict[str, int] = {}
        order, fresh = [], []
        for j in jobs or []:
            if j is None or j.key in {o.key for o in order}:
                continue
            order.append(j)
            jid = store.job_id_for_key(j.key)
            if jid is None:
                fresh.append(j)
            else:
                where[j.key] = jid
        kept, targets = fresh, {}
        if fresh:
            try:
                r = _dedupe().dedupe_jobs(fresh, store.identity_index())
                kept = r.kept
                targets = {j.key: t for j, _, t in r.dropped}
                targets.update({u.job.key: u.job_id for u in r.merged})     # a stored copy keeps its own data
            except Exception as e:
                ctx.emit("warn", f"duplicate check skipped for web finds: {type(e).__name__}")
        score, fits = _score_fn(ctx), []
        for j in kept:
            try:
                fits.append((j, score(j)))
            except Exception as e:
                ctx.emit("error", f"scoring failed for {j.company}: {type(e).__name__}")
        new_ids = set(_store_fits(ctx, fits))
        for j, _f in fits:
            jid = store.job_id_for_key(j.key)
            if jid is not None:
                where[j.key] = jid
        for k, t in targets.items():
            jid = t if isinstance(t, int) else where.get(t) if isinstance(t, str) else None
            if jid is not None:
                where[k] = jid
        out, done = [], set()
        for j in order:
            jid = where.get(j.key)
            if jid is None or jid in done:
                continue
            done.add(jid)
            out.append({"id": jid, "new": jid in new_ids, "site": _web.site_name(j)})
        for jid in sorted(new_ids):
            row = store.get_job(jid)
            if row and _num(row.get("score")) >= ctx.notify_min:
                _alert_for(ctx, row, dream=False)
        ctx.emit("info", f"web finds: {len(new_ids)} added, {len(out) - len(new_ids)} already stored")
        return out
    except Exception as e:
        try:
            store.log_event("warn", f"could not add the web finds: {type(e).__name__}")
        except Exception:
            pass
        return []


def _careers_fallback(src, lead: str, location: str) -> list:
    # Only a company given as a domain adds anything: for a plain name resolve_lead already probed the same boards.
    if re.match(r"(?:https?://|www\.)", lead, re.I):
        return []
    from .sources import leads as _leads
    title, company, _ = _leads.split_lead(lead)
    domain = company.strip().lower()
    if not title or not re.fullmatch(r"(?:[a-z0-9-]+\.)+[a-z]{2,}", domain):
        return []
    return list(_discovery().find_careers_postings(
        company, title, domain=domain, location=location,
        resolve_company=getattr(src, "resolve_company", None) or (lambda name: []),
        fetch_board=getattr(src, "fetch_company", None)) or [])


def _lead_error(e: Exception) -> str:
    if type(e).__name__ == "SourceError":      # sources' messages are written for the user
        return str(e)[:200]
    return f"Could not look this up right now ({type(e).__name__}). Try again later."


_LEGAL_ONLY = re.compile(r"^(inc|incorporated|llc|llp|ltd|limited|pvt|private|corp|corporation|co|company|plc|gmbh|ag|bv|sa|"
                         r"pte|pty)\.?$", re.I)


def _split_names(blob: str) -> List[str]:
    out, seen = [], set()
    for line in re.split(r"[\r\n]+", blob or ""):
        line = line.strip().strip("-*•").strip()
        parts = [line] if re.search(r"https?://|www\.", line, re.I) else re.split(r"[,;]", line)
        for p in parts:
            p = re.sub(r"\s+", " ", p).strip()
            if len(p) < 2 or _LEGAL_ONLY.match(p) or p.lower() in seen:
                continue
            seen.add(p.lower())
            out.append(p)
            if len(out) >= MAX_IMPORT_NAMES:
                return out
    return out


def import_companies(store, blob: str) -> List[dict]:
    """Several dream companies at once: one dict per name {"name", "status": added|exists|not_found, "boards":
    ["greenhouse:acme"], "message"}. Uses sources.resolve_company; new boards are added as dream companies (tier "watch").
    Never raises."""
    from .models import Company
    out = []
    try:
        src = sources()
        off = _src_fn(src, "off_limits_site")
        existing = {(c.ats, c.token.lower()) for c in store.list_companies(enabled_only=False)}
    except Exception as e:
        try:
            store.log_event("warn", f"company import failed: {type(e).__name__}")
        except Exception:
            pass
        return []
    for name in _split_names(blob):
        r = {"name": name, "status": "not_found", "boards": [], "message": ""}
        try:
            site = off(name)
            boards = [] if site else list(src.resolve_company(name) or [])
            if not boards:
                r["message"] = (f"{site} is never fetched; enter the company name instead." if site else
                                "No public job board found for this name.")
                out.append(r)
                continue
            added = 0
            for b in boards:
                ident = (b.ats, str(b.token).lower())
                r["boards"].append(f"{b.ats}:{b.token}")
                if ident not in existing:
                    store.add_company(Company(b.name or name, b.ats, b.token, True, "watch"))
                    existing.add(ident)
                    added += 1
            r["status"] = "added" if added else "exists"
            r["message"] = f"Added {added} board(s) to your dream companies." if added else "Already a dream company."
        except Exception as e:
            r.update(status="not_found", boards=[], message=_lead_error(e))
        out.append(r)
    try:
        store.log_event("info", f"company import: {sum(1 for r in out if r['status'] == 'added')} of {len(out)} added")
    except Exception:
        pass
    if any(r["status"] == "added" for r in out):
        dream_changed(store)
    return out


# ------------------------------------------------------------------------------------------- MVP flow: pause, inbox, buckets
PAUSED_KEY = "paused"
PAUSED_TEXT = "Paused: nothing new starts until you press Resume. Applications already running finish."


def paused(store) -> bool:
    """The owner pressed Pause: no queueing pass, no new unattended or automatic run starts (running ones finish).
    Never raises."""
    try:
        return store.get_setting(PAUSED_KEY, False) is True
    except Exception:
        return False


def set_paused(store, on: bool) -> bool:
    """Pause (True) or resume (False). Waiting workers see it at once (APPLY.poke); resuming starts a queueing pass."""
    store.set_setting(PAUSED_KEY, bool(on))
    try:
        store.log_event("info", "applying paused by you" if on else "applying resumed by you")
    except Exception:
        pass
    APPLY.poke()
    if not on:
        try:
            kick_auto_apply(store, reason="resumed", wait=0)
        except Exception:
            pass
    return bool(on)


def pause_text(store) -> str:
    return PAUSED_TEXT if paused(store) else ""


MANUAL_PREFIX = "manual: "
MANUAL_HANDOVER = "jobwatch fills this site's form but you submit it there"


def manual_note(why: object = "") -> str:
    """The note of a job jobwatch cannot finish by itself: you open it and apply (Applications, Manual: Open + Copy answers)."""
    why = re.sub(r"\s+", " ", str(why or "")).strip()
    return MANUAL_PREFIX + (why or MANUAL_HANDOVER)


EXPIRE_DAYS = 14
EXPIRED_NOTE = "posting too old or closed: it waited %d days for you" % EXPIRE_DAYS
EXPIRED_STUCK_NOTE = "jobwatch could not finish it in %d days: open the posting if you still want it" % EXPIRE_DAYS
EXPIRE_KEY = "expired_at"
EXPIRE_EVERY_S = 3600.0


def _expires(r: dict, pending: set, retrying: set) -> str:
    """The note a pending latest row ends with after EXPIRE_DAYS, "" when it does not: EXPIRED_NOTE for a row waiting for you
    (bucket "waiting"), EXPIRED_STUCK_NOTE for one waiting on jobwatch itself ("in_progress", a queued one aside). Never a
    Manual job (yours to apply to), a form opened for you that may have been sent (OPENED_NOTE), Greenhouse's emailed code
    step or a practice fill: those keep their own row."""
    from .apply import runner as _runner
    from .applyqueue import OPENED_NOTE
    note = str(r.get("note") or "")
    if r.get("status") == "QUEUED" or is_practice(r) or note.startswith(MANUAL_PREFIX) \
            or note in (OPENED_NOTE, _runner.GH_CODE_NOTE):
        return ""
    b = bucket(r, pending=pending, retrying=retrying)
    return EXPIRED_NOTE if b == "waiting" else EXPIRED_STUCK_NOTE if b == "in_progress" else ""


def expire_waiting(store, now: Optional[float] = None, force: bool = False) -> List[int]:
    """Every pending job (_expires) whose latest row is older than EXPIRE_DAYS ends Failed (SKIPPED, with _expires' note):
    nothing stays pending past 14 days. At most once an hour unless `force`. A job whose Submit was clicked keeps that history,
    so it is never applied to again. -> the job ids. Never raises."""
    now = clock() if now is None else float(now)
    try:
        last = float(store.get_setting(EXPIRE_KEY, 0) or 0)
        if not force and now - last < EXPIRE_EVERY_S:
            return []
        store.set_setting(EXPIRE_KEY, now)
        cut = datetime.fromtimestamp(now - EXPIRE_DAYS * 86400).isoformat(timespec="seconds")
        out = []
        rows = queue_sets(store).rows
        pending, retrying = set(), retrying_ids(store, rows)
        for r in rows:
            note = _expires(r, pending, retrying) if str(r.get("time") or "") < cut else ""
            if note and int(r["job_id"]) not in APPLY.live_ids():
                store.set_application(int(r["job_id"]), "SKIPPED", note)
                out.append(int(r["job_id"]))
        if out:
            store.log_event("info", "%d job(s) waited more than %d days and ended as failed (posting too old or closed)"
                            % (len(out), EXPIRE_DAYS))
        return out
    except Exception:
        return []


INBOX_MAX = 10
INBOX_TTL_S = 20.0
INBOX_SLOTS = 8                 # remembered inboxes, one per `cached` value
_inbox_memo: dict = {}
_last_pending: set = set()      # bucket's default `pending` (always empty now)
_last_retrying: set = set()     # retrying_ids at the latest inbox read (bucket's default)


def retrying_ids(store, rows=None) -> set:
    """Jobs whose latest row is ERROR or NO_BROWSER that jobwatch picks again by itself: Playwright missing (_released, once a
    browser is installed) or attempts left for the bounded retry (fewer than APPLY_RETRIES + 1 QUEUED rows, the waits a restart
    or Pause released aside). `rows`: queue_sets rows (default: read now). Never raises (empty)."""
    from .db import STALE_QUEUED_NOTE
    try:
        rows = queue_sets(store).rows if rows is None else rows
        err = [r for r in rows if r.get("status") in ("ERROR", "NO_BROWSER")]
        prefetch = getattr(store, "prefetch_histories", None)
        if prefetch is not None and err:
            prefetch([int(r["job_id"]) for r in err], 200)
        out = set()
        for r in err:
            jid, note = int(r["job_id"]), str(r.get("note") or "")
            if r.get("status") == "NO_BROWSER" and note.startswith(PLAYWRIGHT_MISSING):
                out.add(jid)
                continue
            hist = store.application_history(jid, 200)
            tries = sum(1 for h in hist if h.get("status") == "QUEUED") - \
                sum(1 for h in hist if h.get("status") == "ERROR" and h.get("note") == STALE_QUEUED_NOTE)
            if tries < APPLY_RETRIES + 1:
                out.add(jid)
        return out
    except Exception:
        return set()


def waiting_kind(row: dict) -> str:
    """Why a latest row waits for you, "" when it does not: "question" (a job a question holds: inbox groups, "more" or "own"),
    "check" (at the form: code, CAPTCHA, sign-in, opened without a confirmation), "ready" (a filled form to submit, or a Submit
    that could not be clicked: Open and finish it). Every row bucket() calls "waiting" is one of these (inbox lists them)."""
    from .apply import runner as _runner
    from .ext import questions as _q
    status = str(row.get("status", row.get("app_status")) or "")
    note = str(row.get("note", row.get("app_note")) or "")
    if status == "FILLED":
        return "" if is_practice(row) else "ready"
    if status != "NEEDS_HUMAN" or note in _RELEASED_NOTES or note.startswith(MANUAL_PREFIX):
        return ""
    if note == _runner.SUBMIT_NOT_CLICKED_NOTE:
        return "ready"
    if _check_kind(row):
        return "check"
    return "question" if _q.category(note, row.get("apply_reason")) in _q.QUESTION_CATEGORIES else ""


def _inbox_stamp(store, answers: Optional[dict], cached: Optional[dict]) -> Optional[tuple]:
    """What changes whenever the inbox may, read without touching the database: the store's write count (every statement but a
    SELECT, perf.TimedLock.writes), the answers and profile files, the answers and `cached` given. None: not remembered."""
    writes = getattr(getattr(store, "_wlock", None), "writes", None)
    if writes is None:
        return None

    def stat(path) -> Optional[tuple]:
        try:
            st = os.stat(path)
            return st.st_mtime_ns, st.st_size
        except OSError:
            return None
    given = None if answers is None else json.dumps(answers, sort_keys=True, default=str)
    return (str(getattr(store, "path", id(store))), writes, stat(paths.answers_path()), stat(paths.profile_path()), given,
            None if cached is None else json.dumps(cached, sort_keys=True, default=str))


def auto_ok_tiers(profile: Profile) -> tuple:
    """The fit tiers Auto applies to (matching.auto_ok): Strong, and Stretch only with auto_scope "stretch"."""
    return ("strong", "stretch") if getattr(profile, "auto_scope", "") == "stretch" else ("strong",)


def _check_kind(row: dict) -> str:
    """"code" | "captcha" | "signin" | "opened" for a NEEDS_HUMAN row that waits for the person at the form, else ""."""
    from .applyqueue import OPENED_NOTE
    from .ext import questions as _q
    note = str(row.get("note", row.get("app_note")) or "")
    if note == OPENED_NOTE:
        return "opened"
    try:
        from . import sessionlane, sessions as _sess
        key = _sess.site_for_job(row)
        if key and note in sessionlane.parked_notes(key):
            return "signin"
    except Exception:
        pass
    cat = _q.category(note, row.get("apply_reason"))
    return cat if cat in ("code", "captcha") else ""


def inbox(store, answers: Optional[dict] = None, cached: Optional[dict] = None) -> dict:
    """What waits for you, capped: {"groups": at most INBOX_MAX question groups (ext.questions groups of the jobs waiting for a
    question), the ones that unlock the most in-scope jobs first (answer it and that many jobs have every answer), each
    {"key", "label", "kind", "options", "sensitive", "unlocks" (in-scope jobs it alone completes), "job_ids"}; "checks": jobs that
    wait for you at the form, [{"job_id", "kind": "code"|"captcha"|"signin"|"opened", "note"}]; "more": the question groups not
    shown (their jobs wait too); "ready": forms to finish, [{"job_id", "note"}] (filled for your Submit, or Submit could not be
    clicked: Open); "own": the jobs whose open questions belong to no group (each answered on its own form)}. Manual jobs are
    left out. Remembered per `cached` value for INBOX_TTL_S while nothing is written
    (_inbox_stamp: a status poll reads nothing). Never raises (empty)."""
    global _last_pending, _last_retrying
    from .apply import runner as _runner
    from .ext import questions as _q
    empty = {"groups": [], "checks": [], "more": 0, "ready": [], "own": []}
    try:
        stamp = _inbox_stamp(store, answers, cached)
        slot = stamp[-1] if stamp else None
        hit = _inbox_memo.get(slot)
        if stamp and hit and hit[0] == stamp and time.monotonic() - hit[1] < INBOX_TTL_S:
            _last_pending, _last_retrying = set(hit[3]), set(hit[4])
            return copy.deepcopy(hit[2])
        sets = queue_sets(store)
        answers = answers if answers is not None else (apply_api().load_answers() or {})
        profile = load_profile() if profile_exists() else Profile()
        tiers = set(auto_ok_tiers(profile))
        pending, retrying = set(), retrying_ids(store, sets.rows)
        checks, ready = [], []
        for r in sets.rows:
            if r.get("state") in ("dismissed", "applied_manually") or int(r["job_id"]) in pending:
                continue
            kind = waiting_kind(r)
            if kind == "check":
                checks.append({"job_id": int(r["job_id"]), "kind": _check_kind(r), "note": str(r.get("note") or "")})
            elif kind == "ready":
                ready.append({"job_id": int(r["job_id"]), "note": str(r.get("note") or "")})
        jobs = [j for j in _q.waiting_jobs(store, sets) if int(j["id"]) not in pending
                and waiting_kind({"status": "NEEDS_HUMAN", "note": j.get("app_note"), "apply_reason": j.get("apply_reason"),
                                  "source": j.get("source"), "url": j.get("url"), "apply_url": j.get("apply_url")}) == "question"]
        groups = _q.groups(store, jobs, answers, cached)
        fp = _q.fingerprint(answers)
        tier = {int(j["id"]): j.get("tier") for j in jobs}
        open_n = {int(j["id"]): len(_q.open_questions(store, j, answers, (cached or {}).get(int(j["id"])), fp)) for j in jobs}
        ranked = []
        for g in groups:
            mine: Dict[int, int] = {}
            for jid, _label in g.members:
                mine[jid] = mine.get(jid, 0) + 1
            scope = [j for j in g.job_ids if tier.get(j) in tiers]
            unlocks = [j for j in scope if open_n.get(j, 0) <= mine.get(j, 0)]
            ranked.append(((len(unlocks), len(scope), len(g.job_ids)), g, len(unlocks)))
        ranked.sort(key=lambda x: (-x[0][0], -x[0][1], -x[0][2], x[1].label.lower()))
        shown = [{"key": g.key, "label": g.label, "kind": g.kind, "options": list(g.options), "sensitive": g.sensitive,
                  "unlocks": n, "job_ids": list(g.job_ids)} for k, g, n in ranked if k[1] > 0][:INBOX_MAX]  # in Auto's scope
        grouped = {j for g in groups for j in g.job_ids}
        out = {"groups": shown, "checks": checks, "more": max(0, len(ranked) - len(shown)), "ready": ready,
               "own": [int(j["id"]) for j in jobs if int(j["id"]) not in grouped]}
        _last_pending, _last_retrying = set(pending), set(retrying)
        if stamp:
            if slot not in _inbox_memo and len(_inbox_memo) >= INBOX_SLOTS:
                _inbox_memo.clear()
            _inbox_memo[slot] = (stamp, time.monotonic(), copy.deepcopy(out), frozenset(pending), frozenset(retrying))
        return out
    except Exception:
        return empty


BUCKETS = ("applied", "sent_unconfirmed", "waiting", "manual", "failed", "in_progress")
_RELEASED_NOTES = frozenset((ANSWERED_NOTE, NO_RUNNER_NOTE, NO_RUNNER_PAGE_NOTE, EXT_SILENT_NOTE, EXT_PAUSED_NOTE,
                             EXT_ACCESS_NOTE))     # NEEDS_HUMAN rows _released sends again by itself


def bucket(row: dict, inbox_ids: Optional[set] = None, pending: Optional[set] = None, retrying: Optional[set] = None) -> str:
    """Where one job stands (a latest-application row, queuesets shape; a job row with app_status/app_note works too):
    "applied" (sent and confirmed, or you applied), "sent_unconfirmed" (sent, no confirmation seen: never offered again),
    "waiting" (needs you, and inbox() lists it: waiting_kind), "manual" (only a job jobwatch cannot finish: a Manual note,
    "apply yourself", an alert-only site; jobwatch never sends it by itself), "failed" (with its reason: nothing picks it again),
    "in_progress" (queued, running, answered and waiting for room, released until something can run it, a company cooldown
    hold, a run with a retry left). "" for a job you turned down. `pending` / `retrying`: jobs held for later (none now)
    and retrying_ids (default: as at the latest inbox() read). `inbox_ids` is accepted for callers that pass it."""
    status = str(row.get("status", row.get("app_status")) or "")
    note = str(row.get("note", row.get("app_note")) or "")
    if row.get("state") == "dismissed" or status == "NOT_INTERESTED":
        return ""
    if status == "SUBMITTED" or row.get("state") == "applied_manually":
        return "applied"
    if status == "UNCONFIRMED":
        return "sent_unconfirmed"
    if status == "QUEUED":
        return "in_progress"
    jid = int(row.get("job_id", row.get("id")) or 0)
    if status == "FILLED":
        return "in_progress" if is_practice(row) else "waiting"
    if status == "NEEDS_HUMAN":
        if note.startswith(MANUAL_PREFIX):
            return "manual"
        if jid in (_last_pending if pending is None else pending):
            return "in_progress"
        return "waiting" if waiting_kind(row) else "in_progress"
    if status in ("ERROR", "NO_BROWSER"):
        back = note.startswith(("not started", "waiting to start", RETRY_ONCE_PREFIX, PLAYWRIGHT_MISSING)) \
            or jid in (_last_retrying if retrying is None else retrying)
        return "in_progress" if back else "failed"
    if status == "SKIPPED":
        return "manual" if note.startswith(MANUAL_PREFIX) or note.lower().startswith("apply yourself") \
            or row.get("apply_verdict") == "alert" else "failed"
    return "in_progress"


def bucket_counts(store) -> Dict[str, int]:
    """{bucket: jobs} over every job with an application (BUCKETS keys, 0 when none) plus "manual" for the strong jobs on sites
    jobwatch cannot fill that you have not applied to (Store.alert_jobs). Never raises."""
    out = {b: 0 for b in BUCKETS}
    try:
        inbox(store)
        pending, retrying = set(_last_pending), set(_last_retrying)
        for r in queue_sets(store).rows:
            b = bucket(r, pending=pending, retrying=retrying)
            if b:
                out[b] += 1
        try:
            have = {int(r["job_id"]) for r in queue_sets(store).rows}
            out["manual"] += len([r for r in store.alert_jobs(1000) if int(r["id"]) not in have])
        except Exception:
            pass
    except Exception:
        pass
    return out


RETRY_ONCE_PREFIX = "a field did not fill, trying once more: "

AUTO_DESC_WAIT = "description not read yet"      # matching.auto_ok's reason: the job waits for the description backfill
_AUTO_NO_STACK = "add your stack words in Setup"


AUTO_REFUSED_MAX = 4 * CANDIDATE_WINDOW     # refused candidates one queueing pass reads at most before it stops looking further
SETUP_TEXT = "Auto mode needs Setup first: %s. Nothing is applied to automatically until Setup is complete."


def setup_gap(store, profile: Profile, answers: Optional[dict] = None) -> List[str]:
    """What Setup still needs before Auto may apply, in Setup's words (web.routes._mvp.setup_missing; [] when complete). Read
    when a queueing pass starts and again when an automatic run starts, so an old profile, the command line or cleared facts
    never let Auto apply with Setup incomplete. Never raises: a check that fails counts as incomplete."""
    try:
        from .web.routes import _mvp
        a = answers if answers is not None else (apply_api().load_answers() or {})
        return [str(x) for x in _mvp.setup_missing(store, profile, a)]
    except Exception:
        return ["Setup could not be checked"]


def _auto_scope_args(profile: Profile) -> dict:
    """_scope_args narrowed to what matching.auto_ok can take (auto_ok_tiers, posted at most AUTO_MAX_AGE_DAYS ago with a day to
    spare), so a queueing pass does not read the jobs Auto refuses anyway. The same without auto_ok."""
    args = _scope_args(profile)
    m = matching()
    if getattr(m, "auto_ok", None) is None:
        return args
    args["tiers"] = tuple(t for t in args["tiers"] if t in auto_ok_tiers(profile))
    days = getattr(m, "AUTO_MAX_AGE_DAYS", None)
    if isinstance(days, int) and days > 0:
        since = (datetime.fromtimestamp(clock(), timezone.utc) - timedelta(days=days + 1)).strftime("%Y-%m-%dT00:00:00Z")
        args["posted_since"] = max(str(args.get("posted_since") or ""), since)
    return args


def _end_refused(store, row: dict, why: str) -> bool:
    """A job Auto refuses (`why`, auto_refusal) is never dropped silently: with an application row it ends Manual with the
    reason, or, when only its description is missing, waits for it (ERROR, db.STALE_QUEUED_NOTE: no attempt, the description
    backfill reads it and the queueing pass takes it once it is read). A new match has no row: it stays in Matches. -> True
    when the job is refused. Never raises."""
    from .db import STALE_QUEUED_NOTE
    if not why:
        return False
    status = row.get("app_status", row.get("status"))
    note = row.get("app_note", row.get("note"))
    try:
        if status and why != AUTO_DESC_WAIT:
            store.set_application(int(row["id"]), "SKIPPED", manual_note("not for Auto: " + why))
        elif status and (status, note) != ("ERROR", STALE_QUEUED_NOTE):
            store.set_application(int(row["id"]), "ERROR", STALE_QUEUED_NOTE)
    except Exception:
        pass
    return True


def auto_refusal(job, profile: Profile) -> str:
    """Why Auto mode does not take this job (a stored row or a models.Job), "" when it does: matching.auto_ok (a strong match,
    Stretch only with auto_scope "stretch", a description, a stated location, posted at most matching.AUTO_MAX_AGE_DAYS ago,
    one of the profile's stack words in the job text). A profile without stack words is not held to them. A matching without
    auto_ok (the fake one of the tests) takes every job. Never raises: a check that fails refuses."""
    fn = getattr(matching(), "auto_ok", None)
    if fn is None:
        return ""
    try:
        ok, why = fn(job, profile, now=datetime.fromtimestamp(clock()).astimezone())
    except Exception:
        return "could not check this job for Auto"
    if ok or (why == _AUTO_NO_STACK and not getattr(profile, "stack_words", None)):
        return ""
    return str(why or "not for Auto")
