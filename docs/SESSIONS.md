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
* A CAPTCHA, security check, "unusual activity" or rate-limit page, and a one-time code the site asks for before jobwatch
  pressed anything in the run, stops that site at once: the job is NEEDS_HUMAN, the site pauses for `PAUSE_S` (6 h) and says
  so; a CAPTCHA or Turnstile box that shows beside a verification step pauses it too. CAPTCHA wording and frames are read on
  the whole page. The security and code words are read where a site shows a check: the page title, h1 and h2 headings,
  status and live regions, dialogs and field labels (parts up to 300 characters) and alert regions (up to 1,000); before any
  press also the whole page when it does not show the job's title (a check page, whatever site chrome is around it); after a
  press, or on a page the job page led to, also the lines that press brought ("Enter the verification code we sent to your
  email" under the form), never the site's chrome or a description that was already there. Ordinary codes (ZIP, postal,
  country, referral, promotion) are taken out first. So a job whose description asks for "security code reviews", fraud
  work on "unusual activity" or says "users enter the verification code we text them" is applied to, and a footer that
  says "we never ask for your verification code" is no check. Known limits: a security notice shown only as plain text on
  the job's own page, outside headings, alerts and dialogs (or in a dialog longer than 300 characters), is not read before
  the press (the CAPTCHA checks still are); a description that a press brings in (an /apply page that repeats it) is read;
  a pasted-link job whose own title names "unusual activity" or a "verification code" pauses its site. A
  code or verification step inside the job's own application (Site flows, Verification steps) is that job's step:
  NEEDS_HUMAN, no pause. Nothing is solved or bypassed. No stealth: no user-agent or webdriver changes, no simulated human
  input, no fingerprint tricks.
* jobwatch's anonymous HTTP client keeps refusing these sites (`net.py` and `sources._common.OFF_LIMITS` stay as they are): the
  only way jobwatch touches them is the owner's signed-in browser window, after the owner accepted that site's notification.
* Submit only when every required question is answered and filled; the Submit marker is written before the click; SUBMITTED
  only on a recognised confirmation that followed a form request; otherwise UNCONFIRMED or NEEDS_HUMAN. Practice mode and
  Review mode fill the first page of a form only and press no form control at all (no Next, Continue, Save and continue or
  Submit; on LinkedIn no Easy Apply step; on Workday not even "Apply Manually"); in Auto mode the marker is written before
  every press of a form control, LinkedIn's Easy Apply steps included. A button that sends a code or a one-time password is
  never pressed in any mode (one that sends a verification link as below), nor is any button of a box that asks only for a
  phone, an e-mail or a code
  and speaks of sending, texting or calling with a code or of verifying or validating the number or e-mail (also beside
  words about updates or alerts), whatever that button says. A verification link, confirming the number and a heading
  asking to confirm the e-mail count the same way only in a box without such words, without checkboxes and without the
  application's final control: an application's last step and a newsletter box say them too, so a box that sends a
  verification link and has a Submit or Apply button, a checkbox or such words is pressed like an ordinary step. Real sites' verification
  wordings were never seen: a box that names none of these, or says them only in those other boxes, is filled and pressed
  as an ordinary step. A form left to the owner stays open in
  the site's window for 15 minutes; jobwatch presses nothing there. Applying hours, the global daily cap, the per-site daily
  cap, the company cooldown and duplicate checks apply.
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
(`sessions.alert_family`); each tenant keeps its own Settings row and card line. For a `host:` site that is no Workday or
iCIMS tenant (`siteflows.sign_in_hint` gives `HOST_OPENS_NOTE`, read through `sessions.sign_in_hint`), nobody knows whether
it asks for a sign-in: its card line, its Settings row and its alert (title "Let jobwatch apply on <host>") read "jobwatch
applies to <N> jobs on <host> in its own window; sign in there if it asks you to." with the action "Let jobwatch apply there"
(accept); a vendor whose tenants all have that hint (Taleo, SuccessFactors) says in its one notification "jobwatch applies to
them in its own window for each (Settings, Signed-in sites); sign in there if one asks you to." A site that is on and was
found signed out is asked to sign in again whatever its hint. A job parked because its site's window was signed out (or a tenant's account step) shows on Needs you
with that site's own action instead of an apply button: Sign in (`/signin`), I'm signed in while its window is open, or Sign in
and let jobwatch apply (`/accept`) when the site was turned off since, and says that in Auto mode the job goes out again by
itself once signed in. A job parked for a security check says when the pause ends and offers no button.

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
* A fill left to the owner (FILLED outside practice: Review mode, a site handed over after its probe, a page jobwatch was not
  sure of): the site's window stays open up to 15 minutes (`sessionlane.OWNER_WAIT_S`, `runner.HUMAN_WAIT_S`) for the owner to
  check the form, finish it and press Submit there; jobwatch presses and types nothing meanwhile. The owner gets the "Ready to
  submit" notification when the window opens for them, and the site's lane holds its next job ("jobwatch's <Label> window
  shows a filled application for you to check and submit yourself until HH:MM (or until you close that window); the next
  <Label> job starts after that"). The owner's own Submit counts by the person-completed rule of the assist lane: a form
  request to the site seen, then its confirmation wording: SUBMITTED "submitted by you" (never jobwatch's own: no probe is
  decided by it; a handed-over site is due for its probe again, `siteflows.probe_reset`). The window closed by the owner,
  the 15 minutes or a stop leave the job FILLED with a note saying so. No window waits on a run whose Submit the lane
  refused (the cap, the hours or a mode switch: the job goes back to waiting), held, abandoned or stopped. LinkedIn's lane
  has its own wait in its Easy Apply window (apply/linkedin.py).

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
most `MAX_STEPS`, never a button that leaves the form or sends a code or link), then Submit only with auto_submit, nothing
missing, every field verified, and the vendor-host watch still on the same site; confirmation as in the runner (form request
seen, success wording or the site's own "applied" marker). Practice and Review: fill the first page only and press no form
control (no Next, no Continue, no Submit); Auto: the Submit marker is written before the first press of any form control.

## Site flows (`src/jobwatch/apply/siteflows.py`)

`run(page, job, answers, *, site, auto_submit, practice, on_event, on_record, should_stop, check_job, expected_url="",
store=None) -> Result` (the lane's fields; `expected_url` the address the lane opened, default the job's own address; `store`
for the probe), never raises. First the page must still be the job's: on its site (`on_site`: the same site as `expected_url`,
or an address of the site key itself) else NEEDS_HUMAN `runner.MOVED_NOTE` naming the host (a posting of a vendor jobwatch
fills, `vendor_url`: SKIPPED `LANDED_NOTE` with `external` set to it, so the lane hands it to the apply queue), and not another job of the
site (`same_job`: the site's job id, or the job path, of the landed address against the job's own stored addresses) else
NEEDS_HUMAN `OTHER_JOB_NOTE`; in all these cases nothing is read, typed, chosen or pressed and `check_job` is never called. It reads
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
  any other two controls are two. "Applied" on the job's own control or its own status (the site's selector, else an Applied
  control that passed these rules and is no tab or menu entry, shows no count such as "Applied (3)", is no link to another
  page, sits in no list item or article other than the job's own and, where the page has a main area, is inside it): SKIPPED,
  never another card's Apply; a greyed-out Apply counts as a control that is never pressed. Exactly one, else NEEDS_HUMAN;
  only "Sign in to apply": signed out.
* **The probe, on every site.** No site's signed-in apply flow was ever seen, so every site's first automatic application is
  its probe (`probe_state` "due" for the seven boards and every `host:` site until one is confirmed; LinkedIn's own lane reads
  and reports it under the key "linkedin", `linkedinlane.LinkedInLane._probe`): when it ends UNCONFIRMED,
  NEEDS_HUMAN or ERROR after a press that may have sent (`probe_result`), the site is handed over: jobwatch fills and leaves
  the last step to the owner there (FILLED `HANDOVER_NOTE`) until `probe_reset` (the owner applied to one there, or turned the
  site on again). On unverified sites (`unverified`: `UNVERIFIED` and every `host:` key) Auto also presses a one-click control
  or sends a form only when the one Apply control sits in the job's main area (inside `main` when the page has one) and
  `same_job` confirms the address names this job; else FILLED `UNSURE_NOTE`.
* **What it does.** A link to another site: `external` (status SKIPPED), never opened. A same-site link that says it leads to
  the employer's site: opened by GET, `external` when it landed elsewhere. A same-site link the site is known to open its
  application with: GET, then the tenant steps and `generic.apply_page`. Anything else may apply when pressed: practice and
  review never press it (FILLED "ready: press Apply yourself"); Auto: `generic.one_click` (right before the press the control
  is identified again, `_still`: the page is still this job and the one Apply control has the same words, address and position,
  else NEEDS_HUMAN `CHANGED_NOTE` and nothing is pressed; then the marker and one press of that element; a form that opens goes
  to apply_page, whose own markers come before each of its presses). A press after which no form request went out and only a
  form showed (apply_page then pressed nothing, or stopped for a question or a code step with no form request since its own
  first marker), a verification step, a sign-in box or a password field (signed out), or a posting of a vendor jobwatch fills
  (`external`) sent nothing: the `"nothing_sent"` record follows (`{"url", "why": "form" | "sign-in" |
  "vendor"}`), which tells the lane the marker's press was none, and the result stays what the page showed (the form's
  questions, signed out, external). Any other NEEDS_HUMAN after the press (a form request went out, or no form showed, so the
  site may have applied by itself, or another site's page) stays UNCONFIRMED (`generic.PRESSED_THEN_NOTE`) or keeps the
  marker, with `pause=True` when a check showed.
* Results: generic's sign-in page note becomes `signed_out=True`; CAPTCHA, code and unusual-activity notes `pause=True`; a code
  or verification control in the job's form, or a verification step (`generic.VERIFY_NOTE`, `generic.is_verify_note`), is that
  job's own step: no sign-out, and no pause unless a CAPTCHA or Turnstile box shows beside it (`sessionlane.visible_check`;
  one_click and apply_page read a CAPTCHA, security or unusual-activity check before the verification step, so the site
  pauses).
* **Verification steps.** A box (the form area or a dialog) whose visible fields are at most three phone, email or code fields
  (a country or dialling code beside them) and whose words speak of a code, an OTP, a one-time password, an SMS or text
  message, sending, texting or calling with a code, or verifying or validating the number or email ("make sure this number is
  yours" too) is the owner's step whatever its button says ("Continue", "Next", even "Submit application"): VERIFY_NOTE naming
  that button, nothing typed (not even the number) and nothing pressed, in every mode. The soft words, a verification or
  confirmation link, a link to confirm or verify (never "your subscription"), confirming the number and a heading "Confirm
  your email" (`generic._VERIFY_SOFT_RE`), count only in a box without the application's final control (`generic._FINAL_RE`:
  "Submit application", "Apply"), without checkboxes and without the alert words below, because an application's last step
  ("after you submit we will email you a confirmation link", "please confirm your phone number so the recruiter can reach
  you") and a double opt-in newsletter box say them too. Sign-in words (sign in, log in, account, password, user name, magic
  link) leave the box to the sign-in rules; boxes headed as a job alert, newsletter or talent pool box and boxes with a postal
  or other ordinary code field are no verification step. A box whose text also speaks of updates, alerts, a newsletter, a
  talent pool or interest is one only with the strong words (`generic._VERIFY_STRONG_RE`: the code words and verifying or
  validating the number or email above; a bare "SMS" or "text message" is not enough there), and only then may it also hold
  consent checkboxes. Known limit, safe direction: an ordinary contact step with Next or Continue that says "please confirm
  your phone number", asks to validate the number or to make sure it is yours, or speaks of text messages still reads as a
  verification step; the job goes to Needs you with nothing
  typed, and Needs you cannot reopen such a step, so the owner applies to it by hand. Before jobwatch pressed anything in the
  run a box with a code field only is the site's own code check (`generic.CODE_NOTE`, the site pauses), as before.
* `sign_in_hint(site)`: for a `host:` site that is no Workday or iCIMS tenant, whose sign-in need is unknown,
  `HOST_OPENS_NOTE` ("jobwatch opens <host> in its own window; sign in there if it asks you to"); "" for the boards and the
  tenants.

Per site (signed-out recon of 2026-12-28; no signed-in page of any site was seen, so every press, panel and form below is
UNVERIFIED and the tests use hand-written `*_synthetic.html` pages for it):

| Site | Rule | Seen (VERIFIED) | Not seen (UNVERIFIED) |
|---|---|---|---|
| Instahyre | `button#job_details_top`; one-click unknown; the probe | the control, "Apply now"; signed out it opens a sign-up box | what it does signed in |
| Wellfound | `button[data-job-apply]` -> GET `<job address>?autoOpenApplication=true` (the button's own target), then apply_page; the probe | two copies of the control and their target | the application panel |
| Cutshort | `button[label="Apply to this job"]` (two copies count once); one-click unknown; the probe | the controls, no address | what they do signed in |
| Glassdoor | `button[data-test="easyApply"]`; "Sign in to apply" -> signed out; one-click unknown; the header control counts as the job's only when its h1 holds the job's title; the pane's header and a mobile bar showing both is two controls (left for you); the probe | the control in the detail pane's own header (search page; the job page was blocked) | Easy Apply itself, whether the mobile bar shows on a desktop |
| Workday tenants (`*.myworkdayjobs.com`, `*.myworkdaysite.com`) | `a[data-automation-id="adventureButton"]` -> GET `<posting>/apply`, then in Auto mode "Apply Manually", then the wizard (Save and Continue / Next / Review, Submit); practice, review and a handed-over tenant stop at the start page and press nothing, not even "Apply Manually" (FILLED `CHOICE_YOURS_NOTE`); a sign-in or create-account page -> signed out ("sign in or create your account for this employer yourself"); `host:` key: the probe | the control and its /apply address | the start page, account, steps, confirmation |
| iCIMS tenants | the apply link (`?mode=apply` or `/apply`) by GET (a same-site form frame by GET too); a DNS or connection failure on an icims.com host -> ERROR "<host> is offline right now ... nothing was sent" (nothing pressed); a login page -> signed out | the apply address shape on an employer page; the tenant did not resolve | everything on the tenant |
| LinkedIn | its own lane and Easy Apply filler (`linkedinlane.py`, `apply/linkedin.py`, docs/LINKEDIN.md), not this flow; the same rules: Review fills the first step and presses no Easy Apply control, Auto writes the marker before every press of Next, Review and Submit, "nothing_sent" after a question with no form request, and the probe (key "linkedin") | nothing (bot walls) | everything |
| Naukri, Indeed | `UNVERIFIED`: the generic rules only, and the probe | nothing (bot walls) | everything |
| other `host:` sites | the generic rules only, and the probe | | |

In Auto mode "Apply Manually" because it is a navigation choice after which jobwatch reads and answers every question itself (a run
that will not submit presses nothing at all); "Autofill with
Resume" uploads the resume before the form was read and "Use My Last Application" carries over answers the owner did not give
for this job, so neither is ever pressed.

## Engine, sites and UI

* engine: candidate selection includes jobs claimed by an "on" session site (scope: all fit tiers, owner filters kept); the
  scheduler runs searches; `pending` drives notifications; `/api/status` gains `sessions`.
* sites.py: a "Signed-in sites" level: "Applies in your signed-in session" for the sites that are on (known boards and `host:`
  sites), "Asks you to sign in" for the known boards that are neither on nor dismissed; a `host:` site that is not on keeps its
  vendor's row (for most, Alert only) and shows as an Off row under Settings, Signed-in sites once jobs wait there. The
  deny-listed "Never touched" row keeps only the boards the owner dismissed.
* Queue numbers: the Auto queue on Dashboard and Needs you is the unattended pool's own waiting and running jobs against its
  limit of 50; the signed-in sites' lanes (LinkedIn's included) are a separate "Signed-in sites: N waiting, M running" figure
  that has no limit in common with the pool.
* Job page: an alert-only job says why (the vendor's own reason, for example that an Atlassian careers page sends applications
  to an iCIMS site that requires an account, or that SmartRecruiters' apply pages sit behind a bot wall) and, when its apply
  address is on a site that is not turned on, which site it belongs to; a job of a board that is on or asks for a sign-in says
  what the site does with it instead of "jobwatch cannot fill this site".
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
  2026-12-29), title "Sign in to <Label>" ("Let jobwatch apply on <host>" for a `host:` site with a sign-in hint, see The
  notification). `pending` reads at most 2000 waiting jobs plus the jobs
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
  step (it saves a draft on the site), and on Workday tenants it stops at the first page. Since review 4 (D1, D3 below):
  practice and Review press no step at all, and the final control is an allow-list without code words.
* **Sign-in boxes inside the applier.** Before every fill and before every press, the form area (its dialog, else the form and
  the headings right above it) is a sign-in box when a heading says Sign in, Log in, Sign up, Register, Create an account or
  password, Verify your email, Enter the code or Check your inbox, or when it asks only for an email, a username, a phone or a
  code and says sign in / one-time code / verify, or offers only Continue, Next, Sign in or Send code. After a one-click press
  every dialog that shows is read the same way (a username-only box is no application field, so the scan sees no form there).
  Signed out, nothing typed (not even the email), nothing pressed. Job alert, newsletter and talent community boxes never
  count. Since review 4 (D5 below): "offers only Continue or Next" no longer makes a sign-in box; sign-in words do.
* **One-click confirmation.** After the press an application form that shows goes to apply_page first; only then the site's
  own confirmation counts: success wording anywhere on the page, "applied" only in a status or alert message, or the pressed
  button now saying Applied, after a form request. "Have you applied here before?" is no confirmation, and a same-site POST
  alone is no evidence.
* **The probe.** Decision 2 says jobwatch submits by itself after the site structure was learned; for the unverified boards
  and every `host:` site it was never seen signed in. So there the first automatic application is a probe, and Auto sends only
  when the one Apply control is in the job's main area and the address names this job (Site flows). The state lives in the
  setting `siteprobe:<key>` (`{"state": "passed" | "handover" | "due", "status", "at"}`); `probe_state`, `probe_due`,
  `may_submit`, `probe_result(store, key, status, pressed=True)` and `probe_reset(store, key)` are the lane's hooks. A
  `run(..., store=store)` in "handover" never presses or sends there. Since review 4 (D6 below) every site has its probe.
* **No password typing.** `runner.fill_one` (the vendor runs share it) reads the control's type right before typing and again
  right after: a password or hidden field is never typed into, and a field the page turned into a password field while it was
  typed into is cleared; the field then counts as not filled.

## Decisions made while fixing confirmation review 4 (generic.py, siteflows.py; 2026-12-29)

The lead's decisions D1 to D8 as the applier and the site flows carry them out. Each has a test in tests/apply/test_r5_apply.py
(fixtures `r5_*.html`), tests/apply/test_signed_safe_apply.py, tests/apply/test_generic_apply.py or tests/apply/test_siteflows.py.

* **D1, no press in practice and review.** Practice and Review mode fill the page that shows and press nothing of the form: no
  step (Next, Continue, Review, Save and continue) and no final control, because any of them may send it (a plain "Continue"
  that posts the form, review 4 N-2). FILLED with the practice note, in Review "filled the first page; the next steps and
  Submit are yours" (`generic.FIRST_PAGE_NOTE`, or `FILLED_NOTE` when the page's only control is its Submit). Workday's
  practice rule is now every site's (`apply_page` has no `walk_practice` any more).
* **D2, the marker before every press in Auto.** `on_record("submitting")` comes right before every press of a step as well as
  before the final control; a refused marker presses nothing (`STEP_MARKER_NOTE`, `MARKER_NOTE`). After a step was pressed the
  job counts as possibly sent: a stop or an error before a confirmation is UNCONFIRMED `STEP_STOPPED_NOTE`, a stop for a
  question or another NEEDS_HUMAN ends NEEDS_HUMAN with `STEP_KEPT` ("a step of this application was already sent, so the
  site may have kept your earlier steps") inside the note, before a "missing: ... [kinds]" note's kinds. The lane keeps its
  marker rules (the UNCONFIRMED row of the first marker, never retried automatically).
* **D3, codes and verification.** A visible button or link in the form area or its dialog whose words are about a code or a
  verification (`generic._VERIFY_RE`: Send OTP, Send code, Get code, Resend, Verify phone, email or number, Request code, Text
  me, Call me, verification or one-time code) is never pressed: in Auto mode the job ends NEEDS_HUMAN `VERIFY_NOTE` (`[code]`)
  before any press of that page, with no marker and no site pause (`is_verify_note`; a site's own code check, `CODE_NOTE`,
  still pauses). The final control is an allow-list (`generic._FINAL_RE`: Submit, Submit application, Send application,
  Apply, Apply now, Apply for this job, Finish or Complete application, and Submit or Send application after Review,
  Continue, Proceed, Next, Save or Confirm), or a name that starts with Submit, never one with a code word (`Send OTP`,
  `Submit code`); a bare "Send" is no longer a final control here, nor "Continue to apply".
* **D4, a one-click press that only opened a form.** No form request seen after the press and a form opened: apply_page fills it
  with D1 and D2; when it then presses nothing (a question, a refused marker, a code step) the result is what it found (the
  question stays NEEDS_HUMAN, so the job reaches Needs you) and `"nothing_sent"` follows, so the probe is not decided and the
  job may run again. A form request while the form was filled counts as sent (PRESSED_THEN_NOTE). Only a press after which a
  form request was seen, or after which no form showed (it may have applied by itself), keeps the UNCONFIRMED marker.
* **D5, sign-in boxes need sign-in words.** A box of at most three email, username, phone or code fields is a sign-in box only
  when a heading says so or its words (text, headings, buttons) say sign in, log in, password, account, verification code,
  one-time code or OTP, or its field takes "Email or username"; Continue or Next alone no longer count. A step asking only for
  email and phone with Next is an application step (`r5_contact_step.html`).
* **D6, the probe everywhere.** `siteflows.probe_state` is never "verified": the four boards whose signed-out pages were seen
  (Instahyre, Wellfound, Cutshort, Glassdoor) have their probe like the others, and a handed-over board fills only. The tests
  that pinned "verified" now pin "due" and the handover (no signed-in apply flow was seen on any site).
* **D7, the site flow's side of N-7, N-11 and N-13.** A sign-in box or password field after a pressed Apply with no form
  request: signed out (`signed_out=True`, the resumable park), `"nothing_sent"`, the probe untouched. A job address, GET or
  press that lands on a posting of a vendor jobwatch fills (`vendor_url`: https and `apply.linkedin.fillable_vendor`): SKIPPED
  `LANDED_NOTE` (after a press `EXTERNAL_NOTE` and `"nothing_sent"`) with `external` set, so the lane hands it to the apply
  queue. "Applied" is
  read only on the job's own control or status (see The Apply control): a tab, a menu entry, a count, a link to another page
  or another list entry never makes a job SKIPPED.
* **D8, sign-in words for `host:` sites.** `siteflows.sign_in_hint` / `HOST_OPENS_NOTE` for the card and Settings lines of a
  `host:` site whose sign-in need is unknown; the flow's own notes claim a sign-in only after a page showed one.

## Decisions made while wrapping up review 5 (applyqueue.py, counts.py, engine.py, record.py, the Settings rows; 2026-12-29)

Each has a test in tests/web/test_r5_wrap.py, tests/web/test_r5_lane.py or tests/web/test_sessions_fixes.py.

* **2026-12-29, the job's own marker and the cap.** At a Submit marker `linkedinlane.cap_full(store, job_id)` counts every
  other job's marker of this cap day and the apply queue's running jobs that have no marker yet (`pool_unmarked`); the job's
  own earlier marker takes no second place (`counted_today`: a run that writes the marker more than once, Apply and then the
  form's Submit, uses one place).
* **2026-12-29, the applying hours at the first marker only.** For a job Auto mode queued, Auto mode and practice mode are read
  again at every marker of the run; the applying hours only at its first (`submit_refusal(store, again)`): they say when an
  application may start, so a run that pressed a control already is not stopped half way by them.
* **2026-12-29, a press that sent nothing.** A Submit marker followed right away by `sessionlane.NOTHING_SENT_NOTE` (the flow's
  `"nothing_sent"` record) takes no place of the daily cap (`counts.cap_count`, `counts.counted_job`, so `cap_full` charges
  that job a new place at its next marker) nor of the site's own count (`sessions.today`); it is no Submit click
  (`engine.submit_clicked` is `sessionlane.maybe_sent`, so a retry and `requeue_answered` after you answered its question may
  send it again); and its job log line has its own kind, "not sent" with "nothing reached the site: ..." (`record.status_kind`
  "not_sent"), never "failed".
* **2026-12-29, pasted links of a board that is off.** A pasted link to a known board that is not on is stored (title
  placeholder, nothing fetched) and waits there, counted by `sessions.pending`; once the board is on, `engine._kick_sessions`
  queues it (`sessions.pasted_waiting`, every fit tier: you chose it) and the lane's `check_job` reads its page and checks
  your filters before anything is filled.
* **2026-12-29, a stuck row.** While a run or search the watchdog gave up on is still alive (`stuck` in
  `sessionlane.status_rows`), the site's Settings row shows `sessions.STUCK_TEXT` as its state and offers Turn off only (no
  Sign in, no Search now): no window of the site opens until that thread ends or jobwatch restarts.
* **2026-12-29, the site's daily count.** The per-site count and cap (`sessions.today`; the Settings column "Filled or sent
  today, per day", "N of M filled or sent today") count every form jobwatch filled or sent on the site this cap day
  (FILLED, SUBMITTED, UNCONFIRMED, in every mode); practice fills never.
* **2026-12-29, the apply queue's marker takes the lanes' cap lock (N-9).** The queue's own Submit marker (on_record
  "submitting") goes through `linkedinlane.refuse_submit(store, job_id, False)`: the daily cap is read again under
  `SUBMIT_LOCK` and the marker is written before the lock is released, as in the lanes, so a pick between a lane's two cap
  reads can no longer take the cap's last place twice. A refusal raises `SubmitRefused` (`runner._emit` answers False: Submit
  is not pressed) and the job goes back to waiting with no attempt spent (`linkedinlane.unsent`). Lock order: `SUBMIT_LOCK`
  first, then the queue's own lock (`cap_full` reads `APPLY.status()`); the marker runs in the job's own thread, never while
  the queue's lock is held.
* **2026-12-29, an off host's Settings row.** A `host:` site whose sign-in need is unknown and that is not on reads "N jobs
  wait on <host>. Turn it on and jobwatch applies to them in its own window; sign in there if it asks you to." in Settings
  (it said jobwatch applies, while it was off); a host that is on keeps "jobwatch applies to N jobs on <host> in its own
  window; sign in there if it asks you to.", and the card keeps that line next to its "Let jobwatch apply there".
* **2026-12-29, the lane's watch.** A password field on a page of the job's own site trips the lane's watch (signed out);
  another host's page never does (the moved and vendor rules handle it). A watch told no address and no site counts every
  page as the job's site.

## Decisions made while fixing confirmation review 5, the lane side (sessionlane.py, sessions.py, applyqueue.py, forecast.py, record.py; 2026-12-29)

Each has a test in tests/web/test_r6_lane.py.

* **F-9, the window waits for the owner.** See The lane above. The wait is `sessionlane.wait_for_owner` inside the run's own
  window (the window closes only after it); the lane learns of it from the `"waiting"` record, which also stretches the job's
  time limit by the wait plus `WAIT_MARGIN_S`, and refuses it (no wait) when its Submit was refused, held, abandoned or stopped.
  A page whose text cannot be read when the wait would start is not waited on.
* **F-10, a host's notification.** `sessions.alert_text`, `alert_title`, `family_text` and the card's and Settings' line
  (`views/_sessions.unknown_need`, `host_line`) all read `sessions.sign_in_hint` (siteflows' own rule), so the alert, the card
  and the row of one site say the same thing.
* **P0-5 residual, a count on a frozen page.** Every locator count made through `_Timed` (a search result page, the sign-in
  check's home page) first asks the page's own thread with a timed `wait_for_function` (`_TimedLoc`); Playwright's count has no
  time limit of its own. A page that does not answer raises `_Frozen` (the search stops "frozen"; the sign-in check answers "").
* **N-9 residual, the pool's pick.** The pick's daily-cap check counts the jobs waiting for the browser extension that have no
  marker yet, as `linkedinlane.pool_unmarked` does at the marker, read from the store only (`_ext_unmarked_locked`; the queue's
  own lock is held there). A pool job is no longer filled only to be refused at its marker.
* **F-8, the marker's log line.** The job log line of the Submit marker's row reads "jobwatch pressed a control that could send
  this application" (`record.PRESSED_TEXT`, `generic.PRESSED_CONTROL_NOTE`); the row's own note stays
  `applyqueue.SUBMIT_CLICKED_NOTE`, which `maybe_sent`, `counts` and the apply queue compare. A run that ends in an error after
  a press that was a step, not Submit (the flow's marker data `final: False`), is UNCONFIRMED with
  `sessionlane.STEP_STOPPED_NOTE` instead of "Submit was clicked ...".
* **N-12, Tonight adds up.** A paused or signed-out signed-in site's sentence names its ready jobs ("1 job ready there waits for
  that"), so the site sentences add up to the first sentence's "of them on your signed-in sites".
* **LinkedIn's row.** `sessions.rows` reads LinkedIn's probe too (key "linkedin"): a handed-over LinkedIn shows "Fills, you
  submit"; `accept` resets every site's probe, LinkedIn's included.

## Decisions made while fixing confirmation review 5, the applier side (generic.py, siteflows.py, apply/linkedin.py, linkedinlane.py; 2026-12-29)

Each has a test in tests/apply/test_r6_apply.py (fixtures `r6_*.html`) or tests/web/test_r6_linkedin.py.

* **F-1, F-5, F-6, what the step asks.** A verification step (Site flows, Verification steps) is read before any check or
  sign-in rule: at the top of every apply_page step (a code field alone only after a step of this run was pressed) and after a
  one-click press (every dialog showing, then the form area). VERIFY_NOTE, nothing typed or pressed, no sign-out (F-5: "Verify
  your mobile number" boxes were read as sign-in boxes), no pause and no hand-over (F-6: "receive a verification code" tripped
  the site's own code check). After a press with no form request it is `"nothing_sent"` (no cap place, no probe); with one the
  job stays UNCONFIRMED (`PRESSED_THEN_NOTE` with the verification note inside, still no pause). A contact box that only says
  "We send you a one-time code" is now such a step (it was a sign-in box); with a sign-in word it stays a sign-in box. Both
  type and press nothing.
* **F-7, verification words.** `generic._VERIFY_RE` needs a code noun (code, OTP, passcode, one-time password, a 6-digit code,
  an SMS), or verify, confirm or validate applied to a phone, mobile, number, email or code ("Verify phone", "Confirm number",
  "Phone verification"); "Verify", "Resend", "Text me", "Call me" and "Validate" count only as a control's whole name. "How we
  verify employment history", "E-Verify", "Email me a link to apply later", "Get the link", "Send link", "Text me updates" and
  "Call me back about this role" are none; Submit, Submit application, Apply, Apply now and Apply for this job stay final.
* **F-3, a step that sent nothing.** apply_page watches form requests (`runner._Watch`, `_submission`) from the run's first
  marker on. A stop for a question or a code step after a step press, with no form request since then, ends with the plain
  note and `"nothing_sent"` (`{"url", "why": "form"}`): the lane clears the marker (no cap place, not maybe sent, no probe; Needs
  you can take the answer and send the job again). A request since then keeps `STEP_KEPT` and the marker; other stops after a
  step (stuck, too many steps, a check, a sign-in box) keep them too. Inside one_click the run's first marker is Apply's:
  apply_page's "nothing_sent" passes only while no form request went out since the Apply press (else the note says a step was
  sent). Telemetry never counts; a request that is no POST, PUT or PATCH (a GET, a beacon, a socket message) is not seen, as
  in D4.
* **F-4, a POST while the form opens, a known limit.** A same-site POST right after Apply, before anything was filled (a site
  loading its form's questions), cannot be told from a one-click application sent with the stored profile that then shows a
  follow-up form: the request's address and kind are the same and its body is the site's own. So the job stays UNCONFIRMED
  (`PRESSED_THEN_NOTE` with the question), the site's probe hands it over and the owner checks the site; jobwatch never risks
  applying twice for it (`r6_q_ping.html` pins this).
* **F-11, Workday's start page.** A run that will not submit (practice, review, a hand-over, an unsure page) stops at the
  tenant's start page and presses nothing, not even "Apply Manually": FILLED `siteflows.CHOICE_YOURS_NOTE` (practice: the
  practice note first). Auto mode still chooses it. `flow_for` also takes `*.myworkdaysite.com` tenants as Workday's
  (`sessions.TENANT_FAMILIES` lists them).
* **F-8, the marker's own words.** Every "submitting" record says what it is for: `{"url", "final": True}` before the form's
  Submit (generic and LinkedIn), `{"url", "final": False, "note": generic.PRESSED_CONTROL_NOTE}` ("jobwatch pressed a control
  that could send this application") before Apply, a step, Next or Review. The lane's row note is unchanged.
* **F-2, LinkedIn.** Review mode presses Easy Apply (it opens the dialog), fills the first step, presses no Next, Review or
  Submit and waits in the window for the owner to finish it (`apply.linkedin.READY_ALERT`, `WAITING_NOTE`). Auto writes the
  marker before every press of Next, Review and Submit (a refused one presses nothing: `STEP_MARKER_NOTE`); a stop or an error
  after a step is UNCONFIRMED `STEP_STOPPED_NOTE`; a question after a step with no form request is `"nothing_sent"` (the lane
  writes `sessionlane.NOTHING_SENT_NOTE` right after the marker), else the note says a step was sent. LinkedIn's first
  automatic application is its probe (`siteflows.probe_*`, key "linkedin"; the lane runs one job at a time, so it runs alone):
  an UNCONFIRMED, NEEDS_HUMAN or ERROR end after a press, a hung run with a marker too, hands LinkedIn over (FILLED
  `siteflows.HANDOVER_NOTE`; the "First automatic application on LinkedIn: check Last night" and `sessionlane.HANDOVER_EVENT`
  events) until LinkedIn applying is turned on again (`apply.linkedin.save_settings` from off to on, `sessions.accept`); a
  later marker refused decides no probe and says why (`sessionlane.PRESSED_UNSENT_NOTE`). LinkedIn's own note says so
  (`linkedinlane.HANDOVER_NOTE`, round 7).
* **N-10, LinkedIn signed out.** While LinkedIn's window is signed out (`sessions.is_signed_out`) the LinkedIn lane holds every
  job (`linkedinlane.SIGNED_OUT_REASON`); its sign-in window still opens, and a sign-in releases them.

## Decisions made while fixing confirmation review 6 (generic.py, sessionlane.py, runner.py, linkedinlane.py, the job page; 2026-12-29)

Each has a test in tests/apply/test_r7_apply.py (fixtures `r7_*.html`), tests/web/test_r7_lane.py or (P2-6)
tests/web/test_r6_linkedin.py.

* **P1-1, a verification box that speaks of updates.** The job-alert words (alerts, newsletter, updates, talent pool,
  subscribe, interest) in a box's text no longer veto a verification step that names a code, a one-time password, a
  verification link, or verifying or confirming the number or email (`generic._VERIFY_STRONG_RE`). A bare "SMS" or "text
  message" still needs a box without those words, and a box whose heading has them ("Get job alerts") stays no
  verification step.
* **P1-2, a CAPTCHA beside a verification step.** one_click reads the CAPTCHA, security and unusual-activity checks
  (`generic._blocked`, not its code wording) before the verification step, as apply_page does; the lane reads a visible
  CAPTCHA or Turnstile box (`sessionlane.visible_check`) after a verification note too, so the site pauses. The page's code
  wording beside a verification step still never pauses it (LinkedIn's challenge words include "verification code").
* **P2-1, e-mail confirmation links.** "Confirm your email" as a heading, "a link to confirm (verify) your email", "a
  confirmation (verification) link" and "we will send you a link" make a verification step: the button that would send the
  e-mail is never pressed.
* **P2-4, consent checkboxes.** A verification box with the strong words may also hold checkboxes (an SMS consent box): it is
  the job's own step, not a sign-in box, so the site is no longer marked signed out for it.
* **P2-2, telemetry words.** `runner._telemetry` reads telemetry words from the request's host and as whole words of its path,
  never from the query (`/__api/application?src=tracking` is a form request now). A step's request to another registrable
  site that is no vendor jobwatch fills is still not seen, so after it the run can read as "nothing sent" (a known limit; the
  site still got one Submit only, from the later run).
* **P2-5, the owner's window shows another job.** `wait_for_owner(this_job=...)`: once the window showed a page that names
  another job of the site (`siteflows.same_job` is False), a confirmation there is not this job's: FILLED with
  `sessionlane.OWNER_ELSEWHERE_NOTE`, no "submitted by you", no probe reset.
* **P2-6, LinkedIn's hand-over note.** `linkedinlane.HANDOVER_NOTE` says only turning LinkedIn applying off and on again resets
  it (the owner's own Submit there does not), and the note of how the window's wait ended follows it.
* **P2-7, the job page's timeline.** A "Submit was clicked" marker row that a newer row of the job followed shows as "Press
  noted" with `job_detail.PAST_MARKER_NOTE` and no hint; the newest row says how the run ended.
* Left as they are: P2-3 (some contact steps read as verification steps: safe direction, nothing typed), F-4 (a POST while the
  form opens), and the P3 notes of review 6 (a one-click marker's "a step, not Submit" wording after an error, the Ready
  notification for a one-click Review page, the test guard not covering WebSockets or DNS).

## Decisions made while fixing confirmation review 7 (generic.py, runner.py, siteflows.py, sessionlane.py; 2026-12-29)

Each has a test in tests/apply/test_r8_apply.py (fixtures `r8_*.html`) or tests/web/test_r8_lane.py, and each test fails
without its fix (mutation-checked).

* **N3, a posting's description is no check.** The bare name of a code step ("security code", "verification code",
  `runner.CODE_NAME_RE`, never "security code reviews" and the like) and the security words ("unusual activity", "too many
  requests") count only in `runner._check_text`: the page title, h1 and h2 headings, alert, status and live regions, dialogs
  and the labels of the fields showing (short parts, none holding the job's title), and the whole page only when it is at
  most `runner.CHECK_PAGE_MAX` (1,500) characters long and does not show the job's title. A code step's own words ("enter
  the code", "the code we sent", "we emailed you a security code", `runner.CODE_RE`) and CAPTCHA wording and frames are read
  on the whole page as before. So a job whose description speaks of verification codes or unusual activity is applied to,
  and its site no longer pauses for 6 hours after every pause. Known limit: a security notice shown only as plain text in a
  long page, outside headings, alerts and dialogs, is not read before the press (the CAPTCHA checks still are).
* **N1, the soft words (supersedes P2-1's list).** A verification link, a link to confirm or verify, confirming the number
  and a "Confirm your email" heading make a verification step only in a box without the application's final control,
  without checkboxes and without the job-alert words; "a link to confirm your subscription" never does. The code words keep
  holding beside the final control, checkboxes and the alert words. An application's last step that says "we will email you
  a confirmation link" is submitted again, as before round 7.
* **N5, more code words.** "Validate your mobile number", "call you with a code", "a code by phone call" and "make sure this
  number is yours" are strong verification words.
* **N4, telemetry-looking requests (supersedes P2-2's known limit for the site's own addresses).** A POST, PUT or PATCH to the
  site itself whose address looks like telemetry (`/applicant-tracking/...`, `/trackApplication`, `/analytics/collect`) is
  kept apart (`runner._Watch.maybe`): it never confirms an application, but after it a press may have sent something
  (`_Watch.sent()`), so the run never records "nothing sent" and the job is not applied to again by itself. Telemetry on
  other sites (an analytics provider) still counts as nothing. A step's request to another registrable site that is no
  vendor jobwatch fills is still not seen (the known limit of P2-2 stands for that shape: the step itself can be posted again
  after the owner answers; the site gets one Submit only).
* **N2, another job (supersedes P2-5's rule).** `siteflows.names_other_job`: a page names another job when its job address
  is not this job's and either names a job id (the site's own id, or the last 5+ digit number of a job path or an id
  parameter) that is none of this job's, or names no id and is no confirmation address (`runner.GENERIC_CONFIRM_URL_RE`:
  /thank-you, /confirmation, /submitted, /thanks, /success). So a confirmation page under a job path (`/jobs/thank-you`) and
  this job's own form at `/jobs/apply?jobId=<its id>` are this job's (the owner's Submit there is SUBMITTED, "submitted by
  you"), and `/jobs/data-engineer-globex` on a site without job numbers is another job. When unsure the rule leans to
  "another job", which records FILLED (never applied to again by itself).
* Left as they are: the review's P3 notes (a text-only challenge beside a verification note, "Press noted" after a crash and
  "Apply again anyway"), and a newsletter slide-in beside a one-click Apply, which reads as a form after the press: the run is
  UNCONFIRMED (the press is counted; the job is not applied to again by itself), and when it was the site's first
  application by itself the site is handed over (the owner finishes the next forms there).

## Decisions made while fixing confirmation review 8 (runner.py, generic.py, siteflows.py, sessionlane.py, db.py; 2026-12-29)

Each has a test in tests/apply/test_r9_apply.py (fixtures `r9_*.html`), tests/web/test_r9_lane.py or
tests/core/test_db_threads.py, and each test fails without its fix (mutation-checked).

* **N-A, ordinary codes and code that ships (supersedes round 8's "a code step's own words anywhere").** The code words
  (`runner.CODE_RE`, `runner.CODE_NAME_RE`) are read only after ordinary codes are taken out (`runner.BENIGN_CODE_RE`: ZIP,
  postal, PIN, country, dialling, promotion, referral and similar codes, a code of conduct); "enter ... code" takes only code
  words between ("the 6-digit verification code"), and "a code sent" counts only when it was sent to you or your e-mail,
  phone or number, or ends there ("A code was sent."). Like the security words they are read where a site shows a check
  (`runner._check_text`) and, after a press, in the lines that press brought (`runner._new_lines`, the page's text before the
  press: Submit, a one-click Apply, a form step, the owner's window), never in a posting's description. "Enter your ZIP
  code", "Enter the country code too" and "every line of code sent to production" are no code step.
* **N-B, long alerts and check pages in site chrome.** Alert, status and live regions are read up to 1,000 characters
  (`runner._CHECK_ALERT_MAX`); with the job's title known, a page that does not show it counts whole at any length, so a
  rate-limit page inside long site chrome pauses the site. Before anything is pressed on a signed-in site the check uses the
  job's stored title only (a check page's own heading read as the job's title would hide its words); with no stored title,
  a page counts whole only up to `runner.CHECK_PAGE_MAX`. Known limit: a notice in a plain block of the job's own page.
* **N-C, a company number shared by two jobs.** A 5+ digit number in a job's path is its id only when only the job's own
  pages follow it (`siteflows._JOB_PAGE_SEG_RE`: apply, thanks, confirmation, details ...); a number with other pages after it
  (`/company/55555/jobs/backend-engineer`) is a company's or a list's, so another job of that company is another job and
  the owner's Submit there is never this job's. "When unsure the rule leans to another job" holds again.
* **N-E, the site's own analytics.** A telemetry-looking address of the site itself counts as a possible step
  (`runner._Watch.maybe`) only when its path names the application (`runner._APPLICATION_PATH_RE`: apply, applicant,
  application, candidate, submit, resume, job), as `/applicant-tracking/application` or `/trackApplication`; a press that
  sent only `/api/analytics/collect` or `/v1/track` sent nothing, so the job is applied to again after the owner answers.
* **The store's connection.** This Mac's SQLite allows one thread per connection at a time (THREADSAFE=2): `db._Locked`
  hands out the connection and every cursor behind the store's reentrant lock, the freeing of a cursor included
  (tests/core/test_db_threads.py). It also supports `with conn:`, returns attributes such as `row_factory` as they are and
  wraps `cursor.connection`.
* Left as they are: a box that sends a verification link beside the final control, a checkbox or update words is pressed
  (N-D, the cost of N1); a bare "Security code" in a plain block of a long page after Submit reads as "the form is still
  showing" rather than a code step when the page did not change around it (no pause, the note stays honest).

## Decisions made while fixing confirmation review 9 (runner.py, generic.py, siteflows.py; 2026-12-29)

Each has a test in tests/apply/test_r10_apply.py (fixtures `r10_*.html`) or tests/core/test_db_threads.py, and each test fails
without its fix (mutation-checked, 11 of 11).

* **R9-1, the site's chrome after a press.** `runner._check_text(whole=False)` after a press: the code and security words
  count only in the lines it brought (`runner._new_lines`) and in the page's notices, never in the whole page, so a footer
  "we never ask for your verification code" on a form page without the job's title is no check. The text before the press
  reaches every check that follows one: one_click's, apply_page's steps (`apply_page(before_text=...)`, the job page's text
  when Apply or a GET led to the form), the check before Submit (`state["before"]`), the waits after Submit and the owner's
  window. Before anything is pressed a page without the job's title still counts whole (N-B).
* **R9-2, stored titles with extras.** `runner._title_forms` also tries a title without a part in brackets or after " - ",
  " | " or a comma, and siteflows adds the page's own title when it is a near copy of the stored one (`_near_title`: the words
  of one hold all of the other's, at least two), so "Backend Engineer (Remote)" and "Senior Backend Engineer" match a page
  that says "Backend Engineer"; a check page's own heading ("Oops!") never does. A job with no stored title (a pasted link)
  uses the page's title.
* **R9-3, live regions.** Only alert regions (role=alert, alertdialog) are read up to 1,000 characters; status and
  aria-live regions are parts up to 300, so a description inside one is no notice.
* **R9-4, thank_you.** A job number followed by `thank_you`, `thankyou`, `applied`, `received` and similar is that job's id
  (`siteflows._JOB_PAGE_SEG_RE`), so another job's `/jobs/91234/thank_you` stays another job's. The round-8 N2 entry above
  is superseded by this and by round 9's N-C.
* **P3.** The pool runner's attended waits pass the page's text when they start (a code step after the person's Submit is
  seen); "a code was sent to +1 555 0100" and "the OTP code" are code words; the store wrapper's `with conn:`, attributes and
  `cursor.connection` have a test.
* Left as they are: a description that a press brings in, and a pasted-link job whose own title names the check words (both
  as in rounds 7 and 8); the newsletter slide-in and link-box limits above.
