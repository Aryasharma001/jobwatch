"""Gem public job-board API (https://api.gem.com/job_board/v0/<slug>/job_posts/, no auth)."""
from __future__ import annotations

from typing import List

from jobwatch.models import Company, Job
from jobwatch.sources._common import SourceInfo, iso, jget

NAME = "gem"
INFO = SourceInfo(NAME, "ats", False, "api.gem.com/job_board/v0 public JSON; alert-only")


def parse(data: list, token: str, company: str) -> List[Job]:
    out = []
    for j in data or []:
        if not j.get("id") or not j.get("title"):
            continue
        loc = (j.get("location") or {}).get("name", "") or ""
        remote = j.get("location_type") == "remote" or "remote" in loc.lower()
        if remote and "remote" not in loc.lower():
            loc = (loc + " (remote)").strip()
        url = j.get("absolute_url") or f"https://jobs.gem.com/{token}/{j['id']}"
        out.append(Job(source=NAME, company=company, token=token, id=j["id"], title=j["title"], location=loc, url=url, apply_url=url,
                       posted=iso(j.get("first_published_at") or j.get("created_at")), description=j.get("content_plain") or None,
                       remote=remote))
    return out


def fetch(c: Company) -> List[Job]:
    return parse(jget(f"https://api.gem.com/job_board/v0/{c.token}/job_posts/"), c.token, c.name)
