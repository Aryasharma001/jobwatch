# Job sources: what jobwatch reads, and the evidence

Every source below is a public, documented or openly published endpoint that works with a plain HTTP GET/POST, no login and no API key,
no CAPTCHA and no bot-detection bypass. Everything was fetched live on **2026-12-12** from the code in `src/jobwatch/sources/`
(counts are what the adapters returned that day; they move constantly). "Applyable" means the apply agent can fill the form in the
user's own browser (Greenhouse, Ashby, Lever, Workable and Recruitee since Round 3; Breezy, Teamtailor, Personio, Pinpoint, Keka,
Freshteam, Jobvite and JazzHR since 2026-12-28, filled and left for the person to submit); everything else ("no" below) has no form
filler and is alert only (the user gets the alert and the direct link) until the owner turns its site on under Settings, Signed-in
sites (docs/SESSIONS.md): a Workday or iCIMS employer, a BambooHR or Zoho Recruit careers site and the like are then applied to in
jobwatch's own window there, where the owner signed in. SmartRecruiters (its apply pages sit behind a bot wall) never asks for a
sign-in and stays alert only. An Atlassian careers posting belongs to the iCIMS employer site its Apply button leads to (read from
the list or the detail page): the owner turns that iCIMS site on and signs in or creates the account there; the careers page itself
never asks for a sign-in.
Round 3 additions (lead resolver, Arbeitnow) were verified on **2026-12-13**.

Rerun the live checks yourself: `JOBWATCH_LIVE=1 PYTHONPATH=src .venv/bin/python -m unittest discover -s tests/sources -t . -v`

## Company boards (ATS adapters, `kind = "ats"`)

| Source | Endpoint (no auth) | Live sample 2026-12-12 | Applyable | Notes |
|---|---|---|---|---|
| greenhouse | `GET https://boards-api.greenhouse.io/v1/boards/{token}/jobs`, detail `/jobs/{id}` | databricks: 802 jobs | yes | apply_url = `https://job-boards.greenhouse.io/{token}/jobs/{id}`. Public board API documented by Greenhouse. |
| lever | `GET https://api.lever.co/v0/postings/{token}?mode=json` (EU: `api.eu.lever.co`) | palantir: 309 jobs | yes (Round 3) | Description included in the list. apply_url = posting + `/apply`. Documented public postings API. |
| ashby | `GET https://api.ashbyhq.com/posting-api/job-board/{token}` | Serval: 72 jobs | yes | apply_url = jobUrl + `/application`. Unlisted jobs hidden. Documented public job-board API. |
| rippling | `GET https://api.rippling.com/platform/api/ats/v1/board/{token}/jobs` | rippling: 441 rows | no | One row per location, merged into one job per posting. |
| radancy (TalentBrew) | `GET {site}/jobs/xml/?rss=true` | (legacy-verified; ServiceNow site in registry) | no | Only career sites that publish the XML feed. |
| smartrecruiters | `GET https://api.smartrecruiters.com/v1/companies/{token}/postings` | smartrecruiters: 2 jobs | no (alert only) | Paginated (100/page, capped at 1000). Documented public Posting API. The apply pages sit behind DataDome bot protection (iteration 1), so its hosts are never a signed-in site (`sessions.WALLED_HOSTS`). |
| amazon | `GET https://www.amazon.jobs/en/search.json?base_query=...&loc_query=India&sort=recent` | "software development engineer", India: 202 jobs (3 pages) | no | Applying needs an Amazon login. |
| atlassian | `GET https://www.atlassian.com/company/careers/all-jobs` (server-rendered list page, one request), detail `GET https://www.atlassian.com/company/careers/details/{id}` | 2026-12-28: 201 postings in 14 categories, all 201 read (79 engineering-looking titles, 10 in Bengaluru or India, 65 engineering with remote wording); a detail page was read for a Bengaluru posting (2,293 characters of description); a pasted detail link resolved to that posting | no (alert only until its iCIMS site is turned on) | HTML rows `<tr><td><a href="/company/careers/details/{id}">title</a></td><td>location</td></tr>` under one `<h3>` per category. Locations read like `Bengaluru or Remote` (kept as written; `Remote or Remote` becomes `Remote`; four rows have none). No ATS board of Atlassian answers on any vendor jobwatch reads (checked 2026-12-28), so this public list is the source. The page names no posting date. The apply button leads to an iCIMS careers site (during an outage notice, to a form page that carries that address). Nothing is filled from the careers page itself. When the list or the detail page carries the iCIMS address, it becomes the job's apply link and the job belongs to that iCIMS employer site: it is alert only until the owner turns that site on under Settings, Signed-in sites and signs in or creates the account there, and then it is applied to in the owner's signed-in session (only an apply address on an iCIMS host names a site, `sessions.APPLIES_ELSEWHERE`). Until the address is known, the posting page is the apply link, the job belongs to no site and nothing asks for a sign-in; the job page says which of the two it is. Token is unused (`Atlassian = atlassian:atlassian`). A list with no rows is reported as a layout change, not as no jobs. |
| workable | `POST https://apply.workable.com/api/v3/accounts/{token}/jobs`, detail `GET /api/v2/accounts/{token}/jobs/{shortcode}`; GET-only list `GET /api/v1/widget/accounts/{token}` (used by the lead resolver, 404 for unknown accounts) | huggingface: 7 jobs (verified early on 2026-12-12; after about 80 further requests the host answered HTTP 429 with Retry-After 30 for the rest of the session); widget list 7 jobs on 2026-12-13 | yes (Round 3) | The JSON behind every apply.workable.com page. Rate-limits bursts: keep Workable boards on the slow market tier. |
| recruitee | `GET https://{token}.recruitee.com/api/offers/` | bunq: 21 jobs | yes (Round 3) | Public offers API. Unknown subdomains answer HTTP 404. |
| teamtailor | `GET https://{token}.teamtailor.com/jobs.rss` | career: 17 jobs | fills, you submit | Public RSS feed. Form: `GET <item link>/applications/new` (server-rendered HTML; the job page names this address). Assist-only: the form sends hidden typing, paste, pointer and device signals. Custom career domains are not filled. |
| personio | `GET https://{token}.jobs.personio.de/xml` (`.com` fallback) | personio: 63 jobs | fills, you submit | Public XML feed (no apply address in it). Form: `GET https://{token}.jobs.personio.de/job/{id}/apply?display=en` (server-rendered HTML). Assist-only: Submit stays disabled until a Cloudflare Turnstile check passes. Boards only on `jobs.personio.com` are not filled (that address was not verified). |
| breezy | `GET https://{token}.breezy.hr/json` | breezy-hr: 7 jobs | fills, you submit | Public JSON. Form: `GET <posting url>/apply` (`/p/<id>-<slug>/apply`); the raw page is a shell whose `script#portal-data` JSON holds the form settings and questions. Assist-only until a confirmation page has been seen. |
| pinpoint | `GET https://{token}.pinpointhq.com/postings.json` | 2026-12-28: three boards answered (2, 17 and 3 postings; the adapter read all 17 of the one re-read); an unknown board answers HTTP 404 | fills, you submit | Public JSON (title, url, location, workplace type, description; no posting date). Form: `GET <posting url>/applications/new` (server-rendered inputs plus the JSON props of its React fields). Assist-only: a required consent box jobwatch never ticks. |
| keka | `GET https://{token}.keka.com/careers/api/jobs/default/active` (the list the careers page itself loads) | 2026-12-28: two tenants answered (a vendor demo tenant with more than 300 postings, and 6); an unknown tenant redirects to `TenantNotFound.html` | fills, you submit | Public JSON (id, title, locations, publishedOn, salary range, description). Posting `/careers/jobdetails/{id}`; form `GET /careers/applyjob/{id}` plus the field list `GET /careers/{id}/2/applicationform`. Assist-only: a picture CAPTCHA and two consent boxes. Careers sites split into business-unit portals (`/careers/{portal}/...`) are not read. |
| freshteam | `GET https://{token}.freshteam.com/hire/widgets/jobs.json` (the jobs widget) | 2026-12-28: one site answered (3 postings, with branches and roles; all 3 read); an unknown site answers an HTML 404 page with status 200 (read as "no board") | fills, you submit | Public JSON (unique_id, title, url, remote, created_at, branch). Form: the posting page with `#applicant-form`; the field list is JSON in the submit button's onclick. Assist-only: a reCAPTCHA checkbox. |
| jobvite | `GET https://jobs.jobvite.com/{token}/jobs` (server-rendered list page) | 2026-12-28: one career site answered (7 postings in category tables, all 7 read); an unknown name redirects to a Jobvite search page (no rows) | fills, you submit | HTML list (`td.jv-job-list-name a`, `td.jv-job-list-location`). Form: `GET /{token}/job/{id}/apply` (the questions are JSON in `preloadedData.applyFields`). Assist-only: later steps, the confirmation page and any check at Submit were not seen. Paging of a very long list is not verified. Not slug-probed (an unknown name leads to another page). |
| jazzhr | `GET https://{token}.applytojob.com/apply` (server-rendered list page) | 2026-12-28: one board answered (24 postings, all read); an unknown board redirects to the vendor's marketing site | fills, you submit | HTML list (`li.list-group-item`; only links on the board's own host count). Form: on the posting page `/apply/{id}/{slug}`. Assist-only: a reCAPTCHA checkbox, required marked only by an asterisk, Submit is a link. Not slug-probed. |
| zohorecruit | `GET https://{token}.zohorecruit.com/jobs/Careers/rss` | 2026-12-28: one site answered (75 items); sites without open jobs answer the sentence "Oops! It seems that the joblist has been removed." (read as no jobs) | no | Public RSS (title, link, guid = job id, pubDate, location inside the description). The application opens only after a click on the company's page, so jobwatch fills nothing there unless you turn that careers site on under Signed-in sites (its site flow then finds the one Apply control). Only `zohorecruit.com` sites are read (`.in` / `.eu` not verified). |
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

Total of one `fetch_market_feeds` run on 2026-12-12 for an India profile: **392 jobs on the first run and 798 on the second after cross-feed dedupe** (seven feeds, no failures reported; the optional keyed Adzuna feed and the Brave Search API were removed later, nothing needs a key now).

## Registry (`src/jobwatch/sources/data/companies.json`)

Built on 2026-12-12 by `scripts/build_registry.py` from `scripts/candidates.txt` (about 1400 candidate names plus explicit boards),
then grown on 2026-12-23 with harvested board tokens (below). Every entry is `{name, ats, token, tier: "market"}` and its board
returned live jobs with at least one engineering title when probed.

* **2,921 boards.** Per ATS: greenhouse 1,561, ashby 952, lever 325, workday 44, smartrecruiters 35, amazon 1, atlassian 1,
  rippling 1, radancy 1. 2,838 boards (greenhouse + ashby + lever) are applyable.
* Seen across the registry: **51,009 engineering-titled postings, of which 4,980 list an Indian location** (Bengaluru, Hyderabad,
  Pune, Mumbai, Gurugram, Noida, Chennai, Delhi, Kolkata, Ahmedabad, Kochi or "India"): 18,239 / 1,802 on 2026-12-12 for the
  original 527 boards plus 32,691 / 3,168 on 2026-12-23 for the 2,393 added boards, plus 79 / 10 for the Atlassian careers list on 2026-12-28; the totals are
  those seen when each board was probed. Workday postings whose location reads
  "N Locations" are not counted as India, so the real India figure is higher. These are title-level counts; the fit scorer
  decides which are right for a profile.
* Harvested boards (2026-12-23): board tokens were collected from real Greenhouse, Lever and Ashby job URLs found in public lists
  and web archives (21,823 unique tokens), each probed once on its public board API, and added only when the board had an
  engineering posting located in India or with remote wording (2,393 boards after review: greenhouse 1,321, ashby 786, lever
  286; 83,191 postings in total that day, 3,168 India and 8,034 remote-worded engineering postings). The first harvest matched
  remote wording loosely, so some of those remote postings are limited to one country; the builder now skips boards whose only
  remote postings name another country or region, and skips sandbox, demo, test and internal boards (eight such boards were
  removed by hand). Greenhouse entries carry the board's own name, Lever and Ashby entries a readable form of the token. Cost per
  market sweep: one list request per board; a timed sample of 150 added boards fetched at 3.3 boards/s with 6 threads and the
  0.2 s per-host spacing, so the 2,393 boards add about 12 minutes.
  Rerun or extend: `PYTHONPATH=src .venv/bin/python scripts/build_registry.py --tokens harvested.txt --exclude words.txt
  --cache probes.json [--max-add 3000] [--dry-run]` with one `ats:token` per line; existing entries are kept (entries matching
  `--exclude` are removed and printed), boards already listed (same ats and token, or same name on the same ATS) are skipped, the
  best boards come first (India engineering postings, then remote ones), and `--exclude` names a file of words that no token or
  name may contain. The harvested token list is not kept in the repository, so the harvested boards live only in `companies.json`.
* Method: slug variants of each name (`razorpay`, `urban-company`, explicit hints) are probed on Greenhouse, Lever (first two
  variants only: its misses are slow), Ashby and SmartRecruiters; Workday, Amazon, Rippling and Radancy entries are explicit
  `tenant/wdN/site` style tokens. Probing runs with 6 threads and net.py's 0.2 s per-host spacing. Workable, Recruitee, Gem,
  Breezy, Teamtailor and Personio boards are supported by the adapters and by `detect()`, and are slug-probed only with
  `--all-ats` (yield was close to zero for the candidate list; Workable answers bursts with HTTP 429).
* False-match guard: for Greenhouse, SmartRecruiters and Recruitee the board's own company name must resemble the candidate name;
  for Lever and Ashby the company name must appear in the posting text; a deny list (`!ats:token` lines in `candidates.txt`)
  removes slugs known to belong to another company.
* Refresh: `PYTHONPATH=src .venv/bin/python scripts/build_registry.py --cache probes.json` (resumable; add names to
  `scripts/candidates.txt`, one per line, `Name | slug,slug2` for slug hints, `Name = ats:token` for an explicit board). Boards named
  by a candidate line that disappear (404 or empty) drop out on the next run; transient errors keep the previous entry. Boards no
  candidate line names (all harvested ones) are carried over unchanged and not re-probed; remove one with a `!ats:token` line.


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
  it); the caller explains why and the user opens the posting themselves. jobwatch's own HTTP client still refuses these hosts.
  The opt-in exception is not a fetch: once the owner turns a site on under Settings, Signed-in sites, and signs in there in
  jobwatch's own window for that site, jobwatch reads that site's search results and job pages in that signed-in window, within
  the bounds in docs/SESSIONS.md, and pasted links to it are stored and opened there (LinkedIn: docs/LINKEDIN.md).

## Rejected or not included, and why

| Candidate | Verdict |
|---|---|
| Keyless search-engine scraping (Google, Bing, DuckDuckGo result pages, "site:" queries for ATS links) | Not built. The lead's research on 2026-12-12 found these pages blocked or challenged for automated clients, and their terms forbid automated querying. Discovery grows through the lead resolver, the registry and the feeds instead. |
| LinkedIn, Indeed, Naukri, Instahyre, Glassdoor, Wellfound (AngelList), Cutshort, foundit, Internshala and similar Indian job portals | Never fetched by jobwatch's HTTP client (guarded in code): login, CAPTCHA or bot-detection walls, no public job API, terms that restrict automation. The first seven are used only through the owner's own signed-in window after the owner turns them on (docs/SESSIONS.md); the owner carries the account risk their terms describe. The web UI offers alert-only deep-link search buttons for them, and a pasted link from them is explained instead of fetched. |
| Arbeitnow | Rejected on 2026-12-12 (`IncompleteRead`), **built in Round 3** after the cause was found: the gzip-encoded answer is truncated, the plain one is not (see the feeds table). |
| Hasjob (`https://hasjob.co/feed`) | Reachable (22 entries), but the sample was dominated by commission-only and spam listings. |
| The Muse public API | `https://www.themuse.com/api/public/jobs` returned HTTP 404 today. |
| Microsoft careers (`apply.careers.microsoft.com/api/pcsx/search`) | HTTP 429 on the first request: rate-limit / bot protection. Not used. |
| Uber careers (`/api/loadSearchJobsResults`) | HTTP 403. Not used. |
| Y Combinator jobs / Work at a Startup | Only HTML (and login for details); no public JSON. YC companies are covered through their own Greenhouse/Lever/Ashby boards in the registry. |
| Darwinbox, iCIMS, SuccessFactors, Oracle HCM | No uniform public JSON: per-tenant HTML or JavaScript-rendered pages. Not scraped, so their postings are not discovered. A posting link from one of them that you paste is looked up like any careers page; an iCIMS employer site where jobs wait can be turned on under Settings, Signed-in sites and is then applied to in jobwatch's signed-in window (docs/SESSIONS.md). (Keka, Zoho Recruit, Freshteam, Jobvite and Pinpoint were in this list until 2026-12-28, when their public lists above were verified.) |
| Join.com | Sample endpoints returned 404; no verified public board found today. |
| Google, Apple, Meta careers | No documented public JSON; internal endpoints. Not used. |

## Honest limits

* A company that hosts its own careers page (no ATS in the table) is invisible until the user adds a URL that exposes one of the
  supported boards; `sources.detect()` tells them whether it does.
* Workday `posted` dates are approximate and capped at "30 days ago" for older postings.
* Remote boards mix many US-only listings; the fit scorer's location rules decide what counts for an India profile.
* Slug-guessed registry entries are checked against the board owner name where the ATS exposes it (Greenhouse, SmartRecruiters,
  Recruitee); on Lever, Ashby and Workable a slug could in principle belong to a different company with the same name.
