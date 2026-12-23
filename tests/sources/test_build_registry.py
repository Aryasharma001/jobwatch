"""scripts/build_registry.py add-only mode (harvested `ats:token` files) and the refresh flow, network stubbed: parsing, exclusions,
location filter, noise boards, de-duplication against the registry, ranking/cap and the written document."""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from tests.sources import _util  # noqa: F401  (temp JOBWATCH_HOME)
from jobwatch.models import Job

_spec = importlib.util.spec_from_file_location("build_registry", Path(__file__).resolve().parents[2] / "scripts" / "build_registry.py")
B = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(B)


def write(d: Path, name: str, text: str) -> str:
    p = d / name
    p.write_text(text, encoding="utf-8")
    return str(p)


def quietly():
    stack = contextlib.ExitStack()
    stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
    stack.enter_context(contextlib.redirect_stderr(io.StringIO()))
    return stack


class Pure(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_parse_tokens(self):
        a = write(self.d, "a.txt", "# harvested\ngreenhouse:acme\nLEVER:Beta-Co  # comment\nashby:Gamma_Inc\n"
                                   "workday:x/wd1/y\nnot a line\ngreenhouse:ACME\nlever:\nashby:bad/slash\n")
        b = write(self.d, "b.txt", "lever:beta-co\nashby:initech.io\n")
        self.assertEqual(B.parse_tokens([a, b]),
                         [("greenhouse", "acme"), ("lever", "Beta-Co"), ("ashby", "Gamma_Inc"), ("ashby", "initech.io")])

    def test_parse_tokens_rejects_paths_escapes_and_non_ascii(self):
        a = write(self.d, "a.txt", "greenhouse:..\nlever:%2Fadmin\nashby:caf\u00e9\ngreenhouse:.hidden\nlever:a b\nashby:ok-1\n")
        self.assertEqual(B.parse_tokens([a]), [("ashby", "ok-1")])

    def test_exclusion_words_match_normalised_substrings(self):
        words = B.load_words(write(self.d, "w.txt", "foo-bar\n# comment only\n\nQuux\n"))
        self.assertEqual(words, ["foobar", "quux"])
        self.assertTrue(B.excluded("The FooBar Company", words))
        self.assertTrue(B.excluded("quux-labs", words))
        self.assertFalse(B.excluded("foo baz", words))
        self.assertEqual(B.load_words(None), [])

    def test_a_trailing_comment_is_not_part_of_the_word(self):
        words = B.load_words(write(self.d, "w.txt", "acme   # a company I skip\nglobex#x\n"))
        self.assertEqual(words, ["acme", "globex"])
        self.assertTrue(B.excluded("Acme", words))
        self.assertFalse(B.excluded("Initech", words))

    def test_location_filter(self):
        self.assertTrue(B.worth_sweeping(["ok", 10, 3, 1, 0]))     # India engineering posting
        self.assertTrue(B.worth_sweeping(["ok", 10, 3, 0, 2]))     # remote engineering posting
        self.assertFalse(B.worth_sweeping(["ok", 10, 3, 0, 0]))    # on-site elsewhere only
        self.assertFalse(B.worth_sweeping(["ok", 10, 0, 0, 0]))
        self.assertFalse(B.worth_sweeping(["ok", 10, 3, 1]))       # old 4-field cache entry: re-probe first
        self.assertFalse(B.worth_sweeping(["none"]))

    def test_remote_wording_open_to_india(self):
        for loc in ("Remote", "Remote - Worldwide", "Anywhere", "Remote, Global", "Remote - APAC", "Remote (US or India)",
                    "Remote, Asia"):
            self.assertTrue(B.is_remote(loc), loc)
        for loc in ("Remote (US only)", "Remote, Canada", "Anywhere in the United States", "Remote - EU",
                    "Distributed Systems team, NYC", "Berlin", "", None):
            self.assertFalse(B.is_remote(loc), loc)

    def test_india_wording_is_matched_on_whole_words(self):
        for loc in ("Pune, India", "Bengaluru", "New Delhi", "Remote - India"):
            self.assertTrue(B.INDIA_RE.search(loc), loc)
        for loc in ("Indianapolis, IN", "Neptune, NJ", "Indiana, USA"):
            self.assertFalse(B.INDIA_RE.search(loc), loc)

    def test_noise_boards(self):
        for text in ("acme-sandbox", "Globex Internal", "demo.initech.com", "blankexampleinstance", "Acme Test", "staging-co"):
            self.assertTrue(B.is_noise(text), text)
        for text in ("Testlio", "TestGorilla", "Demonware", "International Paper", "Latest Co", "Contest Labs"):
            self.assertFalse(B.is_noise(text), text)

    def test_probe_counts_india_and_remote_engineering(self):
        jobs = [Job("greenhouse", "x", "x", "1", "Backend Engineer", "Bengaluru, India"),
                Job("greenhouse", "x", "x", "2", "Platform Engineer", "Remote - Worldwide"),
                Job("greenhouse", "x", "x", "3", "Software Engineer", "Berlin"),
                Job("greenhouse", "x", "x", "4", "Account Executive", "Remote"),
                Job("greenhouse", "x", "x", "5", "Software Engineer", "Remote (US only)"),
                Job("greenhouse", "x", "x", "6", "Software Engineer", "Indianapolis, IN")]
        with mock.patch.object(B.ATS["greenhouse"], "fetch", return_value=jobs):
            self.assertEqual(B.probe("greenhouse", "x"), ("ok", 6, 5, 1, 1))

    def test_display_name(self):
        self.assertEqual(B.display_name("lever", "acme-corp"), "Acme Corp")
        self.assertEqual(B.display_name("ashby", "globex_labs"), "Globex Labs")
        self.assertEqual(B.display_name("greenhouse", "acme", "  Acme   Inc "), "Acme Inc")

    def test_display_name_drops_invisible_characters(self):
        self.assertEqual(B.display_name("greenhouse", "acme", "\u200eAcme\u200b Corp\x07"), "Acme Corp")

    def test_select_additions(self):
        existing = [{"name": "Acme", "ats": "greenhouse", "token": "acme", "tier": "market"}]
        results = {("greenhouse", "ACME"): ["ok", 5, 5, 5, 0],            # already in the registry (case-insensitive)
                   ("lever", "foobar-x"): ["ok", 5, 5, 5, 5],              # excluded word
                   ("lever", "onsite"): ["ok", 5, 5, 0, 0],                # no India/remote engineering
                   ("lever", "sales"): ["ok", 5, 0, 0, 0],
                   ("ashby", "gone"): ["none"], ("ashby", "flaky"): None,
                   ("ashby", "old-entry"): ["ok", 5, 5, 5],                # 4-field cache entry: probe again next run
                   ("ashby", "demo-co"): ["ok", 5, 5, 5, 5],               # demo board
                   ("ashby", "remote-a"): ["ok", 9, 4, 0, 3], ("lever", "india-b"): ["ok", 3, 2, 2, 0],
                   ("ashby", "remote-c"): ["ok", 9, 4, 0, 1]}
        chosen, drops = B.select_additions(existing, results, ["foobar"], 2)
        self.assertEqual([(a, t) for a, t, _ in chosen], [("lever", "india-b"), ("ashby", "remote-a")])
        self.assertEqual(drops, {"already in registry": 1, "excluded": 1, "no India or remote engineering postings": 1,
                                 "no engineering postings": 1, "no board / no jobs": 1, "probe error (retried next run)": 2,
                                 "sandbox, demo, test or internal board": 1, "over --max-add cap": 1})


class AddOnly(unittest.TestCase):
    def test_add_tokens_keeps_existing_and_writes_consistent_counts(self):
        with tempfile.TemporaryDirectory() as t:
            d = Path(t)
            out = d / "companies.json"
            out.write_text(json.dumps({"generated": "2026-01-01", "count": 3, "per_ats": {}, "engineering_jobs_seen": 100,
                                       "india_engineering_jobs_seen": 10, "companies": [
                {"name": "Acme", "ats": "greenhouse", "token": "acme", "tier": "market"},
                {"name": "Old Co", "ats": "workday", "token": "old/wd1/site", "tier": "market"},
                {"name": "Foobar Inc", "ats": "lever", "token": "fb", "tier": "market"}]}), encoding="utf-8")
            toks = write(d, "t.txt", "greenhouse:acme\ngreenhouse:newgh\nlever:acme\nashby:globex-labs\nlever:quiet\n"
                                     "greenhouse:newint\n")
            words = write(d, "w.txt", "foobar\n")
            probes = {("greenhouse", "newgh"): ("ok", 40, 10, 3, 1), ("lever", "acme"): ("ok", 7, 2, 0, 2),
                      ("ashby", "globex-labs"): ("ok", 5, 2, 0, 1), ("lever", "quiet"): ("ok", 5, 2, 0, 0),
                      ("greenhouse", "newint"): ("ok", 9, 4, 2, 2)}
            seen = []

            def fake_probe(ats, tok):
                seen.append((ats, tok))
                return probes[(ats, tok)]

            owners = {("greenhouse", "newgh"): "Acme", ("greenhouse", "newint"): "Initech Internal Staff"}
            a = SimpleNamespace(tokens=[toks], exclude=words, cache=str(d / "cache.json"), threads=6, max_add=10, dry_run=False)
            with mock.patch.object(B, "probe", side_effect=fake_probe), \
                    mock.patch.object(B, "board_owner", side_effect=lambda ats, tok: owners.get((ats, tok))):
                with quietly():
                    self.assertEqual(B.add_tokens(a, out), 0)
            self.assertNotIn(("greenhouse", "acme"), seen)          # already registered: never probed
            doc = json.loads(out.read_text(encoding="utf-8"))
            got = {(e["ats"], e["token"]): e["name"] for e in doc["companies"]}
            self.assertEqual(got, {("greenhouse", "acme"): "Acme", ("workday", "old/wd1/site"): "Old Co",
                                   ("lever", "acme"): "Acme", ("ashby", "globex-labs"): "Globex Labs"})
            self.assertEqual(doc["count"], 4)
            self.assertEqual(doc["per_ats"], {"ashby": 1, "greenhouse": 1, "lever": 1, "workday": 1})
            self.assertEqual(doc["engineering_jobs_seen"], 104)
            self.assertEqual(doc["india_engineering_jobs_seen"], 10)
            self.assertTrue(all(set(e) == {"name", "ats", "token", "tier"} and e["tier"] == "market" for e in doc["companies"]))
            seen.clear()
            with mock.patch.object(B, "probe", side_effect=fake_probe), mock.patch.object(B, "board_owner", return_value=None):
                with quietly():
                    B.add_tokens(a, out)
            self.assertEqual(seen, [])


class Refresh(unittest.TestCase):
    def test_a_refresh_carries_over_boards_no_candidate_line_names(self):
        with tempfile.TemporaryDirectory() as t:
            d = Path(t)
            out = d / "companies.json"
            out.write_text(json.dumps({"companies": [
                {"name": "Acme", "ats": "greenhouse", "token": "acme", "tier": "market"},
                {"name": "Gone Co", "ats": "lever", "token": "goneco", "tier": "market"},
                {"name": "Harvested Co", "ats": "ashby", "token": "Harvested-Co", "tier": "market"},
                {"name": "Foobar Inc", "ats": "lever", "token": "fb", "tier": "market"},
                {"name": "Denied Co", "ats": "lever", "token": "denied", "tier": "market"}]}), encoding="utf-8")
            cands = write(d, "c.txt", "Acme = greenhouse:acme\nGone Co = lever:goneco\n!lever:denied\n")
            words = write(d, "w.txt", "foobar\n")
            probes = {("greenhouse", "acme"): ("ok", 5, 3, 1, 0), ("lever", "goneco"): ("none",)}
            argv = ["build_registry.py", "--candidates", cands, "--out", str(out), "--exclude", words, "--threads", "1"]
            with mock.patch.object(sys, "argv", argv), \
                    mock.patch.object(B, "probe", side_effect=lambda ats, tok: probes[(ats, tok)]), \
                    mock.patch.object(B._common, "TIMEOUT", 15), mock.patch.object(B._common, "RETRIES", 1):
                with quietly():
                    self.assertEqual(B.main(), 0)
            doc = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual({(e["ats"], e["token"]) for e in doc["companies"]},
                             {("greenhouse", "acme"), ("ashby", "Harvested-Co")})
            self.assertEqual(doc["count"], 2)
            self.assertEqual(doc["per_ats"], {"ashby": 1, "greenhouse": 1})


if __name__ == "__main__":
    unittest.main()
