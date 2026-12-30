"""Greenhouse public job-board API (no auth). Applyable: the apply agent fills job-boards.greenhouse.io forms."""
from __future__ import annotations

from typing import List

from jobwatch.models import Company, Job
from jobwatch.sources._common import SourceInfo, clean, iso, jget

NAME = "greenhouse"
INFO = SourceInfo(NAME, "ats", True, "boards-api.greenhouse.io public board JSON; browser auto-fill supported")


def parse(data: dict, token: str, company: str) -> List[Job]:
    out = []
    for j in (data or {}).get("jobs", []):
        if not j.get("id") or not j.get("title"):
            continue
        jid = str(j["id"])
        loc = (j.get("location") or {}).get("name", "") or ""
        out.append(Job(source=NAME, company=company, token=token, id=jid, title=j["title"], location=loc,
                       url=j.get("absolute_url") or f"https://job-boards.greenhouse.io/{token}/jobs/{jid}",
                       apply_url=f"https://job-boards.greenhouse.io/{token}/jobs/{jid}",
                       posted=iso(j.get("first_published")),
                       remote="remote" in loc.lower()))
    return out


def fetch(c: Company) -> List[Job]:
    return parse(jget(f"https://boards-api.greenhouse.io/v1/boards/{c.token}/jobs"), c.token, c.name)


def description(job: Job) -> str:
    return clean(jget(f"https://boards-api.greenhouse.io/v1/boards/{job.token}/jobs/{job.id}").get("content", ""))


def owner(token: str) -> str:
    """The board's own company name (the documented board endpoint); used only to check a guessed slug."""
    return str((jget(f"https://boards-api.greenhouse.io/v1/boards/{token}") or {}).get("name") or "")
