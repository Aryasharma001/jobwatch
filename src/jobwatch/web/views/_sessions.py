"""Signed-in sites (docs/SESSIONS.md): the Settings section (#sessions, one ledger row per site with its actions), the one
notification card on Dashboard and Needs you (sessions.pending), and the line on a job page whose site asks you to sign in.

Forms (routes/sessions.py, every one a POST with CSRF and `next`): /sessions/<key>/accept (turn on and open the sign-in window),
/dismiss (Not this site), /off, /signin, /signed-in (I'm signed in), /search (Search now: sessionlane.search_now) and /cap (field
`cap`). No hooks: the one-button forms are form[data-enhance] like every other.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Sequence, Tuple
from urllib.parse import quote

from ... import sessions as core
from ... import sites as site_table
from ..ui.components import Column, Row, button, csrf, hidden, ledger, notice, post_form, section, stamp
from ..ui.context import Ctx
from ..ui.html import Markup, el, join

ANCHOR = "sessions"
ALIAS = "signed-in-sites"          # where notifications raised before sessions.LINK became #sessions still lead
HREF = "/settings#" + ANCHOR
CARD_MAX = 3
TITLE = "Signed-in sites"
EXPLAIN = ("For sites jobwatch cannot fill by itself, such as LinkedIn, Naukri or Indeed, it can work in your own signed-in "
           "session. jobwatch opens its own window for the site and you sign in there yourself. On the sites it can search, it "
           "then looks for your roles; on every site that is on, it applies to the jobs that pass your location, level and role "
           "filters, in every fit tier, up to the site's daily limit. jobwatch never types or stores your password and never "
           "solves a security check: one pauses that site for %d hours." % (core.PAUSE_S // 3600))
TERMS = ("These sites' terms restrict automated use, so a site may limit your account. You carry that risk when you turn a site "
         "on.")
LINKEDIN_NOTE = "LinkedIn's row is the same switch as LinkedIn Easy Apply below: turning one on or off turns the other too."
CARD_HEAD = ("Sign in once and jobwatch applies there for you. You sign in yourself, in jobwatch's own window for the site; it "
             "never types or stores your password.")
PAUSED_TEXT = "%s showed a security check, so jobwatch does not search or apply on %s until %s. Open %s yourself to clear it."
STATE_VARIANT = {"Off": "muted", "Asked you": "signal", "Dismissed": "muted", "On: signed in": "ok",
                 "On: signed out, sign in again": "signal", "On: not checked yet": ""}


@dataclass(frozen=True)
class SiteState:
    """One row of sessionlane.status_rows, as plain data."""
    key: str
    label: str
    state: str = "off"                 # off | asked | on | dismissed
    signed_in: Optional[bool] = None   # None: never checked
    paused_until: str = ""             # "14:05" while a security check pauses the site
    today: int = 0
    cap: int = 0
    last_search: str = ""              # "2026-12-28 14:05" or ""
    search: bool = False               # jobwatch can search this site
    terms_note: str = ""
    signing_in: bool = False           # its sign-in window is open now
    running: int = 0
    queued: int = 0
    hold: str = ""                     # why its waiting jobs do not start, the lane's sentence
    waiting: int = 0                   # jobs that wait there for you to turn it on or sign in (sessions.pending)
    stuck: bool = False                # a run the watchdog gave up on is still alive: no window of the site opens
    state_text: str = ""               # sessions.rows' state_text (sessions.STUCK_TEXT while stuck)


@dataclass(frozen=True)
class SessionsVM:
    rows: Tuple[SiteState, ...] = ()
    cap_min: int = core.CAP_LIMITS[0]
    cap_max: int = core.CAP_LIMITS[1]


@dataclass(frozen=True)
class Pending:
    """One site of sessions.pending: jobs wait there for you to sign in."""
    key: str
    label: str
    jobs: int
    terms_note: str = ""
    on: bool = False                   # the site is on and its window was found signed out: sign in again, nothing to dismiss


def path(key: str, action: str) -> str:
    return "/sessions/%s/%s" % (quote(key, safe=":"), action)


def state_word(r: SiteState) -> str:
    if r.stuck and r.state_text:
        return r.state_text
    if r.state == "dismissed":
        return "Dismissed"
    if r.state == "asked":
        return "Asked you"
    if r.state != "on":
        return "Off"
    if r.paused_until:
        return "Paused until " + r.paused_until
    if r.signed_in is None:
        return "On: not checked yet"
    return "On: signed in" if r.signed_in else "On: signed out, sign in again"


def _sentence(text: str) -> str:
    text = text.strip()
    return (text[:1].upper() + text[1:]).rstrip(".") + "." if text else ""


def detail(r: SiteState) -> str:
    """What the site's window is doing now, in one or two plain sentences ("" when nothing)."""
    if r.signing_in:
        return "jobwatch's %s window is open: sign in there, then press I'm signed in." % r.label
    parts = []
    if r.waiting and unknown_need(r.key):
        parts.append(host_line(r.label, r.waiting) if r.state == "on" else off_host_line(r.label, r.waiting))
    elif r.state != "on" and r.waiting:
        parts.append("%d %s here." % (r.waiting, "job waits" if r.waiting == 1 else "jobs wait"))
    if r.running:
        parts.append("Applying to a job on %s now%s." % (r.label, "; %d more waiting" % r.queued if r.queued else ""))
    elif r.queued:
        parts.append("%d %s waiting." % (r.queued, "job" if r.queued == 1 else "jobs"))
    if r.hold and r.signed_in is not False:
        parts.append(_sentence(r.hold))
    if r.state == "on" and r.paused_until and "security check" not in r.hold:
        parts.append(PAUSED_TEXT % (r.label, r.label, r.paused_until, r.label))
    return " ".join(parts)


def last_search(r: SiteState) -> str:
    if r.last_search:
        return "Last search " + r.last_search
    return "Last search: not yet" if r.search else "jobwatch does not search this site"


def _state(r: SiteState) -> Markup:
    word = state_word(r)
    variant = "signal" if r.stuck and r.state_text else "stretch" if r.paused_until and r.state == "on" \
        else STATE_VARIANT.get(word, "")
    line = detail(r)
    return el("div", stamp(word, variant), el("p", line, class_="sessions__detail") if line else None,
              el("p", last_search(r), class_="sessions__search"), class_="sessions__state")


def _name(label: str) -> Markup:
    """The site's name; a host may break after each dot, never inside a word."""
    parts = label.split(".")
    return el("strong", join([p + "." for p in parts[:-1]] + parts[-1:], Markup("<wbr>")))


def _cap(ctx: Ctx, r: SiteState, vm: SessionsVM) -> Markup:
    """The forms filled or sent there today of the daily limit, then the limit as a small number field with its own Save."""
    box = el("input", type="number", name="cap", value=str(r.cap), min=str(vm.cap_min), max=str(vm.cap_max), step="1",
             inputmode="numeric", required=True, class_="control sessions__cap-input")
    form = el("form", csrf(ctx), hidden("next", HREF),
              el("label", el("span", "Most %s applications per day" % r.label, class_="visually-hidden"), box),
              button("Save", "secondary", "sm", type_="submit"),
              method="post", action=path(r.key, "cap"), class_="sessions__cap", data_enhance=True)
    return el("div", el("p", "%d of %d filled or sent today" % (r.today, r.cap), class_="sessions__today"), form,
              class_="sessions__limit")


def actions(ctx: Ctx, r: SiteState, next_url: str = HREF) -> Tuple[Markup, ...]:
    """The forms a row offers in its state: off or asked -> Turn on, Not this site; dismissed -> Turn on, Ask me again; on ->
    I'm signed in while its window is open, else Sign in, then Search now on a site jobwatch can search (not while it is
    signed out or paused), then Turn off; a stuck site (its last window stopped answering) offers Turn off only."""
    def act(action: str, label: str, kind: str = "secondary") -> Markup:
        return post_form(ctx, path(r.key, action), label, next_url, kind=kind)
    if r.state == "on" and r.stuck:
        return (act("off", "Turn off", "ghost"),)
    if r.state == "on":
        first = (act("signed-in", "I'm signed in", "primary") if r.signing_in
                 else act("signin", "Sign in", "primary" if r.signed_in is False else "secondary"))
        search = (act("search", "Search now") if r.search and not r.signing_in and r.signed_in is not False
                  and not r.paused_until else None)
        return tuple(a for a in (first, search, act("off", "Turn off", "ghost")) if a is not None)
    if r.state == "dismissed":
        return act("accept", "Turn on"), act("off", "Ask me again", "ghost")
    return act("accept", "Turn on", "primary" if r.state == "asked" else "secondary"), act("dismiss", "Not this site", "ghost")


def settings_section(ctx: Ctx, vm: SessionsVM) -> Markup:
    cols = (Column("Site"), Column("State"), Column("Filled or sent today, per day"), Column("Actions", hidden_label=True))
    rows = [Row((_name(r.label), _state(r), _cap(ctx, r, vm), el("div", list(actions(ctx, r)), class_="actions sessions__actions")),
                attention=r.state == "asked" or (r.state == "on" and r.signed_in is False), muted=r.state == "dismissed")
            for r in vm.rows]
    table = ledger(cols, rows, "Signed-in sites, one row per site")
    li = any(r.key == "linkedin" for r in vm.rows)
    return section(TITLE, el("div", notice(Markup(TERMS), "warn"), id=ALIAS), table,
                   el("p", LINKEDIN_NOTE, class_="note") if li else None, id=ANCHOR, lede=EXPLAIN)


def waiting(vm: SessionsVM) -> bool:
    """A site waits for you: it asked you, its window is signed out, or its sign-in window is open."""
    return any(r.state == "asked" or (r.state == "on" and (r.signed_in is False or r.signing_in)) for r in vm.rows)


def unknown_need(key: str) -> bool:
    """A `host:` site that is no tenant of a vendor whose account step is known: nobody knows yet whether it asks for a sign-in."""
    return key.startswith("host:") and not core.family_of(key)


def host_line(label: str, n: int) -> str:
    return ("jobwatch applies to %d %s on %s in its own window; sign in there if it asks you to."
            % (n, "job" if n == 1 else "jobs", label))


def off_host_line(label: str, n: int) -> str:
    """host_line for a `host:` site that is not on: its jobs wait until you turn it on."""
    return ("%d %s on %s. Turn it on and jobwatch applies to %s in its own window; sign in there if it asks you to."
            % (n, "job waits" if n == 1 else "jobs wait", label, "it" if n == 1 else "them"))


def site_line(ctx: Ctx, p: Pending, next_url: str) -> Markup:
    """One site of the card. A site you turned on whose window was found signed out asks you to sign in again and offers no
    Not this site (that would skip its waiting jobs); you can still turn it off in Settings."""
    n = max(0, int(p.jobs))
    waits = "%d %s on %s." % (n, "job waits" if n == 1 else "jobs wait", p.label)
    them = "it" if n == 1 else "them"
    if p.on:
        text = "jobwatch's %s window is signed out. %s Sign in there again and jobwatch applies to %s." % (p.label, waits, them)
        acts = [post_form(ctx, path(p.key, "signin"), "Sign in again", next_url)]
    elif unknown_need(p.key):
        text = host_line(p.label, n)
        acts = [post_form(ctx, path(p.key, "accept"), "Let jobwatch apply there", next_url),
                post_form(ctx, path(p.key, "dismiss"), "Not this site", next_url, kind="ghost")]
    else:
        text = "%s Sign in there once and jobwatch applies to %s." % (waits, them)
        acts = [post_form(ctx, path(p.key, "accept"), "Sign in and let jobwatch apply", next_url),
                post_form(ctx, path(p.key, "dismiss"), "Not this site", next_url, kind="ghost")]
    return el("li", el("p", text, class_="sessions-card__line"),
              el("p", p.terms_note, class_="sessions-card__terms") if p.terms_note and not p.on else None,
              el("div", acts, class_="actions"), class_="sessions-card__site")


def card(ctx: Ctx, items: Sequence[Pending], next_url: str) -> Optional[Markup]:
    """The one notification card of a page: up to CARD_MAX sites, the rest as "and N more" linking to Settings. None when no
    site waits."""
    if not items:
        return None
    shown = list(items)[:CARD_MAX]
    more = len(items) - len(shown)
    return el("div", el("p", CARD_HEAD, class_="sessions-card__head"),
              el("ul", [site_line(ctx, p, next_url) for p in shown], class_="sessions-card__list"),
              el("p", el("a", "and %d more %s" % (more, "site" if more == 1 else "sites"), href=HREF),
                 class_="sessions-card__more") if more > 0 else None,
              class_="notice sessions-card notice--info")


# What already happened to a job on a signed-in site, by its counts bucket (the job's latest row); %s is the site's name.
DONE_TEXT = {
    "sent_confirmed": "jobwatch applied to this job in its own %s window, where you signed in, and the site confirmed it.",
    "marked_by_you": "This job is marked as applied.",
    "sent_unconfirmed": ("jobwatch pressed Submit for this job in its own %s window, but the site showed no confirmation: check "
                         "your e-mail or the site."),
    "practice": "jobwatch filled this job for practice in its own %s window; nothing was sent.",
    "filled_waiting": "jobwatch filled this job in its own %s window and did not send it.",
    "needs_you": "jobwatch stopped on this job in its own %s window: it needs you (What happened, below).",
    "error": "This job did not go through in jobwatch's %s window (What happened, below).",
    "no_browser": "This job did not run: no browser could start for jobwatch's %s window.",
    "skipped": "jobwatch skipped this job on %s (What happened, below).",
    "queued": "This job waits for jobwatch's %s window, where you signed in.",
}
FINAL_BUCKETS = ("sent_confirmed", "marked_by_you", "sent_unconfirmed", "skipped")


def job_line(ctx: Ctx, row: site_table.SiteRow, st: Optional[SiteState], job_id: int,
             bucket: str = "") -> Optional[Markup]:
    """On a job page whose site is a signed-in site: what jobwatch did or will do with this job (`bucket`: counts.bucket_of of
    its latest row, "" when it has none) and the one action that moves it."""
    nxt = "/job/%d" % job_id
    label = st.label if st is not None else row.label
    link = el("a", TITLE, href=HREF)
    if row.level == site_table.ASKS:
        text = ("jobwatch can apply to this job in its own %s window once you sign in there; until then it only alerts you."
                % label)
        act = post_form(ctx, path(row.key, "accept"), "Sign in and let jobwatch apply", nxt, kind="primary")
        terms = st.terms_note if st is not None else core.terms_note(row.key)
    elif row.level == site_table.SIGNED_IN:
        if bucket == "not_interested":
            return None
        terms = ""
        done = DONE_TEXT.get(bucket, "")
        if done and (bucket in FINAL_BUCKETS or st is None or (not st.signing_in and st.signed_in is not False)):
            text = done % label if "%s" in done else done
            act = None
        elif st is not None and st.signing_in:
            text = "jobwatch's %s window is open for you to sign in." % label
            act = post_form(ctx, path(row.key, "signed-in"), "I'm signed in", nxt, kind="primary")
        elif st is not None and st.signed_in is False:
            text = ("jobwatch's %s window is signed out. Sign in there again, and jobwatch applies to this job in it when it "
                    "passes your filters." % label)
            act = post_form(ctx, path(row.key, "signin"), "Sign in", nxt, kind="primary")
        else:
            text = ("jobwatch applies to this job in its own %s window, where you signed in, when it passes your location, "
                    "level and role filters." % label)
            act = None
    else:
        return None
    return el("div", el("p", text, " ", link, class_="sessions-job__text"),
              el("p", terms, class_="sessions-job__terms") if terms else None,
              el("div", act, class_="actions") if act is not None else None, class_="sessions-job")
