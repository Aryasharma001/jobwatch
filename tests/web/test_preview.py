"""Mock-data preview (docs/UI_DESIGN.md section 10): scenarios, offline guard, page sweep, hostile strings, screenshot script parts.

Chrome is never run here: ui_shots is driven with a fake chrome executable that only writes the file named by --screenshot.
"""
from __future__ import annotations

import os
import random
import re
import shutil
import contextlib
import io
import socket
import stat
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import _mock  # noqa: E402
import _mock_data  # noqa: E402
import ui_preview  # noqa: E402
import ui_shots  # noqa: E402

from jobwatch import engine, notify  # noqa: E402
from jobwatch.web.server import make_server  # noqa: E402

from tests.web.netutil import fetch  # noqa: E402

ESC = "&lt;script&gt;alert(1)&lt;/script&gt;"
PAGES = ["/", "/welcome", "/start", "/onboarding", "/jobs", "/jobs?tier=all", "/jobs?tier=all&view=all", "/jobs?q=Engineer&page=2",
         "/needs-you", "/applications", "/applications?status=SUBMITTED", "/companies", "/profile", "/settings", "/applications.csv",
         "/api/status", "/api/alerts", "/api/journey"]


class Preview:
    """A scenario served in-process: temp home, preview patches, offline guard, real server on a free port."""

    def __init__(self, scenario):
        self.scenario = scenario

    def __enter__(self):
        self.old_home = os.environ.get("JOBWATCH_HOME")
        self.home = Path(tempfile.mkdtemp(prefix="jobwatch-prev-test-"))
        self.restore_net = _mock.install_offline_guard()
        self.patches = _mock.preview_patches()
        self.patches.__enter__()
        self.saved_engine = engine.APPLY.sleep
        self.app, self.store = _mock.build_app(self.scenario, self.home)
        self.srv = make_server(self.app, 0)
        self.port = self.srv.server_address[1]
        self.thread = threading.Thread(target=self.srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()
        return self

    def get(self, path):
        s, h, b = fetch(self.port, path)
        return s, h, b.decode("utf-8", "replace")

    def __exit__(self, *exc):
        self.srv.shutdown()
        self.srv.server_close()
        self.thread.join(5)
        self.store.close()
        self.patches.__exit__(None, None, None)
        self.restore_net()
        if self.old_home is None:
            os.environ.pop("JOBWATCH_HOME", None)
        else:
            os.environ["JOBWATCH_HOME"] = self.old_home
        notify.clear_feed()
        shutil.rmtree(self.home, ignore_errors=True)


class Scenarios(unittest.TestCase):
    def test_full_scenario_builds_the_rich_dataset(self):
        with Preview("full") as p:
            st = p.store.stats()
            self.assertGreaterEqual(st["total"], 200)
            for tier in ("strong", "stretch", "other"):
                self.assertGreater(st["by_tier"][tier], 20, tier)
            for status in ("QUEUED", "NEEDS_HUMAN", "FILLED", "SUBMITTED", "UNCONFIRMED", "ERROR", "NO_BROWSER", "SKIPPED"):
                self.assertGreater(st["applications_by_status"].get(status, 0), 0, status)
            jobs = p.store.list_jobs(tiers=["strong", "stretch", "other"], limit=1000)
            self.assertGreaterEqual(len({j["source"] for j in jobs}), 6)
            self.assertGreaterEqual(len({d for j in jobs for d in j["domains"]}), 8)
            self.assertEqual({j["apply_verdict"] for j in jobs} - {""}, {"auto", "assist", "alert"})
            self.assertEqual({j["state"] for j in jobs}, {"new", "seen", "saved", "applied_manually", "dismissed"})
            self.assertIn(100, {j["score"] for j in jobs})
            self.assertIn(0, {j["score"] for j in jobs})
            self.assertTrue(any(len(j["title"]) == 120 for j in jobs))
            self.assertTrue(any(not j["location"] for j in jobs))
            self.assertTrue(any(j["description"] is None for j in jobs))
            self.assertTrue(any("é" in j["title"] or "ü" in j["company"] for j in jobs))
            self.assertTrue(any(len(j["company"]) > 100 for j in jobs))
            old = time.strftime("%Y-%m-%d", time.localtime(time.time() - 30 * 86400))
            self.assertTrue(any(j["first_seen"][:10] < old for j in jobs), "jobs older than 30 days")
            self.assertTrue(any(j["first_seen"][:10] == time.strftime("%Y-%m-%d") for j in jobs), "jobs found today")
            self.assertTrue(any("<script>" in j["title"] for j in jobs))
            self.assertGreaterEqual(len(notify.alerts_since(0)), 8)
            self.assertGreaterEqual(len(p.store.recent_events(100)), 40)
            self.assertTrue(engine.profile_exists())
            self.assertTrue(all(i["ok"] for i in engine.setup_checklist()))
            self.assertGreaterEqual(p.store.stats()["applications_today"], 1)

    def test_every_needs_you_category_is_present(self):
        from jobwatch.web.views import needs as needs_view
        with Preview("full") as p:
            cats = {needs_view.needs_category(a["app_note"], (p.store.get_job(a["job_id"]) or {}).get("apply_reason"))
                    for a in p.store.list_applications(status="NEEDS_HUMAN")}
            self.assertEqual(cats, {"captcha", "code", "essay", "question", "other"})
            body = p.get("/needs-you")[2]
            for key in cats:
                self.assertIn(f'id="needs-{key}"', body)

    def test_data_is_deterministic(self):
        def snap():
            at = __import__("datetime").datetime(2026, 12, 13, 12, 0)
            rows = _mock_data.build_rows(random.Random(7), at)
            _mock_data.applications_plan(rows, random.Random(7), at)
            return [(r.job.key, r.job.title, r.job.company, r.fit.score, r.state, r.verdict, r.history) for r in rows]
        self.assertEqual(snap(), snap())

    def test_todays_applications_never_reach_back_past_local_midnight(self):
        dt = __import__("datetime")
        for at in (dt.datetime(2026, 12, 19, 0, 20), dt.datetime(2026, 12, 19, 0, 1, 30), dt.datetime(2026, 12, 19, 1, 25)):
            rows = _mock_data.build_rows(random.Random(7), at)
            _mock_data.applications_plan(rows, random.Random(7), at)
            since_midnight = at.hour * 60.0 + at.minute + at.second / 60.0
            ends = [r.history[-1][2] for r in rows if r.history]
            self.assertTrue(ends)
            today = [m for m in ends if m < 24 * 60]
            self.assertTrue(today)
            self.assertTrue(all(m < since_midnight for m in today), (at, since_midnight, sorted(today)))

    def test_empty_scenario(self):
        with Preview("empty") as p:
            self.assertEqual(p.store.stats()["total"], 0)
            self.assertTrue(engine.profile_exists())
            self.assertGreaterEqual(len(p.store.list_companies(enabled_only=False)), 3)
            st = p.app.status()["scheduler"]
            self.assertEqual((st["state"], st["kind"]), ("checking", "market"))

    def test_fresh_scenario_has_no_profile(self):
        with Preview("fresh") as p:
            self.assertFalse(engine.profile_exists())
            s, h, _ = fetch(p.port, "/")
            self.assertEqual((s, h["location"]), (303, "/welcome"))
            self.assertEqual(p.get("/welcome")[0], 200)
            self.assertEqual(p.get("/onboarding")[0], 200)

    def test_unknown_scenario_is_rejected(self):
        with self.assertRaises(ValueError):
            _mock.seed(mock.Mock(), "nope")

    def test_fictional_names_and_example_urls_only(self):
        rows = _mock_data.build_rows(random.Random(7), __import__("datetime").datetime.now())
        for r in rows:
            self.assertTrue(r.job.url.startswith("https://example.com/"), r.job.url)
        text = " ".join(r.job.company for r in rows).lower()
        for banned in ("google", "amazon", "microsoft", "apple", "netflix", "stripe"):
            self.assertNotIn(banned, text)


class FullScenarioPages(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.p = Preview("full").__enter__()

    @classmethod
    def tearDownClass(cls):
        cls.p.__exit__(None, None, None)

    def test_every_get_page_is_200(self):
        job = self.p.store.list_jobs(limit=1)[0]["id"]
        for path in PAGES + [f"/job/{job}", "/static/js/main.js", "/static/icons.svg", "/static/app.css"]:
            s, h, body = self.p.get(path)
            self.assertEqual(s, 200, path)
            self.assertNotIn("Something went wrong", body, path)

    def test_every_job_detail_page_renders(self):
        for j in self.p.store.list_jobs(tiers=["strong", "stretch", "other"], limit=1000)[::7] + self.p.store.list_jobs(
                tiers=["strong"], q="alert", limit=5):
            self.assertEqual(self.p.get(f"/job/{j['id']}")[0], 200, j["id"])

    def test_hostile_strings_stay_escaped_everywhere(self):
        bad = ["<script>alert(1)</script>", "<img src=x onerror=alert(1)>", "<b>Engineer</b>", "<i>place</i>"]
        found_escaped = False
        pages = list(PAGES[:-3]) + ["/jobs?tier=all&q=script", "/jobs?tier=all&q=Fish", "/settings", "/applications"]
        job_ids = [j["id"] for j in self.p.store.list_jobs(tiers=["strong", "stretch", "other"], q="alert", limit=5)
                   + self.p.store.list_jobs(tiers=["strong", "stretch", "other"], q="img", limit=5)]
        pages += [f"/job/{i}" for i in job_ids]
        for path in pages:
            s, _, body = self.p.get(path)
            if path == "/applications.csv":
                continue
            self.assertEqual(s, 200, path)
            for b in bad:
                self.assertNotIn(b, body, f"{b} unescaped on {path}")
            found_escaped = found_escaped or ESC in body
        self.assertTrue(found_escaped, "the hostile rows were rendered somewhere, escaped")

    def test_no_inline_style_or_script_in_any_page(self):
        for path in ("/", "/jobs", "/needs-you", "/applications", "/companies", "/profile", "/settings"):
            body = self.p.get(path)[2]
            self.assertIsNone(re.search(r"<style|\sstyle=|\son[a-z]+=\"", body), path)

    def test_stub_scheduler_never_runs_anything(self):
        sched = self.p.app.scheduler
        self.assertIsInstance(sched, _mock.StubScheduler)
        s = fetch(self.p.port, "/settings/check-now", method="POST", body=("csrf=" + self.p.app.token).encode(),
                  headers={"Content-Type": "application/x-www-form-urlencoded"})[0]
        self.assertEqual(s, 303)
        self.assertEqual(sched.requested, ["watch"])
        self.assertEqual(sched.status()["state"], "waiting")

    def test_apply_in_preview_never_opens_a_browser(self):
        from jobwatch import engine as eng
        job = next(j for j in self.p.store.list_jobs(tiers=["strong"], limit=500) if self.p.app.applyable(j["source"]) and not j["app_status"])
        api = eng.apply_api()
        self.assertIsInstance(api, _mock.PreviewApply)
        self.assertEqual(api.run_apply(job, {}, auto_submit=True)[0], "SKIPPED")

    def test_preview_api_stubs_do_not_fetch(self):
        src = engine.sources()
        self.assertEqual(src.detect("acme"), [])
        self.assertEqual(len(src.market_companies()), 312)
        with self.assertRaises(_mock.OfflineError):
            src.fetch_company(None)


class OfflineGuard(unittest.TestCase):
    def test_outbound_connections_fail_and_loopback_works(self):
        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        restore = _mock.install_offline_guard()
        try:
            with self.assertRaises(_mock.OfflineError):
                socket.create_connection(("93.184.216.34", 80), timeout=1)
            with self.assertRaises(_mock.OfflineError):
                socket.getaddrinfo("example.com", 80)
            with mock.patch.dict(os.environ, {"http_proxy": "http://127.0.0.1:9", "HTTP_PROXY": "http://127.0.0.1:9"}):
                with self.assertRaises(urllib.error.URLError) as cm:       # a loopback proxy must not carry it out either
                    urllib.request.urlopen("http://example.com/", timeout=1)
            self.assertIsInstance(cm.exception.reason, _mock.OfflineError)
            c = socket.create_connection(srv.getsockname(), timeout=2)
            c.close()
        finally:
            restore()
            srv.close()
        self.assertIsNotNone(socket.getaddrinfo("127.0.0.1", 80))      # restored: no OfflineError

    def test_guard_is_removed_on_restore(self):
        orig = socket.socket.connect
        restore = _mock.install_offline_guard()
        self.assertIsNot(socket.socket.connect, orig)
        restore()
        self.assertIs(socket.socket.connect, orig)

    def test_patches_are_undone(self):
        saved = (engine.sources, engine.apply_api)
        with _mock.preview_patches():
            self.assertIsNot(engine.sources, saved[0])
        self.assertEqual((engine.sources, engine.apply_api), saved)


class PreviewScript(unittest.TestCase):
    def test_argument_parsing(self):
        a = ui_preview.parse_args([])
        self.assertEqual((a.scenario, a.port, a.dev), ("full", 8777, False))
        a = ui_preview.parse_args(["--scenario", "fresh", "--port", "0", "--dev"])
        self.assertEqual((a.scenario, a.port, a.dev), ("fresh", 0, True))
        with self.assertRaises(SystemExit), mock.patch("sys.stderr"):
            ui_preview.parse_args(["--scenario", "bogus"])

    def test_script_starts_serves_and_stops_on_sigterm(self):
        proc, base = ui_shots.start_preview("empty")
        try:
            self.assertRegex(base, r"^http://127\.0\.0\.1:\d+/$")
            self.assertIn("jobwatch", ui_shots.fetch(base + "welcome"))
            self.assertEqual(urllib.request.urlopen(base + "api/status", timeout=10).status, 200)
        finally:
            ui_shots.stop_preview(proc)
        self.assertIsNotNone(proc.poll(), "the child was stopped by pid")
        with self.assertRaises(OSError):
            urllib.request.urlopen(base, timeout=2)


def fake_chrome(dirpath: Path, log: Path, fail_new: bool = False) -> str:
    """An executable that records its argv and writes a PNG stub where --screenshot= points."""
    p = dirpath / "fake-chrome"
    p.write_text(f"#!{sys.executable}\nimport sys, json\nargs = sys.argv[1:]\n"
                 f"open({str(log)!r}, 'a').write(json.dumps(args) + '\\n')\n"
                 f"if {fail_new!r} and '--headless=new' in args: sys.exit(1)\n"
                 "out = [a.split('=', 1)[1] for a in args if a.startswith('--screenshot=')][0]\n"
                 "open(out, 'wb').write(b'\\x89PNG\\r\\n\\x1a\\nfake')\n")
    p.chmod(p.stat().st_mode | stat.S_IEXEC)
    return str(p)


class ShotsScript(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="jobwatch-shots-test-"))
        self.addCleanup(shutil.rmtree, str(self.tmp), True)

    def test_argument_parsing(self):
        a = ui_shots.parse_args(["--out", "x"])
        self.assertEqual((a.widths, a.themes, a.scenario, a.pages, a.dark_method), ([1440, 900, 390], ["light", "dark"], "full", [], "both"))
        a = ui_shots.parse_args(["--out", "x", "--pages", "/,/jobs", "--widths", "800", "--themes", "dark", "--scenario", "empty"])
        self.assertEqual((a.pages, a.widths, a.themes, a.scenario), (["/", "/jobs"], [800], ["dark"], "empty"))
        for bad in (["--widths", "abc"], ["--widths", "50"], ["--themes", "sepia"], ["--scenario", "x"], []):
            with self.assertRaises(SystemExit), mock.patch("sys.stderr"):
                ui_shots.parse_args((["--out", "x"] if bad and bad[0] != "--out" else []) + bad)

    def test_find_chrome(self):
        exe = self.tmp / "c"
        exe.write_text("x")
        self.assertEqual(ui_shots.find_chrome({"JOBWATCH_CHROME": str(exe)}), str(exe))
        self.assertIsNone(ui_shots.find_chrome({"JOBWATCH_CHROME": str(self.tmp / "missing")}))

    def test_no_chrome_exits_with_a_clear_message(self):
        with mock.patch.object(ui_shots, "find_chrome", return_value=None), mock.patch("sys.stderr") as err:
            self.assertEqual(ui_shots.main(["--out", str(self.tmp / "o")]), 2)
        self.assertIn("JOBWATCH_CHROME", "".join(c.args[0] for c in err.write.call_args_list))

    def test_chrome_command(self):
        out = self.tmp / "a.png"
        c = ui_shots.chrome_cmd("/bin/chrome", "http://127.0.0.1:1/jobs", out, 1440, 3000, "light", "/ud")
        self.assertEqual(c[0], "/bin/chrome")
        for want in ("--headless=new", "--hide-scrollbars", f"--screenshot={out}", "--window-size=1440,3000",
                     "--force-device-scale-factor=1", "--user-data-dir=/ud"):
            self.assertIn(want, c)
        self.assertEqual(c[-1], "http://127.0.0.1:1/jobs")
        self.assertIn("--blink-settings=preferredColorScheme=0", c)      # light is forced too: headless follows the OS otherwise
        dark = ui_shots.chrome_cmd("/bin/chrome", "http://h/jobs", out, 390, 3000, "dark", "/ud")
        self.assertIn("--blink-settings=preferredColorScheme=1", dark)
        self.assertEqual(dark[-1], "http://h/jobs")
        q = ui_shots.chrome_cmd("/bin/chrome", "http://h/jobs?a=1", out, 390, 3000, "dark", "/ud", dark_method="query")
        self.assertEqual(q[-1], "http://h/jobs?a=1&theme=dark")
        self.assertFalse(any("preferredColorScheme" in a for a in q))
        both = ui_shots.chrome_cmd("/bin/chrome", "http://h/", out, 390, 3000, "dark", "/ud", dark_method="both")
        self.assertTrue(both[-1].endswith("/?theme=dark") and "--blink-settings=preferredColorScheme=1" in both)
        self.assertIn("--headless", ui_shots.chrome_cmd("/bin/chrome", "u", out, 1, 1, "light", "/ud", headless="old"))
        self.assertNotIn("--headless=new", ui_shots.chrome_cmd("/bin/chrome", "u", out, 1, 1, "light", "/ud", headless="old"))

    def test_page_discovery_and_names(self):
        full = ui_shots.default_pages("full")
        for must in ("/", "/jobs", "/job/{job}", "/needs-you", "/applications", "/companies", "/profile", "/settings", "/welcome",
                     "/onboarding", "/start"):
            self.assertIn(must, full)
        self.assertNotIn("/job/{job}", ui_shots.default_pages("empty"))
        self.assertNotIn("/", ui_shots.default_pages("fresh"))
        self.assertEqual(ui_shots.default_pages("full", dev=True)[-1], "/_design")
        self.assertEqual(ui_shots.resolve_pages(["/", "/job/{job}", "jobs"], "42"), ["/", "/job/42", "/jobs"])
        self.assertEqual(ui_shots.resolve_pages(["/", "/job/{job}"], None), ["/"])
        self.assertEqual(ui_shots.first_job_id('<a href="/job/17?x=1">'), "17")
        self.assertIsNone(ui_shots.first_job_id("<p>none</p>"))
        self.assertEqual(ui_shots.shot_name("full", "/jobs?tier=all", "dark", 390), "full_jobs-tier-all_dark_390.png")
        self.assertEqual(ui_shots.shot_name("full", "/", "light", 1440), "full_home_light_1440.png")

    def test_end_to_end_with_a_fake_chrome(self):
        log = self.tmp / "chrome.log"
        chrome = fake_chrome(self.tmp, log)
        out = self.tmp / "shots"
        env = {"JOBWATCH_CHROME": chrome}
        with mock.patch.dict(os.environ, env), contextlib.redirect_stdout(io.StringIO()):
            rc = ui_shots.main(["--out", str(out), "--scenario", "full", "--pages", "/,/jobs,/job/{job}", "--widths", "900,390",
                                "--themes", "light,dark", "--budget", "10"])
        self.assertEqual(rc, 0)
        names = sorted(p.name for p in out.glob("*.png"))
        self.assertEqual(len(names), 3 * 2 * 2)
        self.assertIn("full_home_dark_390.png", names)
        self.assertTrue(any(re.fullmatch(r"full_job-\d+_light_900\.png", n) for n in names), names)
        calls = [__import__("json").loads(x) for x in log.read_text().splitlines()]
        self.assertEqual(len(calls), 12)
        urls = {c[-1] for c in calls}
        self.assertTrue(all(re.match(r"http://127\.0\.0\.1:\d+/", u) for u in urls))
        self.assertTrue(any("/job/" in u for u in urls))
        dark = [c for c in calls if "--blink-settings=preferredColorScheme=1" in c]
        self.assertEqual(len(dark), 6)
        self.assertEqual(len({next(a for a in c if a.startswith("--user-data-dir=")) for c in calls}), 12, "a fresh profile per shot")
        self.assertFalse(any(os.path.isdir(a.split("=", 1)[1]) for c in calls for a in c if a.startswith("--user-data-dir=")))

    def test_legacy_headless_fallback(self):
        log = self.tmp / "chrome.log"
        chrome = fake_chrome(self.tmp, log, fail_new=True)
        out = self.tmp / "shots"
        with mock.patch.dict(os.environ, {"JOBWATCH_CHROME": chrome}), contextlib.redirect_stdout(io.StringIO()):
            rc = ui_shots.main(["--out", str(out), "--scenario", "fresh", "--pages", "/welcome", "--widths", "800", "--themes", "light"])
        self.assertEqual(rc, 0)
        calls = [__import__("json").loads(x) for x in log.read_text().splitlines()]
        self.assertEqual(["--headless=new" in c for c in calls], [True, False])
        self.assertTrue((out / "fresh_welcome_light_800.png").is_file())

    def test_failure_is_reported_and_the_server_is_still_stopped(self):
        bad = self.tmp / "bad-chrome"
        bad.write_text(f"#!{sys.executable}\nimport sys\nsys.exit(1)\n")
        bad.chmod(0o755)
        with mock.patch.dict(os.environ, {"JOBWATCH_CHROME": str(bad)}), mock.patch.object(ui_shots, "stop_preview",
                                                                                            wraps=ui_shots.stop_preview) as stop, \
                mock.patch("sys.stderr"), contextlib.redirect_stdout(io.StringIO()):
            rc = ui_shots.main(["--out", str(self.tmp / "o"), "--scenario", "fresh", "--pages", "/welcome", "--widths", "800",
                                "--themes", "light"])
        self.assertEqual(rc, 1)
        stop.assert_called()


if __name__ == "__main__":
    unittest.main()
