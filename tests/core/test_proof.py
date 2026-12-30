"""proof.py: the permanent record of every sent application (what was sent, with which resume, what the site said), the one
small screenshot kept 60 days, and the hooks every lane calls when a run ends SUBMITTED or UNCONFIRMED. Fake runners and pages
only: no browser, no network, nothing is submitted anywhere. Fictional data; sentinel values prove what is never stored."""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import time
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from jobwatch import applyqueue, engine, paths, proof, record
from jobwatch.ext import guard
from jobwatch.ext import outcome as ext_outcome
from jobwatch.models import Profile

from tests.web.helpers import Base, mk_job
from tests.apply import linkedin_fakes as _li_fakes
from tests.web import test_linkedin_lane as _linkedin_lane
from tests.web import test_sessions_lane as _sessions_lane
from tests.web.test_applyqueue import QueueBase, wait_for

PAY = "SENTINEL-PAY-77"
RESUME = b"%PDF-1.4 SENTINEL-RESUME-CONTENTS"
DESCRIPTION = "Build payment services in Go and Postgres. 3+ years of backend work."


def ai_row(label, answer):
    return dict(record.answer_row(label, answer, "saved rule: " + label.lower(), True, True), source="your AI model",
                basis='your resume or profile says "4 years of Go"')


def sent_rows(resume_path):
    return [record.answer_row("Email", "test@example.com", "profile: email", True, True),
            record.answer_row("Why do you want to join?", "I like building payment systems", "saved rule: why join", True, True),
            ai_row("Years of experience with Go", "4"),
            record.answer_row("Expected salary", PAY, "profile: your pay 30 LPA", True, True),
            record.answer_row("Resume", resume_path, "resume file", True, True, kind="file"),
            record.missing_row("Anything else?", "no saved answer")]


class ProofBase(Base):
    def setUp(self):
        super().setUp()
        self.resume = os.path.join(self.tmp, "resume.pdf")
        with open(self.resume, "wb") as f:
            f.write(RESUME)
        self.apply.answers = {"rules": [], "resume_path": self.resume, "first_name": "Test", "email": "test@example.com"}

    def job(self, i, company="Acme Corp", title="Backend Engineer"):
        j = mk_job(i, title, company=company, token=company.lower().replace(" ", ""), desc=DESCRIPTION)
        return self.store.upsert_jobs([j], [self.match.score(j, Profile())])[0]

    def sent(self, jid, status="SUBMITTED", note="auto-submitted", rows=None, confirmation="Thank you for applying to Acme Corp",
             shot=""):
        """What a lane writes for one run, in its order: queued, started, the answers, the status, the confirmation."""
        self.store.set_application(jid, "QUEUED", "waiting to start")
        self.store.add_application_event(jid, "server", "started", "the application started")
        rows = sent_rows(self.resume) if rows is None else rows
        if rows:
            self.store.add_application_event(jid, "server", "answer_summary", record.summary_text(rows),
                                         record.summary_data(rows))
        self.store.set_application(jid, status, note)
        if status == "SUBMITTED" and confirmation:
            data = {"url": "job-boards.example.com/acme/thanks"}
            if shot:
                data["screenshot"] = shot
            self.store.add_application_event(jid, "server", "confirmation", confirmation, data)

    def small_shot(self, name="20261230-101500-abc.jpg"):
        p = paths.sent_screenshots_dir() / name
        p.write_bytes(b"\xff\xd8 small jpeg")
        return name


class Record(ProofBase):
    def test_a_sent_application_keeps_what_was_sent(self):
        jid = self.job(1)
        shot = self.small_shot()
        self.sent(jid, shot=shot)
        self.assertIsNotNone(proof.capture(self.store, jid))
        r = proof.record(self.store, jid)
        self.assertEqual((r["job_id"], r["title"], r["company"], r["url"], r["status"], r["via"]),
                         (jid, "Backend Engineer", "Acme Corp", "https://example.com/acmecorp/1", "SUBMITTED", "server"))
        self.assertEqual(r["description_snapshot"], DESCRIPTION)
        self.assertEqual((r["resume_name"], r["resume_sha256"]), ("resume.pdf", hashlib.sha256(RESUME).hexdigest()))
        self.assertEqual([(a["label"], a["source"]) for a in r["answers"]],
                         [("Email", "your facts"), ("Why do you want to join?", "saved answer"),
                          ("Years of experience with Go", "AI"), ("Expected salary", "your facts"), ("Resume", "your facts")],
                         "only what was sent, each with where it came from")
        ai = r["answers"][2]
        self.assertEqual((ai["answer"], ai["edit"]), ("4", "/ai-answers"))
        self.assertIn("4 years of Go", ai["detail"])
        self.assertEqual(r["answers"][1]["edit"], "/profile#rules")
        self.assertEqual(r["answers"][3]["answer"], "", "a pay answer is never stored")
        self.assertEqual(r["confirmation"], "Thank you for applying to Acme Corp")
        self.assertEqual(r["confirmation_url"], "job-boards.example.com/acme/thanks")
        self.assertEqual(r["sent_at"], self.store.application_history(jid, 1)[0]["time"])
        self.assertEqual(r["screenshot"], shot, "the file name only: the page serves it from screenshots/sent")
        self.assertTrue(r["recorded"])
        con = sqlite3.connect(str(self.store.path))
        [(blob,)] = con.execute("SELECT data FROM proofs WHERE job_id = ?", (jid,)).fetchall()
        con.close()
        for secret in (PAY, "SENTINEL-RESUME-CONTENTS", self.tmp, os.path.realpath(self.tmp)):
            self.assertNotIn(secret, blob, "no pay answer, resume content or folder path is stored")
        self.assertNotIn(PAY, json.dumps(r))
        for folder in (self.tmp, os.path.realpath(self.tmp)):
            self.assertNotIn(folder, json.dumps(r), "no filesystem path anywhere in the record")

    def test_the_record_outlives_the_log_the_posting_and_the_resume(self):
        jid = self.job(1)
        self.sent(jid)
        proof.capture(self.store, jid)
        before = proof.record(self.store, jid)
        self.store.update_description(jid, "The posting was edited later.")
        con = sqlite3.connect(str(self.store.path))
        con.execute("DELETE FROM application_events")
        con.commit()
        con.close()
        with open(self.resume, "wb") as f:
            f.write(b"%PDF-1.4 a newer resume")
        self.assertEqual(proof.record(self.store, jid), before)

    def test_an_unconfirmed_run_keeps_only_its_small_picture_never_the_full_page(self):
        jid = self.job(1)
        big = paths.screenshots_dir() / "abc123.png"
        big.write_bytes(b"\x89PNG full page" * 1000)
        self.sent(jid, "UNCONFIRMED", f"submitted but no confirmation page was detected; screenshot: {big}")
        proof.capture(self.store, jid)
        r = proof.record(self.store, jid)
        self.assertEqual((r["status"], r["confirmation"], r["screenshot"]), ("UNCONFIRMED", "", ""),
                         "no small picture was taken: nothing is kept rather than the big file")
        self.assertEqual([p.name for p in paths.sent_screenshots_dir().iterdir()], [])
        self.assertTrue(big.exists(), "the screenshots folder keeps its own rules")
        self.assertNotIn(str(big), json.dumps(r))
        self.assertNotIn(os.path.realpath(self.tmp), json.dumps(r))
        self.assertTrue(engine.submit_clicked(self.store, jid))
        other = self.job(2, "Globex")
        small = self.small_shot("20261230-101600-def.jpg")
        self.sent(other, "UNCONFIRMED", "submitted but no confirmation page was detected")
        proof.capture(self.store, other, small)
        self.assertEqual(proof.record(self.store, other)["screenshot"], small)

    def test_a_kept_picture_that_is_gone_is_no_longer_named(self):
        jid = self.job(1)
        shot = self.small_shot()
        self.sent(jid, shot=shot)
        proof.capture(self.store, jid)
        (paths.sent_screenshots_dir() / shot).unlink()
        self.assertEqual(proof.record(self.store, jid)["screenshot"], "")

    def test_answers_of_an_earlier_run_never_join_a_later_one(self):
        jid = self.job(1)
        self.store.add_application_event(jid, "server", "answer_summary", "1 of 1", record.summary_data(sent_rows(self.resume)))
        self.store.set_application(jid, "NEEDS_HUMAN", "missing: Visa? [work authorisation]")
        self.store.set_job_state(jid, "applied_manually")
        self.store.set_application(jid, "SUBMITTED", "marked as applied by you", via="you")
        proof.capture(self.store, jid)
        r = proof.record(self.store, jid)
        self.assertEqual((r["via"], r["answers"], r["resume_name"], r["resume_sha256"]), ("you", [], "", ""))

    def test_a_resume_that_changed_since_is_named_but_not_vouched_for(self):
        jid = self.job(1)
        rows = [record.answer_row("Resume", "/somewhere/old-cv.pdf", "resume file", True, True, kind="file")]
        self.sent(jid, rows=rows)
        proof.capture(self.store, jid)
        self.assertEqual(proof.record(self.store, jid)["resume_name"], "old-cv.pdf")
        self.assertEqual(proof.record(self.store, jid)["resume_sha256"], "")

    def test_one_record_per_sent_application(self):
        jid = self.job(1)
        self.sent(jid)
        first = proof.capture(self.store, jid)
        self.assertEqual(proof.capture(self.store, jid), first, "the same run twice is one record")
        con = sqlite3.connect(str(self.store.path))
        self.assertEqual(con.execute("SELECT COUNT(*) FROM proofs").fetchone()[0], 1)
        con.close()

    def test_a_job_never_sent_has_no_record_and_capture_writes_none(self):
        jid = self.job(1)
        self.store.set_application(jid, "NEEDS_HUMAN", "missing: Visa? [work authorisation]")
        self.assertIsNone(proof.capture(self.store, jid))
        self.assertEqual(proof.record(self.store, jid), {})
        self.assertEqual(proof.record(self.store, 99999), {})

    def test_an_application_sent_before_records_existed_is_shown_from_what_is_left(self):
        jid = self.job(1)
        self.sent(jid)
        r = proof.record(self.store, jid)
        self.assertEqual((r["title"], r["confirmation"], r["recorded"]),
                         ("Backend Engineer", "Thank you for applying to Acme Corp", False))

    def test_capture_never_raises(self):
        broken = mock.Mock()
        broken.get_job.side_effect = RuntimeError("database is locked")
        self.assertIsNone(proof.capture(broken, 1))
        self.assertEqual(proof.record(broken, 1), {})
        self.assertEqual(proof.recent(broken, "applied"), [])


class Recent(ProofBase):
    def test_applied_and_sent_without_confirmation_are_apart_newest_first(self):
        done = [self.job(i, f"Firm {i}") for i in (1, 2, 3)]
        for jid in done:
            self.sent(jid)
            proof.capture(self.store, jid)
        maybe = self.job(4, "Globex")
        self.sent(maybe, "UNCONFIRMED", "submitted but no confirmation page was detected")
        proof.capture(self.store, maybe)
        waiting = self.job(5, "Initech")
        self.store.set_application(waiting, "NEEDS_HUMAN", "missing: Visa? [work authorisation]")
        with mock.patch.object(engine, "bucket", None, create=True):
            applied = proof.recent(self.store, "applied", 2, 0)
            self.assertEqual([r["job_id"] for r in applied], [done[2], done[1]])
            self.assertEqual([r["job_id"] for r in proof.recent(self.store, "applied", 2, 2)], [done[0]])
            unconfirmed = proof.recent(self.store, "sent_unconfirmed", 10, 0)
            self.assertEqual([r["job_id"] for r in unconfirmed], [maybe])
            self.assertEqual(proof.recent(self.store, "waiting", 10, 0), [])
        for r in applied + unconfirmed:
            self.assertIs(r["apply_again"], False, "a sent application is never offered again")
        self.assertEqual((applied[0]["bucket"], unconfirmed[0]["bucket"]), ("applied", "sent_unconfirmed"))

    def test_the_bucket_of_the_queue_model_wins_when_it_exists(self):
        jid = self.job(1)
        self.sent(jid)
        proof.capture(self.store, jid)
        with mock.patch.object(engine, "bucket", lambda row: "sent_unconfirmed", create=True):
            self.assertEqual([r["job_id"] for r in proof.recent(self.store, "sent_unconfirmed")], [jid])
            self.assertEqual(proof.recent(self.store, "applied"), [])


class Screenshots(ProofBase):
    def test_sent_screenshots_live_60_days_and_the_folder_is_capped(self):
        folder = paths.sent_screenshots_dir()
        now = time.time()
        for name, age_days, size in (("old.jpg", 61, 10), ("month.jpg", 30, 10), ("new.jpg", 0.5, 10)):
            p = folder / name
            p.write_bytes(b"x" * size)
            os.utime(p, (now - age_days * 86400, now - age_days * 86400))
        out = paths.sweep_sent_screenshots(now=now)
        self.assertEqual(sorted(p.name for p in folder.iterdir()), ["month.jpg", "new.jpg"])
        self.assertEqual(out["deleted"], 1)
        paths.sweep_sent_screenshots(now=now, max_bytes=10)
        self.assertEqual(sorted(p.name for p in folder.iterdir()), ["new.jpg"], "over the cap the oldest go first")
        self.assertEqual(paths.SENT_SCREENSHOT_DAYS, 60)
        self.assertGreaterEqual(paths.SENT_SCREENSHOT_MAX_BYTES, 2 * 1024 ** 3, "60 days of small pictures fit")

    def test_the_screenshot_sweep_of_three_days_never_reaches_sent_ones(self):
        p = paths.sent_screenshots_dir() / "kept.jpg"
        p.write_bytes(b"x")
        old = time.time() - 10 * 86400
        os.utime(p, (old, old))
        paths.sweep_screenshots([], now=time.time())
        self.assertTrue(p.exists())

    def test_a_confirmation_takes_one_small_screenshot(self):
        from jobwatch.apply import runner
        taken, got = [], {}

        class Page:
            url = "https://job-boards.example.com/acme/thanks?x=1"

            def screenshot(self, **kw):
                taken.append(kw)
                with open(kw["path"], "wb") as f:
                    f.write(b"\xff\xd8 jpeg")

        with mock.patch.object(runner, "_body", return_value="Thank you for applying"):
            runner._confirmed(Page(), lambda kind, data: got.update({kind: data}))
        [kw] = taken
        self.assertEqual((kw.get("type"), kw.get("full_page", False)), ("jpeg", False))
        self.assertLessEqual(kw.get("quality", 100), 60)
        name = got["confirmation"]["screenshot"]
        self.assertEqual(os.path.dirname(kw["path"]), str(paths.sent_screenshots_dir()))
        self.assertEqual(os.path.basename(kw["path"]), name)

        class Broken(Page):
            def screenshot(self, **kw):
                raise RuntimeError("the page closed")

        got.clear()
        with mock.patch.object(runner, "_body", return_value="Thank you for applying"):
            runner._confirmed(Broken(), lambda kind, data: got.update({kind: data}))
        self.assertNotIn("screenshot", got["confirmation"], "no picture, the confirmation still counts")

    def test_an_unconfirmed_end_takes_one_small_picture_too(self):
        from jobwatch.apply import runner
        taken, got = [], {}

        class Page:
            url = "https://job-boards.example.com/acme/apply"

            def screenshot(self, **kw):
                taken.append(kw)
                with open(kw["path"], "wb") as f:
                    f.write(b"\xff\xd8 jpeg")

        out = runner._unconfirmed(Page(), lambda kind, data: got.update({kind: data}), "a note")
        self.assertEqual(out, ("UNCONFIRMED", "a note"))
        [kw] = taken
        self.assertEqual((kw.get("type"), kw.get("quality"), kw.get("full_page", False)), ("jpeg", 50, False))
        self.assertEqual(got["sent_screenshot"]["screenshot"], os.path.basename(kw["path"]))
        got.clear()
        self.assertEqual(runner._unconfirmed(None, lambda kind, data: got.update({kind: data}), "n"), ("UNCONFIRMED", "n"))
        self.assertEqual(got, {}, "no page: no picture and nothing big instead")

    def test_the_lanes_keep_the_screenshot_name_with_the_confirmation(self):
        jid = self.job(1)
        applyqueue._log_confirmation(self.store, jid, {"text": "Thanks", "url": "https://example.com/t?q=1",
                                                       "screenshot": "20261230-a.jpg"})
        [e] = [e for e in self.store.application_events(jid) if e["kind"] == "confirmation"]
        self.assertEqual(e["data"], {"url": "example.com/t", "screenshot": "20261230-a.jpg"})


class Extension(ProofBase):
    def test_a_result_from_the_extension_writes_the_record(self):
        jid = self.job(1)
        st = guard.State(store=self.store)
        ext_outcome.record(self.store, st, self.store.get_job(jid), "submitted", "", True, {},
                           {"text": "Thanks for applying", "url": "https://example.com/acme/thanks"})
        r = proof.record(self.store, jid)
        self.assertEqual((r["status"], r["via"], r["confirmation"], r["recorded"]),
                         ("SUBMITTED", "extension", "Thanks for applying", True))
        other = self.job(2, "Globex")
        ext_outcome.record(self.store, guard.State(store=self.store), self.store.get_job(other), "submitted", "", False, {})
        self.assertEqual(proof.record(self.store, other)["status"], "UNCONFIRMED")
        self.assertTrue(proof.record(self.store, other)["recorded"])


class ServerLane(QueueBase):
    def test_an_unconfirmed_server_run_keeps_its_small_picture(self):
        shot = "20261230-101700-aaa.jpg"

        def run_apply(job, answers, *, auto_submit, on_event=lambda l, m: None, headless=False, unattended=False,
                      strict_captcha=False, on_record=None):
            (paths.sent_screenshots_dir() / shot).write_bytes(b"\xff\xd8 jpeg")
            on_record("sent_screenshot", {"screenshot": shot})
            return "UNCONFIRMED", "submitted but no confirmation page was detected"

        self.apply.run_apply = run_apply
        jid = self.strong(1, "Acme Corp")
        self.assertTrue(self.auto(jid))
        self.assertTrue(wait_for(lambda: proof.record(self.store, jid).get("recorded")))
        self.assertEqual(proof.record(self.store, jid)["screenshot"], shot)

    def test_a_server_run_that_ends_submitted_writes_the_record(self):
        jid = self.strong(1, "Acme Corp")
        self.assertTrue(self.auto(jid))
        self.assertTrue(wait_for(lambda: self.status_of(jid) == "SUBMITTED"))
        self.assertTrue(wait_for(lambda: proof.record(self.store, jid).get("recorded")))
        r = proof.record(self.store, jid)
        self.assertEqual((r["status"], r["company"], r["via"]), ("SUBMITTED", "Acme Corp", "server"))


class MarkedByYou(ProofBase):
    def test_marking_a_job_applied_writes_the_record(self):
        from jobwatch.web.routes import jobs as jobs_route
        jid = self.job(1)
        app = SimpleNamespace(store=self.store, flash=lambda *a, **k: None, not_found=lambda: "404")
        req = SimpleNamespace(f=lambda k, d="": d)
        with mock.patch.object(engine.APPLY, "request_refill", lambda store: None):
            jobs_route.job_action(app, req, str(jid), "applied")
        r = proof.record(self.store, jid)
        self.assertEqual((r["status"], r["via"], r["recorded"]), ("SUBMITTED", "you", True))


class SessionLane(_sessions_lane.LaneBase):
    def test_a_signed_in_site_run_that_ends_submitted_writes_the_record(self):
        self.on()
        jid = self.job(1)
        self.flow.submit = True
        self.flow.result = ("SUBMITTED", "confirmed by the site")
        self.send(jid)
        self.wait()
        self.assertEqual(self.app(jid)[0], "SUBMITTED")
        r = proof.record(self.store, jid)
        self.assertEqual((r["status"], r["recorded"], r["company"]), ("SUBMITTED", True, "Acme Corp"))


class LinkedInLane(_linkedin_lane.LaneBase):
    def test_a_linkedin_run_that_ends_submitted_writes_the_record(self):
        self.on()
        self.use_site(lambda: _li_fakes.FakeLinkedIn(steps=[_li_fakes.CONTACT, _li_fakes.QUESTIONS, _li_fakes.REVIEW]))
        jid = self.add()["jobs"][0]["id"]
        self.wait()
        self.assertEqual(self.app(jid)[0], "SUBMITTED")
        r = proof.record(self.store, jid)
        self.assertEqual((r["status"], r["recorded"]), ("SUBMITTED", True))
        self.assertTrue(r["answers"], "the answers LinkedIn's form got are in the record")
