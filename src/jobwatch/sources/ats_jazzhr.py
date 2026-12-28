"""JazzHR job boards' public list page (https://<slug>.applytojob.com/apply, server-rendered HTML, no auth)."""
from __future__ import annotations

import re
from typing import List

from jobwatch.models import Company, Job
from jobwatch.sources._common import SourceInfo, clean, tget

NAME = "jazzhr"
INFO = SourceInfo(NAME, "ats", True, "<slug>.applytojob.com/apply public job list (HTML); browser fill supported, you submit")
_PLACE_RE = re.compile(r"fa-map-marker[^>]*>\s*</i>(.*?)</li>", re.S | re.I)


def parse(page: str, token: str, company: str) -> List[Job]:
    link = re.compile(r"<a\b[^>]*href=\"(https://%s\.applytojob\.com/apply/([A-Za-z0-9]+)/[^\"/]+)\"[^>]*>(.*?)</a>" % re.escape(token),
                      re.S | re.I)
    out = []
    for item in re.split(r"<li\b[^>]*class=\"list-group-item\"", page or "", flags=re.I)[1:]:
        m = link.search(item)
        if not m:
            continue
        place = _PLACE_RE.search(item)
        loc = clean(place.group(1)) if place else ""
        out.append(Job(source=NAME, company=company, token=token, id=m.group(2), title=clean(m.group(3)), location=loc,
                       url=m.group(1), apply_url=m.group(1), remote="remote" in loc.lower()))
    return out


def fetch(c: Company) -> List[Job]:
    return parse(tget(f"https://{c.token}.applytojob.com/apply"), c.token, c.name)
