"""Workday career sites: the public JSON behind every *.myworkdayjobs.com site (no auth, no login).

token = "<tenant>/<wdN>/<site>", e.g. "salesforce/wd12/External_Career_Site". Workday returns 20 rows per page and only a relative
"Posted N Days Ago" date, so `posted` is approximate. Two passes keep a sweep cheap: India-filtered engineers (when the tenant has
an India country facet) and a global "software engineer" search.
"""
from __future__ import annotations

from typing import List, Optional

from jobwatch import posting_time
from jobwatch.models import Company, Job
from jobwatch.sources._common import SourceError, SourceInfo, clean, iso, jget, jpost, relative_posted

NAME = "workday"
INFO = SourceInfo(NAME, "ats", False, "*.myworkdayjobs.com/wday/cxs public JSON (token tenant/wdN/site); alert-only")
PAGE = 20


def split_token(token: str):
    p = token.split("/")
    if len(p) != 3 or not all(p):
        raise SourceError(f"workday token must look like tenant/wd5/site, got {token!r}")
    return p


def base(token: str) -> str:
    t, wd, s = split_token(token)
    return f"https://{t}.{wd}.myworkdayjobs.com/wday/cxs/{t}/{s}"


def parse(data: dict, token: str, company: str, today=None) -> List[Job]:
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
    """appliedFacets selecting India, found from whichever country facet the tenant exposes ({} when it has none)."""
    for f in (data or {}).get("facets", []):
        if "country" in (f.get("facetParameter", "") + str(f.get("descriptor", ""))).lower():
            for v in f.get("values", []):
                if str(v.get("descriptor", "")).strip().lower() == "india":
                    return {f["facetParameter"]: [v["id"]]}
    return None


def _search(token: str, text: str, facets: dict, pages: int, company: str):
    out, first = [], None
    for p in range(pages):
        try:
            d = jpost(base(token) + "/jobs", {"appliedFacets": facets, "limit": PAGE, "offset": p * PAGE, "searchText": text})
        except Exception as e:
            if p == 0:
                raise
            break
        first = first or d
        out += parse(d, token, company)
        if (p + 1) * PAGE >= d.get("total", 0) or not d.get("jobPostings"):
            break
    return out, first


def fetch(c: Company) -> List[Job]:
    split_token(c.token)
    try:
        glob, first = _search(c.token, "software engineer", {}, 3, c.name)
    except Exception as e:
        raise SourceError(f"workday/{c.token}: {e}") from e
    jobs = {j.id: j for j in glob}
    facet = india_facet(first)
    if facet:
        try:
            for j in _search(c.token, "engineer", facet, 5, c.name)[0]:
                jobs.setdefault(j.id, j)
        except Exception:
            pass   # the global pass already succeeded; keep it
    return list(jobs.values())


def description(job: Job) -> str:
    t, wd, site = split_token(job.token)
    path = job.url.split(f"/{site}", 1)[1]
    d = jget(base(job.token) + path)
    return clean((d.get("jobPostingInfo") or {}).get("jobDescription", ""))
