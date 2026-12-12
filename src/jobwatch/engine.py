"""Orchestration: watch cycles, market sweeps, alerts and the (single) apply worker.

Other packages (sources, matching, apply) are imported lazily through the three accessor functions below so this module
loads even when they are missing and so tests can swap them for fakes.
"""
from __future__ import annotations

import json
import os
import queue
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass, field, fields
from typing import Callable, List, Optional

from . import notify as _notify
from . import paths
from .models import FAMILIES, Profile

MAX_WORKERS = 6
DESC_BUDGET = 40          # description fetches per cycle (polite)
ALERT_OS_LIMIT = 3        # at most this many OS popups per cycle, then one summary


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
                v = [str(x) for x in v] if isinstance(v, list) else cur
            elif isinstance(cur, str):
                v = str(v)
            setattr(p, k, v)
        except (TypeError, ValueError):
            continue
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


def rescore_async(store, profile: Profile) -> None:
    """Re-score every stored job after the profile changed (Store.upsert_jobs only ever upgrades tiers)."""
    def work():
        try:
            score = matching().score
            n = store.rescore_all(lambda job: score(job, profile))
            store.log_event("info", f"profile changed: re-scored {n} job(s)")
        except Exception as e:
            try:
                store.log_event("warn", f"re-score failed: {type(e).__name__}")
            except Exception:
                pass
    threading.Thread(target=work, name="jobwatch-rescore", daemon=True).start()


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


def _emitter(store, on_event: Optional[Callable]) -> Callable:
    def emit(level: str, msg: str) -> None:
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
                    if not self._queued_ids:
                        self._idle.set()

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
        missing = list(getattr(plan, "missing", None) or [])
        if missing:
            store.set_application(job_id, "NEEDS_HUMAN", f"{len(missing)} question(s) need your answer")
            _notify.notify(f"Needs you: {job.get('company', '')}", f"{job.get('title', '')}: {len(missing)} question(s) "
                           "need your answer before I can apply.", True, "A job needs your answer.", link="/needs-you",
                           job_id=job_id, kind="needs")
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
        elif status in ("NEEDS_HUMAN", "NO_BROWSER", "ERROR"):
            _notify.notify(f"Needs you: {job.get('company', '')}", f"{job.get('title', '')}: {note or status}", True,
                           "A job needs you.", link="/needs-you" if status == "NEEDS_HUMAN" else f"/job/{job_id}",
                           job_id=job_id, kind="needs")


APPLY = ApplyWorker()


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
    def __init__(self, store, profile, emit, res):
        self.store, self.profile, self.emit, self.res = store, profile, emit, res
        self.baselines = _load_baselines(store)
        self.new_baselines: set = set()
        self.desc_budget = DESC_BUDGET
        self.os_alerts = 0
        self.suppressed = 0
        self.src_info = None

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


def _may_auto_apply(ctx: _Ctx, row: dict) -> bool:
    p = ctx.profile
    if not p.auto_apply or row.get("tier") != "strong" or not ctx.applyable(row.get("source", "")):
        return False
    try:
        done = ctx.store.applications_today()
    except Exception:
        done = 0
    return done + APPLY.auto_pending() < max(0, int(p.max_apply_per_day))


def _alert_for(ctx: _Ctx, row: dict, auto: bool) -> None:
    strong = row.get("tier") == "strong"
    where = f" ({row['location']})" if row.get("location") else ""
    if strong:
        tail = " Starting the application." if auto else (
            "" if ctx.applyable(row.get("source", "")) else " Open the posting and apply now.")
        title, loud = f"NEW STRONG MATCH: {row.get('company', '')}", True
    else:
        tail, title, loud = " Worth a look.", f"New stretch role: {row.get('company', '')}", False
    msg = f"{row.get('title', '')}{where}.{tail}"
    os_level = ctx.os_alerts < ALERT_OS_LIMIT
    if os_level:
        ctx.os_alerts += 1
    else:
        ctx.suppressed += 1
    _notify.notify(title, msg, loud, "New strong job match. Apply now." if strong else "", link=f"/job/{row['id']}",
                   job_id=row["id"], os_level=os_level)


def _ingest(ctx: _Ctx, source: str, token: str, jobs: list, should_stop: Optional[Callable] = None) -> None:
    """Score and store the unseen jobs of one board/feed; alert for new strong/stretch ones (not on the first scan)."""
    store, profile, res = ctx.store, ctx.profile, ctx.res
    score = matching().score
    bkey = f"{source}:{token}"
    known = store.known_keys(source, token)
    first_scan = bkey not in ctx.baselines and not known
    seen, new_jobs = set(), []
    for j in jobs:
        k = j.key
        if k in known or k in seen:
            continue
        seen.add(k)
        new_jobs.append(j)
    res.fetched += len(jobs)
    fits = []
    for j in new_jobs:
        try:
            f = score(j, profile)
            if f.needs_description and not first_scan and ctx.desc_budget > 0 and j.description is None \
                    and not (should_stop and should_stop()):
                ctx.desc_budget -= 1
                try:
                    j.description = sources().get_description(j)
                    f = score(j, profile)
                except Exception as e:
                    ctx.emit("warn", f"description fetch failed for {j.company}: {type(e).__name__}")
        except Exception as e:
            ctx.emit("error", f"scoring failed for {j.company}: {type(e).__name__}")
            continue
        fits.append((j, f))
    if fits:
        ids = store.upsert_jobs([j for j, _ in fits], [f for _, f in fits])
    else:
        ids = []
    ctx.new_baselines.add(bkey)
    if first_scan:
        res.baselined += 1
        if new_jobs:
            ctx.emit("info", f"first scan of {new_jobs[0].company}: stored {len(ids)} job(s), no alerts")
        return
    for jid in ids:
        row = store.get_job(jid)
        if not row:
            continue
        res.new += 1
        tier = row.get("tier")
        if tier not in ("strong", "stretch"):
            continue
        auto = _may_auto_apply(ctx, row)
        if tier == "strong":
            res.strong += 1
        else:
            res.stretch += 1
        _alert_for(ctx, row, auto)
        if auto and APPLY.submit(store, jid, auto_submit=bool(profile.auto_submit), origin="auto"):
            res.queued_apply += 1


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
    except Exception as e:
        res.errors += 1
        ctx.emit("error", f"watch cycle problem: {type(e).__name__}: {str(e)[:120]}\n{traceback.format_exc(limit=2)[-300:]}")
    return _finish(ctx, res)


def run_market_sweep(store, profile: Profile, *, on_event: Optional[Callable] = None,
                     should_stop: Optional[Callable] = None, on_progress: Optional[Callable] = None) -> CycleResult:
    res = CycleResult(kind="market", started=time.time())
    ctx = _Ctx(store, profile, _emitter(store, on_event), res)
    try:
        src = sources()
        companies = [c for c in src.market_companies() if getattr(c, "enabled", True)]
        _fetch_many(companies, MAX_WORKERS, should_stop, on_progress, ctx)
        if not (should_stop and should_stop()):
            try:
                feed_jobs = list(src.fetch_market_feeds(profile) or [])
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
    except Exception as e:
        res.errors += 1
        ctx.emit("error", f"market sweep problem: {type(e).__name__}: {str(e)[:120]}")
    return _finish(ctx, res)
