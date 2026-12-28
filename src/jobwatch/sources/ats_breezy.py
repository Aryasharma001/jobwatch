"""Breezy HR public JSON feed (https://<slug>.breezy.hr/json, no auth)."""
from __future__ import annotations

from typing import List

from jobwatch.models import Company, Job
from jobwatch.sources._common import SourceInfo, iso, jget

NAME = "breezy"
INFO = SourceInfo(NAME, "ats", True, "<slug>.breezy.hr/json public JSON; browser fill supported, you submit")


def parse(data: list, token: str, company: str) -> List[Job]:
    out = []
    for j in data or []:
        if not j.get("id") or not j.get("name"):
            continue
        locs = j.get("locations") or ([j["location"]] if j.get("location") else [])
        names = [(l.get("name") or "") + (" (remote)" if l.get("is_remote") else "") for l in locs if isinstance(l, dict)]
        loc = "; ".join(dict.fromkeys(n.strip() for n in names if n.strip()))
        out.append(Job(source=NAME, company=company, token=token, id=j["id"], title=j["name"], location=loc, url=j.get("url", ""),
                       apply_url=j.get("url", ""), posted=iso(j.get("published_date")), salary=j.get("salary") or "",
                       remote=any(isinstance(l, dict) and l.get("is_remote") for l in locs)))
    return out


def fetch(c: Company) -> List[Job]:
    return parse(jget(f"https://{c.token}.breezy.hr/json"), c.token, c.name)
