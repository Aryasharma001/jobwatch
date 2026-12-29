"""Greenhouse's emailed security-code step, on a fixture with the step's real DOM and strings (Greenhouse's own job-board front
end, 2026-12: fieldset#email-verification inside #application-form, eight #security-input boxes, its legend and label, and its
reCAPTCHA rejection line). After jobwatch's Submit the step means nothing was sent (GH_CODE_NOTE / GH_CAPTCHA_NOTE). With
code_wait the window stays open for the person: their code and Submit application with a confirmation is SUBMITTED, their
request with none is UNCONFIRMED, nothing from them is not sent again. An unattended run holds a window only with the one slot
and never headless. jobwatch never types into the code boxes."""
from __future__ import annotations

import types
from unittest import mock

from jobwatch.apply import runner
from tests.apply.fakes import FakePage
from tests.apply.test_runner import RunnerBase


GH_URL = "https://job-boards.greenhouse.io/acme/jobs/4000001"


class GreenhouseCodeBase(RunnerBase):
    html = "greenhouse_code_form.html"

    def prepare(self, outcome=None, **kw):
        super().prepare(outcome, **kw)
        self.page.url = GH_URL                                   # the not-sent rule needs Greenhouse's own host
        p = mock.patch.object(runner, "apply_url", return_value=GH_URL)
        p.start()
        self.addCleanup(p.stop)

    def go(self, **kw):
        records = []
        kw.setdefault("auto_submit", True)
        got = runner.run_apply(self.job, self.ans, on_event=lambda lvl, msg: self.events.append((lvl, msg)),
                               on_record=lambda kind, data: records.append(kind), **kw)
        return got, records

    def person_enters_the_code(self, confirmed=True):
        def act():
            for i in range(8):
                self.page.by_id("security-input-%d" % i).value = "aB3dE5gH"[i]
            self.page._form().attrs["data-outcome"] = "redirect" if confirmed else "code"
            self.page.click_submit()
        return act

    def boxes(self):
        return "".join(self.page.by_id("security-input-%d" % i).value for i in range(8))


class NotSentTests(GreenhouseCodeBase):
    def test_the_code_step_after_our_submit_is_not_sent(self):
        self.prepare()
        (status, note), records = self.go(unattended=True, headless=True)
        self.assertEqual((status, note), ("NEEDS_HUMAN", runner.GH_CODE_NOTE))
        self.assertEqual(self.page.submits, 1)
        self.assertIn("submitting", records)
        self.assertNotIn("waiting", records)
        self.assertEqual(self.boxes(), "")                       # never typed into

    def test_the_recaptcha_rejection_is_not_sent_either(self):
        self.prepare(outcome="reveal:recaptcha-error")
        (status, note), _r = self.go(unattended=True, headless=True)
        self.assertEqual((status, note), ("NEEDS_HUMAN", runner.GH_CAPTCHA_NOTE))
        self.assertIsNotNone(runner.CHALLENGE_RE.search("Please complete the reCAPTCHA and resubmit your application."))

    def test_another_vendor_or_an_unclear_step_is_judged_as_before(self):
        self.prepare()
        old = FakePage("greenhouse_form.html", self.clock, "code")               # another wording, outside the form
        old.click_submit()
        self.assertEqual(runner.gh_step(old, self.job), "")
        self.page.click_submit()
        self.assertEqual(runner.gh_step(self.page, self.job), "code")

    def test_a_confirmation_is_never_the_code_step(self):
        self.prepare(outcome="redirect")
        (status, _note), _r = self.go(unattended=True, headless=True)
        self.assertEqual(status, "SUBMITTED")


class PersonTypesTheCodeTests(GreenhouseCodeBase):
    def test_their_code_and_submit_with_a_confirmation_is_submitted(self):
        self.prepare()
        self.clock.at(200, self.person_enters_the_code())
        (status, note), records = self.go(code_wait=True)
        self.assertEqual((status, note), ("SUBMITTED", "submitted by you"))
        self.assertEqual(self.page.submits, 2)                   # jobwatch's first press, then the person's
        self.assertIn("waiting", records)
        self.assertTrue(any("Greenhouse emailed you a code for" in m for _l, m in self.events))

    def test_the_step_still_showing_at_the_end_is_not_sent(self):
        self.prepare()
        (status, note), _r = self.go(code_wait=True)
        self.assertEqual((status, note), ("NEEDS_HUMAN", runner.GH_CODE_NOTE))
        self.assertEqual(self.page.submits, 1)

    def test_their_request_with_no_confirmation_is_unconfirmed(self):
        self.prepare()
        self.clock.at(200, self.person_enters_the_code(confirmed=False))
        (status, note), _r = self.go(code_wait=True)
        self.assertEqual((status, note), ("UNCONFIRMED", runner.BY_YOU_SENT_NOTE))


class AwakeHoldTests(GreenhouseCodeBase):
    def test_an_unattended_run_holds_its_window_with_the_slot(self):
        self.prepare()
        self.clock.at(200, self.person_enters_the_code())
        (status, _note), records = self.go(unattended=True, headless=False, code_wait=True)
        self.assertEqual(status, "SUBMITTED")
        self.assertIn("waiting", records)
        self.assertFalse(runner._GH_HOLD.locked())               # the slot is free again

    def test_a_second_code_step_closes_at_once_while_one_window_is_held(self):
        self.prepare()
        self.assertTrue(runner._GH_HOLD.acquire(blocking=False))
        try:
            (status, note), records = self.go(unattended=True, headless=False, code_wait=True)
        finally:
            runner._GH_HOLD.release()
        self.assertEqual((status, note, "waiting" in records), ("NEEDS_HUMAN", runner.GH_CODE_NOTE, False))

    def test_a_headless_run_never_holds(self):
        self.prepare()
        (status, note), records = self.go(unattended=True, headless=True, code_wait=True)
        self.assertEqual((status, note, "waiting" in records), ("NEEDS_HUMAN", runner.GH_CODE_NOTE, False))


def post(url, rt="fetch"):
    return types.SimpleNamespace(method="POST", url=url, resource_type=rt)


class TelemetryTests(GreenhouseCodeBase):
    """Analytics a Greenhouse page sends by itself (Snowplow on c.spl.greenhouse.io, one POST per tracked event) and the usual
    collectors are never the form going out; a board named after one of them still is."""

    def watch(self):
        w = runner._Watch(lambda a: True, "greenhouse")
        w.form_url = GH_URL
        return w

    def test_snowplow_and_the_usual_collectors_are_telemetry(self):
        first_party = ["https://c.spl.greenhouse.io/com.snowplowanalytics.snowplow/tp2",
                       "https://job-boards.greenhouse.io/g/collect",
                       "https://job-boards.greenhouse.io/api/42/envelope/", "https://job-boards.greenhouse.io/api/v2/rum",
                       "https://job-boards.greenhouse.io/2/httpapi", "https://job-boards.greenhouse.io/rec/bundle",
                       "https://job-boards.greenhouse.io/tr/", "https://job-boards.greenhouse.io/action/0",
                       "https://job-boards.greenhouse.io/v1/t", "https://job-boards.greenhouse.io/decide/"]
        third_party = ["https://api.segment.io/v1/t", "https://api-js.mixpanel.com/track/",
                       "https://api2.amplitude.com/2/httpapi",
                       "https://heapanalytics.com/h", "https://rs.fullstory.com/rec/bundle",
                       "https://browser-intake-datadoghq.com/api/v2/rum",
                       "https://www.google-analytics.com/g/collect", "https://stats.g.doubleclick.net/g/collect",
                       "https://bat.bing.com/action/0", "https://www.facebook.com/tr/",
                       "https://o1.ingest.sentry.io/api/1/envelope/"]
        for url in first_party + third_party:
            with self.subTest(url=url):
                self.assertTrue(runner._telemetry(url))
                for rt in ("xhr", "fetch"):
                    w = self.watch()
                    w._request(post(url, rt))
                    self.assertEqual((len(w.posts), w.sent_form()), (0, False))

    def test_the_real_submit_still_counts_whatever_the_board_is_called(self):
        for token in ("initech", "amplitude", "datadog", "heap", "mixpanel", "fullstory", "segment-io"):
            with self.subTest(token=token):
                url = "https://boards.greenhouse.io/%s/jobs/101" % token
                w = self.watch()
                w._request(post(url))
                self.assertTrue(w.sent_form())
                self.assertEqual(len(w.posts) + len(w.maybe), 1)


class Review8Tests(GreenhouseCodeBase):
    def test_confirmation_wording_already_on_the_posting_does_not_confirm_the_code_wait(self):
        self.prepare()
        self.page.reveal("result")                               # "Thank you for applying." shows before anything is sent
        self.clock.at(200, self.person_enters_the_code(confirmed=False))
        (status, note), _r = self.go(code_wait=True)
        self.assertEqual((status, note), ("UNCONFIRMED", runner.BY_YOU_SENT_NOTE))

    def test_the_person_s_post_right_after_the_step_shows_is_seen(self):
        self.prepare()
        real = self.page._submit

        def press():                                             # jobwatch's press, then the person's at once
            real()
            if self.page.submits == 1:
                self.page.emit("request", post(GH_URL, "fetch"))
        self.page._submit = press
        (status, note), _r = self.go(code_wait=True)
        self.assertEqual((status, note), ("UNCONFIRMED", runner.BY_YOU_SENT_NOTE))

    def test_the_not_sent_rule_needs_greenhouse_s_host(self):
        self.prepare()
        self.page.url = "https://careers.example.com/jobs/1"
        self.page.click_submit()
        self.assertEqual(runner.gh_step(self.page, self.job), "")

    def test_after_our_press_a_captcha_or_a_form_error_stays_open_for_the_person(self):
        for outcome in ("captcha", "errors"):
            with self.subTest(outcome=outcome):
                self.events = []
                self.prepare(outcome=outcome)

                def finish():
                    self.page.hide("captcha-frame") if outcome == "captcha" else self.page.hide("errors")
                    self.page._form().attrs["data-outcome"] = "redirect"
                    self.page.click_submit()
                self.clock.at(self.clock.monotonic() + 200, finish)
                (status, note), records = self.go(code_wait=True)
                self.assertEqual((status, note), ("SUBMITTED", "submitted by you"))
                self.assertEqual(self.page.submits, 2)

    def test_a_blank_field_or_no_submit_button_is_left_to_the_person_unpressed(self):
        for patch in (mock.patch.object(runner, "_empty_required", side_effect=lambda page, fills, before_submit=False:
                                        ["Phone"] if before_submit else []),
                      mock.patch.object(runner, "_submit_button", return_value=None)):
            with self.subTest(patch=str(patch.attribute)), patch:
                self.prepare(outcome="redirect")
                self.clock.at(self.clock.monotonic() + 200, lambda: self.page.click_submit())
                (status, note), records = self.go(code_wait=True)
                self.assertEqual((status, note, self.page.submits), ("SUBMITTED", "submitted by you", 1))     # theirs only
                self.assertNotIn("submitting", records)
