"""Jobs (/), the dashboard: every job that fits the profile, ranked by relevance (or newest first), with multi-select Domain, Role
and Location filters, a search box, the toggles, the coverage line and one row per job. Pure: view-model in, Markup out.

Also home of the pieces the job page shares: JobRow (one job as plain data), job_row() (store dict -> JobRow), the age helpers,
relevance_label() and assist_link() (the Assisted apply control of ASSIST interface 5).

Hooks: ol.wire[data-keynav] with li[data-keynav-item]; title links a[data-preview="#job-detail"]; the preview pane
[data-region="detail"]; the search input [data-search]; row forms form[data-enhance][data-key-action="save|dismiss"];
a[data-assist="<job id>"] (assist.js); aside[data-assist-panel] with [data-assist-job], [data-assist-reason] and
form[data-assist-applied] (the copy panel and I applied, shown by assist.js when the extension is not there).

The Search the web panel (details#web-search) only links out: the person's browser opens each search in a new tab, and the
extension's Send this page brings the results back. jobwatch opens none of these sites.

Filters.told (a notify.told_key): the jobs one summary alert told about, under "From the alert at 10:15: 12 jobs" with a link
back to every job, and no filters.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Dict, List, Mapping, Optional, Sequence, Tuple
from urllib.parse import urlencode

from ... import notify, posting_time
from ...discovery import boards
from ...ext.queue import off_limits_url
from ...models import FAMILIES, LEVELS
from ..ui.components import (ChipLink, button, check, chip, chip_bar, csrf, empty, external_link, fit_meter, hidden, icon,
                             is_web_url, link_button, notice, page_head, pager as page_nav, post_form, restore_button,
                             search_field, stamp, status_stamp)
from ..ui.components import field as form_field
from ..ui.components.reject import reject_menu
from ..ui.context import Ctx
from ..ui.html import Markup, classes, el, join
from ..ui.shell import document
from ._mvp import OLD_STATUSES, copy_button, note_text

FAMILY_LABELS = {"backend": "Backend", "fullstack": "Full stack", "frontend": "Frontend", "fde": "Forward deployed / solutions",
                 "ml": "Machine learning", "data": "Data engineering", "devops": "DevOps / SRE / platform", "mobile": "Mobile",
                 "security": "Security", "qa": "QA / SDET", "embedded": "Embedded / systems", "generic": "Software engineer"}
LEVEL_LABELS = {"intern": "Intern", "entry": "Entry level", "mid": "Mid level", "senior": "Senior", "staff": "Staff and above",
                "management": "Management"}
SORTS = (("relevance", "Most relevant"), ("newest", "Newest"))
VIEWS = (("active", "Active"), ("saved", "Saved"), ("dismissed", "Not interested"))
APPLIED_STATUSES = ("SUBMITTED", "UNCONFIRMED")
# the label a row shows, from its stored tier (matching.TIER_FLOORS cut the relevance into tiers); "excluded" is said apart
TIER_LABELS = {"strong": ("Strong match", "strong"), "stretch": ("Good match", "stretch"), "other": ("Possible match", "other")}
PER_PAGE = 25
UNKNOWN_DOMAIN = "unknown"
ASSIST_HINT = "Add the jobwatch extension to Chrome and your details are typed in for you."
SKILLS_SHOWN = 3
MAX_WEB = boards.MAX_FIELD
SEND_HINT = "On a results page, click the jobwatch extension and press Send this page: the jobs are added to your list."


@dataclass(frozen=True)
class JobRow:
    """One job as plain data, ready for any view."""
    id: int
    title: str
    company: str = ""
    location: str = ""
    source: str = ""
    score: Optional[float] = None
    tier: str = "other"
    first_seen: str = ""
    posted: str = ""
    state: str = ""
    app_status: str = ""
    app_note: str = ""
    url: str = ""                             # the posting
    apply_url: str = ""                       # the application form, when the board gives one
    level: str = ""
    families: Tuple[str, ...] = ()
    remote: bool = False
    required_yoe: Optional[int] = None
    salary: str = ""
    domains: Tuple[str, ...] = ()             # labels of the job's domains
    reasons: Tuple[str, ...] = ()
    posted_ts: str = ""                       # the stored posting time, UTC text "YYYY-MM-DDTHH:MM:SSZ", or ""
    posted_conf: str = ""                     # its posting_time confidence: exact, date_only, inferred, unknown or ""
    dream: bool = False                       # the company is one of your Dream companies
    skills: Tuple[str, ...] = ()              # your skills the job names, core stack words first
    needs_description: bool = False


def _text(v: object) -> str:
    return "" if v is None else str(v)


def _score(v: object) -> Optional[float]:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def job_row(d: Mapping[str, object], labels: Mapping[str, str], *, dream: bool = False,
            skills: Sequence[str] = ()) -> JobRow:
    """A store job dict to JobRow. labels = the domain taxonomy {key: label}. A status of a lane jobwatch no longer has (a job
    queued to be sent without you, say) reads as no application: nothing works on it now."""
    yoe = d.get("required_yoe")
    status = _text(d.get("app_status"))
    old = status in OLD_STATUSES
    return JobRow(id=int(d.get("id") or 0), title=_text(d.get("title")), company=_text(d.get("company")),
                  location=_text(d.get("location")), source=_text(d.get("source")), score=_score(d.get("score")),
                  tier=_text(d.get("tier")) or "other", first_seen=_text(d.get("first_seen")), posted=_text(d.get("posted")),
                  state=_text(d.get("state")), app_status="" if old else status,
                  app_note="" if old else note_text(_text(d.get("app_note"))),
                  url=_text(d.get("url") or d.get("apply_url")), apply_url=_text(d.get("apply_url")), level=_text(d.get("level")),
                  families=tuple(_text(f) for f in (d.get("families") or ()) if f), remote=bool(d.get("remote")),
                  required_yoe=yoe if isinstance(yoe, int) and not isinstance(yoe, bool) else None, salary=_text(d.get("salary")),
                  domains=tuple(labels.get(k, k) for k in (d.get("domains") or ()) if isinstance(k, str) and k),
                  reasons=tuple(_text(r) for r in (d.get("reasons") or ()) if r), posted_ts=_text(d.get("posted_ts")),
                  posted_conf=_text(d.get("posted_conf")), dream=bool(dream), skills=tuple(skills)[:SKILLS_SHOWN],
                  needs_description=bool(d.get("needs_description")))


def applied(j: JobRow) -> bool:
    return j.app_status in APPLIED_STATUSES or j.state == "applied_manually"


def relevance_label(j: JobRow) -> Tuple[str, str]:
    """(label, stamp variant) of the row's relevance."""
    if j.tier == "excluded":
        return "Outside your filters", "muted"
    if j.score is None:
        return "Not scored yet", "muted"
    return TIER_LABELS.get(j.tier, TIER_LABELS["other"])


# --------------------------------------------------------------------------------------------------------- ages
def _short(s: float) -> str:
    if s < 3600:
        return "%dm" % max(1, int(s // 60))
    if s < 86400:
        return "%dh" % int(s // 3600)
    if s < 86400 * 60:
        return "%dd" % int(s // 86400)
    return "%dmo" % int(s // (86400 * 30))


def age(iso: str, now: float) -> Tuple[str, str]:
    """("3h", "First seen 2026-12-12 14:05") from an ISO timestamp; ("", "") when unknown."""
    try:
        t = datetime.fromisoformat(str(iso)[:19]).timestamp()
    except (TypeError, ValueError, OverflowError, OSError):
        return "", ""
    return _short(max(0.0, now - t)), "First seen " + str(iso)[:16].replace("T", " ")


KNOWN_DATES = (posting_time.EXACT, posting_time.DATE_ONLY, posting_time.INFERRED)
_UTC_TEXT = "%Y-%m-%dT%H:%M:%SZ"


def posted_at(j: JobRow) -> Optional[posting_time.PostedTime]:
    """The stored posting time with its stored confidence, None when the posting date is not known."""
    if j.posted_conf not in KNOWN_DATES:
        return None
    try:
        dt = datetime.strptime(j.posted_ts, _UTC_TEXT).replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None
    return posting_time.PostedTime(dt, j.posted_conf)


def posted_days(j: JobRow, now: float) -> Optional[int]:
    pt = posted_at(j)
    days = posting_time.age_days(pt, datetime.fromtimestamp(now, timezone.utc)) if pt else None
    return None if days is None else int(days)


def job_age(j: JobRow, now: float) -> Tuple[str, str]:
    """The age a list shows: ("34d", "Posted 2026-11-24") when the posting date is known, else the first-seen age with a title
    that says so ("6h", "First seen 2026-12-28 11:00; the posting date is not known")."""
    pt = posted_at(j)
    if pt is None:
        short, title = age(j.first_seen, now)
        return short, (title + "; the posting date is not known") if title else ""
    secs = posting_time.age_days(pt, datetime.fromtimestamp(now, timezone.utc)) * 86400
    if pt.confidence == posting_time.DATE_ONLY:
        short = "today" if secs < 86400 else "%dd" % int(secs // 86400) if secs < 86400 * 60 else _short(secs)
        when = pt.dt.strftime("%Y-%m-%d")
    else:
        short, when = _short(secs), pt.dt.strftime("%Y-%m-%d %H:%M UTC")
    return short, ("Posted about " if pt.confidence == posting_time.INFERRED else "Posted ") + when


def posted_phrase(j: JobRow, now: float) -> str:
    """"posted 34 days ago" ("about" when the board gave a relative time, "today" under a day), "" when the date is unknown."""
    pt = posted_at(j)
    days = posted_days(j, now)
    if pt is None or days is None:
        return ""
    about = "about " if pt.confidence == posting_time.INFERRED else ""
    if days == 0:
        return "posted %stoday" % about
    return "posted %s%d %s ago" % (about, days, "day" if days == 1 else "days")


# --------------------------------------------------------------------------------------------------------- facts
def role_text(j: JobRow) -> str:
    fams = [FAMILY_LABELS.get(f, f) for f in j.families[:2]]
    level = LEVEL_LABELS.get(j.level, j.level)
    return ", ".join(x for x in fams + [level] if x)


def years_text(j: JobRow, yoe: Optional[float]) -> str:
    """"asks 3+ yrs, you have 2"; "" when the posting asks nothing."""
    if j.required_yoe is None:
        return ""
    if yoe is None:
        return "asks %d+ yrs" % j.required_yoe
    have = ("%g" % yoe) if yoe != int(yoe) else "%d" % int(yoe)
    return "asks %d+ yrs, you have %s" % (j.required_yoe, have)


def fact_line(j: JobRow, yoe: Optional[float]) -> List[Markup]:
    """Role and level, years asked against yours, the top matched skills and the domain: one mono line of the row."""
    out = []
    role = role_text(j)
    if role:
        out.append(el("span", role, class_="wire__role"))
    years = years_text(j, yoe)
    if years:
        out.append(el("span", years, class_=classes("wire__years", yoe is not None and j.required_yoe is not None
                                                     and j.required_yoe > yoe + 1 and "is-over")))
    if j.skills:
        out.append(el("span", el("span", "Your skills: ", class_="visually-hidden"), ", ".join(j.skills), class_="wire__skills",
                      title="Your skills this posting names"))
    elif j.needs_description:
        out.append(el("span", "description not read yet", class_="wire__skills is-missing"))
    if j.domains:
        out.append(el("span", " / ".join(j.domains[:2]), class_="wire__domain"))
    return out


def fact_chips(j: JobRow) -> Tuple[Markup, ...]:
    """Level, areas, remote, asked experience and salary (the job page)."""
    out = [chip(LEVEL_LABELS.get(j.level, j.level))]
    out.extend(chip(FAMILY_LABELS.get(f, f)) for f in j.families)
    out.extend(chip(d, "Domain") for d in j.domains)
    if j.remote:
        out.append(chip("remote"))
    if j.required_yoe is not None:
        out.append(chip("asks %d+ yrs" % j.required_yoe))
    out.append(chip(j.salary))
    return tuple(c for c in out if c)


# --------------------------------------------------------------------------------------------------- assisted apply
def assist_link(j: JobRow, size: str = "sm") -> Markup:
    """ASSIST interface 5: a link to the application page with data-assist; assist.js hands it to the extension when it is
    connected, else the link opens the posting in a new tab and this tab shows the copy panel. Nothing for a job you turned
    down, one without a web address, or one whose link is on a site that is never automated (LinkedIn, Naukri, ...: the row
    keeps only Open posting)."""
    href = j.apply_url if is_web_url(j.apply_url) else j.url
    if not is_web_url(href) or j.state == "dismissed" or any(off_limits_url(u) for u in (href, j.url) if is_web_url(u)):
        return Markup("")
    return el("a", icon("bolt"), el("span", "Assisted apply", class_="btn__label"),
              el("span", ": %s" % ", ".join(x for x in (j.title, j.company) if x), class_="visually-hidden"),
              href=href, target="_blank", rel="noopener", data_assist=str(j.id), data_assist_title=j.title or None,
              data_assist_company=j.company or None,
              class_=classes("btn btn--primary", size == "sm" and "btn--sm", "assist"))


def assist_panel(ctx: Ctx, copy_text: str, job: Optional[JobRow] = None, next_url: str = "/", port_note: str = "") -> Markup:
    """The copy panel and I applied, shown by assist.js when the extension is not there (or says it cannot fill the page).
    On the job page the form already posts to that job; on the dashboard assist.js points it at the job that was clicked.
    port_note: the line that says the extension works only on its port (this page is on another one)."""
    jid = job.id if job else 0
    who = ", ".join(x for x in (job.title, job.company) if x) if job else ""
    form = el("form", csrf(ctx), hidden("next", next_url),
              button("I applied", kind="primary", size="sm", type_="submit", icon_name="check"),
              method="post", action="/job/%d/applied" % jid, class_="inline-form", data_assist_applied=True)
    text = (copy_button(copy_text) if copy_text else
            el("p", "Your answers are empty: fill them in Setup and they show here to copy.", class_="note"))
    return el("aside",
              el("h2", "Apply in the new tab", class_="assist-panel__title", id="assist-panel-t"),
              el("p", who, class_="assist-panel__job", data_assist_job=True),
              el("p", "", class_="assist-panel__reason", data_assist_reason=True, role="status"),
              el("p", "Paste these into the form, press Submit there, then come back and press I applied.", class_="note"),
              text, el("div", form, class_="actions"),
              el("p", ASSIST_HINT, " ", el("a", "How to add it", href="/setup#extension"), class_="note assist-panel__hint"),
              el("p", port_note, class_="note ext-port", role="note") if port_note else None,
              class_="assist-panel", id="assist-panel", data_assist_panel=True, hidden=True, aria_labelledby="assist-panel-t")


# ------------------------------------------------------------------------------------------------------- the page
@dataclass(frozen=True)
class Filters:
    """The normalised dashboard query (field order is the order of shareable URLs)."""
    q: str = ""
    family: Tuple[str, ...] = ()
    level: Tuple[str, ...] = ()
    domain: Tuple[str, ...] = ()
    place: Tuple[str, ...] = ()
    location: str = ""
    company: str = ""
    source: str = ""
    remote: bool = False
    posted: str = ""                      # a boards.WINDOW_KEYS window ("1h" .. "30d"), or "" for any time
    dream: bool = False
    outside: bool = False
    hide_applied: bool = True             # on unless the URL says hide_applied=0
    view: str = "active"
    sort: str = "relevance"
    told: str = ""                        # a summary alert's key: only its jobs (notify.told_key)

    def any_set(self) -> bool:
        return bool(self.q or self.family or self.level or self.domain or self.place or self.location or self.company
                    or self.source or self.remote or self.posted or self.dream or self.outside or not self.hide_applied
                    or self.view != "active" or self.told)


@dataclass(frozen=True)
class Coverage:
    """engine.coverage (ASSIST interface 7), plain."""
    checked: int = 0
    total: int = 0
    oldest_minutes: Optional[int] = None
    failed: Tuple[Tuple[str, str, str], ...] = ()     # (company, source, why)
    dream_minutes: Optional[int] = None
    next_minutes: Optional[int] = None


@dataclass(frozen=True)
class WebSearch:
    """The Search the web panel: the words, place and window its links were built from, the links grouped by site, and
    whether it opens (the person just asked for new links)."""
    words: str = ""
    place: str = ""
    window: str = "24h"
    groups: Tuple[Tuple[str, Tuple[boards.BoardLink, ...]], ...] = ()
    open: bool = False


@dataclass(frozen=True)
class DashVM:
    filters: Filters
    jobs: Tuple[JobRow, ...]
    total: int                                           # rows matching the filters (every page)
    fit_total: int                                       # jobs that fit your profile
    found_total: int                                     # every job jobwatch has stored
    page: int = 1
    now: float = 0.0
    next_url: str = "/"
    yoe: Optional[float] = None
    facets: Mapping[str, Mapping[str, int]] = field(default_factory=dict)
    counts_known: bool = True                            # the store gave facet counts (else options without numbers)
    domain_labels: Tuple[Tuple[str, str], ...] = ()
    coverage: Optional[Coverage] = None
    copy_text: str = ""
    missing: Tuple[str, ...] = ()                        # what Setup still needs
    selected_id: Optional[int] = None
    dream_known: bool = True                             # the Dream companies filter works in this install
    dream_new: Tuple[JobRow, ...] = ()                   # dream-company roles first seen in the last day, newest first
    dream_more: bool = False                             # more of them than dream_new holds
    port_note: str = ""                                  # this page is not on the extension's port: say so
    web: Optional[WebSearch] = None                      # the Search the web panel
    told_hidden: int = 0                                 # jobs of the alert (filters.told) left out: marked Not interested


def _pairs(f: Filters, **over: object) -> List[Tuple[str, str]]:
    """The URL parameters of the filters (empty ones dropped), with some values replaced or removed."""
    d: Dict[str, object] = {"q": f.q, "family": list(f.family), "level": list(f.level), "domain": list(f.domain),
                            "place": list(f.place), "location": f.location, "company": f.company, "source": f.source,
                            "remote": "1" if f.remote else "", "posted": f.posted, "dream": "1" if f.dream else "",
                            "outside": "1" if f.outside else "", "hide_applied": "" if f.hide_applied else "0",
                            "view": "" if f.view == "active" else f.view, "sort": "" if f.sort == "relevance" else f.sort,
                            "told": f.told}
    d.update(over)
    pairs = []
    for k, v in d.items():
        for x in (v if isinstance(v, (list, tuple)) else [v]):
            if x not in ("", None):
                pairs.append((k, str(x)))
    return pairs


def url_with(f: Filters, **over: object) -> str:
    """Shareable "/" URL: the current filters (empty ones dropped) with some values replaced or removed."""
    pairs = _pairs(f, **over)
    return "/?" + urlencode(pairs) if pairs else "/"


def _without(f: Filters, key: str, value: str) -> str:
    return url_with(f, **{key: [x for x in getattr(f, key) if x != value], "page": None})


def _options(key: str, vm: DashVM) -> List[Tuple[str, str]]:
    """(value, label) of one filter: the store's facets in count order, plus what is selected; else the full list."""
    counts = vm.facets.get(key) or {}
    if key == "family":
        labels = dict(FAMILY_LABELS)
        order = [k for k in FAMILIES]
    elif key == "level":
        labels = dict(LEVEL_LABELS)
        order = [k for k in LEVELS]
    elif key == "domain":
        labels = dict(vm.domain_labels)
        labels[UNKNOWN_DOMAIN] = "Unknown"
        order = [k for k, _l in vm.domain_labels]
    else:
        labels, order = {}, []
    picked = list(getattr(vm.filters, key))
    if counts:
        keys = sorted((k for k in counts if k not in ("", None)), key=lambda k: (-int(counts.get(k) or 0), str(k).lower()))
        keys += [k for k in picked if k not in keys]
    else:
        keys = order + [k for k in picked if k not in order]
    return [(str(k), labels.get(k, UNKNOWN_DOMAIN.title() if k == "" else str(k))) for k in keys]


def _facet(vm: DashVM, key: str, legend: str, extra: Optional[Markup] = None) -> Markup:
    counts = vm.facets.get(key) or {}
    picked = set(getattr(vm.filters, key))
    opts = []
    for value, label in _options(key, vm):
        n = counts.get(value)
        opts.append(el("label", el("input", type="checkbox", name=key, value=value, checked=value in picked),
                       el("span", label, class_="facet__label"),
                       el("span", str(int(n)), class_="facet__count") if n is not None else None, class_="facet__opt"))
    on = len(picked) + (1 if key == "place" and vm.filters.location else 0)
    summary = el("summary", el("span", legend, class_="facet__name"),
                 el("span", "%d on" % on, class_="facet__on") if on else None, icon("chevron-down"), class_="facet__summary")
    body = el("div", opts or el("p", "No options yet.", class_="note"), extra, class_="facet__list")
    return el("details", summary, body, class_="facet", data_facet=key)


POSTED = (("", "Posted any time"),) + tuple((k, "Posted in the " + label.lower()) for k, label in boards.WINDOWS)


def _toggles(vm: DashVM) -> Markup:
    f = vm.filters
    since = el("label", el("span", "Posted", class_="visually-hidden"),
               el("select", [el("option", text, value=v, selected=v == f.posted) for v, text in POSTED], name="posted",
                  class_="control control--select"), class_="dash-since")
    items = [check("dream", "Dream companies only", f.dream) if vm.dream_known else None,
             check("remote", "Remote only", f.remote), check("outside", "Show jobs outside my filters", f.outside),
             join([hidden("hide_applied", "0"), check("hide_applied", "Hide applied", f.hide_applied)]), since]
    keep = join(hidden(k, getattr(f, k)) for k in ("company", "source") if getattr(f, k))
    return el("div", [i for i in items if i], keep, class_="dash-toggles")


def filter_bar(vm: DashVM) -> Markup:
    f = vm.filters
    other = el("div", el("label", "Other place", for_="f-location", class_="field__label"),
               el("input", type="text", name="location", id="f-location", value=f.location, class_="control",
                  placeholder="e.g. Pune", maxlength="60"), class_="field facet__other")
    facets = el("div", _facet(vm, "domain", "Domain"), _facet(vm, "family", "Role"), _facet(vm, "level", "Level"),
                _facet(vm, "place", "Location", other), class_="dash-facets")
    keep = join([hidden("sort", f.sort) if f.sort != "relevance" else None,
                 hidden("view", f.view) if f.view != "active" else None])
    search = el("div", search_field("q", f.q, "Search jobs", placeholder="title, company or place"),
                el("div", button("Apply filters", "primary", type_="submit"), link_button("/", "Reset", "ghost"),
                   class_="filters__submit"), class_="filters__search")
    form = el("form", keep, search, facets, _toggles(vm), method="get", action="/", class_="filters__form", role="search",
              aria_label="Filter jobs", data_dash_filters=True)
    return el("div", form, _picked(vm), class_="filters")


def _picked(vm: DashVM) -> Optional[Markup]:
    """The selected filter values as chips that each remove one value."""
    f = vm.filters
    labels = {"family": dict(FAMILY_LABELS), "level": dict(LEVEL_LABELS),
              "domain": dict(list(vm.domain_labels) + [(UNKNOWN_DOMAIN, "Unknown")]), "place": {}}
    items = [ChipLink(_without(f, key, v), labels[key].get(v, v)) for key in ("domain", "family", "level", "place")
             for v in getattr(f, key)]
    for key, text in (("location", f.location), ("company", "Company: " + f.company if f.company else ""),
                      ("source", "Via " + f.source if f.source else "")):
        if text:
            items.append(ChipLink(url_with(f, **{key: "", "page": None}), text))
    if not items:
        return None
    return el("div", el("span", "Filters on:", class_="filters__key"), chip_bar(items, "Remove a filter"), class_="dash-picked")


def _web_link(b: boards.BoardLink, window: str) -> Markup:
    wider = b.applied_window != window
    return el("a", b.label, el("span", " (%s)" % (boards.window_label(b.applied_window).lower() or "any date"),
                               class_="websearch__wider") if wider else None,
              href=b.url, target="_blank", rel="noopener noreferrer", title=b.note or None, class_="websearch__link")


def web_panel(vm: DashVM) -> Optional[Markup]:
    """Search the web: role words, place and window (prefilled from the profile), then the Google and job-board searches they
    give, each opened in a new tab of this window."""
    w = vm.web
    if w is None:
        return None
    form = el("form", join(hidden(k, v) for k, v in _pairs(vm.filters)),
              form_field("web_words", "Role words", w.words, placeholder="e.g. backend engineer", maxlength=str(MAX_WEB)),
              form_field("web_place", "Place", w.place, placeholder="e.g. Bengaluru", maxlength=str(MAX_WEB)),
              form_field("web_window", "Posted", w.window, kind="select", choices=boards.WINDOWS),
              button("Update links", type_="submit"), method="get", action="/#web-search", class_="websearch__form")
    rows = [el("li", el("span", label, class_="websearch__site"), [_web_link(b, w.window) for b in links],
               class_="websearch__row") for label, links in w.groups if links]
    links = (el("ul", rows, class_="websearch__links") if rows else
             el("p", "Type the role words you look for, then press Update links.", class_="note"))
    summary = el("summary", el("span", "Search the web", class_="websearch__name"),
                 el("span", "Careers pages, LinkedIn, Naukri and YC Work at a Startup, opened in your browser",
                    class_="websearch__hint"), icon("chevron-down"), class_="websearch__summary")
    return el("details", summary, el("div", form, links, el("p", SEND_HINT, class_="note"), class_="websearch__body"),
              class_="websearch", id="web-search", open=w.open)


def coverage_line(c: Optional[Coverage]) -> Optional[Markup]:
    """"2,918 of 2,921 companies checked, oldest check 14 min ago, 3 failed", the Dream companies' last check and the next search,
    with the failed boards listed under it."""
    if c is None or not c.total:
        return None
    parts = ["{:,} of {:,} companies checked".format(c.checked, c.total)]
    if c.oldest_minutes is not None:
        parts.append("oldest check %d min ago" % c.oldest_minutes)
    if c.failed:
        parts.append("%d failed" % len(c.failed))
    line = [el("span", ", ".join(parts), class_="coverage__main")]
    if c.dream_minutes is not None:
        line.append(el("span", "Dream companies checked %d min ago" % c.dream_minutes))
    if c.next_minutes is not None:
        line.append(el("span", "next search in %d min" % c.next_minutes if c.next_minutes > 0 else "next search now"))
    failed = None
    if c.failed:
        rows = [el("li", el("strong", company or "?"), " (%s): " % source if source else ": ", why) for company, source, why
                in c.failed[:50]]
        failed = el("details", el("summary", "Which failed"), el("ul", rows, class_="coverage__failed"), class_="coverage__more")
    return el("div", el("p", line, class_="coverage__line"), failed, class_="coverage", role="status")


def _summary(vm: DashVM) -> Markup:
    fit = el("p", el("strong", "{:,}".format(vm.fit_total)), " jobs fit your profile ",
             el("span", "(of {:,} found)".format(vm.found_total), class_="results__of"), class_="results__count")
    shown = (el("p", "{:,} match these filters.".format(vm.total), class_="results__filtered", role="status")
             if vm.filters.any_set() else
             el("p", "{:,} shown: the jobs you applied to are hidden.".format(vm.total), class_="results__filtered",
                role="status") if vm.total != vm.fit_total else None)
    sort = el("ul", [el("li", el("a", text, href=url_with(vm.filters, sort="" if v == "relevance" else v, page=None),
                                 aria_current="true" if v == vm.filters.sort else None, class_="results__sort-link"))
                     for v, text in SORTS], class_="results__sort", aria_label="Sort")
    views = chip_bar([ChipLink(url_with(vm.filters, view="" if v == "active" else v, page=None), text, v == vm.filters.view)
                      for v, text in VIEWS], "Show")
    return el("div", el("div", fit, shown, class_="results__counts"), el("div", views, sort, class_="results__tools"),
              class_="results")


def _reject(ctx: Ctx, j: JobRow, next_url: str) -> Markup:
    if j.state == "dismissed":
        return restore_button(ctx, j.id, j.title, j.company, next_url, icon_only=True)
    return reject_menu(ctx, j.id, j.title, j.company, next_url, compact=True)


def row(ctx: Ctx, j: JobRow, vm: DashVM, selected: bool = False) -> Markup:
    href = "/job/%d" % j.id
    new = j.state == "new"
    title = el("a", el("span", "New: ", class_="visually-hidden") if new else None, j.title or "Untitled job", href=href,
               class_="wire__title", data_preview="#job-detail", title=j.title if len(j.title) > 60 else None)
    company = el("span", el("span", "★", class_="dream-star", title="One of your Dream companies", aria_hidden="true")
                 if j.dream else None, el("span", "Dream company: ", class_="visually-hidden") if j.dream else None,
                 j.company or "Company not stated", class_="wire__company")
    place = j.location or ("Remote" if j.remote else "")
    short, when = job_age(j, vm.now)
    meta = [company, el("span", place or "Location not stated", class_=classes("wire__loc", not place and "is-missing")),
            el("span", el("time", short, title=when or None), class_="wire__when") if short else None]
    facts = fact_line(j, vm.yoe)
    label, variant = relevance_label(j)
    stamps = [stamp("New", "signal", title="You have not opened this job yet") if new else None, stamp(label, variant),
              status_stamp(j.app_status, j.app_note) if j.app_status and j.app_status != "NOT_INTERESTED" else None,
              stamp("Saved", "") if j.state == "saved" else None,
              stamp("Applied", "ok") if j.state == "applied_manually" and not j.app_status else None]
    saved = j.state == "saved"
    save = post_form(ctx, "/job/%d/%s" % (j.id, "seen" if saved else "saved"), ("Unsave: " if saved else "Save: ") + j.title,
                     vm.next_url, kind="ghost", icon_name="bookmark", icon_only=True, key_action="save",
                     extra_class="is-on" if saved else "")
    acts = [None if applied(j) else assist_link(j),
            external_link(j.url, "Open posting", kind="ghost", icon_only=True, seen_url=href + "/seen" if new else ""),
            save, _reject(ctx, j, vm.next_url)]
    return el("li",
              el("div", fit_meter(j.score, j.tier), class_="wire__fit"),
              el("div", title, el("p", meta, class_="wire__meta"),
                 el("p", facts, class_="wire__meta wire__facts") if facts else None, class_="wire__main"),
              el("div", stamps, class_="wire__chips"),
              el("div", acts, class_="wire__actions"),
              class_=classes("wire__row dash-row", new and "wire__row--new", j.state == "dismissed" and "wire__row--muted"),
              data_keynav_item=True, data_href=href, tabindex="-1", aria_current="true" if selected else None)


def dream_strip(vm: DashVM) -> Optional[Markup]:
    """"New at your dream companies": the roles first seen there in the last day, pinned above the ranked list (they stay in
    it too, at their rank)."""
    if not vm.dream_new:
        return None
    items = []
    for j in vm.dream_new:
        short, when = age(j.first_seen, vm.now)
        place = j.location or ("Remote" if j.remote else "")
        meta = [el("span", j.company or "Company not stated", class_="wire__company"),
                el("span", place) if place else None,
                el("span", el("time", "first seen %s ago" % short, title=when or None)) if short else None]
        items.append(el("li", el("div", el("a", j.title or "Untitled job", href="/job/%d" % j.id, class_="dream-new__job",
                                           data_preview="#job-detail"),
                                 el("p", meta, class_="wire__meta"), class_="dream-new__main"),
                        None if applied(j) else assist_link(j), class_="dream-new__item"))
    more = (el("p", el("a", "All roles at your dream companies", href=url_with(Filters(dream=True))),
               class_="dream-new__more") if vm.dream_more else None)
    return el("section", el("h2", el("span", "★", class_="dream-star", aria_hidden="true"), " New at your dream companies",
                            class_="dream-new__title", id="dream-new-t"),
              el("ul", items, class_="dream-new__list"), more, class_="dream-new", aria_labelledby="dream-new-t")


def told_heading(vm: DashVM) -> Markup:
    """"From the alert at 10:15: 12 jobs" (the day too when not today), how many you marked Not interested, the way back."""
    at = notify.told_time(vm.filters.told) or datetime.fromtimestamp(vm.now)
    day = "" if at.date() == datetime.fromtimestamp(vm.now).date() else " on %d %s" % (at.day, at.strftime("%b"))
    jobs = "1 job" if vm.total == 1 else "{:,} jobs".format(vm.total)
    n = vm.told_hidden
    left = el("p", "%d you marked Not interested %s left out." % (n, "is" if n == 1 else "are"), class_="results__filtered")
    head = el("h2", "From the alert%s at %s: %s" % (day, at.strftime("%H:%M"), jobs), class_="results__count")
    return el("div", el("div", head, left if n > 0 else None, class_="results__counts"),
              el("div", link_button("/", "Show all jobs", "ghost", "sm"), class_="results__tools"), class_="results")


def _empty(vm: DashVM) -> Markup:
    if vm.filters.told:
        return empty("No job from this alert is listed now.", "The ones you marked Not interested are left out.",
                     link_button("/", "Show all jobs", "primary"))
    if vm.filters.any_set():
        return empty("No jobs match these filters.", "Loosen a filter, or reset them to see every job that fits you.",
                     link_button("/", "Reset filters", "primary"))
    if not vm.found_total:
        return empty("No jobs yet.", "The first search of the whole market takes a few minutes; jobs appear here as it goes.",
                     link_button("/settings#run", "Search now", "primary"))
    return empty("No job fits your profile yet.", "Widen the roles or places in your profile, or show the jobs outside your "
                                                  "filters.", link_button(url_with(vm.filters, outside="1"),
                                                                          "Show jobs outside my filters", "primary"))


def pager(vm: DashVM) -> Markup:
    pages = max(1, (vm.total + PER_PAGE - 1) // PER_PAGE)
    return page_nav(vm.page, pages, lambda n: url_with(vm.filters, page=n if n > 1 else None))


def detail_hint() -> Markup:
    return el("div", el("p", "Pick a job to read it here.", class_="jobs-md__hint-what"),
              el("p", "Click a title, or move with ", el("kbd", "j"), " and ", el("kbd", "k"), " and press ", el("kbd", "Enter"), ".",
                 class_="jobs-md__hint-list"), class_="jobs-md__hint")


def render(ctx: Ctx, vm: DashVM) -> Markup:
    head = page_head("Jobs", eyebrow="Ranked for you", lede="Every software job jobwatch found that fits your profile, the most "
                                                            "relevant first. Assisted apply types your details into the form; "
                                                            "you press Submit.")
    setup = (notice(Markup("Setup is not finished: ") + ", ".join(vm.missing) + ". " +
                    link_button("/setup", "Finish Setup", "primary", "sm"), "warn") if vm.missing else None)
    rows = [row(ctx, j, vm, selected=j.id == vm.selected_id) for j in vm.jobs]
    listing = (el("ol", rows, class_="wire dash-wire", data_keynav=True, aria_label="Jobs") if rows else _empty(vm))
    md = el("div",
            el("div", dream_strip(vm), listing, pager(vm), class_="jobs-md__list"),
            el("aside", detail_hint(), class_="jobs-md__detail", data_region="detail", aria_label="Job preview"),
            class_="jobs-md")
    tools = [told_heading(vm)] if vm.filters.told else [coverage_line(vm.coverage), filter_bar(vm), web_panel(vm), _summary(vm)]
    body = join([head, setup] + tools + [md, assist_panel(ctx, vm.copy_text, next_url=vm.next_url, port_note=vm.port_note)])
    return document(ctx, "Jobs", body, active="/", heading=False)
