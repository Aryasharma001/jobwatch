"""The jobs the user explicitly sent to the extension (settings key `ext_queue`, a JSON list of job ids), and among them those
the extension fills but never submits (`ext_fill_only`, the same shape)."""
from __future__ import annotations

import builtins
import re
import threading
from typing import Any, Dict, List
from urllib.parse import urlsplit

from ..apply import forms, runner
from ..sources._common import off_limits_site

QUEUE_KEY = "ext_queue"
FILL_ONLY_KEY = "ext_fill_only"
_NEVER_HOSTS = [rx for rx, _why in runner._ALERT_HOSTS if rx.search("linkedin.com")]
_DNS_NAME = re.compile(r"(?=.{1,253}\Z)(?:[a-z0-9-]{1,63}\.)+[a-z]{2,63}")

_lock = threading.Lock()


def host(url: Any) -> str:
    try:
        return re.sub(r"^www\.", "", (urlsplit(str(url or "")).hostname or "").lower())
    except ValueError:
        return ""


def off_limits_url(url: Any) -> str:
    """Display name when `url` points at a site that is never automated (LinkedIn, Indeed, Naukri, ...), else ''."""
    site = off_limits_site(str(url or ""))
    if site:
        return site
    h = host(url)
    return h if h and any(rx.search(h) for rx in _NEVER_HOSTS) else ""


def site_url(url: Any) -> bool:
    """True for an https URL on one plain DNS name. The extension asks for a host permission from it, so a wildcard host
    (`https://*/`), an IP literal, localhost, a port or userinfo would widen what the user grants: those are refused."""
    try:
        parts = urlsplit(str(url or ""))
        hostname = parts.hostname or ""
    except ValueError:
        return False
    if parts.scheme != "https" or parts.netloc.lower() != hostname or hostname == "localhost" or hostname.endswith(".localhost"):
        return False
    return _DNS_NAME.fullmatch(hostname) is not None


def offer_url(job: Dict[str, Any]) -> str:
    """The page the extension opens for `job`."""
    return str(forms.apply_url(job) or job.get("apply_url") or job.get("url") or "")


def off_limits(job: Dict[str, Any]) -> str:
    for u in (job.get("apply_url"), job.get("url")):
        site = off_limits_url(u)
        if site:
            return site
    return ""


def _ids(store, key: str = QUEUE_KEY) -> List[int]:
    raw = store.get_setting(key) or []
    out: List[int] = []
    for x in raw if isinstance(raw, builtins.list) else []:
        try:
            i = int(x)
        except (TypeError, ValueError):
            continue
        if i > 0 and i not in out:
            out.append(i)
    return out


def _mark(store, job_id: int, on: bool) -> None:
    marks = _ids(store, FILL_ONLY_KEY)
    if on and job_id not in marks:
        store.set_setting(FILL_ONLY_KEY, marks + [job_id])
    elif not on and job_id in marks:
        store.set_setting(FILL_ONLY_KEY, [i for i in marks if i != job_id])


def add(store, job_id: int, fill_only: bool = False) -> bool:
    """Queue a job for the extension. False for an unknown job, an off-limits site or a page that is not one plain https site.
    fill_only: the extension fills the job and leaves Submit to the person (a job auto mode would not apply to by itself,
    answered on Needs you); any other add clears that mark."""
    job = store.get_job(int(job_id))
    if not job or off_limits(job) or not site_url(offer_url(job)):
        return False
    with _lock:
        ids = _ids(store)
        if job["id"] not in ids:
            ids.append(job["id"])
            store.set_setting(QUEUE_KEY, ids)
        _mark(store, job["id"], fill_only)
    return True


def remove(store, job_id: int) -> None:
    with _lock:
        ids = _ids(store)
        if int(job_id) in ids:
            store.set_setting(QUEUE_KEY, [i for i in ids if i != int(job_id)])
        _mark(store, int(job_id), False)


def fill_only(store) -> List[int]:
    """The queued jobs the extension must fill and never submit."""
    with _lock:
        return _ids(store, FILL_ONLY_KEY)


def list(store) -> List[int]:  # noqa: A001 (the contract's name)
    with _lock:
        return _ids(store)
