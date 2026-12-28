"""The wire: the job list. Grid per row [fit | main | chips | age | actions], hairlines between rows, a signal margin bar on
new/unseen jobs, aria-current="true" on the selected row.

Hooks: ol.wire[data-keynav]; each row li[data-keynav-item][data-href] (tabindex -1 so JS can focus it); the title link
carries data-preview="#job-detail" when preview=True (master-detail); row actions are form[data-enhance][data-key-action=
"save|dismiss"] (dismiss = Not interested, or Restore on a row you turned down); the posting link is a[data-open] (plus data-seen-url for still-new jobs).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional, Sequence

from ..context import Ctx
from ..html import Markup, classes, el, join
from .buttons import external_link, post_form
from .fit import fit_meter
from .reject import reject_button, restore_button
from .stamps import state_stamp, status_stamp, verdict_stamp


@dataclass(frozen=True)
class WireJob:
    id: int
    title: str
    company: str = ""
    location: str = ""
    source: str = ""
    score: Optional[float] = None
    tier: str = "other"
    age: str = ""                 # short, already formatted: "3h", "2d"
    age_title: str = ""           # full timestamp for the tooltip
    is_new: bool = False
    state: str = ""               # new | seen | saved | applied_manually | dismissed
    verdict: str = ""             # auto | assist | alert
    verdict_reason: str = ""
    app_status: str = ""
    app_note: Optional[str] = None    # the latest application row's note (a practice fill reads "Practice fill")
    url: str = ""                 # employer posting (http/https only)
    chips: Sequence[Markup] = field(default_factory=tuple)
    site_mark: str = ""           # how jobwatch handles the job's site, shown when there is no verdict yet ("apply yourself")


def _actions(ctx: Ctx, j: WireJob, next_url: str) -> Markup:
    saved = j.state == "saved"
    dismissed = j.state == "dismissed"
    save = post_form(ctx, "/job/%d/%s" % (j.id, "seen" if saved else "saved"), "Unsave" if saved else "Save", next_url,
                     kind="ghost", icon_name="bookmark", icon_only=True, key_action="save",
                     extra_class="is-on" if saved else "")
    dismiss = (restore_button(ctx, j.id, j.title, j.company, next_url, icon_only=True) if dismissed
               else reject_button(ctx, j.id, j.title, j.company, next_url))
    seen = "/job/%d/seen" % j.id if j.is_new else ""
    return join([external_link(j.url, "Open posting", kind="ghost", icon_only=True, seen_url=seen), save, dismiss])


MARKS = {"auto": "auto", "alert": "apply yourself"}
LONG_TITLE = 60   # the row shows at most two lines of title; a longer one gets its full text as a tooltip


def _mark(j: WireJob) -> Optional[Markup]:
    """A small word for how this job gets applied to, kept in the main column so the compact wire (no chips) still shows it."""
    text = MARKS.get(j.verdict)
    if text:
        return el("span", text, class_=classes("wire__mark", "wire__mark--" + j.verdict), title=j.verdict_reason or None)
    return el("span", j.site_mark, class_="wire__mark", title="How jobwatch handles this site") if j.site_mark else None


def wire_row(ctx: Ctx, j: WireJob, next_url: str, selected: bool = False, preview: bool = False) -> Markup:
    """One job row. Title is the link; company, location and source in the mono meta line below."""
    href = "/job/%d" % int(j.id)
    new = el("span", "New: ", class_="visually-hidden") if j.is_new else None
    title = el("a", new, j.title or "Untitled job", href=href, class_="wire__title", data_preview="#job-detail" if preview else None,
               title=j.title if len(j.title) > LONG_TITLE else None)
    meta = [el("span", j.company or "Company not stated", class_="wire__company"),
            el("span", j.location or "Location not stated", class_=classes("wire__loc", not j.location and "is-missing")),
            el("span", "via " + j.source, class_="wire__src") if j.source else None, _mark(j)]
    stamps = [verdict_stamp(j.verdict, j.verdict_reason), status_stamp(j.app_status, j.app_note), state_stamp(j.state)]
    age = el("time", j.age, title=j.age_title or None) if j.age else el("span", "--", class_="is-missing")
    return el("li",
              el("div", fit_meter(j.score, j.tier), class_="wire__fit"),
              el("div", title, el("p", meta, class_="wire__meta"), class_="wire__main"),
              el("div", stamps, list(j.chips), class_="wire__chips"),
              el("div", age, class_="wire__age"),
              el("div", _actions(ctx, j, next_url), class_="wire__actions"),
              class_=classes("wire__row", j.is_new and "wire__row--new", j.state == "dismissed" and "wire__row--muted"),
              data_keynav_item=True, data_href=href, tabindex="-1", aria_current="true" if selected else None)


def wire(ctx: Ctx, jobs: Sequence[WireJob], next_url: str, label: str = "Jobs", selected_id: Optional[int] = None,
         preview: bool = False, compact: bool = False) -> Markup:
    """ol.wire[data-keynav]. compact=True drops the chips column (dashboard top fits)."""
    rows = [wire_row(ctx, j, next_url, selected=j.id == selected_id, preview=preview) for j in jobs]
    return el("ol", rows, class_=classes("wire", compact and "wire--compact"), data_keynav=True, aria_label=label)
