"""The App: shared state (store, scheduler, token), the render context builder, journey/status/stats helpers, the JSON/SSE API
endpoints, static files and the dev gallery. Every page and form lives in routes/<area>.py (registered by routes.register through
`App.add_routes()`) and renders through views/<area>.py.

Privacy: answers and personal details are never logged; the resume path is only checked for existence.
"""
from __future__ import annotations

import copy
import os
import re
import secrets
import threading
import time
from importlib import import_module
from typing import Iterable, Optional

from .. import engine, notify, perf, sitting
from ..apply import linkedin
from ..db import ReadScope
from ..apply.answers import answers_for_job, note_store
from ..ext import questions as asked_questions
from .assets import Assets
from .events import Hub
from .routing import Req, Resp, Router, clean_path, json_resp
from .ui.context import Ctx
from .views import errors as errors_view


def domain_taxonomy() -> tuple:
    """(keys, {key: label}) from jobwatch.domains; empty when that module is not available."""
    try:
        from .. import domains
        keys = tuple(domains.DOMAINS)
        labels = dict(getattr(domains, "LABELS", None) or {})
    except Exception:
        return (), {}
    return keys, {k: str(labels.get(k) or k.replace("_", " ").title()) for k in keys}


def norm_question(q) -> dict:
    g = (lambda k, d=None: q.get(k, d)) if isinstance(q, dict) else (lambda k, d=None: getattr(q, k, d))
    opts = g("options") or []
    return {"label": str(g("label") or g("name") or "(unnamed question)"), "kind": str(g("kind") or "text"),
            "options": [str(o) for o in opts], "required": bool(g("required", True))}


class App:
    def __init__(self, store, scheduler=None):
        self.store, self.scheduler = store, scheduler
        note_store(store)
        self.token = secrets.token_urlsafe(24)
        self.network = None            # (ok, message) from net.preflight
        self.plan_cache: dict = {}
        self.market_size = None
        self._flash = None
        self._flash_lock = threading.Lock()
        self.started = time.time()
        self.assets = Assets()
        self.slow = perf.SlowPages()
        self.events = Hub(self.live_status, notify.alerts_since, notify.latest_id)
        self.router = Router()
        from . import routes as _area_routes
        _area_routes.register(self)     # every page and form, one module per area
        self._routes()

    # ------------------------------------------------------------------------------------------ helpers
    def flash(self, msg: str, kind: str = "info", undo: Optional[tuple] = None) -> None:
        """One message for the next page view. `undo` = (POST path, ((field, value), ...)): the message then carries an Undo button
        that posts there (a toast with JS, a button in the banner without)."""
        with self._flash_lock:
            self._flash = (msg, kind, undo) if undo else (msg, kind)

    def _ctx(self, path: str = "/", keep_flash: bool = False) -> Ctx:
        with self._flash_lock:
            fl = self._flash
            if not keep_flash:
                self._flash = None
        st = self.status()
        try:
            last = notify.latest_id()
        except Exception:
            last = 0
        c = Ctx(token=self.token, path=path, last_alert_id=last, status=st, asset=self.assets.url)
        counts = st.get("counts") or {}
        c.needs_count = counts.get("waiting", counts.get("needs_you", 0))    # the badge on Applications: Waiting for you
        if fl:
            c.flash, c.flash_kind = fl[0], fl[1]
            c.flash_undo = fl[2] if len(fl) > 2 else None
        return c

    def stats(self) -> dict:
        try:
            return self.store.memo("stats", self.store.stats, copy.deepcopy) or {}
        except Exception:
            return {}

    def counts(self) -> dict:
        s = self.stats()
        by_tier = s.get("by_tier") or {}
        try:
            sets = engine.queue_sets(self.store)
            needs, queued, running = len(sets.needs_you_ids), len(sets.queued_ids), sets.auto_running + sets.assist_running
            needs -= len(set(sets.needs_you_ids) & sitting.ai_pending(self.store))     # the AI model answers those
        except Exception:
            needs = queued = running = 0
        try:
            from .routes import _mvp, _shared
            waiting = _mvp.waiting_count(self.store, sets, _shared.fresh_plans(self))     # the pages' inbox: one memo
        except Exception:
            waiting = needs
        try:
            done = engine.applied_today(self.store)
        except Exception:
            done = 0
        try:
            cap = engine.load_profile().max_apply_per_day
        except Exception:
            cap = 0
        nt = s.get("new_today_by_tier") or {}
        return {"new_today": nt.get("strong", 0) + nt.get("stretch", 0), "strong_total": by_tier.get("strong", 0), "total": s.get("total", 0),
                "needs_you": needs, "waiting": waiting, "queued": queued, "running": running, "applied_today": done, "cap": cap}

    def market_registry_size(self):
        if self.market_size is None:
            try:
                self.market_size = len(engine.sources().market_companies())
            except Exception:
                self.market_size = None
        return self.market_size

    def journey(self, profile) -> dict:
        """engine.journey, or a small local equivalent when the engine does not provide it."""
        fn = getattr(engine, "journey", None)
        if fn is not None:
            try:
                j = fn(self.store, profile)
                if isinstance(j, dict):
                    return j
            except Exception:
                pass
        sc = (self.status().get("scheduler") or {})
        running = sc.get("state") == "checking" and "market" in str(sc.get("what", ""))
        done = bool(self.store.get_setting("first_sweep_done", False))
        answers = self._answers()
        rp = os.path.expanduser(clean_path(answers.get("resume_path")))
        checklist = [{"key": k, "label": lbl, "ok": ok, "fix_url": "/profile#answers"} for k, lbl, ok in (
            ("name", "Your first and last name", bool(answers.get("first_name") and answers.get("last_name"))),
            ("email", "Your email address", "@" in str(answers.get("email") or "")),
            ("phone", "Your phone number", bool(answers.get("phone"))),
            ("resume", "Your resume file", bool(rp) and os.path.isfile(rp)))]
        mode = engine.auto_mode(profile)
        try:
            strong = self.store.count_jobs(tiers=["strong"])
            stretch = self.store.count_jobs(tiers=["stretch"])
        except Exception:
            strong = stretch = 0
        c = self.counts()
        return {"stage": "ready" if done else "sweep", "profile_done": engine.profile_exists(), "sweep_running": running,
                "sweep_done": done, "progress": sc.get("progress") if running else None,
                "counts": {"strong": strong, "stretch": stretch, "applyable_strong": 0, "total": c.get("total", 0)}, "mode": mode,
                "domains": list(getattr(profile, "domains", None) or []), "checklist": checklist,
                "ready_to_apply": mode != "off" and all(x["ok"] for x in checklist),
                "apply": {"started": bool(self.store.get_setting("initial_apply_started", False)), "queued": 0,
                          "done_today": c.get("applied_today", 0), "cap": c.get("cap", 0)}}

    def apply_stats(self):
        """engine.apply_stats(store), or None when the engine does not provide it (the card is then left out)."""
        fn = getattr(engine, "apply_stats", None)
        if fn is None:
            return None
        try:
            r = fn(self.store)
        except Exception:
            return None
        return r if isinstance(r, dict) else None

    def source_info(self) -> dict:
        try:
            return engine.sources().list_sources() or {}
        except Exception:
            return {}

    def applyable(self, source: str) -> bool:
        if source == linkedin.SOURCE:
            return linkedin.enabled(self.store)
        info = self.source_info().get(source)
        if info is None:
            return False
        return bool(info.get("applyable") if isinstance(info, dict) else getattr(info, "applyable", False))

    def status(self) -> dict:
        """The /api/status payload. Never raises: a failing scheduler or apply queue reports as idle (every page's shell uses it)."""
        idle = {"running": False, "state": "idle", "server_time": time.time()}
        try:
            sched = (self.scheduler.status() if self.scheduler else None) or idle
        except Exception:
            sched = dict(idle, state="error")
        sched.setdefault("server_time", time.time())
        try:
            ap = engine.APPLY.status()
            ap["hold"] = str(ap.get("lanes", {}).get("unattended", {}).get("hold") or "")
            ap["breakers"] = list(ap.get("lanes", {}).get("unattended", {}).get("breakers") or [])
        except Exception:
            ap = {}
        try:
            from .. import sessionlane
            sessions = sessionlane.status_rows(self.store)
        except Exception:
            sessions = []
        return {"server_time": time.time(), "scheduler": sched, "applying": ap, "counts": self.counts(),
                "practice": engine.practice_status(self.store), "learned": engine.learned_status(self.store),
                "network": {"ok": self.network[0], "message": self.network[1]} if self.network else None,
                "sessions": sessions}

    def live_status(self) -> dict:
        """status() for the live-events poll: its reads are shared like a page's and never wait for a save (ReadScope)."""
        with ReadScope(reader=True):
            return self.status()

    def os_alerts_on(self) -> bool:
        try:
            return bool(self.store.get_setting("os_alerts", True))
        except Exception:
            return True

    # ------------------------------------------------------------------------------------------- routing
    def _routes(self) -> None:
        """The endpoints that are not a page area: JSON/SSE API, static files, favicon and the dev gallery."""
        r = self.router
        for path, fn in (("/api/status", lambda req: json_resp(self.status())), ("/api/alerts", self.api_alerts),
                         ("/api/journey", self.api_journey), ("/api/events", self.api_events), ("/_design", self.design),
                         ("/favicon.ico", lambda req: Resp(204))):
            r.get(path, fn)
        r.get(re.compile(r"/static/(.*)"), lambda req, name: self.static(req, name))
        r.post("/api/check-path", self.api_check_path)

    def add_routes(self, routes: Iterable[tuple]) -> None:
        """Register (method, pattern, fn) from another module; `fn(app, req, *groups)`. The first registered match wins."""
        for method, pattern, fn in routes:
            self.router.add(method, pattern, (lambda f: lambda req, *g: f(self, req, *g))(fn))

    def handle(self, req: Req) -> Resp:
        with perf.measure() as t:
            # a page reads the queue snapshot once, however many parts of it use it; a GET page reads beside the savers
            with ReadScope(reader=req.method == "GET"):
                resp = self.router.dispatch(req) or self.not_found()
            split = t.split(time.perf_counter() - t.start)
        if resp.stream is None:
            resp.headers = dict(resp.headers, **{"Server-Timing": perf.server_timing(split)})   # never a shared dict
            if req.method == "GET" and resp.ctype.startswith("text/html"):
                self._note_page(req, split, t, len(resp.body or b""))
        return resp

    def _note_page(self, req: Req, split: dict, t: "perf.Timing", size: int) -> None:
        """Copy diagnostics' slow pages (perf.SlowPages): the route and query names only, the time split and what was running."""
        try:
            name = perf.route_name(req.path, req.query, self.router.routes(), req.method)
            ctx = self._page_context() if self.slow.wants(split["total"]) else None
            self.slow.note(name, split, t.sql, size, t.waits, ctx)
        except Exception:
            pass

    def _page_context(self) -> dict:
        ctx: dict = {}
        try:
            ctx["checking"] = ((self.scheduler.status() if self.scheduler else None) or {}).get("state") == "checking"
        except Exception:
            pass
        try:
            ctx["applying"] = int(engine.APPLY.status().get("running") or 0)
        except Exception:
            pass
        sizes = self.slow.sizes(self._store_sizes)
        if sizes:
            ctx["jobs"], ctx["applications"] = sizes
        return ctx

    def _store_sizes(self) -> tuple:
        with self.store._lock:
            r = self.store._conn.execute("SELECT (SELECT COUNT(*) FROM jobs), (SELECT COUNT(*) FROM applications)").fetchone()
        return int(r[0]), int(r[1])

    def api_check_path(self, req: Req) -> Resp:
        path = clean_path(req.f("path"))
        return json_resp({"exists": bool(path) and os.path.isfile(os.path.expanduser(path)), "empty": not path})

    def not_found(self) -> Resp:
        return Resp(404, errors_view.error_page(self._ctx(), 404, errors_view.NOT_FOUND), headers={"Cache-Control": "no-store"})

    def api_journey(self, req: Req) -> Resp:
        return json_resp(self.journey(engine.load_profile()))

    def _answers(self) -> dict:
        try:
            return engine.apply_api().load_answers() or {}
        except Exception:
            return {}

    def _plan_for(self, job: dict, answers: dict):
        cached = self.plan_cache.get(job["id"])
        if cached and time.time() - cached[0] < 120:
            return cached[1], cached[2]
        answers = answers_for_job(answers, job) if isinstance(answers, dict) else answers
        try:
            if job.get("source") == linkedin.SOURCE:        # no offline form: the questions its last run stored
                res = ([dict(q, required=True) for q in asked_questions.open_questions(self.store, job, answers or {})], None)
            else:
                plan = engine.apply_api().build_plan(job, answers)
                res = ([norm_question(q) for q in (getattr(plan, "missing", None) or [])], None)
        except Exception as e:
            res = ([], f"{type(e).__name__}")
        self.plan_cache[job["id"]] = (time.time(), res[0], res[1])
        return res

    def _engine_call(self, name: str, *args, **kw):
        """Call an optional engine function; None when it is missing or raises (nothing sensitive is ever put in messages)."""
        fn = getattr(engine, name, None)
        if fn is None:
            return None
        try:
            return fn(*args, **kw)
        except Exception:
            return None

    def pacing(self) -> dict:
        r = self._engine_call("get_pacing", self.store)
        return r if isinstance(r, dict) else {}

    def api_alerts(self, req: Req) -> Resp:
        try:
            after = int(req.q("after", "0"))
        except ValueError:
            after = 0
        return json_resp({"alerts": notify.alerts_since(after), "latest": notify.latest_id()})

    def static(self, req: Req, name: str) -> Resp:
        r = self.assets.serve(name, req.headers, req.q("v"))
        return self.not_found() if r.status == 404 else r

    def api_events(self, req: Req) -> Resp:
        since = req.q("since") or req.header("Last-Event-ID")
        try:
            since_id: Optional[int] = int(since) if since else None
        except ValueError:
            since_id = None
        client = self.events.open(since_id)
        if client is None:
            return Resp(503, "Too many live connections.", "text/plain; charset=utf-8", {"Retry-After": "5"})
        return Resp(200, b"", "text/event-stream; charset=utf-8", {"Cache-Control": "no-store"},
                    stream=lambda write: self.events.pump(client, write, getattr(req, "alive", None)),
                    close=lambda: self.events.close(client))

    def design(self, req: Req) -> Resp:
        """Dev gallery of every component; only with JOBWATCH_DEV=1 (404 otherwise)."""
        if os.environ.get("JOBWATCH_DEV") != "1":
            return self.not_found()
        try:
            gallery = import_module(".ui.gallery", __package__).gallery
        except ModuleNotFoundError as e:
            if not (e.name or "").endswith("gallery"):
                raise
            return Resp(501, "The component gallery (jobwatch.web.ui.gallery) is not installed yet.", "text/plain; charset=utf-8")
        return Resp(200, gallery(self._ctx(req.path)), headers={"Cache-Control": "no-store"})
