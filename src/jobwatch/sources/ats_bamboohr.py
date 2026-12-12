"""BambooHR public careers list (https://<slug>.bamboohr.com/careers/list, JSON when asked for it, no auth).
The list has no description and no date; the per-job detail page is not readable without a browser."""
from __future__ import annotations

import json
from typing import List

from jobwatch.models import Company, Job
from jobwatch.sources._common import SourceInfo, tget

NAME = "bamboohr"
INFO = SourceInfo(NAME, "ats", False, "<slug>.bamboohr.com/careers/list public JSON (no dates/descriptions); alert-only")


def parse(data: dict, token: str, company: str) -> List[Job]:
    out = []
    for j in (data or {}).get("result", []):
        if not j.get("id") or not j.get("jobOpeningName"):
            continue
        l, a = j.get("location") or {}, j.get("atsLocation") or {}
        loc = ", ".join(x for x in (l.get("city") or a.get("city"), l.get("state") or a.get("state") or a.get("province"),
                                    a.get("country")) if x)
        remote = bool(j.get("isRemote")) or j.get("locationType") == "1"
        if remote and "remote" not in loc.lower():
            loc = (loc + " (remote)").strip()
        url = f"https://{token}.bamboohr.com/careers/{j['id']}"
        out.append(Job(source=NAME, company=company, token=token, id=str(j["id"]), title=j["jobOpeningName"], location=loc, url=url,
                       apply_url=url, remote=remote))
    return out


def fetch(c: Company) -> List[Job]:
    text = tget(f"https://{c.token}.bamboohr.com/careers/list", headers={"Accept": "application/json"})
    try:
        data = json.loads(text)
    except ValueError:   # unknown slugs answer with the BambooHR marketing page (HTML), not an error status
        return []
    return parse(data, c.token, c.name)
