"""Copy diagnostics and the log file scrub adversarial strings (word boundaries, two-letter names, phone=, %40, file names with
spaces, the log file gets the person's own values), and quiet mode ends with one summary of the alerts it held (fake clock, a
stubbed OS alert). No browser, no network; Test User / test@example.com only."""
from __future__ import annotations

import json
import os
import tempfile
import time
import unittest
from datetime import datetime
from unittest import mock

from jobwatch import diagnostics, notify

PRIVATE = ["Test User", "Test", "User", "Li", "test@example.com", "+1 555 0100", "Test User Resume.pdf"]
CASES = (
    ("applications by latest status", "applications by latest status"),
    ("Hello Test User, the form is filled", "Hello <private>, the form is filled"),
    ("Contest results: Testing Users", "Contest results: Testing Users"),
    ("last_name=Li; Linux; Lima", "last_name=<private>; Linux; Lima"),
    ("Li", "Li"),
    ("phone=5550100123 and user_phone: +91 98450 12345", "phone=<phone> and user_phone: <phone>"),
    ("email=test%40example.com, other=a.b%2Bc%40example.org", "email=<email>, other=<email>"),
    ("C:\\Users\\Firm Person\\Documents\\cv.pdf", "C:\\Users\\<user>\\Documents\\<file>"),
    ("/home/someone/Resume Final.docx", "/home/<user>/<file>"),
    ("upload of 'Test User - Resume (2026).pdf' failed", "upload of '<file>' failed"),
    ("uploaded Test User Resume.pdf to the form", "uploaded <private> to the form"),
    ("gh_jid=4012345678 at 2026-12-28 07:30", "gh_jid=4012345678 at 2026-12-28 07:30"),
)


class Scrub(unittest.TestCase):
    def test_adversarial_strings(self):
        for raw, want in CASES:
            self.assertEqual(diagnostics.scrub(raw, PRIVATE), want, raw)

    def test_one_letter_values_are_never_scrubbed(self):
        self.assertEqual(diagnostics.scrub("a=b", ["b"]), "a=b")

    def test_the_log_file_gets_the_persons_own_values(self):
        with tempfile.TemporaryDirectory() as home, mock.patch.dict(os.environ, {"JOBWATCH_HOME": home}):
            with open(os.path.join(home, "answers.json"), "w", encoding="utf-8") as f:
                json.dump({"first_name": "Test", "last_name": "Li", "email": "test@example.com"}, f)
            with mock.patch.object(diagnostics, "_private_values", return_value=["Test", "Li", "Test Li"]):
                diagnostics._private_cache.update(at=None)
                diagnostics.log_line("error", "FileNotFoundError: 'Test Li cover.pdf' for last_name=Li in latest run", home)
                diagnostics.log_exception("apply job 1", FileNotFoundError("C:\\x\\Test Li Resume (1).pdf"))
            text = diagnostics.log_path(__import__("pathlib").Path(home)).read_text(encoding="utf-8")
            diagnostics._private_cache.update(at=None)
        self.assertNotIn("Test", text.replace("latest", ""))
        self.assertNotIn("=Li", text)
        self.assertIn("latest run", text)

    def test_the_private_values_hold_the_full_name(self):
        from jobwatch.apply import answers
        with mock.patch.object(answers, "load_answers", return_value={"first_name": "Test", "last_name": "User"}):
            self.assertIn("Test User", diagnostics._private_values())


class QuietSummary(unittest.TestCase):
    def setUp(self):
        notify.reset_limits()
        notify.clear_feed()
        self.addCleanup(notify.reset_limits)
        self.addCleanup(notify.clear_feed)
        self.now = [datetime(2026, 12, 27, 22, 0).timestamp()]
        self.sent = []
        for p in (mock.patch.object(notify, "OS_ENABLED", True), mock.patch.object(notify, "_clock", lambda: self.now[0]),
                  mock.patch.object(notify, "_spawn", lambda fn, *a: fn(*a)),
                  mock.patch.object(notify, "_schedule", lambda delay, fn: mock.Mock(cancel=lambda: None, fn=fn)),
                  mock.patch.object(notify, "_os_alert", lambda t, m, loud, speak: self.sent.append((t, m, loud)))):
            p.start()
            self.addCleanup(p.stop)

    def test_250_alerts_while_quiet_give_one_summary_when_quiet_ends(self):
        notify.set_quiet(True)
        for i in range(250):
            notify.notify("Needs you: Firm %d" % i, "Backend Engineer", True)
        notify.notify("Applied: Firm 999", "Backend Engineer", False)
        self.now[0] += 9 * 3600
        self.assertEqual(self.sent, [])
        notify.set_quiet(False)
        at = time.strftime("%H:%M", time.localtime(datetime(2026, 12, 27, 22, 0).timestamp()))
        self.assertEqual(self.sent, [("jobwatch: alerts while quiet", "251 alerts arrived while alerts were quiet since %s: 250 "
                                      "are about jobs that need you. Every one is in jobwatch's alert list and in Needs you."
                                      % at, True)])
        feed = notify.alerts_since(0, limit=5000)
        self.assertEqual(len(feed), 252, "every alert and the summary stay in the feed")
        self.assertEqual(feed[-1]["kind"], "quiet_summary")
        notify.set_quiet(False)
        notify.set_quiet(True)
        notify.set_quiet(False)
        self.assertEqual(len(self.sent), 1, "only once, and nothing for a quiet spell without alerts")
        self.assertEqual(notify.limit_stats()["quiet_summaries"], 1)

    def test_held_loud_alerts_whose_summary_falls_in_quiet_mode_are_told_later(self):
        for i in range(5):
            notify.notify("Needs you: Firm %d" % i, "x", True)
        self.assertEqual(len(self.sent), 3)
        notify.set_quiet(True)
        notify._send_summary()
        self.assertEqual(len(self.sent), 3)
        notify.set_quiet(False)
        self.assertEqual(len(self.sent), 4)
        self.assertTrue(self.sent[-1][1].startswith("2 alerts arrived while alerts were quiet"), self.sent[-1])

    def test_one_alert_and_soft_ones_are_worded_plainly(self):
        self.assertEqual(notify.quiet_summary_text(1, 1, self.now[0]).split(": ", 1)[1],
                         "it is about a job that needs you. Every one is in jobwatch's alert list and in Needs you.")
        self.assertTrue(notify.quiet_summary_text(3, 0, self.now[0]).endswith("since %s. Every one is in jobwatch's alert list."
                                                                             % time.strftime("%H:%M",
                                                                                             time.localtime(self.now[0]))))

    def test_the_feed_drops_the_oldest_first_past_its_cap(self):
        for i in range(notify.FEED_MAX + 5):
            notify.push_alert("t%d" % i, "m")
        feed = notify.alerts_since(0, limit=5000)
        self.assertEqual((len(feed), feed[0]["title"], feed[-1]["title"]),
                         (1000, "t5", "t%d" % (notify.FEED_MAX + 4)))


if __name__ == "__main__":
    unittest.main()
