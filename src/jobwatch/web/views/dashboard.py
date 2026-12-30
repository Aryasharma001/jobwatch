"""Dashboard (/): briefing, needs-you strip, four stats with a sparkline, top fits, recent alerts, live status, applying state,
the last 24 hours, the funnel, where your jobs went, where your applications stand, add leads and the job-board search buttons.
Pure: view-model in, Markup out.

Hooks used (kit only): stat(count_key="needs_you") -> [data-count]; alert_feed -> ul[data-alert-feed]; sweep(variant="panel") ->
a second [data-live] block (live.js updates every block); the top-fits wire is ol[data-keynav]; forms are form[data-enhance].
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Mapping, Optional, Tuple

from ...discovery.boards import PRIVACY
from ..ui.components import (AlertItem, FunnelStep, Tally, alert_feed, briefing, empty, external_link, fig, funnel, link_button,
                             notice, page_head, post_form, section, sparkline, stat, stats, sweep, tally, wire)
from ..ui.context import Ctx
from ..ui.html import Markup, el, join, tpl
from ..ui.shell import document
from . import _ai, _sessions, _status, _tonight
from . import last_night as night_view
from ._profile_fields import SCOPE_TEXT
from .jobs import JobRow, leads_box, wire_job

MODE_TEXT = {"off": "Auto-apply is off: you start each application yourself with Assisted apply.",
             "review": "Auto-apply is in Review mode: jobwatch fills the form, you click Submit.",
             "auto": "Auto-apply is in Auto mode: jobwatch submits only when every required answer is known."}
# (key in apply_stats, label, what it means, where to look). No percentages: only counts jobwatch can back. Labels are the
# counts.LABELS words of the same bucket; "practice" is split out of apply_stats' filled_waiting by the route.
DID_ROWS = (("auto_submitted", "sent and confirmed by the site", "jobwatch clicked Submit itself: every required answer was known "
             "and a confirmation was seen", "/applications?status=SUBMITTED"),
            ("by_you", "marked as applied by you", "you finished the form yourself or marked the job applied; no confirmation "
             "from the site was seen by jobwatch", "/applications?status=SUBMITTED"),
            ("filled_waiting", "filled, waiting for your Submit click", "you read the form and click Submit",
             "/applications?status=FILLED"),
            ("practice", "filled for practice (nothing sent)", "practice mode filled the form and sent nothing",
             "/applications?status=FILLED"),
            ("needs_you", "need you", "an answer, a CAPTCHA or a code only you can give", "/needs-you"),
            ("unconfirmed", "sent but not confirmed", "check the confirmation email or the employer's page",
             "/applications?status=UNCONFIRMED"),
            ("alert_only", "on sites jobwatch cannot fill", "you get the alert and the link, and you apply yourself",
             "/jobs?verdict=alert"))


@dataclass(frozen=True)
class NeedItem:
    job_id: int
    title: str
    company: str = ""
    note: str = ""


@dataclass(frozen=True)
class ApplyState:
    mode: str = "off"                 # off | review | auto
    applying_now: int = 0
    waiting: int = 0
    parallel: int = 0                 # unattended workers (Auto mode)
    done_today: int = 0               # counts.today_counts' applied: this cap day, as the daily limit counts them
    cap: int = 0
    since: str = "today"              # the cap day's start in words (_limits.since_text): "since 22:00 on Sunday"
    current: str = ""                 # label of the job being applied right now
    browser_missing: bool = False     # nothing here can fill forms: no browser for jobwatch and no extension heard from lately
    playwright_found: bool = False    # with browser_missing: the package is there, but no Chrome or Chromium was found
    no_browser: int = 0               # applications that stopped with NO_BROWSER
    hold: str = ""                    # why waiting jobs do not start (daily cap, vendor limit), "" when they do
    idle: str = ""                    # what the last queueing pass said (why nothing was queued)
    scope: str = ""                   # Profile.auto_scope ("" leaves the line out)
    max_age: int = 0                  # Profile.max_posting_age_days (0 = no limit)


@dataclass(frozen=True)
class CoverageRow:
    """One row of engine.coverage: every stored software job counts in exactly one row."""
    key: str
    label: str
    count: int = 0
    href: str = ""                    # "" when no list shows exactly these jobs
    extra: Tuple[Tuple[str, int], ...] = ()     # the unfillable sites with the most jobs: (site, count)


@dataclass(frozen=True)
class QueueLine:
    auto_waiting: int = 0
    auto_running: int = 0
    lane_waiting: int = 0             # the signed-in sites' lanes: they do not share the Auto queue's limit
    lane_running: int = 0
    needs: int = 0
    desc_pending: int = 0             # jobs waiting for a description check (engine.unusual_status)
    desc_fetched: int = 0             # descriptions checked in the last sweep
    auto_cap: int = 50                # most jobs the Auto queue holds (waiting plus running)
    needs_cap: int = 50               # Needs you size at which nothing more is queued
    stalled: int = 0                  # QUEUED rows nothing works on (released at the next queueing pass)
    status_line: str = ""             # why the queue is not moving (engine.queue_blockers)
    status_code: str = ""             # its engine.queue_blockers code


@dataclass(frozen=True)
class DayView:
    """daily.last_24h: the jobs whose application moved in the last 24 hours, each once in its counts bucket (by its last row in
    them), so the figures are the ones Last night and the 08:00 summary use for the same bucket."""
    buckets: Tuple[Tuple[str, int], ...] = ()          # (counts bucket, jobs), every bucket
    until: str = ""                   # "21:15": the end of the 24 hours
    coverage: str = ""                # report coverage headline when jobwatch did not run all 24 hours
    skip_reasons: Tuple[Tuple[str, int], ...] = ()     # (plain words, jobs), most common first


@dataclass(frozen=True)
class Portal:
    site: str
    label: str
    url: str


@dataclass(frozen=True)
class DashboardVM:
    now: float
    unseen_strong: int = 0            # strong fits still in state "new": "since you last looked"
    needs_you: int = 0
    needs: Tuple[NeedItem, ...] = ()
    checks: int = 0                   # jobs Clear checks would open now (jobwatch.sitting.human_jobs)
    checks_on: bool = False           # a Clear checks sitting has a job open
    new_strong_today: int = 0
    submitted_week: int = 0           # counts.night_counts of the last 7 days: submitted (confirmed plus marked by you)
    confirmed_week: int = 0           # ... of them sent and confirmed by the site
    found_per_day: Tuple[int, ...] = ()           # oldest first, one value per day
    funnel: Tuple[FunnelStep, ...] = ()
    did: Optional[Tuple[Tuple[str, int], ...]] = None     # None: the engine has no apply_stats, the block is left out
    top: Tuple[JobRow, ...] = ()
    alerts: Tuple[AlertItem, ...] = ()
    apply: ApplyState = ApplyState()
    setup: str = ""                   # "Finish setup" sentence; "" once the first run is done
    network_problem: str = ""
    ai_out: str = ""                  # ai.client.out_sentence: every AI key ran out or stopped
    total_jobs: int = 0
    sweep_running: bool = False
    last_check: str = ""              # "14:41": when the newest watch or market check finished
    portals: Tuple[Portal, ...] = ()
    queues: QueueLine = QueueLine()
    ext_health: Optional[Mapping[str, Any]] = None     # engine.ext_health: the extension banner
    day: Optional[DayView] = None     # None: the numbers could not be read, the block is left out
    coverage: Optional[Tuple[CoverageRow, ...]] = None     # None: the numbers could not be read, the block is left out
    night: Optional[night_view.NightVM] = None        # report.last_night of the latest applying period; None leaves it out
    tonight: Optional[_tonight.Tonight] = None        # forecast.tonight; None leaves the card out
    practice: bool = False                            # practice mode is on: forms are filled and nothing is sent
    sessions: Tuple[_sessions.Pending, ...] = ()      # sessions.pending: sites where jobs wait for you to sign in
    funnel_line: str = ""             # funnel.dashboard_line: the last 24 hours' apply funnel (details in Copy diagnostics)


def _plural(n: int, one: str, many: str) -> str:
    return one if n == 1 else many


def sentence(vm: DashboardVM) -> Markup:
    """The briefing: one sentence from real numbers, honest when they are zero."""
    n, m = vm.unseen_strong, vm.needs_you
    fits = _plural(n, "new strong fit arrived", "new strong fits arrived")
    things = _plural(m, "thing needs you", "things need you")
    if not vm.total_jobs:
        if vm.sweep_running:
            return Markup("No jobs stored yet. The first sweep is reading the market now; matches appear here as they are found.")
        return Markup("No jobs stored yet. Press Check now and jobwatch starts reading the job boards.")
    if n and m:
        return tpl("Since you last looked, {n} {fits} and {m} {things}.", n=fig(n), fits=fits, m=fig(m, True), things=things)
    if n:
        return tpl("Since you last looked, {n} {fits}. Nothing needs you right now.", n=fig(n), fits=fits)
    if m:
        return tpl("No new strong fits since you last looked, but {m} {things}.", m=fig(m, True), things=things)
    return Markup("Nothing new since you last looked. jobwatch keeps checking and alerts you the moment a strong fit appears.")


def _briefing(vm: DashboardVM) -> Markup:
    acts = []
    if vm.unseen_strong:
        acts.append(link_button("/jobs?tier=strong", "Review new strong fits", "primary", icon_name="chevron-right"))
    if vm.needs_you:
        acts.append(link_button("/needs-you", "Open Needs you", "secondary" if acts else "primary", icon_name="hand"))
    if not acts and vm.total_jobs:
        acts.append(link_button("/jobs", "Browse your best fits", icon_name="jobs"))
    note = "Last check finished at %s." % vm.last_check if vm.last_check else "No check has finished yet."
    return briefing(sentence(vm), acts, note=note)


def _setup(text: str) -> Markup:
    if not text:
        return Markup("")
    return el("div", el("p", el("strong", "Finish setup."), " ", text, " See what is happening and what to do next.",
                        class_="dash-setup__text"),
              link_button("/start", "Continue setup", "primary", "sm", icon_name="chevron-right"),
              class_="dash-setup", role="status")


def _checks(ctx: Ctx, vm: DashboardVM) -> Optional[Markup]:
    """Clear checks from the Needs you card: start it (POST /needs-you/checks/start), or follow the one that is on."""
    if vm.checks_on:
        return link_button("/needs-you#needs-checks", "Clear checks is on", size="sm", icon_name="chevron-right")
    if vm.checks:
        return post_form(ctx, "/needs-you/checks/start", "Clear checks (%d)" % vm.checks, "/needs-you#needs-checks",
                         kind="primary", size="sm", icon_name="chevron-right")
    return None


def _needs(ctx: Ctx, vm: DashboardVM) -> Markup:
    if not vm.needs_you:
        return Markup("")
    items = [el("li", el("a", n.title or "Untitled job", href="/needs-you", class_="needs-strip__title"),
                el("span", n.company, class_="needs-strip__company") if n.company else None,
                el("span", n.note, class_="needs-strip__note") if n.note else None, class_="needs-strip__item")
             for n in vm.needs]
    more = vm.needs_you - len(vm.needs)
    return el("section",
              el("h2", el("span", str(vm.needs_you), class_="needs-strip__count"), " ",
                 _plural(vm.needs_you, "job needs you", "jobs need you"), class_="needs-strip__title-row", id="needs-strip-title"),
              el("ul", items, class_="needs-strip__list") if items else None,
              el("div", _checks(ctx, vm),
                 link_button("/needs-you", "Open Needs you" if more <= 0 else "Open Needs you (%d more)" % more, size="sm",
                             icon_name="chevron-right"), class_="needs-strip__go"),
              class_="needs-strip", aria_labelledby="needs-strip-title")


def _stats(vm: DashboardVM) -> Markup:
    days = vm.found_per_day
    spark = sparkline(list(days), "Jobs found per day, last %d days: %s" % (len(days), ", ".join(str(d) for d in days))) if days else None
    a = vm.apply
    return stats(
        stat("New strong today", vm.new_strong_today, "the line: all jobs found per day, %d days" % len(days) if days else "first seen today",
             "/jobs?tier=strong&since=1", spark),
        stat("Applying now", a.applying_now, "%d waiting in the queue" % a.waiting, "/applications?status=QUEUED"),
        stat("Submitted, last 7 days", vm.submitted_week, "%d confirmed by the site, %d marked as applied by you"
             % (vm.confirmed_week, max(0, vm.submitted_week - vm.confirmed_week)), "/applications?status=SUBMITTED"),
        stat("Needs you now", vm.needs_you, "answers only you can give" if vm.needs_you else "nothing is waiting", "/needs-you",
             count_key="needs_you", signal=vm.needs_you > 0))


def _top(ctx: Ctx, vm: DashboardVM) -> Markup:
    rows = [wire_job(ctx, j, vm.now, "/", with_apply=False) for j in vm.top]
    body = (wire(ctx, rows, "/", label="Top fits", compact=True) if rows else
            empty("No strong or stretch fits yet.", "They appear here as soon as a check finds one. Every stored job is under Jobs.",
                  link_button("/jobs?tier=all", "See every software job")))
    return section("Top fits", body, id="dash-top", eyebrow="Best first",
                   actions=[link_button("/jobs", "All fits", "ghost", "sm", icon_name="chevron-right")] if rows else ())


def desc_line(q: QueueLine) -> Markup:
    jobs = _plural(q.desc_pending, "job", "jobs")
    line = tpl("{n} {jobs} waiting for a description check", n=fig(q.desc_pending), jobs=jobs)
    if q.desc_fetched:
        line = line + tpl(", {f} checked in the last sweep", f=fig(q.desc_fetched))
    return line


def _sentence(text: str) -> str:
    text = str(text or "").strip()
    return text[:1].upper() + text[1:] + ("" if not text or text.endswith(".") else ".")


def _applying(vm: DashboardVM) -> Markup:
    a = vm.apply
    line = tpl("Applying now: {a}, waiting: {w}.", a=fig(a.applying_now), w=fig(a.waiting))
    if a.mode == "auto" and a.parallel:
        line = line + Markup(" ") + tpl("Up to {p} at a time.", p=fig(a.parallel))
    today = tpl("Applied {since}: {d} of {c} (the daily limit; practice fills never count).", since=a.since, d=fig(a.done_today),
                c=fig(a.cap))
    scope = SCOPE_TEXT.get(a.scope, "")
    if scope and a.max_age > 0:
        scope += ", posted within the last " + ("day" if a.max_age == 1 else f"{a.max_age} days")
    parts = [el("p", MODE_TEXT.get(a.mode, MODE_TEXT["off"]), class_="dash-apply__mode"),
             el("p", "Applying to: ", scope, ".", class_="dash-apply__line") if scope else None,
             el("p", line, class_="dash-apply__line"), el("p", today, class_="dash-apply__line"),
             el("p", "Now: ", a.current, class_="dash-apply__now") if a.current else None]
    said = vm.queues.status_line
    hold = _sentence(a.hold)
    if hold and a.waiting and hold != said:
        parts.append(el("p", hold, class_="dash-apply__line muted"))
    elif a.idle and not a.applying_now and not a.waiting and a.idle != said:
        parts.append(el("p", a.idle, class_="dash-apply__line muted"))
    q = vm.queues
    items = [Tally("Auto queue", tpl("{w} waiting, {r} running, {n} of {c}", w=fig(q.auto_waiting), r=fig(q.auto_running),
                                     n=fig(q.auto_waiting + q.auto_running), c=str(q.auto_cap)), "/applications?status=QUEUED"),
             Tally("Needs you", tpl("{n} of {c}", n=fig(q.needs, q.needs > 0), c=str(q.needs_cap)), "/needs-you",
                   signal=q.needs > 0)]
    if q.lane_waiting or q.lane_running:
        items.insert(1, Tally("Signed-in sites", tpl("{w} waiting, {r} running", w=fig(q.lane_waiting), r=fig(q.lane_running))))
    if q.stalled:
        items.append(Tally("Stalled", fig(q.stalled), "/applications?status=STALLED"))
    if q.desc_pending > 0:
        items.append(Tally("Description checks", desc_line(q)))
    parts.insert(0, tally(items, "Queues", id="dash-queues"))
    return section("Applying", el("div", parts, class_="dash-apply"), id="dash-apply",
                   actions=[link_button("/profile", "Change mode", "ghost", "sm")])


DAY_ALWAYS = ("sent_confirmed", "sent_unconfirmed", "needs_you", "error", "skipped")


def _day(d: Optional[DayView], funnel_line: str = "") -> Markup:
    if d is None:
        return Markup("")
    hrefs = {key: href for key, _text, href, _words in night_view.ROWS}
    items = [Tally(night_view.label(k), fig(n, k == "needs_you" and n > 0), hrefs.get(k, ""), signal=k == "needs_you" and n > 0)
             for k, n in d.buckets if n or k in DAY_ALWAYS]
    total = sum(n for _k, n in d.buckets)
    why = None
    if d.skip_reasons:
        why = el("p", "Most common skip reasons: ", "; ".join("%s (%d)" % (w, n) for w, n in d.skip_reasons), ".",
                 class_="note dash-day__why")
    quiet = None if total else el("p", "No application moved in the last 24 hours.", class_="note")
    cov = el("p", el("strong", d.coverage), class_="night__coverage") if d.coverage else None
    lede = ("The 24 hours to %s: each job once, by where it stood at the end, in the words Last night uses." % d.until
            if d.until else "Each job once, by where it stood at the end, in the words Last night uses.")
    line = (el("p", funnel_line, " ", el("a", "Details in Copy diagnostics", href="/diagnostics"), class_="note")
            if funnel_line else None)
    return section("Last 24 hours", cov, line, tally(items, "Applications in the last 24 hours", id="dash-day-tally"), why, quiet,
                   id="dash-day", lede=lede)


def _did(did: Optional[Tuple[Tuple[str, int], ...]]) -> Markup:
    if did is None:
        return Markup("")
    got = dict(did)
    rows = [el("li", el("a", el("strong", str(int(got.get(k, 0) or 0))), " ", label, href=href, class_="did__link"),
               el("span", note, class_="did__note"), class_="did__row") for k, label, note, href in DID_ROWS]
    return section("Where your applications stand now", el("ul", rows, class_="did"),
                   el("p", "jobwatch finds, ranks and prepares applications. CAPTCHAs, emailed codes and essays stay with you. "
                           "Sites it cannot fill by itself, such as LinkedIn, Naukri, Indeed or a Workday employer, stay "
                           "with you until you turn them on under ", el("a", "Settings, Signed-in sites", href="/settings#sessions"),
                           " and sign in there yourself.", class_="note"), id="stats-card")


def _coverage(rows: Optional[Tuple[CoverageRow, ...]]) -> Markup:
    """Where your jobs went: every stored software job you have not turned down counts in exactly one row."""
    if rows is None:
        return Markup("")
    total = sum(r.count for r in rows)
    ready = sum(r.count for r in rows if r.key == "ready")
    head = tpl("Now: {t} software {jobs} in the rows below; {r} ready now and not queued yet.", t=fig(total),
               jobs=_plural(total, "job", "jobs"), r=fig(ready, ready > 0))
    items = []
    for r in rows:
        label = join([el("strong", str(r.count)), Markup(" "), r.label])
        sites = (el("p", "Most of them on ", "; ".join("%s (%d)" % (s, n) for s, n in r.extra), ".", class_="note muted")
                 if r.extra else None)
        local = r.href.startswith("/") and not r.href.startswith("//")
        items.append(el("li", el("a", label, href=r.href, class_="did__link") if local else el("span", label), sites,
                        class_="did__row"))
    return section("Where your jobs went", el("ul", items, class_="did"), id="dash-coverage", lede=head)


def _portals(ps: Tuple[Portal, ...]) -> Markup:
    if not ps:
        return Markup("")
    links = [el("li", external_link(p.url, p.site, kind="ghost")) for p in ps]
    return section("Search other job boards", el("ul", links, class_="portals"),
                   el("p", tpl("Searching for {w}, past 24 hours where the site has a date filter. ", w=ps[0].label),
                      el("a", "Change the words, place or window", href="/search#boards"), ".", class_="note"),
                   el("p", PRIVACY, class_="note"), id="dash-portals")


PRACTICE_LINE = "Practice is on: forms are filled and nothing is sent."


def _practice(on: bool) -> Optional[Markup]:
    if not on:
        return None
    return el("p", el("strong", PRACTICE_LINE), " ", el("a", "Turn it off in Settings, Pacing", href="/settings#pacing"),
              " when the forms look right.", class_="dash-practice", id="dash-practice", role="status")


def _night(n: Optional[night_view.NightVM]) -> Markup:
    if n is None:
        return Markup("")
    return el("section", el("h2", "Last night", class_="night-card__title", id="dash-night-title"),
              el("p", n.period, class_="night-card__period") if n.period else None,
              night_view.coverage_block(n),
              el("p", n.headline, class_="night-card__headline"),
              el("div", link_button(night_view.HREF, "Read the full report", "ghost", "sm", icon_name="chevron-right"),
                 class_="night-card__links"),
              class_="night-card", id="dash-night", aria_labelledby="dash-night-title")


def status_card(vm: DashboardVM) -> Optional[Markup]:
    """The page's one status card: what holds applying, the extension, and why nothing here can fill forms (views/_status.py)."""
    a = vm.apply
    runner = ("browser" if a.playwright_found else "playwright") if a.browser_missing else ""
    return _status.card(_status.RunStatus(vm.queues.status_code, vm.queues.status_line, vm.ext_health, runner, a.no_browser), "/",
                        "dash-queue-status")


def render(ctx: Ctx, vm: DashboardVM) -> Markup:
    return document(ctx, "Dashboard", body(ctx, vm), active="/", heading=False)


def body(ctx: Ctx, vm: DashboardVM, heading: bool = True) -> Markup:
    """Every block of the dashboard (Today shows them folded under its own page head, heading=False)."""
    today = datetime.fromtimestamp(vm.now).strftime("%A %d %B")
    check = post_form(ctx, "/settings/check-now", "Check now", "/", size="md", icon_name="refresh", palette="Check for new jobs now")
    head = page_head("Dashboard", eyebrow=today, actions=[check]) if heading else None
    net = notice(Markup("Network problem: ") + vm.network_problem, "warn") if vm.network_problem else None
    alerts = section("Recent alerts", alert_feed(list(vm.alerts)), id="dash-alerts", eyebrow="Newest first")
    pipeline = section("Pipeline", funnel(list(vm.funnel)), id="dash-funnel") if vm.funnel else None
    grid = el("div",
              el("div", _top(ctx, vm), alerts, class_="dash-main"),
              el("div", el("div", sweep(ctx.status, "panel"), class_="dash-status"), _applying(vm), _day(vm.day, vm.funnel_line),
                 pipeline, _coverage(vm.coverage), _did(vm.did), class_="dash-side"),
              class_="dash-grid")
    foot = el("div", leads_box(ctx), _portals(vm.portals), class_="dash-foot")
    night = (el("div", _night(vm.night), _tonight.card(vm.tonight, id="dash-tonight", ctx=ctx, next_url="/") if vm.tonight else None,
                class_="dash-night")
             if vm.night or vm.tonight else None)
    return join([head, _setup(vm.setup), net, _ai.out_banner(vm.ai_out), status_card(vm), _sessions.card(ctx, vm.sessions, "/"),
                 _practice(vm.practice),
                 _briefing(vm), night, _needs(ctx, vm), _stats(vm), grid, foot])
