"""We Work Remotely public category RSS feeds (no auth). Terms: personal reading of the published RSS; link back to the posting."""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from typing import List

from jobwatch.models import Job, Profile
from jobwatch.sources._common import SourceInfo, clean, iso, looks_engineering, remote_location, tget

NAME = "weworkremotely"
INFO = SourceInfo(NAME, "feed", False, "weworkremotely.com/categories/*.rss public RSS (programming, devops); alert-only")
CATEGORIES = ("remote-programming-jobs", "remote-full-stack-programming-jobs", "remote-back-end-programming-jobs",
              "remote-front-end-programming-jobs", "remote-devops-sysadmin-jobs")


def parse(xml_text: str) -> List[Job]:
    out = []
    for it in ET.fromstring(xml_text).iter("item"):
        link, raw = (it.findtext("link") or "").strip(), (it.findtext("title") or "").strip()
        if not link or not raw:
            continue
        company, _, title = raw.partition(": ")
        if not title:
            company, title = "", raw
        if not looks_engineering(title):
            continue
        out.append(Job(source=NAME, company=company or "We Work Remotely", token=NAME, id=(it.findtext("guid") or link).strip(),
                       title=title.strip(), location=remote_location(it.findtext("region") or ""), url=link, apply_url=link,
                       posted=iso(it.findtext("pubDate")), description=clean(it.findtext("description")) or None, remote=True))
    return out


def fetch(profile: Profile) -> List[Job]:
    jobs, err = {}, None
    for cat in CATEGORIES:
        try:
            for j in parse(tget(f"https://weworkremotely.com/categories/{cat}.rss")):
                jobs.setdefault(re.sub(r"\?.*", "", j.url), j)
        except Exception as e:
            err = e
    if not jobs and err:
        raise err
    return list(jobs.values())
