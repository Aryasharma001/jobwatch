"""Himalayas public job API (https://himalayas.app/jobs/api/search, no auth). Terms: credit Himalayas and link to the job page."""
from __future__ import annotations

from typing import List

from jobwatch.models import Job, Profile
from jobwatch.sources._common import SourceInfo, clean, epoch_iso, jget, looks_engineering, remote_location
from urllib.parse import quote_plus

NAME = "himalayas"
INFO = SourceInfo(NAME, "feed", False, "himalayas.app/jobs/api/search public JSON (remote jobs, country filter, newest first); alert-only")
QUERIES = {"backend": "backend engineer", "fullstack": "full stack engineer", "frontend": "frontend engineer",
           "ml": "machine learning engineer", "data": "data engineer", "devops": "devops engineer", "mobile": "mobile engineer",
           "security": "security engineer", "qa": "qa engineer", "embedded": "embedded engineer", "fde": "forward deployed engineer"}
_ALIASES = {"india": "India", "united states": "United States", "usa": "United States", "uk": "United Kingdom"}


def parse(data: dict) -> List[Job]:
    out = []
    for j in (data or {}).get("jobs", []):
        jid, title = j.get("guid") or j.get("applicationLink"), j.get("title")
        if not jid or not title or not looks_engineering(title):
            continue
        restr = j.get("locationRestrictions") or []
        lo, hi = j.get("minSalary"), j.get("maxSalary")
        url = j.get("applicationLink") or j.get("guid") or ""
        out.append(Job(source=NAME, company=j.get("companyName") or "Himalayas", token=NAME, id=str(jid), title=title,
                       location=remote_location(", ".join(restr[:6]) + (" +" if len(restr) > 6 else "") if restr else ""),
                       url=url, apply_url=url, posted=epoch_iso(j.get("pubDate")),
                       description=clean(j.get("description") or j.get("excerpt") or "") or None, remote=True,
                       salary=f"{j.get('currency') or ''} {lo}-{hi} {j.get('salaryPeriod') or ''}".strip() if lo and hi else ""))
    return out


def fetch(profile: Profile) -> List[Job]:
    queries = ["software engineer"] + [QUERIES[f] for f in profile.families if f in QUERIES]
    countries = [c for c in profile.locations if c and c.lower() not in ("remote", "anywhere")][:3] or [""]
    jobs = {}
    err = None
    for q in dict.fromkeys(queries):
        for country in countries:
            url = f"https://himalayas.app/jobs/api/search?q={quote_plus(q)}&sort=recent" + \
                  (f"&country={quote_plus(_ALIASES.get(country.lower(), country))}" if country else "")
            try:
                for j in parse(jget(url)):
                    jobs.setdefault(j.id, j)
            except Exception as e:   # one bad query must not lose the others
                err = e
    if not jobs and err:
        raise err
    return list(jobs.values())
