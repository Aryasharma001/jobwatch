from __future__ import annotations

import re
import unittest
from pathlib import Path

from jobwatch.apply import synonyms
from jobwatch.apply.resolver import pick_option, resolve
from jobwatch.apply.synonyms import crosses, pick_synonym
from tests.apply.test_resolver import Q

OPTIONS_JS = Path(__file__).resolve().parents[2] / "extension" / "src" / "shared" / "options.js"


class PickSynonymTests(unittest.TestCase):
    def test_short_and_formal_country_names(self):
        self.assertEqual(pick_synonym("USA", ["Canada", "United States of America", "United States Minor Outlying Islands"]),
                         "United States of America")
        self.assertEqual(pick_synonym("UK", ["Ukraine", "United Kingdom"]), "United Kingdom")
        self.assertEqual(pick_synonym("South Korea", ["Korea, Democratic People's Republic of", "Korea, Republic of"]), "Korea, Republic of")
        self.assertEqual(pick_synonym("Turkey", ["Turkmenistan", "Türkiye"]), "Türkiye")
        self.assertEqual(pick_synonym("Czech Republic", ["Czechia", "Slovakia"]), "Czechia")
        self.assertEqual(pick_synonym("United States", ["United States of America (+1)"]), "United States of America (+1)")

    def test_unknown_or_ambiguous_gives_none(self):
        self.assertIsNone(pick_synonym("Korea", ["North Korea", "South Korea"]))
        self.assertIsNone(pick_synonym("Congo", ["Republic of the Congo", "Democratic Republic of the Congo"]))
        self.assertIsNone(pick_synonym("Remote", ["Work from home", "Onsite"]))
        self.assertIsNone(pick_synonym("Male", ["Man", "Woman"]))
        self.assertIsNone(pick_synonym("United States", ["USA", "United States of America"]))

    def test_decline_family_only_for_decline_values(self):
        opts = ["Male", "Female", "I don't wish to answer"]
        self.assertEqual(pick_synonym("Prefer not to say", opts), "I don't wish to answer")
        self.assertIsNone(pick_synonym("Male (he/him)", opts))
        self.assertIsNone(pick_synonym("Prefer not to say", ["I don't wish to answer", "Decline to self-identify"]))
        self.assertIsNone(pick_synonym("Prefer not to say", ["Yes", "No"]))
        self.assertIsNone(pick_synonym("Decline", ["Accept", "Prefer not to say"]))                # declining what? a human decides
        self.assertIsNone(pick_synonym("Prefer not to say", ["I do not want to receive text messages", "Yes"]))

    def test_crosses(self):
        self.assertTrue(crosses("Guinea", "Papua New Guinea"))
        self.assertTrue(crosses("Sudan", "South Sudan"))
        self.assertTrue(crosses("Other", "Other (prefer not to say)"))
        self.assertFalse(crosses("United States", "United States of America"))
        self.assertFalse(crosses("LinkedIn", "LinkedIn Jobs"))

    def test_extension_mirror_has_the_same_groups(self):
        src = OPTIONS_JS.read_text(encoding="utf-8")
        body = re.search(r"const GROUPS = \[(.*?)\];", src, re.S).group(1)
        self.assertEqual(tuple(re.findall(r'"([^"]*)"', body)), synonyms.GROUPS)
        self.assertIn(f"/{synonyms.DECLINE_RE.pattern}/", src)


class PickOptionSynonymTierTests(unittest.TestCase):
    def test_synonym_tier_sits_after_exact_and_before_prefix(self):
        self.assertEqual(pick_option("India", ["India", "British Indian Ocean Territory"]), "India")
        self.assertEqual(pick_option("United States", ["United States Minor Outlying Islands", "United States of America"]),
                         "United States of America")
        self.assertEqual(pick_option("US", ["Canada", "United States"]), "United States")
        self.assertEqual(pick_option("Bengaluru", ["Bengaluru, Karnataka", "Pune"]), "Bengaluru, Karnataka")

    def test_prefix_and_containment_never_cross_countries(self):
        self.assertIsNone(pick_option("Guinea", ["Guinea-Bissau", "Gabon"]))
        self.assertIsNone(pick_option("Sudan", ["South Sudan", "Chad"]))
        self.assertIsNone(pick_option("Korea", ["North Korea", "South Korea"]))
        self.assertIsNone(pick_option("Congo", ["Congo (Kinshasa)", "Gabon"]))
        self.assertIsNone(pick_option("Ireland", ["Northern Ireland", "Iceland"]))

    def test_decline_and_non_decline_never_mix(self):
        self.assertIsNone(pick_option("Other", ["Other (prefer not to say)", "Something else"]))
        self.assertEqual(pick_option("Prefer not to say", ["Yes", "No", "Decline to answer"]), "Decline to answer")
        self.assertIsNone(pick_option("Prefer not to say", ["Yes", "No"]))

    def test_eeo_question_stays_decline_only(self):
        q = Q("What is your gender?", kind="select", options=["Male", "Female", "I don't wish to answer"])
        fill = resolve(q, {"profile": {"gender": "Male"}, "rules": [{"match": "gender", "answer": "Male"}]})
        self.assertEqual(fill.value, "I don't wish to answer")
        self.assertIsNone(resolve(Q("What is your gender?", kind="select", options=["Male", "Female"]), {"profile": {"gender": "Male"}}))


if __name__ == "__main__":
    unittest.main()
