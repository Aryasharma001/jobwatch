"""Companies: GET /companies, POST /companies/<action> (add, market, enable, disable, remove), POST /leads/add, POST /companies/import.

The leads and import handlers render their result page directly (200); every other POST flashes and redirects to `next`.
The web layer never fetches anything itself: lookups go through the engine, which refuses off-limits sites.
"""
from __future__ import annotations

import re
from typing import Any, List

from ... import engine, sessions
from ..routing import Req, Resp, redirect, safe_next
from ..views import companies as view

MAX_LEADS = view.MAX_PASTE
_NO_STORE = {"Cache-Control": "no-store"}


def _int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def companies_page(app: Any, req: Req) -> Resp:
    comps = [c.asdict() if hasattr(c, "asdict") else dict(c) for c in app.store.list_companies(enabled_only=False)]
    rows = tuple(view.CompanyRow(str(c.get("name") or ""), str(c.get("ats") or ""), str(c.get("token") or ""), bool(c.get("enabled", True)))
                 for c in comps if c.get("tier", "watch") == "watch")
    vm = view.CompaniesVM(rows, app.market_registry_size(), bool(app.store.get_setting("market_enabled", True)))
    return Resp(200, view.render(app._ctx(req.path), vm), headers=_NO_STORE)


def company_action(app: Any, req: Req, action: str) -> Resp:
    nxt = safe_next(req.f("next", "/companies"))
    if action == "add":
        text = req.f("text").strip()[:300]
        if not text:
            app.flash("Type a company name or paste its careers page link.", "warn")
            return redirect(nxt)
        try:
            found = list(engine.sources().detect(text) or [])
        except Exception as e:
            app.flash(f"Could not look that up right now ({type(e).__name__}). Check your connection and try again.", "warn")
            return redirect(nxt)
        if not found:
            app.flash("No public job board found for that. Try pasting the link to the company's careers page.", "warn")
            return redirect(nxt)
        for c in found:
            c.tier, c.enabled = "watch", True
            app.store.add_company(c)
        if app.scheduler:
            app.scheduler.run_now("watch")
        app.flash("Added: " + ", ".join(f"{c.name} ({c.ats})" for c in found) + ". Checking it now (the first scan is stored quietly).", "ok")
        return redirect(nxt)
    if action == "market":
        on = req.f("enabled") == "1"
        app.store.set_setting("market_enabled", on)
        app.flash("Market sweep is ON." if on else "Market sweep is OFF.", "ok")
        return redirect(nxt)
    ats, token = req.f("ats"), req.f("token")
    if action in ("enable", "disable"):
        app.store.set_company_enabled(ats, token, action == "enable")
        app.flash("Updated.")
    elif action == "remove":
        app.store.remove_company(ats, token)
        app.flash("Removed from your watchlist.")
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
    app.plan_cache.clear()
    shown: List[view.LeadResult] = []
    for r in results[:200]:
        jobs = tuple(view.LeadJob(_int(j.get("id")), str(j.get("title") or ""), str(j.get("company") or ""), str(j.get("tier") or ""),
                                  j.get("score"), str(j.get("verdict") or "")) for j in (r.get("jobs") or [])[:10] if isinstance(j, dict))
        site, msg = str(r.get("site") or ""), str(r.get("message") or "")
        hint = sessions.SIGN_IN_HINT.format(label=site) if site and r.get("status") == "off_limits" else ""
        hint = hint if hint and hint in msg else ""
        shown.append(view.LeadResult(str(r.get("lead") or ""), str(r.get("status") or ""),
                                     " ".join(msg.replace(hint, " ").split()) if hint else msg, site, jobs, hint))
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
        app.flash("Bulk import is not available in this install.", "warn")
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
