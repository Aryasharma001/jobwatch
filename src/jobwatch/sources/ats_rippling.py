"""Rippling ATS public board API (no auth). One row per location is returned; merged into one Job per posting."""
from __future__ import annotations

from typing import List

from jobwatch.models import Company, Job
from jobwatch.sources._common import SourceInfo, clean, flatten, jget

NAME = "rippling"
INFO = SourceInfo(NAME, "ats", False, "api.rippling.com public ATS board JSON; one row per location is merged; alert-only")


def parse(data: list, token: str, company: str) -> List[Job]:
    by = {}
    for r in data or []:
        if not r.get("uuid") or not r.get("name"):
            continue
        j = by.setdefault(r["uuid"], dict(title=r["name"], locs=[], url=r.get("url", "")))
        lab = (r.get("workLocation") or {}).get("label")
        if lab and lab not in j["locs"]:
            j["locs"].append(lab)
    out = []
    for jid, j in by.items():
        loc = "; ".join(j["locs"])
        out.append(Job(source=NAME, company=company, token=token, id=jid, title=j["title"], location=loc, url=j["url"],
                       apply_url=j["url"], remote="remote" in loc.lower()))
    return out


def fetch(c: Company) -> List[Job]:
    return parse(jget(f"https://api.rippling.com/platform/api/ats/v1/board/{c.token}/jobs"), c.token, c.name)


def description(job: Job) -> str:
    return clean(flatten(jget(f"https://api.rippling.com/platform/api/ats/v1/board/{job.token}/jobs/{job.id}").get("description")))
