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
`0 12px 32px oklch(20% .02 55 / .18)`. Motion: 120-180ms ease-out, none under `prefers-reduced-motion`.
Focus: `outline:2px solid var(--signal); outline-offset:2px` on `:focus-visible`. Min interactive target 32px high.

## 3. Layout

```
.app            grid: rail (232px) | stage
.rail           sticky, full height: wordmark (serif "jobwatch" + signal dot), nav (icon + label + count), footer status block
.stage          header.page-head (eyebrow, h1 serif, lede, actions) then main content, max-width 72rem, prose 62ch
```
Responsive with container/media queries: below 1000px the rail is icon-only (64px, labels visible as tooltips via `title`);
below 700px it becomes a bottom bar with the five main destinations and a "More" popover. Jobs page is master-detail at 1100px+
(list 2fr | detail 3fr, detail sticky); below that the detail is its own page. All of it works with a keyboard and at 200% zoom.

## 4. Signature components (class names are binding; css lives in `static/css/components/`)

* `.fit` meter: 10 ticks (spans, 3px wide, 2px gap, 14px tall); `round(score/10)` get `.on`; tier class `.fit--strong|stretch|other`
  sets colour; numeric score next to it in mono; wrapper `role="img"` + `aria-label="Fit 87 of 100, strong"`. No inline style.
* `.stamp` chip (tier, verdict, domain, status): rectangular, 1px border, mono small-caps, `--r-1`. Variants `.stamp--strong|stretch|other|signal|ok|muted`.
* `.wire` job list and `.wire__row`: grid `[fit 96px | main 1fr | chips auto | age 64px | actions auto]`, hairline between rows,
  3px signal "margin bar" on the left when the job is new/unseen, `aria-current="true"` for the selected row, row actions appear on
  hover/focus-within (always visible on touch). Title is the link; company, location, source in mono meta line below.
* `.briefing` (dashboard): one serif sentence built from real data with figures in mono, e.g.
  "Since you last looked, **14** new strong fits arrived and **3** things need you." followed by 1-2 primary actions.
* `.sweep` status block (rail footer, start page): pulsing signal dot while working, text "Checking 312 boards", countdown
  `mm:ss` to next sweep, last-sweep time. States: `waiting|checking|applying|paused|error` (class on the block).
* `.ledger` table: sticky header on `--sunken`, hairline rows, tabular numerals, right-aligned numbers, row hover wash.
* `.stat` (label in mono small-caps, value in display serif 2rem tabular, hint line). `.spark` inline SVG sparkline,
  `.funnel` inline SVG found > strong > queued > submitted. Both use `currentColor`, carry `<title>` and `role="img"`.
* `.tally` (`ui/components/tally.py`): one ruled row of labelled figures (mono small-caps label over a tabular value, hairlines
  between items, one per line below 500px); `.tally__item--signal` washes an item that needs the user. Used for the two apply
  queues (Needs you, dashboard "Applying") and the paste result on Search.
* `.empty`: typographic block: one line of what is empty, one line of what to do, one button. No illustration, no emoji.
* `.field`: label above (mono small-caps), control, hint below, error below hint with `aria-describedby`; native `<meter>`/`<progress>` for bars.
* Overlays use native `<dialog>` (command palette `#palette`, shortcut help `#shortcuts`, confirm `#confirm`) and the `popover` attribute for menus.
* Icons: one sprite `static/icons.svg`, `<svg class="icon" aria-hidden="true"><use href="/static/icons.svg#i-name"/></svg>`, 16px,
  stroke 1.5, round caps, `currentColor`. Needed: dashboard jobs needs applications companies profile settings help search check x
  external play hand bell bookmark dismiss sun moon sound sound-off chevron-down chevron-right refresh filter download plus clock bolt.
  Draw them custom, consistent, no third-party icon pack.

## 5. Pages (same URLs and fields as today; content and structure redesigned)

Welcome (editorial landing, 4 numbered ledger steps, honest limits, one CTA), Onboarding (ruled sections with a sticky progress
index), Start (live ledger of the first sweep, checklist, Auto toggle), Dashboard (briefing, needs-you strip, four stats with
sparkline, funnel, "what jobwatch did by itself", top fits as a short wire, recent alerts), Jobs (filter bar with chips + search,
wire list, master-detail, keyboard), Job detail (why this fit: matched skills / level / domain / verdict reason; actions; application
timeline), Needs you (queue grouped by category, inline answer forms), Applications (ledger table, status filter, CSV),
Companies (registry, add leads, import), Search (engine link-outs + paste results), Profile and answers (in-page index + sections),
Settings (grouped sections), error and result pages. Each page has a proper `<h1>`, landmarks, and an empty state.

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
* **Settings > Discovery** (POST `/settings/discovery`): enable, Brave key (password field, never filled, "Key saved" stamp,
  `clear_key` sends `-`), default window, boards (`DEFAULT_ATS` minus off-limits sites), budget meter, last run and notes.
* **Send to extension** (`views/_ext.py`, POST `/job/<id>/extension` and `.../extension/cancel`, field `next`) on Needs you and the
  job detail: queued shows "Waiting for the extension" + Cancel; unpaired or an off-limits site renders a disabled button with the
  reason (`aria-describedby`). Needs you shows the queues (`engine.queue_status`) and a Next button (POST `/needs-you/next`) that
  submits the engine's next job to the assist lane only on that click; items keep the engine's apply order (newest posting first).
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
  routes/      __init__.py _shared.py applications.py companies.py dashboard.py ext.py jobs.py needs.py onboarding.py profile.py
               search.py settings.py
  views/       __init__.py _discovery.py _ext.py _profile_fields.py applications.py companies.py dashboard.py errors.py job_detail.py
               jobs.py needs.py onboarding.py profile.py search.py settings.py start.py welcome.py
  ui/          __init__.py context.py gallery.py html.py shell.py
  ui/components/  __init__.py buttons.py chips.py data.py feedback.py fit.py forms.py icons.py layout.py ledger.py stamps.py
                  sweep.py tally.py wire.py
  static/      icons.svg
  static/css/  manifest.txt reset.css tokens.css base.css layout.css utilities.css print.css
  static/css/components/  button.css chip.css dialog.css feedback.css field.css figures.css fit.css icon.css ledger.css
                          stamp.css sweep.css tally.css wire.css
  static/css/pages/       applications.css companies.css dashboard.css gallery.css jobs.css needs.css onboarding.css
                          profile.css search.css settings.css start.css welcome.css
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
`<meta name="color-scheme" content="light dark">`, `<script src="/static/js/theme-boot.js"></script>` (classic), css link via `ctx.asset("app.css")`,
`<script type="module" src=ctx.asset("js/main.js")>`. Skip link first in `<body>`: `<a class="skip" href="#main">Skip to content</a>`.

Hooks (attributes JS relies on; CSS never styles by these ids):
* `nav.rail` with links `a[href]` (`aria-current="page"` on the active one), count badges `[data-needs-count]` (hidden when 0).
* `[data-live]` block with `[data-live-dot]`, `[data-live-text]`, `[data-countdown]` and state class; initial text rendered server-side from `ctx.status`.
* `main#main[data-region="main"]` is the swap target; `#toasts` is an `aria-live="polite"` region; `#sound-bar` banner (hidden by default).
* Toggles: `[data-theme-toggle]` (cycles auto, light, dark; shows current), `[data-sound-toggle]`, `[data-sound-test]`.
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
  reduced-motion block.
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
