"""The browser-extension bridge, /api/ext/*: JSON only, bearer-token auth, pinned extension Origin, no cookies, no CSRF token.

server.py hands every /api/ext request to `serve` before the CSRF/form handling. ROUTES stays empty on purpose: these endpoints
must never be reachable through the app router, where the UI's CSRF token (not the extension's bearer token) is the guard.
"""
from __future__ import annotations

import json
from datetime import datetime
from typing import Any, Callable, Dict, Optional, Tuple

from ... import diagnostics, engine, guards
from ...apply import runner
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
MAX_WAIT_S = 20
WAITS_FOR_YOU_REASON = "this job waits for you to finish it: check the form and click Submit yourself"
CAP_REASON = "today's application limit is reached: check the form and click Submit yourself"
PRACTICE_REASON = "practice mode is on: the form is filled and nothing is sent"
PROFILE_REASON = "jobwatch could not read your profile file, so it sends nothing by itself: check the form and click Submit yourself"
WINDOW_LOG = "Jobs waiting for the browser extension wait for the applying hours too: "
ALLOW_METHODS = "GET, POST, OPTIONS"
ALLOW_HEADERS = "Authorization, Content-Type"

ROUTES: list = []


def _json(obj: Any, status: int = 200, headers: Optional[Dict[str, str]] = None) -> Resp:
    return Resp(status, json.dumps(obj), "application/json; charset=utf-8", dict(headers or {}))


def _err(status: int, msg: str) -> Resp:
    return _json({"error": msg}, status)


def _mode() -> str:
    try:
        m = engine.auto_mode(engine.load_profile())
    except Exception:
        m = "off"
    return m if m in ("auto", "review") else "alert"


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
    if beat.get("job") and beat["job"] in ext_queue.list(app.store):
        st.renew(beat["job"])
    if beat.get("phase") == "running" and beat.get("host"):
        health.clear_need_access(app.store, beat["host"])
    return _json({"ok": True, "version": VERSION, "paired": True, "mode": _mode()})


def _taken(job: Dict[str, Any], final: bool = True) -> str:
    if job["id"] in engine.APPLY.live_ids():
        return "jobwatch's own browser is already working on this job"
    if job.get("state") == "dismissed":
        return "this job was marked not interested"
    if final and job.get("app_status") in ("SUBMITTED", "UNCONFIRMED"):
        return "this job was already applied to"
    return ""


def _set_aside(store: Any, job: Dict[str, Any]) -> None:
    """A queued job the extension cannot open leaves its queue (so it holds no place) and, when jobwatch sent it, waits in Needs you."""
    ext_queue.remove(store, job["id"])
    if job.get("app_status") == "QUEUED":
        store.set_application(job["id"], "NEEDS_HUMAN", "the extension cannot open this job's page: apply on the site itself",
                              via="extension")


_window_told = {"on": False}


def _window_hold(store: Any) -> str:
    """In Auto mode outside the applying hours: the hold text (engine.apply_window_text), logged once each time it starts; "" when
    jobs jobwatch routed to the extension may start. Never raises."""
    try:                            # Pause (engine.paused) holds them too, in every mode
        why = engine.pause_text(store) or (engine.apply_window_text(store) if _mode() == "auto" else "")
    except Exception:
        why = engine.WINDOW_CHECK_FAILED
    if why and not _window_told["on"]:
        try:
            store.log_event("info", WINDOW_LOG + why)
        except Exception:
            pass
    _window_told["on"] = bool(why)
    return why


def _offer(app: Any, st: State) -> Optional[Dict[str, Any]]:
    """The next job the extension may take: the first in its queue that is still open. A job jobwatch routed there (latest row
    QUEUED, not fill-only) waits while Auto mode's applying hours are closed (_window_hold); a job you sent yourself never does."""
    store = app.store
    closed: Optional[str] = None
    for jid in ext_queue.list(store):
        job = store.get_job(jid)
        if (not job or ext_queue.off_limits(job) or job.get("app_status") in ("SUBMITTED", "UNCONFIRMED")
                or job.get("state") in ("dismissed", "applied_manually")):
            ext_queue.remove(store, jid)
            continue
        url = ext_queue.offer_url(job)
        if not ext_queue.site_url(url) or ext_queue.off_limits_url(url):
            _set_aside(store, job)
            continue
        if job.get("app_status") == "QUEUED" and jid not in ext_queue.fill_only(store):
            closed = _window_hold(store) if closed is None else closed
            if closed:
                continue
        if not st.lease(jid):
            continue
        _verdict, why = runner.preflight(job)
        return {"id": jid, "url": url, "title": str(job.get("title") or ""), "company": str(job.get("company") or ""),
                "source": str(job.get("source") or ""), "reason": why or "you sent this job to the extension",
                "resume": files.checked_path(answers_for_job(_answers(), job)) is not None}
    return None


def next_job(app: Any, st: State, req: "_ExtReq") -> Resp:
    st.heartbeat(app.store)
    try:
        wait = min(MAX_WAIT_S, max(0, int(req.q("wait") or 0)))
    except ValueError:
        wait = 0
    deadline = st.clock() + wait
    for i in range(wait + 1):
        job = _offer(app, st)
        if job is not None:
            return _json({"job": job})
        if i == wait or st.clock() >= deadline or not req.alive():
            break
        st.sleep(1.0)
    return _json({"job": None})


def _cap_used_by_others(store: Any, job_id: int) -> bool:
    """Today's applications other than this job's own, and the unattended jobs running right now, already reach the daily cap."""
    today = datetime.now().strftime("%Y-%m-%d")
    counted = engine.cap_statuses()
    own = any(r.get("status") in counted and str(r.get("time") or "") >= today for r in store.application_history(job_id))
    running = int(engine.APPLY.status()["lanes"]["unattended"]["running"])
    return engine.applied_today(store) - int(own) + running >= engine.daily_cap(store)


def plan(app: Any, st: State, req: "_ExtReq") -> Resp:
    job = _job(app, req.json.get("job_id"))
    if job is None:
        return _err(404, "unknown job_id")
    why = _taken(job)
    if why:
        return _err(409, why)
    mode = _mode()
    answers = answers_for_job(_answers(), job)
    queued = job.get("app_status") == "QUEUED"
    try:
        profile = engine.load_profile(strict=queued) if engine.profile_exists() else Profile()
    except Exception:
        profile = None              # a job jobwatch routed is held, like in jobwatch's own lanes
    again = (guards.recheck(job, profile, answers, engine.clock(), store=app.store, auto=queued, live=False) if profile is not None
             else guards.Verdict(False, guards.CHECK_FAILED, PROFILE_REASON))
    try:
        response = (ext_plan.build(job, req.json, answers, mode, store=app.store) if again.ok else
                    {"fills": [], "missing": [], "verdict": "alert", "submit_allowed": False, "reason": again.reason})
    except ext_plan.BadPlan as e:
        return _err(400, str(e))
    hold = ""
    if response.get("submit_allowed") and (req.json.get("resumed") is True or
                                           (not queued and job["id"] in ext_queue.fill_only(app.store))):
        hold = WAITS_FOR_YOU_REASON
    elif response.get("submit_allowed") and queued and _cap_used_by_others(app.store, job["id"]):
        hold = CAP_REASON
    elif response.get("submit_allowed") and queued and engine.practice_on(app.store):
        hold = PRACTICE_REASON
    if hold:
        response.update(submit_allowed=False, reason="; ".join(r for r in (response.get("reason"), hold) if r))
    ext_reasons.observe(st, job, req.json, response, mode)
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
    job = _job(app, req.json.get("job_id"))
    if job is None:
        return _err(404, "unknown job_id")
    why = _taken(job, final=False)
    if why:
        return _err(409, why)
    sent_by_jobwatch = job.get("app_status") == "QUEUED"
    try:
        res = outcome.record(app.store, st, job, req.json.get("stage"), req.json.get("note"), req.json.get("confirmation"),
                             req.json.get("detail"),
                             {"text": req.json.get("confirmation_text"), "url": req.json.get("final_url")}, auto=_mode() == "auto")
    except outcome.BadRequest as e:
        return _err(400, str(e))
    hosts = req.json.get("hosts")
    if req.json.get("stage") == "needs_human" and isinstance(hosts, list):
        health.mark_need_access(app.store, hosts[:3], engine.clock())
    elif req.json.get("stage") == "opened":
        health.clear_need_access(app.store, ext_queue.host(ext_queue.offer_url(job)))
    if sent_by_jobwatch and req.json.get("stage") != "opened" and not res.get("ignored"):
        engine.ext_refill(app.store)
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
    try:
        profile = engine.load_profile() if engine.profile_exists() else Profile()
        return _json(outcome.harvest(app.store, req.json, add_leads, profile))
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
    "/api/ext/pair": ("POST", pair), "/api/ext/ping": ("GET", ping), "/api/ext/next": ("GET", next_job),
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
