"""Kula careers pages: https://careers.kula.ai/<account>, one GET, robots.txt checked. The server-rendered page carries every
listed role (id, title, offices, launch date) in its page data. Never read: careers.kula.ai/api/ (closed by robots.txt) and
api.kula.ai (it needs the page's access token). Alert only."""
from __future__ import annotations

import json
import re
from typing import Iterator, List
from urllib.parse import quote

from jobwatch.models import Company, Job
from jobwatch.sources import robots
from jobwatch.sources._common import SourceError, SourceInfo, clean, iso, tget

NAME = "kula"
INFO = SourceInfo(NAME, "ats", False, "careers.kula.ai/<account> public page (GET, robots.txt checked; never its /api/); "
                                     "alert only")
BASE = "https://careers.kula.ai/"
_PUSH_RE = re.compile(r"self\.__next_f\.push\(\[1,\s*\"(.*?)\"\]\)", re.S)
_SITE_RE = re.compile(r"<meta[^>]+property\s*=\s*[\"']og:site_name[\"'][^>]+content\s*=\s*[\"']([^\"']+)", re.I)


def _payload(page: str) -> str:
    out = []
    for chunk in _PUSH_RE.findall(page or ""):
        try:
            out.append(json.loads('"' + chunk + '"'))
        except ValueError:
            continue
    return "".join(out)


def _job_lists(blob: str) -> Iterator[list]:
    dec = json.JSONDecoder()
    for m in re.finditer(r"\"jobs\"\s*:\s*\[", blob):
        try:
            data, _end = dec.raw_decode(blob, m.end() - 1)
        except ValueError:
            continue
        if isinstance(data, list):
            yield data


def _text_row(blob: str, ref) -> str:
    """The text a "$<hex>" reference of the page data points at (a `<hex>:T<length>,<text>` row), '' when absent."""
    m = re.fullmatch(r"\$([0-9a-f]+)", str(ref or ""))
    row = re.search(r"(?:^|\n)%s:T([0-9a-f]+)," % m.group(1), blob) if m else None
    if not row:
        return ""
    return blob[row.end():].encode("utf-8")[:int(row.group(1), 16)].decode("utf-8", "ignore")


def parse(page: str, token: str, company: str) -> List[Job]:
    blob = _payload(page)
    site = _SITE_RE.search(page or "")
    company = company or (site.group(1).strip() if site else "")
    out, seen = [], set()
    for jobs in _job_lists(blob):
        for j in jobs:
            if not isinstance(j, dict) or not j.get("id") or not str(j.get("title") or "").strip():
                continue
            if j.get("listed") is False or j.get("on_career_page") is False or j.get("is_confidential") or str(j["id"]) in seen:
                continue
            seen.add(str(j["id"]))
            ats = j.get("ats_job") if isinstance(j.get("ats_job"), dict) else {}
            offices = [o for o in ats.get("offices") or [] if isinstance(o, dict)]
            loc = "; ".join(dict.fromkeys(str(o.get("location") or o.get("name") or "").strip() for o in offices if
                                          o.get("location") or o.get("name")))
            remote = ats.get("workplace") == "remote" or any(o.get("remote") for o in offices)
            if remote and "remote" not in loc.lower():
                loc = (loc + " (remote)").strip()
            url = f"{BASE}{token}/{j['id']}"
            desc = clean(_text_row(blob, ats.get("job_description")))
            out.append(Job(source=NAME, company=company, token=token, id=str(j["id"]), title=" ".join(str(j["title"]).split()),
                           location=loc, url=url, apply_url=url, posted=iso(j.get("launch_at") or ""), description=desc or None,
                           remote=remote))
    return out


def fetch(c: Company) -> List[Job]:
    url = BASE + quote(c.token)
    try:
        robots.require(url)
        return parse(tget(url), c.token, c.name)
    except SourceError:
        raise
    except Exception as e:
        raise SourceError(f"kula/{c.token}: {e}") from e


def description(job: Job) -> str:
    from jobwatch.sources import careers_page
    r = careers_page.detail(job.url, job.title)
    return (r.description or "") if r else ""
