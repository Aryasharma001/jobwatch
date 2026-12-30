"""Old addresses a person may have bookmarked: /matches, /today and /jobs (its filters kept) now open the Jobs page at "/"."""
from __future__ import annotations

from typing import Any
from urllib.parse import urlencode

from ..routing import Req, Resp, redirect


def to_jobs(app: Any, req: Req) -> Resp:
    query = urlencode([(k, v) for k, vs in (req.query or {}).items() for v in vs]) if req.path == "/jobs" else ""
    return redirect("/" + ("?" + query if query else ""))


ROUTES = [("GET", path, to_jobs) for path in ("/matches", "/today", "/jobs")]
