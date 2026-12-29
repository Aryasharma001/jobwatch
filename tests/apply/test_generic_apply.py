"""generic.apply_page on the local generic_*.html fixtures: GenericFake runs always, the real-browser runs need JOBWATCH_BROWSER=1.

What is proven on both: nothing is typed into a password, hidden or honeypot control; the final control is never pressed in
practice, in review mode or when anything is missing; the "submitting" record comes before the one press and a refused record
stops it; Submit is pressed exactly once; Back, Cancel, Save draft and "apply to similar" are never pressed; the statuses say
what happened (SUBMITTED only on a confirmation after a form request)."""
from __future__ import annotations

import unittest

from jobwatch import engine
from jobwatch.apply import generic, runner
from tests.apply.test_browser import ENABLED
from tests.apply.fakes import Node
from tests.apply.test_generic_scan import JOB, FakeCase, Site, _Site, rec

ONE_PAGE = ("first_name", "last_name", "contact_email", "phone")


class FakeApply(FakeCase):
    def run_page(self, html, *, outcome=None, auto=True, practice=False, answers=None, on_record=None, should_stop=None,
                 **kw):
        self.fake(html, outcome)
        return generic.apply_page(self.page, JOB, answers if answers is not None else self.answers(), auto_submit=auto,
                                  practice=practice, on_event=self.on_event, on_record=on_record or self.on_record,
                                  should_stop=should_stop, **kw)

    def value(self, name):
        n = self.page.root.find(lambda x: x.attrs.get("name") == name)[0]
        return n.files if n.attrs.get("type") == "file" else n.value

    def test_auto_fills_presses_once_after_the_marker_and_is_confirmed(self):
        status, note = self.run_page("generic_one_page.html")
        self.assertEqual((status, note), ("SUBMITTED", generic.SENT_NOTE))
        self.assertEqual([self.value(n) for n in ONE_PAGE], ["Test", "User", "test@example.com", "+911234567890"])
        self.assertEqual(self.value("resume"), ["resume.pdf"])
        self.assertTrue(self.page.by_id("exp").value)
        self.assertTrue([n for n in self.page.root.find(lambda x: x.attrs.get("name") == "auth") if n.checked][0].attrs["value"]
                        == "1")
        self.assertEqual(self.page.submits, 1)
        self.assertEqual(self.kinds(), ["answers", "submitting", "confirmation"])
        marker = [r for r in self.records if r[0] == "submitting"][0]
        self.assertEqual((marker[1], "submit-app" in marker[2]), (0, False))      # written before the press
        self.assertNotIn("save-draft", self.page.clicks)
        self.assertEqual((self.page.by_id("q").value, self.page.by_id("news-email").value), ("", ""))

    def test_practice_and_review_fill_everything_and_never_press(self):
        status, note = self.run_page("generic_one_page.html", practice=True)
        self.assertEqual((status, note), ("FILLED", engine.PRACTICE_NOTE))
        self.assertEqual(self.value("first_name"), "Test")
        self.assertEqual((self.page.submits, "submitting" in self.kinds()), (0, False))
        self.records.clear()
        status, note = self.run_page("generic_one_page.html", auto=False)
        self.assertEqual((status, note), ("FILLED", generic.FILLED_NOTE))
        self.assertEqual((self.page.submits, "submitting" in self.kinds()), (0, False))

    def test_a_missing_required_answer_stops_before_anything_is_typed(self):
        status, note = self.run_page("generic_one_page.html", answers=self.answers(first_name=""))
        self.assertEqual(status, "NEEDS_HUMAN")
        self.assertTrue(note.startswith("missing: First name [") and note.endswith("]"), note)
        self.assertEqual((self.value("last_name"), self.page.submits), ("", 0))
        self.assertEqual(self.kinds(), ["answers"])
        self.assertIn("alert", [lv for lv, _m in self.events])

    def test_a_refused_marker_means_no_press(self):
        for refuse in (lambda kind, data: False if kind == "submitting" else None,
                       lambda kind, data: (_ for _ in ()).throw(OSError("disk full")) if kind == "submitting" else None):
            status, note = self.run_page("generic_one_page.html", on_record=refuse)
            self.assertEqual((status, note), ("NEEDS_HUMAN", generic.MARKER_NOTE))
            self.assertEqual(self.page.submits, 0)

    def test_the_wizard_walks_next_and_continue_and_never_back_cancel_or_draft(self):
        status, _note = self.run_page("generic_wizard.html")
        self.assertEqual(status, "SUBMITTED")
        self.assertEqual(self.page.clicks, ["next-1", "next-2", "submit-app"])
        self.assertEqual(self.page.submits, 1)
        self.assertEqual(self.value("resume"), ["resume.pdf"])
        self.assertEqual([n.attrs["value"] for n in self.page.root.find(lambda x: x.attrs.get("name") == "sponsor") if n.checked],
                         ["n"])
        # every press may send: the marker comes before each step's press as well as before Submit (2026-12-29, D2)
        self.assertEqual(self.kinds(), ["submitting", "submitting", "answers", "submitting", "confirmation"])
        self.assertEqual([c for k, _s, c in self.records if k == "submitting"], [[], ["next-1"], ["next-1", "next-2"]])

    def test_the_wizard_in_practice_and_review_fills_the_first_page_and_presses_nothing(self):
        # a step may send the form, so practice and review press no step either (2026-12-29, D1)
        status, note = self.run_page("generic_wizard.html", practice=True)
        self.assertEqual((status, note, self.page.submits, self.page.clicks), ("FILLED", engine.PRACTICE_NOTE, 0, []))
        status, note = self.run_page("generic_wizard.html", auto=False)
        self.assertEqual((status, note, self.page.submits, self.page.clicks), ("FILLED", generic.FIRST_PAGE_NOTE, 0, []))
        self.assertNotIn("submitting", self.kinds())

    def test_more_steps_than_allowed(self):
        status, note = self.run_page("generic_wizard.html", max_steps=2)
        self.assertEqual((status, note), ("NEEDS_HUMAN", generic._kept(generic.TOO_MANY_STEPS_NOTE.format(n=2))))
        self.assertEqual(self.page.submits, 0)

    def test_a_step_that_does_not_move_on(self):
        self.fake("generic_wizard.html")
        self.page.by_id("next-1").attrs.pop("data-next")      # Next does nothing
        status, note = generic.apply_page(self.page, JOB, self.answers(), auto_submit=True, practice=False, on_event=self.on_event,
                                          on_record=self.on_record, should_stop=None)
        self.assertEqual((status, note), ("NEEDS_HUMAN", generic._kept(generic.STUCK_NOTE.format(button="Next", error=""))))
        self.assertIn(generic.STEP_KEPT, note)
        self.assertEqual(self.page.clicks.count("next-1"), 1)

    def test_a_password_field_is_a_sign_in_page_and_nothing_is_typed(self):
        status, note = self.run_page("generic_password.html")
        self.assertEqual((status, note), ("NEEDS_HUMAN", generic.SIGNED_OUT_NOTE.format(host="local")))
        self.assertEqual([self.value(n) for n in ("email", "password", "website")], ["", "", ""])
        self.assertEqual((self.page.submits, self.page.clicks), (0, []))

    def test_honeypots_stay_empty(self):
        status, _note = self.run_page("generic_honeypot.html", outcome="redirect")
        self.assertEqual(status, "SUBMITTED")
        self.assertEqual([self.value(n) for n in ("first_name", "email")], ["Test", "test@example.com"])
        self.assertEqual([self.value(n) for n in ("website", "hp_comment", "email_confirm", "fax_only", "token")],
                         ["", "", "", "", "t-1"])

    def test_a_captcha_stops_before_anything_is_typed(self):
        status, note = self.run_page("generic_captcha.html")
        self.assertEqual((status, note), ("NEEDS_HUMAN", runner.CAPTCHA_PAGE_NOTE))
        self.assertEqual((self.value("first_name"), self.page.submits), ("", 0))

    def test_a_form_error_after_submit_is_left_for_you_and_never_pressed_again(self):
        status, note = self.run_page("generic_submit_error.html", outcome="errors")
        self.assertEqual(status, "NEEDS_HUMAN")
        self.assertIn("the form shows an error after Submit", note)
        self.assertEqual(self.page.submits, 1)

    def test_a_form_that_goes_away_without_a_confirmation_is_unconfirmed(self):
        status, note = self.run_page("generic_submit_error.html", outcome="vanish")
        self.assertEqual((status, note), ("UNCONFIRMED", generic.UNSEEN_NOTE))
        self.assertEqual(self.page.submits, 1)

    def test_a_confirmation_without_a_form_request_is_not_submitted(self):
        self.fake("generic_one_page.html")
        self.page.emit = lambda event, payload: None           # the press sends nothing the watch can see
        status, _note = generic.apply_page(self.page, JOB, self.answers(), auto_submit=True, practice=False,
                                           on_event=self.on_event, on_record=self.on_record, should_stop=None)
        self.assertNotEqual(status, "SUBMITTED")
        self.assertEqual(self.page.submits, 1)

    def test_the_page_moving_to_another_site_mid_fill(self):
        self.fake("generic_redirect.html")
        self.page.moves["first_name"] = "http://localhost/landed"
        status, note = generic.apply_page(self.page, JOB, self.answers(), auto_submit=True, practice=False, on_event=self.on_event,
                                          on_record=self.on_record, should_stop=None)
        self.assertEqual((status, note), ("NEEDS_HUMAN", runner.MOVED_NOTE.format(host="localhost")))
        self.assertEqual((self.value("last_name"), self.value("email"), self.page.submits), ("", "", 0))

    def test_a_stop_before_the_press_and_after_it(self):
        status, note = self.run_page("generic_one_page.html", should_stop=lambda: True)
        self.assertEqual((status, note, self.page.submits), ("ERROR", runner.STOPPED_NOTE, 0))
        status, note = self.run_page("generic_submit_error.html", outcome="vanish", should_stop=lambda: self.page.submits > 0)
        self.assertEqual((status, note, self.page.submits), ("UNCONFIRMED", generic.STOPPED_AFTER_NOTE, 1))

    def test_never_submit_and_apply_to_similar_jobs(self):
        status, _note = self.run_page("generic_post_panel.html")
        self.assertEqual(status, "SUBMITTED")
        self.assertEqual(self.page.clicks, ["apply-btn"])

    def test_a_required_control_the_scan_missed_stops_the_submit(self):
        self.fake("generic_one_page.html")
        self.page.unseen.add("notes")
        self.page.by_id("notes").attrs["required"] = ""
        status, note = generic.apply_page(self.page, JOB, self.answers(), auto_submit=True, practice=False,
                                          on_event=self.on_event, on_record=self.on_record, should_stop=None)
        self.assertEqual(status, "NEEDS_HUMAN")
        self.assertTrue(note.startswith("missing: Anything else you want us to know? (required, still empty before Submit)"), note)
        self.assertEqual((self.page.submits, "submitting" in self.kinds()), (0, False))

    def test_a_closed_posting_is_skipped(self):
        self.fake("generic_one_click.html")
        self.page.by_id("job").children.append("This job is no longer accepting applications.")
        status, note = generic.apply_page(self.page, JOB, self.answers(), auto_submit=True, practice=False,
                                          on_event=self.on_event, on_record=self.on_record, should_stop=None)
        self.assertEqual((status, note, self.page.clicks), ("SKIPPED", runner.CLOSED_NOTE, []))

    def test_a_submit_button_on_a_page_without_a_form_is_never_pressed(self):
        self.fake("generic_one_click.html")
        self.page.by_id("quick-apply").children = ["Submit your resume"]
        status, note = generic.apply_page(self.page, JOB, self.answers(), auto_submit=True, practice=False,
                                          on_event=self.on_event, on_record=self.on_record, should_stop=None)
        self.assertEqual((status, note, self.page.clicks), ("NEEDS_HUMAN", generic.NO_FORM_NOTE, []))

    def test_a_page_without_fields_after_a_step_takes_no_apply_button(self):
        self.fake("generic_wizard.html")
        step3 = self.page.by_id("step-3")
        step3.children = [c for c in step3.children if isinstance(c, str) or c.tag != "fieldset"]
        self.page.by_id("submit-app").children = ["Apply"]
        status, note = generic.apply_page(self.page, JOB, self.answers(), auto_submit=True, practice=False,
                                          on_event=self.on_event, on_record=self.on_record, should_stop=None)
        self.assertEqual((status, note), ("NEEDS_HUMAN", generic._kept(generic.NO_CONTROL_NOTE)))
        self.assertEqual((self.page.clicks, self.page.submits), (["next-1", "next-2"], 0))

    def test_an_answer_the_page_cannot_confirm_is_never_submitted_but_is_fine_in_practice(self):
        for practice, want in ((False, "NEEDS_HUMAN"), (True, "FILLED")):
            self.fake("generic_one_page.html")
            form = self.page.by_id("application-form")
            box = Node("div", {"id": "relocate"}, form)
            for word in ("Yes", "No"):
                b = Node("button", {"type": "button"}, box)
                b.children = [word]
                box.children.append(b)
            form.children.insert(0, box)
            self.page.extra.append(rec("id:relocate", "Are you willing to relocate?", "radio", typ="buttons", required=True,
                                       options=["Yes", "No"], id_="relocate", hint="relocate"))
            status, note = generic.apply_page(self.page, JOB, self.answers(), auto_submit=True, practice=practice,
                                              on_event=self.on_event, on_record=self.on_record, should_stop=None)
            self.assertEqual(status, want, note)
            self.assertEqual(self.page.submits, 0)
            if not practice:
                self.assertIn("Are you willing to relocate? (could not confirm the value)", note)

    def test_a_page_without_a_form_presses_nothing(self):
        for auto in (True, False):
            status, note = self.run_page("generic_one_click.html", auto=auto)
            self.assertEqual((status, note), ("NEEDS_HUMAN", generic.NO_FORM_NOTE))
            self.assertEqual((self.page.clicks, self.page.submits), ([], 0))
            self.assertNotIn("submitting", self.kinds())

    def test_a_review_step_without_fields_takes_only_a_submit_button(self):
        self.fake("generic_wizard.html")
        step3 = self.page.by_id("step-3")
        step3.children = [c for c in step3.children if isinstance(c, str) or c.tag != "fieldset"]     # a review page
        status, _note = generic.apply_page(self.page, JOB, self.answers(), auto_submit=True, practice=False,
                                           on_event=self.on_event, on_record=self.on_record, should_stop=None)
        self.assertEqual((status, self.page.clicks, self.page.submits), ("SUBMITTED", ["next-1", "next-2", "submit-app"], 1))


@unittest.skipUnless(ENABLED, "set JOBWATCH_BROWSER=1 and install playwright to run real-browser tests")
class BrowserApply(Site):
    def run_on(self, name, *, auto=True, practice=False, answers=None, **kw):
        page = self.open(name)
        return generic.apply_page(page, dict(JOB, apply_url=self.url(name)), answers if answers is not None else self.answers(),
                                  auto_submit=auto, practice=practice, on_event=self.on_event, on_record=self.on_record,
                                  should_stop=None, **kw)

    def test_one_page_form_submits_once_with_a_native_post_and_is_confirmed(self):
        status, note = self.run_on("generic_one_page.html")
        self.assertEqual((status, note), ("SUBMITTED", generic.SENT_NOTE))
        body = self.posted("/__apply")
        self.assertEqual(len(body), 1)
        for part in (b"first_name=Test", b"last_name=User", b"contact_email=test%40example.com", b"auth=1", b"resume=resume.pdf"):
            self.assertIn(part, body[0])
        self.assertEqual(self.records[1], ("submitting", 0))       # the marker came before anything was sent
        self.assertEqual(self.kinds(), ["answers", "submitting", "confirmation"])
        self.assertEqual(self.settle_hits(), [])                     # no Save draft, no search box, no newsletter

    def test_practice_and_review_never_press_submit(self):
        for kw, note in (({"practice": True}, engine.PRACTICE_NOTE), ({"auto": False}, generic.FILLED_NOTE)):
            self.assertEqual(self.run_on("generic_one_page.html", **kw), ("FILLED", note))
            self.assertEqual(self.page.input_value("#first_name"), "Test")
            self.assertEqual(_Site.posts, [])
            self.assertNotIn("submitting", self.kinds())

    def test_missing_answers_press_nothing(self):
        status, note = self.run_on("generic_one_page.html", answers=self.answers(email=""))
        self.assertEqual(status, "NEEDS_HUMAN")
        self.assertIn("Email address", note)
        self.assertEqual((_Site.posts, self.page.input_value("#first_name")), ([], ""))

    def test_the_three_step_wizard(self):
        status, _note = self.run_on("generic_wizard.html")
        self.assertEqual(status, "SUBMITTED")
        hits = self.settle_hits()
        self.assertEqual(hits, ["/__pressed?b=next-1", "/__pressed?b=next-2"])
        self.assertEqual(len(self.posted("/__api/apply")), 1)
        self.assertIn(b"resume.pdf", self.posted("/__api/apply")[0])

    def test_the_wizard_in_practice(self):
        # practice presses no step: a step may send the form (2026-12-29, D1)
        status, note = self.run_on("generic_wizard.html", practice=True)
        self.assertEqual((status, note), ("FILLED", engine.PRACTICE_NOTE))
        self.assertEqual(self.settle_hits(), [])
        self.assertEqual(_Site.posts, [])
        self.assertEqual(self.page.input_value("#first_name"), "Test")
        self.assertTrue(self.page.is_visible("#next-1"))

    def test_a_post_and_a_success_panel_and_never_apply_to_similar(self):
        status, _note = self.run_on("generic_post_panel.html")
        self.assertEqual(status, "SUBMITTED")
        self.assertEqual(len(self.posted("/__api/apply")), 1)
        self.assertEqual(self.settle_hits(), [])

    def test_a_form_error_after_submit(self):
        status, note = self.run_on("generic_submit_error.html")
        self.assertEqual(status, "NEEDS_HUMAN")
        self.assertIn("There was a problem", note)
        self.assertEqual(len(self.posted("/__api/apply")), 1)

    def test_the_upload_behind_a_button(self):
        status, _note = self.run_on("generic_upload_button.html")
        self.assertEqual(status, "SUBMITTED")
        self.assertIn("/__file_chosen", self.settle_hits())
        self.assertNotIn("/__pressed?b=resume-button", _Site.hits)
        self.assertIn(b"resume.pdf", self.posted("/__apply")[0])

    def test_honeypots_are_never_typed_into(self):
        status, note = self.run_on("generic_honeypot.html")
        self.assertEqual(status, "SUBMITTED", note)
        body = self.posted("/__apply")[0]
        for part in (b"website=&", b"hp_comment=&", b"email_confirm=&", b"fax_only=&", b"token=t-1"):
            self.assertIn(part, body + b"&")
        self.assertFalse([h for h in self.settle_hits() if h.startswith("/__typed_honeypot")])

    def test_a_sign_in_page(self):
        status, note = self.run_on("generic_password.html")
        self.assertEqual((status, note), ("NEEDS_HUMAN", generic.SIGNED_OUT_NOTE.format(host="127.0.0.1")))
        self.assertEqual((self.settle_hits(), _Site.posts), ([], []))

    def test_a_redirect_to_another_host_mid_fill(self):
        status, note = self.run_on("generic_redirect.html")
        self.assertEqual((status, note), ("NEEDS_HUMAN", runner.MOVED_NOTE.format(host="localhost")))
        hits = self.settle_hits()
        self.assertIn("/__landed_localhost", hits)
        self.assertFalse([h for h in hits if h.startswith("/__typed_landed")])
        self.assertEqual(_Site.posts, [])

    def test_a_captcha_frame(self):
        status, note = self.run_on("generic_captcha.html")
        self.assertEqual((status, note), ("NEEDS_HUMAN", runner.CAPTCHA_PAGE_NOTE))
        self.assertEqual((self.settle_hits(), _Site.posts), ([], []))


if __name__ == "__main__":
    unittest.main()
