"""Learned confirmations: what a form vendor's confirmation looked like when the person completed an application by hand.

Nobody can look at a vendor's real confirmation page without sending a real application, so jobwatch learns it from the one real
observation it gets: jobwatch fills the form in a visible window, the person clicks Submit, and the runner recognises the
confirmation (runner.wait_for_outcome, then the "confirmation" record of runner._confirmed), and only when the runner saw the form
go out (a form request before the confirmation showed: the record's `posted`). That record becomes a small signature
in the store settings under `vendor_seen:<source>`:

    {"first_seen", "last_seen" (YYYY-MM-DD), "count" (applications seen), "shape" (url_shape of the final address), "same_page"
     (the confirmation showed on the form's own address), "phrase" (the fixed runner.SUCCESS_RE wording that matched, never other
     page text), "form_gone", "panel" (the wording showed on the form's own address), "check" ("challenge" or "code" when such a
     step showed during that run, else ""), "auto" (automatic applications confirmed since)}

No names, emails, answers, job titles, company names, company subdomains or query values are stored. A weaker observation never
replaces a stronger one (strength); every observation is counted.

* Detection (runner.verify_submitted, runner._succeeded): the learned shape counts as a confirmation for its vendor only when the
  page moved to an address of that shape, the form's own address is not of that shape, the form is gone and the page does not say
  you already applied.
* Promotion (runner.preflight): a vendor in PROMOTABLE (its only blocker was the unseen confirmation) with a signature that is not
  stale (STALE_DAYS since it was last seen), where no CAPTCHA or code step showed and that was not dropped back
  (`vendor_demoted:<source>`), gets the verdict "auto" while the owner's setting `trust_seen_vendors` is 1. Every other gate stays.
* Probe: while a promoted vendor's signature holds fewer than PROBE_OBSERVATIONS applications and no automatic one was confirmed,
  one job of that vendor runs at a time (applyqueue). An automatic run of a promoted vendor that ends UNCONFIRMED, or that clicked
  Submit and then met a CAPTCHA, a code step, a form error or the form still showing (NEEDS_HUMAN), drops the vendor back to
  "fills the form, you submit" until the person completes another one by hand. Promotion is for jobwatch's own browsers only: the
  extension's plan never allows Submit on an assist-only vendor.

load(store) reads the settings into this module's state, which the runner and the sites table read; until it ran nothing is
learned or promoted. Never raises.
"""
from __future__ import annotations

import re
from datetime import date, datetime
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlsplit

PROMOTABLE = frozenset({"workable", "breezy"})
STALE_DAYS = 180
PROBE_OBSERVATIONS = 2
TRUST_KEY = "trust_seen_vendors"
SEEN_PREFIX = "vendor_seen:"
DEMOTED_PREFIX = "vendor_demoted:"
BY_HAND_NOTES = ("submitted by you", "finished by hand")      # runner notes of a SUBMITTED the person completed
CHECKS = ("challenge", "code")
PLACEHOLDERS = ("{id}", "{name}")

# Address path words that name no company, job or person; any other path segment becomes {id} (it holds a digit) or {name}.
_WORDS = frozenset((
    "apply", "applied", "application", "applications", "applicant", "applicants", "candidate", "candidates", "career",
    "careers", "job", "jobs", "j", "p", "o", "c", "en", "new", "posting", "postings", "position", "positions", "offer", "offers",
    "opening", "openings", "vacancy", "vacancies", "form", "submit", "submitted", "submission", "success", "successful",
    "thanks", "thank-you", "thankyou", "thank_you", "confirmation", "confirm", "confirmed", "complete", "completed", "done",
    "received", "finish", "finished", "sent", "step", "review", "applyjob", "applynow", "apply-now"))
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_SHAPE_RE = re.compile(r"^[a-z0-9.*:\[\]-]+(/[a-z0-9{}_.-]+)*$")
_EMPTY: Dict[str, Any] = {"seen": {}, "promoted": {}, "probe": frozenset()}
_state: Dict[str, Any] = dict(_EMPTY)


def _today() -> str:
    return datetime.now().date().isoformat()


def _vendor_domains() -> List[str]:
    from .. import sites
    return sorted({d for ds in sites.EXTENSION_HOSTS.values() for d in ds} | set(sites.TENANT_HOSTS.values()), key=len, reverse=True)


def _host_pattern(host: str) -> str:
    """A vendor host as its domain ("*.breezy.hr" for any company's subdomain); this computer's own address as it is; "" for any
    other host (a company's own site is never stored)."""
    if host in ("localhost", "::1") or re.fullmatch(r"127(\.\d{1,3}){3}", host):
        return host
    for d in _vendor_domains():
        if host == d:
            return d
        if host.endswith("." + d):
            return "*." + d
    return ""


def _segment(s: str) -> str:
    s = s.lower()
    if s in _WORDS:
        return s
    return "{id}" if any(c.isdigit() for c in s) or _UUID_RE.match(s) else "{name}"


def url_shape(url: Any) -> str:
    """The shape of an address: the vendor's host pattern and the path, each segment that is not a plain word (_WORDS) turned
    into {id} or {name}; never the query or fragment. "" for a non-http(s) address or a host that is not a vendor's."""
    try:
        parts = urlsplit(str(url or "").strip())
        host = (parts.hostname or "").lower().rstrip(".")
    except ValueError:
        return ""
    if parts.scheme not in ("http", "https"):
        return ""
    pattern = _host_pattern(host)
    if not pattern:
        return ""
    return pattern + "".join("/" + _segment(s) for s in parts.path.split("/") if s)


def shape_matches(shape: Any, url: Any) -> bool:
    """The address has the learned shape: the same host pattern and as many path segments, every literal word equal (a
    placeholder takes any segment)."""
    shape, got = str(shape or ""), url_shape(url)
    if not shape or not got:
        return False
    want_host, _, want_path = shape.partition("/")
    got_host, _, got_path = got.partition("/")
    ws, gs = [s for s in want_path.split("/") if s], [s for s in got_path.split("/") if s]
    return want_host == got_host and len(ws) == len(gs) and all(w in PLACEHOLDERS or w == g for w, g in zip(ws, gs))


def _address(url: Any) -> str:
    try:
        parts = urlsplit(str(url or "").strip())
        return (parts.hostname or "").lower() + parts.path.rstrip("/")
    except ValueError:
        return ""


def phrase(text: Any) -> str:
    """The runner.SUCCESS_RE wording found in `text`, lower case ("" when none): only the regular expression's own words."""
    from .runner import SUCCESS_RE
    m = SUCCESS_RE.search(str(text or ""))
    if not m:
        return ""
    return re.sub(r"\s+", " ", re.sub(r"[^a-z ]", "'", m.group(0).lower())).strip()[:60]


def observation(proof: Any, today: str) -> Optional[Dict[str, Any]]:
    """A signature from one confirmation record of a run the person completed ({text, url, start_url, form_gone, check}), or
    None when it holds nothing recognisable (no SUCCESS_RE wording and no vendor address other than the form's)."""
    if not isinstance(proof, dict):
        return None
    url, start = proof.get("url"), proof.get("start_url")
    shape = url_shape(url)
    same = bool(_address(url)) and (_address(url) == _address(start) or (bool(shape) and shape == url_shape(start)))
    ph = phrase(proof.get("text"))
    if not ph and not (shape and not same):
        return None
    check = str(proof.get("check") or "")
    return {"first_seen": today, "last_seen": today, "count": 1, "shape": shape, "same_page": same, "phrase": ph,
            "form_gone": bool(proof.get("form_gone")), "panel": bool(ph) and same, "check": check if check in CHECKS else "",
            "auto": 0}


def strength(sig: Optional[Dict[str, Any]]) -> int:
    """How much a signature tells: a confirmation address of its own (2), the wording (1), the form gone (1)."""
    if not sig:
        return -1
    return (2 if sig.get("shape") and not sig.get("same_page") else 0) + (1 if sig.get("phrase") else 0) + \
        (1 if sig.get("form_gone") else 0)


def merge(old: Optional[Dict[str, Any]], new: Dict[str, Any]) -> Dict[str, Any]:
    """`old` with one more observation: counted, dated, a check that ever showed is kept, and the signal fields replaced only by an
    observation at least as strong."""
    if not old:
        return dict(new)
    out = dict(old)
    out["count"] = int(old.get("count") or 0) + 1
    out["first_seen"] = min(old["first_seen"], new["first_seen"])
    out["last_seen"] = max(old["last_seen"], new["last_seen"])
    out["check"] = old.get("check") or new.get("check") or ""
    if strength(new) >= strength(old):
        out.update({k: new[k] for k in ("shape", "same_page", "phrase", "form_gone", "panel")})
    return out


def _valid(sig: Any) -> Optional[Dict[str, Any]]:
    """A stored signature with its fields checked, or None (anything malformed is ignored, never trusted)."""
    if not isinstance(sig, dict):
        return None
    first, last = str(sig.get("first_seen") or ""), str(sig.get("last_seen") or sig.get("first_seen") or "")
    if not (_DATE_RE.match(first) and _DATE_RE.match(last)):
        return None
    try:
        date.fromisoformat(first), date.fromisoformat(last)
        count, auto = int(sig.get("count") or 0), int(sig.get("auto") or 0)
    except (TypeError, ValueError):
        return None
    if count < 1:
        return None
    shape = str(sig.get("shape") or "")
    ph = str(sig.get("phrase") or "")
    check = str(sig.get("check") or "")
    return {"first_seen": first, "last_seen": last, "count": count, "shape": shape if _SHAPE_RE.match(shape) else "",
            "same_page": bool(sig.get("same_page")), "phrase": ph if ph and phrase(ph) == ph else "",
            "form_gone": bool(sig.get("form_gone")), "panel": bool(sig.get("panel")), "check": check if check in CHECKS else "",
            "auto": max(0, auto)}


def age_days(sig: Dict[str, Any], today: str) -> int:
    return (date.fromisoformat(today) - date.fromisoformat(sig["last_seen"])).days


def stale(sig: Dict[str, Any], today: str) -> bool:
    return age_days(sig, today) > STALE_DAYS


def _sources():
    from .forms import APPLY_SOURCES
    return APPLY_SOURCES


def signatures(store) -> Dict[str, Dict[str, Any]]:
    out = {}
    for src in _sources():
        sig = _valid(store.get_setting(SEEN_PREFIX + src))
        if sig:
            out[src] = sig
    return out


def demoted(store) -> Dict[str, str]:
    out = {}
    for src in PROMOTABLE:
        v = str(store.get_setting(DEMOTED_PREFIX + src) or "")
        if v:
            out[src] = v
    return out


def trusted(store) -> bool:
    try:
        return int(store.get_setting(TRUST_KEY, 0)) == 1
    except (TypeError, ValueError):
        return False


def evaluate(sigs: Dict[str, Dict[str, Any]], dropped: Dict[str, str], trust: bool, today: str) -> Dict[str, Any]:
    """{"seen": the signatures in force (not stale), "promoted": {source: date last seen}, "probe": sources on their probe}."""
    seen = {s: sig for s, sig in sigs.items() if not stale(sig, today)}
    promoted = {s: sig["last_seen"] for s, sig in seen.items()
                if trust and s in PROMOTABLE and s not in dropped and not sig["check"]}
    probe = frozenset(s for s in promoted if seen[s]["count"] < PROBE_OBSERVATIONS and seen[s]["auto"] == 0)
    return {"seen": seen, "promoted": promoted, "probe": probe}


def load(store, today: Optional[str] = None) -> Dict[str, Any]:
    """Read the signatures, drop-backs and trust setting into this module's state; a store that cannot be read learns nothing."""
    global _state
    try:
        st = evaluate(signatures(store), demoted(store), trusted(store), today or _today())
    except Exception:
        st = dict(_EMPTY)
    _state = st
    return st


def reset() -> None:
    global _state
    _state = dict(_EMPTY)


def current() -> Dict[str, Any]:
    return _state


def seen(source: str) -> Optional[Dict[str, Any]]:
    return _state["seen"].get(source)


def promoted_on(source: str) -> str:
    """The date the person last completed an application on this vendor, when that promotes it now; else ""."""
    return _state["promoted"].get(source, "")


def probing(source: str) -> bool:
    return source in _state["probe"]


def recognised_note(sig: Dict[str, Any]) -> str:
    return "recognised from the confirmation you completed on %s" % sig["last_seen"]


def shape_hit(source: str, url: Any, start_url: Any = "") -> Optional[Dict[str, Any]]:
    """The vendor's signature when `url` has its learned confirmation shape and the form's address (`start_url`) is another
    address without that shape; None otherwise (also for a signature learned on the form's own address)."""
    sig = seen(source)
    if not sig or not sig["shape"] or sig["same_page"] or not url:
        return None
    if start_url and (_address(url) == _address(start_url) or shape_matches(sig["shape"], start_url)):
        return None
    return sig if shape_matches(sig["shape"], url) else None


# ------------------------------------------------------------------------------------------------------- store writes
def capture(store, source: str, proof: Any, today: Optional[str] = None) -> Tuple[Optional[Dict[str, Any]], bool]:
    """Learn from a confirmation the person completed by hand: (the signature now stored, True when it is the vendor's first) or
    (None, False) when the record holds nothing to learn, the source has no form filler, or the record does not say that a form
    request went out before the confirmation showed (`posted` True: a confirmation-looking page with nothing sent is never
    learned). Clears a drop-back."""
    today = today or _today()
    if source not in _sources() or not isinstance(proof, dict) or proof.get("posted") is not True:
        return None, False
    new = observation(proof, today)
    if new is None:
        return None, False
    old = _valid(store.get_setting(SEEN_PREFIX + source))
    sig = merge(old, new)
    store.set_setting(SEEN_PREFIX + source, sig)
    if store.get_setting(DEMOTED_PREFIX + source):
        store.set_setting(DEMOTED_PREFIX + source, None)
    load(store, today)
    return sig, old is None


def auto_confirmed(store, source: str, today: Optional[str] = None) -> None:
    """An automatic application of this vendor was confirmed: it is no longer on its probe."""
    sig = _valid(store.get_setting(SEEN_PREFIX + source))
    if sig:
        sig["auto"] += 1
        store.set_setting(SEEN_PREFIX + source, sig)
        load(store, today)


def demote(store, source: str, today: Optional[str] = None) -> None:
    """Drop the vendor back to "fills the form, you submit" until the person completes another one by hand."""
    today = today or _today()
    store.set_setting(DEMOTED_PREFIX + source, today)
    load(store, today)


# ------------------------------------------------------------------------------------------------------- what to show
def label(source: str) -> str:
    from .. import sites
    return sites.label_of(source)


def rows(store, today: Optional[str] = None) -> List[Dict[str, Any]]:
    """The vendors whose confirmation was learned, for the Settings page: {source, label, first_seen, last_seen, count, shape,
    phrase, form_gone, panel, check, stale, demoted, promotable, promoted, text}. Never raises ([] when the store cannot be read)."""
    today = today or _today()
    try:
        sigs, dropped, trust = signatures(store), demoted(store), trusted(store)
    except Exception:
        return []
    from .runner import ASSIST_ONLY_SOURCES
    st = evaluate(sigs, dropped, trust, today)
    out = []
    for src, sig in sorted(sigs.items(), key=lambda kv: label(kv[0]).lower()):
        old = stale(sig, today)
        times = "%d time%s" % (sig["count"], "" if sig["count"] == 1 else "s")
        if src in st["promoted"]:
            text = "Applies by itself: learned from your own application on %s (seen %s)." % (sig["last_seen"], times)
        elif old:
            text = ("Last seen on %s, more than %d days ago: complete one by hand to confirm it again." % (sig["last_seen"],
                                                                                                             STALE_DAYS))
        elif src in dropped:
            text = ("Back to filling the form for you to submit since %s: an automatic application showed no confirmation. "
                    "Complete one by hand to let it apply by itself again." % dropped[src])
        elif sig["check"]:
            text = ("A CAPTCHA or code step showed when you completed it, so jobwatch never submits on this site by itself; it "
                    "uses the confirmation to recognise your own submissions.")
        elif src in PROMOTABLE:
            text = ("Seen in your own application on %s (%s). Switch on trusting the sites you completed by hand to let it "
                    "apply by itself." % (sig["last_seen"], times))
        elif src in ASSIST_ONLY_SOURCES:
            text = ("Seen in your own application on %s (%s). This site always waits for you to submit; the confirmation "
                    "helps recognise your own submissions." % (sig["last_seen"], times))
        else:
            text = "Seen in your own application on %s (%s); it helps recognise this site's confirmation." % (sig["last_seen"],
                                                                                                             times)
        out.append(dict(sig, source=src, label=label(src), stale=old, demoted=dropped.get(src, ""), promotable=src in PROMOTABLE,
                        promoted=src in st["promoted"], text=text))
    return out
