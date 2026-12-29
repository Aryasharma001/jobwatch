"""generic.one_click: a site that applies with the profile stored on it when its Apply button is pressed. That press is the Submit:
never in practice or review mode, the "submitting" record first, one press, SUBMITTED only on the site's own "applied" wording or
a button now saying Applied after a form request. A press that opens a form continues with apply_page. GenericFake runs always;
the real-browser runs need JOBWATCH_BROWSER=1."""
from __future__ import annotations

import types
import unittest

from jobwatch import engine
from jobwatch.apply import generic, runner
from tests.apply.test_browser import ENABLED
from tests.apply.test_generic_scan import JOB, FakeCase, GenericFake, Site, _Site


class TabFake(GenericFake):
    """A button with data-tab opens a new tab on that address showing the fixture data-tab-html (a popup event)."""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.tabs = []

    def _click(self, n):
        if "data-tab" in n.attrs:
            self.clicks.append(n.attrs.get("id"))
            tab = GenericFake(n.attrs["data-tab-html"], self.clock, None, n.attrs["data-tab"])
            self.tabs.append(tab)
            self.emit("popup", tab)
            return
        return super()._click(n)


class _Sends(GenericFake):
    """The press of #open-apply also sends a form request."""

    def _click(self, n):
        if n.attrs.get("id") == "open-apply":
            self.emit("request", types.SimpleNamespace(method="POST", url=self.url, resource_type="fetch"))
        return super()._click(n)


class FakeNewTab(FakeCase):
    def press_to(self, there):
        self.page = TabFake("generic_one_click.html", self.clock)
        b = self.page.by_id("quick-apply")
        b.attrs.pop("data-one-click")
        b.attrs.update({"data-tab": there, "data-tab-html": "generic_one_page.html"})
        return generic.one_click(self.page, self.page.locator('[id="quick-apply"]'), auto_submit=True, practice=False,
                                 on_record=self.on_record, on_event=self.on_event, should_stop=None, job=JOB,
                                 answers=self.answers())

    def test_a_new_tab_on_the_same_site_is_filled_there(self):
        self.assertEqual(self.press_to("http://local/apply"), ("SUBMITTED", generic.SENT_NOTE))
        tab = self.page.tabs[0]
        self.assertEqual((self.page.clicks, tab.submits, tab.by_id("first_name").value), (["quick-apply"], 1, "Test"))
        self.assertEqual(self.kinds(), ["submitting", "answers", "submitting", "confirmation"])

    def test_a_new_tab_on_another_site_is_left_for_you_and_nothing_is_typed(self):
        self.assertEqual(self.press_to("http://jobs.initech.example/apply"),
                         ("NEEDS_HUMAN", runner.MOVED_NOTE.format(host="jobs.initech.example")))
        tab = self.page.tabs[0]
        self.assertEqual((tab.by_id("first_name").value, tab.submits, tab.clicks), ("", 0, []))
        self.assertEqual(self.kinds(), ["submitting"])
        self.assertLess(self.clock.now, runner.SUBMIT_WAIT_S)      # said at once, not after the wait ran out


class FakeOneClick(FakeCase):
    def press(self, *, auto=True, practice=False, on_record=None, should_stop=None, with_job=True, button='[id="quick-apply"]'):
        return generic.one_click(self.page, self.page.locator(button), auto_submit=auto, practice=practice,
                                 on_record=on_record or self.on_record, on_event=self.on_event, should_stop=should_stop,
                                 job=JOB if with_job else None, answers=self.answers() if with_job else None)

    def test_auto_presses_once_after_the_marker_and_reads_the_site_s_applied_state(self):
        self.fake("generic_one_click.html")
        self.assertEqual(self.press(), ("SUBMITTED", generic.ONE_CLICK_SENT_NOTE))
        self.assertEqual(self.page.clicks, ["quick-apply"])
        self.assertEqual(self.kinds(), ["submitting", "confirmation"])
        self.assertEqual(self.records[0][2], [])                      # the marker came before the press
        self.assertEqual(self.page.by_id("quick-apply").text(), "Applied")

    def test_practice_and_review_never_press(self):
        for kw, note in (({"practice": True}, f"{engine.PRACTICE_NOTE}; {generic.READY_NOTE}"),
                         ({"auto": False}, generic.READY_NOTE)):
            self.fake("generic_one_click.html")
            self.assertEqual(self.press(**kw), ("FILLED", note))
            self.assertEqual((self.page.clicks, self.kinds()), ([], []))

    def test_a_refused_marker_means_no_press(self):
        self.fake("generic_one_click.html")
        self.assertEqual(self.press(on_record=lambda kind, data: False), ("NEEDS_HUMAN", generic.MARKER_NOTE))
        self.assertEqual(self.page.clicks, [])

    def test_applied_wording_without_a_request_is_not_submitted(self):
        self.fake("generic_one_click.html")
        self.page.quiet_one_click = True
        self.assertEqual(self.press(), ("UNCONFIRMED", generic.ONE_CLICK_QUIET_NOTE))
        self.assertEqual(self.page.clicks, ["quick-apply"])

    def test_nothing_changes_after_the_press(self):
        self.fake("generic_one_click.html")
        self.page.by_id("quick-apply").attrs.pop("data-one-click")
        self.assertEqual(self.press(), ("UNCONFIRMED", generic.ONE_CLICK_UNSEEN_NOTE))
        self.assertEqual(self.page.clicks.count("quick-apply"), 1)

    def test_a_captcha_or_a_hidden_button_is_never_pressed(self):
        self.fake("generic_captcha.html")
        self.assertEqual(self.press(button='[id="submit-app"]'), ("NEEDS_HUMAN", runner.CAPTCHA_PAGE_NOTE))
        self.fake("generic_one_click.html")
        self.page.hide("quick-apply")
        self.assertEqual(self.press(), ("NEEDS_HUMAN", generic.NOT_PRESSED_NOTE))
        self.assertEqual((self.page.clicks, self.kinds()), ([], []))

    def test_a_stop_after_the_press_is_unconfirmed(self):
        self.fake("generic_one_click.html")
        self.page.by_id("quick-apply").attrs.pop("data-one-click")
        status, note = self.press(should_stop=lambda: bool(self.page.clicks))
        self.assertEqual((status, note), ("UNCONFIRMED", generic.STOPPED_AFTER_NOTE))

    def test_a_press_that_opens_a_form_continues_with_apply_page(self):
        self.fake("generic_one_click_form.html")
        status, _note = self.press(button='[id="open-apply"]')
        self.assertEqual(status, "SUBMITTED")
        self.assertEqual(self.page.clicks, ["open-apply", "submit-app"])
        self.assertEqual(self.page.submits, 1)
        self.assertEqual(self.page.by_id("first_name").value, "Test")
        self.assertEqual(self.kinds(), ["submitting", "answers", "submitting", "confirmation"])

    def test_a_form_without_the_job_is_left_for_you_and_a_press_that_sent_nothing_says_so(self):
        # Only a form opened and no form request went out: nothing was sent (2026-12-29, D4); with a request the site may
        # have applied, so the marker's UNCONFIRMED status stays (safety review 3, P2-2).
        self.fake("generic_one_click_form.html")
        self.assertEqual(self.press(button='[id="open-apply"]', with_job=False), ("NEEDS_HUMAN", generic.FORM_OPENED_NOTE))
        self.assertEqual((self.page.submits, self.page.by_id("first_name").value), (0, ""))
        self.assertEqual(self.kinds(), ["submitting", "nothing_sent"])
        self.records.clear()
        self.page = _Sends("generic_one_click_form.html", self.clock)
        self.assertEqual(self.press(button='[id="open-apply"]', with_job=False),
                         ("UNCONFIRMED", generic.PRESSED_THEN_NOTE.format(what=generic.FORM_OPENED_NOTE[len("missing: "):])))
        self.assertEqual(self.kinds(), ["submitting"])


@unittest.skipUnless(ENABLED, "set JOBWATCH_BROWSER=1 and install playwright to run real-browser tests")
class BrowserOneClick(Site):
    def press(self, name, selector, **kw):
        page = self.open(name)
        kw.setdefault("auto_submit", True)
        kw.setdefault("practice", False)
        return generic.one_click(page, page.locator(selector), on_record=self.on_record, on_event=self.on_event,
                                 should_stop=None, job=dict(JOB, apply_url=self.url(name)), answers=self.answers(), **kw)

    def test_one_click_apply(self):
        self.assertEqual(self.press("generic_one_click.html", "#quick-apply"), ("SUBMITTED", generic.ONE_CLICK_SENT_NOTE))
        self.assertEqual(len(self.posted("/__api/quick-apply")), 1)
        self.assertEqual(self.records[0], ("submitting", 0))
        self.assertEqual(self.page.inner_text("#quick-apply"), "Applied")
        self.assertEqual(self.settle_hits(), [])              # never "Apply to similar jobs", never "Save job"

    def test_practice_and_review_never_press(self):
        for kw in ({"practice": True}, {"auto_submit": False}):
            status, _note = self.press("generic_one_click.html", "#quick-apply", **kw)
            self.assertEqual(status, "FILLED")
            self.assertEqual((_Site.posts, self.page.inner_text("#quick-apply")), ([], "Apply"))

    def test_a_press_that_opens_a_form(self):
        status, _note = self.press("generic_one_click_form.html", "#open-apply")
        self.assertEqual(status, "SUBMITTED")
        self.assertEqual(len(self.posted("/__api/apply")), 1)
        self.assertIn(b"resume.pdf", self.posted("/__api/apply")[0])
        self.assertEqual(self.kinds(), ["submitting", "answers", "submitting", "confirmation"])
        self.assertEqual(self.settle_hits(), [])              # never the dialog's Close

    def test_a_dialog_whose_submit_sits_in_its_footer_outside_the_form(self):
        page = self.open("generic_one_click_form.html")
        page.evaluate("""() => {
          const foot = document.createElement('div');
          foot.className = 'dialog-footer';
          document.getElementById('submit-app').setAttribute('form', 'application-form');
          for (const id of ['dismiss', 'submit-app']) foot.appendChild(document.getElementById(id));
          document.getElementById('dialog').appendChild(foot);
        }""")
        status, _note = generic.one_click(page, page.locator("#open-apply"), auto_submit=True, practice=False,
                                          on_record=self.on_record, on_event=self.on_event, should_stop=None,
                                          job=dict(JOB, apply_url=self.url("generic_one_click_form.html")), answers=self.answers())
        self.assertEqual(status, "SUBMITTED")
        self.assertEqual(len(self.posted("/__api/apply")), 1)
        self.assertEqual(self.settle_hits(), [])

    def test_a_press_that_opens_a_new_tab_on_this_host(self):
        self.assertEqual(self.press("generic_one_click_tab.html", "#tab-same"), ("SUBMITTED", generic.SENT_NOTE))
        self.assertEqual(len(self.posted("/__apply")), 1)
        self.assertIn(b"first_name=Test", self.posted("/__apply")[0])
        self.assertEqual(self.kinds(), ["submitting", "answers", "submitting", "confirmation"])
        self.assertIn(self.url("__apply"), [p.url for p in self.page.context.pages])     # sent from the new tab

    def test_a_press_that_opens_a_new_tab_on_another_host(self):
        got = self.press("generic_one_click_tab.html", "#tab-other")
        self.assertEqual(got, ("NEEDS_HUMAN", runner.MOVED_NOTE.format(host="localhost")))
        hits = self.settle_hits()
        self.assertIn("/__landed_localhost", hits)
        self.assertFalse([h for h in hits if h.startswith("/__typed_landed")])
        self.assertEqual((_Site.posts, self.kinds()), ([], ["submitting"]))


if __name__ == "__main__":
    unittest.main()
