"""Diagnostics: the rotating log file next to the database and the "Copy diagnostics" text, both without personal values."""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from jobwatch import diagnostics
from jobwatch.db import Store


class DiagCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        env = mock.patch.dict(os.environ, {"JOBWATCH_HOME": self._tmp.name})
        env.start()
        self.addCleanup(env.stop)
        self.home = Path(self._tmp.name)
        self.s = Store()
        self.addCleanup(self.s.close)
        self.log = self.home / "logs" / "jobwatch.log"

    def text(self):
        return self.log.read_text(encoding="utf-8") if self.log.exists() else ""


class LogFile(DiagCase):
    def test_events_go_to_the_file_without_progress_lines_or_personal_values(self):
        self.s.log_event("warn", "apply watchdog: job 7 took longer than 5 min, its slot goes to the next job")
        self.s.log_event("info", "auto apply: queued 3 waiting job(s)")
        self.s.log_event("info", "filled 'Email' (profile: email)")
        self.s.log_event("error", "could not send to test@example.com or +1 555 0100 from /Users/testuser/cv/Test_User_CV.pdf")
        t = self.text()
        self.assertIn("WARN apply watchdog: job 7", t)
        self.assertIn("INFO auto apply: queued 3", t)
        self.assertNotIn("filled 'Email'", t)
        for private in ("test@example.com", "555 0100", "testuser", "Test_User_CV"):
            self.assertNotIn(private, t)
        self.assertIn("<email>", t)

    def test_exceptions_are_written_with_their_traceback(self):
        def inner():
            raise KeyError("question 12")
        try:
            inner()
        except KeyError as e:
            diagnostics.log_exception("apply job", e)
        t = self.text()
        self.assertIn("ERROR apply job: KeyError", t)
        self.assertIn("Traceback (most recent call last)", t)
        self.assertIn("in inner", t)

    def test_the_file_rotates_at_its_size_limit(self):
        with mock.patch.object(diagnostics, "MAX_BYTES", 2000), mock.patch.object(diagnostics, "BACKUPS", 2):
            with mock.patch.dict(os.environ, {"JOBWATCH_HOME": str(self.home / "other")}):
                for i in range(200):
                    diagnostics.log_line("warn", f"line {i} " + "x" * 50)
        names = sorted(p.name for p in (self.home / "other" / "logs").iterdir())
        self.assertEqual(names, ["jobwatch.log", "jobwatch.log.1", "jobwatch.log.2"])
        self.assertIn("line 199", (self.home / "other" / "logs" / "jobwatch.log").read_text(encoding="utf-8"))

    def test_the_file_is_not_held_open_between_lines(self):
        self.s.log_event("warn", "one")
        self.assertIsNone(diagnostics._handler["h"].stream)

    def test_never_raises(self):
        with mock.patch.object(diagnostics, "_get_handler", side_effect=OSError("disk full")):
            diagnostics.log_line("error", "x")
            diagnostics.log_exception("x", ValueError("y"))
            self.s.log_event("error", "still stored")
        self.assertEqual(self.s.recent_events(1)[0]["message"], "still stored")


class Bundle(DiagCase):
    def test_bundle_has_the_state_and_none_of_the_persons_values(self):
        from jobwatch.apply import answers
        a = answers.default_answers()
        a.update(first_name="Testfirst", last_name="Userlast", email="test@example.com", phone="+1 555 0100",
                 resume_path=str(self.home / "Testfirst_Userlast_Resume.pdf"))
        answers.save_answers(a)
        self.s.set_setting("apply_workers", 4)
        self.s.set_setting("ext_token_hash", "abcdef0123456789")
        self.s.set_setting("ext_pairing_code", 482913)
        self.s.set_setting("last_cycle", {"at": "now"})
        self.s.log_event("warn", "the form for Testfirst Userlast showed an error")
        text = diagnostics.bundle(self.s)
        self.assertIn("jobwatch diagnostics", text)
        self.assertIn("apply_workers = 4", text)
        self.assertIn("python ", text)
        self.assertIn("apply queue", text)
        self.assertIn("showed an error", text)
        for private in ("Testfirst", "Userlast", "test@example.com", "555 0100", "abcdef0123456789", "Resume.pdf", "ext_token", "482913"):
            self.assertNotIn(private, text)

    def test_bundle_never_raises(self):
        broken = mock.Mock()
        broken.stats.side_effect = RuntimeError("x")
        broken.recent_events.side_effect = RuntimeError("x")
        broken.path = self.home / "jobwatch.db"
        self.assertIn("could not be read", diagnostics.bundle(broken))


if __name__ == "__main__":
    unittest.main()
