# jobwatch: what it is, what is done, and what "MVP complete" means

This file is the loop's single source of truth: the definition of the MVP, the evidence behind it, and the status of every item.
Every claim is tied to code or to a measurement; "S" marks a suspicion that was not proven. Updated after every review round.

## 1. The product in one paragraph

jobwatch is a local app (`python run.py`, stdlib only, Windows 11 + Chrome in mind) that reads software jobs from public ATS boards
and feeds, scores them against the owner's own location, level and role filters, alerts, and applies: by itself with a pool of up to
ten headless browsers on Greenhouse, Ashby, Lever and Recruitee (Workable fills and hands over), through a browser extension on other
sites, and through an opt-in LinkedIn Easy Apply lane. It answers questions from the owner's declared facts and remembered answers,
never guesses legal, equal-opportunity, work-authorisation, pay or essay answers, never solves a CAPTCHA or logs in, and reports
SUBMITTED only when a confirmation is recognised.

## 2. The owner's goal and what the evidence says about it

Goal: "auto apply all the 10,000+ jobs overnight". Measured and reviewed limits (2026-12-28):

* Defaults: 10 applications a day, one application per company per 7 days (`models.py`, `engine.PACING_DEFAULTS`).
* Real forms: on a seeded sample of 108 live India-located software postings (seed 11; jobwatch's real form reader and planner, a
  complete fake profile, no browser, nothing sent) 34% were fully fillable at cold start after iteration 1 (37 of 108; Greenhouse
  28%, Ashby 29%, Lever 46%), up from 28% (30 of 108; Greenhouse 22%, Ashby 16%, Lever 43%) on the same sample before it. The rest
  stop on company-specific questions, essays (never invented) and skill-specific years; the Ashby `Url` field gap is closed.
  Questions answered once are remembered, so the share grows with use.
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

* Discover: 20+ sources, a 2,920-board registry, leads, search hand-off, off-limits sites never fetched (`sources/`, docs/SOURCES.md).
* Score: tiers, hard/soft gates, scope (`matching.py`, `Profile.auto_scope`), posting-age gate, applying hours.
* Apply: ten-worker unattended pool, vendor limit, circuit breaker, answered jobs, submit marker written before the click,
  confirmation-only SUBMITTED (`applyqueue.py`, `apply/runner.py`).
* Answers: layered resolver, reuse classes, work-authorisation table, pay and place logic, grouped Needs you questions
  (`apply/resolver.py`, `apply/workauth.py`, `web/routes/needs.py`).
* Track: application record, outcomes, "What gets replies" panel, daily summary (`record.py`, `outcomes.py`, `daily.py`).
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
33 of 108 fully fillable (down from 37: each lost posting lost an answer that was wrong or a guess).

## 6. Open items by criterion

* M1: Windows-only behaviour (keep-awake, lock file, port reuse, junctions) is tested through fakes only; jobwatch does not start by
  itself after a Windows restart.
* M5: no vendor's real confirmation page was observed (nothing may be submitted in testing); hand-over vendors stay hand-over until
  the owner completes one and opts in (Workable, Breezy).
* M9: a third independent review of the iteration 3 fixes has not been run.
* New request (2026-12-28): signed-in sites (LinkedIn, Naukri and any site jobwatch cannot fill): one sign-in notification per site,
  then jobwatch searches the site in that session and applies to every job that passes the owner's location, level and role filters,
  submitting by itself. Being designed and built in iteration 4.

## 7. Not doing, on purpose

Stored employer-site passwords, typing a password for the owner, account creation, inbox reading, CAPTCHA or security-check
solving, AI-written answers, automated LinkedIn outreach, stealth or simulated human behaviour. Sites whose terms restrict automation
(LinkedIn, Indeed, Naukri, Glassdoor, Instahyre, Wellfound, Cutshort) are used only through the owner's own signed-in session after
the owner opts in for that site (iteration 4), and the owner carries the account risk that those terms describe.
