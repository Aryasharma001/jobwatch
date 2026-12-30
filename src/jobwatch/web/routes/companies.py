"""Dream companies: GET /companies, POST /companies/<action> (add, market, discovery, enable, disable, remove), POST /leads/add,
POST /companies/import.

The leads and import handlers render their result page directly (200); every other POST flashes and redirects to `next`.
The web layer never fetches anything itself: lookups go through the engine, which refuses off-limits sites.
"""
from __future__ import annotations

import re
from datetime import datetime
from typing import Any, List

from ... import engine, scheduler
from ...discovery import tenants
from ..routing import Req, Resp, redirect, safe_next
from ..views import companies as view

MAX_LEADS = view.MAX_PASTE
_NO_STORE = {"Cache-Control": "no-store"}


def _int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def ago(iso: str, now: datetime = None) -> str:
    """'just now', '4 min ago', '3 h ago', '2 days ago' for an ISO local time; '' when there is none."""
    try:
        then = datetime.fromisoformat(str(iso))
    except (TypeError, ValueError):
        return ""
    minutes = max(0, int(((now or datetime.now()) - then).total_seconds() // 60))
    if minutes < 1:
        return "just now"
    if minutes < 120:
        return "%d min ago" % minutes
    if minutes < 48 * 60:
        return "%d h ago" % (minutes // 60)
    return "%d days ago" % (minutes // 1440)


def _rows(app: Any) -> tuple:
    fn = getattr(app.store, "dream_companies", None)
    if fn is not None:
        out = []
        for r in fn():
            out.append(view.CompanyRow(str(r.get("name") or ""), str(r.get("ats") or ""), str(r.get("token") or ""),
                                       bool(r.get("enabled", True)), str(r.get("page_kind") or ""), ago(r.get("last_scout")),
                                       _int(r.get("open_roles")), _int(r.get("new_roles")), str(r.get("scout_note") or ""),
                                       str(r.get("careers_url") or "")))
        return tuple(out)
    comps = [c.asdict() if hasattr(c, "asdict") else dict(c) for c in app.store.list_companies(enabled_only=False)]
    return tuple(view.CompanyRow(str(c.get("name") or ""), str(c.get("ats") or ""), str(c.get("token") or ""),
                                 bool(c.get("enabled", True))) for c in comps if c.get("tier", "watch") == "watch")


def companies_page(app: Any, req: Req) -> Resp:
    vm = view.CompaniesVM(_rows(app), app.market_registry_size(), bool(app.store.get_setting("market_enabled", True)),
                          scheduler.market_minutes(app.store), discovery=tenants.status(app.store))
    return Resp(200, view.render(app._ctx(req.path), vm), headers=_NO_STORE)


def company_action(app: Any, req: Req, action: str) -> Resp:
    nxt = safe_next(req.f("next", "/companies"))
    if action == "add":
        text = req.f("text").strip()[:300]
        if not text:
            app.flash("Type a company name or paste its careers page link.", "warn")
            return redirect(nxt)
        try:
            got = engine.add_dream(app.store, text)
        except Exception as e:
            app.flash(f"Could not look that up right now ({type(e).__name__}). Check your connection and try again.", "warn")
            return redirect(nxt)
        if got.get("added") and app.scheduler:
            app.scheduler.run_now("watch")
        added = ", ".join(got.get("added") or [])
        text = str(got.get("text") or "")
        app.flash((f"Added {added}. " if added else "") + text + (" The first read is stored quietly." if got.get("ok") else ""),
                  "ok" if got.get("ok") else "warn")
        return redirect(nxt)
    if action == "market":
        on = req.f("enabled") == "1"
        app.store.set_setting("market_enabled", on)
        app.flash("Market sweep is ON." if on else "Market sweep is OFF.", "ok")
        return redirect(nxt)
    if action == "discovery":
        on = req.f("enabled") == "1"
        app.store.set_setting(tenants.ENABLED_KEY, on)
        app.flash("The daily search for new companies' boards is ON." if on else
                  "The daily search for new companies' boards is OFF.", "ok")
        return redirect(nxt)
    ats, token = req.f("ats"), req.f("token")
    if action in ("enable", "disable"):
        app.store.set_company_enabled(ats, token, action == "enable")
        app.flash("Updated.")
    elif action == "remove":
        engine.remove_dream(app.store, ats, token)
        app.flash("Removed from your dream companies.")
    else:
        return app.not_found()
    return redirect(nxt)


def leads_add(app: Any, req: Req) -> Resp:
    """Pasted leads go to the engine, which never fetches an off-limits site; this layer makes no request of its own."""
    blob = req.f("leads").strip()[:MAX_LEADS]
    fn = getattr(engine, "add_leads", None)
    if not blob:
        app.flash("Paste at least one job: a line like \"Backend Engineer at Acme Corp\", a company name or the employer's own link.", "warn")
        return redirect(safe_next(req.f("next", "/")))
    if fn is None:
        app.flash("Adding leads is not available in this install.", "warn")
        return redirect(safe_next(req.f("next", "/")))
    try:
        results = [r for r in (fn(app.store, engine.load_profile(), blob) or []) if isinstance(r, dict)]
    except Exception as e:
        app.flash(f"Could not look those up right now ({type(e).__name__}). Check your connection and try again.", "warn")
        return redirect(safe_next(req.f("next", "/")))
    cache = getattr(app, "plan_cache", None)
    if cache is not None:
        cache.clear()
    shown: List[view.LeadResult] = []
    for r in results[:200]:
        jobs = tuple(view.LeadJob(_int(j.get("id")), str(j.get("title") or ""), str(j.get("company") or ""), str(j.get("tier") or ""),
                                  j.get("score"), str(j.get("verdict") or "")) for j in (r.get("jobs") or [])[:10] if isinstance(j, dict))
        shown.append(view.LeadResult(str(r.get("lead") or ""), str(r.get("status") or ""), str(r.get("message") or ""),
                                     str(r.get("site") or ""), jobs))
    found = sum(1 for r in results if r.get("status") == "found")
    ctx = app._ctx(req.path)
    return Resp(200, view.render_leads(ctx, shown, found, len(results)), headers=_NO_STORE)


def companies_import(app: Any, req: Req) -> Resp:
    names = req.f("names").strip()[:MAX_LEADS]
    fn = getattr(engine, "import_companies", None)
    if not names:
        app.flash("Type or paste at least one company name.", "warn")
        return redirect("/companies")
    if fn is None:
        app.flash("Adding several companies is not available in this install.", "warn")
        return redirect("/companies")
    try:
        results = [r for r in (fn(app.store, names) or []) if isinstance(r, dict)]
    except Exception as e:
        app.flash(f"Could not look those up right now ({type(e).__name__}). Check your connection and try again.", "warn")
        return redirect("/companies")
    if app.scheduler and any(r.get("status") == "added" for r in results):
        app.scheduler.run_now("watch")
    shown = [view.ImportResult(str(r.get("name") or ""), str(r.get("status") or ""), tuple(str(b) for b in (r.get("boards") or [])))
             for r in results[:200]]
    added = sum(1 for r in results if r.get("status") == "added")
    ctx = app._ctx(req.path)
    return Resp(200, view.render_import(ctx, shown, added, len(results)), headers=_NO_STORE)


ROUTES = [
    ("GET", "/companies", companies_page),
    ("POST", "/leads/add", leads_add),
    ("POST", "/companies/import", companies_import),
    ("POST", re.compile(r"/companies/([a-z]+)"), company_action),
]
