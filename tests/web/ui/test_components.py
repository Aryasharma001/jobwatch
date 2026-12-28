"""Component behaviour, markup lint and hostile-data escaping for every component in the kit."""
from __future__ import annotations

import re
import unittest

from jobwatch.web.ui import components as c
from jobwatch.web.ui.context import Ctx
from jobwatch.web.ui.html import Markup, el

from .lint import HOSTILE_SCRIPT, assert_clean_fragment, assert_no_injection, hostile

H = hostile


def ctx() -> Ctx:
    return Ctx(token=H("token"), path="/jobs")


def hostile_job(i: int = 1, **over) -> c.WireJob:
    base = dict(id=i, title=H("title"), company=H("company"), location=H("loc"), source=H("src"), score=87, tier="strong",
                age=H("age"), age_title=H("agetitle"), is_new=True, state="new", verdict="alert", verdict_reason=H("reason"),
                app_status="UNCONFIRMED", url="https://example.com/jobs/1?a=1&b=" + H("u"), chips=(c.chip(H("chip")),))
    base.update(over)
    return c.WireJob(**base)


def all_hostile_renders():
    """(name, markup) for every component fed hostile strings in every text field."""
    x = ctx()
    yield "icon", c.icon("bell", label=H("icon"))
    yield "button", c.button(H("btn"), "primary", icon_name="plus", confirm=H("confirm"), palette=H("pal"), name="n", value=H("v"))
    yield "icon_button", c.button(H("btn"), "ghost", icon_name="search", icon_only=True)
    yield "link_button", c.link_button("/jobs?q=" + H("q"), H("link"), palette=H("pal"))
    yield "external", c.external_link("https://example.com/" + H("p"), H("open"), seen_url="/job/1/seen")
    yield "post_form", c.post_form(x, "/job/1/saved", H("save"), "/jobs?q=" + H("next"), fields={"k": H("hidden")},
                                   confirm=H("sure"), key_action="save")
    yield "stamp", c.stamp(H("stamp"), "signal", title=H("title"))
    yield "tier", c.tier_stamp(H("tier"), 50)
    yield "verdict", c.verdict_stamp("assist", H("reason"))
    yield "verdict_note", c.verdict_note("alert", H("reason"))
    yield "status", c.status_stamp(H("status"))
    yield "fit", c.fit_meter(42, H("tier"))
    yield "chip", c.chip(H("chip"), H("title"), True)
    yield "chip_bar", c.chip_bar([c.ChipLink("/a?x=" + H("h"), H("label"), True, 3)], H("bar"))
    yield "domains", c.domain_chips(x, [H("key")], {H("key"): H("label")}, "/profile?" + H("next"))
    yield "stat", c.stat(H("label"), H("value"), H("hint"), "/jobs?" + H("href"), c.sparkline([1, 2], H("spark")), count_key="total")
    yield "spark", c.sparkline([1, 5, 3], H("spark"))
    yield "funnel", c.funnel([c.FunnelStep(H("found"), 9, "/jobs?" + H("h")), c.FunnelStep(H("sub"), 2)], H("funnel"))
    yield "briefing", c.briefing(c.fig(H("fig")), [c.link_button("/", H("act"))], note=H("note"))
    yield "empty", c.empty(H("what"), H("todo"), c.button(H("go")))
    yield "flash", c.flash(H("flash"), H("kind"))
    yield "notice", c.notice(H("notice"), "warn")
    yield "alerts", c.alert_feed([c.AlertItem(3, H("when"), H("title"), H("msg"), "/job/3?" + H("l"), True),
                                  c.AlertItem(4, "1", H("t"), H("m"), "javascript:alert(1)")], label=H("feed"))
    yield "field", c.field("n" + H("name"), H("label"), H("value"), hint=H("hint"), error=H("err"), placeholder=H("ph"),
                           required=True)
    yield "textarea", c.field("t", H("label"), H("value"), kind="textarea")
    yield "select", c.field("s", H("label"), H("v"), kind="select", choices=[(H("v"), H("opt"))])
    yield "search", c.search_field("q", H("q"), H("label"))
    yield "check", c.check("c", H("label"), True, value=H("v"), hint=H("hint"))
    yield "choices", c.choices(H("legend"), "r", [c.Choice(H("v"), H("label"), H("desc"))], H("v"), hint=H("hint"))
    yield "fieldset", c.fieldset(H("legend"), c.field("a", "A"), lede=H("lede"))
    yield "path_check", c.path_check("missing", H("note"), id="p1")
    yield "progress", c.progress_bar(H("label"), 3, 10)
    yield "meter", c.meter(H("label"), 3, 10)
    yield "ledger", c.ledger([c.Column(H("col")), c.Column("N", numeric=True)], [[H("cell"), 3],
                             c.Row([H("cell2"), 4], attention=True)], H("caption"))
    yield "page_head", c.page_head(H("title"), H("eyebrow"), H("lede"), [c.button(H("a"))])
    yield "section", c.section(H("title"), H("body"), lede=H("lede"), eyebrow=H("eb"), actions=[c.button(H("b"))])
    yield "page_index", c.page_index([("a", H("label"))], H("index"))
    yield "prose", c.prose(H("p1"), H("p2"))
    yield "meta_list", c.meta_list([(H("k"), H("v"))])
    yield "sweep", c.sweep({"scheduler": {"state": "checking", "what": H("what"), "progress": [1, 2],
                                          "last_watch": {"summary": H("sum")}}, "applying": {}}, "panel")
    yield "sweep_apply", c.sweep({"applying": {"current": {"label": H("label")}, "detail": H("detail"), "queued": 2}})
    yield "wire", c.wire(x, [hostile_job(1), hostile_job(2, state="saved", is_new=False)], "/jobs?" + H("next"),
                         label=H("label"), selected_id=2, preview=True)
    yield "reject_menu", c.reject_menu(x, 4, H("title"), H("company"), "/jobs?" + H("next"))
    yield "restore_button", c.restore_button(x, 4, H("title"), H("company"), "/jobs?" + H("next"))


class HostileDataTest(unittest.TestCase):
    def test_every_component_escapes_hostile_strings(self):
        for name, out in all_hostile_renders():
            with self.subTest(component=name):
                self.assertIsInstance(out, Markup)
                assert_no_injection(out, expect_amp=name not in ("fit", "progress", "meter", "spark"))
                assert_clean_fragment(out)

    def test_hostile_script_never_appears_raw(self):
        blob = "".join(out for _n, out in all_hostile_renders())
        self.assertNotIn(HOSTILE_SCRIPT, blob)
        self.assertNotIn("<img", blob)


class FitTest(unittest.TestCase):
    def ticks(self, out):
        return len(re.findall(r'<span class="on">', out))

    def test_half_up_rounding_and_clamp(self):
        for score, on in ((0, 0), (4, 0), (5, 1), (49, 5), (50, 5), (85, 9), (87, 9), (94, 9), (95, 10), (100, 10), (140, 10), (-3, 0)):
            self.assertEqual(self.ticks(c.fit_meter(score, "strong")), on, score)

    def test_label_and_tier(self):
        out = c.fit_meter(87, "strong")
        self.assertIn('role="img"', out)
        self.assertIn('aria-label="Fit 87 of 100, strong fit"', out)
        self.assertIn("fit--strong", out)
        self.assertEqual(out.count("<span"), 13)
        self.assertIn("fit--other", c.fit_meter(10, "excluded"))
        self.assertIn('aria-label="Fit not scored"', c.fit_meter(None))
        self.assertIn('aria-label="Fit not scored"', c.fit_meter(True))


class StampTest(unittest.TestCase):
    def test_variants(self):
        self.assertIn("stamp--signal", c.status_stamp("NEEDS_HUMAN"))
        self.assertIn("Not confirmed", c.status_stamp("UNCONFIRMED"))
        self.assertNotIn("stamp--ok", c.status_stamp("UNCONFIRMED"))
        self.assertIn("stamp--signal", c.verdict_stamp("alert"))
        self.assertEqual(c.verdict_stamp("bogus"), "")
        self.assertIn("Excellent fit 91", c.tier_stamp("strong", 91))
        self.assertEqual(c.state_stamp("new"), "")
        with self.assertRaises(ValueError):
            c.stamp("x", "purple")

    def test_fit_labels_follow_the_score_bands_of_the_strong_tier(self):
        for score, label in ((100, "Excellent fit"), (90, "Excellent fit"), (89, "Strong fit"), (80, "Strong fit"),
                             (79, "Good fit"), (70, "Good fit")):
            self.assertEqual(c.fit_label("strong", score), label, score)
            self.assertIn("%s %d" % (label, score), c.tier_stamp("strong", score))
        self.assertEqual(c.fit_label("strong", None), "Strong fit")
        self.assertEqual((c.fit_label("stretch", 69), c.fit_label("other", 20)), ("Stretch", "Other SDE job"))

    def test_stretch_says_when_it_is_applied_automatically(self):
        out = c.tier_stamp("stretch", 64)
        self.assertIn("Stretch 64", out)
        self.assertIn('title="Applied automatically unless your profile says strong fits only"', out)
        self.assertNotIn("title=", c.tier_stamp("strong", 64))

    def test_count_badge(self):
        self.assertIn("hidden", c.count_badge(0, "needs"))
        self.assertIn("data-needs-count", c.count_badge(3, "needs"))
        self.assertNotIn("hidden", c.count_badge(3, "needs"))
        self.assertIn(">0<", c.count_badge("x"))


class RejectTest(unittest.TestCase):
    def test_wire_button_is_one_click_icon_only_with_a_unique_name(self):
        a = c.reject_button(Ctx(token="t"), 5, "Backend Engineer", "Acme Corp", "/jobs")
        b = c.reject_button(Ctx(token="t"), 6, "Backend Engineer", "Globex", "/jobs")
        self.assertIn('action="/job/5/not-interested"', a)
        self.assertIn("btn--icon", a)
        self.assertIn('<span class="visually-hidden">Not interested: Backend Engineer, Acme Corp</span>', a)
        self.assertIn('title="Not interested: Backend Engineer, Acme Corp"', a)
        self.assertNotEqual(a, b)
        self.assertIn('data-key-action="dismiss"', a)
        for part in ("company", "data-confirm", "<details", 'name="reason"'):
            self.assertNotIn(part, a, "an icon-only row never carries the company or reason options")
        self.assertIn("Not interested: this job", c.reject_name("", ""))

    def test_wire_row_has_no_company_button_and_a_restore_for_a_dismissed_row(self):
        row = c.wire_row(Ctx(token="t"), c.WireJob(id=3, title="Backend Engineer", company="Acme Corp", state="new"), "/jobs")
        self.assertIn("Not interested: Backend Engineer, Acme Corp", row)
        self.assertNotIn("data-confirm", row)
        gone = c.wire_row(Ctx(token="t"), c.WireJob(id=3, title="Backend Engineer", company="Acme Corp", state="dismissed"), "/jobs")
        self.assertIn('action="/job/3/not-interested/undo"', gone)
        self.assertIn("Restore: Backend Engineer, Acme Corp", gone)
        self.assertIn("Not interested</span>", gone)                                  # the state stamp

    def test_menu_has_every_reason_a_no_reason_button_and_a_separate_company_form_that_confirms(self):
        out = c.reject_menu(Ctx(token="t"), 9, "Backend Engineer", "Acme Corp", "/applications?status=QUEUED")
        self.assertTrue(out.startswith('<details class="reject">'))
        self.assertIn(": Backend Engineer, Acme Corp</span></summary>", out)
        for key in ("wrong_role", "wrong_location", "wrong_seniority", "company", "other"):
            self.assertIn('name="reason" value="%s"' % key, out)
        self.assertIn("No reason", out)
        forms = re.findall(r"<form .*?</form>", out, re.S)
        self.assertEqual(len(forms), 2)
        self.assertNotIn("data-confirm", forms[0])
        self.assertNotIn('name="company"', forms[0])
        self.assertIn('name="company" value="1"', forms[1])
        self.assertIn("Not interested in Acme Corp", forms[1])
        self.assertIn('data-confirm="Stop applying to Acme Corp', forms[1])
        for f in forms:
            self.assertIn('action="/job/9/not-interested"', f)
            self.assertIn('name="next" value="/applications?status=QUEUED"', f)
            self.assertIn('name="csrf" value="t"', f)

    def test_menu_without_a_company_offers_no_company_button(self):
        out = c.reject_menu(Ctx(token="t"), 9, "Backend Engineer", "", "/jobs")
        self.assertEqual(len(re.findall(r"<form ", out)), 1)
        self.assertNotIn("data-confirm", out)


class ButtonFormTest(unittest.TestCase):
    def test_post_form_carries_csrf_next_and_hooks(self):
        out = c.post_form(Ctx(token="tok"), "/job/7/dismissed", "Dismiss", "/jobs", key_action="dismiss", confirm="Sure?")
        self.assertIn('<input type="hidden" name="csrf" value="tok">', out)
        self.assertIn('name="next" value="/jobs"', out)
        self.assertIn('data-key-action="dismiss"', out)
        self.assertIn("data-enhance", out)
        self.assertIn('data-confirm="Sure?"', out)
        self.assertIn('type="submit"', out)
        with self.assertRaises(ValueError):
            c.post_form(Ctx(), "/x", "X", key_action="boom")

    def test_external_link_only_for_web_urls(self):
        self.assertEqual(c.external_link("javascript:alert(1)", "Open"), "")
        self.assertEqual(c.external_link("/local", "Open"), "")
        out = c.external_link("https://example.com/x", "Open", seen_url="/job/1/seen")
        self.assertIn('rel="noopener noreferrer"', out)
        self.assertIn("data-open", out)
        self.assertIn('data-seen-url="/job/1/seen"', out)

    def test_unknown_kind_and_icon_fail_loudly(self):
        with self.assertRaises(ValueError):
            c.button("x", "fancy")
        with self.assertRaises(ValueError):
            c.icon("rocket")


class FormTest(unittest.TestCase):
    def test_field_links_hint_and_error(self):
        out = c.field("email", "Email", "a", kind="email", hint="H", error="E", describedby="extra")
        self.assertIn('for="f-email"', out)
        self.assertIn('aria-describedby="f-email-hint f-email-error extra"', out)
        self.assertIn('aria-invalid="true"', out)
        self.assertIn('id="f-email-error"', out)

    def test_select_marks_current(self):
        out = c.field("lv", "Level", "b", kind="select", choices=[("a", "A"), ("b", "B")])
        self.assertIn('<option value="b" selected>B</option>', out)
        multi = c.choices("Areas", "fam", [c.Choice("a", "A"), c.Choice("b", "B")], ["b"], kind="checkbox")
        self.assertEqual(multi.count("checked"), 1)

    def test_search_field_hook(self):
        self.assertIn("data-search", c.search_field())
        with self.assertRaises(ValueError):
            c.field("x", "X", kind="color")


class WireTest(unittest.TestCase):
    def test_row_hooks(self):
        out = c.wire(Ctx(token="t"), [hostile_job(5), hostile_job(6, is_new=False, state="dismissed", url="")], "/jobs",
                     selected_id=6, preview=True)
        self.assertIn("data-keynav", out)
        self.assertEqual(out.count("data-keynav-item"), 2)
        self.assertIn('data-href="/job/5"', out)
        self.assertIn('data-preview="#job-detail"', out)
        self.assertEqual(out.count('aria-current="true"'), 1)
        self.assertIn('data-key-action="save"', out)
        self.assertIn('data-key-action="dismiss"', out)
        self.assertIn('action="/job/6/not-interested/undo"', out)          # restore a job you turned down
        self.assertIn('action="/job/5/not-interested"', out)
        self.assertIn('data-seen-url="/job/5/seen"', out)
        self.assertNotIn('data-seen-url="/job/6/seen"', out)
        self.assertIn("wire__row--new", out)
        assert_clean_fragment(out)

    def test_long_titles_carry_their_full_text_as_a_tooltip(self):
        long = "Senior Staff Software Engineer, Distributed Systems and Developer Platform Reliability (Remote, EMEA)"
        out = c.wire_row(Ctx(), c.WireJob(id=1, title=long), "/")
        self.assertIn('title="%s"' % long, out)
        short = c.wire_row(Ctx(), c.WireJob(id=2, title="Backend Engineer"), "/")
        self.assertNotIn('class="wire__title" title=', short)

    def test_missing_fields_read_plainly(self):
        out = c.wire_row(Ctx(), c.WireJob(id=1, title=""), "/")
        self.assertIn("Untitled job", out)
        self.assertIn("Location not stated", out)
        self.assertIn('aria-label="Fit not scored"', out)


class SweepTest(unittest.TestCase):
    def test_states_match_live_js(self):
        now = 1000.0
        cases = [
            (None, "paused", "Paused"),
            ({"scheduler": {"running": True, "next_watch_at": now + 75}}, "waiting", "Next check in 01:15"),
            ({"scheduler": {"state": "checking", "progress": [3, 312], "what": "the whole market"}}, "checking", "Checking 3 / 312"),
            ({"applying": {"current": {"label": "X"}}, "scheduler": {}}, "applying", "Applying..."),
            ({"scheduler": {"running": True, "next_watch_at": now + 5}, "network": {"ok": False, "message": "m"}}, "error", "No connection"),
            ({"scheduler": {}, "network": {"ok": False}}, "error", "No connection"),
        ]
        for status, state, text in cases:
            v = c.derive_sweep(status, now)
            self.assertEqual((v.state, v.text), (state, text), status)
        self.assertEqual(c.mmss(3725), "1:02:05")
        self.assertEqual(c.mmss(-4), "00:00")

    def test_hooks_and_static_copy(self):
        live = c.sweep({"scheduler": {"running": True, "next_watch_at": 2000, "server_time": 1}, "server_time": 1000})
        for hook in ("data-live", "data-live-dot", "data-live-text", "data-countdown", "data-live-detail", 'data-state="waiting"',
                     "sweep--waiting"):
            self.assertIn(hook, live)
        panel = c.sweep(None, "panel")
        self.assertIn("data-live-big", panel)
        static = c.sweep(None, "panel", hooks=False)
        self.assertNotIn("data-live", static)
        self.assertNotIn("data-state", static)
        self.assertIn("data-countdown", live)
        self.assertIn("hidden", c.sweep(None))       # no countdown while paused


class FeedbackTest(unittest.TestCase):
    def test_alert_feed(self):
        empty = c.alert_feed([])
        self.assertIn("data-alert-feed", empty)
        self.assertIn("data-empty", empty)
        out = c.alert_feed([c.AlertItem(9, "14:05", "T", "M", "/job/9", True), c.AlertItem(8, "x", "U", link="https://example.com")])
        self.assertIn('data-id="9"', out)
        self.assertIn("alert--loud", out)
        self.assertIn('<a href="/job/9">T</a>', out)
        self.assertNotIn("https://example.com", out)

    def test_flash_and_empty(self):
        self.assertEqual(c.flash(""), "")
        self.assertIn('role="status"', c.flash("Saved", "ok"))
        self.assertIn("flash--info", c.flash("x", "weird"))
        out = c.empty("Nothing here.", "Do this.", c.link_button("/", "Go"))
        self.assertEqual(out.count("<p"), 2)


class FigureTest(unittest.TestCase):
    def test_spark_and_funnel(self):
        s = c.sparkline([1, 2, 3], "Label")
        self.assertIn("<title>Label</title>", s)
        self.assertIn('role="img"', s)
        self.assertIn("<polyline", c.sparkline([], "empty"))
        f = c.funnel([c.FunnelStep("Found", 100), c.FunnelStep("Strong", 25), c.FunnelStep("Submitted", 0)])
        self.assertIn('role="img"', f)
        self.assertIn("Found 100, Strong 25, Submitted 0", f)
        self.assertIn('width="25"', f)
        self.assertIn('data-count="needs_you"', c.stat("Needs", 3, count_key="needs_you"))
        self.assertTrue(c.stat("L", 1, href="/x").startswith("<a"))

    def test_ledger(self):
        out = c.ledger([c.Column("When", mono=True), c.Column("Fit", numeric=True), c.Column("Do", hidden_label=True)],
                       [["a", "1", ""], c.Row(["b", "2", ""], attention=True)], "Applications")
        self.assertIn('<th scope="col" class="num">Fit</th>', out)
        self.assertIn("is-attention", out)
        self.assertIn('aria-label="Applications"', out)
        none = el("p", "none")
        self.assertEqual(c.ledger([c.Column("A")], [], "x", empty=none), none)


if __name__ == "__main__":
    unittest.main()
