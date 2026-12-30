"""The four places (Today, Matches, Applications, Settings) and Setup: the navigation, what each shows, the Auto gate, Pause,
the buckets, Copy answers, the resume upload and the browser fix. Uses the other streams' interfaces where they exist and their
fallbacks otherwise."""
from __future__ import annotations

import base64
import os
import re
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest import mock

from jobwatch import engine
from jobwatch.models import Job, Profile
from jobwatch.web.routes import _mvp
from jobwatch.web.routes import setup as setup_route
from jobwatch.web.ui import shell

from tests.web.helpers import WebBase, mk_job
from tests.web.ui.lint import assert_clean_page


WAITING_CHIP = re.compile(r'bucket=waiting" class="chip chip--link"[^>]*><span>Waiting for you</span>'
                          r'<span class="chip__count">(\d+)<')


def out_of_retries(store, jid, note):
    """An ERROR after every attempt the bounded retry allows (engine.retrying_ids): Failed, not in progress."""
    for _ in range(getattr(engine, "APPLY_RETRIES", 2) + 1):
        store.set_application(jid, "QUEUED", "")
    store.set_application(jid, "ERROR", note)


def rail_links(body: str):
    nav = body.split('<ul class="rail__nav">', 1)[1].split("</ul>", 1)[0]
    return re.findall(r'href="([^"]+)" class="rail__link"', nav)


class Places(WebBase):
    def setUp(self):
        super().setUp()
        p = engine.load_profile()
        p.families, p.locations = ["backend"], ["India"]
        engine.save_profile(p)

    def job(self, i, title="Backend Engineer", source="greenhouse", status=None, note="test"):
        j = mk_job(i, title, source=source, company="Firm %d" % i)
        jid = self.store.upsert_jobs([j], [self.match.score(j, Profile())])[0]
        if status:
            self.store.set_application(jid, status, note)
        return jid

    def test_the_navigation_has_four_places_and_the_rest_is_under_settings(self):
        for path in ("/", "/matches", "/applications", "/settings", "/jobs", "/needs-you", "/setup"):
            with self.subTest(path=path):
                status, _h, body = self.get(path)
                self.assertEqual(status, 200)
                self.assertEqual(rail_links(body), ["/", "/matches", "/applications", "/settings"])
                assert_clean_page(body)
        advanced = self.get("/settings")[2].split('id="advanced"', 1)[1]
        for href, _label, _what in shell.MORE_PAGES:
            self.assertIn('href="%s"' % href, advanced)
        for old in ("/jobs", "/needs-you", "/companies", "/last-night", "/before-tonight", "/search", "/profile", "/welcome",
                    "/dashboard"):
            self.assertEqual(self.get(old)[0], 200, old)

    def test_today_counts_the_morning_line_and_the_folded_dashboard(self):
        held = self.job(1, status="NEEDS_HUMAN", note="missing: Notice period [1 required question(s) need you]")
        self.job(2, status="FILLED", note="filled, waiting for you")
        self.job(3, status="FILLED", note="filled, waiting for you")
        box = {"groups": [{"key": "k", "label": "Notice period", "kind": "", "options": [], "sensitive": False, "unlocks": 1,
                           "job_ids": [held]}], "checks": [], "more": 0}
        with mock.patch.object(engine, "inbox", create=True, return_value=box):
            body = self.get("/")[2]
        self.assertIn("<title>Today - jobwatch</title>", body)
        self.assertIn("Sent 0 (proof) · 1 need you · 2 ready to finish", body)
        for href in ("/applications?bucket=applied", "/applications?bucket=waiting"):
            self.assertIn('href="%s"' % href, body)
        self.assertIn('id="today-matches"', body)
        self.assertIn('href="/diagnostics"', body)
        more = body.split('id="today-more"', 1)[1]
        self.assertIn('id="dash-top"', more, "the dashboard is still there, folded")
        self.assertRegex(body, r"Daily limit: \d+ of 10 used")

    def test_auto_is_refused_until_setup_is_complete(self):
        body = self.get("/")[2]
        self.assertIn('href="/setup"', body)
        self.assertNotIn('name="auto_mode" value="auto"', body.split('class="today__controls"', 1)[1].split("</div>", 2)[0])
        s, h, _ = self.post("/start/mode", {"auto_mode": "auto", "next": "/"})
        self.assertEqual((s, h["Location"]), (303, "/"))
        self.assertNotEqual(engine.auto_mode(engine.load_profile()), "auto")
        self.assertIn("Auto mode needs Setup first", self.page_flash())
        self.post("/settings/basic", {"auto_mode": "auto", "max_apply_per_day": "7"})
        self.assertNotEqual(engine.auto_mode(engine.load_profile()), "auto")
        self.assertEqual(engine.load_profile().max_apply_per_day, 7, "the daily limit is still saved")
        self.complete_setup()
        self.assertEqual(_mvp.setup_missing(self.store, engine.load_profile(), self.apply.answers), [])
        self.assertIn('name="auto_mode" value="auto"', self.get("/")[2])
        self.post("/start/mode", {"auto_mode": "auto", "next": "/"})
        self.assertEqual(engine.auto_mode(engine.load_profile()), "auto")

    def test_pause_and_resume_keep_the_mode(self):
        p = engine.load_profile()
        engine.set_auto_mode(p, "review")
        engine.save_profile(p)
        self.post("/today/pause", {"next": "/"})
        self.assertTrue(_mvp.paused(self.store))
        self.assertIn('action="/today/resume"', self.get("/")[2])
        self.assertIn('action="/today/resume"', self.get("/settings")[2])
        self.post("/today/resume", {"next": "/"})
        self.assertFalse(_mvp.paused(self.store))
        self.assertEqual(engine.auto_mode(engine.load_profile()), "review")

    def test_without_the_engines_pause_it_falls_back_to_off_mode(self):
        p = engine.load_profile()
        engine.set_auto_mode(p, "review")
        engine.save_profile(p)
        with mock.patch.object(engine, "set_paused", None, create=True), mock.patch.object(engine, "paused", None, create=True):
            self.post("/today/pause", {"next": "/"})
            self.assertTrue(_mvp.paused(self.store))
            self.assertEqual(engine.auto_mode(engine.load_profile()), "off")
            self.post("/today/resume", {"next": "/"})
            self.assertFalse(_mvp.paused(self.store))
        self.assertEqual(engine.auto_mode(engine.load_profile()), "review")

    def test_pause_uses_the_engine_when_it_has_one(self):
        calls = []
        with mock.patch.object(engine, "set_paused", create=True, side_effect=lambda store, on: calls.append(on)), \
                mock.patch.object(engine, "paused", create=True, return_value=True):
            self.post("/today/pause", {"next": "/"})
            self.assertTrue(_mvp.paused(self.store))
        self.assertEqual(calls, [True])

    def test_matches_show_the_facts_one_tag_and_the_two_ways_to_say_no(self):
        self.complete_setup()
        jid = self.job(1)
        manual = self.job(2, source="remoteok")
        self.app.plan_cache[jid] = (__import__("time").time(), [{"label": "Notice period"}, {"label": "Expected CTC"}], None)
        facts = mock.patch("jobwatch.matching.explain", create=True, return_value=["found: Go, Postgres", "posted 2 days ago"])
        gate = mock.patch("jobwatch.matching.auto_ok", create=True, return_value=(True, ""))
        with facts, gate:
            body = self.get("/matches")[2]
        assert_clean_page(body)
        item = body.split('href="/job/%d"' % jid, 1)[1].split("</li>", 1)[0]
        self.assertIn("Needs 2 answers", item)
        self.assertIn('action="/job/%d/not-interested"' % jid, item)
        self.assertIn('name="company" value="1"', item)
        self.assertIn("found: Go, Postgres · posted 2 days ago", item, "the facts it was ranked on")
        self.assertIn(">Manual<", body.split('href="/job/%d"' % manual, 1)[1].split("</li>", 1)[0])
        with facts, mock.patch("jobwatch.matching.auto_ok", create=True, return_value=(False, "no stack word in the job")):
            refused = self.get("/matches")[2].split('href="/job/%d"' % jid, 1)[1].split("</li>", 1)[0]
        self.assertIn('title="no stack word in the job">Manual<', refused)
        with facts, gate:
            self.app.plan_cache.clear()
            body = self.get("/matches")[2]
        item = body.split('href="/job/%d"' % jid, 1)[1].split("</li>", 1)[0]
        self.assertIn("found: Go, Postgres · posted 2 days ago", item)
        self.assertIn(">Auto apply<", item)
        self.post("/job/%d/not-interested" % jid, {"next": "/matches"})
        self.assertNotIn('href="/job/%d"' % jid, self.get("/matches")[2])

    def test_applications_by_bucket_with_copy_answers_and_the_proof(self):
        sent = self.job(1, status="SUBMITTED", note="auto-submitted: confirmation page")
        self.job(2, status="UNCONFIRMED", note="submit not confirmed")
        manual = self.job(3, source="remoteok", status="SKIPPED", note=getattr(engine, "MANUAL_PREFIX", "") + "apply yourself")
        out_of_retries(self.store, self.job(4), "the form did not load")
        self.job(5, status="NEEDS_HUMAN", note="a CAPTCHA page")
        self.complete_setup()
        body = self.get("/applications")[2]
        assert_clean_page(body)
        for key, label in (("applied", "Applied with proof"), ("sent_unconfirmed", "Sent, no confirmation seen"),
                           ("waiting", "Waiting for you"), ("manual", "Manual"), ("failed", "Failed")):
            self.assertRegex(body, r'href="/applications\?bucket=%s" class="chip chip--link"[^>]*><span>%s</span>'
                                   r'<span class="chip__count">1<' % (key, re.escape(label)))
        self.assertIn("Checks only you can do", body, "Waiting for you opens first")
        self.assertIn("shows a CAPTCHA only you can solve", body)
        man = self.get("/applications?bucket=manual")[2]
        self.assertIn("data-copy", man)
        self.assertIn("Email: test@example.com", man)
        self.assertIn('href="https://example.com/acme/3/apply"', man.split('href="/job/%d"' % manual, 1)[1])
        self.assertIn("the form did not load", self.get("/applications?bucket=failed")[2])
        with mock.patch.object(_mvp, "proof_record", return_value=None):
            self.assertNotIn("/proof", self.get("/applications?bucket=applied")[2], "no record: no Proof button")
            s, h, _ = self.get("/applications/%d/proof" % sent)
            self.assertEqual((s, h["Location"]), (303, "/job/%d" % sent))
        rec = {"title": "Backend Engineer", "company": "Firm 1", "url": "https://example.com/acme/1",
               "sent_at": "2026-12-30T09:00:00",
               "resume_name": "resume.pdf", "resume_sha256": "ab" * 32, "confirmation": "Thank you for applying",
               "answers": [{"label": "Notice period", "answer": "30 days", "source": "your facts"},
                           {"label": "Why us?", "answer": "A short essay", "source": "AI"}]}
        with mock.patch.object(_mvp, "proof_record", return_value=rec):
            self.assertIn('href="/applications/%d/proof"' % sent, self.get("/applications?bucket=applied")[2])
            proof = self.get("/applications/%d/proof" % sent)[2]
        assert_clean_page(proof)
        for text in ("Thank you for applying", "Notice period", "your facts", 'href="/ai-answers"', "abababab"):
            self.assertIn(text, proof)
        self.assertIn("Every application", body)
        self.assertIn("<table", self.get("/applications?status=")[2], "the list by status is still there")

    def test_the_proof_screenshot_is_served_by_name_from_the_sent_folder_only(self):
        from jobwatch import paths
        sent = self.job(1, status="SUBMITTED", note="auto-submitted: confirmation page")
        folder = paths.sent_screenshots_dir()
        (folder / "sent-1.jpg").write_bytes(b"JPEGDATA")
        outside = os.path.join(self.tmp, "private.jpg")
        open(outside, "wb").write(b"NOT YOURS")
        os.symlink(outside, str(folder / "link.jpg"))
        (folder / "notes.txt").write_bytes(b"text")
        url = "/applications/%d/proof.jpg" % sent
        for shot in ("sent-1.jpg", str(folder / "sent-1.jpg")):           # a file name (proof.record), or an older full path
            rec = {"title": "T", "screenshot": shot}
            with self.subTest(shot=shot), mock.patch.object(_mvp, "proof_record", return_value=rec):
                page = self.get("/applications/%d/proof" % sent)[2]
                self.assertIn('src="%s"' % url, page)
                self.assertNotIn(str(folder), page, "the disk path never reaches the page")
                s, h, body = self.get(url)
                self.assertEqual((s, h["Content-Type"], h["Cache-Control"], body), (200, "image/jpeg", "no-store", "JPEGDATA"))
        for shot in ("link.jpg", "../private.jpg", outside, "notes.txt", "", "missing.jpg"):
            rec = {"title": "T", "screenshot": shot}
            with self.subTest(shot=shot), mock.patch.object(_mvp, "proof_record", return_value=rec):
                s, _h, body = self.get(url)
                self.assertEqual(s, 404)
                self.assertNotIn("NOT YOURS", body)
        with mock.patch.object(_mvp, "proof_record", return_value={"title": "T", "screenshot": ""}):
            self.assertNotIn("<img", self.get("/applications/%d/proof" % sent)[2].split('id="main"', 1)[1])
        with mock.patch.object(_mvp, "proof_record", return_value=None):
            self.assertEqual(self.get(url)[0], 404)

    def test_a_manual_job_has_i_applied_so_it_is_recorded_and_never_sent_again(self):
        manual = self.job(3, source="remoteok", status="SKIPPED", note=getattr(engine, "MANUAL_PREFIX", "") + "apply yourself")
        self.complete_setup()
        body = self.get("/applications?bucket=manual")[2]
        assert_clean_page(body)
        self.assertNotIn("does not fill these forms", body)
        row = body.split('href="/job/%d"' % manual, 1)[1].split("</li>", 1)[0]
        self.assertRegex(row, r'<form method="post" action="/job/%d/applied"[^>]*>.*name="csrf".*I applied' % manual)
        self.assertIn('name="next" value="/applications?bucket=manual"', row)
        s, h, _ = self.post("/job/%d/applied" % manual, {"next": "/applications?bucket=manual"})
        self.assertEqual((s, h["Location"]), (303, "/applications?bucket=manual"))
        self.assertEqual(self.store.application_history(manual, 1)[0]["status"], "SUBMITTED")
        self.assertEqual(self.store.get_job(manual)["state"], "applied_manually")
        counts = _mvp.bucket_counts(self.store)
        self.assertEqual((counts["manual"], counts["applied"]), (0, 1), "recorded as applied, so it is never sent again")
        self.assertEqual(self.post("/job/%d/applied" % manual, {"next": "/"}, token="wrong")[0], 403)

    def test_the_badge_todays_two_counts_and_the_waiting_chip_agree(self):
        held = self.job(1, status="NEEDS_HUMAN", note="missing: Notice period [1 required question(s) need you]")
        self.job(2, status="NEEDS_HUMAN", note="missing: Why us? [essay / free text]")       # beyond the inbox: still waiting
        self.job(3, status="NEEDS_HUMAN", note="a CAPTCHA page")
        self.job(4, status="FILLED", note="filled, waiting for you")
        box = {"groups": [{"key": "k", "label": "Notice period", "kind": "", "options": [], "sensitive": False, "unlocks": 1,
                           "job_ids": [held]}], "checks": [], "more": 0}
        with mock.patch.object(engine, "inbox", create=True, return_value=box):
            today = self.get("/")[2]
            apps = self.get("/applications")[2]
            status = __import__("json").loads(self.get("/api/status")[2])
        need, ready = map(int, re.search(r"· (\d+) need you · (\d+) ready to finish", today).groups())
        chip = int(re.search(r'bucket=waiting" class="chip chip--link"[^>]*><span>Waiting for you</span>'
                             r'<span class="chip__count">(\d+)<', apps).group(1))
        badges = {int(n) for n in re.findall(r"data-needs-count(?: hidden)?>(\d+)<", today + apps)}
        self.assertEqual((need, ready), (3, 1), "a question job beyond the inbox waits for you; it is never Manual")
        self.assertEqual(chip, need + ready)
        self.assertEqual(badges, {chip})
        self.assertEqual(status["counts"]["waiting"], chip, "the live badge is fed the same number")

    def test_the_inbox_comes_from_the_engine_when_it_has_one(self):
        box = {"groups": [{"key": "k1", "label": "Notice period", "kind": "text", "options": [], "sensitive": False,
                           "unlocks": 12, "job_ids": [1]}], "checks": [], "more": 3}
        with mock.patch.object(engine, "inbox", create=True, return_value=box):
            body = self.get("/applications?bucket=waiting")[2]
        self.assertIn("Answer 1, unlock 12", body)
        self.assertIn('href="/needs-you#asked-q-k1"', body)
        self.assertIn("3 more questions are on Needs you.", body)

    def test_settings_basics_first_and_everything_else_advanced(self):
        body = self.get("/settings")[2]
        assert_clean_page(body)
        self.assertLess(body.index('id="basic"'), body.index('id="advanced"'))
        basics = body.split('id="basic"', 1)[1].split('id="advanced"', 1)[0]
        for text in ('name="auto_mode" value="review"', 'name="max_apply_per_day"', 'action="/today/pause"'):
            self.assertIn(text, basics)
        advanced = body.split('id="advanced"', 1)[1]
        for anchor in ('id="pacing"', 'id="extension"', 'id="diagnostics"'):
            self.assertIn(anchor, advanced)

    def test_the_two_opt_in_switches_are_off_until_ticked_in_advanced(self):
        from jobwatch import awake, sessionlane
        body = self.get("/settings")[2]
        optin = body.split('id="advanced"', 1)[1].split('id="optin"', 1)[1].split("</form>", 1)[0]
        for name, text in (("follow_up", "Open a visible window for Greenhouse"),
                           ("sessions_auto", "Let signed-in sites search")):
            self.assertIn(text, optin.replace("&#x27;", "'"))
            self.assertNotRegex(optin, r'name="%s"[^>]*checked' % name)
        self.assertFalse(awake.follow_up_on(self.store) or sessionlane.auto_on(self.store))
        self.post("/settings/optin", {"optin_form": "1", "follow_up": "1"})
        self.assertTrue(awake.follow_up_on(self.store))
        self.assertFalse(sessionlane.auto_on(self.store))
        self.assertRegex(self.get("/settings")[2], r'name="follow_up"[^>]*checked')
        self.post("/settings/optin", {"optin_form": "1", "sessions_auto": "1"})
        self.assertEqual((awake.follow_up_on(self.store), sessionlane.auto_on(self.store)), (False, True))


class Tags(WebBase):
    """The one tag of a match with the real matching.auto_ok: Manual only for a refusal that never clears by itself."""
    DESC = "We build Go and Postgres services. 3+ years of experience."

    def setUp(self):
        super().setUp()
        engine.save_profile(Profile(yoe=4, families=["backend"], locations=["Bengaluru"], stack_words=["Go", "Postgres", "Kafka"],
                                    auto_apply=True, auto_submit=True))

    def row(self, i, desc, days=2, source="greenhouse"):
        from jobwatch import matching
        posted = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
        j = Job(source=source, company="Acme Corp", token="acme", id=str(i), title="Backend Engineer", location="Bengaluru",
                posted=posted, description=desc, url="https://example.com/acme/%d" % i)
        return self.store.get_job(self.store.upsert_jobs([j], [matching.score(j, engine.load_profile())])[0])

    def tag(self, row, **kw):
        return _mvp.match_tag(self.app, row, engine.load_profile(), _mvp.load_answers(), None, **kw)

    def test_a_refusal_that_clears_by_itself_is_not_manual(self):
        from jobwatch import matching
        unread, old, ready = self.row(1, None), self.row(2, self.DESC, days=60), self.row(3, self.DESC)
        alert = self.row(4, self.DESC, source="remoteok")
        self.assertEqual(matching.auto_ok(unread, engine.load_profile())[1], "description not read yet", "the real auto_ok")
        self.assertEqual(self.tag(unread, setup_left=[]),
                         ("Checking", "jobwatch reads the description first, then decides whether Auto may apply."))
        self.assertEqual(self.tag(old, setup_left=[])[0], "Manual")
        self.assertIn("days ago", self.tag(old, setup_left=[])[1])
        self.assertEqual(self.tag(alert, setup_left=[])[0], "Manual")
        self.assertEqual(self.tag(ready, setup_left=[]), ("Auto apply", ""))
        self.assertEqual(self.tag(ready, setup_left=["your resume file"]),
                         ("Waiting for Setup", "Finish Setup (your resume file) and Auto applies to it."))
        self.assertEqual(self.tag(ready, setup_left=[], paused=True), ("Auto apply", "Paused: it goes when you resume."))
        p = engine.load_profile()
        p.stack_words = []
        engine.save_profile(p)
        self.assertEqual(self.tag(ready, setup_left=["3 to 8 stack words"])[0], "Waiting for Setup")
        body = self.get("/matches")[2]
        assert_clean_page(body)
        item = body.split('href="/job/%d"' % unread["id"], 1)[1].split("</li>", 1)[0]
        self.assertIn('title="jobwatch reads the description first, then decides whether Auto may apply.">Checking<', item)
        self.assertIn("Checking: jobwatch reads the description first", body)
        self.assertIn(">Manual<", body.split('href="/job/%d"' % old["id"], 1)[1].split("</li>", 1)[0])

    def test_an_auto_profile_without_setup_says_auto_waits_for_setup(self):
        today, apps = self.get("/")[2], self.get("/applications")[2]
        self.assertIn("Auto is waiting for Setup: finish it to start applying.", today)
        self.assertNotIn("stays in Review mode", today)
        gate = mock.patch.object(engine, "setup_gap", lambda store, profile, answers=None:      # the real gate (helpers stub it)
                                 _mvp.setup_missing(store, profile, _mvp.load_answers()))
        with gate:
            apps = self.get("/applications")[2]
        self.assertIn("Auto is waiting for Setup: finish it to start applying.", apps)      # the status card says the same
        self.assertIn('href="/setup"', apps.split('id="apps-status"', 1)[1].split("</div></div>", 1)[0])
        p = engine.load_profile()
        p.auto_submit = False                                                   # Review mode: Review still fills forms
        engine.save_profile(p)
        today = self.get("/")[2]
        self.assertNotIn("Auto is waiting for Setup", today)
        self.assertIn("Setup is not finished", today)


class Waiting(WebBase):
    def setUp(self):
        super().setUp()
        p = engine.load_profile()
        p.families, p.locations = ["backend"], ["India"]
        engine.save_profile(p)
        self.complete_setup()

    def job(self, i, status, note):
        j = mk_job(i, "Backend Engineer", company="Firm %d" % i)
        jid = self.store.upsert_jobs([j], [self.match.score(j, Profile())])[0]
        self.store.set_application(jid, status, note)
        return jid

    def test_every_job_the_waiting_chip_counts_is_listed_on_the_waiting_tab(self):
        from jobwatch.apply import runner
        shot = "/Users/test-user/jobwatch/screenshots/ab12cd34ef.png"
        filled = self.job(1, "FILLED", "filled, not submitted; screenshot: %s" % shot)
        stuck = self.job(2, "NEEDS_HUMAN", runner.SUBMIT_NOT_CLICKED_NOTE)
        self.job(3, "NEEDS_HUMAN", "a CAPTCHA page")
        self.job(4, "NEEDS_HUMAN", "missing: Notice period [1 required question(s) need you]")
        self.job(5, "NEEDS_HUMAN", "missing: Why us? [essay / free text]")
        body = self.get("/applications?bucket=waiting")[2]
        assert_clean_page(body)
        chip = int(WAITING_CHIP.search(body).group(1))
        main = body.split('id="main"', 1)[1]
        listed = re.findall(r'href="/job/(\d+)" class="bucket__title"', main)
        self.assertEqual(len(listed), chip, "every job the chip counts is listed once")
        self.assertEqual(len(set(listed)), len(listed))
        self.assertEqual(chip, 5)
        ready = main.split('id="waiting-ready"', 1)[1]
        for jid in (filled, stuck):
            self.assertIn('href="/job/%d"' % jid, ready)
            self.assertIn('href="https://example.com/acme/%d/apply"' % jid, ready.split('href="/job/%d"' % jid, 1)[1])
        today = self.get("/")[2]
        need, ready_n = map(int, re.search(r"· (\d+) need you · (\d+) ready to finish", today).groups())
        self.assertEqual((need, ready_n), (3, 2), "Today splits the same lists")
        self.assertRegex(today, r"data-needs-count[^>]*>%d<" % chip)

    def test_no_note_shows_a_path_on_this_computer(self):
        posix = "/Users/test-user/jobwatch/screenshots/ab12cd34ef.png"
        win = "C:\\Users\\Test User\\jobwatch\\screenshots\\cd34ef56ab.png"
        a = self.job(1, "FILLED", "filled, not submitted; screenshot: %s" % posix)
        b = self.job(2, "NEEDS_HUMAN", "no Submit button found; screenshot: %s" % win)
        c = self.job(3, "QUEUED", "")
        out_of_retries(self.store, c, "the form did not load; see /Users/test-user/jobwatch/logs/run.txt for more")
        pages = ["/applications?bucket=waiting", "/applications?bucket=failed", "/applications?status=", "/needs-you", "/",
                 "/job/%d" % a, "/job/%d" % b, "/job/%d" % c, "/jobs?tier=all"]
        for path in pages:
            with self.subTest(path=path):
                body = self.get(path)[2]
                for leak in ("test-user", "Test User", "ab12cd34ef", "cd34ef56ab", "run.txt"):
                    self.assertNotIn(leak, body)
        self.assertIn("filled, not submitted; screenshot taken", self.get("/applications?bucket=waiting")[2])
        self.assertIn("see a file on this computer for more", self.get("/applications?bucket=failed")[2])


class Setup(WebBase):
    FORM = {"current_title": "Backend Engineer", "families": ["backend"], "stack_words": "Go, Postgres, Kafka", "yoe": "4",
            "locations": "Bengaluru", "allow_remote": "1", "first_name": "Test", "last_name": "User", "email": "test@example.com",
            "phone": "+1 555 0100", "authorized_to_work": "yes", "needs_sponsorship": "no", "notice_days": "2 months",
            "current_ctc": "18 LPA", "expected_ctc": "24 LPA", "willing_to_relocate": "yes", "available_from": "2027-02-01",
            "willing_onsite": "no"}

    def setUp(self):
        super().setUp()
        engine.profile_path = getattr(engine, "profile_path", None)
        from jobwatch import paths
        try:
            paths.profile_path().unlink()
        except FileNotFoundError:
            pass

    def test_first_run_goes_to_setup_and_saving_starts_in_review(self):
        s, h, _ = self.get("/")
        self.assertEqual((s, h["Location"]), (303, "/setup"))
        body = self.get("/setup")[2]
        assert_clean_page(body)
        for part in ('id="browser"', 'id="resume"', 'id="looking"', 'id="facts"', "Save and start", 'placeholder="60 days"',
                     'placeholder="18 LPA"', 'placeholder="Go, Postgres, Kafka"'):
            self.assertIn(part, body)
        resume = os.path.join(self.tmp, "cv.pdf")
        with open(resume, "wb") as f:
            f.write(b"%PDF-1.4 test\n")
        s, h, _ = self.post("/setup", dict(self.FORM, resume_path=resume))
        self.assertEqual((s, h["Location"]), (303, "/"))
        p = engine.load_profile()
        self.assertEqual((engine.auto_mode(p), p.families, p.locations, p.yoe), ("review", ["backend"], ["Bengaluru"], 4.0))
        self.assertEqual(_mvp.stack_words(self.store, p), ["Go", "Postgres", "Kafka"])
        a = self.apply.answers
        self.assertEqual((a["notice_days"], a["authorized_to_work"], a["willing_onsite"], a["available_from"], a["resume_path"]),
                         ("60", True, False, "2027-02-01", resume))
        self.assertEqual(_mvp.setup_missing(self.store, p, a), [])
        self.assertIn("Setup is complete.", self.page_flash())

    def test_a_bad_value_says_how_to_write_it(self):
        self.post("/setup", dict(self.FORM, notice_days="soon-ish", available_from="next month", stack_words="Go"))
        flash = self.page_flash()
        for hint in ("60 days, 8 weeks or 2 months", "2027-02-01", "Pick 3 to 8 stack words"):
            self.assertIn(hint, flash)
        self.assertIn("start date", _mvp.setup_missing(self.store, engine.load_profile(), self.apply.answers))

    def test_the_resume_upload_is_saved_and_fills_the_empty_fields(self):
        found = {"first_name": "Test", "last_name": "User", "email": "test@example.com", "stack_words": "Go, SQL, Kafka",
                 "yoe": 4}
        data = base64.b64encode(b"%PDF-1.4 test resume").decode()
        with mock.patch.object(setup_route, "resume_prefill", return_value=found):
            s, h, _ = self.post("/setup/resume", {"resume_b64": data, "resume_name": "My CV.pdf"})
        self.assertEqual((s, h["Location"]), (303, "/setup#looking"))
        saved = self.apply.answers["resume_path"]
        self.assertTrue(saved.endswith(os.path.join("resume", "My_CV.pdf")))
        with open(saved, "rb") as f:
            self.assertEqual(f.read(), b"%PDF-1.4 test resume")
        body = self.get("/setup")[2]
        self.assertIn("Filled in from your resume", body)
        self.assertIn('value="Go, SQL, Kafka"', body)
        self.assertIn('value="test@example.com"', body)
        self.post("/setup/resume", {"resume_b64": "not base64!!", "resume_name": "x.pdf"})
        self.assertIn("could not be read", self.page_flash())
        self.post("/setup/resume", {"resume_b64": data, "resume_name": "script.exe"})
        self.assertIn("Choose a PDF, Word, RTF or text file.", self.page_flash())

    def test_fix_says_what_it_installs_and_runs_only_after_install_is_pressed(self):
        ran, kws = [], []

        def run(argv, **k):
            ran.append(argv)
            kws.append(k)
            return SimpleNamespace(returncode=0 if argv[2] == "pip" else 1, stdout="", stderr="disk full")

        def settle():
            for _ in range(100):
                if not (self.app.setup_fix or {}).get("running"):
                    return
                __import__("time").sleep(0.02)
        with mock.patch.object(engine, "browser_missing", return_value=True), \
                mock.patch.object(engine, "playwright_installed", return_value=False), \
                mock.patch.object(setup_route, "_chrome_found", return_value=False), \
                mock.patch.object(setup_route.subprocess, "run", side_effect=run):
            body = self.get("/setup")[2]
            self.assertIn("jobwatch needs Playwright", body)
            self.assertIn('name="action" value="ask"', body)
            self.post("/setup/browser", {"action": "fix", "confirm": "yes"})      # not asked first: nothing runs
            self.assertIn("Nothing was installed.", self.page_flash())
            self.post("/setup/browser", {"action": "ask"})
            body = self.get("/setup")[2]
            assert_clean_page(body)
            self.assertIn("Install Playwright for Python (about 40 MB) and its Chromium browser (about 150 MB)?", body)
            self.assertIn("%s -m pip install playwright" % setup_route.sys.executable, body)
            self.assertIn("%s -m playwright install chromium" % setup_route.sys.executable, body)
            self.assertEqual(ran, [], "asking runs nothing")
            cmds = re.findall(r'<input type="hidden" name="cmd" value="([^"]*)"', body)
            self.assertEqual(len(cmds), 2, "the confirm form carries the commands it shows")
            self.post("/setup/browser", {"action": "fix", "cmd": cmds})          # Install without its confirm field
            self.post("/setup/browser", {"action": "fix", "confirm": "yes"})     # without the commands
            for bad in ([cmds[0], "%s -m pip install evil" % setup_route.sys.executable], [cmds[0]], cmds + cmds[:1]):
                self.post("/setup/browser", {"action": "fix", "confirm": "yes", "cmd": bad})
            self.assertEqual(ran, [], "only the commands shown, all of them, once each")
            self.assertIn("Nothing was installed.", self.page_flash())
            with mock.patch.object(setup_route, "_chrome_found", return_value=True):   # the plan now differs: not recomputed
                self.post("/setup/browser", {"action": "fix", "confirm": "yes", "cmd": cmds})
                settle()
            self.assertEqual([a[2:] for a in ran], [["pip", "install", "playwright"], ["playwright", "install", "chromium"]])
            self.assertEqual({(k.get("encoding"), k.get("errors")) for k in kws}, {("utf-8", "replace")})
            body = self.get("/setup")[2]
            self.assertIn("The install did not finish: its Chromium browser: disk full.", body)
            self.post("/setup/browser", {"action": "cancel"})
            self.assertIsNone(self.app.setup_fix)
        with mock.patch.object(engine, "browser_missing", return_value=True), \
                mock.patch.object(engine, "playwright_installed", return_value=False), \
                mock.patch.object(setup_route, "_chrome_found", return_value=True):
            self.assertEqual(setup_route.fix_plan("playwright")["question"], "Install Playwright for Python (about 40 MB)?",
                             "your own Chrome is used when it is there")
        with mock.patch.object(engine, "browser_missing", return_value=False):
            self.assertIn("Your browser is ready", self.get("/setup")[2])
            self.post("/setup/browser", {"action": "check"})
        self.assertIn("Your browser is ready", self.page_flash())

    def test_after_a_user_install_it_says_to_restart_when_this_jobwatch_cannot_see_it(self):
        for seen, want in ((None, "restart jobwatch to use it"), (object(), "The install finished. Press Check again.")):
            with self.subTest(seen=seen), mock.patch.object(engine, "browser_missing", return_value=True), \
                    mock.patch.object(engine, "playwright_installed", return_value=False), \
                    mock.patch.object(setup_route, "_chrome_found", return_value=True), \
                    mock.patch.object(setup_route.importlib.util, "find_spec", return_value=seen), \
                    mock.patch.object(setup_route.subprocess, "run", return_value=SimpleNamespace(returncode=0, stdout="",
                                      stderr="Defaulting to user installation because normal site-packages is not writeable")):
                self.post("/setup/browser", {"action": "ask"})
                cmds = re.findall(r'<input type="hidden" name="cmd" value="([^"]*)"', self.get("/setup")[2])
                self.post("/setup/browser", {"action": "fix", "confirm": "yes", "cmd": cmds})
                for _ in range(100):
                    if not (self.app.setup_fix or {}).get("running"):
                        break
                    __import__("time").sleep(0.02)
                body = self.get("/setup")[2]
                self.assertIn(want, body)
                if seen is not None:
                    self.assertNotIn("restart jobwatch", body)
                self.post("/setup/browser", {"action": "cancel"})

if __name__ == "__main__":
    unittest.main()
