"""Atlassian's public careers list (https://www.atlassian.com/company/careers/all-jobs, server-rendered HTML, no auth; token is
unused). Alert-only: the posting's apply button leads to a third-party careers site that jobwatch does not fill. That site's
address (an iCIMS tenant, whose job number is the posting's own id) is the job's apply_url when the list carries it (its page
data does, recorded 2026-12-28), or once the posting's page is read for the description (its Apply link, also inside the
prefilled value of the outage notice's form link); until then apply_url is the posting itself."""
from __future__ import annotations

import html as _html
import re
from typing import Dict, List
from urllib.parse import unquote

from jobwatch.models import Company, Job
from jobwatch.sources._common import SourceError, SourceInfo, clean, tget

NAME = "atlassian"
INFO = SourceInfo(NAME, "ats", False, "atlassian.com/company/careers/all-jobs public list (HTML, one request); alert-only")
LIST_URL = "https://www.atlassian.com/company/careers/all-jobs"
DETAIL_URL = "https://www.atlassian.com/company/careers/details/"
_ROW_RE = re.compile(r'<a\b[^>]*href="/company/careers/details/(\d+)"[^>]*>(.*?)</a>\s*</td>\s*<td\b[^>]*>(.*?)</td>', re.S | re.I)
_BODY_RE = re.compile(r'<div\b[^>]*\bid="body-content"', re.I)
_TAIL = "\nApply for this job"
_APPLY_RE = re.compile(r"https://[a-z0-9-]+\.icims\.com/jobs/(\d+)/[^\s\"'<>&?#/\\]+/job(?:\?mode=apply)?", re.I)


def apply_urls(page: str) -> Dict[str, str]:
    """{posting id: the iCIMS address its application goes to} from a page's links and data, also URL-encoded inside another
    link's query (the outage notice's form). The id is the iCIMS job number in the address."""
    out: Dict[str, str] = {}
    text = page or ""
    for chunk in (text, unquote(_html.unescape(text))):
        for m in _APPLY_RE.finditer(chunk):
            out.setdefault(m.group(1), m.group(0))
    return out


def _location(raw: str) -> str:
    """'Bengaluru or Remote' stays readable (the matcher splits on ' or '); 'Remote or Remote' collapses to 'Remote'."""
    return " or ".join(dict.fromkeys(p.strip() for p in re.split(r"\s+or\s+", clean(raw).replace("\n", " ")) if p.strip()))


def parse(page: str, token: str, company: str) -> List[Job]:
    out, seen, apply = [], set(), apply_urls(page)
    for m in _ROW_RE.finditer(page or ""):
        jid, title = m.group(1), clean(m.group(2))
        if jid in seen or not title:
            continue
        seen.add(jid)
        loc = _location(m.group(3))
        url = DETAIL_URL + jid
        out.append(Job(source=NAME, company=company, token=token, id=jid, title=title, location=loc, url=url,
                       apply_url=apply.get(jid, url), remote="remote" in loc.lower()))
    return out


def fetch(c: Company) -> List[Job]:
    jobs = parse(tget(LIST_URL), c.token, c.name)
    if not jobs:
        raise SourceError("atlassian: the careers list has no postings (the page layout may have changed)")
    return jobs


def description(job: Job) -> str:
    page = tget(DETAIL_URL + job.id)
    there = apply_urls(page).get(str(job.id))
    if there and (job.apply_url or "") in ("", job.url):
        job.apply_url = there
    m = _BODY_RE.search(page)
    if not m:
        return ""
    end = page.find("</main>", m.start())
    text = clean(page[m.start():end if end > 0 else len(page)])
    cut = text.rfind(_TAIL)
    return text[:cut].strip() if cut > 0 else text
