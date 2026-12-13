"""Mock-data preview plumbing: scenarios, seeding through the normal Store/engine APIs, a stub scheduler, offline stubs.

Nothing here runs a sweep, applies to a job, opens a browser or touches the network: sources and the apply API are replaced by
stubs, the scheduler never runs anything, and `install_offline_guard()` makes any socket connection to a non-loopback address
fail. Used by scripts/ui_preview.py and by tests/web/test_preview.py.
"""
from __future__ import annotations

import os
import random
import socket
import sys
import time
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Callable, Iterator, Optional

HERE = Path(__file__).resolve().parent
for _p in (HERE.parent / "src", HERE):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import _mock_data as data  # noqa: E402
from jobwatch import engine, net, notify, paths  # noqa: E402
from jobwatch.models import Profile  # noqa: E402

SCENARIOS = ("full", "empty", "fresh")
SEED = 7
PREVIEW_EXT_ORIGIN = "chrome-extension://" + "abcdefghijklmnop" * 2
PREVIEW_QUEUE_KEY = "preview_auto_queue"       # the auto lane's numbers in the preview (nothing ever runs there)
PREVIEW_PASTE = {"jobs": 5, "new": 3, "age_unknown": 1,
                 "dead": [{"url": "https://boards.greenhouse.io/acmecorp/jobs/4410021", "company": "Acme Corp",
                           "title": "Backend Engineer, Payments"},
                          {"url": "https://jobs.lever.co/northwind-labs/0d5c2b7e", "company": "Northwind Labs <script>alert(1)</script>",
                           "title": "Platform Engineer"},
                          {"url": "https://example.com/careers/openings/123", "company": "", "title": ""}],
                 "notes": ["Acme Corp: found 1 matching posting(s) on Acme Corp's own boards",
                           "2 link(s) to sites jobwatch never fetches were skipped."]}
PREVIEW_RESUME_KEY = "preview_resume_suggestions"   # the full scenario's suggestions; absent = no resume set
PREVIEW_UNUSUAL_KEY = "preview_unusual_status"
PREVIEW_RESUME = [
    {"key": "rule:kafka", "label": "Years of experience with Kafka", "value_preview": "3 years", "confidence": 0.72,
     "evidence": "Built event pipelines on Kafka for 3 years at Acme Corp", "needs_confirmation": True},
    {"key": "degree", "label": "Highest degree", "value_preview": "B.Tech in Computer Science", "confidence": 0.6,
     "evidence": "B.Tech, Computer Science, Northwind Institute of Technology, 2019", "needs_confirmation": True},
    {"key": "current_company", "label": "Current employer", "value_preview": "Acme Corp", "confidence": 0.78,
     "evidence": "Software Engineer, Acme Corp (2021 to present)", "needs_confirmation": True},
    {"key": "rule:go", "label": "<script>alert(1)</script> years with Go", "value_preview": "2 years & <b>more</b>",
     "confidence": 0.81, "evidence": "Wrote Go services \"fast\" & <img src=x onerror=1> safe", "needs_confirmation": True}]
LOOPBACK = ("127.0.0.1", "::1", "localhost", "0.0.0.0", "")
_ABSENT = object()


class OfflineError(OSError):
    """Raised by every stubbed network entry point."""


# ------------------------------------------------------------------------------------------------ offline guard
def install_offline_guard() -> Callable[[], None]:
    """Make connections to anything but loopback (and unix sockets) raise OfflineError. Returns the function that undoes it."""
    import urllib.request
    orig = (socket.socket.connect, socket.socket.connect_ex, socket.getaddrinfo, urllib.request.getproxies)

    def allowed(addr) -> bool:
        if isinstance(addr, (str, bytes)):
            return True                                   # AF_UNIX path
        host = str(addr[0]) if addr else ""
        return host in LOOPBACK or host.startswith("127.")

    def connect(self, addr):
        if not allowed(addr):
            raise OfflineError("offline preview: outbound network is disabled")
        return orig[0](self, addr)

    def connect_ex(self, addr):
        if not allowed(addr):
            raise OfflineError("offline preview: outbound network is disabled")
        return orig[1](self, addr)

    def getaddrinfo(host, *a, **k):
        if host is not None and str(host) not in LOOPBACK and not str(host).startswith("127."):
            raise OfflineError("offline preview: name lookups are disabled")
        return orig[2](host, *a, **k)

    socket.socket.connect, socket.socket.connect_ex, socket.getaddrinfo = connect, connect_ex, getaddrinfo   # type: ignore
    urllib.request.getproxies = lambda: {}      # an environment proxy on loopback would otherwise carry requests out  # type: ignore

    def restore() -> None:
        socket.socket.connect, socket.socket.connect_ex, socket.getaddrinfo, urllib.request.getproxies = orig   # type: ignore
    return restore


# ----------------------------------------------------------------------------------------------------- stubs
class StubScheduler:
    """Reports a fixed status for the scenario; never starts a thread, never runs a watch cycle or a market sweep."""

    def __init__(self, scenario: str = "full"):
        self.scenario, self.kind, self.requested = scenario, "", []

    def start(self, run_immediately: bool = True) -> None:
        return None

    def stop(self, timeout: float = 5.0) -> None:
        return None

    def run_now(self, kind: str = "watch") -> None:
        self.requested.append(kind)            # remembered for tests; nothing runs

    def status(self) -> dict:
        now = time.time()
        st = {"state": "waiting", "what": "", "kind": "", "progress": None, "running": True, "started_at": now - 3600,
              "next_watch_at": now + 432, "next_market_at": now + 3300, "last_error": "", "server_time": now,
              "last_watch": None, "last_market": None}
        if self.scenario == "full":
            st["last_watch"] = {"summary": "Watchlist check: 15 companies, 412 jobs seen, 4 new (2 strong, 1 stretch)", "finished": now - 468}
            st["last_market"] = {"summary": "Market sweep: 312 companies, 9,840 jobs seen, 61 new (14 strong, 22 stretch)",
                                 "finished": now - 2100}
        elif self.scenario == "empty":
            st.update(state="checking", what="the whole market", kind="market", progress=[120, 312], next_market_at=None)
        else:
            st.update(running=False, state="idle", next_watch_at=None, next_market_at=None)
        return st


class PreviewSources:
    """Source registry facade without network: listing and the fictional registry work, every fetch is refused."""

    def __init__(self, registry):
        from jobwatch import sources as real
        self._real, self._registry = real, registry

    def list_sources(self):
        return self._real.list_sources()

    def market_companies(self):
        return list(self._registry)

    def detect(self, text):
        return []

    def resolve_company(self, name):
        return []

    def resolve_lead(self, lead, location=""):
        return []

    def fetch_market_feeds(self, profile, on_error=None):
        return []

    def fetch_company(self, c):
        raise OfflineError("preview: fetching is disabled")

    def get_description(self, job):
        raise OfflineError("preview: fetching is disabled")


class PreviewApply:
    """The real answers bank (a file in the preview home) with a build_plan/run_apply that never open a browser."""

    def __init__(self):
        from jobwatch.apply import answers
        self.load_answers, self.save_answers, self.add_rule = answers.load_answers, answers.save_answers, answers.add_rule
        self.default_answers, self.preflight = answers.default_answers, None

    def build_plan(self, job, answers):
        note = (job.get("app_note") or "").lower()
        qs = []
        if note.startswith("missing:") or "free-text" in note:
            qs = [SimpleNamespace(label="Expected salary (INR per year)", kind="text", options=[], required=True),
                  SimpleNamespace(label="Are you willing to travel?", kind="select", options=["Yes", "No", "Sometimes"], required=True)]
            if "free-text" in note:
                qs = [SimpleNamespace(label="Why do you want to work here?", kind="textarea", options=[], required=True)]
        return SimpleNamespace(fills=[], missing=qs, questions=qs)

    def run_apply(self, job, answers, *, auto_submit, on_event=lambda lvl, msg: None, headless=False):
        on_event("info", "preview: applying is switched off")
        return ("SKIPPED", "preview mode: nothing is ever submitted")


def preview_resume_suggestions(store) -> dict:
    items = store.get_setting(PREVIEW_RESUME_KEY)
    return {"has_resume": isinstance(items, list), "items": [dict(i) for i in items or []]}


def preview_accept_resume_suggestions(store, keys) -> str:
    items = store.get_setting(PREVIEW_RESUME_KEY) or []
    keep = [i for i in items if i["key"] not in set(keys)]
    store.set_setting(PREVIEW_RESUME_KEY, keep)
    n = len(items) - len(keep)
    return "Saved %d answer%s from your resume. jobwatch uses %s from the next application." % (
        n, "" if n == 1 else "s", "it" if n == 1 else "them")


def preview_unusual_status(store) -> dict:
    st = store.get_setting(PREVIEW_UNUSUAL_KEY)
    return dict(st) if isinstance(st, dict) else {"pending": 0, "fetched_last_sweep": 0}


PREVIEW_ENGINE = {"resume_suggestions": preview_resume_suggestions,
                  "accept_resume_suggestions": preview_accept_resume_suggestions, "unusual_status": preview_unusual_status}


@contextmanager
def preview_patches(registry=None) -> Iterator[None]:
    """Swap the engine's lazy accessors and the network preflight for offline stubs; restored on exit."""
    reg = registry if registry is not None else data.registry(random.Random(SEED))
    saved = (engine.sources, engine.apply_api, net.preflight, notify.OS_ENABLED, engine.queue_status)
    saved_extra = {name: getattr(engine, name, _ABSENT) for name in PREVIEW_ENGINE}
    real_queue_status = engine.queue_status

    def queue_status(store):
        q = real_queue_status(store)
        auto = store.get_setting(PREVIEW_QUEUE_KEY)
        return dict(q, auto=dict(q["auto"], **auto)) if isinstance(auto, dict) else q
    engine.sources, engine.apply_api, engine.queue_status = (lambda: PreviewSources(reg)), (lambda: PreviewApply()), queue_status
    net.preflight = lambda *a, **k: (True, "Preview mode: network checks are switched off.")   # type: ignore
    notify.OS_ENABLED = False
    for name, fn in PREVIEW_ENGINE.items():
        setattr(engine, name, fn)
    try:
        yield
    finally:
        engine.sources, engine.apply_api, net.preflight, notify.OS_ENABLED, engine.queue_status = saved
        for name, old in saved_extra.items():
            if old is _ABSENT:
                delattr(engine, name)
            else:
                setattr(engine, name, old)


# --------------------------------------------------------------------------------------------------- seeding
def _ago(now: datetime, minutes: float) -> str:
    return (now - timedelta(minutes=minutes)).isoformat(timespec="seconds")


def seed(store, scenario: str, rng: Optional[random.Random] = None) -> dict:
    """Fill the store (and the files under JOBWATCH_HOME) for a scenario; returns small counts for display and tests."""
    if scenario not in SCENARIOS:
        raise ValueError(f"unknown scenario {scenario!r}; choose one of {', '.join(SCENARIOS)}")
    rng = rng or random.Random(SEED)
    now = datetime.now()
    out = {"scenario": scenario, "jobs": 0, "applications": 0, "alerts": 0, "events": 0}
    notify.clear_feed()
    if scenario == "fresh":
        return out
    home = paths.home()
    resume = home / "resume-example.pdf"
    if scenario == "full":
        resume.write_bytes(b"%PDF-1.4 placeholder resume for the preview\n")
    engine.save_profile(Profile(yoe=4.5, families=["backend", "fullstack"], locations=["India", "Remote"], allow_remote=True,
                                current_title="Software Engineer", auto_apply=True, auto_submit=False, max_apply_per_day=10,
                                past_employers=["Acme Corp"], domains=["fintech", "ai_data"]))
    engine.apply_api().save_answers(dict(engine.apply_api().load_answers(), first_name="Jordan", last_name="Rivers",
                                         email="jordan.rivers@example.com", phone="+91 90000 00000", city="Bengaluru",
                                         country="India", notice_days="30", expected_ctc="INR 30 LPA", yoe=4.5,
                                         current_title="Software Engineer", authorized_to_work=True, needs_sponsorship=False,
                                         resume_path=str(resume) if scenario == "full" else ""))
    for c in data.watchlist(rng, 14 if scenario == "full" else 3):
        store.add_company(c)
    store.set_setting("welcome_seen", True)
    store.set_setting("market_enabled", True)
    if scenario == "empty":
        return out
    store.set_setting("first_sweep_done", True)
    store.set_setting("initial_apply_started", True)
    rows = data.build_rows(rng, now)
    counts = data.applications_plan(rows, rng)
    store.upsert_jobs([r.job for r in rows], [r.fit for r in rows])
    ids = {r.job.key: store.job_id_for_key(r.job.key) for r in rows}
    for r in rows:
        jid = ids[r.job.key]
        if r.state != "new":
            store.set_job_state(jid, r.state)
        if r.verdict[0]:
            store.set_verdict(jid, *r.verdict)
        if r.state == "applied_manually" and not r.history:
            r.history = [("SUBMITTED", "marked as applied by you", 60.0 * 24 * rng.randint(1, 20))]
        for status, note, _mins in r.history:
            store.set_application(jid, status, note)
    with store._tx() as db:                        # spread the timestamps so charts and "age" columns have a history
        for r in rows:
            jid = ids[r.job.key]
            first = _ago(now, r.age_days * 1440 + rng.randint(0, 600))
            db.execute("UPDATE jobs SET first_seen=?, last_seen=? WHERE id=?", (first, _ago(now, rng.randint(1, 600)), jid))
            apps = [x["id"] for x in db.execute("SELECT id FROM applications WHERE job_id=? ORDER BY id", (jid,))]
            for app_id, (_s, _n, mins) in zip(apps, r.history):
                db.execute("UPDATE applications SET time=? WHERE id=?", (_ago(now, mins), app_id))
    out.update(jobs=len(rows), applications=sum(counts.values()), by_status=counts)
    out["events"] = _seed_events(store, rng, now)
    out["alerts"] = _seed_alerts(rows, ids, now)
    _seed_bridge(store, now)
    cyc = engine.CycleResult(kind="watch", started=time.time() - 500, finished=time.time() - 468, companies=15, fetched=412, new=4,
                             strong=2, stretch=1)
    store.set_setting("last_cycle", dict(cyc.asdict(), summary=cyc.summary()))
    return out


def _seed_bridge(store, now: datetime) -> None:
    """Full scenario: a paired extension holding one waiting job, discovery on with a key and a last run, numbers in the auto lane,
    four resume suggestions waiting for an OK and jobs waiting for a description check."""
    from jobwatch.ext import pairing
    from jobwatch.ext import queue as ext_queue
    pairing.redeem(store, pairing.mint_code(store), PREVIEW_EXT_ORIGIN)
    waiting = sorted(store.needs_human_jobs(), key=engine.apply_order_key)
    for job in waiting:
        if ext_queue.add(store, job["id"]):
            break
    engine.save_discovery(store, enabled=True, brave_api_key="preview-placeholder-key", window="24h")
    store.set_setting("discovery_last", {"at": _ago(now, 42), "added": 6,
                                         "notes": ["search API query failed: preview mode, nothing is sent",
                                                   "Northwind Labs: found 2 matching posting(s) on Northwind Labs's own boards"]})
    store.set_setting(PREVIEW_QUEUE_KEY, {"queued": 4, "running": 1})
    store.set_setting(PREVIEW_RESUME_KEY, PREVIEW_RESUME)
    store.set_setting(PREVIEW_UNUSUAL_KEY, {"pending": 12, "fetched_last_sweep": 30})


def _seed_events(store, rng: random.Random, now: datetime) -> int:
    msgs = [("info", "Watchlist check: 15 companies, 412 jobs seen, 4 new (2 strong, 1 stretch)"),
            ("info", "Market sweep: 312 companies, 9,840 jobs seen, 61 new (14 strong, 22 stretch)"),
            ("warn", "greenhouse:acme-corp: HTTP 429, retrying later"), ("info", "applied: form filled, waiting for your click"),
            ("error", "web: KeyError"), ("info", data.HOSTILE[0]), ("warn", "company cooldown: skipped one job"),
            ("info", "settings saved")]
    for i in range(40):
        lvl, msg = msgs[i % len(msgs)]
        store.log_event(lvl, msg)
    with store._tx() as db:
        for (eid,) in db.execute("SELECT id FROM events ORDER BY id").fetchall():
            db.execute("UPDATE events SET time=? WHERE id=?", (_ago(now, max(1, 41 - eid) * rng.randint(3, 40)), eid))
    return 40


def _seed_alerts(rows, ids, now) -> int:
    top = sorted((r for r in rows if r.fit.tier == "strong"), key=lambda r: -r.fit.score)[:6]
    n = 0
    for i, r in enumerate(top):
        e = notify.push_alert(f"NEW STRONG MATCH: {r.job.company}", f"{r.job.title} ({r.job.location}). Open the posting and apply.",
                              loud=bool(i % 2 == 0), link=f"/job/{ids[r.job.key]}", job_id=ids[r.job.key])
        e["ts"] = now.timestamp() - (i + 1) * 1500
        n += 1
    for title, msg, kind in (("jobwatch test alert", "If you can hear this and see it, alerts work.", "test"),
                             ("More new jobs", "9 more new matches. Open jobwatch to see them.", "summary"),
                             (data.HOSTILE[0], data.HOSTILE[1], "job")):
        e = notify.push_alert(title, msg, False, "/jobs", kind=kind)
        e["ts"] = now.timestamp() - 4000 - n * 600
        n += 1
    return n


def build_app(scenario: str, home: Path):
    """(App, Store) for a scenario in `home`. The caller owns patches (preview_patches), the guard and JOBWATCH_HOME."""
    from jobwatch.db import Store
    from jobwatch.web.server import App
    os.environ["JOBWATCH_HOME"] = str(home)
    store = Store()
    seed(store, scenario)
    app = App(store, StubScheduler(scenario))
    app.network = (True, "Preview mode: no network checks.") if scenario == "full" else None
    if scenario == "full":
        from jobwatch.web.routes import search
        search.remember(app, PREVIEW_PASTE)
    return app, store
