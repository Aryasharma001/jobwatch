# Job sources: what jobwatch reads, and the evidence

Every source below is a public, documented or openly published endpoint that works with a plain HTTP GET (one exception:
Workday's read-only jobs search, below), no login and no API key, no CAPTCHA and no bot-detection bypass. Everything was fetched
live on **2026-12-12** from the code in `src/jobwatch/sources/` (counts are what the adapters returned that day; they move
constantly). "Fillable" means Assisted apply can type the person's details into that vendor's form in their own Chrome tab
through the jobwatch extension (Greenhouse, Ashby, Lever, Workable and Recruitee since Round 3; Breezy, Teamtailor, Personio,
Pinpoint, Keka, Freshteam, Jobvite and JazzHR since 2026-12-28). On every site the person checks the form and clicks Submit;
jobwatch never submits. Everything else ("no" below) has no form filler: the person gets the alert and the direct link, Assisted
apply opens the posting in a new tab and the jobwatch tab offers Copy answers and I applied. SmartRecruiters' apply pages sit
behind a bot wall, so jobwatch only links to them. An Atlassian careers posting links to the iCIMS employer site its Apply
button leads to (read from the list or the detail page); jobwatch only links there. Round 3 additions (lead resolver, Arbeitnow)
were verified on **2026-12-13**.

Rerun the live checks yourself: `JOBWATCH_LIVE=1 PYTHONPATH=src .venv/bin/python -m unittest discover -s tests/sources -t . -v`

## Company boards (ATS adapters, `kind = "ats"`)

| Source | Endpoint (no auth) | Live sample 2026-12-12 | Fillable | Notes |
|---|---|---|---|---|
| greenhouse | `GET https://boards-api.greenhouse.io/v1/boards/{token}/jobs`, detail `/jobs/{id}` | databricks: 802 jobs | yes | apply_url = `https://job-boards.greenhouse.io/{token}/jobs/{id}`. Public board API documented by Greenhouse. |
| lever | `GET https://api.lever.co/v0/postings/{token}?mode=json` (EU: `api.eu.lever.co`) | palantir: 309 jobs | yes (Round 3) | Description included in the list. apply_url = posting + `/apply`. Documented public postings API. |
| ashby | `GET https://api.ashbyhq.com/posting-api/job-board/{token}` | Serval: 72 jobs | yes | apply_url = jobUrl + `/application`. Unlisted jobs hidden. Documented public job-board API. |
| rippling | `GET https://api.rippling.com/platform/api/ats/v1/board/{token}/jobs` | rippling: 441 rows | no | One row per location, merged into one job per posting. |
| radancy (TalentBrew) | `GET {site}/jobs/xml/?rss=true` | (legacy-verified; ServiceNow site in registry) | no | Only career sites that publish the XML feed. |
| smartrecruiters | `GET api.smartrecruiters.com/v1/companies/{token}/postings` | 2 jobs | no | [basis](#reading-basis) |
| amazon | `GET https://www.amazon.jobs/en/search.json?base_query=...&loc_query=India&sort=recent` | "software development engineer", India: 202 jobs (3 pages) | no | Applying needs an Amazon login. |
| atlassian | `GET https://www.atlassian.com/company/careers/all-jobs` (server-rendered list page, one request), detail `GET https://www.atlassian.com/company/careers/details/{id}` | 2026-12-28: 201 postings in 14 categories, all 201 read (79 engineering-looking titles, 10 in Bengaluru or India, 65 engineering with remote wording); a detail page was read for a Bengaluru posting (2,293 characters of description); a pasted detail link resolved to that posting | no (alert only) | HTML rows `<tr><td><a href="/company/careers/details/{id}">title</a></td><td>location</td></tr>` under one `<h3>` per category. Locations read like `Bengaluru or Remote` (kept as written; `Remote or Remote` becomes `Remote`; four rows have none). No ATS board of Atlassian answers on any vendor jobwatch reads (checked 2026-12-28), so this public list is the source. The page names no posting date. The apply button leads to an iCIMS careers site (during an outage notice, to a form page that carries that address). Nothing is filled from the careers page itself. When the list or the detail page carries the iCIMS address, it becomes the job's apply link; until it is known, the posting page is the apply link. Either way the person applies there themselves (Assisted apply opens it in a new tab with Copy answers in the jobwatch tab). Token is unused (`Atlassian = atlassian:atlassian`). A list with no rows is reported as a layout change, not as no jobs. |
| workable | `GET www.workable.com/api/accounts/{token}?details=true` | 2026-12-30: 71 | yes (Round 3) | [basis](#reading-basis) |
| recruitee | `GET https://{token}.recruitee.com/api/offers/` | bunq: 21 jobs | yes (Round 3) | Public offers API. Unknown subdomains answer HTTP 404. |
| teamtailor | `GET https://{token}.teamtailor.com/jobs.rss` | career: 17 jobs | fills, you submit | Public RSS feed. Form: `GET <item link>/applications/new` (server-rendered HTML; the job page names this address). Assist-only: the form sends hidden typing, paste, pointer and device signals. Custom career domains are not filled. |
| personio | `GET https://{token}.jobs.personio.de/xml` (`.com` fallback) | personio: 63 jobs | fills, you submit | Public XML feed (no apply address in it). Form: `GET https://{token}.jobs.personio.de/job/{id}/apply?display=en` (server-rendered HTML). Assist-only: Submit stays disabled until a Cloudflare Turnstile check passes. Boards only on `jobs.personio.com` are not filled (that address was not verified). |
| breezy | `GET https://{token}.breezy.hr/json` | breezy-hr: 7 jobs | fills, you submit | Public JSON. Form: `GET <posting url>/apply` (`/p/<id>-<slug>/apply`); the raw page is a shell whose `script#portal-data` JSON holds the form settings and questions. Assist-only until a confirmation page has been seen. |
| pinpoint | `GET https://{token}.pinpointhq.com/postings.json` | 2026-12-28: three boards answered (2, 17 and 3 postings; the adapter read all 17 of the one re-read); an unknown board answers HTTP 404 | fills, you submit | Public JSON (title, url, location, workplace type, description; no posting date). Form: `GET <posting url>/applications/new` (server-rendered inputs plus the JSON props of its React fields). Assist-only: a required consent box jobwatch never ticks. |
| keka | `GET {token}.keka.com/careers/api/jobs/default/active` | 2026-12-30: 7 sites | fills | [basis](#reading-basis) |
| freshteam | `GET {token}.freshteam.com/jobs` (list page) | 2026-12-30: 3 | fills, you submit | [basis](#reading-basis) |
| jobvite | `GET https://jobs.jobvite.com/{token}/jobs` (server-rendered list page) | 2026-12-28: one career site answered (7 postings in category tables, all 7 read); an unknown name redirects to a Jobvite search page (no rows) | fills, you submit | HTML list (`td.jv-job-list-name a`, `td.jv-job-list-location`). Form: `GET /{token}/job/{id}/apply` (the questions are JSON in `preloadedData.applyFields`). Assist-only: later steps, the confirmation page and any check at Submit were not seen. Paging of a very long list is not verified. Not slug-probed (an unknown name leads to another page). |
| jazzhr | `GET https://{token}.applytojob.com/apply` (server-rendered list page) | 2026-12-28: one board answered (24 postings, all read); an unknown board redirects to the vendor's marketing site | fills, you submit | HTML list (`li.list-group-item`; only links on the board's own host count). Form: on the posting page `/apply/{id}/{slug}`. Assist-only: a reCAPTCHA checkbox, required marked only by an asterisk, Submit is a link. Not slug-probed. |
| zohorecruit | `GET {host}/jobs/Careers/rss`, else the `/jobs/Careers` page | 2026-12-30: 9, 55 | no | [basis](#reading-basis) |
| gem | `GET https://api.gem.com/job_board/v0/{token}/job_posts/` | gem: 1 job | no | Public job-board API. |
| bamboohr | `GET https://{token}.bamboohr.com/careers/list` with `Accept: application/json` | lendio: 2 jobs, evisions: 1 job | no | Unknown slugs return the marketing page (HTML) and are treated as "no board". No dates or descriptions in the list. |
| workday | `POST {tenant}.{wdN}.myworkdayjobs.com/wday/cxs/{tenant}/{site}/jobs` | 77 per sweep | no | [basis](#reading-basis) |
| kula | `GET careers.kula.ai/{account}` (public page) | 2026-12-30: 21, 44 | no | [basis](#reading-basis) |
| oraclecloud | `GET {host}/hcmRestApi/.../recruitingCEJobRequisitions` | 2026-12-30: 18 | no | [basis](#reading-basis) |

## Reading basis

Checked on 2026-12-30. Every request is a GET but one (Workday, below). robots.txt is read the way RFC 9309 says
(`sources/robots.py`: the longest matching rule wins, Allow wins a tie, `*` and `$` wildcards, percent-encoding normalised, the
group for jobwatch's product token, else `*`). A missing file (4xx) allows everything; 401, 403, 429, 5xx or no answer keeps
jobwatch away. The readers marked "checked" ask robots.txt before each read; for the others the endpoint below was checked on
one real tenant, robots.txt only.

| Vendor | Endpoint (GET) | robots.txt for jobwatch | Basis |
|---|---|---|---|
| greenhouse | `boards-api.greenhouse.io/v1/boards/{t}/jobs` | allowed (`Disallow: /embed/` only) | [docs][gh] |
| lever | `api.lever.co/v0/postings/{t}` (EU host too) | allowed (`Allow: /`) | [docs][lv] |
| ashby | `api.ashbyhq.com/posting-api/job-board/{t}` | none published (401 on every path) | [docs][ab] |
| smartrecruiters | `api.smartrecruiters.com/v1/companies/{t}/postings` | `*` disallowed; one preview bot allowed | [docs][sr] |
| workable | `www.workable.com/api/accounts/{t}?details=true` | allowed (`/j/`, `/admin` closed); checked | [docs][wk] |
| recruitee | `{t}.recruitee.com/api/offers/` | allowed (redirects to the company's domain: `Allow: /`) | [docs][rc] |
| teamtailor | `{t}.teamtailor.com/jobs.rss` | allowed (`/app/`, `/jobs/internal/` closed) | [docs][tt] |
| personio | `{t}.jobs.personio.de/xml` | allowed (`Allow: /`) | [docs][pe] |
| breezy | `{t}.breezy.hr/json` | allowed (empty `Disallow`) | none found |
| pinpoint | `{t}.pinpointhq.com/postings.json` | allowed (single postings closed) | [docs][pp] |
| gem | `api.gem.com/job_board/v0/{t}/job_posts/` | none published (403 on every path) | [docs][gm] |
| bamboohr | `{t}.bamboohr.com/careers/list` | allowed (empty `Disallow`) | none found |
| rippling | `api.rippling.com/platform/api/ats/v1/board/{t}/jobs` | none (404) | none found |
| keka | `{t}.keka.com/careers/api/jobs/default/active` | allowed (`Disallow: /`, `Allow: /careers`); checked | none found |
| freshteam | `{t}.freshteam.com/jobs` (list page) | allowed (`Allow: /jobs`, `Disallow: /`); checked | none found |
| jobvite | `jobs.jobvite.com/{t}/jobs` | none (404) | none found |
| jazzhr | `{t}.applytojob.com/apply` | allowed (`/cb` closed) | none found |
| zohorecruit | `{host}/jobs/Careers/rss`, else `{host}/jobs/Careers` | allowed (`Allow: /jobs/*`); checked | none found |
| workday | POST `{tenant}.{wdN}.myworkdayjobs.com/wday/cxs/{tenant}/{site}/jobs` | allowed; checked | its own page's search |
| workday (fallback) | `{tenant}.{wdN}.myworkdayjobs.com/{site}/siteMap.xml` | allowed; named by robots.txt | robots.txt |
| kula | `careers.kula.ai/{account}` (page) | allowed; `/api/` closed and never read; checked | none found |
| oraclecloud | `{host}/hcmRestApi/resources/latest/recruitingCEJobRequisitions` | none (404); checked | [docs][or] |
| amazon | `www.amazon.jobs/en/search.json` | allowed (`/internal` closed) | none found |
| radancy | `{site}/jobs/xml/?rss=true` | allowed (`Allow: /`) | the site's feed |
| atlassian | `www.atlassian.com/company/careers/all-jobs` | allowed | public page |

Changed on 2026-12-30: Workable reads only its documented list (the POST search and the v2 detail are gone). Workday keeps its
one documented exception, a POST: the read-only jobs search its own public career page sends (a body of `appliedFacets`,
`limit`, `offset` and `searchText` only; it creates nothing; robots.txt allows `/wday/cxs`, checked before each read). When the
search answers an error, the sitemap robots.txt names is read instead (the 100 newest postings, no dates). Freshteam reads its
`/jobs` page, because robots.txt closes the widget JSON; Zoho Recruit also reads `.in` and custom-domain sites, through the
career page when the feed is off. SmartRecruiters stays on its documented Posting API (listed under access without
authentication), although its host's robots.txt is for one preview bot only; Ashby and Gem publish no robots.txt and document
their APIs. Plain careers pages also pass the robots.txt check, and a Trakstar Hire list linked from a careers page is read as a
plain page.

[gh]: https://developers.greenhouse.io/job-board.html
[lv]: https://github.com/lever/postings-api
[ab]: https://developers.ashbyhq.com/docs/public-job-posting-api
[sr]: https://developers.smartrecruiters.com/docs/posting-api
[wk]: https://help.workable.com/hc/en-us/articles/115012771647
[rc]: https://docs.recruitee.com/reference/offers
[tt]: https://support.teamtailor.com/en/articles/11171756-rss-feed-how-to-guide
[pe]: https://developer.personio.de/reference/get_xml
[pp]: https://developers.pinpointhq.com/docs/jobs-widget-overview
[gm]: https://help.gem.com/databases/gem-help-center/the-job-board-api
[or]: https://docs.oracle.com/en/cloud/saas/human-resources/farws/op-recruitingcejobrequisitions-get.html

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
then grown on 2026-12-23 with harvested board tokens and on 2026-12-30 with boards on the vendors Indian employers use (below).
Every entry is `{name, ats, token, tier: "market"}` and its board returned live jobs with at least one engineering title
when probed.

* **3,502 boards.** Per ATS: greenhouse 1,560, ashby 950, keka 510, lever 325, workday 53, zohorecruit 39, smartrecruiters 36,
  workable 20, kula 5, amazon 1, atlassian 1, rippling 1, radancy 1. 3,365 boards (greenhouse + ashby + lever + keka + workable)
  are fillable.
* Seen across the registry: **55,518 engineering-titled postings, of which 8,403 list an Indian location**: 18,239 / 1,802 on
  2026-12-12 for the original 527 boards, 32,691 / 3,168 on 2026-12-23 for the 2,393 added boards, 79 / 10 for the Atlassian
  careers list on 2026-12-28, and 4,509 / 3,423 on 2026-12-30 and 31 for the boards on the India vendors; the totals are those
  seen when each board was probed. Since 2026-12-30 an Indian location is a place name (Bengaluru or Bangalore, Gurugram or
  Gurgaon, Delhi, NCR, Noida, Pune, Hyderabad, Chennai, Mumbai, Kolkata, Ahmedabad, Kochi, Jaipur, Indore, Chandigarh,
  Coimbatore, Thiruvananthapuram or Trivandrum), "India" or "Pan India", in a location segment that does not put Kochi,
  Hyderabad, Delhi or NCR in Japan, Pakistan, the US or Canada; on Workday the place in the posting address also counts (its
  location often reads "N Locations"), and on SmartRecruiters the country code IN. These are title-level counts; the fit scorer
  decides which are right for a profile.
* India vendors (2026-12-30 and 31): `--tokens` also takes `keka:<tenant>`, `zohorecruit:<slug or site host>`,
  `workable:<account>`, `workday:<tenant>/<wdN>/<site>`, `smartrecruiters:<company>`, `jazzhr:<slug>`, `kula:<account>` and
  `oraclecloud:<host>/<site number>` lines; on these a board is added only when it has an engineering posting located in India
  (remote wording alone is not enough). robots.txt was read on two or more tenant hosts per vendor with RFC 9309 longest-match
  rules, and the readers check it again before every read (see [basis](#reading-basis)). Darwinbox boards are not added (its
  careers pages answer automated clients with a Cloudflare challenge). 585 boards were added:
  - Keka: 1,128 tenant names from one web-archive index lookup of `*.keka.com/careers` addresses; 1,126 probed (one GET each),
    766 answered, 537 with engineering titles, 510 added with 2,887 India engineering postings. The vendor's own demo tenant and
    one other test tenant were skipped. Keka entries carry a readable form of the tenant name.
  - Zoho Recruit: 151 sites (110 `.zohorecruit.in` and 37 `.zohorecruit.com` sites from the web archive, 4 named by careers
    pages); 39 added with 281 India engineering postings. The archive index answers these lookups slowly (about 11 sites per
    request, often HTTP 503 or 504), so the `.in` list is a sample; a full list would take about 330 paged index requests.
  - Workable: 65 employers with engineering postings in India, from the India job-search pages Workable's own sitemap lists
    (robots.txt allows `/search/*`); account names were found from the employer's name and checked against the board's own name.
    Workable answered HTTP 429 after about 20 lookups, so 30 of the 65 were looked up; 20 boards added with 96 India engineering
    postings; 3 accounts were left for a later run.
  - Workday: 20 tenants from archived posting addresses with an Indian place (a sample: the archive answered most of these lookups
    with HTTP 503 or 504) and 4 named by careers pages: 9 added, 44 India engineering postings.
  - Kula 5 (47 India engineering postings), SmartRecruiters 1 (62), Lever 1 (5); one Oracle Recruiting site and one JazzHR board
    answered but had no engineering posting located in India.
  - Explicit `Name = ats:token` lines in `candidates.txt` hold the boards named by careers pages. Tokens mode now reads the deny
    lines too: they are never probed and are removed from the registry (five rows were removed this way: four that list another
    company's roles and one placeholder site).
  - Pacing: at most 6 threads; probes on one India vendor start 0.3 s apart (Keka 0.5 s, Kula and Oracle 1 s); Workable has one
    thread of its own with 3 s between probes; a 429 pauses that vendor for its Retry-After (at least 60 s), or ends its
    probes for the run when the wait is not stated or is longer than 15 minutes. Keka's rate limit counts all tenants
    together: a sample of 60 boards at 4 threads (about 3 requests a second) got HTTP 429 on 7 of 84 requests, on
    different tenant hosts.
  - Added sweep cost (timed samples through the adapters): Keka 1 GET and 46 KB per board, median 0.4 s; Zoho Recruit about 3
    requests (robots.txt, the feed, then the career page when the feed is off) and 270 KB per board, 2 s; Kula 1 GET and 66 KB,
    3 s; Workday up to 8 search pages; SmartRecruiters 4 requests for a 186-posting board; Workable 1 GET per board (not timed:
    it was answering 429). The 585 boards add about 720 requests and about 35 MB per market sweep, plus one robots.txt read per
    host every 12 hours (about 560), and about 1 minute at 12 workers if every vendor allowed that rate. Keka does not: paced at
    2 requests a second, below the rate that drew 429s, its 510 boards need about 4 minutes, and about 8 when their robots.txt
    is read too. net.py's per-host hold does not slow the other Keka tenants after a 429.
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

## Daily discovery of new boards (`discovery/tenants.py`, the discovery lane)

Once a day (first run an hour after start, never while a market sweep runs; off with the switch on Dream companies) jobwatch
looks for careers boards added since its last run. Free sources only, no key, no account:
* Wayback Machine CDX index (`web.archive.org/cdx/search/cdx`, no robots.txt): board addresses archived since the last run on
  Keka, Zoho Recruit (.in and .com), Workday (postings in India or your places), Workable, Lever, Greenhouse, Kula, Recruitee,
  Breezy, BambooHR, Teamtailor, Pinpoint and JazzHR. One request per vendor on a quiet day; requests at least 2 s apart, at
  most 3 pages of 5,000 lines per vendor; a 429 or 503 Retry-After up to 5 minutes is waited out once, a longer one ends the
  lookups for the day. The index lags, so each window overlaps the last by two days (seven days at most); a failed lookup is
  asked again the next day. Measured 2026-12-31: a 7-day Keka lookup answered in 27 s, a 30-day one HTTP 504 after 61 s.
* Workable's documented cross-company search (`jobs.workable.com/jobs.md`, allowed by its robots.txt): engineering roles in
  India and your places posted since the last run. It names companies, not accounts, so each new name (at most 10 a day) is
  checked with the one documented account read and kept only when the account's own name is that company's.
* Not used: certificate transparency (crt.sh: its robots.txt answered HTTP 502 on every check, which keeps jobwatch away), and
  Ashby and SmartRecruiters boards (robots.txt of their API hosts keeps jobwatch away: HTTP 401, `Disallow: /`).

Each new board is read once through its adapter, robots.txt first, with the registry's guards (sandbox, demo and test boards and
placeholder postings prove nothing). It is added when it has an engineering posting in India or one of your places (Greenhouse
and Lever also open remote ones), is not a dream company and not marked Not this company. At most 100 boards a day and 300
reads a run; a vendor that answers 429 waits for the next day. Added boards go to the local companies table (tier `found`, never
`companies.json`) and every market sweep reads them like the registry. A board read once is not read again for 90 days.

## Jobs found on the web (`source = "web"`, `sources/web_finds.py`)

A results page of LinkedIn, Naukri or a similar site that the person opened in their own browser and sent to jobwatch with the
extension's Send this page becomes jobs built only from that page's text (title, company, place). jobwatch never fetches those
sites, so these rows have no description to read (they never use the description budget) and keep only Open posting: Assisted
apply is offered only for a link on the employer's own board.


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
  (`api.ashbyhq.com/posting-api/job-board/{slug}`), Workable (`www.workable.com/api/accounts/{slug}?details=true`) and
  Recruitee
  (`{slug}.recruitee.com/api/offers/`). All five answer **HTTP 404 for an unknown board** (verified 2026-12-13). The first wave
  that finds a board wins, then titles are fuzzy-matched (token overlap with synonyms such as Sr/Senior, SDE, back-end/backend)
  and the best five postings are returned.
* Live check 2026-12-13: a Greenhouse job link resolved with one request; "Senior Software Engineer at <registry company>" returned
  five Greenhouse postings from the registry board; a company name with "Technologies" found its Lever board on the second wave; a
  company name found its Workable board through the widget list (since 2026-12-30: Workable's documented account list).
* LinkedIn, Indeed, Naukri, Glassdoor, Instahyre, Wellfound (also angel.co) and Cutshort links are never fetched (`off_limits_site`
  is checked before any request in `resolve_lead`, `resolve_company` and `detect`; unit tests patch net's request function to prove
  it); the caller explains why and the user opens the posting themselves. jobwatch's own HTTP client refuses these hosts, and
  neither jobwatch nor its extension works on them (the extension's deny list, `extension/src/shared/denylist.js`).

## Rejected or not included, and why

| Candidate | Verdict |
|---|---|
| Keyless search-engine scraping (Google, Bing, DuckDuckGo result pages, "site:" queries for ATS links) | Not built. The lead's research on 2026-12-12 found these pages blocked or challenged for automated clients, and their terms forbid automated querying. Discovery grows through the lead resolver, the registry and the feeds instead. |
| LinkedIn, Indeed, Naukri, Instahyre, Glassdoor, Wellfound (AngelList), Cutshort, foundit, Internshala and similar Indian job portals | Never fetched by jobwatch's HTTP client (guarded in code): login, CAPTCHA or bot-detection walls, no public job API, terms that restrict automation. jobwatch offers search links to them that open in the person's own browser, and a pasted link from them is explained instead of fetched. |
| Arbeitnow | Rejected on 2026-12-12 (`IncompleteRead`), **built in Round 3** after the cause was found: the gzip-encoded answer is truncated, the plain one is not (see the feeds table). |
| Hasjob (`https://hasjob.co/feed`) | Reachable (22 entries), but the sample was dominated by commission-only and spam listings. |
| The Muse public API | `https://www.themuse.com/api/public/jobs` returned HTTP 404 today. |
| Microsoft careers (`apply.careers.microsoft.com/api/pcsx/search`) | HTTP 429 on the first request: rate-limit / bot protection. Not used. |
| Uber careers (`/api/loadSearchJobsResults`) | HTTP 403. Not used. |
| Y Combinator jobs / Work at a Startup | Only HTML (and login for details); no public JSON. YC companies are covered through their own Greenhouse/Lever/Ashby boards in the registry. |
| Darwinbox, iCIMS, SuccessFactors | No uniform public JSON. Darwinbox's one page opened (2026-12-30): a Cloudflare challenge. |
| TurboHire | robots.txt disallows every reader but one search engine's (2026-12-30), so these lists are never read. |
| Join.com | Sample endpoints returned 404; no verified public board found today. |
| Google, Apple, Meta careers | No documented public JSON; internal endpoints. Not used. |

## Honest limits

* A company that hosts its own careers page (no ATS in the table) is invisible until the user adds a URL that exposes one of the
  supported boards; `sources.detect()` tells them whether it does.
* Workday `posted` dates are approximate ("Posted 3 Days Ago"); its sitemap fallback lists only the 100 newest postings.
* Recruitee documents a token for its Careers Site API from 10 February 2027; jobwatch then cannot read those boards.
* Remote boards mix many US-only listings; the fit scorer's location rules decide what counts for an India profile.
* Slug-guessed registry entries are checked against the board owner name where the ATS exposes it (Greenhouse, SmartRecruiters,
  Recruitee); on Lever, Ashby and Workable a slug could in principle belong to a different company with the same name.
* `detect()` keeps a guessed slug only when the board, its postings or its owner name name the company (or its domain);
  a name of two letters proves nothing, and a board of placeholder postings ("test") proves nothing either.
