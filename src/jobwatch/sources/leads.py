"""Lead resolver: "Title at Company" text or a pasted job link -> the employer's own ATS posting(s).

Public (re-exported by jobwatch.sources): resolve_lead(text, location="") -> [Job], resolve_company(name) -> [Company],
parse_leads(blob) -> [str]. GET only, through jobwatch.net (retries, per-host spacing, curl fallback). Off-limits sites
(see _common.OFF_LIMITS) are never contacted. Each lead costs at most MAX_PROBES requests, each with an 8 s timeout.
"""
from __future__ import annotations

import re
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Callable, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, quote, unquote, urlparse

from jobwatch import net, posting_time
from jobwatch.models import Company, Job
from jobwatch.sources import (ats_ashby, ats_greenhouse, ats_lever, ats_recruitee, ats_smartrecruiters, ats_workable, ats_workday)
from jobwatch.sources._common import SourceError, clean, flatten, is_ssl_error, iso, jget, looks_engineering, off_limits_site, \
    relative_posted, tget

MAX_PROBES = 12
TIMEOUT = 8
MAX_LEADS = 200
MAX_RESULTS = 5
MIN_TITLE_SCORE = 0.5
RESOLVE_ATS = ("greenhouse", "lever", "ashby", "workable", "recruitee")


def _pkg():
    import jobwatch.sources as S   # lazy: this module is imported at the end of the package __init__
    return S


class _Budget:
    """Request counter shared by every probe of one lead (thread-safe)."""

    def __init__(self, n: int = MAX_PROBES):
        self.left, self._lock = n, threading.Lock()

    def take(self) -> bool:
        with self._lock:
            if self.left <= 0:
                return False
            self.left -= 1
            return True


class _NoBudget(Exception):
    pass


def _guard(url: str) -> None:
    site = off_limits_site(url)
    if site:
        raise SourceError(f"{site} pages are never fetched")


def _get_json(budget: _Budget, url: str, retries: int = 0):
    _guard(url)
    if not budget.take():
        raise _NoBudget()
    return jget(url, timeout=TIMEOUT, retries=retries)


def _get_text(budget: _Budget, url: str) -> str:
    _guard(url)
    if not budget.take():
        raise _NoBudget()
    return tget(url, timeout=TIMEOUT, retries=0)


# ------------------------------------------------------------------------------------------------------------- names
_LEGAL = r"inc|incorporated|llc|llp|ltd|limited|pvt|private|corp|corporation|co|company|plc|gmbh|ag|bv|sa|sas|pte|pty"
_DESCRIPTIVE = r"technologies|technology|tech|labs|software|solutions|systems|services|india|global|group|holdings|hq"


def _words(name: str) -> str:
    n = (name or "").lower().replace("&", " and ")
    n = re.sub(r"['’.]", "", n)
    return re.sub(r"[^a-z0-9]+", " ", n).strip()


def _strip(n: str, pattern: str) -> str:
    out = re.sub(rf"\b({pattern})\b", " ", n)
    out = re.sub(r"\s+", " ", out).strip()
    return out or n


def slug_variants(name: str) -> List[str]:
    """Board-slug guesses for a company name, most likely first: 'Acme Labs Pvt Ltd' -> acmelabs, acme, acme-labs, ..."""
    full = _words(name)
    if not full:
        return []
    legal = _strip(full, _LEGAL)
    core = _strip(legal, _DESCRIPTIVE)
    cands = [legal.replace(" ", ""), core.replace(" ", ""), legal.replace(" ", "-"), core.replace(" ", "-"),
             full.replace(" ", ""), full.replace(" ", "-"), legal.replace(" ", "_")]
    return [v for v in dict.fromkeys(cands) if len(v) >= 2]


def _name_key(name: str) -> str:
    return _strip(_words(name), _LEGAL).replace(" ", "")


# ------------------------------------------------------------------------------------------------------------- titles
_SYN = {"sr": "senior", "snr": "senior", "jr": "junior", "eng": "engineer", "engg": "engineer", "engineering": "engineer",
        "engineers": "engineer", "dev": "developer", "developers": "developer", "mgr": "manager", "i": "1", "ii": "2", "iii": "3",
        "iv": "4", "swe": "software engineer", "sde": "software development engineer", "ml": "machine learning",
        "sre": "site reliability engineer", "fe": "frontend", "be": "backend"}
_STOP = {"the", "a", "an", "of", "and", "for", "at", "in", "to", "with", "or", "on", "m", "f", "d", "w", "x", "gn", "all", "genders"}


def title_tokens(title: str) -> set:
    t = (title or "").lower()
    t = re.sub(r"\bback[\s-]?end\b", "backend", t)
    t = re.sub(r"\bfront[\s-]?end\b", "frontend", t)
    t = re.sub(r"\bfull[\s-]?stack\b", "fullstack", t)
    out = set()
    for w in re.findall(r"[a-z0-9+#]+", t):
        for x in _SYN.get(w, w).split():
            if x not in _STOP:
                out.add(x)
    return out


def title_score(query: str, title: str) -> float:
    """Dice overlap of normalised title tokens, 0..1 ('Sr. Backend Engineer' vs 'Senior Back-end Engineer' = 1.0)."""
    a, b = title_tokens(query), title_tokens(title)
    if not a or not b:
        return 0.0
    return 2.0 * len(a & b) / (len(a) + len(b))


def _loc_match(location: str, job: Job) -> bool:
    words = [w for w in re.findall(r"[a-z]{3,}", (location or "").lower()) if w not in ("remote", "and", "the")]
    jl = (job.location or "").lower()
    return bool(words) and any(w in jl for w in words)


def rank(pool: List[Job], title: str = "", location: str = "") -> List[Job]:
    """Best <= MAX_RESULTS postings: by title similarity (when a title is given), then location match, then newest."""
    seen, uniq = set(), []
    for j in pool:
        if j.key not in seen:
            seen.add(j.key)
            uniq.append(j)
    if title:
        scored = [(title_score(title, j.title), j) for j in uniq]
        scored = [(s + (0.05 if _loc_match(location, j) else 0), j) for s, j in scored if s >= MIN_TITLE_SCORE]
    else:
        scored = [(1.0 + (0.05 if _loc_match(location, j) else 0), j) for j in uniq if looks_engineering(j.title)]
    scored.sort(key=lambda p: (p[0], posting_time.sort_key(posting_time.normalize(p[1].posted))), reverse=True)
    return [j for _, j in scored[:MAX_RESULTS]]


_ROLE_RE = re.compile(r"\b(engineers?|developers?|programmers?|architects?|scientists?|sde|swe|sdet|sre|devops|intern(ship)?|"
                      r"analysts?|designers?|testers?|qa|administrators?|consultants?|specialists?|leads?|managers?|director|"
                      r"head of|cto|vp)\b", re.I)


def split_lead(text: str) -> Tuple[str, str, str]:
    """'Senior Backend Engineer at Acme Corp (Pune)' -> (title, company, location). Missing parts are ''."""
    t = re.sub(r"\s+", " ", (text or "")).strip()
    loc = ""
    m = re.search(r"\s*\(([^()]{2,60})\)\s*$", t)
    if m:
        loc, t = m.group(1).strip(), t[:m.start()].strip()
    m = re.match(r"(.+?)\s+is\s+hiring:?\s+(?:an?\s+)?(.+)$", t, re.I)
    if m:
        return m.group(2).strip(" .:"), m.group(1).strip(), loc
    m = re.match(r"(.+?)\s+(?:at|@)\s+(.+)$", t, re.I)
    if m:
        title, rest = m.group(1).strip(), m.group(2).strip()
        parts = [p.strip() for p in re.split(r"\s+[-–—|·•]\s+|\s*[|·•]\s*", rest) if p.strip()]
        company = parts[0] if parts else rest
        m2 = re.match(r"(.+?),?\s+in\s+(.+)$", company)
        if m2 and not loc:
            company, loc = m2.group(1).strip(), m2.group(2).strip()
        extra = ", ".join(parts[1:])
        return title, company.rstrip(",. "), loc or extra
    parts = [p.strip() for p in re.split(r"\s+[-–—|·•]\s+|\s*[|·•]\s*|:\s+", t) if p.strip()]
    if len(parts) == 1:   # a bare title ("Senior Backend Engineer") names no company; anything else is a company name
        last = t.split(",")[0].split()[-1] if t.split() else ""
        return (t, "", loc) if _ROLE_RE.fullmatch(last) else ("", t, loc)
    roles = [i for i, p in enumerate(parts) if _ROLE_RE.search(p)]
    ti = roles[0] if roles else 1
    others = [p for i, p in enumerate(parts) if i != ti]
    company = others[0] if others else ""
    return parts[ti], company, loc or ", ".join(others[1:])


# ------------------------------------------------------------------------------------------------------------- probing
def _probe_url(ats: str, slug: str) -> str:
    q = quote(slug)
    return {"greenhouse": f"https://boards-api.greenhouse.io/v1/boards/{q}/jobs",
            "lever": f"https://api.lever.co/v0/postings/{q}?mode=json",
            "ashby": f"https://api.ashbyhq.com/posting-api/job-board/{q}",
            "workable": ats_workable.LIST_URL.format(q),
            "recruitee": f"https://{slug}.recruitee.com/api/offers/"}[ats]


_PARSERS: Dict[str, Callable] = {"greenhouse": ats_greenhouse.parse, "lever": ats_lever.parse, "ashby": ats_ashby.parse,
                                 "workable": ats_workable.parse, "recruitee": ats_recruitee.parse}


def _probe(ats: str, slug: str, name: str, budget: _Budget) -> Optional[List[Job]]:
    """Jobs on board (ats, slug); None when there is no such board (404) or it could not be read. Certificate errors raise."""
    if ats == "recruitee" and not re.fullmatch(r"[a-z0-9-]+", slug):
        return None                     # not a valid host name
    try:
        return _PARSERS[ats](_get_json(budget, _probe_url(ats, slug)), slug, name)
    except _NoBudget:
        return None
    except Exception as e:
        if is_ssl_error(e):
            raise SourceError("HTTPS certificate check failed; see Settings for the certificate tip") from None
        return None                     # 404 = no such board; timeouts/429 are treated as "not found" for this lead


def _find_boards(name: str, budget: _Budget) -> List[Tuple[Company, List[Job]]]:
    S = _pkg()
    name = name.strip()
    special = S.KNOWN_SPECIAL.get(name.lower())
    if special:
        c = Company(*special)
        if budget.take():
            try:
                return [(c, S.fetch_company(c))]
            except SourceError:
                return []
        return []
    key, found = _name_key(name), []
    for c in S.market_companies():      # the verified registry answers known names without guessing slugs
        if key and _name_key(c.name) == key and len(found) < 3 and budget.take():
            try:
                jobs = S.fetch_company(c)
            except SourceError as e:
                if is_ssl_error(e.__cause__ or e):
                    raise
                continue
            if jobs:
                found.append((Company(c.name, c.ats, c.token), jobs))
    if found:
        return found
    variants = slug_variants(name)
    waves = [[(a, v) for a in RESOLVE_ATS] for v in variants[:2]]
    if len(variants) > 2:
        waves.append([(a, variants[2]) for a in ("greenhouse", "ashby")])
    for wave in waves:      # stop at the first variant that finds a board: later guesses are weaker
        with ThreadPoolExecutor(max_workers=min(6, len(wave))) as ex:
            res = list(ex.map(lambda p: _probe(p[0], p[1], name, budget), wave))
        found = [(Company(name, a, s), jobs) for (a, s), jobs in zip(wave, res) if jobs]
        if found:
            return found
    return []


# ------------------------------------------------------------------------------------------------------------- URLs
_URL_RE = re.compile(r"(?:https?://|www\.)[^\s<>\"'()\[\]{}]+", re.I)
_UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"


def _as_url(text: str) -> Optional[str]:
    t = (text or "").strip()
    if re.match(r"https?://", t, re.I):
        return t
    if re.match(r"(?:www\.)?(?:[a-z0-9-]+\.)+[a-z]{2,}/\S*$", t, re.I):
        return "https://" + t
    return None


def parse_job_url(url: str) -> Optional[Tuple[str, str, str]]:
    """(ats, token, job_id) for a supported ATS link; job_id is '' for a board link. None when the host is not a known ATS."""
    p = urlparse(url if re.match(r"https?://", url, re.I) else "https://" + url)
    host, path, qs = p.netloc.lower().split(":")[0], unquote(p.path), parse_qs(p.query)
    seg = [s for s in path.split("/") if s]
    if re.fullmatch(r"(job-)?boards(\.eu)?\.greenhouse\.io", host):
        if seg[:1] == ["embed"]:
            return ("greenhouse", qs.get("for", [""])[0], qs.get("token", [""])[0]) if qs.get("for") else None
        if seg:
            jid = seg[2] if len(seg) >= 3 and seg[1] == "jobs" and seg[2].isdigit() else qs.get("gh_jid", [""])[0]
            return "greenhouse", seg[0], jid
    if host == "boards-api.greenhouse.io" and len(seg) >= 3 and seg[:2] == ["v1", "boards"]:
        return "greenhouse", seg[2], seg[4] if len(seg) >= 5 and seg[3] == "jobs" else ""
    if re.fullmatch(r"jobs(\.eu)?\.lever\.co", host) and seg:
        return "lever", seg[0], seg[1] if len(seg) >= 2 and re.fullmatch(_UUID, seg[1], re.I) else ""
    if host == "jobs.ashbyhq.com" and seg:
        return "ashby", seg[0], seg[1] if len(seg) >= 2 and re.fullmatch(_UUID, seg[1], re.I) else ""
    if host == "apply.workable.com" and seg[:1] == ["j"]:
        return "workable", "", seg[1] if len(seg) >= 2 else ""      # account-less link: no public JSON names the account
    if host == "apply.workable.com" and seg and seg[0] != "api":
        return "workable", seg[0], seg[2] if len(seg) >= 3 and seg[1] == "j" else ""
    m = re.fullmatch(r"([\w-]+)\.workable\.com", host)
    if m and m.group(1) not in ("apply", "www"):
        return "workable", m.group(1), seg[1] if len(seg) >= 2 and seg[0] == "j" else ""
    m = re.fullmatch(r"([\w-]+)\.recruitee\.com", host)
    if m and m.group(1) not in ("www", "app"):
        return "recruitee", m.group(1), seg[1] if len(seg) >= 2 and seg[0] == "o" else ""
    if host in ("jobs.smartrecruiters.com", "careers.smartrecruiters.com") and seg:
        m = re.match(r"(\d{6,})", seg[1]) if len(seg) >= 2 else None
        return "smartrecruiters", seg[0], m.group(1) if m else ""
    if host == "ats.rippling.com" and seg:
        s = seg[1:] if re.fullmatch(r"[a-z]{2}-[A-Za-z]{2}", seg[0]) else seg
        if s:
            return "rippling", s[0], s[2] if len(s) >= 3 and s[1] == "jobs" else ""
    m = re.fullmatch(r"([\w-]+)\.(wd\d+)\.myworkdayjobs\.com", host)
    if m and seg:
        s = seg[1:] if re.fullmatch(r"[a-z]{2}-[A-Za-z]{2}", seg[0]) else seg
        if s:
            tok = f"{m.group(1)}/{m.group(2)}/{s[0]}"
            return "workday", tok, "/" + "/".join(s[1:]) if len(s) >= 3 and s[1] == "job" else ""
    if re.fullmatch(r"(www\.)?atlassian\.com", host):
        m = re.fullmatch(r"/company/careers/(?:details/(\d+)|all-jobs)/?", path)
        if m:
            return "atlassian", "atlassian", m.group(1) or ""
    S = _pkg()
    for ats, pat in S.URL_PATTERNS:     # other supported boards (teamtailor, personio, breezy, gem, bamboohr): board-level only
        if ats in ("greenhouse", "lever", "ashby", "workable", "recruitee", "smartrecruiters", "rippling", "atlassian"):
            continue
        m = re.search(pat, host + path)
        if m and m.group(1).lower() not in S._NOT_TOKENS:
            return ats, m.group(1), "/".join(seg) if len(seg) >= 2 else ""   # a deep link names one posting
    return None


def _company_name(ats: str, token: str, fallback: str = "") -> str:
    for c in _pkg().market_companies():
        if c.ats == ats and c.token.lower() == token.lower():
            return c.name
    return fallback or token


def _single(ats: str, tok: str, jid: str, url: str, budget: _Budget) -> List[Job]:
    """One posting by id via the source's detail endpoint ([] when it is gone)."""
    if ats == "greenhouse":
        d = _get_json(budget, f"https://boards-api.greenhouse.io/v1/boards/{quote(tok)}/jobs/{quote(jid)}", retries=1)
        jobs = ats_greenhouse.parse({"jobs": [d]}, tok, _company_name(ats, tok, d.get("company_name") or ""))
        for j in jobs:
            j.description = clean(d.get("content", "")) or None
        return jobs
    if ats == "lever":
        api = "api.eu.lever.co" if ".eu." in url else "api.lever.co"
        d = _get_json(budget, f"https://{api}/v0/postings/{quote(tok)}/{quote(jid)}?mode=json", retries=1)
        return ats_lever.parse([d], tok, _company_name(ats, tok))
    if ats == "smartrecruiters":
        d = _get_json(budget, f"https://api.smartrecruiters.com/v1/companies/{quote(tok)}/postings/{quote(jid)}", retries=1)
        jobs = ats_smartrecruiters.parse({"content": [d]}, tok, _company_name(ats, tok, (d.get("company") or {}).get("name") or ""))
        for j in jobs:
            j.description = clean(flatten((d.get("jobAd") or {}).get("sections"))) or None
        return jobs
    if ats == "workable":           # the documented account list (one GET), then the posting by its shortcode
        d = _get_json(budget, ats_workable.LIST_URL.format(quote(tok)), retries=1)
        return [j for j in ats_workable.parse(d, tok, _company_name(ats, tok, (d or {}).get("name") or "")) if j.id == jid]
    if ats == "workday":
        t, wd, site = ats_workday.split_token(tok)
        info = (_get_json(budget, ats_workday.base(tok) + jid, retries=1) or {}).get("jobPostingInfo") or {}
        if not info.get("title"):
            return []
        loc = info.get("location") or ""
        start = iso(info.get("startDate"))
        posted = start or relative_posted(info.get("postedOn", ""))
        if start:
            conf = posting_time.EXACT if "T" in start else posting_time.DATE_ONLY
        else:
            conf = posting_time.INFERRED if posted else ""
        return [Job(source="workday", company=_company_name(ats, tok, t), token=tok, id=jid.rstrip("/").rsplit("/", 1)[-1],
                    title=info["title"], location=loc, url=f"https://{t}.{wd}.myworkdayjobs.com/{site}{jid}",
                    apply_url=f"https://{t}.{wd}.myworkdayjobs.com/{site}{jid}",
                    posted=posted, posted_conf=conf,
                    description=clean(info.get("jobDescription", "")) or None, remote="remote" in loc.lower())]
    return []


def _norm_url(u: str) -> str:
    p = urlparse(u if re.match(r"https?://", u, re.I) else "https://" + u)
    path = re.sub(r"/(apply|application|c/new)/?$", "", p.path.rstrip("/"))
    return (p.netloc.lower().replace("www.", "") + path).rstrip("/").lower()


def _match(jobs: List[Job], url: str, jid: str) -> List[Job]:
    """The posting a link names: by id, then by the same page URL, then by an id that is a path segment ('/jobs/123-backend')."""
    if jid:
        hit = [j for j in jobs if j.id == jid]
        if hit:
            return hit
    target = _norm_url(url)
    hit = [j for j in jobs if target in (_norm_url(j.url), _norm_url(j.apply_url or j.url))]
    if hit:
        return hit
    segs = [s for s in unquote(urlparse(url).path).split("/") if s]
    return [j for j in jobs if len(j.id) >= 3 and any(s == j.id or s.startswith(j.id + "-") for s in segs)]


_SINGLE = ("greenhouse", "lever", "smartrecruiters", "workable", "workday")


def _resolve_url(url: str, budget: _Budget, depth: int = 0) -> Tuple[List[Job], bool]:
    """(jobs, exact). exact=True: the link named one posting (jobs is [] when it is gone or unreadable). exact=False: a board link,
    jobs are that board's postings."""
    if off_limits_site(url):
        return [], True
    S = _pkg()
    parsed = parse_job_url(url)
    if parsed:
        ats, tok, jid = parsed
        if not tok:
            return [], True
        if jid and ats in _SINGLE:
            try:
                return _single(ats, tok, jid, url, budget), True
            except net.HttpError:
                return [], True          # 404: the posting was closed
        if not budget.take():
            return [], True
        try:
            board = S.fetch_company(Company(_company_name(ats, tok), ats, tok))
        except SourceError:
            return [], True
        hit = _match(board, url, jid)
        if hit or jid:
            return hit, True
        return board, False
    if depth > 0:
        return [], True
    # an unknown host (company careers or job page, YC job page, aggregator listing): robots.txt first, then the page once; the
    # ATS job links it contains are followed, else its JSON-LD JobPosting is the job
    from jobwatch.sources import careers_page
    if not careers_page.robots_allowed(url):
        return [], True
    try:
        page = _get_text(budget, url)
    except _NoBudget:
        return [], True
    qs = parse_qs(urlparse(url).query)
    gh = qs.get("gh_jid", [""])[0]
    if gh.isdigit():
        m = re.search(r"(?:job-boards|boards|boards-api)(?:\.eu)?\.greenhouse\.io/(?:embed/job_board(?:/js)?\?for=|v1/boards/)?([\w-]+)", page)
        if m and m.group(1).lower() not in S._NOT_TOKENS:
            try:
                return _single("greenhouse", m.group(1), gh, url, budget), True
            except net.HttpError:
                return [], True
    out: List[Job] = []
    links = [u for u in dict.fromkeys(_URL_RE.findall(page)) if (parse_job_url(u) or ("", "", ""))[2]]
    for link in links[:2]:
        out += _resolve_url(link, budget, depth + 1)[0]
    return (out or _page_postings(page, url)), True


def _page_postings(page: str, url: str) -> List[Job]:
    """The JSON-LD JobPostings of a page read as a lead (careers_page.ld_postings), as "careers" jobs keyed by the page's host;
    a page holding one posting is that posting's own page."""
    from jobwatch.sources import careers_page
    posts = careers_page.ld_postings(page, url)
    if len(posts) == 1:
        posts[0].url = url
    company = careers_page.company_name(page, url, posts)
    token = careers_page.page_key(url).split("/", 1)[0]
    return [careers_page.to_job(r, r.company or company, token) for r in posts[:MAX_RESULTS] if not off_limits_site(r.url)]


# ------------------------------------------------------------------------------------------------------------- public
def resolve_lead(text: str, *, location: str = "") -> List[Job]:
    """One lead -> the best matching postings on the employer's own boards (<= 5, each with apply_url). Off-limits links
    (LinkedIn, Indeed, Naukri, Glassdoor, Instahyre, Wellfound, Cutshort) return [] without any request. Raises SourceError only
    when HTTPS certificates cannot be verified (so the UI can explain it); every other failure is []."""
    text = re.sub(r"\s+", " ", text or "").strip()
    if not text or off_limits_site(text):
        return []
    budget = _Budget()
    try:
        url = _as_url(text)
        if url:
            jobs, exact = _resolve_url(url, budget)
            jobs = jobs[:MAX_RESULTS] if exact else rank(jobs, "", location)
        else:
            title, company, loc = split_lead(text)
            if not company:
                return []
            pool = [j for _, js in _find_boards(company, budget) for j in js]
            jobs = rank(pool, title, location or loc)
    except SourceError:
        raise
    except Exception as e:
        if is_ssl_error(e):
            raise SourceError("HTTPS certificate check failed; see Settings for the certificate tip") from None
        return []
    for j in jobs:
        j.apply_url = j.apply_url or j.url
    return jobs


def resolve_company(name: str) -> List[Company]:
    """Every board found for a company name (registry first, then <= 12 slug probes on Greenhouse/Lever/Ashby/Workable/
    Recruitee); a careers/ATS URL goes through detect(). Off-limits links return []."""
    name = re.sub(r"\s+", " ", name or "").strip(" \t-*•")
    if not name or off_limits_site(name):
        return []
    url = _as_url(name)
    if url:
        return _pkg().detect(url)
    return [c for c, _ in _find_boards(name, _Budget())]


_BULLET = re.compile(r"^\s*(?:[-*+•·▪◦‣–—>]+|\d{1,3}[.)])\s*")
_NOISE = re.compile(   # whole-line boilerplate of alert emails and job pages; a lead never looks like this
    r"^(?:(?:view|see) (?:job|jobs|all|more|similar)\b.*|apply(?: now)?|easy apply|promoted|actively (?:recruiting|hiring)|"
    r"be an early applicant|unsubscribe\b.*|manage (?:job )?alerts?\b.*|job alerts?|privacy(?: policy)?|terms(?: of \w+)?|help|"
    r"jobs? you may\b.*|new jobs? (?:for|match|matching)\b.*|you are receiving\b.*|\u00a9.*|copyright\b.*|"
    r"\d+\+? (?:applicants?|connections?|alumni)\b.*|(?:posted )?\d+\+? (?:minutes?|hours?|days?|weeks?|months?) ago|"
    r"today|yesterday|reply|share|save|(?:from|to|subject|date|cc|sent):.*)[.!]?$", re.I)
_EMAIL = re.compile(r"^\S+@\S+\.\S+$")


def parse_leads(blob: str) -> List[str]:
    """Pasted text (alert emails, notes, link lists) -> leads, one per line or link, de-noised, de-duplicated, capped at 200.
    A line holding a link becomes the link (more precise than its text)."""
    out, seen = [], set()
    for line in re.split(r"[\r\n]+", blob or ""):
        urls = [u.rstrip(".,;:!?)]>'\"") for u in _URL_RE.findall(line)]
        if urls:
            cands = urls
        else:
            s = re.sub(r"\s+", " ", _BULLET.sub("", line)).strip().strip("\"'`*_ ")
            if len(s) < 3 or len(s) > 160 or not re.search(r"[A-Za-z]{2}", s) or _EMAIL.match(s) or _NOISE.match(s):
                continue
            cands = [s]
        for c in cands:
            k = c.lower().rstrip("/")
            if k not in seen:
                seen.add(k)
                out.append(c)
                if len(out) >= MAX_LEADS:
                    return out
    return out
