"""Jobvite career sites' public job list page (https://jobs.jobvite.com/<company>/jobs, server-rendered HTML, no auth)."""
from __future__ import annotations

import re
from typing import List

from jobwatch.models import Company, Job
from jobwatch.sources._common import SourceInfo, clean, tget

NAME = "jobvite"
INFO = SourceInfo(NAME, "ats", True, "jobs.jobvite.com/<company>/jobs public job list (HTML); browser fill supported, you submit")
_CELL_RE = re.compile(r"<td\b[^>]*class=\"[^\"]*\bjv-job-list-location\b[^\"]*\"[^>]*>(.*?)</td>", re.S | re.I)


def parse(page: str, token: str, company: str) -> List[Job]:
    link = re.compile(r"<a\b[^>]*href=\"/%s/job/([A-Za-z0-9]+)\"[^>]*>(.*?)</a>" % re.escape(token), re.S | re.I)
    out = []
    for row in re.split(r"<tr\b", page or "", flags=re.I):
        m = link.search(row)
        if not m:
            continue
        title = clean(m.group(2))
        cell = _CELL_RE.search(row)
        loc = re.sub(r"\s*,\s*", ", ", clean(cell.group(1)).replace("\n", " ")) if cell else ""
        url = f"https://jobs.jobvite.com/{token}/job/{m.group(1)}"
        out.append(Job(source=NAME, company=company, token=token, id=m.group(1), title=title, location=loc, url=url, apply_url=url,
                       remote="remote" in loc.lower()))
    return out


def fetch(c: Company) -> List[Job]:
    return parse(tget(f"https://jobs.jobvite.com/{c.token}/jobs"), c.token, c.name)
