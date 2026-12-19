"""Smoke test against the REAL core/sources/apply modules. Network and the browser are patched out; nothing leaves the machine."""
from __future__ import annotations

import json
import os
import shutil
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from unittest import mock

os.environ.setdefault("JOBWATCH_NO_OS_NOTIFY", "1")

try:
    from jobwatch import engine, notify, paths, sources
    from jobwatch.apply import answers as real_answers
    from jobwatch.apply import resolver, runner
    from jobwatch.apply.forms import Question
    from jobwatch.db import Store
    from jobwatch.matching import score
    from jobwatch.models import Company, Job, Profile
    from jobwatch.web.server import App, make_server
    MISSING = ""
except ImportError as e:   # pragma: no cover
    MISSING = str(e)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def job(i, title, location="Bengaluru, India", token="acme", company="Acme Corp"):
    return Job(source="greenhouse", company=company, token=token, id=str(i), title=title, location=location,
               url=f"https://example.com/{token}/{i}", apply_url=f"https://example.com/{token}/{i}", posted="2026-12-10",
               description="We need someone with 2 years of experience in Python." if "Backend" in title else None)


@unittest.skipIf(MISSING, f"real modules missing: {MISSING}")
class RealModulesSmoke(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="jobwatch-int-")
        self._old = os.environ.get("JOBWATCH_HOME")
        os.environ["JOBWATCH_HOME"] = self.tmp
        notify.OS_ENABLED = False
        notify.clear_feed()
        self.store = Store()
        self.profile = Profile(yoe=2, families=["backend"], locations=["India"], auto_apply=True, auto_submit=False)
        engine.save_profile(self.profile)
        self.boards = {"acme": [job(1, "Backend Engineer")]}
        self.runs = []
        self.patches = [
            mock.patch.object(sources, "fetch_company", lambda c: list(self.boards.get(c.token, []))),
            mock.patch.object(sources, "get_description", lambda j: "2 years of experience"),
            mock.patch.object(sources, "market_companies", lambda: []),
            mock.patch.object(sources, "fetch_market_feeds", lambda p, on_error=None: []),
            mock.patch.object(resolver, "read_form", lambda j: [Question("Notice period (days)", True, "text", "notice")]),
            mock.patch.object(runner, "run_apply", self._run_apply),
            mock.patch.object(engine, "browser_missing", return_value=False),
        ]
        for p in self.patches:
            p.start()
        self.store.add_company(Company("Acme Corp", "greenhouse", "acme"))
        self.app = App(self.store, None)
        self.srv = make_server(self.app, 0)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True).start()
        self.opener = urllib.request.build_opener(_NoRedirect)

    def _run_apply(self, j, answers, *, auto_submit=False, on_event=lambda l, m: None, headless=False):
        plan = resolver.build_plan(j, answers)
        self.runs.append((j["id"], [f.label for f in plan.fills], [q.label for q in plan.missing]))
        return ("FILLED", "filled in test") if not plan.missing else ("NEEDS_HUMAN", "missing")

    def tearDown(self):
        engine.APPLY.wait_idle(10)
        self.srv.shutdown()
        self.srv.server_close()
        for p in self.patches:
            p.stop()
        self.store.close()
        if self._old is None:
            os.environ.pop("JOBWATCH_HOME", None)
        else:
            os.environ["JOBWATCH_HOME"] = self._old
        shutil.rmtree(self.tmp, ignore_errors=True)

    def req(self, path, data=None):
        if data is not None:
            data = dict(data, csrf=self.app.token)
        body = urllib.parse.urlencode(data, doseq=True).encode() if data is not None else None
        try:
            with self.opener.open(urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data=body), timeout=20) as r:
                return r.status, dict(r.headers), r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            return e.code, dict(e.headers), e.read().decode("utf-8", "replace")

    def test_end_to_end_flow(self):
        res = engine.run_watch_cycle(self.store, self.profile)           # baseline
        self.assertEqual((res.baselined, res.new), (1, 0))
        self.assertEqual(notify.alerts_since(0), [])
        self.boards["acme"] += [job(2, "Backend Developer"), job(3, "Staff Software Engineer", location="Berlin, Germany")]
        res = engine.run_watch_cycle(self.store, self.profile)
        engine.APPLY.wait_idle(15)
        self.assertEqual(res.new, 2)
        self.assertGreaterEqual(res.strong + res.stretch, 1, res.summary())
        new = self.store.list_jobs(q="Developer")[0]
        if new["tier"] == "strong":
            self.assertEqual(res.queued_apply, 1)
            self.assertEqual(self.store.get_job(new["id"])["app_status"], "NEEDS_HUMAN")   # notice period unknown
            _, _, body = self.req("/needs-you")
            self.assertIn("Notice period (days)", body)
            self.runs.clear()
            s, _, _ = self.req(f"/needs-you/{new['id']}", {"n": "1", "label_0": "Notice period (days)", "kind_0": "text",
                                                           "q_0": "30", "remember_0": "1"})
            self.assertEqual(s, 303)
            engine.APPLY.wait_idle(15)
            self.assertEqual(self.store.get_job(new["id"])["app_status"], "FILLED")
            self.assertEqual(self.runs[0][2], [])
            saved = real_answers.load_answers()["rules"]
            self.assertEqual([r["answer"] for r in saved], ["30"])
        for path in ["/", "/jobs", "/jobs?tier=all", "/jobs?tier=all&location=Bengaluru&family=backend&since=7&sort=newest",
                     "/jobs?remote=1&level=mid&source=greenhouse&company=Acme+Corp&q=backend", "/needs-you", "/applications",
                     "/applications.csv", "/companies", "/profile", "/settings", "/onboarding", f"/job/{new['id']}", "/api/status"]:
            status, _, body = self.req(path)
            self.assertEqual(status, 200, path)
        self.assertIn("Staff Software Engineer", self.req("/jobs?tier=all")[2])
        self.assertNotIn("Staff Software Engineer", self.req("/jobs")[2])
        self.assertTrue(json.loads(self.req("/api/status")[2])["counts"]["total"] >= 3)

    def test_profile_change_rescores_stored_jobs_with_real_matching(self):
        engine.run_watch_cycle(self.store, self.profile)
        self.boards["acme"] = [job(1, "Backend Engineer"), job(2, "Senior Backend Engineer")]
        engine.run_watch_cycle(self.store, self.profile)
        engine.APPLY.wait_idle(10)
        before = {j["title"]: j["tier"] for j in self.store.list_jobs()}
        self.req("/profile", {"yoe": "9", "families": ["backend"], "locations": "India", "auto_mode": "off"})
        import time
        for _ in range(100):
            after = {j["title"]: j["tier"] for j in self.store.list_jobs()}
            if after != before:
                break
            time.sleep(0.05)
        self.assertNotEqual(after, before)

    def test_company_actions_against_real_store(self):
        self.req("/companies/disable", {"ats": "greenhouse", "token": "acme"})
        self.assertEqual(self.store.list_companies(enabled_only=True), [])
        self.req("/companies/enable", {"ats": "greenhouse", "token": "acme"})
        self.assertEqual(len(self.store.list_companies(enabled_only=True)), 1)
        self.req("/companies/remove", {"ats": "greenhouse", "token": "acme"})
        self.assertEqual(self.store.list_companies(enabled_only=False), [])

    def test_market_registry_size_uses_real_function(self):
        self.assertIsInstance(sources.list_sources(), dict)
        self.assertEqual(self.req("/companies")[0], 200)


if __name__ == "__main__":
    unittest.main()
