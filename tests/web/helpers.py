"""Shared test scaffolding for the web agent's tests: temp home, fake sources/matching/apply, tiny HTTP client."""
from __future__ import annotations

import http.client
import os
import re
import shutil
import tempfile
import threading
import unittest
from unittest import mock
import urllib.error
import urllib.parse
import urllib.request
from types import SimpleNamespace

os.environ.setdefault("JOBWATCH_NO_OS_NOTIFY", "1")

from jobwatch import engine, notify  # noqa: E402
from jobwatch.models import Company, Fit, Job, Profile  # noqa: E402

HOSTILE = '<script>alert(1)</script>'


def mk_job(i, title, source="greenhouse", token="acme", company="Acme Corp", location="Bengaluru, India", remote=False, desc=None):
    return Job(source=source, company=company, token=token, id=str(i), title=title, location=location,
               url=f"https://example.com/{token}/{i}", apply_url=f"https://example.com/{token}/{i}/apply",
               posted="2026-12-10", remote=remote, description=desc)


class FakeMatching:
    """Tier from title keywords. 'NEEDDESC' needs a description: with '5+ years' in it the job becomes 'other'."""

    def score(self, job, profile):
        t = job.title.lower()
        if "sales" in t:
            return Fit("excluded", 0)
        if "needdesc" in t:
            if job.description is None:
                return Fit("stretch", 40, needs_description=True)
            return Fit("other" if "5+ years" in job.description else "strong", 90 if "5+" not in job.description else 10)
        if "senior" in t:
            return Fit("other", 20, level="senior", reasons=["too senior for your experience"])
        if "platform" in t:
            return Fit("stretch", 55, families=["devops"], reasons=["level one step above"])
        return Fit("strong", 90, level="mid", families=["backend"], reasons=["backend role", "location matches"])


class FakeSources:
    def __init__(self):
        self.boards = {}            # (ats, token) -> list[Job] | Exception
        self.market = []            # list[Company]
        self.feed_jobs = []
        self.desc_calls = []
        self.fetch_calls = 0
        self.active = 0
        self.max_active = 0
        self.delay = 0.0
        self.detected = []
        self._lock = threading.Lock()

    def list_sources(self):
        return {"greenhouse": SimpleNamespace(name="greenhouse", applyable=True), "ashby": SimpleNamespace(name="ashby", applyable=True),
                "lever": SimpleNamespace(name="lever", applyable=False), "remoteok": SimpleNamespace(name="remoteok", applyable=False)}

    def fetch_company(self, c):
        with self._lock:
            self.fetch_calls += 1
            self.active += 1
            self.max_active = max(self.max_active, self.active)
        try:
            if self.delay:
                import time
                time.sleep(self.delay)
            v = self.boards.get((c.ats, c.token), [])
            if isinstance(v, Exception):
                raise v
            return list(v)
        finally:
            with self._lock:
                self.active -= 1

    def get_description(self, job):
        self.desc_calls.append(job.key)
        return job.description or "Requires 5+ years of experience." if "OLD" in job.title else "Great role, 2 years."

    def detect(self, text):
        return list(self.detected)

    def market_companies(self):
        return list(self.market)

    def fetch_market_feeds(self, profile, on_error=None):
        return list(self.feed_jobs)


class FakeApply:
    def __init__(self):
        self.answers = {"rules": [], "resume_path": ""}
        self.missing = []           # questions returned by build_plan
        self.result = ("FILLED", "form filled")
        self.runs = []
        self.rules_added = []
        self.plan_calls = 0

    def load_answers(self):
        return {k: (list(v) if isinstance(v, list) else v) for k, v in self.answers.items()}

    def save_answers(self, a):
        self.answers = dict(a)

    def add_rule(self, match, answer, kind_hint=None, options=None, exact=False):
        self.rules_added.append((match, answer, kind_hint))
        self.answers.setdefault("rules", []).append(dict({"match": match, "answer": answer}, **({"exact": True} if exact else {})))

    def add_pending(self, candidates):
        pending, rules = self.answers.setdefault("pending_rules", []), self.answers.setdefault("rules", [])
        sig = lambda c: (c.get("match"), c.get("kind"), tuple(c.get("options") or ()))  # noqa: E731
        seen, ruled, taken = {sig(c) for c in pending}, {sig(r) for r in rules}, 0
        for c in candidates:
            if sig(c) in seen or (not c.get("pending") and sig(c) in ruled):
                continue
            seen.add(sig(c))
            (pending if c.get("pending") else rules).append({k: v for k, v in c.items() if k != "pending"})
            taken += 1
        return taken

    def resolve_pending(self, index, approve):
        pending = self.answers.get("pending_rules") or []
        if not 0 <= index < len(pending):
            return False
        c = pending.pop(index)
        if approve:
            self.answers.setdefault("rules", []).append({"match": c["match"], "answer": c["answer"], "kind": c.get("kind")})
        return True

    def build_plan(self, job, answers):
        self.plan_calls += 1
        return SimpleNamespace(fills=[], missing=list(self.missing), questions=list(self.missing))

    def run_apply(self, job, answers, *, auto_submit, on_event=lambda l, m: None, headless=False):
        self.runs.append({"job_id": job["id"], "auto_submit": auto_submit, "rules": list(answers.get("rules") or [])})
        on_event("info", "filling")
        return self.result


class Q:
    def __init__(self, label, kind="text", options=None, required=True):
        self.label, self.kind, self.options, self.required, self.name = label, kind, options or [], required, label


def _wait_idle(seconds: float) -> None:
    runner = getattr(engine, "APPLY", None)
    if runner is not None and hasattr(runner, "wait_idle"):
        runner.wait_idle(seconds)


class Base(unittest.TestCase):
    """Temp JOBWATCH_HOME + real Store + fakes patched into the engine's lazy accessors."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="jobwatch-test-")
        self._old_home = os.environ.get("JOBWATCH_HOME")
        os.environ["JOBWATCH_HOME"] = self.tmp
        notify.OS_ENABLED = False
        notify.clear_feed()
        from jobwatch.db import Store
        self.store = Store()
        self.src, self.apply, self.match = FakeSources(), FakeApply(), FakeMatching()
        self._saved = (engine.sources, engine.matching, engine.apply_api)
        engine.sources, engine.matching, engine.apply_api = (lambda: self.src), (lambda: self.match), (lambda: self.apply)
        if hasattr(engine, "browser_missing"):
            browser = mock.patch.object(engine, "browser_missing", return_value=False)
            browser.start()
            self.addCleanup(browser.stop)
        if hasattr(engine, "setup_gap"):
            setup = mock.patch.object(engine, "setup_gap", lambda store, profile, answers=None: [])    # Setup's gate
            setup.start()
            self.addCleanup(setup.stop)
        _wait_idle(5)

    def tearDown(self):
        _wait_idle(10)
        engine.sources, engine.matching, engine.apply_api = self._saved
        try:
            self.store.close()
        except Exception:
            pass
        if self._old_home is None:
            os.environ.pop("JOBWATCH_HOME", None)
        else:
            os.environ["JOBWATCH_HOME"] = self._old_home
        shutil.rmtree(self.tmp, ignore_errors=True)

    def complete_setup(self):
        """Every fact Setup asks for (web/routes/_mvp.setup_missing is then empty)."""
        resume = os.path.join(self.tmp, "resume-test.pdf")
        with open(resume, "wb") as f:
            f.write(b"%PDF-1.4 test resume\n")
        self.apply.answers.update(first_name="Test", last_name="User", email="test@example.com", phone="+1 555 0100",
                                  resume_path=resume, authorized_to_work=True, needs_sponsorship=False, notice_days="30",
                                  current_ctc="18 LPA", expected_ctc="24 LPA", willing_to_relocate=True,
                                  available_from="2027-02-01", willing_onsite=True)
        from jobwatch.web.routes import _mvp
        p = engine.load_profile()
        if not (p.families or p.current_title):
            p.current_title = "Backend Engineer"
        _mvp.set_stack_words(self.store, p, ["Go", "Postgres", "Kafka"])
        engine.save_profile(p)

    def add_job(self, i, title, **kw):
        j = mk_job(i, title, **kw)
        fit = self.match.score(j, Profile())
        ids = self.store.upsert_jobs([j], [fit])
        return ids[0]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


class WebBase(Base):
    def setUp(self):
        super().setUp()
        from jobwatch.web.server import App, make_server
        engine.save_profile(Profile(current_title="Engineer"))
        self.app = App(self.store, scheduler=None)
        self.srv = make_server(self.app, 0)
        self.port = self.srv.server_address[1]
        self.thread = threading.Thread(target=self.srv.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
        self.thread.start()
        self.opener = urllib.request.build_opener(_NoRedirect)

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        super().tearDown()

    def url(self, path):
        return f"http://127.0.0.1:{self.port}{path}"

    def get(self, path):
        return self._do(urllib.request.Request(self.url(path)))

    def post(self, path, data=None, token=True, extra=None):
        d = dict(data or {})
        if token is True:
            d["csrf"] = self.app.token
        elif token:
            d["csrf"] = token
        body = urllib.parse.urlencode(d, doseq=True).encode()
        return self._do(urllib.request.Request(self.url(path), data=body, headers=extra or {}))

    def _do(self, req):
        try:
            with self.opener.open(req, timeout=20) as r:
                return r.status, dict(r.headers), r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            return e.code, dict(e.headers), e.read().decode("utf-8", "replace")

    def raw(self, path, host=None, method="GET"):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        c.putrequest(method, path, skip_host=True)
        c.putheader("Host", host or f"127.0.0.1:{self.port}")
        c.endheaders()
        r = c.getresponse()
        body = r.read().decode("utf-8", "replace")
        c.close()
        return r.status, body

    def page_flash(self):
        """Fetch the dashboard-agnostic flash line (it is shown once on the next HTML page)."""
        s, _, body = self.get("/settings")
        m = re.search(r'<div class="flash flash--[a-z]+" role="status">.*?<p class="flash__text">(.*?)</p>', body, re.S)
        return m.group(1) if m else ""
