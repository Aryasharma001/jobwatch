"""Remotive public API (https://remotive.com/api/remote-jobs, no auth). Terms: jobs are delayed 24h, max ~4 requests per day,
credit Remotive and link to the job URL. The free feed is small (about a dozen listings)."""
from __future__ import annotations

from typing import List

from jobwatch.models import Job, Profile
from jobwatch.sources._common import SourceInfo, clean, iso, jget, looks_engineering, remote_location

NAME = "remotive"
INFO = SourceInfo(NAME, "feed", False, "remotive.com/api/remote-jobs public JSON (24h delayed, small); source: Remotive; alert-only")


def parse(data: dict) -> List[Job]:
    out = []
    for j in (data or {}).get("jobs", []):
        if not j.get("id") or not j.get("title") or not looks_engineering(j["title"]):
            continue
        out.append(Job(source=NAME, company=j.get("company_name") or "Remotive", token=NAME, id=str(j["id"]), title=j["title"],
                       location=remote_location(j.get("candidate_required_location", "")), url=j.get("url", ""), apply_url=j.get("url", ""),
                       posted=iso(j.get("publication_date")), description=clean(j.get("description", "")) or None, remote=True,
                       salary=j.get("salary") or ""))
    return out


def fetch(profile: Profile) -> List[Job]:
    return parse(jget("https://remotive.com/api/remote-jobs"))
