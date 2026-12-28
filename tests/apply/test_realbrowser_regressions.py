"""Regressions found by the local-fixture end-to-end runs of the runner (yes/no wording, remembered places, react-select location).
Browser-free: fake pages only."""
from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path

from jobwatch.apply import location, options, resolver, runner
from jobwatch.apply.answers import default_answers
from jobwatch.apply.forms import Question
from jobwatch.apply.resolver import Fill
from tests.apply.fakes import FakePage, parse_html

US = {"city": "Springfield", "region": "Illinois", "country": "United States"}
SPRINGFIELDS = ["Springfield, IL", "Springfield, MA", "Springfield, MO"]


def us_citizen(**over):
    a = default_answers()
    a.update(country="United States", work_status="United States: citizen", work_authorised_in="United States",
             authorized_to_work=True, needs_sponsorship=False)
    a.update(over)
    return a


class NoButLaterTests(unittest.TestCase):
    def test_a_no_with_a_but_is_mixed(self):
        for text in ("No, but I will in the future", "Not now, but in the future", "No, however I will need it later"):
            self.assertIsNone(options.polarity(text), text)
        self.assertEqual(options.polarity("No, never"), "no")
        self.assertEqual(options.polarity("Yes, but only remotely"), "yes")

    def test_never_needs_sponsorship_is_not_answered_with_later(self):
        self.assertEqual(options.pick_bool(False, ["Yes, I need it now", "No, but I will in the future"]), (None, 0.0))
        q = Question("Will you require sponsorship for this role?", True, "select", "q1", ["Yes, I need it now", "No, but I will in the future"])
        self.assertIsNone(resolver.resolve(q, us_citizen()))

    def test_the_plain_never_is_picked(self):
        q = Question("Will you require sponsorship to work in the US?", True, "select", "q2",
                     ["Yes, now", "Not now, but in the future", "No, never"])
        self.assertEqual(resolver.resolve(q, us_citizen()).option, "No, never")


class SponsorshipStatementTests(unittest.TestCase):
    OPTS = ["Yes, I will require sponsorship", "No, I do not require sponsorship", "Decline to answer"]

    def test_declared_status_answers_a_yes_no_list_worded_as_statements(self):
        q = Question("Will you now or in the future require sponsorship?", True, "select", "q3", self.OPTS)
        f = resolver.resolve(q, us_citizen(), job_country="us")      # a job in the profile country (no country is named)
        self.assertEqual(f.option, "No, I do not require sponsorship")
        self.assertGreaterEqual(f.confidence, options.HIGH)

    def test_needing_sponsorship_still_picks_the_yes(self):
        a = us_citizen(work_status="United States: no right to work yet", work_authorised_in="", needs_sponsorship_in="United States",
                       authorized_to_work=False, needs_sponsorship=True)
        q = Question("Will you now or in the future require sponsorship?", True, "select", "q3", self.OPTS)
        self.assertEqual(resolver.resolve(q, a, job_country="us").option, "Yes, I will require sponsorship")

    def test_a_status_list_without_the_users_status_is_still_left(self):
        q = Question("What is your work authorization status?", True, "select", "q4",
                     ["Permanent resident", "I will require sponsorship", "Other"])
        self.assertIsNone(resolver.resolve(q, us_citizen()))


class RememberedPlaceTests(unittest.TestCase):
    def test_a_pick_from_another_region_is_not_reused_after_a_move(self):
        moved = dict(US, region="Massachusetts")
        self.assertEqual(location.pick(SPRINGFIELDS, moved, "Springfield, IL"), ("Springfield, MA", ""))

    def test_a_pick_that_fits_the_profile_is_reused(self):
        self.assertEqual(location.pick(SPRINGFIELDS, dict(US, region=""), "Springfield, MO"), ("Springfield, MO", ""))
        self.assertEqual(location.pick(["Greater Springfield Area", "Springfield, IL"], US, "Greater Springfield Area"),
                         ("Greater Springfield Area", ""))


REACT_LOCATION = """<!doctype html><html><body><form id="application-form">
<div class="field select-shell" data-multi="false"><label for="candidate-location">Location (City)</label>
<div class="select__control"><div class="select__value-container">
<input id="candidate-location" class="select__input" role="combobox" aria-autocomplete="list" type="text"></div></div>
<input name="candidate-location" type="hidden" value="">
<div class="select__menu" role="listbox" hidden><div role="option">Springfield, IL</div><div role="option">Springfield, MA</div>
<div role="option">Springfield, MO</div><div role="option">Portland, OR</div></div></div>
<button type="submit">Submit application</button></form></body></html>"""


class ReactSelectLocationTests(unittest.TestCase):
    def page(self):
        d = tempfile.mkdtemp(prefix="jobwatch-test-")
        self.addCleanup(shutil.rmtree, d, True)
        p = Path(d) / "react_location.html"
        p.write_text(REACT_LOCATION, encoding="utf-8")
        page = FakePage("greenhouse_form.html")
        page.root = parse_html(p)
        return page

    def test_the_chosen_place_shown_beside_an_empty_input_counts_as_filled(self):
        page = self.page()
        f = Fill(label="Location (City)", kind="text", name="job_application[location]", value="Springfield", context=dict(US))
        self.assertEqual(runner.fill_one(page, f), "")
        self.assertEqual(page.shown_value("candidate-location"), "Springfield, IL")

    def test_a_typed_city_combobox_reads_back_the_shown_value(self):
        page = self.page()
        f = Fill(label="Location (City)", kind="text", name="job_application[location]", value="Springfield, MA")
        self.assertEqual(runner.fill_one(page, f), "")
        self.assertEqual(page.shown_value("candidate-location"), "Springfield, MA")


if __name__ == "__main__":
    unittest.main()
