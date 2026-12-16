# jobwatch: architecture and module contracts

Goal: a simple local app that removes job applying as a roadblock. It (1) sees essentially every software-engineering (SDE, any
level) opening in the market as soon as it appears, (2) scores each against the user's profile, (3) alerts loudly the moment
something new fits, and (4) fills (and, only when every required answer is known, optionally submits) the application in the
user's own browser. Anything it cannot answer goes to a "needs you" queue. No AI, no tokens, no accounts.

Hard rules for everyone:
* Python >= 3.9, `from __future__ import annotations`, works on **Windows, macOS, Linux** (no bash-isms, use pathlib).
* Tests and fixtures use neutral fake data (e.g. "Test User", test@example.com, "Acme Corp").
* Public, documented or openly published feeds only. No LinkedIn/Indeed/Naukri/Instahyre scraping, no logins, no CAPTCHA or
  bot-detection bypass. Those sites are handled by alert-only deep links (web agent).
* Tests never touch the real home dir: set `JOBWATCH_HOME` to a tmp dir. Tests that hit the network use `@unittest.skipUnless(os.environ.get('JOBWATCH_LIVE'), ...)`.
* Use the shared dataclasses in `src/jobwatch/models.py`.
* **Standard library only.** No FastAPI/Flask/Jinja2/httpx/pytest/requests, nothing to pip install. The only optional third-party
  packages are `playwright` (browser filling, lazy-imported, with a clear message if missing) and `truststore` (lazy-imported).
* Run tests from the repo root:
  `PYTHONPATH=src .venv/bin/python -m unittest discover -s tests/<area> -t . -v` (stdlib `unittest`, files named `test_*.py`,
  each tests dir has an `__init__.py`). Network tests are skipped unless env `JOBWATCH_LIVE=1`.
* Reference implementation of the older single-file script: `legacy/jobwatch_v2.py` (verified feeds and form logic worth reusing).

## Module map and owners

| Path | Owner | Purpose |
|---|---|---|
| `src/jobwatch/net.py`, `db.py`, `matching.py`, `tests/core/` | **core** | HTTP, SQLite store, fit scoring |
| `src/jobwatch/sources/**`, `tests/sources/` | **sources** | every job feed + company registry + market sweep |
| `src/jobwatch/apply/**`, `tests/apply/` | **apply** | answers bank, form planning, browser filling |
| `src/jobwatch/engine.py`, `notify.py`, `scheduler.py`, `cli.py`, `__main__.py`, `web/**`, `tests/web/`, `README.md`, `run.py` | **web** | orchestration, alerts, UI, CLI |

## net.py (core)
```python
def http_get(url: str, timeout: float = 30, retries: int = 3, headers: dict | None = None) -> str
def http_post_json(url: str, payload: dict, timeout: float = 30, retries: int = 3) -> str
def get_json(url: str, **kw) -> object
def post_json(url: str, payload: dict, **kw) -> object
def set_insecure(flag: bool) -> None            # opt-in only; read-only job feeds
def preflight() -> tuple[bool, str]              # (ok, human-readable diagnosis). Tries a light public URL.
class HttpError(Exception): status: int          # raised for 4xx (no retry for 400/401/403/404)
```
Behaviour (port from legacy `http()`): urllib + gzip; certificate fallback chain = `truststore` if installed -> default context
-> certifi/system bundle -> **curl fallback** (`curl.exe` on Windows, uses the OS certificate store) when Python cannot verify
certificates; `JOBWATCH_FORCE_CURL=1` forces curl (used in tests). Retries with backoff on network/5xx/429.
Polite: a per-host minimum spacing of 0.2s between requests.
`probe(url, timeout=10) -> (status, location or url, text)`: one GET with no retry and no redirect followed, any status answered (4xx and 5xx
included), body capped at `PROBE_MAX_BYTES`; the same address check (public hosts only, never an off-limits site) and per-host spacing as every
other request. Used by `guards.py` to see whether a posting is still open.

## db.py (core): `Store`
```python
class Store:
    def __init__(self, path: Path | None = None)      # default paths.db_path(); creates schema; migrations idempotent
    # companies (the watchlist)
    def add_company(self, c: Company) -> int; def list_companies(self, enabled_only=True, tier=None) -> list[Company]
    def remove_company(self, ats: str, token: str); def set_company_enabled(...)
    # jobs
    def upsert_jobs(self, jobs: list[Job], fits: list[Fit]) -> list[int]
        # insert unseen (by job.key) with fit + first_seen; returns row ids of NEWLY inserted rows only. Existing rows are not
        # re-scored unless fit.tier changes upward; never clobber user state or application rows.
    def known_keys(self, source: str, token: str) -> set[str]
    def get_job(self, job_id: int) -> dict | None          # joined with latest application row, includes fit fields + user state
    def list_jobs(self, *, tiers=None, states=None, q=None, company=None, source=None, location=None, level=None,
                  family=None, remote=None, since=None, sort="newest"|"score", limit=100, offset=0) -> list[dict]
    def count_jobs(self, **same_filters) -> int
    def set_job_state(self, job_id: int, state: str)       # one of models.JOB_STATES
    def update_description(self, job_id: int, text: str, fit: Fit | None = None)
    # applications
    def set_application(self, job_id: int, status: str, note: str = "", screenshot: str = "", via: str = "server") -> None
        # appends history + one application-log event (see "Per-application record"), refreshes the tracker CSV
    def add_application_event(self, job_id, via, kind, text="", data=None) -> None     # the application log
    def application_events(self, job_id) -> list[dict]                                 # oldest first: id, time, via, kind, text, data
    def list_applications(self, status=None) -> list[dict]; def applications_today(self) -> int
    def export_tracker_csv(self, path: Path | None = None) -> Path
        # columns: time, company, title, location, url, fit, status, note, last_event (text of the job's newest log event)
    # settings + events
    def get_setting(self, key, default=None); def set_setting(self, key, value)    # JSON-serialisable values
    def log_event(self, level: str, message: str); def recent_events(self, n=100) -> list[dict]
    def stats(self) -> dict   # {total, by_tier, new_today, applications_by_status, last_cycle, ...}
```
Rows returned as plain dicts (id, key, source, company, token, job_id, title, location, url, apply_url, posted, remote, salary,
description, tier, score, level, families(list), required_yoe, reasons(list), state, first_seen, app_status, app_note).
SQLite with WAL, thread-safe (one connection per call or a lock): the web server and scheduler share it.

## matching.py (core)
```python
def score(job: Job, profile: Profile) -> Fit
def parse_required_yoe(text: str) -> tuple[int, int | None] | None
def title_level(title: str) -> str | None
def title_families(title: str) -> list[str]
def is_engineering_title(title: str) -> bool
```
Semantics: **show the whole market, rank by fit.** Every software/engineering opening of any level gets a tier:
* `excluded`: not an engineering role (sales, recruiter, marketing, ...). Not shown by default.
* `strong`: role family in profile.families (or generic software engineer when backend/fullstack targeted), location ok, title level
  fits `profile.yoe`, and the description's required years (when known) <= yoe + 0.5.
* `stretch`: exactly one soft mismatch (level one step above/below, asks up to yoe+1.5 years, level unstated and no years stated).
* `other`: still an SDE-type job but not for this user (too senior/junior, other family, location outside profile, intern when
  not allowed). Kept and shown under "all jobs" with a reason, so the user sees the whole market.
`score` 0-100 is monotone with tier then closeness (family match, level distance, years gap, posted recency). Port the proven
rules from `legacy/jobwatch_v2.py::classify` (level tables, YOE regex, India city synonyms, "Remote - Brazil" must NOT pass,
"member of technical staff" is not "staff", SDET/QA is its own family). Must handle India synonyms (Bengaluru/Bangalore etc.).

## sources/ (sources agent)
```python
# sources/__init__.py
def list_sources() -> dict[str, SourceInfo]             # name -> info(name, kind "ats"|"feed", applyable: bool, notes)
def fetch_company(c: Company) -> list[Job]               # description may be None
def get_description(job: Job) -> str                     # fetch+clean description for one job (cached by caller)
def detect(text: str) -> list[Company]                   # company name or careers/ATS URL -> working boards (probes live)
def market_companies() -> list[Company]                  # verified registry (sources/data/companies.json), tier="market"
def fetch_market_feeds(profile: Profile) -> list[Job]    # broad public aggregator feeds (not tied to one company)
```
Requirements: (a) port + harden the verified adapters from legacy (greenhouse, lever, ashby, rippling, radancy RSS,
smartrecruiters, amazon); (b) **verify live, then add** every other public no-login feed that gives SDE jobs coverage across
India and global-remote (research candidates such as Workable widget, Recruitee, Keka/Zoho/Darwinbox public pages where they
return JSON, public remote-job APIs/RSS, Hacker News "Who is hiring" via the public API, YC/startup boards if a public JSON exists);
include ONLY what you actually fetched successfully today, record evidence in `docs/SOURCES.md` (endpoint, sample count,
date verified, terms notes, applyable?). (c) build `sources/data/companies.json`: a verified registry of **hundreds** of
companies (slug probed live so each entry returns >0 jobs) hiring engineers, India-heavy plus global, across Greenhouse/Lever/Ashby/
SmartRecruiters/Workable/etc. Provide `scripts/build_registry.py` that re-probes and rewrites it. Probing must be polite
(concurrency <= 6, 0.2s per-host spacing). (d) every adapter normalises to `Job` (apply_url filled for greenhouse/ashby/lever).
Applyable (browser auto-fill supported by apply agent) = greenhouse, ashby; everything else alert-only. Use `net.py` for HTTP.

## apply/ (apply agent)
```python
# apply/answers.py
def load_answers() -> dict; def save_answers(a: dict) -> None; def add_rule(match_regex: str, answer, kind_hint=None) -> None
def default_answers() -> dict       # all keys with empty/safe defaults, incl. rules: []
# apply/forms.py
def read_form(job: Job | dict) -> list[Question]        # greenhouse: jobs/{id}?questions=true ; ashby: non-user-graphql ApiJobPosting
# apply/resolver.py
def build_plan(job, answers: dict) -> Plan   # Plan(fills=[Fill], missing=[Question], questions=[Question]); read-only network
def resolve(question, answers, company: str = "") -> Fill | None   # company: the hiring company (build_plan passes job.company)
# apply/runner.py
def run_apply(job, answers, *, auto_submit: bool, on_event=lambda level, msg: None, headless: bool=False) -> tuple[str, str]
    # returns (APP_STATUS, note). Never submits when plan.missing. Uses Playwright with the user's Edge/Chrome (channel msedge ->
    # chrome -> bundled). Waits (up to 15 min) for the human on CAPTCHA / emailed security code / unfillable fields, never bypasses.
```
Reuse and harden `legacy/jobwatch_v2.py` (STD label rules, `pick_option`, decline-to-self-identify for EEO, `__skip__` rules, hidden
latitude/longitude fields skipped, Greenhouse Location combobox, Ashby Boolean buttons, success/security-code detection).
Add: label rules for common India-hiring questions (notice period, current/expected CTC, "willing to relocate", graduation year,
university, degree), resume upload, optional cover letter. **Must be tested offline**: write local HTML fixtures that mimic Greenhouse
and Ashby DOMs and recorded JSON schema fixtures (fake data only) and unit-test resolver + planner; test the Playwright filler
against the local fixtures (file:// or a local http server) if a browser can be launched in the sandbox, otherwise say clearly it
was not run. NEVER submit to a real company during development.

## engine.py, notify.py, scheduler.py, cli.py, web/ (web agent)
```python
# engine.py
def run_watch_cycle(store: Store, profile: Profile, *, on_event=...) -> CycleResult   # watchlist companies, tier="watch"
def run_market_sweep(store, profile, *, on_event=...) -> CycleResult                 # registry + aggregator feeds, tier="market"
# Rules: first scan of a company is a baseline (store everything, no alerts). After that every NEW job with tier strong/stretch
# triggers notify (strong = loud + may auto-apply when profile.auto_apply and source applyable and daily cap not hit;
# stretch = soft). Source errors are logged and never abort the cycle. Descriptions are fetched lazily only for jobs whose fit
# needs them (fit.needs_description), then re-scored.
# notify.py : notify(title, message, loud: bool, speak: str = "")  -> Windows beeps + always-on-top popup, macOS afplay+osascript+say,
#             Linux notify-send; never raises. Plus an in-memory alert feed the browser UI polls (SSE or /api/alerts) and plays a sound.
# scheduler.py : background thread running watch cycles every profile.interval_minutes (+/-30s jitter) and market sweeps on their
#                own interval; exposes status (state: idle|checking|waiting, next_run_at, last_result) for a live countdown in the UI.
# cli.py : `python run.py` (repo-root launcher that puts src/ on sys.path; also `python -m jobwatch`) -> starts the stdlib server on 127.0.0.1:8765 and opens the browser; flags --port, --no-browser,
#          --insecure, --once (one cycle, print summary), --test-alert, --setup-cli (minimal terminal onboarding).
```
Web UI (stdlib `http.server.ThreadingHTTPServer` + HTML built in Python with `html.escape` everywhere + small vanilla JS in
web/static; no build step, no CDN, works offline): pages
**Dashboard** (live countdown/state, new-today counts, alerts), **Jobs** (all SDE jobs; filters: tier, location, level, family, company,
source, remote, posted-since, text search; sort by fit/newest; per-job buttons: Open posting, Apply (assisted), Mark applied,
Save, Dismiss; shows fit reasons), **Needs you** (jobs whose form has unanswered required questions: inline answer form with
"remember this answer" and "skip (conditional)"; then "Apply now"), **Applications** (tracker table + CSV download),
**Companies** (watchlist add by name/URL via `sources.detect`, enable/disable, "market registry" toggle), **Profile & Answers**
(first-run onboarding wizard: current role, YOE, target families, locations, remote, auto-apply mode; answers bank incl. resume
path), **Settings/Logs** (interval, test alert, insecure toggle, recent events). Alert-only sites (LinkedIn, Naukri, Indeed, Wellfound, Cutshort,
Instahyre) appear as generated deep-link search buttons built from the profile. Bind to 127.0.0.1 only. Mutating routes use POST and a
per-process CSRF token. The UI must always show what it is doing (checking / waiting with countdown / applying).

**Web structure now:** `docs/UI_DESIGN.md` is the binding description of `web/` (server, routing, assets, events, `routes/`, `views/`,
`ui/` kit, `static/`), its security headers and its quality gates. The legacy renderer `web/pages.py` (and `static/style.css`,
`static/app.js`) is gone; HTML is built only through `web/ui/html.py` (escaping by construction) in `views/<area>.py`.

## Cross-module data flow
`scheduler -> engine.run_watch_cycle -> sources.fetch_company -> matching.score -> Store.upsert_jobs -> (new jobs) -> notify -> [auto]
apply.runner.run_apply -> Store.set_application`. The UI reads only from `Store` and calls `engine`/`apply` for actions.

---

# Round 2: automatic domains, landing page, guided first run

Rules above still apply (stdlib only, Windows/macOS/Linux, public feeds only, neutral fake data: "Acme Corp", "Test User",
test@example.com; **no real company names from the user's own history in code, tests, fixtures or docs**; no git commands; stay
inside the files you own; Python from repo root with `PYTHONPATH=src`).
`models.py` already has the new fields (lead edited it): `Profile.past_employers, domains, domain_mode ("prefer"|"focus"|"off"),
domains_auto`; `Fit.domains`. `pyproject.toml` package-data already includes `data/*.json`.

## A. Owners
* **engine agent**: `src/jobwatch/domains.py`, `src/jobwatch/data/domains.json`, `src/jobwatch/matching.py`, `src/jobwatch/db.py`,
  `src/jobwatch/engine.py`, `src/jobwatch/scheduler.py`, `tests/core/**`, `tests/web/test_engine.py`.
* **web agent**: `src/jobwatch/web/**`, `src/jobwatch/cli.py`, `README.md`, `tests/web/test_web.py` (and new `tests/web/test_journey.py`).

## B. domains (engine agent)
Domains are inferred automatically; the user never has to pick one (but may remove/add chips).
```python
# domains.py  (pure, no I/O except loading data/domains.json once)
DOMAINS: tuple[str, ...]            # ~12 stable keys, e.g. ecommerce, fintech, health, edtech, travel, logistics, media, gaming,
                                    # devtools, security, enterprise, ai_data, telecom, mobility (final list is the agent's call)
LABELS: dict[str, str]              # key -> display label
def classify_text(text: str, *, min_hits: int = 2) -> dict[str, float]    # domain -> strength 0..1; needs >= min_hits DISTINCT
                                                                          # lexicon terms; word-boundary regex; no single-word accidents
def job_domains(job: Job) -> dict[str, float]                             # from title + description + company name
def company_domains(jobs: Iterable[Job | dict]) -> dict[str, float]       # aggregate over a company's jobs (titles + descriptions)
def infer_user_domains(store, profile, *, limit: int = 3) -> list[str]    # see below
```
`data/domains.json`: generic lexicon only (domain -> list of terms/phrases). Terms are industry vocabulary, never company names.
`infer_user_domains` combines, in this order of weight: (1) `profile.past_employers`: each name is matched (normalised,
case/punctuation/suffix-insensitive) against companies already in the store; if found, use that company's aggregated domains;
if not found, run `classify_text` on the name itself (lexicon may catch "bank", "pay", "health"...); (2) `profile.current_title`;
(3) learning: jobs the user marked applied/saved (store job states / applications) add their domains. Returns up to `limit`
keys by combined strength, only those above a minimum confidence; **empty list is a valid answer** (then domains play no role).

Scoring (`matching.score(job, profile, company_domains: Optional[dict[str, dict[str, float]]] = None)`; the new parameter maps
company name -> domain strengths and defaults to None so every existing call and test keeps working):
* job domain strengths = max(job_domains(job), company prior from `company_domains` at 0.7 weight); `Fit.domains` = top 2 keys.
* `profile.domain_mode == "off"` or `profile.domains` empty: no change at all (byte-identical Fit apart from `domains`).
* `prefer`: `domain_fit` in 0..1 (best strength over profile.domains); closeness gains `+0.15 * domain_fit` (clamped), reason
  `"matches your background: <label>"`. A non-matching job is **never** demoted.
* `focus`: as prefer, and a job whose tier would be `strong` and which HAS a domain signal but none in profile.domains drops to
  `stretch` with reason `"outside your domains"`. A job with no domain signal at all is neutral (not demoted).
* Never changes `excluded`.

`db.py`: jobs table gets a `domains` column (JSON list; add via the existing migration mechanism, default `[]`); rows returned by
`get_job/list_jobs` expose `row["domains"]` as `list[str]`; `list_jobs/count_jobs` accept `domain: str = ""` filter (job's
domains contains the key). Add `Store.company_job_sample(company: str, limit: int = 200) -> list[dict]` (title, description,
location) and `Store.company_names() -> list[str]` if useful for matching.

`engine.py`:
```python
def refresh_domains(store, profile, *, force: bool = False) -> list[str]
    # if not profile.domains_auto and not force: return profile.domains unchanged. Else recompute company domain map (persisted in
    # settings key "company_domains": {company: {domain: strength}}), run infer_user_domains, save profile if changed, and call
    # rescore_async. Safe to call from any thread. Never raises.
def company_domain_map(store) -> dict   # reads the settings cache (rebuilds cheaply if missing)
```
`_ingest`/`rescore_async`/description re-scoring pass `company_domains=company_domain_map(store)` into `score`. `refresh_domains` runs
automatically at the end of every market sweep and after a watch cycle that stored new companies, and is exposed to the web layer.
`load_profile` must round-trip the new fields (list/str/bool typing already handled; validate `domain_mode` in the 3 values and
`domains` keys against `domains.DOMAINS`, silently dropping unknown keys).

## C. Guided first run (engine agent: engine.py; web agent: UI)
```python
def journey(store, profile) -> dict
# {"stage": "welcome"|"profile"|"sweep"|"ready"|"applying",
#  "profile_done": bool,                 # profile.json exists
#  "sweep_running": bool, "sweep_done": bool,   # sweep_done = settings key "first_sweep_done" truthy
#  "progress": [done, total] | None,     # live market sweep progress from the scheduler when running
#  "counts": {"strong": int, "stretch": int, "applyable_strong": int, "total": int},
#  "mode": "off"|"review"|"auto",
#  "domains": list[str],
#  "checklist": [{"key": "name"|"email"|"phone"|"resume", "label": str, "ok": bool, "fix_url": "/profile#answers"}],
#  "ready_to_apply": bool,               # every checklist item ok and mode != "off"
#  "apply": {"started": bool, "queued": int, "done_today": int, "cap": int}}
def start_initial_apply(store, profile, *, limit: int | None = None) -> dict
# -> {"queued": int, "reason": str}. Queues the best strong, applyable, not-yet-applied, not-dismissed jobs (score desc) scoring at
# least `profile.auto_min_score`, up to the room in the apply queue (see "Apply queue model") and `limit`. `auto_submit` follows the profile
# mode ("auto" -> True, "review" -> False = fill and wait for the human). Refuses (queued 0 + reason) when mode == "off" or the
# checklist is incomplete. Idempotent: never queues a job that already has an application row or is already queued. Sets settings
# key "initial_apply_started".
```
`run_market_sweep` sets settings key `first_sweep_done = True` when it finishes un-stopped with at least one company fetched,
then calls `refresh_domains`, and, **only when `auto_mode(profile) == "auto"`**, `ready_to_apply` is true and
`initial_apply_started` is not set, calls `start_initial_apply` once (so Auto means it starts applying without a click).
Review mode never starts by itself: the user presses a button. Tests must use fake sources/apply (never real network or browser).
Checklist `ok` rules: name = first_name and last_name non-empty; email contains "@"; phone non-empty; resume = `resume_path`
points to an existing file (strip surrounding quotes like the profile page does).

## D. Web (web agent)
* **`/welcome`** landing page (reachable without a profile; linked in the nav as "How it works"; `/` redirects to it when there
  is no profile). Honest, concise, scannable. Hero: what jobwatch does in one sentence. The 4-step journey as a visual stepper
  (1 Create your profile, 2 First market sweep, 3 Review your matches, 4 Apply: assisted or Auto), then "Use it optimally":
  keep the window open (watchlist every N min, market every N h), fill your answers once, add a resume path, pick Review before
  Auto, use exclude words, check Needs you daily, click the page once for sound, work-laptop certificate tip, what it will never
  do (CAPTCHA, logins, LinkedIn/Naukri scraping, unanswered required fields, demographic questions). Primary CTA "Create my
  profile" -> `/onboarding`; secondary "Open dashboard" when a profile exists. No fake statistics: any number shown must come from
  real data (e.g. registry size via `sources.market_companies()`), otherwise omit.
* **Onboarding**: add optional "Where have you worked? (comma separated, optional)" -> `past_employers`; explain it is only used
  to tailor strong matches and stays on this machine. No domain picker at this stage. On successful save: start the first market
  sweep (`scheduler.run_now("market")` when a scheduler exists) and redirect to `/start`.
* **`/start`** guided progress page + **`/api/journey`** JSON (same dict as `engine.journey`, CSRF not needed for GET). Stepper
  with four steps and live state: sweep progress bar (done/total), counts when finished, detected domains as removable chips
  with "Add domain" (taxonomy select) and "Re-detect", the checklist with fix links, and by mode: **off** -> "Review matches"
  button; **review** -> button "Start applying to the top N (you check each one)" -> POST `/start/apply`; **auto** -> shows
  "Applying has started: N queued" (or the checklist items still blocking it). Polls `/api/journey` every 2 s while sweeping, then
  stops. Works with JS disabled (page reload shows state).
* **Profile page**: field `past_employers`; section "Your background" showing detected domains as chips, a mode select
  (Prefer / Focus / Off with one-line explanations), "Detect automatically" toggle, "Re-detect now". POST routes
  `/profile/domains` (actions add/remove/redetect/mode) with CSRF like every other POST.
* **Jobs page**: domain filter (select of DOMAINS labels) and a small domain badge on cards where `row["domains"]` intersects the
  profile's domains; `Fit` reasons already show "matches your background".
* **Dashboard**: if `journey.stage != "ready"/applying` and the profile exists, a "Finish setup" banner linking to `/start`.
* `cli.py --setup-cli`: ask past employers (optional).
* README: mention the landing page and guided first run in two or three lines only (README stays concise).
All HTML escaped, all POST routes CSRF-protected, no inline event handlers (CSP), works at 127.0.0.1 only, accessible labels.

---

# Round 3: more sources, more applyable sites, smarter auto-apply

Evidence (verified by GET on 2026-12-12; see the research notes in the lead's report): keyless search-engine scraping is not
viable (blocked/challenged) and is forbidden by site terms, so it is NOT built. Job discovery grows through (a) a **lead resolver**
that maps "Title at Company" text or a pasted job link to the employer's own ATS posting, (b) a few extra feeds, and (c) a
bulk company importer. Applying grows to Lever, Workable and Recruitee, plus an early **preflight** that routes the sites we
cannot fill (DataDome, visible reCAPTCHA v2, account walls) to "needs you / alert" with a deep link before a browser opens.
Honest ceiling: ~30-40% of discovered jobs can finish with no human, ~25-35% are "fill and wait", the rest alert-only. The product
promise is "98% found, ranked, prepared and queued", never "98% submitted unattended". Never bypass CAPTCHAs, never log in to
LinkedIn/Indeed/Naukri/Glassdoor/Instahyre/Wellfound/Cutshort, never fetch those sites, never submit anything in tests.
`models.APP_STATUSES` now includes `"UNCONFIRMED"` (form submitted but no confirmation page detected: do not claim success).

## Round 3a (sources agent + apply agent, run in parallel; disjoint files)

### Sources agent: `src/jobwatch/sources/**`, `tests/sources/**`, `docs/SOURCES.md`, `scripts/**`
```python
# sources/__init__.py additions
def resolve_lead(text: str, *, location: str = "") -> list[Job]
    # `text` is one lead: "Senior Backend Engineer at Acme Corp", "Acme Corp - Software Engineer", a bare company name, or a job URL.
    # URL on a supported ATS (greenhouse/lever/ashby/workable/recruitee/smartrecruiters/rippling/workday...) -> that exact job via the
    # source's fetch (use detect/parse existing helpers). URL on an off-limits site (linkedin, indeed, naukri, glassdoor, instahyre,
    # wellfound, cutshort) is NEVER fetched: return [] and let the caller explain. Title+company -> probe company-name slug variants
    # (lowercase, hyphen/underscore/no-space, drop Inc/Ltd/Pvt/Technologies suffixes, ...) against Greenhouse, Lever, Ashby, Workable,
    # Recruitee (public GET APIs, 404 means no such board), then fuzzy-match the title (token overlap) and return the best postings
    # (<= 5), each a normal Job with apply_url. Polite: <= 12 probes per lead, shared per-host spacing from net.py, 8 s timeout.
def resolve_company(name: str) -> list[Company]      # all boards found for a company name (for bulk import)
def parse_leads(blob: str) -> list[str]             # split pasted text into leads (lines/bullets/urls), de-noise, cap at 200
```
Also: (1) set `INFO.applyable = True` for `ats_lever`, `ats_workable`, `ats_recruitee` (the apply agent ships their adapters in the same round); `APPLYABLE`
must then be ("greenhouse", "ashby", "lever", "workable", "recruitee") - update the existing tests; (2) new feed `feed_arbeitnow.py`
(keyless, `www.arbeitnow.com/api/job-board-api`, paginated, mostly Europe/remote; credit/link-back preserved in the job url);
(3) (superseded: the optional keyed Adzuna feed was removed; no feed needs a key and `fetch_market_feeds(profile, on_error=None)`
takes no settings); (4) Remotive
stays rate-limited (<= 4 calls/day, attribution); (5) keep every fixture neutral and recorded from real response SHAPES with
fake names; (6) `docs/SOURCES.md`: add the "rejected/not built" table from the research (search engines, Indian portals, ...) with reasons.
Tests: URL parsing, slug variants, 404-vs-200 probing with mocked net, fuzzy title match, off-limits URL never fetched, parse_leads, new feeds with fixtures.

### Apply agent: `src/jobwatch/apply/**`, `tests/apply/**`
Read `forms.py`, `resolver.py`, `runner.py`, `answers.py` and the existing fixtures first; keep every existing behaviour and test.
1. **Adapters** for Lever (`jobs.lever.co/<site>/<id>/apply`: static form: name, email, phone, org, `urls[...]`, `cards[uuid][fieldN]` custom
   questions, file input `resume`, hCaptcha element), Workable (`GET https://apply.workable.com/api/v1/jobs/<shortcode>/form` returns the
   field list as JSON incl. required/type/limits; Cloudflare Turnstile flag) and Recruitee (`GET https://<co>.recruitee.com/api/offers/`
   returns `open_questions`, `options_cv`, `options_phone`, `options_cover_letter`; hCaptcha flag). Read real public examples with GET only
   (never POST) to record small NEUTRAL fixtures; map each field into the existing `Question` model so the existing resolver/answer bank
   works unchanged; extend `read_form`, `apply_url`, `APPLY_SOURCES`, and the runner's browser fill paths (selectors from what you observed).
2. **Preflight** `preflight(job, plan_or_none=None) -> (verdict, reason)` with verdict `"auto" | "assist" | "alert"`: `alert` for sources/hosts we
   cannot fill (SmartRecruiters apply UI / DataDome, Workday, iCIMS, Taleo, SuccessFactors, Keka, Darwinbox), `assist` when the form needs a
   human regardless (visible reCAPTCHA v2 checkbox as on JazzHR/Freshteam-style forms, an essay question, an unanswerable required question),
   `auto` otherwise. Runs BEFORE any browser opens; `run_apply` uses it and returns NEEDS_HUMAN/SKIPPED with the deep link and a precise reason.
3. **Invisible-captcha etiquette**: hCaptcha/Turnstile/reCAPTCHA that are merely present (invisible/passive) must not block automation; a
   challenge that actually appears (visible widget/iframe, "verify you are human") must stop and wait for the human, with a clear message and
   a timeout. Never solve or bypass. Keep the existing emailed security-code handling.
4. **Success verification**: after a submit click, only return `SUBMITTED` when the page URL/text matches confirmation patterns (per ATS +
   generic "thank you / application received / submitted"); otherwise return `UNCONFIRMED` with a note and screenshot. Add `verify_submitted(page_text, url, source) -> bool` as a pure, tested function.
5. **Answer-bank improvements** (no AI): richer deterministic rules for common required questions seen on real forms (work authorisation,
   sponsorship, notice period, expected pay, relocation, onsite, referral/how-heard, prior employment at the company, links, consent
   acknowledgements only when `consent` is on, EEO -> decline-to-self-identify); learned rules from human answers stay as they are;
   report which required-question categories remain unanswerable. Free-text essays are never invented.
6. Everything unit-tested with fixtures and the strict fake Playwright already in `tests/apply/`; real-browser tests remain gated by `JOBWATCH_BROWSER=1`.

## Round 3b (after 3a; engine agent then web agent)
* **Engine**: `apply_order_key(row)` = best fit score first, then the newest posting (the earlier `apply_rank` was removed); used by
  `start_initial_apply` and by the auto-apply of newly found jobs. Per-company cooldown (default 1
  application per company per 7 days, setting `company_cooldown_days`), de-duplication of the same job across boards (company +
  normalised title + location), randomised gaps between applications (setting `apply_gap_seconds`, default 20-60 s), daily cap.
  Preflight verdict stored per job; `alert` verdicts raise a loud "apply now" alert with the deep link, `assist` goes to Needs you
  with the reason (captcha / code / essay / unknown question). `journey()["apply"]` and a new `engine.apply_stats(store)` report
  {auto_submitted, filled_waiting, needs_you, alert_only, unconfirmed}. Lead ingestion: `engine.add_leads(store, profile, blob)` uses
  `sources.parse_leads/resolve_lead`, stores the found jobs (scored, tier-aware) and returns per-lead results.
* **Web**: "Add leads" box on Dashboard/Jobs (paste links or "Title at Company" lines from alert emails; explains why LinkedIn/Indeed
  pages are never fetched), bulk company import on Companies, Settings for pacing,
  Needs-you reasons, "how much did jobwatch do by itself" stats card with the honest split.

## Round 3b interface (binding; engine agent implements, web agent consumes)
Facts from 3a: `apply.runner.preflight(job, plan_or_none=None) -> ("auto"|"assist"|"alert", reason)` (pure); `run_apply` already
returns SKIPPED+deep link for `alert`; new status `UNCONFIRMED`; NEEDS_HUMAN notes look like `missing: <labels> [<categories>]`;
`sources.resolve_lead(text) -> list[Job]`, `sources.resolve_company(name) -> list[Company]`, `sources.parse_leads(blob)`,
`sources.off_limits_site(text) -> str`; `fetch_market_feeds(profile, on_error=None)`.
```python
# engine.py (engine agent)
def apply_order_key(row: dict) -> tuple
    # ascending sort key: (-score, -posting time (first_seen when unknown), id). Used by start_initial_apply and by every auto-apply
    # queueing decision.
def add_leads(store, profile, blob: str) -> list[dict]
    # one dict per lead from sources.parse_leads(blob): {"lead": str, "status": "found"|"not_found"|"off_limits"|"error",
    #  "site": str ("LinkedIn"... when off_limits), "message": str (plain sentence for the user),
    #  "jobs": [{"id": int, "title": str, "company": str, "url": str, "tier": str, "score": int, "verdict": "auto|assist|alert|"}]}
    # Found jobs are stored via the normal ingest path (scored, domains, dedupe) with source/token of their ATS, state "new", and NO
    # baseline silencing (the user asked for them). Never raises; one bad lead does not stop the rest. Never fetches off-limits sites.
def import_companies(store, blob: str) -> list[dict]
    # bulk watchlist import: one dict per name: {"name", "status": "added"|"exists"|"not_found", "boards": ["greenhouse:acme", ...]}
    # using sources.resolve_company; adds Company(tier="watch").
def apply_stats(store) -> dict
    # {"auto_submitted": n, "filled_waiting": n, "needs_you": n, "alert_only": n, "unconfirmed": n, "total": n}
    # from applications rows + per-job apply verdicts (alert_only counts strong/stretch jobs whose verdict is "alert" and that have no
    # application row). journey()["apply"] additionally carries this dict under "stats".
def get_pacing(store) -> dict        # {"company_cooldown_days": 7, "apply_gap_min": 20, "apply_gap_max": 60, "max_apply_per_day": int}
def save_pacing(store, profile, *, company_cooldown_days=None, apply_gap_min=None, apply_gap_max=None, max_apply_per_day=None) -> dict
    # validates (0..60 days, 0..600 s, min<=max, 0..200/day (models.MAX_APPLY_PER_DAY)), persists in store settings (+ profile.max_apply_per_day), returns the new dict
```
Engine behaviour: store the preflight verdict and reason per job in new jobs columns `apply_verdict`, `apply_reason` (schema v3 with a
backward-compatible migration; rows expose both; `list_jobs(verdict="alert")` filter); compute verdicts at ingest for strong/stretch jobs
using `preflight(job)` and refine with `preflight(job, plan)` after a form is read. Auto-queueing (`start_initial_apply` and new-job
auto-apply) skips `alert` verdicts, skips companies applied within `company_cooldown_days`, skips duplicates of the same job on
another board (company + normalised title + location), orders by `apply_order_key`, and spaces runs with a random gap in
[apply_gap_min, apply_gap_max] seconds (use an injectable sleep/rng so tests are instant). `alert` verdict + tier strong raises the
loud "apply now" alert with the deep link; `UNCONFIRMED` raises a soft "check this application" alert and is counted in stats;
`NEEDS_HUMAN` alerts include the categories.

```text
# web agent routes (all POST need CSRF; GET pages are no-store)
POST /leads/add            field "leads" (textarea) -> engine.add_leads; renders/flash results; per-lead messages shown verbatim (escaped);
                           off-limits message explains: that site is never fetched; paste "Title at Company" or the employer's own link.
POST /companies/import     field "names" -> engine.import_companies; shows per-name result
POST /settings/pacing      fields company_cooldown_days, apply_gap_min, apply_gap_max, max_apply_per_day -> engine.save_pacing
```
UI: Dashboard and Jobs get an "Add leads" box; Companies gets "Import many"; Settings gets a Pacing section; Needs you groups
by category (captcha, code, essay, unknown question, other) with the reason text; Jobs cards show an apply-verdict badge
(Auto / You click Submit / Apply yourself) with the reason as title text, `verdict` filter; Applications page shows UNCONFIRMED with
"check the confirmation email or the employer's page"; a stats card ("what jobwatch did by itself") on Dashboard and /start using
`apply_stats`, with the honest split and no inflated wording.

## Auto mode: parallel unattended applying (engine + apply runner)
Auto mode starts applying as soon as it is enabled (the web layer calls `kick_auto_apply` on profile save), after every market
sweep and at the end of every watch cycle. Order everywhere: best fit score first, then the newest posting time (first_seen when
unknown) (`engine.apply_order_key`); a job found later is placed by that order among the waiting ones, so a new 98 starts before a
waiting 87. Only strong jobs scoring at least `profile.auto_min_score` (default 70, 40-100) are ever auto-applied ("new fitting jobs today" means new STRONG fits; stretch never). Submit is clicked only
when every required question is answered and filled, never on a CAPTCHA.
```python
# engine.py
def kick_auto_apply(store, profile=None, *, reason: str = "", wait: float | None = 2.0, limit: int | None = None) -> dict
    # -> {"queued": int, "reason": str, "started": bool}. Off -> refused (started False); checklist incomplete -> refused with the
    # missing items; Review -> queues to the visible assist lane (like start_initial_apply); Auto -> queues the best eligible waiting
    # strong jobs (apply_candidates with a LIMIT, alert verdicts / company cooldown / cross-board duplicates skipped) best fit first
    # on the unattended lane, up to AUTO_QUEUE_CAP in flight, and nothing while Needs you holds NEEDS_QUEUE_CAP jobs; an "assist" verdict is recorded NEEDS_HUMAN at once without a worker. Bounded retry: a job whose
    # latest result is ERROR / NO_BROWSER is queued again at most APPLY_RETRIES (2) more times, RETRY_BACKOFF_S (10 min) apart;
    # NEEDS_HUMAN and SKIPPED never. Runs in a background thread and waits at most `wait` s (None = inline); started True = the
    # queueing pass ran or is still running. Lock-protected, idempotent, sets "initial_apply_started" when it queued anything.
def refill_queue(store, lane) -> dict  # the queue calls this when a lane ran dry: Auto refills unattended, Review refills assist
def start_initial_apply(store, profile, *, limit=None) -> dict   # Start button: kick_auto_apply inline -> {"queued", "reason"}
# settings (get_pacing / save_pacing keywords; older callers that only send the first four keep working)
#   apply_workers 1..6 (default 3): unattended applications at the same time
#   apply_headless 0/1 (default 1): unattended runs use a headless browser
#   strict_captcha 0/1 (default 0): 1 = never auto-submit a form that embeds ANY CAPTCHA, even an invisible one;
#                                   0 = an invisible/score-based CAPTCHA that never shows a challenge does not block, a visible one always does
#   apply_job_timeout_s 30..3600 (default 300): one application running longer is stopped; out-of-range values are clamped
# journey()["apply"] adds "applying_now", "waiting", "parallel"; apply_stats() adds "applying_now", "waiting" (not in "total").

# applyqueue.py (re-exported as engine.APPLY / engine.ApplyWorker)
APPLY.submit(store, job_id, *, auto_submit=False, extra_rules=None, origin="ui") -> bool
    # origin "auto" + auto_submit -> UNATTENDED lane: pool of apply_workers threads, a heap on apply_order_key (best fit
    # first). Everything else -> ASSIST lane: one visible browser, FIFO, waits for the human. The two lanes never wait for each
    # other. Random gap apply_gap_min..max per thread between its consecutive automatic applications.
    # Auto-refill: whenever a slot frees (a job ends) or request_refill(store) is called (dismiss / applied by hand), one
    # background pass calls engine.refill_queue.
    # Watchdog: each unattended job runs in its own thread; past JOB_TIMEOUT_S (setting apply_job_timeout_s, 30..3600, default
    # 300) it is recorded ERROR (so the bounded retry may pick it up), its slot goes to the next job, and its stop flag is set:
    # run_apply(should_stop=...) closes the browser at the next step or wait. The job is not queued again until its thread ended.
APPLY.status() -> {"current", "detail", "queued", "running", "workers": [{"lane", "worker", "job_id", "label", "since", "detail",
                   "vendor", "resume_at" (only while pausing between applications)}],
                   "lanes": {"unattended": {"running", "queued", "threads", "max_threads", "refilling", "cap", "hold"},
                             "assist": {"running", "queued"}}}
APPLY.live_ids() -> set[int]; APPLY.lane_load(lane) -> int; APPLY.release_orphans(store, older_than_s) -> list[int];
APPLY.request_refill(store)

## Extension routing (ext/health.py, engine.py)
* Settings keys: `ext_seen_at` (epoch seconds of the last authenticated request: pair, ping or next; written at most every 30 s, a
  changed phase at once), `ext_beat` (`{phase, host, job}` of the last ping), `ext_beat_since` (when that beat last changed),
  `ext_grace_until` (set at the start of jobwatch:
  the extension has `SILENT_S` to show up), `ext_routing` (default on; false keeps automatic jobs on the server's browser),
  `ext_queue` (job ids), `ext_need_access` (`{host: epoch seconds}`: sites the extension parked a job for because it has no access
  there yet; names from the `hosts` list of a `needs_human` result, at most 3, each a plain DNS name (`ext.queue._DNS_NAME`, `www.`
  dropped); an entry is cleared by a ping with phase `running` on that host or an `opened` result for a job on it, and dropped after
  `NEED_ACCESS_S` = 24 h; at most 100 kept).
* `engine.ext_route(store, row)` -> `"ext"` (paired, `ext_routing` on, the job's page passes `ext.queue.site_url` and is not
  off-limits, and `ext_seen_at` is within `EXT_SILENT_S` = 300 s or the start grace is running), `"silent"` (same, but the extension
  has not been heard for longer, or `ext.health.stalled` says it is paused, or has reported "permission" for `STUCK_S` = 180 s) or `""` (not paired, routing off, a site the extension may not take, or a job whose
  page host is in `ext_need_access`). `engine._send` uses it:
  `"ext"` -> `ext.queue.add` and `set_application(QUEUED, "waiting for the extension")` (not when the daily cap, counting what
  waits in the queue, is used up); `"silent"` -> the server runner, or NEEDS_HUMAN "the browser extension has not responded: open
  Edge" (or "...is paused: clear Pause in its popup" / "...is waiting for site access: click Allow in its popup") when `browser_missing()`; `""` -> the server runner as before, except a job on an `ext_need_access` site of the paired extension when
  `browser_missing()`: NEEDS_HUMAN "the browser extension has no access to this job's site yet: click Allow in its popup, then press Send
  to extension on the job". Jobs in the extension queue count in `_room`,
  `_remaining_today`, `apply_stats` and `journey` (`waiting`), and in `queuesets` (a QUEUED row with a queue entry is Queued, one
  whose entry is gone is Stalled and released by `recover_interrupted`).
* `engine.reroute_ext_jobs(store, wait=True)` (scheduler tick every 60 s, every queueing pass, start, revoke and switching routing off)
  takes QUEUED jobs out of the extension queue once `ext_route` is no longer `"ext"` and sends them again through `_send`. Jobs
  you sent yourself (latest row not QUEUED) stay, and so do the job a beat heard within `WAITING_S` names with phase `running` or
  `permission` (`ext.health.working_job`) and any job whose lease is live (`ext.guard.leased`): the extension is filling it. `engine.ext_refill(store)` asks for a queueing pass (`kick_auto_apply`) when a
  routed job reaches a final or filled stage, at most once per 60 s. `engine.apply_tick(store)` (the scheduler's minute tick, which
  also runs while a long watch cycle or market sweep is going) asks for one too while applying is on and today's cap is not used up,
  so a lane that ran dry fills again without waiting for the next cycle.
* A routed job never holds the helper: the extension hands a job that needs a click on Allow straight back (`needs_human`, "Needs
  site access for <host>: click Allow in the helper's popup or side panel to run it again, or press Send to extension on the job", with
  `hosts`, the site names), keeps it in its own list (`chrome.storage.local`, so it survives a browser restart; the newest
  `PARKED_MAX` = 50) and starts the next job; the click on Allow runs the kept jobs again (they are NEEDS_HUMAN, so they are filled and
  left in Needs you for you to submit, see the plan rule below), and
  `ext.outcome.record` starts a fresh stage memory when a job that ended (`needs_human` / `failed`) reports `opened` again. In Auto
  mode the `filled` stage of a run is only logged (`record(auto=True)`): the job stays QUEUED, outside the daily cap, until the
  run ends in a submit or in Needs you; in Review mode it is the FILLED row and counts. A final result gives the job's lease back.
  A queued job whose page the extension cannot open (`ext.queue.site_url`) leaves the queue and waits in Needs you.
* `engine.ext_health(store)` -> `{"state", "text", "banner"}`: `unpaired` "Not paired", `permission` "Extension needs site access for
  <host>: click Allow in its popup or side panel", `filling` "Extension is filling <host>", `paused`, `waiting` "Waiting for the
  extension: open your browser" (queue not empty, nothing heard for 90 s), `quiet` "Extension last seen N min ago", `unseen`, `ok`
  "Extension connected". `banner` is true for the states shown at the top of Applications, Needs you and the dashboard; the
  QUEUED row of a routed job carries the text as its note while it is a banner state.
* `POST /settings/extension/routing` (`enabled` = 1 or 0).

## Apply queue model (queuesets.py, applyqueue.py, engine.py)
* **One set of numbers.** `queuesets.queue_sets(store, live=None) -> QueueSets`, built from `Store.latest_applications()` (the latest
  application row of every job joined with the job's state) and `ApplyWorker.live_ids()`. Needs you = latest row NEEDS_HUMAN and the job
  not dismissed / applied by hand (jobs waiting on a resume suggestion or handed to the extension stay in), best fit first. Queued =
  latest row QUEUED and live in this process. Stalled = latest row QUEUED but not live (listed as "Stalled", never counted as Queued).
  The nav badge, `/api/status` `counts` (`needs_you`, `queued`, `running`), the Applications chips AND list (same snapshot: a chip's
  number is the list's length), the Needs you page, the dashboard strip, Queues and funnel, `engine.queue_status`, `apply_stats` and
  `journey` all read it. A NEEDS_HUMAN row of a dismissed or hand-applied job is shown nowhere in the tracker.
* **Order.** Best fit score first, then the newest posting (first_seen when unknown), then id, in SQL (`apply_candidates`,
  `score DESC, sort_date DESC, id DESC`) and in `engine.apply_order_key`. The per-company cooldown goes to the best-scoring role of a
  company in a queueing pass. `Profile.auto_min_score` (default 70, 40-100; strong fits start at 70) is the lowest score applied to
  automatically (`_may_auto_apply`, `apply_candidates(min_score=)`, the retry path).
* **Sizes.** `AUTO_QUEUE_CAP = 50`: jobs waiting or running in the unattended lane (Review mode is also held to the daily cap, because
  its forms open one at a time in your browser). `NEEDS_QUEUE_CAP = 50`: at that many jobs in Needs you nothing more is queued. The
  daily cap is checked when a worker is about to take a job: over it the rows stay QUEUED and resume after midnight
  (`lanes.unattended.hold`). A worker looks `LOOKAHEAD` entries deep for a job whose form vendor has fewer than `VENDOR_LIMIT` (2)
  running. A slot freeing, a dismiss or "I applied" asks for a refill pass.
* **Not interested.** `jobs.state = 'dismissed'` is the flag (shown as "Not interested"); `Store.reject_job(id, reason)` saves the state
  to come back to (`dismissed_from`) and the reason (`dismiss_reason`: wrong_role, wrong_location, wrong_seniority, company, other)
  and appends a NOT_INTERESTED application row when the latest row is not final (SUBMITTED, UNCONFIRMED, NOT_INTERESTED), so the job
  leaves Needs you, Queued and Stalled; `restore_job(id)` undoes exactly that. While a job is dismissed `set_application` writes only
  final rows (a late worker cannot bring it back). Routes: `POST /job/<id>/not-interested` (reason, company=1) then
  `.../not-interested/undo`; `/dismissed` is an alias. The route rejects, takes the job out of the extension queue, calls
  `ApplyWorker.cancel(id)` (a waiting job is dropped, a running one gets its stop Event, so the runner closes its browser before
  Submit and the worker moves on) and asks for a refill. `submit` refuses a dismissed job and `_do` skips one. company=1 also adds the
  normalised name to setting `suppressed_companies` (`_Pacer.why_not` answers "suppressed"; listed in Settings with Remove) and rejects
  the company's other QUEUED / NEEDS_HUMAN jobs in the same transaction. The Applications "All" list and count leave NOT_INTERESTED
  out; it has its own chip. The flash carries an Undo form (`.flash__undo`) that enhance.js turns into a toast button.
* **Recovery.** `engine.recover_interrupted(store, older_than_s)` turns QUEUED rows nothing works on into ERROR "not started: jobwatch
  was closed or restarted" (so the bounded retry may queue them again); at startup with 0 s, at the top of every queueing pass with
  `ORPHAN_GRACE_S` (15 min); `--once` does not (`RECOVER_ORPHANS`). `cli.py` calls `APPLY.stop()` on exit. The extension's own queue is
  not touched, and a QUEUED row whose job waits in it is not an orphan.
* **Status line.** `engine.queue_blockers(store, profile=None) -> {"code", "text", "resume_at"?} | None`: applying off, checklist
  incomplete, no browser, daily cap reached (with the resume time), Needs you full, pacing until HH:MM, waiting for the extension,
  else the last queueing pass (settings key `last_kick`). Shown on Needs you and the dashboard Queues.
* **Needs you page.** Ten to a page (`page`, `category` query), form plans only for the rows shown; below them "Apply yourself":
  `Store.alert_jobs(limit=50)` = strong jobs with verdict "alert", no application row, state new / seen / saved, best fit first, each
  with a link (`engine._deep_link`). Nothing is written for them and they are not in the badge or the caps.
* **Fit labels.** Strong-tier scores read Excellent fit (90+), Strong fit (80-89), Good fit (70-79); stretch (40-69) stays Stretch,
  "not applied automatically".

# apply/runner.py
def run_apply(job, answers, *, auto_submit=False, on_event=..., headless=False, unattended=False, strict_captcha=False,
              should_stop=None)
    # unattended: never waits for a human; per-run throwaway browser profile (deleted afterwards, also on errors; the shared
    # persistent profile can only be open in one browser at a time); preflight "assist" -> NEEDS_HUMAN without opening a browser;
    # CAPTCHA / human-verification page, emailed security code step (also after our Submit click: stop, no retry, no second
    # click), or any unfilled field -> NEEDS_HUMAN at once. No mode ever clicks or solves a CAPTCHA widget.
    # NEEDS_HUMAN notes: "missing: <what> [<category>]" (captcha | code | unfilled field | needs review | question categories).
    # should_stop: () -> bool, checked between steps and in every wait loop; True -> browser closed, ("ERROR", STOPPED_NOTE);
    # after our own Submit click -> UNCONFIRMED (never ERROR, which would be retried). Default None: unchanged behaviour.
```
The human finishes NEEDS_HUMAN jobs through the existing assist flow (job page / Needs you), which runs in the assist lane.

## Discovery (engine + discovery/)
Finds new postings on employers' own job sites through search: link-outs the user opens in their own browser, pasted search
results, and links the browser extension sends. Nothing needs an account or an API key, and jobwatch never fetches a search
engine's result pages itself. Every candidate link is resolved on the employer's ATS
(`sources.resolve_lead`; a dead link falls back to `discovery.find_careers_postings` by company + title), so only real
postings with their exact posted time are stored; raw hits and snippets are never persisted. Off-limits sites are never fetched.
```python
# discovery/ (pure helpers, no engine imports): query.build_queries / WINDOWS / ATS_DOMAINS / DEFAULT_ATS, links.link_outs,
#   extract.parse_pasted / extract, careers.find_careers_postings,
#   pipeline.discover -> DiscoveryResult(jobs, dead, resolved, skipped, notes, age_unknown)
# engine.py
def discovery_status(store) -> dict   # {window, ats}
def save_discovery(store, *, window="week", ats=None) -> str   # flash sentence; unknown window / ATS keys ignored with a note
def discovery_links(store, profile=None, *, window=None, ats=None, engines=None) -> list   # [{label, engine, ats_key, window, url}]
def discover_text(store, profile, text, *, resolve=None, careers=None) -> dict   # {jobs, new, dead: [{url, company, title}],
                                      #  notes, age_unknown}; never raises
# settings: discovery_window (default "week"), discovery_ats (list; [] = DEFAULT_ATS), discovery_max_age_hours (optional).
#   Removed with the search API: discovery_enabled, brave_api_key, discovery_budget, discovery_last, discovery_watch_at (deleted
#   from the store when it opens; db.RETIRED_SETTINGS, together with adzuna_app_id / adzuna_app_key)
```
Discovered jobs go through the lead path (`_store_lead_jobs`: scored, never a silent baseline, their boards still baseline on
the first real scan), then alert and are cleared for auto-apply like any new job (`_may_auto_apply`, `_queue_auto`, best fit
first). Sweeps and watch cycles do not search by themselves. `CycleResult.discovered` counts the new jobs (also in `new`). `add_leads` keeps its signature
and shape; a "Title at company.domain" lead nothing resolved tries that domain's careers pages.

## Duplicates, unusual titles, resume suggestions (engine)
Every ingest group (`_ingest`, `_store_lead_jobs`) runs `dedupe.dedupe_jobs(unseen, ctx.ident)` before scoring; `ctx.ident` is
`Store.identity_index()` built once per cycle and extended with `dedupe.index_rows` of each stored group. Only `kept` jobs are
scored and stored; `merged` upgrades go through `Store.upgrade_job` (a longer description re-scores the row); a dropped lead
reports the stored job. Boards are ingested before feeds, so a feed copy folds into the ATS row. `CycleResult.duplicates`
counts unseen postings recognised as stored (never in `new`), summary "N duplicates merged". A dedupe error keeps the group.
Unusual titles (`matching.title_signal == "unknown"`, fit needs a description) are fetched from their own budget
(`UNUSUAL_DESC_BUDGET` 40, setting `unusual_desc_budget` 0..200), also on a first scan; a market sweep spends the rest on stored
rows still waiting (`Store.unusual_pending`, newest first). A stored row re-scored into strong/stretch alerts once (state new,
no application) and goes through `_may_auto_apply` / `_queue_auto`.
```python
def unusual_status(store) -> dict             # {"pending": int, "fetched_last_sweep": int}; never raises
def resume_suggestions(store) -> dict         # {"has_resume": bool, "items": [{key, label, value_preview (<= 60 chars),
                                              #   confidence, evidence, needs_confirmation}]}; resume_infer.pending_suggestions
def accept_resume_suggestions(store, keys: list) -> str   # applies only those keys (never over a set value), saves answers,
                                              # returns a flash sentence without values; unknown keys noted; never raises
# db.py: Store.unusual_pending(limit=None) -> list[dict], Store.count_unusual_pending() -> int
```
The resume location (`ResumeFacts.city`, `region`, `postal_code`, `country`; answers keys `city`, `region`, `postal_code`,
`country`, labelled "City", "State or region", "Postal code", "Country") is the candidate's own: a labelled line ("Location:",
"Address:", "Current location:", "Based in", "Currently in"; confidence 0.8), else the header block before the first heading
(0.75), else a contact line, a Contact or Personal details section or the last lines (0.7). A place inside an experience,
education or project entry (a dated line, a title "at" a company, a school) is used only when it is the only place in the resume,
at 0.4 (shown as "Low"). Two different places at the chosen level give nothing; a different place elsewhere lowers it to 0.6. A
state code becomes the state's name from the USPS, Canada Post, Australian and ISO 3166-2:IN tables, narrowed by the stated
country, the postal code and the city table (US and Canadian codes win a tie). The country comes only from the text, a verified
state, a Canadian or UK postcode, or the city table (inferred: 0.05 lower), never from a phone prefix or an employer. Every
location suggestion stays under the fill threshold, so it waits for the user's OK; when the resume place disagrees with a city,
region, postal code or country the user typed, none of its parts is suggested.

## Extension API (web/routes/ext.py + ext/)
`/api/ext/*` is JSON only, bearer token (`ext.pairing`: one-time code -> token, pinned `chrome-extension://` Origin), no
cookies or CSRF token, rate limited (`ext.guard.State`). Endpoints: `POST pair`, `GET ping` (optional query `phase` =
`idle|permission|running|paused`, `host` = a lower-case DNS name, `job` = a job number: the heartbeat; any value that is not one of
those is a 400 and records nothing; a ping naming a job in the queue renews its lease), `GET next` (long poll on the
extension queue `ext.queue`, leased per job for `guard.LEASE_S` = 120 s: four 30 s heartbeats; the queue holds the jobs you sent
and the ones routed by `engine._send`), `POST plan` (`ext.plan.build`: page fields -> fills with the same resolver
rules), `GET resume` (`ext.files`), `POST result` (`ext.outcome.record`: stages only move forward), `POST harvest`
(`ext.outcome.harvest`: result-page links -> `engine.add_leads`), `POST learn` (`ext.learn.candidates`: answers the user typed
into a handed-back form -> `answers.pending_rules`). A pending rule is `{match, answer, kind, options, label, company, learned}`;
it becomes a saved rule only through `POST /needs-you/learned/<i>/approve`, and a saved rule with `options` matches only a
question offering exactly those choices (`answers.option_key`). `resolver.learn_block` lists what is never learned (demographics,
work authorisation, pay, consent, identity numbers, employer relationships, essays, self-ratings, questions naming the employer).
Off-limits hosts are never offered or harvested.
A `POST plan` field is `{ref, label, kind, type, required, options: [{value, text}], accept, multiple, signals}` with `signals` =
`{label, aria, placeholder, name, id, autocomplete, legend, section, automation}` (strings; `automation` is the value of the first
present `data-automation-id` / `data-qa` / `data-testid` / `data-test` / `data-field`, at most 80 characters). Only
`autocomplete` and `automation` reach the resolver, as `Question.hints`: a hint answers a field the label rules do not recognise
(HTML Standard autofill names name, given-name, family-name, email, tel, tel-national, organization, organization-title,
address-level1, address-level2, postal-code, country, country-name, url, and the Lever `data-qa` ids name-input, email-input, phone-input, org-input;
billing/shipping and private tokens are ignored), and a hint that disagrees with the label or the other hint means
no answer. Saved rules, demographic, consent, legal and pay rules always come first; hints are never part of a learned rule.
The extension sends at most 300 options per field, each option `text` cut to 120 characters (a combobox option keeps its full
text as `value`), and halves the longest lists until the field list is under 200 KB; a field whose list was cut carries the
optional key `truncated: true` (absent otherwise), meaning the wanted answer may be missing from `options`.
A `POST plan` fill is `{ref, action, value, option_value, source, confidence}`. A text fill answered with the profile city also
carries the optional key `context: {city, country, region?}` (from the profile; absent unless city and country are set; `region`,
the profile state or region, only when set). The extension uses it only when a location type-ahead offers several suggestions
for that city: it keeps those whose first comma part is the city and whose other parts name the country (the name groups of
`extension/src/shared/options.js` apply, so "United States" matches "USA"); when several are still left and `region` is set, it
keeps those whose other parts name the region, by name or by its state code (USPS, Canada Post, Australian and ISO 3166-2:IN
codes, so "IL" matches "Illinois"). More than one left means no pick: "More than one place matches your city: add your state or
region to your answers." without a region, "More than one place matches your city and region." with one. Never the first one.

## Failure reasons and fill coverage (ext/reasons.py)
Every apply attempt that ends is counted so the user can see which fixes would raise the share jobwatch completes on its own.
Sources: the extension (`ext.outcome.record`, on the final stages needs_human, failed and submitted; the plan endpoint feeds
`reasons.Observed` per job in `State.observed`, reset by `opened`, and the result may carry `detail: {filled, unconfirmed}` as
counts only) and the server runner (`applyqueue.ApplyWorker._do`, `engine._send`, the watchdog; `reasons.run_attempt`). A hand
finish after a hand-off, a repeated report and the intermediate `filled` stage add no row. Recording never raises.

Table `apply_attempts` (schema v5, `CREATE IF NOT EXISTS`, so older databases gain it on open; newest 5000 rows kept):
`id, job_id (FK jobs, cascade), time (local ISO), via (extension|server), vendor, completed (1 only for a confirmed submit by
jobwatch itself), reasons (JSON list of codes), questions (JSON list), req_done, req_total, all_done, all_total`.
`Store.add_attempt(job_id, via, vendor, completed, reasons, questions, req_done, req_total, all_done, all_total)` and
`Store.attempts_since(iso) -> list[dict]` (newest first, `reasons` and `questions` as lists). `vendor` is the ATS of the page URL
(`dedupe.ats_triple`), else the job's source, else `other`. No profile value, answer or page text is stored; `questions` holds
the label of a required question only when its reason is `missing_required:unknown question`, whitespace folded and cut to 120
characters (at most 20 per attempt).

Reason codes (closed set; `reasons.is_code`): `missing_required:<category>` where the category is the resolver's
`Plan.categories` key without its parenthetical (for example `essay / free text`, `consent box`, `profile answer missing: yoe`,
`unknown question`), `captcha`, `emailed_code`, `review_mode` (only when nothing else stopped the run), `unconfirmed_fill`,
`no_matching_option`, `file_missing`, `off_limits_site`, `site_not_automated` (alert or assist-only site), `no_form_found`,
`no_submit_button`, `no_confirmation`, `timeout`, `no_browser`, `other`. A clean unattended finish has no codes.

Coverage per attempt: required fields answered / required fields, and all fields answered / all fields. Extension: from the plan's
fills and missing per field ref (all-fields uses the extension's own `detail.filled` when it reports one). Server: from the
resolver `Plan` (fills, missing, questions). The page average is the mean of per-attempt ratios over attempts that had at least
one such field.

UI: Needs you (`views/needs.py`, `why_section`, id `needs-why`, CSS `pages/needs.css`) shows "Why forms need you" for the last
30 days: attempts tried and finished without the user, average required-field and all-field coverage, top reasons with counts,
the per-site split (tried, finished, most common reason) and the most frequent unrecognised questions, with an empty state.
`reasons.summarize(rows)` builds the aggregate; the route passes it as `NeedsVM.why`.

## Optional answers and the rules that use them (apply/answers.py, apply/places.py, apply/resolver.py, apply/pay.py, apply/workauth.py)
Answers keys (strings in `answers.json`, empty = "ask me", never guessed; `default_answers()` adds them, so an older file gains
them on load; edited on Profile > Answers below the yes/no answers, saved by `routes/profile.clean_more`, which drops what does
not fit and names it in the flash "Not saved (not recognised): ..."):

| key | label | stored as |
|---|---|---|
| `region` | State, province or region | text, at most 120 characters; autocomplete `address-level1` |
| `postal_code` | ZIP or postal code | `[A-Za-z0-9][A-Za-z0-9 -]{1,11}`; autocomplete `postal-code` |
| `work_authorised_in` | Countries where you may legally work | comma list of country names (`places.country_name`); unknown names dropped |
| `needs_sponsorship_in` | Countries where you would need visa sponsorship | same as above |
| `work_status` | Your work status, country by country | lines `Country: status`, at most 30, one per country; the country is one standard country name (no regions such as Europe), the status is one of `citizen`, `permanent resident`, `work visa`, `student visa with work rights`, `no right to work yet` (aliases `work visa holder`, `no right to work`); stored as `Country: status` with the usual country name; anything else is dropped and named in the flash |
| `available_from` | Earliest start date | `YYYY-MM-DD` |
| `expected_pay_other` | Expected pay in other currencies | lines `CODE amount` (ISO 4217, yearly), at most 10, one per code |
| `min_pay` | Lowest yearly pay you accept | same lines; include the profile country's own currency here (`expected_ctc` carries no code). Saving an expected pay under the minimum for the same currency flashes a warning |
| `field_of_study` | Field of study | text |
| `graduation_month` | Graduation month | `1`..`12` |
| `languages` | Languages you can work in | comma list (business fluent or better), at most 30 items of 80 characters |
| `former_employers` | Companies you have worked for | comma list, current and past, same limits |

`preferred_work_mode` is a list of `remote`, `hybrid`, `onsite` (checkboxes; saved only from the full answers form).
`places.py` (pure data): countries and country groups (`countries_in`, `country_key`, `country_name`, `country_list`), US, Canadian,
Indian and Australian regions (`region_id`), a city table with coordinates (`city_id`, `distance_km`), `mentions(text)` (the places
a label names; `None` when a capitalised name after "in", "near", "of"... is not a known place, or a ", XX" code does not fit the
city), and currencies (`HOME_CURRENCY`, `currencies_in`, `pay_lines`).
Resolver rules (every guard before them is unchanged; any conflict or ambiguity means no answer):
- Location yes/no ("based in X", "reside in X", "within N miles of X", "the X area", "work from our X office"): answered from
  `country`, `region`, `city` only when the profile country is set and the label names exactly one known place. Within N: Yes at
  0.8 N or less, No beyond 1.25 N + 20 km. "In X" for a city: Yes only for the same city, No only beyond 100 km or another country.
  An office in a named place also needs the on-site answer, and the user being there or willing to relocate. Location option lists
  ("I live locally / willing to relocate / ...") pick the matching situation; a country or city list without the user's own
  picks "Other".
- On-site and hybrid: `willing_onsite` and `preferred_work_mode` must agree; fully on-site needs `onsite` among the modes.
- Work authorisation: a named country is answered from `work_status`, `work_authorised_in` and `needs_sponsorship_in` (a country
  in both lists: may work now, needs sponsorship later; in neither and with no status: no answer). The profile country, or a
  question naming none, uses the yes/no answers, which must agree with the rest. Several named countries must all agree. Any
  disagreement between the declared status, the two lists and the yes/no answers gives no answer (reason "your work authorisation
  answers disagree"). Fixed table, declared status -> (authorised to work, needs sponsorship): citizen and permanent resident ->
  (Yes, No); work visa -> (Yes, sponsorship Yes only when the country is also in `needs_sponsorship_in`, else no answer); no right
  to work yet -> (No, Yes); student visa with work rights -> no answer to either (the right depends on hours and employer; only a
  `needs_sponsorship_in` entry answers sponsorship). Option lists worded as statuses ("I am a citizen", "Permanent resident", "I
  require sponsorship") are answered only for a country with a declared status: the one option that, after lowercasing and
  dropping a leading Yes / No, "I am a" and the country's name or demonym, equals one of the fixed wordings of that status
  (`workauth.WORDINGS`; "green card holder" for the United States only); a leading Yes / No must equal the table's answer to the
  question. An option naming another country, no match, or two matches gives no answer; there is no nearest option. Visa types
  (H-1B, TN, Blue Card, OPT...) are never mapped.
- Former employers: "worked for X" is Yes when X is in `former_employers`, `current_company` or the resume's roles (confidence
  0.8 or more); No only when `former_employers` is set or every resume role names its employer; a name that only overlaps ("Acme"
  vs "Acme Labs") gives no answer. "Current employee" uses `current_company` and current resume roles. For the hiring company it
  must agree with `worked_here_before`. Questions about affiliates, subsidiaries, relatives, government or referrals stay human.
- How heard: the saved source, else the hiring company's own careers-site option for "company website" (an option naming another
  body is not it), else "Other" when no option is about that source; a follow-up "if you selected Other" box stays human.
- Pay: only in a currency the user gave (the profile country's currency for `expected_ctc` / `current_ctc`, `expected_pay_other`
  for others, expected pay only); a bare "$" (unless the label names one dollar currency such as USD) or two currencies give
  no answer. Expected pay is the user's own number, or for an option list the one band that holds it (`pay.pick_band`): bands read
  as "$80,000 - $100,000", "80-100k", "100k+", "Up to 60k", "< $60k", "10 - 15 LPA", "8,00,000 - 12,00,000", "1 - 1.5 Cr"; both ends
  inclusive, so a number on the edge of two bands gives no answer, and so do zero holding bands, a European thousands dot
  ("80.000"), a plain number under 1000 without a scale, and any mix of units. Yearly is the default; "per month" is used only
  when the label or the options say so (the number is divided by 12), hourly, weekly and daily never, and a text box labelled
  hourly, monthly or "in lakhs" gets no answer. `min_pay` is a floor per currency: an expected pay under it, or one that is not
  a number it can be compared with, gives no answer, and a job whose posting pay (`job["salary"]`) tops out under the minimum in
  the posting's own currency leaves every expected-pay question to the human (reason "posting maximum is below your minimum
  pay", shown on Needs you); the posting's maximum is never submitted. A posting that names no currency counts only when exactly
  one dollar currency has a minimum; hourly or unreadable postings are ignored. Availability bands map to `notice_days`; a start
  date field uses `available_from` (never a past date).
- Record: `Fill.how` names the declared fact an answer rests on ("profile: your pay 120000 USD in band $100,000 - $149,999",
  "profile: your pay 120000 USD, minimum 100000 USD", "profile: your declared status in Canada: permanent resident"). The
  server runner logs it as "answered 'Question' from ..." beside the "filled" line; the extension plan reports it as source
  `profile`.
- Education: degree options by kind, then by level (an MBA never maps to a Master of Science); `field_of_study`; graduation
  month and year as the label's format (`MM/YYYY`); "School" means university. GPA stays human.
- Languages: a language multiselect picks the listed languages; "do you speak X (at business level)" is Yes for a listed language
  and No only when the question asks for business or professional fluency. A level question stays human.

## Where jobwatch applies (sites.py)
```
# sites.py (pure; nothing is typed by hand except display names, so the table cannot drift from the code)
# SiteRow(key, label, level, how, notes, sources=())   frozen dataclass
# LEVELS = APPLIES "Applies by itself" | FILLS "Fills the form, you submit" | ALERT "Alert only: you apply"
#          | STOPS "Stops for you" | NEVER "Never touched"
# site_levels() -> List[SiteRow]    static: what jobwatch CAN do, ordered by level then label. Derived from:
#   one row per sources.ATS vendor: level from apply.runner.preflight(<posting of that source>) and the source's INFO.applyable
#     (verdict "auto" + applyable -> APPLIES; "assist" (runner.ASSIST_ONLY_SOURCES) -> FILLS; anything else -> ALERT, with the
#     runner._ALERT_SOURCES reason in notes). Feeds (sources.FEEDS) are one grouped ALERT row, leveled the same way.
#   runner-only hard-stop vendors (runner._ALERT_SOURCES keys that are not a source, runner._ALERT_HOSTS rules not already named
#     by a row) -> one ALERT row each
#   NEVER: one row, the unique values of sources._common.OFF_LIMITS ("their terms forbid automation")
#   STOPS: rules rows from the gates that exist: ext.plan CAPTCHA_REASON / CODE_REASON (guarded by ext.reasons codes), the account
#     walls in runner._ALERT_SOURCES, and the resolver's own wording for an essay and a file upload it cannot answer
# for_job(job) -> SiteRow           one job's site: NEVER for a deny-listed link, the vendor's row for its source (ALERT when the
#                                   job's own page is on a hard-stop host), an ALERT row for a source it does not know
# level_counts(rows), summary(rows) -> "4 sites apply by itself, 1 fills and hands off, 17 alert only."
# right_now(mode, browser_missing, ext_health) -> one sentence: the apply mode (off|review|auto), a missing browser and the
#   extension's state (engine.ext_health) read together
# Pages: Settings section #sites ("Where jobwatch applies": right-now line, then the ledger with a text stamp per level),
#   Needs you one-line summary linking to /settings#sites above the queues, job detail line
#   "How jobwatch handles this site: <level>".
# tests/core/test_sites.py fails when APPLY_SOURCES, an `applyable` flag, ASSIST_ONLY_SOURCES, the runner's hard-stop lists or
#   OFF_LIMITS change without the rows following, and checks the extension's deny list and gates against the same lists.
```

## Per-application record (schema v7; owner: core, written by applyqueue, apply/runner, ext/outcome)
What happened to one application, shown on the job detail page under "What happened" and "What was sent". Table
`application_events(id, job_id -> jobs ON DELETE CASCADE, time, via, kind, text, data JSON)`, index `(job_id, id)`, `CREATE IF NOT
EXISTS` (a v6 database gains it on open, nothing is back-filled). The newest 200 rows per job and the newest 20000 overall are kept,
trimmed on every insert. `data` over 40000 characters is replaced by `{"truncated": true}`.
```
Store.add_application_event(job_id, via, kind, text="", data=None)   # ValueError for an unknown job, via or kind; text is cut to 500
Store.application_events(job_id) -> [{id, time, via, kind, text, data}]       # oldest first
via  in server | extension | you
kind in queued started opened filled answer_summary needs_you blocked submitted confirmation unconfirmed failed skipped
        not_interested restored released                                        (record.KINDS)
```
Written automatically: `set_application` adds one event per row it writes (queued, needs_you, filled, submitted, unconfirmed, failed,
skipped, not_interested; an ERROR note starting "not started" is `released`), unless its dismissed-job guard ignores the row (then
nothing is logged). `reject_job` adds not_interested and `restore_job` restored (via you); `reset_stale_queued` adds released.
Written by the paths that hold the data: `started` and `answer_summary` (applyqueue, server runner), `opened` (runner, extension),
`answer_summary` and `confirmation` (runner, extension), `blocked` (the submit-time re-check: `add_application_event(job_id,
"server", "blocked", reason)`). A runner reports through `run_apply(..., on_record=cb)`, `cb("opened", {url})`, `cb("answers",
rows)`, `cb("confirmation", {text, url})`; the extension sends `confirmation_text` and `final_url` with a confirmed `submitted`
result. An `answer_summary` is written just before the status event it belongs to, a `confirmation` just after the `submitted` one.
`answer_summary` data is `{"rows": [row, ...]}`, at most 80 rows, built only by `record.answer_row`/`record.missing_row`:
`{label, source (profile|saved rule|resume|page hint|needs you|...), basis, answer, filled, verified (true|false|null), sensitive}`.
A `confirmation` event keeps the first 300 characters of the confirmation wording as `text` and `data.url` as host + path (no query
string, fragment or credentials); an unconfirmed submission is logged as `unconfirmed` with text "no confirmation seen".

Privacy rule (record.py is the only place that applies it): the record is local and holds no password, token or resume text. For a
question about demographics, disability, veteran status, work authorisation, sponsorship, pay, consent or a credential
(`record.sensitive_category`, judged from the label and from the provenance text) only the label, the source and the category name
(as `basis`) are stored: never the answer, never the provenance text, which can quote it. Every other answer is stored cut to 120
characters; a file is stored by name, never by content or path. Verification of a server-filled row is the runner's read-back; the
extension reports only a count, so its filled rows are `verified: true` when no field was unconfirmed and `null` otherwise.

Job detail headline (`views/job_detail.headline`, same words as `STATUS_LABELS`): "Submitted and confirmed" (SUBMITTED with a
`confirmation` event after the newest `submitted` event), "Submitted, no confirmation seen" (UNCONFIRMED, or SUBMITTED without one),
"Not submitted: needs you", "Not submitted: <status label in lower case>" (+ the note for error, skipped and no browser), "Not
applied yet". A SUBMITTED job with no log at all (recorded before v7) says so instead of claiming a confirmation.

## Submit-time re-check (`guards.py`)
`recheck(job, profile, answers, now, fetch_live=None, *, store=None, auto=False, live=True, page_text="") -> Verdict(ok, code, reason)`.
`job` is a `Store.get_job` row read just now, `profile` the saved profile read just now. It runs (a) when an apply worker takes a job
(`ApplyWorker._do`, before the form is read), (b) once more right before the Submit click (`run_apply(pre_submit=...)`, called with the page
text the browser shows) and (c) in `POST /api/ext/plan` (`live=False`). The first failing check wins; a check that cannot be made (no
store, the scorer or the network failed) never blocks.

1. the job's own state and latest row, always: `not_interested` (state dismissed, or latest row NOT_INTERESTED), `applied_by_hand`
   (state applied_manually), `already_applied` (latest row SUBMITTED or UNCONFIRMED). Nothing is recorded: the job has its final say.
2. the fit, only for jobs the engine queued (`auto`; a job you sent yourself is yours to decide) and with a store: the stored row is scored
   again with the saved profile by the scorer queueing uses (`engine.refit`) and tested by the test queueing uses (`engine.auto_fit_block`).
   Codes `location_mismatch`, `excluded_word`, `seniority_mismatch`, `role_mismatch` (the first reason of the fit names the gate; the
   words come from `matching.score`), `tier_dropped` (only strong jobs are applied to automatically), `score_below_min`
   (below `profile.auto_min_score`). Recorded as SKIPPED with the reason as the note.
3. the company, same conditions: `company_suppressed` (SKIPPED) and `company_cooldown` (NEEDS_HUMAN: a person may still decide), from
   `engine.company_block`, which is `_Pacer.company_why_not` with the cooldown counting only OTHER jobs of the company whose latest row is
   SUBMITTED or UNCONFIRMED (the job's own queued row, or another job that merely waits, never cools it).
4. the posting, always: `posting_closed` (SKIPPED, note "posting is closed", and the job is set to the existing state `dismissed` so it
   leaves Top fits and every queue). With `page_text` it reads that text; else, when `live`, it asks `posting_state(url)`: one
   `fetch_live(url) -> (status, final url, text)` (default `net.probe`) of the job's apply address (else its listing address), kept 10
   minutes per address. HTTP 404/410, or a closed-posting phrase in the visible text (`guards.CLOSED_PHRASES`, scripts and styles ignored), is
   closed. Any other status, a network error, a redirect (not followed by `net.probe`; one reported by an injected fetch to another host or
   to a login path) or a page without a phrase is live or unknown, and unknown never blocks and is cached too.

`status_for(code)` gives the status a failure is recorded as. The worker writes the row (SKIPPED or NEEDS_HUMAN, never over a final row),
logs the reason, releases the slot and the lane refills as after any finished job. Extension plan: a failure answers
`{"verdict": "alert", "submit_allowed": false, "reason": <reason>, "fills": [], "missing": []}`, so the extension stops without filling and
reports the reason; that row is NEEDS_HUMAN through the extension's normal result report, not SKIPPED. Known gap: the extension does not send
the page text, so a closed posting is not detected on the extension path.

Extension plan, who may submit: a plan request carrying `resumed: true` (the extension sets it for a set-aside job it runs again after a click on Allow) is filled and left for you:
`submit_allowed` false and the reason "this job waits for you to finish it: check the form and click Submit yourself"; the re-check
above still runs. A job you sent yourself, or one jobwatch queued, is submitted as before when every check passes. A QUEUED job is not submitted either once today's applications of other jobs (`applications_today`, minus this job's
own FILLED, SUBMITTED or UNCONFIRMED row of today) reach `engine.daily_cap`: reason "today's application limit is reached: check the
form and click Submit yourself". Review mode never submits, as before.
