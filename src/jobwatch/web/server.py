"""Local web UI: stdlib ThreadingHTTPServer bound to 127.0.0.1. POST + per-process CSRF token for every change.

Privacy: answers and personal details are never logged; the resume path is only checked for existence.
"""
from __future__ import annotations

import hmac
import json
import mimetypes
import os
import re
import secrets
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Optional
from urllib.parse import parse_qs, urlsplit

from .. import engine, notify
from ..models import APP_STATUSES, FAMILIES
from . import pages
from .pages import Ctx

STATIC_DIR = Path(__file__).resolve().parent / "static"
MAX_BODY = 1_000_000
PER_PAGE = 25
ALLOWED_HOSTS = {"127.0.0.1", "localhost", "[::1]"}
TIER_SETS = {"fit": ["strong", "stretch"], "strong": ["strong"], "stretch": ["stretch"], "all": ["strong", "stretch", "other"]}
VIEW_STATES = {"active": ["new", "seen", "saved", "applied_manually"], "saved": ["saved"], "applied": ["applied_manually"],
               "dismissed": ["dismissed"], "all": None}
VERDICTS = ("auto", "assist", "alert")
MAX_LEADS = 20_000
JOB_ACTIONS = {"seen", "saved", "dismissed", "applied", "apply"}


class Req:
    def __init__(self, method: str, path: str, query: dict, form: dict, headers):
        self.method, self.path, self.query, self.form, self.headers = method, path, query, form, headers
        self.raw_target = path

    def q(self, name: str, default: str = "") -> str:
        v = self.query.get(name)
        return v[0] if v else default

    def f(self, name: str, default: str = "") -> str:
        v = self.form.get(name)
        return v[0] if v else default

    def fl(self, name: str) -> list:
        return list(self.form.get(name) or [])


class Resp:
    def __init__(self, status: int = 200, body=b"", ctype: str = "text/html; charset=utf-8", headers: Optional[dict] = None):
        self.status = status
        self.body = body.encode("utf-8") if isinstance(body, str) else body
        self.ctype, self.headers = ctype, headers or {}


def redirect(to: str) -> Resp:
    return Resp(303, b"", headers={"Location": safe_next(to)})


def safe_next(to: str) -> str:
    to = str(to or "/")
    if not to.startswith("/") or to.startswith("//") or "\\" in to or "\r" in to or "\n" in to:
        return "/"
    return to


def json_resp(obj, status: int = 200) -> Resp:
    return Resp(status, json.dumps(obj), "application/json; charset=utf-8", {"Cache-Control": "no-store"})


def _float(s, default, lo, hi):
    try:
        v = float(str(s).strip())
    except (TypeError, ValueError):
        return default
    return min(hi, max(lo, v))


def _split_list(s: str) -> list:
    seen, out = set(), []
    for part in re.split(r"[,\n;]", str(s or "")):
        part = part.strip()
        if part and part.lower() not in seen:
            seen.add(part.lower())
            out.append(part)
    return out


def _clean_path(p: str) -> str:
    return str(p or "").strip().strip('"').strip("'").strip()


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


def label_regex(label: str) -> str:
    return re.escape(re.sub(r"\s+", " ", re.sub(r"[*:]", "", str(label).lower())).strip())


class App:
    def __init__(self, store, scheduler=None):
        self.store, self.scheduler = store, scheduler
        self.token = secrets.token_urlsafe(24)
        self.network = None            # (ok, message) from net.preflight
        self.plan_cache: dict = {}
        self.market_size = None
        self._flash = None
        self._flash_lock = threading.Lock()
        self.started = time.time()

    # ------------------------------------------------------------------------------------------ helpers
    def flash(self, msg: str, kind: str = "info") -> None:
        with self._flash_lock:
            self._flash = (msg, kind)

    def _ctx(self, path: str = "/") -> Ctx:
        with self._flash_lock:
            fl, self._flash = self._flash, None
        c = Ctx(token=self.token, path=path, last_alert_id=notify.latest_id())
        c.needs_count = self.counts().get("needs_you", 0)
        if fl:
            c.flash, c.flash_kind = fl
        return c

    def stats(self) -> dict:
        try:
            return self.store.stats() or {}
        except Exception:
            return {}

    def counts(self) -> dict:
        s = self.stats()
        by_tier = s.get("by_tier") or {}
        by_app = s.get("applications_by_status") or {}
        try:
            done = self.store.applications_today()
        except Exception:
            done = 0
        nt = s.get("new_today_by_tier") or {}
        return {"new_today": nt.get("strong", 0) + nt.get("stretch", 0), "strong_total": by_tier.get("strong", 0), "total": s.get("total", 0),
                "needs_you": by_app.get("NEEDS_HUMAN", 0), "applied_today": done,
                "cap": engine.load_profile().max_apply_per_day}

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
        rp = os.path.expanduser(_clean_path(answers.get("resume_path")))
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
        info = self.source_info().get(source)
        if info is None:
            return False
        return bool(info.get("applyable") if isinstance(info, dict) else getattr(info, "applyable", False))

    def status(self) -> dict:
        sched = self.scheduler.status() if self.scheduler else {"running": False, "state": "idle", "server_time": time.time()}
        sched.setdefault("server_time", time.time())
        ap = engine.APPLY.status()
        return {"server_time": time.time(), "scheduler": sched, "applying": ap, "counts": self.counts(),
                "network": {"ok": self.network[0], "message": self.network[1]} if self.network else None}

    def os_alerts_on(self) -> bool:
        try:
            return bool(self.store.get_setting("os_alerts", True))
        except Exception:
            return True

    # ------------------------------------------------------------------------------------------- routing
    def handle(self, req: Req) -> Resp:
        p = req.path
        if req.method == "GET":
            if p == "/":
                return self.dashboard(req)
            if p == "/welcome":
                return self.welcome(req)
            if p == "/start":
                return self.start(req)
            if p == "/onboarding":
                return self.onboarding(req)
            if p == "/jobs":
                return self.jobs(req)
            m = re.fullmatch(r"/job/(\d+)", p)
            if m:
                return self.job_detail(req, int(m.group(1)))
            for route, fn in (("/needs-you", self.needs), ("/applications", self.applications), ("/companies", self.companies),
                              ("/profile", self.profile), ("/settings", self.settings), ("/applications.csv", self.csv),
                              ("/api/status", lambda r: json_resp(self.status())), ("/api/alerts", self.api_alerts),
                              ("/api/journey", self.api_journey)):
                if p == route:
                    return fn(req)
            if p.startswith("/static/"):
                return self.static(p[len("/static/"):])
            if p == "/favicon.ico":
                return Resp(204)
            return self.not_found()
        if req.method == "POST":
            if p == "/onboarding":
                return self.save_profile_form(req, "/start", onboarding=True)
            if p == "/profile/domains":
                return self.domains_action(req)
            if p == "/start/apply":
                return self.start_apply(req)
            if p == "/profile":
                return self.save_profile_form(req, "/profile")
            if p == "/settings":
                return self.save_settings(req)
            if p == "/api/check-path":
                path = _clean_path(req.f("path"))
                return json_resp({"exists": bool(path) and os.path.isfile(os.path.expanduser(path)), "empty": not path})
            if p == "/leads/add":
                return self.leads_add(req)
            if p == "/companies/import":
                return self.companies_import(req)
            if p == "/settings/adzuna":
                return self.save_adzuna(req)
            if p == "/settings/pacing":
                return self.save_pacing(req)
            m = re.fullmatch(r"/settings/([a-z-]+)", p)
            if m:
                return self.settings_action(req, m.group(1))
            m = re.fullmatch(r"/job/(\d+)/([a-z]+)", p)
            if m and m.group(2) in JOB_ACTIONS:
                return self.job_action(req, int(m.group(1)), m.group(2))
            m = re.fullmatch(r"/needs-you/(\d+)", p)
            if m:
                return self.needs_submit(req, int(m.group(1)))
            m = re.fullmatch(r"/companies/([a-z]+)", p)
            if m:
                return self.company_action(req, m.group(1))
        return self.not_found()

    def not_found(self) -> Resp:
        return Resp(404, pages.error_page(self._ctx(), 404, "That page does not exist."))

    def page(self, req: Req, title: str, body_fn, active: str) -> Resp:
        ctx = self._ctx(req.path)
        return Resp(200, pages.layout(ctx, title, body_fn(ctx), active), headers={"Cache-Control": "no-store"})

    # ----------------------------------------------------------------------------------------- GET pages
    def dashboard(self, req: Req) -> Resp:
        if not engine.profile_exists():
            return redirect("/welcome")
        profile = engine.load_profile()
        st = self.status()
        alerts = notify.alerts_since(0)[-15:]
        jr = self.journey(profile)
        return self.page(req, "Dashboard", lambda ctx: pages.dashboard(
            ctx, st, alerts, profile, st["counts"], self.network, engine.auto_mode(profile), jr,
            (jr.get("apply") or {}).get("stats") or self.apply_stats()), "/")

    def welcome(self, req: Req) -> Resp:
        profile = engine.load_profile()
        has = engine.profile_exists()
        size = self.market_registry_size()
        ctx = self._ctx(req.path)
        return Resp(200, pages.layout(ctx, "How jobwatch works", pages.welcome_page(ctx, profile, has, size), "/welcome", heading=False),
                    headers={"Cache-Control": "no-store"})

    def start(self, req: Req) -> Resp:
        if not engine.profile_exists():
            return redirect("/welcome")
        j = self.journey(engine.load_profile())
        labels = domain_taxonomy()[1]
        return self.page(req, "Getting started", lambda ctx: pages.start_page(
            ctx, j, labels, (j.get("apply") or {}).get("stats") or self.apply_stats()), "/start")

    def api_journey(self, req: Req) -> Resp:
        return json_resp(self.journey(engine.load_profile()))

    def onboarding(self, req: Req) -> Resp:
        try:
            self.store.set_setting("welcome_seen", True)   # lets engine.journey() tell "welcome" from "profile"
        except Exception:
            pass
        profile = engine.load_profile()
        answers = self._answers()
        return self.page(req, "Welcome: let's set you up", lambda ctx: pages.onboarding_page(
            ctx, profile, answers, engine.auto_mode(profile)), "/onboarding")

    def _answers(self) -> dict:
        try:
            return engine.apply_api().load_answers() or {}
        except Exception:
            return {}

    def _job_filters(self, req: Req) -> dict:
        tier = req.q("tier", "fit")
        view = req.q("view", "active")
        sort = req.q("sort", "score")
        return {"q": req.q("q").strip()[:100], "tier": tier if tier in TIER_SETS else "fit",
                "location": req.q("location").strip()[:60], "level": req.q("level").strip()[:20],
                "family": req.q("family") if req.q("family") in FAMILIES else "", "company": req.q("company").strip()[:60],
                "source": req.q("source").strip()[:40], "remote": "1" if req.q("remote") == "1" else "",
                "since": req.q("since") if req.q("since") in ("1", "3", "7", "30") else "",
                "domain": req.q("domain") if req.q("domain") in domain_taxonomy()[0] else "",
                "view": view if view in VIEW_STATES else "active", "sort": sort if sort in ("score", "newest") else "score",
                "verdict": req.q("verdict") if req.q("verdict") in VERDICTS else ""}

    def jobs(self, req: Req) -> Resp:
        f = self._job_filters(req)
        try:
            page = max(1, int(req.q("page", "1")))
        except ValueError:
            page = 1
        since = (datetime.now() - timedelta(days=int(f["since"]))).isoformat(timespec="seconds") if f["since"] else None
        kw = dict(tiers=TIER_SETS[f["tier"]], states=VIEW_STATES[f["view"]], q=f["q"] or None, company=f["company"] or None,
                  source=f["source"] or None, location=f["location"] or None, level=f["level"] or None,
                  family=f["family"] or None, remote=True if f["remote"] else None, since=since)
        if f["domain"]:
            kw["domain"] = f["domain"]
        labels = domain_taxonomy()[1]
        mine = {k: labels[k] for k in (engine.load_profile().domains or []) if k in labels}
        jobs, total = self._list_jobs(f, kw, page)
        hidden = 0
        if f["tier"] == "fit":
            try:
                hidden = self.store.count_jobs(**dict(kw, tiers=["other"]))
            except Exception:
                hidden = 0
        info = self.source_info()
        for j in jobs:
            j["_applyable"] = self.applyable(j.get("source", ""))
        return self.page(req, "Jobs", lambda ctx: pages.jobs_page(
            ctx, jobs, total, f, page, PER_PAGE, sorted(info), hidden, req.raw_target, labels, mine), "/jobs")

    def _list_jobs(self, f: dict, kw: dict, page: int) -> tuple:
        offset = (page - 1) * PER_PAGE
        if not f["verdict"]:
            return self.store.list_jobs(sort=f["sort"], limit=PER_PAGE, offset=offset, **kw), self.store.count_jobs(**kw)
        try:
            return (self.store.list_jobs(sort=f["sort"], limit=PER_PAGE, offset=offset, verdict=f["verdict"], **kw),
                    self.store.count_jobs(verdict=f["verdict"], **kw))
        except TypeError:       # store without the verdict filter: filter the rows here
            rows = [r for r in self.store.list_jobs(sort=f["sort"], limit=2000, **kw) if r.get("apply_verdict") == f["verdict"]]
            return rows[offset:offset + PER_PAGE], len(rows)

    def job_detail(self, req: Req, jid: int) -> Resp:
        j = self.store.get_job(jid)
        if not j:
            return self.not_found()
        j["_applyable"] = self.applyable(j.get("source", ""))
        labels = domain_taxonomy()[1]
        mine = {k: labels[k] for k in (engine.load_profile().domains or []) if k in labels}
        return self.page(req, str(j.get("title") or "Job"), lambda ctx: pages.job_detail(ctx, j, f"/job/{jid}", mine), "/jobs")

    def _plan_for(self, job: dict, answers: dict):
        cached = self.plan_cache.get(job["id"])
        if cached and time.time() - cached[0] < 120:
            return cached[1], cached[2]
        try:
            plan = engine.apply_api().build_plan(job, answers)
            qs = [norm_question(q) for q in (getattr(plan, "missing", None) or [])]
            res = (qs, None)
        except Exception as e:
            res = ([], f"{type(e).__name__}")
        self.plan_cache[job["id"]] = (time.time(), res[0], res[1])
        return res

    def needs(self, req: Req) -> Resp:
        try:
            rows = self.store.list_applications(status="NEEDS_HUMAN")
        except Exception:
            rows = []
        jobs = []
        for r in rows:
            jid = r.get("job_id") or r.get("id")
            j = self.store.get_job(int(jid)) if jid is not None else None
            if j and j.get("state") != "dismissed" and all(x["id"] != j["id"] for x in jobs):
                jobs.append(j)
        answers = self._answers()
        items = []
        if jobs:
            with ThreadPoolExecutor(max_workers=min(4, len(jobs))) as ex:
                for j, (qs, err) in zip(jobs, ex.map(lambda j: self._plan_for(j, answers), jobs)):
                    items.append({"job": j, "questions": qs, "error": err})
        return self.page(req, "Needs you", lambda ctx: pages.needs_page(ctx, items, "/needs-you"), "/needs-you")

    def applications(self, req: Req) -> Resp:
        status = req.q("status")
        status = status if status in APP_STATUSES else ""
        try:
            rows = self.store.list_applications(status=status or None)
        except Exception:
            rows = []
        by = self.stats().get("applications_by_status") or {}
        return self.page(req, "Applications", lambda ctx: pages.applications_page(ctx, rows, status, by), "/applications")

    def csv(self, req: Req) -> Resp:
        path = self.store.export_tracker_csv()
        data = Path(path).read_bytes()
        return Resp(200, data, "text/csv; charset=utf-8",
                    {"Content-Disposition": 'attachment; filename="jobwatch-applications.csv"', "Cache-Control": "no-store"})

    def companies(self, req: Req, found: Optional[list] = None) -> Resp:
        comps = [c.asdict() if hasattr(c, "asdict") else dict(c) for c in self.store.list_companies(enabled_only=False)]
        comps = [c for c in comps if c.get("tier", "watch") == "watch"]
        self.market_registry_size()
        mk = bool(self.store.get_setting("market_enabled", True))
        return self.page(req, "Companies", lambda ctx: pages.companies_page(ctx, comps, self.market_size, mk, found or [], "/companies"),
                         "/companies")

    def profile(self, req: Req) -> Resp:
        profile = engine.load_profile()
        answers = self._answers()
        return self.page(req, "Profile & answers", lambda ctx: pages.profile_page(
            ctx, profile, answers, engine.auto_mode(profile), list(answers.get("rules") or []), domain_taxonomy()[1]), "/profile")

    def settings(self, req: Req) -> Resp:
        profile = engine.load_profile()
        try:
            events = self.store.recent_events(100)
        except Exception:
            events = []
        insecure = bool(self.store.get_setting("insecure", False))
        pacing, adzuna = self.pacing(), self.adzuna()
        return self.page(req, "Settings", lambda ctx: pages.settings_page(
            ctx, profile, events, insecure, self.os_alerts_on(), self.network, "/settings", pacing, adzuna), "/settings")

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

    def adzuna(self) -> dict:
        r = self._engine_call("adzuna_status", self.store)
        return r if isinstance(r, dict) else {}

    def api_alerts(self, req: Req) -> Resp:
        try:
            after = int(req.q("after", "0"))
        except ValueError:
            after = 0
        return json_resp({"alerts": notify.alerts_since(after), "latest": notify.latest_id()})

    def static(self, name: str) -> Resp:
        if not re.fullmatch(r"[A-Za-z0-9_.-]+", name) or name.startswith("."):
            return self.not_found()
        p = (STATIC_DIR / name).resolve()
        if p.parent != STATIC_DIR.resolve() or not p.is_file():
            return self.not_found()
        ctype = mimetypes.guess_type(name)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype.endswith("javascript"):
            ctype += "; charset=utf-8"
        return Resp(200, p.read_bytes(), ctype, {"Cache-Control": "no-cache"})

    # ------------------------------------------------------------------------------------------- POSTs
    def _next(self, req: Req, default: str = "/") -> str:
        return safe_next(req.f("next", default))

    def job_action(self, req: Req, jid: int, action: str) -> Resp:
        nxt = self._next(req)
        j = self.store.get_job(jid)
        if not j:
            return self.not_found()
        if action in ("seen", "saved", "dismissed"):
            self.store.set_job_state(jid, action)
            self.flash({"seen": "Restored.", "saved": "Saved.", "dismissed": "Dismissed. It is under Status: Dismissed if you change your mind."}[action])
        elif action == "applied":
            self.store.set_job_state(jid, "applied_manually")
            self.store.set_application(jid, "SUBMITTED", "marked as applied by you")
            self.flash("Marked as applied. It is in your Applications tracker.")
        elif action == "apply":
            if not self.applyable(j.get("source", "")):
                self.flash("jobwatch cannot fill applications on this site. Use Open posting and apply there.", "warn")
            elif engine.APPLY.submit(self.store, jid, auto_submit=False, origin="ui"):
                self.flash("Starting the application. A browser window will open; watch the status at the top of the page.", "ok")
            else:
                self.flash("That application is already running or queued.", "info")
        return redirect(nxt)

    def needs_submit(self, req: Req, jid: int) -> Resp:
        j = self.store.get_job(jid)
        if not j:
            return self.not_found()
        api = engine.apply_api()
        ephemeral = []
        try:
            n = min(200, int(req.f("n", "0")))
        except ValueError:
            n = 0
        for i in range(n):
            label, kind = req.f(f"label_{i}"), req.f(f"kind_{i}", "text")
            if not label:
                continue
            if req.f(f"skip_{i}"):
                answer = "__skip__"
            else:
                raw = req.fl(f"q_{i}")
                raw = [x for x in raw if x != ""]
                if not raw:
                    continue
                if kind in ("bool", "checkbox"):
                    answer = raw[0].lower().startswith("y")
                elif kind == "multiselect":
                    answer = raw
                else:
                    answer = raw[0].strip()
            rule = {"match": label_regex(label), "answer": answer, "kind": kind}
            if req.f(f"remember_{i}"):
                try:
                    api.add_rule(rule["match"], answer, kind)
                except Exception:
                    ephemeral.append(rule)
            else:
                ephemeral.append(rule)
        self.plan_cache.clear()
        if engine.APPLY.submit(self.store, jid, auto_submit=False, extra_rules=ephemeral, origin="ui"):
            self.flash("Thanks. Trying the application again now; watch the status at the top.", "ok")
        else:
            self.flash("That application is already running.", "info")
        return redirect("/needs-you")

    def leads_add(self, req: Req) -> Resp:
        """Pasted leads go to the engine, which never fetches an off-limits site; this layer makes no request of its own."""
        blob = req.f("leads").strip()[:MAX_LEADS]
        fn = getattr(engine, "add_leads", None)
        if not blob:
            self.flash("Paste at least one job: a line like \"Backend Engineer at Acme Corp\", a company name or the employer's own link.", "warn")
            return redirect(self._next(req, "/"))
        if fn is None:
            self.flash("Adding leads is not available in this install.", "warn")
            return redirect(self._next(req, "/"))
        try:
            results = [r for r in (fn(self.store, engine.load_profile(), blob) or []) if isinstance(r, dict)]
        except Exception as e:
            self.flash(f"Could not look those up right now ({type(e).__name__}). Check your connection and try again.", "warn")
            return redirect(self._next(req, "/"))
        self.plan_cache.clear()
        return self._result_page(req, "Your leads", pages.leads_results_page(results), "/jobs")

    def companies_import(self, req: Req) -> Resp:
        names = req.f("names").strip()[:MAX_LEADS]
        fn = getattr(engine, "import_companies", None)
        if not names:
            self.flash("Type or paste at least one company name.", "warn")
            return redirect("/companies")
        if fn is None:
            self.flash("Bulk import is not available in this install.", "warn")
            return redirect("/companies")
        try:
            results = [r for r in (fn(self.store, names) or []) if isinstance(r, dict)]
        except Exception as e:
            self.flash(f"Could not look those up right now ({type(e).__name__}). Check your connection and try again.", "warn")
            return redirect("/companies")
        if self.scheduler and any(r.get("status") == "added" for r in results):
            self.scheduler.run_now("watch")
        return self._result_page(req, "Import companies", pages.import_results_page(results), "/companies")

    def _result_page(self, req: Req, title: str, body: str, active: str) -> Resp:
        ctx = self._ctx(req.path)
        return Resp(200, pages.layout(ctx, title, body, active), headers={"Cache-Control": "no-store"})

    def save_adzuna(self, req: Req) -> Resp:
        """The key is only ever passed to engine.save_adzuna: never echoed, flashed or logged."""
        fn = getattr(engine, "save_adzuna", None)
        if fn is None:
            self.flash("Adzuna settings are not available in this install.", "warn")
            return redirect("/settings")
        app_id, app_key = req.f("app_id").strip()[:100], req.f("app_key").strip()[:200]
        if req.f("clear"):
            app_id = app_key = ""
        elif not (app_id and app_key):
            self.flash("Enter both the App ID and the key, or use Remove the key.", "warn")
            return redirect("/settings#adzuna")
        try:
            st = fn(self.store, app_id, app_key) or {}
        except Exception as e:
            self.flash(f"Could not save that ({type(e).__name__}).", "warn")
            return redirect("/settings#adzuna")
        self.flash("Adzuna is now on. It is used from the next market sweep." if st.get("configured") else "Adzuna key removed.", "ok")
        return redirect("/settings#adzuna")

    def save_pacing(self, req: Req) -> Resp:
        fn = getattr(engine, "save_pacing", None)
        if fn is None:
            self.flash("Pacing settings are not available in this install.", "warn")
            return redirect("/settings")
        vals = {}
        for k in ("company_cooldown_days", "apply_gap_min", "apply_gap_max", "max_apply_per_day"):
            raw = req.f(k).strip()
            if not raw:
                continue
            try:
                vals[k] = int(float(raw))
            except ValueError:
                self.flash("Pacing values must be whole numbers.", "warn")
                return redirect("/settings#pacing")
        try:
            fn(self.store, engine.load_profile(), **vals)
        except ValueError as e:
            self.flash(f"Not saved: {str(e)[:200] or 'those numbers are not allowed'}.", "warn")
            return redirect("/settings#pacing")
        except Exception as e:
            self.flash(f"Could not save pacing ({type(e).__name__}).", "warn")
            return redirect("/settings#pacing")
        self.flash("Pacing saved. It applies to the next applications.", "ok")
        return redirect("/settings#pacing")

    def company_action(self, req: Req, action: str) -> Resp:
        nxt = self._next(req, "/companies")
        if action == "add":
            text = req.f("text").strip()[:300]
            if not text:
                self.flash("Type a company name or paste its careers page link.", "warn")
                return redirect(nxt)
            try:
                found = list(engine.sources().detect(text) or [])
            except Exception as e:
                self.flash(f"Could not look that up right now ({type(e).__name__}). Check your connection and try again.", "warn")
                return redirect(nxt)
            if not found:
                self.flash("No public job board found for that. Try pasting the link to the company's careers page.", "warn")
                return redirect(nxt)
            for c in found:
                c.tier, c.enabled = "watch", True
                self.store.add_company(c)
            if self.scheduler:
                self.scheduler.run_now("watch")
            self.flash("Added: " + ", ".join(f"{c.name} ({c.ats})" for c in found) + ". Checking it now (the first scan is stored quietly).", "ok")
            return redirect(nxt)
        if action == "market":
            on = req.f("enabled") == "1"
            self.store.set_setting("market_enabled", on)
            self.flash("Market sweep is ON." if on else "Market sweep is OFF.", "ok")
            return redirect(nxt)
        ats, token = req.f("ats"), req.f("token")
        if action in ("enable", "disable"):
            self.store.set_company_enabled(ats, token, action == "enable")
            self.flash("Updated.")
        elif action == "remove":
            self.store.remove_company(ats, token)
            self.flash("Removed from your watchlist.")
        else:
            return self.not_found()
        return redirect(nxt)

    def save_profile_form(self, req: Req, back: str, onboarding: bool = False) -> Resp:
        profile = engine.load_profile()
        try:
            yoe = float(req.f("yoe", str(profile.yoe)).strip())
            if not 0 <= yoe <= 60:
                raise ValueError
        except ValueError:
            self.flash("Years of experience should be a number between 0 and 60.", "warn")
            return redirect("/onboarding" if onboarding else back)
        profile.yoe = yoe
        profile.current_title = req.f("current_title").strip()[:120]
        profile.families = engine.clean_families(req.fl("families"))
        profile.locations = _split_list(req.f("locations"))[:20] or ["India"]
        profile.allow_remote = bool(req.f("allow_remote"))
        profile.allow_intern = bool(req.f("allow_intern"))
        profile.exclude_words = [w.lower() for w in _split_list(req.f("exclude_words"))][:30]
        if "past_employers" in req.form:
            profile.past_employers = [x[:80] for x in _split_list(req.f("past_employers"))][:20]
        mode = req.f("auto_mode", "off")
        engine.set_auto_mode(profile, mode if mode in ("off", "review", "auto") else "off")
        profile.max_apply_per_day = int(_float(req.f("max_apply_per_day", str(profile.max_apply_per_day)), 10, 0, 200))
        before = engine.load_profile()
        engine.save_profile(profile)
        if any(getattr(before, k) != getattr(profile, k) for k in
               ("yoe", "families", "locations", "allow_remote", "allow_intern", "exclude_words")):
            engine.rescore_async(self.store, profile)
        if (before.past_employers, before.current_title) != (profile.past_employers, profile.current_title):
            refresh = getattr(engine, "refresh_domains", None)
            if refresh is not None:
                try:
                    refresh(self.store, profile)
                except Exception:
                    pass
        warn = ""
        if req.f("ans_present"):
            api = engine.apply_api()
            a = api.load_answers() or {}
            for key, _l, _p in pages.ANSWER_TEXT:
                if f"ans_{key}" in req.form:
                    a[key] = req.f(f"ans_{key}").strip()[:300]
            if "ans_resume_path" in req.form:
                a["resume_path"] = _clean_path(req.f("ans_resume_path"))
                if a["resume_path"] and not os.path.isfile(os.path.expanduser(a["resume_path"])):
                    warn = " Your resume file was not found at that path, so applications cannot upload it yet."
            if "ans_cover_letter_path" in req.form:
                a["cover_letter_path"] = _clean_path(req.f("ans_cover_letter_path"))
            if "ans_authorized_to_work" in req.form:   # full form (not the short onboarding one)
                for key, _l in pages.ANSWER_BOOL:
                    v = req.f(f"ans_{key}")
                    a[key] = True if v == "yes" else False if v == "no" else None
                a["consent"] = bool(req.f("ans_consent"))
            a["yoe"] = yoe
            a["current_title"] = profile.current_title
            api.save_answers(a)
            self.plan_cache.clear()
        if onboarding and self.scheduler:
            self.scheduler.run_now("watch")
            self.scheduler.run_now("market")
        self.flash(("You are all set. The first market sweep has started; this page shows its progress." if onboarding else "Saved.") + warn,
                   "warn" if warn else "ok")
        return redirect(back)

    def domains_action(self, req: Req) -> Resp:
        nxt = self._next(req, "/profile")
        keys, labels = domain_taxonomy()
        profile = engine.load_profile()
        action, key = req.f("action"), req.f("domain")
        if action in ("add", "remove"):
            if key not in keys:
                self.flash("Pick a domain from the list.", "warn")
                return redirect(nxt)
            cur = [k for k in profile.domains if k != key]
            profile.domains = cur + [key] if action == "add" else cur
            profile.domains_auto = False      # a manual choice must survive the next automatic re-detection
            engine.save_profile(profile)
            engine.rescore_async(self.store, profile)
            self.flash(f"{'Added' if action == 'add' else 'Removed'} {labels.get(key, key)}. Automatic detection is now off so your choice "
                       "stays; turn it back on in Profile, Your background.", "ok")
        elif action == "redetect":
            refresh = getattr(engine, "refresh_domains", None)
            if refresh is None:
                self.flash("Industry detection is not available in this install.", "warn")
                return redirect(nxt)
            try:
                found = list(refresh(self.store, profile, force=True) or [])
            except Exception:
                found = []
            self.flash("Detected: " + ", ".join(labels.get(k, k) for k in found) + "." if found else
                       "No industry stood out yet. That is fine: matching works without one.", "ok")
        elif action == "mode":
            mode = req.f("domain_mode")
            if mode in ("prefer", "focus", "off"):
                profile.domain_mode = mode
            if req.f("auto_present"):
                profile.domains_auto = bool(req.f("domains_auto"))
            engine.save_profile(profile)
            engine.rescore_async(self.store, profile)
            self.flash("Saved.", "ok")
        else:
            return self.not_found()
        return redirect(nxt)

    def start_apply(self, req: Req) -> Resp:
        fn = getattr(engine, "start_initial_apply", None)
        if fn is None:
            self.flash("Starting applications from here is not available in this install.", "warn")
            return redirect("/start")
        try:
            res = fn(self.store, engine.load_profile()) or {}
        except Exception as e:
            self.flash(f"Could not start applying ({type(e).__name__}). Details are in Settings, Recent events.", "warn")
            return redirect("/start")
        queued = int(res.get("queued") or 0)
        if queued:
            self.flash(f"Applying has started: {queued} queued. A browser window opens for each one; check it and click Submit.", "ok")
        else:
            self.flash(str(res.get("reason") or "Nothing was queued."), "warn")
        return redirect("/start")

    def save_settings(self, req: Req) -> Resp:
        profile = engine.load_profile()
        profile.interval_minutes = _float(req.f("interval_minutes"), profile.interval_minutes, 1, 1440)
        profile.market_interval_minutes = _float(req.f("market_interval_minutes"), profile.market_interval_minutes, 15, 2880)
        engine.save_profile(profile)
        on = bool(req.f("os_alerts"))
        self.store.set_setting("os_alerts", on)
        notify.OS_ENABLED = on and not os.environ.get("JOBWATCH_NO_OS_NOTIFY")
        self.flash("Settings saved. New timing applies after the next check.", "ok")
        return redirect("/settings")

    def settings_action(self, req: Req, action: str) -> Resp:
        nxt = self._next(req, "/settings")
        if action == "test-alert":
            notify.notify("jobwatch test alert", "If you can hear this and see it, alerts work.", True, "This is a test alert.",
                          link="/settings", kind="test")
            self.flash("Test alert sent. You should see it on the dashboard and hear it.", "ok")
        elif action == "check-now":
            if self.scheduler:
                self.scheduler.run_now("watch")
                self.flash("Checking now. Watch the status at the top.", "ok")
            else:
                self.flash("Automatic checking is not running in this session.", "warn")
        elif action == "market-now":
            if self.scheduler:
                self.scheduler.run_now("market")
                self.flash("Sweeping the whole market now. The first sweep can take several minutes.", "ok")
            else:
                self.flash("Automatic checking is not running in this session.", "warn")
        elif action == "preflight":
            from .. import net
            self.network = net.preflight()
            self.flash(self.network[1], "ok" if self.network[0] else "warn")
        elif action == "insecure":
            from .. import net
            on = req.f("enabled") == "1"
            net.set_insecure(on)
            self.store.set_setting("insecure", on)
            self.flash("Certificate checks are now SKIPPED for job feeds." if on else "Certificate checks are back on.", "warn" if on else "ok")
        else:
            return self.not_found()
        return redirect(nxt)


# ------------------------------------------------------------------------------------------------ HTTP
class Handler(BaseHTTPRequestHandler):
    server_version = "jobwatch"
    sys_version = ""

    def log_message(self, *a):  # silent: URLs can carry search terms
        pass

    def do_GET(self):
        self._serve("GET")

    def do_POST(self):
        self._serve("POST")

    def _send(self, r: Resp):
        self.send_response(r.status)
        self.send_header("Content-Type", r.ctype)
        self.send_header("Content-Length", str(len(r.body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "same-origin")
        self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; frame-ancestors 'none'")
        for k, v in r.headers.items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(r.body)

    def _serve(self, method: str):
        app: App = self.server.app  # type: ignore[attr-defined]
        try:
            hostport = self.headers.get("Host") or ""
            host = hostport[:hostport.find("]") + 1] if hostport.startswith("[") else hostport.rsplit(":", 1)[0]
            if host not in ALLOWED_HOSTS:
                return self._send(Resp(403, "Forbidden host", "text/plain"))
            parts = urlsplit(self.path)
            form: dict = {}
            if method == "POST":
                origin = self.headers.get("Origin")
                # Browsers send "Origin: null" on same-origin form posts when the page's referrer policy is no-referrer, so
                # "null" is tolerated here; the unguessable per-run CSRF token below is the real protection.
                if origin and origin != "null" and urlsplit(origin).hostname not in ("127.0.0.1", "localhost", "::1"):
                    return self._send(Resp(403, "Forbidden origin", "text/plain"))
                try:
                    n = int(self.headers.get("Content-Length") or 0)
                except ValueError:
                    n = 0
                if n > MAX_BODY:
                    return self._send(Resp(413, "Too large", "text/plain"))
                form = parse_qs(self.rfile.read(n).decode("utf-8", "replace"), keep_blank_values=True)
                sent = (form.get("csrf") or [""])[0] or self.headers.get("X-CSRF-Token", "")
                if not hmac.compare_digest(str(sent), app.token):
                    return self._send(Resp(403, pages.error_page(app._ctx(), 403, "This form has expired or did not come from jobwatch. "
                                                                 "Reload the page and try again."), headers={"Cache-Control": "no-store"}))
            req = Req(method, parts.path, parse_qs(parts.query, keep_blank_values=True), form, self.headers)
            req.raw_target = parts.path + (("?" + parts.query) if parts.query else "")
            self._send(app.handle(req))
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception as e:
            try:
                app.store.log_event("error", f"web: {type(e).__name__}")
            except Exception:
                pass
            try:
                self._send(Resp(500, pages.error_page(Ctx(token=app.token), 500, "Something went wrong on our side. "
                                                      "The details are in Settings, Recent events.")))
            except Exception:
                pass


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def make_server(app: App, port: int = 8765, host: str = "127.0.0.1", tries: int = 10) -> Server:
    """Bind 127.0.0.1 only. If the port is busy try the next few (not when port is 0)."""
    last = None
    for p in ([0] if port == 0 else range(port, port + tries)):
        try:
            srv = Server(("127.0.0.1", p), Handler)
            srv.app = app  # type: ignore[attr-defined]
            return srv
        except OSError as e:
            last = e
    raise last  # type: ignore[misc]
