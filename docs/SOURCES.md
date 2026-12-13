# Job sources: what jobwatch reads, and the evidence

Every source below is a public, documented or openly published endpoint that works with a plain HTTP GET/POST, no login, no API key (one exception: the optional Adzuna feed uses the user's own free key),
no CAPTCHA and no bot-detection bypass. Everything was fetched live on **2026-12-12** from the code in `src/jobwatch/sources/`
(counts are what the adapters returned that day; they move constantly). "Applyable" means the apply agent can fill the form in the
user's own browser (Greenhouse, Ashby, Lever, Workable and Recruitee since Round 3); everything else is alert-only (the user gets the
alert and the direct link). Round 3 additions (lead resolver, Arbeitnow, Adzuna) were verified on **2026-12-13**.

Rerun the live checks yourself: `JOBWATCH_LIVE=1 PYTHONPATH=src .venv/bin/python -m unittest discover -s tests/sources -t . -v`

## Company boards (ATS adapters, `kind = "ats"`)

| Source | Endpoint (no auth) | Live sample 2026-12-12 | Applyable | Notes |
|---|---|---|---|---|
| greenhouse | `GET https://boards-api.greenhouse.io/v1/boards/{token}/jobs`, detail `/jobs/{id}` | databricks: 802 jobs | yes | apply_url = `https://job-boards.greenhouse.io/{token}/jobs/{id}`. Public board API documented by Greenhouse. |
| lever | `GET https://api.lever.co/v0/postings/{token}?mode=json` (EU: `api.eu.lever.co`) | palantir: 309 jobs | yes (Round 3) | Description included in the list. apply_url = posting + `/apply`. Documented public postings API. |
| ashby | `GET https://api.ashbyhq.com/posting-api/job-board/{token}` | Serval: 72 jobs | yes | apply_url = jobUrl + `/application`. Unlisted jobs hidden. Documented public job-board API. |
| rippling | `GET https://api.rippling.com/platform/api/ats/v1/board/{token}/jobs` | rippling: 441 rows | no | One row per location, merged into one job per posting. |
| radancy (TalentBrew) | `GET {site}/jobs/xml/?rss=true` | (legacy-verified; ServiceNow site in registry) | no | Only career sites that publish the XML feed. |
| smartrecruiters | `GET https://api.smartrecruiters.com/v1/companies/{token}/postings` | smartrecruiters: 2 jobs | no | Paginated (100/page, capped at 1000). Documented public Posting API. |
| amazon | `GET https://www.amazon.jobs/en/search.json?base_query=...&loc_query=India&sort=recent` | "software development engineer", India: 202 jobs (3 pages) | no | Applying needs an Amazon login. |
| workable | `POST https://apply.workable.com/api/v3/accounts/{token}/jobs`, detail `GET /api/v2/accounts/{token}/jobs/{shortcode}`; GET-only list `GET /api/v1/widget/accounts/{token}` (used by the lead resolver, 404 for unknown accounts) | huggingface: 7 jobs (verified early on 2026-12-12; after about 80 further requests the host answered HTTP 429 with Retry-After 30 for the rest of the session); widget list 7 jobs on 2026-12-13 | yes (Round 3) | The JSON behind every apply.workable.com page. Rate-limits bursts: keep Workable boards on the slow market tier. |
| recruitee | `GET https://{token}.recruitee.com/api/offers/` | bunq: 21 jobs | yes (Round 3) | Public offers API. Unknown subdomains answer HTTP 404. |
| teamtailor | `GET https://{token}.teamtailor.com/jobs.rss` | career: 17 jobs | no | Public RSS feed. |
| personio | `GET https://{token}.jobs.personio.de/xml` (`.com` fallback) | personio: 63 jobs | no | Public XML feed. |
| breezy | `GET https://{token}.breezy.hr/json` | breezy-hr: 7 jobs | no | Public JSON. |
| gem | `GET https://api.gem.com/job_board/v0/{token}/job_posts/` | gem: 1 job | no | Public job-board API. |
| bamboohr | `GET https://{token}.bamboohr.com/careers/list` with `Accept: application/json` | lendio: 2 jobs, evisions: 1 job | no | Unknown slugs return the marketing page (HTML) and are treated as "no board". No dates or descriptions in the list. |
| workday | `POST https://{tenant}.{wdN}.myworkdayjobs.com/wday/cxs/{tenant}/{site}/jobs`, detail `GET .../cxs/{tenant}/{site}{externalPath}` | salesforce/wd12/External_Career_Site: 77 jobs per sweep (global search + India-filtered search); nvidia reports 1651 | no | The JSON behind every Workday career site; token is `tenant/wdN/site`. Dates are relative ("Posted 3 Days Ago") so `posted` is approximate. Two bounded passes per tenant (India facet when the tenant has one, plus a global "software engineer" search, max 8 requests). |

## Broad feeds (not tied to one company, `kind = "feed"`, used by `fetch_market_feeds`)

All feeds keep engineering-looking titles only (`looks_engineering`), normalise the location text (`Remote - Anywhere` for worldwide
postings so a plain-remote profile matches, `Remote - US Only` etc. for restricted ones so the matcher can reject them) and are
alert-only.

| Source | Endpoint (no auth) | Live sample 2026-12-12 | Terms / robots notes |
|---|---|---|---|
| hn_hiring | Algolia HN API: `https://hn.algolia.com/api/v1/search_by_date?tags=story,author_whoishiring` then `/api/v1/items/{id}` | December 2026 thread: 222 top-level comments, 135 engineering posts | Public, documented HN API. Parses the `Company \| Role \| Location \| REMOTE` header convention; comment link is the job URL. |
| himalayas | `https://himalayas.app/jobs/api/search?q=...&country=India&sort=recent` | 44 engineering jobs for India + worldwide queries (feed totalCount 123510) | Public API; terms ask to credit Himalayas and link to the job page (we store the Himalayas URL). Profile locations become the `country=` filter. |
| remoteok | `https://remoteok.com/api` | 30 engineering of 100 | Terms: link back with follow and name RemoteOK as source (we link only to RemoteOK URLs). |
| weworkremotely | `https://weworkremotely.com/categories/{remote-programming-jobs,remote-full-stack-programming-jobs,remote-back-end-programming-jobs,remote-front-end-programming-jobs,remote-devops-sysadmin-jobs}.rss` | 65 jobs on the first run, 486 on the second (five category feeds, deduped by URL; the feed size varies a lot) | Published RSS feeds. |
| jobicy | `https://jobicy.com/api/v2/remote-jobs?count=100&industry=dev` | 95 jobs | Terms: credit Jobicy and send applicants to the Jobicy URL (we store it). |
| workingnomads | `https://www.workingnomads.com/api/exposed_jobs/` | 23 engineering of 38 | Public JSON named "exposed_jobs". |
| remotive | `https://remotive.com/api/remote-jobs` | 5 engineering of 12 | Terms: jobs are delayed 24 h, they ask for at most ~4 requests per day and a link back to Remotive. Small feed. Capped in code: at most one real request per 6 h (timestamp + last answer cached in `JOBWATCH_HOME/remotive_cache.json`, so restarts do not reset it); sweeps in between reuse the cached answer. |
| arbeitnow | `GET https://www.arbeitnow.com/api/job-board-api?page={n}` (keyless) | 2026-12-13: 300 postings per page, 2 pages read per sweep, **207 engineering** of 600 | Terms (in every response): free public API, do not abuse, link back to Arbeitnow; every job url is the Arbeitnow posting page. Mostly Germany/Europe; generic "Remote"/"Homeoffice" rows are labelled `Remote - Europe` so they do not pass as worldwide remote. The gzip answer is cut short by Python's HTTP client (`IncompleteRead` at about 330 KB, reproduced 2026-12-13) while the plain encoding (2.4 MB) reads fine, so the adapter asks for `Accept-Encoding: identity`. |
| adzuna (optional) | `GET https://api.adzuna.com/v1/api/jobs/in/search/1?app_id=..&app_key=..&what=..&sort_by=date` | Not live-sampled: it needs the user's own free developer key. Verified 2026-12-13: no key answers HTTP 400, a wrong key HTTP 401. The fixture follows the response shape in Adzuna's public API documentation (fake names). | Off unless the settings `adzuna_app_id` and `adzuna_app_key` are both set (`fetch_market_feeds(profile, settings=...)`); without them no request is made and the feed status says "skipped". At most 3 requests per sweep (one page of 50 per query). The key is never logged: errors are rebuilt from the HTTP status only. Terms: credit Adzuna and send users to its `redirect_url` (stored as the job url). |

Total of one `fetch_market_feeds` run on 2026-12-12 for an India profile: **392 jobs on the first run and 798 on the second after cross-feed dedupe** (seven feeds, no failures reported).

## Registry (`src/jobwatch/sources/data/companies.json`)

Built on 2026-12-12 by `scripts/build_registry.py` from `scripts/candidates.txt` (about 1400 candidate names plus explicit boards).
Every entry is `{name, ats, token, tier: "market"}` and its board returned live jobs with at least one engineering title when probed.

* **527 boards, 509 distinct companies.** Per ATS: greenhouse 240, ashby 166, workday 44, lever 39, smartrecruiters 35, amazon 1,
  rippling 1, radancy 1. 445 boards (greenhouse + ashby + lever) are applyable since Round 3.
* Seen across the registry that day: **18,239 engineering-titled postings, of which 1,802 list an Indian location** (Bengaluru,
  Hyderabad, Pune, Mumbai, Gurugram, Noida, Chennai, Delhi, Kolkata, Ahmedabad, Kochi or "India"). Workday postings whose location
  reads "N Locations" are not counted as India, so the real India figure is higher. These are title-level counts; the fit scorer
  decides which are right for a profile.
* Method: slug variants of each name (`razorpay`, `urban-company`, explicit hints) are probed on Greenhouse, Lever (first two
  variants only: its misses are slow), Ashby and SmartRecruiters; Workday, Amazon, Rippling and Radancy entries are explicit
  `tenant/wdN/site` style tokens. Probing runs with 6 threads and net.py's 0.2 s per-host spacing. Workable, Recruitee, Gem,
  Breezy, Teamtailor and Personio boards are supported by the adapters and by `detect()`, and are slug-probed only with
  `--all-ats` (yield was close to zero for the candidate list; Workable answers bursts with HTTP 429).
* False-match guard: for Greenhouse, SmartRecruiters and Recruitee the board's own company name must resemble the candidate name;
  for Lever and Ashby the company name must appear in the posting text; a deny list (`!ats:token` lines in `candidates.txt`)
  removes slugs known to belong to another company.
* Refresh: `PYTHONPATH=src .venv/bin/python scripts/build_registry.py --cache probes.json` (resumable; add names to
  `scripts/candidates.txt`, one per line, `Name | slug,slug2` for slug hints, `Name = ats:token` for an explicit board). Boards that
  disappear (404 or empty) drop out on the next run; transient errors keep the previous entry.


## Lead resolver (`sources.resolve_lead`, `resolve_company`, `parse_leads`)

Maps one lead ("Senior Backend Engineer at Acme Corp", "Acme Corp - Software Engineer", a bare company name, or a job link) to the
employer's own ATS posting. GET only, through `net.py`, 8 s timeout, at most 12 requests per lead.

* Job links on Greenhouse, Lever, SmartRecruiters, Workable and Workday use the source's public detail endpoint (one request);
  Ashby, Recruitee, Rippling, Teamtailor, Personio, Breezy, Gem and BambooHR links read the board once and pick the posting. A
  closed posting gives no result. A link on another host (company careers page, aggregator listing) is read once and the ATS job
  links inside it are followed (at most two; `?gh_jid=` plus a Greenhouse embed resolves directly). Account-less Workable links
  (`apply.workable.com/j/<code>`) cannot be resolved: no public JSON names the account.
* Names: the verified registry is checked first (no guessing); otherwise slug variants (legal suffixes such as Inc/Ltd/Pvt
  dropped, then descriptive ones such as Technologies/Labs, joined without spaces, with hyphens or underscores) are probed in waves
  on Greenhouse (`boards-api.greenhouse.io/v1/boards/{slug}/jobs`), Lever (`api.lever.co/v0/postings/{slug}`), Ashby
  (`api.ashbyhq.com/posting-api/job-board/{slug}`), Workable (`apply.workable.com/api/v1/widget/accounts/{slug}`) and Recruitee
  (`{slug}.recruitee.com/api/offers/`). All five answer **HTTP 404 for an unknown board** (verified 2026-12-13). The first wave
  that finds a board wins, then titles are fuzzy-matched (token overlap with synonyms such as Sr/Senior, SDE, back-end/backend)
  and the best five postings are returned.
* Live check 2026-12-13: a Greenhouse job link resolved with one request; "Senior Software Engineer at <registry company>" returned
  five Greenhouse postings from the registry board; a company name with "Technologies" found its Lever board on the second wave; a
  company name found its Workable board through the widget list.
* LinkedIn, Indeed, Naukri, Glassdoor, Instahyre, Wellfound (also angel.co) and Cutshort links are never fetched (`off_limits_site`
  is checked before any request in `resolve_lead`, `resolve_company` and `detect`; unit tests patch net's request function to prove
  it); the caller explains why and the user opens the posting themselves.

## Rejected or not included, and why

| Candidate | Verdict |
|---|---|
| Keyless search-engine scraping (Google, Bing, DuckDuckGo result pages, "site:" queries for ATS links) | Not built. The lead's research on 2026-12-12 found these pages blocked or challenged for automated clients, and their terms forbid automated querying. Discovery grows through the lead resolver, the registry and the feeds instead. |
| LinkedIn, Indeed, Naukri, Instahyre, Glassdoor, Wellfound (AngelList), Cutshort, foundit, Internshala and similar Indian job portals | Not used and never fetched (guarded in code). Login, CAPTCHA or bot-detection walls, no public job API, scraping prohibited by their terms. The web UI offers alert-only deep-link search buttons for them, and a pasted link from them is explained instead of fetched. |
| Arbeitnow | Rejected on 2026-12-12 (`IncompleteRead`), **built in Round 3** after the cause was found: the gzip-encoded answer is truncated, the plain one is not (see the feeds table). |
| Hasjob (`https://hasjob.co/feed`) | Reachable (22 entries), but the sample was dominated by commission-only and spam listings. |
| The Muse public API | `https://www.themuse.com/api/public/jobs` returned HTTP 404 today. |
| Microsoft careers (`apply.careers.microsoft.com/api/pcsx/search`) | HTTP 429 on the first request: rate-limit / bot protection. Not used. |
| Uber careers (`/api/loadSearchJobsResults`) | HTTP 403. Not used. |
| Y Combinator jobs / Work at a Startup | Only HTML (and login for details); no public JSON. YC companies are covered through their own Greenhouse/Lever/Ashby boards in the registry. |
| Keka, Zoho Recruit, Darwinbox, Freshteam, Jobvite, iCIMS, SuccessFactors, Oracle HCM | No uniform public JSON: per-tenant HTML or JavaScript-rendered pages, tenant GUIDs only found by rendering the page (Keka reported "Invalid Tenant" without one), Freshteam sample returned 503. Not scraped. A company on one of these can still be watched through the UI as an alert-only deep link. |
| Join.com, Pinpoint | Sample endpoints returned 404; no verified public board found today. |
| Google, Apple, Meta careers | No documented public JSON; internal endpoints. Not used. |

## Honest limits

* A company that hosts its own careers page (no ATS in the table) is invisible until the user adds a URL that exposes one of the
  supported boards; `sources.detect()` tells them whether it does.
* Workday `posted` dates are approximate and capped at "30 days ago" for older postings.
* Remote boards mix many US-only listings; the fit scorer's location rules decide what counts for an India profile.
* Slug-guessed registry entries are checked against the board owner name where the ATS exposes it (Greenhouse, SmartRecruiters,
  Recruitee); on Lever, Ashby and Workable a slug could in principle belong to a different company with the same name.
