# Signed-in sites: contract (iteration 4)

The owner's request (2026-12-28): for sites jobwatch cannot read or fill by itself (LinkedIn, Naukri, Indeed and every other site
without a form filler), show one notification per site asking the owner to sign in there once; then reuse that signed-in session
to apply to the jobs on that site, irrespective of fit tier. The owner's decisions:

1. jobwatch also SEARCHES the site in that signed-in session for the owner's roles and applies to what it finds.
2. jobwatch submits by itself (Auto mode), after the site structure was learned in testing.
3. Every fit tier is applied to (strong, stretch, weak), but the owner's own location, level and role filters, exclude words,
   not-interested companies, the company cooldown and the posting-age limit still hold.

This document is binding for every module below. Change it first when the design changes.

## Safety lines (unchanged by this feature)

* The owner signs in. jobwatch never types a password, never reads cookies, tokens or credentials, never stores a password,
  never creates an account and never reads a mailbox. Sign-in, one-time codes and CAPTCHAs on the sign-in page are the owner's.
* A CAPTCHA, security check, one-time code, "unusual activity" or rate-limit page stops that site at once: the job is
  NEEDS_HUMAN, the site pauses for `PAUSE_S` (6 h) and says so. Nothing is solved or bypassed. No stealth: no user-agent or
  webdriver changes, no simulated human input, no fingerprint tricks.
* jobwatch's anonymous HTTP client keeps refusing these sites (`net.py` and `sources._common.OFF_LIMITS` stay as they are): the
  only way jobwatch touches them is the owner's signed-in browser window, after the owner accepted that site's notification.
* Submit only when every required question is answered and filled; the Submit marker is written before the click; SUBMITTED
  only on a recognised confirmation that followed a form request; otherwise UNCONFIRMED or NEEDS_HUMAN. Practice mode fills and
  never submits. Applying hours, the global daily cap, the per-site daily cap, the company cooldown and duplicate checks apply.
* The terms of LinkedIn, Indeed, Naukri, Glassdoor, Instahyre, Wellfound and Cutshort restrict automation; the notification and the
  Settings section say so in one plain sentence, and the owner carries that account risk by accepting.

## Site identity (`src/jobwatch/sessions.py`)

* `SITES: Dict[str, Site]` for the known boards: `linkedin, naukri, indeed, glassdoor, instahyre, wellfound, cutshort`. A `Site`
  has `key, label, hosts (registrable domains), sign_in_url, home_url, search (bool: a search adapter exists), cap_default,
  terms_note`. LinkedIn keeps its own lane (`linkedinlane.py`) and settings; it joins this registry for the notification, the
  search and the fit scope only.
* Any other site: `site_key(url) -> str` gives `"host:" + host` for tenant-hosting domains (the runner's HOSTING_SUFFIXES and
  tenant rules: `careers-americas.icims.com`, `acme.wd5.myworkdayjobs.com` are one site each), else `"host:" + registrable
  domain`. Never a key for a vendor jobwatch fills (`forms.APPLY_SOURCES` hosts, including the assist-only vendors), never for
  127.0.0.1/localhost/private addresses, never for http (https only).
* `site_for_job(job) -> str` uses the apply address, then the posting address; "" when the job's vendor has a filler, when
  the job came from a broad feed (`sources.FEEDS`) and for the feeds' own hosts (`FEED_HOSTS`, Hacker News included).
* `label_of(key)`: the known label, or the host for `host:` keys.

## Per-site settings (store settings key `session:<key>`, a JSON dict)

`{"state": "off" | "asked" | "on" | "dismissed", "signed_in_at": iso | "", "signed_out_at": iso | "", "paused_until": epoch,
"cap": int, "asked_at": iso, "last_search_at": iso}`; defaults state "off". Functions: `get(store, key)`, `accept(store, key)`
(state on), `dismiss(store, key)`, `turn_off(store, key)`, `mark_signed_in(store, key)`, `mark_signed_out(store, key)`,
`pause(store, key, now)`, `paused(store, key, now) -> bool`, `cap(store, key)`, `today(store, key) -> int` (applications today,
counted like counts.cap_count), `profile_dir(key) -> Path` (`<JOBWATCH_HOME>/site-browsers/<safe key>`; LinkedIn keeps
`paths.linkedin_profile_dir()`), `rows(store) -> list` for the Settings section.

## The notification (one per site)

`sessions.pending(store, asked=False, every=False) -> [{"key", "label", "jobs", "sign_in_url", "terms_note"}]`: sites with at
least one waiting job (stored, not applied, passing the owner's filters, Auto or Review mode) whose state is "off" or (state
"on" and signed out); `asked` adds "asked" sites (the card), a `host:` site that is not on needs `HOST_ASK_MIN` (3) waiting jobs
unless `every` (the Settings rows); known boards first, then most jobs. The
engine raises one alert per site (in-app feed always; OS popup subject to notify's quiet mode) and sets state "asked" with
`asked_at`; a site is asked again only after it was signed out or 24 h after a dismissal is undone. Text: "<N> jobs wait on
<Label>. Sign in there once in jobwatch's <Label> window and jobwatch applies to them for you. <terms_note>" with the actions
"Sign in and let jobwatch apply" (accept + open the sign-in window) and "Not this site" (dismiss: those jobs stay alert only).
For a site that is on and was found signed out the card line reads "jobwatch's <Label> window is signed out. <N> jobs wait on
<Label>. Sign in there again and jobwatch applies to them." with the one action "Sign in again" (`/signin`) and no "Not this
site", which would skip the jobs that wait there; such a site is turned off on its Settings row. Two more notifications, both
asked once (`engine.session_alerts`): the first time it runs in Auto mode, each known board jobwatch can search that was never
asked about gets one invitation with no job waiting ("<Label>: sign in once and jobwatch searches it for your roles and applies to
jobs that pass your filters. <terms_note>", `sessions.invite`; at most the first is an OS popup), and the tenants of one vendor
that are not on (`sessions.TENANT_FAMILIES`: Workday, iCIMS, Taleo, SuccessFactors) share one notification per vendor
(`sessions.alert_family`); each tenant keeps its own Settings row and card line.

## The lane (`src/jobwatch/sessionlane.py`)

* `LANES` manager with one lane per site key (thread, queue, one visible browser window on the site's persistent profile, one job
  at a time), modelled on `linkedinlane.LinkedInLane` (submit, cancel, live_ids, status, stop, wait_idle, sign_in, the abandoned-run
  rule, the gap between applications). `claims(store, job) -> bool`: the job's site is a session site whose state is "on" and the
  job is not LinkedIn (LinkedIn stays in its lane). `applyqueue` routes claimed jobs to `LANES.submit(...)` exactly as it routes
  LinkedIn jobs to `linkedinlane.LANE.submit(...)`.
* `sign_in(store, key)`: open the site's window on `sign_in_url` (known sites) or the job's own address (`host:` sites) for the
  owner; nothing is automated on that page; closing the window or pressing "I'm signed in" ends it; then `check_signed_in` opens
  the site's home address once and reads the page: signed in when no sign-in wall/password field/"sign in" button shows
  (per-site markers from the search adapter for known sites, generic rules otherwise).
* Per job: open the job's address; signed-out page -> NEEDS_HUMAN "Sign in to <Label> in jobwatch's window" + mark_signed_out
  + notification; security check -> NEEDS_HUMAN + pause; closed posting or "already applied" -> SKIPPED; then the site flow
  (`apply/siteflows.py`) finds the job's own Apply control (only inside the job's main area; exactly one; never a list of other
  jobs, never "apply to similar jobs" or bulk-apply controls) and hands the resulting page to the generic applier
  (`apply/generic.py`). An Apply control that leads to another site: a vendor jobwatch fills -> that posting is added and sent
  to the apply queue (as LinkedIn does); another session site that is on -> routed there; else NEEDS_HUMAN naming the host.
* One-click apply (the site applies with the profile stored on the site when Apply is pressed): the Apply press IS the Submit:
  the Submit marker is written before it, and the confirmation rules apply.

## Search (`src/jobwatch/apply/sitesearch.py`)

* `ADAPTERS[key]` for the seven boards, each with `verified`, `job_link_re` (the job page address, group `id`), `max_pages`,
  `more_button`, `search_url(query, location, page)`, `site_id(url)`, `job_page_url(site_id, url="")`, `challenge(url, title,
  text, requested="", status=0)`, `signed_out(url, text, password_fields, sign_in_buttons)`, `card_fields(page)`. Module
  functions: `queries(profile) -> [(role words, place)]` (at most 4: the owner's role families as the board links name them
  and the current title, each with the owner's places; "Remote" only when remote is allowed; no place when the owner set no
  location filter; never broader than the filters), `plan_pages(key, profile) -> [address]` (each query's pages in order,
  duplicates dropped), `search_url(key, ...)`, `job_page_url(key, ...)`, `page_state(key, ...)` (the block is checked before
  the sign-in wall), `signed_in_markers(key) -> {"signed_in": (), "signed_out": selectors}` (no signed-in page was seen, so no
  signed-in marker is claimed), `collect(page, key) -> [Found(url, site_id, title, company, location, posted)]` (one
  page.evaluate; every link whose address is a job page of that site, once per id, at most 50; card fields and JSON-LD as a
  bonus) and `found_to_job(found, key)`. No request and no click in the module; the lane may press `more_button` at most
  `MORE_PRESSES` (2) times per result page (a site control that loads more results, never an application).
* Bounds: at most 3 result pages per query (1 where no page address is known), at least 20 s between page loads, at most 4
  search runs a day per site, only while the site is on, signed in, not paused, Auto mode is on and the applying hours are
  open. Found jobs are stored as `Job(source=<key>, token=<key>, id=<site_id>, ...)`, scored by `matching`, and queued with
  origin "auto" when they pass the owner's filters (all fit tiers). LinkedIn results go through `linkedinlane.add_link`.
* Recency filter: only LinkedIn's `f_TPR=r86400` (past 24 hours, the value the board links record as confirmed; no 3-day value
  is confirmed). No other site showed a recency value in its address, so their searches carry none; the posting-age limit
  still applies to what is found.
* What was seen (signed out, guarded headless browser, 2026-12-28; the owner's signed-in window may differ, UNVERIFIED):

  | Site | Verified | Search address | Job link (id) | Notes |
  |---|---|---|---|---|
  | Glassdoor | yes | `/Job/<city>-<words>-jobs-SRCH_IL.0,<a>_IC<place id>_KO<b>,<c>.htm` on glassdoor.co.in; only the Bengaluru place id is known, other places are not searched | `/job-listing/<slug>-JV_IC.._KO.._KE...htm?jl=<13 digits>` | 30 cards; "Show more jobs" is the `more_button`; job pages answered "Just a moment..." (403) |
  | Instahyre | yes | `/search-jobs/?skills=<words>&location=<place>&page=<n>` (20 a page; `q` is ignored) | `/job-<digits>-<slug>/` | no Remote search (its remote place was not seen) |
  | Wellfound | yes | `/role/<role>?page=<n>`; `/role/r/<role>` for Remote | `/jobs/<digits>-<slug>` | the India location page redirected to all locations: places are not carried |
  | Cutshort | yes | category pages `/jobs/<category>` (backend, frontend, fullstack, android, ios, devops, datascience) | `/job/<slug>-<8 letters or digits>` | keyword search is a form (not seen); a guessed address was empty; one page |
  | LinkedIn | no | repo form `/jobs/search/?keywords=&location=&f_TPR=r86400` | `/jobs/view/<id>` or `currentJobId=<id>` (apply/linkedin.py) | 429 and a redirect to the guest home: a search that lands on `/` is a block |
  | Naukri | no | repo form `/<words>-jobs-in-<place>` | `/job-listings-<slug>-<12 digits>` (repo test data) | 403 "Access Denied" on the first load |
  | Indeed | no | repo form `in.indeed.com/jobs?q=&l=&sort=date` | `/viewjob?jk=<16 hex>` | 403 "Request Blocked"; its block page still shows "Sign in" |

  For the three unverified sites (`UNVERIFIED`) the lane logs `LAYOUT_NOTE` ("search layout not recognised") when a page holds
  no link the rule knows and stops searching that site for the run; it never tries another rule.

## Generic applier (`src/jobwatch/apply/generic.py`)

`apply_page(page, job, answers, *, auto_submit, practice, on_event, on_record, should_stop) -> (status, note)` on any page:
scan the visible form controls with labels, required marks and options (one JS pass, like the extension's scanner), plan with
`resolver.build_plan(job, answers, questions=...)`, stop NEEDS_HUMAN with the missing questions when any required one is
unanswered, fill with the runner's helpers (`find_control`, `fill_one`, upload rules), walk steps (Next / Continue / Review, at
most `MAX_STEPS`, never a button that leaves the form), then Submit only with auto_submit, nothing missing, every field
verified, and the vendor-host watch still on the same site; confirmation as in the runner (form request seen, success wording or
the site's own "applied" marker). Practice: fill everything, never press the final control.

## Site flows (`src/jobwatch/apply/siteflows.py`)

`run(page, job, answers, *, site, auto_submit, practice, on_event, on_record, should_stop, check_job, expected_url="",
store=None) -> Result` (the lane's fields; `expected_url` the address the lane opened, default the job's own address; `store`
for the probe), never raises. First the page must still be the job's: on its site (`on_site`: the same site as `expected_url`,
or an address of the site key itself) else NEEDS_HUMAN `runner.MOVED_NOTE` naming the host, and not another job of the site
(`same_job`: the site's job id, or the job path, of the landed address against the job's own stored addresses) else
NEEDS_HUMAN `OTHER_JOB_NOTE`; in both cases nothing is read, typed, chosen or pressed and `check_job` is never called. It reads
the posting (one JSON-LD JobPosting, else the one job heading outside the top bar and navigation; a heading there counts only
when it holds the job's known title) and calls `check_job` with it before anything is pressed (not at all when no title can be
read; then Auto leaves the last step to the owner: FILLED `UNREAD_NOTE`), then:

* **The Apply control.** Never inside the page's navigation or its own header and footer (a header holding a heading with the
  job's own title, or one inside sectioning content, belongs to the job; a logo in an h1 does not), never inside another job's
  card (the part of the page around a link to another job of the site, by sitesearch's job link rules or a job-like path with
  its id parameters; a path is this job when it is under the job's own path, or holds the job's own last id number of 5 or more
  digits with the same page after it: a company number further up the path never makes another job this one), never inside a
  list item or article that links elsewhere on the site, never hidden, disabled or nested in another control, never words
  saying similar, all, bulk, save, share, refer, alert, follow, subscribe, sign in, log in, register (or generic's back,
  cancel, apply with ...). A site's own selector, where it matches, rules out word matches. Only provable copies count once:
  links to one address, Wellfound's buttons with one target address, and Cutshort's own selector (its recorded page shows two);
  any other two controls are two. "Applied" on the job's own control (the site's selector, else any Applied control that
  passed these rules): SKIPPED, never another card's Apply; a greyed-out Apply counts as a control that is never pressed.
  Exactly one, else NEEDS_HUMAN; only "Sign in to apply": signed out.
* **Unverified sites** (`unverified`: `UNVERIFIED` and every `host:` key). Auto presses a one-click control or sends a form
  only when the one Apply control sits in the job's main area (inside `main` when the page has one) and `same_job` confirms
  the address names this job; else FILLED `UNSURE_NOTE`. The site's first automatic application is its probe (`probe_due`):
  when it ends UNCONFIRMED, NEEDS_HUMAN or ERROR after a press (`probe_result`), the site is handed over: jobwatch fills and
  leaves the last step to the owner there (FILLED `HANDOVER_NOTE`) until `probe_reset` (the owner applied to one there, or
  turned the site on again). Verified boards (Instahyre, Wellfound, Cutshort, Glassdoor) keep sending.
* **What it does.** A link to another site: `external` (status SKIPPED), never opened. A same-site link that says it leads to
  the employer's site: opened by GET, `external` when it landed elsewhere. A same-site link the site is known to open its
  application with: GET, then the tenant steps and `generic.apply_page`. Anything else may apply when pressed: practice and
  review never press it (FILLED "ready: press Apply yourself"); Auto: `generic.one_click` (right before the press the control
  is identified again, `_still`: the page is still this job and the one Apply control has the same words, address and position,
  else NEEDS_HUMAN `CHANGED_NOTE` and nothing is pressed; then the marker and one press of that element; a form that opens goes
  to apply_page, whose own marker comes before its Submit: the lane writes UNCONFIRMED again, which is the same row). A press
  after which a sign-in box or only a password field shows and no form request went out: signed out, nothing sent; any other
  NEEDS_HUMAN after the press stays UNCONFIRMED (`generic.PRESSED_THEN_NOTE`: the site may have applied), with `pause=True`
  when a check showed.
* Results: generic's sign-in page note becomes `signed_out=True`; CAPTCHA, code and unusual-activity notes `pause=True`.

Per site (signed-out recon of 2026-12-28; no signed-in page of any site was seen, so every press, panel and form below is
UNVERIFIED and the tests use hand-written `*_synthetic.html` pages for it):

| Site | Rule | Seen (VERIFIED) | Not seen (UNVERIFIED) |
|---|---|---|---|
| Instahyre | `button#job_details_top`; one-click unknown | the control, "Apply now"; signed out it opens a sign-up box | what it does signed in |
| Wellfound | `button[data-job-apply]` -> GET `<job address>?autoOpenApplication=true` (the button's own target), then apply_page | two copies of the control and their target | the application panel |
| Cutshort | `button[label="Apply to this job"]` (two copies count once); one-click unknown | the controls, no address | what they do signed in |
| Glassdoor | `button[data-test="easyApply"]`; "Sign in to apply" -> signed out; one-click unknown; the header control counts as the job's only when its h1 holds the job's title; the pane's header and a mobile bar showing both is two controls (left for you) | the control in the detail pane's own header (search page; the job page was blocked) | Easy Apply itself, whether the mobile bar shows on a desktop |
| Workday tenants | `a[data-automation-id="adventureButton"]` -> GET `<posting>/apply`, then "Apply Manually", then the wizard (Save and Continue / Next / Review, Submit); practice stops at the first page ("Save and Continue" saves a draft); a sign-in or create-account page -> signed out ("sign in or create your account for this employer yourself"); `host:` key: the probe | the control and its /apply address | the start page, account, steps, confirmation |
| iCIMS tenants | the apply link (`?mode=apply` or `/apply`) by GET (a same-site form frame by GET too); a DNS or connection failure on an icims.com host -> ERROR "<host> is offline right now ... nothing was sent" (nothing pressed); a login page -> signed out | the apply address shape on an employer page; the tenant did not resolve | everything on the tenant |
| LinkedIn, Naukri, Indeed | `UNVERIFIED`: the generic rules only, and the probe | nothing (bot walls) | everything |
| other `host:` sites | the generic rules only, and the probe | | |

"Apply Manually" because it is a navigation choice after which jobwatch reads and answers every question itself; "Autofill with
Resume" uploads the resume before the form was read and "Use My Last Application" carries over answers the owner did not give
for this job, so neither is ever pressed.

## Engine, sites and UI

* engine: candidate selection includes jobs claimed by an "on" session site (scope: all fit tiers, owner filters kept); the
  scheduler runs searches; `pending` drives notifications; `/api/status` gains `sessions`.
* sites.py: a "Signed-in sites" level: "Applies in your signed-in session" for the sites that are on (known boards and `host:`
  sites), "Asks you to sign in" for the known boards that are neither on nor dismissed; a `host:` site that is not on keeps its
  vendor's row (for most, Alert only) and shows as an Off row under Settings, Signed-in sites once jobs wait there. The
  deny-listed "Never touched" row keeps only the boards the owner dismissed.
* UI: Settings section "Signed-in sites" (one row per site: state with what its window is doing now, the reason of a pause,
  the last search, applied today of the daily cap with its own Save, and the actions of the state: Turn on and Not this site;
  Turn on and Ask me again once dismissed; Sign in or I'm signed in, Search now and Turn off while on), the terms sentence once
  for the whole section; the notification as a Dashboard and Needs you card; routes POST `/sessions/<key>/accept`, `/dismiss`,
  `/off`, `/signin`, `/signed-in`, `/search` and `/cap` (CSRF), GET none that change state. Search now
  (`sessionlane.search_now`) is offered on a site that has a search adapter while it is on, not signed out, not paused and no
  sign-in window is open; the flash is the core's reason when no run starts.

## Decisions made while building the core (sessions.py, sessionlane.py; 2026-12-28)

Where the text above was silent, the core does this (each has a test in tests/core/test_sessions.py,
tests/web/test_sessions_lane.py or tests/web/test_sessions_engine.py):

* **States.** `accept` -> "on"; `dismiss` -> "dismissed"; `turn_off` -> "off" with `asked_at` = now (it is also how a dismissal
  is undone), so the site is asked again no sooner than 24 h later; the notification (`alert` + `mark_asked`) turns "off" into
  "asked" and leaves "on" as it is. `dismiss` and `turn_off` record the site's waiting jobs SKIPPED at once
  (`LANES.skip_waiting`). An "on" site found signed out stays "on": its lane holds (jobs stay QUEUED, "jobwatch's <Label> window
  is not signed in") and it is asked once per sign-out (`signed_out_at` keeps the first detection until a sign-in;
  `ask_due`: `asked_at` < `signed_out_at`). A site never checked counts as signed in until a page says otherwise.
* **LinkedIn.** Its state is "on" exactly while `linkedin_apply` is on; `accept`, `dismiss` and `turn_off` write that setting
  (and skip LinkedIn's waiting jobs); cap, pause and today come from apply.linkedin and linkedinlane (its cap default stays
  15). Its lane records a sign-out (`note_signed_out`); `LANES.sign_in(store, "linkedin")` opens LinkedIn's own sign-in window
  and `signed_in` only records. Only jobs whose source is LinkedIn count for LinkedIn's notification.
* **Site identity.** A known board counts only on its own `hosts` (look-alikes, `lnkd.in` and other country domains such as
  `indeed.co.uk` get no key and stay never touched). Also refused: names under private or reserved top levels (`local`,
  `localhost`, `localdomain`, `internal`, `intranet`, `corp`, `home`, `lan`, `test`, `invalid`, `arpa`). An http apply address
  falls back to the posting address. The sign-in and home addresses in SITES were not opened in testing (no real site is).
* **Jobs from links.** A pasted link to a known board that is on is stored as `Job(source=<key>, token=<key>, id=<16 hex of
  the address's sha1>, title="<Label> job", company="")` and queued with origin "auto"; until its page details are read
  (`check_job`) only its own state is re-checked and Submit is refused. A job the Apply button forwards to another signed-in
  site uses `source="site"` for `host:` sites (`sessions.link_job`); the job it came from is no duplicate of it.
* **The lane.** The queueing rules are re-checked before any window opens, without a page request (`guards.recheck(live=False)`).
  The gap after a real Submit press comes from `apply_gap_min`..`apply_gap_max`. A job you start yourself, and Auto mode's job
  after a switch to Review, are filled and never submitted. Refusing Submit: `on_record("submitting")` raises, so
  `runner._emit` answers False and the flow must not press. The `should_stop` handed to the flow also answers True as soon as a
  password field shows on the page (the job then ends signed out). A security check read after the flow also pauses the site.
* **Candidate selection** (`engine._kick_sessions`, Auto mode only, inside `_kick` before the apply queue's room checks): per site
  at most min(`SESSION_QUEUE_MAX` = 10, its cap minus today) waiting or running; never-tried jobs and retries as in `_kick`;
  LinkedIn's jobs too while its applying is on (`LinkedInLane.submit(wide=True)`). `requeue_answered` and `unpark_answered` treat a
  session site's job like a LinkedIn job (`engine._li_claims`).
* **Notifications.** `engine.session_alerts` runs from `apply_tick` at most every 300 s (`force` for tests); feed kind "session",
  loud, link `/settings#sessions` (`#signed-in-sites` stays as an id inside the section for notifications raised before
  2026-12-29), title "Sign in to <Label>". `pending` reads at most 2000 waiting jobs plus the jobs
  parked with the site's signed-out note; it is empty while applying is off. `host:` sites have no terms note.
* **sites.py.** Levels in order: Applies by itself, Applies in your signed-in session, Fills the form, Alert only, Asks you to
  sign in, Stops for you, Never touched. `site_levels(linkedin, sessions)` and `for_job(job, linkedin, sessions)` take
  `sessions.states(store)`; without it every site counts as "off", so the deny-listed boards show "Asks you to sign in" and only
  a deny-listed board that is no signed-in site stays "Never touched".

## Decisions made while wiring the search (sessionlane.py, engine.py; 2026-12-29)

Each has a test in tests/apply/test_sitesearch_lane.py or tests/web/test_sessions_search.py.

* **Where it runs.** `LANES.search(store, key)` runs one search in the calling thread; `LANES.start_search` runs it in a
  thread of its own (`jobwatch-search-<key>`) that holds the site's own window (LinkedIn: LinkedIn's lane, `linkedinlane.LANE`)
  from the moment it starts. `LinkedInLane.claim_search` gives the window only while the lane is idle: no job waiting or
  running, no sign-in window, no abandoned run alive, not stopping, no other search. While a search holds it, jobs stay QUEUED
  ("jobwatch's <Label> window is searching <Label> for your roles; <Label> jobs start when it finishes") and Sign in is refused.
  The search thread is not the lane's job thread; the window (one persistent profile) is used by one of them at a time.
  `status_rows` gains `searching`.
* **When** (`search_reason`). The minute tick (`engine.apply_tick`, Auto mode only, `engine.session_searches` ->
  `LANES.schedule_searches`) starts each site that is on and has a search adapter when: signed in (`signed_out_at` not after
  `signed_in_at`), not paused, Auto mode, the applying hours open (practice mode searches too), fewer than 4 runs today (local
  date: `search_runs`, the start times of the latest 8 runs, kept next to `last_search_at` by `mark_searched`), 6 hours since
  the last run, at least one search page for the owner's roles and places (`plan_pages`), a browser. A run counts from its
  start (`mark_searched` before the window opens). `sessionlane.search_now(store, key) -> str` (the Settings button: "" when it
  started, else a plain reason) skips only the 6 hour spacing. The rules are asked again once the window is held, and before
  every page load: the site switched off or paused, Auto mode off or the hours closed stop the run ("stopped").
* **A run** (`search_run`). The pages of `plan_pages`, grouped by query; at least `MIN_GAP_S` between page loads and between
  more-button presses, also from the previous run's last load (the lane's `_search_loads`); at most 10 minutes in all
  (`SEARCH_MAX_S`, which also caps each page's load time); a page that adds no new job ends its query's later pages; stopping
  jobwatch ends a wait at once. Each page, and each press, is read with `search_state` before anything is collected:
  `sitesearch.page_state(..., requested=<the loaded address>, status=<the response status>)` on the title and the notice text
  (headings and alert regions, as `apply.linkedin._notice_text`), then a visible CAPTCHA or Turnstile box (`visible_check`),
  then the board's signed-out markers. A security check: `sessions.pause` (6 hours), a warning event, stop. Signed out:
  `sessions.mark_signed_out`, a warning event, stop (the notification follows from `pending`). No job link the rule knows on
  an UNVERIFIED board: `LAYOUT_NOTE` once and stop for this run; on a verified board that query has no results. A page that
  does not load stops the run.
* **Storing.** After the window closed: `found_to_job`, each job scored by the matcher (`engine._scorer` with the company
  domain map) and stored with `Store.upsert_jobs`, as a pasted link is; copies of the same opening from other boards are not
  merged (`_kick_sessions` and the lane's duplicate check skip an opening applied to elsewhere). The run queues nothing: Auto
  mode's candidate selection (`_kick_sessions`, from the next minute tick) queues them by its own rules, so a job outside the
  owner's filters is stored and never queued. LinkedIn: each job not stored before goes through
  `linkedinlane.add_link(store, profile, url, wide=True)` (stored and queued in LinkedIn's lane, which reads the page and checks
  the filters before anything is filled); a job stored before is left to the engine's rules (a SKIPPED or NEEDS_HUMAN job is
  not sent round again); nothing is stored when LinkedIn applying was switched off during the run.
* **The event.** One info event per run: "Searched <Label>: N new jobs, M passed your filters" (M: new jobs inside every fit
  tier with the owner's location, level and role filters, exclude words and posting-age limit); LinkedIn: "Searched LinkedIn:
  N new jobs, M sent to jobwatch's LinkedIn window, which checks each one against your filters before it applies"; "(stopped
  early: <why>)" when it stopped early. A security check, a sign-out and an unknown layout also log their own warning.
* **Turnstile.** Wellfound (a Turnstile script only) and Cutshort (an empty hidden `cf-turnstile-response` field) carry a
  passive Turnstile: `read_state`, `search_state` and `runner._gate` do not call it a security check (real-browser test on
  the recon fixtures). The widget draws its frame in a closed shadow root that `runner._CAPTCHA_JS` cannot see, so
  `sessionlane.visible_check` also counts an unanswered answer field whose box shows (at least 150 x 50 pixels): a visible
  widget stops the lane and the search; an answered one does not. Since 2026-12-29 `runner._gate` checks that box too
  (`runner._TURNSTILE_JS`, which `sessionlane.TURNSTILE_JS` is): see the fixes below.
* **Search flags.** `SITES[...].search` is True for all seven boards. Glassdoor's search pages are on glassdoor.co.in while its
  sign-in and home addresses are on glassdoor.com: whether one sign-in covers both is not known (no signed-in page was seen).

## Decisions made while fixing (2026-12-29)

Each has a test in tests/web/test_sessions_fixes.py, tests/web/test_sessions_browser.py, tests/core/test_sessions.py,
tests/apply/test_generic_challenge.py or tests/apply/test_generic_one_click.py.

* **The card keeps a site it asked about.** The notification turns "off" into "asked" within one alert pass, so the Dashboard
  and Needs you card read `pending(store, asked=True)`; the engine keeps the default (an asked site is never asked twice).
* **The link** is `/settings#sessions`, the section's own id.
* **No noise.** The broad feeds' jobs and the feeds' hosts belong to no site (see Site identity): those postings link out, and
  the lane follows such an employer link only when the owner pastes it as a lead. A known board asks with one waiting job; a
  `host:` site that is not on asks (in-app alert, OS popup subject to quiet mode, the card) only with `HOST_ASK_MIN` (3) waiting
  jobs. The others show only in Settings, Signed-in sites, as "Off" rows saying how many jobs wait there
  (`sessions.rows(store, waiting=True)`, `sessionlane.status_rows(store, waiting=True)`; /api/status reads the rows without the
  counts). The card shows the known boards first, then most waiting jobs, three of them and "and N more".
* **Jobs the title leaves undecided.** Nothing may fetch a description on these sites, so `_kick_sessions` also takes an
  "other" job still waiting for its description (`Store.unusual_pending`) on a site that is on, with the owner's filters, the
  posting-age limit, the company rules and the retry rules of the other candidates. Before its window opens the lane re-checks
  it without the description (the company rules hold; "it waits for a description check" does not); its page's details
  (`check_job`: title, company, location, description) are stored, the job is scored again and the owner's filters checked
  before anything is pressed: a hard mismatch is SKIPPED. Submit stays refused until `check_job` ran, as for a pasted link.
  A page without a description leaves such a title "not a software engineering role": SKIPPED.
* **A challenge inside the applier.** `runner._gate` (and so `generic.apply_page` before filling, after each step, after
  filling and right before Submit, and `generic.one_click` before and after its press) counts a visible unanswered Turnstile
  box: NEEDS_HUMAN with `runner.CAPTCHA_PAGE_NOTE`, which the site flow turns into a pause of the site. The vendor runs had the
  same gap (the old probe looks for the frame, which the widget hides in a closed shadow root); a passive Turnstile (an empty
  box, as on Personio's recorded form) is still no challenge.
* **Page chrome for the applier's buttons** (`generic._PAGE_CHROME_JS`): `nav` and the banner, contentinfo, navigation and
  search roles always; a `header` or `footer` only when it is outside `article, aside, main, section, [role=main|article|
  region]` and holds no `h1`. Glassdoor's Easy Apply in the pane's own header is pressed; a top bar's "Apply" or "Post a job",
  a navigation link and a page footer's control never are.
* **An offline tenant.** A DNS or connection failure opening an icims.com address (`siteflows.offline`), in the lane's own
  open or in the flow: ERROR with `siteflows.OFFLINE_NOTE` in the job's log and the lane's log, then the row is written as
  `db.STALE_QUEUED_NOTE` (back to waiting, no attempt spent) and the site holds for `OFFLINE_HOLD_S` (1 hour, "<host> is
  offline right now, so nothing was sent; jobwatch tries again in 1 hour, at HH:MM"); after it one job tries again. The hold
  lives in the lane (a restart probes at once).
* **A hidden sign-in box** is no sign-in page: `PASSWORD_CSS` is `input[type="password"]:visible` (read_state and the flow's
  watch).
* **Tenant sign-in words.** `sessions.signed_out_note` of a Workday (`*.myworkdayjobs.com`) or iCIMS (`*.icims.com`) `host:`
  site is `siteflows.TENANT_SIGNIN_NOTE`, the note its flow parks such a job with, so `pending` finds those jobs.
* **A new tab.** A one-click press that opens a tab: on the same site jobwatch reads that tab (its form goes to apply_page,
  else the confirmation rules); on another host nothing is typed there: NEEDS_HUMAN `runner.MOVED_NOTE` naming the host
  (UNCONFIRMED when a form request went out).
* **Boards that are not on.** A job whose apply address is a known board that is not on is claimed by no lane and the
  anonymous client still refuses that address (`net.BLOCKED`).

## Decisions made while fixing safety review 3 (siteflows.py, generic.py, runner.fill_one; 2026-12-29)

Each has a test in tests/apply/test_signed_safe_apply.py (fixtures `signed_safe_*.html`), tests/apply/test_siteflows.py or
tests/apply/test_generic_challenge.py.

* **The job's own page, every time.** The site flow checks the landed page against the job's site and the job's own id before
  anything (see Site flows); `generic.apply_page` and `generic.one_click` take `expected_url` (the flow passes the job's
  address) and stop on any page, step or new tab that is not on that site (MOVED). The job's stored title and company are only
  ever replaced by the page's details after both checks passed.
* **Final controls.** A button whose words say submit, send or apply anywhere ("Review and submit", "Continue and submit",
  "Proceed to submit my application", "Next: submit application", "Save and submit") is the final control: only with Auto,
  nothing missing, the marker first, one press; practice and Review never press it. A step is never such a button, nor one
  that leaves the form for other jobs or pages ("Continue browsing jobs", "Next job"). Practice never presses a "Save and ..."
  step (it saves a draft on the site), and on Workday tenants it stops at the first page.
* **Sign-in boxes inside the applier.** Before every fill and before every press, the form area (its dialog, else the form and
  the headings right above it) is a sign-in box when a heading says Sign in, Log in, Sign up, Register, Create an account or
  password, Verify your email, Enter the code or Check your inbox, or when it asks only for an email, a username, a phone or a
  code and says sign in / one-time code / verify, or offers only Continue, Next, Sign in or Send code. After a one-click press
  every dialog that shows is read the same way (a username-only box is no application field, so the scan sees no form there).
  Signed out, nothing typed (not even the email), nothing pressed. Job alert, newsletter and talent community boxes never
  count.
* **One-click confirmation.** After the press an application form that shows goes to apply_page first; only then the site's
  own confirmation counts: success wording anywhere on the page, "applied" only in a status or alert message, or the pressed
  button now saying Applied, after a form request. "Have you applied here before?" is no confirmation, and a same-site POST
  alone is no evidence.
* **The probe.** Decision 2 says jobwatch submits by itself after the site structure was learned; for the unverified boards
  and every `host:` site it was never seen signed in. So there the first automatic application is a probe, and Auto sends only
  when the one Apply control is in the job's main area and the address names this job (Site flows). The state lives in the
  setting `siteprobe:<key>` (`{"state": "passed" | "handover" | "due", "status", "at"}`); `probe_state`, `probe_due`,
  `may_submit`, `probe_result(store, key, status, pressed=True)` and `probe_reset(store, key)` are the lane's hooks. A
  `run(..., store=store)` in "handover" never presses or sends there.
* **No password typing.** `runner.fill_one` (the vendor runs share it) reads the control's type right before typing and again
  right after: a password or hidden field is never typed into, and a field the page turned into a password field while it was
  typed into is cleared; the field then counts as not filled.
