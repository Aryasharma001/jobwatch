"""The App: shared state (store, scheduler, token), the render context builder, status/stats helpers, the JSON/SSE API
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

from .. import engine, notify, perf
from ..db import ReadScope
from ..apply.answers import note_store
from . import assist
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
    return keys, {k: _plain(str(labels.get(k) or k.replace("_", " ").title())) for k in keys}


def _plain(label: str) -> str:
    """A domain label in the product's words: "AI & data" reads "Machine learning & data"."""
    return re.sub(r"\bAI\b", "Machine learning", label)


class App:
    def __init__(self, store, scheduler=None):
        self.store, self.scheduler = store, scheduler
        note_store(store)
        self.token = secrets.token_urlsafe(24)
        self.network = None            # (ok, message) from net.preflight
        self.plan_cache: dict = {}     # kept for callers that clear it after an answers change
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
        nt = s.get("new_today_by_tier") or {}
        return {"new_today": nt.get("strong", 0) + nt.get("stretch", 0), "strong_total": by_tier.get("strong", 0),
                "total": s.get("total", 0), "waiting": 0, "needs_you": 0}

    def market_registry_size(self):
        if self.market_size is None:
            try:
                self.market_size = len(engine.sources().market_companies())
            except Exception:
                self.market_size = None
        return self.market_size

    def status(self) -> dict:
        """The /api/status payload. Never raises: a failing scheduler reports as idle (every page's shell uses it). `assist`:
        the tabs closed with no Submit seen, which every jobwatch tab asks about (web/assist.py)."""
        idle = {"running": False, "state": "idle", "server_time": time.time()}
        try:
            sched = (self.scheduler.status() if self.scheduler else None) or idle
        except Exception:
            sched = dict(idle, state="error")
        sched.setdefault("server_time", time.time())
        return {"server_time": time.time(), "scheduler": sched, "counts": self.counts(),
                "network": {"ok": self.network[0], "message": self.network[1]} if self.network else None,
                "assist": {"unsent": assist.unsent(self.store)}}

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
                         ("/api/events", self.api_events), ("/_design", self.design),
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

    def _answers(self) -> dict:
        try:
            return engine.apply_api().load_answers() or {}
        except Exception:
            return {}

    def _engine_call(self, name: str, *args, **kw):
        """Call an optional engine function; None when it is missing or raises (nothing sensitive is ever put in messages)."""
        fn = getattr(engine, name, None)
        if fn is None:
            return None
        try:
            return fn(*args, **kw)
        except Exception:
            return None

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
        client = self.events.open(since_id, notify=req.q("notify") == "1")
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
