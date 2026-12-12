"""Ashby public job-board API (no auth). Applyable: the apply agent fills jobs.ashbyhq.com application forms."""
from __future__ import annotations

from typing import List
from urllib.parse import quote

from jobwatch.models import Company, Job
from jobwatch.sources._common import SourceInfo, clean, iso, jget

NAME = "ashby"
INFO = SourceInfo(NAME, "ats", True, "api.ashbyhq.com posting-api public JSON; browser auto-fill supported")


def parse(data: dict, token: str, company: str) -> List[Job]:
    out = []
    for j in (data or {}).get("jobs", []):
        if j.get("isListed") is False or not j.get("id") or not j.get("title"):
            continue
        locs = [j.get("location", "")] + [s.get("location", "") if isinstance(s, dict) else str(s) for s in j.get("secondaryLocations", [])]
        loc = "; ".join(dict.fromkeys(x for x in locs if x))
        url = j.get("jobUrl") or j.get("applyUrl") or f"https://jobs.ashbyhq.com/{token}/{j['id']}"
        comp = j.get("compensation") or {}
        out.append(Job(source=NAME, company=company, token=token, id=j["id"], title=j["title"], location=loc, url=url,
                       apply_url=url.rstrip("/") + "/application", posted=iso(j.get("publishedAt")),
                       description=(j.get("descriptionPlain") or clean(j.get("descriptionHtml", "")) or None),
                       remote=bool(j.get("isRemote")) or j.get("workplaceType") == "Remote",
                       salary=str(comp.get("compensationTierSummary") or "")))
    return out


def fetch(c: Company) -> List[Job]:
    return parse(jget(f"https://api.ashbyhq.com/posting-api/job-board/{quote(c.token)}?includeCompensation=true"), c.token, c.name)
