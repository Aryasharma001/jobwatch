"""funnel.py: the last 24 hours' apply funnel (runs started, what went out, Needs you by reason, per site), what waits in Needs
you now (by reason, after a browser run or not), the Diagnostics text (counts and question labels only) and the dashboard line."""
from __future__ import annotations

import os
import shutil
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from jobwatch import funnel
from jobwatch.applyqueue import OPENED_NOTE
from jobwatch.db import Store
from jobwatch.models import Fit, Job

URLS = {"greenhouse": "https://boards.greenhouse.io/acme/jobs/%d", "lever": "https://jobs.lever.co/acme/%d",
        "workday": "https://acme.wd5.myworkdayjobs.com/en-US/External/job/Remote/Engineer_R%d",
        "linkedin": "https://www.linkedin.com/jobs/view/%d/", "site": "https://careers.globex.example.com/jobs/%d",
        "remoteok": "https://remoteok.com/remote-jobs/%d"}
SIGNED_OUT = ("jobwatch's Indeed window is not signed in. Sign in to Indeed in jobwatch's window (Settings, Signed-in sites, "
              "Sign in, then I'm signed in).")
CASES = [   # (source, status, note, started a run)
    ("greenhouse", "SUBMITTED", "auto-submitted", True), ("greenhouse", "UNCONFIRMED", "submit not confirmed", True),
    ("greenhouse", "NEEDS_HUMAN", "missing: Notice period [1 required question(s) need you]", False),
    ("greenhouse", "NEEDS_HUMAN", "a CAPTCHA page", True), ("lever", "SUBMITTED", "marked as applied by you", False),
    ("lever", "NEEDS_HUMAN", "missing: Why us? [essay / free text]", True), ("lever", "ERROR", "the form did not load", True),
    ("workday", "NEEDS_HUMAN", "the page asks for a security code sent to your email", True),
    ("linkedin", "NEEDS_HUMAN", OPENED_NOTE, True), ("site", "NEEDS_HUMAN", SIGNED_OUT, False),
    ("site", "SKIPPED", "site not automated", False), ("remoteok", "NO_BROWSER", "no browser could start", True),
    ("remoteok", "NEEDS_HUMAN", "something odd happened", False),
]


class Funnel(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="jobwatch-funnel-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.store = Store(Path(self.tmp) / "jobwatch.db")
        self.addCleanup(self.store.close)
        jobs = [Job(source=src, company="Initech", token="t", id=str(i), title="Secret Title %d" % i, location="Remote",
                    url=URLS[src] % (100 + i)) for i, (src, *_rest) in enumerate(CASES)]
        self.ids = self.store.upsert_jobs(jobs, [Fit("strong", 90)] * len(jobs))
        for jid, (_src, status, note, started) in zip(self.ids, CASES):
            self.store.set_application(jid, "QUEUED", "queued")
            if started:
                self.store.add_application_event(jid, "server", "started", "started")
            self.store.set_application(jid, status, note)
        old = self.ids[0]                                   # a row older than the period does not count
        with self.store._tx() as db:
            db.execute("UPDATE application_events SET time = ? WHERE job_id = ? AND kind = 'started'",
                       ((datetime.now() - timedelta(days=2)).isoformat(timespec="seconds"), old))

    def test_the_last_24_hours_by_outcome_reason_and_site(self):
        f = funnel.last_24h(self.store)
        t = f["total"]
        self.assertEqual(t["attempts"], 7, "runs started in the period (the older one is left out)")
        self.assertEqual((t["submitted"], t["confirmed"], t["unconfirmed"], t["by_you"]), (3, 1, 1, 1))
        self.assertEqual(t["needs"], 7)
        self.assertEqual(t["reasons"], dict.fromkeys(("question", "essay", "captcha", "code", "sign-in", "opened", "other"), 1))
        self.assertEqual((t["skipped"], t["errors"], t["no_browser"]), (1, 1, 1))
        s = f["sites"]
        self.assertEqual((s["greenhouse"]["attempts"], s["greenhouse"]["submitted"], s["greenhouse"]["needs"]), (2, 2, 2))
        self.assertEqual(s["greenhouse"]["reasons"]["captcha"], 1)
        self.assertEqual((s["lever"]["by_you"], s["lever"]["errors"], s["lever"]["reasons"]["essay"]), (1, 1, 1))
        self.assertEqual(s["workday"]["reasons"]["code"], 1)
        self.assertEqual(s["linkedin"]["reasons"]["opened"], 1)
        self.assertEqual((s["signed-in sites"]["reasons"]["sign-in"], s["signed-in sites"]["skipped"]), (1, 1))
        self.assertEqual((s["other"]["no_browser"], s["other"]["reasons"]["other"]), (1, 1))
        self.assertEqual(sum(c["needs"] for c in s.values()), t["needs"])

    def test_needs_you_now_by_reason_and_browser_run(self):
        with mock.patch("jobwatch.engine.APPLY.live_ids", return_value=set()):
            w = funnel.waiting_now(self.store)
        self.assertEqual(w["total"], 7)
        self.assertEqual(sum(w["reasons"].values()), 7)
        self.assertEqual((w["after_run"], w["without_run"]), (4, 3))

    def test_the_text_has_counts_and_question_labels_only(self):
        f = funnel.last_24h(self.store)
        with mock.patch("jobwatch.engine.APPLY.live_ids", return_value=set()):
            w = funnel.waiting_now(self.store)
        groups = [SimpleNamespace(label="What is your notice period, in days, counted from the day you accept our offer please?",
                                  job_ids=[1, 2, 3], sensitive=False),
                  SimpleNamespace(label="Gender", job_ids=[4], sensitive=True)]
        limit = {"cap": 10, "applied": 10, "left": 0, "since": "2026-12-30T00:00:00"}
        text = "\n".join(funnel.text(f, limit, w, groups, held=12))
        self.assertIn("All sites: 7 runs started, 3 submitted (confirmed 1, not confirmed 1, marked by you 1), 7 parked in Needs "
                      "you (question 1, essay 1, CAPTCHA 1, emailed code 1, sign-in 1, opened, not confirmed 1, other 1), "
                      "1 skipped, 1 errors, 1 without a browser", text)
        self.assertIn("  greenhouse: 2 runs started, 2 submitted", text)
        self.assertNotIn("  ashby:", text, "a site with nothing to say is left out")
        self.assertIn("Daily limit: 10 a day. This cap day (since 00:00) 10 applications counted toward it, 0 left; it stops new "
                      "applications until the next cap day.", text)
        self.assertIn("Ready to go but held back by the daily limit: 12.", text)
        self.assertIn("Needs you now: 7 (", text)
        self.assertIn("4 of them were parked after a browser run reached the form, 3 without one", text)
        self.assertIn('  3 jobs  "%s..."' % groups[0].label[:60], text)
        self.assertEqual(len(groups[0].label[:60]), 60)
        self.assertIn('  1 job  "Gender", sensitive', text)
        for private in ("Secret Title", "Initech", "globex", "acme"):
            self.assertNotIn(private, text)

    def test_the_dashboard_line(self):
        f = funnel.last_24h(self.store)
        self.assertEqual(funnel.dashboard_line(f, 4), "Last 24 hours: 3 submitted, 7 parked in Needs you (top reason: question), "
                                                      "4 waiting for the daily limit.")
        empty = {"total": {"submitted": 0, "needs": 0, "reasons": {k: 0 for k in funnel.REASONS}}}
        self.assertEqual(funnel.dashboard_line(empty, 0),
                         "Last 24 hours: 0 submitted, 0 parked in Needs you, 0 waiting for the daily limit.")

    def test_held_by_the_daily_limit(self):
        self.assertEqual(funnel.held_by_limit({"cap": {"left": 0}, "ready": 5, "retries": 2, "in_flight": 9}), 7)
        self.assertEqual(funnel.held_by_limit({"cap": {"left": 3}, "ready": 5, "retries": 2}), 0)
        self.assertEqual(funnel.held_by_limit({"cap": {"left": None}, "ready": 5}), 0, "practice mode has no limit")
        self.assertEqual(funnel.held_by_limit(None), 0)


if __name__ == "__main__":
    os.environ.setdefault("JOBWATCH_NO_OS_NOTIFY", "1")
    unittest.main()
