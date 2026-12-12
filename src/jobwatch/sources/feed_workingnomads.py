"""Working Nomads public JSON feed (https://www.workingnomads.com/api/exposed_jobs/, no auth)."""
from __future__ import annotations

from typing import List

from jobwatch.models import Job, Profile
from jobwatch.sources._common import SourceInfo, clean, iso, jget, looks_engineering, remote_location

NAME = "workingnomads"
INFO = SourceInfo(NAME, "feed", False, "workingnomads.com/api/exposed_jobs public JSON (remote jobs); source: Working Nomads; alert-only")


def parse(data: list) -> List[Job]:
    out = []
    for j in data or []:
        url, title = j.get("url", ""), j.get("title", "")
        if not url or not title or not looks_engineering(title):
            continue
        out.append(Job(source=NAME, company=j.get("company_name") or "Working Nomads", token=NAME, id=url.rstrip("/").rsplit("/", 1)[-1],
                       title=title, location=remote_location(j.get("location", "")), url=url, apply_url=url,
                       posted=iso(j.get("pub_date")), description=clean(j.get("description", "")) or None, remote=True))
    return out


def fetch(profile: Profile) -> List[Job]:
    return parse(jget("https://www.workingnomads.com/api/exposed_jobs/"))
