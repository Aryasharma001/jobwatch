"""One module per area (dashboard, jobs, needs, applications, companies, profile, settings, onboarding, search, sessions): HTTP
in, HTTP out.

An area module exposes `ROUTES: list[(method, pattern, fn(app, req, *groups))]`; `register` adds them before App._routes (the
JSON/SSE API, static files and the dev gallery). Handlers build a view-model from `app` (store, engine,
journey, status) and return `Resp(200, views.<area>.render(ctx, vm))`; they never format HTML themselves.
"""
from __future__ import annotations

import importlib
from typing import Any

AREAS = ("today", "setup", "matches", "dashboard", "jobs", "needs", "applications", "companies", "profile", "settings",
         "onboarding", "search", "ext", "overnight", "sessions", "ai", "ai_answers")


def register(app: Any) -> None:
    for name in AREAS:
        try:
            mod = importlib.import_module(f"{__name__}.{name}")
        except ModuleNotFoundError as e:
            if e.name != f"{__name__}.{name}":      # a real import error inside an existing module must not be hidden
                raise
            continue
        app.add_routes(getattr(mod, "ROUTES", []))
