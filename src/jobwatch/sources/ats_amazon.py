"""Amazon's public search feed (token = search query). India, newest first. Alert-only: applying needs an Amazon login."""
from __future__ import annotations

import urllib.parse
from typing import List

from jobwatch.models import Company, Job
from jobwatch.sources._common import SourceError, SourceInfo, clean, iso, jget

NAME = "amazon"
INFO = SourceInfo(NAME, "ats", False, "amazon.jobs/en/search.json public search (India, newest first); alert-only")


def parse(data: dict, token: str, company: str) -> List[Job]:
    out = []
    for j in (data or {}).get("jobs", []):
        if not j.get("id") or not j.get("title"):
            continue
        loc = j.get("normalized_location") or j.get("location", "")
        url = "https://www.amazon.jobs" + j.get("job_path", "")
        desc = clean(" ".join([j.get("description", ""), j.get("basic_qualifications", ""), j.get("preferred_qualifications", "")]))
        out.append(Job(source=NAME, company=company, token=token, id=str(j["id"]), title=j["title"], location=loc, url=url, apply_url=url,
                       posted=iso(j.get("posted_date")), description=desc or None))
    return out


def fetch(c: Company) -> List[Job]:
    out = []
    for off in (0, 100, 200):
        q = urllib.parse.urlencode({"base_query": c.token, "loc_query": "India", "country": "IND", "result_limit": 100,
                                    "offset": off, "sort": "recent"})
        try:
            d = jget("https://www.amazon.jobs/en/search.json?" + q)
        except Exception as e:
            if out:
                return out
            raise SourceError(f"amazon: {e}") from e
        out += parse(d, c.token, c.name)
        if len(d.get("jobs", [])) < 100:
            break
    return out
