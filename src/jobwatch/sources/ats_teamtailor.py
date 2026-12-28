"""Teamtailor public RSS job feed (https://<slug>.teamtailor.com/jobs.rss, no auth)."""
from __future__ import annotations

import xml.etree.ElementTree as ET
from typing import List

from jobwatch.models import Company, Job
from jobwatch.sources._common import SourceInfo, clean, iso, tget

NAME = "teamtailor"
INFO = SourceInfo(NAME, "ats", True, "<slug>.teamtailor.com/jobs.rss public RSS; browser fill supported, you submit")


def parse(xml_text: str, token: str, company: str) -> List[Job]:
    root = ET.fromstring(xml_text)
    out = []
    for it in root.iter("item"):
        link = (it.findtext("link") or "").strip()
        title = (it.findtext("title") or "").strip()
        if not link or not title:
            continue
        locs = []
        for l in it.iter():
            if l.tag.endswith("}location"):
                parts = [(x.text or "").strip() for x in l if x.tag.endswith(("}city", "}country"))]
                locs.append(", ".join(p for p in parts if p) or (l.findtext("{*}name") or "").strip())
        loc = "; ".join(dict.fromkeys(x for x in locs if x))
        status = (it.findtext("remoteStatus") or "").lower()
        remote = status == "fully" or "remote" in loc.lower()
        if remote and "remote" not in loc.lower():
            loc = (loc + " (remote)").strip()
        jid = (it.findtext("guid") or link).strip()
        out.append(Job(source=NAME, company=company, token=token, id=jid, title=title, location=loc, url=link, apply_url=link,
                       posted=iso(it.findtext("pubDate")), description=clean(it.findtext("description")) or None, remote=remote))
    return out


def fetch(c: Company) -> List[Job]:
    return parse(tget(f"https://{c.token}.teamtailor.com/jobs.rss"), c.token, c.name)
