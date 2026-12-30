"""Needs you holds only human steps when AI answers are on, and the Clear checks sitting (jobwatch.sitting): one job at a time
through the assist path (never auto_submit=True), the next one only after the run ended (SUBMITTED, UNCONFIRMED, still needs
you), Skip and Stop, a page reload, a restart, the Apply again anyway rule, and the jobs it leaves out."""
from __future__ import annotations

import re
from unittest import mock

from jobwatch import engine, sitting
from jobwatch.applyqueue import OPENED_NOTE, PERSON, SITTING
from jobwatch.web.views import needs as view

from tests.web.helpers import Base, WebBase
from tests.web.ui.lint import assert_clean_page

CAPTCHA = "missing: a CAPTCHA / human verification page is showing (only a person may solve it) [captcha]"
CODE = "missing: an emailed security code step showed after Submit; open the posting and finish it yourself [code]"
ASKS_AI = "missing: How many years of experience do you have with Go? [unknown question]"
ASKS_YOU = "missing: Do you hold an active security clearance? [unknown question]"


def may_answer(store, job, q):
    return "security clearance" not in q["label"]


class FakeLanes:
    """engine.APPLY for these tests: submit records the call and marks the job QUEUED and live until end() or cancel(); every
    other attribute is the real worker's (status, wait_idle, ...)."""

    def __init__(self, real):
        self.real, self.live, self.calls, self.cancelled, self.most = real, set(), [], [], 0

    def __getattr__(self, name):
        return getattr(self.real, name)

    def submit(self, store, job_id, *, auto_submit=False, extra_rules=None, origin="ui", priority=False):
        self.calls.append((job_id, auto_submit, origin))
        if job_id in self.live:
            return False
        self.live.add(job_id)
        self.most = max(self.most, len(self.live))
        store.set_application(job_id, "QUEUED", "waiting to start")
        return True

    def live_ids(self):
        return set(self.live)

    def cancel(self, job_id):
        self.cancelled.append(job_id)
        self.live.discard(job_id)
        return True

    def end(self, store, job_id, status, note=""):
        self.live.discard(job_id)
        store.set_application(job_id, status, note)


class Lanes:
    def lanes(self):
        self.lanes_ = FakeLanes(engine.APPLY)
        p = mock.patch.object(engine, "APPLY", self.lanes_)
        p.start()
        self.addCleanup(p.stop)
        w = mock.patch.object(sitting, "POLL_S", 3600)      # the tests look themselves (sitting._tick)
        w.start()
        self.addCleanup(w.stop)
        return self.lanes_

    def need(self, i, note, title="Backend Engineer", **kw):
        jid = self.add_job(i, title, **kw)
        self.store.set_application(jid, "NEEDS_HUMAN", note)
        return jid


def greenhouse(source):
    return source == "greenhouse"


class SittingTest(Lanes, Base):
    def setUp(self):
        super().setUp()
        self.f = self.lanes()

    def opened(self):
        return [jid for jid, _a, _o in self.f.calls]

    def test_one_job_at_a_time_through_the_assist_path_then_the_next(self):
        a, b = self.need(1, CAPTCHA), self.need(2, ASKS_YOU)          # a question job opens too: the person answers it there
        self.assertEqual(sitting.start(self.store, greenhouse), "started")
        first = self.opened()[0]
        self.assertEqual(len(self.f.calls), 1)
        self.assertTrue(sitting._tick(self.store))                  # still open: nothing else starts
        self.assertEqual(len(self.f.calls), 1)
        self.f.end(self.store, first, "SUBMITTED", "submitted by you")
        sitting._tick(self.store)
        second = self.opened()[1]
        self.assertEqual({first, second}, {a, b})
        self.assertEqual(sitting.state(self.store)["current"], second)
        self.f.end(self.store, second, "NEEDS_HUMAN", CAPTCHA)
        self.assertFalse(sitting._tick(self.store))
        st = sitting.state(self.store)
        self.assertEqual((st["current"], st["over"], st["tally"]), (None, True, {"submitted": 1, "left": 1}))
        self.assertTrue(all(auto is False and origin == SITTING for _j, auto, origin in self.f.calls))
        self.assertEqual(self.f.most, 1)

    def test_unconfirmed_counts_and_a_form_left_unsent_goes_back_to_needs_you(self):
        a, b = self.need(1, CAPTCHA), self.need(2, CAPTCHA)
        sitting.start(self.store, greenhouse)
        first = self.opened()[0]
        self.f.end(self.store, first, "UNCONFIRMED", "submitted but no confirmation page was detected")
        sitting._tick(self.store)
        second = self.opened()[1]
        self.f.end(self.store, second, "FILLED", "filled, not submitted")
        sitting._tick(self.store)
        job = self.store.get_job(second)
        self.assertEqual((job["app_status"], job["app_note"]), ("NEEDS_HUMAN", CAPTCHA))
        self.assertEqual(sitting.state(self.store)["tally"], {"unconfirmed": 1, "left": 1})
        self.assertEqual(set(self.opened()), {a, b})

    def test_skip_closes_the_open_form_puts_it_back_and_opens_the_next(self):
        self.need(1, CAPTCHA), self.need(2, CODE)
        sitting.start(self.store, greenhouse)
        first = self.opened()[0]
        self.assertTrue(sitting.skip(self.store))
        self.assertEqual(self.f.cancelled, [first])
        sitting._tick(self.store)
        job = self.store.get_job(first)
        self.assertEqual(job["app_status"], "NEEDS_HUMAN")
        self.assertIn(job["app_note"], (CAPTCHA, CODE))
        self.assertEqual(len(self.opened()), 2)
        self.assertEqual(sitting.state(self.store)["tally"], {"skipped": 1})
        self.assertEqual(self.f.most, 1)

    def test_skip_after_the_form_went_out_stays_unconfirmed_and_never_opens_again(self):
        from jobwatch.apply import runner
        self.need(1, CAPTCHA), self.need(2, CODE)

        def cancel(jid):                                            # the runner saw the form request: UNCONFIRMED
            self.f.cancelled.append(jid)
            self.f.end(self.store, jid, "UNCONFIRMED", runner.BY_YOU_SENT_NOTE)
            return True
        self.f.cancel = cancel
        sitting.start(self.store, greenhouse)
        first = self.opened()[0]
        sitting.skip(self.store)
        sitting._tick(self.store)
        self.assertEqual(self.store.get_job(first)["app_status"], "UNCONFIRMED")
        self.assertEqual(sitting.state(self.store)["tally"], {"unconfirmed": 1})
        self.assertTrue(engine.submit_clicked(self.store, first))
        self.assertNotIn(first, sitting.human_jobs(self.store, greenhouse)["open"])

    def test_a_form_opened_for_you_and_closed_unseen_is_never_reopened_by_the_sitting(self):
        a, b = self.need(1, CAPTCHA), self.need(2, CODE)
        sitting.start(self.store, greenhouse)
        first = self.opened()[0]
        self.store.add_application_event(first, "server", "opened", "opened the application page", {"url": ""})
        self.f.end(self.store, first, "FILLED", "filled, not submitted")     # you may have pressed Submit, jobwatch saw nothing
        sitting._tick(self.store)
        job = self.store.get_job(first)
        self.assertEqual((job["app_status"], job["app_note"]), ("NEEDS_HUMAN", OPENED_NOTE))
        self.assertEqual(sitting.state(self.store)["tally"], {"opened": 1})
        second = self.opened()[1]
        self.f.end(self.store, second, "NEEDS_HUMAN", CODE)
        sitting._tick(self.store)
        jobs = sitting.human_jobs(self.store, greenhouse)
        self.assertEqual((jobs["opened"], first in jobs["open"]), ([first], False))
        self.assertEqual(sitting.start(self.store, greenhouse), "started")
        self.assertNotIn(first, self.opened()[2:])
        self.assertIn(first, engine.queue_sets(self.store).needs_you_ids)

    def test_stop_opens_nothing_more_and_the_open_job_still_counts(self):
        self.need(1, CAPTCHA), self.need(2, CODE)
        sitting.start(self.store, greenhouse)
        first = self.opened()[0]
        self.assertTrue(sitting.stop(self.store))
        self.assertEqual(self.f.cancelled, [])                      # the open form stays open
        self.assertEqual(sitting.start(self.store, greenhouse), "busy")
        self.f.end(self.store, first, "SUBMITTED", "submitted by you")
        self.assertFalse(sitting._tick(self.store))
        st = sitting.state(self.store)
        self.assertEqual((st["current"], st["stopped"], st["tally"], self.opened()), (None, True, {"submitted": 1}, [first]))
        self.assertFalse(sitting.stop(self.store))

    def test_never_two_at_once(self):
        self.need(1, CAPTCHA), self.need(2, CODE)
        self.assertEqual(sitting.start(self.store, greenhouse), "started")
        self.assertEqual(sitting.start(self.store, greenhouse), "busy")
        self.assertEqual((len(self.f.calls), self.f.most), (1, 1))

    def test_a_job_whose_submit_was_clicked_opens_only_with_apply_again(self):
        jid = self.add_job(1, "Backend Engineer")
        self.store.set_application(jid, "UNCONFIRMED", "submitted but no confirmation page was detected")
        self.store.set_application(jid, "NEEDS_HUMAN", CAPTCHA)
        jobs = sitting.human_jobs(self.store, greenhouse)
        self.assertEqual((jobs["open"], jobs["clicked"]), ([], [jid]))
        self.assertEqual(sitting.start(self.store, greenhouse), "none")
        self.assertEqual(self.f.calls, [])
        self.assertEqual(sitting.start(self.store, greenhouse, again=True), "started")
        self.assertEqual(self.opened(), [jid])

    def test_unfillable_parked_ai_and_own_lane_question_jobs_are_left_out(self):
        self.need(1, CAPTCHA, source="lever")
        asks = self.need(2, ASKS_YOU)
        self.assertEqual(sitting.human_jobs(self.store, greenhouse)["open"], [asks])
        with mock.patch.object(sitting, "parked", lambda job: True):
            self.assertEqual(sitting.human_jobs(self.store, greenhouse)["open"], [])
        self.assertEqual(sitting.human_jobs(self.store, greenhouse, ai={asks})["open"], [])     # the AI model answers it
        with mock.patch.object(sitting, "_own_lane", lambda store, job: True):       # LinkedIn / a signed-in site's flow
            jobs = sitting.human_jobs(self.store, greenhouse)
            self.assertEqual((jobs["open"], jobs["asked"]), ([], [asks]))
            self.assertEqual(sitting.start(self.store, greenhouse), "none")

    def test_a_restart_ends_the_sitting(self):
        self.need(1, CAPTCHA)
        sitting.start(self.store, greenhouse)
        self.assertIsNotNone(sitting.state(self.store))
        with mock.patch.object(sitting, "BOOT", "another run"):
            self.assertIsNone(sitting.state(self.store))
            self.assertFalse(sitting.skip(self.store))
            self.assertFalse(sitting._tick(self.store))


class RealLaneTest(Lanes, Base):
    """The real apply queue with the fake form runner: each run ends by itself, the sitting opens the next only then."""

    def test_each_run_ends_before_the_next_opens_and_nothing_is_auto_submitted(self):
        a, b = self.need(1, CAPTCHA), self.need(2, CODE)
        w = mock.patch.object(sitting, "POLL_S", 3600)
        w.start()
        self.addCleanup(w.stop)
        self.apply.result = ("SUBMITTED", "submitted by you")
        self.assertEqual(sitting.start(self.store, greenhouse), "started")
        engine.APPLY.wait_idle(10)
        sitting._tick(self.store)
        engine.APPLY.wait_idle(10)
        self.assertFalse(sitting._tick(self.store))
        self.assertEqual({r["job_id"] for r in self.apply.runs}, {a, b})
        self.assertEqual(len(self.apply.runs), 2)
        self.assertTrue(all(r["auto_submit"] is False for r in self.apply.runs))
        self.assertEqual(sitting.state(self.store)["tally"], {"submitted": 2})
        self.assertEqual({self.store.get_job(j)["app_status"] for j in (a, b)}, {"SUBMITTED"})


class NeedsAiTest(Lanes, WebBase):
    def setUp(self):
        super().setUp()
        self.lanes()
        self.ai_job, self.captcha_job, self.you_job = self.need(1, ASKS_AI, "Go Engineer"), self.need(2, CAPTCHA), \
            self.need(3, ASKS_YOU, "Cleared Engineer")

    def ai(self, pending=None, on=True, fn=may_answer):
        """pending: what ai.answer.pending_ids gives; None: the module has no pending_ids, the page's fallback decides."""
        from jobwatch.ai import answer
        ids = None if pending is None else (lambda store: set(pending))
        for target, name, value in ((answer, "pending_ids", ids), (sitting, "ai_on", lambda store: on),
                                    (sitting, "may_answer_fn", lambda store: fn)):
            p = mock.patch.object(target, name, value, create=True)
            p.start()
            self.addCleanup(p.stop)

    def listed(self, body):
        return {int(x) for x in re.findall(r'id="need-(\d+)"', body)}

    def test_with_ai_on_a_job_waiting_only_for_answerable_questions_does_not_need_you(self):
        self.ai(pending={self.ai_job})
        self.page_without_the_ai_job()

    def test_without_pending_ids_the_page_falls_back_to_may_answer(self):
        self.ai(pending=None)
        self.page_without_the_ai_job()
        self.assertEqual(self.app.counts()["needs_you"], 3)        # the live status never runs the fallback

    def page_without_the_ai_job(self):
        body = self.get("/needs-you")[2]
        assert_clean_page(body)
        self.assertEqual(self.listed(body), {self.captcha_job, self.you_job})
        self.assertIn("1 job is being answered by your AI model", body)
        ai_line = body.split('class="needs__ai"', 1)[1].split("</details>", 1)[0]
        self.assertIn("Go Engineer", ai_line)
        asked = body.split('id="needs-asked"', 1)[1] if 'id="needs-asked"' in body else ""
        self.assertNotIn("experience do you have with Go", asked)
        self.assertRegex(body, r">2</\w+> applications are waiting for you")
        self.assertIn("Clear checks (2)", body)                     # the captcha and the clearance job, not the AI one

    def test_with_ai_off_or_without_may_answer_today_s_page(self):
        from jobwatch.ai import answer
        for pending, on, fn in ((set(), True, may_answer), (None, False, may_answer), (None, True, None)):
            with self.subTest(pending=pending, on=on, fn=fn):
                ids = None if pending is None else (lambda store: set())
                with mock.patch.object(answer, "pending_ids", ids, create=True), \
                        mock.patch.object(sitting, "ai_on", lambda store: on), \
                        mock.patch.object(sitting, "may_answer_fn", lambda store: fn):
                    body = self.get("/needs-you")[2]
                    self.assertEqual(self.app.counts()["needs_you"], 3)
                self.assertEqual(self.listed(body), {self.ai_job, self.captcha_job, self.you_job})
                self.assertNotIn("being answered by your AI model", body)

    def test_the_badge_the_dashboard_and_the_page_agree(self):
        for pending, want in (({self.ai_job}, 2), (set(), 3)):
            with self.subTest(pending=pending):
                from jobwatch.ai import answer
                with mock.patch.object(answer, "pending_ids", lambda store, p=pending: set(p)):
                    page, dash, badge = self.get("/needs-you")[2], self.get("/")[2], self.app.counts()["needs_you"]
                    apps = self.get("/applications")[2]       # the badge is the Waiting for you chip, on every page
                self.assertEqual(badge, want)
                self.assertRegex(page, r">%d</\w+> applications are waiting for you" % want)
                self.assertIn('<span class="needs-strip__count">%d</span>' % want, dash)
                waiting = int(re.search(r'bucket=waiting" class="chip chip--link"[^>]*><span>Waiting for you</span>'
                                        r'<span class="chip__count">(\d+)<', apps).group(1))
                self.assertRegex(page, r'data-needs-count[^>]*>%d<' % waiting)
                self.assertRegex(apps, r'data-needs-count[^>]*>%d<' % waiting)

    def test_ai_answers_count_only_in_auto_mode(self):
        from jobwatch.ai import client
        from jobwatch.models import Profile
        with mock.patch.object(client, "available", lambda store: True):
            engine.save_profile(Profile(current_title="Engineer", auto_apply=True, auto_submit=False))
            self.assertFalse(sitting.ai_on(self.store))             # Review mode never runs the AI pass
            engine.save_profile(Profile(current_title="Engineer", auto_apply=True, auto_submit=True))
            self.assertTrue(sitting.ai_on(self.store))
        with mock.patch.object(client, "available", lambda store: False):
            self.assertFalse(sitting.ai_on(self.store))

    def test_without_may_answer_the_answer_pass_rules_decide(self):
        from jobwatch.ai import answer
        q = {"label": "How many years of experience do you have with Go?", "kind": "", "options": []}
        clearance = {"label": "Do you hold an active security clearance?", "kind": "", "options": []}
        job, other = self.store.get_job(self.ai_job), self.store.get_job(self.you_job)
        with mock.patch.object(answer, "may_answer", None, create=True), \
                mock.patch.object(answer, "profile_fingerprint", lambda a: "fp1"):
            fn = sitting.may_answer_fn(self.store)
            self.assertTrue(fn(self.store, job, q))
            self.assertFalse(fn(self.store, other, clearance))     # never sent to a model
            key = answer._item(q, self.ai_job, "Acme Corp", job).key
            self.store.set_setting(answer.ASKED_KEY, {key: {"fp": "fp1", "state": "unknown", "fails": 0, "at": "x"}})
            self.assertFalse(sitting.may_answer_fn(self.store)(self.store, job, q))     # it said "not in your profile"
            with mock.patch.object(answer, "profile_fingerprint", lambda a: "fp2"):
                self.assertTrue(sitting.may_answer_fn(self.store)(self.store, job, q))  # the profile changed: asked again

    def test_the_real_module_missing_means_ai_off(self):
        with mock.patch.dict("sys.modules", {"jobwatch.ai": None}):
            self.assertFalse(sitting.ai_on(self.store))
            self.assertIsNone(sitting.may_answer_fn(self.store))


class ChecksPageTest(Lanes, WebBase):
    def setUp(self):
        super().setUp()
        self.f = self.lanes()

    def test_start_skip_stop_and_a_page_reload(self):
        a, b = self.need(1, CAPTCHA, "Captcha Engineer"), self.need(2, CODE, "Code Engineer")
        self.need(3, ASKS_YOU)
        body = self.get("/needs-you")[2]
        assert_clean_page(body)
        self.assertIn('id="%s"' % view.CHECKS_ID, body)
        self.assertIn("Clear checks (3)", body)
        self.assertNotIn("for an answer only you can give", body)
        self.assertRegex(body, r'<form method="post" action="/needs-you/checks/start"')
        s, h, _ = self.post("/needs-you/checks/start", {"next": "/needs-you"})
        self.assertEqual((s, h["Location"]), (303, "/needs-you"))
        self.assertIn("Opening", self.app._flash[0])
        first = self.f.calls[0][0]
        for _ in range(2):                                          # a reload shows the same sitting
            body = self.get("/needs-you")[2]
            assert_clean_page(body)
            self.assertIn("Open now in jobwatch's window: <a href=\"/job/%d\">" % first, body)
            self.assertIn("2 jobs after this one.", body)
            self.assertIn('action="/needs-you/checks/skip"', body)
            self.assertIn('action="/needs-you/checks/stop"', body)
        self.post("/needs-you/checks/skip", {"next": "/needs-you"})
        self.assertEqual(self.f.cancelled, [first])
        sitting._tick(self.store)
        self.assertEqual(len({c[0] for c in self.f.calls}), 2)
        self.post("/needs-you/checks/stop", {"next": "/needs-you"})
        self.assertIn("Clear checks stopped", self.app._flash[0])
        body = self.get("/needs-you")[2]
        self.assertIn("Stopped: nothing more opens.", body)
        self.f.end(self.store, self.f.calls[-1][0], "SUBMITTED", "submitted by you")
        sitting._tick(self.store)
        body = self.get("/needs-you")[2]
        self.assertIn("Last Clear checks: 1 sent, 1 skipped.", body)
        self.assertTrue(all(auto is False for _j, auto, _o in self.f.calls))

    def test_an_opened_unsent_job_s_card_reopens_it_only_in_the_window_and_offers_mark_applied(self):
        from jobwatch.models import Profile
        engine.save_profile(Profile(current_title="Engineer", auto_apply=True, auto_submit=True))     # Auto mode
        jid = self.need(1, OPENED_NOTE)
        body = self.get("/needs-you")[2]
        assert_clean_page(body)
        card = body.split('id="need-%d"' % jid, 1)[1].split("</article>", 1)[0]
        self.assertIn(">Reopen<", card)
        self.assertIn('action="/job/%d/applied"' % jid, card)
        self.assertNotIn("Open the form", card)
        self.assertIn("1 job was opened for you and closed without a confirmation", body)
        self.assertNotIn("Clear checks (1)", body)
        self.post("/needs-you/%d" % jid, {"n": "0", "save_only": "1"})          # Save answers: nothing goes out
        self.assertEqual(self.f.calls, [])
        self.post("/needs-you/%d" % jid, {"n": "0"})                            # Reopen: the visible window, never unattended
        self.assertEqual(self.f.calls, [(jid, False, PERSON)])

    def test_csrf_and_nothing_to_clear(self):
        self.assertEqual(self.post("/needs-you/checks/start", token=False)[0], 403)
        self.post("/needs-you/checks/start")
        self.assertEqual(self.app._flash[0], "No job is waiting for you in Clear checks right now.")
        self.post("/needs-you/checks/skip")
        self.assertEqual(self.app._flash[0], "No job is open in Clear checks.")

    def test_dashboard_card_starts_it(self):
        self.need(1, CAPTCHA), self.need(2, CODE)
        body = self.get("/")[2]
        self.assertRegex(body, r'<form method="post" action="/needs-you/checks/start"')
        self.assertIn("Clear checks (2)", body)
        self.post("/needs-you/checks/start", {"next": "/needs-you#needs-checks"})
        self.assertIn("Clear checks is on", self.get("/")[2])
