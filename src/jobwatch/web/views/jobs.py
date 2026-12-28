"""Jobs list (/jobs): filter bar, result count, the wire, pagination and the master-detail frame. Pure: view-model in, Markup out.

Also home of the pieces the dashboard and the job detail share: JobRow (one job as plain data), job_row() (store dict -> JobRow),
wire_job() (JobRow -> kit WireJob with its chips), url_with() and the "Add leads" box.

Hooks used (all from the kit, none added): ol.wire[data-keynav] with li[data-keynav-item]; title links a[data-preview="#job-detail"];
the preview pane [data-region="detail"]; the search input [data-search]; row forms form[data-enhance][data-key-action].
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Mapping, Optional, Sequence, Tuple
from urllib.parse import urlencode

from ... import posting_time
from ... import sites
from ...models import FAMILIES, LEVELS
from ..ui.components import (ChipLink, WireJob, button, chip, chip_bar, csrf, empty, field as form_field, icon, link_button,
                             notice, page_head, post_form, search_field, wire)
from ..ui.components.stamps import VERDICT_LABELS
from ..ui.context import Ctx
from ..ui.html import Markup, el, join, tpl
from ..ui.shell import document

FAMILY_LABELS = {"backend": "Backend", "fullstack": "Full stack", "frontend": "Frontend", "fde": "Forward deployed / solutions engineer",
                 "ml": "Machine learning / AI", "data": "Data engineering", "devops": "DevOps / SRE / platform",
                 "mobile": "Mobile", "security": "Security", "qa": "QA / SDET", "embedded": "Embedded / systems",
                 "generic": "Generalist software engineer"}
TIER_CHIPS = (("fit", "Best fits"), ("strong", "Strong (70+)"), ("stretch", "Stretch (40-69)"), ("all", "All software jobs"))
VIEW_CHIPS = (("active", "Active"), ("saved", "Saved"), ("applied", "Applied"), ("dismissed", "Not interested"), ("all", "Everything"))
SORT_CHIPS = (("score", "Best fit first"), ("newest", "Newest first"))
SINCE_OPTS = (("", "any time"), ("1", "last 24 hours"), ("3", "last 3 days"), ("7", "last week"), ("30", "last month"))
REMOTE_OPTS = (("", "remote or not"), ("1", "remote only"))
ADVANCED = ("location", "level", "family", "company", "domain", "source", "remote", "since", "verdict")
# statuses after which a row no longer offers "Apply" (the detail page always does, as the legacy page did)
APPLIED_STATUSES = ("QUEUED", "FILLED", "SUBMITTED", "UNCONFIRMED")


@dataclass(frozen=True)
class JobFilters:
    """The normalised /jobs query (field order is the order of shareable URLs)."""
    q: str = ""
    tier: str = "fit"
    location: str = ""
    level: str = ""
    family: str = ""
    company: str = ""
    source: str = ""
    remote: str = ""
    since: str = ""
    domain: str = ""
    view: str = "active"
    sort: str = "score"
    verdict: str = ""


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
    verdict: str = ""
    verdict_reason: str = ""
    app_status: str = ""
    app_note: str = ""
    url: str = ""
    applyable: bool = False
    level: str = ""
    families: Tuple[str, ...] = ()
    remote: bool = False
    required_yoe: Optional[int] = None
    salary: str = ""
    matched_domains: Tuple[str, ...] = ()     # labels of the job's industries that are also the user's
    reasons: Tuple[str, ...] = ()
    posted_ts: str = ""                       # the stored posting time, UTC text "YYYY-MM-DDTHH:MM:SSZ", or ""
    posted_conf: str = ""                     # its posting_time confidence: exact, date_only, inferred, unknown or ""
    site_level: str = ""                      # sites.for_job level, where a list shows how the job gets applied to


@dataclass(frozen=True)
class JobsPage:
    filters: JobFilters
    jobs: Tuple[JobRow, ...]
    total: int
    page: int
    per_page: int
    now: float
    next_url: str                                        # where row actions return to (the exact list URL)
    sources: Tuple[str, ...] = ()
    domain_labels: Tuple[Tuple[str, str], ...] = ()      # the taxonomy; empty hides the industry filter
    hidden_other: int = 0                                # "other" jobs left out by the default "Best fits" view
    selected_id: Optional[int] = None


def _text(v: object) -> str:
    return "" if v is None else str(v)


def _score(v: object) -> Optional[float]:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def job_row(d: Mapping[str, object], mine: Mapping[str, str], applyable: bool = False) -> JobRow:
    """A store job dict to JobRow. mine = the user's industries {key: label}; only those are shown as matches."""
    yoe = d.get("required_yoe")
    return JobRow(id=int(d.get("id") or 0), title=_text(d.get("title")), company=_text(d.get("company")),
                  location=_text(d.get("location")), source=_text(d.get("source")), score=_score(d.get("score")),
                  tier=_text(d.get("tier")) or "other", first_seen=_text(d.get("first_seen")), posted=_text(d.get("posted")),
                  state=_text(d.get("state")), verdict=_text(d.get("apply_verdict")), verdict_reason=_text(d.get("apply_reason")),
                  app_status=_text(d.get("app_status")), app_note=_text(d.get("app_note")),
                  url=_text(d.get("url") or d.get("apply_url")), applyable=bool(applyable), level=_text(d.get("level")),
                  families=tuple(_text(f) for f in (d.get("families") or ()) if f), remote=bool(d.get("remote")),
                  required_yoe=yoe if isinstance(yoe, int) and not isinstance(yoe, bool) else None, salary=_text(d.get("salary")),
                  matched_domains=tuple(mine[k] for k in (d.get("domains") or ()) if isinstance(k, str) and k in mine),
                  reasons=tuple(_text(r) for r in (d.get("reasons") or ()) if r), posted_ts=_text(d.get("posted_ts")),
                  posted_conf=_text(d.get("posted_conf")))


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
    """Whole days since the job was posted (posting_time.age_days), None when the posting date is not known."""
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


def fact_chips(j: JobRow, families: bool = False) -> Tuple[Markup, ...]:
    """Industry matches first, then level, areas (detail only), remote, asked experience and salary."""
    out = [chip(lbl, "Matches your background", True) for lbl in j.matched_domains]
    out.append(chip(j.level))
    if families:
        out.extend(chip(FAMILY_LABELS.get(f, f)) for f in j.families)
    if j.remote:
        out.append(chip("remote"))
    if j.required_yoe is not None:
        out.append(chip("asks %d+ yrs" % j.required_yoe))
    out.append(chip(j.salary))
    return tuple(c for c in out if c)


def apply_form(ctx: Ctx, j: JobRow, next_url: str, row: bool = False) -> Markup:
    """Assisted apply (POST /job/<id>/apply) for boards jobwatch can fill; nothing otherwise."""
    if not j.applyable or j.state == "dismissed" or (row and (j.app_status in APPLIED_STATUSES or j.state == "applied_manually")):
        return Markup("")
    return post_form(ctx, "/job/%d/apply" % j.id, "Apply" if row else "Assisted apply", next_url,
                     kind="ghost" if row else "secondary", icon_name="bolt", extra_class="wire__apply" if row else "")


SITE_MARKS = {sites.APPLIES: "auto", sites.SIGNED_IN: "Signed-in site", sites.FILLS: "you submit", sites.ALERT: "apply yourself",
              sites.ASKS: "Sign in to apply", sites.NEVER: "apply yourself"}


def wire_job(ctx: Ctx, j: JobRow, now: float, next_url: str, with_apply: bool = True) -> WireJob:
    short, title = job_age(j, now)
    chips = fact_chips(j) + ((apply_form(ctx, j, next_url, row=True),) if with_apply else ())
    session = j.site_level in (sites.SIGNED_IN, sites.ASKS) and j.verdict == "alert"     # the signed-in site's mark says it
    return WireJob(id=j.id, title=j.title, company=j.company, location=j.location, source=j.source, score=j.score, tier=j.tier,
                   age=short, age_title=title, is_new=j.state == "new", state=j.state, verdict="" if session else j.verdict,
                   verdict_reason="" if session else j.verdict_reason, app_status=j.app_status, app_note=j.app_note, url=j.url,
                   chips=chips, site_mark=SITE_MARKS.get(j.site_level, ""))


def url_with(f: JobFilters, **over: object) -> str:
    """Shareable /jobs URL: the current filters (empty ones dropped) with some values replaced or removed."""
    d = {k: v for k, v in asdict(f).items() if v not in ("", None)}
    for k, v in over.items():
        if v in ("", None):
            d.pop(k, None)
        else:
            d[k] = v
    return "/jobs?" + urlencode(d) if d else "/jobs"


def leads_box(ctx: Ctx, open_: bool = False) -> Markup:
    """Add leads (POST /leads/add) folded into a disclosure so it never crowds the page."""
    copy = el("p", "Got jobs from an alert email or a friend? Paste one per line: ", el("code", "Cloud Developer at Acme Corp"),
              ", a company name, or a link to the employer's own careers page. jobwatch looks for the posting on the company's "
              "public job board and adds it to your jobs. LinkedIn, Indeed, Naukri and similar pages are never opened by jobwatch "
              "on its own, so paste the title and company from them instead. Or turn that site on under Settings, Signed-in "
              "sites, and sign in there once in jobwatch's own window for it: jobwatch then opens the job links you paste in that "
              "window, and in Auto mode, during your applying hours, also searches the site for your roles.",
              class_="leads__copy")
    area = form_field("leads", "Leads, one per line", kind="textarea", rows=4, required=True, maxlength="20000", wide=True,
                      placeholder="Cloud Developer at Acme Corp\nAcme Corp - Software Engineer\nhttps://example.com/careers/123")
    form = el("form", csrf(ctx), area,
              el("div", button("Find these jobs", "primary", type_="submit", icon_name="search"),
                 el("span", "This can take a few seconds per line.", class_="note"), class_="leads__actions"),
              method="post", action="/leads/add", class_="leads__form")
    return el("details", el("summary", icon("plus"), el("span", "Add leads"), class_="leads__summary"), copy, form,
              class_="leads", id="add-leads", open=open_)


# ------------------------------------------------------------------------------------------------- filter bar
def _chips(f: JobFilters, key: str, pairs: Sequence[Tuple[str, str]], label: str) -> Markup:
    cur = getattr(f, key)
    return el("div", el("span", label, class_="filters__key", aria_hidden="true"),
              chip_bar([ChipLink(url_with(f, **{key: v, "page": None}), text, v == cur) for v, text in pairs], label),
              class_="filters__group")


def _advanced(vm: JobsPage) -> Markup:
    f = vm.filters
    sel = lambda name, label, pairs: form_field(name, label, getattr(f, name), kind="select", choices=pairs)  # noqa: E731
    items = [form_field("location", "Location", f.location, placeholder="e.g. Bengaluru"),
             sel("level", "Level", [("", "any level")] + [(x, x) for x in LEVELS]),
             sel("family", "Area", [("", "any area")] + [(x, FAMILY_LABELS.get(x, x)) for x in FAMILIES]),
             form_field("company", "Company", f.company, placeholder="exact name")]
    if vm.domain_labels:
        items.append(sel("domain", "Industry", [("", "any industry")] + list(vm.domain_labels)))
    items += [sel("source", "Source", [("", "any source")] + [(s, s) for s in vm.sources]),
              sel("remote", "Remote", list(REMOTE_OPTS)), sel("since", "Posted", list(SINCE_OPTS)),
              sel("verdict", "How to apply", [("", "any")] + list(VERDICT_LABELS.items()))]
    on = sum(1 for k in ADVANCED if getattr(f, k))
    summary = el("summary", icon("filter"), el("span", "More filters"),
                 el("span", "%d on" % on, class_="filters__on") if on else None, class_="filters__summary")
    return el("details", summary, el("div", items, class_="filters__grid"), class_="filters__more", open=bool(on))


def filter_bar(vm: JobsPage) -> Markup:
    f = vm.filters
    search = el("div", search_field("q", f.q, "Search jobs"),
                el("div", button("Apply filters", "primary", type_="submit"), link_button("/jobs", "Reset", "ghost"),
                   class_="filters__submit"), class_="filters__search")
    keep = join(el("input", type="hidden", name=k, value=getattr(f, k)) for k in ("tier", "view", "sort"))
    form = el("form", keep, search, _advanced(vm), method="get", action="/jobs", class_="filters__form", role="search",
              aria_label="Filter jobs")
    return el("div", form, _chips(f, "tier", TIER_CHIPS, "Show"), _chips(f, "view", VIEW_CHIPS, "Status"), class_="filters")


# --------------------------------------------------------------------------------------------- results + list
def _summary(vm: JobsPage) -> Markup:
    start = (vm.page - 1) * vm.per_page + 1 if vm.total else 0
    end = min(vm.total, vm.page * vm.per_page)
    sort = el("ul", [el("li", el("a", text, href=url_with(vm.filters, sort=v, page=None),
                                 aria_current="true" if v == vm.filters.sort else None, class_="results__sort-link"))
                     for v, text in SORT_CHIPS], class_="results__sort", aria_label="Sort")
    return el("div", el("p", "Showing %d-%d of %d jobs." % (start, end, vm.total), class_="results__count", role="status"),
              sort, class_="results")


def pager(vm: JobsPage) -> Markup:
    pages = max(1, (vm.total + vm.per_page - 1) // vm.per_page)
    if pages <= 1:
        return Markup("")
    prev = link_button(url_with(vm.filters, page=vm.page - 1), "Previous page", "ghost", "sm") if vm.page > 1 else None
    nxt = link_button(url_with(vm.filters, page=vm.page + 1), "Next page", size="sm", icon_name="chevron-right") \
        if vm.page < pages else None
    return el("nav", prev, el("span", "page %d of %d" % (min(vm.page, pages), pages), class_="pager__where"), nxt,
              class_="pager", aria_label="Pages")


def _empty(vm: JobsPage) -> Markup:
    f = vm.filters
    if f.q or f.view != "active" or any(getattr(f, k) for k in ADVANCED):
        return empty("No jobs match these filters.", "Loosen a filter, or reset them to see your best fits.",
                     link_button("/jobs", "Reset filters", "primary"))
    return empty("No jobs match these filters yet.",
                 "The first check stores the whole market quietly; alerts start after that. Try every software job, or press "
                 "Check now on the dashboard.", link_button("/jobs?tier=all", "Show every software job", "primary"))


def detail_hint() -> Markup:
    return el("div", el("p", "Pick a job to read it here.", class_="jobs-md__hint-what"),
              el("p", "Click a title, or move with ", el("kbd", "j"), " and ", el("kbd", "k"), " and press ", el("kbd", "Enter"), ".",
                 class_="jobs-md__hint-list"), class_="jobs-md__hint")


def render(ctx: Ctx, vm: JobsPage) -> Markup:
    f = vm.filters
    lede = "Every software opening jobwatch has stored, ranked against your profile."
    head = page_head("Jobs", eyebrow="The wire", lede=lede)
    hint = None
    if f.tier == "fit" and vm.hidden_other:
        hint = notice(tpl("{n} more software jobs are hidden because they are not a strong or stretch fit for your profile "
                          "(other levels or areas). {link}.", n=str(vm.hidden_other),
                          link=el("a", "Show all software jobs", href=url_with(f, tier="all", page=1))))
    rows = [wire_job(ctx, j, vm.now, vm.next_url) for j in vm.jobs]
    listing = (wire(ctx, rows, vm.next_url, label="Jobs", selected_id=vm.selected_id, preview=True) if rows else _empty(vm))
    md = el("div",
            el("div", listing, pager(vm), class_="jobs-md__list"),
            el("aside", detail_hint(), class_="jobs-md__detail", data_region="detail", aria_label="Job preview"),
            class_="jobs-md")
    body = join([head, hint, filter_bar(vm), _summary(vm), md, el("div", leads_box(ctx), class_="jobs-leads")])
    return document(ctx, "Jobs", body, active="/jobs", heading=False)
