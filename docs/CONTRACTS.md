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
    def set_application(self, job_id: int, status: str, note: str = "", screenshot: str = "") -> None  # appends history, tracker row
    def list_applications(self, status=None) -> list[dict]; def applications_today(self) -> int
    def export_tracker_csv(self, path: Path | None = None) -> Path    # columns: time, company, title, location, url, fit, status, note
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
def resolve(question, answers) -> Fill | None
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

## Cross-module data flow
`scheduler -> engine.run_watch_cycle -> sources.fetch_company -> matching.score -> Store.upsert_jobs -> (new jobs) -> notify -> [auto]
apply.runner.run_apply -> Store.set_application`. The UI reads only from `Store` and calls `engine`/`apply` for actions.
