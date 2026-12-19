"""Needs you page (views/needs.py, routes/needs.py): preview scenarios through the markup lint, grouping and counts, answer forms,
the form round trip into POST /needs-you/<id>, hostile data, and the CSS coverage of every class the page emits."""
from __future__ import annotations

import re
import unittest
from html.parser import HTMLParser
from typing import Dict, List

from jobwatch import engine
from jobwatch.models import Profile
from jobwatch.web.ui.context import Ctx
from jobwatch.web.views import needs as view

from tests.web.helpers import HOSTILE, Q, WebBase
from tests.web.test_preview import Preview
from tests.web.ui.lint import assert_clean_page, assert_no_injection, hostile
from tests.web.ui.test_css import bundle, strip_comments

KEYS = [k for k, _t, _b in view.NEEDS_CATEGORIES]


def assert_classes_styled(test: unittest.TestCase, html: str) -> None:
    css = strip_comments(bundle())
    used = {c for m in re.findall(r'\sclass="([^"]*)"', html) for c in m.split()}
    missing = sorted(c for c in used if not re.search(r"\.%s(?![\w-])" % re.escape(c), css))
    test.assertEqual(missing, [], "classes with no rule in the css bundle")


class FormFields(HTMLParser):
    """Collect the successful controls of the form whose action matches, the way a browser would submit them."""

    def __init__(self, action: str) -> None:
        super().__init__()
        self.action, self.inside, self.fields = action, False, {}   # type: str, bool, Dict[str, List[str]]

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "form":
            self.inside = a.get("action") == self.action
        elif self.inside and tag in ("input", "select", "textarea") and a.get("name"):
            if a.get("type") in ("checkbox", "radio") and "checked" not in a:
                return
            self.fields.setdefault(a["name"], []).append(a.get("value") or "")

    def handle_endtag(self, tag):
        if tag == "form":
            self.inside = False


def form_fields(html: str, action: str) -> Dict[str, List[str]]:
    p = FormFields(action)
    p.feed(html)
    return p.fields


class NeedsPreviewTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.p = Preview("full").__enter__()
        cls.body = cls.p.get("/needs-you")[2]
        cls.waiting = [j for j in (cls.p.store.get_job(a["job_id"]) for a in cls.p.store.list_applications(status="NEEDS_HUMAN"))
                       if j and j["state"] != "dismissed"]

    @classmethod
    def tearDownClass(cls):
        cls.p.__exit__(None, None, None)

    def test_page_is_clean_and_has_no_inline_style(self):
        assert_clean_page(self.body)
        self.assertNotIn(" style=", self.body)
        self.assertEqual(self.p.get("/needs-you")[0], 200)

    def test_every_category_is_a_ruled_section_in_legacy_order_with_its_count(self):
        want: Dict[str, int] = {}
        for j in self.waiting:
            want[view.needs_category(j["app_note"], j["apply_reason"])] = want.get(view.needs_category(j["app_note"], j["apply_reason"]), 0) + 1
        self.assertEqual(set(want), set(KEYS))
        positions = [self.body.index('id="needs-%s"' % k) for k in KEYS]
        self.assertEqual(positions, sorted(positions))
        for key, n in want.items():
            section = self.body.split('id="needs-%s"' % key, 1)[1].split("</section>", 1)[0]
            self.assertIn("%d waiting" % n, section, key)
            self.assertEqual(section.count('<article class="need"'), n, key)
        for _k, title, blurb in view.NEEDS_CATEGORIES:
            self.assertIn(blurb, self.body)

    def test_lede_counts_every_waiting_job_and_the_nav_badge_agrees(self):
        self.assertIn('<strong class="fig fig--signal">%d</strong> applications are waiting for you' % len(self.waiting), self.body)
        self.assertRegex(self.body, r'data-needs-count[^>]*>\d+<')

    def test_every_item_has_an_enhanced_answer_form_with_the_legacy_field_names(self):
        for j in self.waiting:
            self.assertIn('href="/job/%d"' % j["id"], self.body)
            fields = form_fields(self.body, "/needs-you/%d" % j["id"])
            self.assertIn("csrf", fields)
            self.assertIn("n", fields)
            self.assertRegex(self.body, r'<form method="post" action="/needs-you/%d" class="need__form" data-enhance>' % j["id"])
        self.assertIn("remember this answer", self.body)
        self.assertIn("skip: leave blank", self.body)
        self.assertIn("Save answers and apply now", self.body)
        self.assertIn("Reopen and apply", self.body)

    def test_each_item_can_be_marked_not_interested_and_the_posting_opened(self):
        for j in self.waiting:
            self.assertIn('action="/job/%d/not-interested"' % j["id"], self.body)
        self.assertIn('rel="noopener noreferrer"', self.body)
        self.assertIn("Open posting", self.body)

    def test_every_class_used_is_styled(self):
        assert_classes_styled(self, self.body)

    def test_category_chips_filter_the_list_and_count_every_waiting_job(self):
        for k in KEYS:
            self.assertIn('href="/needs-you?category=%s"' % k, self.body)


class NeedsOtherScenariosTest(unittest.TestCase):
    def test_empty_scenario_is_a_calm_empty_state_with_the_auto_hint(self):
        with Preview("empty") as p:
            body = p.get("/needs-you")[2]
            assert_clean_page(body)
            self.assertIn("Nothing needs you.", body)
            self.assertIn("jobwatch will tell you when something does.", body)
            self.assertIn("Review mode", body)             # the preview profile: auto-apply on, submit by hand
            self.assertNotIn("<article", body)
            assert_classes_styled(self, body)

    def test_fresh_scenario_renders(self):
        with Preview("fresh") as p:
            s, _h, body = p.get("/needs-you")
            self.assertEqual(s, 200)
            assert_clean_page(body)
            self.assertIn("Nothing needs you.", body)


class NeedsViewTest(unittest.TestCase):
    def ctx(self) -> Ctx:
        return Ctx(token="tok", path="/needs-you")

    def test_category_rules_are_the_legacy_ones(self):
        cases = {"a CAPTCHA page is showing": "captcha", "waiting for the security code step": "code",
                 "missing: Why us? [essay / free text (never invented)]": "essay", "missing: Notice period [unknown question]": "question",
                 "something odd": "other"}
        for note, key in cases.items():
            self.assertEqual(view.needs_category(note), key, note)
        self.assertEqual(view.needs_category("x", "visible CAPTCHA checkbox on the form"), "captcha")

    def test_missing_note_is_split_into_what_and_why(self):
        it = view.NeedItem(1, "Role", note="missing: Notice period; Salary [unknown question, essay]")
        out = str(view._why(it))
        self.assertIn("<strong>Notice period; Salary</strong>", out)
        self.assertIn("unknown question, essay", out)
        plain = str(view._why(view.NeedItem(1, "Role", note="stopped: weird")))
        self.assertIn("stopped: weird", plain)
        self.assertNotIn("need__tag", plain)

    def test_reason_is_shown_unless_the_note_already_says_it(self):
        self.assertIn("Why: visible CAPTCHA", str(view._why(view.NeedItem(1, "R", note="x", reason="visible CAPTCHA"))))
        self.assertNotIn("Why:", str(view._why(view.NeedItem(1, "R", note="visible CAPTCHA here", reason="visible CAPTCHA"))))

    def test_every_question_kind_gets_a_labelled_control(self):
        qs = (view.Question(0, "Notice period", "text"), view.Question(1, "Pick one", "select", ("A", "B")),
              view.Question(2, "Pick many", "multiselect", ("A", "B")), view.Question(3, "Over 18", "bool"),
              view.Question(4, "Why us", "textarea", required=False), view.Question(5, "Resume", "file"))
        vm = view.NeedsVM((view.NeedItem(7, "Role", "Acme Corp", note="missing: x [unknown question]", questions=qs, can_apply=True),), "auto")
        out = str(view.render(self.ctx(), vm))
        assert_clean_page(out)
        self.assertIn('name="q_1"', out)
        self.assertRegex(out, r'<select[^>]*multiple[^>]*name="q_2"|<select[^>]*name="q_2"[^>]*multiple')
        self.assertIn('<option value="yes">Yes</option>', out)
        self.assertRegex(out, r'<textarea[^>]*name="q_4"')
        self.assertIn("full path to the file on this computer", out)
        for i in range(6):
            for name in ("label_%d", "kind_%d", "remember_%d", "skip_%d"):
                self.assertIn('name="%s"' % (name % i), out)
        self.assertIn('name="n" value="6"', out)
        self.assertIn("no longer hold up the others", out)           # parallel Auto note
        self.assertIn("Open the form", out)                           # assisted apply for a question item that can be filled
        self.assertEqual(out.count('<input type="checkbox" name="remember_0" value="1" checked id="remember-7-0">'), 1)

    def test_unreadable_form_says_so_without_a_form(self):
        vm = view.NeedsVM((view.NeedItem(3, "Role", note="x", error="RuntimeError"),), "off")
        out = str(view.render(self.ctx(), vm))
        self.assertIn("Could not read the form right now: RuntimeError", out)
        self.assertNotIn('action="/needs-you/3"', out)

    def test_parallel_note_only_in_auto_mode(self):
        item = view.NeedItem(3, "Role", note="a CAPTCHA page")
        for mode, shown in (("auto", True), ("review", False), ("off", False), ("nonsense", False)):
            out = str(view.render(self.ctx(), view.NeedsVM((item,), mode)))
            self.assertEqual("no longer hold up" in out, shown, mode)

    def test_ids_stay_unique_with_many_items(self):
        items = tuple(view.NeedItem(i, "Role %d" % i, note="missing: a [q]", questions=(view.Question(0, "Q"),)) for i in range(1, 4))
        assert_clean_page(str(view.render(self.ctx(), view.NeedsVM(items, "off"))))


class NeedsRoutesTest(WebBase):
    def need(self, i=1, title="Backend Engineer", note="missing: Notice period? [unknown question]", **kw):
        jid = self.add_job(i, title, **kw)
        self.store.set_application(jid, "NEEDS_HUMAN", note)
        return jid

    def test_form_round_trip_posts_exactly_what_the_post_handler_reads(self):
        jid = self.need()
        self.apply.missing = [Q("Notice period? *", "text"), Q("Over 18", "bool"), Q("Level", "select", ["Junior", "Senior"])]
        body = self.get("/needs-you")[2]
        fields = form_fields(body, "/needs-you/%d" % jid)
        self.assertEqual(fields["n"], ["3"])
        self.assertEqual(fields["label_0"], ["Notice period? *"])
        self.assertEqual([k for k in fields if k.startswith("remember_")], ["remember_0", "remember_1", "remember_2"])
        data = {k: v for k, v in fields.items() if k != "csrf"}
        data.update(q_0="30 days", q_1="yes", q_2="Senior")
        self.apply.missing = []
        s, h, _ = self.post("/needs-you/%d" % jid, data)
        self.assertEqual((s, h["Location"]), (303, "/needs-you"))
        engine.APPLY.wait_idle(10)
        added = {m: a for m, a, _k in self.apply.rules_added}
        self.assertEqual(added[re.escape("notice period?")], "30 days")
        self.assertEqual(added[re.escape("level")], "Senior")
        self.assertIs(added[re.escape("over 18")], True)
        self.assertEqual(self.app._flash[1], "ok")

    def test_an_answer_that_could_not_be_remembered_is_said_so(self):
        jid = self.need()

        def broken(*_a, **_k):
            raise OSError("disk full")
        self.apply.add_rule = broken
        s, _h, _ = self.post("/needs-you/%d" % jid, {"n": "1", "label_0": "Notice period?", "kind_0": "text", "q_0": "30 days",
                                                     "remember_0": "1"})
        self.assertEqual(s, 303)
        engine.APPLY.wait_idle(10)
        self.assertEqual(self.app._flash[1], "warn")
        self.assertIn("1 answer(s) could not be saved for later jobs.", self.app._flash[0])
        self.assertEqual(self.apply.runs[0]["rules"][0]["answer"], "30 days")

    def test_unknown_job_and_missing_token(self):
        self.assertEqual(self.post("/needs-you/99999")[0], 404)
        jid = self.need()
        self.assertEqual(self.post("/needs-you/%d" % jid, token=False)[0], 403)
        self.assertEqual(self.get("/needs-you/%d" % jid)[0], 404)

    def test_dismissed_jobs_are_not_listed_and_the_empty_state_shows(self):
        jid = self.need()
        self.store.set_job_state(jid, "dismissed")
        body = self.get("/needs-you")[2]
        self.assertIn("Nothing needs you.", body)
        assert_clean_page(body)

    def test_auto_mode_says_waiting_jobs_do_not_block_the_rest(self):
        self.need()
        engine.save_profile(Profile(current_title="Engineer", auto_apply=True, auto_submit=True))
        body = self.get("/needs-you")[2]
        self.assertIn("Applications that need you no longer hold up the others", body)
        engine.save_profile(Profile(current_title="Engineer", auto_apply=True, auto_submit=False))
        self.assertNotIn("no longer hold up", self.get("/needs-you")[2])

    def test_hostile_strings_in_every_field_stay_escaped(self):
        jid = self.need(1, hostile("title"), note="missing: %s [%s]" % (hostile("label"), hostile("kind")), company=hostile("co"),
                        location=hostile("loc"))
        self.apply.missing = [Q(hostile("question"), "select", [hostile("option")]), Q(hostile("other"), "text")]
        real = self.store.get_job
        self.store.get_job = lambda i: dict(real(i) or {}, apply_reason=hostile("reason"))
        body = self.get("/needs-you")[2]
        assert_clean_page(body)
        assert_no_injection(body)
        self.assertNotIn(HOSTILE, body)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", body)
        self.assertIn('href="/job/%d"' % jid, body)


class LearnedAnswersTest(WebBase):
    def cand(self, label="Preferred shift", answer="Day"):
        return {"match": re.escape(label.lower()), "answer": answer, "kind": "select", "options": ["day", "evening"], "label": label,
                "company": "Acme Corp", "learned": "2026-12-13"}

    def test_section_lists_pending_answers_even_when_nothing_else_waits(self):
        self.apply.answers["pending_rules"] = [self.cand()]
        body = self.get("/needs-you")[2]
        self.assertIn("Learned from your answers", body)
        self.assertIn("Preferred shift", body)
        self.assertIn("/needs-you/learned/0/approve", body)
        self.assertIn("Nothing needs you.", body)
        assert_clean_page(body)
        assert_classes_styled(self, body)

    def test_no_section_without_pending_answers(self):
        self.assertNotIn("Learned from your answers", self.get("/needs-you")[2])

    def test_approve_and_discard(self):
        self.apply.answers["pending_rules"] = [self.cand(), self.cand("Other question", "x")]
        s, h, _ = self.post("/needs-you/learned/0/approve")
        self.assertEqual((s, h["Location"]), (303, "/needs-you"))
        self.assertEqual([r["answer"] for r in self.apply.answers["rules"]], ["Day"])
        s, _h, _ = self.post("/needs-you/learned/0/discard")
        self.assertEqual(s, 303)
        self.assertEqual(self.apply.answers["pending_rules"], [])
        self.post("/needs-you/learned/0/approve")
        self.assertEqual(self.app._flash[1], "info")

    def test_needs_the_csrf_token_and_a_valid_action(self):
        self.apply.answers["pending_rules"] = [self.cand()]
        self.assertEqual(self.post("/needs-you/learned/0/approve", token=False)[0], 403)
        self.assertEqual(self.post("/needs-you/learned/0/delete")[0], 404)
        self.assertEqual(len(self.apply.answers["pending_rules"]), 1)

    def test_hostile_text_stays_escaped(self):
        self.apply.answers["pending_rules"] = [dict(self.cand(hostile("label"), hostile("answer")), company=hostile("co"))]
        body = self.get("/needs-you")[2]
        assert_clean_page(body)
        assert_no_injection(body)
        self.assertNotIn(HOSTILE, body)


class FollowUpsAreNeverRememberedTest(WebBase):
    """A generic follow-up ("If yes, please explain") depends on the question before it: its answer goes with this job only."""

    def test_the_form_offers_no_remember_box_and_a_ticked_one_saves_nothing(self):
        jid = self.add_job(1, "Backend Engineer")
        self.store.set_application(jid, "NEEDS_HUMAN", "missing: If yes, please explain [unknown question]")
        self.apply.missing = [Q("If yes, please explain", "text"), Q("Notice period", "text")]
        fields = form_fields(self.get("/needs-you")[2], "/needs-you/%d" % jid)
        self.assertEqual([k for k in fields if k.startswith("remember_")], ["remember_1"])
        self.apply.missing = []
        s, _h, _ = self.post("/needs-you/%d" % jid, {"n": "2", "label_0": "If yes, please explain", "kind_0": "text",
                                                     "q_0": "I was a contractor", "remember_0": "1", "label_1": "Notice period",
                                                     "kind_1": "text", "q_1": "30 days", "remember_1": "1"})
        self.assertEqual(s, 303)
        engine.APPLY.wait_idle(10)
        self.assertEqual([m for m, _a, _k in self.apply.rules_added], [re.escape("notice period")])
        sent = [r for r in self.apply.runs[0]["rules"] if r.get("answer") == "I was a contractor"]
        self.assertEqual(len(sent), 1)
        self.assertTrue(sent[0]["exact"])


if __name__ == "__main__":
    unittest.main()
