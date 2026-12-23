"""A city known by several names (places.py): every location fill types each spelling and accepts only that city."""
from __future__ import annotations

import json
import unittest
from unittest import mock

from jobwatch.apply import location, runner
from jobwatch.apply.resolver import Fill
from tests.apply._common import HomeTestCase
from tests.apply.fakes import FakeClock, FakePage

BLR = "Bengaluru, Karnataka, India"
RURAL = "Bengaluru Rural, Karnataka, India"


class _Base(HomeTestCase):
    html = ""

    def setUp(self):
        super().setUp()
        self.clock = FakeClock()
        p = mock.patch.object(runner, "time", self.clock)
        p.start()
        self.addCleanup(p.stop)
        self.reset()

    def reset(self):
        self.page = FakePage(self.html, self.clock)
        self.typed = []
        kb = self.page.keyboard
        real = kb.type
        kb.type = lambda text, **kw: (self.typed.append(text), real(text, **kw))[1]


class LeverLocation(_Base):
    html = "lever_form.html"

    def offer(self, names):
        self.page.by_id("location-input").attrs["data-lever-locations"] = json.dumps(names)

    def fill(self, city, context=None):
        f = Fill(label="Current location", kind="text", name="location", value=city, how="profile: city", required=True,
                 widget="lever-location", context=dict(context or {}))
        return runner.fill_one(self.page, f)

    def shown(self):
        return self.page.by_id("location-input").value

    def test_profile_spelling_first_then_the_other_name_is_picked(self):
        self.offer([BLR])
        self.assertEqual(self.fill("Bangalore"), "")
        self.assertEqual(self.shown(), BLR)
        self.assertTrue(self.page.by_id("selected-location").value)
        self.assertEqual(self.typed, ["Bangalore", "Bengaluru"])

    def test_only_another_place_of_a_similar_name_is_not_accepted(self):
        self.offer([RURAL])
        with self.assertRaisesRegex(runner.FillError, "option not found: Bangalore"):
            self.fill("Bangalore")
        self.assertNotEqual(self.shown(), RURAL)
        self.assertEqual(self.typed, ["Bangalore", "Bengaluru"])

    def test_several_offered_picks_the_city_itself(self):
        self.offer([RURAL, BLR, "Pune, Maharashtra, India"])
        self.fill("Bangalore")
        self.assertEqual(self.shown(), BLR)

    def test_suggestions_for_the_first_spelling_that_are_not_the_city_lead_to_the_next(self):
        self.offer(["Bangalore Rural, Karnataka, India", BLR])
        self.fill("Bangalore")
        self.assertEqual(self.shown(), BLR)
        self.assertEqual(self.typed, ["Bangalore", "Bengaluru"])

    def test_a_city_found_under_its_own_spelling_types_only_that(self):
        self.offer([BLR])
        self.fill("Bengaluru")
        self.assertEqual((self.shown(), self.typed), (BLR, ["Bengaluru"]))

    def test_other_aliases(self):
        for city, other, shown in (("Bombay", "Mumbai", "Mumbai, Maharashtra, India"),
                                   ("Mumbai", "Bombay", "Bombay, Maharashtra, India"),
                                   ("Gurgaon", "Gurugram", "Gurugram, Haryana, India"),
                                   ("Gurugram", "Gurgaon", "Gurgaon, Haryana, India"),
                                   ("Madras", "Chennai", "Chennai, Tamil Nadu, India"),
                                   ("Chennai", "Madras", "Madras, Tamil Nadu, India")):
            with self.subTest(city=city):
                self.reset()
                self.offer([shown, "Pune, Maharashtra, India"])
                self.fill(city)
                self.assertEqual(self.shown(), shown)
                self.assertEqual(self.typed, [city, other])

    def test_another_city_under_an_alias_query_is_never_taken(self):
        self.offer(["Chennai Central, Tamil Nadu, India", "Mumbai Suburban, Maharashtra, India"])
        with self.assertRaisesRegex(runner.FillError, "option not found"):
            self.fill("Madras")
        with self.assertRaisesRegex(runner.FillError, "option not found"):
            self.fill("Bombay")

    def test_a_city_without_another_name_behaves_as_before(self):
        self.offer(["Pune, Maharashtra, India", "Pune Cantonment, Maharashtra, India"])
        self.fill("Pune")
        self.assertEqual((self.shown(), self.typed), ("Pune, Maharashtra, India", ["Pune"]))
        self.reset()
        self.offer(["Pune, Maharashtra, India"])
        with self.assertRaisesRegex(runner.FillError, "option not found: Atlantis"):
            self.fill("Atlantis")
        self.assertEqual(self.typed, ["Atlantis"])

    def test_profile_place_path_also_types_the_other_name(self):
        self.offer([RURAL, BLR])
        note = self.fill("Bangalore", {"city": "Bangalore", "region": "Karnataka", "country": "India"})
        self.assertEqual((note, self.shown()), ("", BLR))
        self.assertEqual(self.typed[:2], ["Bangalore", "Bengaluru"])

    def test_profile_place_path_refuses_only_a_similar_place(self):
        self.offer([RURAL])
        with self.assertRaisesRegex(runner.FillError, location.NO_MATCH):
            self.fill("Bangalore", {"city": "Bangalore", "region": "Karnataka", "country": "India"})


class ReactSelectLocation(_Base):
    html = "greenhouse_form.html"

    def offer(self, names):
        from tests.apply.fakes import Node
        menu = self.page._menu(self.page._shell(self.page.by_id("question_9000003")))
        menu.children = []
        for s in names:
            n = Node("div", {"role": "option"}, menu)
            n.children = [s]
            menu.children.append(n)

    def pick(self, city):
        runner.pick_in_combobox(self.page, self.page.locator('[id="question_9000003"]').first, city, loose=True)

    def shown(self):
        return self.page.shown_value("question_9000003")

    def test_profile_spelling_first_then_the_other_name_is_picked(self):
        self.offer([BLR])
        self.pick("Bangalore")
        self.assertEqual((self.shown(), self.typed), (BLR, ["Bangalore", "Bengaluru"]))

    def test_only_a_similar_place_raises_even_from_the_unfiltered_list(self):
        self.offer([RURAL, "Pune, Maharashtra, India"])
        with self.assertRaisesRegex(runner.FillError, "option not found: Bangalore"):
            self.pick("Bangalore")
        self.assertEqual(self.shown(), "")
        self.assertEqual(self.typed, ["Bangalore", "Bengaluru"])

    def test_several_offered_picks_the_city_itself(self):
        self.offer([RURAL, BLR, "Pune, Maharashtra, India"])
        self.pick("Bangalore")
        self.assertEqual(self.shown(), BLR)

    def test_other_aliases(self):
        for city, shown in (("Bombay", "Mumbai, Maharashtra, India"), ("Gurgaon", "Gurugram, Haryana, India"),
                            ("Madras", "Chennai, Tamil Nadu, India"), ("Chennai", "Madras, Tamil Nadu, India")):
            with self.subTest(city=city):
                self.reset()
                self.offer([shown, "Pune, Maharashtra, India"])
                self.pick(city)
                self.assertEqual(self.shown(), shown)

    def test_a_suggestion_with_a_note_after_the_city_is_taken(self):
        self.offer(["Bengaluru (Hybrid)", "Remote"])
        self.pick("Bengaluru")
        self.assertEqual((self.shown(), self.typed), ("Bengaluru (Hybrid)", ["Bengaluru"]))

    def test_both_spellings_offered_picks_the_typed_one(self):
        for want, shown in (("Bengaluru", "Bengaluru"), ("Bangalore", "Bangalore")):
            with self.subTest(want=want):
                self.reset()
                self.offer(["Bengaluru", "Bangalore"])
                self.pick(want)
                self.assertEqual(self.shown(), shown)

    def test_another_city_with_a_note_is_never_taken(self):
        self.offer(["Pune (Hybrid)", "Remote"])
        with self.assertRaisesRegex(runner.FillError, "option not found: Bengaluru"):
            self.pick("Bengaluru")
        self.assertEqual(self.shown(), "")

    def test_a_city_without_another_name_behaves_as_before(self):
        self.offer(["Pune, Maharashtra, India", "Hyderabad, Telangana, India"])
        self.pick("Pune")
        self.assertEqual((self.shown(), self.typed), ("Pune, Maharashtra, India", ["Pune"]))
        self.reset()
        self.offer(["Pune, Maharashtra, India"])
        with self.assertRaisesRegex(runner.FillError, "option not found: Atlantis"):
            self.pick("Atlantis")
        self.assertEqual(self.typed, ["Atlantis"])


class PlainLocationBox(_Base):
    html = "greenhouse_form.html"

    def test_fill_one_accepts_the_other_spelling_in_the_box(self):
        self.page.by_id("candidate-location").attrs["data-suggestions"] = json.dumps([RURAL, BLR])
        f = Fill(label="Location (City)", kind="text", name="candidate-location", value="Bangalore", how="profile: city",
                 required=True)
        self.assertEqual(runner.fill_one(self.page, f), "")
        self.assertEqual(self.page.by_id("candidate-location").value, BLR)
        self.assertEqual(self.typed, ["Bangalore", "Bengaluru"])


class Spellings(unittest.TestCase):
    def test_names_from_the_city_table(self):
        self.assertEqual(location.spellings("Bangalore"), ["Bangalore", "Bengaluru"])
        self.assertEqual(location.spellings("Bangalore, Karnataka"), ["Bangalore, Karnataka", "Bengaluru, Karnataka"])
        self.assertEqual(location.spellings("New Delhi"), ["New Delhi", "Delhi"])
        self.assertEqual(location.spellings("Calcutta"), ["Calcutta", "Kolkata"])
        self.assertEqual(location.spellings("Pune"), ["Pune"])
        self.assertEqual(location.spellings("Atlantis"), ["Atlantis"])
        self.assertEqual(location.spellings("SF"), ["SF"])

    def test_suggestion_rule(self):
        self.assertEqual(runner._place_suggestion("Bangalore", [BLR]), BLR)
        self.assertIsNone(runner._place_suggestion("Bangalore", [RURAL]))
        self.assertIsNone(runner._place_suggestion("Bengaluru", [RURAL]))
        self.assertIsNone(runner._place_suggestion("Bangalore", ["Bengaluru, Tamil Nadu, India"]))
        self.assertIsNone(runner._place_suggestion("Bangalore", ["Mysuru, Karnataka, India"]))
        self.assertEqual(runner._place_suggestion("Delhi", ["New Delhi, Delhi, India"]), "New Delhi, Delhi, India")
        self.assertEqual(runner._place_suggestion("Pune", ["Pune, Maharashtra, India"]), "Pune, Maharashtra, India")

    def test_a_note_after_the_city_or_both_spellings_are_taken_by_the_typed_name(self):
        self.assertEqual(runner._place_suggestion("Bengaluru", ["Bengaluru (Hybrid)", "Remote"]), "Bengaluru (Hybrid)")
        self.assertEqual(runner._place_suggestion("Bangalore", ["Bengaluru (Hybrid)", "Remote"]), "Bengaluru (Hybrid)")
        self.assertEqual(runner._place_suggestion("Bengaluru", ["Bengaluru", "Bangalore"]), "Bengaluru")
        self.assertEqual(runner._place_suggestion("Bangalore", ["Bengaluru", "Bangalore"]), "Bangalore")
        self.assertEqual(runner._place_suggestion("Bengaluru", ["Bangalore", "Bengaluru"]), "Bengaluru")
        self.assertEqual(runner._place_suggestion("New York", ["New York (Remote)"]), "New York (Remote)")

    def test_another_city_is_never_taken_by_the_fallback(self):
        for want, texts in (("Bengaluru", ["Pune"]), ("Bengaluru", ["Pune (Hybrid)", "Remote"]),
                            ("Bengaluru", ["Bengaluru Urban (Hybrid)", "Remote"]), ("Bangalore", ["Bengaluru, Tamil Nadu, India"]),
                            ("Mumbai", ["Navi Mumbai, Maharashtra, India"]), ("New York", ["New York State"])):
            with self.subTest(want=want, texts=texts):
                self.assertIsNone(runner._place_suggestion(want, texts))

    def test_a_bracketed_place_after_the_city_is_another_place_but_a_work_mode_is_not(self):
        for want, texts in (("Kochi", ["Kochi (Japan)"]), ("Munich", ["Munich (North Dakota)"]), ("Delhi", ["Delhi (Ontario)"]),
                            ("Bengaluru", ["Bengaluru (Pune)", "Remote"]), ("Bengaluru", ["Bengaluru (Tamil Nadu)"])):
            with self.subTest(want=want, texts=texts):
                self.assertIsNone(runner._place_suggestion(want, texts))
        for note in ("On-site", "Remote", "In-office", "Work from home"):
            self.assertEqual(runner._place_suggestion("Bengaluru", ["Bengaluru (%s)" % note]), "Bengaluru (%s)" % note)


if __name__ == "__main__":
    unittest.main()
