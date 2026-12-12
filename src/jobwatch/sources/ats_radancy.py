"""Radancy/TalentBrew career sites that publish a public XML feed at /jobs/xml/?rss=true (token = site base URL)."""
from __future__ import annotations

import xml.etree.ElementTree as ET
from typing import List

from jobwatch.models import Company, Job
from jobwatch.sources._common import SourceInfo, clean, iso, tget

NAME = "radancy"
INFO = SourceInfo(NAME, "ats", False, "career sites exposing /jobs/xml/?rss=true (token is the site base URL); alert-only")


def parse(xml_text: str, token: str, company: str) -> List[Job]:
    root = ET.fromstring(xml_text)
    out = []
    for e in root.iter("job"):
        g = lambda k: (e.findtext(k) or "").strip()  # noqa: E731
        jid = g("requisitionid") or g("referencenumber")
        if not jid or not g("title"):
            continue
        loc = ", ".join(x for x in (g("city"), g("state"), g("country")) if x)
        out.append(Job(source=NAME, company=company, token=token, id=jid, title=g("title"), location=loc, url=g("url"),
                       apply_url=g("url"), posted=iso(g("date")), description=clean(g("description")) or None,
                       remote="remote" in loc.lower()))
    return out


def fetch(c: Company) -> List[Job]:
    return parse(tget(c.token.rstrip("/") + "/jobs/xml/?rss=true", timeout=60), c.token, c.name)
