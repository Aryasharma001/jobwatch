"""Every job feed jobwatch reads. Public, no-login endpoints only (see docs/SOURCES.md for the evidence per source).

Public API (see docs/CONTRACTS.md):
    list_sources() -> {name: SourceInfo}      fetch_company(Company) -> [Job]       get_description(Job) -> str
    detect(text) -> [Company]                 market_companies() -> [Company]       fetch_market_feeds(Profile, settings=) -> [Job]
    resolve_lead(text, location=) -> [Job]    resolve_company(name) -> [Company]    parse_leads(blob) -> [str]
    off_limits_site(text) -> str  (LinkedIn/Indeed/Naukri/Glassdoor/Instahyre/Wellfound/Cutshort are never fetched)
"""
from __future__ import annotations

import json
import re
import threading
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable, Dict, List, Optional

from jobwatch import dedupe, net
from jobwatch.models import Company, Job, Profile
from jobwatch.sources import (ats_amazon, ats_ashby, ats_atlassian, ats_bamboohr, ats_breezy, ats_freshteam, ats_gem, ats_greenhouse,
                              ats_jazzhr, ats_jobvite, ats_keka, ats_lever, ats_personio, ats_pinpoint, ats_radancy, ats_recruitee, ats_rippling,
                              ats_smartrecruiters, ats_teamtailor, ats_workable, ats_workday, ats_zohorecruit,
                              feed_arbeitnow, feed_himalayas, feed_hn, feed_jobicy, feed_remoteok, feed_remotive,
                              feed_workingnomads, feed_wwr)
from jobwatch.sources._common import SourceError, SourceInfo, is_ssl_error, off_limits_site

__all__ = ["SourceError", "SourceInfo", "list_sources", "fetch_company", "get_description", "detect", "market_companies",
           "fetch_market_feeds", "feed_status", "APPLYABLE", "resolve_lead", "resolve_company", "parse_leads", "off_limits_site"]

ATS = {m.NAME: m for m in (ats_greenhouse, ats_lever, ats_ashby, ats_rippling, ats_radancy, ats_smartrecruiters, ats_amazon,
                           ats_workable, ats_recruitee, ats_teamtailor, ats_personio, ats_breezy, ats_gem, ats_bamboohr, ats_workday,
                           ats_pinpoint, ats_keka, ats_freshteam, ats_jobvite, ats_jazzhr, ats_zohorecruit, ats_atlassian)}
FEEDS = {m.NAME: m for m in (feed_hn, feed_himalayas, feed_remoteok, feed_wwr, feed_jobicy, feed_workingnomads, feed_remotive,
                             feed_arbeitnow)}
APPLYABLE = tuple(n for n, m in ATS.items() if m.INFO.applyable)   # forms.APPLY_SOURCES (core/test_sites keeps them equal)
REGISTRY_PATH = Path(__file__).parent / "data" / "companies.json"

# company names that need a special adapter instead of a slug probe
KNOWN_SPECIAL = {"amazon": ("Amazon", "amazon", "software development engineer"),
                 "atlassian": ("Atlassian", "atlassian", "atlassian")}

# URL patterns for detect(): (ats, regex with the board token as group 1)
URL_PATTERNS = [
    ("greenhouse", r"boards-api\.greenhouse\.io/v1/boards/([\w-]+)"),
    ("greenhouse", r"(?:job-)?boards(?:\.eu)?\.greenhouse\.io/(?:embed/job_board\?for=)?([\w-]+)"),
    ("lever", r"jobs(?:\.eu)?\.lever\.co/([\w-]+)"),
    ("lever", r"api(?:\.eu)?\.lever\.co/v0/postings/([\w-]+)"),
    ("ashby", r"jobs\.ashbyhq\.com/([\w%.-]+)"),
    ("rippling", r"ats\.rippling\.com/(?:[a-z]{2}-[A-Za-z]{2}/)?([\w-]+)"),
    ("smartrecruiters", r"(?:careers|jobs)\.smartrecruiters\.com/([\w-]+)"),
    ("workable", r"apply\.workable\.com/(?:api/v\d/accounts/)?([\w-]+)"),
    ("recruitee", r"([\w-]+)\.recruitee\.com"),
    ("teamtailor", r"([\w-]+)\.teamtailor\.com"),
    ("personio", r"([\w-]+)\.jobs\.personio\.(?:de|com)"),
    ("breezy", r"([\w-]+)\.breezy\.hr"),
    ("gem", r"jobs\.gem\.com/([\w-]+)"),
    ("bamboohr", r"([\w-]+)\.bamboohr\.com"),
    ("pinpoint", r"([\w-]+)\.pinpointhq\.com"),
    ("keka", r"([\w-]+)\.keka\.com"),
    ("freshteam", r"([\w-]+)\.freshteam\.com"),
    ("jobvite", r"jobs\.jobvite\.com/([\w-]+)"),
    ("jazzhr", r"([\w-]+)\.applytojob\.com"),
    ("zohorecruit", r"([\w-]+)\.zohorecruit\.com"),
    ("atlassian", r"(atlassian)\.com/company/careers/(?:details/\d+|all-jobs)"),
]
_WORKDAY_RE = re.compile(r"([\w-]+)\.(wd\d+)\.myworkdayjobs\.com/(?:[a-z]{2}-[A-Z]{2}/)?([\w-]+)")
_SLUG_ATS = ("greenhouse", "lever", "ashby", "rippling", "smartrecruiters", "workable", "recruitee", "teamtailor", "breezy", "gem", "personio", "bamboohr",
             "pinpoint", "keka", "freshteam", "zohorecruit")   # Jobvite and JazzHR send an unknown name to another site, so links only
_NOT_TOKENS = {"embed", "v1", "www", "api", "jobs", "careers", "apply", "static", "assets", "cdn", "help", "support", "app"}

_feed_status: Dict[str, dict] = {}
_feed_lock = threading.Lock()


def list_sources() -> Dict[str, SourceInfo]:
    return {name: m.INFO for name, m in list(ATS.items()) + list(FEEDS.items())}


def _tidy(jobs: List[Job], c: Company) -> List[Job]:
    seen, out = set(), []
    for j in jobs:
        if not j.id or not j.title or j.id in seen:
            continue
        seen.add(j.id)
        if not j.company:
            j.company = c.name
        if not j.apply_url:
            j.apply_url = j.url
        out.append(j)
    return out


def fetch_company(c: Company) -> List[Job]:
    """All currently open postings of one company board. Raises SourceError (clear message) when the board cannot be read."""
    mod = ATS.get(c.ats)
    if mod is None:
        raise SourceError(f"unknown source {c.ats!r} for {c.name} (known: {', '.join(sorted(ATS))})")
    try:
        return _tidy(mod.fetch(c), c)
    except SourceError:
        raise
    except net.HttpError as e:
        raise SourceError(f"{c.name} ({c.ats}/{c.token}): board not readable, HTTP {e.status}") from e
    except Exception as e:
        raise SourceError(f"{c.name} ({c.ats}/{c.token}): {type(e).__name__}: {str(e)[:160]}") from e


def get_description(job: Job) -> str:
    """Plain-text description of one job ('' when the source has none or cannot be reached). The errors it raises are the HTTP
    answers net.HttpError 429 or 403 (the caller stops asking that site for descriptions) and 404 or 410 (the posting is gone)."""
    if job.description:
        return job.description
    mod = ATS.get(job.source)
    fn = getattr(mod, "description", None)
    if fn is None:
        return ""
    try:
        return fn(job) or ""
    except net.HttpError as e:
        if e.status in (403, 404, 410, 429):
            raise
        return ""
    except Exception:
        return ""


# ------------------------------------------------------------------------------------------------------------------ detect
def _probe(ats: str, token: str) -> bool:
    try:
        return len(ATS[ats].fetch(Company(token, ats, token))) > 0
    except Exception as e:
        if is_ssl_error(e):   # a certificate problem is not "no such board": surface it so the UI can explain it
            raise
        return False


def _slug_variants(text: str) -> List[str]:
    n = re.sub(r"[^a-z0-9 -]", "", text.lower()).strip()
    return list(dict.fromkeys(v for v in (n.replace(" ", ""), n.replace(" ", "-"), re.sub(r"\b(inc|labs|technologies|technology|ltd|pvt)\b", "", n).strip().replace(" ", "")) if v))


def detect(text: str) -> List[Company]:
    """Company name or careers/ATS URL -> working boards (each probed live, must return >0 jobs)."""
    text = (text or "").strip()
    if not text or off_limits_site(text):    # never fetched, not even to look for an ATS link
        return []
    if text.lower() in KNOWN_SPECIAL:
        n, a, t = KNOWN_SPECIAL[text.lower()]
        return [Company(n, a, t)]
    found: List[Company] = []
    slugs: List[str] = []
    probed: set = set()

    def probe_once(ats: str, tok: str) -> bool:
        k = (ats, tok.lower())
        if k in probed:
            return False
        probed.add(k)
        return _probe(ats, tok)

    if re.match(r"https?://", text, re.I):
        blob = text
        try:
            blob += " " + net.http_get(text, timeout=20, retries=1)
        except Exception as e:
            if is_ssl_error(e):
                raise
        for m in _WORKDAY_RE.finditer(blob):
            tok = "/".join(m.groups())
            if probe_once("workday", tok):
                found.append(Company(m.group(1), "workday", tok))
        for ats, pat in URL_PATTERNS:
            for m in re.finditer(pat, blob):
                tok = urllib.parse.unquote(m.group(1))
                if tok.lower() not in _NOT_TOKENS and probe_once(ats, tok):
                    found.append(Company(tok, ats, tok))
        parts = urllib.parse.urlparse(text)
        base = f"{parts.scheme}://{parts.netloc}"
        try:
            if "<job>" in net.http_get(base + "/jobs/xml/?rss=true", timeout=30, retries=0)[:4000000]:
                found.append(Company(parts.netloc, "radancy", base))
        except Exception:
            pass
        slugs = [p for p in parts.netloc.split(".") if p not in ("www", "careers", "jobs", "com", "io", "co", "in", "ai", "org", "net", "ats", "boards", "job-boards", "apply", "app")][:1]
    else:
        key = re.sub(r"[^a-z0-9]", "", text.lower())
        for c in market_companies():   # the verified registry answers common names without guessing slugs
            if re.sub(r"[^a-z0-9]", "", c.name.lower()) == key and _probe(c.ats, c.token):
                found.append(Company(c.name, c.ats, c.token))
        slugs = _slug_variants(text)
    if not found:
        pairs = [(s, a) for s in slugs for a in _SLUG_ATS]
        with ThreadPoolExecutor(max_workers=6) as ex:
            ok = list(ex.map(lambda p: _probe(p[1], p[0]), pairs))
        label = text if not re.match(r"https?://", text, re.I) else None
        found = [Company(label or s, a, s) for (s, a), good in zip(pairs, ok) if good]
    seen, uniq = set(), []
    for c in found:
        k = (c.ats, c.token.lower())
        if k not in seen:
            seen.add(k)
            uniq.append(c)
    return uniq


# --------------------------------------------------------------------------------------------------------------- registry
def market_companies() -> List[Company]:
    """The verified registry shipped in sources/data/companies.json (rebuilt by scripts/build_registry.py), tier='market'."""
    try:
        data = json.loads(REGISTRY_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    out = []
    for e in data.get("companies", data) if isinstance(data, dict) else data:
        if isinstance(e, dict) and e.get("ats") in ATS and e.get("token") and e.get("name"):
            out.append(Company(name=e["name"], ats=e["ats"], token=e["token"], enabled=e.get("enabled", True), tier="market"))
    return out


# ------------------------------------------------------------------------------------------------------------ market feeds
def feed_status() -> Dict[str, dict]:
    """Result of the last fetch_market_feeds(): {feed: {"jobs": n, "error": str|None}} (for the UI / event log)."""
    with _feed_lock:
        return {k: dict(v) for k, v in _feed_status.items()}


def fetch_market_feeds(profile: Profile, on_error: Optional[Callable[[str, Exception], None]] = None) -> List[Job]:
    """Broad non-company feeds (remote boards, HN 'Who is hiring'); none needs an account or key. One feed failing never loses
    the others; raises SourceError only when every feed failed. Cross-feed duplicates (dedupe.dedupe_jobs: same ATS posting,
    URL or company + title + compatible location) are dropped."""
    def run(name):
        try:
            return name, FEEDS[name].fetch(profile), None
        except Exception as e:
            return name, [], e

    with ThreadPoolExecutor(max_workers=4) as ex:
        results = list(ex.map(run, list(FEEDS)))
    status: Dict[str, dict] = {}
    found, errors = [], []
    for name, got, err in results:
        status[name] = {"jobs": len(got), "error": None if err is None else f"{type(err).__name__}: {str(err)[:160]}"}
        if err is not None:
            errors.append((name, err))
            if on_error:
                on_error(name, err)
        found.extend(got)
    jobs = dedupe.dedupe_jobs(found).kept
    with _feed_lock:
        _feed_status.clear()
        _feed_status.update(status)
    if errors and len(errors) == len(results):
        raise SourceError("all market feeds failed: " + "; ".join(f"{n}: {e}" for n, e in errors))
    return jobs


from jobwatch.sources.leads import parse_leads, resolve_company, resolve_lead  # noqa: E402  (leads uses the helpers above)
