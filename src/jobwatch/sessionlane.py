"""Signed-in sites: one lane per site the owner signed in to (docs/SESSIONS.md, binding).

Each lane is linkedinlane.LinkedInLane's queue, loop and stop rules (one thread, one visible window on the site's own browser
profile, sessions.profile_dir, one job at a time, first come first served, the abandoned-run rule, a gap after a real Submit
click, taken from the pacing settings apply_gap_min..apply_gap_max) with its own holds and its own run:

* claims(store, job): the job's site (sessions.site_for_job) is "on" and is not LinkedIn (LinkedIn keeps linkedinlane). Nothing
  is queued and no window opens for a site that is not on; a job taken after the site was switched off is SKIPPED (OFF_NOTE).
* Holds (jobs stay QUEUED, the reason is status()["hold"]): an abandoned run or search still alive, the site paused after a
  security check, its sign-in window open, signed out, its daily cap (sessions.cap and sessions.today), the global daily cap
  (with the apply queue's running jobs, linkedinlane.cap_full), SITES_AT_ONCE other sites applying already; for Auto mode's
  jobs also the applying hours. Practice mode holds nothing: Auto mode's jobs are filled and never submitted, and end
  FILLED with engine.PRACTICE_NOTE.
* One job (`runner`, default run): for a job jobwatch queued itself the queueing rules are asked again before any window opens
  (every fit tier, sessions.wide, with the owner's own filters, the company rules, the same opening applied to elsewhere); then
  the job's own address opens in the site's window. A security check (CAPTCHA, verification code, unusual activity, too many
  requests): NEEDS_HUMAN and the site pauses for sessions.PAUSE_S. A sign-in page or a password field, also one that shows up
  later (the should_stop handed to the flow watches for it): NEEDS_HUMAN, the site is marked signed out and asks again. A
  closed posting (the job leaves the lists) or "already applied": SKIPPED. Otherwise the page goes to the site flow (`flow`).
* The Submit marker: the flow announces every final press with on_record("submitting"). The lane writes the UNCONFIRMED marker
  first, and RAISES instead when Submit is not allowed (Review mode, practice mode, the site switched off or paused, the job
  cancelled, or a job from a pasted link whose page details were never checked); runner._emit then answers False and the flow
  must not press. Read again at the marker (linkedinlane.refuse_submit, one lock for every lane's marker): the global daily
  cap (where the job's own earlier marker takes no second place: a flow writes one before every press), and for Auto mode's
  job Auto mode, practice mode and, at the run's first marker only, the applying hours; a run refused at its first marker
  pressed nothing and goes back to waiting (no attempt spent; practice switched on: a practice fill); one refused at a later
  marker says so (PRESSED_UNSENT_NOTE) and decides no probe. After a press an error or a stop is UNCONFIRMED, never ERROR; a
  confirmed press is SUBMITTED with SENT_PREFIX (jobwatch's own, engine.JOBWATCH_SUBMIT_NOTES). The flow's "nothing_sent"
  record (after the press only a form or a sign-in box showed and no form request went out) makes that press none: the
  NOTHING_SENT_NOTE row right after the marker (maybe_sent), no probe, and an external result is routed.
* A fill left to the owner (FILLED outside practice: Review mode, a site handed over after its probe, a page jobwatch was not
  sure of): the window stays open up to OWNER_WAIT_S for the owner to check it and press Submit there (wait_for_owner;
  jobwatch presses nothing meanwhile). The site's lane holds its next job (OWNER_WAIT_REASON) and the owner is told at once.
  The owner's own Submit counts by the person-completed rule (a form request, then the site's confirmation): SUBMITTED
  BY_YOU_NOTE, never jobwatch's own (no SENT_PREFIX, no probe decided; a handed-over site is due for a probe again). The
  window closed by the owner, the time limit or a stop leaves the job FILLED, its note saying so. No window waits on a run
  whose Submit the lane refused, held, abandoned or stopped (the "waiting" record is refused).
* Parked jobs: a sign-out (the tenant account step included) or a security check parks the job with parked_notes;
  resume_parked sends them back once the owner signed in again or the pause ended (Auto mode), never a job that may have been
  sent (maybe_sent). After a press that may have sent, a sign-in page parks nothing (PRESSED_SIGNIN_NOTE; the site is marked
  signed out). Another host's page (after a redirect or a link the flow followed) is never read as this site's.
* An Apply control that leads to another site (Result.external): a vendor jobwatch fills -> that posting is added and sent to
  the apply queue (LinkedInLane._external); another signed-in site that is on (LinkedIn: its lane) -> added and routed there;
  another site nobody turned on -> added as that site's own job, which waits there (the site shows in Settings and asks as any
  other); anything else (no site: http, a bot wall, a dismissed site) -> NEEDS_HUMAN naming the host.
* Search (search_run, docs/SESSIONS.md, Search): the owner's own searches on a board that is on, in that board's window
  (LinkedIn's: LinkedIn's lane's window), only while its lane is idle (LinkedInLane.claim_search: no job waits or runs, no
  sign-in window; jobs wait for the run and Sign in is refused meanwhile), signed in, not paused, in Auto mode and the applying
  hours (practice mode too), at most sitesearch.RUNS_PER_DAY runs a day, SEARCH_EVERY_S apart when jobwatch starts them
  (engine.apply_tick -> Lanes.schedule_searches; search_now for the Settings button), at most SEARCH_MAX_S each. Found jobs
  are stored and scored; Auto mode's candidate selection queues them by its own rules (LinkedIn: linkedinlane.add_link).
  A visible CAPTCHA or Turnstile box is a security check everywhere here (visible_check); a passive Turnstile is not. A page
  whose own thread does not answer within ANSWER_MS (answering, and every evaluate and title call and the check before every
  locator count through _Timed's wait_for_function; page.set_default_timeout for the rest) ends the run (the sign-in check
  reads its page the same way); a run still going after search_limit_s is given
  up on by its watchdog: its window's claim is released and the lane holds while that thread is alive (only that site's
  lane; its Settings row says so, sessions.STUCK_TEXT, and a warning is logged).

Seams, attributes of the manager (LANES) read when used, so tests drive a lane with fakes and no browser:
  opener(profile_dir) -> context manager giving a visible persistent browser context (default open_window: runner.launch_browser)
  flow(page, job, answers, *, site, auto_submit, practice, on_event, on_record, should_stop, check_job) -> Result | (status, note)
      (default default_flow: apply/siteflows.run when that module exists, else NEEDS_HUMAN NO_FLOW_NOTE)
  runner(job, answers, **kw) -> Result (default run), signer(opener, profile_dir, url, *, should_stop, done) -> (ok, message)
  (default sign_in_window), checker(opener, profile_dir, site, url) -> "signed_in" | "signed_out" | "challenge" | ""
  (default check_signed_in), searcher (default search_run), search_wait(seconds) (None: the run's stop event), search_clock;
  sleep, rng, idle_exit_s, poll_s, job_timeout_s, grace_s are copied onto a lane when it is made.
"""
from __future__ import annotations

import contextlib
import importlib.util
import re
import threading
import time
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, List, NamedTuple, Optional, Tuple

from . import counts as _counts
from . import guards as _guards
from . import linkedinlane as _lil
from . import record as _record
from . import sessions
from .apply import linkedin as _li
from .apply import runner as _runner
from .apply import sitesearch as _ss
from .apply.answers import answers_for_job
from .ext import reasons as _reasons
from .models import FINAL_APP_STATUSES

SETTLE_MS = 1500
SIGNIN_WAIT_S = 30 * 60
WAIT_MARGIN_S = 60.0
PASSWORD_CSS = 'input[type="password"]:visible'     # a sign-in box the page keeps hidden is no sign-in page
QUEUED_NOTE = "waiting for jobwatch's {label} window"
OFF_NOTE = "applying on {label} is off (Settings, Signed-in sites): apply there yourself"
CHALLENGE_NOTE = ("{label} showed a security check (a CAPTCHA, a verification code, unusual activity or too many requests). "
                  "jobwatch closed its window and pauses {label} for %d hours; open {label} yourself to clear it."
                  % (sessions.PAUSE_S // 3600))
CLOSED_NOTE = "the posting is closed ({label} says it is no longer accepting applications)"
APPLIED_NOTE = "{label} shows you already applied to this job"
NO_FLOW_NOTE = "missing: jobwatch cannot apply on {label} by itself yet; open the posting and apply yourself [needs review]"
MOVED_NOTE = "this job's address is no longer on {label}, so jobwatch did not open it: open the posting and apply yourself"
ELSEWHERE_NOTE = ("the Apply button on {label} leads to {host}, a site jobwatch does not apply on: open {url} and apply there "
                  "yourself")
FORWARD_NOTE = "the Apply button on {label} leads to {other}: jobwatch added it as job {job} and applies there"
OFFER_NOTE = ("the Apply button on {label} leads to {other}: jobwatch added it as job {job}, which waits there until you sign in "
              "to {other} once (Settings, Signed-in sites); or open {url} and apply yourself")
PAUSED_REASON = "{label} showed a security check: applying on {label} is paused until {at}"
SIGNIN_REASON = "jobwatch's {label} window is open for you to sign in"
SIGNED_OUT_REASON = ("jobwatch's {label} window is not signed in: {label} jobs wait until you sign in there (Settings, "
                     "Signed-in sites)")
CAP_REASON = "{label}'s daily limit is reached; waiting {label} jobs start again at {at}"
SITES_AT_ONCE = 3               # signed-in sites applying at the same time (one window each)
SITES_BUSY_REASON = ("jobwatch applies on at most %d signed-in sites at a time; {label} jobs start when one of them is done"
                     % SITES_AT_ONCE)
CAP_OFF_REASON = ("{label}'s daily limit is set to 0 (Settings, Signed-in sites), so waiting {label} jobs do not start until "
                  "you raise it")
HANG_REASON = ("jobwatch's last {label} window stopped answering; {label} jobs start again once it has closed (usually a few "
               "minutes; restarting jobwatch closes it)")
HANG_SIGNIN = ("jobwatch's last {label} window stopped answering and may still be open. Wait until it closes (usually a few "
               "minutes; restarting jobwatch closes it), then press Sign in again.")
BUSY_SIGNIN = ("jobwatch's {label} window is busy with an application right now. Wait until it finishes, then press Sign in "
               "again.")
OPEN_SIGNIN = "jobwatch's {label} window is already open. Sign in there, then press I'm signed in or close it."
NOT_ON = "{label} is not switched on for jobwatch: choose Sign in and let jobwatch apply first."
NO_BROWSER = "No browser is installed for jobwatch yet: install Playwright first (see Dashboard)."
TIMEOUT_NOTE = "stopped: the {label} job took longer than %d s (Settings, apply time limit); jobwatch tries it again later"
HANDOVER_EVENT = ("{label} is back to filling the form for you to submit: its first automatic application was not confirmed, so "
                  "jobwatch fills the form there and leaves Submit to you until you turn {label} on again (Settings, Signed-in "
                  "sites)")
OFFLINE_HOLD_S = 3600           # a tenant host that did not answer: its jobs wait this long, then one job tries again
OFFLINE_REASON = "{host} is offline right now, so nothing was sent; jobwatch tries again in 1 hour, at {at}"
PRESSED_UNSENT_NOTE = ("jobwatch pressed a control of this {label} application, then did not press Submit: {why} before "
                       "Submit. The site may have kept what was sent so far: check the job on {label} and finish it yourself")
STOPPED_WHY = "the job was stopped, or {label} was switched off or paused"
PRESSED_SIGNIN_NOTE = ("jobwatch pressed a control of this {label} application, then {label} asked you to sign in, so the site "
                       "may have kept what was sent: sign in to {label} again (Settings, Signed-in sites) and check this job "
                       "there yourself")
NOTHING_SENT_NOTE = ("nothing was sent: after the press only a form or a sign-in box showed and no form request went out "
                     "(jobwatch counts it as no press)")     # written right after the run's marker (maybe_sent reads it)
HUNG_EVENT = ("{label} job {job}: the window stopped answering; restart jobwatch to free jobwatch's {label} window ({label} jobs "
              "wait until then)")
OWNER_WAIT_S = _runner.HUMAN_WAIT_S     # a fill left to the owner keeps its window open this long (wait_for_owner)
BY_YOU_NOTE = "submitted by you"        # apply.learned.BY_HAND_NOTES: the owner pressed Submit in jobwatch's window
OWNER_WAIT_REASON = ("jobwatch's {label} window shows a filled application for you to check and submit yourself until {at} "
                     "(or until you close that window); the next {label} job starts after that")
OWNER_READY_EVENT = "READY: the {label} application is filled. Check it in jobwatch's {label} window and press Submit yourself."
_FINISH = "if you sent it, mark it applied; if not, open the posting and finish it yourself"
OWNER_CLOSED_NOTE = ". You closed jobwatch's {label} window before {label} showed a confirmation: " + _FINISH
OWNER_TIMEOUT_NOTE = (". jobwatch kept its {label} window open for you for {minutes} minutes, saw no confirmation and closed it: "
                      + _FINISH)
OWNER_STOPPED_NOTE = (". Applying stopped (or this job was cancelled) while jobwatch's {label} window waited for you, so jobwatch "
                      "closed it: " + _FINISH)
OWNER_LOST_NOTE = ". jobwatch could not read its {label} window any more while it waited for you and closed it: " + _FINISH
OWNER_ELSEWHERE_NOTE = (". While jobwatch's {label} window waited for you it went to another {label} job, so a confirmation "
                        "there is not this job's and jobwatch closed the window: " + _FINISH)
STEP_STOPPED_NOTE = (_record.PRESSED_TEXT + " on {label} (a step, not Submit), then the run stopped before the result was "
                     "seen: check the job on {label} and your e-mail before applying again")
PROBE_AGAIN_EVENT = ("You applied to a {label} job yourself in jobwatch's window: {label}'s next automatic application is a test "
                     "again")

SENT_PREFIX = "auto-submitted in jobwatch's {label} window: "     # engine.JOBWATCH_SUBMIT_NOTES: a press jobwatch made itself
SEARCH_EVERY_S = 6 * 3600       # between two search runs of one site that jobwatch starts by itself
SEARCH_MAX_S = 10 * 60          # one search run, all its pages
SEARCH_GRACE_S = 60.0           # after SEARCH_MAX_S the watchdog gives a run this long to end, then gives up on it
ANSWER_MS = 15000               # a result page whose own thread does not answer within this long stops the run
SEARCH_HUNG_NOTE = ("the {label} search stopped answering after %d minutes: %s ({label} jobs wait until then)"
                    % (SEARCH_MAX_S // 60, sessions.STUCK_TEXT))
SEARCH_NONE = "jobwatch cannot search {label}."
SEARCH_SIGNED_OUT = "jobwatch's {label} window is not signed in: sign in there first (Settings, Signed-in sites, Sign in)."
SEARCH_PAUSED = "{label} showed a security check: jobwatch does not search or apply there until {at}."
SEARCH_AUTO_ONLY = "jobwatch searches {label} only in Auto mode: choose Auto in your profile first."
SEARCH_HOURS = "jobwatch searches {label} only in your applying hours. {window}"
SEARCH_RUNS = ("jobwatch already searched {label} %d times today, the most it does in a day; it searches again tomorrow."
               % _ss.RUNS_PER_DAY)
SEARCH_SPACED = "jobwatch searched {label} at {at}; it searches {label} again after {next}."
SEARCH_NO_PAGES = "jobwatch has no {label} search page for your roles and places, so it does not search {label}."
SEARCH_STOPPING = "jobwatch is stopping applying, so it does not search now."
SEARCH_CLAIM = {"stopping": SEARCH_STOPPING,
                "hung": ("jobwatch's last {label} window stopped answering; jobwatch searches {label} once it has closed "
                         "(restarting jobwatch closes it)."),
                "signin": "jobwatch's {label} window is open for you to sign in; jobwatch searches {label} after you close it.",
                "searching": "jobwatch is searching {label} right now.",
                "busy": "jobwatch's {label} window is busy with applications; jobwatch searches {label} when they are done."}
SEARCH_CHALLENGE_NOTE = ("{label} showed a security check while jobwatch searched it. jobwatch closed its window and pauses "
                         "{label} for %d hours; open {label} yourself to clear it." % (sessions.PAUSE_S // 3600))
SEARCH_SIGNED_OUT_NOTE = ("jobwatch's {label} window is not signed in, so jobwatch stopped searching {label}; sign in there "
                          "again (Settings, Signed-in sites).")
SEARCH_DONE = "Searched {label}: {jobs}, {passed} passed your filters"
SEARCH_DONE_LI = ("Searched LinkedIn: {jobs}, {passed} sent to jobwatch's LinkedIn window, which checks each one against your "
                  "filters before it applies")
SEARCH_STOPPED = {"challenge": "{label} showed a security check and pauses for %d hours" % (sessions.PAUSE_S // 3600),
                  "signed_out": "jobwatch's {label} window is not signed in",
                  "layout": "jobwatch did not recognise the {label} search page",
                  "time": "a search stops after %d minutes" % (SEARCH_MAX_S // 60),
                  "stopped": "applying stopped, {label} or Auto mode was switched off, or the applying hours ended",
                  "frozen": "a {label} page stopped answering",
                  "error": "a {label} page could not be read",
                  "no_browser": "no browser could start"}

# Read from the address and from short headings, alert regions and the page title (apply.linkedin._notice_text), never from the
# job description. A path segment, not a word inside a job's own address ("/jobs/sign-in-engineer-1" is not a sign-in page).
_SEG = r"(?=[/?#]|$)"
CHALLENGE_URL_RE = re.compile(r"/(checkpoint|captcha|challenge|cdn-cgi/challenge-platform)" + _SEG, re.I)
SIGNED_OUT_URL_RE = re.compile(r"/(login|log-in|signin|sign-in|sign_in|nlogin|auth|authwall|account/login|uas/login)" + _SEG,
                               re.I)
CHALLENGE_RE = re.compile(r"access denied|you have been blocked|unusual traffic|rate limit(ed)?\b|are you a robot|"
                          r"verify (that )?you are (a )?human|press (and|&) hold", re.I)
SIGNED_OUT_RE = re.compile(r"(sign|log) ?in to (view|see|apply|continue)|please (sign|log) ?in|you.re signed out|"
                           r"you are signed out|session (has )?expired|join (now )?to (see|view|apply)", re.I)
SIGN_IN_NAME_RE = re.compile(r"^\s*(sign ?in|log ?in)\s*$", re.I)
TURNSTILE_JS = _runner._TURNSTILE_JS     # a visible Turnstile box (runner._gate checks it too)


class Result(NamedTuple):
    status: str
    note: str
    external: str = ""        # the job's Apply control leads to this address on another site
    pause: bool = False       # a security check showed: pause the site
    signed_out: bool = False  # the site's window is not signed in


class NoBrowser(RuntimeError):
    pass


class _Frozen(RuntimeError):
    """A page call with a time limit of its own ran out (_Timed): the page's own thread does not answer."""


SubmitRefused = _lil.SubmitRefused      # on_record("submitting") raises it when Submit is not allowed: the flow must not press


def _engine():
    from . import engine
    return engine


def _aq():
    from . import applyqueue
    return applyqueue


def as_result(value: Any) -> Result:
    if isinstance(value, Result):
        return value
    if hasattr(value, "status"):
        return Result(str(value.status), str(getattr(value, "note", "") or ""), str(getattr(value, "external", "") or ""),
                      bool(getattr(value, "pause", False)), bool(getattr(value, "signed_out", False)))
    if isinstance(value, (tuple, list)) and len(value) >= 2:
        return Result(str(value[0]), str(value[1] or ""))
    return Result("ERROR", "the site flow gave no result")


def claims(store, job: Optional[Dict[str, Any]]) -> bool:
    """The job belongs to a signed-in site's lane: its site is on and is not LinkedIn."""
    if not job:
        return False
    site = sessions.site_for_job(job)
    return bool(site) and site != _li.SOURCE and sessions.is_on(store, site)


# ------------------------------------------------------------------------------------------------------- the page
def _count(page, selector: str) -> int:
    try:
        return int(page.locator(selector).count())
    except _Frozen:
        raise
    except Exception:
        return 0


def _sign_in_buttons(page) -> int:
    n = 0
    for role in ("link", "button"):
        try:
            n += int(page.get_by_role(role, name=SIGN_IN_NAME_RE).count())
        except _Frozen:
            raise
        except Exception:
            continue
    return n


def page_state(url: str, text: str, password_fields: int = 0, sign_in_buttons: int = 0) -> str:
    """"challenge" | "signed_out" | "" from the address, the short notice text, password fields and "Sign in" controls."""
    path, t = _runner.urlsplit_path(url or ""), text or ""
    if CHALLENGE_URL_RE.search(path) or CHALLENGE_RE.search(t) or _li.CHALLENGE_RE.search(t) or _runner.CHALLENGE_RE.search(t):
        return "challenge"
    if SIGNED_OUT_URL_RE.search(path) or password_fields or sign_in_buttons or SIGNED_OUT_RE.search(t) \
            or _runner.LOGIN_RE.search(t):
        return "signed_out"
    return ""


def _markers(site: str) -> Dict[str, Tuple[str, ...]]:
    """The search adapter's signed-in markers for a known board ({"signed_in": css, "signed_out": css}), {} without one."""
    if site not in sessions.SITES or importlib.util.find_spec(__package__ + ".apply.sitesearch") is None:
        return {}
    try:
        from .apply import sitesearch
        got = sitesearch.signed_in_markers(site) or {}
        return {k: tuple(got.get(k) or ()) for k in ("signed_in", "signed_out")} if isinstance(got, dict) else {}
    except Exception:
        return {}


def visible_check(page) -> bool:
    """A CAPTCHA or Turnstile box the person would have to answer shows: a visible captcha frame (runner._CAPTCHA_JS) or an
    unanswered Turnstile whose box is visible (TURNSTILE_JS). A passive Turnstile (a script and an empty hidden answer field,
    as on Wellfound and Cutshort) is neither."""
    for js in (_runner._CAPTCHA_JS, TURNSTILE_JS):
        try:
            if page.evaluate(js):
                return True
        except _Frozen:
            raise
        except Exception:
            continue
    return False


def read_state(page, site: str, titles: Tuple[str, ...] = ()) -> Tuple[str, str]:
    """(page_state of what the page shows now, the notice text it was read from). A visible CAPTCHA or Turnstile box is a
    security check (visible_check); a known board's signed-out markers count."""
    text = _li._notice_text(page, titles)
    st = page_state(str(getattr(page, "url", "") or ""), text, _count(page, PASSWORD_CSS), _sign_in_buttons(page))
    if not st and visible_check(page):
        st = "challenge"
    if not st and any(_count(page, sel) for sel in _markers(site).get("signed_out", ())):
        st = "signed_out"
    return st, text


def _closed(text: str) -> bool:
    return bool(_runner.CLOSED_RE.search(text or "") or _li.CLOSED_RE.search(text or "") or _guards.closed_text(text or ""))


def _applied(text: str) -> bool:
    return bool(_runner.ALREADY_RE.search(text or "") or _li.APPLIED_RE.search(text or ""))


# ---------------------------------------------------------------------------------------------------- the defaults
@contextlib.contextmanager
def open_window(profile_dir: str):
    """A visible persistent browser context on `profile_dir` (runner.launch_browser: Chrome, else the bundled Chromium; no
    stealth of any kind), closed on exit. Raises NoBrowser when none can start."""
    sp = _runner._load_playwright()
    if sp is None:
        raise NoBrowser(_runner.PLAYWRIGHT_HINT)
    with sp() as pw:
        try:
            ctx = _runner.launch_browser(pw, False, profile_dir)
        except RuntimeError as e:
            raise NoBrowser(str(e)) from None
        try:
            yield ctx
        finally:
            try:
                ctx.close()
            except Exception:
                pass


def _is_verify_note(note: Any) -> bool:
    """generic.is_verify_note (imported here, not at the top: generic imports runner, which this module also uses)."""
    try:
        from .apply import generic
        return generic.is_verify_note(note)
    except Exception:
        return False


def default_flow(page, job, answers, **kw) -> Result:
    """apply/siteflows.run when that module exists, else NEEDS_HUMAN NO_FLOW_NOTE."""
    if importlib.util.find_spec(__package__ + ".apply.siteflows") is None:
        return Result("NEEDS_HUMAN", NO_FLOW_NOTE.format(label=sessions.label_of(kw.get("site", ""))))
    from .apply import siteflows
    return as_result(siteflows.run(page, job, answers, **kw))


def _first_page(ctx):
    pages = list(getattr(ctx, "pages", []) or [])
    return pages[0] if pages else ctx.new_page()


def _open_pages(ctx) -> list:
    out = []
    for p in list(getattr(ctx, "pages", []) or []):
        try:
            if not p.is_closed():
                out.append(p)
        except Exception:
            continue
    return out


def sign_in_window(opener, profile_dir: str, url: str, *, should_stop: Optional[Callable[[], bool]] = None,
                   done: Optional[threading.Event] = None, wait_s: float = SIGNIN_WAIT_S, poll_s: float = 1.0) -> Tuple[bool, str]:
    """Open the site's window on `url` and wait until the owner closes it, `done` is set (I'm signed in) or `wait_s` passes. The
    owner signs in there; jobwatch types nothing, presses nothing and reads nothing on that page."""
    try:
        with opener(profile_dir) as ctx:
            _first_page(ctx).goto(url, wait_until="domcontentloaded", timeout=60000)
            end = time.monotonic() + wait_s
            while time.monotonic() < end and not (should_stop is not None and should_stop()):
                if (done is not None and done.is_set()) or not _open_pages(ctx):
                    break
                if done is not None:
                    done.wait(poll_s)
                else:
                    time.sleep(poll_s)
    except NoBrowser as e:
        return False, str(e)
    except Exception as e:
        return False, f"{type(e).__name__}: {str(e)[:160]}"
    return True, "the window was closed"


def record_sign_in(store, site: str, profile_dir: str, page_url: str = "", mgr: Optional["Lanes"] = None) -> str:
    """After the owner's sign-in window closed (or I'm signed in), every signed-in site's (LinkedIn's too): the manager's checker
    (check_signed_in) reads the site's home address once in its window, and the answer is recorded: signed in (its parked
    jobs go back, resume_parked), still signed out, or a security check (the site pauses). -> that answer. Raises what the
    checker or the store raises."""
    mgr = LANES if mgr is None else mgr
    label = sessions.label_of(site)
    got = mgr.checker(mgr.opener, profile_dir, site, sessions.home_address(store, site, page_url))
    if got == "signed_in":
        sessions.mark_signed_in(store, site)
        store.log_event("info", f"jobwatch's {label} window is signed in: {label} jobs can start")
        resume_parked(store, site)
    elif got == "signed_out":
        sessions.mark_signed_out(store, site)
        store.log_event("warn", f"jobwatch's {label} window is still not signed in: {label} jobs wait")
    elif got == "challenge":
        sessions.pause(store, site, time.time())
        store.log_event("warn", f"{label} showed a security check after you signed in: applying on {label} is paused for "
                                f"{sessions.PAUSE_S // 3600} hours")
    return got


def check_signed_in(opener, profile_dir: str, site: str, url: str) -> str:
    """Open `url` (the site's home address) once in its window and read it: "signed_in" when no sign-in wall, password field or
    "Sign in" control shows (and a known board's signed-in marker shows, when its search adapter has one), "signed_out",
    "challenge", or "" when it could not be read (also a page whose own thread does not answer within ANSWER_MS: _Timed)."""
    try:
        with opener(profile_dir) as ctx:
            page = _first_page(ctx)
            page.goto(url, wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(SETTLE_MS)
            timed = _Timed(page, ANSWER_MS)
            st, _text = read_state(timed, site)
            if st:
                return st
            want = _markers(site).get("signed_in", ())
            if want and not any(_count(timed, sel) for sel in want):
                return "signed_out"
            return "" if timed.frozen else "signed_in"
    except Exception:
        return ""


# ------------------------------------------------------------------------------------------------------- one run
def _on_site(url: str, address: str, site: str) -> bool:
    """siteflows.on_site (True when that rule is not there)."""
    try:
        from .apply import siteflows
        return bool(siteflows.on_site(url, address, site))
    except (ImportError, AttributeError):
        return True


class _Watch:
    """The should_stop handed to the flow: the lane's own, and a password field on a page of this job's site (a sign-in page
    shows; another host's sign-in box, after the Apply control led there, is not this site's). `pressed`: a Submit marker of
    this run was written (a control may have sent something)."""

    def __init__(self, should_stop: Optional[Callable[[], bool]], address: str = "", site: str = ""):
        self.should_stop, self.page, self.password, self.pressed = should_stop, None, False, False
        self.address, self.site = address, site

    def here(self) -> bool:
        """The page is on this job's site (no page yet, or a watch told no address and no site, counts as here)."""
        if self.page is None or not (self.address or self.site):
            return True
        return _on_site(str(getattr(self.page, "url", "") or ""), self.address, self.site)

    def __call__(self) -> bool:
        if self.should_stop is not None and self.should_stop():
            return True
        if self.page is not None and not self.password and self.here() and _count(self.page, PASSWORD_CSS):
            self.password = True
        return self.password


def run(job: Dict[str, Any], answers: Dict[str, Any], *, site: str, address: str, auto_submit: bool, practice: bool,
        profile_dir: str, opener: Callable, flow: Callable, on_event: Callable[[str, str], None] = lambda level, msg: None,
        on_record: Optional[Callable[[str, Any], None]] = None, should_stop: Optional[Callable[[], bool]] = None,
        check_job: Optional[Callable[[Dict[str, str], str], Optional[Tuple[str, str]]]] = None, store: Any = None) -> Result:
    """One job in the site's window: open `address`, stop on a security check, a page of another host (a vendor jobwatch
    fills: Result.external, the job goes there; else NEEDS_HUMAN) or of another job (nothing read from it), a sign-in page, a
    closed posting or "already applied", else hand the page to `flow` with the address it was opened at (`expected_url`) and
    `store` (the flow reads the site's probe state there). After a press only the flow may say the site asked for a sign-in
    (nothing was sent then); a sign-in page the lane reads after a press marks the site signed out and the job keeps its
    outcome. A FILLED outside practice then waits in the open window for the owner (wait_for_owner). Never raises."""
    label = sessions.label_of(site)
    if should_stop is not None and should_stop():
        return Result("ERROR", _runner.STOPPED_NOTE)
    watch = _Watch(should_stop, address, site)

    def record(kind, data):
        got = on_record(kind, data) if on_record is not None else None     # raises when Submit is refused: nothing pressed
        if kind == "submitting" and got is not False:
            watch.pressed = True
        elif kind == "nothing_sent":        # the flow: that press sent nothing
            watch.pressed = False
        return got

    try:
        with opener(profile_dir) as ctx:
            page = _first_page(ctx)
            got = _browse(page, job, answers, site, label, address, auto_submit, practice, flow, on_event, record, watch,
                          check_job, store)
            if got.status == "FILLED" and not practice:
                got = wait_for_owner(page, got, label=label, on_event=on_event, on_record=record, should_stop=should_stop,
                                     this_job=lambda url: _same_job(url, job, address, site),
                                     titles=_runner._titles_of(job))
            return got
    except NoBrowser as e:
        on_event("warn", str(e))
        return Result("NO_BROWSER", str(e))
    except Exception as e:
        on_event("error", f"{type(e).__name__}: {e}")
        return Result("ERROR", f"{type(e).__name__}: {str(e)[:200]}")


def _landed(page, job, address: str, site: str) -> Optional[Result]:
    """Right after the lane's own open: the page left the job's site (siteflows.on_site) -> SKIPPED with `external` when it is
    a vendor jobwatch fills (the job goes there, as an Apply button leading there does), else the flow's NEEDS_HUMAN; it
    shows another job of the site (siteflows.same_job) -> NEEDS_HUMAN; None while it is this job's page (or those rules are
    not there)."""
    try:
        from .apply import siteflows
        url = str(getattr(page, "url", "") or "")
        if not siteflows.on_site(url, address, site):
            if _li.fillable_vendor(url):
                return Result("SKIPPED", "", external=url)
            return Result("NEEDS_HUMAN", _runner.MOVED_NOTE.format(host=_runner._hostname(url) or "another site"))
        if siteflows.same_job(url, address, site, siteflows.own_keys(job, address, site)) is False:
            return Result("NEEDS_HUMAN", siteflows.OTHER_JOB_NOTE)
    except (ImportError, AttributeError):
        return None
    return None


def _same_job(url: str, job, address: str, site: str) -> bool:
    """Is the page at `url` this job's, or one that names no other job of the site (siteflows.names_other_job: a confirmation
    page such as /jobs/thank-you, or this job's form at /jobs/apply?jobId=<its id>)?"""
    try:
        from .apply import siteflows
        return not siteflows.names_other_job(url, address, site, siteflows.own_keys(job, address, site))
    except Exception:
        return True


def _owner_note(note: str, tail: str) -> str:
    return (note or "").rstrip(". ") + tail


def wait_for_owner(page, got: Result, *, label: str, on_event: Callable[[str, str], None],
                   on_record: Optional[Callable[[str, Any], None]] = None, should_stop: Optional[Callable[[], bool]] = None,
                   seconds: Optional[float] = None, this_job: Optional[Callable[[str], bool]] = None,
                   titles: Tuple[str, ...] = ()) -> Result:
    """A fill left to the owner (Review mode, a site handed over after its probe, any other FILLED outside practice): the
    window stays open up to `seconds` (OWNER_WAIT_S; the "waiting" record tells the lane, which holds the site's next job) for
    the owner to check the form and press Submit there. jobwatch presses nothing and types nothing meanwhile. The owner's
    own Submit counts by the person-completed rule (runner.wait_for_outcome with an armed watch: a form request seen, then
    the site's confirmation): SUBMITTED BY_YOU_NOTE with the "confirmation" record. Else FILLED, its note saying the window
    was closed by the owner, by the time limit or by a stop. `this_job(url)` (when given) tells this job's pages from another
    job's: once the window showed another job of the site, a confirmation is not this job's (FILLED, OWNER_ELSEWHERE_NOTE). A
    page whose text cannot be read now leaves `got` as it is."""
    seconds = OWNER_WAIT_S if seconds is None else float(seconds)
    before = _runner._body(page)
    if before is None or seconds <= 0 or not _runner._emit(on_record, "waiting", {"seconds": seconds}):
        return got                          # nothing to wait on, or the lane lets no window wait on this run
    start = str(getattr(page, "url", "") or "")
    watch = _runner._Watch(lambda _url: True, "")
    watch.attach(page)
    watch.arm(start)
    elsewhere: List[str] = []

    def nav(frame) -> None:                 # the window showed another job of the site (the owner went there)
        try:
            url = str(frame.url or "")
            if this_job is not None and frame.parent_frame is None and url and not this_job(url):
                elsewhere.append(url)
        except Exception:
            pass

    try:
        page.on("framenavigated", nav)
    except Exception:
        pass
    try:
        on_event("alert", OWNER_READY_EVENT.format(label=label))
        outcome = _runner.wait_for_outcome(page, seconds, on_event, start, "", bool(_runner.SUCCESS_RE.search(before)),
                                           should_stop=should_stop, start_text=before or "", watch=watch, titles=titles)
    except _runner._Stopped:
        return got._replace(note=_owner_note(got.note, OWNER_STOPPED_NOTE.format(label=label)))
    except Exception:
        return got._replace(note=_owner_note(got.note, OWNER_LOST_NOTE.format(label=label)))
    finally:
        _runner._listen(page, watch._request, False)
        try:
            page.remove_listener("framenavigated", nav)
        except Exception:
            pass
    if outcome == "success" and this_job is not None and (elsewhere or not this_job(str(getattr(page, "url", "") or ""))):
        on_event("warn", f"jobwatch's {label} window went to another {label} job while it waited: that confirmation is not "
                         "this job's")
        return got._replace(note=_owner_note(got.note, OWNER_ELSEWHERE_NOTE.format(label=label)))
    if outcome == "success":
        _runner._confirmed(page, on_record, start, by_you=True, posted=bool(watch.posts))
        on_event("info", f"you submitted the {label} application in jobwatch's window and {label} confirmed it")
        return Result("SUBMITTED", BY_YOU_NOTE)
    if outcome == "closed":
        return got._replace(note=_owner_note(got.note, OWNER_CLOSED_NOTE.format(label=label)))
    return got._replace(note=_owner_note(got.note, OWNER_TIMEOUT_NOTE.format(label=label, minutes=int(round(seconds / 60)))))


def _browse(page, job, answers, site, label, address, auto_submit, practice, flow, on_event, on_record, watch,
            check_job, store=None) -> Result:
    titles = tuple(t for t in (str(job.get("title") or ""),) if t and not sessions.placeholder(job))
    challenge = Result("NEEDS_HUMAN", CHALLENGE_NOTE.format(label=label), pause=True)
    signed_out = Result("NEEDS_HUMAN", sessions.signed_out_note(site), signed_out=True)
    try:
        _runner._check_stop(watch.should_stop)
        on_event("info", f"opening {address} in jobwatch's {label} window")
        _runner._emit(on_record, "opened", {"url": address})
        try:
            page.goto(address, wait_until="domcontentloaded", timeout=60000)
        except Exception as e:
            from .apply import siteflows
            if siteflows.offline(e, address):
                on_event("warn", f"{_runner._hostname(address)} does not answer (the site is offline): nothing was pressed")
                return Result("ERROR", siteflows.OFFLINE_NOTE.format(host=_runner._hostname(address)))
            raise
        page.wait_for_timeout(SETTLE_MS)
        _runner._check_stop(watch.should_stop)
        st, text = read_state(page, site, titles)
        if st == "challenge":
            on_event("warn", f"{label} shows a security check: left for you, {label} pauses")
            return challenge
        moved = _landed(page, job, address, site)       # another host's or another job's words (a sign-in box too) are not this job's
        if moved is not None:
            there = _runner._hostname(page.url)
            on_event("info" if moved.external else "warn",
                     f"the {label} job's address led to {there}, a form jobwatch fills: the job goes there" if moved.external
                     else f"the {label} job's address led to another page ({there}): left for you, nothing was read or pressed")
            return moved
        if st == "signed_out":
            on_event("warn", f"jobwatch's {label} window is not signed in: left for you")
            return signed_out
        if _closed(text):
            return Result("SKIPPED", CLOSED_NOTE.format(label=label))
        if _applied(text):
            return Result("SKIPPED", APPLIED_NOTE.format(label=label))
        watch.page = page
        got = as_result(flow(page, job, answers, site=site, auto_submit=auto_submit, practice=practice, on_event=on_event,
                             on_record=on_record, should_stop=watch, check_job=check_job, expected_url=address, store=store))
    except _runner._Stopped:
        got = Result("ERROR", _runner.STOPPED_NOTE)
    sent = got.status in ("SUBMITTED", "UNCONFIRMED")

    def out_after_press() -> Result:
        # a press was made: only the flow can tell that nothing was sent, so the job keeps the flow's outcome (a press with an
        # error after it is maybe sent) and the site is only marked signed out
        on_event("warn", f"jobwatch's {label} window shows a sign-in page after a press: the job keeps its outcome")
        if store is not None:
            sessions.note_signed_out(store, site)
        return got

    if watch.password and not sent:
        if watch.pressed:
            return out_after_press()
        on_event("warn", f"{label} asks to sign in (a password field showed): left for you")
        return signed_out
    if got.pause or got.signed_out:
        return got
    if not watch.here():        # the flow went to another host (Result.external, a moved page): its page is not this site's
        return got
    try:
        if _is_verify_note(got.note):
            # the flow read a code or verification box as this job's own step: never a sign-out, and its code wording is no
            # security check; only a CAPTCHA or Turnstile box showing beside it pauses the site
            st = "challenge" if visible_check(page) else ""
        else:
            st, _text = read_state(page, site, titles)
    except Exception:
        st = ""
    if st == "challenge":
        return got._replace(pause=True) if sent or watch.pressed else challenge
    if st == "signed_out" and got.status in ("NEEDS_HUMAN", "ERROR"):
        return out_after_press() if watch.pressed else signed_out
    return got


# ------------------------------------------------------------------------------------------------------- the search
class _TimedLoc:
    """A locator of a _Timed page: count() (Playwright gives it no time limit) first asks the page's thread with a timed call,
    so a frozen page raises _Frozen instead of holding the count; nth, first, inner_text and the rest are the locator's own
    (those take a time limit)."""

    def __init__(self, timed: "_Timed", loc):
        self._timed, self._loc = timed, loc

    def __getattr__(self, name: str) -> Any:
        return getattr(self._loc, name)

    def count(self) -> int:
        self._timed._call("() => 1")
        return self._loc.count()


class _Timed:
    """A result page whose evaluate and title calls have a time limit of their own: they go through page.wait_for_function
    (Playwright enforces its timeout even when the page's thread is frozen; evaluate and title have none), and so does the
    check before every locator count (_TimedLoc). When it runs out, `frozen` is set and _Frozen is raised, at once for every
    later call. Every other attribute is the page's own; a page without wait_for_function (the test fakes) is asked
    directly."""

    def __init__(self, page, timeout_ms: int):
        self._page, self._ms, self.frozen = page, max(1, int(timeout_ms)), False

    def __getattr__(self, name: str) -> Any:
        return getattr(self._page, name)

    def _call(self, js: str, arg: Any = None) -> Tuple[Any, bool]:
        wait = getattr(self._page, "wait_for_function", None)
        if wait is None:
            return None, False
        if self.frozen:
            raise _Frozen("the page stopped answering")
        try:
            handle = wait("(arg) => ({v: (%s)(arg)})" % js, arg=arg, timeout=self._ms, polling=100)
        except Exception as e:
            if isinstance(e, TimeoutError) or type(e).__name__ == "TimeoutError":
                self.frozen = True
                raise _Frozen(str(e)[:120]) from None
            raise
        try:
            got = handle.json_value()
        finally:
            try:
                handle.dispose()
            except Exception:
                pass
        return (got.get("v") if isinstance(got, dict) else None), True

    def evaluate(self, js: str, arg: Any = None) -> Any:
        got, timed = self._call(js, arg)
        return got if timed else self._page.evaluate(js, arg)

    def title(self) -> str:
        got, timed = self._call("() => document.title")
        return str(got or "") if timed else self._page.title()

    def locator(self, selector: str, **kw: Any) -> _TimedLoc:
        return _TimedLoc(self, self._page.locator(selector, **kw))

    def get_by_role(self, role: str, **kw: Any) -> _TimedLoc:
        return _TimedLoc(self, self._page.get_by_role(role, **kw))


def search_state(page, key: str, requested: str = "", status: int = 0) -> str:
    """"challenge" | "signed_out" | "" for a result page in the site's window: sitesearch.page_state (the block first) from the
    address, the title and the short notice text (headings and alert regions, never the result list), password fields and
    "Sign in" controls, the address the lane loaded and the response status; then a visible CAPTCHA or Turnstile box
    (visible_check), then the board's signed-out markers. A _Timed page that stops answering raises _Frozen."""
    try:
        title = str(page.title() or "")
    except _Frozen:
        raise
    except Exception:
        title = ""
    st = _ss.page_state(key, str(getattr(page, "url", "") or ""), title, _li._notice_text(page), _count(page, PASSWORD_CSS),
                        _sign_in_buttons(page), requested=requested, status=status)
    if st:
        return st
    if visible_check(page):
        return "challenge"
    return "signed_out" if any(_count(page, sel) for sel in _markers(key).get("signed_out", ())) else ""


def answering(page, timeout_ms: int = ANSWER_MS) -> bool:
    """The page's own thread answers within `timeout_ms`, asked with a Playwright call that has a time limit of its own
    (page.evaluate, title and count have none, so a frozen page would hold them forever). A page without that call (the test
    fakes) counts as answering."""
    try:
        wait = getattr(page.locator("html"), "wait_for", None)
    except Exception:
        return False
    if wait is None:
        return True
    try:
        wait(state="attached", timeout=timeout_ms)
        return True
    except Exception:
        return False


def _hhmm(epoch: float) -> str:
    return datetime.fromtimestamp(epoch).strftime("%H:%M")


def cap_resume_text(store) -> str:
    """When a site's daily count starts over: "midnight", or the start of the applying hours when they run past midnight
    (counts.cap_day). Never raises."""
    try:
        at = _counts.cap_day(store) + timedelta(days=1)
        return "midnight" if (at.hour, at.minute) == (0, 0) else at.strftime("%H:%M")
    except Exception:
        return "midnight"


def _search_block(store, key: str, now: float) -> Tuple[str, Any]:
    """(why `key` must not be searched now, else "", the owner's profile): the rules that also stop a run already going (a
    search board, on, signed in, not paused, Auto mode, the applying hours). Practice mode searches too."""
    site, label = sessions.SITES.get(key), sessions.label_of(key)
    if site is None or not site.search or key not in _ss.ADAPTERS:
        return SEARCH_NONE.format(label=label), None
    d = sessions.get(store, key)
    if d["state"] != "on":
        return NOT_ON.format(label=label), None
    if sessions._out(d):
        return SEARCH_SIGNED_OUT.format(label=label), None
    if d["paused_until"] > now:
        return SEARCH_PAUSED.format(label=label, at=_hhmm(d["paused_until"])), None
    eng = _engine()
    try:
        profile = eng.load_profile(strict=True) if eng.profile_exists() else eng.Profile()
    except Exception:
        return eng.PROFILE_UNREADABLE_TEXT, None
    if eng.auto_mode(profile) != "auto":
        return SEARCH_AUTO_ONLY.format(label=label), None
    window = eng.apply_window_text(store)
    if window:
        return SEARCH_HOURS.format(label=label, window=window), None
    return "", profile


def search_reason(store, key: str, *, manual: bool = False, now: Optional[float] = None) -> str:
    """Why `key` must not be searched now ("" when it may): _search_block, at most sitesearch.RUNS_PER_DAY runs today, at least
    SEARCH_EVERY_S after the last run (not for `manual`, the Settings button), a search page for the owner's roles and places,
    a browser. The lane must also be idle (Lanes.start_search). Opens nothing."""
    now = time.time() if now is None else float(now)
    why, profile = _search_block(store, key, now)
    if why:
        return why
    label = sessions.label_of(key)
    if sessions.searches_today(store, key, now) >= _ss.RUNS_PER_DAY:
        return SEARCH_RUNS.format(label=label)
    age = sessions.last_search_age_s(store, key, now)
    if not manual and age < SEARCH_EVERY_S:
        return SEARCH_SPACED.format(label=label, at=_hhmm(now - age), next=_hhmm(now - age + SEARCH_EVERY_S))
    if not _ss.plan_pages(key, profile):
        return SEARCH_NO_PAGES.format(label=label)
    if _engine().browser_missing():
        return NO_BROWSER
    return ""


def _query_pages(key: str, profile) -> List[List[str]]:
    """sitesearch.plan_pages grouped by query, in order (a page that adds no new job ends its query's later pages)."""
    a, planned, used, out = _ss.ADAPTERS[key], _ss.plan_pages(key, profile), set(), []
    for words, place in _ss.queries(profile):
        group = []
        for n in range(1, a.max_pages + 1):
            url = a.search_url(words, place, n)
            if not url:
                break
            if url in planned and url not in used:
                used.add(url)
                group.append(url)
        if group:
            out.append(group)
    return out


def _status(resp) -> int:
    try:
        return int(getattr(resp, "status", 0) or 0)
    except (TypeError, ValueError):
        return 0


def _passes(eng, row: Dict[str, Any], profile) -> bool:
    """A stored job Auto mode's candidate selection may queue by the owner's filters (every fit tier, sessions.wide)."""
    return bool(row) and not eng.auto_fit_block(sessions.wide(profile), row.get("tier"), row.get("score"), eng.undecided(row),
                                                eng.hard_mismatch(row)) \
        and not eng.excluded_word(profile, row.get("title")) and not eng.too_old(row, profile, eng.clock())


def _store_found(store, profile, jobs: list) -> Dict[str, int]:
    """Score and store the found jobs as the watch cycles do (the matcher's Fit, Store.upsert_jobs); nothing is queued here:
    Auto mode's candidate selection (engine._kick_sessions) queues them by its own rules. -> new rows, how many of them pass
    the owner's filters."""
    if not jobs:
        return {"new": 0, "passed": 0}
    eng = _engine()
    score = eng._scorer(profile, eng.company_domain_map(store))
    pairs = []
    for j in jobs:
        try:
            pairs.append((j, score(j)))
        except Exception:
            continue
    ids = store.upsert_jobs([j for j, _ in pairs], [f for _, f in pairs]) if pairs else []
    return {"new": len(ids), "passed": sum(1 for i in ids if _passes(eng, store.get_job(i) or {}, profile))}


def _store_linkedin(store, profile, jobs: list) -> Dict[str, int]:
    """LinkedIn: each job not stored before goes through linkedinlane.add_link(wide=True), which stores it and hands it to
    LinkedIn's lane (that reads its page and checks the owner's filters before anything is filled). A job stored before is
    left to the engine's own rules. -> new jobs, how many of them wait in LinkedIn's lane."""
    new = sent = 0
    if not _li.enabled(store):
        return {"new": 0, "passed": 0}
    for j in jobs:
        if store.job_id_for_key(j.key) is not None:
            continue
        got = _lil.add_link(store, profile, j.url, wide=True)
        jid = (got.get("jobs") or [{}])[0].get("id")
        if got.get("status") != "found" or jid is None:
            continue
        new += 1
        sent += int(jid) in _lil.LANE.live_ids()
    return {"new": new, "passed": sent}


def _search_text(key: str, label: str, new: int, passed: int, stopped: str) -> str:
    jobs = "1 new job" if new == 1 else f"{new} new jobs"
    text = (SEARCH_DONE_LI if key == _li.SOURCE else SEARCH_DONE).format(label=label, jobs=jobs, passed=passed)
    why = SEARCH_STOPPED.get(stopped)
    return text + (f" (stopped early: {why.format(label=label)})" if why else "")


def search_run(store, key: str, profile, *, opener: Callable, profile_dir: str, should_stop: Callable[[], bool],
               wait: Callable[[float], Any], clock: Callable[[], float] = time.monotonic,
               loads: Optional[Dict[str, Any]] = None) -> dict:
    """One search run of `key` in its own window (docs/SESSIONS.md, Search): the pages of sitesearch.plan_pages in order, at
    least sitesearch.MIN_GAP_S apart (also from the last run's last load, `loads`), at most SEARCH_MAX_S in all. Each page is
    read (search_state) before anything is collected: a security check pauses the site for sessions.PAUSE_S and stops; a
    sign-in wall marks the site signed out and stops. A page without a job link stops an UNVERIFIED site for this run
    (LAYOUT_NOTE, logged once, no other rule is tried); on a verified site it ends that query. The adapter's more_button is
    pressed at most MORE_PRESSES times per page (also MIN_GAP_S apart), each press read and collected again. Jobs are kept
    once per site id. The window closes, then the jobs are stored (_store_found; LinkedIn: _store_linkedin) and one event
    tells what the run did. `wait(seconds)` returns early when the run is told to stop. -> the summary dict. Never raises."""
    label, a = sessions.label_of(key), _ss.ADAPTERS[key]
    loads = {"at": None} if loads is None else loads
    out: Dict[str, Any] = {"ran": True, "site": key, "label": label, "reason": "", "pages": 0, "presses": 0, "found": 0,
                           "new": 0, "passed": 0, "stopped": "", "message": ""}
    seen: Dict[str, Any] = {}
    end = clock() + SEARCH_MAX_S

    def ready() -> str:
        while True:
            if should_stop():
                return "stopped"
            left, last = end - clock(), loads.get("at")
            gap = 0.0 if last is None else float(last) + _ss.MIN_GAP_S - clock()
            if left <= 0 or gap >= left:
                return "time"
            if gap <= 0:
                return ""
            wait(gap)

    def limit_ms() -> int:
        return int(max(1.0, min(ANSWER_MS / 1000.0, end - clock())) * 1000)

    def frozen() -> str:
        store.log_event("warn", f"a {label} search page stopped answering: jobwatch closed its window")
        return "frozen"

    def blocked(page, url: str, status: int) -> str:
        if not answering(page, limit_ms()):
            return frozen()
        try:
            st = search_state(_Timed(page, limit_ms()), key, url, status)
        except _Frozen:
            return frozen()
        if st == "challenge":
            sessions.pause(store, key, time.time())
            store.log_event("warn", SEARCH_CHALLENGE_NOTE.format(label=label))
        elif st == "signed_out":
            sessions.mark_signed_out(store, key)
            store.log_event("warn", SEARCH_SIGNED_OUT_NOTE.format(label=label))
        return st

    def take(got) -> int:
        n = 0
        for f in got:
            if f.site_id not in seen:
                seen[f.site_id] = f
                n += 1
        return n

    def collect(page) -> Optional[list]:
        timed = _Timed(page, limit_ms())
        got = _ss.collect(timed, key)
        return None if timed.frozen else got

    def walk(page) -> str:
        try:
            page.set_default_timeout(ANSWER_MS)     # every Playwright call that takes a time limit gets this one
        except Exception:
            pass
        for pages in _query_pages(key, profile):
            for url in pages:
                why = ready()
                if why:
                    return why
                resp = page.goto(url, wait_until="domcontentloaded", timeout=int(max(1.0, min(60.0, end - clock())) * 1000))
                loads["at"] = clock()
                out["pages"] += 1
                page.wait_for_timeout(SETTLE_MS)
                why = blocked(page, url, _status(resp))
                if why:
                    return why
                got = collect(page)
                if got is None:
                    return frozen()
                if not got:
                    if key in _ss.UNVERIFIED:
                        store.log_event("warn", _ss.LAYOUT_NOTE.format(label=label))
                        return "layout"
                    break
                added = take(got)
                for _press in range(_ss.MORE_PRESSES if a.more_button else 0):
                    try:
                        more_shown = _count(_Timed(page, limit_ms()), a.more_button)
                    except _Frozen:
                        return frozen()
                    if not more_shown:
                        break
                    why = ready()
                    if why:
                        return why
                    page.locator(a.more_button).first.click(timeout=_runner.ACTION_TIMEOUT_MS)
                    loads["at"] = clock()
                    out["presses"] += 1
                    page.wait_for_timeout(SETTLE_MS)
                    why = blocked(page, url, 0)
                    if why:
                        return why
                    found = collect(page)
                    if found is None:
                        return frozen()
                    more = take(found)
                    if not more:
                        break
                    added += more
                if not added:
                    break
        return ""

    stopped = ""
    try:
        try:
            with opener(profile_dir) as ctx:
                stopped = walk(_first_page(ctx))
        except NoBrowser as e:
            stopped = "no_browser"
            store.log_event("warn", str(e)[:300])
        except Exception as e:
            stopped = "error"
            store.log_event("warn", f"the {label} search stopped: {type(e).__name__}: {str(e)[:160]}")
        jobs = []
        for f in seen.values():
            try:
                jobs.append(_ss.found_to_job(f, key))
            except ValueError:
                continue
        out["found"] = len(jobs)
        try:
            got = _store_linkedin(store, profile, jobs) if key == _li.SOURCE else _store_found(store, profile, jobs)
            out.update(new=got["new"], passed=got["passed"])
        except Exception as e:
            stopped = stopped or "error"
            store.log_event("warn", f"could not store the jobs found on {label}: {type(e).__name__}")
        out["stopped"] = stopped
        out["message"] = _search_text(key, label, out["new"], out["passed"], stopped)
        store.log_event("info", out["message"])
    except Exception:
        out["stopped"] = out["stopped"] or "error"
    return out


def _not_run(key: str, why: str) -> dict:
    return {"ran": False, "site": key, "label": sessions.label_of(key), "reason": why, "pages": 0, "presses": 0, "found": 0,
            "new": 0, "passed": 0, "stopped": "", "message": why}


# ---------------------------------------------------------------------------------------------------------- the lane
class SessionLane(_lil.LinkedInLane):
    """One signed-in site's lane (see the module docstring). Public API as LinkedInLane, plus signed_in."""

    def __init__(self, site: str, mgr: "Lanes"):
        super().__init__()
        self.site, self.mgr = site, mgr
        self.key = "session:" + site
        self.label = sessions.label_of(site)
        self.queued_note = QUEUED_NOTE.format(label=self.label)
        self.thread_name = ("jobwatch-apply-" + site)[:60]
        self._done = threading.Event()
        self._offline: Tuple[float, str] = (0.0, "")     # (until, host): the site did not answer (OFFLINE_REASON)
        for name in ("sleep", "rng", "idle_exit_s", "poll_s", "job_timeout_s", "grace_s"):
            value = getattr(mgr, name, None)
            if value is not None:
                setattr(self, name, value)

    def _fmt(self, text: str, **kw: Any) -> str:
        return text.format(label=self.label, **kw)

    def _off_note(self, url: str) -> str:
        return f"{self._fmt(OFF_NOTE)}: {url}".rstrip(": ")

    # ---------------------------------------------------------------------------------------------- public API
    def submit(self, store, job_id: int, *, auto_submit: bool = False, extra_rules=None, origin: str = "ui",
               priority: bool = False, wide: bool = True) -> bool:
        """LinkedInLane.submit, refused while the site is not on."""
        if not sessions.is_on(store, self.site):
            return False
        return super().submit(store, job_id, auto_submit=auto_submit, extra_rules=extra_rules, origin=origin,
                              priority=priority, wide=True)

    def skip_waiting(self) -> int:
        """The site was switched off: every waiting job (not the running one, which stops before Submit by itself) is SKIPPED
        with OFF_NOTE and leaves the lane. How many."""
        with self._cond:
            dropped, self._queue = list(self._queue), []
            for it in dropped:
                self._done_locked(it[1])
            self._cond.notify_all()
        for store, job_id, *_ in dropped:
            try:
                store.set_application(job_id, "SKIPPED", self._off_note((store.get_job(job_id) or {}).get("url") or ""))
            except Exception:
                pass
        return len(dropped)

    def sign_in(self, store, url: str = "") -> str:
        """Open the site's window for the owner to sign in (a known board's sign-in page, else `url` or a waiting job's own
        address), in the background, until they close it or press I'm signed in (signed_in); then check_signed_in. "" when it
        opens, else why not."""
        return self._start(store, sessions.sign_in_address(store, self.site, url), url)

    def signed_in(self, store, url: str = "") -> str:
        """The owner pressed I'm signed in: the open sign-in window closes and the check runs; without one the check runs alone."""
        with self._cond:
            if self._signin is not None and self._signin.is_alive():
                self._done.set()
                self._cond.notify_all()
                return ""
        return self._start(store, "", url)

    def _start(self, store, url: str, page_url: str) -> str:
        if not sessions.is_on(store, self.site):
            return self._fmt(NOT_ON)
        if _engine().browser_missing():
            return NO_BROWSER
        with self._cond:
            if self._stop.is_set() or self.mgr._stopping:
                return _lil.STOPPING_SIGNIN
            if self._stuck_locked():
                return self._fmt(HANG_SIGNIN)
            if self._running_locked():
                return self._fmt(BUSY_SIGNIN)
            if self._signin is not None and self._signin.is_alive():
                return self._fmt(OPEN_SIGNIN)
            if self._search is not None:
                return self._fmt(_lil.SEARCH_SIGNIN)
            self._done = threading.Event()
            t = threading.Thread(target=self._sign_in, args=(store, url, page_url), name=("jobwatch-signin-" + self.site)[:60],
                                 daemon=True)
            self._signin = t
            t.start()
        return ""

    def _sign_in(self, store, url: str, page_url: str = "") -> None:
        profile = str(sessions.profile_dir(self.site))
        try:
            if url:
                ok, msg = self.mgr.signer(self.mgr.opener, profile, url, should_stop=self._stop.is_set, done=self._done)
                store.log_event("info" if ok else "warn", f"{self.label} sign-in window: {msg}"[:300])
                if not ok:
                    return
            if self._stop.is_set():
                return
            record_sign_in(store, self.site, profile, page_url, self.mgr)
        except Exception as e:
            try:
                store.log_event("warn", f"{self.label} sign-in window failed: {type(e).__name__}")
            except Exception:
                pass
        finally:
            with self._cond:
                self._cond.notify_all()

    # ------------------------------------------------------------------------------------------------- holds
    def _auto_hold(self, store) -> str:
        """Why Auto mode's jobs wait here now: the applying hours are closed (or a profile that cannot be read). Never raises."""
        eng = _engine()
        try:
            profile = eng.load_profile(strict=True) if eng.profile_exists() else eng.Profile()
        except Exception:
            return eng.PROFILE_UNREADABLE_TEXT
        try:
            if eng.paused(store):
                return eng.PAUSED_TEXT      # Pause holds what Auto mode sent, in every mode
            return eng.apply_window_text(store) if eng.auto_mode(profile) == "auto" else ""
        except Exception:
            return eng.WINDOW_CHECK_FAILED

    def _gap_range(self, store) -> tuple:
        try:
            p = _engine()._pacing(store)
            lo, hi = sorted((float(p["apply_gap_min"]), float(p["apply_gap_max"])))
            return max(0.0, lo), max(0.0, hi)
        except Exception:
            return 5.0, 15.0

    def _why_held(self, store) -> str:
        with self._cond:
            if self._stuck_locked():
                return self._fmt(HANG_REASON)
        if not sessions.is_on(store, self.site):
            return ""                       # taken jobs are recorded SKIPPED by _do
        d = sessions.get(store, self.site)
        if d["paused_until"] > time.time():
            return self._fmt(PAUSED_REASON, at=datetime.fromtimestamp(d["paused_until"]).strftime("%H:%M"))
        with self._cond:
            until, host = self._offline
            if until > time.time():
                return OFFLINE_REASON.format(host=host, at=_hhmm(until))
            if self._signin is not None and self._signin.is_alive():
                return self._fmt(SIGNIN_REASON)
            if self._search is not None:
                return self._fmt(_lil.SEARCH_REASON)
        if sessions._out(d):
            return self._fmt(SIGNED_OUT_REASON)
        cap = int(d["cap"])
        if cap <= 0:
            return self._fmt(CAP_OFF_REASON)
        if sessions.today(store, self.site) >= cap:
            return self._fmt(CAP_REASON, at=cap_resume_text(store))
        if _lil.cap_full(store):
            return _lil.global_cap_reason(store)
        if not self.mgr._room(self.site):
            return self._fmt(SITES_BUSY_REASON)
        return ""

    def _enter_run(self) -> str:
        return "" if self.mgr._enter(self.site) else self._fmt(SITES_BUSY_REASON)

    def _leave_run(self) -> None:
        self.mgr._leave(self.site)

    # ------------------------------------------------------------------------------------------------- one job
    def _do(self, store, job_id: int, auto_submit: bool, extra_rules, origin: str, slot: dict, stop: threading.Event,
            wide: bool = True) -> bool:
        """One job; True when Submit was really pressed (the gap applies after it)."""
        aq, eng, site = _aq(), _engine(), self.site
        job = store.get_job(job_id)
        if not job or job.get("state") == "dismissed":
            return False
        if not sessions.is_on(store, site):
            store.set_application(job_id, "SKIPPED", self._off_note(job.get("url") or ""))
            return False
        where = sessions.address(job)
        if sessions.site_for_job(job) != site or not where:
            store.set_application(job_id, "SKIPPED", self._fmt(MOVED_NOTE))
            return False
        api = eng.apply_api()
        answers = answers_for_job(api.load_answers() or {}, job)
        if extra_rules:
            answers["rules"] = list(extra_rules) + list(answers.get("rules") or [])
        profile = _guards.fresh_profile()
        auto = origin == "auto"
        submit, practice = bool(auto_submit), False
        if submit and auto:
            if eng.auto_mode(profile) != "auto":
                submit = False      # Auto mode's job after a switch to Review or Off: filled, never sent
            elif eng.practice_on(store):
                submit, practice = False, True
        if self._check(store, job_id, None, "", answers, profile, auto):
            return False
        with self._cond:
            slot.update(label=": ".join(x for x in (job.get("company") or "", job.get("title") or "") if x),
                        detail=f"opening the {self.label} job")
        aq._event(store, job_id, "started", f"started working on this {self.label} application")

        def set_detail(msg: str) -> None:
            with self._cond:
                slot["detail"] = str(msg)[:160]

        def on_event(level, msg):
            set_detail(msg)
            try:
                store.log_event(level, str(msg)[:300])
            except Exception:
                pass

        proof: Dict[str, Any] = {}
        limit = aq._job_timeout(store, aq.JOB_TIMEOUT_S if self.job_timeout_s is None else self.job_timeout_s)
        deadline = {"at": time.monotonic() + limit}
        run_state = {"abandoned": False}
        checked = {"done": not sessions.placeholder(job) and not eng.undecided(job)}     # Submit waits for check_job
        held: Dict[str, bool] = {}
        refused: Dict[str, str] = {}
        owner: Dict[str, str] = {}      # "hold": the hold text while the window waits for the owner (wait_for_owner)

        def stopped() -> bool:
            return stop.is_set() or aq._rejected(store, job_id) or not sessions.is_on(store, site) or sessions.paused(store, site)

        def on_record(kind, data):
            if kind == "waiting" and (run_state["abandoned"] or refused or held or stopped()):
                # no window waits for the owner on a run whose Submit the lane refused (the job goes back to waiting, so a
                # Submit of yours there would be lost), that was held, abandoned or stopped: runner._emit answers False
                raise SubmitRefused("the window does not wait for you on this run")
            if run_state["abandoned"] and kind != "submitting":
                return
            if kind == "opened":
                url = _record.safe_url((data or {}).get("url"))
                aq._event(store, job_id, "opened", f"opened {url}" if url else f"opened the {self.label} job", {"url": url})
                return
            if kind == "waiting":       # only the person is awaited now: the time limit makes room for them
                seconds = float((data or {}).get("seconds") or _runner.HUMAN_WAIT_S)
                deadline["at"] = max(deadline["at"], time.monotonic() + seconds + WAIT_MARGIN_S)
                with self._cond:        # the site's next job waits for the owner too
                    owner["hold"] = self._hold = self._fmt(OWNER_WAIT_REASON, at=_hhmm(time.time() + seconds))
                aq._notify_outcome(job, job_id, "FILLED", "")
                return
            if kind == "submitting":
                again = "submitting" in proof      # a control of this application was pressed after an earlier marker
                if not submit or practice or (not auto and eng.practice_on(store)) or not checked["done"] or stopped() or held:
                    if again:
                        refused["after"] = self._fmt(STOPPED_WHY)
                    raise SubmitRefused("Submit is not allowed for this run")
                # Read again now: Auto mode, practice and the applying hours (not at a later marker: the application has
                # started) for Auto mode's job, the global daily cap for every job, where this job's own earlier marker
                # takes no second place (refuse_submit writes the marker under the one lock every lane takes for it).
                why = _lil.refuse_submit(store, job_id, auto, again=again)
                if why:
                    refused["why"] = why
                    raise SubmitRefused(_lil.UNSENT_WHY.get(why, why))
                proof[kind] = data
                return
            if kind == "nothing_sent":   # the flow: the press after the marker sent nothing (no form request went out)
                if proof.pop("submitting", None) is not None:
                    store.set_application(job_id, "ERROR", NOTHING_SENT_NOTE)     # right after the marker: maybe_sent reads it
                return
            proof[kind] = data

        def check_job(details: Dict[str, str], text: str):
            if run_state["abandoned"]:
                return "ERROR", f"stopped: the {self.label} window stopped answering"
            set_detail(f"reading the {self.label} job and checking that it still fits")
            v = self._check(store, job_id, details or {}, text or "", answers, profile, auto)
            if v is None:
                checked["done"] = True
                return None
            held["yes"] = True
            return v

        timed_out = threading.Event()
        box: Dict[str, Any] = {}

        def work() -> None:
            try:
                box["result"] = as_result(self.mgr.runner(
                    job, answers, site=site, address=where, auto_submit=submit, practice=practice,
                    profile_dir=str(sessions.profile_dir(site)), opener=self.mgr.opener, flow=self.mgr.flow, on_event=on_event,
                    on_record=on_record, should_stop=stopped, check_job=check_job, store=store))
            except BaseException as e:      # handed to the lane thread below
                box["error"] = e
            finally:
                with self._cond:            # an abandoned run that ended frees the lane
                    self._cond.notify_all()

        t = threading.Thread(target=work, name=("jobwatch-job-" + site)[:60], daemon=True)
        t.start()
        grace_end = None
        try:
            while True:
                t.join(0.05)
                if not t.is_alive():
                    break
                now = time.monotonic()
                if grace_end is None and now >= deadline["at"]:
                    timed_out.set()
                    stop.set()
                    grace_end = now + self.grace_s
                elif grace_end is not None and now >= grace_end:
                    return self._hung(store, job_id, proof, limit, t, run_state)
        finally:
            with self._cond:
                if owner.get("hold") and self._hold == owner["hold"]:
                    self._hold = ""
        if "error" in box:
            raise box["error"]
        result = box["result"]
        status, note = result.status, result.note
        if result.pause:
            sessions.pause(store, site, time.time())
            store.log_event("warn", f"{self.label} showed a security check: applying on {self.label} is paused for "
                                    f"{sessions.PAUSE_S // 3600} hours")
        if result.signed_out:
            sessions.note_signed_out(store, site, len(self.live_ids()))
        if held:
            return False
        job = store.get_job(job_id) or job
        clicked = "submitting" in proof
        if refused.get("why") and not clicked:
            if refused["why"] != "practice":       # back to waiting: nothing was pressed and this run is no attempt
                if not aq._rejected(store, job_id):
                    store.log_event("info", f"{self.label} job {job_id}: {_lil.unsent(store, job_id, refused['why'])}"[:300])
                return False
            if status in ("FILLED", "NEEDS_HUMAN"):     # practice switched on during the run: a practice fill
                status, practice = "FILLED", True
        elif refused.get("after") and not clicked and status in ("FILLED", "NEEDS_HUMAN"):
            status = "ERROR"        # stopped at a later marker, and the earlier press sent nothing: the stop rules below
        host = _offline_host(note) if status == "ERROR" and not clicked else ""
        if host:                # no failed application: back to waiting (not an attempt), the site waits an hour
            until = time.time() + OFFLINE_HOLD_S
            with self._cond:
                self._offline = (until, host)
            store.log_event("warn", f"{self.label} job {job_id}: {note}"[:300])
            aq._event(store, job_id, "released", note)
            store.set_application(job_id, "ERROR", _lil._stale_note())
            store.set_application(job_id, "ERROR", OFFLINE_REASON.format(host=host, at=_hhmm(until)))
            return False
        if result.external and not clicked:
            if not stopped():
                self._external(store, job, result.external, profile, origin, auto_submit, stopped)
            elif not sessions.is_on(store, site) and not aq._rejected(store, job_id):
                store.set_application(job_id, "SKIPPED", self._off_note(job.get("url") or ""))
            return False
        # A later marker refused (Submit was not pressed after an earlier press) decides no probe and says why. A press the
        # flow's "nothing_sent" record cleared is no press at all (`clicked` is False): parked, routed and probed as none.
        cut = (_lil.UNSENT_WHY.get(refused.get("why", ""), refused.get("why", "")) or refused.get("after", "")) if clicked else ""
        if clicked and status in ("ERROR", "NO_BROWSER"):
            last = proof.get("submitting")
            final = not isinstance(last, dict) or last.get("final") is not False     # the flow's own marker data
            status, note = "UNCONFIRMED", aq.SUBMIT_CLICKED_NOTE if final else self._fmt(STEP_STOPPED_NOTE)
        if cut and status in ("NEEDS_HUMAN", "UNCONFIRMED"):
            note = self._fmt(PRESSED_UNSENT_NOTE, why=cut)
        if status == "ERROR" and not clicked and not sessions.is_on(store, site) and not aq._rejected(store, job_id):
            status, note = "SKIPPED", self._off_note(job.get("url") or "")
        elif status == "ERROR" and timed_out.is_set():
            note = self._fmt(TIMEOUT_NOTE) % int(limit)
        elif status == "ERROR" and stopped():
            return False
        if status not in FINAL_APP_STATUSES and aq._rejected(store, job_id):
            return False
        if practice and status == "FILLED":
            note = eng.PRACTICE_NOTE
            eng.practice_written(store)
        by_you = status == "SUBMITTED" and note == BY_YOU_NOTE      # the owner's own Submit in the window (wait_for_owner)
        if submit and not practice:
            self._probe(store, status, clicked and not cut and not by_you)
        if by_you:
            self._probe_again(store)
        if status == "SUBMITTED" and clicked and not by_you:
            note = self._fmt(SENT_PREFIX) + (note or "")
        said = note
        if status == "NEEDS_HUMAN" and (result.signed_out or result.pause) and not cut:   # parked: resume_parked finds these
            if result.signed_out and not result.pause:      # after a press that may have sent, no promise to apply again
                note = self._fmt(PRESSED_SIGNIN_NOTE) if clicked else sessions.signed_out_note(site)
            else:
                note = self._fmt(CHALLENGE_NOTE)
        if "answers" in proof:
            aq._log_answers(store, job_id, lambda: proof["answers"])
        store.set_application(job_id, status, note or "")
        if status == "SKIPPED" and note == self._fmt(CLOSED_NOTE):
            store.set_job_state(job_id, "dismissed")
        if status == "SUBMITTED" and isinstance(proof.get("confirmation"), dict):
            aq._log_confirmation(store, job_id, proof["confirmation"])
        if status in ("SUBMITTED", "UNCONFIRMED"):
            from . import proof as _proof
            _proof.capture(store, job_id, (proof.get("sent_screenshot") or {}).get("screenshot", ""))
        if status != "SKIPPED":
            _reasons.run_attempt(store, job, status, said or "", None, submit)
        if practice and status == "FILLED":
            from . import notify
            notify.notify(f"Practice run: {job.get('company', '')}", f"{job.get('title', '')}: filled, nothing was sent.", False,
                          link=f"/job/{job_id}", job_id=job_id, kind="apply")
        elif not (status == "FILLED" and owner.get("hold")):     # told when its window opened for the owner
            aq._notify_outcome(job, job_id, status, note)
        return clicked and status in ("SUBMITTED", "UNCONFIRMED")

    def _hung(self, store, job_id: int, proof: dict, limit: float, thread: threading.Thread, run: dict) -> bool:
        with self._cond:
            run["abandoned"] = True
            clicked = "submitting" in proof
        if clicked:
            self._probe(store, "UNCONFIRMED", True)
        try:
            store.log_event("warn", HUNG_EVENT.format(label=self.label, job=job_id))
            if not clicked:     # a pressed job keeps its UNCONFIRMED row: it may have been sent
                store.set_application(job_id, "ERROR", (self._fmt(TIMEOUT_NOTE) % int(limit))
                                      + f"; the {self.label} window stopped answering")
        except Exception:
            pass
        with self._cond:
            self._abandoned = (job_id, thread)
        return clicked

    def _probe(self, store, status: str, pressed: bool) -> None:
        """Report an automatic run that could submit to the site flow (once per run; siteflows.probe_result) and log what the
        site's probe decided: its first automatic application, and the switch to filling for you when it was not confirmed."""
        due = pressed and _probe_due(store, self.site)
        now = _probe_result(store, self.site, status, pressed)
        if not due:
            return
        try:
            store.log_event("info", f"First automatic application on {self.label}: check Last night")
            if now == "handover":
                store.log_event("warn", self._fmt(HANDOVER_EVENT))
        except Exception:
            pass

    def _probe_again(self, store) -> None:
        """The owner applied to one there themselves (BY_YOU_NOTE): a site handed over after its probe (siteflows.HANDOVER_NOTE,
        "until you apply to one there yourself") is due for a probe again (siteflows.probe_reset). Never raises."""
        try:
            from .apply import siteflows
            if siteflows.probe_state(store, self.site) == "handover":
                siteflows.probe_reset(store, self.site)
                store.log_event("info", self._fmt(PROBE_AGAIN_EVENT))
        except Exception:
            pass

    def _check(self, store, job_id: int, details: Optional[Dict[str, str]], text: str, answers: dict, profile,
               auto: bool = True, wide: bool = True) -> Optional[tuple]:
        """Before a window opens (`details` None) and when the flow read the page (check_job): store what the page says, score
        it again, then the posting is still open and, for a job jobwatch queued itself (`auto`), every fit tier with the
        owner's filters (sessions.wide), the company rules and the same opening applied to elsewhere. A job from a pasted link
        whose page was never read is checked for its own state only, until its details are read. (status, note) when it must
        not be applied to (already recorded), else None."""
        eng, aq = _engine(), _aq()
        if details:
            try:
                store.set_job_details(job_id, title=details.get("title", ""), company=details.get("company", ""),
                                      location=details.get("location", ""))
                row = store.get_job(job_id) or {}
                desc = details.get("description") or row.get("description") or ""
                store.update_description(job_id, desc, eng.refit(store, profile, dict(row, description=desc or None)))
            except Exception as e:
                store.log_event("warn", f"could not store the {self.label} job's details: {type(e).__name__}")
        row = store.get_job(job_id) or {}
        if text and _closed(text):
            return aq._block(store, job_id, row, _guards.Verdict(False, _guards.POSTING_CLOSED, self._fmt(CLOSED_NOTE)))
        unread = sessions.placeholder(row)
        v = _guards.recheck(row, sessions.wide(profile), answers, eng.clock(), store=store, auto=auto and not unread, live=False,
                            page_text=text or " ")
        if not v.ok and v.code == _guards.TIER and not details and auto and eng.undecided(row):
            v = _guards._company(row, store)      # its description is read on its page (check_job), the fit is checked then
        if not v.ok:
            return aq._block(store, job_id, row, v)
        if not auto or unread:
            return None
        try:
            twins = {t for t in eng._Pacer(store).seen.get(eng._identity(row), set()) - {job_id}
                     if not _sent_here(store, t, job_id)}
        except Exception:
            twins = set()
        twin = min(twins) if twins else _lil._applied_twin(store, job_id, row, _lil._Posting(row.get("company"), row.get("title")))
        if twin is not None:
            note = _lil.DUPLICATE_NOTE % twin
            store.set_application(job_id, "SKIPPED", note)
            return "SKIPPED", note
        return None

    def _external(self, store, job: dict, there: str, profile, origin: str, auto_submit: bool = False,
                  stopped: Optional[Callable[[], bool]] = None) -> None:
        if _li.fillable_vendor(there):
            return super()._external(store, job, there, profile, origin, auto_submit, stopped)
        eng, aq, job_id = _engine(), _aq(), int(job["id"])
        other = sessions.site_key(there)
        try:
            store.set_job_details(job_id, apply_url=there)
        except Exception:
            pass
        if other == _li.SOURCE and _li.enabled(store) and _li.parse_job_link(there).ok:
            got = _lil.add_link(store, profile, there)
            vid = (got.get("jobs") or [{}])[0].get("id")
            if vid is not None:
                store.set_application(job_id, "SKIPPED", self._fmt(FORWARD_NOTE, other="LinkedIn", job=vid))
                return
        elif other and other != self.site and other != _li.SOURCE and sessions.get(store, other)["state"] != "dismissed":
            # another signed-in site: added as its own job; it goes there now when that site is on, else it waits there
            # (that site then shows in Settings, Signed-in sites, and asks once enough jobs wait, sessions.pending)
            j = sessions.link_job(other, there, title=str(job.get("title") or ""), company=str(job.get("company") or ""),
                                  location=str(job.get("location") or ""))
            try:
                store.upsert_jobs([j], [eng._scorer(profile, eng.company_domain_map(store))(j)])
                vid = store.job_id_for_key(j.key)
            except Exception as e:
                aq._record_error(store, job_id, e)
                return
            if vid is not None and _lil._applied_before(store, vid):
                store.set_application(job_id, "SKIPPED", f"already applied to this opening on {sessions.label_of(other)} "
                                                         f"(job {vid})")
                return
            if vid is not None and not sessions.is_on(store, other):
                store.set_application(job_id, "SKIPPED", self._fmt(OFFER_NOTE, other=sessions.label_of(other), job=vid,
                                                                   url=there))
                return
            if vid is not None and (stopped is None or not stopped()):
                mode = eng.auto_mode(profile)
                store.set_application(job_id, "SKIPPED", self._fmt(FORWARD_NOTE, other=sessions.label_of(other), job=vid))
                aq._event(store, vid, "queued", f"added from a {self.label} job whose Apply button leads here")
                if not (origin == "auto" and mode == "off"):
                    LANES.submit(store, vid, auto_submit=bool(auto_submit) and (origin != "auto" or mode == "auto"),
                                 origin=origin)
                return
        host = sessions._host(there) or "another site"
        note = self._fmt(ELSEWHERE_NOTE, host=host, url=there)
        store.set_application(job_id, "NEEDS_HUMAN", note)
        aq._notify_outcome(job, job_id, "NEEDS_HUMAN", note)


def _probe_due(store, site: str) -> bool:
    """The site's next automatic application is its probe (siteflows.probe_due). Never raises."""
    try:
        from .apply import siteflows
        return bool(siteflows.probe_due(store, site))
    except Exception:
        return False


def _probe_result(store, site: str, status: str, pressed: bool) -> str:
    """Tell the site flow how an automatic run that may submit ended (siteflows.probe_result: every site's first automatic
    application is its probe). -> the site's probe state now ("" when it cannot be told). Never raises."""
    try:
        from .apply import siteflows
        return str(siteflows.probe_result(store, site, status, pressed=bool(pressed)))
    except Exception:
        return ""


def _offline_host(note: str) -> str:
    """The host named by siteflows.OFFLINE_NOTE (the lane's own open or the flow's), "" for any other note."""
    from .apply import siteflows
    head, _sep, tail = siteflows.OFFLINE_NOTE.partition("{host}")
    n = str(note or "")
    ok = n.startswith(head) and n.endswith(tail) and len(n) > len(head) + len(tail)
    return n[len(head):len(n) - len(tail)] if ok else ""


def _sent_here(store, other: int, job_id: int) -> bool:
    """`other` is the job whose Apply button led to `job_id` (SKIPPED with FORWARD_NOTE or OFFER_NOTE naming it): not a duplicate."""
    try:
        row = store.get_job(int(other)) or {}
    except Exception:
        return False
    return row.get("app_status") == "SKIPPED" and bool(re.search(r"jobwatch added it as job %d\b" % int(job_id),
                                                                str(row.get("app_note") or "")))


def maybe_sent(store, job_id: int) -> bool:
    """The rule behind engine.submit_clicked: a SUBMITTED or UNCONFIRMED row, except that a Submit marker followed right away by
    the lane's NOTHING_SENT_NOTE row (the flow's "nothing_sent" record: after the press only a form or a sign-in box showed and
    no form request went out) is no press: a job whose every marker was cleared so may run again (resume_parked, Auto mode's
    candidate selection, requeue_answered). True when it cannot be told."""
    eng = _engine()
    try:
        hist = list(reversed(store.application_history(int(job_id), 1000)))
        marker = _aq().SUBMIT_CLICKED_NOTE
    except Exception:
        return True
    if not any(h.get("status") in eng.CLICKED_STATUSES for h in hist):
        return False
    i = 0
    while i < len(hist):
        if hist[i].get("status") == "SUBMITTED":
            return True
        if hist[i].get("status") == "UNCONFIRMED":
            while i < len(hist) and hist[i].get("status") == "UNCONFIRMED":
                if hist[i].get("note") != marker:
                    return True
                i += 1
            if i >= len(hist) or hist[i].get("status") != "ERROR" or hist[i].get("note") != NOTHING_SENT_NOTE:
                return True
        i += 1
    return False


def parked_notes(key: str) -> Tuple[str, ...]:
    """The notes of the site's jobs that wait only for the owner: its window was signed out (sessions.signed_out_note, a tenant's
    account step included) or it showed a security check."""
    if key == _li.SOURCE:
        return _li.SIGNED_OUT_NOTE, _li.CHALLENGE_NOTE
    return sessions.signed_out_note(key), CHALLENGE_NOTE.format(label=sessions.label_of(key))


def resume_parked(store, *keys: str) -> int:
    """Auto mode: the jobs of the sites `keys` parked with parked_notes go back to their site's lane once the site is on, signed
    in again (signed_out_at not after signed_in_at) and not paused: the parked run is no attempt (a db.STALE_QUEUED_NOTE row
    first; when the lane refuses the job, Auto mode's candidate selection takes it from there), and the lane checks the
    owner's filters and the company rules again before its window opens. Never a job Submit was pressed for. Called when the
    owner signed in (I'm signed in, the check after the sign-in window) and from every queueing pass (engine._kick_sessions:
    a pause that ended). -> how many went back. Never raises."""
    eng = _engine()
    try:
        profile = eng.load_profile(strict=True) if eng.profile_exists() else eng.Profile()
        if eng.auto_mode(profile) != "auto":
            return 0
        now, notes = time.time(), {}
        for key in keys:
            d = sessions.get(store, key)
            if d["state"] == "on" and not sessions._out(d) and d["paused_until"] <= now:
                notes[key] = set(parked_notes(key))
        if not notes:
            return 0
        rows = [r for r in store.latest_applications() if r.get("status") == "NEEDS_HUMAN"
                and r.get("state") not in ("dismissed", "applied_manually")]
    except Exception:
        return 0
    n = 0
    for r in rows:
        key = sessions.site_for_job(r)
        if str(r.get("note") or "") not in notes.get(key, ()) or (key == _li.SOURCE and r.get("source") != _li.SOURCE):
            continue
        jid = int(r["job_id"])
        try:
            if maybe_sent(store, jid):
                continue
            store.set_application(jid, "ERROR", _lil._stale_note())
            if key == _li.SOURCE:
                n += bool(_lil.LANE.submit(store, jid, auto_submit=True, origin="auto", wide=True))
            else:
                n += bool(LANES.submit(store, jid, auto_submit=True, origin="auto"))
        except Exception:
            continue
    if n:
        try:
            store.log_event("info", f"{n} job(s) that waited for you to sign in or to clear a security check went back to "
                                    "jobwatch's signed-in windows")
        except Exception:
            pass
    return n


# ------------------------------------------------------------------------------------------------------- the manager
class Lanes:
    """Every signed-in site's lane, made when its first job comes. Public API: claims, submit, cancel, live_ids, load, status,
    begin_stop, stop, wait_idle, skip_waiting, sign_in, signed_in, lane; the seams of the module docstring."""

    def __init__(self):
        self._lock = threading.Lock()
        self._lanes: Dict[str, SessionLane] = {}
        self._active: set = set()      # sites whose lane has a job's window open now (at most SITES_AT_ONCE)
        self._stopping = False
        self.opener: Callable = open_window
        self.flow: Callable = default_flow
        self.runner: Callable = run
        self.signer: Callable = sign_in_window
        self.checker: Callable = check_signed_in
        self.searcher: Callable = search_run
        self.search_wait: Optional[Callable[[float], Any]] = None     # None: the run's own stop event waits
        self.search_clock: Callable[[], float] = time.monotonic
        self.sleep: Optional[Callable[[float], Any]] = None
        self.rng = None
        self.idle_exit_s: Optional[float] = None
        self.poll_s: Optional[float] = None
        self.job_timeout_s: Optional[float] = None
        self.grace_s: Optional[float] = None
        self.search_limit_s: float = SEARCH_MAX_S + SEARCH_GRACE_S     # the search watchdog (real time)

    def lane(self, site: str) -> SessionLane:
        with self._lock:
            ln = self._lanes.get(site)
            if ln is None:
                ln = self._lanes[site] = SessionLane(site, self)
            return ln

    def _all(self) -> List[SessionLane]:
        with self._lock:
            return list(self._lanes.values())

    def _room(self, site: str) -> bool:
        with self._lock:
            return site in self._active or len(self._active) < SITES_AT_ONCE

    def _enter(self, site: str) -> bool:
        """`site`'s lane opens a job's window now: True when fewer than SITES_AT_ONCE other sites have one open."""
        with self._lock:
            if site not in self._active and len(self._active) >= SITES_AT_ONCE:
                return False
            self._active.add(site)
            return True

    def _leave(self, site: str) -> None:
        with self._lock:
            if site not in self._active:
                return
            self._active.discard(site)
            others = [ln for k, ln in self._lanes.items() if k != site]
        for ln in others:                       # a lane that waits for a place looks again now
            with ln._cond:
                ln._cond.notify_all()

    def claims(self, store, job) -> bool:
        return claims(store, job)

    def submit(self, store, job_id: int, *, auto_submit: bool = False, extra_rules=None, origin: str = "ui",
               priority: bool = False) -> bool:
        """Queue one job in its site's lane; False when the site is not on (or is LinkedIn), applying is stopping, or the lane
        refuses it (LinkedInLane.submit's rules)."""
        if self._stopping:
            return False
        try:
            job = store.get_job(int(job_id))
        except Exception:
            return False
        if not claims(store, job):
            return False
        return self.lane(sessions.site_for_job(job)).submit(store, int(job_id), auto_submit=auto_submit,
                                                             extra_rules=extra_rules, origin=origin, priority=priority)

    def cancel(self, job_id: int) -> bool:
        hit = False
        for ln in self._all():
            hit = ln.cancel(job_id) or hit
        return hit

    def live_ids(self) -> set:
        out: set = set()
        for ln in self._all():
            out |= ln.live_ids()
        return out

    def load(self, site: str) -> int:
        """Jobs waiting or running in the site's lane."""
        with self._lock:
            ln = self._lanes.get(site)
        return len(ln.live_ids()) if ln is not None else 0

    def status(self) -> dict:
        lanes = {ln.site: ln.status() for ln in self._all()}
        return {"running": sum(s["running"] for s in lanes.values()), "queued": sum(s["queued"] for s in lanes.values()),
                "lanes": lanes}

    def begin_stop(self) -> None:
        self._stopping = True
        for ln in self._all():
            ln.begin_stop()

    def stop(self, timeout: float = 30.0) -> bool:
        self._stopping = True
        end, ok = time.monotonic() + max(0.0, float(timeout)), True
        try:
            for ln in self._all():
                ok = ln.stop(max(0.0, end - time.monotonic())) and ok
        finally:
            self._stopping = False
        return ok

    def wait_idle(self, timeout: float = 60.0) -> bool:
        end = time.monotonic() + max(0.0, float(timeout))
        return all(ln.wait_idle(max(0.0, end - time.monotonic())) for ln in self._all())

    def skip_waiting(self, site: str) -> int:
        with self._lock:
            ln = self._lanes.get(site)
        return ln.skip_waiting() if ln is not None else 0

    def sign_in(self, store, site: str, url: str = "") -> str:
        """Open the site's window for the owner to sign in (LinkedIn: its own lane's window). "" when it opens, else why not."""
        if self._stopping:
            return _lil.STOPPING_SIGNIN
        if site == _li.SOURCE:
            return _lil.LANE.sign_in(store)
        if not sessions.valid_key(site):
            return "That is not a site jobwatch knows."
        return self.lane(site).sign_in(store, url)

    def signed_in(self, store, site: str, url: str = "") -> str:
        """The owner pressed I'm signed in. LinkedIn's window ends when it is closed; it is only recorded as signed in (and its
        jobs parked for the sign-in go back to its lane, resume_parked)."""
        if self._stopping:
            return _lil.STOPPING_SIGNIN
        if site == _li.SOURCE:
            sessions.mark_signed_in(store, site)
            resume_parked(store, site)
            return ""
        if not sessions.valid_key(site):
            return "That is not a site jobwatch knows."
        return self.lane(site).signed_in(store, url)

    # ------------------------------------------------------------------------------------------------- the search
    def _search_lane(self, key: str):
        return _lil.LANE if key == _li.SOURCE else self.lane(key)

    def _search_why(self, store, key: str, manual: bool) -> str:
        if self._stopping:
            return SEARCH_STOPPING
        if not sessions.valid_key(key):
            return "That is not a site jobwatch knows."
        return search_reason(store, key, manual=manual)

    def search(self, store, key: str, *, manual: bool = False) -> dict:
        """One search run of `key` in the calling thread, in the site's own window (LinkedIn: LinkedIn's lane's window), only
        while that lane is idle (no job waiting or running, no sign-in window: claim_search) and search_reason allows it.
        -> search_run's summary, or {"ran": False, "reason": why} when it did not run."""
        why = self._search_why(store, key, manual)
        if why:
            return _not_run(key, why)
        lane, me = self._search_lane(key), threading.current_thread()
        code = lane.claim_search(me)
        if code:
            return _not_run(key, SEARCH_CLAIM[code].format(label=sessions.label_of(key)))
        try:
            return self._searched(store, key, lane, manual)
        finally:
            lane.release_search(me)

    def start_search(self, store, key: str, *, manual: bool = False) -> str:
        """search() in a background thread that holds the site's window from now on. "" when it started, else why not."""
        why = self._search_why(store, key, manual)
        if why:
            return why
        lane, label = self._search_lane(key), sessions.label_of(key)
        t = threading.Thread(target=self._search_thread, args=(store, key, lane, manual), name=("jobwatch-search-" + key)[:60],
                             daemon=True)
        code = lane.claim_search(t)
        if code:
            return SEARCH_CLAIM[code].format(label=label)
        try:
            t.start()
        except Exception as e:
            lane.release_search(t)
            return f"Could not start the {label} search ({type(e).__name__})."
        return ""

    def _search_thread(self, store, key: str, lane, manual: bool) -> None:
        try:
            self._searched(store, key, lane, manual)
        except Exception as e:
            try:
                store.log_event("warn", f"the {sessions.label_of(key)} search failed: {type(e).__name__}")
            except Exception:
                pass
        finally:
            lane.release_search(threading.current_thread())

    def _searched(self, store, key: str, lane, manual: bool) -> dict:
        why = self._search_why(store, key, manual)          # again, now that the window is held
        _blocked, profile = _search_block(store, key, time.time())
        if why or profile is None:
            return _not_run(key, why or _blocked)
        sessions.mark_searched(store, key)
        halt = lane._search_stop

        def should_stop() -> bool:
            return halt.is_set() or lane._stop.is_set() or self._stopping or bool(_search_block(store, key, time.time())[0])

        # The watchdog, as a job's: the run has its own thread; past search_limit_s it is told to stop and given up on, the
        # window's claim is released and the lane holds (as for an abandoned job) while that thread is alive.
        box: Dict[str, Any] = {}

        def work() -> None:
            try:
                box["out"] = self.searcher(store, key, profile, opener=self.opener, profile_dir=str(sessions.profile_dir(key)),
                                           should_stop=should_stop, wait=self.search_wait or halt.wait,
                                           clock=self.search_clock, loads=lane._search_loads)
            except BaseException as e:      # handed to the calling thread below
                box["error"] = e

        t = threading.Thread(target=work, name=("jobwatch-search-run-" + key)[:60], daemon=True)
        t.start()
        t.join(max(0.0, float(self.search_limit_s)))
        if t.is_alive():
            halt.set()
            lane.lose_search(t)
            label = sessions.label_of(key)
            try:
                store.log_event("warn", SEARCH_HUNG_NOTE.format(label=label))
            except Exception:
                pass
            return dict(_not_run(key, SEARCH_HUNG_NOTE.format(label=label)), ran=True, stopped="hung")
        if "error" in box:
            raise box["error"]
        return box["out"]

    def schedule_searches(self, store) -> List[str]:
        """The minute tick: start the search of every site that is on and due (search_reason, SEARCH_EVERY_S apart) whose lane
        is idle, only while unattended applying on signed-in sites is on (auto_on, off by default). Reads settings and the
        profile only; a window opens only for a site that is due. -> the sites started."""
        if self._stopping or not auto_on(store):
            return []
        started = []
        try:
            keys = sessions.on_keys(store)
        except Exception:
            return []
        for key in keys:
            site = sessions.SITES.get(key)
            if site is not None and site.search and self.start_search(store, key) == "":
                started.append(key)
        return started

    def wait_searches(self, timeout: float = 60.0) -> bool:
        """Wait until no search run holds a window (this manager's lanes and LinkedIn's)."""
        end = time.monotonic() + max(0.0, float(timeout))
        while True:
            busy = [ln for ln in self._all() + [_lil.LANE] if ln.status().get("searching")]
            if not busy or time.monotonic() >= end:
                return not busy
            time.sleep(0.01)


LANES = Lanes()

# settings: unattended searches and applying on signed-in sites (LinkedIn included), off by default
AUTO_KEY = "signed_in_auto"


def auto_on(store) -> bool:
    """The owner turned on (Settings, Advanced) jobwatch's own searches and unattended applying on the signed-in sites they
    turned on; off by default, so those jobs are Manual. Never raises."""
    try:
        return store.get_setting(AUTO_KEY, False) is True
    except Exception:
        return False


def set_auto(store, on: bool) -> bool:
    store.set_setting(AUTO_KEY, bool(on))
    return bool(on)


def search_now(store, key: str) -> str:
    """The Settings button "Search now": start one search of `key` at once (every rule of search_reason except the
    SEARCH_EVERY_S spacing; at most sitesearch.RUNS_PER_DAY runs a day still hold). "" when it started, else a plain reason."""
    return LANES.start_search(store, key, manual=True)


def status_rows(store, waiting: bool = False) -> List[Dict[str, Any]]:
    """sessions.rows (`waiting`: with the jobs that wait on each site, for the Settings section) with each site's lane: running,
    queued, hold, signing_in, searching, stuck (a run or search the watchdog gave up on is still alive: no window of the site
    opens until it ends or jobwatch restarts; state_text then says so, sessions.STUCK_TEXT). Never raises."""
    out = sessions.rows(store, waiting=waiting)
    try:
        lanes = LANES.status()["lanes"]
        li = _lil.LANE.status()
    except Exception:
        lanes, li = {}, {}
    for r in out:
        st = li if r["key"] == _li.SOURCE else lanes.get(r["key"], {})
        r.update(running=int(st.get("running") or 0), queued=int(st.get("queued") or 0), hold=str(st.get("hold") or ""),
                 signing_in=bool(st.get("signing_in")), searching=bool(st.get("searching")), stuck=bool(st.get("stuck")))
        if r["stuck"]:
            r["state_text"] = sessions.STUCK_TEXT.format(label=r["label"])
    return out


# ------------------------------------------------------------------------------------------------------ pasted links
def add_link(store, profile, lead: str, site: str, queue: bool = True) -> dict:
    """One pasted link to a known board (not LinkedIn: linkedinlane.add_link) -> the add_leads result dict. The address is
    stored as a job of that site (title PLACEHOLDER, no company, until its page is read) and, with `queue` (the board is on),
    queued in its lane; without it the job waits there and the board's notification counts it (sessions.pending). Nothing is
    fetched here."""
    eng, label = _engine(), sessions.label_of(site)
    r = {"lead": lead, "status": "off_limits", "site": label, "message": "", "jobs": []}
    url = sessions.job_link(lead, site)
    if not url:
        r["message"] = (f"That {label} link is not one job page jobwatch can open. Paste the address of one {label} job, as "
                        "your browser shows it.")
        return r
    job = sessions.link_job(site, url)
    try:
        store.upsert_jobs([job], [eng._scorer(profile, eng.company_domain_map(store))(job)])
        jid = store.job_id_for_key(job.key)
        row = store.get_job(jid) if jid is not None else None
    except Exception as e:
        r.update(status="error", message=f"Could not add this {label} job ({type(e).__name__}).")
        return r
    if not row:
        r.update(status="error", message=f"Could not add this {label} job.")
        return r
    r["status"] = "found"
    r["jobs"] = [{"id": row["id"], "title": row.get("title", ""), "company": row.get("company", ""), "url": row.get("url", ""),
                  "tier": row.get("tier", ""), "score": int(row.get("score") or 0), "verdict": row.get("apply_verdict") or ""}]
    mode = eng.auto_mode(profile)
    if mode == "off":
        r["message"] = (f"Added the {label} job. Applying is off, so jobwatch does not open it; choose Review or Auto in your "
                        "profile to apply.")
    elif row.get("state") in ("dismissed", "applied_manually") or row.get("app_status") in ("SUBMITTED", "UNCONFIRMED"):
        r["message"] = f"This {label} job is already in your jobs."
    elif not queue:
        r["message"] = (f"Added the {label} job. jobwatch never fetches {label} pages itself: sign in to {label} once under "
                        f"Settings, Signed-in sites, and jobwatch applies to it in its own {label} window.")
    elif LANES.submit(store, int(row["id"]), auto_submit=mode == "auto", origin="auto"):
        r["message"] = (f"Added the {label} job. jobwatch opens it in its own {label} window, where you signed in, reads it "
                        "and applies.")
    else:
        r["message"] = f"This {label} job is already waiting for jobwatch's {label} window."
    return r


__all__ = ["LANES", "Lanes", "NoBrowser", "Result", "SessionLane", "add_link", "answering", "as_result", "check_signed_in",
           "claims", "default_flow", "maybe_sent", "open_window", "page_state", "parked_notes", "read_state", "record_sign_in",
           "resume_parked", "run",
           "search_now", "search_reason", "search_run", "search_state", "sign_in_window", "status_rows", "visible_check"]
