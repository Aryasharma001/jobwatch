"""Jobicy public remote-jobs API (https://jobicy.com/api/v2/remote-jobs, no auth). Terms: credit Jobicy, link to the job URL."""
from __future__ import annotations

from typing import List

from jobwatch.models import Job, Profile
from jobwatch.sources._common import SourceInfo, clean, iso, jget, looks_engineering, remote_location

NAME = "jobicy"
INFO = SourceInfo(NAME, "feed", False, "jobicy.com/api/v2/remote-jobs public JSON (remote dev jobs); source: Jobicy; alert-only")


def parse(data: dict) -> List[Job]:
    out = []
    for j in (data or {}).get("jobs", []):
        if not j.get("id") or not j.get("jobTitle") or not looks_engineering(j["jobTitle"]):
            continue
        geo = ", ".join(x.strip() for x in str(j.get("jobGeo") or "").split(",") if x.strip())
        out.append(Job(source=NAME, company=j.get("companyName") or "Jobicy", token=NAME, id=str(j["id"]), title=j["jobTitle"],
                       location=remote_location(geo), url=j.get("url", ""), apply_url=j.get("url", ""), posted=iso(j.get("pubDate")),
                       description=clean(j.get("jobDescription") or j.get("jobExcerpt") or "") or None, remote=True))
    return out


def fetch(profile: Profile) -> List[Job]:
    return parse(jget("https://jobicy.com/api/v2/remote-jobs?count=100&industry=dev"))
