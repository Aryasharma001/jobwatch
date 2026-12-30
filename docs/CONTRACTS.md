# jobwatch: architecture and module contracts

Goal: one person, on their own computer, sees every new software-engineering opening that fits them within minutes, best match
first, including every new role at their Dream companies; when they pick one, jobwatch types their details into the application
in a tab next to jobwatch, and they check it and click Submit. jobwatch never submits an application.

Hard rules for everyone:
* Python >= 3.9, `from __future__ import annotations`, works on **Windows, macOS, Linux** (no bash-isms, use pathlib).
* **Standard library only** in `src/`. Nothing to pip install; `truststore` is optional and lazy-imported.
* Public, documented or openly published endpoints only, read with a plain GET/POST, no login, no key, no CAPTCHA or
  bot-detection bypass. jobwatch's own HTTP client never fetches LinkedIn, Indeed, Naukri, Glassdoor, Instahyre, Wellfound or
  Cutshort (`sources._common.off_limits_site`, checked before any request), and never LeetCode, Glassdoor or Reddit.
* Tests and fixtures use neutral fake data ("Test User", test@example.com, "Acme Corp", example.com URLs). Tests never touch the
  real home dir: set `JOBWATCH_HOME` to a temp dir. Network tests are skipped unless `JOBWATCH_LIVE=1`.
* Use the shared dataclasses in `src/jobwatch/models.py` (Job, Company, Profile, Fit).
* Run tests from the repo root: `PYTHONPATH=src .venv/bin/python -m unittest discover -s tests/<area> -t . -v`; page JS with
  `node --test tests/web/js`.

## Module map

| Path | Purpose |
|---|---|
| `net.py` | HTTP client: certificate fallbacks, retries, per-host spacing, public-address checks |
| `sources/**`, `discovery/**`, `dedupe.py` | every job source, the shipped registry, careers pages and leads; one opening counted once |
| `matching.py`, `domains.py`, `companysignal.py`, `data/domains.json`, `data/company_signals.json` | relevance scoring |
| `db.py` | the SQLite `Store` |
| `engine.py`, `scheduler.py`, `notify.py` | checks, ingest, rescoring, coverage, alerts, the search lanes |
| `apply/` (answers, forms, resolver, options, labels, location, places, workauth, pay, resume_infer, synonyms) | the answers bank and the decision layer that fills forms (docs/AUTOFILL.md) |
| `ext/` + `web/routes/ext.py` + `extension/` | the jobwatch extension: pairing, plans, results |
| `web/**` | the local web UI (docs/UI_DESIGN.md) |
| `cli.py`, `fresh.py`, `instance.py`, `paths.py` | start, start over, one copy at a time, the data folder |

Unreachable and removed in a later cleanup (nothing in the product path calls them): `applyqueue.py`, `sessionlane.py`,
`linkedinlane.py`, `sitting.py`, `awake.py`, the old answer-writing package and its provider data file, `apply/runner.py`,
`proof.py`.

## net.py
```python
def http_get(url: str, timeout: float = 30, retries: int = 3, headers: dict | None = None) -> str
def http_post_json(url: str, payload: dict, timeout: float = 30, retries: int = 3) -> str
def get_json(url: str, **kw) -> object
def post_json(url: str, payload: dict, **kw) -> object
def probe(url: str, timeout: float = 10) -> tuple[int, str, str]   # one GET, no retry, no redirect followed, body capped
def set_insecure(flag: bool) -> None                                  # opt-in only; read-only job feeds
def preflight(url: str | None = None) -> tuple[bool, str]            # (ok, plain diagnosis)
class HttpError(Exception): status: int; retry_after: float | None
```
urllib + gzip; certificate chain `truststore` if installed -> default context -> system bundle -> curl fallback (`curl.exe` on
Windows uses the OS store; `JOBWATCH_FORCE_CURL=1` forces it). Retries with backoff on network errors, 5xx and 429 (Retry-After
honoured up to a cap); no retry for 400/401/403/404. Every hop is checked: public hosts only, never an off-limits site. Polite:
at least 0.2 s between requests to one host.

## sources/
```python
def list_sources() -> dict[str, SourceInfo]          # name -> kind ("ats" | "feed"), applyable (the extension can fill it)
def fetch_company(c: Company) -> list[Job]           # one board read; raises on a failed read (the caller counts it)
def get_description(job: Job) -> str
def detect(text: str) -> list[Company]               # a board link, a careers page linking a board, a TalentBrew RSS site
def market_companies() -> list[Company]              # the shipped registry (sources/data/companies.json)
def feed_status() -> dict[str, dict]
def fetch_market_feeds(profile: Profile, on_error=None) -> list[Job]
# sources/leads.py
def resolve_lead(text: str, *, location: str = "") -> list[Job]   # "Role at Company", a company name or a job link -> postings
def resolve_company(name: str) -> list[Company]
def parse_leads(blob: str) -> list[str]
```
24 ATS adapters (Kula and Oracle Recruiting Cloud, `kula` and `oraclecloud`, since 2026-12-30) and 8 feeds (endpoints,
robots.txt status and the vendor documentation per vendor in docs/SOURCES.md "Reading basis"). Every read is a GET except
Workday's read-only jobs search; robots.txt is read per RFC 9309 (`sources/robots.py`). `detect` keeps a guessed slug only when
the board names the company. A Dream company's plain careers page is read once per scout: its job-looking links on the same site
(a role word or three same-shape id links; nav, footer, blog, news and legal links never count) and any JSON-LD `JobPosting`
blocks; an unseen link is a new role, and only that detail page is read next. A Trakstar Hire list the page links is read the
same way. Jobs read that way are stored with source `"careers"` and the token of the companies row for that page.

## db.py: `Store`
```python
class Store:
    def __init__(self, path: Path | None = None)       # default paths.db_path(); schema and idempotent migrations
    # companies: the watchlist, Dream companies and the market tier
    def add_company(self, c: Company) -> int; def list_companies(self, enabled_only=True, tier=None) -> list[Company]
    def remove_company(self, ats: str, token: str); def set_company_enabled(self, ats: str, token: str, enabled: bool)
    def is_dream(self, company: str = "", source: str = "", token: str = "") -> bool
        # True when a dream row matches source + token, or its name equals `company` (case-insensitive)
    def dream_companies(self) -> list[dict]
    # jobs
    def upsert_jobs(self, jobs: list[Job], fits: list[Fit]) -> list[int]   # ids of NEWLY inserted rows only; never clobbers user state
    def set_fit(self, job_id: int, fit: Fit, places: list[str]) -> None   # a rescore may lower a stored tier too
    def get_job(self, job_id: int) -> dict | None
    def list_jobs(self, *, tiers=None, states=None, q=None, company=None, source=None, location=None, level=None, family=None,
                  remote=None, since=None, domain=None, place=None, dream=None, sort="newest" | "score", limit=100,
                  offset=0) -> list[dict]
    def count_jobs(self, **same_filters) -> int
    def facet_counts(self, **same_filters) -> dict   # {"family": {key: n}, "domain": {key: n}, "place": {facet: n}}
    def set_job_state(self, job_id: int, state: str); def reject_job(self, job_id, reason=""); def restore_job(self, job_id)
    def reject_company(self, job_id, reason="") -> dict; def suppressed_companies(self) -> list[str]
    def unsuppress_company(self, name: str) -> bool
    # applications
    def set_application(self, job_id, status, note="", screenshot="", via="server") -> None   # appends history + one log event
    def add_application_event(self, job_id, via, kind, text="", data=None) -> None
    def application_events(self, job_id) -> list[dict]; def application_history(self, job_id, limit=50) -> list[dict]
    def export_applied_csv(self, ...) -> ...          # /applied.csv, see below
    # settings + events
    def get_setting(self, key, default=None); def set_setting(self, key, value)   # JSON-serialisable values
    def log_event(self, level: str, message: str); def recent_events(self, n=100) -> list[dict]
    def stats(self) -> dict
```
Filters: `tiers=None` means every tier except "excluded". `family`, `domain` and `place` each take one value or a list (OR inside
one filter, AND across filters). `place` is a facet string from `matching.place_facets(location, remote)` ("Bengaluru",
"India", "Remote"), stored per job in the `places` JSON column at upsert and on rescore. `dream=True` keeps jobs of Dream
companies. `q` searches title, company and location. `since` is an ISO date or date-time (posting time, else first seen).
`sort="score"` orders by relevance, then newest, then id. Rows are plain dicts (id, key, source, company, token, job_id, title,
location, url, apply_url, posted, remote, salary, description, tier, score, level, families, required_yoe, reasons,
needs_description, state, first_seen, last_seen, app_status, app_note, domains, posted_ts, posted_conf, outcome, ...).
SQLite with WAL; the web server and the scheduler share one Store.

`export_applied_csv`: one row per job recorded as Submitted by you, Confirmed or Marked applied by you, oldest first; columns
`applied_at, company, title, location, remote, role, level, domain, relevance, dream_company, source, posting_url, apply_url,
recorded_how (confirmed | submit pressed | marked by you), confirmation_text, posted, first_seen, outcome, notes`; UTF-8 with
BOM; a cell starting with `=`, `+`, `-`, `@`, tab or CR gets a leading apostrophe.

Statuses (`models`): QUEUED, NEEDS_HUMAN, FILLED, SUBMITTED, UNCONFIRMED, ERROR, NO_BROWSER, SKIPPED, NOT_INTERESTED. On the
assisted path only these are written: UNCONFIRMED via "you" (the person's Submit press seen), SUBMITTED (a confirmation seen, or
"I applied" via "you"), NOT_INTERESTED. Job states: new, seen, saved, applied_manually, dismissed.

## matching.py, companysignal.py
```python
SCORE_VERSION: int
def score(job: Job, profile: Profile, company_domains=None, *, signal: dict | None = None) -> Fit
def place_facets(location: str, remote: bool) -> list[str]
def stack_hits(text, words) -> list[str]             # the words found in text, alias-aware ("Go" in "Golang")
# companysignal.py
def lookup(store, company: str, source: str = "", token: str = "") -> dict
    # {"dream": bool, "tier": 1 | 2 | 3 | None, "rating": float | None, "community": "positive" | "mixed" | "negative" | "",
    #  "sources": [url, ...]}. Never raises; cached per process.
def invalidate() -> None                               # after the data file or the Dream list changed
```
Hard gates first (not an engineering role, intern when not allowed, place, excluded words): a job that fails one is tier
"excluded" or "other" and stays out of the default Jobs view. Relevance 0-100 for the rest: role 30 (family match 1.0, related
0.5, generic software engineer 0.7, plus title similarity), seniority 20 (title level and years asked against the profile's
years), skills 25 (weighted overlap of `Profile.skills` and `Profile.stack_words`, core words weigh more; an unread description
counts 0.5 and says "description not read yet"), location 10 (first city 1.0, other listed city 0.85, listed country 0.7, remote
when allowed 0.8, not stated 0.4), freshness 10 (posted, else first seen, within 2 days 1.0, falling to 0 at 30 days), domain 5;
a Dream company adds 8. Labels come from score bands. `Fit` = tier, score, level, families, required_yoe, reasons,
needs_description, domains.

`data/company_signals.json`: `{"version": 1, "generated": "YYYY-MM-DD", "companies": [{"name", "aliases": [...], "tier": 1|2|3,
"rating": float|null, "rating_source": url|null, "community": "positive"|"mixed"|"negative"|"unknown", "note", "sources": [url,
...]}]}`, researched by hand from public pages. Matching is by normalised name (lower case, punctuation and legal suffixes such
as Inc, Ltd, Pvt, Technologies removed) against name and aliases. The person's own signals win: a Dream company is boosted, a
company marked "Not this company" is hidden.

`Profile` fields the ranking reads: yoe, families, current_title, locations (in order of preference), allow_remote,
exclude_words, allow_intern, domains, domain_mode, stack_words (3 to 8 core words), skills (every skill read from the resume or
typed, in resume order). Older profile files with retired fields load silently.

## engine.py, scheduler.py, notify.py
* Lanes, each in its own thread and timed start to start: **dream** (every Dream company, every 5 minutes), **market + watch**
  (the registry and the watchlist, every 15 minutes, or the hot/rotating split when a full sweep cannot finish in time),
  **feeds** (each feed on its own terms; Remotive at most once per 6 hours). The first scan of a company stores its jobs quietly;
  after that every new job that fits raises an alert, and every new Dream role that is an engineering role and not a hard role
  mismatch raises one too.
* Every scoring call passes `signal=companysignal.lookup(...)`. `rescore_async(store, profile)` rescores every job after a
  profile change; after a Dream company is added or removed, `companysignal.invalidate()` and a rescore run; at start one full
  rescore runs when the stored score version differs from `matching.SCORE_VERSION`.
* `coverage(store) -> {"checked": int, "total": int, "oldest_minutes": int | None, "failed": [{"company", "source", "why"}],
  "dream_checked_minutes": int | None, "next_scan_minutes": int | None}`. Never raises. The Jobs page shows it.
* Nothing in the engine submits or queues an application.
* `notify.notify(title, message, loud=True, speak="", link="", ...)`: OS alert (Windows beeps and popup, macOS sound and
  notification, Linux notify-send) plus the in-memory feed the pages read; never raises. At most 3 loud OS alerts in 10 minutes,
  then one summary at most every 15 minutes; the feed always gets every alert.
* `scheduler.Scheduler(store, ...)`: `start()`, `stop()`, `run_now(kind)`, `status()` (state idle | checking | waiting, progress,
  next run) for the live countdown.

## The jobwatch extension (ext/, web/routes/ext.py, extension/)
* **Pairing.** `POST /settings/extension/pair` makes a single-use 8-character code (`ext/pairing.mint_code`, stored as a sha256,
  10 minutes); with `Accept: application/json` it answers `{code, until}` so Setup can pair in one click. `POST /api/ext/pair`
  redeems it from a `chrome-extension://` Origin and returns a bearer token (stored only as its sha256, the Origin pinned).
  `/api/ext/*` needs the token and the pinned Origin. Revoke: `POST /settings/extension/revoke`.
* **Page <-> extension.** The extension's content script for `http://127.0.0.1:8765/*` and `http://localhost:8765/*` sets
  `document.documentElement.dataset.jobwatchExt = "<version>"` and `dataset.jobwatchExtPaired = "1" | "0"` at document_start
  (updated when pairing changes).
  * Page -> extension `window.postMessage({jw: "assist", job_id}, location.origin)`; extension -> page `{jw: "assist-result",
    job_id, ok, reason}`.
  * The extension reads `GET /api/ext/job?id=<id>` -> `{id, title, company, url, apply_url}` and opens `apply_url || url` with
    `chrome.tabs.create({url, windowId: sender.tab.windowId, index: sender.tab.index + 1, openerTabId: sender.tab.id, active:
    true})`, binds that tab id to the job (at most 10 tasks, in `chrome.storage.session`) and fills it through the plan.
  * One-click pairing: page -> extension `{jw: "pair", code}`, extension -> page `{jw: "pair-result", ok, reason}`.
  * Without the extension the link opens normally and the page offers Copy answers and I applied.
* **Plan.** `POST /api/ext/plan` (`ext/plan.py`): the fields the extension read -> what to fill, through `apply/resolver.py`.
  The plan never allows a submit; the extension has no Submit click.
* **Results.** `POST /api/ext/result` (`ext/outcome.py`), stages: `submitted_by_you` (the person's Submit press seen in a bound
  tab) -> UNCONFIRMED via "you"; `confirmed` (a confirmation page seen, with its text) -> SUBMITTED; `closed` (a bound tab
  closed with no Submit seen) -> an application event `closed_unsent` only, no status change. Filling alone never counts as
  applied. Forward-only: a later stage never lowers an earlier one.
* **Learning.** `POST /api/ext/learn`: the answers the person typed themselves; only allowlisted plain questions are kept
  (`resolver.learn_block`, docs/AUTOFILL.md section 7).

## web/
* `routes/__init__.AREAS` lists the area modules; each exposes `ROUTES = [(method, pattern, fn(app, req, *groups))]` and
  `register(app)` adds them in that order (the first match wins). Handlers build a view-model from the store and engine and return
  `Resp(200, views.<area>.render(ctx, vm))`; views are pure.
* Pages: `/` Jobs, `/job/<id>`, `/companies` Dream companies, `/applications` Applied, `/applied.csv`, `/profile`, `/settings`,
  `/setup`, `/diagnostics`. JSON/SSE: `/api/status`, `/api/events`, `/api/alerts`, `/api/journey`, `/api/check-path`, plus
  `/api/ext/*`. `/matches`, `/today` and `/jobs` redirect to `/`; the cut pages answer 404.
* Every POST needs the per-run CSRF token and a same-origin Origin; GET pages are `Cache-Control: no-store`.
* `/api/status` carries the scheduler status, the counts and the recent `closed_unsent` events the pages ask about.

## cli.py, fresh.py
* `python run.py` (or `python -m jobwatch`): starts the server on 127.0.0.1:8765 and opens the page; flags `--port`,
  `--no-browser`, `--insecure`, `--once [--market]`, `--test-alert`, `--setup-cli`, `--new-profile [--keep-history] [--yes]`.
* `fresh.start_over(home, *, yes=False, keep_history=False, ask=None, say=print) -> None | 0 | 1`: moves (never deletes) the data
  folder's entries into `old-profiles/<YYYYMMDD-HHMMSS>/`; with `keep_history` a new database keeps every job that was applied to
  (with its application rows and log) and the companies marked not interested. A failure moves everything back.
* `instance.py`: one copy per data folder; starting a second opens the running one.

## Privacy
Answers and personal details are never logged. The diagnostics text (`diagnostics.bundle`) scrubs e-mails, phones, the home
folder and user names in paths, document names and the answers bank's own values. Sensitive questions (demographics,
disability, veteran status, work authorisation, sponsorship, pay, consent, credentials) keep only their label and category in the
application log, never the answer (`record.py`).
