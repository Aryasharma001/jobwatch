from __future__ import annotations

import unittest
from unittest import mock

from jobwatch.apply import forms
from jobwatch.models import Job
from tests.apply._common import load_fixture


class GreenhouseParseTests(unittest.TestCase):
    def setUp(self):
        self.qs = {q.label: q for q in forms.parse_greenhouse(load_fixture("greenhouse_questions.json"))}

    def test_kinds_and_names(self):
        self.assertEqual(self.qs["First Name"].kind, "text")
        self.assertEqual(self.qs["First Name"].name, "first_name")
        self.assertEqual(self.qs["Resume/CV"].kind, "file")          # the file field wins over the pasted-text field
        self.assertEqual(self.qs["Resume/CV"].name, "resume")
        self.assertEqual(self.qs["Achievements you are proud of"].kind, "textarea")
        self.assertEqual(self.qs["Are you subject to any of the following sanctions or restrictions?"].kind, "multiselect")

    def test_options_keep_long_labels(self):
        q = self.qs["Do you currently or have you previously worked for Acme Corp?"]
        self.assertEqual(q.kind, "select")
        self.assertTrue(q.options[2].startswith("I have never been employed by Acme Corp"))

    def test_hidden_fields_dropped_and_location_included(self):
        self.assertIn("Location (City)", self.qs)
        hidden = [q for q in forms.parse_greenhouse(load_fixture("greenhouse_questions.json")) if q.ftype == "input_hidden"]
        self.assertEqual(hidden, [])

    def test_only_required_compliance_questions_are_kept(self):
        self.assertNotIn("Gender", self.qs)
        self.assertIn("Veteran Status", self.qs)


class AshbyParseTests(unittest.TestCase):
    def setUp(self):
        self.qs = {q.label: q for q in forms.parse_ashby(load_fixture("ashby_job_posting.json"))}

    def test_kinds(self):
        self.assertEqual(self.qs["Name"].name, "_systemfield_name")
        self.assertEqual(self.qs["Location"].kind, "text")
        self.assertEqual(self.qs["Resume"].kind, "file")
        self.assertEqual(self.qs["Are you legally authorized to work in India?"].kind, "bool")
        self.assertEqual(self.qs["Notice period"].kind, "select")
        self.assertEqual(self.qs["Notice period"].options[2], "1 month")
        self.assertEqual(self.qs["Why do you want to work at Acme Corp?"].kind, "textarea")
        self.assertEqual(self.qs["Which of these have you worked with?"].kind, "multiselect")

    def test_null_field_entries_ignored(self):
        self.assertEqual(len(self.qs), 15)

    def test_closed_job_raises(self):
        with self.assertRaises(RuntimeError):
            forms.parse_ashby({"data": {"jobPosting": None}})


class ReadFormTests(unittest.TestCase):
    def test_greenhouse_url_and_dict_rows(self):
        with mock.patch.object(forms.net, "get_json", return_value=load_fixture("greenhouse_questions.json")) as g:
            qs = forms.read_form(Job(source="greenhouse", company="Acme Corp", token="acme", id="4000001", title="x"))
            self.assertEqual(g.call_args[0][0], "https://boards-api.greenhouse.io/v1/boards/acme/jobs/4000001?questions=true")
            self.assertTrue(qs)
            forms.read_form({"source": "greenhouse", "token": "acme", "id": 17, "job_id": "4000002"})   # Store row: id = DB row id
            self.assertIn("/jobs/4000002?", g.call_args[0][0])

    def test_ashby_posts_graphql(self):
        with mock.patch.object(forms.net, "post_json", return_value=load_fixture("ashby_job_posting.json")) as p:
            forms.read_form(Job(source="ashby", company="Acme Corp", token="acme", id="abc", title="x"))
            payload = p.call_args[0][1]
            self.assertEqual(payload["variables"], {"o": "acme", "i": "abc"})

    def test_other_sources_rejected(self):
        with mock.patch.object(forms.net, "get_json", side_effect=AssertionError("no network")), \
                mock.patch.object(forms.net, "http_get", side_effect=AssertionError("no network")):
            with self.assertRaises(ValueError):
                forms.read_form(Job(source="smartrecruiters", company="Acme Corp", token="acme", id="1", title="x"))

    def test_apply_url(self):
        self.assertEqual(forms.apply_url(Job(source="greenhouse", company="A", token="acme", id="9", title="t")),
                         "https://job-boards.greenhouse.io/acme/jobs/9")
        self.assertEqual(forms.apply_url({"source": "ashby", "token": "acme", "job_id": "u-1"}),
                         "https://jobs.ashbyhq.com/acme/u-1/application")
        self.assertEqual(forms.apply_url(Job(source="lever", company="A", token="a", id="1", title="t")), "https://jobs.lever.co/a/1/apply")
        self.assertEqual(forms.apply_url(Job(source="smartrecruiters", company="A", token="a", id="1", title="t")), "")


if __name__ == "__main__":
    unittest.main()
