"""Freshteam careers sites' public job widget JSON (https://<slug>.freshteam.com/hire/widgets/jobs.json, no auth)."""
from __future__ import annotations

from typing import List

from jobwatch.models import Company, Job
from jobwatch.sources._common import SourceInfo, clean, iso, jget

NAME = "freshteam"
INFO = SourceInfo(NAME, "ats", True, "<slug>.freshteam.com/hire/widgets/jobs.json public JSON; browser fill supported, you submit")


def parse(data: dict, token: str, company: str) -> List[Job]:
    data = data if isinstance(data, dict) else {}
    branches = {b.get("id"): b for b in data.get("branches") or [] if isinstance(b, dict)}
    out = []
    for j in data.get("jobs") or []:
        if not isinstance(j, dict) or j.get("deleted") or not j.get("unique_id") or not str(j.get("title") or "").strip():
            continue
        b = branches.get(j.get("branch_id")) or {}
        loc = str(b.get("location") or ", ".join(x for x in (b.get("city"), b.get("country_code")) if x) or "")
        remote = bool(j.get("remote"))
        if remote and "remote" not in loc.lower():
            loc = (loc + " (remote)").strip()
        url = str(j.get("url") or f"https://{token}.freshteam.com/jobs/{j['unique_id']}")
        out.append(Job(source=NAME, company=company, token=token, id=str(j["unique_id"]), title=str(j["title"]).strip(), location=loc,
                       url=url, apply_url=url, posted=iso(j.get("created_at")), description=clean(j.get("description")) or None,
                       remote=remote))
    return out


def fetch(c: Company) -> List[Job]:
    return parse(jget(f"https://{c.token}.freshteam.com/hire/widgets/jobs.json"), c.token, c.name)
