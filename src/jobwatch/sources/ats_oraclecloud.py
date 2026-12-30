"""Oracle Recruiting Cloud candidate-experience sites (*.oraclecloud.com/hcmUI/CandidateExperience/...): the public REST list the
site's own page loads, GET only, no auth, robots.txt checked (the hosts seen publish none), paged politely.

token = "<host>/<site number>", e.g. "acme.fa.ocs.oraclecloud.com/CX_1". A site linked by name (sites/Jobs-at-Acme) has its
number read once from the site's own page."""
from __future__ import annotations

import re
import threading
import time
from typing import Dict, List, Tuple

from jobwatch.models import Company, Job
from jobwatch.sources import robots
from jobwatch.sources._common import SourceError, SourceInfo, clean, iso, jget, tget

NAME = "oraclecloud"
INFO = SourceInfo(NAME, "ats", False, "Oracle Recruiting Cloud hcmRestApi recruitingCEJobRequisitions public list "
                                     "(GET, no auth); alert-only")
LIST = ("https://{host}/hcmRestApi/resources/latest/recruitingCEJobRequisitions?onlyData=true&expand=requisitionList"
        "&finder=findReqs;siteNumber={site},limit={limit},offset={offset},sortBy=POSTING_DATES_DESC")
PAGE = 25
MAX_PAGES = 8
PAUSE_S = 1.0               # between two pages of one site
_SITE_NO = re.compile(r"CX(?:_\d+)?")
_numbers: Dict[Tuple[str, str], str] = {}
_lock = threading.Lock()


def split_token(token: str) -> Tuple[str, str]:
    host, _, site = str(token or "").partition("/")
    if not re.fullmatch(r"[\w-]+(?:\.[\w-]+)*\.oraclecloud\.com", host or "") or not re.fullmatch(r"[\w-]+", site or ""):
        raise SourceError(f"oraclecloud token must look like host.oraclecloud.com/CX_1, got {token!r}")
    return host.lower(), site


def site_number(host: str, site: str) -> str:
    """The REST site number of a site linked by number (CX_1) or by name (one GET of the site's page, then remembered)."""
    if _SITE_NO.fullmatch(site):
        return site
    with _lock:
        hit = _numbers.get((host, site))
    if hit:
        return hit
    url = f"https://{host}/hcmUI/CandidateExperience/en/sites/{site}/"
    robots.require(url)
    m = re.search(r"siteNumber=(CX(?:_\d+)?)\b", tget(url))
    if not m:
        raise SourceError(f"oraclecloud/{host}/{site}: the site page names no site number")
    with _lock:
        _numbers[(host, site)] = m.group(1)
    return m.group(1)


def _block(data: dict) -> dict:
    items = (data or {}).get("items") or []
    return items[0] if items and isinstance(items[0], dict) else {}


def parse(data: dict, token: str, company: str) -> List[Job]:
    host, site = split_token(token)
    out = []
    for r in _block(data).get("requisitionList") or []:
        if not isinstance(r, dict) or not r.get("Id") or not str(r.get("Title") or "").strip():
            continue
        loc = str(r.get("PrimaryLocation") or "")
        remote = r.get("WorkplaceTypeCode") == "ORA_REMOTE" or str(r.get("WorkplaceType") or "").lower() == "remote"
        if remote and "remote" not in loc.lower():
            loc = (loc + " (remote)").strip()
        url = f"https://{host}/hcmUI/CandidateExperience/en/sites/{site}/job/{r['Id']}"
        desc = clean("\n".join(str(r.get(k) or "") for k in ("ShortDescriptionStr", "ExternalResponsibilitiesStr",
                                                               "ExternalQualificationsStr")))
        out.append(Job(source=NAME, company=company, token=token, id=str(r["Id"]), title=str(r["Title"]).strip(), location=loc,
                       url=url, apply_url=url, posted=iso(r.get("PostedDate") or ""), description=desc or None, remote=remote))
    return out


def fetch(c: Company) -> List[Job]:
    host, site = split_token(c.token)
    try:
        number = site_number(host, site)
        out: List[Job] = []
        for p in range(MAX_PAGES):
            url = LIST.format(host=host, site=number, limit=PAGE, offset=p * PAGE)
            robots.require(url)
            if p:
                time.sleep(PAUSE_S)
            try:
                data = jget(url)
            except Exception:
                if out:
                    return out      # a partial list beats nothing; the next sweep reads it again
                raise
            rows = parse(data, c.token, c.name)
            out += rows
            if not rows or (p + 1) * PAGE >= int(_block(data).get("TotalJobsCount") or 0):
                break
        return out
    except SourceError:
        raise
    except Exception as e:
        raise SourceError(f"oraclecloud/{c.token}: {e}") from e
