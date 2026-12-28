"""Location suggestions that tie for best. The Bengaluru and Bangalore lists are the exact suggestions a real Lever location box
offered (2026-12-28); the Mumbai, Pune, Hyderabad and Delhi lists are constructed the same way."""
from __future__ import annotations

import json
import unittest

from jobwatch.apply import location, runner
from jobwatch.apply.resolver import Fill
from tests.apply._common import HomeTestCase
from tests.apply.fakes import FakeClock, FakePage

REAL_BENGALURU = ["Bengaluru, Bengaluru Urban, Karnataka, IND", "Bengaluru, Bangalore, Karnataka, IND",
                  "Beṅgalurū, Almel, Vijyāpurā, Karnaatak, IND", "Beṅgalurū, Paramākūdī, Ramānāthpuram, Tamilnaadu, IND"]
REAL_BANGALORE = ["Bangalore, Bengaluru Urban, Karnataka, IND", "Bangalore, Karnataka, IND",
                  "Beṅgalurū, Almel, Vijyāpurā, Karnaatak, IND", "Beṅgalurū, Paramākūdī, Ramānāthpuram, Tamilnaadu, IND"]


def t(city, region="", country="India"):
    return {"city": city, "region": region, "country": country}


BLR = t("Bengaluru", "Karnataka")


class RealLeverLists(unittest.TestCase):
    def test_the_bengaluru_list_picks_the_karnataka_city(self):
        self.assertEqual(location.pick(REAL_BENGALURU, BLR), ("Bengaluru, Bangalore, Karnataka, IND", ""))
        self.assertEqual(location.pick(list(reversed(REAL_BENGALURU)), BLR), ("Bengaluru, Bangalore, Karnataka, IND", ""))

    def test_the_bangalore_list_picks_the_karnataka_city(self):
        self.assertEqual(location.pick(REAL_BANGALORE, BLR), ("Bangalore, Karnataka, IND", ""))
        self.assertEqual(location.pick(REAL_BANGALORE, t("Bangalore", "KA")), ("Bangalore, Karnataka, IND", ""))
        self.assertEqual(location.pick(REAL_BANGALORE + REAL_BENGALURU, BLR), ("Bangalore, Karnataka, IND", ""))

    def test_the_three_suggestion_lists_too(self):
        self.assertEqual(location.pick(REAL_BENGALURU[:3], BLR)[0], "Bengaluru, Bangalore, Karnataka, IND")
        self.assertEqual(location.pick(REAL_BANGALORE[:3], BLR)[0], "Bangalore, Karnataka, IND")

    def test_an_unrecognised_state_spelling_never_scores(self):
        for o in REAL_BENGALURU[2:]:
            self.assertEqual(location.score(o, BLR), 0.0, o)
        self.assertEqual(location.score("Bengaluru, Tamil Nadu, IND", BLR), 0.0)
        self.assertEqual(location.pick(REAL_BENGALURU[2:], BLR), (None, location.NO_MATCH))
        self.assertEqual(location.pick(["Bengaluru, Tamil Nadu, IND", REAL_BENGALURU[3]], BLR), (None, location.NO_MATCH))

    def test_the_district_counts_as_part_of_the_city(self):
        opts = ["Bengaluru, Bengaluru Urban, Karnataka, IND", "Bengaluru, Hoskote, Karnataka, IND"]
        self.assertEqual(location.pick(opts, BLR), ("Bengaluru, Bengaluru Urban, Karnataka, IND", ""))
        self.assertEqual(location.score("Bengaluru, Bengaluru Urban, IND", BLR), 0.8)
        self.assertEqual(location.pick(["Bengaluru, Hoskote, Karnataka, IND", "Bengaluru, Anekal, Karnataka, IND"], BLR),
                         (None, location.AMBIGUOUS))

    def test_a_tie_that_never_names_the_declared_region_stays_ambiguous(self):
        opts = ["Bengaluru, IND", "Bengaluru, Bengaluru Urban, IND"]
        self.assertEqual([location.score(o, BLR) for o in opts], [0.8, 0.8])
        self.assertEqual(location.pick(opts, BLR), (None, location.AMBIGUOUS))
        self.assertEqual(location.score("Bengaluru, Bangalore, IND", BLR), 0.0)       # names no region: "Bangalore" is not one

    def test_without_a_region_in_the_profile(self):
        self.assertEqual(location.pick(REAL_BENGALURU, t("Bengaluru")), ("Bengaluru, Bangalore, Karnataka, IND", ""))
        opts = ["Bengaluru, Karnataka, IND", "Bengaluru, Tamil Nadu, IND"]
        self.assertEqual(location.pick(opts, t("Bengaluru")), (None, location.AMBIGUOUS_NO_REGION))


class ConstructedLists(unittest.TestCase):
    def test_mumbai(self):
        opts = ["Mumbai, Thane, Maharashtra, IND", "Mumbai, Bombay, Maharashtra, IND", "Mumbai, Mumbai, Maharashtra, IND"]
        self.assertEqual(location.pick(opts, t("Mumbai", "Maharashtra")), ("Mumbai, Bombay, Maharashtra, IND", ""))
        self.assertEqual(location.pick(["Mumbai, Thane, Maharashtra, IND", "Mumbai, Palghar, Maharashtra, IND"],
                                       t("Mumbai", "Maharashtra")), (None, location.AMBIGUOUS))

    def test_pune(self):
        opts = ["Pune, Haveli, Maharashtra, IND", "Pune, Pune, Maharashtra, IND", "Pune, Purnia, Bihaar, IND"]
        self.assertEqual(location.pick(opts, t("Pune", "MH")), ("Pune, Pune, Maharashtra, IND", ""))
        self.assertEqual(location.pick(opts, t("Pune", "Bihar"))[0], None)

    def test_hyderabad(self):
        opts = ["Hyderabad, Rangareddy, Telangana, IND", "Hyderabad, Hyderabad, Telangana, IND", "Hyderabad, Sindh, PAK"]
        self.assertEqual(location.pick(opts, t("Hyderabad", "Telangana")), ("Hyderabad, Hyderabad, Telangana, IND", ""))
        self.assertEqual(location.pick(["Hyderabad, Telangaana, IND"], t("Hyderabad", "Telangana")), (None, location.NO_MATCH))
        self.assertEqual(location.pick(["Hyderabad, Andhra Pradesh, IND", "Hyderabad, Telangaana, IND"],
                                       t("Hyderabad", "Telangana")), (None, location.NO_MATCH))

    def test_delhi(self):
        opts = ["Delhi, New Delhi, Delhi, IND", "Delhi, Delhi, IND", "Delhi, Shahdara, Dilli, IND"]
        self.assertEqual(location.pick(opts, t("Delhi", "Delhi")), ("Delhi, Delhi, IND", ""))
        self.assertEqual(location.pick(opts, t("New Delhi", "Delhi")), ("Delhi, Delhi, IND", ""))

    def test_a_different_declared_region_never_wins(self):
        opts = ["Aurangabad, Maharashtra, IND", "Aurangabad, Bihar, IND", "Aurangabad, Bihaar, IND"]
        self.assertEqual(location.pick(opts, t("Aurangabad", "Bihar")), ("Aurangabad, Bihar, IND", ""))
        self.assertEqual(location.pick(opts[::2], t("Aurangabad", "Bihar")), (None, location.NO_MATCH))

    def test_two_regions_without_a_region_in_the_profile_stay_ambiguous(self):
        opts = ["Aurangabad, Maharashtra, IND", "Aurangabad, Bihar, IND"]
        self.assertEqual(location.pick(opts, t("Aurangabad")), (None, location.AMBIGUOUS_NO_REGION))
        opts = ["Portland, OR, US", "Portland, ME, US"]
        self.assertEqual(location.pick(opts, t("Portland", country="United States")), (None, location.AMBIGUOUS_NO_REGION))


class LeverBoxPicks(HomeTestCase):
    def test_the_real_lever_suggestions_are_picked_in_the_lever_box(self):
        page = FakePage("lever_form.html", FakeClock())
        box = next(n for n in page.root.walk() if "data-lever-locations" in n.attrs)
        box.attrs["data-lever-locations"] = json.dumps(REAL_BENGALURU)
        f = Fill(label="Current location", kind="text", name=box.attrs.get("name", "location"), value="Bengaluru",
                 how="profile: city", required=True, context=dict(BLR), widget="lever-location")
        self.assertEqual(runner.fill_one(page, f), "")
        self.assertEqual(box.value, "Bengaluru, Bangalore, Karnataka, IND")


if __name__ == "__main__":
    unittest.main()
