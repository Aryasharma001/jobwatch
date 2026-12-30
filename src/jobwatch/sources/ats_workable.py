"""Workable's documented public jobs list: GET https://www.workable.com/api/accounts/{slug}?details=true (Workable help center,
"public endpoints that return only your published jobs"; no auth). One GET per board, descriptions included."""
from __future__ import annotations

from typing import List
from urllib.parse import quote

from jobwatch.models import Company, Job
from jobwatch.sources import robots
from jobwatch.sources._common import SourceError, SourceInfo, clean, iso, jget

NAME = "workable"
INFO = SourceInfo(NAME, "ats", True, "www.workable.com/api/accounts/{slug}?details=true documented public JSON (GET); "
                                     "browser auto-fill supported")
LIST_URL = "https://www.workable.com/api/accounts/{}?details=true"


def _loc(l: dict) -> str:
    return ", ".join(x for x in (l.get("city"), l.get("region"), l.get("country")) if x)


def parse(data: dict, token: str, company: str) -> List[Job]:
    """The account JSON: {"name", "jobs": [{shortcode, title, locations, telecommuting, published_on, description}]}."""
    data = data if isinstance(data, dict) else {}
    out = []
    for j in data.get("jobs") or []:
        code = j.get("shortcode") if isinstance(j, dict) else None
        if not code or not j.get("title"):
            continue
        locs = [_loc(l) for l in (j.get("locations") or []) if isinstance(l, dict) and not l.get("hidden")]
        loc = "; ".join(dict.fromkeys(x for x in locs if x)) or ", ".join(x for x in (j.get("city"), j.get("state"), j.get("country")) if x)
        remote = bool(j.get("telecommuting"))
        if remote and "remote" not in loc.lower():
            loc = (loc + " (remote)").strip()
        url = f"https://apply.workable.com/{token}/j/{code}/"
        desc = clean(" ".join(str(j.get(k) or "") for k in ("description", "requirements", "benefits")))
        out.append(Job(source=NAME, company=company or str(data.get("name") or "") or token, token=token, id=code,
                       title=j["title"], location=loc, url=url, apply_url=url,
                       posted=iso(j.get("published_on") or j.get("created_at")), description=desc or None, remote=remote))
    return out


parse_widget = parse        # the same JSON as the widget list the lead resolver used before


def board(token: str) -> dict:
    url = LIST_URL.format(quote(token))
    robots.require(url)
    return jget(url)


def fetch(c: Company) -> List[Job]:
    try:
        return parse(board(c.token), c.token, c.name)
    except SourceError:
        raise
    except Exception as e:
        raise SourceError(f"workable/{c.token}: {e}") from e


def description(job: Job) -> str:
    return next((j.description or "" for j in parse(board(job.token), job.token, job.company) if j.id == job.id), "")
