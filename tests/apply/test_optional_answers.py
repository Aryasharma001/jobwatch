"""Optional answers (region, postal code, per-country work authorisation, ways of working, start date, pay in other currencies,
field of study, graduation month, languages, former employers) and the resolver rules that use them. Questions are modelled on
wordings measured on live forms, with neutral names."""
from __future__ import annotations

import datetime
import json
import unittest

from jobwatch.apply import answers as answers_mod
from jobwatch.apply import places
from jobwatch.apply.forms import Question
from jobwatch.apply.resolver import build_plan, resolve
from tests.apply._common import HomeTestCase

YN = ["Yes", "No"]


def Q(label, kind="select", options=None, required=True):
    return Question(label=label, required=required, kind=kind, name="q", options=list(YN if options is None and kind == "select"
                                                                                       else options or []))


def opt(fill):
    return None if fill is None else fill.option if fill.kind == "select" else fill.value


class SeattleCase(HomeTestCase):
    def us(self, **over):
        return self.answers(**dict(dict(city="Seattle", country="United States", region="Washington"), **over))


class LocationTests(SeattleCase):
    def test_lives_in_a_named_country(self):
        a = self.us()
        self.assertEqual(opt(resolve(Q("This is a hybrid role, do you currently reside in Costa Rica?"), a)), "No")
        self.assertEqual(opt(resolve(Q("Are you located in Japan?"), a)), "No")
        self.assertEqual(opt(resolve(Q("Are you currently located in the United States?"), a)), "Yes")
        self.assertIsNone(resolve(Q("Are you located in Japan?"), self.us(country="")))          # no country: never answered
        self.assertIsNone(resolve(Q("Are you located in Europe?"), a))                            # a continent is not a country

    def test_lives_in_a_named_state(self):
        self.assertEqual(opt(resolve(Q("Do you live in California?"), self.us())), "No")
        self.assertEqual(opt(resolve(Q("Do you live in Washington?"), self.us())), "Yes")
        self.assertEqual(opt(resolve(Q("Do you live in Washington?"), self.us(region="WA"))), "Yes")
        self.assertIsNone(resolve(Q("Do you live in California?"), self.us(region="", city="Smallville")))

    def test_city_and_distance(self):
        a = self.us()
        self.assertEqual(opt(resolve(Q("Do you live within 50 miles of Atlanta, GA"), a)), "No")
        self.assertEqual(opt(resolve(Q("Do you currently reside within commuting distance of the greater Seattle area?"), a)), "Yes")
        self.assertEqual(opt(resolve(Q("Are you based out of Bangalore ?"), a)), "No")
        bellevue = self.us(city="Bellevue")
        self.assertEqual(opt(resolve(Q("Do you live within 50 miles of Seattle?"), bellevue)), "Yes")
        self.assertIsNone(resolve(Q("Are you based in Seattle?"), bellevue))                     # next door is not "in"
        self.assertIsNone(resolve(Q("Do you live within 20 miles of Seattle?"), self.us(city="Tacoma")))   # too close to call
        self.assertIsNone(resolve(Q("Are you based in Seattle?"), self.us(city="Smallville")))  # a city this table does not know

    def test_unknown_several_or_conflicting_places_stay_with_the_human(self):
        a = self.us()
        self.assertIsNone(resolve(Q("Do you live in Springfield?"), a))
        self.assertIsNone(resolve(Q("Do you live in Seattle or Portland?"), a))
        self.assertIsNone(resolve(Q("Do you live in Portland, ME?"), a))                          # not the listed Portland
        self.assertIsNone(resolve(Q("Do you live in the city where this role is based?"), a))
        self.assertEqual(opt(resolve(Q("Do you live in Georgia?"), a)), "No")                     # neither the state nor the country
        self.assertIsNone(resolve(Q("Do you live in Georgia?"), self.us(city="Atlanta", region="Georgia")))

    def test_situation_options(self):
        q = Q("This position is based in our West Hollywood office. Do you currently live in the LA area?",
              options=["Yes", "No, but I'm willing to relocate", "No, I would need to work from a different city"])
        self.assertEqual(opt(resolve(q, self.us(willing_to_relocate=False))), "No, I would need to work from a different city")
        self.assertEqual(opt(resolve(q, self.us(willing_to_relocate=True))), "No, but I'm willing to relocate")
        self.assertIsNone(resolve(q, self.us(willing_to_relocate=None)))
        self.assertEqual(opt(resolve(q, self.us(city="Santa Monica", region="California"))), "Yes")
        remote_only = Q("This role requires candidate to be present in Bengaluru, are you?",
                        options=["I'm looking for remote opportunity only", "Currently in Bangalore", "I'm elsewhere but can relocate"])
        self.assertIsNone(resolve(remote_only, self.us(willing_to_relocate=False)))
        self.assertEqual(opt(resolve(remote_only, self.answers())), "Currently in Bangalore")

    def test_office_named_by_place(self):
        q = Q("Are you available to work in our Mountain View office at least three times per week?")
        self.assertIsNone(resolve(q, self.us(willing_onsite=True, willing_to_relocate=False)))
        self.assertEqual(opt(resolve(q, self.us(willing_onsite=True, willing_to_relocate=True))), "Yes")
        self.assertEqual(opt(resolve(q, self.us(willing_onsite=False))), "No")
        self.assertEqual(opt(resolve(q, self.us(city="Palo Alto", region="California"))), "Yes")
        smallville = self.us(city="Smallville", region="")
        self.assertIsNone(resolve(q, dict(smallville, willing_to_relocate=False)))             # unknown home city, staying put
        self.assertEqual(opt(resolve(q, dict(smallville, willing_to_relocate=True))), "Yes")
        self.assertIsNone(resolve(q, self.us(country="", willing_to_relocate=True)))
        self.assertIsNone(resolve(Q("Can you work from our Springfield office 3 days a week?"), self.us()))
        both = Q("Are you based in Paris and happy to be in the office 3 days per week?")
        self.assertEqual(opt(resolve(both, self.us())), "No")
        paris = self.answers(city="Paris", country="France")
        self.assertEqual(opt(resolve(both, paris)), "Yes")
        self.assertIsNone(resolve(both, dict(paris, willing_onsite=None)))

    def test_office_without_a_place_and_ways_of_working(self):
        office_based = Q("You're applying for an office based role. Can you please confirm that you're willing and able to work "
                         "from one of our offices in an encouraged hybrid model (2 days per week)?")
        self.assertEqual(opt(resolve(office_based, self.us())), "Yes")
        q = Q("At Acme Corp we require at least 3 days in the office, are you able to adhere to this?",
              options=["Yes", "No", "I would prefer more flexibility/remote"])
        self.assertEqual(opt(resolve(q, self.us())), "Yes")
        self.assertEqual(opt(resolve(q, self.us(willing_onsite=None, preferred_work_mode=["remote"]))), "No")
        self.assertIsNone(resolve(q, self.us(willing_onsite=True, preferred_work_mode=["remote"])))      # the two disagree
        full = Q("This is a full-time onsite role. Are you able to work fully onsite?")
        self.assertEqual(opt(resolve(full, self.us(willing_onsite=None, preferred_work_mode=["hybrid"]))), "No")
        self.assertEqual(opt(resolve(full, self.us(willing_onsite=None, preferred_work_mode=["hybrid", "onsite"]))), "Yes")

    def test_region_postal_and_city_with_state(self):
        a = self.us(postal_code="98101")
        states = ["Alabama", "California", "Washington", "Washington, D.C."]
        self.assertEqual(opt(resolve(Q("What U.S State do you currently reside in?", options=states), a)), "Washington")
        self.assertEqual(opt(resolve(Q("Please select your state of residence:", options=states), self.us(region="WA"))),
                         "Washington")
        self.assertIsNone(resolve(Q("What is your state of residence?", options=states), self.answers(region="Maharashtra")))
        self.assertEqual(resolve(Q("State/Province", "text"), a).value, "Washington")
        self.assertEqual(resolve(Q("Zip/Postal Code", "text"), a).value, "98101")
        self.assertIsNone(resolve(Q("City, State, Zip", "text"), a))
        self.assertEqual(resolve(Q("In what city and state is your primary residence? (e.g. San Jose, CA)", "text"), a).value,
                         "Seattle, WA")
        self.assertEqual(resolve(Q("City and state", "text"), self.answers(region="Maharashtra", city="Pune")).value,
                         "Pune, Maharashtra")
        self.assertIsNone(resolve(Q("City and state", "text"), self.us(region="")))
        self.assertIsNone(resolve(Q("City and state of birth", "text"), a))
        hinted = Question("Region", True, "text", "q", hints={"autocomplete": "address-level1"})
        self.assertEqual(resolve(hinted, a).value, "Washington")

    def test_city_and_country_lists_with_other(self):
        cities = ["İstanbul", "Ankara", "İzmir", "Other"]
        self.assertEqual(opt(resolve(Q("Which city do you live in?", options=cities), self.us())), "Other")
        self.assertEqual(opt(resolve(Q("Which city do you live in?", options=["Bengaluru", "Mumbai", "Other"]),
                                     self.answers(city="Bangalore"))), "Bengaluru")
        self.assertIsNone(resolve(Q("Which city do you live in?", options=["Bengaluru", "Mumbai", "Other"]),
                                  self.answers(city="Mysuru")))                                 # unknown city, same country
        countries = ["United States", "Canada", "United Kingdom", "Other"]
        self.assertEqual(opt(resolve(Q("Where are you located?", options=countries), self.us())), "United States")
        self.assertEqual(opt(resolve(Q("Where are you located?", options=countries), self.answers())), "Other")
        self.assertIsNone(resolve(Q("Where are you located?", options=countries[:3]), self.answers()))


class WorkAuthorisationTests(SeattleCase):
    def test_per_country_lists(self):
        a = self.us(work_authorised_in="United States, Canada", needs_sponsorship_in="United Kingdom")
        self.assertEqual(opt(resolve(Q("Are you legally entitled to work in Canada?", options=["Yes", "No", "Other"]), a)), "Yes")
        self.assertEqual(opt(resolve(Q("Do you now, or will you in the future, require immigration sponsorship to work in "
                                       "Canada?"), a)), "No")
        self.assertIsNone(resolve(Q("Do you now, or will you in the future, require immigration sponsorship to work for "
                                    "Acme Corp in Canada?"), a))                                     # a word the grammar does not know
        self.assertEqual(opt(resolve(Q("Are you authorized to work in the UK?"), a)), "No")
        self.assertEqual(opt(resolve(Q("Will you require sponsorship to work in the UK?"), a)), "Yes")
        self.assertEqual(opt(resolve(Q("Do you have the right to work in the UK without sponsorship?"), a)), "No")
        self.assertEqual(opt(resolve(Q("Do you have the right to work in Canada without sponsorship?"), a)), "Yes")
        self.assertIsNone(resolve(Q("Are you currently authorized to work in Japan?"), a))          # in neither list
        self.assertIsNone(resolve(Q("Will you require sponsorship to work in the UK or EMEA?", "text"), a))
        self.assertIsNone(resolve(Q("Are you authorized to work in North America?"), self.answers()))

    def test_both_lists_mean_authorised_now_but_sponsorship_later(self):
        a = self.us(work_authorised_in="United States", needs_sponsorship_in="United States", needs_sponsorship=None)
        self.assertEqual(opt(resolve(Q("Are you authorized to work in the United States?"), a)), "Yes")
        self.assertEqual(opt(resolve(Q("Will you now or in the future require sponsorship?"), a, job_country="us")), "Yes")   # a US job
        self.assertEqual(opt(resolve(Q("Are you authorized to work in the US without requiring sponsorship?"), a)), "No")

    def test_lists_and_profile_answers_must_agree(self):
        a = self.us(authorized_to_work=False, work_authorised_in="United States")
        self.assertIsNone(resolve(Q("Are you authorized to work in the United States?"), a))
        self.assertIsNone(resolve(Q("Are you legally authorized to work?"), a, job_country="us"))
        # No list: the profile answer, for a job in the profile country only (an unknown job country is no longer guessed).
        self.assertEqual(opt(resolve(Q("Are you legally authorized to work?"), self.us(), job_country="us")), "Yes")
        self.assertIsNone(resolve(Q("Are you legally authorized to work?"), self.us()))

    def test_wordings_and_guards(self):
        a = self.us()
        q = Q("Do you now or in the future require sponsorship for employment visa status? (Write \"Yes\" if you require any "
              "work permit application sponsored by an employer, university or otherwise)")
        self.assertIsNone(resolve(q, a))                                     # an instruction after the question: the person reads it
        petition = Q("Will you now or in the future require our company to file a petition or application for employment-based "
                     "immigration status on your behalf?")
        self.assertIsNone(resolve(petition, a))                              # not one of the known wordings
        status = Q("Do you now or will you in the future require immigration sponsorship to work in Singapore?",
                   options=["Yes", "No, I'm a Singapore Citizen.", "No, I'm a Permanent resident."])
        self.assertIsNone(resolve(status, self.us(work_authorised_in="Singapore")))                  # never claims a status
        self.assertIsNone(resolve(Q("Please note you may be required to provide proof of your right to work in Canada",
                                    "checkbox"), self.us(work_authorised_in="Canada")))


class EmployerTests(SeattleCase):
    def test_listed_employers(self):
        a = self.us(former_employers="Acme Corp, Example Bank", worked_here_before=None)
        self.assertEqual(opt(resolve(Q("Have you previously worked at Acme?"), a)), "Yes")
        self.assertEqual(opt(resolve(Q("Have you been employed by Initech before?"), a)), "No")
        self.assertEqual(opt(resolve(Q("Have you been a previous Initech employee or contractor?"), a)), "No")
        self.assertIsNone(resolve(Q("Have you previously worked at Acme Labs?"), a))               # maybe the same company
        opts = ["I have not previously been employed at Initech", "I have been employed at Initech as a full-time employee",
                "I have been employed at Initech as a contractor"]
        self.assertEqual(opt(resolve(Q("Have you previously been employed at Initech for any length of time?", options=opts), a)),
                         opts[0])
        self.assertIsNone(resolve(Q("Have you previously been employed at Acme for any length of time?",
                                    options=[o.replace("Initech", "Acme") for o in opts]), a))    # which kind: the human says

    def test_current_employee(self):
        a = self.us(current_company="Acme Corp", former_employers="Example Bank", worked_here_before=None)
        self.assertEqual(opt(resolve(Q("Are you a current Acme employee?"), a)), "Yes")
        self.assertEqual(opt(resolve(Q("Are you a current Example Bank employee?"), a)), "No")
        self.assertEqual(opt(resolve(Q("Are you a current Initech employee?", options=["No", "Yes"]), a)), "No")
        self.assertIsNone(resolve(Q("Are you a current Initech employee?"), self.us(worked_here_before=None)))

    def test_nothing_listed_or_not_about_you(self):
        a = self.us(former_employers="Example Bank", worked_here_before=None)
        self.assertIsNone(resolve(Q("Have you been employed by Initech before?"), self.us(worked_here_before=None)))
        for label in ("Have you been employed by Initech, in any of its brands, previously?",
                      "Have you worked for Initech or a company affiliated with Initech within the last 12 months?",
                      "Do you have a personal relationship with a current Initech employee?",
                      "Do you have any relatives employed by Initech?", "Do you currently work for a partner or reseller of Initech?"):
            self.assertIsNone(resolve(Q(label), a), label)

    def test_hiring_company_and_profile_answer(self):
        a = self.us(former_employers="Acme Corp")
        here = Q("Have you worked for us before?")
        self.assertEqual(build_plan({"company": "Acme Corp"}, dict(a, worked_here_before=None), [here]).fills[0].option, "Yes")
        self.assertEqual(build_plan({"company": "Initech"}, dict(a, worked_here_before=None), [here]).fills[0].option, "No")
        self.assertEqual(build_plan({"company": "Acme Corp"}, dict(a, worked_here_before=False), [here]).missing, [here])
        self.assertEqual(opt(resolve(here, self.us(worked_here_before=False))), "No")              # no list: the profile answer

    def test_resume_employers(self):
        resume = self.home / "resume.txt"
        resume.write_text("Test User\nSoftware Engineer\n\nExperience\nSoftware Engineer, Acme Corp    Jan 2021 - Present\n"
                          "Developer, Example Bank    Mar 2018 - Dec 2020\n", encoding="utf-8")
        a = self.us(resume_path=str(resume), worked_here_before=None, current_company="", resume_auto=True)
        self.assertEqual(opt(resolve(Q("Have you previously worked for Example Bank?"), a)), "Yes")
        self.assertIsNone(resolve(Q("Have you been employed by Initech before?"), a))          # never a No from the resume
        self.assertEqual(opt(resolve(Q("Are you a current Acme Corp employee?"), a)), "Yes")
        self.assertIsNone(resolve(Q("Are you a current Example Bank employee?"), a))


class LanguageTests(SeattleCase):
    def test_languages(self):
        a = self.us(languages="English, Spanish")
        offered = ["Cantonese", "English (ENG)", "French", "Spanish (SPA)"]
        f = resolve(Q("In which language(s) are you business fluent?", "multiselect", offered), a)
        self.assertEqual(f.options, ["English (ENG)", "Spanish (SPA)"])
        self.assertEqual(opt(resolve(Q("Are you able to speak Mandarin at business level?"), a)), "No")
        self.assertEqual(opt(resolve(Q("Do you speak Spanish?"), a)), "Yes")
        self.assertIsNone(resolve(Q("Do you speak French?"), a))                                     # no level asked: not a No
        self.assertIsNone(resolve(Q("Are you a native English speaker?"), a))
        self.assertIsNone(resolve(Q("What is your level of English fluency?", options=["Intermediate", "Fluent", "Native"]), a))
        self.assertIsNone(resolve(Q("Which programming languages do you know?", "multiselect", ["Python", "English"]), a))
        self.assertIsNone(resolve(Q("Are you able to speak Mandarin at business level?"), self.us()))


class SourceTests(SeattleCase):
    def test_company_site_and_other(self):
        a = self.us(how_heard="Company website")
        q = Q("How did you first learn about Acme as an employer?", options=["Acme blog", "Acme’s Career Site", "Virtual Career Fair",
                                                                            "LinkedIn", "Other"])
        self.assertEqual(build_plan({"company": "Acme Corp"}, a, [q]).fills[0].option, "Acme’s Career Site")
        self.assertIsNone(resolve(q, a))                                                            # whose site? not known here
        third = ["LinkedIn", "Society of Example Engineers Career Site", "Other"]
        plan = build_plan({"company": "Acme Corp"}, a, [Q("How did you hear about this position?", options=third)])
        self.assertEqual(plan.fills[0].option, "Other")
        self.assertIsNone(resolve(Q("How did you hear about this position?", options=third), a))   # whose site? not known here
        multi = Q("Where did you hear about Acme?", "multiselect", ["on LinkedIn", "at an event", "elsewhere"])
        self.assertEqual(resolve(multi, a).options, ["elsewhere"])
        self.assertEqual(opt(resolve(Q("Where did you hear about us?", options=["LinkedIn", "Career Site", "Employee Referral"]), a)),
                         "Career Site")

    def test_ambiguous_source_is_not_other(self):
        q = Q("Where did you first hear about this job?", options=["LinkedIn - Job Posting", "LinkedIn - Company Post", "Other"])
        self.assertIsNone(resolve(q, self.us(how_heard="LinkedIn")))
        self.assertIsNone(resolve(Q("If you selected Other please tell us how you learned about this job.", "text"),
                                  self.us(how_heard="Company website")))


class PayNoticeDateTests(SeattleCase):
    def test_pay_in_currencies(self):
        a = self.us(expected_ctc="120000", current_ctc="100000", expected_pay_other="EUR 110000\nGBP 95000")
        self.assertEqual(resolve(Q("Expected annual salary (USD)", "text"), a).value, "120000")
        self.assertEqual(resolve(Q("Expected salary in EUR", "text"), a).value, "110000")
        self.assertEqual(resolve(Q("What are your salary expectations (£)?", "text"), a).value, "95000")
        self.assertIsNone(resolve(Q("Expected salary (CHF)", "text"), a))
        self.assertIsNone(resolve(Q("Desired compensation in $", "text"), a))
        self.assertIsNone(resolve(Q("Current salary (EUR)", "text"), a))
        self.assertIsNone(resolve(Q("Expected salary (USD or EUR)", "text"), a))
        self.assertIsNone(resolve(Q("Expected salary", options=["$50,000 - $100,000", "$100,000 - $150,000"]), a))
        self.assertEqual(resolve(Q("What salary bracket are you currently considering for new roles?", "text"), a).value, "120000")

    def test_notice_bands(self):
        q = Q("What's your availability to start a new position?",
              options=["Immediately", "15 days or less", "30 days", "45 days", "60 days", "90", "More than 90 days"])
        self.assertEqual(opt(resolve(q, self.us())), "30 days")
        self.assertIsNone(resolve(Q("Notice Period (In days)", options=["0 to 30 days", "30 to 60 days", "60+ days"]), self.us()))
        self.assertEqual(opt(resolve(Q("Notice Period (In days)", options=["0 to 30 days", "30 to 60 days", "60+ days"]),
                                     self.us(notice_days="45"))), "30 to 60 days")

    def test_start_date(self):
        future = (datetime.date.today() + datetime.timedelta(days=40)).isoformat()
        a = self.us(available_from=future)
        y, m, d = future.split("-")
        self.assertEqual(resolve(Q("What date would you be available to onboard with Acme?", "text"), a).value, future)
        self.assertEqual(resolve(Q("Earliest start date (MM/DD/YYYY)", "text"), a).value, f"{m}/{d}/{y}")
        self.assertIsNone(resolve(Q("Earliest start date", options=["ASAP", "Later"]), a))
        self.assertIsNone(resolve(Q("Earliest start date", "text"), self.us(available_from="2020-01-01")))
        self.assertIsNone(resolve(Q("Earliest start date", "text"), self.us(available_from="soon")))
        self.assertIsNone(resolve(Q("Start date year", "text"), a))


class EducationTests(SeattleCase):
    def test_field_month_and_dates(self):
        a = self.us(field_of_study="Computer Science", graduation_month="6", graduation_year="2021")
        self.assertEqual(resolve(Q("What was your major field of study?", "text"), a).value, "Computer Science")
        self.assertEqual(resolve(Q("Major", "text"), a).value, "Computer Science")
        self.assertIsNone(resolve(Q("GPA for major department", "text"), a))
        self.assertIsNone(resolve(Q("Describe a major project you led", "text"), a))
        self.assertEqual(resolve(Q("What is your expected graduation date? (MM/YYYY)", "text"), a).value, "06/2021")
        self.assertIsNone(resolve(Q("Graduation date (DD/MM/YYYY)", "text"), a))
        self.assertIsNone(resolve(Q("Expected graduation date (MM/YYYY)", "text"), self.us(graduation_month="")))
        self.assertEqual(opt(resolve(Q("Graduation month", options=["January", "June", "July"]), a)), "June")
        self.assertEqual(opt(resolve(Q("Graduation month", options=[str(i) for i in range(1, 13)]), a)), "6")
        self.assertEqual(resolve(Q("School", "text"), a).value, "Example University")

    def test_degree_levels(self):
        levels = ["Bachelor's Degree", "Master's Degree", "PhD"]
        self.assertEqual(opt(resolve(Q("Highest level of education", options=levels), self.us(degree="Bachelor of Science"))),
                         "Bachelor's Degree")
        self.assertEqual(opt(resolve(Q("Degree", options=["B.Tech", "B.Sc", "M.Tech"]), self.us(degree="B.E. Electronics"))), "B.Tech")
        self.assertEqual(opt(resolve(Q("Degree", options=["BTech", "BS", "MBA"]), self.us(degree="B.S."))), "BS")
        self.assertIsNone(resolve(Q("Degree", options=["Master of Science", "Bachelor's Degree"]), self.us(degree="MBA")))
        self.assertEqual(opt(resolve(Q("Degree", options=["Master's Degree", "PhD"]), self.us(degree="MBA"))), "Master's Degree")
        self.assertIsNone(resolve(Q("Degree", options=["B.Tech", "B.Sc"]), self.us(degree="Certificate in Testing")))


class OtherLanguageLabelTests(SeattleCase):
    def test_korean_contact_labels(self):
        a = self.us()
        self.assertEqual(resolve(Q("이메일", "text"), a).value, "test@example.com")
        self.assertEqual(resolve(Q("전화", "text"), a).value, a["phone"])
        self.assertEqual(resolve(Q("위치", "text"), a).value, "Seattle")


class StorageTests(HomeTestCase):
    def test_old_answers_file_gains_the_new_keys_empty(self):
        from jobwatch import paths
        old = {"first_name": "Test", "city": "Pune", "country": "India", "worked_here_before": False, "rules": []}
        paths.answers_path().write_text(json.dumps(old), encoding="utf-8")
        a = answers_mod.load_answers()
        for key in ("region", "postal_code", "work_authorised_in", "needs_sponsorship_in", "available_from", "expected_pay_other",
                    "field_of_study", "graduation_month", "languages", "former_employers"):
            self.assertEqual(a[key], "", key)
        self.assertEqual(a["preferred_work_mode"], [])
        self.assertEqual((a["first_name"], a["worked_here_before"]), ("Test", False))
        self.assertEqual(opt(resolve(Q("Have you previously worked at Acme Corp?"), a)), "No")

    def test_place_and_pay_helpers(self):
        self.assertEqual(places.country_list("USA; india\nUntied States, UK"), ["us", "india", "uk"])
        self.assertEqual(places.pay_lines("usd 150,000\nEUR 1\nXYZ 5\nfoo\nUSD 2"), ({"USD": "150000", "EUR": "1"},
                                                                                   ["XYZ 5", "foo", "USD 2"]))
        self.assertEqual(places.region_id("wa", "us"), "us-wa")
        self.assertIsNone(places.region_id("wa"))                                                    # a code needs the country
        self.assertEqual(places.currencies_in("Salary (C$)"), ({"CAD"}, False))
        self.assertEqual(places.currencies_in("Salary in dollars"), (set(), True))


if __name__ == "__main__":
    unittest.main()
