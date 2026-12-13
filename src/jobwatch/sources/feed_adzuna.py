"""Adzuna jobs API for India (https://api.adzuna.com/v1/api/jobs/in/search/{page}). Needs the user's own free developer key
(settings `adzuna_app_id` + `adzuna_app_key`); without both it is a no-op and makes no request. Terms: credit Adzuna and send users
to the Adzuna `redirect_url` (stored as the job url).

The key travels in the query string, so it must never reach a log, an exception text or a URL shown to the user: every failure is
re-raised as a SourceError built from the HTTP status / exception type only, with the id and key scrubbed, outside the except
block (no exception chain that still holds the URL)."""
from __future__ import annotations

from typing import List, Optional, Tuple
from urllib.parse import quote, quote_plus

from jobwatch import net
from jobwatch.models import Job, Profile
from jobwatch.sources._common import SourceError, SourceInfo, clean, iso, jget, looks_engineering

NAME = "adzuna"
KEYED = True     # fetch(profile, settings) gets the settings dict; skipped by fetch_market_feeds when not configured
INFO = SourceInfo(NAME, "feed", False, "api.adzuna.com India search JSON (optional, needs your free app id + key); source: Adzuna; alert-only")
QUERIES = {"backend": "backend developer", "fullstack": "full stack developer", "frontend": "frontend developer",
           "ml": "machine learning engineer", "data": "data engineer", "devops": "devops engineer", "mobile": "android developer",
           "qa": "sdet", "security": "security engineer", "embedded": "embedded software engineer"}
MAX_QUERIES = 3   # one page of 50 per query: at most 3 requests per sweep, far inside the free tier
URL = ("https://api.adzuna.com/v1/api/jobs/in/search/1?app_id={id}&app_key={key}&results_per_page=50&what={what}"
       "&sort_by=date&max_days_old=14&content-type=application/json")


def keys(settings: Optional[dict]) -> Optional[Tuple[str, str]]:
    """(app_id, app_key) when both are set, else None."""
    s = settings or {}
    app_id, app_key = str(s.get("adzuna_app_id") or "").strip(), str(s.get("adzuna_app_key") or "").strip()
    return (app_id, app_key) if app_id and app_key else None


def configured(settings: Optional[dict]) -> bool:
    return keys(settings) is not None


def _safe_error(e: BaseException, secrets: Tuple[str, str]) -> SourceError:
    if isinstance(e, net.HttpError):
        hint = " (check the Adzuna app id and key in Settings)" if e.status in (401, 403) else ""
        return SourceError(f"adzuna: HTTP {e.status}{hint}")
    msg = f"{type(e).__name__}: {str(e)[:160]}"
    for s in secrets:
        msg = msg.replace(s, "***").replace(quote(s), "***")
    if "app_key" in msg or "app_id" in msg:    # a URL slipped into the text: drop the details entirely
        msg = type(e).__name__
    return SourceError(f"adzuna: {msg}")


def parse(data: dict) -> List[Job]:
    out = []
    for j in (data or {}).get("results", []):
        title = clean(j.get("title"))           # titles carry <strong> search highlights
        if not j.get("id") or not title or not looks_engineering(title):
            continue
        loc = (j.get("location") or {}).get("display_name") or ""
        if "india" not in loc.lower():
            loc = (loc + ", India").lstrip(", ")
        lo, hi = j.get("salary_min"), j.get("salary_max")
        predicted = str(j.get("salary_is_predicted") or "0") == "1"
        url = j.get("redirect_url") or ""
        text = clean(j.get("description"))
        out.append(Job(source=NAME, company=(j.get("company") or {}).get("display_name") or "Adzuna", token=NAME, id=str(j["id"]),
                       title=title, location=loc, url=url, apply_url=url, posted=iso(j.get("created")), description=text or None,
                       remote="remote" in (title + " " + loc).lower(),
                       salary=f"INR {int(lo)}-{int(hi)}" if lo and hi and not predicted else ""))
    return out


def fetch(profile: Profile, settings: Optional[dict] = None) -> List[Job]:
    k = keys(settings)
    if k is None:
        return []
    queries = list(dict.fromkeys(["software engineer"] + [QUERIES[f] for f in profile.families if f in QUERIES]))[:MAX_QUERIES]
    jobs, err = {}, None
    for q in queries:
        failure = None
        try:
            data = jget(URL.format(id=quote(k[0]), key=quote(k[1]), what=quote_plus(q)))
        except Exception as e:      # never re-raise e itself: its text holds the URL with the key
            failure = _safe_error(e, k)
            data = None
        if failure is not None:
            err = failure
            if "HTTP 401" in str(failure) or "HTTP 403" in str(failure):
                break               # a wrong key fails every query the same way
            continue
        for j in parse(data):
            jobs.setdefault(j.id, j)
    if not jobs and err is not None:
        raise err
    return list(jobs.values())
