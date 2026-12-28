"""Last night (/last-night): what happened in the latest applying period (report.last_night), read in the morning. The period,
then, when jobwatch did not run all of it, how long it ran and the gaps (before any count), one headline, the counts as a ledger
with one row per counts bucket (counts.LABELS wording: every row's number is its bucket, so the rows add up to the jobs), the
questions that held the most jobs (linked to their answer on Needs you), one line per application site and the sleep, restart,
stall and pause events with the first automatic application on a site you completed by hand, a site's drop-back and the
signed-in sites' searches, sign-ins, sign-outs, security checks and offline holds (report.EVENT_KINDS). A job
that was sent but not confirmed is never called an error and never counted as confirmed; a job you marked as applied is never
called confirmed by the site. Pure: view-model in, Markup out. No hooks.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Dict, Mapping, Optional, Sequence, Tuple

from ... import counts as _counts
from ... import report
from ..ui.components import Column, Row, empty, fig, ledger, link_button, page_head, section
from ..ui.context import Ctx
from ..ui.html import Markup, el, join, tpl
from ..ui.shell import document

TITLE = "Last night"
HREF = "/last-night"
KIND_LABELS = {"sleep": "Asleep", "awake": "Kept awake", "stall": "Stalled", "restart": "Restarted", "not_running": "Not running",
               "watchdog": "Hung application stopped", "cap": "Daily limit", "window": "Applying hours", "breaker": "Site paused",
               "learned": "First automatic application", "demoted": "Back to you submitting",
               "search": "Searched a site", "search_stopped": "Search stopped", "layout": "Search page not recognised",
               "site_check": "Security check, site paused", "signed_out": "Signed out", "signed_in": "Signed in",
               "asked": "Asked you to sign in", "offline": "Site offline, nothing sent", "resumed": "Parked jobs back in line",
               "probe": "First application on a site", "unsent": "Stopped before Submit",
               "hung": "Window stopped answering"}
DETAIL_TOP = 3


@dataclass(frozen=True)
class Count:
    key: str
    label: str
    count: int
    detail: str = ""
    href: str = ""
    link: str = ""            # the link's words; the list it opens is not limited to this period
    signal: bool = False


@dataclass(frozen=True)
class Asked:
    label: str
    jobs: int
    href: str = ""            # its answer on Needs you; "" when no job waits on it now


@dataclass(frozen=True)
class Event:
    time: str
    kind: str
    text: str


@dataclass(frozen=True)
class NightVM:
    period: str = ""
    open_now: bool = False                 # the period runs up to now
    coverage: str = ""                     # report coverage headline: jobwatch did not run the whole period ("" when it did)
    gaps: Tuple[str, ...] = ()             # "Not running or asleep from 02:10 to 07:00", one per gap
    headline: str = ""
    more: Tuple[str, ...] = ()
    jobs: int = 0
    rows: Tuple[Count, ...] = ()
    asked: Tuple[Asked, ...] = ()
    asked_jobs: int = 0                    # jobs that waited on a question
    asked_total: int = 0                   # different questions
    vendors: Tuple[str, ...] = ()
    events: Tuple[Event, ...] = ()


def _int(v: Any) -> int:
    try:
        return max(0, int(v or 0))
    except (TypeError, ValueError):
        return 0


def _dt(iso: str) -> Optional[datetime]:
    try:
        return datetime.fromisoformat(str(iso)[:19])
    except ValueError:
        return None


def period_text(since: str, until: str, all_day: bool) -> str:
    a, b = _dt(since), _dt(until)
    if a is None or b is None:
        return ""
    if all_day:
        return "The last 24 hours, to %s on %s" % (b.strftime("%H:%M"), b.strftime("%A %d %B"))
    if a.date() == b.date():
        return "%s to %s on %s" % (a.strftime("%H:%M"), b.strftime("%H:%M"), a.strftime("%A %d %B"))
    return "%s on %s to %s on %s" % (a.strftime("%H:%M"), a.strftime("%A %d %B"), b.strftime("%H:%M"), b.strftime("%A %d %B"))


def _n(n: int, one: str, many: str) -> str:
    return "%d %s" % (n, one if n == 1 else many)


def _top(pairs: Sequence[Any]) -> str:
    return "; ".join("%s (%d)" % (str(p[0]), _int(p[1])) for p in list(pairs)[:DETAIL_TOP])


def label(bucket: str) -> str:
    """counts.LABELS wording with a capital first letter: the name of a bucket on every page."""
    text = _counts.LABELS.get(bucket, bucket)
    return text[:1].upper() + text[1:]


def vendor_line(v: Mapping[str, Any]) -> str:
    """One plain sentence per application site; only the figures that are not zero (bucket words: a job you marked as applied
    is never called confirmed)."""
    figs = [(v.get("confirmed"), "confirmed by the site", "confirmed by the site"),
            (v.get("marked_by_you"), "marked as applied by you", "marked as applied by you"),
            (v.get("unconfirmed"), "sent but not confirmed", "sent but not confirmed"),
            (v.get("filled"), "filled, not sent", "filled, not sent"), (v.get("needs_you"), "needs you", "need you"),
            (v.get("errors"), "failed", "failed"),
            (v.get("offline"), "not sent: the site was offline", "not sent: the site was offline"),
            (v.get("unsent"), "stopped before Submit", "stopped before Submit"),
            (v.get("no_browser"), "could not start a browser", "could not start a browser"),
            (v.get("skipped"), "skipped", "skipped")]
    parts = ["%d %s" % (_int(n), one if _int(n) == 1 else many) for n, one, many in figs if _int(n)]
    head = str(v.get("vendor") or "other")
    head = head if "." in head else head[:1].upper() + head[1:]       # a site's host is written as it is
    tries = _int(v.get("attempts"))
    line = head + ": " + (_n(tries, "attempt", "attempts") + ("; " if parts else "") if tries else "") + ", ".join(parts)
    if not tries and not parts:
        line = head + ": nothing tried"
    paused = _int(v.get("paused"))
    return line + "." + (" Paused %s after repeated failures." % ("once" if paused == 1 else "%d times" % paused) if paused else "")


# (bucket, plain sentence, link, link words); a bucket in ALWAYS shows with 0 too, the others only when not 0
ROWS = (("sent_confirmed", "jobwatch clicked Submit and the site showed a confirmation.", "/applications?status=SUBMITTED",
         "Submitted, every date"),
        ("marked_by_you", "You marked these as applied or finished the form yourself: jobwatch saw no confirmation from the "
         "site.", "/applications?status=SUBMITTED", "Submitted, every date"),
        ("sent_unconfirmed", "Submit was clicked but no confirmation was seen: check your e-mail or the employer's page. Not an "
         "error, and not counted as confirmed.", "/applications?status=UNCONFIRMED", "Not confirmed, every date"),
        ("practice", "Practice run: the form was filled and nothing was sent. Practice never counts against your daily limit.",
         "/applications?status=FILLED", "Filled, every date"),
        ("filled_waiting", "Review mode: read each form and click Submit.", "/applications?status=FILLED", "Filled, every date"),
        ("needs_you", "", "/needs-you", "Needs you now"),
        ("no_browser", "Chrome could not start or was missing: these did not run.", "/applications?status=NO_BROWSER",
         "No browser, every date"),
        ("error", "", "/applications?status=ERROR", "Errors, every date"),
        ("skipped", "", "/applications?status=SKIPPED", "Skipped, every date"),
        ("queued", "Still in the queue when the period ended: they go on in the next applying hours.",
         "/applications?status=QUEUED", "Queued now"),
        ("not_interested", "", "/applications?status=NOT_INTERESTED", "Not interested, every date"),
        ("other", "", "", ""))
ALWAYS = ("sent_confirmed", "sent_unconfirmed", "needs_you", "error", "skipped")


def _rows(r: Mapping[str, Any]) -> Tuple[Count, ...]:
    """One row per counts bucket of the report (r["buckets"]), its number exactly the bucket's."""
    b = r.get("buckets") if isinstance(r.get("buckets"), Mapping) else {}
    needs, errors, skipped = r.get("needs_you") or {}, r.get("errors") or {}, r.get("skipped") or {}
    offline = r.get("offline") if isinstance(r.get("offline"), Mapping) else {}
    unsent = r.get("unsent") if isinstance(r.get("unsent"), Mapping) else {}
    off_n, held_n = _int(offline.get("total")), _int(unsent.get("total"))
    failed_sites = errors.get("failed_by_vendor") if "failed_by_vendor" in errors else errors.get("by_vendor")
    by_site = ", ".join("%s %d" % (str(v), _int(n)) for v, n in list(failed_sites or ())[:DETAIL_TOP])
    apart = {report.OFFLINE_WORDS: off_n, report.UNSENT_WORDS: held_n}      # told in their own sentence below
    reasons = [(v, w, n) for v, w, n in list(errors.get("by_reason") or ()) if not apart.get(w)]
    why = "; ".join("%s: %s (%d)" % (str(v), str(w), _int(n)) for v, w, n in reasons[:DETAIL_TOP])
    off = ("%s not sent because the site was offline (%s): nothing was sent and no attempt was spent."
           % (_n(off_n, "job was", "jobs were"), ", ".join(str(h) for h, _x in offline.get("by_site") or ()))) if off_n else ""
    held = ("%s stopped before Submit and not sent (%s): no attempt was spent."
            % (_n(held_n, "job was", "jobs were"), "; ".join(str(w) for w, _x in unsent.get("by_reason") or ()))) if held_n else ""
    detail = {"needs_you": ("Mostly: " + _top(needs.get("by_reason") or ()) + ".") if needs.get("by_reason") else "",
              "error": " ".join(x for x in (off, held, ("By site: " + by_site + ".") if by_site else "",
                                            ("Why: " + why + ".") if why else "") if x),
              "skipped": ("By reason: " + _top(skipped.get("by_reason") or ()) + ".") if skipped.get("by_reason") else ""}
    out = []
    for key, text, href, words in ROWS:
        n = _int(b.get(key))
        if n or key in ALWAYS:
            out.append(Count(key, label(key), n, text or detail.get(key, ""), href, words, signal=key == "needs_you" and n > 0))
    return tuple(out)


def _gap(g: Mapping[str, Any]) -> str:
    a, b = _dt(str(g.get("from") or "")), _dt(str(g.get("to") or ""))
    if a is None or b is None:
        return ""
    if a.date() == b.date():
        return "Not running or asleep from %s to %s." % (a.strftime("%H:%M"), b.strftime("%H:%M"))
    return "Not running or asleep from %s on %s to %s on %s." % (a.strftime("%H:%M"), a.strftime("%A"), b.strftime("%H:%M"),
                                                                b.strftime("%A"))


def night_vm(r: Mapping[str, Any], open_hrefs: Optional[Mapping[str, str]] = None, all_day: bool = False,
             open_now: bool = False) -> NightVM:
    """Pure: a report.last_night dict and {question label (lower case): its Needs you link} for the questions jobs wait on now
    -> the view-model. The coverage sentence and gaps come first when jobwatch did not run the whole period."""
    hrefs = {str(k).lower(): str(v) for k, v in (open_hrefs or {}).items()}
    cov = r.get("coverage") if isinstance(r.get("coverage"), Mapping) else {}
    cov_line = "" if cov.get("complete", True) else str(cov.get("headline") or "")
    heads = [str(h) for h in (r.get("headlines") or ()) if str(h) != cov_line or not cov_line]
    asked = tuple(Asked(str(q.get("label") or ""), _int(q.get("jobs")), hrefs.get(str(q.get("label") or "").lower(), ""))
                  for q in (r.get("questions") or ()) if isinstance(q, Mapping))
    events = []
    for kind, rows in dict(r.get("events") or {}).items():
        for e in rows or ():
            events.append(Event(str(e.get("time") or ""), str(kind), str(e.get("text") or "")))
    events.sort(key=lambda e: e.time)
    gaps = tuple(t for t in (_gap(g) for g in (cov.get("gaps") or ()) if isinstance(g, Mapping)) if t) if cov_line else ()
    return NightVM(period=period_text(str(r.get("since") or ""), str(r.get("until") or ""), all_day), open_now=open_now,
                   coverage=cov_line, gaps=gaps, headline=heads[0] if heads else "", more=tuple(heads[1:]),
                   jobs=_int(r.get("jobs")), rows=_rows(r), asked=asked, asked_jobs=_int(r.get("jobs_waiting_on_questions")),
                   asked_total=_int(r.get("unanswered_questions")),
                   vendors=tuple(vendor_line(v) for v in (r.get("vendors") or ()) if isinstance(v, Mapping)),
                   events=tuple(events))


def _when(iso: str) -> str:
    d = _dt(iso)
    return d.strftime("%a %H:%M") if d else str(iso)[:16]


def counts_ledger(rows: Sequence[Count]) -> Markup:
    cols = (Column("What happened"), Column("Jobs", numeric=True), Column("Where to look", hidden_label=True))
    out = []
    for c in rows:
        what = join([el("strong", c.label), el("p", c.detail, class_="night__detail") if c.detail else None])
        out.append(Row(cells=(what, str(c.count), el("a", c.link, href=c.href, class_="night__see") if c.href else ""),
                       attention=c.signal))
    return ledger(cols, out, "What happened in this period")


def _asked(vm: NightVM) -> Optional[Markup]:
    if not vm.asked:
        return None
    rows = []
    for q in vm.asked:
        label = el("a", q.label, href=q.href) if q.href else el("span", q.label)
        rows.append(el("li", label, el("span", " held %s" % _n(q.jobs, "job", "jobs"), class_="night__held"),
                       None if q.href else el("span", " (no job waits on it now)", class_="note"), class_="night__q"))
    lede = tpl("{j} of the jobs that needed you waited on {q}. Answer one once and every job it holds can go out again.",
               j=fig(vm.asked_jobs), q=_n(vm.asked_total, "question you had not answered", "questions you had not answered"))
    return section("Questions that blocked the most jobs", el("ol", rows, class_="night__questions"), id="night-questions",
                   lede=lede, actions=[link_button("/before-tonight", "Answer before tonight", "ghost", "sm",
                                                   icon_name="chevron-right")])


def _events(vm: NightVM) -> Markup:
    if not vm.events:
        return section("What happened overnight", el("p", "No sleep, restart, stall, paused site, sign-in or search was recorded "
                                                          "in this period.", class_="note"), id="night-events")
    rows = [el("li", el("time", _when(e.time), datetime=e.time[:19], class_="night__when"),
               el("span", KIND_LABELS.get(e.kind, e.kind), class_="night__kind"), el("span", e.text, class_="night__text"),
               class_="night__event") for e in vm.events]
    return section("What happened overnight", el("ol", rows, class_="night__events"), id="night-events",
                   lede="Sleep, restarts, stalls, paused sites, limits, and the signed-in sites' searches, sign-ins and security "
                        "checks, in the order they happened.")


def coverage_block(vm: NightVM) -> Optional[Markup]:
    """How long jobwatch ran in the period and its gaps; None when it ran all of it (or that is not known)."""
    if not vm.coverage:
        return None
    return el("div", el("p", el("strong", vm.coverage)),
              el("ul", [el("li", g) for g in vm.gaps], class_="night__gaps") if vm.gaps else None,
              class_="night__coverage", role="status")


def headline_block(vm: NightVM) -> Markup:
    return el("div", el("p", vm.headline, class_="night__headline"),
              el("ul", [el("li", h) for h in vm.more], class_="night__more") if vm.more else None, class_="night__summary")


def render(ctx: Ctx, vm: NightVM) -> Markup:
    lede = vm.period + (" (still running)" if vm.open_now and vm.period else "") + "." if vm.period else ""
    head = page_head(TITLE, eyebrow="Your morning report", lede=lede)
    if not vm.jobs:
        nothing = ("Nothing was applied to while jobwatch was running." if vm.coverage else
                   "Nothing was applied to in this period." if vm.events else "Nothing ran in this period.")
        body = [coverage_block(vm), None if vm.period else headline_block(vm),
                el("ul", [el("li", h) for h in vm.more], class_="night__more") if vm.period and vm.more else None,
                empty(nothing, "jobwatch applies on its own in Auto mode during your applying hours. Get "
                      "the top questions answered and check the limits before tonight.",
                      link_button("/before-tonight", "Before tonight", "primary", icon_name="chevron-right")),
                _events(vm) if vm.events else None]
        return document(ctx, TITLE, join([head] + body), heading=False)
    parts = [coverage_block(vm), headline_block(vm),
             section("Counts", counts_ledger(vm.rows), id="night-counts",
                     lede=tpl("{n} in this period, each once, by where it stood at the end of the period. The rows add up to "
                              "that number; the links open every such job, not only this period's.",
                              n=fig(_n(vm.jobs, "job", "jobs")))),
             _asked(vm),
             section("By application site", el("ul", [el("li", v) for v in vm.vendors], class_="night__vendors"),
                     id="night-vendors") if vm.vendors else None,
             _events(vm)]
    return document(ctx, TITLE, join([head] + parts), heading=False)
