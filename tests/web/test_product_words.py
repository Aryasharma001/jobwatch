"""Review F1: no page, script, stylesheet, README, doc or command-line help a person can read says AI, auto apply, automatic, Auto
mode, by itself, sign in or signed-in. Every remaining page is rendered (with jobs, an application, a closed tab and a pairing
code so the conditional parts show too) and grepped, then the static files, README.md, docs/ and `jobwatch --help`."""
from __future__ import annotations

import os
import re
import unittest
from pathlib import Path
from unittest import mock

from jobwatch import cli
from jobwatch.web.routing import Req

from tests.web.helpers import WebBase

ROOT = Path(__file__).resolve().parents[2]
STATIC = ROOT / "src" / "jobwatch" / "web" / "static"
# "AI" as a word, not the end of a web address such as careers.acme.ai
BANNED = re.compile(r"(?<![\w-]\.)\bAI\b|auto[ -]apply|automatic|auto mode|by itself|\bsign(?:ed)?[ -]in\b", re.I)
SKIP_PATHS = {"/api/events", "/favicon.ico"}      # a stream and an empty answer
MOVED = {"/matches", "/today", "/jobs", "/applications.csv"}


def hits(text: str):
    return sorted({m.group(0) for m in BANNED.finditer(text)})


class ProductWordsTest(WebBase):
    def setUp(self):
        super().setUp()
        self.jid = self.add_job(1, "Backend Engineer", company="Acme Corp", desc="Go and Postgres.")
        self.add_job(2, "Platform Engineer", company="Globex")
        self.add_job(3, "Sales Manager", company="Initech")
        self.store.add_application_event(self.jid, "extension", "closed_unsent", "closed with no Submit seen")
        self.store.set_application(2, "UNCONFIRMED", "submitted by you", via="you")

    def page_paths(self):
        out = []
        for route in self.app.router.routes():
            if route.method != "GET" or not isinstance(route.pattern, str) or route.pattern in SKIP_PATHS:
                continue
            out.append(route.pattern)
        out += ["/job/%d" % self.jid, "/job/2", "/?outside=1", "/?view=dismissed", "/?sort=newest&hide_applied=1",
                "/applications?how=submit+pressed", "/no-such-page"]
        return out

    def test_every_page(self):
        self.post("/settings/extension/pair", {"next": "/settings#extension"})      # the code box shows on the next page
        paths = self.page_paths()
        self.assertIn("/", paths)
        self.assertIn("/companies", paths)
        self.assertGreaterEqual(len(paths), 12)
        with mock.patch.dict(os.environ, {"JOBWATCH_DEV": "1"}):
            for path in paths + ["/_design"]:
                status, _h, body = self.get(path)
                with self.subTest(path=path, status=status):
                    self.assertIn(status, (303,) if path in MOVED else (404,) if path == "/no-such-page" else (200,))
                    self.assertEqual(hits(body), [])

    def test_first_run_setup(self):
        from jobwatch import engine
        with mock.patch.object(engine, "profile_exists", return_value=False):
            for path in ("/setup", "/"):
                status, _h, body = self.get(path)
                with self.subTest(path=path):
                    self.assertEqual(hits(body), [])

    def test_status_json(self):
        resp = self.app.router.dispatch(Req("GET", "/api/status", {}, {}, {}))
        self.assertEqual(hits(resp.body.decode("utf-8")), [])


class StaticWordsTest(unittest.TestCase):
    def test_a_web_address_ending_in_ai_is_not_the_word(self):
        self.assertEqual(hits("read from `careers.acme.ai/{account}` (public page)"), [])
        self.assertEqual(hits("AI answers"), ["AI"])
        self.assertEqual(hits("uses AI. Then"), ["AI"])

    def test_scripts_and_styles(self):
        files = sorted(p for p in STATIC.rglob("*") if p.suffix in (".js", ".mjs", ".css", ".svg", ".txt", ".html"))
        self.assertTrue(files)
        for p in files:
            with self.subTest(file=str(p.relative_to(ROOT))):
                self.assertEqual(hits(p.read_text(encoding="utf-8")), [])

    def test_readme_and_docs(self):
        files = [ROOT / "README.md"] + sorted((ROOT / "docs").glob("*.md"))
        for p in files:
            with self.subTest(file=str(p.relative_to(ROOT))):
                self.assertEqual(hits(p.read_text(encoding="utf-8")), [])
        for gone in ("SESSIONS.md", "LINKEDIN.md", "OVERNIGHT.md", "AI_ANSWERS.md", "MVP.md"):
            self.assertFalse((ROOT / "docs" / gone).exists(), gone)

    def test_command_line_help(self):
        self.assertEqual(hits(cli._parser().format_help()), [])
