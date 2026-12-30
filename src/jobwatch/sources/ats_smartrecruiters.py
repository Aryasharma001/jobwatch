"""SmartRecruiters' documented Posting API (GET, no auth: developers.smartrecruiters.com lists it under access without
authentication). Its host's robots.txt welcomes only one link-preview bot; jobwatch reads only this documented API, for the boards
the registry or the person names."""
from __future__ import annotations

from typing import List

from jobwatch.models import Company, Job
from jobwatch.sources._common import SourceError, SourceInfo, clean, flatten, iso, jget

NAME = "smartrecruiters"
INFO = SourceInfo(NAME, "ats", False, "api.smartrecruiters.com documented Posting API (GET, no auth); alert-only")


def parse(data: dict, token: str, company: str) -> List[Job]:
    out = []
    for j in (data or {}).get("content", []):
        if not j.get("id") or not j.get("name"):
            continue
        l = j.get("location") or {}
        loc = ", ".join(x for x in (l.get("city"), (l.get("country") or "").upper()) if x) + (" (remote)" if l.get("remote") else "")
        url = f"https://jobs.smartrecruiters.com/{token}/{j['id']}"
        org = j.get("company") if isinstance(j.get("company"), dict) else {}
        out.append(Job(source=NAME, company=company or str(org.get("name") or ""), token=token, id=j["id"], title=j["name"],
                       location=loc, url=url, apply_url=url,
                       posted=iso(j.get("releasedDate")), remote=bool(l.get("remote"))))
    return out


def fetch(c: Company) -> List[Job]:
    out, off, total = [], 0, 0
    while True:
        try:
            d = jget(f"https://api.smartrecruiters.com/v1/companies/{c.token}/postings?limit=100&offset={off}")
        except Exception as e:
            if out:
                return out      # partial result beats nothing; the next cycle retries the rest
            raise SourceError(f"smartrecruiters/{c.token}: {e}") from e
        out += parse(d, c.token, c.name)
        total = d.get("totalFound", 0)
        off += 100
        if off >= total or not d.get("content") or off >= 1000:
            return out


def description(job: Job) -> str:
    d = jget(f"https://api.smartrecruiters.com/v1/companies/{job.token}/postings/{job.id}")
    return clean(flatten((d.get("jobAd") or {}).get("sections")))
