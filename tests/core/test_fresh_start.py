"""fresh.py and `--new-profile` in cli.main: start over with a new profile. Every test runs in its own temp JOBWATCH_HOME; the
web app is never started (cli._run is replaced), nothing is fetched and nothing is submitted anywhere."""
from __future__ import annotations

import io
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from jobwatch import cli, engine, fresh, instance
from jobwatch.db import SUPPRESSED_KEY, Store
from jobwatch.models import Company, Fit, Job

APP_TABLES = ("applications", "apply_attempts", "application_events", "proofs")


def rows(db: Path, sql: str, args=()) -> list:
    con = sqlite3.connect(str(db))
    try:
        return [tuple(r) for r in con.execute(sql, args)]
    finally:
        con.close()


def listing(folder: Path) -> list:
    return sorted(str(p.relative_to(folder)) for p in folder.rglob("*"))


class TempHome(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="jobwatch-test-"))
        self._old = os.environ.get("JOBWATCH_HOME")
        os.environ["JOBWATCH_HOME"] = str(self.home)
        self.started = []

    def tearDown(self):
        if self._old is None:
            os.environ.pop("JOBWATCH_HOME", None)
        else:
            os.environ["JOBWATCH_HOME"] = self._old
        shutil.rmtree(self.home, ignore_errors=True)

    def fill(self) -> dict:
        """A used data folder: profile, answers, sign-in folders, screenshots, logs and a database of seven jobs."""
        (self.home / "profile.json").write_text(json.dumps({"current_title": "Software Engineer"}), encoding="utf-8")
        (self.home / "answers.json").write_text(json.dumps({"first_name": "Test", "email": "test@example.com"}),
                                                encoding="utf-8")
        (self.home / "remotive_cache.json").write_text("{}", encoding="utf-8")
        (self.home / instance.LOCK_NAME).touch()
        for rel in ("browser/Default/Cookies", "linkedin-browser/Default/Cookies", "site-browsers/x/Default/Cookies",
                    "screenshots/abc123.png", "logs/jobwatch.log"):
            (self.home / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.home / rel).write_text("x", encoding="utf-8")
        store = Store(self.home / "jobwatch.db")
        names = ("submitted", "unconfirmed", "filled", "manual", "never", "dismissed", "error", "practice")
        jobs = [Job("greenhouse", "Acme Corp", "acme", str(i), f"Backend Engineer {n}", "Remote",
                    f"https://example.com/jobs/{i}") for i, n in enumerate(names)]
        ids = dict(zip(names, store.upsert_jobs(jobs, [Fit("strong", 80) for _ in jobs])))
        store.set_application(ids["submitted"], "QUEUED")
        store.set_application(ids["submitted"], "SUBMITTED", "sent", screenshot="abc123.png")
        store.add_attempt(ids["submitted"], "server", "greenhouse", True, [], [], 5, 5, 8, 8)
        store.add_application_event(ids["submitted"], "server", "opened", "opened the application form")
        store.add_proof(ids["submitted"], "SUBMITTED", {"title": "Backend Engineer submitted", "confirmation": "Thanks"})
        store.set_application(ids["unconfirmed"], "UNCONFIRMED", "Submit clicked")
        store.set_application(ids["unconfirmed"], "NEEDS_HUMAN", "the site asked a question after Submit")
        store.set_application(ids["filled"], "FILLED", "filled, you click Submit")
        store.add_attempt(ids["filled"], "extension", "lever", False, ["required_unanswered"], ["Visa?"], 3, 4, 6, 9)
        store.set_job_state(ids["manual"], "applied_manually")
        store.set_job_state(ids["dismissed"], "dismissed")
        store.set_application(ids["error"], "ERROR", "the page did not load")
        store.add_attempt(ids["error"], "server", "greenhouse", False, ["error"], [], 0, 4, 0, 9)
        store.set_application(ids["practice"], "FILLED", engine.PRACTICE_NOTE)
        store.set_setting(engine.PRACTICE_ROWS_KEY, True)
        store.set_setting(SUPPRESSED_KEY, ["globex"])
        store.set_setting("welcome_seen", True)
        store.set_setting("first_sweep_done", True)
        store.add_company(Company("Acme Corp", "greenhouse", "acme"))
        store.log_event("info", "jobwatch started")
        store.close()
        (self.home / "applications.csv").write_text("time,company\n", encoding="utf-8")
        return ids

    def main(self, *argv, answer=None):
        def run(args, lock):
            self.started.append({"profile": engine.profile_exists(), "second": instance.InstanceLock(self.home).acquire()})
            return 0

        out = io.StringIO()
        with redirect_stdout(out), mock.patch.object(cli, "_run", run), mock.patch.object(cli.webbrowser, "open") as browser, \
                mock.patch("builtins.input", side_effect=answer if answer is not None else AssertionError("asked")):
            code = cli.main(["--no-browser", *argv])
        browser.assert_not_called()
        return code, out.getvalue()

    def backups(self) -> list:
        folder = self.home / fresh.BACKUP_DIR
        return sorted(folder.iterdir()) if folder.is_dir() else []


class KeepHistory(TempHome):
    FLAGS = ("--new-profile", "--keep-history")

    def test_moves_the_profile_away_and_keeps_only_the_jobs_that_were_sent(self):
        ids = self.fill()
        sent = sorted(ids[n] for n in ("submitted", "unconfirmed", "filled", "manual"))
        before = {t: rows(self.home / "jobwatch.db", f"SELECT * FROM {t} WHERE job_id IN ({','.join('?' * 4)}) ORDER BY id",
                          sent) for t in APP_TABLES}
        old_jobs = rows(self.home / "jobwatch.db", "SELECT * FROM jobs ORDER BY id")
        code, out = self.main(*self.FLAGS, "--yes")
        self.assertEqual(code, 0)
        self.assertEqual(self.started, [{"profile": False, "second": False}], "jobwatch then starts as usual, lock still held")

        [backup] = self.backups()
        for name in ("profile.json", "answers.json", "jobwatch.db", "applications.csv", "remotive_cache.json",
                     "logs/jobwatch.log"):
            self.assertTrue((backup / name).is_file(), name)
        for name in ("browser/Default/Cookies", "linkedin-browser/Default/Cookies", "site-browsers/x/Default/Cookies",
                     "screenshots/abc123.png", instance.LOCK_NAME):
            self.assertTrue((self.home / name).is_file(), name)
        for name in ("profile.json", "answers.json", "applications.csv", "remotive_cache.json", "logs"):
            self.assertFalse((self.home / name).exists(), name)
        self.assertFalse(engine.profile_exists())
        self.assertEqual(rows(backup / "jobwatch.db", "SELECT * FROM jobs ORDER BY id"), old_jobs, "the old list is untouched")

        new = self.home / "jobwatch.db"
        self.assertEqual([r[0] for r in rows(new, "SELECT id FROM jobs ORDER BY id")], sent)
        self.assertEqual(rows(new, "SELECT * FROM jobs ORDER BY id"), [r for r in old_jobs if r[0] in sent])
        for t in APP_TABLES:
            self.assertEqual(rows(new, f"SELECT * FROM {t} ORDER BY id"), before[t], t)
        for t in ("companies", "events"):
            self.assertEqual(rows(new, f"SELECT * FROM {t}"), [], t)
        self.assertEqual(rows(new, "SELECT key, value FROM settings"), [(SUPPRESSED_KEY, '["globex"]')],
                         "only the companies you are not interested in come along")

        store = Store(new)
        try:
            for n in ("submitted", "unconfirmed"):
                self.assertTrue(engine.submit_clicked(store, ids[n]), n)
            self.assertEqual(sorted(r["id"] for r in store.applied_job_identities()), sent)
            [fresh_id] = store.upsert_jobs([Job("lever", "Globex", "globex", "1", "Platform Engineer")], [Fit("strong", 70)])
            self.assertGreater(fresh_id, max(ids.values()), "an old job id is never given to another job")
        finally:
            store.close()
        self.assertIn(str(backup), out)
        self.assertIn("Kept 4 jobs you applied to", out)
        self.assertIn("Kept your sign-ins", out)
        self.assertIn("companies you marked not interested", out)
        self.assertIn("To undo: stop jobwatch", out)

    def test_the_ai_keys_stay(self):
        from jobwatch.ai import keys
        self.fill()
        keys.save_entry(1, {"provider": "groq", "key": "gsk_TESTKEYAAAAaaaa1111bbbb2222cccc3333"})
        before = (self.home / "ai.json").read_bytes()
        code, out = self.main(*self.FLAGS, "--yes")
        self.assertEqual(code, 0)
        [backup] = self.backups()
        self.assertEqual((self.home / "ai.json").read_bytes(), before)
        self.assertFalse((backup / "ai.json").exists())
        self.assertEqual([e["provider"] for e in keys.load()], ["groq"])
        self.assertIn("your AI keys", out)
        self.assertNotIn("TESTKEY", out)

    def test_the_question_names_the_backup_folder(self):
        asked = []
        self.assertEqual(fresh.start_over(self.home, keep_history=True, ask=lambda q: asked.append(q) or "n",
                                          say=lambda s: None), 0)
        [q] = asked
        self.assertTrue(q.startswith("Start over with a new profile? Your current profile, answers and job list move to "
                                     + str(self.home / fresh.BACKUP_DIR)), q)
        self.assertTrue(q.rstrip().endswith("[y/N]"), q)

    def test_a_damaged_database_moves_everything_back(self):
        self.fill()
        for suffix in ("", "-wal", "-shm"):
            (self.home / ("jobwatch.db" + suffix)).unlink(missing_ok=True)
        (self.home / "jobwatch.db").write_bytes(b"not a database" * 100)
        before = listing(self.home)
        code, out = self.main(*self.FLAGS, "--yes")
        self.assertEqual(code, 1)
        self.assertIn("Could not copy the jobs you applied to", out)
        self.assertIn("Nothing changed.", out)
        self.assertEqual(listing(self.home), before, "the new database is gone and the old file is back")
        self.assertEqual((self.home / "jobwatch.db").read_bytes(), b"not a database" * 100)
        self.assertEqual(self.started, [])

    def test_rows_still_in_the_write_ahead_log_of_a_killed_jobwatch_are_kept(self):
        script = ("import os, sys; sys.path.insert(0, sys.argv[1]); from jobwatch.db import Store; from jobwatch.models import "
                  "Fit, Job; s = Store(); [i] = s.upsert_jobs([Job('greenhouse', 'Acme Corp', 'acme', '1', 'Engineer')], "
                  "[Fit('strong', 80)]); s.set_application(i, 'SUBMITTED', 'sent'); os._exit(0)")
        env = dict(os.environ, JOBWATCH_HOME=str(self.home))
        subprocess.run([sys.executable, "-c", script, str(Path(__file__).resolve().parents[2] / "src")], env=env, check=True,
                       timeout=60)
        self.assertGreater((self.home / "jobwatch.db-wal").stat().st_size, 0, "the rows are only in the -wal file")
        code, out = self.main(*self.FLAGS, "--yes")
        self.assertEqual(code, 0)
        self.assertIn("Kept 1 job you applied to", out)
        self.assertEqual(rows(self.home / "jobwatch.db", "SELECT status, note FROM applications"), [("SUBMITTED", "sent")])

    def test_an_old_database_without_the_newer_columns(self):
        con = sqlite3.connect(str(self.home / "jobwatch.db"))
        con.executescript("""
            CREATE TABLE jobs(id INTEGER PRIMARY KEY AUTOINCREMENT, key TEXT NOT NULL UNIQUE, source TEXT NOT NULL,
                company TEXT NOT NULL DEFAULT '', title TEXT NOT NULL DEFAULT '', url TEXT NOT NULL DEFAULT '',
                tier TEXT NOT NULL DEFAULT 'other', score INTEGER NOT NULL DEFAULT 0, state TEXT NOT NULL DEFAULT 'new',
                first_seen TEXT NOT NULL DEFAULT '', app_status TEXT NOT NULL DEFAULT '', app_note TEXT NOT NULL DEFAULT '');
            CREATE TABLE applications(id INTEGER PRIMARY KEY AUTOINCREMENT, job_id INTEGER NOT NULL, status TEXT NOT NULL,
                note TEXT NOT NULL DEFAULT '', screenshot TEXT NOT NULL DEFAULT '', time TEXT NOT NULL);
            CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
            INSERT INTO jobs(id, key, source, company, title, state, app_status) VALUES
                (3, 'greenhouse:initech:9', 'greenhouse', 'Initech', 'Backend Engineer', 'seen', 'SUBMITTED'),
                (8, 'lever:globex:2', 'lever', 'Globex', 'Data Engineer', 'new', '');
            INSERT INTO applications(id, job_id, status, note, time) VALUES (5, 3, 'SUBMITTED', 'sent', '2025-03-01T10:00:00');
            INSERT INTO settings VALUES ('welcome_seen', 'true');
            PRAGMA user_version = 1;
        """)
        con.close()
        code, out = self.main(*self.FLAGS, "--yes")
        self.assertEqual(code, 0)
        self.assertIn("Kept 1 job you applied to", out)
        store = Store(self.home / "jobwatch.db")
        try:
            job = store.get_job(3)
            self.assertEqual((job["company"], job["state"], job["app_status"], job["domains"]),
                             ("Initech", "seen", "SUBMITTED", []))
            self.assertIsNone(store.get_job(8))
            self.assertEqual([h["note"] for h in store.application_history(3)], ["sent"])
            self.assertIsNone(store.get_setting("welcome_seen"))
        finally:
            store.close()

    def test_twice_makes_two_backups_and_keeps_the_sent_jobs(self):
        ids = self.fill()
        self.assertEqual(self.main(*self.FLAGS, "--yes")[0], 0)
        (self.home / "profile.json").write_text("{}", encoding="utf-8")
        code, out = self.main(*self.FLAGS, "--yes")
        self.assertEqual(code, 0)
        first, second = self.backups()
        self.assertNotEqual(first.name, second.name)
        self.assertTrue((first / "answers.json").is_file())
        self.assertTrue((second / "profile.json").is_file())
        self.assertFalse((second / fresh.BACKUP_DIR).exists(), "old backups stay where they are")
        self.assertEqual([r[0] for r in rows(self.home / "jobwatch.db", "SELECT id FROM jobs ORDER BY id")],
                         sorted(ids[n] for n in ("submitted", "unconfirmed", "filled", "manual")))
        self.assertIn("Kept 4 jobs", out)

    def test_an_empty_folder_starts_over_too(self):
        code, out = self.main(*self.FLAGS, "--yes")
        self.assertEqual(code, 0)
        self.assertIn("Kept 0 jobs", out)
        self.assertEqual(rows(self.home / "jobwatch.db", "SELECT COUNT(*) FROM jobs"), [(0,)])

    def test_a_practice_fill_alone_is_not_kept_but_a_real_fill_is(self):
        ids = self.fill()
        self.main(*self.FLAGS, "--yes")
        kept = {r[0] for r in rows(self.home / "jobwatch.db", "SELECT id FROM jobs")}
        self.assertNotIn(ids["practice"], kept, "nothing was sent for a practice fill: it may be applied to for real")
        self.assertIn(ids["filled"], kept)


class Both:
    """The same rules with and without --keep-history (mixed into a TempHome test case)."""

    def test_refused_while_jobwatch_runs_and_nothing_moves(self):
        self.fill()
        other = instance.InstanceLock(self.home)
        self.assertTrue(other.acquire())
        self.addCleanup(other.release)
        other.record(8770)
        before = listing(self.home)
        code, out = self.main(*self.FLAGS, "--yes")
        self.assertEqual(code, 1)
        self.assertIn("jobwatch is already running at http://127.0.0.1:8770/", out)
        self.assertIn("Close it first to start over with a new profile.", out)
        self.assertEqual(listing(self.home), before)
        self.assertEqual(self.started, [])

    def test_anything_but_yes_changes_nothing(self):
        self.fill()
        before = listing(self.home)
        for reply in (["n"], [""], ["sure"], EOFError()):
            code, out = self.main(*self.FLAGS, answer=reply)
            self.assertEqual(code, 0, reply)
            self.assertIn("Nothing changed.", out)
        self.assertEqual(listing(self.home), before)
        self.assertEqual(self.started, [])
        code, out = self.main(*self.FLAGS, answer=["Yes"])
        self.assertEqual((code, len(self.backups())), (0, 1))

    def test_a_file_in_use_moves_everything_back(self):
        self.fill()
        before = listing(self.home)
        profile = (self.home / "profile.json").read_text(encoding="utf-8")
        real = os.replace

        def busy(src, dst):
            if Path(src).name == "logs" and fresh.BACKUP_DIR in Path(dst).parts:
                raise PermissionError(13, "The process cannot access the file because it is being used by another process")
            return real(src, dst)

        with mock.patch.object(fresh.os, "replace", busy):
            code, out = self.main(*self.FLAGS, "--yes")
        self.assertEqual(code, 1)
        self.assertIn("Close jobwatch and its browser windows, then try again.", out)
        self.assertIn("Nothing changed.", out)
        self.assertEqual(listing(self.home), before)
        self.assertEqual((self.home / "profile.json").read_text(encoding="utf-8"), profile)
        self.assertEqual(len(rows(self.home / "jobwatch.db", "SELECT id FROM jobs")), 8)
        self.assertEqual(self.started, [])

    def test_no_console_to_ask_in_changes_nothing(self):
        self.fill()
        for error in (RuntimeError("input(): lost sys.stdin"), OSError("no console")):
            code, out = self.main(*self.FLAGS, answer=error)
            self.assertEqual(code, 0)
            self.assertIn("Nothing changed.", out)
            self.assertEqual(self.backups(), [])
            self.assertTrue((self.home / "profile.json").is_file())


class BothDefault(Both, TempHome):
    FLAGS = ("--new-profile",)


class BothKeepHistory(Both, TempHome):
    FLAGS = ("--new-profile", "--keep-history")


class Default(TempHome):
    """--new-profile alone: a raw new session."""

    def test_everything_moves_and_jobwatch_starts_empty(self):
        from jobwatch.ai import keys
        self.fill()
        keys.save_entry(1, {"provider": "groq", "key": "gsk_TESTKEYAAAAaaaa1111bbbb2222cccc3333"})
        everything = listing(self.home)
        old_jobs = rows(self.home / "jobwatch.db", "SELECT * FROM jobs ORDER BY id")
        code, out = self.main("--new-profile", "--yes")
        self.assertEqual(code, 0)
        self.assertEqual(self.started, [{"profile": False, "second": False}], "jobwatch then starts as usual, lock still held")
        self.assertEqual(sorted(p.name for p in self.home.iterdir()), sorted([fresh.BACKUP_DIR, instance.LOCK_NAME]))
        [backup] = self.backups()
        self.assertEqual(listing(backup), [n for n in everything if n != instance.LOCK_NAME])
        for name in ("browser/Default/Cookies", "linkedin-browser/Default/Cookies", "site-browsers/x/Default/Cookies",
                     "screenshots/abc123.png", "ai.json", "profile.json", "answers.json", "logs/jobwatch.log"):
            self.assertTrue((backup / name).is_file(), name)
        self.assertEqual(rows(backup / "jobwatch.db", "SELECT * FROM jobs ORDER BY id"), old_jobs, "the old list is untouched")
        self.assertEqual(len(rows(backup / "jobwatch.db", "SELECT id FROM proofs")), 1, "the records moved with the old list")
        self.assertFalse(engine.profile_exists())
        self.assertEqual(keys.load(), [])
        store = Store()
        try:
            self.assertEqual(store.count_jobs(), 0)
            self.assertEqual(store.proofs_for(range(1, 20)), {})
            self.assertEqual(store.list_applications(), [])
            self.assertIsNone(store.get_setting(SUPPRESSED_KEY))
            self.assertIsNone(store.get_setting("welcome_seen"))
        finally:
            store.close()
        text = " ".join(out.split())
        self.assertIn(f"Everything moved to {backup}: your profile, answers, job list and applications, settings, site "
                      "sign-ins and AI keys.", text)
        self.assertIn("does not know which jobs were applied to before", text)
        self.assertIn("--keep-history", text)
        self.assertIn("To undo: stop jobwatch", text)
        self.assertNotIn("Kept", text)
        self.assertNotIn("TESTKEY", text)

    def test_the_question_says_what_moves_and_points_to_keep_history(self):
        asked = []
        self.assertEqual(fresh.start_over(self.home, ask=lambda q: asked.append(q) or "n", say=lambda s: None), 0)
        [q] = asked
        self.assertTrue(q.startswith("Start over with a new profile? Everything moves to "
                                     + str(self.home / fresh.BACKUP_DIR)), q)
        self.assertIn(": your profile, answers, job list and applications, settings, site sign-ins and AI keys. jobwatch "
                      "starts empty and does not know which jobs were applied to before: if this is still you, stop and use "
                      "--keep-history instead, or it may apply to the same jobs again.", q)
        self.assertTrue(q.rstrip().endswith("[y/N]"), q)

    def test_the_old_database_is_never_opened(self):
        (self.home / "jobwatch.db").write_bytes(b"not a database" * 100)
        code, out = self.main("--new-profile", "--yes")
        self.assertEqual(code, 0)
        [backup] = self.backups()
        self.assertEqual((backup / "jobwatch.db").read_bytes(), b"not a database" * 100)
        self.assertFalse((self.home / "jobwatch.db").exists(), "the app's own start makes the new one")

    def test_twice_makes_two_backups(self):
        self.fill()
        self.assertEqual(self.main("--new-profile", "--yes")[0], 0)
        (self.home / "profile.json").write_text("{}", encoding="utf-8")
        self.assertEqual(self.main("--new-profile", "--yes")[0], 0)
        first, second = self.backups()
        self.assertTrue((first / "answers.json").is_file())
        self.assertEqual(sorted(p.name for p in second.iterdir()), ["profile.json"])


class Flags(TempHome):
    def test_yes_alone_is_refused(self):
        self.fill()
        err = io.StringIO()
        with mock.patch("sys.stderr", err), self.assertRaises(SystemExit) as stop:
            cli.main(["--yes"])
        self.assertEqual(stop.exception.code, 2)
        self.assertIn("--new-profile", err.getvalue())
        self.assertEqual(self.backups(), [])

    def test_keep_history_alone_is_refused(self):
        self.fill()
        before = listing(self.home)
        for argv in (["--keep-history"], ["--keep-history", "--yes"]):
            err = io.StringIO()
            with mock.patch("sys.stderr", err), self.assertRaises(SystemExit) as stop:
                cli.main(argv)
            self.assertEqual(stop.exception.code, 2)
            self.assertIn("only goes with --new-profile", err.getvalue())
        self.assertEqual(listing(self.home), before)

    def test_help_explains_the_flags(self):
        text = " ".join(cli._parser().format_help().split())
        self.assertIn("--new-profile", text)
        self.assertIn("start over with a new profile", text)
        self.assertIn("--keep-history", text)
        self.assertIn("every job that was or may have been sent", text)
        self.assertIn("--yes", text)


if __name__ == "__main__":
    unittest.main()
