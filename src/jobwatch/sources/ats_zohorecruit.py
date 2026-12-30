"""Zoho Recruit career sites, GET only and robots.txt checked: the public RSS feed /jobs/Careers/rss, and where a site has
switched it off ("the joblist has been removed", seen on .in sites) or it lists nothing, the career page /jobs/Careers,
which carries its published openings as JSON. token = "<slug>" for <slug>.zohorecruit.com, else the site's host
(acme.zohorecruit.in, careers.acme.com). Alert only: the application opens only after a click on the company's page."""
from __future__ import annotations

import html as _html
import json
import re
import xml.etree.ElementTree as ET
from typing import List

from jobwatch.models import Company, Job
from jobwatch.sources import robots
from jobwatch.sources._common import SourceInfo, clean, iso, tget

NAME = "zohorecruit"
INFO = SourceInfo(NAME, "ats", False, "Zoho Recruit sites: /jobs/Careers/rss public RSS, else the /jobs/Careers page (GET, "
                                     "robots.txt checked); alert only (the form opens after a click)")
_LOC_RE = re.compile(r"Location:\s*(.*?)\s*<br", re.S | re.I)
_JOBS_TAG = re.compile(r"<input\b[^>]*\bid\s*=\s*[\"']jobs[\"'][^>]*>", re.I)
_VALUE = re.compile(r"\bvalue\s*=\s*\"([^\"]*)\"", re.I)


def host(token: str) -> str:
    return token.lower() if "." in token else f"{token}.zohorecruit.com"


def parse(xml_text: str, token: str, company: str) -> List[Job]:
    text = (xml_text or "").strip()
    if not text.startswith("<"):            # a site without the feed answers with a plain sentence
        return []
    root = ET.fromstring(text)
    company = company or re.sub(r"\s*-\s*Careers$", "", (root.findtext("channel/title") or "").strip())
    out = []
    for it in root.iter("item"):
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


def parse_page(page: str, token: str, company: str) -> List[Job]:
    """Pure: the openings of a /jobs/Careers page (the JSON in its hidden `jobs` field), linked like the page links them."""
    tag = _JOBS_TAG.search(page or "")
    value = _VALUE.search(tag.group(0)) if tag else None
    try:
        rows = json.loads(_html.unescape(value.group(1))) if value else []
    except ValueError:
        rows = []
    h = host(token)
    links = {m.group(1): m.group(0).split("?")[0] for m in
             re.finditer(r"https?://%s/jobs/Careers/(\d+)/[^\s\"'<>?#]*" % re.escape(h), page or "", re.I)}
    out = []
    for j in rows if isinstance(rows, list) else []:
        if not isinstance(j, dict) or j.get("Publish") is False or not j.get("id"):
            continue
        title = str(j.get("Posting_Title") or j.get("Job_Opening_Name") or "").strip()
        if not title:
            continue
        jid = str(j["id"])
        loc = ", ".join(str(x) for x in (j.get("City"), j.get("State"), j.get("Country")) if x)
        remote = bool(j.get("Remote_Job"))
        if remote and "remote" not in loc.lower():
            loc = (loc + " (remote)").strip()
        url = links.get(jid) or f"https://{h}/jobs/Careers/{jid}"
        out.append(Job(source=NAME, company=company, token=token, id=jid, title=title, location=loc, url=url, apply_url=url,
                       remote=remote))
    return out


def fetch(c: Company) -> List[Job]:
    base = f"https://{host(c.token)}/jobs/Careers"
    robots.require(base + "/rss")
    jobs = parse(tget(base + "/rss"), c.token, c.name)
    if jobs:
        return jobs
    robots.require(base)
    return parse_page(tget(base), c.token, c.name)
