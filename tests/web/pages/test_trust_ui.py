"""Settings: the checkbox that lets sites you completed by hand apply by themselves (trust_seen_vendors, Pacing) and the list of
those sites (Where jobwatch applies), against the real engine and the real settings keys apply/learned.py reads; and how the two
learned-site events show on Last night."""
from __future__ import annotations

import re
import unittest
from datetime import datetime, timedelta
from unittest import mock

from jobwatch import engine
from jobwatch.apply import learned
from jobwatch.web.ui.context import Ctx
from jobwatch.web.views import last_night as night_view
from jobwatch.web.views import settings as view

from tests.web.helpers import HOSTILE, WebBase
from tests.web.ui.lint import assert_clean_page, assert_no_injection, hostile

EMPTY_SENTENCE = "Finish one application yourself after jobwatch fills it, and it appears here."


def signature(days_ago: int = 3, count: int = 1) -> dict:
    day = (datetime.now() - timedelta(days=days_ago)).date().isoformat()
    return {"first_seen": day, "last_seen": day, "count": count, "shape": "*.example.com/p/{id}/thanks", "same_page": False,
            "phrase": "", "form_gone": True, "panel": False, "check": "", "auto": 0}


def checkbox(body: str) -> str:
    m = re.search(r'<input type="checkbox" name="trust_seen_vendors"[^>]*>', body)
    if not m:
        raise AssertionError("no trust_seen_vendors checkbox")
    return m.group(0)


def sites_section(body: str) -> str:
    return re.search(r'<section class="section" id="sites".*?</section>', body, re.S).group(0)


class TrustCheckbox(WebBase):
    def setUp(self):
        super().setUp()
        self.addCleanup(learned.reset)

    def trusted(self) -> bool:
        return learned.trusted(self.store)

    def test_the_box_is_off_by_default_with_its_marker_and_the_engines_label(self):
        body = self.get("/settings")[2]
        self.assertNotIn(" checked", checkbox(body))
        self.assertIn('name="trust_seen_vendors_form" value="1"', body)
        self.assertEqual(view.TRUST_LABEL, engine._PACING_LABELS["trust_seen_vendors"])
        self.assertIn(">%s<" % view.TRUST_LABEL, body)
        self.assertFalse(self.trusted())

    def test_saved_on_then_off(self):
        self.post("/settings/pacing", {"trust_seen_vendors_form": "1", "trust_seen_vendors": "1"})
        self.assertTrue(self.trusted())
        self.assertEqual(engine.get_pacing(self.store)["trust_seen_vendors"], 1)
        self.assertIn(" checked", checkbox(self.get("/settings")[2]))
        self.post("/settings/pacing", {"trust_seen_vendors_form": "1"})
        self.assertFalse(self.trusted())
        self.assertEqual(engine.get_pacing(self.store)["trust_seen_vendors"], 0)
        self.assertNotIn(" checked", checkbox(self.get("/settings")[2]))

    def test_a_post_without_the_marker_keeps_the_value(self):
        self.post("/settings/pacing", {"trust_seen_vendors_form": "1", "trust_seen_vendors": "1"})
        self.post("/settings/pacing", {"company_cooldown_days": "5"})
        self.assertTrue(self.trusted())
        self.assertEqual(engine.get_pacing(self.store)["company_cooldown_days"], 5)
        self.post("/settings/pacing", {"trust_seen_vendors": "1"})            # the box alone, without its marker: still no change
        self.assertTrue(self.trusted())
        self.post("/settings/pacing", {"trust_seen_vendors_form": "1"})
        self.post("/settings/pacing", {"company_cooldown_days": "6", "trust_seen_vendors": "1"})
        self.assertFalse(self.trusted())

    def test_it_is_apart_from_the_practice_box(self):
        self.post("/settings/pacing", {"rehearsal_form": "1", "rehearsal": "1"})
        self.post("/settings/pacing", {"trust_seen_vendors_form": "1", "trust_seen_vendors": "1"})
        self.assertTrue(engine.practice_on(self.store))
        self.assertTrue(self.trusted())
        self.post("/settings/pacing", {"rehearsal_form": "1", "trust_seen_vendors_form": "1", "trust_seen_vendors": "1"})
        self.assertFalse(engine.practice_on(self.store))
        self.assertTrue(self.trusted())

    def test_the_sentence_under_it_says_what_it_does_and_does_not_do(self):
        body = self.get("/settings")[2]
        for text in ("a site applies by itself only after you finished one application there yourself",
                     "jobwatch recognised the confirmation", "Every other safety check still applies",
                     "The first automatic application on a site runs alone as a test",
                     "the site goes back to filling the form for you to submit if one ends without a confirmation"):
            self.assertIn(text, body)
        for source in learned.PROMOTABLE:
            self.assertIn(learned.label(source), view.TRUST_HINT)


class SeenList(WebBase):
    def setUp(self):
        super().setUp()
        self.addCleanup(learned.reset)

    def test_no_site_yet_is_an_empty_state(self):
        body = self.get("/settings")[2]
        self.assertEqual(engine.seen_vendors(self.store), [])
        section = sites_section(body)
        self.assertIn("Sites you have completed by hand", section)
        self.assertIn("No site yet.", section)
        self.assertIn(EMPTY_SENTENCE, section)
        self.assertNotIn('aria-label="Sites you have completed by hand"', section)       # no table without a row

    def test_two_sites_are_listed_with_the_engines_own_sentence(self):
        self.store.set_setting(learned.SEEN_PREFIX + "workable", signature(3, count=2))
        self.store.set_setting(learned.SEEN_PREFIX + "breezy", signature(10))
        rows = engine.seen_vendors(self.store)
        self.assertEqual([r["label"] for r in rows], ["Breezy", "Workable"])
        section = sites_section(self.get("/settings")[2])
        self.assertNotIn("No site yet.", section)
        self.assertIn('aria-label="Sites you have completed by hand"', section)
        for r in rows:
            self.assertIn("<strong>%s</strong>" % r["label"], section)
            self.assertIn(r["text"], section)
        self.assertLess(section.index("<strong>Breezy</strong>"), section.index("<strong>Workable</strong>"))
        self.assertIn("2 times", section)
        self.assertIn("1 time)", section)

    def test_the_sentence_follows_the_trust_setting(self):
        self.store.set_setting(learned.SEEN_PREFIX + "workable", signature())
        before = sites_section(self.get("/settings")[2])
        self.assertIn("Switch on trusting the sites you completed by hand", before)
        self.post("/settings/pacing", {"trust_seen_vendors_form": "1", "trust_seen_vendors": "1"})
        after = sites_section(self.get("/settings")[2])
        self.assertIn("Applies by itself", after)
        self.assertNotIn("Switch on trusting", after)

    def test_a_site_dropped_back_or_gone_stale_says_so(self):
        self.store.set_setting(learned.SEEN_PREFIX + "workable", signature())
        self.store.set_setting(learned.DEMOTED_PREFIX + "workable", datetime.now().date().isoformat())
        self.store.set_setting(learned.SEEN_PREFIX + "breezy", signature(days_ago=learned.STALE_DAYS + 5))
        section = sites_section(self.get("/settings")[2])
        self.assertIn("Back to filling the form for you to submit since", section)
        self.assertIn("more than %d days ago" % learned.STALE_DAYS, section)

    def test_a_hostile_vendor_label_and_sentence_are_escaped_on_the_page(self):
        bad = hostile("v")
        rows = [{"label": bad, "text": bad}, {"label": HOSTILE, "text": HOSTILE}]
        with mock.patch.object(engine, "seen_vendors", return_value=rows):
            body = self.get("/settings")[2]
        assert_clean_page(body)
        assert_no_injection(body)
        self.assertIn("&lt;script&gt;", sites_section(body))

    def test_a_store_that_cannot_be_read_shows_the_empty_state(self):
        with mock.patch.object(engine, "seen_vendors", side_effect=RuntimeError("boom")):
            body = self.get("/settings")[2]
        self.assertIn("No site yet.", sites_section(body))


class SeenView(unittest.TestCase):
    def test_hostile_values_are_escaped_in_the_view(self):
        bad = hostile("s")
        vm = view.settings_vm(None, [], False, True, None, {"trust_seen_vendors": bad}, "", seen=[(bad, bad), (HOSTILE, HOSTILE)])
        html = view.render(Ctx(token="t"), vm)
        assert_clean_page(html)
        assert_no_injection(html)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", sites_section(html))

    def test_the_view_model_keeps_pairs_of_text_and_defaults_to_none(self):
        self.assertEqual(view.settings_vm(None, [], False, True, None, None, "").seen, ())
        vm = view.settings_vm(None, [], False, True, None, None, "", seen=[("Breezy", 1)])
        self.assertEqual(vm.seen, (("Breezy", "1"),))

    def test_the_box_is_checked_only_for_a_stored_one(self):
        on = view.render(Ctx(), view.settings_vm(None, [], False, True, None, {"trust_seen_vendors": 1}, ""))
        off = view.render(Ctx(), view.settings_vm(None, [], False, True, None, {"trust_seen_vendors": 0}, ""))
        self.assertIn(" checked", checkbox(on))
        self.assertNotIn(" checked", checkbox(off))


class LastNightEvents(unittest.TestCase):
    def events(self):
        return {"learned": [{"time": "2026-12-28T01:10:00", "text": "First automatic application on Workable: check Last night"}],
                "demoted": [{"time": "2026-12-28T02:20:00", "text": "Workable is back to filling the form for you to submit: "
                                                                  "an automatic application there showed no confirmation."}]}

    def test_both_kinds_have_plain_labels_and_show_under_what_happened_overnight(self):
        vm = night_view.night_vm({"since": "2026-12-27T22:00:00", "until": "2026-12-28T07:00:00", "jobs": 1,
                                  "events": self.events()})
        self.assertEqual([e.kind for e in vm.events], ["learned", "demoted"])
        html = night_view.render(Ctx(), vm)
        assert_clean_page(html)
        events = re.search(r'<section class="section" id="night-events".*?</section>', html, re.S).group(0)
        for kind in ("learned", "demoted"):
            self.assertIn(night_view.KIND_LABELS[kind], events)
        self.assertIn("First automatic application on Workable: check Last night", events)
        self.assertIn("Workable is back to filling the form for you to submit", events)

    def test_every_event_kind_of_the_report_has_a_label(self):
        from jobwatch import report
        self.assertEqual(sorted(k for k, _ in report.EVENT_KINDS), sorted(night_view.KIND_LABELS))


if __name__ == "__main__":
    unittest.main()
