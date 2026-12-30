"""The browser-extension bridge, /api/ext/*: JSON only, bearer-token auth, pinned extension Origin, no cookies, no CSRF token.

server.py hands every /api/ext request to `serve` before the CSRF/form handling. ROUTES stays empty on purpose: these endpoints
must never be reachable through the app router, where the UI's CSRF token (not the extension's bearer token) is the guard.

Assisted apply: when you press Assisted apply on a jobwatch page, the extension asks for that job (GET /api/ext/job), opens it in
a new tab next to the page, asks what to type into its form (POST /api/ext/plan) and reports what happened (POST /api/ext/result).
It never presses Submit, and no answer here ever allows it to.
"""
from __future__ import annotations

import json
import re
from typing import Any, Callable, Dict, Optional, Tuple

from ... import diagnostics, engine, guards
from ...apply.answers import answers_for_job
from ...ext import VERSION, files, health, outcome, pairing
from ...ext import learn as ext_learn
from ...ext import plan as ext_plan
from ...ext import queue as ext_queue
from ...ext import reasons as ext_reasons
from ...ext.guard import State, client_key, state_for
from ...models import Profile
from ..routing import Resp

MAX_EXT_BODY = 256 * 1024
ALLOW_METHODS = "GET, POST, OPTIONS"
ALLOW_HEADERS = "Authorization, Content-Type"
_JOB_ID = re.compile(r"[1-9][0-9]{0,14}")

ROUTES: list = []


def _json(obj: Any, status: int = 200, headers: Optional[Dict[str, str]] = None) -> Resp:
    return Resp(status, json.dumps(obj), "application/json; charset=utf-8", dict(headers or {}))


def _err(status: int, msg: str) -> Resp:
    return _json({"error": msg}, status)


def _answers() -> Dict[str, Any]:
    try:
        a = engine.apply_api().load_answers() or {}
    except Exception:
        return {}
    return a if isinstance(a, dict) else {}


def _job(app: Any, job_id: Any) -> Optional[Dict[str, Any]]:
    if isinstance(job_id, bool) or not isinstance(job_id, int) or job_id <= 0:
        return None
    return app.store.get_job(job_id)


# --------------------------------------------------------------------------------------------------------------- handlers
def ping(app: Any, st: State, req: "_ExtReq") -> Resp:
    beat = health.clean_beat(req.query)
    if beat is None:
        return _err(400, "phase must be idle, permission, running or paused, host a site name and job a job number")
    st.heartbeat(app.store, beat or None)
    if beat.get("phase") == "running" and beat.get("host"):
        health.clear_need_access(app.store, beat["host"])
    return _json({"ok": True, "version": VERSION, "paired": True})


def job(app: Any, st: State, req: "_ExtReq") -> Resp:
    """The job you pressed Assisted apply on: what the extension opens (apply_url, else url) and names in its popup."""
    st.heartbeat(app.store)
    raw = req.q("id")
    found = _job(app, int(raw)) if _JOB_ID.fullmatch(raw) else None
    if found is None:
        return _err(404, "unknown job")
    return _json({"id": found["id"], "title": str(found.get("title") or ""), "company": str(found.get("company") or ""),
                  "url": str(found.get("url") or ""), "apply_url": ext_queue.offer_url(found)})


def plan(app: Any, st: State, req: "_ExtReq") -> Resp:
    found = _job(app, req.json.get("job_id"))
    if found is None:
        return _err(404, "unknown job_id")
    answers = answers_for_job(_answers(), found)
    again = guards.recheck(found, Profile(), answers, st.clock(), live=False)
    try:
        response = (ext_plan.build(found, req.json, answers) if again.ok else
                    {"fills": [], "missing": [], "verdict": "alert", "submit_allowed": False, "reason": again.reason})
    except ext_plan.BadPlan as e:
        return _err(400, str(e))
    ext_reasons.observe(st, found, req.json, response, "")
    return _json(response)


def resume(app: Any, st: State, req: "_ExtReq") -> Resp:
    which = req.q("kind") or "resume"
    if which not in files.KEYS:
        return _err(400, "kind must be resume or cover_letter")
    try:
        job = _job(app, int(req.q("job_id")))
    except (ValueError, OverflowError):
        job = None
    answers = answers_for_job(_answers(), job) if job is not None else _answers()
    why = files.problem(answers, which)
    data = None if why else files.payload(answers, which)
    if data is None:
        return _err(400, why or "the file could not be read")
    return _json(data)


def result(app: Any, st: State, req: "_ExtReq") -> Resp:
    found = _job(app, req.json.get("job_id"))
    if found is None:
        return _err(404, "unknown job_id")
    try:
        res = outcome.record(app.store, st, found, req.json.get("stage"), req.json.get("note"), req.json.get("detail"),
                             {"text": req.json.get("confirmation_text"), "url": req.json.get("final_url")})
    except outcome.BadRequest as e:
        return _err(400, str(e))
    if req.json.get("stage") == "opened":
        health.clear_need_access(app.store, ext_queue.host(ext_queue.offer_url(found)))
    return _json(res)


def learn(app: Any, st: State, req: "_ExtReq") -> Resp:
    job = _job(app, req.json.get("job_id"))
    if job is None:
        return _err(404, "unknown job_id")
    try:
        found, skipped = ext_learn.candidates(job, req.json, _answers())
    except ext_plan.BadPlan as e:
        return _err(400, str(e))
    add = getattr(engine.apply_api(), "add_pending", None)
    queued = add(found) if add is not None and found else 0
    if queued:
        app.plan_cache.clear()
    return _json({"queued": queued, "skipped": sum(skipped.values()) + len(found) - queued})


def harvest(app: Any, st: State, req: "_ExtReq") -> Resp:
    for k in ("engine", "query"):
        if not isinstance(req.json.get(k, ""), str) or len(req.json.get(k, "")) > 500:
            return _err(400, f"{k} must be a short string")
    add_leads = st.add_leads or getattr(engine, "add_leads", None)
    if add_leads is None:
        return _err(503, "adding leads is not available in this install")
    add_web_finds = getattr(st, "add_web_finds", None) or getattr(engine, "add_web_finds", None)
    try:
        profile = engine.load_profile() if engine.profile_exists() else Profile()
        return _json(outcome.harvest(app.store, req.json, add_leads, profile, add_web_finds))
    except outcome.BadRequest as e:
        return _err(400, str(e))


def pair(app: Any, st: State, req: "_ExtReq") -> Resp:
    origin = req.origin
    if not pairing.EXT_ORIGIN_RE.fullmatch(origin):
        return _err(403, "pairing is only possible from the browser extension")
    token = pairing.redeem(app.store, req.json.get("code"), origin, clock=st.clock)
    if token is None:
        st.failed(req.client)
        return _err(401, "that pairing code is wrong or has expired: make a new one in jobwatch")
    st.heartbeat(app.store)
    return _json({"token": token, "version": VERSION, "origin_pinned": origin})


EXT_ROUTES: Dict[str, Tuple[str, Callable[..., Resp]]] = {
    "/api/ext/pair": ("POST", pair), "/api/ext/ping": ("GET", ping), "/api/ext/job": ("GET", job),
    "/api/ext/plan": ("POST", plan), "/api/ext/resume": ("GET", resume), "/api/ext/result": ("POST", result),
    "/api/ext/harvest": ("POST", harvest), "/api/ext/learn": ("POST", learn)}


# ------------------------------------------------------------------------------------------------------------------ gate
class _ExtReq:
    def __init__(self, query: dict, origin: str, client: str, alive: Callable[[], bool]):
        self.query, self.origin, self.client, self.alive = query, origin, client, alive
        self.json: Dict[str, Any] = {}

    def q(self, name: str, default: str = "") -> str:
        v = self.query.get(name)
        return v[0] if v else default


def _bearer(headers: Any) -> str:
    v = str(headers.get("Authorization") or "")
    return v[7:].strip() if v[:7].lower() == "bearer " else ""


def _read_json(headers: Any, rfile: Any) -> Tuple[Optional[Dict[str, Any]], Optional[Resp]]:
    if str(headers.get("Content-Type") or "").split(";")[0].strip().lower() != "application/json":
        return None, _err(415, "Content-Type must be application/json")
    if headers.get("Transfer-Encoding"):
        return None, _err(411, "send a Content-Length")
    try:
        n = int(headers.get("Content-Length") or 0)
    except ValueError:
        return None, _err(400, "bad Content-Length")
    if n < 0:
        return None, _err(400, "bad Content-Length")
    if n > MAX_EXT_BODY:
        return None, _err(413, "request body too large")
    try:
        body = json.loads(rfile.read(n).decode("utf-8")) if n else None
    except (ValueError, UnicodeDecodeError):
        body = None
    if not isinstance(body, dict):
        return None, _err(400, "the body must be a JSON object")
    return body, None


def _preflight(path: str, cors: str, headers: Any) -> Resp:
    if path not in EXT_ROUTES or not cors:
        return _json({"error": "origin not allowed"}, 403)
    h = {"Access-Control-Allow-Methods": ALLOW_METHODS, "Access-Control-Allow-Headers": ALLOW_HEADERS,
         "Access-Control-Max-Age": "600"}
    if str(headers.get("Access-Control-Request-Private-Network") or "").lower() == "true":
        h["Access-Control-Allow-Private-Network"] = "true"
    return Resp(204, b"", "text/plain", h)


def _dispatch(app: Any, st: State, method: str, path: str, query: dict, headers: Any, rfile: Any, client: str, origin: str,
              alive: Callable[[], bool]) -> Resp:
    route = EXT_ROUTES.get(path)
    wait = st.admit(client)
    if wait is not None:
        return _json({"error": "too many requests: wait a moment"}, 429, {"Retry-After": str(wait)})
    if route is None:
        return _err(404, "unknown endpoint")
    if method != route[0]:
        return _json({"error": "method not allowed"}, 405, {"Allow": route[0] + ", OPTIONS"})
    req = _ExtReq(query, origin, client, alive)
    if path != "/api/ext/pair":
        pinned = pairing.pinned_origin(app.store)
        if origin and pinned and origin != pinned:
            return _err(403, "origin not allowed")
        token = _bearer(headers)
        if not token:
            return _err(401, "missing bearer token")
        if not pairing.check_token(app.store, token):
            st.failed(client)
            return _err(401, "invalid token: pair the extension again")
    if method == "POST":
        body, bad = _read_json(headers, rfile)
        if bad is not None:
            return bad
        req.json = body or {}
    return route[1](app, st, req)


def serve(app: Any, method: str, path: str, query: dict, headers: Any, rfile: Any, client_address: Tuple[Any, ...],
          alive: Callable[[], bool] = lambda: True) -> Resp:
    """Answer one /api/ext request (the Host header was already checked by the server)."""
    st = state_for(app)
    origin = str(headers.get("Origin") or "")
    client = client_key(client_address, origin)
    if path == "/api/ext/pair":
        cors = origin if pairing.EXT_ORIGIN_RE.fullmatch(origin) else ""
    else:
        pinned = pairing.pinned_origin(app.store)
        cors = origin if origin and pinned and origin == pinned else ""
    try:
        if method == "OPTIONS":
            resp = _preflight(path, cors, headers)
        else:
            resp = _dispatch(app, st, method, path, query, headers, rfile, client, origin, alive)
    except Exception as e:
        diagnostics.log_exception("ext", e)
        try:
            app.store.log_event("error", f"ext: {type(e).__name__}")
        except Exception:
            pass
        resp = _err(500, "internal error")
    resp.headers["Cache-Control"] = "no-store"
    resp.headers["Vary"] = "Origin"
    if cors:
        resp.headers["Access-Control-Allow-Origin"] = cors
    return resp
