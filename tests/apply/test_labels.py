"""Question text for fields without a label (apply/labels.py): name/id tokens, frequent-token stripping, example placeholders
and the rationalise step."""
from __future__ import annotations

import unittest

from jobwatch.apply import labels


class Tokens(unittest.TestCase):
    def test_split_camel_case_separators_and_brackets(self):
        self.assertEqual(labels.split_name("candidateFirstName"), ["candidate", "first", "name"])
        self.assertEqual(labels.split_name("job_application[answers_attributes][0][text_value]"),
                         ["job", "application", "answers", "attributes", "text", "value"])
        self.assertEqual(labels.split_name("postal-code"), ["postal", "code"])
        self.assertEqual(labels.split_name("fname"), ["first", "name"])
        self.assertEqual(labels.split_name("lname"), ["last", "name"])
        self.assertEqual(labels.split_name("URLField"), ["url", "field"])

    def test_tokens_most_fields_share_are_dropped(self):
        names = ["applicant.firstName", "applicant.lastName", "applicant.email", "applicant.phone", "applicant.city"]
        common = labels.common_tokens(names)
        self.assertEqual(common, {"applicant"})
        self.assertEqual(labels.from_name("applicant.firstName", common), "first name")
        self.assertEqual(labels.from_name("applicant.city", common), "city")

    def test_small_forms_keep_every_token(self):
        self.assertEqual(labels.common_tokens(["applicant.email", "applicant.phone"]), set())

    def test_nothing_left_is_empty(self):
        self.assertEqual(labels.from_name("field_12", set()), "")
        self.assertEqual(labels.from_name("applicant", {"applicant"}), "")


class Placeholders(unittest.TestCase):
    def test_examples_are_not_questions(self):
        for p in ("e.g. Acme Corp", "eg: 5 years", "For example, Python", "Ex: London", "test@example.com",
                  "https://example.com/in/you", "+1 555 0100"):
            with self.subTest(p=p):
                self.assertTrue(labels.example_placeholder(p))
        for p in ("First name", "Your current city", "LinkedIn profile URL"):
            with self.subTest(p=p):
                self.assertFalse(labels.example_placeholder(p))


class Rationalise(unittest.TestCase):
    def f(self, label, kind="text", weak=False, **sig):
        s = {"placeholder": "", "name": "", "id": "", "autocomplete": ""}
        s.update(sig)
        return {"label": label, "kind": kind, "weak": weak, "signals": s}

    def test_an_unlabelled_select_after_the_city_is_the_region(self):
        fds = [self.f("City"), self.f("", kind="select", weak=True), self.f("Email")]
        labels.rationalise(fds)
        self.assertEqual(fds[1]["label"], "State / Province")

    def test_a_labelled_select_after_the_city_is_left_alone(self):
        fds = [self.f("City"), self.f("Preferred office", kind="select")]
        labels.rationalise(fds)
        self.assertEqual(fds[1]["label"], "Preferred office")

    def test_two_fields_called_name_become_first_and_last_from_their_signals(self):
        fds = [self.f("Name", placeholder="First"), self.f("Name", placeholder="Last")]
        labels.rationalise(fds)
        self.assertEqual([x["label"] for x in fds], ["First name", "Last name"])
        fds = [self.f("Name", name="given_name"), self.f("Name", autocomplete="family-name")]
        labels.rationalise(fds)
        self.assertEqual([x["label"] for x in fds], ["First name", "Last name"])

    def test_two_name_fields_without_signals_stay_as_they_are(self):
        fds = [self.f("Name"), self.f("Name")]
        labels.rationalise(fds)
        self.assertEqual([x["label"] for x in fds], ["Name", "Name"])


class RunnerControlLabel(unittest.TestCase):
    def test_placeholder_then_name_words(self):
        from jobwatch.apply import runner

        class El:
            def __init__(self, **a):
                self.a = a

            def get_attribute(self, k, timeout=None):
                return self.a.get(k)

        class Page:
            def locator(self, sel):
                raise AssertionError("no label lookup without an id")

        self.assertEqual(runner._control_label(Page(), El(placeholder="Your city", name="x")), "Your city")
        self.assertEqual(runner._control_label(Page(), El(placeholder="e.g. Acme Corp", name="currentCompany")), "current company")
        self.assertEqual(runner._control_label(Page(), El(name="q_1")), "q_1")


if __name__ == "__main__":
    unittest.main()
