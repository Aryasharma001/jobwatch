"""RemoteOK public JSON feed (https://remoteok.com/api, no auth). Terms: link back to the RemoteOK URL and name RemoteOK as source."""
from __future__ import annotations

from typing import List

from jobwatch import posting_time
from jobwatch.models import Job, Profile
from jobwatch.sources._common import SourceInfo, clean, epoch_iso, iso, jget, looks_engineering, remote_location

NAME = "remoteok"
INFO = SourceInfo(NAME, "feed", False, "remoteok.com/api public JSON (remote jobs, worldwide); source: RemoteOK; alert-only")


def parse(data: list) -> List[Job]:
    out = []
    for j in data or []:
        if not isinstance(j, dict) or not j.get("id") or not j.get("position"):
            continue   # first element of the feed is a legal notice
        if not looks_engineering(j["position"]):
            continue
        lo, hi = j.get("salary_min"), j.get("salary_max")
        dated = iso(j.get("date"))
        posted = dated or epoch_iso(j.get("epoch"))
        out.append(Job(source=NAME, company=j.get("company") or "RemoteOK", token=NAME, id=str(j["id"]), title=j["position"],
                       location=remote_location(j.get("location", "")), url=j.get("url") or j.get("apply_url") or "",
                       apply_url=j.get("url") or "", posted=posted,
                       posted_conf=posting_time.EXACT if posted and not dated else "",
                       description=clean(j.get("description", "")) or None, remote=True,
                       salary=f"${lo}-${hi}" if lo and hi else ""))
    return out


def fetch(profile: Profile) -> List[Job]:
    return parse(jget("https://remoteok.com/api"))
