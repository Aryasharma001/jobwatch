"""Signed-in sites (docs/SESSIONS.md, binding): which site a job is on, the owner's choice for each site and the one
notification per site that asks the owner to sign in there once.

* SITES: the known boards. Any other site is "host:" + its host: a tenant of a shared host (the runner's HOSTING_SUFFIXES, such
  as careers-americas.icims.com or acme.wd5.myworkdayjobs.com) is one site each, anything else its registrable domain. Never a
  vendor jobwatch fills (runner.VENDOR_DOMAINS, the assist-only vendors included), never http, a port, user names, an IP
  literal, localhost or a private name, and never a look-alike of a known board (only its own hosts count).
* Settings key `session:<key>` (a JSON dict, DEFAULTS; state "off" until the owner accepts). The keys of `host:` sites ever
  written are kept in SITES_KEY so rows() lists them. LinkedIn keeps its own settings (apply.linkedin): its state ("on" exactly
  while LinkedIn applying is on), daily cap and pause are read and written there.
* pending(store) is what the notification is about (engine.session_alerts raises it, ask_due and mark_asked keep it to one per
  site), rows(store) feeds the Settings section and /api/status (no paths, cookies or answers in them).

Nothing here opens a browser or makes a request; sessionlane.py does the work in the owner's signed-in window.
"""
from __future__ import annotations

import dataclasses
import hashlib
import re
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Mapping, NamedTuple, Optional, Tuple
from urllib.parse import urlsplit, urlunsplit

from . import notify, paths
from .apply import forms, runner
from .apply import linkedin as _li
from .ext import queue as _ext_queue
from .sources._common import off_limits_site

PAUSE_S = 6 * 3600
ASK_AGAIN_S = 24 * 3600          # a site turned off, or whose dismissal was undone, is asked again this long after
CAP_LIMITS = (0, 50)
BOARD_CAP, HOST_CAP = 20, 10
STATES = ("off", "asked", "on", "dismissed")
SETTING_PREFIX = "session:"
SITES_KEY = "session_sites"      # settings: the `host:` keys that have a settings dict
FAMILIES_KEY = "session_families_asked"     # settings: {vendor: when its tenants were first asked about together}
INVITED_KEY = "session_invited"             # settings: when the boards' one invitation pass ran (the first one in Auto mode)
SITES_MAX = 500
SEARCH_RUNS_KEEP = 8
SITE_SOURCE = "site"             # Job.source of a job stored from a link to a `host:` site
PENDING_SCAN = 2000              # waiting jobs pending() reads at most
HOST_ASK_MIN = 3                 # a `host:` site nobody turned on asks only once this many jobs wait there
LINK = "/settings#sessions"
# The broad job feeds (sources.FEEDS) and Hacker News: their postings link out to the employer, they are never a site to sign in to.
FEED_HOSTS = ("news.ycombinator.com", "hn.algolia.com", "remoteok.com", "weworkremotely.com", "himalayas.app", "jobicy.com",
              "workingnomads.com", "remotive.com", "arbeitnow.com")
# A bot wall jobwatch never works around (runner._ALERT_HOSTS): no site to sign in to.
WALLED_HOSTS = ("smartrecruiters.com",)
# Sources whose posting page is a public careers page that sends the application to another site: only an apply address on
# one of these hosts names a site (until it is known the job is on no site: alert only).
APPLIES_ELSEWHERE = {"atlassian": ("icims.com",)}
# Tenants of one vendor (one `host:` site each) are asked about together: one notification line per vendor.
TENANT_FAMILIES = (("myworkdayjobs.com", "Workday"), ("myworkdaysite.com", "Workday"), ("icims.com", "iCIMS"),
                   ("taleo.net", "Taleo"), ("successfactors.com", "SuccessFactors"), ("successfactors.eu", "SuccessFactors"))
PLACEHOLDER = "{label} job"      # the title of a job stored from a pasted link until its page is read
SIGNED_OUT_NOTE = ("jobwatch's {label} window is not signed in. Sign in to {label} in jobwatch's window (Settings, Signed-in "
                   "sites, Sign in, then I'm signed in): jobwatch then applies to this job again by itself. jobwatch never types "
                   "or stores your password.")
SIGN_IN_HINT = "You can sign in to {label} once under Settings, Signed-in sites, and jobwatch then applies there for you."
STATE_TEXT = {"off": "Off: jobwatch only alerts you about jobs there",
              "asked": "Asked: sign in there to let jobwatch apply",
              "on": "On: jobwatch applies in its own window, where you signed in",
              "dismissed": "Not this site: jobwatch only alerts you about jobs there"}
SIGNED_OUT_TEXT = "On, but jobwatch's window is signed out: sign in there again"
HANDOVER_TEXT = "Fills, you submit (the first automatic try was not confirmed)"     # siteflows.probe_state "handover"
STUCK_TEXT = "jobwatch's {label} window stopped answering; restart jobwatch to free it"    # sessionlane.status_rows


class Site(NamedTuple):
    key: str
    label: str
    hosts: Tuple[str, ...]       # registrable domains; a subdomain of one belongs to the site
    sign_in_url: str
    home_url: str
    search: bool                 # a search adapter exists (apply/sitesearch.py)
    cap_default: int
    terms_note: str


def _terms(label: str) -> str:
    return f"{label}'s terms restrict automated use, so {label} may limit your account; you carry that risk by accepting."


# In the order of sources._common.OFF_LIMITS. The addresses were not opened in testing (no real site is): the owner signs in there.
SITES: Dict[str, Site] = {s.key: s for s in (
    Site("linkedin", "LinkedIn", ("linkedin.com",), _li.SIGN_IN_URL, "https://www.linkedin.com/jobs/", True, _li.CAP_DEFAULT,
         _terms("LinkedIn")),
    Site("indeed", "Indeed", ("indeed.com",), "https://secure.indeed.com/account/login", "https://www.indeed.com/", True,
         BOARD_CAP, _terms("Indeed")),
    Site("naukri", "Naukri", ("naukri.com",), "https://www.naukri.com/nlogin/login", "https://www.naukri.com/", True, BOARD_CAP,
         _terms("Naukri")),
    Site("glassdoor", "Glassdoor", ("glassdoor.com", "glassdoor.co.in"), "https://www.glassdoor.com/profile/login_input.htm",
         "https://www.glassdoor.com/", True, BOARD_CAP, _terms("Glassdoor")),
    Site("instahyre", "Instahyre", ("instahyre.com",), "https://www.instahyre.com/login/", "https://www.instahyre.com/", True,
         BOARD_CAP, _terms("Instahyre")),
    Site("wellfound", "Wellfound", ("wellfound.com", "angel.co"), "https://wellfound.com/login", "https://wellfound.com/", True,
         BOARD_CAP, _terms("Wellfound")),
    Site("cutshort", "Cutshort", ("cutshort.io",), "https://cutshort.io/", "https://cutshort.io/", True, BOARD_CAP,
         _terms("Cutshort")),
)}
_BRANDS = {s.label: s.key for s in SITES.values()}
DEFAULTS: Dict[str, Any] = {"state": "off", "signed_in_at": "", "signed_out_at": "", "paused_until": 0.0, "cap": None,
                            "asked_at": "", "last_search_at": ""}
_TEXT_FIELDS = ("signed_in_at", "signed_out_at", "asked_at", "last_search_at")
_PRIVATE_TLDS = frozenset(("local", "localhost", "localdomain", "internal", "intranet", "corp", "home", "lan", "test", "invalid",
                           "arpa"))
_HOST_KEY_RE = re.compile(r"host:(?=.{1,253}\Z)(?:[a-z0-9-]{1,63}\.)+[a-z]{2,63}")
_HOSTISH_RE = re.compile(r"(?:[a-z0-9-]+\.)+[a-z]{2,63}(?:[/?#]|$)", re.I)
_lock = threading.RLock()
_seen_address: Dict[str, str] = {}       # site -> the address of a job that waits there (pending()), for its sign-in window


# ------------------------------------------------------------------------------------------------------------ which site
def _field(job: Any, name: str) -> Any:
    return job.get(name) if isinstance(job, Mapping) else getattr(job, name, None)


_BAD_CHARS_RE = re.compile(r"[\\\x00-\x1f\x7f]")


def _bad_chars(s: str) -> bool:
    return _BAD_CHARS_RE.search(s) is not None


def _host(url: Any) -> str:
    try:
        return (urlsplit(str(url or "").strip()).hostname or "").lower().rstrip(".")
    except ValueError:
        return ""


def _filled_vendor(host: str) -> bool:
    return bool(host) and any(host == d or host.endswith("." + d) for ds in runner.VENDOR_DOMAINS.values() for d in ds)


def _feed_host(host: str) -> bool:
    return any(host == d or host.endswith("." + d) for d in FEED_HOSTS + WALLED_HOSTS)


def _feed_sources() -> frozenset:
    try:
        from . import sources as registry
        return frozenset(registry.FEEDS)
    except Exception:
        return frozenset()


def site_key(url: Any) -> str:
    """The site an address belongs to: a SITES key, "host:<host>" or "" (not https on one public DNS name, a vendor jobwatch
    fills, a job feed (FEED_HOSTS), a bot wall (WALLED_HOSTS), a look-alike of a known board)."""
    s = str(url or "").strip()
    return _host_site(_host(s)) if _plain_https(s) else ""


def _plain_https(s: str) -> bool:
    return bool(s) and not _bad_chars(s) and _ext_queue.site_url(s)


def _host_site(host: str) -> str:
    """site_key of an address on `host` that is https on one plain DNS name."""
    if not host or host.rsplit(".", 1)[-1] in _PRIVATE_TLDS or _filled_vendor(host) or _feed_host(host):
        return ""
    brand = off_limits_site(host)
    if brand:
        site = SITES.get(_BRANDS.get(brand, ""))
        return site.key if site is not None and any(host == h or host.endswith("." + h) for h in site.hosts) else ""
    return "host:" + runner._registrable(host)


def site_for_job(job: Any) -> str:
    """The site a stored job is applied to on: the apply address, then the posting address; "" when the job's vendor (or the
    vendor its address is on) has a form filler, the job came from a broad job feed (sources.FEEDS: its posting links out to
    the employer, whose link the owner may paste as a lead), or neither address names a site. A source of APPLIES_ELSEWHERE
    (a careers page that sends the application to another site): only its apply address on that site's hosts counts."""
    return _site_of(job)[0]


def address(job: Any) -> str:
    """The address of the job that site_for_job read its site from ("" when none)."""
    return _site_of(job)[1]


def _site_of(job: Any, hosts: Optional[Dict[str, Tuple[bool, str]]] = None) -> Tuple[str, str]:
    """(site_for_job, address) in one pass. `hosts`: one caller's {host: (_filled_vendor, _host_site)}, shared by the jobs of
    its loop."""
    source = str(_field(job, "source") or "")
    if source in forms.APPLY_SOURCES or source in _feed_sources():
        return "", ""
    if source in APPLIES_ELSEWHERE:
        u = str(_field(job, "apply_url") or "")
        host = _host(u)
        ok = any(host == d or host.endswith("." + d) for d in APPLIES_ELSEWHERE[source])
        key = site_key(u) if ok and not _filled_vendor(host) else ""
        return key, u.strip() if key else ""
    for u in (_field(job, "apply_url"), _field(job, "url")):
        if not u:
            continue
        host = _host(u)
        if hosts is not None and host not in hosts:
            hosts[host] = (_filled_vendor(host), _host_site(host))
        filled, site = hosts[host] if hosts is not None else (_filled_vendor(host), None)
        if filled:
            return "", ""
        s = str(u).strip()
        if not _plain_https(s):
            continue
        key = _host_site(host) if site is None else site
        if key:
            return key, s
    return "", ""


def valid_key(key: Any) -> bool:
    return isinstance(key, str) and (key in SITES or bool(_HOST_KEY_RE.fullmatch(key)))


def label_of(key: str) -> str:
    site = SITES.get(str(key or ""))
    if site is not None:
        return site.label
    return str(key)[5:] if str(key or "").startswith("host:") else str(key or "")


def terms_note(key: str) -> str:
    site = SITES.get(key)
    return site.terms_note if site is not None else ""


def cap_default(key: str) -> int:
    site = SITES.get(key)
    return site.cap_default if site is not None else HOST_CAP


def placeholder_title(key: str) -> str:
    return PLACEHOLDER.format(label=label_of(key))


def placeholder(job: Any) -> bool:
    """A job stored from a pasted link whose own page was never read (its title is still PLACEHOLDER)."""
    key = site_for_job(job)
    return bool(key) and str(_field(job, "title") or "") == placeholder_title(key)


def signed_out_note(key: str) -> str:
    """The note of a job parked because the site's window is signed out; a Workday or iCIMS tenant asks the owner to sign in or
    create that employer's account (siteflows.TENANT_SIGNIN_NOTE, the words its site flow parks such a job with)."""
    if key == _li.SOURCE:
        return _li.SIGNED_OUT_NOTE
    host = str(key)[5:] if str(key).startswith("host:") else ""
    if host.endswith((".myworkdayjobs.com", ".myworkdaysite.com", ".icims.com")) or host == "icims.com":
        try:
            from .apply import siteflows
            return siteflows.TENANT_SIGNIN_NOTE.format(host=host)
        except ImportError:
            pass
    return SIGNED_OUT_NOTE.format(label=label_of(key))


def job_link(lead: Any, key: str) -> str:
    """A pasted lead -> the canonical https address of one page on `key`'s site (no fragment), "" when it is not one."""
    s = str(lead or "").strip().split()[0] if str(lead or "").strip() else ""
    if not s or _bad_chars(s):
        return ""
    if not re.match(r"[a-z][a-z0-9+.-]*://", s, re.I):
        if not _HOSTISH_RE.match(s):
            return ""
        s = "https://" + s
    if site_key(s) != key:
        return ""
    try:
        parts = urlsplit(s)
    except ValueError:
        return ""
    if parts.path in ("", "/") and not parts.query:
        return ""
    return urlunsplit(("https", parts.hostname or "", parts.path, parts.query, ""))


def link_job(key: str, url: str, *, title: str = "", company: str = "", location: str = ""):
    """The Job stored for one address on `key`'s site: the address itself identifies it; without a title it carries
    PLACEHOLDER until its page is read. No placeholder company: a shared one would put such jobs in one company cooldown."""
    from .models import Job
    return Job(source=key if key in SITES else SITE_SOURCE, company=company, token=key,
               id=hashlib.sha1(url.encode("utf-8")).hexdigest()[:16], title=title or placeholder_title(key),
               location=location, url=url, apply_url="")


# ------------------------------------------------------------------------------------------------------- the settings
def _now_iso() -> str:
    return datetime.now().isoformat(timespec="microseconds")


def _read(store, key: str) -> dict:
    try:
        raw = store.get_setting(SETTING_PREFIX + key, {})
    except Exception:
        raw = {}
    return dict(raw) if isinstance(raw, dict) else {}


def _int_cap(value: Any) -> Optional[int]:
    lo, hi = CAP_LIMITS
    try:
        if isinstance(value, bool):
            return None
        n = int(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return n if lo <= n <= hi and float(value) == n else None


def get(store, key: str) -> Dict[str, Any]:
    """The site's settings dict (DEFAULTS filled in, values checked). LinkedIn's state, cap and pause come from its own settings."""
    d = dict(DEFAULTS, cap=cap_default(key))
    raw = _read(store, key) if valid_key(key) else {}
    if raw.get("state") in STATES:
        d["state"] = raw["state"]
    for f in _TEXT_FIELDS:
        if isinstance(raw.get(f), str):
            d[f] = raw[f]
    try:
        d["paused_until"] = float(raw.get("paused_until") or 0)
    except (TypeError, ValueError):
        pass
    cap = _int_cap(raw.get("cap"))
    if cap is not None:
        d["cap"] = cap
    if key == _li.SOURCE:
        on = _li.enabled(store)
        d["state"] = "on" if on else ("off" if d["state"] == "on" else d["state"])
        d["cap"], d["paused_until"] = _li.max_per_day(store), _li.paused_until(store)
    return d


def _remember(store, key: str) -> None:
    try:
        keys = store.get_setting(SITES_KEY, []) or []
        keys = [k for k in keys if valid_key(k)] if isinstance(keys, list) else []
        if key not in keys:
            store.set_setting(SITES_KEY, (keys + [key])[-SITES_MAX:])
    except Exception:
        pass


def _known(store) -> List[str]:
    try:
        keys = store.get_setting(SITES_KEY, []) or []
    except Exception:
        keys = []
    return [k for k in (keys if isinstance(keys, list) else []) if valid_key(k) and k not in SITES]


def _update(store, key: str, **changes: Any) -> Dict[str, Any]:
    if not valid_key(key):
        raise ValueError("That is not a site jobwatch knows.")
    with _lock:
        raw = _read(store, key)
        raw.update(changes)
        store.set_setting(SETTING_PREFIX + key, raw)
        if key not in SITES:
            _remember(store, key)
    return get(store, key)


def _stop_site(store, key: str) -> None:
    """The site is no longer on: its waiting jobs are SKIPPED at once (a running one stops before Submit by itself)."""
    try:
        if key == _li.SOURCE:
            if _li.enabled(store):
                _li.save_settings(store, linkedin_apply="0")
            from . import linkedinlane
            linkedinlane.LANE.skip_waiting()
        else:
            from . import sessionlane
            sessionlane.LANES.skip_waiting(key)
    except Exception:
        pass


def accept(store, key: str) -> Dict[str, Any]:
    """The owner chose "Sign in and let jobwatch apply": the site is on (LinkedIn: LinkedIn applying is switched on), and the
    site's next automatic application is its probe again (siteflows.probe_reset; every site is "due" until one is confirmed)."""
    if key == _li.SOURCE:
        _li.save_settings(store, linkedin_apply="1")
    d = _update(store, key, state="on")
    try:
        from .apply import siteflows
        siteflows.probe_reset(store, key)
    except Exception:
        pass
    return d


def dismiss(store, key: str) -> Dict[str, Any]:
    """"Not this site": jobs there stay alert only and the site is never asked about again (until turn_off undoes it)."""
    d = _update(store, key, state="dismissed")
    _stop_site(store, key)
    return d


def turn_off(store, key: str) -> Dict[str, Any]:
    """Off again (also the undo of a dismissal): waiting jobs are SKIPPED, and the site is asked again only ASK_AGAIN_S later."""
    d = _update(store, key, state="off", asked_at=_now_iso())
    _stop_site(store, key)
    return d


def mark_signed_in(store, key: str) -> Dict[str, Any]:
    return _update(store, key, signed_in_at=_now_iso())


def mark_signed_out(store, key: str) -> Dict[str, Any]:
    """Found signed out; a site already signed out keeps the time it was first found so (it is asked once per sign-out)."""
    d = get(store, key)
    return d if _out(d) else _update(store, key, signed_out_at=_now_iso())


def mark_asked(store, key: str) -> Dict[str, Any]:
    """The notification went out: an "off" site becomes "asked"; an "on" one stays on."""
    d = get(store, key)
    return _update(store, key, asked_at=_now_iso(), **({"state": "asked"} if d["state"] == "off" else {}))


def mark_searched(store, key: str) -> Dict[str, Any]:
    """A search run started: last_search_at, and its time in `search_runs` (the latest SEARCH_RUNS_KEEP, for searches_today)."""
    with _lock:
        at = _now_iso()
        return _update(store, key, last_search_at=at, search_runs=(search_runs(store, key) + [at])[-SEARCH_RUNS_KEEP:])


def search_runs(store, key: str) -> List[str]:
    """The start times (ISO, local) of the site's latest search runs, oldest first."""
    raw = _read(store, key).get("search_runs") if valid_key(key) else None
    return [s for s in raw if isinstance(s, str)][-SEARCH_RUNS_KEEP:] if isinstance(raw, list) else []


def searches_today(store, key: str, now: Optional[float] = None) -> int:
    """Search runs of the site that started today (local date)."""
    day = datetime.fromtimestamp(time.time() if now is None else float(now)).strftime("%Y-%m-%d")
    return sum(1 for s in search_runs(store, key) if s[:10] == day)


def last_search_age_s(store, key: str, now: Optional[float] = None) -> float:
    """Seconds since the site's last search run started (inf when it never ran)."""
    at = get(store, key)["last_search_at"]
    return _age_s(at, now) if at else float("inf")


def pause(store, key: str, now: float) -> float:
    """A security check showed: the site's lane holds for PAUSE_S. -> the time it ends."""
    if key == _li.SOURCE:
        return _li.pause(store, now)
    until = float(now) + PAUSE_S
    try:
        _update(store, key, paused_until=until)
    except Exception:
        pass
    return until


def paused(store, key: str, now: Optional[float] = None) -> bool:
    return get(store, key)["paused_until"] > (time.time() if now is None else float(now))


def cap(store, key: str) -> int:
    return int(get(store, key)["cap"])


def set_cap(store, key: str, value: Any) -> int:
    """Save the site's daily cap; raises ValueError with a plain sentence (nothing is saved)."""
    lo, hi = CAP_LIMITS
    try:
        f = float(str(value).strip())
        if f != int(f):
            raise ValueError
        n = int(f)
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f"{label_of(key)} applications per day must be a whole number.") from None
    if not lo <= n <= hi:
        raise ValueError(f"{label_of(key)} applications per day must be between {lo} and {hi}.")
    if key == _li.SOURCE:
        _li.save_settings(store, linkedin_max_per_day=str(n))
    else:
        _update(store, key, cap=n)
    return cap(store, key)


def is_on(store, key: str) -> bool:
    return valid_key(key) and get(store, key)["state"] == "on"


def _out(d: Mapping[str, Any]) -> bool:
    return bool(d.get("signed_out_at")) and str(d["signed_out_at"]) >= str(d.get("signed_in_at") or "")


def is_signed_out(store, key: str) -> bool:
    """jobwatch's window of the site was found signed out after it was last found signed in."""
    return _out(get(store, key))


def on_keys(store) -> List[str]:
    return [k for k in list(SITES) + _known(store) if get(store, k)["state"] == "on"]


def states(store) -> Dict[str, str]:
    """{site: state} of the known boards and of every `host:` site with settings (sites.site_levels takes it)."""
    return {k: get(store, k)["state"] for k in list(SITES) + _known(store)}


def profile_dir(key: str) -> Path:
    """jobwatch's own browser profile for the site: <JOBWATCH_HOME>/site-browsers/<safe name>; LinkedIn keeps its own."""
    if key == _li.SOURCE:
        return paths.linkedin_profile_dir()
    if not valid_key(key):
        raise ValueError("That is not a site jobwatch knows.")
    safe = re.sub(r"[^a-z0-9.-]+", "_", key.lower()).strip("._-")
    if len(safe) > 80:
        safe = safe[:60] + "-" + hashlib.sha1(key.encode("utf-8")).hexdigest()[:12]
    return paths.site_profile_dir(safe)


def sign_in_address(store, key: str, url: str = "") -> str:
    """Where the sign-in window opens: a known board's sign-in page; for a `host:` site `url` or the address of a job that waits
    there, else the site's own front page."""
    site = SITES.get(key)
    if site is not None:
        return site.sign_in_url
    for u in (url, _seen_address.get(key, "")):
        if u and site_key(u) == key:
            return str(u)
    try:
        for r in store.latest_applications():
            if site_for_job(r) == key:
                return address(r)
    except Exception:
        pass
    return "https://%s/" % key[5:]


def home_address(store, key: str, url: str = "") -> str:
    """The page check_signed_in reads: a known board's home address, else the sign-in window's address."""
    site = SITES.get(key)
    return site.home_url if site is not None else sign_in_address(store, key, url)


def wide(profile):
    """The profile with every fit tier in scope (auto_scope "all"): the owner's own location, level and role filters, exclude
    words and posting-age limit still hold (engine.auto_fit_block, guards.recheck)."""
    try:
        return dataclasses.replace(profile, auto_scope="all")
    except TypeError:
        import copy
        p = copy.copy(profile)
        p.auto_scope = "all"
        return p


# -------------------------------------------------------------------------------------------------- applications today
FILLED_OR_SENT = ("FILLED", "SUBMITTED", "UNCONFIRMED")


def _today_counts(store, only: Optional[str] = None) -> Dict[str, int]:
    """{site: jobs with a row today that the site's daily cap counts}: every form jobwatch filled or sent there (FILLED,
    SUBMITTED, UNCONFIRMED; in Auto mode too, so a site that fills for you, such as one handed over by its probe, fills at
    most its cap a day), on counts.cap_count's cap day, practice rule (practice fills never count) and press rule (a Submit
    marker whose press sent nothing never counts)."""
    from . import counts
    statuses = FILLED_OR_SENT
    since = counts._iso(counts.cap_day(store))
    out: Dict[str, int] = {}
    for r in store.latest_applications():
        if str(r.get("time") or "") < since:
            continue
        key = site_for_job(r)
        if not key or (only is not None and key != only):
            continue
        if counts._counts(list(reversed(store.application_history(int(r["job_id"]), 500))), statuses, since):
            out[key] = out.get(key, 0) + 1
    return out


def today(store, key: str) -> int:
    """The forms jobwatch filled or sent on the site this cap day (_today_counts; LinkedIn: linkedinlane.linkedin_today, its
    applications counted like counts.cap_count). 0 when it cannot be counted (the global daily cap still holds then: it fails
    closed)."""
    try:
        if key == _li.SOURCE:
            from . import linkedinlane
            return linkedinlane.linkedin_today(store)
        return _today_counts(store, key).get(key, 0)
    except Exception:
        return 0


# --------------------------------------------------------------------------------------------- the notification
def job_sources() -> List[str]:
    """The sources a job of a signed-in site can come from: every source without a form filler (the engine's sources and the
    registry's ATS and feed modules), the known boards and SITE_SOURCE."""
    names = set(SITES) | {SITE_SOURCE}
    try:
        from . import engine
        from . import sources as registry
        names |= set(engine.sources().list_sources() or {}) | set(registry.ATS) | set(registry.FEEDS)
    except Exception:
        pass
    return sorted(names - set(forms.APPLY_SOURCES))


def pending(store, asked: bool = False, every: bool = False) -> List[Dict[str, Any]]:
    """[{"key", "label", "jobs", "sign_in_url", "terms_note"}] of the sites with at least one waiting job (stored, never tried
    or parked because jobwatch's window there was signed out, in every fit tier but passing the owner's own filters and not of
    a company the owner is not interested in) whose state is "off", or "on" and signed out; `asked`: also "asked" sites (the
    notification card keeps showing them once the notification went out). A `host:` site that is not on asks only with at
    least HOST_ASK_MIN waiting jobs (`every`: all of them, for the Settings rows). Nothing while applying is off. The known
    boards first, then most waiting jobs. Never raises."""
    from . import engine
    try:
        profile = engine.load_profile() if engine.profile_exists() else engine.Profile()
        if engine.auto_mode(profile) == "off":
            return []
        rows = store.apply_candidates(job_sources(), PENDING_SCAN, **engine._scope_args(wide(profile)))
        rows += pasted_waiting(store)
        try:
            suppressed = set(store.suppressed_companies())     # engine._Pacer's "suppressed" rule, without its other reads
        except Exception:
            suppressed = set()
        parked = [r for r in store.latest_applications() if r.get("status") == "NEEDS_HUMAN"
                  and r.get("state") not in ("dismissed", "applied_manually")]
    except Exception:
        return []
    found: Dict[str, List[str]] = {}
    hosts: Dict[str, Tuple[bool, str]] = {}
    for r in rows:
        if engine.excluded_word(profile, r.get("title")) or (suppressed and engine._norm_words(r.get("company")) in suppressed):
            continue
        key, where = _site_of(r, hosts)
        if key and (key != _li.SOURCE or r.get("source") == _li.SOURCE):
            found.setdefault(key, []).append(where)
    for r in parked:
        key, where = _site_of(r, hosts)
        if key and str(r.get("note") or "") == signed_out_note(key):
            found.setdefault(key, []).append(where)
    out = []
    for key, urls in found.items():
        d = get(store, key)
        if d["state"] == "on" and not _out(d):
            continue
        if d["state"] == "dismissed" or (d["state"] == "asked" and not asked):
            continue
        if d["state"] != "on" and key not in SITES and len(urls) < HOST_ASK_MIN and not every:
            continue
        _seen_address[key] = urls[0]
        out.append({"key": key, "label": label_of(key), "jobs": len(urls),
                    "sign_in_url": SITES[key].sign_in_url if key in SITES else urls[0], "terms_note": terms_note(key)})
    return sorted(out, key=lambda p: (p["key"] not in SITES, -p["jobs"], p["label"].lower()))


def pasted_waiting(store, limit: int = PENDING_SCAN, keys=None, retries: bool = False) -> List[Dict[str, Any]]:
    """Jobs stored from a pasted link to a known board (not LinkedIn, whose links carry a title) whose page was never read
    (placeholder) and that were never tried: they wait for that board like any other job, although their title is no fit yet.
    `keys`: only those boards; `retries`: also the ones whose run ended ERROR or NO_BROWSER before their page was read (the
    caller applies the retry rules)."""
    out: List[Dict[str, Any]] = []
    again = ("ERROR", "NO_BROWSER") if retries else ()
    for key in SITES:
        if key == _li.SOURCE or (keys is not None and key not in keys):
            continue
        for r in store.list_jobs(tiers=["excluded"], source=key, limit=limit):
            if (not r.get("app_status") or r.get("app_status") in again) \
                    and r.get("state") not in ("dismissed", "applied_manually") and placeholder(r):
                out.append(r)
    return out


def _age_s(iso: str, now: Optional[float]) -> float:
    try:
        return (time.time() if now is None else float(now)) - datetime.fromisoformat(str(iso)).timestamp()
    except (TypeError, ValueError, OverflowError, OSError):
        return float("inf")


def ask_due(store, key: str, now: Optional[float] = None) -> bool:
    """May the site's notification go out now: an "off" site never asked, or asked (turned off, a dismissal undone) at least
    ASK_AGAIN_S ago; an "on" site signed out since it was last asked. Never "asked" or "dismissed" sites."""
    d = get(store, key)
    if d["state"] == "off":
        return not d["asked_at"] or _age_s(d["asked_at"], now) >= ASK_AGAIN_S
    if d["state"] == "on":
        return _out(d) and (not d["asked_at"] or d["asked_at"] < d["signed_out_at"])
    return False


def sign_in_hint(key: str) -> str:
    """siteflows.sign_in_hint: HOST_OPENS_NOTE for a `host:` site that is no Workday or iCIMS tenant (nobody knows whether it
    asks for a sign-in), "" for the boards and those tenants (and when it cannot be told)."""
    try:
        from .apply import siteflows
        return str(siteflows.sign_in_hint(key) or "")
    except Exception:
        return ""


def host_line(label: str, n: int) -> str:
    """What a site with a sign_in_hint says instead of asking for a sign-in (its alert, its card line, its Settings row)."""
    return ("jobwatch applies to %d %s on %s in its own window; sign in there if it asks you to."
            % (n, "job" if n == 1 else "jobs", label))


def alert_title(key: str, again: bool = False) -> str:
    label = label_of(key)
    return f"Let jobwatch apply on {label}" if sign_in_hint(key) and not again else f"Sign in to {label}"


def alert_text(key: str, jobs: int, again: bool = False) -> str:
    label, n = label_of(key), max(0, int(jobs))
    if sign_in_hint(key) and not again:
        return " ".join(p for p in (host_line(label, n), terms_note(key)) if p)
    waits = f"1 job waits on {label}." if n == 1 else f"{n} jobs wait on {label}."
    lead = f"jobwatch's {label} window is not signed in any more." if again else ""
    tail = f"Sign in there once in jobwatch's {label} window and jobwatch applies to {'it' if n == 1 else 'them'} for you."
    return " ".join(p for p in (lead, waits, tail, terms_note(key)) if p)


def family_of(key: str) -> str:
    """The vendor of a tenant `host:` site (TENANT_FAMILIES: "Workday", "iCIMS", ...), "" for any other site."""
    host = str(key)[5:] if str(key).startswith("host:") else ""
    return next((name for suffix, name in TENANT_FAMILIES if host == suffix or host.endswith("." + suffix)), "")


def family_text(family: str, items) -> str:
    """The one notification line for the tenants of one vendor that wait: `items` [(key, jobs)]."""
    total = sum(max(0, int(n)) for _k, n in items)
    names = ", ".join(label_of(k) for k, _n in items)
    waits = "1 job waits" if total == 1 else f"{total} jobs wait"
    if items and all(sign_in_hint(k) for k, _n in items):
        return (f"{waits} on {family} sites: {names}. jobwatch applies to them in its own window for each (Settings, Signed-in "
                f"sites); sign in there if one asks you to. A {family} site may ask you to create that employer's account "
                "there yourself.")
    return (f"{waits} on {family} sites: {names}. Sign in to each once in jobwatch's own window for it (Settings, Signed-in "
            f"sites) and jobwatch applies to them for you; a {family} site may ask you to create that employer's account "
            "there yourself.")


def alert_family(store, family: str, items) -> dict:
    """One notification for every tenant of one vendor in `items` [(key, jobs)] (each keeps its own row in Settings and on the
    card), then mark_asked for each. A vendor asked about before is not asked again: its new tenants are only marked asked (the
    card and Settings show them). -> the feed entry ({} when none went out)."""
    try:
        told = store.get_setting(FAMILIES_KEY, {}) or {}
        told = told if isinstance(told, dict) else {}
    except Exception:
        told = {}
    entry: dict = {}
    if family not in told:
        entry = notify.notify(f"Sign in to {family} sites", family_text(family, items), True, f"Sign in to {family} sites.",
                              link=LINK, kind="session")
        try:
            store.set_setting(FAMILIES_KEY, dict(told, **{family: _now_iso()}))
        except Exception:
            pass
    for key, jobs in items:
        try:
            mark_asked(store, key)
            store.log_event("info", f"asked you to sign in to {label_of(key)} ({family}): {int(jobs)} job(s) wait there")
        except Exception:
            pass
    return entry


def invite_due(store, key: str) -> bool:
    """A known board jobwatch can search, never asked about, off, and the invitation pass has not run yet (INVITED_KEY): its
    one invitation may go out (Auto mode)."""
    try:
        if store.get_setting(INVITED_KEY):
            return False
    except Exception:
        return False
    site = SITES.get(key)
    if site is None or not site.search:
        return False
    d = get(store, key)
    return d["state"] == "off" and not d["asked_at"]


def invite_text(key: str) -> str:
    label = label_of(key)
    return " ".join(p for p in (f"{label}: sign in once and jobwatch searches it for your roles and applies to jobs that pass "
                                "your filters.", terms_note(key)) if p)


def invites_done(store) -> None:
    """The invitation pass ran: no board is invited again (each board was invited at most once)."""
    try:
        store.set_setting(INVITED_KEY, _now_iso())
    except Exception:
        pass


def invite(store, key: str, os_level: bool = True) -> dict:
    """The board's one invitation (no job needs to wait there): in the feed, as an OS popup when `os_level` (and notify's quiet
    mode allows), then mark_asked, so it never goes out again ("Not this site" dismisses it for good). Settings, Signed-in
    sites, offers "Sign in and let jobwatch apply" and "Not this site" for it."""
    label = label_of(key)
    entry = notify.notify(f"Sign in to {label}", invite_text(key), True, f"Sign in to {label}.", link=LINK, os_level=os_level,
                          kind="session")
    try:
        mark_asked(store, key)
        store.log_event("info", f"invited you to sign in to {label}: jobwatch can search it for your roles")
    except Exception:
        pass
    return entry


def alert(store, key: str, jobs: int, again: bool = False) -> dict:
    """The site's one notification (in-app feed always; the OS popup follows notify's quiet mode), then mark_asked. Actions in
    the UI: "Sign in and let jobwatch apply" (accept and sessionlane.LANES.sign_in) and "Not this site" (dismiss)."""
    label, title = label_of(key), alert_title(key, again)
    entry = notify.notify(title, alert_text(key, jobs, again), True, f"{title}.", link=LINK, kind="session")
    try:
        mark_asked(store, key)
        store.log_event("info", f"asked you to sign in to {label}: {int(jobs)} job(s) wait there")
    except Exception:
        pass
    return entry


def note_signed_out(store, key: str, waiting: int = 1) -> None:
    """A lane found jobwatch's window of the site signed out: recorded, and a fresh notification when one is due. Never raises."""
    try:
        mark_signed_out(store, key)
        if ask_due(store, key):
            alert(store, key, max(1, int(waiting)), again=True)
    except Exception:
        pass


# ------------------------------------------------------------------------------------------------------- the rows
def _probe_state(store, key: str) -> str:
    """siteflows.probe_state: "due", "passed" or "handover" (LinkedIn's lane reads it too; "" when it cannot be read)."""
    try:
        from .apply import siteflows
        return str(siteflows.probe_state(store, key))
    except Exception:
        return ""


def rows(store, waiting: bool = False) -> List[Dict[str, Any]]:
    """One row per known board and per `host:` site with settings, for the Settings section and /api/status: key, label, state,
    state_text (HANDOVER_TEXT for a site on whose first automatic try was not confirmed), probe (siteflows.probe_state of a
    site that is on, else ""), signed_in (True, False, None when never checked), signed_in_at, signed_out_at, paused,
    paused_until, cap, today, last_search_at, search, terms_note, sign_in_url (known boards only). `waiting` (the Settings section): also
    "waiting", the jobs pending(every=True) counts there, and a row for every other site where jobs wait (state off, most
    jobs first). Never raises."""
    out: List[Dict[str, Any]] = []
    try:
        keys = list(SITES) + _known(store)
        counts = {p["key"]: p["jobs"] for p in pending(store, asked=True, every=True)} if waiting else {}
        keys += [k for k in counts if k not in keys]
        ds = {k: get(store, k) for k in keys}
        on = [k for k, d in ds.items() if d["state"] == "on"]
        done: Dict[str, int] = {}
        if any(k != _li.SOURCE for k in on):
            try:
                done = _today_counts(store)
            except Exception:
                done = {}
        if _li.SOURCE in on:
            done[_li.SOURCE] = today(store, _li.SOURCE)
        now = time.time()
        for k in keys:
            d = ds[k]
            checked = bool(d["signed_in_at"] or d["signed_out_at"])
            site = SITES.get(k)
            probe = _probe_state(store, k) if d["state"] == "on" else ""
            text = (SIGNED_OUT_TEXT if _out(d) else HANDOVER_TEXT if probe == "handover" else STATE_TEXT["on"]) \
                if d["state"] == "on" else STATE_TEXT[d["state"]]
            out.append({"key": k, "label": label_of(k), "state": d["state"], "state_text": text, "probe": probe,
                        "signed_in": (not _out(d)) if checked else None, "signed_in_at": d["signed_in_at"],
                        "signed_out_at": d["signed_out_at"], "paused": d["paused_until"] > now,
                        "paused_until": d["paused_until"] if d["paused_until"] > now else 0, "cap": int(d["cap"]),
                        "today": int(done.get(k, 0)), "last_search_at": d["last_search_at"],
                        "search": bool(site.search) if site is not None else False, "terms_note": terms_note(k),
                        "sign_in_url": site.sign_in_url if site is not None else ""})
            if waiting:
                out[-1]["waiting"] = int(counts.get(k, 0))
    except Exception:
        return out
    return out


__all__ = ["CAP_LIMITS", "PAUSE_S", "SITES", "Site", "accept", "address", "alert", "alert_family", "ask_due", "cap", "dismiss",
           "family_of", "get", "invite", "invite_due", "is_on", "is_signed_out", "label_of", "last_search_age_s", "mark_asked",
           "mark_searched", "mark_signed_in", "mark_signed_out", "note_signed_out", "on_keys", "pasted_waiting", "pause", "paused",
           "pending", "profile_dir", "rows", "search_runs", "searches_today", "set_cap", "site_for_job", "site_key", "states",
           "today", "turn_off", "wide"]
