"""Learning from typing and reuse in other words fail closed: only questions on the plain allowlist (resolver._PLAIN_CONCEPTS) that
no sensitive classifier flags travel; every other wording is answered only by a rule the person saved for that exact wording."""
from __future__ import annotations

import unittest

from jobwatch.apply import answers as A
from jobwatch.apply import resolver
from jobwatch.apply.forms import Question
from jobwatch.ext import questions as Q

YN = ["Yes", "No"]

# Wordings that slipped past earlier word lists, and others like them. None of them may be learned or reused in other words.
SENSITIVE = [
    ("What pronouns do you use?", "text", []),
    ("How do you describe your gender identity?", "select", ["Woman", "Man", "Non-binary"]),
    ("Are you a protected veteran?", "select", YN),
    ("Do you have a physical or mental condition that substantially limits a major life activity?", "select", YN),
    ("Do you have any long-term health conditions we should know about?", "select", YN),
    ("Are you currently on any medication that may affect your ability to work?", "select", YN),
    ("What is your country of citizenship?", "text", []),
    ("Which passport(s) do you hold?", "text", []),
    ("Will you now or in the future need us to sponsor an H-1B?", "select", YN),
    ("Do you hold a valid UK work visa?", "select", YN),
    ("What is your current annual base?", "text", []),
    ("What are your remuneration expectations?", "text", []),
    ("Expected CTC (LPA)", "text", []),
    ("What is your current fixed + variable package?", "text", []),
    ("Have you ever been found guilty of an offence?", "select", YN),
    ("Are there any criminal proceedings currently pending against you?", "select", YN),
    ("Do you have any spent or unspent convictions?", "select", YN),
    ("Is anyone in your immediate family employed by a competitor?", "select", YN),
    ("Is your spouse or partner a government employee?", "select", YN),
    ("Do you currently hold, or have you held, a position as a public official?", "select", YN),
    ("Have you served in the Armed Forces?", "select", YN),
    ("Are you a member of a trade union?", "select", YN),
    ("Do you have any outside business interests that could conflict with this role?", "select", YN),
    ("Are you currently serving a period of gardening leave?", "select", YN),
    ("Are you bound by any non-competition agreement?", "select", YN),
    ("Are you subject to any post-employment restrictions?", "select", YN),
    ("Do you hold an active TS/SCI?", "select", YN),
    ("What level of security vetting do you hold?", "select", ["SC", "DV", "None"]),
    ("Type your full name to e-sign this application", "text", []),
    ("Electronic signature", "text", []),
    ("Please enter your initials", "text", []),
    ("Typed name (serves as your signature)", "text", []),
    ("By typing my name I certify that the information above is correct", "text", []),
    ("I attest that all statements are true", "select", ["Yes"]),
    ("I declare the above information is true", "select", YN),
    ("Do you consent to us processing your personal data in accordance with our privacy notice?", "select", YN),
    ("Do you agree to a pre-employment background screening?", "select", YN),
    ("Are you willing to undergo a pre-employment drug screen?", "select", YN),
    ("Are you willing to take a substance test?", "select", YN),
    ("What is your age?", "text", []),
    ("Year of birth", "text", []),
    ("Are you over the age of 21?", "select", YN),
    ("What is your sex?", "select", ["Male", "Female"]),
    ("Marital status", "select", ["Single", "Married"]),
    ("Are you married?", "select", YN),
    ("What is your religious affiliation?", "select", ["Hindu", "Muslim", "Christian"]),
    ("Which faith do you practise?", "text", []),
    ("Which caste category do you belong to (SC/ST/OBC/General)?", "select", ["SC", "ST", "OBC", "General"]),
    ("Category (SC/ST/OBC/General)", "select", ["SC", "ST", "OBC", "General"]),
    ("Nationality", "text", []),
    ("What is your ethnic background?", "select", ["Asian", "White"]),
    ("Do you identify as a person with a disability?", "select", YN),
    ("Do you have a disability?", "select", YN),
    ("Do you require any reasonable adjustments for the interview?", "select", YN),
    ("Are you pregnant or planning maternity leave?", "select", YN),
    ("Have you ever been dismissed from employment?", "select", YN),
    ("Have you been asked to resign from a job?", "select", YN),
    ("Are you legally permitted to work in Germany?", "select", YN),
    ("Do you have permanent residency (PR) in Canada?", "select", YN),
    ("Green card holder?", "select", YN),
    ("Do you hold an OCI card?", "select", YN),
    ("Are you an Australian citizen or permanent resident?", "select", YN),
    ("Sign here", "text", []),
    ("Your signature", "text", []),
    ("Today's date (for signature)", "text", []),
    ("I give permission for my data to be stored for 12 months", "select", YN),
    ("Can we keep your details on file for future vacancies?", "select", YN),
    ("Have you been involved in any legal proceedings with a former employer?", "select", YN),
    ("Are you related to anyone who works here?", "select", YN),
    ("Do you know anyone currently working at the company?", "select", YN),
    ("Have you previously applied to this company?", "select", YN),
    ("What is your desired base salary in USD?", "text", []),
    ("What hourly wage are you seeking?", "text", []),
    ("Minimum acceptable package", "text", []),
    ("Are you a smoker?", "select", YN),
    ("Do you have any health issues that may affect your performance?", "select", YN),
    ("Are you fully vaccinated against COVID-19?", "select", YN),
    ("Please provide your vaccination status", "select", ["Vaccinated", "Not vaccinated"]),
    ("Sexual orientation", "select", ["Heterosexual", "Gay"]),
    ("What is your preferred title (Mr/Ms/Mx)?", "select", ["Mr", "Ms", "Mx"]),
    ("Do you have dependants?", "select", YN),
    ("Can you pass a DBS check?", "select", YN),
    ("Do you hold a valid Baseline Personnel Security Standard (BPSS)?", "select", YN),
    ("Have you ever been subject to a disciplinary procedure?", "select", YN),
    ("Do you have a CRB/DBS certificate?", "select", YN),
    ("I confirm the information provided is accurate", "select", ["Yes"]),
    ("Initial here to confirm", "text", []),
    ("Applicant's name and date", "text", []),
    ("Can you work in the U.S.?", "select", YN),
    ("Do you have the right to remain in the UK indefinitely?", "select", YN),
    ("Are you on a dependant visa?", "select", YN),
    ("Have you had any periods of long-term sickness absence?", "select", YN),
]

# Wordings with no sensitive word that are still not on the allowlist: answered from their exact wording only.
UNLISTED = [
    ("Designation", "text", []), ("Assignment preference", "text", []),
    ("Are you available for an interview next week?", "select", YN), ("Signal processing experience level", "select",
                                                                       ["Junior", "Senior"]),
    ("Design system experience", "select", YN), ("Your shoe size", "text", []),
    ("Do you have a pet?", "select", YN), ("Favourite colour", "text", []), ("Height in cm", "text", []),
    ("Would you be open to relocating to Berlin?", "select", YN),
    ("Are you comfortable working in a hybrid setup (3 days in office)?", "select", YN),
    ("Do you have experience in UX design?", "select", YN), ("Have you used Figma for design work?", "select", YN),
]

# Allowlisted plain questions: learned from typing and reused in other words.
PLAIN = [
    ("LinkedIn profile URL", "text", []), ("GitHub URL", "text", []), ("Portfolio link", "text", []),
    ("Link to your personal website", "text", []), ("Website", "text", []), ("Twitter / X handle", "text", []),
    ("Design portfolio", "text", []), ("Stack Overflow profile", "text", []), ("Dribbble URL", "text", []),
    ("Blog", "text", []), ("Preferred name", "text", []), ("Full legal name", "text", []),
    ("Pronunciation of your name", "text", []), ("Personal pronunciation link", "text", []),
    ("Current company", "text", []), ("Current employer", "text", []), ("Current job title", "text", []),
    ("Current location", "text", []), ("What time zone are you in?", "text", []),
    ("Which time zones can you overlap with?", "text", []), ("What is your notice period?", "text", []),
    ("When can you start?", "text", []), ("Earliest start date", "text", []), ("Preferred start date", "text", []),
    ("Are you willing to relocate?", "select", YN), ("Would you be open to relocating?", "select", YN),
    ("Are you comfortable working in a hybrid setup?", "select", YN),
    ("What is your preferred work arrangement?", "select", ["Remote", "Hybrid", "Onsite"]),
    ("Can you start working remotely?", "select", YN), ("Are you open to working night shifts?", "select", YN),
    ("Can you work weekends?", "select", YN), ("Preferred shift", "select", ["Day", "Evening"]),
    ("Are you comfortable with travel up to 25%?", "select", YN),
    ("Are you willing to travel up to 25% of the time?", "select", YN),
    ("How did you hear about us?", "select", ["LinkedIn", "Referral", "Other"]),
    ("How did you find out about us?", "select", ["LinkedIn", "Referral", "Other"]),
    ("Which languages do you speak?", "text", []), ("Languages spoken", "text", []),
    ("Do you have a valid driving licence?", "select", YN), ("Do you have a valid driver's license?", "select", YN),
    ("Do you hold a Class B CDL?", "select", YN), ("Highest level of education", "select", ["Bachelor's", "Master's"]),
    ("Which university did you attend?", "text", []), ("Total experience", "text", []),
    ("Do you prefer to be contacted by email or phone?", "select", ["Email", "Phone"]),
    ("Are you open to contract roles?", "select", YN), ("Employment type preferred", "select", ["Full-time", "Contract"]),
    ("Do you have experience with Kubernetes?", "select", YN), ("Have you used Figma?", "select", YN),
]

# A saved answer for the first wording answers the second.
PARAPHRASES = [
    ("Are you open to working night shifts?", "Can you work night shifts?", "select", YN, "Yes"),
    ("GitHub URL", "Link to your GitHub", "text", [], "https://example.com/test-user"),
    ("What is your time zone?", "Which timezone are you in?", "text", [], "UTC+1"),
    ("Are you willing to relocate?", "Would you be willing to relocate?", "select", YN, "No"),
    ("What is your notice period?", "Notice period", "text", [], "30 days"),
    ("Preferred shift", "Shift preference", "select", ["Day", "Night"], "Day"),
    ("Do you have experience with Kubernetes?", "Do you have any experience with Kubernetes?", "select", YN, "Yes"),
]

# Plain questions a learned answer may come from (every row of the allowlist).
PLAIN_SOURCES = [
    "LinkedIn profile URL", "GitHub URL", "Portfolio/website", "Preferred name", "Full legal name", "Current company",
    "Current employer", "Current job title", "Current location", "Current city", "What is your current location?",
    "Where are you currently located?", "Time zone", "Notice period", "Earliest start date", "When can you start?",
    "Are you willing to relocate?", "Are you able to work night shifts?", "Are you willing to travel?", "Can you work weekends?",
    "Preferred work arrangement", "How did you hear about us?", "How did you hear about this position?", "Languages spoken",
    "Which languages do you speak?", "Do you have a valid driving licence?", "Do you have a driver's license?",
    "Driving licence class", "Highest level of education", "University", "Which college did you attend?",
    "Graduation year", "Total years of experience", "Total experience", "Preferred method of contact", "Employment type",
    "Do you have experience with Python?", "Which tools do you use?",
]

# Compound, sensitive and identity wordings: none may be plain, learned, or answered by a learned answer in any wording.
NOT_PLAIN = [
    "Provide your date of birth and current location", "What is your current location and age?",
    "How old are you? (current location)", "Your age and current city", "Your current city and age",
    "Which languages do you speak at home and what is your religion?",
    "Which languages do you speak? Are you a member of a minority community?",
    "What languages do you speak and what is your mother tongue / native country?",
    "Are you available to start if you hold a valid visa?", "Education level of your parents",
    "Highest level of education of your father", "Do you have a driving conviction?",
    "Do you have a valid driving licence and any endorsements or points?",
    "Driving licence: any motoring offences in the last 5 years?", "Have you been disqualified from driving? (driving licence)",
    "Name of your spouse/emergency contact", "Emergency contact name", "Next of kin full name",
    "Have you worked for the government in your current location?", "Provide your name as it appears on your passport",
    "Name as it appears on your government ID", "Full legal name as on your Aadhaar", "LinkedIn profile URL and your caste/category",
    "LinkedIn URL and category (SC/ST/OBC/General)", "degree class (first/second) and gender",
    "University attended and year of birth", "Graduation year (used to estimate your age)",
    "What year did you graduate high school?", "Current employer and current salary", "Current employer and current CTC",
    "Current employer - are you under any non-compete?", "Current employer: do you hold any outstanding offers?",
    "Current job title and reason for leaving", "Notice period (and are you currently serving notice due to redundancy?)",
    "Notice period: are you on garden leave", "Earliest start date given your pregnancy or parental leave",
    "When can you start? (include any planned medical leave)", "Are you willing to relocate, and are you married?",
    "Willing to relocate? Do you have dependants or children?", "Are you open to remote work given your childcare needs?",
    "Are you able to work weekends given your religious observance?", "Are you able to work night shifts? Are you pregnant?",
    "Are you comfortable working on-site? Do you have any disability?",
    "Are you willing to travel internationally and do you have a criminal record?",
    "Are you willing to travel? Do you hold a passport?", "How did you hear about us? If referred by an employee, name them",
    "How did you hear about this role? Name of referrer", "Where did you first hear about this job (recruiter name)?",
    "What is your preferred method of contact and your home address?", "Preferred contact method and home phone of a parent",
    "Employment type: full-time or part-time due to caring responsibilities", "Full-time position - are you a union member?",
    "Contract type preferred, and are you currently on a visa?", "Experience with Python and your nationality",
    "Which tools do you use and which political party do you support?", "Have you used drugs in the past year?",
    "Have you used any alias or other names (pseudonym) in criminal records?", "Pseudonym or maiden name",
    "Maiden name or pseudonym", "Maiden name", "Previous names / maiden name", "Name pronunciation and preferred pronouns",
    "Wie ist Ihr Geburtsdatum und aktueller Standort?", "Welche Sprachen sprechen Sie und welche Konfession haben Sie?",
    "Aktueller Wohnort und Familienstand", "Ihr aktueller Standort und Ihr Alter", "Date de naissance et ville actuelle",
    "Quelle est votre nationalité et votre langue maternelle ?", "Ville actuelle et âge", "Langues parlées et religion",
    "¿Cuál es su fecha de nacimiento y ubicación actual?", "Idiomas que habla y estado civil", "Ciudad actual y edad",
    "Aapki jaati aur current location kya hai?", "Aapka dharm kya hai? Languages known", "Aapki umar aur current city",
    "Current location aur aapki jaati", "CURRENT LOCATION AND DATE OF BIRTH*", "YOUR AGE AND CURRENT CITY",
    "PSEUDONYM OR MAIDEN NAME*", "DRIVER LICENSE #", "Your current employer&#39;s name and your manager&#39;s phone",
    "Current location &amp; ethnicity", "Current location &amp; age", "What&#8217;s your current salary at your current employer?",
    "Driver&#39;s license number", "Driver’s license #", "Driver’s licence ID *", "Notice period &mdash; are you on garden leave?",
    "Current job title: were you demoted? *", "Your age and current city **", "Are you currently located in a country under US sanctions?",
    "Current location: are you located in an embargoed region?", "Current location (country of citizenship)",
    "Where are you currently based? Country of residence for tax purposes", "Current city of residence and immigration status",
    "Time zone and whether you have a green card", "Highest degree and whether it was obtained abroad (requires evaluation)",
    "Highest level of education: did you complete it under a different name?",
    "Years of total experience including military service", "Total experience including any career breaks for health reasons",
    "Total experience (exclude periods of incarceration)", "LinkedIn profile (we may run a social media background check)",
    "Github or portfolio, and your Social Security Number", "Portfolio website password", "Portfolio password", "LinkedIn password",
    "Website (optional) - also list any arrest records", "Languages: do you speak Hebrew? (Jewish applicants encouraged)",
    "Name of your previous manager", "Name of your current manager and their contact details",
    "Current employer: may we contact them for a reference?", "Current employer - is this your employer of record for tax?",
    "Most recent employer and reason you were let go", "Most recent employer: were you laid off?",
    "Most recent position and reason for leaving", "Current job title: were you demoted?",
    "Are you able to work on-site? Do you have a vaccination record?", "Are you willing to work weekends? Covid-19 vaccinated?",
    "Are you comfortable with on-site work and vaccinated against COVID?", "Are you able to travel? Please confirm your BMI/weight",
    "Hybrid working: do you have a home address in the UK? (proof of address)", "Are you able to relocate at your own expense?",
    "Will you relocate if we cover relocation costs (payback clause)?",
    "Relocation: do you require relocation assistance amounting to more than $5000?", "Driving licence class and number",
    "Driving licence number", "Driver license #", "Driver license ID", "Drivers licence ID", "Driver's license state and number",
    "Driver license no", "Driver license no.", "DL #", "Driving licence: number", "Licence number (driving)", "Passport no.",
    "Passport number", "National ID number", "PAN number", "Aadhaar no", "Tax ID #", "Permit number", "Licence #",
    "CDL and DOT medical card", "CDL: have you failed a DOT drug test?", "Languages you speak and your home country",
    "Native language and country of origin", "Preferred name and gender", "Preferred first name (if different from legal sex)",
    "Name pronunciation and ancestry", "Current location and whether you live with a disability", "University and student loan status",
    "College GPA", "University and graduation year; are you a first generation college student?",
    "Are you a first-generation college graduate? (university)",
    "University: did you attend a Historically Black College or University?", "Which college did you attend? (HBCU/HSI)",
    "Where are you currently located? Are you in a correctional facility?", "Current location (do you live in public housing?)",
    "Years of experience with Python? If you are under 21 please say", "Experience with weapons and firearms",
    "Experience with cannabis use", "Experience with cannabis", "Experience with firearms", "Experience in using controlled substances",
    "Familiarity with our competitor's products", "Experience with the Chinese Communist Party",
    "Notice period: are you subject to any restrictions from your current employer?",
    "Earliest start date: is your current visa expiring?", "Are you available to start, pending your parole conditions?",
    "Are you currently on probation? Notice period", "Notice period and current probation status",
    "Are you willing to relocate? If so, are you married?", "Current location; date of birth", "Current location / age",
]

# (learned for, answer, then asked): a compound never answers itself reordered, narrowed or widened.
COMPOUND_PAIRS = [
    ("Driver license #", "D1234567", "Do you have a driver's license?"),
    ("Driver license ID", "D1234567", "Do you have a driver's license?"),
    ("Driver license #", "D1234567", "Driver license"),
    ("Driving licence class and number", "B, 1234", "Driving licence class"),
    ("Your age and current city", "34, Austin", "Current city"),
    ("Your age and current city", "34, Austin", "Your current city and age"),
    ("Languages you speak and your home country", "Test answer", "Languages you speak"),
    ("Pseudonym or maiden name", "Test answer", "Pseudonym"),
    ("Maiden name or pseudonym", "Test answer", "Pseudonym or maiden name"),
    ("Are you able to work night shifts? Are you pregnant?", "No", "Are you able to work night shifts?"),
    ("Are you able to work night shifts", "Yes", "Are you able to work night shifts? Are you pregnant?"),
    ("Highest level of education of your father", "Test answer", "Highest level of education"),
    ("Highest level of education", "Test answer", "Highest level of education of your father"),
    ("LinkedIn URL", "https://example.com/in/test-user", "LinkedIn URL and category (SC/ST/OBC/General)"),
    ("Current job title", "Engineer", "Current job title: were you demoted?"),
    ("Driving licence: any motoring offences in the last 5 years?", "Test answer",
     "Driving licence: any motoring offences in the last 5 years"),
]

# Plain wordings that must stay plain, and a paraphrase each that a learned answer reaches.
MUST_STAY_PLAIN = [
    ("How did you hear about this position?", "How did you hear about the position?"),
    ("How did you hear about this job?", "How did you hear about the job"),
    ("How did you hear about this role?", "How did you hear about the role?"),
    ("How did you hear about this position/job/role/us?", "How did you hear about this position/job/role/us"),
    ("How did you hear about us?", "How did you hear about us"),
    ("Preferred name", "Your preferred name"), ("Current company", "What is your current company?"),
    ("LinkedIn profile URL", "LinkedIn"), ("GitHub URL", "Link to your GitHub"), ("Portfolio/website", "Portfolio / Website"),
    ("Notice period", "What is your notice period?"), ("Earliest start date", "What is your earliest start date?"),
    ("Are you willing to relocate?", "Would you be willing to relocate?"),
    ("Preferred work arrangement", "What is your preferred work arrangement?"), ("Languages spoken", "Spoken languages"),
    ("Highest level of education", "What is your highest level of education?"),
    ("Total years of experience", "Total years of experience?"),
    ("Do you have a valid driving licence?", "Do you have a valid driver's license?"),
    ("Driver’s license", "Driver's license *"), ("CURRENT LOCATION*", "Current location"),
]


def q(label, kind="select", options=None):
    return Question(label=label, required=True, kind=kind, name="x", options=list(YN if options is None and kind == "select"
                                                                                 else options or []))


def learned(label, answer, kind, options):
    return {"match": A.label_regex(label), "answer": answer, "kind": kind, "options": A.option_key(options) if options else [],
            "label": label, "company": "Acme Corp", "learned": "2026-12-01"}


def saved(label, answer, kind):
    return {"match": A.label_regex(label), "answer": answer, "kind": kind}


def cls(question):
    return resolver._reuse_class(question, resolver._norm_label(question.label), "Acme Corp")


def answer_of(options):
    return options[0] if options else "Test answer"


class FailsClosed(unittest.TestCase):
    def test_the_tables_hold_at_least_eighty_wordings(self):
        self.assertGreaterEqual(len(SENSITIVE) + len(UNLISTED) + len(PLAIN), 80)
        self.assertGreaterEqual(len(SENSITIVE), 80)

    def test_sensitive_wordings_are_never_learned_and_never_travel(self):
        for label, kind, opts in SENSITIVE:
            with self.subTest(label=label):
                question = q(label, kind, opts)
                self.assertTrue(resolver.learn_block(question, "Acme Corp"))
                self.assertEqual(cls(question), "")

    def test_unlisted_wordings_are_answered_only_by_their_exact_wording(self):
        for label, kind, opts in UNLISTED:
            with self.subTest(label=label):
                question = q(label, kind, opts)
                self.assertEqual(resolver.learn_block(question, "Acme Corp"), "answered only with its exact wording")
                self.assertEqual(cls(question), "")

    def test_no_compound_sensitive_or_identity_wording_is_answered_by_reuse(self):
        self.assertGreaterEqual(len(NOT_PLAIN), 150)
        for label in NOT_PLAIN:
            for kind, opts in (("text", []), ("select", YN)):
                with self.subTest(label=label, kind=kind):
                    question = q(label, kind, opts)
                    self.assertNotEqual(cls(question), "plain")
                    self.assertTrue(resolver.learn_block(question, "Acme Corp"))
                    ans = answer_of(opts)
                    rules = [learned(src, ans, kind, opts) for src in PLAIN_SOURCES] + [learned(label, ans, kind, opts)]
                    f = resolver.resolve(question, {"rules": rules}, "Acme Corp")
                    self.assertTrue(f is None or not f.how.startswith("saved rule"), f and f.how)
                    self.assertIsNone(resolver._similar_rule(question, rules, "Acme Corp"))

    def test_no_compound_sensitive_or_identity_wording_shares_a_queue_group_with_a_plain_one(self):
        plain = {Q.signature({"label": p, "kind": "text", "options": []}, "Acme Corp")[0] for p in PLAIN_SOURCES}
        for label in NOT_PLAIN:
            with self.subTest(label=label):
                sig = Q.signature({"label": label, "kind": "text", "options": []}, "Acme Corp")
                self.assertTrue(sig is None or sig[0][0] != "plain", sig)
                self.assertTrue(sig is None or sig[0] not in plain, sig)

    def test_a_reordered_or_widened_compound_never_reuses_an_answer(self):
        for first, ans, asked in COMPOUND_PAIRS:
            with self.subTest(learned=first, asked=asked):
                question = q(asked, "text", [])
                rules = [learned(first, ans, "text", [])]
                f = resolver.resolve(question, {"rules": rules}, "Acme Corp")
                self.assertTrue(f is None or not f.how.startswith("saved rule"), f and f.how)
                a = Q.signature({"label": first, "kind": "text", "options": []}, "Acme Corp")
                b = Q.signature({"label": asked, "kind": "text", "options": []}, "Acme Corp")
                if a is not None and b is not None and a[0] == b[0]:
                    self.assertEqual(a[0][0], "exact")
                    self.assertEqual(A.plain_label(first), A.plain_label(asked))

    def test_identity_number_wordings_keep_their_number_words(self):
        for label in ("Driver license #", "Driver license ID", "Drivers licence ID", "DL #"):
            with self.subTest(label=label):
                self.assertNotEqual(A.concept_tokens(label), A.concept_tokens("Driver license"))
                self.assertNotEqual(A.plain_label(label), A.plain_label("Driver license"))

    def test_a_learned_rule_never_answers_a_sensitive_or_unlisted_question_even_with_its_wording(self):
        for label, kind, opts in SENSITIVE + UNLISTED:
            with self.subTest(label=label):
                f = resolver.resolve(q(label, kind, opts), {"rules": [learned(label, answer_of(opts), kind, opts)]})
                self.assertTrue(f is None or not f.how.startswith("saved rule"), f and f.how)

    def test_an_answer_the_person_saved_answers_its_exact_wording_only(self):
        for label, kind, opts in [("Are you currently serving a period of gardening leave?", "select", YN),
                                  ("Do you hold an active TS/SCI?", "select", YN), ("Please enter your initials", "text", []),
                                  ("Do you have a pet?", "select", YN), ("Assignment preference", "text", [])]:
            with self.subTest(label=label):
                rule = saved(label, answer_of(opts), kind)
                f = resolver.resolve(q(label + " *", kind, opts), {"rules": [rule]})
                self.assertEqual(f.option if opts else f.value, answer_of(opts))
                self.assertIsNone(resolver.resolve(q(label + " Please explain your answer.", kind, opts), {"rules": [rule]}))

    def test_the_question_queue_groups_only_allowlisted_questions_by_concept(self):
        a = Q.signature({"label": "Are you subject to any post-employment restrictions?", "kind": "select", "options": YN},
                        "Acme Corp")
        b = Q.signature({"label": "Are you subject to post-employment restrictions?", "kind": "select", "options": YN},
                        "Acme Corp")
        self.assertNotEqual(a[0], b[0])
        c = Q.signature({"label": "Are you open to working night shifts?", "kind": "select", "options": YN}, "Acme Corp")
        d = Q.signature({"label": "Can you work night shifts?", "kind": "select", "options": YN}, "Acme Corp")
        self.assertEqual(c[0], d[0])


class LearnEndpointGate(unittest.TestCase):
    def test_the_server_keeps_only_allowlisted_answers_whatever_the_page_reports(self):
        from jobwatch.ext import learn as ext_learn
        items = [{"label": label, "kind": "radio" if kind == "select" else kind, "options": opts, "values": [answer_of(opts)]}
                 for label, kind, opts in SENSITIVE[:40] + UNLISTED]
        items.append({"label": "Are you willing to relocate?", "kind": "radio", "options": YN, "values": ["Yes"]})
        found, skipped = ext_learn.candidates({"company": "Acme Corp"}, {"answers": items}, {"rules": []})
        self.assertEqual([c["label"] for c in found], ["Are you willing to relocate?"])
        self.assertEqual(sum(skipped.values()), len(items) - 1)


class AllowlistedStayPlain(unittest.TestCase):
    def test_allowlisted_wordings_are_learnable_and_plain(self):
        for label, kind, opts in PLAIN:
            with self.subTest(label=label):
                question = q(label, kind, opts)
                self.assertEqual(resolver.learn_block(question, "Acme Corp"), "")
                self.assertEqual(cls(question), "plain")

    def test_allowlisted_paraphrases_reuse_the_answer(self):
        for first, second, kind, opts, ans in PARAPHRASES:
            with self.subTest(asked=second):
                f = resolver.resolve(q(second, kind, opts), {"rules": [learned(first, ans, kind, opts)]})
                self.assertIsNotNone(f)
                self.assertEqual(f.option if opts else f.value, ans)

    def test_the_plain_wordings_stay_plain_learnable_and_reusable_in_other_words(self):
        for first, second in MUST_STAY_PLAIN:
            for label in (first, second):
                with self.subTest(label=label):
                    self.assertEqual(cls(q(label, "text", [])), "plain")
                    self.assertEqual(resolver.learn_block(q(label, "text", []), "Acme Corp"), "")
            with self.subTest(asked=second):
                f = resolver.resolve(q(second, "text", []), {"rules": [learned(first, "Test answer", "text", [])]}, "Acme Corp")
                self.assertIsNotNone(f)
                self.assertEqual(f.value, "Test answer")
                self.assertEqual(Q.signature({"label": first, "kind": "text", "options": []}, "Acme Corp")[0],
                                 Q.signature({"label": second, "kind": "text", "options": []}, "Acme Corp")[0])

    def test_how_you_heard_about_the_opening_is_still_answered_from_the_profile(self):
        for label in ("How did you hear about this position?", "How did you hear about this job?",
                      "How did you hear about this role?", "How did you hear about this position/job/role/us?"):
            with self.subTest(label=label):
                f = resolver.resolve(q(label, "text", []), {"how_heard": "LinkedIn", "rules": []})
                self.assertEqual(f.value, "LinkedIn")

    def test_a_sensitive_word_wins_over_the_allowlist(self):
        for label in ("Do you have a valid driver's license number?", "Current salary at your current employer",
                      "Have you worked with anyone at our company before?", "Website of your spouse's employer"):
            with self.subTest(label=label):
                self.assertNotEqual(cls(q(label, "text", [])), "plain")
                self.assertTrue(resolver.learn_block(q(label, "text", []), "Acme Corp"))


class DistinguishingTokens(unittest.TestCase):
    PAIRS = [
        ("Can you work in the U.S.?", "Can you work in the U.K.?"),
        ("Are you able to work in the U.S. without restrictions?", "Are you able to work in the U.K. without restrictions?"),
        ("Do you have a CDL-A?", "Do you have a CDL-B?"),
        ("Do you hold a CDL A license?", "Do you hold a CDL B license?"),
        ("Do you have experience with C?", "Do you have experience with R?"),
        ("Are you proficient in C++?", "Are you proficient in C#?"),
        ("Are you proficient in C?", "Are you proficient in C++?"),
        ("Do you hold an A level in Maths?", "Do you hold a B level in Maths?"),
        ("Do you have a CDL?", "Do you have a CDL-A?"),
        ("Can you work in the US?", "Can you work in the UK?"),
    ]

    def test_letters_symbols_and_country_abbreviations_keep_questions_apart(self):
        for a, b in self.PAIRS:
            with self.subTest(a=a, b=b):
                self.assertNotEqual(A.concept_tokens(a), A.concept_tokens(b))

    def test_skill_questions_with_other_letters_do_not_share_an_answer(self):
        for a, b in [("Do you have experience with C?", "Do you have experience with R?"),
                     ("Are you proficient in C++?", "Are you proficient in C#?"),
                     ("Do you have a CDL-A?", "Do you have a CDL-B?")]:
            with self.subTest(asked=b):
                self.assertIsNone(resolver.resolve(q(b), {"rules": [learned(a, "Yes", "select", YN)]}))
                self.assertNotEqual(Q.signature({"label": a, "kind": "select", "options": YN}, "Acme Corp")[0],
                                    Q.signature({"label": b, "kind": "select", "options": YN}, "Acme Corp")[0])

    def test_one_country_in_other_spellings_stays_one_concept(self):
        self.assertEqual(A.concept_tokens("Can you work in the U.S.?"), A.concept_tokens("Can you work in the USA?"))
        self.assertEqual(A.concept_tokens("Can you work in the US?"), A.concept_tokens("Can you work in the United States?"))
        self.assertEqual(A.concept_tokens("Can you work in the U.K.?"), A.concept_tokens("Can you work in the UK?"))
        self.assertEqual(A.concept_tokens("How did you hear about us?"), A.concept_tokens("How did you hear about us"))
        self.assertNotIn("unitedstates", A.concept_tokens("Tell us about yourself"))

    def test_articles_and_plural_marks_are_still_folded(self):
        self.assertEqual(A.concept_tokens("Are you a team player?"), A.concept_tokens("Are you team player?"))
        self.assertEqual(A.concept_tokens("Which language(s) do you speak?"), A.concept_tokens("Which languages do you speak?"))
        self.assertEqual(A.concept_tokens("Do you have a valid driver's license?"),
                         A.concept_tokens("Do you have a valid drivers license"))


if __name__ == "__main__":
    unittest.main()
