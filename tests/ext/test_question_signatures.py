"""ext.questions.signature is remembered per wording, kind, choices and company, and gives what the uncached work gives."""
import unittest

from jobwatch.ext import questions as q

CASES = [
    ({"label": "Notice period", "kind": "text"}, "Acme Corp"),
    ({"label": "Years of experience with Kafka", "kind": "text"}, "Globex"),
    ({"label": "Are you legally authorized to work in the United States?", "kind": "select", "options": ["Yes", "No"]},
     "Initech"),
    ({"label": "Why do you want to work at Acme Corp?", "kind": "textarea"}, "Acme Corp"),
    ({"label": "If yes, please explain", "kind": "text"}, "Globex"),
    ({"label": "Gender", "kind": "select", "options": ["Male", "Female", "Decline to self-identify"]}, "Initech"),
    ({"label": "I agree to the privacy notice", "kind": "checkbox"}, "Acme Corp"),
    ({"label": "Expected salary", "kind": "text"}, "Globex"),
    ({"label": "", "kind": "text"}, "Globex"),
    ({"label": None, "kind": ""}, ""),
]


class SignatureMemo(unittest.TestCase):
    def setUp(self):
        q._SIGNATURES.clear()

    def test_the_remembered_signature_is_the_uncached_one(self):
        for question, company in CASES:
            want = q._signature(question, company)
            self.assertEqual(q.signature(question, company), want, question)
            self.assertEqual(q.signature(question, company), want, question)

    def test_company_and_choices_are_part_of_the_key(self):
        why = {"label": "Why do you want to work at Acme Corp?", "kind": "textarea"}
        self.assertIsNone(q.signature(why, "Acme Corp"))
        self.assertEqual(q.signature(why, "Globex"), q._signature(why, "Globex"))
        yes_no = {"label": "Do you have a driving licence?", "kind": "select", "options": ["Yes", "No"]}
        other = dict(yes_no, options=["Yes", "No", "In progress"])
        self.assertNotEqual(q.signature(yes_no, "Initech"), q.signature(other, "Initech"))

    def test_the_memo_stays_bounded(self):
        old = q._SIGNATURES_MAX
        q._SIGNATURES_MAX = 5
        try:
            for i in range(12):
                q.signature({"label": "Custom question %d" % i, "kind": "text"}, "Acme Corp")
                self.assertLessEqual(len(q._SIGNATURES), 5)
        finally:
            q._SIGNATURES_MAX = old


if __name__ == "__main__":
    unittest.main()
