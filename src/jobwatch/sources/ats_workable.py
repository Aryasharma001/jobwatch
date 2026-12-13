"""Workable public job-board API used by apply.workable.com career pages (no auth)."""
from __future__ import annotations

from typing import List

from jobwatch.models import Company, Job
from jobwatch.sources._common import SourceError, SourceInfo, clean, iso, jget, jpost

NAME = "workable"
INFO = SourceInfo(NAME, "ats", True, "apply.workable.com/api/v3 public job list (POST, no auth); browser auto-fill supported")
_BODY = {"query": "", "location": [], "department": [], "worktype": [], "remote": []}


def _loc(l: dict) -> str:
    return ", ".join(x for x in (l.get("city"), l.get("region"), l.get("country")) if x)


def parse(data: dict, token: str, company: str) -> List[Job]:
    out = []
    for j in (data or {}).get("results", []):
        code = j.get("shortcode")
        if not code or not j.get("title") or j.get("isInternal") or j.get("state") not in (None, "published"):
            continue
        locs = [x for x in (_loc(l) for l in (j.get("locations") or [j.get("location") or {}])) if x]
        loc = "; ".join(dict.fromkeys(locs))
        remote = bool(j.get("remote")) or j.get("workplace") == "remote"
        if remote and "remote" not in loc.lower():
            loc = (loc + " (remote)").strip()
        url = f"https://apply.workable.com/{token}/j/{code}/"
        out.append(Job(source=NAME, company=company, token=token, id=code, title=j["title"], location=loc, url=url, apply_url=url,
                       posted=iso(j.get("published")), remote=remote))
    return out


def parse_widget(data: dict, token: str, company: str) -> List[Job]:
    """The GET-only widget list (`/api/v1/widget/accounts/{token}`, 404 when the account does not exist); same Job ids/urls as parse()."""
    out = []
    for j in (data or {}).get("jobs", []):
        code = j.get("shortcode")
        if not code or not j.get("title"):
            continue
        locs = [_loc(l) for l in (j.get("locations") or []) if isinstance(l, dict) and not l.get("hidden")]
        loc = "; ".join(dict.fromkeys(x for x in locs if x)) or ", ".join(x for x in (j.get("city"), j.get("state"), j.get("country")) if x)
        remote = bool(j.get("telecommuting"))
        if remote and "remote" not in loc.lower():
            loc = (loc + " (remote)").strip()
        url = f"https://apply.workable.com/{token}/j/{code}/"
        out.append(Job(source=NAME, company=company or (data or {}).get("name") or token, token=token, id=code, title=j["title"],
                       location=loc, url=url, apply_url=url, posted=iso(j.get("published_on") or j.get("created_at")), remote=remote))
    return out


def fetch(c: Company) -> List[Job]:
    out, body = [], dict(_BODY)
    for _ in range(20):   # 20 pages x 10-20 postings is far above any board
        try:
            d = jpost(f"https://apply.workable.com/api/v3/accounts/{c.token}/jobs", body)
        except Exception as e:
            if out:
                return out
            raise SourceError(f"workable/{c.token}: {e}") from e
        out += parse(d, c.token, c.name)
        nxt = d.get("nextPage")
        if not nxt or not d.get("results"):
            break
        body = dict(_BODY, token=nxt)
    return out


def description(job: Job) -> str:
    d = jget(f"https://apply.workable.com/api/v2/accounts/{job.token}/jobs/{job.id}")
    return clean(" ".join(str(d.get(k) or "") for k in ("description", "requirements", "benefits")))
