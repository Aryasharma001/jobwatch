"""The overnight screens: Last night (/last-night, report.last_night), Before tonight (/before-tonight, forecast.unblockers and
the told-once form POST /profile/once), the dashboard's Last night and Tonight cards and practice line, the practice checkbox and
/diagnostics on Settings, the Submit-already-clicked guard on the job page and Needs you, and the overnight checklist on
/welcome and /start."""
from __future__ import annotations

import re
import unittest
from unittest import mock

from jobwatch import engine
from jobwatch.ext import reasons
from jobwatch.web.routes import overnight
from jobwatch.web.ui.context import Ctx
from jobwatch.web.views import _again, _once, _tonight
from jobwatch.web.views import last_night as night_view

from tests.web.helpers import HOSTILE, WebBase
from tests.web.pages.test_welcome import assert_ledger_page, scenario_pages
from tests.web.ui.lint import assert_clean_page, assert_no_injection, hostile


def main_of(body: str) -> str:
    return body.split("<main", 1)[1].split("</main>", 1)[0]


def report(**over):
    r = {"since": "2026-12-27T22:00:00", "until": "2026-12-28T07:00:00", "jobs": 9, "submitted": 2, "unconfirmed": 3,
         "filled": 2, "needs_you": {"total": 1, "by_reason": [("a question: notice period", 1)]},
         "errors": {"total": 1, "by_vendor": [("Greenhouse", 1)], "by_reason": [("Greenhouse", "the page stopped responding", 1)]},
         "skipped": {"total": 0, "by_reason": []}, "questions": [{"label": "Notice period", "jobs": 4}],
         "unanswered_questions": 1, "jobs_waiting_on_questions": 1,
         "buckets": {"sent_confirmed": 1, "marked_by_you": 1, "sent_unconfirmed": 3, "practice": 1, "filled_waiting": 1,
                     "needs_you": 1, "error": 1, "no_browser": 0, "skipped": 0, "queued": 0},
         "vendors": [{"vendor": "greenhouse", "attempts": 6, "completed": 5, "submitted": 2, "confirmed": 1, "marked_by_you": 1,
                      "unconfirmed": 3, "filled": 0, "needs_you": 0, "errors": 1, "no_browser": 1, "skipped": 0, "paused": 1}],
         "events": {"sleep": [{"time": "2026-12-28T02:10:00", "text": "The computer was asleep or paused for about 40 minutes"}],
                    "breaker": [{"time": "2026-12-28T01:00:00", "text": "Applications to Greenhouse failed 5 times in a row"}]},
         "headlines": ["Sent 5 applications: 2 confirmed by the site, 3 sent but not confirmed (check your e-mail).",
                       "2 forms are filled and waiting for you to submit."]}
    r.update(over)
    return r


def row(vm, key):
    return next(c for c in vm.rows if c.key == key)


class OvernightScenarios(unittest.TestCase):
    PATHS = ("/last-night", "/before-tonight", "/", "/settings", "/welcome", "/start", "/profile")

    @classmethod
    def setUpClass(cls):
        cls.pages = scenario_pages(cls.PATHS)

    def test_every_scenario_renders_clean_with_styled_classes(self):
        for (sc, path), (status, headers, body) in self.pages.items():
            with self.subTest(scenario=sc, path=path):
                if sc == "fresh" and path not in ("/welcome",):
                    self.assertIn(status, (200, 302, 303))
                    continue
                self.assertEqual(status, 200)
                self.assertEqual(headers.get("Cache-Control") or headers.get("cache-control"), "no-store")
                assert_ledger_page(self, body, "%s %s" % (sc, path))


class NightViewModel(unittest.TestCase):
    # rows come from report.last_night's buckets (counts.classify), one row per bucket in counts.LABELS words; the old rows read
    # "submitted" (a job you marked counted as confirmed by the site) and left out the jobs that found no browser
    def test_not_confirmed_is_its_own_row_never_an_error_nor_confirmed(self):
        vm = night_view.night_vm(report())
        self.assertEqual(row(vm, "sent_confirmed").count, 1)
        self.assertEqual(row(vm, "marked_by_you").count, 1)
        self.assertEqual(row(vm, "sent_unconfirmed").count, 3)
        self.assertEqual(row(vm, "error").count, 1)
        self.assertNotIn("confirm", row(vm, "error").detail.lower())
        self.assertEqual((row(vm, "practice").count, row(vm, "filled_waiting").count), (1, 1))

    def test_practice_sentence_is_the_reports_own_and_shown_once(self):
        heads = ["Sent 1 application: 1 confirmed by the site.", "2 forms were filled for practice; nothing was sent."]
        vm = night_view.night_vm(report(headlines=heads, buckets={"practice": 2}))
        self.assertNotIn("filled_waiting", [c.key for c in vm.rows])
        self.assertEqual(list(vm.more).count("2 forms were filled for practice; nothing was sent."), 1)
        self.assertFalse(any("waiting for you to submit" in h for h in vm.more))

    def test_questions_link_only_while_a_job_waits_on_them(self):
        vm = night_view.night_vm(report(questions=[{"label": "Notice period", "jobs": 4}, {"label": "Gone", "jobs": 1}]),
                                 open_hrefs={"notice period": "/needs-you#asked-q-k1"})
        self.assertEqual([(q.label, q.href) for q in vm.asked], [("Notice period", "/needs-you#asked-q-k1"), ("Gone", "")])

    def test_events_in_time_order_and_vendor_line(self):
        vm = night_view.night_vm(report())
        self.assertEqual([e.kind for e in vm.events], ["breaker", "sleep"])
        self.assertEqual(vm.vendors, ("Greenhouse: 6 attempts; 1 confirmed by the site, 1 marked as applied by you, 3 sent but "
                                      "not confirmed, 1 failed, 1 could not start a browser. Paused once after repeated failures.",))

    def test_period_text(self):
        self.assertEqual(night_view.period_text("2026-12-27T22:00:00", "2026-12-28T07:00:00", False),
                         "22:00 on Sunday 27 December to 07:00 on Monday 28 December")
        self.assertTrue(night_view.period_text("2026-12-27T08:00:00", "2026-12-28T08:00:00", True).startswith("The last 24 hours"))

    def test_hostile_strings_stay_escaped(self):
        bad = hostile("n")
        vm = night_view.night_vm(report(questions=[{"label": bad, "jobs": 1}], headlines=[bad, bad],
                                        events={"stall": [{"time": bad, "text": bad}]},
                                        vendors=[{"vendor": bad, "attempts": 1}]), open_hrefs={bad.lower(): "/needs-you#x"})
        html = night_view.render(Ctx(token="t"), vm)
        assert_clean_page(html)
        assert_no_injection(html)

    def test_empty_period_is_an_empty_state(self):
        vm = night_view.night_vm(report(jobs=0, headlines=["Nothing was applied to in this period."], events={}))
        html = night_view.render(Ctx(), vm)
        self.assertIn("Nothing ran in this period.", html)
        self.assertNotIn('class="ledger"', html)


class TonightCard(unittest.TestCase):
    def forecast(self, **over):
        t = {"expected": 37, "binding": "cap", "limit_text": "the daily limit of 40", "headline": "jobwatch can apply to about 37 jobs",
             "practice": False, "needs_person": {"total": 4, "alert": 1, "assist": 3},
             "window": {"open_now": False, "begin": "2026-12-28T22:00:00", "end": "2026-12-29T07:00:00", "all_day": False}}
        t.update(over)
        return _tonight.tonight_vm(t)

    def test_figure_limit_people_and_links(self):
        # the figure is the measured "by themselves" number (forecast expected_by_itself), never the bare limit (was "About 37")
        html = _tonight.card(self.forecast(fillable_share=0.4, expected_by_itself=14, expected_need_you=21))
        text = re.sub(r"<[^>]+>", "", html)
        self.assertIn("About14applications go out by themselves from 22:00 to 07:00", text)
        self.assertIn("About 21 will stop on a question and need you.", text)
        self.assertNotIn("37", text)
        self.assertIn("The limit tonight: the daily limit of 40.", text)
        self.assertIn("4 jobs in your scope need a person: 1 on sites jobwatch cannot fill, 3 where you", text)
        self.assertIn('href="/settings#limits"', html)
        self.assertIn('href="/before-tonight"', html)

    def test_no_figure_when_nothing_goes_out_by_itself(self):
        for binding in ("off", "review"):
            html = _tonight.card(self.forecast(binding=binding, expected=0, headline="Review mode fills each form."))
            self.assertNotIn("tonight__n", html)
            self.assertIn("Review mode fills each form.", html)

    def test_practice_says_nothing_is_sent_and_no_number_is_invented(self):
        html = _tonight.card(self.forecast(practice=True, needs_person={"total": 0}, fillable_share=0.5, expected_by_itself=3,
                                           expected_need_you=3))
        self.assertIn("forms filled completely from 22:00 to 07:00; nothing is sent", html)
        self.assertNotIn("need a person", html)
        self.assertIsNone(_tonight.tonight_vm({"headline": "x"}))


def _at_night(store, jid, status, note, when):
    store.set_application(jid, status, note)
    with store._tx() as db:
        db.execute("UPDATE applications SET time=? WHERE id=(SELECT MAX(id) FROM applications WHERE job_id=?)", (when, jid))


class LastNightPage(WebBase):
    def test_counts_from_the_store_in_the_applying_period(self):
        engine.save_pacing(self.store, engine.load_profile(), apply_hours_start=22, apply_hours_end=7)
        a, b, c, d = (self.add_job(i, "Backend Engineer %d" % i, token="t%d" % i) for i in range(1, 5))
        now = "2026-12-28T10:00:00"
        _at_night(self.store, a, "SUBMITTED", "submitted", "2026-12-28T01:00:00")
        _at_night(self.store, b, "UNCONFIRMED", "submit not confirmed", "2026-12-28T02:00:00")
        _at_night(self.store, c, "FILLED", engine.PRACTICE_NOTE, "2026-12-28T03:00:00")
        _at_night(self.store, d, "ERROR", "stopped", "2026-12-27T12:00:00")          # before the period: not counted
        self.store.log_event("warn", "The computer was asleep or paused for about 40 minutes")
        from datetime import datetime
        with mock.patch.object(engine, "clock", return_value=datetime.fromisoformat(now).timestamp()):
            s, h, body = self.get("/last-night")
        self.assertEqual(s, 200)
        self.assertEqual(h.get("Cache-Control"), "no-store")
        m = main_of(body)
        cells = dict(re.findall(r"<strong>([^<]+)</strong>.*?</td><td class=\"num\">(\d+)</td>", m, re.S))
        # counts.LABELS words; "submitted" is not a jobwatch submit note, so that job is marked by you, not confirmed
        self.assertEqual((cells["Marked as applied by you"], cells["Sent and confirmed by the site"], cells["Sent but not confirmed"],
                          cells["Filled for practice (nothing sent)"], cells["Failed with an error"]), ("1", "0", "1", "1", "0"))
        self.assertIn("22:00 on Sunday 27 December to 07:00 on Monday 28 December", m)
        self.assertNotIn("asleep", m.lower())        # the event was logged now, after the period

    def test_empty_state_and_nav_link(self):
        s, _h, body = self.get("/last-night")
        self.assertEqual(s, 200)
        self.assertIn("Nothing ran in this period.", body)
        self.assertIn('href="/" class="rail__link" title="Today" aria-current="page"', body)     # Last night belongs to Today

    def test_dashboard_cards_and_practice_line(self):
        body = main_of(self.get("/")[2])
        self.assertIn('id="dash-night"', body)
        self.assertIn('href="/last-night"', body)
        self.assertIn('id="dash-tonight"', body)
        self.assertNotIn("Practice is on", body)
        engine.save_pacing(self.store, engine.load_profile(), rehearsal=1)
        self.assertIn("Practice is on: forms are filled and nothing is sent.", main_of(self.get("/")[2]))


class BeforeTonightPage(WebBase):
    BLOCKERS = [{"key": "k1", "label": "Are you legally authorised to work here?", "kind": "bool", "options": [], "jobs": 7,
                 "job_ids": [1], "category": "work authorisation or legal", "sensitive": True,
                 "href": "/needs-you#asked-q-k1", "text": ""},
                {"key": "k2", "label": HOSTILE, "kind": "text", "options": [], "jobs": 1, "job_ids": [2], "category": "question",
                 "sensitive": False, "href": "javascript:alert(1)", "text": ""}]

    def test_blockers_link_to_needs_you_and_say_who_answers(self):
        with mock.patch.object(overnight, "unblockers", return_value=self.BLOCKERS):     # the one grouping (G9)
            s, h, body = self.get("/before-tonight")
        self.assertEqual((s, h.get("Cache-Control")), (200, "no-store"))
        m = main_of(body)
        self.assertIn('href="/needs-you#asked-q-k1"', m)
        self.assertIn("frees 7 jobs", m)
        self.assertIn("A work authorisation or legal question: answer it yourself; jobwatch never guesses it.", m)
        self.assertNotIn("javascript:", m)
        self.assertNotIn(HOSTILE, m)
        self.assertEqual(m.count("Only you"), 1)
        self.assertIn('action="/profile/once"', m)

    def test_empty_list(self):
        self.assertIn("No question is holding a job right now.", self.get("/before-tonight")[2])

    def test_told_once_saves_only_good_lines_and_shows_the_rest_with_reasons(self):
        self.apply.answers["skill_years"] = "Java: 2"
        s, h, _ = self.post("/profile/once", {"skill_years": "Python: 4\nnot a skill line\nPython: 5; Go: 99\nAWS: 3",
                                               "current_fixed_ctc": "18,00,000", "next": "/before-tonight#once"})
        self.assertEqual((s, h["Location"]), (303, "/before-tonight#once"))
        self.assertEqual(self.apply.answers["skill_years"], "Python: 4; AWS: 3")
        self.assertEqual(self.apply.answers["current_fixed_ctc"], "1800000")
        self.assertEqual(self.app._flash[1], "warn")
        body = self.get("/before-tonight")[2]
        self.assertIn("&quot;not a skill line&quot; (write it as skill: years, such as Python: 4)", body)
        self.assertIn("&quot;Python: 5&quot; (this skill is already given above)", body)
        self.assertIn("&quot;Go: 99&quot; (years must be from 0 to 60)", body)
        self.assertNotIn("not a skill line", self.get("/before-tonight")[2])      # shown once

    def test_pay_must_be_digits_and_empty_clears(self):
        self.apply.answers["current_fixed_ctc"] = "1500000"
        self.post("/profile/once", {"skill_years": "", "current_fixed_ctc": "18 LPA"})
        self.assertEqual(self.apply.answers["current_fixed_ctc"], "1500000")
        self.assertIn("write the yearly amount in digits only", self.get("/profile")[2])
        self.post("/profile/once", {"skill_years": "", "current_fixed_ctc": ""})
        self.assertNotIn("current_fixed_ctc", self.apply.answers)
        self.assertNotIn("skill_years", self.apply.answers)

    def test_csrf_and_the_profile_shows_the_same_form(self):
        self.assertEqual(self.post("/profile/once", {"skill_years": "Python: 4"}, token=False)[0], 403)
        self.apply.answers.update(skill_years="Python: 4", current_fixed_ctc="1800000")
        body = main_of(self.get("/profile")[2])
        self.assertIn('href="#once"', body)
        self.assertEqual(body.count('action="/profile/once"'), 1)
        self.assertIn(">Python: 4</textarea>", body)
        self.assertIn('value="1800000"', body)
        self.assertIn('name="next" value="/profile#once"', body)
        self.assertIn(_once.CTC_HINT[:60], body)


class PracticeAndDiagnostics(WebBase):
    def test_practice_checkbox_round_trip(self):
        self.assertIn('name="rehearsal"', self.get("/settings")[2])
        self.post("/settings/pacing", {"rehearsal_form": "1", "rehearsal": "1"})
        self.assertTrue(engine.practice_on(self.store))
        self.assertRegex(self.get("/settings")[2], r'<input type="checkbox" name="rehearsal" value="1" checked')
        self.post("/settings/pacing", {"company_cooldown_days": "5"})          # a form without the box keeps the value
        self.assertTrue(engine.practice_on(self.store))
        self.post("/settings/pacing", {"rehearsal_form": "1"})
        self.assertFalse(engine.practice_on(self.store))

    def test_diagnostics_is_plain_text_not_cached(self):
        self.assertIn('href="/diagnostics"', self.get("/settings")[2])
        s, h, body = self.get("/diagnostics")
        self.assertEqual(s, 200)
        self.assertTrue(h["Content-Type"].startswith("text/plain"))
        self.assertEqual(h.get("Cache-Control"), "no-store")
        self.assertTrue(body.startswith("jobwatch diagnostics"))


class SubmitClicked(WebBase):
    def clicked_job(self, note="missing: Notice period? [unknown question]"):
        jid = self.add_job(1, "Backend Engineer")
        self.store.set_application(jid, "UNCONFIRMED", "submit not confirmed")
        self.store.set_application(jid, "NEEDS_HUMAN", note)
        return jid

    def test_needs_you_without_the_tick_the_job_stays(self):
        jid = self.clicked_job()
        body = self.get("/needs-you")[2]
        card = body.split('id="need-%d"' % jid, 1)[1].split("</article>", 1)[0]
        self.assertIn(_again.CLICKED_TEXT, card)
        self.assertIn('name="apply_again"', card)
        self.assertNotIn('action="/job/%d/apply"' % jid, card)
        with mock.patch.object(engine.APPLY, "submit") as submit, mock.patch.object(engine, "requeue_answered") as requeue:
            s, _h, _ = self.post("/needs-you/%d" % jid, {"n": "0"})
        self.assertEqual(s, 303)
        submit.assert_not_called()
        requeue.assert_not_called()
        self.assertEqual(self.store.get_job(jid)["app_status"], "NEEDS_HUMAN")
        self.assertIn(_again.CLICKED_TEXT, self.app._flash[0])

    def test_needs_you_with_the_tick_passes_apply_again(self):
        jid = self.clicked_job("a CAPTCHA page")
        p = engine.load_profile()
        engine.set_auto_mode(p, "auto")
        engine.save_profile(p)
        res = {"queued": [jid], "waiting": [], "kept": [], "skipped": []}
        with mock.patch.object(engine, "requeue_answered", return_value=res) as requeue:
            self.post("/needs-you/%d" % jid, {"n": "0", "apply_again": "1"})
        self.assertEqual(requeue.call_args.kwargs["apply_again"], [jid])

    def test_job_page_asks_for_the_tick_before_assisted_apply(self):
        jid = self.clicked_job()
        body = main_of(self.get("/job/%d" % jid)[2])
        self.assertIn(_again.CLICKED_TEXT, body)
        form = body.split('action="/job/%d/apply"' % jid, 1)[1].split("</form>", 1)[0]
        self.assertIn('name="apply_again"', form)
        with mock.patch.object(engine.APPLY, "submit", return_value=True) as submit:
            self.post("/job/%d/apply" % jid, {"next": "/job/%d" % jid})
            submit.assert_not_called()
            self.post("/job/%d/apply" % jid, {"next": "/job/%d" % jid, "apply_again": "1"})
            submit.assert_called_once()

    def test_a_fresh_job_keeps_its_one_click_apply(self):
        jid = self.add_job(2, "Backend Engineer")
        body = main_of(self.get("/job/%d" % jid)[2])
        self.assertNotIn(_again.CLICKED_TEXT, body)
        self.assertNotIn('name="apply_again"', body)


class OvernightChecklist(WebBase):
    def test_welcome_and_start_derive_the_hours(self):
        for path in ("/welcome", "/start"):
            self.assertIn("Right now jobwatch applies at any hour of the day.", self.get(path)[2])
        engine.save_pacing(self.store, engine.load_profile(), apply_hours_start=22, apply_hours_end=7, rehearsal=1)
        for path in ("/welcome", "/start"):
            body = main_of(self.get(path)[2])
            self.assertIn('id="overnight"', body)
            self.assertIn("Your applying hours are 22:00 to 07:00", body)
            self.assertIn("Practice is on now", body)
            self.assertIn('href="/before-tonight"', body)
            self.assertIn('href="/last-night"', body)
        self.assertEqual(main_of(self.get("/welcome")[2]).count("btn--primary"), 1)


class PublicNames(unittest.TestCase):
    def test_aliases(self):
        self.assertIs(engine.PACING_LIMITS, engine._PACING_LIMITS)
        self.assertEqual(reasons.note_codes("No submit button was found."), [reasons.NO_SUBMIT_BUTTON])
        self.assertEqual(reasons.note_codes(None), [])


if __name__ == "__main__":
    unittest.main()
