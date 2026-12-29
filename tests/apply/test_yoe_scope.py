"""The profile's years of experience answer only a plain question about the whole career: "how many years have you lived in
the US?" (round-5 review) and "how many years have you worked in Germany / remotely / as a team lead?" (round-6 review) must
not get the total years of experience; they wait for the person. The resolver's own rung, no AI rule involved."""
import unittest

from jobwatch.apply.forms import Question
from jobwatch.apply.resolver import resolve

from tests.apply._common import HomeTestCase

WORK = ("Years of experience", "Total years of work experience", "How many years of professional experience do you have?",
        "Years of relevant experience", "How many years have you been working?", "Total work experience (years)",
        "How many years of experience do you have?", "Total years of experience", "Years of professional experience",
        "Work experience (years)", "How many years of experience do you have in total?", "Overall years of experience",
        "Years of experience in total", "Experience in years", "How many years have you been working professionally?",
        "Total experience", "Work experience")
NOT_WORK = ("How many years have you lived in the US?", "How many years have you resided in Canada?",
            "How many years have you been a citizen?", "How many years have you held your visa?",
            "How many years have you been married?", "How many years have you lived in your current city?",
            "How many years have you lived at your current address?", "How many years have you had a green card?",
            "How many years have you stayed in India?", "How many years did you study?", "How many years old are you?",
            "How many years have you been a permanent resident?", "Years of residence in the UK",
            "How many years have you lived and worked in Germany?", "Years of experience living abroad",
            "How many years have you worked in Germany?", "How many years of work experience do you have outside India?",
            "How many years of experience do you have in the US?", "How many years have you been working remotely?",
            "Years of experience working remotely", "Years of remote work experience",
            "How many years of experience working abroad?", "Years of experience as a team lead",
            "How many years of management experience do you have?", "How many years of experience do you have in a startup?",
            "How many years of experience managing people?", "How many years of experience at your current employer?",
            "How many years of work experience in India?", "How many years of experience do you have in Europe?",
            "Years of work experience in the EU", "How many years of full-time work experience do you have?",
            "How many years of experience in fintech?", "Years of experience in a client-facing role",
            "How many years of experience with on-call work?", "Years of work experience post graduation",
            "How many years in IT?", "Years in the industry", "Years of exp", "How many years have you been a software engineer?",
            "Years of experience in software development", "How many years of night shift work experience?",
            "How many years of work experience on a visa?", "How many years have you worked part-time?",
            "How many years of freelance work?", "How many years of unpaid work?",
            "How many years of volunteer work experience?", "How many years of military service experience?",
            "How many years of teaching experience?", "How many years of research experience?",
            "Years of internship experience", "How many years of experience do you have with our company?",
            "How many years of experience in a similar role?", "How many years of experience in this field?",
            "How many years have you worked with children?", "How many years of experience in Big 4?",
            "How many years of experience do you have with Fortune 500 companies?",
            "How many years of work experience do you have after a career break?", "How many years since your last job?",
            "How many years of gap in your work experience?", "How many years of work experience in your home country?",
            "Years in software development", "Total years in the industry", "Years at current address",
            "Years at current company", "Years since graduation")


class YearsOfExperienceScope(HomeTestCase):
    def fill(self, label):
        return resolve(Question(label=label, required=True, kind="text"), {"yoe": 7, "rules": []}, "Acme Corp")

    def test_work_questions_get_the_years(self):
        for label in WORK:
            f = self.fill(label)
            self.assertIsNotNone(f, label)
            self.assertEqual(f.value, "7", label)

    def test_questions_about_anything_else_are_left_for_the_person(self):
        for label in NOT_WORK:
            self.assertIsNone(self.fill(label), label)


if __name__ == "__main__":
    unittest.main()
