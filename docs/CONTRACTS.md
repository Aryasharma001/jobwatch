# jobwatch: architecture and module contracts

Goal: a simple local app that removes job applying as a roadblock. It (1) sees essentially every software-engineering (SDE, any
level) opening in the market as soon as it appears, (2) scores each against the user's profile, (3) alerts loudly the moment
something new fits, and (4) fills (and, only when every required answer is known, optionally submits) the application in the
user's own browser. Anything it cannot answer goes to a "needs you" queue. No accounts. AI answers are optional and off until the
owner adds a key (docs/AI_ANSWERS.md): then only form questions and profile/resume text, with contact details removed, go to the
provider the owner chose.

Hard rules for everyone:
* Python >= 3.9, `from __future__ import annotations`, works on **Windows, macOS, Linux** (no bash-isms, use pathlib).
* Tests and fixtures use neutral fake data (e.g. "Test User", test@example.com, "Acme Corp").
* Public, documented or openly published feeds only. No LinkedIn/Indeed/Naukri/Instahyre scraping, no logins, no CAPTCHA or
  bot-detection bypass. Those sites are handled by alert-only deep links (web agent). One opt-in exception, off by default:
  LinkedIn Easy Apply on job links the person adds, in jobwatch's own LinkedIn window where the person signed in themselves
  (`apply/linkedin.py`, `linkedinlane.py`, docs/LINKEDIN.md). It never logs in, never reads search results and stops on any
  security check.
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

### Overnight: tracker CSV, retention, diagnostics, disk hygiene, alerts, report
- Tracker CSV: status writes (set_application, reject/restore, reset_stale_queued) call `_export_quietly`: written at once
  when nothing was written in the last `TRACKER_DELAY_S` (5 s), else once by a timer thread when that time is up.
  `flush_tracker() -> bool` writes a pending change now (call it at shutdown); `close()` flushes, then waits for a running export.
  Atomic as before; a locked file stays pending for the next change or flush; a deleted home folder is never created again.
  `export_tracker_csv(path, make_dir=True)` is still the synchronous full write (the download route uses it).
- application_events: newest 200 per job (unchanged); every 500 rows, rows of finished jobs (jobs.app_status not QUEUED,
  NEEDS_HUMAN, FILLED, NO_BROWSER) older than 60 days go, and above 360,000 rows the oldest rows of finished jobs go until
  324,000 are left; 400,000 (newest by id) is the hard ceiling. apply_attempts keeps 50,000 rows; `attempts_since(since, until="",
  limit=0)` reads 5,000 by default.
- events: `log_event` drops per-field progress lines (`diagnostics.is_progress`: "filled '...'", "answered '...'", "ticked '...'",
  "opening <url>", "opened the application form at", "filled N/M fields"); info rows and the other levels are each kept to the
  newest 5,000, and the lifecycle events (`db.LIFECYCLE_TEXTS`: sleep, keep-awake on/off, restart, jobwatch started/stopped, not
  running from .. to ..; any level) are pruned apart, newest 2,000, so a night of info lines never pushes them out. Every kept event
  also goes to `diagnostics.log_line` -> `<db folder>/logs/jobwatch.log` (RotatingFileHandler, 1 MB x 5, opened per line, scrubbed
  like the bundle, with the answers bank's own values cached 30 s). `events_between(since, until)`, `lifecycle_events(since,
  until="")`, `report_rows(since, until)`, `applied_times(since, until)` are the report reads. `applications_today(statuses,
  since=None, not_note_prefix="")` leaves out FILLED rows whose note starts with `not_note_prefix` (counts.cap_count passes
  engine.PRACTICE_NOTE).
- diagnostics.py: `log_exception(where, exc)` (traceback into the log file, for broad excepts around the apply path),
  `bundle(store) -> str` ("Copy diagnostics": versions, numeric settings whose names hold no token/code/name, counts, apply queue,
  abandoned runs, alert counters, last 100 events, all scrubbed plus the answers bank's own values; "applications this cap day
  (since ..) N of cap" and its buckets come from counts.today_counts). Never raise. `scrub(text, extra)`: e-mails (also `%40`),
  phones (also `phone=`, `mobile:` ...), home folder and user names in paths (spaces too), document names (quoted, after a folder,
  or one word); `extra` values as whole tokens only, case-insensitive (a name inside another word stays), two-character values only
  after `=` or `:`, one character never; `_private_values` adds "first last".
- paths.py: `sweep_screenshots(keep, now, folder)` (not in `keep` and older than 3 days go; then oldest first until 500 MB, kept
  ones last; nothing younger than 1 h), `sweep_temp_profiles(now, skip, tmp_dir)` (only `jobwatch-run-*` folders directly in the
  system temp folder, newest entry older than 1 h, never a symlink or junction). Never raise. `screenshots/sent/`
  (`sent_screenshots_dir()`, one screenshot per sent application, see "Proof of each sent application") is never looked into by
  sweep_screenshots; `sweep_sent_screenshots(now, folder)` deletes its files after SENT_SCREENSHOT_DAYS (60), then the oldest
  above 2 GB (small JPEGs only), nothing younger than 1 h.
- apply/runner.py: `housekeeping(store=None)` runs both (screenshots kept for every job whose latest row is NEEDS_HUMAN,
  UNCONFIRMED, ERROR, NO_BROWSER or QUEUED: the job's own `screenshot_path` name, the stored screenshot and every
  `screenshot: <path>.png` its note names, a path with spaces included); `maybe_housekeeping(store=None)` starts it in a thread at most hourly and
  remembers the store (weakly); every unattended run calls it. `abandoned_runs()` lists unattended runs still alive after their
  should_stop said stop (the watchdog gave up); `too_many_abandoned(limit=8)` is True at `limit` or more.
- notify.py: loud OS alerts at most LOUD_LIMIT (3) per LOUD_WINDOW_S (600 s); the rest are held and one summary ("N more jobs
  need you since HH:MM") goes out at most every SUMMARY_EVERY_S (900 s); individual alerts resume after 15 quiet minutes. Soft
  alerts are not limited. Windows: one popup at a time (others counted). `set_quiet(bool)` / `is_quiet()`: OS alerts off, feed
  only; when quiet ends and alerts arrived meanwhile (also held loud ones whose summary fell in quiet time), ONE summary
  (`quiet_summary_text`: "N alerts arrived while alerts were quiet since HH:MM: M are about jobs that need you. ...", kind
  `quiet_summary`) goes to the feed and as one OS alert (loud when one of them was). `limit_stats()` (also `missed`,
  `quiet_summaries`), `reset_limits()`. The feed always gets every alert and keeps the newest `FEED_MAX` (1,000), oldest first out.
- report.py (pure data): `period_for_night(now, start_hour, end_hour) -> (since, until)` and `last_night(store, since, until=None,
  now=None) -> dict` (counts per status incl. NO_BROWSER, `buckets` (counts.classify, adds up to `jobs`), `confirmed`,
  `marked_by_you` (never called confirmed by the site), `submitted` (both), `went_out`, `no_browser {total, by_vendor}`, `queued`,
  needs-you and error and skipped groups, top 10 unanswered question labels by jobs blocked, per-vendor attempts and outcomes
  (also confirmed, marked_by_you, no_browser) and breaker pauses, sleep/awake/stall/restart/not_running/watchdog/cap/window/breaker
  events and the signed-in sites' search/search_stopped/layout/site_check/signed_out/signed_in/asked/resumed/probe/unsent/hung/
  offline events
  (`site_events`: the sites named by the site_check, signed_out, asked and search events), `offline {total, by_site}` (ERROR rows
  of a site that was offline: nothing sent, no attempt spent), `unsent {total, by_reason}` (ERROR rows of a run stopped at its
  Submit marker, `linkedinlane.UNSENT_NOTE`: the same; `errors.failed` leaves both out), `coverage`, first and last
  application, headlines: the coverage sentence first when jobwatch did not run all of the period, "Sent N: X confirmed by the
  site, Y marked as applied by you, Z sent but not confirmed", a NO_BROWSER line, the offline line, a line per signed-in event
  kind). A reason that is a free-text note is its first clause (`_short`; a signed-in site's note is its kind with the site's
  name, as "jobwatch's Wellfound window was signed out"). A sleep or a
  not-running stretch counts when it overlaps the period (`down_span`: a sleep ends at its event time), also when it ended after it.
  `coverage_of_period(store, since, until=None, now=None) -> {minutes_total, minutes_running, gaps [{from, to}], complete, headline}`
  or None without a heartbeat ("jobwatch was running for 3 h 10 min of the 9 h window: the rest it was not running or the computer
  was asleep."): the period minus sleeps, gaps over 3 min between heartbeats or runs, the time before the first heartbeat ever and a
  heartbeat that stopped. No answer values, resume text or e-mails.
- power.py heartbeat: `beat(store, now=None, force=False)` writes settings `alive_at` at most every 60 s (the keeper thread every
  tick, the scheduler's minute tick too) and logs `GAP_TEXT` "jobwatch was not running or the computer was asleep from <Y-m-d H:M>
  to <Y-m-d H:M>" when the previous beat is over 3 min old; `alive_since` keeps the first beat. `run_started(store, now)` (Keeper.start)
  and `run_stopped(store, now)` (Keeper.stop) log "jobwatch started" / "jobwatch stopped". The sleep line is now "The computer was
  asleep or paused for about N minutes, from HH:MM to HH:MM". Never raise.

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

Ranking (MVP v2):
```python
def stack_hits(text, words) -> list[str]          # the words found, alias-aware (apply.resume_infer.SKILLS):
                                                  # Go ~ Golang, Postgres ~ PostgreSQL
def auto_ok(job, profile, *, fit=None, now=None) -> tuple[bool, str]   # job: models.Job or a stored row (its stored tier is
                                                                       # used)
def explain(job, profile, *, now=None) -> list[str]   # ["found: Go, Postgres", "asks 3-5 years, you have 4", "Bengaluru",
                                                      # "posted 2 days ago"]
STACK_WORDS_LIMITS = (3, 8); AUTO_MAX_AGE_DAYS = 21
```
* `Profile.stack_words` (3-8, from Setup). With stack words the place inside a tier band is the share of them found in the title
  and description, so lists sorted by score then posting time read: tier, stack hits, newest. Without them, closeness as above.
* `auto_ok` is the Auto gate: strong only (stretch too when `auto_scope == "stretch"`; the default "all" counts as strong only),
  a description, a stated location (or the remote flag), posted at most 21 days ago (a stored row without a date: first seen),
  and at least one stack word in the job text. The reason names the first check that failed. Engine checks still apply on top.
* Years: "N+ years of/with/building/in ..." counts without the word "experience"; a "we ..." sentence that asks for someone
  ("We are looking for an engineer with 2+ years") is a requirement, not company history. A title with new grad, graduate,
  fresher or campus is too junior (hard) from 2 years of experience.

## sources/ (sources agent)
```python
# sources/__init__.py
def list_sources() -> dict[str, SourceInfo]             # name -> info(name, kind "ats"|"feed", applyable: bool, notes)
def fetch_company(c: Company) -> list[Job]               # description may be None
def get_description(job: Job) -> str                     # fetch+clean description for one job (cached by caller); "" when the source has
                                                         # none or cannot be reached; raises net.HttpError only for 429/403 (stop asking
                                                         # this site) and 404/410 (the posting is gone)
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
def load_answers() -> dict; def save_answers(a: dict) -> None
def add_rule(match_regex, answer, kind_hint=None, options=None, exact=False, ai=None, load=None, save=None) -> bool
#   ai: the AI marker (rule["ai"], see "AI answers"); load / save: the answers store to use (default the file).
# save_answers: unique temp file in the same folder, flush + fsync, os.replace tried REPLACE_TRIES (8) times REPLACE_WAIT_S
#   (0.05 s) apart on PermissionError (the error is raised after the last try, the temp file removed, the old file intact);
#   temp files older than STALE_TMP_S (a day) are removed. LOCK: hold it around any load_answers -> save_answers sequence
#   (profile form, resume suggestions, cli.setup_cli; the CLI is a separate process and is not covered by this in-process lock).
def default_answers() -> dict       # all keys with empty/safe defaults, incl. rules: []
def answers_for_job(answers, job) -> dict   # copy with the resume variant chosen for this job (docs/AUTOFILL.md, "Which
#   resume is sent"); call it wherever answers are loaded to plan or fill ONE job. Never raises; no variants -> same content.
#   AI rules made for another profile fingerprint are left out (fresh_ai; "AI answers" at the end of this file).
def new_resume_variant(existing, label, path, families, keywords) -> (dict | None, reason)   # Profile validation, max 6
# apply/forms.py
def read_form(job: Job | dict) -> list[Question]        # greenhouse: jobs/{id}?questions=true ; ashby: non-user-graphql ApiJobPosting
# apply/resolver.py
def build_plan(job, answers: dict) -> Plan   # Plan(fills=[Fill], missing=[Question], questions=[Question]); read-only network
def resolve(question, answers, company: str = "") -> Fill | None   # company: the hiring company (build_plan passes job.company)
    # only a confident answer (Fill.confidence >= options.HIGH); resolve_scored(...) also returns review-band answers
# Fill.confidence = field classification x option score (profile / rule 1.0, saved rule 0.95, same question in other words
#   0.95 / 0.9, resume FILL_CONFIDENCE) x (apply/options.py ladder); Fill.context = location.target(answers) on a city text fill.
# build_plan bands (options.band): high (>= 0.75) fill; review (0.55..0.75) required -> in fills AND missing, why
#   "check the closest match (<option>)", listed in Plan.review; optional review or any blank (< 0.55) -> not filled
#   (required -> missing, why "no option is a clear match"). See docs/AUTOFILL.md.
# apply/options.py: polarity(text), question_negated(label), bare_yes_no(options), leads_yes_no(text), pick_bool(value, options,
#   label), score(a, b), pick_text, band
# apply/location.py: target(answers), queries(target), score(option, target), pick(options, target, remembered),
#   spellings(text, country=None) (the text, then the same with each other name places.py lists for its city:
#   Bangalore/Bengaluru, Bombay/Mumbai, Gurgaon/Gurugram, ...), place_of(text) (that city as a target, or None)
# apply/labels.py: split_name, common_tokens, from_name, example_placeholder, rationalise (plan and runner field labels)
# apply/runner.py
def run_apply(job, answers, *, auto_submit: bool, on_event=lambda level, msg: None, headless: bool=False) -> tuple[str, str]
    # returns (APP_STATUS, note). Never submits when plan.missing. Uses Playwright with the user's Chrome (channel chrome ->
    # bundled Chromium; never Edge). Waits (up to 15 min) for the human on CAPTCHA / emailed security code / unfillable fields, never bypasses.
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
# needs them (fit.needs_description), strong first, then re-scored; a first scan of an applyable board reads them for its strong
# and stretch jobs, and the market sweep backfills stored strong/stretch rows still without one (Store.fits_without_description).
# notify.py : notify(title, message, loud: bool, speak: str = "")  -> Windows beeps + always-on-top popup, macOS afplay+osascript+say,
#             Linux notify-send; never raises. Plus an in-memory alert feed the browser UI polls (SSE or /api/alerts) and plays a sound.
# scheduler.py : background thread running watch cycles every profile.interval_minutes (+/-30s jitter) and market sweeps on their
#                own interval; exposes status (state: idle|checking|waiting, next_run_at, last_result) for a live countdown in the UI.
# cli.py : `python run.py` (repo-root launcher that puts src/ on sys.path; also `python -m jobwatch`) -> starts the stdlib server on 127.0.0.1:8765 and opens the browser; flags --port, --no-browser,
#          --insecure, --once (one cycle, print summary), --test-alert, --setup-cli (minimal terminal onboarding),
#          --new-profile [--keep-history] [--yes] (fresh.start_over, then the usual start; --keep-history or --yes without
#          --new-profile is refused).
# fresh.py : start_over(home, *, yes=False, keep_history=False, ask=None, say=print) -> None (started over; cli then starts as
#            usual) | 0 (not "y"/"yes": nothing changed) | 1 (failed: everything moved back). cli.main calls it while it holds
#            the instance lock (another jobwatch on the folder: "Close it first to start over with a new profile.", exit 1).
#            Default: every entry of home except old-profiles/ and jobwatch.lock (STAY) is renamed (os.replace, never deleted or
#            copied) into old-profiles/<YYYYMMDD-HHMMSS>[-N]/, sign-in folders, screenshots and ai.json included; the old database
#            is not opened and jobwatch starts empty (no jobs, settings, sign-ins or keys). keep_history: browser/,
#            linkedin-browser/, site-browsers/, screenshots/ and ai.json also stay (HISTORY_STAY), and a new jobwatch.db (Store())
#            gets, by ATTACH of the moved file (only read), every job with an application row SUBMITTED, UNCONFIRMED or FILLED
#            (a practice fill excepted) or state applied_manually, with its applications, apply_attempts, application_events
#            and proofs rows, ids unchanged, columns both sides have, plus the suppressed-companies setting; each table's
#            AUTOINCREMENT counter starts past the old database's highest id. No other settings, companies or events. An OSError
#            while moving or an sqlite3 error while copying removes the new database files and moves everything back.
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
# -> {"queued": int, "reason": str}. Queues the best applyable, not-yet-applied, not-dismissed jobs (score desc) in the profile's
# scope (`profile.auto_scope`, see "Apply scope"), up to the room in the apply queue (see "Apply queue model") and `limit`. `auto_submit` follows the profile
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
  normalised title + location), randomised gaps between applications (settings `apply_gap_min` / `apply_gap_max`, default 5-15 s), daily cap.
  Preflight verdict stored per job; `alert` verdicts raise a loud "apply now" alert with the deep link, `assist` goes to Needs you
  with the reason (captcha / code / essay / unknown question). `journey()["apply"]` and a new `engine.apply_stats(store)` report
  {auto_submitted, by_you, filled_waiting, needs_you, alert_only, unconfirmed}. Lead ingestion: `engine.add_leads(store, profile, blob)` uses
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
    # While LinkedIn Easy Apply is on (apply.linkedin.enabled), a LinkedIn job link goes to linkedinlane.add_link: stored as
    # source/token "linkedin" with the canonical https://www.linkedin.com/jobs/view/<id>/ and no request, status "found", and queued
    # in the LinkedIn lane unless applying is off; any other LinkedIn link stays "off_limits" with a plain sentence.
def import_companies(store, blob: str) -> list[dict]
    # bulk watchlist import: one dict per name: {"name", "status": "added"|"exists"|"not_found", "boards": ["greenhouse:acme", ...]}
    # using sources.resolve_company; adds Company(tier="watch").
def apply_stats(store) -> dict
    # {"auto_submitted": n, "by_you": n, "filled_waiting": n, "needs_you": n, "alert_only": n, "unconfirmed": n, "total": n}
    # from applications rows + per-job apply verdicts (alert_only counts strong/stretch jobs whose verdict is "alert" and that have no
    # application row). auto_submitted: latest row SUBMITTED with a note jobwatch writes for a Submit it clicked itself
    # (engine.submitted_by_jobwatch: "auto-submitted", "browser extension: ...", "submitted with LinkedIn Easy Apply"); by_you:
    # every other SUBMITTED row ("finished by hand", "submitted by you", "marked as applied by you", ...). total is the sum of the
    # seven. journey()["apply"] additionally carries this dict under "stats".
def coverage(store, profile=None) -> list[dict]
    # "Where your jobs went" on the dashboard: [{"key", "label", "count", "href", "extra"}] in engine.COVERAGE_ROWS order. Every job
    # that is not tier "excluded" and not dismissed / applied_manually counts in exactly ONE row, the first that fits, so the
    # counts add up: auto_submitted, by_you, unconfirmed, queued (QUEUED, also stalled), needs_you, filled, errors (ERROR,
    # NO_BROWSER), skipped (SKIPPED and any other status) by the latest row; then, with no application status: undecided (other +
    # needs_description, no description), filters (other and its first stored reason is a hard mismatch: it breaks your own
    # location, level or role filters or has an excluded word; never applied to, in any scope), outside (not in the scope, an
    # exclude word, or posted before the posting-age limit), unfillable (verdict alert or a board
    # jobwatch does not apply on; extra = the top 5 (site, count)), suppressed, cooldown, duplicate (the _Pacer rules in their order;
    # with a cooldown only the best open job of a company is ready, the others wait for it) and ready. href "" when no list shows
    # exactly those jobs. Store.coverage_counts (one GROUP BY over jobs) + Store.coverage_open_jobs for companies with an applied
    # identity; cached COVERAGE_TTL_S (30 s) on engine.clock per (store object, scope arguments including the posting-age cutoff, applyable sources, company cooldown
    # days); save_profile and save_pacing clear it. A job without a company name never cools down (_Pacer.take).
def get_pacing(store) -> dict        # {"company_cooldown_days": 7, "apply_gap_min": 5, "apply_gap_max": 15, "max_apply_per_day": int, ...}
def migrate_pacing(store) -> bool    # once (setting pacing_defaults_v2), at startup: stored apply_workers 3 -> 10 and a 20-60 s gap
                                     # (both ends) -> 5-15 s; any other stored value stays. Never raises.
def save_pacing(store, profile, *, company_cooldown_days=None, apply_gap_min=None, apply_gap_max=None, max_apply_per_day=None) -> dict
    # (more keywords below: apply_workers, apply_headless, strict_captcha, apply_job_timeout_s, apply_hours_start, apply_hours_end, apply_days)
def apply_window_open(store, when=None) -> bool   # may jobwatch START an application on its own at `when` (datetime, epoch seconds,
                                     # default engine.clock())? True with the default settings. Never raises (True on an error).
def apply_window_text(store, when=None) -> str    # "" while open or off, else "Applying hours: jobwatch applies between 22:00 and 07:00.
                                     # Next start 22:00 today." (also "... on Mon, Tue ...", "all day", "tomorrow", "Monday 22:00").
    # validates (0..60 days, 0..600 s, min<=max, 0..10000/day (models.MAX_APPLY_PER_DAY)), persists in store settings (+ profile.max_apply_per_day), returns the new dict
```
Engine behaviour: store the preflight verdict and reason per job in new jobs columns `apply_verdict`, `apply_reason` (schema v3 with a
backward-compatible migration; rows expose both; `list_jobs(verdict="alert")` filter); compute verdicts at ingest for strong/stretch jobs
using `preflight(job)` and refine with `preflight(job, plan)` after a form is read. Auto-queueing (`start_initial_apply` and new-job
auto-apply) skips `alert` verdicts, skips companies applied within `company_cooldown_days`, skips duplicates of the same job on
another board (company + normalised title + location), orders by `apply_order_key`, and spaces submitted applications with a random
gap in [apply_gap_min, apply_gap_max] seconds (use an injectable sleep/rng so tests are instant). Only a job that ended SUBMITTED,
UNCONFIRMED or FILLED starts that gap: a parked, skipped or failed job costs the next job nothing. A job the person just answered
(grouped questions or the per-job form, in Auto mode) is sent at once by `engine.requeue_answered`: before the waiting jobs, past a
full queue, without the gap, in one of two extra places beyond `apply_workers`, and in jobwatch's own browsers (not behind the
extension's queue) when the extension already has jobs and this computer has a browser. Jobs a closed or restarted jobwatch only had
waiting come back at once and that wait is not an attempt; a paired extension that has not been heard since the start no longer
holds jobs back when jobwatch has a browser of its own. `alert` verdict + tier strong raises the
loud "apply now" alert with the deep link; `UNCONFIRMED` raises a soft "check this application" alert and is counted in stats;
`NEEDS_HUMAN` alerts include the categories.

```text
# web agent routes (all POST need CSRF; GET pages are no-store)
POST /leads/add            field "leads" (textarea) -> engine.add_leads; renders/flash results; per-lead messages shown verbatim (escaped);
                           off-limits message explains: that site is never fetched; paste "Title at Company" or the employer's own link.
POST /companies/import     field "names" -> engine.import_companies; shows per-name result
POST /settings/pacing      fields company_cooldown_days, apply_gap_min, apply_gap_max, max_apply_per_day -> engine.save_pacing
                           (also apply_workers, apply_headless, strict_captcha, apply_job_timeout_s, apply_hours_start, apply_hours_end,
                           and the apply_days checkboxes (0 Monday ... 6 Sunday), read only when apply_days_form is posted with them)
```
UI: Dashboard and Jobs get an "Add leads" box; Companies gets "Import many"; Settings gets a Pacing section; Needs you groups
by category (captcha, code, essay, unknown question, other) with the reason text; Jobs cards show an apply-verdict badge
(Auto / You click Submit / Apply yourself) with the reason as title text, `verdict` filter; Applications page shows UNCONFIRMED with
"check the confirmation email or the employer's page"; a stats card ("where your applications stand") on Dashboard and /start using
`apply_stats`, with the honest split and no inflated wording.

## Auto mode: parallel unattended applying (engine + apply runner)
Auto mode starts applying as soon as it is enabled (the web layer calls `kick_auto_apply` on profile save), after every market
sweep and at the end of every watch cycle. Order everywhere: best fit score first, then the newest posting time (first_seen when
unknown) (`engine.apply_order_key`); a job found later is placed by that order among the waiting ones, so a new 98 starts before a
waiting 87. Which jobs are auto-applied is the profile's scope (see "Apply scope"). Submit is clicked only
when every required question is answered and filled, never on a CAPTCHA.

### Apply scope (`Profile.auto_scope`, models.AUTO_SCOPES, default "all")
* `strong`: strong fits scoring at least `profile.auto_min_score` (the old behaviour); `stretch`: strong and stretch fits, no score
  floor; `all`: every software job that passes your own location, level and role filters (strong, stretch and other fits whose
  gaps are only soft ones), no score floor, best fit first. A missing or unknown value loads as "all".
* A hard mismatch is a job that breaks one of the user's own filters: its stored reasons start with `excluded word '..'`,
  `role family .. not in your targets (..)`, `location: ..` (also `location: remote only (you excluded remote)`),
  `management role`, `internship/apprenticeship`, `too senior: ..`, `too junior: ..` or `asks N+ yrs, you have X`. Such a job is
  tier other and is NEVER applied to automatically, in any scope (a job you start yourself, or answer in Needs you, is yours to decide).
  The soft lookalikes (`asks N+ yrs (stretch for X)`, `internship, you have X yrs`, `location not stated`, `location ok: ..`,
  `any location`, `remote`, `remote role`) are not hard. `matching.py` is the one source of truth: `hard_reason_gate(text)` ->
  "excluded" | "role" | "location" | "seniority" | "", `has_hard_mismatch(reasons)` (hard reasons come first in `Fit.reasons`, so only the
  first one is read) and `HARD_FIRST_REASON_LIKES` (the same list as SQL LIKE patterns on the first element of the stored JSON array).
* One source of truth in engine.py: `auto_scope(profile)`, `auto_tiers(profile)`, `auto_floor(profile)` (auto_min_score only in
  scope strong), `undecided(row)` (tier other, needs_description, no description: it waits for the description check; a
  `Store.latest_applications` row says so in `no_description`), `hard_mismatch(row)` (a stored row's first reason, or a queue row's
  `hard_mismatch` flag), `excluded_word(profile, title)` and
  `auto_fit_block(profile, tier, score, pending=False, hard=False)` -> "tier" | "filters" | "undecided" | "score" | "".
  Used by `Store.apply_candidates(tiers=, min_score=, exclude_words=)` / `count_apply_candidates` (the SQL never returns tier
  excluded, an other job waiting for its description, nor an other job whose first reason is hard), `_kick`, `_may_auto_apply`,
  `_released`, `requeue_answered` (own_fit: a filter-breaking job you answered goes out as origin "answered"), `unpark_answered`
  (leaves it to you) and `guards._fit`.
* In every scope: never tier excluded, never dismissed / applied_manually, never an exclude word in the title (guard code
  `excluded_word`), never a job that breaks your location, level or role filters, never an undecided job, never an alert verdict;
  assist verdicts go to Needs you in Auto mode; the company cooldown, cross-board duplicates, daily cap, retries and
  best-fit-first order are unchanged.
* Posting age (`Profile.max_posting_age_days`, int, default 0 = no limit; clamped to `models.POSTING_AGE_LIMITS` 0..365; a missing or invalid
  saved value loads as 0: a bool, text that is no number, or a number that is not finite): auto mode also skips a job posted before `engine.posted_since(profile, engine.clock())`, the start of the UTC
  day that many days before now, so ages are whole UTC days and a posting from the boundary day still counts. The date is the one the apply
  order uses, `jobs.sort_date` (UTC text `YYYY-MM-DDTHH:MM:SSZ`): the posting time (`posted_ts`, offsets already applied; a date without a
  time is midnight UTC), else `first_seen` (local time turned to UTC). A date in the future is never too old and a job without a usable
  date is not skipped. `engine.too_old(row, profile, now)` is the Python test of a stored row (needs `posted_ts` and `first_seen`; never
  raises); `Store._scope_where(..., posted_since=)` is the SQL test behind `apply_candidates`, `count_apply_candidates`,
  `coverage_counts` and `coverage_open_jobs` (`engine._scope_args` passes it), so a too-old job falls in the coverage row "outside" and
  the Start page count leaves it out; both tests agree on the same rows. Also held to it: `_may_auto_apply`, `_released`,
  `unpark_answered` (a LinkedIn job too: the LinkedIn lane would skip it at submit time) and, at submit time, `guards._fit` (code
  `posting_too_old`, SKIPPED, "too old to apply to automatically (posted more than N day(s) ago)", "first seen" instead of "posted"
  for a job with no posting time; checked after the exclude word and before the scorer). A job you answered in Needs you is yours and
  stays exempt, like one outside the scope: `requeue_answered` sends it as origin "answered" in Auto mode and fills it for you in
  Review mode, and `_released` keeps an ANSWERED_NOTE row (waiting for room) eligible past the limit and `_kick` sends it as origin
  "answered" (through jobwatch's browser when it has one: the extension's plan holds a queued job to the fit); the exclude-word and
  not-interested rules still apply. Known gap: the LinkedIn lane checks an answered job as auto mode's (`applyqueue._li_origin`), so an
  answered LinkedIn job past the limit ends SKIPPED there with the reason. Profile page: "Skip postings older than (days)" (number,
  0..365, clamped; a missing, blank, non-numeric or non-finite POST value such as nan or inf keeps the saved one); the dashboard line
  reads "Applying to: <scope>, posted within the last N days."
```python
# engine.py
def kick_auto_apply(store, profile=None, *, reason: str = "", wait: float | None = 2.0, limit: int | None = None) -> dict
    # -> {"queued": int, "reason": str, "started": bool}. Off -> refused (started False); checklist incomplete -> refused with the
    # missing items; Review -> queues to the visible assist lane (like start_initial_apply); Auto -> queues the best eligible waiting
    # jobs in the profile's scope (apply_candidates with a LIMIT, alert verdicts / company cooldown / cross-board duplicates skipped) best fit first
    # on the unattended lane, up to AUTO_QUEUE_CAP in flight, and nothing while Needs you holds NEEDS_QUEUE_CAP jobs; an "assist" verdict is recorded NEEDS_HUMAN at once without a worker. Bounded retry: a job whose
    # latest result is ERROR / NO_BROWSER is queued again at most APPLY_RETRIES (2) more times, RETRY_BACKOFF_S (10 min) apart;
    # NEEDS_HUMAN and SKIPPED never. Runs in a background thread and waits at most `wait` s (None = inline); started True = the
    # queueing pass ran or is still running. Lock-protected, idempotent, sets "initial_apply_started" when it queued anything.
def refill_queue(store, lane) -> dict  # the queue calls this when a lane ran dry: Auto refills unattended, Review refills assist
def start_initial_apply(store, profile, *, limit=None) -> dict   # Start button: kick_auto_apply inline -> {"queued", "reason"}
# settings (get_pacing / save_pacing keywords; older callers that only send the first four keep working)
#   apply_workers 1..10 (applyqueue.MAX_WORKERS, default 10): unattended applications at the same time
#   apply_headless 0/1 (default 1): unattended runs use a headless browser
#   strict_captcha 0/1 (default 0): 1 = never auto-submit a form that embeds ANY CAPTCHA, even an invisible one;
#                                   0 = an invisible/score-based CAPTCHA that never shows a challenge does not block, a visible one always does
#   apply_job_timeout_s 30..3600 (default 300): one application running longer is stopped; out-of-range values are clamped
#   apply_hours_start, apply_hours_end 0..23 (default 0, 0): whole hours, this computer's local time, between which jobwatch applies
#                                   on its own; equal = all day (the default: no change for existing users); start > end crosses midnight
#   apply_days 1..127 (default 127): the weekdays it applies on, a bitmask (bit 0 Monday ... bit 6 Sunday). The weekday belongs to the
#                                   day a window STARTED: 22:00 to 07:00 on Mon-Fri covers Saturday 00:00-07:00. Invalid stored values
#                                   fall back to the default; save_pacing refuses hours outside 0..23 and no day at all
#   rehearsal 0/1 (default 0): practice mode (see "Practice mode"; the Settings checkbox "Practice run" saves it)
#   trust_seen_vendors 0/1 (default 0): a vendor of apply.learned.PROMOTABLE whose confirmation you completed by hand applies by
#                                   itself (see "Learned confirmations"; the Settings checkbox "Trust the sites you completed by hand" saves it)
# journey()["apply"] adds "applying_now", "waiting", "parallel"; apply_stats() adds "applying_now", "waiting" (not in "total").

# applyqueue.py (re-exported as engine.APPLY / engine.ApplyWorker)
APPLY.submit(store, job_id, *, auto_submit=False, extra_rules=None, origin="ui") -> bool
    # origin "auto" or "answered" + auto_submit -> UNATTENDED lane: pool of apply_workers threads, a heap on apply_order_key
    # (best fit first). "answered" (a job you answered in Needs you that auto mode would not pick by itself) skips the fit and the
    # company-cooldown re-check only: a profile exclude word in its title and a company you are not interested in still block it
    # (guards.answered_block); the LinkedIn lane gets it as "auto". Everything else -> ASSIST lane: one visible browser, FIFO, waits for the human. The two lanes never wait for each
    # other. Random gap apply_gap_min..max per thread between its consecutive automatic applications.
    # Auto-refill: whenever a slot frees (a job ends) or request_refill(store) is called (dismiss / applied by hand), one
    # background pass calls engine.refill_queue.
    # Watchdog: each unattended job runs in its own thread; past JOB_TIMEOUT_S (setting apply_job_timeout_s, 30..3600, default
    # 300) it is recorded ERROR (so the bounded retry may pick it up), its slot goes to the next job, and its stop flag is set:
    # run_apply(should_stop=...) closes the browser at the next step or wait. The job is not queued again until its thread ended.
APPLY.status() -> {"current", "detail", "queued", "running", "workers": [{"lane", "worker", "job_id", "label", "since", "detail",
                   "vendor", "resume_at" (only while pausing between applications)}],
                   "lanes": {"unattended": {"running", "queued", "threads", "max_threads", "refilling", "cap", "hold",
                                            "breakers": [{"vendor", "label", "fails", "until", "text"}]},
                             "assist": {"running", "queued"}}}
APPLY.heal() -> int  # threads started for waiting jobs no thread is left to take, and every waiting worker woken, so a window that
                     # just opened, a raised cap or a freed vendor slot is seen at once (engine.apply_tick calls it every minute)
APPLY.breakers() -> {vendor: {"fails": int, "until": epoch the pause ends, 0 when not paused now}}   # in memory; stop() / restart clear it
APPLY.paused_vendors() -> set[str]   # vendors whose waiting jobs cannot start: breaker open, or its probe job running
APPLY.live_ids() -> set[int]; APPLY.lane_load(lane) -> int; APPLY.release_orphans(store, older_than_s) -> list[int];
APPLY.request_refill(store)

## Extension routing (ext/health.py, engine.py)
* Settings keys: `ext_seen_at` (epoch seconds of the last authenticated request: pair, ping or next; written at most every 30 s, a
  changed phase at once), `ext_beat` (`{phase, host, job}` of the last ping), `ext_beat_since` (when that beat last changed),
  `ext_grace_until` (set at the start of jobwatch:
  the extension has `SILENT_S` to show up), `ext_routing` (default on; false keeps automatic jobs on the server's browser),
  `ext_queue` (job ids), `ext_fill_only` (job ids among them the extension fills but never submits: `ext.queue.add(store, id,
  fill_only=True)` sets it, any other `add` and every `remove` clear it, `ext.queue.fill_only(store)` reads it), `ext_need_access` (`{host: epoch seconds}`: sites the extension parked a job for because it has no access
  there yet; names from the `hosts` list of a `needs_human` result, at most 3, each a plain DNS name (`ext.queue._DNS_NAME`, `www.`
  dropped); an entry is cleared by a ping with phase `running` on that host or an `opened` result for a job on it, and dropped after
  `NEED_ACCESS_S` = 24 h; at most 100 kept).
* `engine.ext_route(store, row)` -> `"ext"` (paired, `ext_routing` on, the job's page passes `ext.queue.site_url` and is not
  off-limits, and `ext_seen_at` is within `EXT_SILENT_S` = 300 s or the start grace is running), `"silent"` (same, but the extension
  has not been heard for longer, or `ext.health.stalled` says it is paused, or has reported "permission" for `STUCK_S` = 180 s) or `""` (not paired, routing off, a site the extension may not take, or, while
  `browser_missing()` is false, a job whose page host is in `ext_need_access`; without a browser such a job is `"ext"`, so the
  extension sets it aside in its own list and runs it again after the Allow click). Pool first (product review P1-1): while
  `browser_missing()` is false, in Auto mode, a job on a site jobwatch's own browser can fill (`engine.pool_can_apply`: the runner's
  preflight is not "alert") is `""` too, so the parallel pool runs it, not the one-at-a-time extension; a job already waiting in the
  extension's queue (`queued=True`) stays during the start grace (`engine._ext_grace`), then `reroute_ext_jobs` hands it to the pool
  (the working job and leased jobs stay as before). Review mode and jobs you send yourself still go to the extension. As every board
  jobwatch queues automatically is one the pool fills, a paired extension gets automatic jobs only when this computer has no
  browser for jobwatch. `engine._send` uses it:
  `"ext"` -> `ext.queue.add` and `set_application(QUEUED, "waiting for the extension")` (not when the daily cap, counting what
  waits in the queue, is used up); `"silent"` -> the server runner, or NEEDS_HUMAN "the browser extension has not responded: open
  Edge" (or "...is paused: clear Pause in its popup" / "...is waiting for site access: click Allow in its popup") when `browser_missing()`; `""` -> the server runner,
  or, when `browser_missing()`, NEEDS_HUMAN with `NO_RUNNER_NOTE` "Pair the browser extension (Settings, Browser extension) or install
  Playwright" (`NO_RUNNER_PAGE_NOTE` when paired with routing on but the extension cannot take the page), recorded as a `no_browser`
  attempt, no server run and no NO_BROWSER retries; such jobs count toward `NEEDS_QUEUE_CAP` in both modes. Jobs in the extension queue count in `_room`,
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
* `engine.browser_missing()`: Playwright is not importable, or none of the browsers `runner.launch_browser` starts is on disk:
  Chrome where Playwright looks for its `chrome` channel (`engine._browser_paths()`: `/Applications/Google Chrome.app/...`
  on macOS, `/opt/google/chrome/chrome` on Linux, `%LOCALAPPDATA%` / `%PROGRAMFILES%` /
  `%PROGRAMFILES(X86)%` `\Google\Chrome\Application\chrome.exe` on Windows; Edge is never used, so a computer with only Edge has no browser for jobwatch), or a
  `chromium*` folder in Playwright's browsers folder (`PLAYWRIGHT_BROWSERS_PATH`, `0` = inside the package, else the per-OS
  `ms-playwright` cache). Filesystem only: nothing is launched or downloaded. `engine.playwright_installed()`: the package alone is
  importable. The dashboard's Applying block (`routes/dashboard.runner_notice`) says nothing while a browser is found or a paired
  extension with routing on was heard within `EXT_SILENT_S` (or the start grace runs); else "Filling forms needs Playwright, which
  is not installed..." when the package is missing, or "Playwright is installed, but no Chrome was found on this
  computer..." (install Chrome, `python -m playwright install chromium`, or pair the extension) when only the browser is.
* Release (`engine._released`, at the top of every queueing pass, so the minute tick picks them up): jobs whose latest row is
  NEEDS_HUMAN with `NO_RUNNER_NOTE`, `NO_RUNNER_PAGE_NOTE`, `ANSWERED_NOTE` or one of the silent / paused / access notes above, or
  NO_BROWSER with a note starting "Playwright is not installed", go back among the candidates (same eligibility as
  `apply_candidates`; not dismissed or applied by hand, in the profile's scope (`auto_fit_block`, `excluded_word`, `too_old`), applyable; not an assist verdict in Auto
  mode) once something can run them: a browser for jobwatch, or `ext_route` "ext". They pass the alert-verdict and
  `company_block` tests (their own row does not cool their company), not the Needs you cap, and keep the queue's room limit.
* `engine.ext_health(store)` -> `{"state", "text", "banner"}`: `unpaired` "Not paired", `permission` "Extension needs site access for
  <host>: click Allow in its popup or side panel", `filling` "Extension is filling <host>", `paused`, `waiting` "Waiting for the
  extension: open your browser" (queue not empty, nothing heard for 90 s), `access` "Jobs on <hosts> wait in Needs you for site
  access: click Allow all job sites (or Allow) in the extension's popup and it runs them again" (an idle beat within 90 s while
  `ext_need_access` holds a site), `quiet` "Extension last seen N min ago", `unseen`, `ok` "Extension connected". `banner` is true for the states shown at the top of Applications, Needs you and the dashboard; the
  QUEUED row of a routed job carries the text as its note while it is a banner state.
* `POST /settings/extension/routing` (`enabled` = 1 or 0).

## Apply queue model (queuesets.py, applyqueue.py, engine.py)
* **One set of numbers.** `queuesets.queue_sets(store, live=None) -> QueueSets`, built from `Store.latest_applications()` (the latest
  application row of every job joined with the job's state) and `ApplyWorker.live_ids()`. Needs you = latest row NEEDS_HUMAN and the job
  not dismissed / applied by hand (jobs waiting on a resume suggestion or handed to the extension stay in), best fit first. Queued =
  latest row QUEUED and live in this process. Stalled = latest row QUEUED but not live (listed as "Stalled", never counted as Queued).
  The nav badge, `/api/status` `counts` (`needs_you`, `queued`, `running`), the Applications chips AND list (same snapshot: a chip's
  number is the length of its whole list, over every page), the Needs you page, the dashboard strip, Queues and funnel,
  `engine.queue_status`, `apply_stats` and
  `journey` all read it. A NEEDS_HUMAN row of a dismissed or hand-applied job is shown nowhere in the tracker.
* **Order.** Best fit score first, then the newest posting (first_seen when unknown), then id, in SQL (`apply_candidates`,
  `score DESC, sort_date DESC, id DESC`) and in `engine.apply_order_key`. The per-company cooldown goes to the best-scoring role of a
  company in a queueing pass. In scope "strong", `Profile.auto_min_score` (default 70, 40-100; strong fits start at 70) is the lowest
  score applied to automatically (`engine.auto_floor`: `_may_auto_apply`, `apply_candidates(min_score=)`, the retry path).
* **Sizes.** `AUTO_QUEUE_CAP = 50`: jobs waiting or running in the unattended lane (Review mode is also held to the daily cap, because
  its forms open one at a time in your browser). `NEEDS_QUEUE_CAP = 50`: at that many jobs in Needs you nothing more is queued. The
  daily cap is checked when a worker is about to take a job: over it the rows stay QUEUED and resume after midnight
  (`lanes.unattended.hold`: "daily cap reached (N of M applied today), resumes at midnight"; also `/api/status` `applying.hold`
  and the dashboard's Applying panel, "Waiting: ..."). A worker looks `LOOKAHEAD` (30) entries deep for a job whose form vendor
  has fewer than `VENDOR_LIMIT` (5) running. A slot freeing, a dismiss or "I applied" asks for a refill pass.
* **Applying hours.** Settings `apply_hours_start`, `apply_hours_end`, `apply_days` (see "settings" above; default always on).
  `engine.apply_window_open(store)` false means: `ApplyWorker._pick_locked` takes nothing from the unattended heap (origin "auto" and
  "answered", so a job you answered in Needs you waits too); running jobs finish, waiting jobs stay QUEUED (not failed, not orphaned)
  and start when the window opens (`apply_tick` calls `APPLY.heal()` every minute, which wakes every worker; saving the settings
  pokes them); the hold is `engine.apply_window_text`. The daily cap is said before the window, in `_pick_locked` and in
  `queue_blockers` alike. The workers read the settings with the queue lock released (`ApplyWorker._window_hold`), so `status()` never
  waits for them. A worker that picked a job and then paused between applications looks again after the pause: a window that closed
  meanwhile (or a vendor that was paused) puts the job back in the heap, still QUEUED, its slot released. In Auto mode `_kick` /
  `kick_auto_apply` / `refill_queue` queue nothing while the window is closed (the reason, `{"queued": 0, "reason": <window text>}`,
  is also the `last_kick` line), so the 50-job cap does not fill with jobs that cannot start (that includes the jobs the pass would
  have routed to the browser extension or the LinkedIn lane). `requeue_answered`, which `apply_tick` reaches every minute through
  `unpark_answered`, does not hand an answered job to the extension (where Auto mode submits) or to the LinkedIn lane while the
  window is closed: a job the extension would take waits in Needs you with `ANSWERED_NOTE` and the first `_kick` after the window
  opens sends it; a LinkedIn job (which `_kick` never queues) is "kept", and `unpark_answered` leaves it out until the window opens, so
  the minute tick sends it then. Jobs for jobwatch's own browser are queued and wait in the heap. Jobs already waiting elsewhere
  (review F11), in Auto mode only, with the same hold text: the extension's `_offer` (web/routes/ext.py) skips a job jobwatch routed
  there (latest row QUEUED, not fill-only) while the window is closed, logged once per closing ("Jobs waiting for the browser
  extension wait for the applying hours too: <window text>"); the LinkedIn lane holds a job Auto mode sent (auto_submit, origin
  "auto") with `linkedinlane.auto_hold` as its hold, and a job you started behind it still goes (once the mode is not Auto such a
  job is released and runs with Submit off: `LinkedInLane._do` sends nothing for an Auto mode job outside Auto mode or with
  practice on). Never held by the window: the
  assist lane (a job you start yourself, Review mode), jobs you sent to the extension yourself, fill-only jobs and LinkedIn jobs you
  started. `queue_blockers` says it (code `window`, Auto mode) even with nothing queued, after the daily cap.
* **Circuit breaker** (`applyqueue.BREAKER_FAILS = 5`, `BREAKER_HOLD_S = 30 * 60`, `engine.clock`). Per form vendor (the key of
  `VENDOR_LIMIT`), unattended runs only. Only the site's failures count: a run whose latest row is ERROR with a note that starts with
  one of `applyqueue.FORM_FAILURES` (the form could not be read or did not load, the watchdog stopped the run because the page did not
  respond, a browser `TimeoutError`, `TargetClosedError` or Playwright `Error:`) adds one to the vendor's count. Any other ERROR is
  jobwatch's own or this computer's (an exception `_record_error` wrote, a crash, a database or file error) and counts neither way,
  so a bug here never pauses a vendor; NO_BROWSER is the same. SUBMITTED, UNCONFIRMED and FILLED reset the count; NEEDS_HUMAN, SKIPPED
  and a cancel change nothing. At five in a row the vendor's waiting jobs are skipped by `_pick_locked` for `BREAKER_HOLD_S` (other
  vendors keep going, the skipped jobs stay QUEUED, and they do not use up `LOOKAHEAD`). When the pause is over exactly one job of the
  vendor is let through (the probe; the vendor's other jobs wait while it runs): SUBMITTED / UNCONFIRMED / FILLED closes the breaker,
  a failure of the site opens it again for another `BREAKER_HOLD_S`, any other result frees the probe's place for the next job. A job
  already running when the breaker opens finishes normally; its failure is counted but does not lengthen the pause. State is in
  memory (`APPLY.breakers()`); a restart and `APPLY.stop()` clear it. The assist lane is never held by it and its results are not
  counted.
  A paused vendor does not use up the places of the others: `APPLY.paused_vendors()` (breaker open, or its probe running) and
  `APPLY.lane_load` leave the paused vendor's waiting jobs out of the count `engine._room` measures against `AUTO_QUEUE_CAP` (and the
  worker's refill check), and `_kick` queues no new candidate (also no retry of a failed job) of a paused vendor in Auto mode, by the
  same vendor key as the pool (`ext.reasons.vendor_of`); when nothing else is left its reason says so. Review mode ignores breakers.
  The hold says it: one sentence per open breaker ("Applications to Greenhouse failed 5 times in a row and are paused for 30 min.",
  minutes left), joined, then "Other sites keep going." once; it is `lanes.unattended.hold` while jobs of a paused vendor wait (also
  when other vendors' jobs are running), so `/api/status` `applying.hold`, Applications, Needs you and the dashboard show it through
  the existing hold line. `/api/status` `applying.breakers` and `lanes.unattended.breakers` list the open ones.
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
* **Before the Submit click.** When the server runner reports `on_record("submitting")`, `applyqueue` writes UNCONFIRMED
  `SUBMIT_CLICKED_NOTE` ("Submit was clicked but jobwatch stopped before the result was seen: check the employer's confirmation
  email before applying again"), so a crash or kill after the click leaves a final row: recovery (QUEUED only) and the bounded
  retry (ERROR / NO_BROWSER only) never pick the job again, it shows as Not confirmed, and `applications_today` counts it once
  (distinct jobs). The run's result then overwrites it (SUBMITTED, UNCONFIRMED, NEEDS_HUMAN); a Submit click that timed out
  with no form request sent during the click (`runner._form_post`: POST / PUT / PATCH, resource type document / xhr / fetch,
  to the page's registrable domain or a `sites.EXTENSION_HOSTS` vendor, not matching `runner._TELEMETRY_RE`; beacons, pings,
  analytics, error reports, CAPTCHA reloads, other sites and requests before the click never count), the address unchanged
  and the form still there (`runner.SUBMIT_NOT_CLICKED_NOTE`: something covered the button) comes back as NEEDS_HUMAN and is
  stored over the mark, so the job is in Needs you; any other error the click raises (the target closed, a generic error) is
  judged the same way, never re-raised as a retryable ERROR, and a page that can no longer be read counts as gone; a timeout or
  error after such a request, an address change or the form going away
  comes back as UNCONFIRMED `runner.SUBMIT_MAYBE_SENT_NOTE`
  ("Submit may have been sent: check before applying again ...") and is never retried; an ERROR or NO_BROWSER result after the click is stored as UNCONFIRMED with that note, and neither the watchdog nor an exception writes ERROR over it
  (`applyqueue._clicked`). The extension reports no stage before its Submit click (`ext.outcome.STAGES`), so its lane has no such
  row.
  Known benign window: the runner checks `should_stop` and then emits "submitting" (`runner._emit`), while the watchdog sets the
  stop flag, reads `_clicked` and writes ERROR. When the watchdog fires between the runner's check and its mark, the watchdog's
  ERROR can land just after the mark. The runner still clicks; its wait then stops at once and returns UNCONFIRMED, which `_do`
  stores last, and while the thread runs the job sits in `_abandoned`, so no queueing pass retries it. Only a process crash in
  that gap of a few milliseconds would leave the ERROR row. This is not guarded further.
* **Status line.** `engine.queue_blockers(store, profile=None) -> {"code", "text", "resume_at"?} | None`: applying off, checklist
  incomplete, no browser, daily cap reached (with the resume time), Needs you full, applying hours closed (Auto mode, code `window`),
  pacing until HH:MM, the apply queue's hold (code `hold`: vendor limit, a paused vendor), waiting for the extension,
  else the last queueing pass (settings key `last_kick`). Shown on Needs you and the dashboard Queues. "No browser" is said only
  when the extension cannot stand in: not paired or routing off ("pair the browser extension (Settings, Browser extension) or
  install Playwright"), or paired but not heard within `EXT_SILENT_S` ("...the browser extension has not responded: open your
  browser"). With jobs in the extension queue the line is the `paused` / `permission` / `access` health text, "The browser
  extension has N job(s) to work through, one at a time." while it is heard from, else "Waiting for the browser extension to pick
  up N job(s): open your browser." With the extension queue empty, a paired extension in health state `permission` or `access`
  still gives that health text (code `extension`). Then code `questions` when jobs in Needs you wait on grouped questions
  (`engine.question_blockers`): "N job(s) in Needs you wait for your answer to M question(s): answer each once there and jobwatch
  applies to all of them." Shown on Applications (`#apps-status`), Needs you and the dashboard Queues.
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
    # The vendor check is continuous (runner._Watch): from the first goto every main-frame navigation the vendor check refuses
    # (vendor_page_ok against the address opened, from the fill on also against the page the fill started on) flags the run,
    # and vendor_page_ok is checked again before every field, every file choice, every extra required checkbox and right before
    # the Submit click; a move -> NEEDS_HUMAN MOVED_NOTE and a warn, nothing further typed, chosen or clicked. Only the page
    # being filled is ever touched: popups and other tabs are ignored, iframes are never filled.
    # Uploads (_upload): the named input, else the one whose own name / id / data attributes / aria-label / label say it is for
    # this file (_file_role: resume, cover, photo, other such as a transcript); an input that says nothing takes the resume only
    # when it is the page's only file input; a cover letter only a cover-letter input. Attached only on positive evidence: the
    # input holds the file, or the control's own containers (up to the form, never one holding another file input) show its
    # name with no refusal; a visible alert / status / live region / toast / error / notification box with upload-failure
    # wording, or naming the file next to a refusal word, fails the field.
    # Page sense after load (classify_page): captcha -> NEEDS_HUMAN [captcha]; account wall (password field or "sign in to
    # apply" without a file input) -> NEEDS_HUMAN [login]; "no longer accepting applications" on a page that is not a form ->
    # SKIPPED (CLOSED_NOTE); no form -> an embedded form frame's address is opened, else the one Apply button / link
    # (APPLY_BUTTON_RE, never "apply with" another site; a new tab is followed; _may_follow: the same origin, else https on
    # the default port to the same registrable domain, the whole host under shared hosting (runner.HOSTING_SUFFIXES: github.io,
    # amazonaws.com, notion.site, ...) and one label below a country second level (runner.SHARED_SUFFIXES: co.uk, ...) being
    # the site, or a vendor host in sites.EXTENSION_HOSTS; an address holding a backslash or a control character is never
    # followed; extension/src/shared/denylist.js carries the same two lists, tests/apply/test_shared_hosts.py keeps them
    # equal). Files are filled first, then the DOM is let
    # settle (MutationObserver quiet 400 ms, at most 4 s; a fixed wait without script support) and every text field is read back.
    # A city text fill on a type-ahead (Fill.context) types each location.queries entry key by key (press_sequentially),
    # polls the suggestions up to PLACE_WAIT_MS, clicks only location.pick's unique winner (or the place_choices entry for this
    # host and query) and remembers a pick made among several (answers.remember_place); otherwise FillError naming why
    # ("several places match your city: add your region") -> NEEDS_HUMAN "missing: Location (City) (...) [unfilled field]".
    # A location box without that context (Lever's `_fill_lever_location`, `pick_in_combobox(loose=True)`) types each
    # location.spellings entry in turn; for a city listed under several names only location.pick's winner for that city
    # counts ("Bangalore" -> "Bengaluru, Karnataka, India", never "Bengaluru Rural, ..."), else "option not found: ...".
    # Right before Submit, _empty_required(before_submit=True) reads every visible, enabled control marked `required` or
    # aria-required="true" (native input / select / textarea, role radiogroup / combobox / textbox / checkbox); one that is
    # empty, unchosen or unticked -> NEEDS_HUMAN "missing: ... [unfilled field]". Each required checkbox counts alone; radios
    # by name, or without one by their closest fieldset / role=radiogroup; a role=combobox by its descendants' value, a
    # placeholder ("Search...") being empty. should_stop is checked once more, then
    # on_record("submitting", {url}) is emitted right before the Submit click (the caller may mark the row so a crash never
    # applies twice). The click uses no_wait_after=True; while it runs (and only then) it records form requests (_form_post:
    # POST/PUT/PATCH as document/xhr/fetch to the page's site or a vendor host, never telemetry, beacons or pings). A click that
    # times out after such a request, an address change or the form going away -> UNCONFIRMED SUBMIT_MAYBE_SENT_NOTE; otherwise ->
    # NEEDS_HUMAN SUBMIT_NOT_CLICKED_NOTE; any other click error is judged the same way (a page that can no longer be read
    # counts as gone -> UNCONFIRMED). Unattended: a form error that appears after Submit with the address unchanged ends the wait at once ->
    # NEEDS_HUMAN "submit not confirmed: the form shows an error after Submit (...)"; Submit is never clicked twice.
    # should_stop: () -> bool, checked between steps and in every wait loop; True -> browser closed, ("ERROR", STOPPED_NOTE);
    # after our own Submit click -> UNCONFIRMED (never ERROR, which would be retried). Default None: unchanged behaviour.
```
The human finishes NEEDS_HUMAN jobs through the existing assist flow (job page / Needs you), which runs in the assist lane.

## Unattended overnight safety (power.py, instance.py, cli.py, applyqueue.py, engine.py, guards.py)

* **Keep awake** (`power.py`). One daemon thread (`jobwatch-power`, started by `cli.main`, stopped at shutdown) wakes every
  `TICK_S` (20 s). While `power.wanted(store)` (Auto mode, and a job is running, or one waits while the applying hours are open and
  the daily cap is not reached) it calls `SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)` on Windows, always from that
  thread (the request belongs to the calling thread), and `ES_CONTINUOUS` alone when the work ends or jobwatch stops. Events, once per
  change: "Keeping this computer awake while applying" / "No longer keeping the computer awake". The display may still turn off;
  closing the lid or the power button still sleeps (Windows does not let a program prevent that). Other systems: nothing is called.
* **Sleep gaps.** `power.asleep_for(elapsed, tick)` is a wait that took over 3 ticks and over `GAP_MIN_S` (180 s): the keeper logs
  "The computer was asleep or paused for about N minutes". The apply watchdog (`ApplyWorker._guarded`, clocks `wall_clock` /
  `mono_clock`) moves a running job's deadline on by the sleep (never past a full time limit from now), so a wake-up does not time
  out every job; a job that ran across a sleep counts neither way for its vendor's breaker (`slot["slept"]`).
* **One jobwatch per data folder** (`instance.InstanceLock`, file `jobwatch.lock` in `paths.home()`): taken in `cli.main` before the
  store is opened (`--once` too) and held for the process's life; the operating system drops it when the process ends, crash
  included (Windows: `msvcrt.locking` on one byte at `LOCK_OFFSET`; elsewhere `fcntl.flock`). The file holds `{"pid", "port"}`; the
  port is written once the page listens. A second start prints "jobwatch is already running at http://127.0.0.1:PORT/", opens it
  (not with `--no-browser`) and exits 0 (`--once`: exit 1) without a store, a server or `recover_interrupted`. When the port was busy
  and the server moved to the next one, cli prints and logs that the browser extension only talks to 8765. On Windows the server
  binds with `SO_EXCLUSIVEADDRUSE` and without `SO_REUSEADDR`. While this process holds the lock (`instance.held_here(home)`),
  `web.server.make_server` tries the preferred port again every `PORT_RETRY_S` (0.5 s) for up to `PORT_WAIT_S` (10 s) before the
  next one (a just-closed jobwatch's exclusive bind lingers on Windows); without the lock it moves on at once.
* **A browser that will not start holds the lane.** An unattended run whose browser would not start (`run_apply` NO_BROWSER with
  a note starting `applyqueue.LAUNCH_FAILED`, "could not start Chrome/Chromium") is recorded ERROR with `db.STALE_QUEUED_NOTE`
  (back to waiting, not an attempt). `LAUNCH_FAILS` (3) in a row hold the unattended lane with `LAUNCH_HOLD` ("jobwatch could not
  start Chrome: <error>; applying waits and tries one job again every 5 minutes.", the lane's `hold`, logged once as a warn);
  every `LAUNCH_RETRY_S` (300 s, engine.clock) one job tries again. A run whose browser opened (an "opened" record, or SUBMITTED,
  UNCONFIRMED or FILLED) clears it; stop() clears it.
* **A clean stop spends no attempt.** `ApplyWorker.stop` and the LinkedIn lane's stop paths record waiting, never-started jobs as
  ERROR with `db.STALE_QUEUED_NOTE` (a release; not an attempt, eligible again at once), as a restart does.
* **Daily cap per night.** With applying hours that cross midnight (start > end) the cap day starts at the start hour
  (`engine.cap_day_start`; `Store.applications_today(statuses, since=)`), so 22:00 to 07:00 is one cap day; the hold then reads
  "Daily limit reached: N of M applications since 22:00. jobwatch carries on at 22:00, ..." (`CAP_NIGHT_TEXT`) and `queue_blockers`'
  `resume_at` is the next start. Every other window keeps the calendar day.
* **Checks that cannot run fail closed** (Auto decisions). `daily_cap_reached` -> True (`CAP_CHECK_FAILED`, also the hold);
  `apply_window_open` -> False, `apply_window_text` -> `WINDOW_CHECK_FAILED`; each logged once until it works again
  (`engine._failing`). A recheck for origin "auto" / "answered" (`guards._fit`, `guards._company`, `guards.recheck`,
  `applyqueue._recheck`) that raises is `guards.CHECK_FAILED`, recorded as ERROR "..., left for later" (the bounded retry tries it
  again; never a breaker failure); a job you started yourself is not held by it. `load_profile(strict=True)` raises when the profile
  file exists but cannot be read (tried 3 times); the default `load_profile()` then returns the defaults (applying off) and
  `apply_tick` logs `PROFILE_UNREADABLE_TEXT` once. The daily cap and the unattended recheck use the strict read.
* **Durable Submit mark.** `PRAGMA synchronous=FULL`: every commit, the UNCONFIRMED mark written right before a Submit click
  included, is on disk before the click.
* **Stall alert.** `apply_tick` -> `_watch_stall`: Auto mode, applying hours open, daily cap not reached, `count_apply_candidates` > 0,
  nothing waiting or running in jobwatch's lanes (nor in an extension that answers) for `STALL_S` (10 min), and the last queueing pass
  did not name a reason to wait (`last_kick["wait"]` in `STALL_WAITS`: window, breaker, cooldown, retry, none) and no vendor is paused
  -> one event "Applying looks stalled: <queue_blockers text>", again only after something ran.
* **Submit clicked once.** `engine.submit_clicked(store, job_id)`: the history holds SUBMITTED or UNCONFIRMED (also when a later
  NEEDS_HUMAN or a watchdog ERROR replaced it). `_kick` never retries such a job; `requeue_answered(..., apply_again=ids)` keeps it
  ("kept") unless its id is in `apply_again` (the owner chose to apply again). Views: call `submit_clicked` to warn, and pass the id in
  `apply_again` only after an explicit confirmation.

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
(`UNUSUAL_DESC_BUDGET` 300, setting `unusual_desc_budget` 0..2000), also on a first scan; a market sweep spends the rest on stored
rows still waiting for a description check (`Store.unusual_pending`, newest first: every row `engine.undecided` calls waiting,
tier other + needs_description + no description + not dismissed, so a normal title with two soft gaps is drained too; it skips
the sources stopped this cycle in the query, the jobs tried this cycle and the jobs not due again). New jobs whose fit needs a
description spend `DESC_BUDGET` (150 per cycle); an empty answer never becomes a description (the job keeps its first fit).
Description fetches go through `_fetch_descriptions`: a pool of `DESC_WORKERS` (6) fetches at once, at most
`DESC_PER_SOURCE` (3) per source and one at a time for `DESC_ONE_AT_A_TIME` sources (workable); a source that answers HTTP
429/403 (an exception with `.status`) or fails `DESC_FAILS_IN_A_ROW` (3) fetches in a row (an error or an empty description)
gets no further fetch that cycle and its jobs are left untouched. A posting that answers 404/410 (`sources.get_description` raises
the `net.HttpError`) is gone: it says nothing about its source and is no failure. Every job whose fetch ended without text is
remembered in `Store.desc_retry` (in memory, job key -> `engine.clock` time, at most `DESC_RETRY_MAX` 50,000, oldest dropped first)
and not asked again for `DESC_RETRY_GONE_S` (24 h, gone) or `DESC_RETRY_FAILED_S` (6 h, 5xx, timeout, empty, a source without
descriptions); 429/403 are not remembered by job. Only the fetch runs on the pool: budgets, `unusual_tried`
(a failed or empty fetch is not retried in the cycle), re-scoring and every store write happen on the calling thread;
`_score_new` still scores and lists jobs in input order; should_stop is honoured between completions. A stored row re-scored into strong/stretch alerts once (state new,
no application) and goes through `_may_auto_apply` / `_queue_auto`.
```python
def unusual_status(store) -> dict             # {"pending": int, "fetched_last_sweep": int}; never raises
def resume_suggestions(store) -> dict         # {"has_resume": bool, "items": [{key, label, value_preview (<= 60 chars),
                                              #   confidence, evidence, needs_confirmation}]}; resume_infer.pending_suggestions
def accept_resume_suggestions(store, keys: list) -> str   # applies only those keys (never over a set value), saves answers,
                                              # returns a flash sentence without values; unknown keys noted; never raises
# db.py: Store.unusual_pending(limit=None, *, skip_sources=(), skip_keys=()) -> list[dict], Store.count_unusual_pending() -> int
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
Site access: `extension/manifest.json` `host_permissions` is `http://127.0.0.1:8765/*` followed by
`sites.extension_host_patterns()` (`https://*.<domain>/*` from `sites.EXTENSION_HOSTS` for every vendor whose `site_levels` row
applies or fills by itself: Ashby, Greenhouse, Lever, Recruitee, Workable; not the `sites.TENANT_HOSTS` vendors Breezy, Personio
and Teamtailor, whose companies each have a subdomain of a shared host), so those application pages need no Allow click
(`tests/ext/test_hosts.py` fails when the two drift or a pattern is a never-automated site). Every other https site stays
`optional_host_permissions` (`https://*/*`): the popup and side panel offer **Allow all job sites** from the first run while it is
not granted (`status().allSites`), and **Allow** per site for a job set aside.
`/api/ext/*` is JSON only, bearer token (`ext.pairing`: one-time code -> token, pinned `chrome-extension://` Origin), no
cookies or CSRF token, rate limited (`ext.guard.State`). Endpoints: `POST pair`, `GET ping` (optional query `phase` =
`idle|permission|running|paused`, `host` = a lower-case DNS name, `job` = a job number: the heartbeat; any value that is not one of
those is a 400 and records nothing; a ping naming a job in the queue renews its lease; the extension says `permission` while
it waits for an Allow click on the job's site, or on a frame of another site when no frame it may reach holds a form
(`tasks.waitingFrames`: a CAPTCHA widget beside a form being filled is not a wait)), `GET next` (long poll on the
extension queue `ext.queue`, leased per job for `guard.LEASE_S` = 120 s: four 30 s heartbeats; the queue holds the jobs you sent
and the ones routed by `engine._send`), `POST plan` (`ext.plan.build`: page fields -> fills with the same resolver
rules), `GET resume` (`ext.files`), `POST result` (`ext.outcome.record`: stages only move forward), `POST harvest`
(`ext.outcome.harvest`: result-page links -> `engine.add_leads`), `POST learn` (`ext.learn.candidates` -> `answers.add_pending`:
answers the user typed into a handed-back form). A learned answer is `{match, answer, kind, options, label, company, learned}`
and becomes a saved rule at once (listed under Profile, Remembered answers, with "learned from your typing at <company> <date>",
and removable there; anything taken clears `app.plan_cache`, so Needs you stops asking it); one that would change the answer a saved rule already gives carries `pending: true` and waits in
`answers.pending_rules` until `POST /needs-you/learned/<i>/approve` (the same answer again is dropped; approving makes it a
rule the person saved: `exact: true`, no `learned`, so the `MAX_LEARNED` cap never drops it). See "Remembered answers"
below for how a saved rule with `options` matches. `resolver.learn_block` lists what is never learned (demographics,
work authorisation, pay, consent, identity numbers, employer relationships, essays, self-ratings, questions naming the employer,
legal questions, attestations and e-signatures, signing with a typed name, pending charges, health conditions, public officials,
military service, union membership, conflicts of interest, garden leave, and every question whose reuse class (`resolver._reuse_class`) is not "plain",
which includes every question off the allowlist `resolver._PLAIN_CONCEPTS`). The extension also sends an answer chosen by
mouse in a custom widget (react-select, role=radio / option, Yes / No buttons) when a trusted click landed inside the entry and
its value differs from both its hand-off value and its value at the first click (`content/learn.js`).
Off-limits hosts are never offered or harvested.
What the extension sends (`content/learn.js`, `background/tasks.js`): after a hand-off, only the values of fields the person
touched with a trusted input, change or click outside the helper's own actions (a value the site or an autofill put into an
untouched field is never sent; never a password, file or hidden field, never a private autocomplete token), as a final report on
a trusted Submit click or a form submit. On `pagehide` and as a draft (`{answers, draft: true}`, on each trusted `change`) only
the fields whose trusted `change` fired are sent, so text half typed in an abandoned tab never becomes a rule. The service worker keeps one slot per handed-back tab in session key `learn`
(`{<tabId>: {jobId, until, draft, sent, closed}}`, the newest `LEARN_SLOTS_MAX` = 10, each `LEARN_WINDOW_MS` = 30 min) and handles
every slot change one at a time: a draft is only kept; a final report is sent unless it equals what that slot already sent (a
failed send is kept as the draft); closing the tab sends a kept draft first, then keeps the slot `LEARN_CLOSE_GRACE_MS` = 5 s for
the page's last report. A tab closed while the helper was still filling opens no slot.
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
A `POST plan` fill is `{ref, action, value, option_value, source, confidence}`; `confidence` is the lower of the source's score
and the resolver's `Fill.confidence`. A fill in the review band (0.55 up to 0.75) also carries `review: true` (absent otherwise)
and its field is listed in `missing` with category "check the closest match (<option>)", so `submit_allowed` is false and the
reason names it: in every mode the extension fills it (it does not read `review` and highlights nothing) and hands the job to
the person (Needs you); the server runner (`run_apply`) returns NEEDS_HUMAN before opening a browser whenever `plan.missing`
is non-empty. An optional field below 0.75 gets no fill. A field the page does not label is named from its placeholder (not an "e.g." example), else its name / id in words
without the words most of the form's fields share (`labels.common_tokens`); an unlabelled select right after the city is the
state / province, and two fields labelled "Name" become first / last name when their own signals say so (`labels.rationalise`).
A text fill answered with the profile city also
carries the optional key `context: {city, country, region?}` (from the profile; absent unless city and country are set; `region`,
the profile state or region, only when set). The extension uses it only when a location type-ahead offers several suggestions
for that city: it keeps those whose first comma part is the city and whose other parts name the country (the name groups of
`extension/src/shared/options.js` apply, so "United States" matches "USA"); when several are still left and `region` is set, it
keeps those whose other parts name the region, by name or by its state code (USPS, Canada Post, Australian and ISO 3166-2:IN
codes, so "IL" matches "Illinois"). More than one left means no pick: "More than one place matches your city: add your state or
region to your answers." without a region, "More than one place matches your city and region." with one. Never the first one.
That context also carries `queries` (location.queries: the city, then "City, Region", then "City, Country", each in the
profile's spelling first and then the city's other listed names) and, when a
suggestion was chosen before on the page's host for one of them, `remembered: {query: option text}` (answers `place_choices`).
The extension does not read `context.remembered` yet (`content/fill.js`) and never stores a pick it makes, so remembered
picks are used and saved by the server runner only.
A suggestion of only two parts ("Springfield, IL") counts for the country when no suggestion names it, and is then kept only if
it names the region. When the city alone leaves no single suggestion, the extension types again, each time afresh: first the
optional `context.queries` (a list of strings, in order, at most 3 tried in all; absent unless the server sends it), then
"City, Region" when `region` is set; the first query with one fitting suggestion wins, otherwise the first reason stands.
A custom dropdown whose choice does not show after the click is tried once more, then reported "The choice did not stick.".
Extension side only (not in the plan protocol): a fill result may carry `seen` (up to 10 suggestion texts) for an ambiguous
choice, and the needs_human note then reads "Did not stick: <label> (suggestions: a; b; ...)." (at most 5 named;
`detail.unconfirmed` keeps the bare label). A filled value the page empties later in the run counts as unconfirmed ("The page
cleared the value after it was filled."). Field labels fall back, when the page gives no label, aria text, nearby label or
descriptive placeholder (an "e.g." example is skipped), to the text just before the field or the table cell to its left, then
the `autocomplete` token's name, then the name or id split into words without the tokens at least 85% of the form's fields share
(forms of 4 or more named fields); fields in open shadow roots are scanned (refs keep the `path:` form with an `s<i>` step).
Password inputs are never fields. In the top frame of a page without an embedded form frame (an iframe of 300x200 or more), a
page with no application form ends `needs_human` with "No application form was found on the page: it asks you to sign in or
create an account first." (a visible password field), "...: the posting says it is closed.", or "No application form was found
on the page. Its Apply button leads to <url>: open it to apply." / "...opens a new tab: <url>. Open it to apply." / "...leads
to <host>, a site the helper never acts on."; the one Apply button of the page (or a link to this posting's own `/apply` or
`/application` path) is clicked once and the page read again. A form showing a password field is never submitted ("Not
submitted because the form asks for a password, so sending it would create an account."), and a Next that leaves the field
set, headings and URL unchanged ends with "The form did not move past this step after Next.".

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

## Remembered answers (apply/answers.py, apply/resolver.py, web/routes/needs.py, ext/learn.py)
A saved rule is `{match, answer, kind?, options?, exact?, label?, company?, learned?}` in `answers.json` `rules`. Needs you saves
`match = answers.label_regex(label)` (the lowercased label without `*` and `:`, escaped) through `add_rule(match, answer, kind,
exact=True)`, which marks the rule `exact: true` (so do approved learned answers and the per-job `{match, answer, kind, exact}`
extra rules; `add_rule` then also drops a learned rule for the same wording whatever its options, and never saves a generic
follow-up, `resolver.follow_up`), the answer as given (a yes/no control as
`true` / `false`, a choice as the chosen option text, a multi-select as a list, `__skip__` for "leave blank"), and the question's
kind (none when the kind is not known). Matching, in `resolver.resolve` (saved rules still come before every profile rule):
- Reuse class (`resolver._reuse_class`) fails closed: "plain" only for a question whose WHOLE wording, after normalising and
  removing filler words (`resolver._plain_concept`, `_PLAIN_FILLER`), is fully matched by one entry of the allowlist
  `resolver._PLAIN_CONCEPTS` (profile link, name, current employer, current job title, current location, availability, work
  arrangement, how you heard, languages, driving licence, education, total experience, contact preference, employment type,
  skill experience, whose object must be a known tool or skill, `resolver._known_tool`; table and rules in docs/AUTOFILL.md
  section 7) and that no sensitive classifier flags; a label over 160 characters or 16 content words is never plain; a compound
  question (a second clause, a leftover word, a `?` / `;` / `:` inside it) and an identity-number question (`_IDENTITY_RE`:
  licence / passport / permit / SSN / national ID / Aadhaar / PAN / tax ID with `#`, ID, no or number) are never plain.
  `learn_block`, `_rule_for`, `_similar_rule` and `ext.questions.signature` all use this one class; "essay" for essays, self-ratings
  and text follow-up details that pass the same not-sensitive check; "" for everything else. Only "plain" questions are learned
  (`learn_block`) or reached by a learned rule; a "" question takes only a rule saved through Needs you, by its exact wording.
- Pattern (`_rule_for`): the rules the person saved are tried before the learned ones, so a learned rule never overrides or
  shadows one the person saved (also in `_similar_rule`). A rule saved for a label (`_whole_label`: marked `exact`, or an older
  unmarked multi-word `label_regex` pattern, one that holds an escaped space) answers only when `plain_label` of its wording
  equals the question's: "Age" never answers "Expected wage", "Travel" never "Have you travelled to Iran...?", "Full-time" never
  "Are you a full-time student on an F-1 visa?", "Name" never "Name of any relative employed by us". A hand-written pattern
  ("pets", "notice period" with a plain space) is searched in the normalised label and still matches inside a longer question;
  an older unmarked one-word rule cannot be told apart from one and keeps that behaviour until it is saved again. A rule learned
  from typing (it carries `learned`, or `label` without `exact`) answers at this step only its own wording after `answers.plain_label`, and only when the
  question being asked is plain (`_reuse_class`): "Full legal name" never answers "Electronic signature: type your full legal
  name", "Do you have any conflicts of interest" never answers "... including relatives at Acme Corp?". Other wordings reach it
  only through `_similar_rule` below. The kind must be of the same family (`text`/`textarea`;
  `select`/`bool`/`checkbox`; others only themselves), so a yes/no saved from a checkbox-style question answers a radio one. A
  rule with `options` fits the same choices, any yes/no wording of a yes/no question ("Yes, I do" / "No, I do not"; decline
  options aside), or the same choices with some left out or with only decline / other / none options added when its answer is
  still one of them; a real new choice ("Night" beside "Day" / "Evening") is another question. A text answer "Yes" / "No" picks
  the yes/no option.
- Same question in other words, only when nothing else answered (`_similar_rule`; the rule's wording is its `label`, else the
  literal text of a `label_regex` pattern, `answers.rule_label`): by class of the question (`_reuse_class`). Plain factual or
  preference questions match on the same wording after `answers.plain_label` (case, accents, curly quotes, punctuation, `*`,
  "(optional)" / "required"), on the same `answers.concept_tokens` (stop words, "please provide", "are you willing / open /
  able", url / link / profile / handle dropped; plurals and -ing folded; licence = license, driver = driving; numbers and
  negations kept; single letters kept except the articles "a" / "an" (a capital "A" after a word such as class or grade is a
  grade), so "Class B CDL" and "Class A CDL", "R" and "Go", are distinct; C++ and C# are two words (`plain_label` too), and
  U.S. / USA / United States and U.K. / UK / United Kingdom each fold to one country, also in the Needs you question groups), or for questions of four or more concept words on all but one of them with the same numbers and negations and
  no "and" / "or". Essays, self-ratings ("years of experience with X") and "if yes, please explain" details match only on the same
  concept words. Never by similarity: demographics, legal and criminal wording, work authorisation, sponsorship, visa, pay,
  consent and declarations (including background checks, non-compete, attestation), signatures and "type your name to sign",
  pending charges, health and medical conditions, public or government officials, military or armed forces service, union
  membership, conflicts of interest, garden leave and notice restrictions, security clearance, identity numbers, marketing,
  accommodation, age, relationships with the employer, questions about "this role" / "our company" / "joining us" or naming the
  employer, single checkboxes and files: those keep only the pattern match above (and the declared facts). A `__skip__` rule never
  travels to another wording, an answer that does not fit the question's kind or choices is no answer, and two matching rules that
  disagree give no answer. Provenance: "saved rule for the same question: <label>".
- Work authorisation: "the US", "(US)", "in US?" and "US citizen / resident / based / work / visa..." name the United States, so
  a home-country yes/no never answers a US question for someone living elsewhere.

Needs you for a job the extension ended as needs_human (`app_note` starting "browser extension"): the questions are the "needs
you" rows of the latest `answer_summary` event since the last `opened` (`ext.reasons.Observed` adds each missing question's
`kind` and at most 60 `options` of 120 characters to its row), then any other label in the note's "Needs your answer: a; b."
(kind unknown, so its rule has no kind), minus what the answers bank answers now; the same answer-and-remember form. Saving
re-queues the job to the extension when it is paired (`ext.queue.add`; button "Save answers and send to the extension"); answers
not marked remember are kept for the job (`job_answers`, below), so its plan gets them too; only an answer that could not be
saved is named in the flash (the extension only uses saved answers). Without a pairing, or for a job the
server ran, the server lane runs as before. A rule that could not be saved is named in the flash.

Remembered places: `answers.json` `place_choices` = `[{host, query, option, learned?}]` (at most 200; `remember_place(host, query,
option)` replaces the entry for the same host and query; `remembered_place(answers, host, query)`; `forget_place(index, host,
query)` removes it only when the entry at that place is still for that host and query; `place_choice_label(entry)` for display).

Grouped questions (`ext/questions.py`, `engine.question_groups` / `requeue_answered`, `POST /needs-you/questions`): Needs you opens
with "Questions blocking N jobs" (`views/needs.asked_section`, id `needs-asked`) when jobs whose category is question or essay
(`ext.questions.category`, the old `needs_category`) have open questions. A job's questions come only from what its last run
stored, never a fetched page: the "needs you" rows of its latest `answer_summary` since the last `opened` / `started` (the server
runner's planned stop keeps `kind` and at most 60 `options` too, `applyqueue._planned_rows`), the fresh plan-cache questions of the
jobs on the page, then the labels of its note ("missing: a; b [...]" or the extension's "Needs your answer: a; b."; a cut label that
starts a known one is dropped), minus what the resolver answers now with the answers saved for that job alone first (results
remembered per answers fingerprint, which leaves `job_answers` out, plus a hash of the job's own rules,
`questions.job_fingerprint`,
so saving one job's answers resolves only that job's questions again). Grouping key: the
resolver's `_reuse_class` "plain" / "essay" -> (class, control family, `concept_tokens`, `option_key`); everything else -> ("exact",
family, `plain_label`, `option_key`) and the group is `sensitive`; `learn_block` "consent or declaration" (judged as a text
question) marks it `consent`. A file, a question naming the employer and an essay about "this role" / "our company" stay on their
job's own form, and so does a generic follow-up whose meaning comes from the question before it (`resolver.follow_up`: "If yes,
please explain", "If other, please specify", "Please provide details", "Other (please specify)", "Additional information",
"Anything else?", "Comments"): it is never grouped, learned or remembered (the per-job form shows no remember box for it and
ignores one), and its answer is kept for that job only. Sorted by jobs unblocked, then wording, 20 to a page (`qpage`,
`routes/needs.ASKED_PER_PAGE`, the page's own pager under the form; the heading "Questions blocking N jobs" and "M questions"
count
every page). Each entry: the question as the form had it, "Blocks N jobs: <companies>",
"remember this answer for later jobs" (checked unless sensitive; absent for a consent), "skip this job" per job, and a Save
answers
button; every button submits the whole form, so any subset typed is saved. Fields `g`
(group key: 12 hex of a sha1), `a_<key>`, `rem_<key>`, `skip_<key>` (job ids), `next` (this page: the POST redirects there at
`#needs-asked`, and the page shows its flash at the top of that section, `routes/needs.ASKED_FLASH`). The POST recomputes the
groups (unknown keys
ignored); an answer that is not one of the choices is refused and named. Remembered: `add_rule(label_regex(first wording), answer,
kind, exact=True)`, then one more rule for each other wording the resolver does not answer with it, but only when no job is
skipped for that question: with a skip the answer is not remembered (the flash says "Not remembered for later jobs because you
skipped a job for it") and is kept for the other jobs, and the flash names each skipped job and says the
not-remembered answers of that form were not applied to it either; a failed save is named in the flash ("Could
not remember for later jobs, so kept for the jobs listed only: ...") and the answer is kept for those jobs instead. Not remembered
(or a consent): `{match, answer, kind, exact: true}` kept for each job not skipped for any question of this POST (`job_answers`,
below); only when that save fails do they go as extra rules with the next run. Then `app.plan_cache` is cleared and every job of
the answered groups, except a job
skipped for any question of this POST (it stays in Needs you, named in the flash), whose stored questions
are all answered now goes to `engine.requeue_answered(store, [(job id, extra rules)])` under the queueing lock: kept when it is no
longer NEEDS_HUMAN, not interested or applied by hand, applying is off, an assist verdict in Auto mode, or it needs extra rules and
`ext_route` is "ext" (the extension only uses saved answers) and no direct send applies; SKIPPED with the reason (and a log event;
never requeued again) when a profile exclude word is in its title or you are not interested in its company (`guards.answered_block`,
for every origin); else `_send` (caps, routing, guards at take time; nothing for a job already in a lane or the extension's queue); with no room, or the extension's daily cap used up, NEEDS_HUMAN `ANSWERED_NOTE` "Your answers are saved: this job
waits for room in the apply queue" (released by the next queueing pass; the route asks for one at once). The stored verdict is
first refreshed by `engine.fresh_verdict`: the "N required question(s) need you" assist verdict a job got when it was parked is
worked out again without a plan (also in `_send`, `_released` and `_needs_blocked`), so an answered job is not treated as one that
needs a person. A form with a visible CAPTCHA checkbox and open questions stores "<checkbox text>; N required question(s) need you
(...)", which that refresh leaves as assist: answering offers the visible window with the answer carried. Direct send (Auto mode, a board jobwatch applies on, a browser for jobwatch): a job auto mode would not pick by
itself (outside the scope of Profile.auto_scope, below auto_min_score in scope strong, or posted before Profile.max_posting_age_days) goes to the unattended lane with origin "answered", and a strong job with answers for
this run only goes there with origin "auto" when the queueing lock is busy or the extension would take it; neither needs room.
`POST /needs-you/<id>` in Auto mode never opens the visible window for a job requeue_answered queued or set waiting; only a "kept"
job (a person is needed, a duplicate, ...) goes to the assist lane. Jobs still missing something stay in Needs you with what is left. jobwatch never ticks a
consent on its own: a consent answer comes only from this explicit answer, for the jobs listed.

Answers for one job: `answers.json` `job_answers` = `{"<job id>": [rule, ...]}` (`answers.JOB_ANSWERS`; `keep_job_rules(by_job,
keep, load, save)` under `answers.LOCK`: a rule replaces the job's earlier one for the same `match`; `keep` =
`ext.questions.kept_job_ids(queue_sets)`, the jobs waiting in Needs you, queued, stalled, filled or failed, and every other job's
answers are dropped; at most `MAX_JOB_RULES` 40 rules per job and `MAX_JOB_ANSWER_JOBS` 1000 jobs, the job saved longest ago
dropped
first; an older file without the key loads as none). `answers.job_rules(answers, job)` (none for a dismissed or hand-applied job);
`answers_for_job` puts them before the remembered rules and leaves the key out, so every lane, the extension's plan and
`App._plan_for` use them; `ext.questions.open_questions` and `engine.unpark_answered` (once per `job_fingerprint`) count them for
that job only. Profile never lists them. The per-job form also has "Save answers" (`save_only=1`, `views/needs.SAVE_ONLY`): it
saves and opens nothing; in Auto mode, when that answered the job's last question (its stored questions and its fresh plan), the
job goes to `requeue_answered` like a grouped one; then `unpark_answered`. "Save answers and apply now" works as before and also
keeps its answers not marked remember for the job.

Profile, Remembered answers: each rule as its question in words (`rule_label`, the pattern for a hand-written one), its
answer, where it was learned, and Forget: `POST /answers/rules/<i>/delete` with `match` (the pattern shown; nothing is removed
when the rule at that place has another pattern; `answers.delete_rule`), back to `/profile#rules`. Below them "Location picks (N)"
(`views/profile.places_from`, id `places`, at most 50): each `place_choices` entry as `"<query>" on <host>` becomes `<option>`,
with Forget: `POST /answers/places/<i>/delete` with `host` and `query` (`answers.forget_place`; nothing is removed when the entry
at that place is for another host or query), CSRF checked like every POST, back to `/profile#rules`. With no rules but some
picks the section shows the picks instead of the empty state.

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
        not_interested restored released outcome    (record.KINDS; outcome is only in logs written before 2026-12-29)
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
string, fragment or credentials), plus `data.screenshot` (a file name in screenshots/sent) when `runner._confirmed` took one; an
unconfirmed submission is logged as `unconfirmed` with text "no confirmation seen".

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

## Proof of each sent application (proof.py; MVP v2 workstream D)
The application log is pruned (above); the proof is not. Table `proofs(id, job_id -> jobs ON DELETE CASCADE, time, status, data
JSON)`, index `(job_id, id)`, `CREATE IF NOT EXISTS` (no schema bump; nothing back-filled). `Store.add_proof(job_id, status,
data) -> id`, `Store.proofs_for(job_ids) -> {job_id: newest {id, job_id, time, status, data}}`.
```
proof.capture(store, job_id) -> id | None   # never raises; None unless the newest application row is SUBMITTED or UNCONFIRMED;
                                            # the same application twice (same status and row time) -> the same id
proof.record(store, job_id) -> dict         # {} for a job never sent
proof.recent(store, bucket, limit=50, offset=0) -> [record + {job_id, bucket, apply_again: False}]   # newest sent first
```
Called right after the run's last status row and its `confirmation` event, wherever a run ends SUBMITTED or UNCONFIRMED:
`applyqueue` (server runs), `linkedinlane`, `sessionlane`, `ext/outcome.record` (extension results: `submitted`, also when it is
recorded as UNCONFIRMED) and `web/routes/jobs.job_action` "applied" (marked as applied by you). A record (built from the job, the
newest application row and the log) holds: `job_id, title, company, location, url, source, description_snapshot` (the job's
description then, at most 20000 characters), `resume_name, resume_sha256` (only when the answers say a resume file was uploaded;
the hash only while the file jobwatch would send for this job, `answers_for_job` + `ext.files.checked_path`, is the one named
there, else the name alone), `answers` (the filled rows of the newest `answer_summary` between the run's last earlier status event
and its final one, so an earlier run's answers never join: `{label, answer ("" when sensitive), source: "your facts" | "saved
answer" | "AI" | "you typed", detail (the row's basis: for AI the quote it rests on), sensitive, verified, edit: "/ai-answers" for
AI, "/profile#rules" for a saved answer, else ""}`), `confirmation, confirmation_url` (the `confirmation` event after the final
status event, "" when none), `status, note, via (server | extension | you), sent_at` (that row's time), `screenshot` (a file name
in screenshots/sent while the file is kept, else ""; the page serves it from paths.sent_screenshots_dir()), and `recorded` (False:
built now from what the log still holds, for an application sent before records were written; nothing is stored then). Privacy:
the rows are the log's, so record.py's rule holds; no resume content, path or folder name is stored or returned (a note's
"screenshot: <path>" reads "screenshot taken").
Screenshot: `runner._confirmed` (every confirmation in jobwatch's own browsers: runner, generic, signed-in sites) saves one
viewport JPEG at quality 50 as screenshots/sent/<YYYYMMDD-HHMMSS>-<sha1(url)[:8]>.jpg and passes its name as
`confirmation.screenshot`; `applyqueue._log_confirmation` keeps it in the event. An UNCONFIRMED end with its page still open
(`runner._unconfirmed`: the runner's own and generic.py's `finish`) takes the same small picture and emits a "sent_screenshot"
record; the lanes pass its name to `capture(store, job_id, shot)`. A full-page screenshot is never kept for the record: where no
small picture was taken (the watchdog's stop, the LinkedIn lane, the extension, marked by you) the record has none.
capture runs `paths.sweep_sent_screenshots`.
Buckets: `engine.bucket(row)` when it exists, else SUBMITTED -> "applied", UNCONFIRMED -> "sent_unconfirmed"; any other bucket
gives []. A sent application is never offered for applying again (`apply_again` False; engine.submit_clicked guards the queue).
`--new-profile --keep-history` copies proofs with their jobs; a plain `--new-profile` moves the database and screenshots away.

## Submit-time re-check (`guards.py`)
`recheck(job, profile, answers, now, fetch_live=None, *, store=None, auto=False, live=True, page_text="") -> Verdict(ok, code, reason)`.
`job` is a `Store.get_job` row read just now, `profile` the saved profile read just now. It runs (a) when an apply worker takes a job
(`ApplyWorker._do`, before the form is read), (b) once more right before the Submit click (`run_apply(pre_submit=...)`, called with the page
text the browser shows; there the unattended pool first re-reads practice mode, which ends the run FILLED with PRACTICE_NOTE when
it was switched on meanwhile, and for a promoted vendor the trust setting and drop-back, which end it NEEDS_HUMAN when it is no
longer promoted) and (c) in `POST /api/ext/plan` (`live=False`). The first failing check wins; a check that cannot be made (no
store, the scorer or the network failed) never blocks.

1. the job's own state and latest row, always: `not_interested` (state dismissed, or latest row NOT_INTERESTED), `applied_by_hand`
   (state applied_manually), `already_applied` (latest row SUBMITTED or UNCONFIRMED). Nothing is recorded: the job has its final say.
2. the fit, only for jobs the engine queued (`auto`; a job you sent yourself is yours to decide) and with a store: the stored row is scored
   again with the saved profile by the scorer queueing uses (`engine.refit`) and tested by the test queueing uses (`engine.auto_fit_block`).
   Codes `location_mismatch`, `excluded_word`, `seniority_mismatch`, `role_mismatch` (a job that breaks your own location, level or
   role filters in any scope: the first reason of the fit is a hard one, `matching.hard_reason_gate` names the gate, and the message
   quotes it; `excluded_word` is also checked first by `engine.excluded_word` in every scope),
   `tier_dropped` (outside the profile's scope: "no longer a strong match" in scope strong, "outside what you apply to
   automatically" otherwise; or still waiting for a description check), `score_below_min` (scope strong only: below
   `profile.auto_min_score`), `posting_too_old` (posted before the profile's posting-age limit as of `now`, see "Apply scope"; judged
   before the scorer runs). Recorded as SKIPPED with the reason as the note.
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
above still runs. So is a job that is not QUEUED and is marked `ext_fill_only` (a job auto mode would not apply to by itself,
answered on Needs you and handed to the extension by `requeue_answered`); a QUEUED job is never held by that mark. A job you
sent yourself, or one jobwatch queued, is submitted as before when every check passes. A QUEUED job is not submitted either once today's applications of other jobs (`applications_today`, minus this job's
own FILLED, SUBMITTED or UNCONFIRMED row of today) reach `engine.daily_cap`: reason "today's application limit is reached: check the
form and click Submit yourself". Review mode never submits, as before.

## Daily summary and the Applications pages (daily.py, views/applications.py; schema v8)
jobwatch cannot know whether an employer replied, so it shows nothing about it: the recorded outcomes (Interview, Offer, Rejected,
Withdrawn), the count of applications with nothing recorded, its notification and the insights card built on them were removed on
2026-12-29 at the owner's request (docs/MVP.md). The jobs columns outcome, outcome_at and outcome_note stay in the schema (added
on open, `_ADDED_COLUMNS`) so older databases keep opening; nothing writes, counts or exports them, and the tracker CSV has no
outcome columns.
```python
Store.latest_since(since) -> [{job_id, status, note, state}]     # jobs whose latest row was written at or after `since`
# latest_applications rows also carry outcome, outcome_at (unused), no_description (1: no description stored) and hard_mismatch
# (1: tier other with a hard first reason)
# daily.py
def last_24h(store, now=None) -> dict
    # jobs whose latest row was written in the 24 h before now, by where they stand: submitted, needs_you (NEEDS_HUMAN or
    # FILLED, not dismissed or applied by hand), skipped, errors (ERROR, NO_BROWSER, UNCONFIRMED), queued; skip_reasons
    # [(plain words, n)] (top 3, daily.plain_reason); total
def summary_tick(store, now=None) -> bool   # setting daily_summary (default on); one soft alert, no speech
def tick(store) -> list                     # [("summary", sent)]; never raises (an error is logged as "daily summary: <type>")
```
The summary is decided once per local day at the first check on or after 08:00 (`engine.clock()`), and the day is kept in settings
(`daily_summary_day`) so a restart does not repeat it; a quiet day is decided too. Settings an older database may still hold
(`followup_days`, `followup_notified_day`, `followup_cutoff`) are ignored. `Scheduler._heal` calls `daily.tick` after
`reroute_ext_jobs` and `apply_tick`. Alerts go through `notify.notify(loud=False, speak="")`, so `JOBWATCH_NO_OS_NOTIFY` and the
os_alerts setting apply.
Web: dashboard "Last 24 hours" (`#dash-day`); Settings "Daily summary" (`#followup`, `POST /settings/followup` with daily_summary
1 or 0; a followup_days field from an old form is ignored). `POST /job/<id>/outcome` is gone (404) and `?outcome=` on
/applications is ignored (the list is shown).
Applications (`GET /applications`): `view.PER_PAGE` (100) rows a page, newest activity first, `?page=N` together with `?status=`
(`view.list_url`; page 1 and no filter are left out of the address); the pager is the Jobs page's (`ui.components.pager`). The
status chips count every row of the snapshot, not just the page. A page number past the end shows the last page; anything that is
not a whole number of at least 1 is page 1. The row actions return to the same filter and page (next = `view.list_url(status,
page)`). `GET /applications.csv` is still every application row.

## Overnight wiring, practice mode, forecast (engineWire)
* **Wiring.** `cli._run`: `runner.maybe_housekeeping(store)` right after `recover_interrupted`; at shutdown, after `APPLY.stop()`,
  `power.stop()` and `server_close()`, `store.flush_tracker()` (also at the end of `--once`). `Scheduler._heal` calls
  `runner.maybe_housekeeping(store)` every minute tick (at most hourly runs). `diagnostics.log_exception(where, exc)` in the broad
  excepts: applyqueue `_record_error` ("apply job N"), the `build_plan` except of `_do` ("read form"), `runner.run_apply`
  ("run_apply"), both scheduler excepts ("scheduler"), the web handler ("web"), the extension bridge ("ext").
* **Breaker log.** `ApplyWorker._note_locked` returns the breaker sentence when a run opens (or reopens) a vendor's breaker; the
  worker logs it as a warn event ("Applications to Greenhouse failed 5 times in a row and are paused for 30 min."), so
  `report.last_night` finds it.
* **Hung runs.** While `runner.too_many_abandoned()` the unattended lane starts nothing (`_window_hold`, also after the gap):
  `applyqueue.ABANDONED_HOLD` "N applications stopped answering and their browsers are still open: new applications wait until they
  close." is the lane's hold (so `queue_blockers` code `hold`), logged as a warn event once each time it starts. The assist lane is
  not held.
* **Quiet alerts.** `engine.quiet_wanted(store, profile=None)`: Auto mode and applying hours you set (start != end) open now.
  `engine.update_quiet(store, profile=None)` sets `notify.set_quiet` to it and logs each change (`QUIET_ON_TEXT`,
  `QUIET_OFF_TEXT`); `apply_tick` calls it every minute and every unattended worker before it starts a job (reusing a check
  younger than `applyqueue.QUIET_RECHECK_S`, 30 s). Quiet = no sound and no
  popup; every alert still reaches the feed. With the default all-day hours nothing is ever quiet.
* **Extension plan fails closed.** `POST /api/ext/plan` reads the profile with `load_profile(strict=True)` for a job jobwatch routed
  (latest row QUEUED); a profile that cannot be read gives `submit_allowed` False with `PROFILE_REASON`. A job you sent yourself
  keeps the lenient read.

### Practice mode (setting `rehearsal`, engine.py, applyqueue.py)
* `engine.practice_on(store)` (a store that cannot be read counts as on), `practice_status(store)` -> `{"on", "text"}` (also
  `/api/status` `practice`), `PRACTICE_TEXT` "Practice is on: Auto mode reads, opens and fills every form and sends nothing.";
  `save_pacing(rehearsal=)` logs `PRACTICE_ON_TEXT` / `PRACTICE_OFF_TEXT` on a change.
* The unattended lane runs the whole pipeline (read, plan, re-check, open, fill, verify) with `auto_submit` False: a form it would
  have sent ends FILLED with note `PRACTICE_NOTE` "Practice run: filled, nothing was sent" (plus "; screenshot: <path>"), a soft
  feed alert "Practice run: <company>", never "Ready to submit". Submit is never clicked, so no UNCONFIRMED mark is written. A
  question, a CAPTCHA or an unfilled field still ends NEEDS_HUMAN as on a real night. The extension's plan never allows Submit for a
  routed job (`ext.PRACTICE_REASON`) and the LinkedIn lane holds Auto mode's jobs (`linkedinlane.PRACTICE_REASON`).
* A practice row never blocks the real application: Auto mode's cap counts only SUBMITTED / UNCONFIRMED; `_Pacer` leaves practice
  rows out of the company cooldown and the duplicate check (`practice_ids`, read only while settings key `practice_rows` is set);
  `_released` puts practice rows back among the candidates once practice mode is off (and clears `practice_rows` when none is
  left), so the next queueing pass applies to them for real. While practice is on a practised job is not practised again.
  Review mode's cap counts FILLED but never a practice fill (counts.cap_count). `practice_on` counts any stored value that is not
  off (0, false, off, no) as on, an unreadable one too (fail safe).

### Forecast and limits (forecast.py, engine.limits_summary; pure reads, no HTML)
```python
forecast.tonight(store, profile=None, now=None) -> dict
    # the applying window open now (from now to its end), else the next one; with all-day hours, until midnight. Keys: mode,
    # practice, window {open_now, begin, end, hours_left, all_day}, ready, in_flight, eligible, more, needs_person {total, alert,
    # assist}, waiting {cooldown, duplicate, suppressed, paused}, companies, cap {limit, left (None in practice)}, throughput
    # {workers, parallel (at most VENDOR_LIMIT per site), run_seconds (median of the last 50 attempts' "started" -> attempt time,
    # else DEFAULT_RUN_S 180), measured, gap_seconds, ceiling}, expected, binding (off|review|cap|hours|cooldown|ready),
    # limit_text, headline, sentences; retries (tried jobs that may run again; ready counts only never-tried jobs, counts.READY,
    # eligible = ready + retries + in_flight), fillable_share (forecast.fillable_share: the share of the last 500 attempts of 14
    # days that finished without a person, a fully filled unsent or unconfirmed form included, no-browser attempts left out; None
    # under 20 attempts: "not measured yet"), share_attempts, expected_by_itself and expected_need_you (forecast.by_itself: the
    # share of min(hours ceiling, cooldown) tries rounded down, at most the cap; once the cap is reached nothing more is tried;
    # None when not measured, 0 in Off/Review). expected stays the applications the limits let go out. The cooldown limit text:
    # "one application per company every 7 days, and N companies have a job ready".
    # Candidates: Store.apply_candidates (CANDIDATES = 5000, retries due by the window start) with
    # engine._scope_args, excluded_word, submit_clicked, paused vendors and _Pacer in apply_order_key order. Writes nothing.
    # Missing answers of jobs never read are not known (no form is fetched). 20k jobs / 36k rows: 0.27 s.
forecast.unblockers(store, limit=20) -> list
    # engine.question_groups (the Needs you grouping), most jobs first: {key, label, kind, options, jobs, job_ids, category
    # (resolver.learn_block: demographics, work authorisation or legal, legal, consent, pay, essay, relationships, question),
    # sensitive, href "/needs-you#asked-q-<key>", text}. Never raises. 20k-job bench: 0.1 s.
engine.limits_summary(store, profile=None) -> {"lines": [{"label", "text", "href"}], "now": str}
    # web.routes.settings.limits_vm + web.views._limits.lines / now_line, plus a "Practice mode" line while it is on. Never raises.
```

### One source of numbers (counts.py; read by report, daily, engine.applied_today, forecast, diagnostics)
```python
counts.BUCKETS   # sent_confirmed, marked_by_you, sent_unconfirmed, practice, filled_waiting, needs_you, no_browser, error,
                 # skipped, queued, not_interested, other: the table in counts.py; LABELS gives plain words
counts.bucket_of(row) -> str          # {status, note} or {app_status, app_note}: exactly one bucket
counts.classify(rows) -> {bucket: n}  # rows already one per job; every bucket key
counts.summary(buckets) -> {went_out, sent, submitted, filled, jobs}
counts.night_counts(store, since, until=None) -> {since, until, buckets, went_out, sent, submitted, filled, jobs}
    # each job once, by its last row in [since, until) (Store.report_rows)
counts.cap_day(store, now=None) -> datetime     # engine.cap_day_start, else local midnight of engine.clock()
counts.cap_count(store, profile=None, now=None) -> int
    # jobs with a cap-status row (engine.cap_statuses) since cap_day, practice fills never: engine.applied_today returns it
counts.today_counts(store, now=None, profile=None) -> night_counts(cap_day, None) + {applied, cap, left}
counts.shared_counts(stats, coverage, ready=None)   # ready: forecast.tonight's "ready" replaces the coverage "ready" row
```
daily.last_24h = classify over the last 24 hours (every bucket key, plus the old keys submitted = confirmed + marked, errors =
error, needs_you, skipped, queued, and coverage); the 08:00 summary names the buckets that are not 0, after the coverage sentence.
Pages (Applications "today", Dashboard tiles and Last 24 hours, Limits) read today_counts / night_counts / last_night's buckets.

### Learned confirmations (apply/learned.py; runner.py, engine.py, applyqueue.py, sites.py)
* **Capture.** When a run ends SUBMITTED with note "submitted by you" or "finished by hand" (the person clicked Submit in the
  visible window and `wait_for_outcome` recognised the page), `runner._confirmed(..., by_you=True)` adds `start_url`, `form_gone`
  (no Submit button showing), `check` ("challenge" or "code" when such a step showed, from `wait_for_outcome(seen=...)`) and
  `posted` to the "confirmation" record, and `applyqueue._learn` calls `learned.capture(store, source, record)` for a source in
  APPLY_SOURCES. A person's wait counts a confirmation only after the run saw the form go out: `runner._Watch`, armed for the
  whole wait, keeps every POST/PUT/PATCH document, xhr or fetch request to the form's site or the job's vendor domain (not
  telemetry), and `wait_for_outcome(watch=...)` accepts a confirmation only on a page reached after such a request or one that
  showed after it; anything else (a page that merely says "Thanks for applying!") ends FILLED / NEEDS_HUMAN as before.
  `learned.capture` refuses a record whose `posted` is not True. The
  settings key `vendor_seen:<source>` holds `{first_seen, last_seen, count, shape, same_page, phrase, form_gone, panel, check,
  auto}`: `shape` is `learned.url_shape(final address)` (the vendor's domain as `*.<domain>`, plain path words kept, every other
  segment `{id}` or `{name}`, no query or fragment; a company's own host gives ""), `phrase` the fixed SUCCESS_RE wording only.
  No names, emails, answers, titles or company names. A weaker observation (`learned.strength`) never replaces the signal fields
  of a stronger one; every observation counts; a check once seen is kept. A capture clears `vendor_demoted:<source>`.
* **State.** `learned.load(store)` (`engine.learned_refresh`: apply_tick, kick_auto_apply, save_pacing, and every capture or
  drop-back) puts `{"seen", "promoted", "probe"}` in module state; nothing is learned before it ran and a store that cannot be read
  learns nothing. A signature last seen more than `STALE_DAYS` (180) days ago is neither used nor promoting.
* **Detection.** `runner.verify_submitted(text, url, source, form_gone=False, start_url="")` judges ALREADY_RE first (never a
  confirmation), then the ATS patterns, then (only with `form_gone`) `learned.shape_hit`: a new address of the learned shape whose
  form address is not of that shape. `_success_note` (behind `_succeeded`) does the same on a live page and `wait_for_outcome`
  logs "the application went through: recognised from the confirmation you completed on <date>". A signature learned on the
  form's own address (`same_page`) never matches by address.
* **Promotion.** `runner.preflight`: a source in `learned.PROMOTABLE` = {workable, breezy} (Jobvite is not promotable: only the first step of its wizard is read) is no longer assist-only when
  `learned.promoted_on(source)`: a fresh signature, no check seen, not dropped back, setting `trust_seen_vendors` = 1. Teamtailor,
  Personio, Pinpoint, Keka, Freshteam and JazzHR are never promoted. Every other gate is unchanged (plan.missing, visible CAPTCHA
  checkbox, strict CAPTCHA, unfilled fields, challenge, empty required control before Submit, submit marker, UNCONFIRMED without a
  confirmation, vendor breaker). `engine.fresh_verdict` re-judges a PROMOTABLE job's stored site-only verdict ("auto", or "assist"
  with the vendor's ASSIST_ONLY reason); a verdict from the form stays.
* **Probe and drop-back.** While a promoted vendor's signature has `count` < `PROBE_OBSERVATIONS` (2) and `auto` = 0, the unattended
  lane runs one job of that vendor at a time (`_pick_locked`) and the first run that clicks Submit logs "First automatic application
  on <Vendor>: check Last night". A confirmed automatic run adds 1 to `auto`; any automatic run of a promoted vendor that ends
  UNCONFIRMED, or that clicked Submit and then ended NEEDS_HUMAN (a CAPTCHA, a code step, a form error or the form still showing),
  sets `vendor_demoted:<source>` (today) and logs a warn "<Vendor> is back to filling the form for you to submit: ...". Jobs
  already on Needs you stay there. Promotion is for the runner only: `ext.plan.build` keeps every ASSIST_ONLY_SOURCES vendor
  assist (`submit_allowed` False), by the job's source and by the vendor whose domain serves the page (`_page_vendor`).
* **Read side.** `engine.seen_vendors(store)` (= `learned.rows`): `[{source, label, first_seen, last_seen, count, shape, phrase,
  form_gone, panel, check, stale, demoted, promotable, promoted, text}]`; `engine.learned_status(store)` -> `{"trust", "promoted":
  [{"source", "label", "since"}]}`, also `/api/status` `learned`; `engine.trust_text(on)` is the event logged when the setting
  changes. `sites` rows: a promoted vendor is "Applies by itself" with `sites.LEARNED_NOTE` ("Learned from your own application on
  <date>: ..."); an unpromoted one keeps its ASSIST_ONLY reason.


## Signed-in sites (sessions.py, sessionlane.py; docs/SESSIONS.md is binding)

* `sessions`: `SITES`, `site_key(url)`, `site_for_job(job)`, `address(job)`, `label_of(key)`, `get/accept/dismiss/turn_off/
  mark_signed_in/mark_signed_out/mark_asked/mark_searched(store, key)`, `pause(store, key, now)`, `paused`, `cap`, `set_cap`,
  `today`, `is_on`, `is_signed_out`, `on_keys`, `states`, `profile_dir(key)`, `wide(profile)`, `pending(store)`,
  `ask_due`, `alert`, `note_signed_out`, `rows(store)`, `job_link`, `link_job`.
* `sessionlane`: `claims(store, job)`; `LANES.submit(store, job_id, *, auto_submit, extra_rules, origin, priority)`, `cancel`,
  `live_ids`, `load(site)`, `status()`, `begin_stop`, `stop`, `wait_idle`, `skip_waiting(site)`, `sign_in(store, site, url="")`,
  `signed_in(store, site, url="")`; `status_rows(store)` (`/api/status` `sessions`); `add_link(store, profile, lead, site)`;
  `search_now(store, key) -> str` (Settings, Signed-in sites, Search now: POST `/sessions/<key>/search`).
* Seams on `LANES` (tests/apply/session_fakes.py drives them): `opener(profile_dir)` -> context manager of a visible persistent
  context; `flow(page, job, answers, *, site, auto_submit, practice, on_event, on_record, should_stop, check_job)` -> `Result`
  or `(status, note)` (default `apply.siteflows.run` when that module exists); `runner`, `signer`, `checker`.
* A flow must: press a final control only after `runner._emit(on_record, "submitting", {...})` answered True (a one-click Apply
  is that press); call `check_job(details, text)` with the page's title, company, location and description once it read them,
  and stop with its answer when it gives one; poll `should_stop()` between steps and stop when it is True; never type into a
  password field; return `Result(status, note, external=<address>)` for an Apply control that leads to another site, and
  `pause=True` / `signed_out=True` when it saw a security check or a sign-in page.
* `apply.sitesearch.signed_in_markers(key)` -> `{"signed_in": (css, ...), "signed_out": (css, ...)}`: a signed-out marker makes
  a page signed out; with signed-in markers, check_signed_in needs one of them. Search results: `sessions.mark_searched`, found
  LinkedIn jobs via `linkedinlane.add_link(store, profile, url, wide=True)`, other found jobs stored then
  `sessionlane.LANES.submit(store, job_id, auto_submit=True, origin="auto")`.
* applyqueue routes a claimed job to `LANES.submit` right after LinkedIn's check (submit and `_do`); `cancel`, `stop`,
  `pending`, `live_ids` and `status()["lanes"]["session:<site>"]` include the lanes.


## AI keys, providers and the client (src/jobwatch/ai/; docs/AI_ANSWERS.md is binding)

* `ai/providers.py` (data file `data/ai_providers.json`, "checked": "2026-12-29"; limits are data, never code constants):
  `load() -> {key: provider}` in file order (validated once; a damaged file raises ValueError with a sentence), `get(key)`,
  `keys()` (recommended first), `label(key)`, `checked()`, `model_ids(p)`, `json_mode(p, model)` (json_schema | json_object |
  prompt), `default_cap(p)` (80% of limits.rpd, else the provider's default_cap, else 100), `base_url(entry)` (the entry's own
  address for local/other, the provider's with `{account_id}` filled in for the rest; no trailing slash), `validate(data)`.
  Built in: groq (recommended), cloudflare, openrouter (`:free` ids and `openrouter/free` only), local (loopback only, no key),
  other (any https OpenAI-compatible address + key). Each has label, base_url, needs_key/needs_account_id/needs_base_url,
  default_model, length_param (max_completion_tokens for groq, max_tokens for the rest), models [{id, json_mode, extras,
  reasoning_allowance}] (groq gpt-oss: reasoning_effort "low" + include_reasoning false, allowance 1500; groq
  qwen3.8-27b: reasoning_effort "none"; cloudflare gpt-oss: allowance 1500), limits {rpm, rpd, tpm, tpd, checked, note},
  key_page (official https URL), help_page, signup_note, privacy (one sentence), recommended. `length_param(p)`,
  `extras(p, model)`, `reasoning_allowance(p, model)`; extras never carry RESERVED fields.
* `ai/keys.py`: `<data folder>/ai.json` = `{"on": bool, "keys": [entry, entry]}` (paths.ai_path(); stays on --new-profile
  --keep-history, moves to the backup on a plain --new-profile),
  entry `{provider, key, account_id, model, base_url, daily_cap, on}`, at most MAX_KEYS (2), first used first, one per
  provider. `load() -> [entry]` (normalised, never raises), `enabled()`, `set_enabled(on)`, `check(entry, others) -> entry`
  (ValueError with one plain sentence that never holds the key), `save_entry(slot, entry) -> entry` (blank key keeps the
  saved one of the same provider; past the last key it is added), `remove(slot)` (the other becomes key 1), `masked(key)`
  ("••••" + last 4), `secrets()` (keys and account ids; diagnostics._private_values blanks them out of the log and
  bundle),
  `LOCK`. Written atomically: temp file in the same folder, fsync, chmod 600, os.replace retried on PermissionError.
* `ai/redact.py`: `redact(text, private=()) -> str` removes e-mail addresses, phone numbers, web addresses, street-address
  lines, runs of 6+ digits and id-like codes (capitals with 4+ digits); `private` literal values (the name) as whole words.
  Pure, never raises.
* `ai/client.py` (urllib only; never the feeds' insecure switch; redirects never followed; https only except loopback):
  `ask_json(store, system, user, schema, *, max_tokens=1200, deadline=None) -> AskResult(ok, data, provider, model, error,
  wait_until, calls)` (deadline, a time.time() value: no request starts within MIN_REQUEST_S of it, socket timeouts are cut
  to the time left, no pacing or retry wait runs past it, running out gives ok False, error LATE, wait_until None and does
  not cool the key):
  keys in order; per key `state` ready | off | broken | capped (owner's daily cap, UTC day) | exhausted (provider's daily limit
  until its reset) | cooling; pacing by limits.rpm/tpm (waits up to SHORT_WAIT_S, else cools the key); POST
  `<base>/chat/completions` {model, messages [system, user], <length_param>: max_tokens + the model's reasoning allowance (at
  most MAX_LENGTH 6000), temperature 0, response_format json_schema (strict when the schema says additionalProperties false)
  | json_object | none, the schema in the system prompt unless json_schema, then the model's extras}; a 400/422 naming an
  extra is retried once without the extras, a 400/422 with response_format once without it; a reply cut off at the limit
  (finish_reason "length", empty or partial JSON) once with the limit doubled (at most MAX_LENGTH). TPM pacing counts the
  prompt plus half the limit, allowance included. data = the reply's JSON object (fences and text
  around it tolerated; the schema's top-level `required` keys present), else one retry, then the other key. 429: per minute
  (retry-after <= 60 s, "per minute" wording) waits once when short, else cools; per day (retry-after or reset > 60 s,
  x-ratelimit-remaining-requests 0 with a long x-ratelimit-reset-requests, x-ratelimit-reset epoch, "per day"/"daily"/"quota"
  wording, "try again in" durations) -> exhausted until then (next UTC midnight when unknown), event "AI answers: <provider>
  reached its daily limit ...". 401/403 (key), 402 and 404 (model) -> broken until clear(), warn event. 5xx, 408, timeouts and
  network errors -> cooling COOL_BASE_S * 2^(fails-1), at most COOL_MAX_S. At most MAX_CALLS (4) requests per call. Every
  request is counted before it is sent. wait_until = the earliest time a key can be used again (None: only the owner can fix
  it). error = plain sentences without the key. Never raises.
  `available(store)`: on and a saved key that is switched on and not broken (limits and cooling do not change it).
  `ready(store)`: on and a saved key in state ready right now (not off, broken, cooling, capped or exhausted).
  A format or extras fallback that worked is kept in `learned` {model, mode, extras} and sent first for that model until
  `clear()` (saving the key again); loopback means "localhost" or an IP address that is_loopback, nothing else.
  `status(store) -> [{slot, provider, label, masked, model, requests, cap, tokens, state, until, sentence, on}]`.
  `test_key(entry, store=None) -> (ok, sentence)` (one request, max_tokens 16; a 429 is ok "accepted the key, but ..."; with
  store it is counted and a key/model problem stops the key, a success clears it). `models(entry) -> (ids, sentence)` (GET
  `<base>/models`; known models first; speech/guard/embedding models left out; on failure the known list and a sentence).
  `token_limit(store)` (limits.tpm of the first ready key), `clear(store, provider)`, `next_reset(now)`.
  `model_list(entry, store=None) -> ([{id, json, mode}], sentence)` (mode from the live supported_parameters:
  structured_outputs -> json_schema, response_format -> json_object, else prompt; with store kept in setting `ai_models`
  {provider: {ids, modes, at}} and used for a model the data file does not list). Provider `headers` from the data file (none
  today; never Authorization/Referer/X-Title) go on every request. 402 (not the in-flight budget, which only waits),
  and 403/429 with quota/credits/billing wording -> stop "credits" until clear(); `stop` in ai_usage is key | model |
  credits. A 200 body with only an `error` object is classified by its code. `out_reasons(store)` / `out_sentence(store)`:
  when every saved key that is on is exhausted, capped or stopped (none ready or cooling): "Your AI key ran out
  (<provider>: daily free limit until HH:MM | your daily limit until HH:MM | no credits left). Add another key in Settings,
  AI answers. Until then jobwatch answers only from your own facts." ("cannot answer" when a stop is not running out). One
  alert (notify, link /settings/ai) when it first holds, setting `ai_out_alert` until a key answers again.
  views/_ai.out_banner(text) shows it on the dashboard (DashboardVM.ai_out), Needs you (NeedsVM.ai_out) and the AI page.
  Store setting `ai_usage` {provider: {day, requests, tokens, cooling_until, exhausted_until, fails, last_error, broken,
  learned}}.
* Web: `routes/ai.py` (area "ai") GET `/settings/ai` (no network on a GET), POST `/settings/ai/switch` (ai_on 1|0), POST
  `/settings/ai/key/<1|2>/save|test|models|remove` (CSRF like every form; flashes one sentence; save calls client.clear;
  models keeps the live list in store setting `ai_models` {provider: {ids, at}} for the model field's datalist).
  `views/_ai.py`: the page (switch, two key sections: state stamp, "Today: N of M requests.", masked key, privacy sentence and
  "Get a free key" link, the form with an always-empty password field; the providers ledger with limits "checked
  2026-12-29") and `settings_card(ctx)`, the #ai section in Settings' Applying group linking to `/settings/ai`. A link to
  `/ai-answers` shows when that route exists.


## AI answers (src/jobwatch/ai/answer.py; docs/AUTOFILL.md, "Answers from your AI model")

* `facts_of(profile, answers) -> Facts` {skills: SKILLS canon -> years from the owner's `skill_years` above 0 (`_declared`;
  above yoe + 1: dropped), shown (canon -> as the owner wrote it), title, employer, former (other employers), education
  (degree, field, university), languages (each `_name_like`: plain names, no `_PLACEHOLDER_NAME_RE`, no `_STATUS_RE`,
  never the person's own name; lists of at most 12), years_total, owned (`_owned`: the owner's own rules for a technology
  question, `_own_key(wording, kind, choices)` -> answer)}; `Facts.text()` the lines a request carries; skills keyed by
  `_tech`, with `_DISTINCT` names (angularjs, spring boot, pyspark, asp.net) apart. `stated_years(label, answers,
  threshold=False)` -> (technology, years) for resolver rung 4b. Kept per version of its inputs; never raises.
  `profile_fingerprint(answers) -> str`: VERSION (5), Facts.as_list(), the hashes of `resume_text(answers)` and
  `linkedin_text(answers)` (answers "linkedin_pdf", read with resume_infer.read_resume_text, model context only), the
  owner's about_me / why_looking / projects; "" when unreadable.
* `shape(question, company="") -> (shape, technology) | None`: the shapes code answers, "years", "yesno", "list" (exactly
  `_LIST_LABEL_RE`), "about" (a textarea, `_ABOUT_RE`), and "level". `sensitive(question, company="") -> bool`: the deny
  layers on the label and every option (`_DENY_RE`, `_FAMILY_RE` after `_initials`, money, record.sensitive_category,
  places, `_age_options`, learn_block sensitive reasons, `_reuse_class` "" classifiers, declines, residence, knowing
  someone, `_EMPLOYER_REL_RE`, a non-essay naming the asking company or "us / our / we"); also resolver._own_text's gate;
  True on any error. `eligible(question, company="") -> bool`: a kind in select, bool, multiselect, textarea, text; a label
  of at most MAX_LABEL; not a follow-up; not `sensitive`; a technology question neither `_about_company` nor `_NEGATED_RE`;
  no `_NOT_ASKED_KEYS` profile fact. Never raises (False).
* `code_answer(question, facts, company="")` / `_code(form, tech, question, facts)`: jobwatch's own answer, None = unknown:
  the owner's own answer for this same wording and field first (a No included); yesno Yes in skills (bool or Yes/No
  select only); years the skill years (months when asked; a text box, or the one matching year-range choice); list the
  choices in skills (one for a select); about `about_text`. Never a No, 0, "none of these" or empty selection of its own.
  `about_text(facts) -> str | None`: "<title> with <yoe> years of experience, most recently at <employer>. I work with <up
  to MAX_ABOUT_SKILLS skills, most years first>.", parts with a missing or unclean fact left out.
* `context(profile, answers) -> (texts, fingerprint, local)`: texts "FACTS", "THEIR OWN WORDS", "RESUME", "LINKEDIN
  PROFILE" blocks within CONTEXT_CHARS (resume RESUME_CHARS, LinkedIn LINKEDIN_CHARS, each own text OWN_TEXT_CHARS), every
  resume / LinkedIn line and own-text sentence through `_sendable(line, _private(answers))` (`clean_text(text, private,
  limit)`: personal sections dropped, summary, experience, skills, projects, education, certifications first); local the
  owner's whole resume, LinkedIn text and answers fields, never sent, for `_absent`. Kept per fingerprint; never raises.
* `usable(question, rule, company="", answers=None) -> bool` (resolver.resolve_scored at fill time): eligible, and for a
  code rule equal to `_code` from the owner's data now; an about rule only while answers["about_me"] is empty; a model rule
  (marker source "model") was checked when made. Any other rule (an older essay) never.
* Requests: `SYSTEM`, `SCHEMA` {answers: [{id, value (string | null), quote (string | null)}]}, `_user(texts, batch,
  private)`: TEXTS block, `JOBS [{id, title, company}]` for one job's questions, QUESTIONS block [{id, question, type (one
  choice | several choices | essay | short text), choices [{id o1.., text}], job}] through redact. `batches(items,
  base_chars, budget)`: <= BATCH (10) questions, <= MAX_LONG (3) essays, within the token budget; `_max_tokens(batch)` 80 +
  60 a question + 320 an essay, at most MAX_TOKENS. `check(item, value, quote, sent, local)` -> the kept answer (a choice's
  text, a list for a multi-select, True / False for a bool, else the text) or None: see docs/AUTOFILL.md, "The checks".
* Marker `ai`: {source: "code" | "template" | "model", provider, model, quote (CODE_QUOTE, OWN_QUOTE when the owner's own
  answer decided, TEMPLATE_QUOTE, the model's quote), at, profile_fp, question, form (code), job {title, company} (a model's
  answer to one job's question)}. `mark_rows`: source SOURCE_CODE ("your skill years and answers"), SOURCE_TEMPLATE ("your
  title, years, employer and skill years") or SOURCE ("your AI model"), basis the marker's quote.
* `answer_waiting(store, *, max_calls=None) -> {"asked", "answered", "unknown", "calls", "jobs_ready"}`: one pass at a time
  (module lock); with client.available. Open questions of ext.questions.waiting_jobs (answers without stale AI rules) of the
  jobs whose every open question is eligible and not handled for this fingerprint (ASKED_KEY "answered" | "unknown"; a
  failed request that reached a provider, any error or a reply with none of the ids, "failed" twice -> "unknown"), the
  groups of the most jobs first; code shapes by `_code` with no request, the rest one client.ask_json per batch, kept what
  `check` keeps; stops at the first failure (wait_until -> no tick before it). Kept: grouped ->
  `answers.add_rule(label_regex(label), answer, kind, options, exact=True, ai=marker, load, save)` of engine.apply_api()
  (first wording, then each wording the bank does not answer yet); one job's question -> `answers.keep_job_rules`. Then
  `engine.unpark_answered(store)` -> jobs_ready, one info event. Never raises.
* `answer_missing(store, job, missing, deadline=PLAN_DEADLINE_S) -> [rule]`: the same for one plan's missing questions, at
  most one request, only when client.ready (else available), skipped while a pass runs; in its own thread waited for at
  most `deadline` (45 s); ask_json gets the same absolute time as `deadline=` (a reply it cut off, error client.LATE, does
  not count against the question), a later reply saved for the next run. Never raises; [] changes nothing.
  `plan_again(store, job, plan, answers, rebuild, deadline=PLAN_DEADLINE_S) -> (plan, answers)`: answer_missing for
  plan.missing, the rules put first in a copy of answers and `rebuild(answers)` planned again; unchanged without a store,
  without missing questions or rules; never raises. Called by every lane right after it plans: applyqueue `_ai_first`
  (same steps, `build_plan(job, answers, questions=plan.questions)`, captcha kept), `generic.apply_page(..., store=None)`
  (each round's fresh questions; siteflows.run and generic.one_click pass their store), `linkedin.run(..., store=None)`
  (each Easy Apply step; linkedinlane passes its store when the runner takes it), `ext.plan.build(job, body, answers, mode,
  store=None)` (deadline `ext.plan.AI_DEADLINE_S`, 6 s; routes/ext.py passes app.store).
* `tick(store, now=None) -> bool` (engine.ai_answer_tick from apply_tick, Auto mode only): a daemon thread runs
  answer_waiting PERIOD_S (600 s) after the last pass, or DEBOUNCE_S (60 s) after it when a job newly waits for a question.
* Rule marker `answers.AI` = "ai" (above). resolver.resolve_scored keeps an AI rule only when `usable(question, rule,
  company, answers)`. `resolver._own_text(q, label, answers, company) -> (decided, fill)` (rung 7, before the profile
  keys): the owner's `about_me`, `why_looking`, `projects` only for whole wordings (`_ABOUT_ME_RE`, `_why_re(company)`,
  `_PROJECTS_RE`, a `_TEXT_LIMIT_RE` limit the text must fit), never a text over 2000 characters, naming another company
  (`_other_company`) or for a `sensitive` label. The total years (rung 7 "yoe") only for `_PLAIN_YOE_RE` whole wordings.
  ext.questions.fingerprint / job_fingerprint leave out stale AI rules and count a marker by profile_fp only; answerable
  resolves with answers.without_stale_ai. `answers.fresh_ai(rules,
  answers, fp=None)` drops AI rules of another fingerprint (all of them when it cannot be read; the same list when none);
  `answers.without_stale_ai(answers)` applies it to the bank and every job's answers; `answers_for_job` applies it.
* Log: `mark_rows(store, job_id, rows)` (applyqueue._log_answers, ext.outcome._log_summary): a "saved rule" row answered by
  an AI rule of this job gets the marker's source and quote (above; an older marker: SOURCE and 'your resume or profile says
  "<quote>"'; sensitive rows: source only); counts the use in store setting USED_KEY
  {"[<job id>:]<match>": [job ids]}. Never raises.
* `entries(store) -> [{scope "bank" | job id, index, match, question, answer, quote, at, provider, model, job_id, jobs,
  current}]`, `remove(scope, index, match) -> bool` (only an AI rule with that pattern), `remove_all() -> int`.
* For Needs you (sitting.py, routes/needs.py, the nav badge): `may_answer(store, job, q) -> bool` (eligible, sendable, not
  asked for the current fingerprint; the fingerprint and ASKED_KEY read at most every STATE_TTL_S, 5 s; never raises).
  `pending_ids(store) -> set[int]`: the waiting jobs whose every open question (at least one) the next pass may still ask, as
  the last pass kept them in store setting PENDING_KEY ("ai_pending" {bank: ext.questions.fingerprint, jobs: {id: stamp}};
  written at the end of every pass with "at", empty when AI answers are off or a pass fails). On read: empty unless Auto
  mode, client.ready (else available), the same bank fingerprint and a pass less than PENDING_MAX_AGE_S (3 h) old; a job is
  dropped when its latest application row (status, time, note) changed or it is
  dismissed / applied by hand. Read again after PENDING_TTL_S (2 s); a pass refreshes it at once. Never raises. The minute
  tick also starts a pass (DEBOUNCE_S after the last) when the bank fingerprint differs from the kept one.
* Web: `routes/ai_answers.py` (area "ai_answers") GET `/ai-answers`, POST `/ai-answers/<bank|job id>/<i>/remove` (match),
  POST `/ai-answers/remove-all`; `views/ai_answers.py` (ledger: question, answer, quote, for which jobs, used by, when,
  Remove; link to `/settings#ai`).
