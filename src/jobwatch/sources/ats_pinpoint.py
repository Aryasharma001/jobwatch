"""Pinpoint public postings JSON (https://<slug>.pinpointhq.com/postings.json, no auth)."""
from __future__ import annotations

import re
from typing import List

from jobwatch.models import Company, Job
from jobwatch.sources._common import SourceInfo, clean, jget

NAME = "pinpoint"
INFO = SourceInfo(NAME, "ats", True, "<slug>.pinpointhq.com/postings.json public JSON; browser fill supported, you submit")
_UUID_RE = re.compile(r"/postings/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})", re.I)
_TEXT = ("description", "key_responsibilities", "skills_knowledge_expertise", "benefits")


def parse(data: dict, token: str, company: str) -> List[Job]:
    out = []
    for p in (data or {}).get("data") or []:
        if not isinstance(p, dict):
            continue
        m = _UUID_RE.search(str(p.get("path") or p.get("url") or ""))
        title = str(p.get("title") or "").strip()
        if not m or not title:
            continue
        l = p.get("location") if isinstance(p.get("location"), dict) else {}
        loc = str(l.get("name") or ", ".join(x for x in (l.get("city"), l.get("province")) if x) or "")
        remote = p.get("workplace_type") == "remote"
        if remote and "remote" not in loc.lower():
            loc = (loc + " (remote)").strip()
        url = str(p.get("url") or f"https://{token}.pinpointhq.com{p.get('path')}")
        desc = clean(" ".join(str(p.get(k) or "") for k in _TEXT))
        out.append(Job(source=NAME, company=company, token=token, id=m.group(1).lower(), title=title, location=loc, url=url,
                       apply_url=url, description=desc or None, remote=remote))
    return out


def fetch(c: Company) -> List[Job]:
    return parse(jget(f"https://{c.token}.pinpointhq.com/postings.json"), c.token, c.name)
