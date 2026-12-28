"""Zoho Recruit career sites' public RSS feed (https://<slug>.zohorecruit.com/jobs/Careers/rss, no auth). Alert only: the
application opens only after a click on the company's page."""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from typing import List

from jobwatch.models import Company, Job
from jobwatch.sources._common import SourceInfo, clean, iso, tget

NAME = "zohorecruit"
INFO = SourceInfo(NAME, "ats", False, "<slug>.zohorecruit.com/jobs/Careers/rss public RSS; alert only (the form opens after a click)")
_LOC_RE = re.compile(r"Location:\s*(.*?)\s*<br", re.S | re.I)


def parse(xml_text: str, token: str, company: str) -> List[Job]:
    text = (xml_text or "").strip()
    if not text.startswith("<"):            # a tenant without open jobs answers with a plain sentence
        return []
    out = []
    for it in ET.fromstring(text).iter("item"):
        link = (it.findtext("link") or "").strip().split("?")[0]
        title = (it.findtext("title") or "").strip()
        m = re.search(r"/Careers/(\d+)", link)
        jid = (it.findtext("guid") or "").strip() or (m.group(1) if m else "")
        if not link or not title or not jid:
            continue
        raw = it.findtext("description") or ""
        m = _LOC_RE.search(raw)
        loc = re.sub(r"\s+", " ", clean(m.group(1))) if m else ""
        out.append(Job(source=NAME, company=company, token=token, id=jid, title=title, location=loc, url=link, apply_url=link,
                       posted=iso(it.findtext("pubDate")), description=clean(raw) or None,
                       remote="remote" in (loc + " " + title).lower()))
    return out


def fetch(c: Company) -> List[Job]:
    return parse(tget(f"https://{c.token}.zohorecruit.com/jobs/Careers/rss"), c.token, c.name)
