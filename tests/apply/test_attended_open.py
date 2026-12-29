"""A run the person starts in the visible window (runner.run_apply attended=True) opens the form even when required questions
have no answer: every known answer is filled, the rest is left for the person and nothing is pressed for them. Unattended,
auto-submitting and headless runs still refuse before any browser opens. A form request the window already sent makes a stopped
or closed run UNCONFIRMED, never a run to try again."""
from __future__ import annotations

import types

from jobwatch.apply import runner
from tests.apply.test_runner import RunnerBase

POST = types.SimpleNamespace(method="POST", url="http://local/job", resource_type="fetch")


class AttendedOpenTests(RunnerBase):
    def setUp(self):
        super().setUp()
        self.rules = [{"match": "why do you want", "answer": "I like the product."}]   # "Achievements" has no answer

    def go(self, stop=None, **kw):
        return runner.run_apply(self.job, self.ans, on_event=lambda lvl, msg: self.events.append((lvl, msg)),
                                should_stop=stop, **kw)

    def test_the_form_opens_with_the_question_left_for_the_person_and_their_submit_counts(self):
        self.prepare()
        self.clock.at(120, lambda: self.page.click_submit())
        self.assertEqual(self.go(auto_submit=False, attended=True), ("SUBMITTED", "submitted by you"))
        self.assertEqual(self.page.by_id("first_name").value, "Test")              # known answers filled
        self.assertEqual(self.page.by_id("question_9000010").value, "")            # the unanswered one is left alone
        self.assertEqual(self.page.submits, 1)                                     # the person's click only
        self.assertTrue(any("left for you to answer in the window" in m for _l, m in self.events))

    def test_left_unsent_it_is_filled_not_submitted_and_nothing_is_pressed(self):
        self.prepare()
        status, note = self.go(auto_submit=False, attended=True)
        self.assertEqual(status, "FILLED")
        self.assertEqual(self.page.submits, 0)

    def test_every_other_run_still_refuses_before_a_browser_opens(self):
        for kw in (dict(auto_submit=False), dict(auto_submit=True, attended=True), dict(auto_submit=False, attended=True,
                                                                                         unattended=True),
                   dict(auto_submit=False, attended=True, headless=True)):
            with self.subTest(**kw):
                self.prepare()
                status, note = self.go(**kw)
                self.assertEqual(status, "NEEDS_HUMAN")
                self.assertTrue(note.startswith("missing: Achievements"), note)
                self.assertEqual(self.pw.chromium.launches, [])


class SentThenStoppedTests(RunnerBase):
    def go(self, stop):
        return runner.run_apply(self.job, self.ans, auto_submit=False, should_stop=stop,
                                on_event=lambda lvl, msg: self.events.append((lvl, msg)))

    def test_a_form_request_then_skip_is_unconfirmed(self):
        self.prepare()
        stop = {"on": False}
        self.clock.at(60, lambda: self.page.emit("request", POST))
        self.clock.at(90, lambda: stop.update(on=True))
        self.assertEqual(self.go(lambda: stop["on"]), ("UNCONFIRMED", runner.BY_YOU_SENT_NOTE))

    def test_no_request_then_skip_is_stopped_as_before(self):
        self.prepare()
        stop = {"on": False}
        self.clock.at(90, lambda: stop.update(on=True))
        self.assertEqual(self.go(lambda: stop["on"]), ("ERROR", runner.STOPPED_NOTE))

    def test_a_form_request_then_the_wait_ends_is_unconfirmed(self):
        self.prepare()
        self.clock.at(60, lambda: self.page.emit("request", POST))
        self.assertEqual(self.go(None), ("UNCONFIRMED", runner.BY_YOU_SENT_NOTE))


class TypingIsNotSendingTests(RunnerBase):
    TYPEAHEAD = types.SimpleNamespace(method="POST", url="http://local/api/locations/autocomplete", resource_type="fetch")

    def test_a_type_ahead_request_then_skip_is_not_a_send(self):
        self.prepare()
        stop = {"on": False}
        self.clock.at(60, lambda: self.page.emit("request", self.TYPEAHEAD))
        self.clock.at(90, lambda: stop.update(on=True))
        got = runner.run_apply(self.job, self.ans, auto_submit=False, should_stop=lambda: stop["on"])
        self.assertEqual(got, ("ERROR", runner.STOPPED_NOTE))

    def test_everywhere_else_a_type_ahead_request_still_counts_as_maybe_sent(self):
        w = runner._Watch(lambda addr: True, "greenhouse")
        w.attach(types.SimpleNamespace(on=lambda *a: None))
        w.form_url = "http://local/job"
        w._request(self.TYPEAHEAD)
        self.assertEqual((w.sent(), w.sent_form()), (True, False))
        w._request(POST)
        self.assertEqual((w.sent(), w.sent_form()), (True, True))

    def test_a_type_ahead_maybe_request_is_not_a_send_either(self):
        w = runner._Watch(lambda addr: True, "greenhouse")
        w.attach(types.SimpleNamespace(on=lambda *a: None))
        w.form_url = "http://local/job"
        w._request(types.SimpleNamespace(method="POST", url="http://local/tracking/application/autocomplete",
                                         resource_type="fetch"))
        self.assertEqual((w.sent(), w.sent_form()), (True, False))
        w._request(types.SimpleNamespace(method="POST", url="http://local/tracking/application", resource_type="fetch"))
        self.assertEqual((w.sent(), w.sent_form()), (True, True))
