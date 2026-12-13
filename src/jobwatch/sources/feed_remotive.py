"""Remotive public API (https://remotive.com/api/remote-jobs, no auth). Terms: jobs are delayed 24h, max ~4 requests per day,
credit Remotive and link to the job URL. The free feed is small (about a dozen listings)."""
from __future__ import annotations

import json
import os
import threading
import time
from typing import List

from jobwatch import paths
from jobwatch.models import Job, Profile
from jobwatch.sources._common import SourceInfo, clean, iso, jget, looks_engineering, remote_location

NAME = "remotive"
INFO = SourceInfo(NAME, "feed", False, "remotive.com/api/remote-jobs public JSON (24h delayed, small); source: Remotive; alert-only")


def parse(data: dict) -> List[Job]:
    out = []
    for j in (data or {}).get("jobs", []):
        if not j.get("id") or not j.get("title") or not looks_engineering(j["title"]):
            continue
        out.append(Job(source=NAME, company=j.get("company_name") or "Remotive", token=NAME, id=str(j["id"]), title=j["title"],
                       location=remote_location(j.get("candidate_required_location", "")), url=j.get("url", ""), apply_url=j.get("url", ""),
                       posted=iso(j.get("publication_date")), description=clean(j.get("description", "")) or None, remote=True,
                       salary=j.get("salary") or ""))
    return out


MIN_GAP = 6 * 3600    # seconds between real requests: at most 4 per day, as Remotive asks
_lock = threading.Lock()


def _cache_path():
    return paths.home() / "remotive_cache.json"


def fetch(profile: Profile) -> List[Job]:
    """At most one real request per MIN_GAP (persisted in JOBWATCH_HOME so restarts do not reset it); otherwise the last answer."""
    with _lock:
        p = _cache_path()
        try:
            cached = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            cached = None
        if isinstance(cached, dict) and time.time() - float(cached.get("at") or 0) < MIN_GAP:
            return parse(cached.get("data"))
        try:
            data = jget("https://remotive.com/api/remote-jobs")
        except Exception:
            if isinstance(cached, dict) and cached.get("data"):
                return parse(cached["data"])    # stale beats nothing; the next sweep tries again
            raise
        tmp = p.with_suffix(".tmp")
        try:
            tmp.write_text(json.dumps({"at": time.time(), "data": data}), encoding="utf-8")
            os.replace(tmp, p)
        except OSError:
            pass
        return parse(data)
