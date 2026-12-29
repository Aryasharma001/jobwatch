# jobwatch: what it is, what is done, and what "MVP complete" means

This file is the loop's single source of truth: the definition of the MVP, the evidence behind it, and the status of every item.
Every claim is tied to code or to a measurement; "S" marks a suspicion that was not proven. Updated after every review round.

## 1. The product in one paragraph

jobwatch is a local app (`python run.py`, stdlib only, Windows 11 + Chrome in mind) that reads software jobs from public ATS boards,
feeds and a few employers' public careers lists, scores them against the owner's own location, level and role filters, alerts, and
applies: by itself with a pool of up to ten headless browsers on Greenhouse, Ashby, Lever and Recruitee (Workable and eight more
vendors fill and hand over), through a browser extension on other sites, through an opt-in LinkedIn Easy Apply lane, and on the
signed-in sites the owner turns on (LinkedIn, Naukri, Indeed, Glassdoor, Instahyre, Wellfound, Cutshort and other sites without a
form filler, such as a Workday or iCIMS employer): there, in its own window where the owner signed in, it searches the seven boards
for the owner's roles in Auto mode and applies, in every fit tier, within the owner's filters and each site's daily limit. It
answers questions from the owner's declared facts and remembered answers, never guesses legal, equal-opportunity,
work-authorisation, pay or essay answers, never solves a CAPTCHA or a security check, never types a password, logs in or creates an
account for the owner, and reports SUBMITTED only when a confirmation is recognised.

## 2. The owner's goal and what the evidence says about it

Goal: "auto apply all the 10,000+ jobs overnight". Measured and reviewed limits (2026-12-28):

* Defaults: 10 applications a day, one application per company per 7 days (`models.py`, `engine.PACING_DEFAULTS`).
* Real forms: on a seeded sample of 108 live India-located software postings (seed 11; jobwatch's real form reader and planner, a
  complete fake profile, no browser, nothing sent) 33 of 108 (31%) are fully fillable at cold start, measured after the iteration 3
  safety fixes. On the same sample: 30 of 108 (28%; Greenhouse 22%, Ashby 16%, Lever 43%) before iteration 1, 37 of 108 (34%;
  Greenhouse 28%, Ashby 29%, Lever 46%) after it, then 33 of 108 (31%) after iteration 3, because each posting it lost had relied on
  an answer that was wrong or a guess. The rest stop on company-specific questions, essays (never invented) and skill-specific
  years; the Ashby `Url` field gap is closed. Questions answered once are remembered, so the share grows with use.
* Throughput ceiling of the pool: about 600 applications an hour, about 5,000 in an 8-hour night, before any stop.
* Outside evidence: bulk volume yields little, and ATS vendors and employers are adding bot and fraud signals; quality, honest
  statuses and answered-once memory matter more than raw volume.

## 3. MVP definition (all must hold)

An MVP is complete when the owner can set jobwatch up once, leave it running overnight on the Windows laptop, trust that it will not
misbehave, and read an honest report in the morning.

| # | Criterion | Check |
|---|---|---|
| M1 | Overnight survivability: stays awake while applying, one instance only, a clean stop never burns attempts, a wake-up does not time out every job, safety re-checks fail closed, no alert flood | tests for each; no known P0/P1 from the engineering review left open |
| M2 | Morning report: a "Last night" view of sent / not confirmed / needs you / errors by vendor / skipped, plus sleep, restart and stall events | page + data tests; numbers agree with the dashboard |
| M3 | Tonight forecast and "Before tonight": the expected number, the limit that binds it, and the questions that unblock the most jobs | page + tests |
| M4 | Coverage: common standard questions resolve from declared facts; measured fillable share goes up on the same audit sample with no safety line weakened | `scripts/coverage_audit.py` before/after |
| M5 | Vendors: every site jobwatch reads is either filled, handed over, or left alert-only with evidence from the real page | per-vendor evidence + fixtures |
| M6 | UI honest and calm: no contradicting numbers, accurate copy, short pages, polish pass done | review + UI tests |
| M7 | Diagnostics: a log file, a copyable diagnostics bundle, a stall alert | tests |
| M8 | Limits explained: cap, cooldown, hours, workers shown in one place with a plain "what will happen tonight" | page |
| M9 | Quality gate: full suites green on both interpreters, Node tests green, docs match behaviour, hygiene scan clean | verify skill output |

## 4. What is done (before this loop), with evidence

* Discover: 20+ sources, a 2,921-board registry, leads, search hand-off, off-limits sites never fetched (`sources/`, docs/SOURCES.md).
* Score: tiers, hard/soft gates, scope (`matching.py`, `Profile.auto_scope`), posting-age gate, applying hours.
* Apply: ten-worker unattended pool, vendor limit, circuit breaker, answered jobs, submit marker written before the click,
  confirmation-only SUBMITTED (`applyqueue.py`, `apply/runner.py`).
* Answers: layered resolver, reuse classes, work-authorisation table, pay and place logic, grouped Needs you questions
  (`apply/resolver.py`, `apply/workauth.py`, `web/routes/needs.py`).
* Track: application record and daily summary (`record.py`, `daily.py`); the recorded outcomes were removed on 2026-12-29
  (iteration log).
* Extension (Edge/Chrome MV3) and an opt-in LinkedIn lane.

## 5. Iteration log

### Iteration 0 (2026-12-28): baseline review

Two independent reviews (product, engineering) plus real-site recon and a live-form coverage audit. Findings that define iteration 1:
no sleep prevention; no single-instance lock; a clean stop burns attempts; safety re-checks fail open; loud modal alert per stopped job;
no morning report or forecast; Ashby `Url` unsupported; per-job log retention too small for a night; tracker CSV rewritten on every
write; disk growth; extension takes jobs from the pool. Status: see sections 6 and 7 as iterations land.

### Iteration 1 (2026-12-28): overnight survivability, coverage, vendors, pages

Built: keep-awake while applying (Windows), one instance only, a clean stop never spends attempts, wake-up does not time out every
job, safety re-checks fail closed, durable Submit marker, stall alert, alert rate limits and quiet nights, tracker CSV debounce,
retention for a whole night, disk hygiene, diagnostics bundle and log file, practice mode, applying hours in every lane, the pool
before the extension, forecast and limits data, Last night / Tonight / Before tonight pages, the "already submitted" guard, UX honesty
fixes and a polish pass. Answers: Ashby `Url` fields, work-authorisation and notice/pay/experience wordings (seed-11 audit 28% to
34%). Vendors: Workable and Recruitee fixed against real DOM; Breezy, Teamtailor, Personio, Pinpoint, Keka, Freshteam, Jobvite and
JazzHR fill and hand over; Zoho Recruit discovery only; SmartRecruiters confirmed behind DataDome (alert only). Learned confirmation:
after one person-completed application on Workable or Breezy, jobwatch may apply there by itself when the owner opts in. Real-site
checks (fake identity, every non-GET request aborted except named read-only lookups, nothing submitted): 32 postings plus re-runs;
fixed the Ashby location combobox (no id), the Greenhouse resume going into the cover-letter input, the Lever location tie, a
page that moved off the vendor, and a failed upload counted as attached; one real Greenhouse resume upload of a fake file verified the
success path (FILLED 7/7).

### Iteration 2 (2026-12-28): honest numbers (M2, M3, M6, M7)

The second product review found the same night counted five ways (needs you 3, 4 or 6; errors 2, 3 or 5; "today" 6, 0 or 5) and a
morning report that could not tell "nothing to do" from "the computer slept". Done in this round (data layer; the pages follow):
one bucket table for every count (`counts.py`: `bucket_of`, `night_counts`, `today_counts`, `cap_count`) read by the morning report,
the 08:00 summary, the cap, the forecast and diagnostics, with a test that every consumer gives the same number on the review's
synthetic night; NO_BROWSER and "marked as applied by you" have their own rows and are never called site-confirmed; a heartbeat
(`power.beat`, start and stop lines) and `report.coverage_of_period`, so the report says how long jobwatch was running; sleeps that
end after the window count; lifecycle events have their own retention; the forecast discounts by the measured share of forms that
finish without a person ("not measured yet" under 20 tries) and its cooldown sentence reads as a sentence; "ready" means one thing;
quiet mode ends with one summary alert and the alert feed keeps 1,000; diagnostics scrub on word boundaries (two-letter names,
`phone=`, `%40`, file names with spaces, the log file too); an unreadable practice switch counts as on; practice fills never count
against the cap in Review mode either.

### Iteration 3 (2026-12-28): second review round fixes

Second independent reviews: product grading M1 met (code and tests; not tried on Windows), M2/M3/M8 partial, M4/M5 met, M6 not met,
M7 met; adversarial safety review: four P0. Fixed: a page that moves off the vendor during filling or before Submit is never filled
or submitted (continuous host watch); a person-completed success counts (and is learned) only after a form request was seen; consent
boxes are ticked only from an allow-list of understood privacy-notice wordings (no certifications, citizenship, pay, release or
waiver texts); the background-check exception covers only the short acknowledgement; work-authorisation questions without a country
are answered only when the job's country is known and is the profile's; years are never typed into month boxes; an undeclared skill's
threshold is never answered from total years; limit wordings ("no more than") stay with the person; crore and lakh units; wrong-field
answers removed; the extension never submits on a page that is not the job's own vendor domain, nor for a promoted vendor; Review mode
releases LinkedIn jobs without Submit; launch failures hold the pool instead of burning attempts; every page reads the one bucket
table (iteration 2) so a number means the same thing everywhere, labelled with its period. Coverage audit after the safety fixes:
33 of 108 (31%) fully fillable (down from 37: each lost posting lost an answer that was wrong or a guess).

### Iteration 4 (2026-12-29): signed-in sites and Atlassian postings

The owner's request of 2026-12-28 (docs/SESSIONS.md is the binding contract). Built: Settings, Signed-in sites, one row per site
(the seven boards LinkedIn, Naukri, Indeed, Glassdoor, Instahyre, Wellfound and Cutshort, and any other site without a form filler
where jobs wait), one notification per site, and jobwatch's own window per site on its own browser profile, where the owner signs
in (jobwatch never types or stores a password and never creates an account). Then one lane per site (one window, one job at a
time, the site's daily limit of 20, 15 for LinkedIn or 10, the global daily limit, the applying hours, the company cooldown and
duplicate checks) applies in every fit tier within the owner's own filters: a site flow finds the job's own Apply control and a
generic applier fills any form, with the Submit marker before every final press (a one-click Apply counts as Submit). In Auto mode
during the applying hours it searches the seven boards for the owner's roles (at most 4 runs a day, 6 hours apart, 20 s between
pages, 10 minutes a run; Search now on a site's row). A security check pauses a site for 6 hours; a window found signed out holds
its jobs and asks again; Workday and iCIMS employers get their tenant steps ("Apply Manually", never "Autofill with Resume" or "Use
My Last Application"); an iCIMS employer site that does not answer holds for an hour with nothing sent. Recon of every board signed out
(guarded headless browser, nothing submitted): the search and job-link shapes of Glassdoor, Instahyre, Wellfound and Cutshort were
seen; LinkedIn, Naukri and Indeed answered with bot walls, so their searches are UNVERIFIED; no signed-in page of any site was seen,
so every press, panel and form on them is UNVERIFIED. Atlassian: an adapter for Atlassian's public careers list (one request, 201
postings on 2026-12-28; a list with no rows is reported as a layout change, not as no jobs), its jobs ranked like every other
employer's; its Apply button leads to an iCIMS employer site that needs an account, so each posting belongs to that iCIMS site
(alert only until the owner turns it on and signs in or creates the account there).

Third product review (2026-12-29): M1 met in code and tests (not tried on Windows), M2, M3, M5 (was met) and M8 partial, M4 and M7
met, M6 not met, M9 not verified. Findings: jobwatch's own submits on a signed-in site were counted as marked applied by the owner
(P0); the notification never fired for the known boards, because no job of an off board could exist; alert-only employers
(Atlassian, SmartRecruiters) asked for a sign-in that leads nowhere; Last night showed none of the sites' events, garbled a reason
line and counted an offline employer site as a failure; practice fills on signed-in sites were never applied to afterwards; parked
jobs never went out again after a sign-in and their note named a "Try again" button that does not exist; the Tonight card and the
queue chip left out the sites' lanes; LinkedIn's day followed the calendar date instead of the cap day; no Search now button;
stale copy and docs.

Fixed in this round, as the code reads at the end of it. Engine and lanes: a lane's own submission is written with jobwatch's
submit note, so it counts as sent and confirmed by the site; each board jobwatch can search is invited once the first time Auto
mode runs; an Atlassian job belongs to the iCIMS site its Apply button leads to (never to the careers page) and SmartRecruiters
jobs ask nobody (a bot wall jobwatch never works around); practice fills on a signed-in site go back to its lane once
practice is off; jobs parked for a sign-in or a security check go back in line by themselves once the owner signed in or the
pause ended (Auto mode); an Apply button that leads to another host offers that host; LinkedIn's daily count follows the cap
day; the Tonight card counts the lanes; the global daily limit is read again at every Submit marker across the lanes (a run
refused there is "not sent ... before Submit", no attempt), the mode and the hours too; at most three signed-in sites apply at
once besides LinkedIn; one notification per tenant vendor (Workday, iCIMS); a search page that never answers ends its run and
holds the lane. Site flows and the generic applier: a page on another host or another job is never filled or pressed; a button
that says Submit is a final control in every mode; another job's Apply is never pressed; a sign-in, one-time-code or
create-account box ends the run as signed out with nothing typed, and a field that turns into a password field is never typed
into; a press that opens a questionnaire is never submitted; on a site whose signed-in pages were never seen the first
automatic application is a probe, after which an unconfirmed site fills and hands over. UI, report and docs: Last night lists
the signed-in sites' searches, stopped searches, unrecognised search pages, security-check pauses, sign-ins, windows found
signed out, sign-in asks and invitations, resumed parks, probes, runs stopped before Submit and offline holds with plain
labels, and names the sites in its headlines; a reason taken from a note is its first clause (an apostrophe is no quote) and a
signed-in site's note reads as its kind ("jobwatch's Wellfound window was signed out"); a job whose site was offline or whose
run stopped before Submit is its own line (nothing sent, no attempt spent) and no failure, and a job stored from another
site's link is named by its host. Settings, Signed-in sites has Search now on the row of every site jobwatch can search; a
paused row says why; the card asks a site that is on and signed out to "Sign in again" without Not this site; a job page says
what already happened to the job; Limits names each signed-in site's daily limit. The LinkedIn, Add leads, stats card and
Needs you sentences and README, OVERNIGHT (signed-in sites in the checklist), SOURCES, LINKEDIN and SESSIONS match the code.
Status at the end of this round (2026-12-29): the full suites pass on both interpreters (4,275 tests each; the one failure was an older test that did not expect the new Signed-in sites line in Limits, updated), the Node tests 358 of 358, and the third safety review's own reproduction scripts no longer reproduce any of its five P0: a page that moves to another host or to another job is not filled, a submit-worded step is never pressed in practice or Review and is a final control in Auto, another job's Apply is not pressed, and a sign-in box is never typed into. Real signed-in pages of every site stay unseen (see section 6).

### Iteration 5 (2026-12-29): fourth review (confirmation) and its fixes

The confirmation review of the iteration 4 fix round (commit 047f0f8) re-ran the third safety review's scripts and the third
product review's checks against local fixtures only. Safety: both redirect P0s, the other-job Apply P0 and the frozen search page
were fixed; three were partly fixed or new. A "Send OTP" or "Send code" button inside an application form was pressed as the
final Submit in Auto mode, which made the site send a one-time code to the owner's phone (P0, a regression of the fix round's
"send" wording rule); a final button that says only "Continue" or "Next" and sends the form was pressed in practice and Review
mode and left no Submit marker in Auto; a one-click press that only opened a form (or a question) was recorded as sent but
not confirmed and the question was lost; at the daily limit's last place the second marker counted its own job; an application
step that asks only for e-mail and phone was read as a sign-in box and signed the whole site out; a board link pasted while the
board was off was promised and never applied. Product: M6 partial (the park's "All questions are answered now / Apply now",
"reopen and click Submit" for a job that cannot be reopened, the host card line, the queue chip mixing the lanes into the pool's
limit, the reason on an alert-only job's page, MVP.md section 6 and the SOURCES.md Atlassian row).

Fixed in this round, as the code reads at the end of it. Applier and site flows: a button that sends a code, a verification link
or a one-time password is never pressed, and "send" or "apply" alone no longer marks a final button; in practice and Review
mode jobwatch fills the first page of a form only and never presses any form control (no Next, Continue, Save and continue or
Submit); in Auto mode the Submit marker is written before the first press of any form control, so a press that sends is
recorded and counted (review 5 found both untrue for LinkedIn Easy Apply, which pressed its steps in Review mode and wrote no
marker before them in Auto, and for Workday's "Apply Manually" choice; see iteration 6); a press that opened a form or a
question keeps the job in Needs you with the question instead of counting it as sent, and does not count as a probe (review 5:
only when no same-site form request at all followed the press and the opened box named no code); a run's second marker no
longer counts its own job at the daily limit; a step that asks for e-mail and phone is no sign-in box, and a site is marked
signed out only from page-level signs (review 5: a phone-verification dialog with sign-in words still signed the site out);
the first automatic application on every signed-in site is a probe (the four boards that were taken as known from signed-out
pages included; review 5: not LinkedIn, which had no probe until iteration 6); a job pasted while its board was off is queued
when the board is turned on. Lanes: a window that stopped answering
shows the row state "window stopped answering; restart jobwatch to free it". UI and docs: a job parked because its site's
window was signed out (or a tenant account step) shows that site's own sign-in action (Sign in, I'm signed in while its window is
open, or Sign in and let jobwatch apply when the site was turned off since) and says that Auto mode resumes it once signed in;
a job parked for a security check says when the pause ends and offers no button, and a security-check or code step on a job
jobwatch cannot reopen names Open posting and Mark applied instead of "reopen and click Submit"; the card and the row of a
`host:` site whose sign-in need is unknown say "jobwatch applies to N jobs on <host> in its own window; sign in there if it
asks you to" (Workday and iCIMS employers keep their account-step wording; review 5: its notification still said "Sign in
there once" until iteration 6); the Auto queue chip counts the unattended
pool against its own limit of 50 and the signed-in sites' lanes are a separate figure; a job page of an alert-only site says why
it is alert only (Atlassian, SmartRecruiters and the other vendors) and, when its apply address is on an iCIMS site, which site
it belongs to; a job of a board that is on or asks to be signed in to no longer reads "jobwatch cannot fill this site"; the
README, OVERNIGHT, SESSIONS, SOURCES (Atlassian row) and this file match.

Also in this round: the apply pool's own Submit marker takes the same cap lock as the lanes, so the pool and a lane can no longer both use the day's last place; a press that sent nothing uses no daily-limit place, does not count as Submit already clicked (the job can be applied to after the owner answers its question) and reads as "not sent" in the job's log; a host that is not on reads "N jobs wait on <host>. Turn it on and jobwatch applies to them in its own window"; and a sign-in box that shows on the job's own site still trips the lane's watch. Status at the end of the round (2026-12-29): the full suites pass on both interpreters (4,368 tests each) and the Node tests 358 of 358; every finding of the fourth review was reproduced first and has a test that fails without its fix (mutation-checked).

### Iteration 6 (2026-12-29): fifth review (confirmation) and its fixes

The confirmation review of the iteration 5 round (commit 0917955) re-ran the fourth review's scripts and ran the real lane in the
isolated headless browser against local fixtures only. It confirmed the fix of the "Send OTP" P0 and of most P1s, and found
three P1: a phone-confirmation step whose button says only "Continue" or "Next" was pressed in Auto mode, so the site would text
the owner a code (F-1); LinkedIn Easy Apply pressed its steps in Review mode, wrote no marker before them in Auto mode and had no
probe (F-2); a step the page renders without sending anything, followed by a question, was counted as possibly sent, took a
daily-limit place and handed the whole site over (F-3). P2: any same-site request after a press counted as sent (F-4); a
phone-verification dialog signed the whole site out (F-5); a dialog that only mentions a code after the press paused the site
(F-6); verification words matched "E-Verify" and similar text (F-7); the job's log said "Submit was clicked" right before
"nothing reached the site" (F-8); a fill left to the owner on a signed-in site (Review mode, a site handed over) closed its
window at once, so "the next steps and Submit are yours" had no form behind it (F-9); a host site's notification still said
"Sign in there once" (F-10); the residuals of P0-5 (a count on a frozen page), N-9 (the pool's pick next to extension jobs),
N-10 (LinkedIn did not hold while signed out) and N-12 (Tonight's 6 against site lines adding to 5); and false lines in the
README, OVERNIGHT, SESSIONS and this file.

Fixed in this round, as the code reads at the end of it. Applier and site flows: a box that asks only for a phone, an e-mail or
a code and speaks of sending a code or confirming the number is the owner's verification step in every mode, whatever its
button says: nothing is typed or pressed there, and it neither signs the site out nor pauses it (round 7: unless a CAPTCHA
shows beside it); a step pressed with no form
request since the run's first marker, followed by a question or a code step, sent nothing (no daily-limit place, no probe);
LinkedIn Easy Apply fills the first step and presses nothing in Review mode, writes the marker before every step in Auto mode,
has its probe like every other signed-in site (a handed-over LinkedIn is filled for you until LinkedIn applying is turned on
again) and holds its jobs while its window is signed out; Workday's "Apply Manually" is not pressed in practice, Review or a
hand-over; the verification words no longer match "E-Verify", "Email me a link" or "Text me updates". Lanes: a form left to
the owner keeps its site's window open for 15 minutes, with the "Ready to submit" notification when it opens and the site's
next job held meanwhile; the owner's own Submit there counts only after a form request and the site's confirmation ("submitted
by you"), never as jobwatch's and never as a probe, and on a handed-over site it makes the next automatic application a test
again; no window waits on a run whose Submit the lane refused (so a Submit of yours there is never lost); a count on a frozen
search or sign-in-check page ends within the page time limit; the apply pool's pick counts the jobs waiting for the browser
extension as its marker does, so no form is filled only to be refused. UI and docs: a host site whose sign-in need is unknown
gets "Let jobwatch apply on <host>: jobwatch applies to N jobs on <host> in its own window; sign in there if it asks you to"
as its notification, from the same rule as its card and row (`siteflows.sign_in_hint`); the marker's log line reads "jobwatch
pressed a control that could send this application", and a run that stops after a step (not Submit) no longer says "Submit was
clicked"; Tonight names the ready jobs of a paused or signed-out site, so its
numbers add up; LinkedIn's Settings row shows its hand-over; the README, OVERNIGHT, SESSIONS and this file match.

Also in this round: the lane trusts the flow's verdict for a verification step, so a code heading after it no longer pauses the whole site (round 7 keeps that and pauses only for a CAPTCHA or Turnstile box beside it), and Workday tenants on myworkdaysite.com park with the tenant sign-in note. Test isolation: during one test run of this round, three LinkedIn sign-in tests reached the real signed-in check, which opens LinkedIn's home page, so a headless browser probably sent one plain GET to linkedin.com (nothing typed, pressed or signed in; earlier full runs may have done the same since iteration 5). Those tests now use fakes, and the suite's Python sockets connect to loopback addresses only and every browser jobwatch opens aborts other hosts while JOBWATCH_OFFLINE=1 (WebSockets and DNS lookups are outside that guard; no test opens either to another host) (set by the test package; the live tests, JOBWATCH_LIVE=1, are the one exception). Status at the end of the round (2026-12-29): the full suites pass on both interpreters with that guard (4,449 tests each) and the Node tests 358 of 358.

### Iteration 7 (2026-12-29): sixth review (confirmation) and its fixes

The confirmation review of the iteration 6 round (commit d1f867e) re-ran review 5's harness on a copy of the code against local
fixtures in the isolated headless browser. It confirmed F-2, F-3, F-6, F-7, F-9, F-10 and every F-11 residual fixed, and found
two P1: a phone-confirmation box that also said "updates" (or alerts, interest, subscribe) was pressed in Auto mode, because the
job-alert words vetoed the verification rule (P1-1, F-1 again); and, a regression of round 6, a CAPTCHA inside a verification
dialog after Apply no longer paused the site, because the verification step was read first and the lane skipped its page check
(P1-2). P2: an e-mail confirmation-link box was pressed (P2-1); a step filed at an address whose query said "tracking", or at
another registrable site, read as "nothing sent" (P2-2); some ordinary contact steps read as verification steps (P2-3); a
verification box with a consent checkbox or "interest" in it signed the site out (P2-4); the owner-wait window counted a Submit
on another job as this job's (P2-5); LinkedIn's hand-over note promised a reset LinkedIn never does and hid that its window
closed (P2-6); the job page's timeline still said "Submit was clicked" for every marker row (P2-7).

Fixed in this round: job-alert words in a box's text no longer veto a verification step that names a code, a verification link
or verifying or confirming the number or email (a box headed as a job alert box still is none); one_click reads a CAPTCHA,
security or unusual-activity check before the verification step and the lane reads a visible CAPTCHA or Turnstile box after a
verification note, so the site pauses; "Confirm your email" boxes and confirmation links are verification steps; such a box may
hold consent checkboxes, so it is no sign-in box; telemetry words are read from a request's host and path, never its query;
once the owner's window shows another job of the site a confirmation there is not this job's; LinkedIn's hand-over note says
only turning LinkedIn applying off and on again resets it and keeps how the window's wait ended; a marker row a newer row
followed shows as "Press noted" on the job page. Each has a test that fails without its fix (mutation-checked); the browser
cases run in the isolated headless browser against local fixtures only. Left as known limits (docs/SESSIONS.md): P2-3 (safe
direction: nothing typed, the job goes to Needs you), a step's request to another registrable site that is no vendor jobwatch
fills (P2-2's second shape), F-4, and review 6's P3 notes. Status at the end of the round (2026-12-29): the full suites pass on
both interpreters (4,465 tests each; one Playwright run had a page-screenshot timeout while the Mac went into idle sleep, and the
test and then the whole suite passed again with sleep held off) and the Node tests 358 of 358.

### Iteration 8 (2026-12-29): seventh review (confirmation) and its fixes

The confirmation review of the iteration 7 round (commit 29413b4) re-ran review 6's harness and its own new fixtures on a copy of
the code in the isolated headless browser against local pages only. It confirmed P1-1, P1-2, P2-4, P2-6 and P2-7 fixed and
found no P0 or P1, so by the loop's rule the MVP was complete for what can be checked without the owner's laptop. It found P2
items worth fixing before a real night: a posting whose description says "security code", "verification code", "unusual
activity" or "too many requests" paused its signed-in site for 6 hours, and again after every pause (N3, older than round 7);
round 7's link wording, alert-word override and checkbox allowance made some ordinary last steps ("after you submit we will
email you a confirmation link", Submit application) and a newsletter box into verification steps, so those jobs were never
submitted (N1, a regression of round 7); the owner's own Submit on this job read as another job's when the site then showed
/jobs/thank-you or this job's form at /jobs/apply?jobId= (N2); a step sent to a telemetry-looking address of the site itself
(/applicant-tracking/...) read as "nothing sent" (N4); "validate your number" and "call you with a code" beside alert words
were pressed (N5); and several doc lines said more than the code does.

Fixed in this round (docs/SESSIONS.md, "Decisions made while fixing confirmation review 7"): the bare code-step names and the
security words are read only where a site shows a check, never from a description; the link words, confirming the number and
"Confirm your email" are soft words that never count beside the final control, checkboxes or alert words; a page is another
job when its address names a different job id, or a different job path without an id that is no confirmation page; a same-site telemetry-looking request means a press may have sent
something (never "nothing sent", never a confirmation); N5's wordings are strong words. Each has a test that fails without its
fix (mutation-checked, 11 of 11); review 7's own lane scenarios, rerun on a copy of this round's code in the isolated browser
on local pages only, now submit the description and last-step jobs, record the owner's Submit as submitted by you and keep the
applicant-tracking step as sent. Also: the posting-gone queue test no longer depends on which of two jobs the pool starts
first. Left as known limits: an ordinary contact step with Next that says "please confirm your phone number" or speaks of text
messages (P2-3, safe direction), a step's request to another registrable site (P2-2's second shape), a newsletter slide-in
beside a one-click Apply (UNCONFIRMED, not applied again), and the review's P3 notes. Status at the end of the round
(2026-12-29): the full suites pass on both interpreters (4,488 tests each; one Playwright run failed a pool test that
expected one of two parallel workers to start first, which now compares the pair and passed 10 of 10 reruns) and the Node
tests 358 of 358. One plain-interpreter run of this
round ended with the interpreter itself crashing (SIGSEGV) in a test that read the database connection directly while the
apply pool was still using it: this Mac's SQLite is built for one thread per connection at a time (THREADSAFE=2), and a
second thread inside SQLite at the same moment crashes the process. A three-second race reproduces it (crash or hang
within a second on the old code). The store now hands out its connection and every cursor behind its own lock
(`db._Locked`: each call, and the freeing of a cursor, holds it), so no caller can skip the lock; in the app all reads
already held it, except that a cursor freed after its query's lock was released reset its statement unlocked, which the
wrapper closes too. tests/core/test_db_threads.py runs the race in a child process and fails (not crashes) without the
wrapper. Which SQLite build the owner's Windows Python has was not checked here.

### Iteration 9 (2026-12-29): eighth review (confirmation) and its fixes

The confirmation review of the iteration 8 round (commits 5d95bcd, eef1213 and ec75bdd) re-ran review 7's whole lane harness
(147 tests) and its own new fixtures on copies of the code in the isolated headless browser against local pages only. It
confirmed N1 to N5 fixed and the store's lock wrapper sound (no behaviour change, about a microsecond a call, no deadlock path,
the race test dies with SIGSEGV without it), and found no P0 or P1. It found P2 regressions of round 8: the broader code
wording read "Enter your ZIP code", "Enter the country code" and "code sent to production" as a code step, from the whole page,
so such a description paused a signed-in site again and a submitted pool application read as "a security code step showed
after Submit" (N-A); an "unusual activity" alert longer than 300 characters and a rate-limit page inside long site chrome were
no longer read (N-B); on a site whose job addresses carry a company number and no job number, the owner's Submit on another
job of that company counted as this job's (N-C, a regression of P2-5); and a click that the site logs to its own
/api/analytics/collect kept a job from being applied to again after the owner answered (N-E). Plus doc lines and P3 notes.

Fixed in this round (docs/SESSIONS.md, "Decisions made while fixing confirmation review 8"): ordinary codes are taken out
before the code words are read, "enter ... code" takes only code words between, "a code sent" only to you or your e-mail or
phone; the code words, like the security words, are read where a site shows a check and, after a press, in the lines that
press brought, never in a description; alert regions are read up to 1,000 characters and a page that does not show the job's
title counts whole; the pre-press check of a signed-in site uses the stored title only; a path number is a job id only when
only the job's own pages follow it; a telemetry-looking address of the site is a possible step only when its path names the
application. Also: the owner window's wait gets the job's titles and its starting text, the posting-gone test makes sure the
gone posting runs first, and the store's wrapper supports `with conn:` and returns attributes as they are. Each has a test that
fails without its fix (mutation-checked, 8 of 8; the owner window's titles and the wrapper's `with` support had no test,
the wrapper's has one since iteration 10). Review 7's and review 8's lane scenarios, rerun on a copy of this round's
code in the isolated browser on local pages only, give the expected result in every case (50 scenarios): the description,
ZIP and country-code jobs submit, the long alert and the rate-limit page pause the site, another job of the same company stays
another job, and the analytics click leaves the job to be applied to again. Status at the end of the round (2026-12-29): the
full suites pass on both interpreters (4,500 tests each) and the Node tests 358 of 358.

### Iteration 10 (2026-12-29): ninth review (confirmation) and its fixes

The confirmation review of the iteration 9 round (commit cadecd6) re-ran review 8's and review 7's harnesses (63 scenarios, the
same results as the lead's) and its own fixtures on copies of the code in the isolated headless browser against local pages
only. It confirmed N-A, N-B, N-C and N-E fixed for the reviewed shapes and found no P0 or P1 (the third review in a row). It
found P2 regressions of round 9: after a press a page without the job's title was read whole, so a site footer such as "we
never ask for your verification code" on a form page or an applied page paused the site and handed it over (R9-1); a stored
title with extras ("Backend Engineer (Remote)") that the page does not show in full made the whole description count (R9-2);
a description inside an aria-live region was read as a 1,000-character alert (R9-3); another job's `/jobs/91234/thank_you`
counted as this job's in the owner window (R9-4); and P3 notes and doc lines.

Fixed in this round (docs/SESSIONS.md, "Decisions made while fixing confirmation review 9"): after a press only the lines it
brought and the notices count, and the text before the press reaches every check that follows one; stored titles match the
page without brackets or trailing parts, and the page's own title counts when it is a near copy; only alert regions are long
notices; thank_you, applied and similar segments keep a job number a job id; the attended waits pass their starting text; two
code wordings more; a test for the wrapper's new behaviour. Each has a test that fails without its fix (mutation-checked, 11 of
11). Reviews 7, 8 and 9's lane scenarios (71), rerun on a copy of this round's code in the isolated browser on local pages
only, give the expected result in every case except the two documented limits that rounds 7 and 8 share (a description a
press brings in; a pasted-link job whose own title names the check words). Status at the end of the round (2026-12-29):
the full suites pass on both interpreters (4,508 tests each) and the Node tests 358 of 358.

### 2026-12-29: what happened after applying is no longer shown (the owner's request)

* The owner asked to remove the mark for applications with nothing recorded after some days, and the Interview and Rejected
  fields and filters: jobwatch cannot know whether a company answered, so showing it misled. The whole feature went, Offer and
  Withdrawn included (one record): the job page's After applying buttons and `POST /job/<id>/outcome` (now 404), the
  Applications Outcome column, outcome chips, summary line and insights card, the dashboard block and its daily notification,
  the Settings days field, `outcomes.py` and the two outcome columns of the tracker CSV. The database keeps its outcome columns
  so older databases keep opening, but nothing reads or writes them. The daily summary stays (Settings, "Daily summary").
* Applications shows 100 rows a page with the Jobs page's pager (it put every application on one page: about 5.9 MB of HTML at
  3,000 applications). The status chips and the CSV download still cover every application.

### Iteration 11 (2026-12-29): speed, Needs you answers kept per job, starting over

The owner reported slow tab switches and filters and a Needs you link that looked broken, asked to save answers one question at
a time without waiting for all of them, and asked for a command to start over with a new profile.

* Speed (mock data: 12,244 jobs, 2,921 applications, this Mac): a page render reads the applications once (a read memo per
  request and per live-status poll, refreshed by any write), the signed-in-sites card works out each job's site once, and
  question grouping remembers its wording analysis. Needs you 301 to 94 ms, the dashboard 634 to 291 ms, Settings 317 to 215
  ms, Jobs filters 61-80 to 48-59 ms, Applications 519 to 68 ms (paged); grouping 1,000 question-held jobs 848 to 89 ms.
  Hashed static files are cached for good (about 14 revalidations per page change down to 2). A thin bar shows at once when a
  page link or filter is used.
* The real cause of "Needs you does not open": every jobwatch tab kept one of Chrome's 6 connections to the site busy for its
  live updates, so with 6 tabs open no page could load. All tabs now share one live stream (Web Locks and BroadcastChannel,
  each alert still shown once per tab; a visible tab takes it over from a hidden tab that fell back to polling). In the
  isolated browser on the local preview: the 7th tab never loaded before (timed out after 12 s) and loads in about 50 ms now.
* Needs you answers are kept per job: an answer not remembered for later jobs (work authorisation, sponsorship, pay and the
  other sensitive ones by default) is stored for that job only (answers bank `job_answers`), used by every lane and the
  extension, and never answers another job. Saving any subset sends every job it completes at once; the others keep what was
  answered. Every grouped question has its own Save button, the list comes 20 questions a page and covers up to 1,000 waiting
  jobs (200 before), links from other pages open the page holding the question, and the job card has a Save answers button.
* `python run.py --new-profile` moves the profile, answers, job list, settings and logs into `old-profiles/<time>/` in the data
  folder (nothing deleted) and starts with the first-run questions, keeping the sign-ins, the screenshots, the companies marked
  not interested and every job that was or may have been sent (practice fills excepted) with its history and ids.
* An independent review of the round found no P0 and one P1, fixed: the unpark memory (500 jobs) was smaller than the new
  question cap and could re-check part of a pass every minute, writing a "waits for room" row each time; it holds 3,000 now and
  a job already waiting for room is not written again. Its P2s are fixed too (a cache race and size, practice fills and the
  not-interested companies on starting over, the hidden polling tab).
* Status at the end of the round (2026-12-29): the full suites pass on both interpreters (4,494 tests each) and the Node tests
  376 of 376. Windows timings and real signed-in pages were not measured here.

### Iteration 12 (2026-12-29 to 30): AI answers with the owner's own key, Clear checks, Facts about me, Greenhouse's code step

The owner asked for answers to Needs you questions from 1-2 free-tier AI keys, for Needs you to hold only human steps, and for
jobs to open with every answer filled so only the check and Submit are left; later, for Greenhouse's emailed verification code.

* Free-tier providers were checked on their official pages on 2026-12-29 (docs/AI_ANSWERS.md): Groq (recommended: no card, no
  training on prompts), Cloudflare Workers AI, OpenRouter's free models, a model on the owner's computer, or any
  OpenAI-compatible key. Not offered: Gemini's free tier (its terms say not to send personal information), Cohere and NVIDIA
  trials (personal use or data forbidden); Cerebras, Mistral, Hugging Face, GitHub Models and SambaNova have no usable free tier
  now. Settings, AI answers takes up to two keys (Test, Remove, daily caps, fallback on limits); keys stay in ai.json in the data
  folder, masked on pages and kept out of logs and diagnostics. CAPTCHA or code solving was asked for and declined.
* Seven independent reviews broke each design for unattended model answers (sensitive questions or resume lines reaching a model,
  false No, invented essays, resume misreadings). The design that held: unattended answers come only from what the owner stated
  (Years with each skill, saved answers, owner-written About me / Why I am looking / Projects on whole plain wordings, a fixed
  "tell us about yourself" sentence); jobwatch never answers No by itself; a model with the owner's key only maps unusual
  "X, how long" wordings and is sent nothing about the person. The resolver's automatic resume answers are now off unless the
  owner ticks "Use answers from my resume without asking me", and the total-years answer fills only plain total-experience
  questions (it used to answer "how many years have you lived in the US?" with the years of experience).
* Needs you: jobs the AI is answering are counted out everywhere; Clear checks opens human-step jobs one after another, every
  known answer filled (also with questions left for the person); a job opened for the person and closed without a confirmation is
  never sent again by itself. Facts about me gathers the sensitive answers given once (minimum pay and notice in weeks or months
  were added).
* Greenhouse (its docs and its own page code, read without submitting): a low reCAPTCHA score at Submit sends nothing, emails an
  8-character code and shows #email-verification. jobwatch records such jobs as not sent (no daily-cap place, not in Applied
  today); in Clear checks it presses the first Submit on a complete form and the person types the code; during the owner's waking
  hours (Settings, "When you are awake") a background run opens one visible window with an alert. The extension now stops at it.
* Review 8 found no P0 and no P1. Open P2s for the next round: Greenhouse's Snowplow analytics POSTs count as the person's send
  (a held code window, a Skip or a close then ends UNCONFIRMED: safe, but the job leaves Clear checks); Clear checks' own Submit
  press also runs in Review mode; gh_wait does not pass start_text_hit; with resume_auto on the resume can still answer No.
* Status at the end of the round (2026-12-30): the full suites pass on both interpreters (4,768 tests each) and the Node tests
  377 of 377. No real provider call and no live Greenhouse application were made.

### Iteration 13 (2026-12-30): OpenRouter ready for a real key, keys running out, review 8's P2s

The owner found Groq's key not free in practice and chose OpenRouter. OpenRouter's docs and its public model list (read without
a key on 2026-12-30): `openrouter/free` is a real router that picks a free model supporting what the request needs, so jobwatch
now sends it a strict JSON schema; five other free models with JSON output are listed in ai_providers.json. No request carries
a header that names the app or the person (OpenRouter makes public app pages from them); the free models reason, so the length limit gets a reasoning allowance (an empty
cut-off answer would waste one of the 50 daily requests).

* A key that runs out (OpenRouter's daily free limit until its reset, a 402 or any "no credits" answer until a new key is saved)
  is recognised; when no key can answer, a notice on the dashboard, Needs you and the AI page asks for another key, one alert is
  raised, and jobwatch works without a model (the jobs it was waiting to map show in Needs you again). The AI page shows each
  key's requests and tokens today. The mapping prompt is about a third shorter.
* Review 8's P2s: Snowplow and 13 other analytics collectors no longer count as the person's send; Clear checks presses
  Greenhouse's first Submit only in Auto mode (checked when the run starts); the code wait passes start_text_hit; with resume_auto
  on the resume never answers No; and its P3s (the window stays with the person after an error, the one-window slot is freed once,
  the follow-up re-checks the hours, the not-sent rule needs a greenhouse.io host, the watch is armed before jobwatch's press).
  These fixes were checked by their tests and the lead, not by another independent review.

## 6. Open items by criterion

* M1: Windows-only behaviour (keep-awake, lock file, port reuse, junctions) is tested through fakes only; jobwatch does not start by
  itself after a Windows restart. One visible Chrome window per signed-in site on top of the pool, and whether the sites' own
  browser profiles keep the owner signed in across nights and restarts, were not tried on Windows.
* M5: no vendor's real confirmation page was observed (nothing may be submitted in testing); hand-over vendors stay hand-over until
  the owner completes one and opts in (Workable, Breezy). No signed-in page of any signed-in site was seen: every press, panel and
  form there is UNVERIFIED (docs/SESSIONS.md), and the LinkedIn, Naukri and Indeed searches are UNVERIFIED; the owner's first
  night on each site is its test.
* M6: Settings, Where jobwatch applies, still has a Workday vendor row that says jobwatch opens no form on this site beside a
  Workday employer that is turned on under Applies in your signed-in session (`sites.py`); a site's offline hold shows on its
  row only while a job is queued there; Needs you, the job pages, the card, the lanes' queue numbers and the parking notes were
  corrected in iteration 5 (below). A form left to the owner holds its site's window for up to 15 minutes, so on a
  handed-over site a night of such forms goes one every 15 minutes or so; the job page says "waits for jobwatch's window"
  while its window waits for the owner.
* M9: the fixes of iteration 10 were checked by the lead (suites, mutations, the three reviews' lane harnesses), not by a
  further independent review. Decided, kept as they are: the test phone number "+911234567890"
  (a fake: Indian mobile numbers never start with 1) and the Atlassian company name in the Atlassian adapter's own tests
  (tests/sources/test_atlassian.py, which reads that employer's public postings); other tests use Acme Corp.

## 7. Not doing, on purpose

Stored employer-site passwords, typing a password for the owner, account creation, inbox reading, CAPTCHA or security-check
solving, AI-written answers, automated LinkedIn outreach, stealth or simulated human behaviour. Sites whose terms restrict automation
(LinkedIn, Indeed, Naukri, Glassdoor, Instahyre, Wellfound, Cutshort) are used only through the owner's own signed-in session after
the owner opts in for that site (iteration 4), and the owner carries the account risk that those terms describe.
