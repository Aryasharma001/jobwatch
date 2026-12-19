"""Remembered location picks (answers place_choices) on the Profile page: listed in Remembered answers, each with Forget
(POST /answers/places/<i>/delete, CSRF checked). Fictional data only."""
from __future__ import annotations

import unittest
from unittest import mock

from jobwatch.web import app as webapp
from jobwatch.web.ui.context import Ctx
from jobwatch.web.views import profile as view
from jobwatch.web.views._profile_fields import AnswersForm, ProfileForm

from tests.web.helpers import WebBase
from tests.web.ui.lint import assert_clean_page, assert_no_injection, hostile

LABELS = {"fintech": "Fintech"}
PLACES = [{"host": "jobs.example.com", "query": "Springfield", "option": "Springfield, MO, USA"},
          {"host": "boards.example.com", "query": "Shelbyville", "option": "Shelbyville, IN, USA", "learned": "2026-12-13"}]


class PlacesView(unittest.TestCase):
    def test_hostile_place_choices_are_escaped(self):
        bad = hostile("p")
        vm = view.ProfileVM(form=ProfileForm(), answers=AnswersForm(),
                            places=view.places_from([{"host": bad, "query": bad, "option": bad}, "junk"]))
        html = view.render(Ctx(token="t"), vm)
        assert_clean_page(html)
        assert_no_injection(html)
        self.assertIn('action="/answers/places/0/delete"', html)
        self.assertNotIn("/answers/places/1/delete", html)

    def test_places_alone_replace_the_empty_state(self):
        html = view.render(Ctx(), view.ProfileVM(form=ProfileForm(), answers=AnswersForm(), places=view.places_from(PLACES)))
        self.assertNotIn("No remembered answers yet.", html)
        self.assertIn("Location picks (2)", html)


class RememberedPlaces(WebBase):
    def setUp(self):
        super().setUp()
        p = mock.patch.object(webapp, "domain_taxonomy", lambda: (tuple(LABELS), dict(LABELS)))
        p.start()
        self.addCleanup(p.stop)
        self.apply.answers["place_choices"] = [dict(c) for c in PLACES]

    def test_the_list_shows_each_pick_and_can_forget_one(self):
        body = self.get("/profile")[2]
        assert_clean_page(body)
        self.assertIn("Springfield, MO, USA", body)
        self.assertIn("boards.example.com", body)
        self.assertIn('action="/answers/places/1/delete"', body)
        s, h, _ = self.post("/answers/places/1/delete", {"host": "boards.example.com", "query": "Shelbyville",
                                                         "next": "/profile#rules"})
        self.assertEqual((s, h["Location"]), (303, "/profile#rules"))
        self.assertEqual([c["query"] for c in self.apply.answers["place_choices"]], ["Springfield"])
        self.assertEqual(self.app._flash[1], "ok")

    def test_a_stale_forget_removes_nothing(self):
        self.post("/answers/places/0/delete", {"host": "boards.example.com", "query": "Shelbyville"})
        self.assertEqual(len(self.apply.answers["place_choices"]), 2)
        self.assertEqual(self.app._flash[1], "info")
        self.post("/answers/places/9/delete", {"host": "jobs.example.com", "query": "Springfield"})
        self.assertEqual(len(self.apply.answers["place_choices"]), 2)

    def test_requires_csrf(self):
        s = self.post("/answers/places/0/delete", {"host": "jobs.example.com", "query": "Springfield"}, token=False)[0]
        self.assertEqual(s, 403)
        self.assertEqual(len(self.apply.answers["place_choices"]), 2)


if __name__ == "__main__":
    unittest.main()
