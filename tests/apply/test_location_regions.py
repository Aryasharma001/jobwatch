"""location.pick: a lone suggestion needs a region or country hit when the profile names a region, parenthetical qualifiers tell
places apart, unknown codes are foreign, and German states and UK nations and counties are known."""
from __future__ import annotations

import unittest

from jobwatch.apply import location, places


def t(city, region, country):
    return {"city": city, "region": region, "country": country}


class LoneSuggestions(unittest.TestCase):
    NEVER = [
        (t("Hyderabad", "Telangana", "India"), ["Hyderabad, Sindh, PK"]),
        (t("Hyderabad", "", "India"), ["Hyderabad, Sindh, PK"]),
        (t("Hyderabad", "Telangana", "India"), ["Hyderabad, Sindh"]),
        (t("Birmingham", "Alabama", "United States"), ["Birmingham, West Midlands"]),
        (t("Newcastle", "New South Wales", "Australia"), ["Newcastle, Tyne and Wear"]),
        (t("Perth", "Western Australia", "Australia"), ["Perth, Perth and Kinross"]),
        (t("London", "Ontario", "Canada"), ["London, Greater London"]),
        (t("Frankfurt", "Hesse", "Germany"), ["Frankfurt (Oder), Brandenburg"]),
        (t("Toronto", "", "Canada"), ["Toronto, XY"]),
        (t("Perth", "Scotland", "United Kingdom"), ["Perth, England"]),
        (t("Munich", "Bavaria", "Germany"), ["Munich, ND, USA"]),
    ]

    def test_a_lone_suggestion_naming_somewhere_else_is_left_for_the_person(self):
        for target, opts in self.NEVER:
            with self.subTest(target=target, opts=opts):
                self.assertIsNone(location.pick(opts, target)[0])

    def test_a_lone_suggestion_with_a_region_or_country_hit_or_nothing_else_is_taken(self):
        for target, opts in [(t("Sydney", "New South Wales", "Australia"), ["Sydney, Australia"]),
                             (t("Pune", "Maharashtra", "India"), ["Pune"]),
                             (t("Hyderabad", "", "India"), ["Hyderabad, TS"]),
                             (t("Birmingham", "", "United Kingdom"), ["Birmingham, West Midlands"]),
                             (t("Birmingham", "England", "United Kingdom"), ["Birmingham, West Midlands"])]:
            with self.subTest(target=target):
                self.assertEqual(location.pick(opts, target)[0], opts[0])


class SeveralSuggestions(unittest.TestCase):
    def test_parenthetical_qualifiers_tell_two_towns_apart(self):
        opts = ["Frankfurt am Main, Hessen, Germany", "Frankfurt (Oder), Brandenburg, Germany"]
        self.assertNotEqual(location.pick(opts, t("Frankfurt", "Hesse", "Germany"))[0], opts[1])
        self.assertNotEqual(location.pick(["Frankfurt am Main, Germany", "Frankfurt (Oder), Germany"],
                                          t("Frankfurt", "", "Germany"))[0], "Frankfurt (Oder), Germany")

    def test_german_states_by_english_name_german_name_and_code(self):
        self.assertEqual(location.pick(["München, Bayern, Deutschland", "Munich, ND, USA"], t("Munich", "Bavaria", "Germany"))[0],
                         "München, Bayern, Deutschland")
        self.assertEqual(location.pick(["Berlin, BE", "Berlin, NH"], t("Berlin", "", "Germany"))[0], "Berlin, BE")
        self.assertEqual(places.region_id("Hesse", "germany"), places.region_id("Hessen", "germany"))
        self.assertEqual(places.region_id("HE", "germany"), places.region_id("Hesse", "germany"))
        self.assertIsNotNone(places.region_id("Baden-Württemberg", "germany"))
        self.assertEqual(location.score("Frankfurt, Brandenburg", t("Frankfurt", "Hesse", "Germany")), 0.0)

    def test_uk_nations_and_counties(self):
        self.assertEqual(location.pick(["Perth, WA", "Perth, Perth and Kinross"], t("Perth", "Scotland", "United Kingdom"))[0],
                         "Perth, Perth and Kinross")
        self.assertEqual(location.pick(["Birmingham, AL", "Birmingham, West Midlands"], t("Birmingham", "", "United Kingdom"))[0],
                         "Birmingham, West Midlands")
        self.assertEqual(location.score("Newcastle, Tyne and Wear", t("Newcastle", "", "Australia")), 0.0)
        self.assertGreater(location.score("London, England", t("London", "", "United Kingdom")), 0.6)

    def test_iso_codes_of_other_countries_are_foreign(self):
        self.assertEqual(location.pick(["Hyderabad, Telangana, IN", "Hyderabad, Sindh, PK"], t("Hyderabad", "", "India"))[0],
                         "Hyderabad, Telangana, IN")
        self.assertEqual(location.score("Toronto, ON, CA", t("Toronto", "Ontario", "Canada")), 1.0)
        self.assertEqual(location.score("Toronto, ON, CA", t("Toronto", "", "Canada")), 0.8)


if __name__ == "__main__":
    unittest.main()
