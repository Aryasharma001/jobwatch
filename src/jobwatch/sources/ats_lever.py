"""Lever public postings API (no auth). Falls back to the EU data centre when the US board does not exist."""
from __future__ import annotations

from typing import List

from jobwatch import net, posting_time
from jobwatch.models import Company, Job
from jobwatch.sources._common import SourceInfo, clean, epoch_iso, jget

NAME = "lever"
INFO = SourceInfo(NAME, "ats", True, "api.lever.co public postings JSON (EU fallback api.eu.lever.co); browser auto-fill supported")


def parse(data: list, token: str, company: str) -> List[Job]:
    out = []
    for j in data or []:
        if not j.get("id") or not j.get("text"):
            continue
        cat = j.get("categories") or {}
        loc = cat.get("location") or ", ".join(cat.get("allLocations") or [])
        extra = " ".join(clean(x.get("content", "")) for x in j.get("lists", []) if isinstance(x, dict))
        desc = " ".join(x for x in ((j.get("descriptionPlain") or clean(j.get("description", ""))), extra,
                                    j.get("additionalPlain") or "") if x).strip()
        hosted = j.get("hostedUrl") or f"https://jobs.lever.co/{token}/{j['id']}"
        posted = epoch_iso(j.get("createdAt"))
        out.append(Job(source=NAME, company=company, token=token, id=j["id"], title=j["text"], location=loc or "", url=hosted,
                       apply_url=j.get("applyUrl") or hosted.rstrip("/") + "/apply", posted=posted,
                       posted_conf=posting_time.EXACT if posted else "", description=desc or None,
                       remote=(j.get("workplaceType") == "remote") or "remote" in (loc or "").lower()))
    return out


def fetch(c: Company) -> List[Job]:
    try:
        data = jget(f"https://api.lever.co/v0/postings/{c.token}?mode=json")
    except net.HttpError as e:
        if e.status != 404:
            raise
        data = jget(f"https://api.eu.lever.co/v0/postings/{c.token}?mode=json")
    return parse(data, c.token, c.name)
