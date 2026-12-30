"""Workday career sites (*.myworkdayjobs.com), robots.txt checked before every read.

The list is the read-only jobs search the site's own public career page sends (POST /wday/cxs/<tenant>/<site>/jobs, a body
that only filters and pages; it creates nothing). It is the one POST in sources/, the documented exception in docs/SOURCES.md.
Two bounded passes keep a sweep cheap: a global "software engineer" search and India-filtered engineers (when the tenant has
an India country facet). When the search answers an error, the site's sitemap (named by its robots.txt, the 100 newest
postings, no dates) is read instead. The detail is the GET JSON behind each posting page.

token = "<tenant>/<wdN>/<site>", e.g. "acme/wd5/External". Search dates are relative ("Posted 3 Days Ago"), so `posted` is
approximate.
"""
from __future__ import annotations

import re
from typing import List, Optional
from urllib.parse import unquote, urlsplit

from jobwatch import net, posting_time
from jobwatch.models import Company, Job
from jobwatch.sources import robots
from jobwatch.sources._common import RETRIES, TIMEOUT, SourceError, SourceInfo, clean, jget, relative_posted, tget

NAME = "workday"
INFO = SourceInfo(NAME, "ats", False, "*.myworkdayjobs.com/wday/cxs jobs search (the career page's own read-only search; "
                                     "sitemap fallback; token tenant/wdN/site); alert-only")
PAGE = 20
SEARCH_KEYS = ("appliedFacets", "limit", "offset", "searchText")      # all the search body ever carries
_LOC_RE = re.compile(r"<loc>\s*([^<\s]+)\s*</loc>", re.I)


def split_token(token: str):
    p = token.split("/")
    if len(p) != 3 or not all(p):
        raise SourceError(f"workday token must look like tenant/wd5/site, got {token!r}")
    return p


def base(token: str) -> str:
    t, wd, s = split_token(token)
    return f"https://{t}.{wd}.myworkdayjobs.com/wday/cxs/{t}/{s}"


def sitemap_url(token: str) -> str:
    t, wd, s = split_token(token)
    return f"https://{t}.{wd}.myworkdayjobs.com/{s}/siteMap.xml"


def _words(slug: str) -> str:
    parts = [" ".join(p.replace("-", " ").split()) for p in re.split(r"-{2,}", unquote(slug))]
    return " - ".join(p for p in parts if p)


def parse_sitemap(xml_text: str, token: str, company: str) -> List[Job]:
    """Pure: one Job per posting URL `/<site>/job/<location>/<Title-Words>_<requisition>` of the sitemap."""
    t, wd, site = split_token(token)
    out, seen = [], set()
    for url in _LOC_RE.findall(xml_text or ""):
        path = urlsplit(url).path
        m = re.match(r"/(?:[a-z]{2}-[A-Z]{2}/)?%s/job/([^/]+)/([^/]+?)/?$" % re.escape(site), path)
        if not m or m.group(2) in seen:
            continue
        seen.add(m.group(2))
        slug = m.group(2)
        title = _words(slug.rsplit("_", 1)[0] if "_" in slug else slug)
        loc = _words(m.group(1))
        url = f"https://{t}.{wd}.myworkdayjobs.com/{site}/job/{m.group(1)}/{slug}"
        if title:
            out.append(Job(source=NAME, company=company, token=token, id=slug, title=title, location=loc, url=url, apply_url=url,
                           remote="remote" in loc.lower()))
    return out


def parse(data: dict, token: str, company: str, today=None) -> List[Job]:
    """The JSON list a Workday career page shows (`jobPostings`), as the lead resolver and older rows know it."""
    t, wd, site = split_token(token)
    out = []
    for j in (data or {}).get("jobPostings", []):
        path = j.get("externalPath") or ""
        if not path or not j.get("title"):
            continue
        loc = j.get("locationsText") or ""
        url = f"https://{t}.{wd}.myworkdayjobs.com/{site}{path}"
        posted = relative_posted(j.get("postedOn", ""), today)
        out.append(Job(source=NAME, company=company, token=token, id=path.rstrip("/").rsplit("/", 1)[-1], title=j["title"], location=loc,
                       url=url, apply_url=url, posted=posted, posted_conf=posting_time.INFERRED if posted else "",
                       remote="remote" in loc.lower()))
    return out


def india_facet(data: dict) -> Optional[dict]:
    """appliedFacets selecting India, found from whichever country facet the tenant exposes (None when it has none)."""
    for f in (data or {}).get("facets", []):
        if "country" in (f.get("facetParameter", "") + str(f.get("descriptor", ""))).lower():
            for v in f.get("values", []):
                if str(v.get("descriptor", "")).strip().lower() == "india":
                    return {f["facetParameter"]: [v["id"]]}
    return None


def search_body(text: str, facets: dict, offset: int) -> dict:
    return dict(zip(SEARCH_KEYS, (facets, PAGE, offset, text)))


def _search(token: str, text: str, facets: dict, pages: int, company: str):
    url = base(token) + "/jobs"
    robots.require(url)
    out, first = [], None
    for p in range(pages):
        try:
            d = net.post_json(url, search_body(text, facets, p * PAGE), timeout=TIMEOUT, retries=RETRIES)
        except Exception:
            if p == 0:
                raise
            break
        first = first or d
        out += parse(d, token, company)
        if (p + 1) * PAGE >= d.get("total", 0) or not d.get("jobPostings"):
            break
    return out, first


def _sitemap(c: Company) -> List[Job]:
    url = sitemap_url(c.token)
    robots.require(url)
    return parse_sitemap(tget(url), c.token, c.name)


def fetch(c: Company) -> List[Job]:
    split_token(c.token)
    try:
        glob, first = _search(c.token, "software engineer", {}, 3, c.name)
    except Exception as e:
        try:
            return _sitemap(c)
        except Exception as e2:
            raise SourceError(f"workday/{c.token}: search: {e}; sitemap: {e2}") from e2
    jobs = {j.id: j for j in glob}
    facet = india_facet(first)
    if facet:
        try:
            for j in _search(c.token, "engineer", facet, 5, c.name)[0]:
                jobs.setdefault(j.id, j)
        except Exception:
            pass   # the global pass already succeeded; keep it
    return list(jobs.values())


def detail(job: Job) -> Optional[dict]:
    t, wd, site = split_token(job.token)
    path = job.url.split(f"/{site}", 1)[1]
    return (jget(base(job.token) + path) or {}).get("jobPostingInfo")


def description(job: Job) -> str:
    return clean((detail(job) or {}).get("jobDescription", ""))
