"""Location type-ahead: queries, scoring, the unique-winner rule, remembered picks, and the runner filling it (fake page)."""
from __future__ import annotations

import json
import unittest
from unittest import mock

from jobwatch.apply import answers as answers_mod
from jobwatch.apply import location, resolver, runner
from jobwatch.apply.resolver import Fill
from tests.apply._common import HomeTestCase
from tests.apply.fakes import FakeClock, FakePage

BLR = {"city": "Bengaluru", "region": "Karnataka", "country": "India"}


def t(city, country, region=""):
    return {"city": city, "country": country, "region": region}


class Queries(unittest.TestCase):
    def test_city_first_then_with_region_then_with_country(self):
        self.assertEqual(location.queries(t("Pune", "India", "Maharashtra")), ["Pune", "Pune, Maharashtra", "Pune, India"])
        self.assertEqual(location.queries(t("Pune", "India")), ["Pune", "Pune, India"])
        self.assertEqual(location.queries(BLR), ["Bengaluru", "Bangalore", "Bengaluru, Karnataka", "Bangalore, Karnataka",
                                                 "Bengaluru, India", "Bangalore, India"])
        self.assertEqual(location.queries(t("Springfield", "United States", "IL")),
                         ["Springfield", "Springfield, Illinois", "Springfield, United States"])
        self.assertEqual(location.queries(t("", "India")), [])

    def test_target_needs_city_and_country(self):
        self.assertEqual(location.target({"city": " Bengaluru ", "country": "India", "region": ""}), t("Bengaluru", "India"))
        self.assertIsNone(location.target({"city": "Bengaluru", "country": ""}))
        self.assertIsNone(location.target({"city": "", "country": "India"}))


class Pick(unittest.TestCase):
    def test_the_city_itself_beats_a_town_that_starts_with_it(self):
        self.assertEqual(location.pick(["Bengaluru Rural, Karnataka, India", "Bengaluru, Karnataka, India"], BLR),
                         ("Bengaluru, Karnataka, India", ""))

    def test_several_towns_of_one_name_need_the_region(self):
        opts = ["Springfield, IL, USA", "Springfield, MO, USA", "Springfield, MA, USA"]
        self.assertEqual(location.pick(opts, t("Springfield", "United States")), (None, location.AMBIGUOUS_NO_REGION))
        self.assertEqual(location.pick(opts, t("Springfield", "United States", "Illinois"))[0], "Springfield, IL, USA")
        self.assertEqual(location.pick(opts, t("Springfield", "USA", "MO"))[0], "Springfield, MO, USA")

    def test_region_by_full_name(self):
        opts = ["Portland, Oregon, United States", "Portland, Maine, United States"]
        self.assertEqual(location.pick(opts, t("Portland", "United States", "OR"))[0], "Portland, Oregon, United States")

    def test_country_decides_between_countries(self):
        opts = ["London, England, United Kingdom", "London, Ontario, Canada"]
        self.assertEqual(location.pick(opts, t("London", "United Kingdom"))[0], "London, England, United Kingdom")
        self.assertEqual(location.pick(opts, t("London", "Canada"))[0], "London, Ontario, Canada")
        opts = ["Paris, Texas, United States", "Paris, Ile-de-France, France"]
        self.assertEqual(location.pick(opts, t("Paris", "France"))[0], "Paris, Ile-de-France, France")

    def test_a_state_that_is_also_a_country(self):
        opts = ["Atlanta, Georgia, United States", "Atlanta, Texas, United States"]
        self.assertEqual(location.pick(opts, t("Atlanta", "United States", "GA"))[0], "Atlanta, Georgia, United States")
        self.assertEqual(location.pick(["Tbilisi, Georgia"], t("Tbilisi", "Georgia"))[0], "Tbilisi, Georgia")

    def test_two_left_with_the_region_is_still_no_pick(self):
        opts = ["Springfield, Sangamon County, IL, USA", "Springfield, Clark County, IL, USA"]
        self.assertEqual(location.pick(opts, t("Springfield", "United States", "IL")), (None, location.AMBIGUOUS))

    def test_two_ways_of_writing_the_same_place_are_not_a_tie(self):
        opts = ["Springfield, Illinois, United States", "Springfield, IL, USA"]
        self.assertEqual(location.pick(opts, t("Springfield", "United States", "IL")), ("Springfield, IL, USA", ""))

    def test_never_another_city_or_a_conflicting_region(self):
        self.assertEqual(location.pick(["Mumbai, Maharashtra, India"], BLR), (None, location.NO_MATCH))
        self.assertEqual(location.pick(["Bengaluru, Tamil Nadu, India"], BLR), (None, location.NO_MATCH))
        self.assertEqual(location.pick(["Bengaluru, Karnataka, India"], t("Bengaluru", "United States")), (None, location.NO_MATCH))
        self.assertEqual(location.pick(["London, Canada"], t("London", "United Kingdom")), (None, location.NO_MATCH))

    def test_a_state_code_of_another_country_is_another_place(self):
        uk = t("London", "United Kingdom")
        self.assertEqual(location.pick(["London, ON"], uk), (None, location.NO_MATCH))
        self.assertEqual(location.pick(["London, ON", "London, Greater London, England"], uk)[0], "London, Greater London, England")
        self.assertEqual(location.pick(["Cambridge, MA", "Cambridge, Cambridgeshire, England"], t("Cambridge", "United Kingdom"))[0],
                         "Cambridge, Cambridgeshire, England")
        self.assertEqual(location.pick(["Hyderabad, Pakistan", "Hyderabad, Telangana, IN"], t("Hyderabad", "India"))[0],
                         "Hyderabad, Telangana, IN")
        self.assertEqual(location.pick(["Portland, OR"], t("Portland", "United States"))[0], "Portland, OR")

    def test_a_bare_city_is_taken_only_when_it_is_the_only_one(self):
        self.assertEqual(location.pick(["Bengaluru"], BLR)[0], "Bengaluru")
        self.assertIsNone(location.pick(["Bengaluru", "Bengaluru (Bangalore)"], BLR)[0])

    def test_another_name_for_the_city(self):
        self.assertEqual(location.pick(["Bangalore, Karnataka, India", "Mysore, Karnataka, India"], BLR)[0],
                         "Bangalore, Karnataka, India")

    def test_a_remembered_pick_is_reused_when_offered(self):
        opts = ["Springfield, IL, USA", "Springfield, MO, USA"]
        self.assertEqual(location.pick(opts, t("Springfield", "United States"), remembered="Springfield, MO, USA")[0],
                         "Springfield, MO, USA")
        self.assertEqual(location.pick(opts, t("Springfield", "United States"), remembered="Springfield, OR, USA"),
                         (None, location.AMBIGUOUS_NO_REGION))


class RememberedPlaces(HomeTestCase):
    def test_stored_under_its_own_key_replaced_and_forgotten(self):
        self.assertEqual(answers_mod.default_answers()["place_choices"], [])
        self.assertTrue(answers_mod.remember_place("jobs.example.com", "Springfield", "Springfield, MO, USA"))
        self.assertTrue(answers_mod.remember_place("jobs.example.com", "Springfield", "Springfield, IL, USA"))
        a = answers_mod.load_answers()
        self.assertEqual(len(a["place_choices"]), 1)
        self.assertEqual(answers_mod.remembered_place(a, "JOBS.example.com", "springfield"), "Springfield, IL, USA")
        self.assertEqual(answers_mod.remembered_place(a, "other.example.com", "Springfield"), "")
        self.assertIn("Springfield, IL, USA", answers_mod.place_choice_label(a["place_choices"][0]))
        self.assertFalse(answers_mod.forget_place(0, "other.example.com", "Springfield"))
        self.assertTrue(answers_mod.forget_place(0, "jobs.example.com", "Springfield"))
        self.assertEqual(answers_mod.load_answers()["place_choices"], [])

    def test_bad_entries_are_refused(self):
        self.assertFalse(answers_mod.remember_place("", "Springfield", "x"))
        self.assertFalse(answers_mod.remember_place("jobs.example.com", "", "x"))
        self.assertFalse(answers_mod.remember_place("jobs.example.com", "Springfield", ""))

    def test_an_older_file_gains_the_key(self):
        from jobwatch import paths
        paths.answers_path().write_text(json.dumps({"first_name": "Test"}), encoding="utf-8")
        self.assertEqual(answers_mod.load_answers()["place_choices"], [])


class ResolverContext(HomeTestCase):
    def test_a_city_text_fill_carries_the_place(self):
        f = resolver.resolve({"label": "Location (City)", "kind": "text", "required": True}, self.answers(region="Karnataka"))
        self.assertEqual(f.context, BLR)
        f = resolver.resolve({"label": "Email", "kind": "text", "required": True}, self.answers())
        self.assertEqual(f.context, {})


class RunnerPlaces(HomeTestCase):
    def setUp(self):
        super().setUp()
        self.clock = FakeClock()
        self.page = FakePage("greenhouse_form.html", self.clock)
        p = mock.patch.object(runner, "time", self.clock)
        p.start()
        self.addCleanup(p.stop)
        self.box = self.page.by_id("candidate-location")

    def offer(self, names):
        self.box.attrs["data-suggestions"] = json.dumps(names)

    def fill(self, ctx, **kw):
        f = Fill(label="Location (City)", kind="text", name="x", value=ctx["city"], how="profile: city", required=True,
                 context=dict(ctx), **kw)
        return runner.fill_one(self.page, f), f

    def test_unique_winner_is_clicked_and_shown(self):
        self.page.suggest_delay = 3
        self.offer(["Bengaluru Rural, Karnataka, India", "Bengaluru, Karnataka, India"])
        note, f = self.fill(BLR)
        self.assertEqual((note, self.box.value), ("", "Bengaluru, Karnataka, India"))
        self.assertEqual(f.context.get("chosen"), {"Bengaluru": "Bengaluru, Karnataka, India"})

    def test_ambiguous_city_retries_with_the_region(self):
        self.offer(["Springfield, Sangamon County, IL, USA", "Springfield, Clark County, IL, USA", "Springfield, MO, USA",
                    "Springfield, Illinois"])
        note, f = self.fill(t("Springfield", "United States", "Illinois"))
        self.assertEqual(self.box.value, "Springfield, Illinois")

    def test_still_ambiguous_raises_naming_the_reason_and_never_takes_the_first(self):
        self.offer(["Springfield, IL, USA", "Springfield, MO, USA"])
        with self.assertRaisesRegex(runner.FillError, "several places match"):
            self.fill(t("Springfield", "United States"))
        self.assertNotIn(self.box.value, ("Springfield, IL, USA", "Springfield, MO, USA"))

    def test_remembered_pick_for_this_site_is_used(self):
        self.offer(["Springfield, IL, USA", "Springfield, MO, USA"])
        ctx = dict(t("Springfield", "United States"), remembered={"Springfield": "Springfield, MO, USA"})
        note, f = self.fill(ctx)
        self.assertEqual(self.box.value, "Springfield, MO, USA")
        self.assertNotIn("chosen", f.context)

    def test_typing_is_key_by_key(self):
        self.offer(["Bengaluru, Karnataka, India"])
        with mock.patch.object(type(self.page.locator("#x")), "press_sequentially", autospec=True,
                               side_effect=lambda loc, text, **kw: self.page.keyboard.type(text)) as typed:
            self.fill(BLR)
        self.assertEqual(typed.call_args_list[0].args[1], "Bengaluru")

    def test_unattended_run_parks_an_ambiguous_city_naming_the_field(self):
        from jobwatch.apply.forms import Question
        from tests.apply.fakes import FakePlaywright
        self.offer(["Springfield, IL, USA", "Springfield, MO, USA"])
        self.page.url = "https://job-boards.greenhouse.io/acme/jobs/1"          # where the runner opens this job
        qs = [Question("Location (City)", True, "text", "job_application[location]")]
        a = self.answers(city="Springfield", country="United States")
        with mock.patch.object(resolver, "read_form", return_value=qs), \
                mock.patch.object(runner, "_load_playwright", return_value=FakePlaywright(self.page)), \
                mock.patch.object(runner, "SETTLE_MS", 1), mock.patch.object(runner, "UPLOAD_SETTLE_MS", 1):
            status, note = runner.run_apply({"source": "greenhouse", "token": "acme", "id": "1"}, a, auto_submit=True,
                                            unattended=True, headless=True)
        self.assertEqual(status, "NEEDS_HUMAN")
        self.assertIn("Location (City)", note)
        self.assertIn("several places match your city", note)
        self.assertEqual(self.page.submits, 0)

    def test_a_scored_pick_among_several_is_remembered_for_the_site(self):
        from jobwatch.apply.forms import Question
        from tests.apply.fakes import FakePlaywright
        self.offer(["Springfield, IL, USA", "Springfield, MO, USA"])
        self.page.url = "https://job-boards.greenhouse.io/acme/jobs/1"          # where the runner opens this job
        qs = [Question("Location (City)", True, "text", "job_application[location]")]
        a = self.answers(city="Springfield", country="United States", region="MO")
        with mock.patch.object(resolver, "read_form", return_value=qs), \
                mock.patch.object(runner, "_load_playwright", return_value=FakePlaywright(self.page)), \
                mock.patch.object(runner, "SETTLE_MS", 1), mock.patch.object(runner, "UPLOAD_SETTLE_MS", 1):
            runner.run_apply({"source": "greenhouse", "token": "acme", "id": "1"}, a, auto_submit=False, unattended=True,
                             headless=True)
        host = runner._hostname(self.page.url)
        self.assertEqual(answers_mod.remembered_place(answers_mod.load_answers(), host, "Springfield"), "Springfield, MO, USA")


if __name__ == "__main__":
    unittest.main()
