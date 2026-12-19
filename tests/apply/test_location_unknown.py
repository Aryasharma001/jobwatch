"""location.pick with no region in the profile: a lone suggestion must name the profile's country or one of its known regions
(or nothing after the city); an unknown or foreign suffix is never the person's place. Long German town names such as
"Frankfurt am Main" are the profile's "Frankfurt" when the region and country agree; "Frankfurt (Oder)" never is."""
from __future__ import annotations

import unittest

from jobwatch.apply import location


def t(city, region, country):
    return {"city": city, "region": region, "country": country}


class NoRegion(unittest.TestCase):
    NEVER = [
        (t("Hyderabad", "", "India"), ["Hyderabad, Sindh"]),
        (t("Cambridge", "", "UK"), ["Cambridge, Waikato"]),
        (t("Hamilton", "", "Canada"), ["Hamilton, Waikato"]),
        (t("Hamilton", "", "Canada"), ["Hamilton, Bermuda"]),
        (t("Paris", "", "US"), ["Paris, Île-de-France"]),
        (t("Paris", "", "France"), ["Paris, Texas"]),
        (t("Kochi", "", "India"), ["Kochi, Kochi"]),
        (t("Perth", "", "Australia"), ["Perth, Perth and Kinross"]),
        (t("Frankfurt", "", "Germany"), ["Frankfurt (Oder), Brandenburg, Germany"]),
        (t("Frankfurt", "Hesse", "Germany"), ["Frankfurt am Main, Brandenburg, Germany"]),
    ]
    TAKEN = [
        (t("Hyderabad", "", "India"), ["Hyderabad, TS, IN"], "Hyderabad, TS, IN"),
        (t("Portland", "", "US"), ["Portland, Oregon"], "Portland, Oregon"),
        (t("Paris", "", "France"), ["Paris, Île-de-France, France"], "Paris, Île-de-France, France"),
        (t("Paris", "", "US"), ["Paris"], "Paris"),
        (t("Birmingham", "", "United Kingdom"), ["Birmingham, England, United Kingdom"], "Birmingham, England, United Kingdom"),
        (t("Frankfurt", "Hesse", "Germany"), ["Frankfurt am Main, Hessen, Germany", "Frankfurt (Oder), Brandenburg, Germany"],
         "Frankfurt am Main, Hessen, Germany"),
        (t("Frankfurt", "", "Germany"), ["Frankfurt am Main, Hessen, Germany", "Frankfurt (Oder), Brandenburg, Germany"],
         "Frankfurt am Main, Hessen, Germany"),
        (t("Frankfurt", "HE", "Germany"), ["Frankfurt am Main, HE, DE", "Frankfurt (Oder), BB, DE"], "Frankfurt am Main, HE, DE"),
        (t("Frankfurt", "Hessen", "DE"), ["Frankfurt a.M., Hessen"], "Frankfurt a.M., Hessen"),
        (t("Frankfurt am Main", "Hessen", "DE"), ["Frankfurt, Hesse, Germany"], "Frankfurt, Hesse, Germany"),
        (t("Halle", "Saxony-Anhalt", "Germany"), ["Halle, ST, Germany", "Halle, NW, Germany"], "Halle, ST, Germany"),
        (t("Munich", "Bavaria", "Germany"), ["München, Bayern, Deutschland"], "München, Bayern, Deutschland"),
    ]

    def test_an_unknown_or_foreign_suffix_is_never_taken(self):
        for target, opts in self.NEVER:
            with self.subTest(target=target, options=opts):
                self.assertIsNone(location.pick(opts, target)[0])

    def test_the_profile_country_or_its_known_region_is_taken(self):
        for target, opts, want in self.TAKEN:
            with self.subTest(target=target, options=opts):
                self.assertEqual(location.pick(opts, target), (want, ""))


if __name__ == "__main__":
    unittest.main()
