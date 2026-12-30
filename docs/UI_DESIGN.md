# jobwatch UI: design language "Ledger" and web architecture

Binding spec for the web UI. Behaviour, URLs, form field names and the CSRF/Origin rules change only together with this file.
Anything not specified here: choose the simpler option and note it in your report.

## 1. Principles

1. **A quiet instrument.** jobwatch runs for hours next to other work. Calm paper-and-ink surfaces, one loud colour that means
   "look here", dense but readable data. No decoration that carries no information.
2. **Ledger, not dashboard-kit.** Ruled lines instead of boxed cards, mono small-caps labels, tabular numerals, serif headlines.
   Structure comes from hairlines, spacing and type, not from shadows and rounded boxes.
3. **Honest.** Counts are real, empty states say what to do, limits are stated plainly. Never imply a job was applied to unless
   it was recorded (Submitted by you, Confirmed, or Marked applied by you); filling a form is never "applied". No percentages we
   cannot back.
4. **Works without JavaScript, better with it.** Every page and form works as plain HTML. JS adds keyboard flow, live updates,
   toasts, palette, in-place form submits and the hand-off to the jobwatch extension.
5. **Safe by construction.** Escaping is built in (see section 6). No inline script, no inline style, no inline handlers.

Anti-slop checklist (reviewed at the end): no purple/blue-violet gradients, no glassmorphism, no emoji as icons, no drop-shadow
cards, no 16px+ rounded boxes on everything, no stock illustration, no "hero with three feature cards", no Inter-on-white default.

Words: plain sentences a person understands. The product never says it applies, submits or decides anything on the person's
behalf; the person clicks Submit. A test greps every rendered page, the static JS and CSS, the README and docs for the words the
owner ruled out (section 8).

## 2. Tokens (`static/css/tokens.css`, all colours OKLCH, light and dark through `light-dark()`)

Start from these values; the contrast test (section 8) is the authority, adjust lightness until it passes, keep hue/chroma.

| token | light | dark | use |
|---|---|---|---|
| `--paper` | `oklch(97.6% .009 88)` | `oklch(19% .008 60)` | page |
| `--surface` | `oklch(99.2% .004 88)` | `oklch(22.5% .009 60)` | raised panels, inputs, dialogs |
| `--sunken` | `oklch(94.8% .011 85)` | `oklch(16.5% .008 60)` | wells, code, table header |
| `--rule` / `--rule-strong` | `oklch(88% .013 82)` / `oklch(78% .016 80)` | `oklch(31% .01 60)` / `oklch(42% .012 60)` | hairlines |
| `--ink` / `--ink-2` / `--ink-3` | `oklch(23% .02 55)` / `oklch(41% .02 55)` / `oklch(50% .018 55)` | `oklch(93% .01 85)` / `oklch(78% .012 80)` / `oklch(66% .012 75)` | text levels (3 is the weakest allowed for text) |
| `--signal` | `oklch(56% .19 33)` (vermilion) | `oklch(70% .17 37)` | attention only: live dot, New chip, a failed check, focus ring, unread margin bar |
| `--signal-wash` | `oklch(95% .04 40)` | `oklch(28% .06 35)` | background of attention rows |
| `--fit-strong` | `oklch(48% .11 155)` | `oklch(74% .13 155)` | strong match |
| `--fit-stretch` | `oklch(55% .12 70)` | `oklch(78% .12 80)` | possible match |
| `--fit-other` | `var(--ink-3)` | same | weaker match |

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
.rail           sticky, full height: wordmark (serif "jobwatch" + signal dot), nav (icon + label), footer status block
.stage          header.page-head (eyebrow, h1 serif, lede, actions) then main content, max-width 72rem, prose 62ch
```
Responsive with container/media queries: below 1000px the rail is icon-only (64px, labels visible as tooltips via `title`);
below 700px it becomes a bottom bar with the five places. The Jobs page is master-detail at 1100px+ (list 2fr | detail 3fr,
detail sticky); below that the detail is its own page. All of it works with a keyboard and at 200% zoom.

## 4. Signature components (class names are binding; css lives in `static/css/components/`)

* `.fit` meter: 10 ticks (spans, 3px wide, 2px gap, 14px tall); `round(score/10)` get `.on`; tier class `.fit--strong|stretch|other`
  sets colour; numeric score next to it in mono; wrapper `role="img"` + `aria-label="Fit 87 of 100, strong"`. No inline style.
* `.stamp` chip (relevance label, domain, status): rectangular, 1px border, mono small-caps, `--r-1`. Variants
  `.stamp--strong|stretch|other|signal|ok|muted`.
* `.wire` job list and `.wire__row`: grid `[fit 96px | main 1fr | chips auto | age 64px | actions auto]`, hairline between rows,
  3px signal "margin bar" on the left when the job is new/unseen, `aria-current="true"` for the selected row, row actions appear on
  hover/focus-within (always visible on touch). Title is the link, at most two lines (a title longer than 60 characters carries its
  full text as `title`); company (with the Dream star), location and source in the mono meta line below. Rows reflow to a block
  layout through an UNNAMED `@container (max-width: 760px)`, so they follow the nearest size container (`.jobs-md__list`, else the
  stage). A new place that shows a wire in a column must make that column a container, not add a media query.
* Mono meta lines (`.wire__meta`, `.job-detail__meta`): items divided by a hairline drawn on each item's left edge; the line clips
  the one that starts a wrapped line, so no divider is ever stranded at the start of a line. Do not use a text separator there.
* `.sweep` status block (rail footer): pulsing signal dot while working, text "Checking 312 boards", countdown `mm:ss` to the next
  check, last-check time. States: `waiting|checking|paused|error` (class on the block).
* `.ledger` table: sticky header on `--sunken` (sticky inside its sideways-scrolling wrapper; the page itself scrolls, there is no inner
  height cap), hairline rows, tabular numerals, right-aligned numbers, row hover wash (an attention row keeps its signal wash on hover).
  `.ledger-wrap` is `position:relative`: the visually-hidden labels inside cells are absolutely positioned and must be clipped by the
  wrapper, otherwise they widen the whole page. Cells use `overflow-wrap:anywhere`, which lets a column collapse to one character:
  give every column that holds names or prose a `min-inline-size`. A table that reflows to one block per row puts the column label
  in `td::before` and every child of the cell in column 2.
* `.tally` (`ui/components/tally.py`): one ruled row of labelled figures (mono small-caps label over a tabular value, hairlines
  between items, one per line below 500px); `.tally__item--signal` washes an item that needs the person.
* `.empty`: typographic block: one line of what is empty, one line of what to do, one button. No illustration, no emoji.
* `.field`: label above (mono small-caps), control, hint below, error below hint with `aria-describedby`; native `<meter>`/`<progress>` for bars.
* Overlays use native `<dialog>` (command palette `#palette`, shortcut help `#shortcuts`, confirm `#confirm`) and the `popover` attribute for menus.
* Disclosures (`.filters__more`, `details.reject`): the panel eases open and closed through `::details-content` inside
  `@supports selector(::details-content)` (`components/disclosure.css`); browsers without it toggle instantly. `details.reject`
  fades its panel in with `@starting-style`.
* Loading is quiet, never a spinner or skeleton blocks: `form[aria-busy="true"]` dims its buttons to `--busy` and shows `cursor:progress`
  (enhance.js sets it while a form posts in place), and `.jobs-md__detail[aria-busy="true"]` dims while a preview loads.
* Toasts: `.toast__close` draws its glyph (x as U+00D7) from CSS (`::before`), the markup text is only a fallback. Enter by
  `@starting-style`; there is no scripted exit animation.
* Cascade rule: a rule in an earlier layer can never hide an element that a later layer displays. The rail tool icon pairs
  (sun/moon, sound on/off) are shown and hidden in `components/icon.css`, in the same layer as `.icon` and after it, for that reason.
  A class name is ruled in exactly one page file.
* Icons: one sprite `static/icons.svg`, `<svg class="icon" aria-hidden="true"><use href="/static/icons.svg#i-name"/></svg>`, 16px,
  stroke 1.5, round caps, `currentColor`. Drawn custom and consistent, no third-party icon pack.

## 5. Pages

The menu (`ui/shell.NAV`) holds five places: **Jobs** `/`, **Dream companies** `/companies`, **Applied** `/applications`,
**Profile** `/profile` and **Settings** `/settings`. A first run lands on **Setup** `/setup`. A job's own page is `/job/<id>` and
highlights Jobs. Old addresses a person may have bookmarked (`/matches`, `/today`, `/jobs`) redirect to `/`; every page that was
cut answers 404. Calm: few words, one primary action per place.

* **Jobs** `/` (the home page). Page head, then one status line: "N jobs fit your profile (of M found)" and the coverage line from
  `engine.coverage` ("2,918 of 2,921 companies checked, oldest check 14 min ago, 3 failed", the failed ones listed in a
  disclosure). Then the filter bar, a GET form whose state is the URL:
  * the search box (`q`, `[data-search]`);
  * **Domain**, **Role** and **Location** as multi-select checkbox lists (`domain`, `family`, `place`, each repeatable), each
    option with its count from `Store.facet_counts`; OR within one filter, AND across filters;
  * **Dream companies only** (`dream=1`), **Show jobs outside my filters** (every tier but "excluded"; default: only the jobs
    that pass the profile's hard filters), **Hide applied**;
  * sort **Relevance** (default) or **Newest**; Reset.
  Rows come from one `Store.list_jobs` call and the option counts from one `Store.facet_counts` call. Each row (`.wire__row`):
  title; company with a star for a Dream company; location or remote; posted age and a "New" chip; role and level; "asks 3+
  yrs, you have 2"; the top 3 of the person's skills the job names (`matching.stack_hits`); domain; relevance label from the
  score band. Actions: **Assisted apply** (primary), **Open posting**, **Not interested** (reasons in `details.reject`, Undo in
  the flash), **Save**. Keys j/k/s/d work on the rows. Paging keeps the filters.
* **Job** `/job/<id>`: title block, why it matches (the relevance parts, matched skills, years asked against yours), the same
  actions as the row plus Mark applied, the application record (how it was recorded and when), the description and more jobs at
  the same company. Its title is "<role> at <company>".
* **Assisted apply** (row and job page) is a link, `a.btn.btn--primary[href=<apply_url or url>][target=_blank][rel=noopener]
  [data-assist=<job id>]` "Assisted apply". `modules/assist.js`:
  * When `document.documentElement.dataset.jobwatchExt` is set and `dataset.jobwatchExtPaired === "1"` (the extension's content
    script on 127.0.0.1:8765 sets both), a plain left click is prevented and the page posts `{jw: "assist", job_id}` to
    `location.origin`; the extension answers `{jw: "assist-result", job_id, ok, reason}` and the row shows "Filling in a new tab"
    or the reason.
  * Otherwise the link opens the posting in a new tab of the same window, and the jobwatch tab shows the **Copy answers** panel
    (`button[data-copy]` with the facts forms ask in a read-only textarea) and **I applied** (POST `/job/<id>/applied`), with one
    line saying that the jobwatch extension types the details in for you.
  * When the live status reports a filled tab that was closed without a Submit (application event `closed_unsent`), the page
    asks "Did you submit <title> at <company>? Yes / Not yet": Yes is I applied, Not yet only hides the question.
* **Dream companies** `/companies`: paste a careers link or a company name; the verdict says what was found (an applicant-tracking
  board with its open roles, a plain page with job links that will be watched, or a page that shows jobs only with scripts, with
  the request to paste one job link). The list shows each company, its page kind, its last check and its note.
* **Applied** `/applications`: a `.ledger` of every applied job (company, role, place, how it was recorded: Submitted by you,
  Confirmed, Marked applied by you; when; the confirmation text), oldest or newest first, and **Download CSV** (`/applied.csv`,
  columns in README.md).
* **Profile** `/profile`: what you look for (roles, title, core stack words, all skills, years, places, remote, excluded words),
  your background (domains), the facts forms ask (`ans_<key>` fields), saved answers (removable), resume variants and the years
  per skill.
* **Settings** `/settings`: checking (how often), alerts and sound (test alert), the jobwatch extension (status, Connect, the
  pairing code for the popup, Revoke), companies you are not interested in (remove one to see its jobs again), network and
  certificates, your data folder, recent events and Copy diagnostics (`GET /diagnostics`, text/plain, no-store).
* **Setup** `/setup`: four numbered sections. 1 "Add the jobwatch extension to Chrome (optional)": the Windows Chrome steps
  (`chrome://extensions`, Developer mode, Load unpacked, the repo's `extension` folder) and one **Connect** button that asks the
  server for a pairing code (POST `/settings/extension/pair` with `Accept: application/json`) and hands it to the extension with
  `{jw: "pair", code}`; the answer `{jw: "pair-result", ok, reason}` is shown. 2 Your resume (file in base64 through
  `modules/upload.js`, or a typed path; read with `apply.resume_infer`; what it found fills the empty fields, every skill into
  `Profile.skills` and the top ones into the stack words). 3 What you look for. 4 What forms ask, each with an example of how to
  write it.

**Ages**: lists and the job page show how long ago a job was **posted** when its posting date is known (`posted_ts` with
`posted_conf` exact, date_only or inferred, via `posting_time`); only an undated job shows "first seen". The state "new" reads
"New to you".

## 6. Architecture

```
src/jobwatch/web/
  server.py     HTTP plumbing only: Handler, Server, make_server, security headers, Origin/Host/CSRF, error mapping.
                Re-exports App, Req, Resp, make_server so existing imports keep working.
  routing.py    Req, Resp, Router (declarative table: method + pattern -> handler), redirect, json_resp, safe_next
  assets.py     static files (subdirectories allowed, traversal-safe), css bundle from css/manifest.txt, ETag/304, gzip, ctx.asset()
  events.py     SSE hub: /api/events, fan-out of status + alert events, heartbeats, clean shutdown
  app.py        App: shared state (store, scheduler, token), ctx builder, status helpers, the JSON/SSE API endpoints
  routes/       one module per area (routes/__init__.AREAS): HTTP in/out only. Each exposes ROUTES = [(method, pattern,
                fn(app, req, *groups))]; register() adds them in AREAS order and the first match wins.
  views/        one module per area: pure functions view-model -> Markup; no store access, no request objects
  ui/           html.py (Markup, esc, tpl, el, join), context.py (Ctx), shell.py (document), components/*.py, gallery.py
  static/       css/ (manifest.txt, tokens, reset, base, layout, components/, pages/, utilities, print), js/ (theme-boot.js, main.js,
                modules/*.js), icons.svg, favicon.svg
```
The extension's own endpoints (`/api/ext/*`, bearer token and pinned extension Origin) live in `routes/ext.py`; Dream companies in
`routes/companies.py` and `views/companies.py`.

Rules:
* Python 3.9 compatible, `from __future__ import annotations`, stdlib only, type hints on every public function, dataclasses for
  view-models (frozen where possible), no module-level mutable state, modules under about 400 lines, pure views.
* A route reads an optional engine or store function through `getattr` with a quiet fallback, so a missing piece never takes a
  page down.
* **Escaping by construction.** `ui/html.py`: `class Markup(str)` marks trusted HTML. `esc(x) -> Markup`. `tpl(template, **vars) -> Markup`
  substitutes `{name}` and escapes every value that is not `Markup` (None becomes "", lists/tuples of values are joined after escaping;
  `{{` `}}` are literal braces). `el(tag, *children, **attrs) -> Markup` builds elements (`class_`, `data_x`, `aria_x`, `for_`, bool attrs,
  void tags; attribute values escaped; children escaped unless Markup). Views never use f-strings to place data into HTML.
* **Security headers** (server.py): `Content-Security-Policy: default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:;
  connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'` (so no inline style or script anywhere),
  plus nosniff, frame deny, `Referrer-Policy: same-origin`, Host check, Origin check, per-run CSRF token. Do not weaken.
* **Assets.** `ctx.asset("app.css")` returns `/static/app.css?v=<content hash>`; the server answers `/static/app.css` with the concatenated
  files listed in `css/manifest.txt` (one relative path per line, order matters), ETag + 304, gzip when accepted. JS is native ES modules
  served as files (`/static/js/main.js`, ETag). `theme-boot.js` is a tiny classic script in `<head>` that sets `data-theme` before paint.
  First line of the bundle is `@layer reset, tokens, base, layout, components, pages, utilities;`; each css file wraps its rules in the matching `@layer`.
* **Modern CSS used directly, no preprocessor, no build:** custom properties, `@layer`, nesting, `light-dark()` with `color-scheme: light dark`,
  `color-mix()`, container queries, `:has()`, `text-wrap`, `@view-transition { navigation: auto }`, `@starting-style`, logical properties.
  Progressive: every use has a sane fallback or is non-essential.
* **Live updates.** `GET /api/events` is Server-Sent Events: `event: status` (same JSON as `/api/status`), `event: alert` (alert object), a
  comment heartbeat every 15s, `retry: 3000`. The client falls back to polling `/api/status` and `/api/alerts` if EventSource fails. One
  tab holds the stream and relays it to the others over a BroadcastChannel. `live.js` fires `jw:status` on the document with each status,
  which `assist.js` reads for the "Did you submit" question.
* Optional: dev gallery of every component at `/_design`, only when env `JOBWATCH_DEV=1`.

## 7. Shell contract between markup (`ui/shell.py`), CSS and JS (`static/js/`)

`<html lang="en" data-theme="auto">`. In `<head>`: charset, viewport, `<title>X - jobwatch</title>`, `<meta name="csrf" content>`, `<meta name="last-alert" content>`,
`<meta name="color-scheme" content="light dark">`, `<link rel="icon" href=ctx.asset("favicon.svg") type="image/svg+xml">`,
`<script src="/static/js/theme-boot.js"></script>` (classic), css link via `ctx.asset("app.css")`, `<script type="module" src=ctx.asset("js/main.js")>`.
Skip link first in `<body>`: `<a class="skip" href="#main">Skip to content</a>`.

Hooks (attributes JS relies on; CSS never styles by these ids):
* `nav.rail` with links `a[href]` (`aria-current="page"` on the active one).
* `a[data-assist="<job id>"]` (Assisted apply, see section 5), the attributes `data-jobwatch-ext` and `data-jobwatch-ext-paired` on
  `<html>` (set by the extension only), `button[data-copy]` copies the textarea beside it (`modules/copy.js`);
  `input[type=file][data-upload]` fills its form's `resume_b64` and `resume_name` (`modules/upload.js`, files up to 700 KB).
* `[data-live]` block with `[data-live-dot]`, `[data-live-text]`, `[data-countdown]` and state class; initial text rendered server-side from `ctx.status`.
* `main#main[data-region="main"]` is the swap target; `#toasts` is an `aria-live="polite"` region; `#sound-bar` banner (hidden by default).
* Toggles: `[data-theme-toggle]` (cycles system, light, dark; its label reads "Theme: System|Light|Dark"), `[data-sound-toggle]`, `[data-sound-test]`.
* Overlays: `dialog#palette` with `input[data-palette-input]` and `ul[data-palette-list]`; `dialog#shortcuts`; `dialog#confirm` with `[data-confirm-text]`, `[data-confirm-yes]`.
  Palette entries come from any element with `data-palette="Label"` (links and buttons) plus built-ins (theme, shortcuts, jump to pages).
* `[data-keynav]` container; items `[data-keynav-item]` (an `a` or an element with `data-href`); keys j/k/arrows move, Enter opens, `s` save and `d` not
  interested submit `form[data-key-action="save|dismiss"]` inside the item, `/` focuses `[data-search]`, `?` opens shortcuts, Cmd/Ctrl+K palette.
* Master-detail: list links carry `data-preview="#job-detail"`; JS fetches the href, extracts that element from the returned page and swaps it into
  `[data-region="detail"]`, `history.replaceState` keeps the URL shareable. Without JS the link just navigates.
* `form[data-enhance]`: JS posts with fetch (`X-CSRF-Token`), follows the redirect, swaps `[data-region="main"]` from the response, shows the flash as
  a toast, keeps scroll and focus; any failure falls back to a normal submit. Buttons with `data-confirm="text"` ask via `dialog#confirm`.
* Flash: server renders `.flash[role=status]` inside main; JS moves it into a toast when enhancing; an Undo form inside it goes along.
* Page and extension talk only through `window.postMessage` with `location.origin` as the target and a check of `event.origin` and
  `event.source === window` on every message received. The page never sees the extension's token.

## 8. Quality gates (tests, all stdlib `unittest`, run in the normal suite)

* Contrast: parse `tokens.css`, convert OKLCH to sRGB, assert WCAG 2.2 AA: body text pairs >= 4.5, UI boundaries/focus ring >= 3, in light and dark.
* Hostile data: render every view with `<script>alert(1)</script>`, `"'><img src=x onerror=1>`, `&amp;` in every string field; assert no unescaped
  `<script`, no `onerror=` outside escaped text, and well-formed output.
* Markup: `html.parser` pass over every rendered page: balanced tags, one `<h1>`, landmarks present, every `<img>` has alt, every form control has a label,
  ids unique, no `style=` attribute, no inline `<script>` with code, no `on*=` handler attributes.
* Words: every remaining route rendered, the static JS and CSS, README.md and docs/ match none of the words the owner ruled out (the
  list is in the test, case-insensitive); the cut pages answer 404.
* CSS: every class used by the kit exists in the css bundle; manifest files all exist; layers declared; no `!important` outside `utilities` and the
  reduced-motion block. Polish gates: the rail icon pairs are toggled in the components layer, `.ledger-wrap` is positioned, no class is ruled in two
  page files, no time literal outside `tokens.css` and `utilities.css` (and the three motion tokens stay within 150-220ms), reduced motion reaches
  `::backdrop` and `::details-content`, disclosure animation sits in `@supports`, the wire reflows by container.
* JS: pure helpers tested with `node --test` (files `tests/web/js/*.test.mjs`) driven from a unittest that skips when `node` is missing.
* Server: ETag/304, gzip, traversal attempts, SSE framing, CSP header exact match, CSRF/Origin tests.
* Visual (manual, by the lead): headless Chrome screenshots of every page in light and dark at 1440, 900 and 390 widths.

## 9. Mock data and preview (no checks, no network)

The UI is built and checked against dummy data only; the preview never runs a check and never touches the network.
* `scripts/ui_preview.py [--scenario full|empty|fresh] [--port N]`: builds a throwaway `JOBWATCH_HOME` in a temp dir, seeds it through the normal
  `Store` API with deterministic dummy data, starts the real web server with a stub scheduler (reports a fixed status, never runs a check), prints
  the URL, stops on Ctrl+C. Seed with a fixed `random.Random(7)` so screenshots are reproducible.
* Scenarios: `full` (profile done, about 220 jobs across all tiers, sources and domains, every recorded way of applying, alerts, events), `empty`
  (profile done, no jobs yet), `fresh` (no profile: the Setup path).
* Dummy data rules: fictional companies ("Acme Corp", "Northwind Labs", ... generated from word lists), fictional people, `example.com` URLs, no real
  employer, no real person. Include awkward cases on purpose: 120-character titles, unicode names, very long company names, a missing location,
  a job with no description, hostile strings (`<script>`, quotes, ampersands), score 0 and 100, jobs older than 30 days.
* `scripts/ui_shots.py`: starts the preview server on a free port, drives headless Chrome (`--headless=new --screenshot`, found via
  `JOBWATCH_CHROME` or the usual macOS/Windows/Linux locations; exits with a clear message if none) over every page x {light, dark} x {1440, 900, 390}
  and writes PNGs to a directory given with `--out`. Never part of the unittest suite.
* The same view-model builders feed both the real routes and the preview, so what you see is what real data produces.
