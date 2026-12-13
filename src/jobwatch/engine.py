"""Orchestration: watch cycles, market sweeps, alerts and the (single) apply worker.

Other packages (sources, matching, apply) are imported lazily through the three accessor functions below so this module
loads even when they are missing and so tests can swap them for fakes.
"""
from __future__ import annotations

import inspect
import json
import os
import queue
import random
import re
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime
from typing import Callable, List, Optional

from . import domains as _domains
from . import notify as _notify
from . import paths
from .models import FAMILIES, Profile

MAX_WORKERS = 6
DESC_BUDGET = 40          # description fetches per cycle (polite)
ALERT_OS_LIMIT = 3        # at most this many OS popups per cycle, then one summary
DOMAIN_MODES = ("prefer", "focus", "off")
COMPANY_DOMAINS_KEY = "company_domains"      # settings cache: {company: {domain: strength}}
MAP_SAMPLE_JOBS = 40      # jobs per company used to build the company domain map
MAP_SAMPLE_CHARS = 6000   # description characters per job used for it
VERDICTS = ("auto", "assist", "alert")       # apply.runner.preflight verdicts
LEAD_DESC_BUDGET = 10     # description fetches per add_leads call
MAX_IMPORT_NAMES = 200
LEAD_BOARDS_KEY = "lead_boards"              # settings: boards that only hold jobs added from pasted leads (not baselined)
PACING_DEFAULTS = {"company_cooldown_days": 7, "apply_gap_min": 20, "apply_gap_max": 60}
ADZUNA_KEYS = ("adzuna_app_id", "adzuna_app_key")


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
        self.build_plan, self.run_apply = resolver.build_plan, runner.run_apply
        self.default_answers = getattr(answers, "default_answers", lambda: {"rules": []})
        self.preflight = getattr(runner, "preflight", None)


def apply_api():
    return _ApplyApi()


# ----------------------------------------------------------------------------------------- profile storage
_PROFILE_FIELDS = {f.name: f for f in fields(Profile)}


def profile_exists() -> bool:
    return paths.profile_path().exists()


def load_profile() -> Profile:
    p = Profile()
    try:
        data = json.loads(paths.profile_path().read_text(encoding="utf-8"))
    except Exception:
        return p
    if not isinstance(data, dict):
        return p
    for k, v in data.items():
        f = _PROFILE_FIELDS.get(k)
        if f is None:
            continue
        try:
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
        except (TypeError, ValueError):
            continue
    if p.domain_mode not in DOMAIN_MODES:
        p.domain_mode = "prefer"
    p.domains = list(dict.fromkeys(d for d in p.domains if d in _domains.DOMAINS))
    p.past_employers = list(dict.fromkeys(e.strip() for e in p.past_employers if e.strip()))
    return p


def save_profile(p: Profile) -> None:
    path = paths.profile_path()
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(p.asdict(), indent=2), encoding="utf-8")
    os.replace(tmp, path)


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


def _scorer(profile: Profile, cmap: Optional[dict]) -> Callable:
    """`score(job)` bound to the profile and the company domain map (older/fake scorers without the parameter still work)."""
    fn = matching().score
    if cmap and _takes_company_domains(fn):
        return lambda job: fn(job, profile, company_domains=cmap)
    return lambda job: fn(job, profile)


_rescore_lock = threading.Lock()


def rescore_async(store, profile: Profile) -> threading.Thread:
    """Re-score every stored job after the profile or the domain map changed (Store.upsert_jobs only ever upgrades tiers).
    Runs in a background thread (one re-score at a time); returns the thread."""
    def work():
        with _rescore_lock:
            try:
                score = _scorer(profile, company_domain_map(store))
                n = store.rescore_all(score)
                store.log_event("info", f"profile changed: re-scored {n} job(s)")
            except Exception as e:
                try:
                    store.log_event("warn", f"re-score failed: {type(e).__name__}")
                except Exception:
                    pass
    t = threading.Thread(target=work, name="jobwatch-rescore", daemon=True)
    t.start()
    return t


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
    when they changed and re-scores stored jobs when the domains or the map changed (`wait` joins that re-score, max 120 s).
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
                    disk = load_profile()
                    if disk.domains_auto or force:
                        disk.domains = list(new)
                        save_profile(disk)
                try:
                    store.log_event("info", "detected domains: " + (", ".join(_domains.LABELS.get(d, d) for d in new) or "none"))
                except Exception:
                    pass
            if changed or _map_shape(old_map) != _map_shape(cmap):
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
    error_messages: List[str] = field(default_factory=list)

    def asdict(self):
        return asdict(self)

    def summary(self) -> str:
        label = "Market sweep" if self.kind == "market" else "Watchlist check"
        s = (f"{label}: {self.companies} companies, {self.fetched} jobs seen, {self.new} new "
             f"({self.strong} strong, {self.stretch} stretch)")
        if self.baselined:
            s += f", {self.baselined} first-time scan(s) stored silently"
        if self.queued_apply:
            s += f", {self.queued_apply} sent to apply"
        if self.errors:
            s += f", {self.errors} source error(s)"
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
class ApplyWorker:
    """One apply at a time (there is one browser and one human). Jobs are queued; status is visible to the UI."""

    def __init__(self):
        self._q: "queue.Queue" = queue.Queue()
        self._lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None
        self._queued_ids: set = set()
        self._auto_pending = 0
        self.current: Optional[dict] = None
        self.detail = ""
        self._idle = threading.Event()
        self._idle.set()
        # Pacing between consecutive automatic applications: replaceable so tests never really wait.
        self.sleep: Callable[[float], None] = time.sleep
        self.rng = random.Random()
        self._streak = False          # a run finished and the queue has not been idle since
        self._last_end = 0.0

    def submit(self, store, job_id: int, *, auto_submit: bool = False, extra_rules=None, origin: str = "ui") -> bool:
        with self._lock:
            if job_id in self._queued_ids or (self.current and self.current.get("job_id") == job_id):
                return False
            self._queued_ids.add(job_id)
            if origin == "auto":
                self._auto_pending += 1
            self._idle.clear()
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._loop, name="jobwatch-apply", daemon=True)
                self._thread.start()
        try:
            store.set_application(job_id, "QUEUED", "waiting to start")
        except Exception:
            pass
        self._q.put((store, job_id, auto_submit, list(extra_rules or []), origin))
        return True

    def auto_pending(self) -> int:
        with self._lock:
            return self._auto_pending

    def pending(self) -> int:
        """Jobs queued or being applied right now."""
        with self._lock:
            return len(self._queued_ids)

    def status(self) -> dict:
        with self._lock:
            cur = dict(self.current) if self.current else None
            return {"current": cur, "detail": self.detail, "queued": len(self._queued_ids) - (1 if cur else 0)}

    def wait_idle(self, timeout: float = 60.0) -> bool:
        return self._idle.wait(timeout)

    def _loop(self) -> None:
        while True:
            try:
                item = self._q.get(timeout=5)
            except queue.Empty:
                with self._lock:
                    if not self._queued_ids:
                        self._thread = None
                        return
                continue
            store, job_id, auto_submit, rules, origin = item
            try:
                if origin == "auto":
                    self._pace(store)
                self._do(store, job_id, auto_submit, rules)
            except Exception as e:  # never die
                try:
                    store.set_application(job_id, "ERROR", f"{type(e).__name__}: {str(e)[:120]}")
                    store.log_event("error", f"apply failed: {type(e).__name__}")
                except Exception:
                    pass
            finally:
                with self._lock:
                    self._queued_ids.discard(job_id)
                    if origin == "auto":
                        self._auto_pending = max(0, self._auto_pending - 1)
                    self.current, self.detail = None, ""
                    self._last_end, self._streak = time.time(), True
                    if not self._queued_ids:
                        self._streak = False
                        self._idle.set()

    def _pace(self, store) -> None:
        """Random gap in [apply_gap_min, apply_gap_max] seconds between back-to-back automatic applications."""
        with self._lock:
            streak, last = self._streak, self._last_end
        if not streak:
            return
        try:
            p = _pacing(store)
            lo, hi = p["apply_gap_min"], p["apply_gap_max"]
            wait = (self.rng.uniform(lo, hi) if hi > 0 else 0.0) - (time.time() - last)
            if wait > 0:
                with self._lock:
                    self.detail = f"pausing {int(round(wait))} s between applications"
                self.sleep(wait)
        except Exception:
            pass

    def _do(self, store, job_id: int, auto_submit: bool, extra_rules) -> None:
        job = store.get_job(job_id)
        if not job:
            return
        label = f"{job.get('company', '')}: {job.get('title', '')}"
        with self._lock:
            self.current, self.detail = {"job_id": job_id, "label": label, "since": time.time()}, "reading the form"

        def on_event(level, msg):
            with self._lock:
                self.detail = str(msg)[:160]
            try:
                store.log_event(level, str(msg)[:300])
            except Exception:
                pass

        api = apply_api()
        verdict, why = _preflight(api, job)
        if verdict:
            store.set_verdict(job_id, verdict, why)
        if verdict == "alert":       # a site we cannot fill: never open a browser, send the user the link
            store.set_application(job_id, "SKIPPED", why)
            if job.get("tier") == "strong":
                _apply_now_alert(dict(job, apply_reason=why))
            return
        answers = api.load_answers() or {}
        if extra_rules:
            answers = dict(answers)
            answers["rules"] = list(extra_rules) + list(answers.get("rules") or [])
        try:
            plan = api.build_plan(job, answers)
        except Exception as e:
            store.set_application(job_id, "ERROR", f"could not read the form: {type(e).__name__}")
            on_event("error", f"could not read the form for {label}: {type(e).__name__}")
            return
        verdict, why = _preflight(api, job, plan)
        if verdict:
            store.set_verdict(job_id, verdict, why)
        missing = list(getattr(plan, "missing", None) or [])
        if missing:
            cats = ", ".join(sorted(_plan_categories(plan, missing)))
            labels = "; ".join(str(getattr(q, "label", q))[:50] for q in missing)
            store.set_application(job_id, "NEEDS_HUMAN", f"missing: {labels} [{cats}]")
            _notify.notify(f"Needs you: {job.get('company', '')}", f"{job.get('title', '')}: {len(missing)} question(s) "
                           f"need your answer before I can apply ({cats}).", True, "A job needs your answer.",
                           link="/needs-you", job_id=job_id, kind="needs")
            return
        with self._lock:
            self.detail = "filling the form in your browser"
        status, note = api.run_apply(job, answers, auto_submit=auto_submit, on_event=on_event, headless=False)
        store.set_application(job_id, status, note or "")
        if status == "FILLED":
            _notify.notify(f"Ready to submit: {job.get('company', '')}", f"{job.get('title', '')}: the form is filled. "
                           "Check it in your browser and click Submit.", True, "Form is ready. Check and submit.",
                           link=f"/job/{job_id}", job_id=job_id, kind="apply")
        elif status == "SUBMITTED":
            _notify.notify(f"Applied: {job.get('company', '')}", str(job.get("title", "")), False,
                           link=f"/job/{job_id}", job_id=job_id, kind="apply")
        elif status == "UNCONFIRMED":
            _notify.notify(f"Check this application: {job.get('company', '')}", f"{job.get('title', '')}: the form was "
                           "submitted but no confirmation was shown. Check the confirmation email or the employer's page.",
                           False, link=f"/job/{job_id}", job_id=job_id, kind="apply")
        elif status in ("NEEDS_HUMAN", "NO_BROWSER", "ERROR"):
            _notify.notify(f"Needs you: {job.get('company', '')}", f"{job.get('title', '')}: {note or status}", True,
                           "A job needs you.", link="/needs-you" if status == "NEEDS_HUMAN" else f"/job/{job_id}",
                           job_id=job_id, kind="needs")


APPLY = ApplyWorker()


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
        self.src_info = None
        self.score: Optional[Callable] = None
        self.fetched_ok = 0
        self.api = None
        self.pacer: Optional[_Pacer] = None
        self.auto_rows: List[dict] = []     # new strong jobs cleared for auto-apply; queued in apply_rank order at the end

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
def apply_rank(row: dict, now: Optional[float] = None) -> float:
    """Higher is better. Strong always outranks stretch (then other); inside a tier 0.6 * score/100 + 0.4 * recency, where
    recency is 1.0 for a job posted today, decaying linearly to 0 at 30 days (0.3 when the posting date is unknown)."""
    from .matching import parse_posted
    tier = {"strong": 3, "stretch": 2, "other": 1}.get(str(row.get("tier") or ""), 0)
    try:
        score = min(100.0, max(0.0, float(row.get("score") or 0)))
    except (TypeError, ValueError):
        score = 0.0
    try:
        posted = parse_posted(str(row.get("posted") or ""))
    except Exception:
        posted = None
    if posted is None:
        recency = 0.3
    else:
        age = (datetime.fromtimestamp(time.time() if now is None else now) - posted.replace(tzinfo=None)).total_seconds()
        recency = min(1.0, max(0.0, 1.0 - age / (30 * 86400.0)))
    return tier * 10.0 + 0.6 * score / 100.0 + 0.4 * recency


def _norm_words(s) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", str(s or "").lower()))


def _identity(row: dict) -> tuple:
    """The same opening on two boards: company + normalised title + location."""
    return (_norm_words(row.get("company")), _norm_words(row.get("title")), _norm_words(row.get("location")))


class _Pacer:
    """Skip rules shared by every auto-queueing decision: alert verdicts, the per-company cooldown and cross-board duplicates."""

    def __init__(self, store):
        self.days = _pacing(store)["company_cooldown_days"]
        self.cooling: set = set()
        if self.days > 0:
            since = datetime.fromtimestamp(time.time() - self.days * 86400).isoformat(timespec="seconds")
            self.cooling = set(store.recent_application_companies(since))
        self.seen = {_identity(r) for r in store.applied_job_identities()}

    def why_not(self, row: dict) -> str:
        if row.get("apply_verdict") == "alert":
            return "alert"
        company = str(row.get("company") or "").lower()
        if self.days > 0 and company and company in self.cooling:
            return "cooldown"
        if _identity(row) in self.seen:
            return "duplicate"
        return ""

    def take(self, row: dict) -> None:
        if self.days > 0 and row.get("company"):
            self.cooling.add(str(row["company"]).lower())
        self.seen.add(_identity(row))


def _cap_left(store, profile: Profile, planned: int = 0) -> int:
    try:
        done = int(store.applications_today())
    except Exception:
        done = 0
    return max(0, int(profile.max_apply_per_day)) - done - APPLY.auto_pending() - planned


def _may_auto_apply(ctx: _Ctx, row: dict) -> bool:
    """New strong job on an applyable board, in Review/Auto mode, not alert-only, not cooling down, not a duplicate, and
    under the daily cap (counting what this cycle already cleared). Reserves the company/identity when it says yes."""
    p = ctx.profile
    if not p.auto_apply or row.get("tier") != "strong" or not ctx.applyable(row.get("source", "")):
        return False
    try:
        if ctx.pacer is None:
            ctx.pacer = _Pacer(ctx.store)
        if ctx.pacer.why_not(row) or _cap_left(ctx.store, p, len(ctx.auto_rows)) <= 0:
            return False
        ctx.pacer.take(row)
    except Exception as e:
        ctx.emit("warn", f"auto-apply check failed: {type(e).__name__}")
        return False
    return True


def _queue_auto(ctx: _Ctx) -> None:
    """Send the cleared new strong jobs to the apply worker, best apply_rank first, within the daily cap."""
    rows, ctx.auto_rows = sorted(ctx.auto_rows, key=apply_rank, reverse=True), []
    for row in rows:
        if _cap_left(ctx.store, ctx.profile) <= 0:
            break
        if APPLY.submit(ctx.store, row["id"], auto_submit=bool(ctx.profile.auto_submit), origin="auto"):
            ctx.res.queued_apply += 1


def _alert_for(ctx: _Ctx, row: dict, auto: bool) -> None:
    strong = row.get("tier") == "strong"
    os_level = ctx.os_alerts < ALERT_OS_LIMIT
    if os_level:
        ctx.os_alerts += 1
    else:
        ctx.suppressed += 1
    if strong and row.get("apply_verdict") == "alert":
        _apply_now_alert(row, os_level=os_level)
        return
    where = f" ({row['location']})" if row.get("location") else ""
    if strong:
        tail = " Starting the application." if auto else (
            "" if ctx.applyable(row.get("source", "")) else " Open the posting and apply now.")
        title, loud = f"NEW STRONG MATCH: {row.get('company', '')}", True
    else:
        tail, title, loud = " Worth a look.", f"New stretch role: {row.get('company', '')}", False
    msg = f"{row.get('title', '')}{where}.{tail}"
    _notify.notify(title, msg, loud, "New strong job match. Apply now." if strong else "", link=f"/job/{row['id']}",
                   job_id=row["id"], os_level=os_level)


def _score_new(ctx: _Ctx, new_jobs: list, fetch_desc: bool, should_stop: Optional[Callable] = None) -> list:
    """[(job, fit)] for unseen jobs; descriptions are fetched (within budget) only when the fit needs one."""
    if ctx.score is None:
        ctx.score = _scorer(ctx.profile, company_domain_map(ctx.store))
    score, fits = ctx.score, []
    for j in new_jobs:
        try:
            f = score(j)
            if f.needs_description and fetch_desc and ctx.desc_budget > 0 and j.description is None \
                    and not (should_stop and should_stop()):
                ctx.desc_budget -= 1
                try:
                    j.description = sources().get_description(j)
                    f = score(j)
                except Exception as e:
                    ctx.emit("warn", f"description fetch failed for {j.company}: {type(e).__name__}")
        except Exception as e:
            ctx.emit("error", f"scoring failed for {j.company}: {type(e).__name__}")
            continue
        fits.append((j, f))
    return fits


def _store_fits(ctx: _Ctx, fits: list) -> list:
    """Upsert (job, fit) pairs, store the apply preflight verdict of strong/stretch ones; returns the new row ids."""
    if not fits:
        return []
    ids = ctx.store.upsert_jobs([j for j, _ in fits], [f for _, f in fits])
    api = ctx.apply()
    if ids and api is not None and getattr(api, "preflight", None) is not None:
        verdicts = {}
        for j, f in fits:
            if f.tier in ("strong", "stretch"):
                v, why = _preflight(api, j)
                if v:
                    verdicts[j.key] = (v, why)
        try:
            ctx.store.set_verdicts_by_key(verdicts)
        except Exception as e:
            ctx.emit("warn", f"could not store apply verdicts: {type(e).__name__}")
    return ids


def _ingest(ctx: _Ctx, source: str, token: str, jobs: list, should_stop: Optional[Callable] = None) -> None:
    """Score and store the unseen jobs of one board/feed; alert for new strong/stretch ones (not on the first scan)."""
    store, res = ctx.store, ctx.res
    bkey = f"{source}:{token}"
    known = store.known_keys(source, token)
    first_scan = bkey not in ctx.baselines and (not known or bkey in ctx.lead_boards)
    seen, new_jobs = set(), []
    for j in jobs:
        k = j.key
        if k in known or k in seen:
            continue
        seen.add(k)
        new_jobs.append(j)
    res.fetched += len(jobs)
    ids = _store_fits(ctx, _score_new(ctx, new_jobs, not first_scan, should_stop))
    ctx.new_baselines.add(bkey)
    if first_scan:
        res.baselined += 1
        if new_jobs:
            ctx.emit("info", f"first scan of {new_jobs[0].company}: stored {len(ids)} job(s), no alerts")
        return
    rows = []
    for jid in ids:
        row = store.get_job(jid)
        if row:
            res.new += 1
            if row.get("tier") in ("strong", "stretch"):
                rows.append(row)
    for row in sorted(rows, key=apply_rank, reverse=True):
        auto = _may_auto_apply(ctx, row)
        if row["tier"] == "strong":
            res.strong += 1
        else:
            res.stretch += 1
        _alert_for(ctx, row, auto)
        if auto:
            ctx.auto_rows.append(row)


def _fetch_many(companies: list, workers: int, should_stop, on_progress, ctx: _Ctx, ingest_extra=None) -> None:
    res = ctx.res
    src = sources()
    res.companies = len(companies)
    if not companies:
        return

    def one(c):
        try:
            return c, src.fetch_company(c), None
        except Exception as e:
            return c, None, e

    done = 0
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
                    res.errors += 1
                    msg = f"{c.name} ({c.ats}): {type(err).__name__}: {str(err)[:100]}"
                    if len(res.error_messages) < 20:
                        res.error_messages.append(msg)
                    ctx.emit("warn", f"source error {msg}")
                    continue
                ctx.fetched_ok += 1
                try:
                    _ingest(ctx, c.ats, c.token, list(jobs or []), should_stop)
                except Exception as e:
                    res.errors += 1
                    ctx.emit("error", f"could not store jobs for {c.name}: {type(e).__name__}: {str(e)[:100]}")
        finally:
            for f in futs:
                f.cancel()


def _finish(ctx: _Ctx, res: CycleResult) -> CycleResult:
    res.finished = time.time()
    res.error_messages = [_redact(m, ctx.secrets) for m in res.error_messages]
    _save_baselines(ctx.store, ctx.new_baselines)
    if ctx.suppressed:
        _notify.notify("More new jobs", f"{ctx.suppressed} more new matches. Open jobwatch to see them.", False,
                       link="/jobs", kind="summary")
    try:
        d = dict(res.asdict(), summary=res.summary())
        ctx.store.set_setting("last_" + res.kind, d)
        ctx.store.set_setting("last_cycle", d)   # Store.stats() reads this
    except Exception:
        pass
    ctx.emit("info", res.summary())
    return res


def run_watch_cycle(store, profile: Profile, *, on_event: Optional[Callable] = None,
                    should_stop: Optional[Callable] = None, on_progress: Optional[Callable] = None) -> CycleResult:
    res = CycleResult(kind="watch", started=time.time())
    ctx = _Ctx(store, profile, _emitter(store, on_event), res)
    try:
        companies = [c for c in store.list_companies(enabled_only=True, tier="watch")]
        _fetch_many(companies, 4, should_stop, on_progress, ctx)
        if not (should_stop and should_stop()):
            _queue_auto(ctx)
        if res.baselined and not (should_stop and should_stop()):
            refresh_domains(store, profile)     # new companies were stored: their domains may change the picture
    except Exception as e:
        res.errors += 1
        ctx.emit("error", f"watch cycle problem: {type(e).__name__}: {str(e)[:120]}\n{traceback.format_exc(limit=2)[-300:]}")
    return _finish(ctx, res)


def run_market_sweep(store, profile: Profile, *, on_event: Optional[Callable] = None,
                     should_stop: Optional[Callable] = None, on_progress: Optional[Callable] = None) -> CycleResult:
    res = CycleResult(kind="market", started=time.time())
    feed_settings = _adzuna_settings(store)
    secrets = tuple(v for v in (feed_settings or {}).values() if v)
    ctx = _Ctx(store, profile, _emitter(store, on_event, secrets), res, secrets)
    _sweep_begin()

    def progress(done, total):
        _sweep_progress(done, total)
        if on_progress:
            on_progress(done, total)

    try:
        src = sources()
        companies = [c for c in src.market_companies() if getattr(c, "enabled", True)]
        _sweep_progress(0, len(companies))
        _fetch_many(companies, MAX_WORKERS, should_stop, progress, ctx)
        if not (should_stop and should_stop()):
            try:
                fetch = src.fetch_market_feeds
                feed_jobs = list((fetch(profile, settings=feed_settings) if _accepts(fetch, "settings")
                                  else fetch(profile)) or [])
                if feed_jobs:
                    ctx.fetched_ok += 1
            except Exception as e:
                feed_jobs = []
                res.errors += 1
                ctx.emit("warn", f"market feeds failed: {type(e).__name__}: {str(e)[:100]}")
            groups: dict = {}
            for j in feed_jobs:
                groups.setdefault((j.source, j.token), []).append(j)
            for (s, t), js in groups.items():
                try:
                    _ingest(ctx, s, t, js, should_stop)
                except Exception as e:
                    res.errors += 1
                    ctx.emit("error", f"could not store feed {s}: {type(e).__name__}: {str(e)[:100]}")
        if not (should_stop and should_stop()):
            _queue_auto(ctx)
            _after_sweep(ctx, res)
    except Exception as e:
        res.errors += 1
        ctx.emit("error", f"market sweep problem: {type(e).__name__}: {_redact(str(e), secrets)[:120]}")
    finally:
        _sweep_end()
    return _finish(ctx, res)


def _after_sweep(ctx: _Ctx, res: CycleResult) -> None:
    """Un-stopped sweep: mark the first sweep done (when anything was fetched), refresh domains, and in Auto mode start the
    initial applications once."""
    store, profile = ctx.store, ctx.profile
    if ctx.fetched_ok:
        store.set_setting("first_sweep_done", True)
    want_start = (auto_mode(profile) == "auto" and bool(store.get_setting("first_sweep_done", False))
                  and not store.get_setting("initial_apply_started", False) and _checklist_ok())
    refresh_domains(store, profile, wait=want_start)
    if want_start:
        r = start_initial_apply(store, profile)
        res.queued_apply += int(r.get("queued", 0))
        ctx.emit("info", "auto mode: " + str(r.get("reason", "")))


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
    try:
        done = int(store.applications_today())
    except Exception:
        done = 0
    return max(0, int(profile.max_apply_per_day) - done - APPLY.pending())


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
        applyable_strong = len(store.apply_candidates(_applyable_sources()))
    except Exception:
        applyable_strong = 0
    counts = {"strong": count(tiers=["strong"]), "stretch": count(tiers=["stretch"]), "applyable_strong": applyable_strong,
              "total": count()}
    mode = auto_mode(profile)
    items = setup_checklist()
    ready = _checklist_ok(items) and mode != "off"
    started = bool(setting("initial_apply_started", False))
    queued = APPLY.pending()
    try:
        done_today = int(store.applications_today())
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
                      "remaining": max(0, cap - done_today - queued), "stats": apply_stats(store)}}


_initial_lock = threading.Lock()


def start_initial_apply(store, profile: Profile, *, limit: Optional[int] = None) -> dict:
    """Queue the best strong, applyable, not-yet-applied, not-dismissed jobs (apply_rank order) up to the remaining daily cap
    and `limit`, skipping alert-only sites, companies inside their cooldown and the same opening on another board. Review
    mode fills and waits for the human; Auto mode may submit. -> {"queued": int, "reason": str}."""
    mode = auto_mode(profile)
    if mode == "off":
        return {"queued": 0, "reason": "Applying is off. Choose Review or Auto in your profile first."}
    items = setup_checklist()
    missing = [i["label"] for i in items if not i["ok"]]
    if missing:
        return {"queued": 0, "reason": "Finish your checklist first: " + ", ".join(missing) + "."}
    with _initial_lock:
        try:
            remaining = _remaining_today(store, profile)
            n = remaining if limit is None else min(remaining, max(0, int(limit)))
            if remaining <= 0:
                return {"queued": 0, "reason": f"Daily limit reached ({int(profile.max_apply_per_day)} per day)."}
            if n <= 0:
                return {"queued": 0, "reason": "Nothing to queue (limit is 0)."}
            queued, pacer, api = 0, _Pacer(store), None
            rows = store.apply_candidates(_applyable_sources())
            for row in rows:
                if not row.get("apply_verdict"):           # stored before verdicts existed, or re-scored up to strong
                    api = api or apply_api()
                    v, why = _preflight(api, row)
                    if v:
                        store.set_verdict(row["id"], v, why)
                        row["apply_verdict"], row["apply_reason"] = v, why
            for row in sorted(rows, key=apply_rank, reverse=True):
                if queued >= n:
                    break
                if pacer.why_not(row):
                    continue
                if APPLY.submit(store, row["id"], auto_submit=(mode == "auto"), origin="auto"):
                    pacer.take(row)
                    queued += 1
            if not queued:
                return {"queued": 0, "reason": "No new strong matches that can be applied to automatically yet."}
            store.set_setting("initial_apply_started", True)
            how = "applying and submitting when every answer is known" if mode == "auto" else \
                "filling each form for you to check and submit"
            return {"queued": queued, "reason": f"Queued {queued} job(s): {how}."}
        except Exception as e:
            try:
                store.log_event("error", f"initial apply failed: {type(e).__name__}")
            except Exception:
                pass
            return {"queued": 0, "reason": f"Could not start applying: {type(e).__name__}."}


# ------------------------------------------------------------------------------------------- apply statistics
def apply_stats(store) -> dict:
    """What jobwatch did by itself, from the latest application row per job plus the stored apply verdicts:
    {auto_submitted, filled_waiting, needs_you, alert_only, unconfirmed, total}. Never raises."""
    try:
        c = store.latest_status_counts()
    except Exception:
        c = {}
    try:
        alert_only = int(store.count_alert_only())
    except Exception:
        alert_only = 0
    d = {"auto_submitted": int(c.get("SUBMITTED", 0)), "filled_waiting": int(c.get("FILLED", 0)),
         "needs_you": int(c.get("NEEDS_HUMAN", 0)), "alert_only": alert_only, "unconfirmed": int(c.get("UNCONFIRMED", 0))}
    d["total"] = sum(d.values())
    return d


# ----------------------------------------------------------------------------------------------------- pacing
_PACING_LIMITS = {"company_cooldown_days": (0, 60), "apply_gap_min": (0, 600), "apply_gap_max": (0, 600),
                  "max_apply_per_day": (0, 100)}


def _pacing(store) -> dict:
    """Cooldown and gap settings with defaults (bad stored values fall back to the default)."""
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
    """{"company_cooldown_days", "apply_gap_min", "apply_gap_max", "max_apply_per_day"}."""
    d = _pacing(store)
    if profile is None:
        profile = load_profile() if profile_exists() else Profile()
    d["max_apply_per_day"] = int(profile.max_apply_per_day)
    return d


def save_pacing(store, profile: Profile, *, company_cooldown_days=None, apply_gap_min=None, apply_gap_max=None,
                max_apply_per_day=None) -> dict:
    """Validate (0..60 days, 0..600 s, min <= max, 0..100 per day) and persist; None keeps a value. Raises ValueError with a
    plain sentence (nothing is saved) when a value is invalid. Returns the new get_pacing() dict."""
    cur = get_pacing(store, profile)
    given = {"company_cooldown_days": company_cooldown_days, "apply_gap_min": apply_gap_min, "apply_gap_max": apply_gap_max,
             "max_apply_per_day": max_apply_per_day}
    labels = {"company_cooldown_days": "Company cooldown (days)", "apply_gap_min": "Shortest gap (seconds)",
              "apply_gap_max": "Longest gap (seconds)", "max_apply_per_day": "Applications per day"}
    new = dict(cur)
    for k, v in given.items():
        if v is None or (isinstance(v, str) and not v.strip()):
            continue
        lo, hi = _PACING_LIMITS[k]
        try:
            f = float(str(v).strip())
            if f != int(f):
                raise ValueError
            n = int(f)
        except (TypeError, ValueError, OverflowError):
            raise ValueError(f"{labels[k]} must be a whole number.") from None
        if not lo <= n <= hi:
            raise ValueError(f"{labels[k]} must be between {lo} and {hi}.")
        new[k] = n
    if new["apply_gap_min"] > new["apply_gap_max"]:
        raise ValueError("The shortest gap cannot be longer than the longest gap.")
    for k in PACING_DEFAULTS:
        store.set_setting(k, new[k])
    store.set_setting("max_apply_per_day", new["max_apply_per_day"])
    if int(profile.max_apply_per_day) != new["max_apply_per_day"]:
        profile.max_apply_per_day = new["max_apply_per_day"]
        if profile_exists():
            disk = load_profile()
            disk.max_apply_per_day = new["max_apply_per_day"]
            save_profile(disk)
    try:
        store.log_event("info", "pacing saved: cooldown {company_cooldown_days} day(s), gap {apply_gap_min}-{apply_gap_max} s, "
                                "{max_apply_per_day} per day".format(**new))
    except Exception:
        pass
    return get_pacing(store, profile)


# ----------------------------------------------------------------------------------------------------- Adzuna
_KEY_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")


def _adzuna_settings(store) -> Optional[dict]:
    """{"adzuna_app_id", "adzuna_app_key"} when both are stored, else None."""
    try:
        d = {k: str(store.get_setting(k, "") or "") for k in ADZUNA_KEYS}
    except Exception:
        return None
    return d if all(d.values()) else None


def adzuna_status(store) -> dict:
    """{"configured": bool, "app_id_masked": "ab****"}. Never returns the key."""
    d = _adzuna_settings(store)
    if not d:
        return {"configured": False, "app_id_masked": ""}
    return {"configured": True, "app_id_masked": d["adzuna_app_id"][:2] + "****"}


def save_adzuna(store, app_id: str, app_key: str) -> dict:
    """Store the optional Adzuna credentials locally. Both empty clears them; an empty key with an app id keeps the stored key
    (the key field is never echoed back to the page). Raises ValueError (without the values) for malformed input."""
    app_id, app_key = str(app_id or "").strip(), str(app_key or "").strip()
    if not app_id and not app_key:
        for k in ADZUNA_KEYS:
            store.set_setting(k, "")
        store.log_event("info", "Adzuna credentials cleared")
        return adzuna_status(store)
    for v, label in ((app_id, "app id"), (app_key, "app key")):
        if v and not _KEY_RE.match(v):
            raise ValueError(f"The Adzuna {label} may only contain letters, digits, '-' and '_'.")
    if app_id:
        store.set_setting("adzuna_app_id", app_id)
    if app_key:
        store.set_setting("adzuna_app_key", app_key)
    st = adzuna_status(store)
    store.log_event("info", "Adzuna credentials saved" if st["configured"] else "Adzuna credentials incomplete")
    return st


# ------------------------------------------------------------------------------------------ leads + import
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
    lead_boards = set()
    for (source, token), js in groups.items():
        known = store.known_keys(source, token)
        bkey = f"{source}:{token}"
        if not known and bkey not in ctx.baselines:
            lead_boards.add(bkey)    # the board's other jobs stay unseen: its first real scan is still a quiet baseline
        _store_fits(ctx, _score_new(ctx, [j for j in js if j.key not in known], True))
    _mark_lead_boards(store, lead_boards)
    rows = []
    for k in order:
        jid = store.job_id_for_key(k)
        row = store.get_job(jid) if jid is not None else None
        if row and not row.get("apply_verdict") and row.get("tier") in ("strong", "stretch") and ctx.apply() is not None:
            v, why = _preflight(ctx.apply(), row)
            if v:
                store.set_verdict(row["id"], v, why)
                row["apply_verdict"], row["apply_reason"] = v, why
        if row:
            rows.append(row)
    return rows


def add_leads(store, profile: Profile, blob: str) -> List[dict]:
    """Pasted leads (links or "Title at Company" lines) -> postings on the employer's own boards, stored and scored.
    One dict per lead: {"lead", "status": found|not_found|off_limits|error, "site", "message", "jobs": [...]}. Off-limits sites
    are never fetched. Never raises; one bad lead does not stop the rest."""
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
            rows = _store_lead_jobs(ctx, jobs) if jobs else []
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
    """Bulk watchlist import: one dict per name {"name", "status": added|exists|not_found, "boards": ["greenhouse:acme"],
    "message"}. Uses sources.resolve_company; new boards are added as Company(tier="watch"). Never raises."""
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
            r["message"] = f"Added {added} board(s) to your watchlist." if added else "Already on your watchlist."
        except Exception as e:
            r.update(status="not_found", boards=[], message=_lead_error(e))
        out.append(r)
    try:
        store.log_event("info", f"company import: {sum(1 for r in out if r['status'] == 'added')} of {len(out)} added")
    except Exception:
        pass
    return out
