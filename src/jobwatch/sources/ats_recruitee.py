"""Recruitee public offers API (https://<slug>.recruitee.com/api/offers/, no auth)."""
from __future__ import annotations

from typing import List

from jobwatch.models import Company, Job
from jobwatch.sources._common import SourceInfo, clean, iso, jget

NAME = "recruitee"
INFO = SourceInfo(NAME, "ats", True, "<slug>.recruitee.com/api/offers/ public JSON; browser auto-fill supported")


def parse(data: dict, token: str, company: str) -> List[Job]:
    out = []
    for o in (data or {}).get("offers", []):
        if o.get("status") not in (None, "published") or not o.get("id") or not o.get("title"):
            continue
        loc = o.get("location") or ", ".join(x for x in (o.get("city"), o.get("country")) if x)
        remote = bool(o.get("remote"))
        if remote and "remote" not in loc.lower():
            loc = (loc + " (remote)").strip()
        url = o.get("careers_url") or f"https://{token}.recruitee.com/o/{o.get('slug', '')}"
        out.append(Job(source=NAME, company=company, token=token, id=str(o["id"]), title=o["title"], location=loc, url=url,
                       apply_url=o.get("careers_apply_url") or url, posted=iso(o.get("published_at") or o.get("created_at")),
                       description=clean((o.get("description") or "") + " " + (o.get("requirements") or "")) or None, remote=remote))
    return out


def fetch(c: Company) -> List[Job]:
    return parse(jget(f"https://{c.token}.recruitee.com/api/offers/"), c.token, c.name)
