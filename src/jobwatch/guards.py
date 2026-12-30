"""Submit-time re-check: the hard gates of queueing time asked again when a queued job is about to be applied to.

A job may wait in the apply queue for hours and the profile may change meanwhile, so `recheck` runs when a worker takes a job,
again just before the Submit click and in the browser extension's plan. It reuses the queueing rules (engine.auto_fit_block,
engine.refit, engine.company_block) instead of copying them. A check that cannot be made (no store, the network did not
answer) never blocks a job you started yourself; for a job jobwatch applies to by itself (`auto`, `answered`) a fit or company
check that raises, or the whole re-check raising, holds it (CHECK_FAILED: recorded as ERROR, so the bounded retry tries it again
later). Local checks come first, the one page request last.

Codes (Verdict.code), each with the application status its failure is recorded as (status_for; "" = nothing is recorded, the job
already has its final say):
  not_interested, applied_by_hand, already_applied   the job's own state or latest application row   ""
  location_mismatch, excluded_word, seniority_mismatch, role_mismatch, tier_dropped   the profile no longer fits   SKIPPED
  posting_too_old                                    posted before the profile's posting-age limit    SKIPPED
  score_below_min                                    below the profile's auto_min_score               SKIPPED
  company_suppressed                                 the company is on the not interested list        SKIPPED
  company_cooldown                                   another opening of the company was applied to    NEEDS_HUMAN
  posting_closed                                     the posting is closed                            SKIPPED (and the job is dismissed)
  check_failed                                       a check could not run (auto, answered only)      ERROR (retried later)
"""
from __future__ import annotations

import re
import threading
from html.parser import HTMLParser
from typing import Any, Callable, Dict, NamedTuple, Optional, Tuple
from urllib.parse import urlsplit

from .matching import hard_reason_gate
from .models import Profile

LIVE_TTL_S = 600.0
CACHE_MAX = 500
LIVE, CLOSED, UNKNOWN = "live", "closed", "unknown"
CLOSED_PHRASES = ("no longer accepting applications", "this job is no longer available", "this position is no longer available",
                  "this job is no longer open", "this position is no longer open", "position has been filled",
                  "job has expired", "this job posting has expired", "this job has been closed")
_LOGIN_PATH = re.compile(r"log[\s_-]?in|sign[\s_-]?in|/auth|sso|/account", re.I)
_SKIP_TAGS = ("script", "style", "noscript", "template", "head")

NOT_INTERESTED, APPLIED_BY_HAND, ALREADY_APPLIED = "not_interested", "applied_by_hand", "already_applied"
LOCATION, EXCLUDED_WORD, SENIORITY, ROLE, TIER = ("location_mismatch", "excluded_word", "seniority_mismatch", "role_mismatch",
                                                  "tier_dropped")
SCORE, SUPPRESSED, COOLDOWN, POSTING_CLOSED = "score_below_min", "company_suppressed", "company_cooldown", "posting_closed"
TOO_OLD = "posting_too_old"
AUTO_WAIT, AUTO_REFUSED = "auto_waits_description", "auto_refused"     # engine.auto_refusal at take time (Auto mode)
SETUP_WAIT = "setup_incomplete"         # engine.setup_gap at take time (Auto mode): back to waiting until Setup is complete
SETUP_HOLD = "setup_incomplete_answered"    # the same for a job you answered: it keeps its answered row (engine.ANSWERED_NOTE)
CHECK_FAILED = "check_failed"
CHECK_FAILED_NOTE = "could not re-check this job before applying, left for later"
STATUS_FOR = {LOCATION: "SKIPPED", EXCLUDED_WORD: "SKIPPED", SENIORITY: "SKIPPED", ROLE: "SKIPPED", TIER: "SKIPPED",
              SCORE: "SKIPPED", SUPPRESSED: "SKIPPED", COOLDOWN: "NEEDS_HUMAN", POSTING_CLOSED: "SKIPPED", TOO_OLD: "SKIPPED",
              AUTO_WAIT: "ERROR", AUTO_REFUSED: "SKIPPED", SETUP_WAIT: "ERROR", SETUP_HOLD: "NEEDS_HUMAN",
              CHECK_FAILED: "ERROR"}
_STATE_CODES = {"dismissed": (NOT_INTERESTED, "you marked this job not interested"),
                "applied_manually": (APPLIED_BY_HAND, "you already applied to this job yourself")}
_ROW_CODES = {"SUBMITTED": (ALREADY_APPLIED, "this job was already applied to"),
              "UNCONFIRMED": (ALREADY_APPLIED, "this job was already applied to"),
              "NOT_INTERESTED": (NOT_INTERESTED, "you marked this job not interested")}
_FIT_CODES = {"location": (LOCATION, "your location filter"), "excluded": (EXCLUDED_WORD, "the words you exclude"),
              "role": (ROLE, "the roles you want"), "seniority": (SENIORITY, "your seniority")}     # by matching.hard_reason_gate


class Verdict(NamedTuple):
    ok: bool
    code: str
    reason: str


OK = Verdict(True, "", "")
_live_lock = threading.Lock()
_live_cache: Dict[str, Tuple[float, str]] = {}


def status_for(code: str) -> str:
    """The application status a failure with this code is recorded as: SKIPPED, NEEDS_HUMAN or "" (nothing is recorded)."""
    return STATUS_FOR.get(code, "")


def fresh_profile() -> Profile:
    from . import engine
    return engine.load_profile() if engine.profile_exists() else Profile()


# ------------------------------------------------------------------------------------------------------------ the posting
class _Text(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in _SKIP_TAGS:
            self._skip += 1

    def handle_endtag(self, tag):
        if tag in _SKIP_TAGS and self._skip:
            self._skip -= 1

    def handle_data(self, data):
        if not self._skip:
            self.parts.append(data)


def visible_text(html: str) -> str:
    p = _Text()
    try:
        p.feed(str(html or ""))
        p.close()
    except Exception:
        pass
    return " ".join(" ".join(p.parts).split())


def closed_text(text: str) -> bool:
    """True when this page text (plain text or HTML) says the posting is closed."""
    plain = visible_text(text) if "<" in str(text or "") else " ".join(str(text or "").split())
    plain = plain.lower()
    return any(p in plain for p in CLOSED_PHRASES)


def _host(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "").lower().removeprefix("www.")
    except ValueError:
        return ""


def classify(url: str, status: int, final_url: str, text: str) -> str:
    """One answer of the posting's page -> LIVE, CLOSED (404, 410, or a closed-posting phrase in the visible text) or UNKNOWN (any
    other status, or a redirect to another host or to a login page)."""
    if status in (404, 410):
        return CLOSED
    if not 200 <= int(status) < 300:
        return UNKNOWN
    if final_url and final_url != url and (_host(final_url) != _host(url) or _LOGIN_PATH.search(urlsplit(final_url).path or "")):
        return UNKNOWN
    return CLOSED if closed_text(text) else LIVE


def _probe(url: str) -> Tuple[int, str, str]:
    from . import net
    return net.probe(url)


def posting_state(url: str, now: float, fetch_live: Optional[Callable[[str], Tuple[int, str, str]]] = None) -> str:
    """LIVE, CLOSED or UNKNOWN for one posting address. `fetch_live(url) -> (status, final url, page text)` (default net.probe:
    one GET with net's address checks and per-host spacing; it may raise: an HTTP error 404/410 is CLOSED, anything else
    UNKNOWN). The answer is kept for LIVE_TTL_S per address, UNKNOWN too, so a flaky page is not asked again at once."""
    if not re.match(r"https?://", url or ""):
        return UNKNOWN
    with _live_lock:
        hit = _live_cache.get(url)
        if hit is not None and 0 <= now - hit[0] < LIVE_TTL_S:
            return hit[1]
    try:
        answer = classify(url, *((fetch_live or _probe)(url)))
    except Exception as e:
        answer = CLOSED if getattr(e, "status", 0) in (404, 410) else UNKNOWN
    with _live_lock:
        if len(_live_cache) >= CACHE_MAX:
            for k in sorted(_live_cache, key=lambda k: _live_cache[k][0])[:CACHE_MAX // 2]:
                del _live_cache[k]
        _live_cache[url] = (now, answer)
    return answer


def clear_cache() -> None:
    with _live_lock:
        _live_cache.clear()


# ------------------------------------------------------------------------------------------------------------ the checks
def _own_state(job: Dict[str, Any]) -> Verdict:
    hit = _STATE_CODES.get(job.get("state") or "") or _ROW_CODES.get(job.get("app_status") or "")
    return Verdict(False, *hit) if hit else OK


def _fit(job: Dict[str, Any], profile: Profile, store: Any, now: float) -> Verdict:
    from . import engine
    word = engine.excluded_word(profile, job.get("title"))
    if word:
        return Verdict(False, EXCLUDED_WORD, f"no longer matches the words you exclude (excluded word '{word}')")
    if engine.too_old(job, profile, now):
        return Verdict(False, TOO_OLD, "too old to apply to automatically (%s more than %d day(s) ago)"
                                       % ("posted" if engine.posting_dated(job) else "first seen", engine.max_posting_age(profile)))
    try:
        fit = engine.refit(store, profile, job)
        pending = fit.tier == "other" and bool(fit.needs_description) and job.get("description") is None
        hard = engine.hard_mismatch({"tier": fit.tier, "reasons": fit.reasons})
        block = engine.auto_fit_block(profile, fit.tier, fit.score, pending, hard)
    except Exception:
        return Verdict(False, CHECK_FAILED, "could not check that this job still fits your profile, left for later")
    if not block:
        return OK
    if block == "score":
        return Verdict(False, SCORE, f"the fit score is now {int(fit.score)}, below your minimum of {engine.min_score(profile)}")
    if block == "undecided":
        return Verdict(False, TIER, "it waits for a description check: the title alone does not say whether it is a software role")
    first = str((fit.reasons or [""])[0])
    code, what = _FIT_CODES.get(hard_reason_gate(first), ("", ""))
    if code:
        return Verdict(False, code, f"no longer matches {what} ({first})")
    if engine.auto_scope(profile) == "strong":
        return Verdict(False, TIER, f"no longer a strong match ({first or fit.tier})")
    return Verdict(False, TIER, f"outside what you apply to automatically ({first or fit.tier})")


def _setup(profile: Profile, store: Any, answered: bool = False) -> Verdict:
    """Auto mode applies only once Setup is complete (engine.setup_gap): a job queued before goes back to waiting, no attempt
    (db.STALE_QUEUED_NOTE: the queueing pass takes it again once Setup is complete); a job you answered keeps its answered row
    (engine.ANSWERED_NOTE, no alert: the queueing pass sends it as answered once Setup is complete)."""
    from . import engine
    from .db import STALE_QUEUED_NOTE
    if engine.auto_mode(profile) != "auto" or not engine.setup_gap(store, profile):
        return OK
    return Verdict(False, SETUP_HOLD, engine.ANSWERED_NOTE) if answered else Verdict(False, SETUP_WAIT, STALE_QUEUED_NOTE)


def _auto(job: Dict[str, Any], profile: Profile, store: Any) -> Verdict:
    """In Auto mode only what matching.auto_ok accepts (engine.auto_refusal): a job whose description is not read yet goes back
    to waiting, no attempt (db.STALE_QUEUED_NOTE; it is not queued again before its description is read); any other refusal
    ends it Manual (SKIPPED, the reason): yours to apply to. The signed-in sites' lanes (LinkedIn's too) keep their own wider
    rules: they run unattended only when the owner turned them on (sessionlane.auto_on) and read the job on its own page."""
    from . import engine
    from .db import STALE_QUEUED_NOTE
    if engine.auto_mode(profile) != "auto" or engine._li_claims(store, job):
        return OK
    why = engine.auto_refusal(job, profile)
    if not why:
        return OK
    if why == engine.AUTO_DESC_WAIT:
        return Verdict(False, AUTO_WAIT, STALE_QUEUED_NOTE)
    return Verdict(False, AUTO_REFUSED, engine.manual_note("not for Auto: " + why))


def _company(job: Dict[str, Any], store: Any) -> Verdict:
    from . import engine
    try:
        why = engine.company_block(store, job)
    except Exception:
        return Verdict(False, CHECK_FAILED, "could not check the company rules for this job, left for later")
    name = str(job.get("company") or "this company")
    if why == "suppressed":
        return Verdict(False, SUPPRESSED, f"you are not interested in {name}")
    if why == "cooldown":
        return Verdict(False, COOLDOWN, f"you recently applied to another opening at {name}")
    return OK


def answered_block(job: Dict[str, Any], profile: Profile, store: Any) -> Verdict:
    """The two rules that still hold for a job you started or parked yourself (origin "answered"): a word you exclude in the
    title and a company you are not interested in. Its fit and the company cooldown stay yours to overrule."""
    from . import engine
    word = engine.excluded_word(profile, job.get("title"))
    if word:
        return Verdict(False, EXCLUDED_WORD, f"no longer matches the words you exclude (excluded word '{word}')")
    v = _company(job, store)
    return v if v.code in (SUPPRESSED, CHECK_FAILED) else OK


def recheck(job: Dict[str, Any], profile: Profile, answers: Optional[Dict[str, Any]], now: float,
            fetch_live: Optional[Callable[[str], Tuple[int, str, str]]] = None, *, store: Any = None, auto: bool = False,
            live: bool = True, page_text: str = "", answered: bool = False) -> Verdict:
    """May this stored job (a Store.get_job row, read just now) still be applied to? The first failing check wins:
    1 the job's state and latest application row (always); 2 the fit and 3 the company rules (only `auto`: jobs the engine queued;
    a job you sent yourself is yours to decide, and both need `store`); for a job you answered (`answered`, and not `auto`) only
    answered_block instead of 2 and 3; 4 the posting itself (always): `page_text` (what the
    browser shows now) when given, else, when `live`, one fetch of its own page (see posting_state). `answers` is the saved answers,
    kept in the signature for checks that depend on them. Never raises: an exception is CHECK_FAILED for `auto` or `answered`,
    else OK."""
    try:
        v = _own_state(job)
        if not v.ok:
            return v
        if store is not None and (auto or answered):
            checks = ((lambda: _setup(profile, store), lambda: _fit(job, profile, store, now), lambda: _auto(job, profile, store),
                       lambda: _company(job, store)) if auto
                      else (lambda: _setup(profile, store, True), lambda: answered_block(job, profile, store)))
            for check in checks:
                v = check()
                if not v.ok:
                    return v
        if page_text:
            closed = closed_text(page_text)
        else:
            closed = live and posting_state(str(job.get("apply_url") or job.get("url") or ""), now, fetch_live) == CLOSED
        return Verdict(False, POSTING_CLOSED, "posting is closed") if closed else OK
    except Exception:
        return Verdict(False, CHECK_FAILED, CHECK_FAILED_NOTE) if auto or answered else OK
