"""Keka careers pages' public job list (https://<tenant>.keka.com/careers/api/jobs/default/active, no auth)."""
from __future__ import annotations

from typing import List

from jobwatch.models import Company, Job
from jobwatch.sources import robots
from jobwatch.sources._common import SourceInfo, clean, iso, jget

NAME = "keka"
INFO = SourceInfo(NAME, "ats", True, "<tenant>.keka.com/careers/api/jobs/default/active public JSON; browser fill supported, you submit")


def _place(l: dict) -> str:
    return ", ".join(x for x in (l.get("city"), l.get("countryName")) if x) or str(l.get("name") or "")


def parse(data: list, token: str, company: str) -> List[Job]:
    out = []
    for j in data if isinstance(data, list) else []:
        if not isinstance(j, dict) or not j.get("id") or not str(j.get("title") or "").strip():
            continue
        loc = "; ".join(dict.fromkeys(x for x in (_place(l) for l in j.get("jobLocations") or [] if isinstance(l, dict)) if x))
        pay = j.get("salaryRange") if isinstance(j.get("salaryRange"), dict) else {}
        url = f"https://{token}.keka.com/careers/jobdetails/{j['id']}"
        out.append(Job(source=NAME, company=company, token=token, id=str(j["id"]), title=str(j["title"]).strip(), location=loc,
                       url=url, apply_url=url, posted=iso(j.get("publishedOn")), description=clean(j.get("description")) or None,
                       salary=str(j.get("salaryRangeFormat") or "") if (pay.get("maximum") or 0) > 0 else "",
                       remote="remote" in loc.lower()))
    return out


def fetch(c: Company) -> List[Job]:
    url = f"https://{c.token}.keka.com/careers/api/jobs/default/active"
    robots.require(url)         # Keka sites disallow everything but /careers
    return parse(jget(url), c.token, c.name)
