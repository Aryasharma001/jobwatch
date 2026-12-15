"""Search area: GET /search (link-outs from engine.discovery_links) and POST /search/paste (engine.discover_text on the pasted
results page). HTTP in, HTTP out. A link is shown only when it is https on its engine's own host."""
from __future__ import annotations

import time
from datetime import datetime
from typing import Any, List, Mapping, Optional
from urllib.parse import urlsplit

from ... import engine
from ...discovery import boards
from ..routing import Req, Resp, redirect
from ..views import _discovery
from ..views import search as view
from . import _shared

NO_STORE = {"Cache-Control": "no-store"}
LAST_PASTE = "last_paste"


def _get(obj: Any, name: str) -> str:
    v = obj.get(name) if isinstance(obj, Mapping) else getattr(obj, name, "")
    return str(v or "")


def _count(v: Any) -> int:
    if isinstance(v, (list, tuple, set, frozenset)):
        return len(v)
    try:
        return max(0, int(v or 0))
    except (TypeError, ValueError):
        return 0


def on_engine_host(engine_key: str, url: str) -> bool:
    try:
        p = urlsplit(url)
    except ValueError:
        return False
    return p.scheme == "https" and p.hostname == view.ENGINE_HOSTS.get(engine_key) and not p.username and p.port is None


def links(raw: Any) -> List[view.SearchLink]:
    out = []
    for r in raw or ():
        lk = view.SearchLink(_get(r, "label"), _get(r, "engine"), _get(r, "ats_key"), _get(r, "window"), _get(r, "url"))
        if on_engine_host(lk.engine, lk.url):
            out.append(lk)
    return out


def paste_result(res: Mapping[str, Any], when: Optional[float] = None) -> view.PasteResult:
    """engine.discover_text's answer as the page shows it (lists or counts are both accepted for jobs, new and age_unknown)."""
    dead = tuple(view.DeadLink(_get(d, "url")[:500], _get(d, "company")[:200], _get(d, "title")[:300])
                 for d in (res.get("dead") or ())[:50] if isinstance(d, Mapping))
    stamp = datetime.fromtimestamp(time.time() if when is None else when).strftime("%H:%M")
    return view.PasteResult(when=stamp, found=_count(res.get("jobs")), new=_count(res.get("new")), dead=dead,
                            age_unknown=_count(res.get("age_unknown")), notes=tuple(str(n)[:300] for n in (res.get("notes") or ())[:20]))


def _profile() -> Any:
    try:
        return engine.load_profile() if engine.profile_exists() else None
    except Exception:
        return None


def board_query(profile: Any, req: Req) -> view.BoardQuery:
    """The panel's fields: from the query string once the form was used, else from the profile."""
    if "kw" not in req.query:
        d = boards.search_defaults(profile)
        return view.BoardQuery(d["keywords"], d["location"], d["remote"], boards.DEFAULT_WINDOW)
    age = req.q("age")
    return view.BoardQuery(boards.clean(req.q("kw")), boards.clean(req.q("loc")), req.q("remote") == "1",
                           age if age in boards.WINDOW_KEYS else boards.DEFAULT_WINDOW)


def board_links(q: view.BoardQuery) -> List[boards.BoardLink]:
    return [b for b in boards.board_links(q.keywords, q.location, q.remote, q.window) if boards.is_board_url(b.url)]


def search_page(app: Any, req: Req) -> Resp:
    st = _shared.discovery_status(app.store) or {}
    options = _shared.ats_options()
    allowed = [o.key for o in options]
    window = req.q("window") or str(st.get("window") or "week")
    window = window if window in _discovery.WINDOW_KEYS else "week"
    asked = [a for a in dict.fromkeys(req.query.get("ats") or []) if a in allowed]
    if "ats" in req.query or req.q("pick"):
        ats = asked
    else:
        saved = [str(a) for a in (st.get("ats") or ()) if str(a) in allowed]
        ats = saved or allowed
    fn = getattr(engine, "discovery_links", None)
    found: List[view.SearchLink] = []
    if fn is not None and ats:
        try:
            found = links(fn(app.store, _profile(), window=window, ats=list(ats)))
        except Exception:
            found = []
    query = board_query(_profile(), req)
    vm = view.SearchVM(available=fn is not None, window=window, ats=tuple(ats), options=options, links=tuple(found),
                       paired=bool(_shared.ext_status(app.store).get("paired")), result=_shared.peek(app, LAST_PASTE),
                       board_query=query, boards=tuple(board_links(query)))
    return Resp(200, view.render(app._ctx(req.path), vm), headers=NO_STORE)


def remember(app: Any, res: Mapping[str, Any]) -> view.PasteResult:
    r = paste_result(res)
    _shared.stash(app, LAST_PASTE, r)
    return r


def paste(app: Any, req: Req) -> Resp:
    text = req.f("results")[:view.MAX_RESULTS]
    if not text.strip():
        app.flash("Paste the copied results page first.", "warn")
        return redirect("/search#paste")
    fn = getattr(engine, "discover_text", None)
    if fn is None:
        app.flash("Checking pasted results is not available in this install.", "warn")
        return redirect("/search#paste")
    try:
        res = fn(app.store, _profile(), text)
    except Exception as e:
        app.flash("Could not check those results (%s)." % type(e).__name__, "warn")
        return redirect("/search#paste")
    r = remember(app, res if isinstance(res, Mapping) else {})
    if r.found:
        app.flash("Checked the pasted results: %d %s found, %d new." % (r.found, "job" if r.found == 1 else "jobs", r.new), "ok")
    else:
        app.flash("No job postings found in what you pasted. See the notes below.", "info")
    return redirect("/search#paste-result")


ROUTES = [
    ("GET", "/search", search_page),
    ("POST", "/search/paste", paste),
]
