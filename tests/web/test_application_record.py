"""The server runner's path into the application log (the apply queue with a fake runner) and the "What happened" section of the job
detail page. No browser, nothing is submitted anywhere. Fictional data only."""
from __future__ import annotations

import json
import re
from types import SimpleNamespace

from jobwatch import engine
from jobwatch.apply.resolver import Fill
from jobwatch.models import APP_STATUSES
from jobwatch.web.ui.components import status_label
from jobwatch.web.views import job_detail as view

from tests.web.helpers import WebBase
from tests.web.test_applyqueue import QueueBase
from tests.web.ui.lint import assert_clean_page, assert_no_injection, hostile
from tests.web.pages.test_applications import assert_classes_styled

DISABILITY = "SENTINEL-DISABILITY"
PAY = "SENTINEL-PAY"


def fills():
    return [Fill(label="First name", kind="text", name="fn", value="Test", how="profile: name", required=True),
            Fill(label="City", kind="text", name="city", value="C" * 300, how="profile: city"),
            Fill(label="Do you have a disability?", kind="select", name="dis", value=DISABILITY, option=DISABILITY,
                 how="saved rule"),
            Fill(label="Expected salary", kind="text", name="ctc", value=PAY, how=f"profile: your pay {PAY} USD in band x"),
            Fill(label="Resume", kind="file", name="cv", value="/home/test/Test User Resume.pdf", how="resume file")]


class Runner:
    """Stands in for runner.run_apply with the application-log feed."""

    def __init__(self, result, confirmed=False, results=None):
        self.result, self.confirmed, self.results = result, confirmed, results or {}

    def __call__(self, job, answers, *, auto_submit, on_event=lambda l, m: None, headless=False, unattended=False,
                 strict_captcha=False, on_record=None):
        from jobwatch import record
        on_record("opened", {"url": "https://boards.example.com/acme/jobs/1?gh_src=SECRET"})
        on_record("answers", record.fill_rows(fills(), self.results))
        if self.confirmed:
            on_record("confirmation", {"text": "Thank you for applying to Acme Corp. " * 20,
                                       "url": "https://boards.example.com/acme/jobs/1/confirmation?token=SECRET"})
        return self.result


class ServerPath(QueueBase):
    def setUp(self):
        super().setUp()
        self.apply.build_plan = lambda job, answers: SimpleNamespace(fills=fills(), missing=[], questions=[], why={}, captcha="")
        self.jid = self.strong(1, "Acme Corp")

    def run_job(self, runner):
        self.apply.run_apply = runner
        self.assertTrue(engine.APPLY.submit(self.store, self.jid, auto_submit=True, origin="ui"))
        engine.APPLY.wait_idle(10)
        return self.store.application_events(self.jid)

    def raw(self):
        return json.dumps([list(r) for r in self.store._conn.execute("SELECT * FROM application_events").fetchall()])

    def test_confirmed_submission_is_logged_with_answers_and_confirmation(self):
        events = self.run_job(Runner(("SUBMITTED", "auto-submitted"), True, {f.name: "ok" for f in fills()}))
        self.assertEqual([(e["via"], e["kind"]) for e in events],
                         [("server", k) for k in ("queued", "started", "opened", "answer_summary", "submitted", "confirmation")])
        self.assertEqual(events[2]["data"], {"url": "boards.example.com/acme/jobs/1"})
        conf = events[-1]
        self.assertEqual(len(conf["text"]), 300)
        self.assertEqual(conf["data"], {"url": "boards.example.com/acme/jobs/1/confirmation"})
        rows = {r["label"]: r for r in events[3]["data"]["rows"]}
        self.assertEqual((rows["First name"]["answer"], rows["First name"]["source"], rows["First name"]["basis"],
                          rows["First name"]["filled"], rows["First name"]["verified"]), ("Test", "profile", "profile: name", True, True))
        self.assertEqual(len(rows["City"]["answer"]), 120)
        self.assertEqual((rows["Resume"]["answer"], rows["Resume"]["source"]), ("Test User Resume.pdf", "resume"))
        for label in ("Do you have a disability?", "Expected salary"):
            self.assertEqual((rows[label]["answer"], rows[label]["sensitive"]), ("", True), label)
        self.assertEqual((rows["Expected salary"]["basis"], rows["Expected salary"]["source"]), ("pay", "profile"))
        raw = self.raw()
        for secret in (DISABILITY, PAY, "SECRET", "/home/test"):
            self.assertNotIn(secret, raw)

    def test_runner_results_decide_filled_and_verified(self):
        events = self.run_job(Runner(("NEEDS_HUMAN", "unfilled: x"), False,
                                     {"fn": "ok", "city": "unverified", "dis": "failed", "ctc": "ok", "cv": "ok"}))
        rows = {r["label"]: r for r in [e for e in events if e["kind"] == "answer_summary"][0]["data"]["rows"]}
        self.assertEqual((rows["City"]["filled"], rows["City"]["verified"]), (True, False))
        self.assertEqual((rows["Do you have a disability?"]["filled"], rows["Do you have a disability?"]["verified"]), (False, False))
        self.assertEqual(events[-1]["kind"], "needs_you")
        self.assertNotIn("confirmation", [e["kind"] for e in events])

    def test_a_runner_without_the_feed_still_gets_a_summary_from_the_plan(self):
        self.apply.run_apply = lambda job, answers, *, auto_submit, on_event=None, headless=False: ("FILLED", "filled, not submitted")
        engine.APPLY.submit(self.store, self.jid, auto_submit=False, origin="ui")
        engine.APPLY.wait_idle(10)
        events = self.store.application_events(self.jid)
        summary = [e for e in events if e["kind"] == "answer_summary"][0]
        self.assertTrue(all(r["filled"] and r["verified"] is None for r in summary["data"]["rows"]))
        self.assertEqual(events[-1]["kind"], "filled")

    def test_missing_questions_are_logged_as_needing_you(self):
        q = SimpleNamespace(label="Why us?", required=True, kind="textarea", name="why")
        self.apply.build_plan = lambda job, answers: SimpleNamespace(fills=fills()[:1], missing=[q], questions=[],
                                                                      why={"Why us?": "essay / free text (never invented)"}, captcha="")
        self.apply.run_apply = Runner(("SUBMITTED", "never reached"))
        engine.APPLY.submit(self.store, self.jid, auto_submit=True, origin="ui")
        engine.APPLY.wait_idle(10)
        events = self.store.application_events(self.jid)
        self.assertEqual([e["kind"] for e in events], ["queued", "started", "answer_summary", "needs_you"])
        rows = {r["label"]: r for r in events[2]["data"]["rows"]}
        self.assertEqual((rows["Why us?"]["filled"], rows["First name"]["filled"]), (False, False))

    def test_a_skipped_site_is_logged_as_skipped(self):
        self.apply.preflight = lambda job, plan=None: ("alert", "this site cannot be filled")
        engine.APPLY.submit(self.store, self.jid, auto_submit=True, origin="ui")
        engine.APPLY.wait_idle(10)
        self.assertEqual([e["kind"] for e in self.store.application_events(self.jid)], ["queued", "started", "skipped"])

    def test_a_dismissed_job_gets_no_event_from_a_worker_that_was_still_on_it(self):
        def runner(job, answers, *, auto_submit, on_event=None, headless=False, unattended=False, strict_captcha=False,
                   on_record=None):
            self.store.reject_job(self.jid)
            on_record("answers", [])
            return "FILLED", "filled"
        self.apply.run_apply = runner
        engine.APPLY.submit(self.store, self.jid, auto_submit=False, origin="ui")
        engine.APPLY.wait_idle(10)
        kinds = [e["kind"] for e in self.store.application_events(self.jid)]
        self.assertEqual(kinds[-1], "not_interested")
        self.assertNotIn("filled", kinds)


class Detail(WebBase):
    def setUp(self):
        super().setUp()
        self.jid = self.add_job(1, "Backend Engineer", source="greenhouse")

    def page(self):
        s, _h, body = self.get(f"/job/{self.jid}")
        self.assertEqual(s, 200)
        return body

    def line(self, body=None):
        m = re.search(r'<p class="record__headline[^"]*"[^>]*>([^<]*)</p>', body or self.page())
        self.assertTrue(m, "headline missing")
        return m.group(1)

    def test_headline_for_each_status(self):
        s = self.store
        self.assertEqual(self.line(), "Not applied yet")
        s.set_application(self.jid, "QUEUED", "waiting")
        self.assertEqual(self.line(), "Not submitted: queued")
        s.set_application(self.jid, "NEEDS_HUMAN", "missing: x [essay]")
        self.assertEqual(self.line(), "Not submitted: needs you")
        s.set_application(self.jid, "FILLED", "filled")
        self.assertEqual(self.line(), "Not submitted: filled, waiting for you to submit")
        s.set_application(self.jid, "ERROR", "TimeoutError: slow")
        self.assertEqual(self.line(), "Not submitted: error (TimeoutError: slow)")
        s.set_application(self.jid, "SKIPPED", "this site cannot be filled")
        self.assertEqual(self.line(), "Not submitted: skipped (this site cannot be filled)")
        s.set_application(self.jid, "NO_BROWSER", "install a browser")
        self.assertEqual(self.line(), "Not submitted: no browser (install a browser)")
        s.set_application(self.jid, "UNCONFIRMED", "page unclear")
        self.assertEqual(self.line(), "Submitted, no confirmation seen")
        s.set_application(self.jid, "SUBMITTED", "auto-submitted")
        self.assertEqual(self.line(), "Submitted, no confirmation seen")
        s.add_application_event(self.jid, "server", "confirmation", "Thank you for applying")
        self.assertEqual(self.line(), "Submitted and confirmed")

    def test_a_new_submission_after_a_confirmed_one_does_not_inherit_the_confirmation(self):
        s = self.store
        s.set_application(self.jid, "SUBMITTED", "auto-submitted")
        s.add_application_event(self.jid, "server", "confirmation", "Thanks")
        s.set_application(self.jid, "SUBMITTED", "marked as applied by you", via="you")
        self.assertEqual(self.line(), "Submitted, no confirmation seen")

    def test_headline_words_agree_with_the_status_stamps(self):
        for status in APP_STATUSES:
            body_line = view.headline(status, ())
            if status in ("SUBMITTED", "UNCONFIRMED", "NEEDS_HUMAN"):
                continue
            # the stamp of a row is status_label(status, note): a FILLED row with no practice note waits for your Submit click
            self.assertIn(status_label(status, "").lower(), body_line)

    def test_an_old_submission_without_a_log_is_not_called_confirmed(self):
        with self.store._tx() as db:
            db.execute("INSERT INTO applications(job_id, status, note, screenshot, time) VALUES(?,?,?,?,?)",
                       (self.jid, "SUBMITTED", "auto-submitted", "", "2026-01-01T10:00:00"))
            db.execute("UPDATE jobs SET app_status='SUBMITTED' WHERE id=?", (self.jid,))
        self.assertEqual(self.line(), "Submitted. No log was kept for this one.")
        self.assertIn("Nothing has been logged", self.page())

    def test_the_log_lists_time_via_kind_and_text_oldest_first(self):
        s = self.store
        s.set_application(self.jid, "QUEUED", "waiting to start")
        s.add_application_event(self.jid, "extension", "opened", "the page was opened in your browser")
        s.add_application_event(self.jid, "server", "confirmation", "Thank you for applying", {"url": "jobs.example.com/acme/thanks"})
        body = self.page()
        self.assertIn("What happened", body)
        region = body.split('id="jd-log"', 1)[1].split("</section>", 1)[0]
        self.assertLess(region.index("waiting to start"), region.index("the page was opened"))
        self.assertLess(region.index("the page was opened"), region.index("Thank you for applying"))
        self.assertIn("jobs.example.com/acme/thanks", region)
        self.assertIn("<span>extension</span>", region)
        self.assertIn("confirmation", region)
        self.assertRegex(region, r'<time[^>]*datetime="\d{4}-\d\d-\d\dT')

    def test_what_was_sent_table_shows_non_sensitive_answers_only(self):
        from jobwatch import record
        rows = record.fill_rows(fills(), {"fn": "ok", "city": "unverified", "dis": "ok", "ctc": "ok", "cv": "failed"})
        self.store.add_application_event(self.jid, "server", "answer_summary", "x", record.summary_data(rows))
        body = self.page()
        self.assertIn("What was sent", body)
        table = body.split("What was sent", 1)[1].split("</table>", 1)[0]
        for text in ("First name", "Test", "profile: name", "Do you have a disability?", "not stored", "Expected salary", "Resume",
                     "Test User Resume.pdf"):
            self.assertIn(text, table, text)
        self.assertNotIn(DISABILITY, body)
        self.assertNotIn(PAY, body)
        cells = {m[0]: m[1:] for m in (re.findall(r"<td>(.*?)</td>", tr) for tr in table.split("<tr>")[2:])}
        self.assertEqual(cells["City"][3:], ["yes", "no"])
        self.assertEqual(cells["Resume"][3:], ["no", "-"])
        self.assertEqual(cells["First name"][3:], ["yes", "yes"])
        self.assertEqual(table.count("<tr>") - 1, 5)

    def test_only_the_newest_summary_is_shown(self):
        from jobwatch import record
        for label in ("Old question", "New question"):
            self.store.add_application_event(self.jid, "server", "answer_summary", "x",
                                             record.summary_data([record.answer_row(label, "v", "profile: x", True, True)]))
        body = self.page()
        self.assertIn("New question", body)
        self.assertNotIn("Old question", body)

    def test_page_is_clean_styled_and_escapes_hostile_log_text(self):
        evil = hostile()
        self.store.set_application(self.jid, "ERROR", evil)
        self.store.add_application_event(self.jid, "server", "failed", evil, {"url": evil})
        from jobwatch import record
        self.store.add_application_event(self.jid, "server", "answer_summary", "x",
                                         record.summary_data([record.answer_row(evil, evil, evil, True, True)]))
        body = self.page()
        assert_clean_page(body)
        assert_no_injection(body)
        assert_classes_styled(self, body)

    def test_applications_row_links_to_the_detail_page(self):
        self.store.set_application(self.jid, "SUBMITTED", "auto-submitted")
        s, _h, body = self.get("/applications")
        self.assertEqual(s, 200)
        self.assertIn(f'href="/job/{self.jid}"', body)
