"""Resume suggestions across pages: the Settings section (no resume, nothing to confirm, a list with every box unticked,
High/Medium/Low plus the number, only the engine's preview and an 80-character evidence snippet), POST /settings/resume/accept
(CSRF, only offered keys reach the engine, flash and redirect), the Review suggestions link on Needs you, the description
check tally on the dashboard, the per-application time limit in Pacing and the preview states."""
from __future__ import annotations

import re
import tempfile
import unittest
from unittest import mock

from jobwatch import engine
from jobwatch.db import Store
from jobwatch.web.ui.context import Ctx
from jobwatch.web.views import _resume
from jobwatch.web.views import dashboard as dash_view
from jobwatch.web.views import needs as needs_view

from tests.web.helpers import HOSTILE, WebBase
from tests.web.pages.test_search import assert_post_forms_carry_csrf
from tests.web.pages.test_settings import control
from tests.web.pages.test_welcome import assert_ledger_page, scenario_pages
from tests.web.ui.lint import assert_clean_fragment, assert_clean_page, assert_no_injection, hostile

FULL_VALUE = "FULL-VALUE-never-shown-7c1d"
RESUME_TEXT = "Line 1 of the resume. " * 40


def item(key, label="Years of experience with Kafka", preview="3 years", confidence=0.72, evidence="Kafka for 3 years",
         needs=True, **extra):
    return dict({"key": key, "label": label, "value_preview": preview, "confidence": confidence, "evidence": evidence,
                 "needs_confirmation": needs}, **extra)


OFFERED = {"has_resume": True, "items": [item("rule:kafka", value=FULL_VALUE),
                                         item("degree", "Highest degree", "B.Tech in Computer Science", 0.6, "B.Tech, 2019"),
                                         item("city", "Current city", "Bengaluru", 0.93, "Test User, Bengaluru", needs=False)]}


def section_of(body: str) -> str:
    return body.split('id="%s"' % _resume.ANCHOR, 1)[1].split("</section>", 1)[0]


def boxes(html: str):
    return re.findall(r'<input type="checkbox" name="keys"[^>]*>', html)


class ResumeView(unittest.TestCase):
    def render(self, vm):
        return _resume.settings_section(Ctx(token="t"), vm)

    def test_states(self):
        self.assertIn("not available in this install", self.render(_resume.ResumeVM()))
        none = self.render(_resume.ResumeVM(available=True))
        self.assertIn('href="/profile#resume_path"', none)
        self.assertNotIn("<form", none)
        empty = self.render(_resume.ResumeVM(available=True, has_resume=True))
        self.assertIn("Nothing to confirm.", empty)
        self.assertIn("need your OK first", empty)
        self.assertNotIn('action="/settings/resume/accept"', empty)
        self.assertIn('action="/settings/resume/auto"', empty)
        for html in (none, empty):
            assert_clean_fragment(html)

    def test_list_is_unticked_with_word_and_number(self):
        items = (_resume.Suggestion("a", "Years with Go", "2 years", 0.72, "Go for 2 years"),
                 _resume.Suggestion("b", "Current city", "Bengaluru", 0.93, "Bengaluru", needs_confirmation=False))
        html = self.render(_resume.ResumeVM(True, True, items))
        assert_clean_fragment(html)
        found = boxes(html)
        self.assertEqual(len(found), 2)
        self.assertFalse([b for b in found if "checked" in b])
        self.assertRegex(html, r'stamp--stretch">Medium</span> <span class="sugg__num">0\.72</span>')
        self.assertRegex(html, r'stamp--ok">High</span> <span class="sugg__num">0\.93</span>')
        self.assertIn('action="/settings/resume/accept"', html)
        self.assertIn('name="csrf" value="t"', html)
        self.assertIn("Accept selected", html)
        self.assertIn("need your OK", _resume.AUTO_NOTE)
        self.assertEqual((_resume.confidence_word(0.85), _resume.confidence_word(0.849)), ("High", "Medium"))

    def test_low_confidence_is_marked(self):
        items = (_resume.Suggestion("city", "City", "Austin", 0.4, "Software Engineer, Acme Corp, Austin, TX"),)
        html = self.render(_resume.ResumeVM(True, True, items))
        assert_clean_fragment(html)
        self.assertRegex(html, r'stamp--signal">Low</span> <span class="sugg__num">0\.40</span>')
        self.assertEqual((_resume.confidence_word(0.5), _resume.confidence_word(0.49)), ("Medium", "Low"))

    def test_hostile_strings_are_escaped(self):
        bad = hostile("r")
        html = self.render(_resume.ResumeVM(True, True, (_resume.Suggestion(bad, bad, bad, 0.5, bad),)))
        assert_clean_fragment(html)
        assert_no_injection(html)
        self.assertNotIn(HOSTILE, html)


class ResumeSettings(WebBase):
    def test_section_renders_only_previews_and_snippets(self):
        long = dict(OFFERED, items=OFFERED["items"] + [item("rule:x", preview="p" * 300, evidence=RESUME_TEXT)])
        with mock.patch.object(engine, "resume_suggestions", return_value=long, create=True):
            body = self.get("/settings")[2]
        assert_ledger_page(self, body)
        assert_post_forms_carry_csrf(self, body)
        self.assertIn('href="#%s"' % _resume.ANCHOR, body)
        sec = section_of(body)
        self.assertEqual(len(boxes(sec)), 4)
        self.assertNotIn("checked", "".join(boxes(sec)))
        self.assertNotIn(FULL_VALUE, body)
        self.assertNotIn(RESUME_TEXT[:81], body)
        self.assertIn(RESUME_TEXT[:80].rstrip(), body)
        self.assertNotIn("p" * 121, body)
        self.assertIn("B.Tech in Computer Science", sec)

    def test_missing_or_broken_engine_and_no_resume(self):
        with mock.patch.object(engine, "resume_suggestions", None, create=True):
            self.assertIn("Resume suggestions are not available", section_of(self.get("/settings")[2]))
        with mock.patch.object(engine, "resume_suggestions", side_effect=RuntimeError("x"), create=True):
            s, _h, body = self.get("/settings")
        self.assertEqual(s, 200)
        self.assertIn("not available", section_of(body))
        with mock.patch.object(engine, "resume_suggestions", return_value={"has_resume": False, "items": []}, create=True):
            self.assertIn('href="/profile#resume_path"', section_of(self.get("/settings")[2]))
        with mock.patch.object(engine, "resume_suggestions", return_value={"has_resume": True, "items": []}, create=True):
            self.assertIn("Nothing to confirm.", section_of(self.get("/settings")[2]))

    def test_accept_passes_only_offered_keys_then_flashes_and_redirects(self):
        with mock.patch.object(engine, "resume_suggestions", return_value=OFFERED, create=True), \
                mock.patch.object(engine, "accept_resume_suggestions", return_value="Saved 2 answers.", create=True) as fn:
            self.assertEqual(self.post("/settings/resume/accept", {"keys": ["degree"]}, token=False)[0], 403)
            fn.assert_not_called()
            s, h, _ = self.post("/settings/resume/accept",
                                {"keys": ["degree", "rule:forged", "degree", "city", "visa_sponsorship"]})
        self.assertEqual((s, h["Location"]), (303, "/settings#" + _resume.ANCHOR))
        fn.assert_called_once()
        self.assertIs(fn.call_args.args[0], self.app.store)
        self.assertEqual(fn.call_args.args[1], ["degree", "city"])
        self.assertEqual(self.app._flash, ("Saved 2 answers.", "ok"))

    def test_accept_with_nothing_offered_ticked_or_a_failing_engine(self):
        with mock.patch.object(engine, "resume_suggestions", return_value=OFFERED, create=True), \
                mock.patch.object(engine, "accept_resume_suggestions", create=True) as fn:
            self.post("/settings/resume/accept", {"keys": ["rule:forged"]})
            self.post("/settings/resume/accept")
            fn.assert_not_called()
            self.assertEqual(self.app._flash[1], "info")
            fn.side_effect = ValueError(FULL_VALUE)
            self.post("/settings/resume/accept", {"keys": ["degree"]})
        self.assertEqual(self.app._flash, ("Could not save those answers (ValueError).", "warn"))
        with mock.patch.object(engine, "accept_resume_suggestions", None, create=True):
            s, h, _ = self.post("/settings/resume/accept", {"keys": ["degree"]})
        self.assertEqual((s, h["Location"]), (303, "/settings#" + _resume.ANCHOR))
        self.assertIn("not available", self.app._flash[0])

    def test_flash_is_escaped_on_the_next_page(self):
        with mock.patch.object(engine, "resume_suggestions", return_value=OFFERED, create=True), \
                mock.patch.object(engine, "accept_resume_suggestions", return_value=hostile("flash"), create=True):
            self.post("/settings/resume/accept", {"keys": ["city"]})
            body = self.get("/settings")[2]
        assert_no_injection(body)


class ResumeElsewhere(WebBase):
    def need(self, i, note):
        jid = self.add_job(i, "Backend Engineer %d" % i)
        self.store.set_application(jid, "NEEDS_HUMAN", note)
        return jid

    def test_needs_you_links_resume_waits_to_the_settings_section(self):
        waits = self.need(1, "missing: Years of experience with Kafka [confirm resume suggestion: rule:kafka]")
        other = self.need(2, "missing: Expected salary [unknown question]")
        body = self.get("/needs-you")[2]
        assert_ledger_page(self, body)
        def card(jid):
            return body.split('id="need-%d"' % jid, 1)[1].split("</article>", 1)[0]
        self.assertIn('href="/settings#%s"' % _resume.ANCHOR, card(waits))
        self.assertIn("Review suggestions", card(waits))
        self.assertNotIn("Review suggestions", card(other))
        self.assertIn("confirm resume suggestion", card(waits))
        self.assertNotIn("rule:kafka", card(waits))

    def test_reason_detection(self):
        ok = needs_view.asks_resume_ok
        self.assertTrue(ok("missing: A; B [essay / free text (never invented), confirm resume suggestion: degree]"))
        self.assertTrue(ok("", "Confirm resume suggestion: yoe"))
        self.assertTrue(ok("confirm resume suggestion: city"))
        self.assertFalse(ok("missing: Kafka years [unknown question]", "please confirm resume suggestion later"))
        self.assertFalse(ok(None, None))

    def test_dashboard_shows_description_checks_only_when_pending(self):
        with mock.patch.object(engine, "unusual_status", return_value={"pending": 3, "fetched_last_sweep": 1}, create=True):
            body = self.get("/")[2]
        line = body.split('id="dash-queues"', 1)[1].split("</dl>", 1)[0]
        self.assertIn('Description checks</dt><dd class="tally__value"><strong class="fig">3</strong> jobs waiting for a '
                      'description check, <strong class="fig">1</strong> checked in the last sweep', line)
        self.assertNotIn("tally__item--signal\"><dt class=\"tally__label\">Description", line)
        assert_clean_page(body)
        for st in ({"pending": 0, "fetched_last_sweep": 9}, RuntimeError("x"), None):
            kw = {"side_effect": st} if isinstance(st, Exception) else {"return_value": st}
            with mock.patch.object(engine, "unusual_status", create=True, **kw):
                s, _h, body = self.get("/")
            self.assertEqual(s, 200)
            self.assertNotIn("Description checks", body)
        one = dash_view.desc_line(dash_view.QueueLine(desc_pending=1))
        self.assertEqual(one, '<strong class="fig">1</strong> job waiting for a description check')


class PacingTimeout(WebBase):
    def test_timeout_field_has_its_help_and_round_trips_through_the_engine(self):
        body = self.get("/settings")[2]
        ctl = control(body, "apply_job_timeout_s")
        self.assertIn('min="30" max="3600"', ctl)
        sec = body.split('id="pacing"', 1)[1].split("</section>", 1)[0]
        self.assertIn("A single application that does not finish in this time is stopped and marked as an error", sec)
        self.assertLess(sec.index('name="apply_gap_max"'), sec.index('name="apply_job_timeout_s"'))
        s, h, _ = self.post("/settings/pacing", {"apply_job_timeout_s": "900"})
        self.assertEqual((s, h["Location"]), (303, "/settings#pacing"))
        self.assertEqual(self.app._flash, ("Pacing saved. It applies to the next applications.", "ok"))
        self.assertEqual(engine.get_pacing(self.store)["apply_job_timeout_s"], 900)
        self.assertIn('value="900"', control(self.get("/settings")[2], "apply_job_timeout_s"))
        self.post("/settings/pacing", {"apply_job_timeout_s": "5"})                # the engine clamps this one
        self.assertEqual(engine.get_pacing(self.store)["apply_job_timeout_s"], 30)
        self.post("/settings/pacing", {"apply_job_timeout_s": "ten"})
        self.assertEqual(self.app._flash, ("Pacing values must be whole numbers.", "warn"))
        self.assertEqual(engine.get_pacing(self.store)["apply_job_timeout_s"], 30)


class ResumePreview(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pages = scenario_pages(["/settings", "/needs-you", "/"])

    def test_full_has_four_suggestions_escaped_and_the_links(self):
        settings = self.pages[("full", "/settings")][2]
        assert_ledger_page(self, settings)
        sec = section_of(settings)
        self.assertEqual(len(boxes(sec)), 4)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt; years with Go", sec)
        assert_no_injection(settings, expect_amp=False)
        self.assertIn("Review suggestions", self.pages[("full", "/needs-you")][2])
        self.assertIn("12</strong> jobs waiting for a description check", self.pages[("full", "/")][2])

    def test_empty_and_fresh_have_no_resume(self):
        for sc in ("empty", "fresh"):
            sec = section_of(self.pages[(sc, "/settings")][2])
            self.assertIn('href="/profile#resume_path"', sec, sc)
            self.assertEqual(boxes(sec), [], sc)
        self.assertNotIn("Description checks", self.pages[("empty", "/")][2])

    def test_preview_accept_removes_the_accepted_ones(self):
        from tests.web.test_preview import _mock      # test_preview puts scripts/ on sys.path
        with tempfile.TemporaryDirectory() as home, mock.patch.dict("os.environ", {"JOBWATCH_HOME": home}):
            store = Store()
            try:
                store.set_setting(_mock.PREVIEW_RESUME_KEY, _mock.PREVIEW_RESUME)
                msg = _mock.preview_accept_resume_suggestions(store, ["degree", "rule:kafka"])
                self.assertEqual(msg, "Saved 2 answers from your resume. jobwatch uses them from the next application.")
                left = _mock.preview_resume_suggestions(store)
                self.assertEqual([i["key"] for i in left["items"]], ["current_company", "rule:go"])
                self.assertTrue(left["has_resume"])
            finally:
                store.close()


if __name__ == "__main__":
    unittest.main()
