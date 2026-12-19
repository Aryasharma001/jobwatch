"""Is the browser extension alive, and what is it doing? Read from what the extension's own requests left in the settings:

  ext_seen_at     epoch seconds of the last authenticated request (ping or next), written at most every 30 s
  ext_beat        {phase, host, job} from the last ping: phase is idle, permission, running or paused
  ext_beat_since  epoch seconds when that beat last changed
  ext_grace_until epoch seconds: after a start of jobwatch the extension has until then to show up before its jobs are rerouted
  ext_routing     False turns routing of automatic jobs to the extension off (default on)
  ext_need_access {host: epoch seconds}: sites the extension parked a job for because it has no access there yet; kept
                  NEED_ACCESS_S, cleared when the extension is seen working on the site

`alive` says whether automatic jobs may be handed to the extension, `health` is the one sentence the pages show."""
from __future__ import annotations

import re
import threading
from typing import Any, Dict, Iterable, Optional

from . import pairing, queue

SEEN_KEY = "ext_seen_at"
BEAT_KEY = "ext_beat"
SINCE_KEY = "ext_beat_since"
GRACE_KEY = "ext_grace_until"
ROUTING_KEY = "ext_routing"
NEED_ACCESS_KEY = "ext_need_access"
PHASES = ("idle", "permission", "running", "paused")
SILENT_S = 300.0       # paired, but nothing heard for this long: its jobs go back to the server runner
WAITING_S = 90.0       # three missed 30 s heartbeats: the pages say "open your browser"
GRACE_S = SILENT_S
STUCK_S = 180.0        # the extension has reported "needs site access" for this long: it is not taking jobs
NEED_ACCESS_S = 24 * 3600.0
NEED_ACCESS_MAX = 100
_JOB = re.compile(r"[0-9]{1,12}")
_need_lock = threading.Lock()


def clean_beat(query: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The validated {phase, host, job} of a ping's query string, {} when it carries none, None when any value is malformed."""
    def one(name: str) -> str:
        v = query.get(name)
        return str(v[0] if isinstance(v, (list, tuple)) and v else (v or ""))

    phase, host, job = one("phase"), one("host"), one("job")
    if not (phase or host or job):
        return {}
    if phase not in PHASES or (host and not queue._DNS_NAME.fullmatch(host)) or (job and not _JOB.fullmatch(job)):
        return None
    return {"phase": phase, "host": host, "job": int(job) if job else 0}


def paired(store) -> bool:
    try:
        return bool((pairing.status(store) or {}).get("paired"))
    except Exception:
        return False


def routing_on(store) -> bool:
    try:
        return store.get_setting(ROUTING_KEY, True) is not False
    except Exception:
        return True


def seen_at(store) -> Optional[float]:
    try:
        return float(store.get_setting(SEEN_KEY))
    except (TypeError, ValueError):
        return None


def alive(store, now: float) -> bool:
    """True when the extension was heard from within SILENT_S, or jobwatch started less than GRACE_S ago."""
    seen = seen_at(store)
    if seen is not None and now - seen <= SILENT_S:
        return True
    try:
        return now < float(store.get_setting(GRACE_KEY))
    except (TypeError, ValueError):
        return False


def stalled(store, now: float) -> str:
    """"paused" or "permission" when the extension, heard from lately, says it is not taking jobs (the person paused it, or it has
    waited for a site access click for STUCK_S), else ""."""
    seen = seen_at(store)
    if seen is None or now - seen > WAITING_S:
        return ""
    beat = store.get_setting(BEAT_KEY)
    phase = str(beat.get("phase") or "") if isinstance(beat, dict) else ""
    if phase == "paused":
        return phase
    if phase == "permission":
        try:
            return phase if now - float(store.get_setting(SINCE_KEY)) >= STUCK_S else ""
        except (TypeError, ValueError):
            return ""
    return ""


def working_job(store, now: float) -> int:
    """The job a fresh beat (within WAITING_S) says the extension is filling or waiting on, else 0."""
    seen = seen_at(store)
    if seen is None or now - seen > WAITING_S:
        return 0
    beat = store.get_setting(BEAT_KEY)
    if not isinstance(beat, dict) or beat.get("phase") not in ("running", "permission"):
        return 0
    try:
        return max(0, int(beat.get("job") or 0))
    except (TypeError, ValueError):
        return 0


def _plain_host(h: Any) -> str:
    if not isinstance(h, str):
        return ""
    h = re.sub(r"^www\.", "", h.strip().lower())
    return h if queue._DNS_NAME.fullmatch(h) else ""


def _need_table(store, now: float) -> Dict[str, float]:
    raw = store.get_setting(NEED_ACCESS_KEY)
    out: Dict[str, float] = {}
    for h, t in (raw.items() if isinstance(raw, dict) else ()):
        try:
            t = float(t)
        except (TypeError, ValueError):
            continue
        if _plain_host(h) == h and now - t <= NEED_ACCESS_S:
            out[h] = t
    return out


def need_access(store, now: float) -> Dict[str, float]:
    """{host: when} of the sites the extension still needs access for, entries older than NEED_ACCESS_S left out."""
    try:
        return _need_table(store, now)
    except Exception:
        return {}


def mark_need_access(store, hosts: Iterable[Any], now: float) -> None:
    with _need_lock:
        table = _need_table(store, now)
        for h in hosts:
            h = _plain_host(h)
            if h:
                table[h] = now
        newest = sorted(table.items(), key=lambda kv: kv[1])[-NEED_ACCESS_MAX:]
        store.set_setting(NEED_ACCESS_KEY, dict(newest))


def clear_need_access(store, host: Any) -> None:
    h = _plain_host(host)
    if not h:
        return
    with _need_lock:
        raw = store.get_setting(NEED_ACCESS_KEY)
        if isinstance(raw, dict) and h in raw:
            store.set_setting(NEED_ACCESS_KEY, {k: v for k, v in raw.items() if k != h})


def mark_grace(store, now: float) -> None:
    store.set_setting(GRACE_KEY, now + GRACE_S)


def queued_ids(store) -> list:
    out = []
    try:
        for x in queue.list(store):
            try:
                out.append(int(x))
            except (TypeError, ValueError):
                continue
    except Exception:
        pass
    return out


def _ago(seconds: float) -> str:
    minutes = max(1, round(seconds / 60))
    if minutes < 120:
        return "%d min ago" % minutes
    hours = round(minutes / 60)
    return "%d h ago" % hours if hours < 48 else "%d days ago" % round(hours / 24)


def health(store, now: float) -> Dict[str, Any]:
    """{"state", "text", "banner"}: banner is True when the person should see the sentence on the Applications, Needs you and
    Dashboard pages (something is waiting on the extension or it needs a click)."""
    if not paired(store):
        return {"state": "unpaired", "text": "Not paired", "banner": False}
    seen = seen_at(store)
    waiting = len(queued_ids(store))
    fresh = seen is not None and now - seen <= WAITING_S
    beat = store.get_setting(BEAT_KEY)
    beat = beat if isinstance(beat, dict) else {}
    phase, host = str(beat.get("phase") or ""), str(beat.get("host") or "")
    if fresh and phase == "permission":
        return {"state": "permission", "banner": True,
                "text": "Extension needs site access for %s: click Allow in its popup or side panel" % (host or "a job site")}
    if fresh and phase == "running":
        return {"state": "filling", "text": "Extension is filling %s" % (host or "a job form"), "banner": True}
    hosts = sorted(need_access(store, now)) if fresh and phase in ("idle", "") else []
    if hosts:
        return {"state": "access", "banner": True,
                "text": "Jobs on %s wait in Needs you for site access: click Allow all job sites (or Allow) in the extension's "
                        "popup and it runs them again" % ", ".join(hosts[:3])}
    if waiting and fresh and phase == "paused":
        return {"state": "paused", "banner": True,
                "text": "The extension is paused: open its popup and clear Pause to start the waiting jobs"}
    if waiting and not fresh:
        return {"state": "waiting", "text": "Waiting for the extension: open your browser", "banner": True}
    if seen is None:
        return {"state": "unseen", "text": "The extension has not been seen yet", "banner": False}
    if not fresh:
        return {"state": "quiet", "text": "Extension last seen %s" % _ago(now - seen), "banner": False}
    return {"state": "ok", "text": "Extension connected", "banner": False}
