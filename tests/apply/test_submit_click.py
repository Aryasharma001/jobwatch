"""A Submit click that times out after it may already have been sent stays UNCONFIRMED (never Needs you "nothing was sent", which
could make a person apply twice); only a click that sent nothing and left the form and its Submit button in place goes to Needs
you. Fake page only."""
from __future__ import annotations

import types
from unittest import mock

from jobwatch.apply import runner
from tests.apply.fakes import FakeLocator, FakePage, PWTimeout
from tests.apply.test_runner import RunnerBase


class SubmitClickTimeouts(RunnerBase):
    def slow_submit(self, dispatched: bool, methods=(), requests=()):
        """The Submit click raises a timeout; when `dispatched`, the page got the click first. During the click the page sends a
        fetch to its own apply address for each of `methods`, then each of `requests` as given."""
        real, seen = FakeLocator.click, []

        def click(loc, **kw):
            n = loc._one()
            if n.tag == "button" and runner.SUBMIT_RE.search(n.text()):
                seen.append(kw)
                if dispatched:
                    real(loc, **kw)
                for m in methods:
                    loc.page.emit("request", types.SimpleNamespace(method=m, url="http://local/apply", resource_type="fetch"))
                for r in requests:
                    loc.page.emit("request", r)
                raise PWTimeout("Timeout 8000ms exceeded")
            return real(loc, **kw)
        p = mock.patch.object(FakeLocator, "click", click)
        p.start()
        self.addCleanup(p.stop)
        return seen

    def run_submit(self, early=()):
        got = []

        def record(kind, data):
            got.append(kind)
            for r in early if kind == "submitting" else ():
                self.page.emit("request", r)
        status = runner.run_apply(self.job, self.ans, auto_submit=True, on_event=lambda lvl, msg: self.events.append((lvl, msg)),
                                  on_record=record)
        return status, got

    def test_background_requests_during_a_click_that_never_landed_do_not_count_as_sent(self):
        def req(url, rtype="xhr", method="POST"):
            return types.SimpleNamespace(method=method, url=url, resource_type=rtype)
        cases = {
            "beacon": req("http://local/apply", "beacon"), "ping": req("http://local/apply", "ping"),
            "other": req("http://local/apply", "other"), "no type": types.SimpleNamespace(method="POST", url="http://local/apply"),
            "analytics": req("http://local/analytics/v1/events"), "collect": req("http://local/collect?v=2", "fetch"),
            "sentry": req("http://local/api/sentry/envelope", "fetch"), "segment": req("http://local/segment/v1/t"),
            "recaptcha reload": req("http://local/recaptcha/api2/reload?k=x"), "stats": req("http://local/stats"),
            "tracking": req("http://local/tracking/pixel", "fetch"), "logging": req("http://local/logging/client", "fetch"),
            "cross-site": req("https://evil.example.org/submit", "fetch"),
            "other tenant": req("https://other.myworkdayjobs.com/wday/apply", "fetch"),
        }
        for name, r in cases.items():
            with self.subTest(request=name):
                self.prepare()
                self.slow_submit(dispatched=False, requests=(r,))
                (status, note), _got = self.run_submit()
                self.assertEqual((status, note), ("NEEDS_HUMAN", runner.SUBMIT_NOT_CLICKED_NOTE))

    def test_a_form_post_sent_before_the_click_does_not_count_as_sent(self):
        self.prepare()
        self.slow_submit(dispatched=False)
        early = types.SimpleNamespace(method="POST", url="http://local/apply", resource_type="fetch")
        (status, note), got = self.run_submit(early=(early,))
        self.assertIn("submitting", got)
        self.assertEqual((status, note), ("NEEDS_HUMAN", runner.SUBMIT_NOT_CLICKED_NOTE))

    def test_a_form_post_to_the_page_or_its_vendor_during_the_click_counts_as_sent(self):
        for url, rtype, method in (("http://local/apply", "xhr", "POST"), ("http://local/apply", "document", "POST"),
                                   ("https://boards.greenhouse.io/acme/jobs/1", "xhr", "POST"),
                                   ("https://jobs.lever.co/acme/1/apply", "fetch", "PUT"),
                                   ("http://local/api/application", "fetch", "PATCH")):
            with self.subTest(url=url, rtype=rtype):
                self.prepare()
                self.slow_submit(dispatched=False, requests=(types.SimpleNamespace(method=method, url=url, resource_type=rtype),))
                (status, note), _got = self.run_submit()
                self.assertEqual((status, note), ("UNCONFIRMED", runner.SUBMIT_MAYBE_SENT_NOTE))

    def test_a_post_that_left_during_the_click_keeps_the_job_unconfirmed(self):
        self.prepare()
        self.slow_submit(dispatched=True, methods=("GET", "POST"))
        (status, note), got = self.run_submit()
        self.assertEqual((status, note), ("UNCONFIRMED", runner.SUBMIT_MAYBE_SENT_NOTE))
        self.assertIn("check before applying again", note)
        self.assertIn("submitting", got)
        self.assertEqual(self.page.listeners.get("request"), [], "the request watcher is removed after the click")

    def test_an_address_change_or_a_vanished_form_keeps_the_job_unconfirmed(self):
        for outcome in ("redirect", "vanish"):
            with self.subTest(outcome=outcome):
                self.prepare(outcome=outcome)
                self.slow_submit(dispatched=True)
                (status, note), _got = self.run_submit()
                self.assertEqual((status, note), ("UNCONFIRMED", runner.SUBMIT_MAYBE_SENT_NOTE))

    def test_a_click_that_sent_nothing_and_left_the_form_in_place_goes_to_needs_you(self):
        self.prepare()
        self.slow_submit(dispatched=False, methods=("GET",))
        (status, note), _got = self.run_submit()
        self.assertEqual((status, note), ("NEEDS_HUMAN", runner.SUBMIT_NOT_CLICKED_NOTE))
        self.assertEqual(self.page.submits, 0)

    def test_the_click_does_not_wait_for_navigation(self):
        self.prepare()
        seen = self.slow_submit(dispatched=False)
        self.run_submit()
        self.assertEqual(seen[0].get("no_wait_after"), True)


class SubmitClickErrors(RunnerBase):
    """Any error the Submit click raises (not only a timeout) is judged like a timeout: maybe sent unless nothing says so and
    the form and its Submit button are still there."""
    CLOSED = "Target page, context or browser has been closed"
    run_submit = SubmitClickTimeouts.run_submit

    def failing_submit(self, error, dispatched=False, methods=(), close=False):
        real, real_role, real_locator = FakeLocator.click, FakePage.get_by_role, FakePage.locator

        def gone(page):
            if page.closed:
                raise RuntimeError(self.CLOSED)

        def click(loc, **kw):
            n = loc._one()
            if n.tag == "button" and runner.SUBMIT_RE.search(n.text()):
                if dispatched:
                    real(loc, **kw)
                for m in methods:
                    loc.page.emit("request", types.SimpleNamespace(method=m, url="http://local/apply", resource_type="fetch"))
                loc.page.closed = close
                raise error
            return real(loc, **kw)

        def get_by_role(page, *a, **kw):
            gone(page)
            return real_role(page, *a, **kw)

        def locator(page, *a, **kw):
            gone(page)
            return real_locator(page, *a, **kw)
        for name, fn in (("click", click),):
            p = mock.patch.object(FakeLocator, name, fn)
            p.start()
            self.addCleanup(p.stop)
        for name, fn in (("get_by_role", get_by_role), ("locator", locator)):
            p = mock.patch.object(FakePage, name, fn)
            p.start()
            self.addCleanup(p.stop)

    def test_the_target_closing_after_the_click_keeps_the_job_unconfirmed(self):
        self.prepare()
        self.failing_submit(RuntimeError(self.CLOSED), dispatched=True, close=True)
        (status, note), got = self.run_submit()
        self.assertEqual((status, note), ("UNCONFIRMED", runner.SUBMIT_MAYBE_SENT_NOTE))
        self.assertIn("submitting", got)

    def test_a_closed_page_with_no_other_signal_keeps_the_job_unconfirmed(self):
        self.prepare()
        self.failing_submit(RuntimeError(self.CLOSED), close=True)
        (status, note), _got = self.run_submit()
        self.assertEqual((status, note), ("UNCONFIRMED", runner.SUBMIT_MAYBE_SENT_NOTE))

    def test_a_generic_error_after_a_form_post_keeps_the_job_unconfirmed(self):
        self.prepare()
        self.failing_submit(Exception("Error: something went wrong"), methods=("POST",))
        (status, note), _got = self.run_submit()
        self.assertEqual((status, note), ("UNCONFIRMED", runner.SUBMIT_MAYBE_SENT_NOTE))

    def test_a_generic_error_that_moved_the_page_or_took_the_form_away_keeps_the_job_unconfirmed(self):
        for outcome in ("redirect", "vanish"):
            with self.subTest(outcome=outcome):
                self.prepare(outcome=outcome)
                self.failing_submit(Exception("Error: something went wrong"), dispatched=True)
                (status, note), _got = self.run_submit()
                self.assertEqual((status, note), ("UNCONFIRMED", runner.SUBMIT_MAYBE_SENT_NOTE))

    def test_a_generic_error_with_nothing_sent_and_the_form_in_place_goes_to_needs_you(self):
        self.prepare()
        self.failing_submit(Exception("Error: element is not attached"), methods=("GET",))
        (status, note), _got = self.run_submit()
        self.assertEqual((status, note), ("NEEDS_HUMAN", runner.SUBMIT_NOT_CLICKED_NOTE))
        self.assertEqual(self.page.submits, 0)
