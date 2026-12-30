# How jobwatch fills an application form

Forms are filled in one place only: the person's own Chrome tab, by the jobwatch extension (`extension/`), after the person
pressed **Assisted apply**. The extension reads the form's fields from the page and asks jobwatch what to put in each one
(`POST /api/ext/plan`, `ext/plan.py`); jobwatch turns each field into a `Question` and asks `apply/resolver.py` for an answer.
No model or paid service runs at fill time: every answer comes from the person's own facts, their remembered answers, their
resume, or a fixed rule. The extension never clicks Submit; the person checks the form and submits it.

## 1. Where a form is filled

1. On the Jobs page or a job's page the person presses **Assisted apply** (`a[data-assist]`). The page asks the extension, through
   `window.postMessage`, to open the job; the extension reads the job from jobwatch (`GET /api/ext/job?id=<id>`, bearer token)
   and opens its apply address (else the posting) in a new tab right after the jobwatch tab, in the same window, and makes it the
   active tab. That tab is bound to the job by its tab id (at most 10 at a time, kept in `chrome.storage.session`), so several
   jobs can be filled side by side.
2. In the bound tab the extension reads the fields, gets the plan, uploads the resume, types the answers and reads every field
   back. A field whose value did not stick is reported as not filled. On a posting page without a form it may click that
   posting's own Apply control once and read the page again; a link to another site is never followed.
3. A CAPTCHA, an emailed code, a login wall or a closed posting is left to the person; the extension never solves, bypasses or
   clicks a check, never logs in and never creates an account.
4. What is recorded: the person's own Submit press in a bound tab is "Submitted by you"; a confirmation page seen after it is
   "Confirmed" with its wording; a bound tab closed with no Submit seen is an application event `closed_unsent` only (the job
   is not applied, and the jobwatch tab asks "Did you submit <title> at <company>?"). Filling alone never counts as applied.
5. Without the extension, nothing is filled: the posting opens in a new tab and the jobwatch tab offers **Copy answers** (the
   facts forms ask, to paste) and **I applied**.
6. Sites the extension never works on: LinkedIn, Indeed, Naukri, Glassdoor, Instahyre, Wellfound and Cutshort
   (`extension/src/shared/denylist.js`). A tab that moved to another site than the job's is left alone.

## 2. Name each field

1. The page's label, `aria-label` / `aria-labelledby`, the `legend`.
2. The placeholder, unless it is an example ("e.g. Acme Corp", an address, a number).
3. The field's `name` / `id` in words (`candidateFirstName` becomes "candidate first name"), without the words most of the
   form's fields share ("applicant" in `applicant.firstName`) and words such as "field" or "input" (`apply/labels.py`).
4. Rationalise: an unlabelled select right after the city is the state or province; two fields labelled "Name" become first
   and last name when their own placeholder, name or `autocomplete` say which is which.
5. The `autocomplete` attribute and automation ids are read separately as a second opinion; a hint that disagrees with the label
   gives no answer.

## 3. Find the answer: the source ladder

The first rung that gives an answer wins. A conflict anywhere gives no answer.

1. **Declared facts.** Demographic questions only ever get the "decline" option. Work authorisation and sponsorship come only
   from the person's declared status and lists (`apply/workauth.py`); pay only from their own numbers in a currency they gave
   (`apply/pay.py`). Consent boxes are ticked only when the person allowed it and the whole label is an understood wording, and
   never marketing, legal or substantive consents (section 4, "Consent boxes"). These are Profile, **Facts about me**. "The
   lowest salary you would accept", "minimum expected / acceptable CTC" and "salary floor" (resolver key `min_pay`) get the
   person's `min_pay` line in the question's currency (or their country's), never for a yes/no wording ("Is a minimum of 10 LPA
   acceptable?") or a part of the pay (base, bonus, equity), and a bare "Minimum salary" is left for them. The notice period is
   kept in days (`resolver.notice_days` reads "60", "8 weeks", "2 months", "immediate"); a box asking in weeks or months gets the
   whole number (a month is 30 days, a week 7) and nothing when it does not divide, and a choice list gets the option for the
   days even when the person typed "2 months".
2. **Exact remembered answer**: a saved rule whose pattern matches the question.
3. **Profile rules**: name, email, phone, links, location, education, notice period, languages and the rest of the answers,
   and the years per skill the person declared (`skill_years`, section 4, "Years with a skill").
4. **Similar remembered answer**, for allowlisted plain questions only (section 7): the same question in other words. Never for
   any question off the allowlist, and never for demographics, legal, criminal, work authorisation, sponsorship, pay, consent,
   declarations, identity numbers or questions naming the employer even when their wording touches an allowlisted concept.
5. **Resume inference** for a required question the profile does not answer, only when the owner turned on "Use answers
   from my resume without asking me" (the resume suggestions under Settings; answers key `resume_auto`, off by default). Off,
   the resume answers nothing on its own: every answer read there is a suggestion to confirm (`resume_infer.pending_suggestions`
   lists them all, confident ones included) and the field is left for the person with its "confirm resume suggestion" reason;
   on, the high-confidence ones fill (a resume can be misread, a skill someone only wants to learn, for example).
6. Otherwise the field is **left empty** for the person, and the plan names it with the reason. The person types it in the tab;
   for a plain question that answer is learned (section 7).
   The owner's own About me, Why I am looking and Projects texts (profile keys `about_me`, `why_looking`, `projects`) answer
   only whole plain wordings, as written (`resolver._own_text`, rung 3): "tell us about yourself", "describe yourself",
   "introduce yourself", "about you"; "why are you interested in this role", "why do you want to work here / at <asking
   company>", "why this company", "why <asking company>"; "describe a (side / recent / ...) project", "... you led". A
   length limit in the wording ("in 3 words", "max 200 characters") the text does not fit, a text naming another company
   (the owner's other employers, a company of the job store, a name before Corp / Inc / Ltd / LLC / Labs / Technologies /
   Industries in any case; a "max N lines" limit counts about 100 characters a line), a sensitive wording
   or a text over 2000 characters: the field is left for the person.

### Which resume is sent

The person may keep up to six resume variants besides their resume (Profile, Resume variants; `answers.json`
`resume_variants`: `{label, path, families, keywords}`). Before a job is planned or filled, `answers.answers_for_job(answers,
job)` makes a copy of the answers for that job only. The rule, in order:

1. No variants saved: the copy is the answers unchanged (nothing else differs anywhere).
2. Otherwise the variants are read in the person's order (the first six). The first one whose `families` share a family with
   the job's own (`job.families`, from matching) or one of whose `keywords` is a whole word or run of words of the job title
   is chosen. Title and keyword are compared in lower case with hyphens, slashes and underscores read as spaces, so "data"
   matches "Senior Data Engineer" but not "Database Engineer", and "machine learning" matches "Machine-Learning Engineer".
   Only the first match counts: when its file cannot be sent, the next match is not tried.
3. The chosen file is checked at that moment with the extension's file rule (an existing, readable, regular .pdf, .doc,
   .docx, .txt or .rtf file of at most 8 MB). It passes: `resume_path` in the copy is that file. No variant fits, or the file
   fails the check: `resume_path` stays the person's resume. Nothing in this step raises.
4. The copy carries the name of what was chosen (`answers.VARIANT_KEY`: the variant's label, or "default resume"); the
   resolver writes it into the resume file row of the application log ("resume file (Backend)", "resume file (default
   resume)"). Without variants the row reads "resume file" as before.

The same copy feeds the resume facts (section 3, rung 5), so inferred answers come from the file that is uploaded. It is used
by the extension's plan and download and by the Copy answers panel. The choice never changes the guards; it changes only the
file and what is read from it. The extension asks for the file of one job (`GET /api/ext/resume?job_id=N`, fetched again
for each new job), so it uploads the file its plan was built with; without a job id, or with an unknown one, it gets the
person's resume as before. Its upload row reads "resume file (Backend)" when variants exist.

## 4. Pick the option and score it

`apply/options.py`. Each candidate option is scored against the answer:

| score | when |
|---|---|
| 1.0 | same text, or the same known name ("USA" and "United States") |
| 0.9 | the option starts with the answer as whole words |
| 0.85 | the option contains the answer as whole words |
| 0.8 | the answer contains the option as whole words |
| 0.8 x overlap | otherwise, the share of words both have |
| 0 | a different known name, decline wording on one side only, or a negation on one side only ("Remote" and "Not remote") |

The best option must be the only one with its score (a tie is capped at 0.55) and must reach 0.6.

Yes / no questions use **polarity**: decline wording is its own class and is checked first; then a leading Yes / No; then
negation words ("I do not require sponsorship" is a No); then a first-person statement ("I will require sponsorship" is a Yes).
A statement option must share a content word with the question, so "I will need sponsorship" never answers "Are you
authorised to work?". A question asked the other way round ("Are you not willing to relocate?") flips the answer only when its
options are a bare Yes / No (or True / False, a checkbox, a text box); statement options ("I am not willing to relocate") say the
fact itself and are matched unflipped, and a Yes / No with a statement after it goes to the person. Work authorisation and
sponsorship asked the other way round are stricter (below). "Can you work without sponsorship?" is answered as "authorised and needs no sponsorship",
but statement options without a leading Yes / No for that two-fact question go to the person. A leading No with a "but" ("No, but I will in
the future") is mixed and answers neither way. A work-status question ("What is your work authorisation status?") whose options
are statuses gets only the option naming the person's declared status for that country. Numeric options ("2-3 years", "6+", pay bands)
pick the one range that holds the number (grammar below). Vocabularies: country names, aliases and codes (`synonyms.py`, `places.py`), the
degree ladder, notice period units, month names, phone dialling codes (`places.DIAL_CODES`).

**Work authorisation and sponsorship fail closed** (`resolver._wa_read`). A question that resolves to `authorized_to_work` or
`needs_sponsorship` (any country), or asks for a work or visa status, is answered on its own only when the WHOLE question is one
wording of this grammar; anything else goes to the person (no fill, listed as missing).

1. Normalise: HTML-unescape, NFKC, curly apostrophes to straight, whitespace folded. A label over 300 characters, or with a
   letter outside ASCII and accented Latin (another script), is never answered. "the States" means the United States. A long official name is the country ("United States of
   America", "Republic of India", "Kingdom of the Netherlands", "People's Republic of China", ... `places.short_country_names`).
   "At any point in the future" means "in the future". **The job's own country**: when the job's location (`job.location`)
   names one country (`places.country_of`), "in this country", "in the country (where / in which / which / to which) you are
   applying (for / to / in)", "in the country (where / in which / which / that) this / the job / role / position / opening is
   located / based (in)" and "in the country of this job / role" are read as "in <that country>" (`resolver._JOB_PLACE_RE`), and
   the answer's provenance says so ("the job is in India"). Without a job country none of these wordings is answered. A
   question that names no country ("Are you authorized to work without restriction?", "Do you require visa sponsorship?") is
   about the job's country: it is answered from the profile only when the job's country is known and is the profile country.
   When the job's country is unknown ("Remote", a location the place table cannot read) or is another country, it goes to the
   person (neither Yes nor No is given). A question naming a country the person declared ("in India") is answered whatever the
   job's location, and a rule the person saved for the question still answers it. `places.country_of` gives a country only when every comma part of the
   location is a known place, a way of working ("Remote", "Hybrid") or a code meaning that same country ("Bengaluru, Karnataka,
   IND", "Seattle, WA"); "Hyderabad, Sindh", "Victoria, Seychelles", "Kingston, Jamaica" and "Ontario, CA" (California, not the
   Canadian province) give none.
2. Places, on the whole label before anything is removed: every place named must be a country (a city-state's city counts as the country). A city, a region, or a capitalised
   name the place table does not know ("in Springfield") means no fill. A country the person declared nothing about gets no
   answer from the profile (`_auth_detail`).
3. Remove the country names, a parenthetical that names only visa types ("(e.g., H-1B, TN, E-3, or O-1)", "(e.g. H-1B visa
   status)": H-1B, TN, OPT, CPT, L-1, E-3, F-1, J-1, O-1, work / employment visa, visa status, visa transfer), and trailing hints: "(Yes/No)",
   "(Y/N)", "(answer yes or no)", "(required)", "(optional)", "*", a bare "Yes/No" or "yes or no" as the very last words, and the
   final "?", "." or ":". Any other parenthetical ("(i.e. without any visa sponsorship)", "(e.g. in the United States or
   Canada)", "(now or in the future)") means no fill; one holding only the country ("Visa status (Canada)") is the country.
   H-1B, TN, OPT, CPT, L-1, E-3, F-1, J-1 and O-1 exist only in the United States, so a parenthetical naming one makes the
   question about the United States as well: it is answered only when the person's facts for the United States give the same
   answer. A visa type outside a parenthetical ("Do you require H-1B sponsorship?") is not answered.
   "US" in capitals is the country when it follows "in", "the", "for" or "(" ("Sponsorship required for US?" is about the
   United States); anywhere else ("Will you require US to sponsor your visa?"), or in a label written all in capitals, it may
   be the pronoun and the question goes to the person. Only "us" in lower case or capitalised is the pronoun ("for us",
   "require us to sponsor").
   Anything left of `? ! ; : .` means a second sentence (a note, "If no, please explain", "Please select No if ...") and no
   fill. Other punctuation is ignored.
4. Asked the other way round: the question may start "Do / Does / Will / Would / Are / Is / Can / Could / Have / Has you not"
   or "Don't / Won't / Aren't / Can't / Haven't / Wouldn't / Doesn't / Isn't you". No other negation is allowed anywhere. The
   past tense ("Did you require sponsorship?") is never answered.
5. Drop the filler words: do does will would can could shall should are is am be you your yourself the a an to in for at here
   now or and future currently presently any time ("for us" too). What is left must be exactly one of:

| shape | what is left (after filler) | examples |
|---|---|---|
| authorised | [legally / lawfully] authorized / eligible / permitted / allowed / entitled work [legally / lawfully]; legally able work; have / hold [current] [legal] right work; have work authorization | "Are you legally authorized to work in India?", "Do you have the legal right to work in India?" |
| sponsorship | require / need [visa / immigration / employer / employment / work / company ...] sponsorship [[employment / work] visa [status] / work permit / employment] [work / maintain / obtain [lawful / legal] employment]; require / need work permit / visa [work]; require [company / employer / us] sponsor [work] visa; require us sponsor (you); [visa] sponsorship required | "Will you now or in the future require sponsorship for employment visa status (e.g., H-1B visa status)?", "Do you need visa sponsorship to work in India?" |
| combined | [legally] authorized / eligible / permitted / allowed / entitled / able work without [requiring / needing / need] [visa / employer ...] sponsorship / visa; have [legal] right work without ...; without ... (authorized / eligible ...) work; authorized work for any employer | "Authorized to work here without requiring sponsorship?", "Are you legally able to work in India without a visa?", "Without requiring sponsorship, are you authorized to work in India?" |
| unrestricted | an authorised wording followed by "without restriction(s)" (only asked the plain way) | "Are you legally authorized to work in India without restriction?" |
| status | [what] [current] work authorization [status]; work / visa / immigration / residency / residence / employment eligibility status | "What is your work authorization status in Canada?" |

Any other word left over means no fill: "temporary", "expire", "only", "specific", "previously", "ever", "relocation",
"citizen", "green card", "refrain", "decline", "whether", "know", "before", "sponsored", a company name, "on a full-time basis",
"without restrictions or sponsorship", "and do not require sponsorship". Two facts joined by "or" ("Are you authorized to work in
India or require sponsorship?") are left over too; only the combined shape asks two facts at once. The combined and status
shapes are never asked the other way round. The combined shape needs a word saying the person may work ("Can you work ...
without sponsorship?" reads as "able"); "Do / Would you work ... without sponsorship?" is not answered.

How each shape is answered:

- authorised / sponsorship, plain: the fact for the country named (or the profile country); a bare Yes / No, True / False, a
  checkbox or a text box gets the fact, statement options are matched on the fact itself.
- asked the other way round: a bare Yes / No, True / False, checkbox or text box goes to the person (which way it is meant is too
  easy to misread); statement options without a leading Yes / No ("I do not require sponsorship") are matched on the fact.
- combined: yes only when authorised and needing no sponsorship; Yes / No options only (statements go to the person).
- unrestricted: a declared `work_status` for that one country decides alone: citizen is Yes, "no right to work yet" is No;
  permanent resident, work visa, student visa or no declared status go to the person (a visa or a residence permit may carry
  conditions). Only a bare Yes / No, a checkbox or a yes / no box; the profile's yes / no answers must agree.
- status: only a status option list (`_status_option`), with the person's declared `work_status` for that country; undeclared,
  or a Yes / No list, goes to the person.

The options are checked too. Any option naming a status (citizen, national, green card, permanent resident, resident, visa
holder, H-1B, TN, OPT, EAD, refugee, asylum, dependent, spouse) on a question that is not a status question goes to the person:
"Yes, I am a U.S. citizen" or "No, I have a green card" is not the yes / no fact. Every country an option names must be the
country the fact is for (the question's country, else the profile country), and an option naming a city or a region goes to the
person: "Yes, I am authorized to work in the US" never answers "Are you legally authorized to work?" for a profile in India.
A statement option, or the words after an option's leading Yes / No, may use only a small vocabulary (`resolver._STATEMENT_WORDS`:
I, am, is, are, do, does, will, would, not, no, never, need, require(d), sponsorship, visa, authorized, authorization, work,
legally, legal, right, have, has, in, the, a, an, to, this, country, now, currently, employment), country names and a "(please
explain ...)" note; any other word ("Yes, temporarily", "Yes, under DACA", "Yes, in the future", "Yes, O-1 visa") sends the
question to the person.

Statement options must be about the fact asked (`resolver._topic_fits`): a sponsorship question never picks an option about being
authorised, and an authorisation question never picks one about sponsorship, a visa or a permit. A Yes / No in front of a
statement must agree with it (`resolver._tail_conflict`): under Yes the statement may not be negative ("Yes, I do not need it"),
under No it may not affirm the fact ("No, I need it"), and it may never be about the other fact; for the combined shape any
statement about either fact goes to the person.

A saved Yes / No is used as is when it is one of the options. Otherwise, on a question with a negation in it, it is never mapped
onto statement options; on a work-authorisation (plain or combined) or legal question it maps only onto the one option leading
with that word whose statement does not say otherwise ("No - I am a citizen" for a saved No to "Do you require sponsorship?").
A hand-written pattern rule answers a work-authorisation question only in the plain shape; a rule the person saved for that
exact wording still answers it. An office or location question about eligibility or work authorisation ("Are you eligible to
work from our Seattle office?") is never answered from where the person lives.

**Numeric options** (`options.number_range`, `options.pick_number`). An option is read as a range in days or years:

| option wording | range |
|---|---|
| "1-3 years", "1 to 3 years", "9- 12 yrs" (a unit after the last number belongs to both) | 1 to 3, both included |
| "Less than / under / below / fewer than 1 year" | from 0 up to 1, 1 left out |
| "Up to / within / not more than / max 30 days" | from 0 up to 30, 30 included |
| "More than / over / above 2 months" | above 60 days |
| "5+", "5 or more", "at least 5", "5 and above", "Three plus years" | 5 and up |
| "30", "1 month", "One year" | exactly that (month = 30 days, week = 7, year = 365) |
| "Immediately", "Immediate", "Fresher", "No experience", "None", "Zero" | 0 |

Number words zero to twenty count as digits before a unit or a range word ("Three plus years", "One to two years"). The answer
is the one option that is exactly the number, else the one range holding it. When several hold it and all are nested the
same way, the tightest wins: all starting at 0 ("Within 1 month", "Within 2 months" for 30 days) the smallest top, all open
upwards ("5+", "8+" for 9) the largest bottom. Ranges that only touch ("0-30 days" and "30-60 days" for 30), a number in a gap
("Under 30 days", "31 - 59 days" for 30) or a mix of shapes give no option.

**Notice and experience wordings.** "Possible start date / Notice period" and "notice period / earliest joining date" in a text
box get the notice period ("30 days"). The total years of experience answer a box only when its whole wording is a plain
total-experience one (`resolver._PLAIN_YOE_RE`): "(total / overall) years of (professional / work / relevant / industry)
experience", "how many years of (...) experience do you have (in total)", "total (work / professional) experience
(years)", "total or overall (work) exp (in months)", "years of experience in total", "experience in years", "how many years
have you been working (professionally)", "work experience (years)". Any other wording waits for the person, also when it may mean
the total ("How many years in
IT?", "Years in the industry"): a question about part of a career (in or outside a country, remotely, as a team lead,
part-time, freelance, unpaid, after a career break, with children) or about where someone lived, a visa or a marriage
never gets the total. A question naming a known skill ("How many years have you used Python professionally?") is not the
total either. A box asking for months ("Total experience (months)")
gets the years x 12 when the result is whole months; a box asking for weeks or days, or for years and months, a list of
choices in months, or a yes/no question in a text box gets nothing. A threshold ("Do you have 5+ years of experience?") is
answered from the total only when every other word is about total experience (`resolver._total_threshold`: "5+ years of
professional experience?"); a limit or a negation ("no more than", "not more than", "at most", "up to", "less than", "fewer
than", "under", "below", "maximum", "within", "in the last", "not", "never") next to a number of years is never read as a
threshold and goes to the person. A text notice box asking for months or weeks, or for the last working day, gets nothing
(the notice period is in days; a last working day is a date). "Current / previous company", "current organisation", "most
recent employer" are the current company, except a label about a reason, leaving, a duration, notice, headcount, size, a
manager, a contact, a reference, a phone, an e-mail or an address, a yes/no question ("Can we contact your current
employer?") or the company's pay, notice, location, website, size or industry. A phone or e-mail label about an employer, a
company, a manager, a reference, a recruiter or an emergency contact never gets the person's own.

**Pay in a scale.** A text box naming lakhs anywhere ("(in lakhs)", "in LPA", "[Lakhs]", "- Lakhs", "(₹ in Lakhs)") gets the
rupee amount in lakhs (1800000 is "18"); one naming crores ("in Crores", "(in Cr)", "(INR crore)") in crores (2400000 is
"0.24"); "(in thousands)" in thousands (`pay.in_label_scale`). Lakhs and crores only for rupees; a label naming two scales
("lakhs or crores"), offering the full amount as well ("INR or LPA", "in full") or a number that would need rounding past two
decimals goes to the person, and so does take-home, in-hand or net pay (it is not the yearly package), and a monthly or hourly
box is never answered from the yearly figure (monthly pay in hand is not the yearly package divided by 12). A select or
multi-select of bands (`pay.pick_band`, current pay too) takes the one band holding the yearly amount, once; a multi-select
that is not a list of bands gets nothing. "CTC you are seeking" is the expected pay. The fixed or base part of the current
pay ("Current CTC (fixed component)", "Current base compensation") comes only from `current_fixed_ctc` in the answers; a
variable, bonus, equity or mixed part goes to the person.

**Years with a skill.** The person may declare `skill_years` in the answers: "Python: 4; AWS: 3" or one "skill: years" per line
(`resume_infer.parse_skill_years`; a name of letters, digits, spaces and `+ # . / -` up to 40 characters, a number from 0 to
60, optionally "years"; a known skill's alias counts as the skill, "k8s" is Kubernetes; a line that does not fit, or a skill
given twice, is rejected and returned for the person to fix). A question naming exactly one skill the person declared, with
"experience", "worked", "used" or "using" in it and no essay or details wording, is answered from it: a years text box or the
range holding the years (x 12 in a box asking for months only), and a threshold ("5+ years with Kubernetes?") compared with
those years rather than the total, but only when the whole wording is a plain one about that skill
("How many years of experience do you have with X?", "Years of X", "Do you have 5+ years
of experience with X?"); years of part of the work with it ("... in a team lead role", "... managing X developers", "...
in the United States", "How many years since you last used X?") wait for the person. A years rule accepted from the resume
suggestions answers only such a plain wording too. Two
skills named ("Java with Selenium"), a skill not declared, or a question about the level ("What is your experience in SQL?")
is never answered from the total or as 0; resume inference (rung 5) still applies at its own confidence.

**Web-address fields.** A field whose own type is a web address (Ashby "Url", an `<input type=url>`) takes only the person's
LinkedIn, GitHub or website address, chosen by its label ("LinkedIn Profile", "GitHub", "Portfolio", "Personal website"), with
"https://" added when the saved address has no scheme. A label about a company, employer, project, demo, sample, article,
paper, video, product, app or referral, or any other label, goes to the person.

**Consent boxes** (`resolver._consent_answer`), only when the person turned consent on, and only for an allow-list of
understood wordings (`resolver._CONSENT_SHAPES`): the WHOLE label, lowercased with its punctuation dropped, must be one of
them (or two joined by "and"). They are: having read, understood, accepted, acknowledged or agreed to a privacy policy /
notice / statement, a data protection notice or the terms of use / service / conditions ("I have read and agree to the
privacy policy", "Do you agree to our privacy notice?", "Please acknowledge that you have read the candidate privacy
notice"); consenting to the processing or storage of one's personal data for this application, optionally "in accordance
with" such a notice or for up to 999 days or months ("I consent to Acme Corp processing my personal data in accordance with the
Privacy Policy"); confirming that the information given is true, accurate, correct or complete ("I confirm the information I
provided is accurate"); or only the name of such a notice ("Privacy Notice", "GDPR consent", "Candidate Privacy Statement
Acknowledgement"). A company name of up to three words may stand before the notice. "We value your privacy" and "The personal
data that you provide for your application will be processed in accordance with our privacy policy (and retained for 90
days)" in front are a notice and are not counted. Anything else stays for the person: a label over 250 characters, a bare
"I agree" or "I agree to the terms" (whose terms?), and any label with a word in `resolver.NEVER_TICK_RE` anywhere:
recording, artificial intelligence, automated decisions and machine learning, note-takers and transcription, arbitration, class-action and jury
waivers, releases, claims and indemnity, statements under penalty or perjury, certifying, attesting, declaring,
"represent and warrant", signatures, criminal history, citizenship, residence, immigration, visas, sponsorship, work
authorisation and eligibility, pay, checks and screening of any kind (background, credit, drug, medical, identity,
references), conditions or contingencies of an offer or of employment, relocation, on-site or in-person work, travel,
licences, age, sharing, selling or transferring data, third parties, years of retention, marketing and future contact,
termination, disqualification, exclusivity. A chosen option must itself only say yes (a bare "Yes", "I agree", "Acknowledge/
Confirm", "I have read and agree to the terms above."). One check is accepted: the short acknowledgement that a background
check will be done (`resolver._BACKGROUND_ACK_RE`: "I understand that a background check will be performed (if I receive an
offer)"), with nothing released, waived, authorised, agreed or made a condition; any longer wording stays for the person.

**Final confidence** = field classification (profile or rule 1.0, saved rule 0.95, similar question 0.95 or 0.9, resume 0.85)
x option score.

| band | confidence | what happens |
|---|---|---|
| high | 0.75 and above | filled |
| review | 0.55 up to 0.75 | required: listed in `plan.missing` ("check the closest match (...)"); the extension fills it and the person checks it before Submit. Optional: left blank |
| blank | under 0.55 | not filled; a required one is named for the person |

## 5. Location type-ahead

`apply/location.py`. Many forms ask for the city in a box that offers suggestions, and several towns share a name.

1. Type the city alone, key by key; then "City, Region"; then "City, Country".
2. Poll the suggestions for up to about 6 seconds, until two reads agree.
3. A suggestion counts only when its first comma part is the city (or another name of a listed city). It is dropped when it
   names another country, another region of the person's country, or a state or province code of another country
   ("London, ON" for a UK profile), a UK nation or county other than the person's ("Cambridge, Cambridgeshire" for a US
   profile), or a code jobwatch does not know (an unknown code counts as another place). Naming their region or country adds
   to its score; regions include US states, Canadian provinces, Indian and Australian states, German Länder and UK nations and
   counties. A parenthetical stays part of the name: "Bengaluru (Bangalore)" counts only because both names are the city. In
   the extension a "City, X" suggestion is taken without naming the country only when no suggestion for the city names another
   country's state, province, country or ISO code; the profile country decides an ambiguous code ("IN" is India for an India
   profile, Indiana otherwise). Otherwise the field is left unfilled naming the suggestions seen.
4. Click only a unique winner. When the profile has a region, a lone suggestion must name that region or the country; a bare
   city with nothing after it is taken only when it is the only suggestion. With no region in the profile, a suggestion must
   name the profile's country or only regions jobwatch places in that country (or nothing after the city): a suffix jobwatch
   does not know counts as another place ("Hyderabad, Sindh" for an India profile, "Cambridge, Waikato" for a UK one,
   "Hamilton, Bermuda" for a Canada one). The UK's nations are distinct places: a Scotland profile never takes "Glasgow,
   England". "Frankfurt am Main" (and "Frankfurt a.M.") is the profile's "Frankfurt" when region and country agree;
   "Frankfurt (Oder)" never is. The extension applies the same filter to a single suggestion as to several.
5. A suggestion chosen before on the same site for the same query (`answers.json` `place_choices`) is sent along only when it
   names no other region or country than the profile's (the person may have moved): the extension plan applies that check
   before it sends `context.remembered` (`ext/plan.py`). The extension does not read `context.remembered` yet
   (`content/fill.js`) and never stores a pick.
6. Still several left: the field is left for the person ("several places match your city: add your region"). Never the first suggestion,
   never Enter.
7. A tie for the best score is settled only among the tied suggestions in which every comma part is the city (any listed
   spelling), a district places.py lists for that city (`places.DISTRICTS`: "Bengaluru Urban"), the person's region (any region
   of their country when the profile has none) or their country (name or code, "IND" too); with a region in the profile the
   suggestion must name it. When those name one region, the one with the fewest parts is clicked (then the first by name, so the
   order the site lists them in does not matter): Lever's "Bengaluru, Bengaluru Urban, Karnataka, IND" and "Bengaluru,
   Bangalore, Karnataka, IND" are the same city, and "Bengaluru, Bangalore, Karnataka, IND" is clicked. Suggestions naming two
   regions ("Aurangabad, Maharashtra" and "Aurangabad, Bihar" for a profile without a region) stay with the person.
8. With a region in the profile, a suggestion holding a part jobwatch does not know scores nothing unless it also names that
   region: "Beṅgalurū, Paramākūdī, Ramānāthpuram, Tamilnaadu, IND" may be another state, so it never beats "Bengaluru, Tamil
   Nadu, IND", which names another state and scores nothing either.

## 6. Fill, read back, hand over

1. Upload the resume first, let the site re-read it, then fill the rest; the page may overwrite fields from the resume.
2. Read every widget back (value, selected option text, checked state); a mismatch counts as unfilled.
3. Let the DOM settle and read text fields again: a later field can reset an earlier one.
4. Then the tab is the person's: the extension shows what it filled and what it left (the fields named in `plan.missing`, a
   field that did not stick, a CAPTCHA or code step on the page). It never clicks Submit or any control that could send the
   application, and the server's plan never allows a submit.
5. The person's own Submit press in that tab (a trusted click on the form's Submit control or a form submit, `content/learn.js`)
   is reported as stage `submitted_by_you`; a confirmation page or message seen afterwards (`content/gate.js` `awaitOutcome`)
   as stage `confirmed` with its visible wording; the bound tab closed with no Submit seen as stage `closed`
   (`POST /api/ext/result`, `ext/outcome.py`). Only `submitted_by_you` and `confirmed` change the job's status (UNCONFIRMED via
   "you", then SUBMITTED); `closed` only adds the application event `closed_unsent`.

## 7. Learning from what the person types

Only allowlisted plain questions are learned from typing or reused on similar wording. Every other answer is remembered only
when the person saves it as an answer in jobwatch (Profile), and then only for that exact wording. The
check fails closed: a question is plain only when the WHOLE question is one concept below AND no sensitive classifier flags
it, so a new kind of question is never learned until a concept is added here and in `resolver._PLAIN_CONCEPTS`.

The whole question must be one concept (`resolver._plain_concept`). The label is HTML-unescaped, lowercased, curly quotes
straightened, "(optional)" / "(required)" and trailing `*`, `?`, `.`, `:` dropped; a `?`, `;`, `:` or `!` left inside it, or
"e.g." / "i.e." / "etc", means a second thing is asked and the question is not plain. `#` becomes "number", `&` "and", `/`
"or", then punctuation goes (`answers.plain_label`), "'s" and apostrophes go, "on site", "full time", "part time" and "fixed
term" become one word each, and these filler words are removed: please, kindly, your, the, a, an, what, which, is, are, do,
does, did, you, have, has, can, will, would, for, this, our, about, to, of, in, at, on, with, as, if, any, enter, provide,
select, choose, state, tell, us, me, my, i. What is left must be matched in full (`re.fullmatch`) by one concept's pattern,
which lists its allowed words explicitly; any leftover content word fails. "and" / "or" are allowed only between the
concept's own words ("full-time or part-time", "remote, hybrid or on-site", "city and country", "first and last name",
"Portfolio/website"), never between two clauses, so a compound ("Your age and current city", "Pseudonym or maiden name",
"Are you willing to relocate, and are you married?", "Earliest start date given your pregnancy", "Time zone and whether you
have a green card") is never learned or reused in any order. A question in
another language is not plain. Identity numbers are never learned or reused: a question naming a licence, passport, permit,
SSN, national ID, Aadhaar, PAN or tax ID together with `#`, "ID", "no", "number" (including "state and number") is an
identity question, and its "id" / "#" words stay in its tokens so it never shares an answer or a group with "Do you have a
driver's license?".

| concept | example wordings | why reuse is safe |
|---|---|---|
| profile link | LinkedIn profile URL, GitHub URL, Portfolio/website, Link to your personal website | a public address the person publishes anyway |
| name | Preferred name, Full legal name, Nickname, Pronunciation of your name | the person's own name, the same on every form |
| current employer | Current company, Most recent employer | a fact of their resume, not a judgement |
| current job title | Current title, Most recent role, Job title | a fact of their resume |
| current location | Current location, City, Where are you based?, Time zone | where they live, already in the profile |
| availability | Notice period, Notice period (in days), Earliest start date, When can you start? | the same answer for every opening at one time |
| work arrangement | Are you willing to relocate?, Preferred work arrangement, Remote, hybrid or on-site?, Willing to travel up to 25%?, Weekends? | a working preference, not a legal statement |
| how you heard | How did you hear about us?, How did you hear about this position/job/role/us?, Where did you hear about the job? | the same channel answer across forms |
| languages | Which languages do you speak?, Languages spoken | a skill fact |
| driving licence | Do you have a valid driving licence?, Driver's license class, Do you hold a Class B CDL? | a held document; any question about its number, points, endorsements or offences is not this concept |
| education | Highest level of education, University, Field of study, Graduation year | a resume fact |
| total experience | Total years of experience, Total experience, Overall work experience | a resume fact |
| contact preference | Preferred method of contact, Do you prefer to be contacted by email or phone? | the person's own preference |
| employment type | Open to contract roles?, Employment type, Full-time position? | a working preference |
| skill experience | Experience with Kubernetes?, Proficiency in SQL, Have you used Ruby on Rails?, Which tools have you used? | a skill fact about ONE known tool or skill (`resolver._known_tool`); C++, C#, R and Go stay distinct words |

The object of a skill experience question must be a known tool or skill, by construction: a name or alias from
`apply/resume_infer.SKILLS` or the compact list `resolver._TOOLS_EXTRA` (languages, frameworks, databases, cloud, devops,
testing, data and ML libraries, design tools, agile / scrum / kanban and similar methods), normalised like the question; a
known tool with a version (python3, vue3, html5); a short code of letters and digits up to four characters (S3, EC2, ES6);
or a C++ / C# style name written with its `+` or `#`. Any other word ("Have you used cocaine?", "Experience with depression",
"Knowledge of Islam", "Proficiency in Hebrew") is not plain: it is answered only from its exact wording and never learned.
Spoken languages are the languages concept only. A label longer than 160 characters or 16 content words is never plain, and
the concept patterns have no ambiguous repetition, so a hostile page cannot stall the plan request with a long label.

A generic follow-up whose meaning comes from the question before it (`resolver.follow_up`: "If yes, please explain", "If
other, please specify", "Please provide details", "Other (please specify)", "Additional information", "Anything else?",
"Comments") is never learned, never remembered (not even for its exact wording) and never reused in other words: its answer
goes with its own job only. "Cover letter" and "Why do you want to work here?"
keep their own rules.

Rarer plain wordings with words of their own ("Would you be open to relocating to Berlin?", "Experience in UX design",
"Fluent in German?") are not plain: they are answered from their exact wording only. That over-blocking is deliberate.
Learned rules are capped at `answers.MAX_LEARNED` (300); the oldest learned rules go first, and a rule the person saved, or a
learned answer they approved (it becomes a saved rule), is never dropped. Rules the person saved come before learned ones: a
learned rule never overrides or shadows them, and saving an answer replaces a learned rule for the same wording whatever its
options.

Essays and self-ratings keep their own narrower rule (the same concept words only) and must also pass the not-sensitive check.

1. The extension sends only the values of fields the person changed with a trusted input or change event outside the helper's
   own actions (`content/learn.js`). A value the site or an autofill put into a field, even one they clicked into, is never sent.
   An answer chosen by mouse in a custom widget (a react-select list, role=radio or role=option, Yes / No buttons) counts when a
   trusted click landed inside that entry and its value now differs both from the value it had when the helper handed the form
   over and from its value at the first click; the server still applies `learn_block`.
2. On Submit (a trusted click or a form submit) every field they changed goes. Leaving the page and the draft the service worker keeps
   for a closed tab carry only fields whose trusted `change` fired: text half typed in an abandoned tab never becomes a rule.
3. `resolver.learn_block` refuses every question whose reuse class (`resolver._reuse_class`) is not "plain": every question
   off the allowlist above, and among the rest legal questions,
   attestations and certifications, e-signatures and "type your name to sign", termination or dismissal history, non-competes,
   garden leave and notice restrictions, conflicts of interest, union membership, military service, public or government
   officials, security clearance, criminal, pending charges and background questions, health and medical conditions, consents, demographics, disability, veteran status, work authorisation, sponsorship, pay, identity numbers,
   relationships with the employer, questions about the employer or naming it, essays and self-ratings. Those are answered only
   by the person, in the form, every time (or from an answer they saved for that exact wording).
4. A plain answer becomes a remembered rule at once (removable under Profile); one that would change a remembered answer is
   kept apart as pending (`answers.json` `pending_rules`) and is never used until the person approves it. A learned rule
   answers only its own wording and only a plain question; other wordings only through the guarded similar-question path (`resolver._similar_rule`). A rule the person saved is marked `exact` and answers only
   that whole label (case, punctuation, `*` and "(optional)" aside), never a longer question that contains it: "Age" never
   fills "Expected wage", "Travel" never answers "Have you travelled to Iran?". A hand-written pattern such as "pets" still
   matches inside a longer question, and so does an older unmarked one-word rule, which cannot be told apart from one.
5. Answers for one job (`answers.json` `job_answers` = `{"<job id>": [rule, ...]}`, saved by `answers.keep_job_rules` under
   `answers.LOCK`) are put before the remembered ones by `answers.answers_for_job` and leave every other job's out; at most 40
   rules per job and 1000 jobs are kept (the job saved longest ago goes first), and a job that is done drops its own.

The answers bank (`answers.json`) is written through a temporary file of its own, flushed to disk, then replaced at once
(retried briefly when another program holds the file open); every read-modify-write in jobwatch holds `answers.LOCK`. The
command-line setup (`cli.setup_cli`) is a separate process, so that in-process lock does not cover it: run it while jobwatch
is not running.

## Safety lines (never crossed)

- Salary and work authorisation only from the person's declared facts; no similarity reuse for legal, EEO, disability,
  veteran, criminal, consent or attestation questions; consents never ticked unless the person allowed it and the whole label is
  an understood wording; marketing never.
- The extension never clicks Submit and the server never allows a submit. Filling is never recorded as applied.
- Stop on a CAPTCHA or an emailed code; never solve, click or bypass one. Never log in or create an account. No stealth or
  human-mimicking input, no hidden or telemetry field written.
- Never on LinkedIn, Indeed, Naukri, Glassdoor, Instahyre, Wellfound or Cutshort.

## Extending it

- A new wording for yes / no: add it to `options._LEAD_YES_RE`, `_LEAD_NO_RE`, `_NEG_RE` or `_AFFIRM_RE` and a row to the tables
  in `tests/apply/test_options.py`.
- A new country alias: `synonyms.GROUPS` (mirrored in the extension) or `places._COUNTRIES`; a dialling code:
  `places.DIAL_CODES`; a city: `places._CITY_TABLE`.
- A new profile question: a regex in `resolver._STD` and a key in `answers.default_answers`.
- A new learnable concept: a row in `resolver._PLAIN_CONCEPTS`, the table in section 7, and wordings both ways in
  `tests/apply/test_reuse_allowlist.py`.
- Keep every new rule unambiguous: when two options fit equally well, the answer is no answer.
- Measure a change on live forms with `scripts/coverage_audit.py` (read-only public reads, no browser, nothing filled or sent):
  it plans a seeded sample of postings with a fake profile and a synthetic resume and prints the share of fields each vendor
  could fill and why the rest are left for the person. `--save-forms` keeps the forms read and `--from-forms` plans them again
  offline, so a resolver change can be compared on the very same postings.

## Vendor notes

What the extension leaves for the person on the vendors it fills, from forms recorded on real apply pages on 2026-12-28 (GET
only, fake identity, nothing submitted):

- Every vendor: consent and terms boxes follow the consent rule above (most stay for the person), CAPTCHA widgets (reCAPTCHA,
  hCaptcha, Turnstile, Keka's picture CAPTCHA) are never touched, honeypot, token and behaviour-signal fields are never
  written, a cookie banner is never clicked (a cookie choice is the person's).
- Workable: the custom selects are comboboxes inside `[data-ui=<id>]`; YES/NO questions are `div[role=radio]` wrappers. Phone,
  date, multiple choice and education or experience groups are left for the person.
- Ashby: Location and select boxes have no id or name; the filler finds the one visible control inside the field's
  `[data-field-path=<question>]` entry. A toast saying an upload failed makes that file a failed field.
- Greenhouse: the file input disappears once a file is chosen; a file counts as attached only while its input holds it or the
  upload widget shows its name with no refusal next to it. A resume never goes into a cover-letter or transcript input.
- Lever: its location box lists the same city twice ("Bengaluru, Bengaluru Urban, Karnataka, IND" and "Bengaluru, Bangalore,
  Karnataka, IND"); section 5, step 7 settles that tie.
- Teamtailor, Personio, Breezy, Pinpoint, Keka, Freshteam, Jobvite and JazzHR: no install-time site access for the extension
  (`sites.TENANT_HOSTS`: every company has its own subdomain of a shared host); the extension asks for that one site when a job
  there is opened. Expected-salary groups, multi-step forms, language multi-selects, education rows and skills tag boxes are
  left for the person.

## Not verified without a real browser

- The extension's tab handling (a new tab next to the jobwatch tab in the same window, several bound tabs at once, a service
  worker restart while tabs are open) is covered by the extension's own tests with a fake browser; it needs a check in real
  Chrome on Windows.
- No vendor's real confirmation page has been seen after a real submission, so "Confirmed" depends on the usual confirmation
  wording and address patterns (`extension/src/shared/captcha.js`); when none is seen, the person's Submit press still records
  "Submitted by you".
- How each vendor's own scripts react to filled values (react-select lists, intl-tel phone widgets, Dropzone uploads, resume
  parsers that rewrite typed fields) is known only from the recorded markup.
