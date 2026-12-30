"""Freshteam careers sites: the server-rendered list at https://<slug>.freshteam.com/jobs, the one path their robots.txt allows
(`Allow: /jobs`, `Disallow: /`, so the jobs widget JSON is never read). Each role is a card link `/jobs/<id>/<slug>` with its
title, location and a short summary."""
from __future__ import annotations

import html as _html
import re
from typing import List

from jobwatch.models import Company, Job
from jobwatch.sources import robots
from jobwatch.sources._common import SourceError, SourceInfo, clean, tget

NAME = "freshteam"
INFO = SourceInfo(NAME, "ats", True, "<slug>.freshteam.com/jobs public list page (GET, robots.txt allows /jobs); browser fill "
                                     "supported, you submit")
_CARD_RE = re.compile(r"<a\b([^>]*\bhref\s*=\s*[\"'](/jobs/([A-Za-z0-9_-]+)/[^\"'#?]*)[\"'][^>]*)>(.*?)</a>", re.I | re.S)
_TITLE_RE = re.compile(r"<div[^>]*class\s*=\s*[\"'][^\"']*\bjob-title\b[^\"']*[\"'][^>]*>(.*?)</div>", re.I | re.S)
_DESC_RE = re.compile(r"<div[^>]*class\s*=\s*[\"'][^\"']*\bjob-desc\b[^\"']*[\"'][^>]*>(.*?)</div>", re.I | re.S)
_LOC_RE = re.compile(r"data-portal-location\s*=\s*[\"']([^\"']*)[\"']", re.I)


def _text(s: str) -> str:
    return re.sub(r"\s+", " ", _html.unescape(re.sub(r"<[^>]+>", " ", s or ""))).strip()


def parse_page(page: str, token: str, company: str) -> List[Job]:
    out, seen = [], set()
    for attrs, path, jid, inner in _CARD_RE.findall(page or ""):
        m = _TITLE_RE.search(inner)
        title = _text(m.group(1)) if m else ""
        if not title or jid in seen:
            continue
        seen.add(jid)
        loc = _text(_LOC_RE.search(attrs).group(1)) if _LOC_RE.search(attrs) else ""
        remote = bool(re.search(r"data-portal-remote-location\s*=\s*[\"']?true", attrs, re.I))
        if remote and "remote" not in loc.lower():
            loc = (loc + " (remote)").strip()
        d = _DESC_RE.search(inner)
        url = f"https://{token}.freshteam.com{_html.unescape(path)}"
        out.append(Job(source=NAME, company=company, token=token, id=jid, title=title, location=loc, url=url, apply_url=url,
                       description=clean(d.group(1)) if d else None, remote=remote))
    return out


def fetch(c: Company) -> List[Job]:
    url = f"https://{c.token}.freshteam.com/jobs"
    try:
        robots.require(url)
        return parse_page(tget(url), c.token, c.name)
    except SourceError:
        raise
    except Exception as e:
        raise SourceError(f"freshteam/{c.token}: {e}") from e


def description(job: Job) -> str:
    from jobwatch.sources import careers_page
    r = careers_page.detail(job.url, job.title)
    return (r.description or "") if r else ""
