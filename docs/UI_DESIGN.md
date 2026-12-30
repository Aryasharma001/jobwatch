# jobwatch UI: design language "Ledger" and web architecture

Status: implemented (phases P1-P4 done; the legacy renderer `pages.py`, `static/style.css` and `static/app.js` are deleted).

Binding spec for the UI revamp. Behaviour, URLs, form field names and the CSRF/Origin rules do not change; only presentation,
structure and robustness do. Anything not specified here: choose the simpler option and note it in your report.

## 1. Principles

1. **A quiet instrument.** jobwatch runs for hours next to other work. Calm paper-and-ink surfaces, one loud colour that means
   "look here", dense but readable data. No decoration that carries no information.
2. **Ledger, not dashboard-kit.** Ruled lines instead of boxed cards, mono small-caps labels, tabular numerals, serif headlines.
   Structure comes from hairlines, spacing and type, not from shadows and rounded boxes.
3. **Honest.** Counts are real, empty states say what to do, limits are stated plainly. Never imply a job was submitted unless
   confirmed. No percentages we cannot back.
4. **Works without JavaScript, better with it.** Every page and form works as plain HTML. JS adds keyboard flow, live updates,
   toasts, palette, in-place form submits.
5. **Safe by construction.** Escaping is automatic (see section 6). No inline script, no inline style, no inline handlers.

Anti-slop checklist (reviewed at the end): no purple/blue-violet gradients, no glassmorphism, no emoji as icons, no drop-shadow
cards, no 16px+ rounded boxes on everything, no stock illustration, no "hero with three feature cards", no Inter-on-white default.

## 2. Tokens (`static/css/tokens.css`, all colours OKLCH, light and dark through `light-dark()`)

Start from these values; the contrast test (section 8) is the authority, adjust lightness until it passes, keep hue/chroma.

| token | light | dark | use |
|---|---|---|---|
| `--paper` | `oklch(97.6% .009 88)` | `oklch(19% .008 60)` | page |
| `--surface` | `oklch(99.2% .004 88)` | `oklch(22.5% .009 60)` | raised panels, inputs, dialogs |
| `--sunken` | `oklch(94.8% .011 85)` | `oklch(16.5% .008 60)` | wells, code, table header |
| `--rule` / `--rule-strong` | `oklch(88% .013 82)` / `oklch(78% .016 80)` | `oklch(31% .01 60)` / `oklch(42% .012 60)` | hairlines |
| `--ink` / `--ink-2` / `--ink-3` | `oklch(23% .02 55)` / `oklch(41% .02 55)` / `oklch(50% .018 55)` | `oklch(93% .01 85)` / `oklch(78% .012 80)` / `oklch(66% .012 75)` | text levels (3 is the weakest allowed for text) |
| `--signal` | `oklch(56% .19 33)` (vermilion) | `oklch(70% .17 37)` | attention only: live dot, needs-you count, alert verdict, focus ring, unread margin bar |
| `--signal-wash` | `oklch(95% .04 40)` | `oklch(28% .06 35)` | background of attention rows |
| `--fit-strong` | `oklch(48% .11 155)` | `oklch(74% .13 155)` | strong fit |
| `--fit-stretch` | `oklch(55% .12 70)` | `oklch(78% .12 80)` | stretch |
| `--fit-other` | `var(--ink-3)` | same | other |

Primary button = ink fill on paper text (not a colour); the accent is never used for decoration. Links = ink with underline
(`text-decoration-thickness:1px; text-underline-offset:.2em`), hover thickens.

Type (no web fonts, no downloads, works offline; system stacks only):
`--font-display: "Iowan Old Style","Palatino Linotype",Palatino,Charter,"Sitka Text",Cambria,Georgia,ui-serif,serif`
`--font-ui: system-ui,"Segoe UI Variable Text","Segoe UI",-apple-system,Roboto,sans-serif`
`--font-mono: ui-monospace,"Cascadia Code","SF Mono",Consolas,monospace`.
Body 15px/1.5 UI font. Scale (rem): 0.75, 0.8125, 0.9375 (body), 1.125, 1.375, 1.75, `clamp(2rem,1.4rem + 2vw,3rem)` for page titles.
Headings: display serif, weight 500-600, `letter-spacing:-.01em`, `text-wrap:balance`. Labels/eyebrows/metadata keys: mono, 11-12px,
uppercase, `letter-spacing:.06em`. Numbers in tables, meters and stats: `font-variant-numeric: tabular-nums`.

Space: 4px grid `--s-1..--s-10` (`.25rem` steps then wider). Radius: `--r-1:3px` (chips, inputs), `--r-2:6px` (dialogs, popovers), no
larger radius anywhere except `999px` on the live dot. Shadows only on overlays (dialog, popover, toast):
`0 12px 32px oklch(20% .02 55 / .18)`. Motion: 150-220ms ease-out, none under `prefers-reduced-motion`; every duration comes from a
token (`--dur` 150ms hover and focus, `--dur-slow` 180ms dialogs, `--dur-panel` 220ms panels, toasts and disclosures, `--dur-press`
60ms press, `--dur-pulse` 1.6s the live dot), never a literal in a component file. The reduced-motion block in `utilities.css` also
names the pseudo-elements the universal selector does not reach (`::backdrop`, `details::details-content`), each as its own rule.
Other tokens for states: `--wash` (hover), `--wash-strong`, `--wash-press` (active), `--scrim` (dialog backdrop), `--busy` (opacity of
a region that is loading).
Focus: `outline:2px solid var(--signal); outline-offset:2px` on `:focus-visible`. Min interactive target 32px high.

## 3. Layout

```
.app            grid: rail (232px) | stage
.rail           sticky, full height: wordmark (serif "jobwatch" + signal dot), nav (icon + label + count), footer status block
.stage          header.page-head (eyebrow, h1 serif, lede, actions) then main content, max-width 72rem, prose 62ch
```
Responsive with container/media queries: below 1000px the rail is icon-only (64px, labels visible as tooltips via `title`);
below 700px it becomes a bottom bar with the four places. Jobs page is master-detail at 1100px+
(list 2fr | detail 3fr, detail sticky); below that the detail is its own page. All of it works with a keyboard and at 200% zoom.

## 4. Signature components (class names are binding; css lives in `static/css/components/`)

* `.fit` meter: 10 ticks (spans, 3px wide, 2px gap, 14px tall); `round(score/10)` get `.on`; tier class `.fit--strong|stretch|other`
  sets colour; numeric score next to it in mono; wrapper `role="img"` + `aria-label="Fit 87 of 100, strong"`. No inline style.
* `.stamp` chip (tier, verdict, domain, status): rectangular, 1px border, mono small-caps, `--r-1`. Variants `.stamp--strong|stretch|other|signal|ok|muted`.
* `.wire` job list and `.wire__row`: grid `[fit 96px | main 1fr | chips auto | age 64px | actions auto]`, hairline between rows,
  3px signal "margin bar" on the left when the job is new/unseen, `aria-current="true"` for the selected row, row actions appear on
  hover/focus-within (always visible on touch). Title is the link, at most two lines (a title longer than 60 characters carries its
  full text as `title`); company, location, source in mono meta line below. Rows reflow to a block layout through an UNNAMED
  `@container (max-width: 760px)`, so they follow the nearest size container: `.jobs-md__list`, `.dash-main`, else the stage. A new
  place that shows a wire in a column must make that column a container, not add a media query. The compact wire has no chips: in
  the block layout its actions share the first line with the fit meter and the age.
* Mono meta lines (`.wire__meta`, `.job-detail__meta`): items divided by a hairline drawn on each item's left edge; the line clips
  the one that starts a wrapped line, so no divider is ever stranded at the start of a line. Do not use a text separator there.
* `.briefing` (dashboard): one serif sentence built from real data with figures in mono, e.g.
  "Since you last looked, **14** new strong fits arrived and **3** things need you." followed by 1-2 primary actions.
* `.sweep` status block (rail footer, start page): pulsing signal dot while working, text "Checking 312 boards", countdown
  `mm:ss` to next sweep, last-sweep time. States: `waiting|checking|applying|paused|error` (class on the block).
* `.ledger` table: sticky header on `--sunken` (sticky inside its sideways-scrolling wrapper; the page itself scrolls, there is no inner
  height cap), hairline rows, tabular numerals, right-aligned numbers, row hover wash (an attention row keeps its signal wash on hover).
  `.ledger-wrap` is `position:relative`: the visually-hidden labels inside cells are absolutely positioned and must be clipped by the
  wrapper, otherwise they widen the whole page. Cells use `overflow-wrap:anywhere`, which lets a column collapse to one character:
  give every column that holds names or prose a `min-inline-size` (see `#sites`, `.apps`). A table that reflows to one block
  per row (`.co__list` under 700px; `.apps` under 1000px, where the rail turns to icons) puts the column label in `td::before`
  and every child of the cell in column 2. The Applications table keeps the columns people act on (Company with the posting
  link under it, Role with location and note as further lines, Status, Lane, Fit, When, Actions), so it needs no
  sideways scrolling at 1280px; it shows 100 rows a page with the Jobs page's pager.
* `.stat` (label in mono small-caps, value in display serif 2rem tabular, hint line). `.spark` inline SVG sparkline,
  `.funnel` inline SVG found > strong > queued > submitted. Both use `currentColor`, carry `<title>` and `role="img"`.
* `.tally` (`ui/components/tally.py`): one ruled row of labelled figures (mono small-caps label over a tabular value, hairlines
  between items, one per line below 500px); `.tally__item--signal` washes an item that needs the user. Used for the two apply
  queues (Needs you, dashboard "Applying") and the paste result on Search.
* `.empty`: typographic block: one line of what is empty, one line of what to do, one button. No illustration, no emoji.
* `.field`: label above (mono small-caps), control, hint below, error below hint with `aria-describedby`; native `<meter>`/`<progress>` for bars.
* Overlays use native `<dialog>` (command palette `#palette`, shortcut help `#shortcuts`, confirm `#confirm`) and the `popover` attribute for menus.
* Disclosures (`details.leads`, `.filters__more`, `.search__boards`): the panel eases open and closed through `::details-content` inside
  `@supports selector(::details-content)` (`components/disclosure.css`); browsers without it toggle instantly. `details.reject`
  fades its panel in with `@starting-style`.
* Loading is quiet, never a spinner or skeleton blocks: `form[aria-busy="true"]` dims its buttons to `--busy` and shows `cursor:progress`
  (enhance.js sets it while a form posts in place), and `.jobs-md__detail[aria-busy="true"]` dims while a preview loads.
* Toasts: `.toast__close` draws its glyph (x as U+00D7) from CSS (`::before`), the markup text is only a fallback. Enter by
  `@starting-style`; there is no scripted exit animation.
* Cascade rule: a rule in an earlier layer can never hide an element that a later layer displays. The rail tool icon pairs
  (sun/moon, sound on/off) are shown and hidden in `components/icon.css`, in the same layer as `.icon` and after it, for that reason.
  A class name is ruled in exactly one page file (`.results` is the jobs count row; the companies result list is `.result-list`).
* Icons: one sprite `static/icons.svg`, `<svg class="icon" aria-hidden="true"><use href="/static/icons.svg#i-name"/></svg>`, 16px,
  stroke 1.5, round caps, `currentColor`. Needed: dashboard jobs needs applications companies profile settings help search check x
  external play hand bell bookmark dismiss sun moon sound sound-off chevron-down chevron-right refresh filter download plus clock bolt.
  Draw them custom, consistent, no third-party icon pack.

## 5. Pages (same URLs and fields as today; content and structure redesigned)

**The four places and Setup (MVP v2).** The menu (`ui/shell.NAV`) holds Today `/`, Matches `/matches`, Applications
`/applications` and Settings `/settings`; every other page keeps its URL, is listed under Settings, Advanced, Other pages
(`shell.MORE_PAGES`) and highlights the place it belongs to (`shell.ALIASES`). Calm: few words, one primary action per place.
* **Setup** `/setup` (a first run lands here): 1 Your browser (status, Check again; Fix shows the exact commands and sizes, then
  Install runs them in the background with progress and a plain result), 2 Your resume (file in base64 through
  `modules/upload.js`, or a typed path; read with `apply.resume_infer`, the facts it found fill empty fields with a note), 3 What
  you look for (roles, 3-8 stack words, years, places, remote), 4 What forms ask (the India facts, each with a format example). A
  new profile starts in Review; Auto is refused everywhere until `routes/_mvp.setup_missing` is empty.
* **Today** `/`: page head with the morning line "Sent N (proof) · N need you · N ready to finish", three linked stats, the mode
  line with one primary action (Switch to Auto, Finish Setup to use Auto, or Resume) and Pause, the daily limit, today's top
  matches with their tags, the funnel line, and the old dashboard folded under "Everything else" (`details.fold`; `/dashboard`
  shows it whole).
* **Matches** `/matches`: ranked list, 20 a page; each item has its fit, one tag (`views/_mvp.tag`), the checkable facts
  (`matching.explain`), Not for me and Not this company. "Needs N answers" uses only plans already read (no form fetch).
* **Applications** `/applications`: chips for the five buckets (`engine.bucket` with the inbox's job ids), each count the length
  of its list; Waiting for you = the inbox groups ("Answer 1, unlock N"), the checks and the forms ready to finish; Manual has
  Open, Copy answers (`button[data-copy]`) and I applied (POST `/job/<id>/applied`); Applied links to `/applications/<id>/proof`
  (`proof.record`), whose screenshot is `/applications/<id>/proof.jpg` (by file name, from the sent folder only). The list by
  status is `?status=`. The menu badge, Today's two counts and the Waiting chip are one number (`routes/_mvp.waiting_count`,
  fed to the live status as `counts.waiting`).
* **Settings**: Basics (mode, daily limit, Pause) first, then everything else in the "Advanced" fold.

Welcome (editorial landing, 4 numbered ledger steps, honest limits, one CTA), Onboarding (ruled sections with a sticky progress
index), Start (live ledger of the first sweep, checklist, Auto toggle), Dashboard (briefing, needs-you strip, four stats with
sparkline, funnel, "where your applications stand", top fits as a short wire, recent alerts), Jobs (filter bar with chips + search,
wire list, master-detail, keyboard), Job detail (why this fit: matched skills / level / domain / verdict reason; actions; application
timeline), Needs you (queue grouped by category, inline answer forms with "Save answers" and "Save answers and apply now"; the
questions blocking jobs 20 to a page with the page's pager, a Save answers button under each question that saves the whole form,
and after a save the same page at `#needs-asked` with the message at the top of that section), Applications (ledger table,
status filter, CSV),
Companies (registry, add leads, import), Search (engine link-outs + paste results), Profile and answers (in-page index + sections),
Settings (grouped sections), error and result pages. Each page has a proper `<h1>`, landmarks, and an empty state.

### 5.2 Status, limits and honest numbers

* **One status card per page** (`views/_status.py`, `div.notice.status-card` with `.status-card__text`, `__head`, `__line`,
  `__act`) at the top of Dashboard, Needs you and Applications. It joins what used to be three banners: why applying is not
  moving (`engine.queue_blockers`, code and sentence; the sentence keeps the page's id `dash-queue-status`, `needs-status`,
  `apps-status`), the extension banner (`engine.ext_health`, left out when the blocker is already about the browser) and, on the
  dashboard, why nothing here can fill forms (Playwright or Chrome missing, applications stopped with No browser). Every fact is
  said once and the card has at most one action (a link button; an action that points at the page itself is left out).
* **Signed-in sites** (docs/SESSIONS.md; `views/_sessions.py`, `routes/sessions.py`). The notification is its own card, right
  under the status card on Dashboard and Needs you, never part of it: `div.notice.sessions-card` with `.sessions-card__head`
  (one sentence: you sign in yourself, jobwatch never types or stores your password), `ul.sessions-card__list` of at most 3
  `li.sessions-card__site` from `sessions.pending` ("<N> jobs wait on <Label>. Sign in there once and jobwatch applies to them.",
  the site's terms note in `.sessions-card__terms`, and the notification's two POST forms "Sign in and let jobwatch apply"
  (`/sessions/<key>/accept`) and "Not this site" (`/dismiss`); a site that is on and signed out reads "jobwatch's <Label> window
  is signed out. ... Sign in there again" with only "Sign in again" (`/signin`)), then `.sessions-card__more` "and N more sites" linking to
  `/settings#sessions`. No card when nothing waits. Settings > Signed-in sites (`#sessions`, group Applying, after `#sites`;
  shown open under Limits while a site asked you, is signed out or has its sign-in window open; `#signed-in-sites` inside it is the
  address the core's alert opens): the explanation as lede, the terms sentence once as a warn notice, then a `.ledger` with one
  row per site (`sessionlane.status_rows`): Site (a host breaks only after a dot), State (a stamp: Off, Asked you, On: signed in,
  On: signed out, sign in again, On: not checked yet, Paused until HH:MM, Dismissed; `.sessions__detail` what the window does;
  `.sessions__search` the last search), "Applied today, per day" (`.sessions__today` "N of M today" and `form.sessions__cap`, a
  number field bounded by `sessions.CAP_LIMITS` with its own Save) and the actions of the state (off or asked: Turn on, Not this
  site; dismissed: Turn on, Ask me again; on: I'm signed in while its window is open, else Sign in, then Search now on a site
  jobwatch can search while it is not signed out or paused, then Turn off; a paused row also says why in `.sessions__detail`).
  The section is its own size container: under 44rem the table reflows to one labelled block per site. Every action is a POST
  with CSRF and `next` (accept, dismiss, off, signin, signed-in, search, cap); an unknown key is a 404; the core's sentence is
  the flash. A job page whose site asks you or applies in your session carries `.sessions-job` under the site line (what
  happened to this job, from its latest row's counts bucket, or what will happen, and its one action); there an "Apply yourself" verdict is not shown once the site's session applies. The compact wire marks such jobs
  "Signed-in site" or "Sign in to apply" (`SITE_MARKS`) instead of the alert verdict word. A pasted link to an off board shows
  the core's sign-in sentence on its own line with a link to `/settings#sessions`.
* **Settings** opens with **Limits** (`views/_limits.py`, `#limits`, `ul.limits` of `.limits__row`): one sentence per limit the
  engine enforces (applications per day or per night, per company, applying hours, workers, per application site, posting age),
  built from the engine's getters, then "Right now": "N applied since 22:00 on Sunday" (`counts.today_counts`, the cap day named by
  its start, `_limits.since_text`) and what the limit leaves for the coming window from `forecast.tonight` (`cap.left`, the figure
  the Tonight card is limited by: "The count starts again at 22:00, so the limit leaves 10 of 10 for 22:00 to 07:00"), then
  `apply_window_text`; practice says practice fills never count. The sections follow in three
  closed `details.settings__group` disclosures (Applying, Checking and alerts, This computer; `summary.settings__group-summary`).
  A section that waits for the person (resume suggestions, a fresh pairing code, a failed network check, certificate checks off)
  is shown open in `.settings__waiting` under Limits instead. The index lists Limits and the groups, with each group's sections
  as `.index__sub` / `.index__sublink`. forms.js opens every closed `<details>` around the `#hash` target (load, hashchange,
  in-page link click), so `/settings#pacing` and the index links always show their section; a malformed hash (`#%E0%A4%A`) is
  ignored (`hashId`), so the rest of main.js, live alerts included, still starts.
* **Counts with the same label say the same number** (`jobwatch/counts.py`, CONTRACTS "One source of numbers"): every page names
  a counts bucket in `counts.LABELS` words (`last_night.label`), and every figure says its period: Last night (the applying
  period), the dashboard's Last 24 hours (`daily.last_24h`, one tally per bucket, "The 24 hours to 21:15"), "Submitted, last 7
  days" (`counts.night_counts`), "Applied since 22:00 on Sunday" on the dashboard, Start, Applications and Limits
  (`counts.today_counts`), and "now" on the panels of where jobs stand now ("Needs you now", "Where your applications stand
  now"). "Where your jobs went" takes the "Where your applications stand" (`engine.apply_stats`) number for every row they share
  (`shared_counts`, its "ready" row `forecast.tonight`'s ready), and practice fills are split out of "filled, waiting for your
  Submit click" into their own row on both (`routes/dashboard.split_practice`). Status stamps take the row's note
  (`status_stamp(status, note)`, `status_label`): "Practice fill" (muted) for a practice FILLED row, "Marked applied by you" for
  a SUBMITTED row jobwatch did not submit; the FILLED filter chip reads "Filled, not sent". Applications lists a practice row as
  "Practice fill: nothing was sent." with "See what was filled" (`/job/<id>#jd-log`). The job page's FILLED hint follows the
  real state: practice sent nothing; any other filled form has no window waiting any more (Assisted apply fills it again).
* **Ages**: lists and the job page show how long ago a job was **posted** when its posting date is known (`posted_ts` with
  `posted_conf` exact, date_only or inferred, via `posting_time`); only an undated job shows "first seen". The state "new" reads
  "New to you". A job page's title is "<role> at <company>".
* The compact wire (dashboard Top fits) marks how each job gets applied to: the job's verdict word, else its site's level from
  `sites.for_job` (`WireJob.site_mark`).
* Copy derives its numbers from the constants that enforce them (worker limit, defaults and ranges of pacing, extension
  timings, events shown); it never claims a human-like pace.

### 5.3 Overnight: Last night, Before tonight, Tonight, practice, diagnostics

* **Last night** (`/last-night`, rail "Last night", `views/last_night.py`, `routes/overnight.py`): the latest applying period
  (`report.period_for_night` with the pacing hours). First, when jobwatch did not run the whole period, `.night__coverage`
  (`report.coverage_of_period`'s headline and one "Not running or asleep from 02:10 to 07:00." per gap; also on the dashboard's
  Last night card and Last 24 hours), then the report's headlines as written (`.night__headline` and the list), then the counts
  as a `.ledger` in `#night-counts`, one row per `report.last_night` bucket (`last_night.ROWS`: sent and confirmed by the site,
  marked as applied by you, sent but not confirmed, filled for practice, filled and waiting, need you, could not start a browser
  ("Chrome could not start or was missing: these did not run."), failed with an error, skipped, waiting or running; the first,
  sent but not confirmed, need you, errors and skipped always, the others when not 0), so the rows add up to the period's jobs.
  Not confirmed is never an error and never confirmed; marked by you is never "confirmed by the site". The links say ", every
  date" (or "now") because the lists are not limited to the period.
  Then "Questions that blocked the most jobs" (linked to `/needs-you#asked-q-<key>` while a job still waits on it), one sentence
  per application site (`.night__vendors`) and "What happened overnight" (`.night__events`: the sleep, awake, restart, stall,
  watchdog, cap, window and breaker events in time order, and two for sites you completed by hand: `learned`, "First automatic
  application" (the first automatic application on a site that applies by itself) and `demoted`, "Back to you submitting" (a
  site went back to filling the form after an automatic application showed no confirmation), and the signed-in sites' `search`,
  `search_stopped`, `layout`, `site_check`, `signed_out`, `signed_in`, `asked` (also an invitation), `resumed`, `probe`,
  `unsent`, `hung` and `offline` events; `report.EVENT_KINDS` matches
  the texts applyqueue and the lanes log and `last_night.KIND_LABELS` names each kind). A job whose site was offline, or whose run
  stopped before Submit (nothing sent, no attempt spent), has its own headline and is not counted as failed there. Nothing applied: the `.empty` state with a
  link to Before tonight, after the period's events and their headlines.
* **Before tonight** (`/before-tonight`, rail "Before tonight", `views/before_tonight.py`): the Tonight card,
  `routes/overnight.unblockers` (forecast.unblockers' list from `_shared.question_groups`, the one grouping Needs you shows, with
  the form plans read in the last two minutes) as `ol.before` (label linked to its Needs you answer, "frees N jobs", a sensitive question carries "Only you" and says jobwatch
  never guesses it) and "What I can tell jobwatch once" (`views/_once.py`, `form.once`, POST `/profile/once`, fields `skill_years`
  and `current_fixed_ctc`, `next`): only the lines `resume_infer.parse_skill_years` accepts are saved, the others come back once
  as the field's error with the reason; when every line is refused the saved value is kept; years and pay take the digits 0 to 9
  only (another script's digits are refused). The same fragment is the `#once` section of Profile & answers.
* **Dashboard**: `.dash-night` holds the Last night card (`.night-card`, headline and the link) and the Tonight card
  (`views/_tonight.py`, `.tonight`): once the share of forms that finish without you is measured (`forecast.tonight`
  `fillable_share`), "About N applications go out by themselves" (`expected_by_itself`) and "About M will stop on a question and
  need you" (`expected_need_you`); until then the forecast's own "not measured yet" sentence and no figure. Then the one binding
  limit in the forecast's words, the jobs that need a person, "See limits" (`/settings#limits`) and "Answer what blocks most"
  (`/before-tonight`). Off and Review show the forecast's sentence, one sentence on what Auto mode changes and "Switch to Auto"
  (a `post_form` to `/start/mode`, `auto_mode=auto`, CSRF and `next`: the control Start uses). `#dash-practice` says "Practice is on: forms are filled and nothing is
  sent." while practice mode is on.
* **Settings**: the Pacing form carries the `rehearsal` checkbox ("Practice run: fill forms but never submit") with the hidden
  `rehearsal_form` marker (a form without it keeps the value). Right under it is the `trust_seen_vendors` checkbox (label
  `engine._PACING_LABELS["trust_seen_vendors"]`, `id="trust_seen_vendors"`, hidden `trust_seen_vendors_form` marker, same rule): the
  sentence under it says a site applies by itself only after you finished one application there yourself and jobwatch
  recognised the confirmation, names the sites that can (`apply.learned.PROMOTABLE`), says every other safety check still applies
  and that the first automatic application on a site runs alone as a test and a site goes back to filling the form if one ends
  without a confirmation. In `#sites`, under the table, "Sites you have completed by hand" is a `.ledger` (Site, What jobwatch
  learned) of `engine.seen_vendors`: the site's label and the engine's own `text` sentence, sorted by label; with none it is
  the `.empty` state "No site yet." (view-model field `seen`, pairs built by `routes.settings.seen_vm`, which shows the empty
  state when the engine cannot be read). No new CSS or JS. "Copy diagnostics" (`#diagnostics`, group This computer) links to
  `GET /diagnostics`, `diagnostics.bundle` as text/plain, no-store.
* **Clear checks** (`jobwatch/sitting.py`, `views/needs.checks_section`, `section#needs-checks` right under the Needs you page
  head, `routes/needs.checks_post`): POST `/needs-you/checks/start` (fields `apply_again`, `next`), `.../skip`,
  `.../stop`. With no
  sitting on, the section's lede, then "Clear checks (N)" (`form.needs__checks-start`; N = `sitting.human_jobs` "open": jobs
  jobwatch can fill, best fit first, not parked on a signed-in site, not being answered by the AI model; question jobs too,
  opened attended with the questions left for the person) and, when some had a Submit click, `.again__warn` plus the
  `apply_again` box (`#checks-again`); a line names the LinkedIn or signed-in-site jobs a question still holds (their flows stop
  at it); "Last Clear checks: ..." after one ended. With one on: "Open now in
  jobwatch's window: <job>", how many follow, how to finish it, Skip and Stop (`post_form`), the outcome of the job that ended
  last and the tally. After Stop: "Stopped: nothing more opens" while the open form stays open. The dashboard's Needs you strip
  (`.needs-strip__go`, now a `div` with flex) adds "Clear checks (N)" (POST start, next `/needs-you#needs-checks`) or "Clear
  checks is on". State is the store setting `clear_checks` (a page reload shows it; a restart ends it); one daemon thread looks
  every 1.5 s whether the open job's run ended (`APPLY.live_ids()`) before it opens the next, through `APPLY.submit(...,
  auto_submit=False, origin=applyqueue.PERSON)` (attended, as Reopen and apply; LinkedIn and signed-in sites through their own
  lanes). A run that
  ended FILLED or without a result (Skip: `APPLY.cancel`) goes back to NEEDS_HUMAN with the note it had.
* **Greenhouse code step**: a job whose last row is `runner.GH_CODE_NOTE` ("Greenhouse emailed you a security code ...") is in
  the "Emailed or security code" category and in Clear checks without Apply again anyway; the sitting presses its first Submit
  (see AUTOFILL.md). The loud alert of a held unattended window is `notify` "Needs you now: <company>" naming the job. Settings,
  Pacing, adds "When you are awake" (`awake_from`, `awake_to`, the HOUR_CHOICES selects, saved by POST /settings/pacing).
* **AI answers on Needs you** (`routes/needs._ai_jobs`, `sitting.ai_pending`): the jobs `ai.answer.pending_ids(store)` names
  (kept from the AI pass; empty unless a key is usable and Auto mode is on; without that function the page alone falls back
  to `ai.answer.may_answer` per open stored question) are left out of the list, the counts and the category chips
  and named in one collapsed `details.needs__ai` ("N jobs are being answered by your AI model", `ul.needs__ai-list`, at most
  30); a grouped question the AI answers for every job asking it leaves "Questions blocking N jobs". Once the AI came back
  "not in your profile" the job is listed again. AI answers off: the page is as before. The nav badge (`App.counts`), the
  dashboard's Needs you strip, stat and queue tally and the page's Queues tally subtract the same `pending_ids`, so they agree;
  the per-second status path never runs the fallback.
* **Facts about me** (Profile `fieldset#facts`, index "Facts about me", `_profile_fields.facts_fields` and `FACT_GROUPS`): the
  work authorisation, pay, age and employer answers, the consent box, then notice, start date, relocation, on-site and ways of
  working (marked as also given to the AI model as background when AI answers are on), and the demographics line. Same
  `ans_<key>` fields and POST `/profile`; `answers_fields(facts_apart=True)` leaves them out of `#answers`, so each field is in
  the form once. A notice period typed "8 weeks", "2 months" or "immediate" is saved in days (`resolver.notice_days`).
* **Submit already clicked** (`views/_again.py`): when `engine.submit_clicked`, the job page replaces Assisted apply with
  `form.again` (`.again__warn`, an "Apply again anyway" box `apply_again`), and a Needs you card shows the warning, the box next
  to its button and no "Open the form". Without the box the routes start nothing and the job stays in Needs you; with it the id
  goes to `requeue_answered(apply_again=)`.
* **Overnight checklist** (`views/_overnight.py`, `#overnight`, `ul.overnight`) on Welcome and Start: plugged in and awake (a
  closed lid still sleeps), jobwatch does not start by itself at Windows sign-in, `pip install playwright` (only while the runner
  check `routes/dashboard.runner_notice` says Playwright is missing), choose Auto mode (`/profile#applying`, or "Auto mode is
  on"), the applying hours from pacing, a practice run first (or "Practice is on now"), Before tonight with the
  number of questions holding jobs, and Last night in the morning. Plain links, no primary button.

### 5.1 Discovery and the browser extension

* **Search** (`/search`, nav "Search", palette "Go to Search"): a GET form (time window, job boards; hidden `pick=1` so "none
  ticked" is distinguishable from "use the saved defaults"), then link-outs from `engine.discovery_links` grouped by engine
  (Google, DuckDuckGo, Bing, Brave). Each is `a[target=_blank][rel="noopener noreferrer"]`; the route drops any link that is not
  https on its engine's own host. Copy says the searches run in the user's browser and that engine date filters are coarse.
  "Paste results" (POST `/search/paste`, field `results`) calls `engine.discover_text`; the summary (found, new, dead links with
  the careers-page fallback note, no posting date, notes) stays on the page until the next paste (in memory, per run).
* **Settings > Browser extension**: status, Pair (POST `/settings/extension/pair`, a normal submit) shows the single-use code once on
  the next page with the steps; Revoke (POST `/settings/extension/revoke`, confirm); a disclosure of what the extension reads and
  sends; Chrome and Edge only. The bearer token never reaches the UI.
* **Settings > Web search** (anchor `#discovery`, POST `/settings/discovery`): default window and boards (`DEFAULT_ATS` minus
  off-limits sites). No key, switch or status: the searches run in the user's own browser.
* **Send to extension** (`views/_ext.py`, POST `/job/<id>/extension` and `.../extension/cancel`, field `next`) on Needs you and the
  job detail: queued shows "Waiting for the extension" + Cancel; unpaired or an off-limits site renders a disabled button with the
  reason (`aria-describedby`). Needs you shows the queues (`engine.queue_status`) and a Next button (POST `/needs-you/next`) that
  submits the engine's next job to the assist lane only on that click; items keep the engine's apply order (best fit first, then newest posting).
* **Settings > Resume suggestions** (`views/_resume.py`, anchor `#resume-suggestions`, POST `/settings/resume/accept`, field
  `keys`): from `engine.resume_suggestions`, a ruled `.sugg-list` of pickable rows (label, the engine's `value_preview`, an evidence
  snippet of at most 80 characters, High/Medium plus the number; High is 0.85 and up, the engine's fill threshold). Every box
  starts unticked; the route passes only keys the engine offers right now. No resume links to `/profile#resume_path`; none waiting
  is the empty state "Nothing to confirm". Needs-you items whose reason starts with "confirm resume suggestion" link here.
* **Pacing** also carries `apply_job_timeout_s` (30 to 3600 s, clamped by the engine). The dashboard's queues tally shows
  "Description checks" from `engine.unusual_status` only while `pending > 0`.

## 6. Architecture

```
src/jobwatch/web/
  server.py     HTTP plumbing only: Handler, Server, make_server, security headers, Origin/Host/CSRF, error mapping.
                Re-exports App, Req, Resp, make_server so existing imports keep working.
  routing.py    Req, Resp, Router (declarative table: method + pattern -> handler), redirect, json_resp, safe_next
  assets.py     static files (subdirectories allowed, traversal-safe), css bundle from css/manifest.txt, ETag/304, gzip, ctx.asset()
  events.py     SSE hub: /api/events, fan-out of status + alert events, heartbeats, clean shutdown
  app.py        App: shared state (store, scheduler, token), ctx builder, journey/status/stats helpers
  routes/       one module per area (dashboard, jobs, needs, applications, companies, profile, settings, onboarding, api): HTTP in/out only
  views/        one module per area: pure functions view-model -> Markup; no store access, no request objects
  ui/           html.py (Markup, esc, tpl, el, join), context.py (Ctx), shell.py (document), components/*.py, gallery.py
  static/       css/ (manifest.txt, tokens, reset, base, layout, components/, pages/, utilities, print), js/ (theme-boot.js, main.js,
                modules/*.js), icons.svg.
```
Final tree on disk (`src/jobwatch/web/`; the JSON/SSE API endpoints live on `App` in app.py, not in a routes module):
```
web/
  __init__.py  app.py  assets.py  events.py  routing.py  server.py
  routes/      __init__.py _shared.py applications.py companies.py dashboard.py ext.py jobs.py needs.py onboarding.py overnight.py
               profile.py search.py sessions.py settings.py
  views/       __init__.py _again.py _discovery.py _ext.py _limits.py _linkedin.py _once.py _overnight.py _profile_fields.py
               _resume.py _sessions.py _status.py _tonight.py applications.py before_tonight.py companies.py dashboard.py errors.py
               job_detail.py jobs.py last_night.py needs.py onboarding.py profile.py search.py settings.py start.py welcome.py
  ui/          __init__.py context.py gallery.py html.py shell.py
  ui/components/  __init__.py buttons.py chips.py data.py feedback.py fit.py forms.py icons.py layout.py ledger.py stamps.py
                  sweep.py tally.py wire.py
  static/      icons.svg favicon.svg
  static/css/  manifest.txt reset.css tokens.css base.css layout.css utilities.css print.css
  static/css/components/  button.css chip.css dialog.css disclosure.css feedback.css field.css figures.css fit.css icon.css
                          ledger.css overnight.css stamp.css sweep.css tally.css wire.css
  static/css/pages/       applications.css companies.css dashboard.css gallery.css jobs.css needs.css onboarding.css
                          overnight.css profile.css search.css settings.css start.css welcome.css
  static/js/   theme-boot.js main.js
  static/js/modules/      dom.js enhance.js forms.js keys.js live.js palette.js sound.js theme.js toast.js
```
Rules:
* Python 3.9 compatible, `from __future__ import annotations`, stdlib only, type hints on every public function, dataclasses for
  view-models (frozen where possible), no module-level mutable state, modules under about 400 lines, pure views.
* **Escaping by construction.** `ui/html.py`: `class Markup(str)` marks trusted HTML. `esc(x) -> Markup`. `tpl(template, **vars) -> Markup`
  substitutes `{name}` and escapes every value that is not `Markup` (None becomes "", lists/tuples of values are joined after escaping;
  `{{` `}}` are literal braces). `el(tag, *children, **attrs) -> Markup` builds elements (`class_`, `data_x`, `aria_x`, `for_`, bool attrs,
  void tags; attribute values escaped; children escaped unless Markup). Views never use f-strings to place data into HTML.
* **Security headers** (server.py): `Content-Security-Policy: default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:;
  connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'` (so no inline style or script anywhere),
  plus the existing nosniff, frame deny, `Referrer-Policy: same-origin`, Host check, Origin check, per-run CSRF token. Do not weaken.
* **Assets.** `ctx.asset("app.css")` returns `/static/app.css?v=<content hash>`; the server answers `/static/app.css` with the concatenated
  files listed in `css/manifest.txt` (one relative path per line, order matters), ETag + 304, gzip when accepted. JS is native ES modules
  served as files (`/static/js/main.js`, ETag). `theme-boot.js` is a tiny classic script in `<head>` that sets `data-theme` before paint.
  First line of the bundle is `@layer reset, tokens, base, layout, components, pages, utilities;`; each css file wraps its rules in the matching `@layer`.
* **Modern CSS used directly, no preprocessor, no build:** custom properties, `@layer`, nesting, `light-dark()` with `color-scheme: light dark`,
  `color-mix()`, container queries, `:has()`, `text-wrap`, `@view-transition { navigation: auto }`, `@starting-style`, logical properties.
  Progressive: every use has a sane fallback or is non-essential.
* **Live updates.** `GET /api/events` is Server-Sent Events: `event: status` (same JSON as `/api/status`), `event: alert` (alert object), a
  comment heartbeat every 15s, `retry: 3000`. The client falls back to polling `/api/status` and `/api/alerts` if EventSource fails.
  Existing `/api/status`, `/api/alerts`, `/api/journey`, `/api/check-path` keep working unchanged.
* Optional: dev gallery of every component at `/_design`, only when env `JOBWATCH_DEV=1`.

## 7. Shell contract between markup (`ui/shell.py`), CSS and JS (`static/js/`)

`<html lang="en" data-theme="auto">`. In `<head>`: charset, viewport, `<title>X - jobwatch</title>`, `<meta name="csrf" content>`, `<meta name="last-alert" content>`,
`<meta name="color-scheme" content="light dark">`, `<link rel="icon" href=ctx.asset("favicon.svg") type="image/svg+xml">` (an ink tile with three
ledger rules and the signal dot; its own `prefers-color-scheme` rule inverts the tile in a dark tab bar; the presentation attributes are the
fallback where an inline style is not allowed), `<script src="/static/js/theme-boot.js"></script>` (classic), css link via `ctx.asset("app.css")`,
`<script type="module" src=ctx.asset("js/main.js")>`. Skip link first in `<body>`: `<a class="skip" href="#main">Skip to content</a>`.

Hooks (attributes JS relies on; CSS never styles by these ids):
* `nav.rail` with links `a[href]` (`aria-current="page"` on the active one), the count badge `[data-needs-count]` on Applications
  (Waiting for you: `counts.waiting`, falling back to `counts.needs_you`; hidden when 0).
* `button[data-copy]` copies the textarea beside it (`modules/copy.js`); `input[type=file][data-upload]` fills its form's
  `resume_b64` and `resume_name` (`modules/upload.js`, files up to 700 KB).
* `[data-live]` block with `[data-live-dot]`, `[data-live-text]`, `[data-countdown]` and state class; initial text rendered server-side from `ctx.status`.
* `main#main[data-region="main"]` is the swap target; `#toasts` is an `aria-live="polite"` region; `#sound-bar` banner (hidden by default).
* Toggles: `[data-theme-toggle]` (cycles auto, light, dark; its label reads "Theme: System|Light|Dark" so it never reads as the apply mode), `[data-sound-toggle]`, `[data-sound-test]`.
* Overlays: `dialog#palette` with `input[data-palette-input]` and `ul[data-palette-list]`; `dialog#shortcuts`; `dialog#confirm` with `[data-confirm-text]`, `[data-confirm-yes]`.
  Palette entries come from any element with `data-palette="Label"` (links and buttons) plus built-ins (theme, shortcuts, jump to pages).
* `[data-keynav]` container; items `[data-keynav-item]` (an `a` or an element with `data-href`); keys j/k/arrows move, Enter opens, `s` save and `d` dismiss
  submit `form[data-key-action="save|dismiss"]` inside the item, `/` focuses `[data-search]`, `?` opens shortcuts, Cmd/Ctrl+K palette.
* Master-detail: list links carry `data-preview="#job-detail"`; JS fetches the href, extracts that element from the returned page and swaps it into
  `[data-region="detail"]`, `history.replaceState` keeps the URL shareable. Without JS the link just navigates.
* `form[data-enhance]`: JS posts with fetch (`X-CSRF-Token`), follows the redirect, swaps `[data-region="main"]` from the response, shows the flash as
  a toast, keeps scroll and focus; any failure falls back to a normal submit. Buttons with `data-confirm="text"` ask via `dialog#confirm`.
* Flash: server renders `.flash[role=status]` inside main; JS moves it into a toast when enhancing.
* Existing features that must keep working (port from legacy `app.js`): beep/loud alert sound with unlock bar, alert polling toasts,
  status pill and countdown, onboarding resume-path check (`/api/check-path`), start-page progress from `/api/journey`, domain chip tools.
  The legacy ids those features used are gone with that file; the markup uses the `data-*` hooks documented above and in each component's docstring.

## 8. Quality gates (tests, all stdlib `unittest`, run in the normal suite)

* Contrast: parse `tokens.css`, convert OKLCH to sRGB, assert WCAG 2.2 AA: body text pairs >= 4.5, UI boundaries/focus ring >= 3, in light and dark.
* Hostile data: render every view with `<script>alert(1)</script>`, `"'><img src=x onerror=1>`, `&amp;` in every string field; assert no unescaped
  `<script`, no `onerror=` outside escaped text, and well-formed output.
* Markup: `html.parser` pass over every rendered page: balanced tags, one `<h1>`, landmarks present, every `<img>` has alt, every form control has a label,
  ids unique, no `style=` attribute, no inline `<script>` with code, no `on*=` handler attributes.
* CSS: every class used by the kit exists in the css bundle; manifest files all exist; layers declared; no `!important` outside `utilities` and the
  reduced-motion block. Polish gates (`PolishRulesTest`): the rail icon pairs are toggled in the components layer, `.ledger-wrap` is
  positioned, no class is ruled in two page files, no time literal outside `tokens.css` and `utilities.css` (and the three motion tokens stay
  within 150-220ms), reduced motion reaches `::backdrop` and `::details-content`, disclosure animation sits in `@supports`, the wire
  reflows by container.
* JS: pure helpers tested with `node --test` (files `tests/web/js/*.test.mjs`) driven from a unittest that skips when `node` is missing.
* Server: ETag/304, gzip, traversal attempts, SSE framing, CSP header exact match, CSRF/Origin tests unchanged.
* Visual (manual, by the lead): headless Chrome screenshots of every page in light and dark at 1440, 900 and 390 widths.

## 9. Delivery phases

P1 foundation (design system + kit + shell, server plumbing + assets + SSE, client JS), P2 vertical slice (dashboard + jobs + job detail),
P3 remaining pages, P4 cleanup (delete legacy css/js/pages.py, README, final QA and screenshots).

## 10. Mock data and preview (no sweeps, no network)

The UI is built and checked against dummy data only; nothing in this revamp runs a sweep, applies, or touches the network.
* `scripts/ui_preview.py [--scenario full|empty|fresh] [--port N]`: builds a throwaway `JOBWATCH_HOME` in a temp dir, seeds it through the normal
  `Store` API with deterministic dummy data, starts the real web server with a stub scheduler (reports a fixed status, never runs a sweep, never
  fetches or applies), prints the URL, stops on Ctrl+C. Seed with a fixed `random.Random(7)` so screenshots are reproducible.
* Scenarios: `full` (profile done, ~220 jobs across all tiers/sources/domains/verdicts, every application status including UNCONFIRMED, every
  needs-you category, alerts, events, a stats card with numbers), `empty` (profile done, no jobs yet), `fresh` (no profile: welcome/onboarding path).
* Dummy data rules: fictional companies ("Acme Corp", "Northwind Labs", ... generated from word lists), fictional people, `example.com` URLs, no real
  employer, no real person. Include awkward cases on purpose: 120-character titles, unicode names, very long company names, a missing location,
  a job with no description, hostile strings (`<script>`, quotes, ampersands), score 0 and 100, jobs older than 30 days.
* `scripts/ui_shots.py`: starts the preview server on a free port, drives headless Chrome (`--headless=new --screenshot`, found via
  `JOBWATCH_CHROME` or the usual macOS/Windows/Linux locations; exits with a clear message if none) over every page x {light, dark} x {1440, 900, 390}
  and writes PNGs to a directory given with `--out`. Dark mode via `--force-dark-mode` / `prefers-color-scheme` emulation as available.
  Never part of the unittest suite.
* The same view-model builders feed both the real routes and the preview, so what you see is what real data produces.
