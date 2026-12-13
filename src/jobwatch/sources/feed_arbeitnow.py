"""Arbeitnow public job-board API (https://www.arbeitnow.com/api/job-board-api, no key). Mostly Germany/Europe and EU-remote.
Terms (in every response): free public API, do not abuse, link back to Arbeitnow; every Job.url is the Arbeitnow posting page.
300 postings per page, newest first, updated hourly. The gzip-encoded answer is cut short by some Python HTTP stacks
(IncompleteRead), so the plain encoding is requested."""
from __future__ import annotations

import json
import re
from typing import List

from jobwatch import posting_time
from jobwatch.models import Job, Profile
from jobwatch.sources._common import SourceInfo, clean, epoch_iso, looks_engineering, remote_location, tget

NAME = "arbeitnow"
INFO = SourceInfo(NAME, "feed", False, "arbeitnow.com/api/job-board-api public JSON (keyless, mostly Europe/EU-remote); source: Arbeitnow; alert-only")
URL = "https://www.arbeitnow.com/api/job-board-api?page={page}"
PAGES = 2   # 600 newest postings per sweep (about 2.4 MB per page)
# location texts that only say "remote" (in several languages): the board is Europe-centric, so do not read them as worldwide
_GENERIC_REMOTE = re.compile(r"^(remote( job)?|home ?office|poste à distance|werken op afstand|fernarbeit|)$", re.I)


def parse(data: dict) -> List[Job]:
    out = []
    for j in (data or {}).get("data", []):
        slug, title = j.get("slug"), j.get("title")
        if not slug or not title or not looks_engineering(title):
            continue
        remote = bool(j.get("remote"))
        loc = re.sub(r"\s+", " ", str(j.get("location") or "")).strip()
        if remote:
            loc = "Remote - Europe" if _GENERIC_REMOTE.match(loc) else remote_location(loc)
        url = j.get("url") or f"https://www.arbeitnow.com/jobs/{slug}"
        posted = epoch_iso(j.get("created_at"))
        out.append(Job(source=NAME, company=j.get("company_name") or "Arbeitnow", token=NAME, id=str(slug), title=title, location=loc,
                       url=url, apply_url=url, posted=posted, posted_conf=posting_time.EXACT if posted else "",
                       description=clean(j.get("description", "")) or None, remote=remote))
    return out


def fetch(profile: Profile) -> List[Job]:
    out: List[Job] = []
    for page in range(1, PAGES + 1):
        try:
            data = json.loads(tget(URL.format(page=page), headers={"Accept-Encoding": "identity"}))
        except Exception:
            if out:
                break      # keep the newest page; the next sweep retries
            raise
        out += parse(data)
        if not (data.get("links") or {}).get("next") or not data.get("data"):
            break
    return out
