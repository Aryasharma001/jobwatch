"""Getting started (/start): the live ledger of the first run. Five ruled steps (profile saved, first market sweep, jobs found,
strong fits waiting, applying), the setup checklist, the Auto mode switch (POST /start/mode), the Start applying button
(POST /start/apply) and the honest split of where your applications stand (by jobwatch, by you).

Hooks (forms.js): [data-journey][data-poll] polls /api/journey every 2 s while the first sweep runs and reloads the page when it
is done; inside it progress[data-sweep-bar] and [data-sweep-text] are kept fresh. data-poll is left out once the sweep is done.
Domain chip forms are form[data-enhance].
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Optional, Tuple

from ..ui.components import (button, csrf, fig, form_actions, link_button, page_head, post_form, section, stamp)
from ..ui.context import Ctx
from ..ui.html import Markup, el, join, tpl
from ..ui.shell import document
from . import _overnight
from .dashboard import DID_ROWS
from ._profile_fields import MODES, DomainsForm, domain_tools, domains_form, mode_choice

TITLE = "Getting started"
DONE, TODO = ("done", "Done", "ok"), ("todo", "Not yet", "muted")
STATS_ROWS = DID_ROWS        # the dashboard's "Where your applications stand now", the same words and the same split


@dataclass(frozen=True)
class CheckItem:
    label: str
    ok: bool
    fix_url: str = "/profile#answers"


@dataclass(frozen=True)
class StartVM:
    profile_done: bool = True
    sweep_done: bool = False
    sweep_running: bool = False
    progress: Optional[Tuple[int, int]] = None
    strong: int = 0
    stretch: int = 0
    total: int = 0
    applyable_strong: int = 0
    mode: str = "off"
    checklist: Tuple[CheckItem, ...] = ()
    ready: bool = False
    started: bool = False
    queued: int = 0
    done_today: int = 0
    cap: int = 0
    since: str = "today"          # the cap day's start in words (_limits.since_text)
    applying_now: Optional[int] = None
    waiting: Optional[int] = None
    parallel: Optional[int] = None
    domains: Optional[DomainsForm] = None
    stats: Optional[Mapping[str, int]] = None
    overnight: Optional[_overnight.OvernightVM] = None     # the overnight checklist; None leaves it out


def _int(x: Any) -> int:
    try:
        return int(x)
    except (TypeError, ValueError):
        return 0


def _opt_int(d: Mapping[str, Any], key: str) -> Optional[int]:
    return _int(d[key]) if key in d and d[key] is not None else None


def local_url(url: Any, default: str = "/profile#answers") -> str:
    """Only same-site paths are linked; anything else (javascript:, //host, backslashes) falls back to the default."""
    u = str(url or "")
    return u if u.startswith("/") and not u.startswith("//") and "\\" not in u else default


def start_vm(j: Mapping[str, Any], labels: Mapping[str, str], stats: Optional[Mapping[str, Any]] = None) -> StartVM:
    """Map a journey dict (engine.journey or App.journey) to the view-model. Pure; tolerant of missing keys."""
    j = j if isinstance(j, Mapping) else {}
    counts = j.get("counts") if isinstance(j.get("counts"), Mapping) else {}
    ap = j.get("apply") if isinstance(j.get("apply"), Mapping) else {}
    prog = j.get("progress")
    progress = None
    if isinstance(prog, (list, tuple)) and len(prog) == 2 and _int(prog[1]) > 0:
        progress = (_int(prog[0]), _int(prog[1]))
    items = tuple(CheckItem(str(c.get("label") or ""), bool(c.get("ok")), local_url(c.get("fix_url")))
                  for c in (j.get("checklist") or []) if isinstance(c, Mapping))
    card = None
    if isinstance(stats, Mapping):
        card = {k: _int(stats.get(k)) for k, _l, _n, _h in STATS_ROWS}
    return StartVM(profile_done=bool(j.get("profile_done", True)), sweep_done=bool(j.get("sweep_done")),
                   sweep_running=bool(j.get("sweep_running")), progress=progress,
                   strong=_int(counts.get("strong")), stretch=_int(counts.get("stretch")), total=_int(counts.get("total")),
                   applyable_strong=_int(counts.get("applyable_strong")),
                   mode=j.get("mode") if j.get("mode") in MODES else "off", checklist=items, ready=bool(j.get("ready_to_apply")),
                   started=bool(ap.get("started")), queued=_int(ap.get("queued")), done_today=_int(ap.get("done_today")),
                   cap=_int(ap.get("cap")), applying_now=_opt_int(ap, "applying_now"), waiting=_opt_int(ap, "waiting"),
                   parallel=_opt_int(ap, "parallel"),
                   domains=domains_form(j.get("domains") or [], labels, next_url="/start"), stats=card)


# ---------------------------------------------------------------------------------------------------- pieces
def _step(n: int, state: Tuple[str, str, str], title: str, *body: object) -> Markup:
    """state = (class suffix done | current | todo, stamp text, stamp variant): the stamp says what the step's body says."""
    state, label, variant = state
    return el("li", el("span", "%02d" % n, class_="journey__num", aria_hidden="true"),
              el("div", el("div", el("h2", title, class_="journey__title"), stamp(label, variant), class_="journey__head"),
                 el("div", list(body), class_="journey__body"), class_="journey__main"),
              class_="journey__step journey__step--" + state)


def checklist(items: Tuple[CheckItem, ...]) -> Markup:
    if not items:
        return Markup("")
    rows = []
    for it in items:
        fix = None if it.ok else el("a", "Fix this", class_="checklist__fix", href=it.fix_url)
        rows.append(el("li", stamp("Ready", "ok") if it.ok else stamp("Missing", "signal"),
                       el("span", it.label, class_="checklist__label"), fix,
                       class_="checklist__item" + ("" if it.ok else " is-attention")))
    return el("ul", rows, class_="checklist", aria_label="What applying needs")


def _sweep_body(ctx: Ctx, vm: StartVM) -> Markup:
    if vm.sweep_done:
        return el("p", "The first sweep is finished. jobwatch alerts you when a new job fits.")
    if vm.sweep_running or vm.progress:
        if vm.progress:
            bar = el("progress", class_="progress", value=str(vm.progress[0]), max=str(vm.progress[1]),
                     aria_label="Sweep progress", data_sweep_bar=True)
            text = "%d of %d companies checked" % vm.progress
        else:
            bar = el("progress", class_="progress", aria_label="Sweep progress", data_sweep_bar=True)
            text = "Sweep running..."
        return join([bar, el("p", text, class_="journey__progress", data_sweep_text=True, aria_live="polite"),
                     el("p", "This can take several minutes. You can leave this page open or come back later.", class_="note"),
                     el("noscript", el("p", "Reload this page to see the latest progress.", class_="note"))])
    return join([el("p", "The first sweep has not started. It reads the public job boards and stores every software opening quietly."),
                 post_form(ctx, "/settings/market-now", "Start the first sweep", "/start", kind="primary", size="md",
                           icon_name="play")])


def _found_body(vm: StartVM) -> Markup:
    if not vm.sweep_done:
        return el("p", "Counted when the first sweep finishes.", class_="note")
    return join([el("p", tpl("{n} software jobs known. Every one is ranked against your profile.", n=fig(vm.total))),
                 el("div", link_button("/jobs?tier=all", "See every software job", "ghost"), class_="actions")])


def _fits_body(ctx: Ctx, vm: StartVM) -> Markup:
    if not vm.sweep_done:
        return el("p", "Your matches, and the industries jobwatch detects for you, appear here when the sweep finishes.", class_="note")
    out = [el("p", tpl("{s} strong fits and {t} stretch wait for you.", s=fig(vm.strong), t=fig(vm.stretch))),
           el("div", link_button("/jobs?tier=strong", "Review matches", "primary"), class_="actions")]
    if vm.domains is not None:
        out += [el("h3", "Your background", class_="journey__sub"),
                el("p", "Detected industries help rank matches higher. Remove any that are wrong.", class_="note"),
                domain_tools(ctx, vm.domains)]
    return join(out)


def _mode_form(ctx: Ctx, vm: StartVM) -> Markup:
    return el("form", csrf(ctx), mode_choice(vm.mode, legend="How jobwatch applies"),
              form_actions(button("Save mode", type_="submit")),
              method="post", action="/start/mode", class_="form journey__mode", data_enhance=True)


def _apply_body(ctx: Ctx, vm: StartVM) -> Markup:
    n = min(vm.applyable_strong, max(vm.cap - vm.done_today, 0))
    checks = checklist(vm.checklist)
    blocked = [c.label for c in vm.checklist if not c.ok]
    if vm.mode == "off":
        top = [el("p", tpl("Auto-apply is {off}, so you apply yourself. Open a match and use Assisted apply, or choose Review "
                           "below to let jobwatch fill forms for you.", off=el("strong", "off"))), checks]
    elif vm.started:
        how = ("Each one is submitted only when every required answer is known, never on a CAPTCHA." if vm.mode == "auto"
               else "A browser window opens for each one. Check it and click Submit yourself.")
        live = None
        if vm.mode == "auto" and vm.applying_now is not None:
            live = el("p", tpl("{a} applying now, {w} waiting, up to {p} at the same time.", a=fig(vm.applying_now),
                               w=fig(vm.waiting or 0), p=fig(vm.parallel or 1)), class_="journey__live")
        started_line = ("Applying has started: %d queued." % vm.queued if vm.queued
                        else "Applying has started. Nothing is waiting in the queue right now.")
        top = [el("p", el("strong", started_line), " ", how), live,
               el("div", link_button("/applications", "Applications"), link_button("/needs-you", "Needs you"), class_="actions")]
    else:
        label = ("Start applying to the top %d (you check each one)" % n) if vm.mode == "review" else "Start applying now"
        if vm.ready and vm.sweep_done and n > 0:
            action = el("form", csrf(ctx), button(label, "primary", type_="submit", icon_name="bolt"),
                        method="post", action="/start/apply", class_="inline-form")
        elif n > 0:
            action = button(label, "primary", disabled=True)
        else:
            action = None                     # nothing to apply to: the line above says why, a button would do nothing
        intro = ("Review mode: jobwatch fills each form in your browser and stops. You read it and click Submit." if vm.mode == "review"
                 else "Auto mode: jobwatch starts applying by itself when the sweep ends, and submits only when every required "
                      "question is answered.")
        why = None
        if blocked:
            why = el("p", "Finish the checklist below first: " + ", ".join(blocked) + ".", class_="journey__why")
        elif not vm.sweep_done:
            why = el("p", "Available when the sweep finishes.", class_="note")
        elif n == 0 and vm.applyable_strong and vm.cap <= vm.done_today:
            why = el("p", "Today's daily cap is reached, so nothing more starts today. Raise it under Settings, Pacing.",
                     class_="note")
        elif n == 0:
            why = el("p", "No jobs that jobwatch can apply to automatically yet. New ones will appear under Jobs.", class_="note")
        top = [el("p", intro), why, checks, el("div", action, class_="actions") if action else None]
    cap = el("p", "Applied %s: %d of %d (the daily limit; practice fills never count)." % (vm.since, vm.done_today, vm.cap),
             class_="note") if vm.cap else None
    return join(top + [cap, _mode_form(ctx, vm)])


def stats_card(stats: Optional[Mapping[str, int]]) -> Markup:
    """Where your applications stand, by jobwatch and by you: real counts only, no percentages."""
    if stats is None:
        return Markup("")
    rows = [el("li", el("a", el("strong", str(stats.get(k, 0))), " ", label, href=href, class_="split__link"),
               el("span", note, class_="split__note"), class_="split__row") for k, label, note, href in STATS_ROWS]
    return section("Where your applications stand now", el("ul", rows, class_="split"),
                   el("p", "jobwatch finds, ranks and prepares applications. CAPTCHAs, emailed codes and essays stay with you. "
                           "Sites it cannot fill by itself, such as LinkedIn, Naukri, Indeed or a Workday employer, stay "
                           "with you until you turn them on under ", el("a", "Settings, Signed-in sites", href="/settings#sessions"),
                           " and sign in there yourself.", class_="note"),
                   id="stats-card")


def step_states(vm: StartVM) -> Tuple[Tuple[str, str, str], ...]:
    """The five steps' (class, stamp, variant), each from the state its body describes."""
    running = vm.sweep_running or vm.progress is not None
    sweep = DONE if vm.sweep_done else ("current", "In progress", "") if running else (
        ("current", "Not started", "") if vm.profile_done else TODO)
    if not vm.sweep_done:
        fits = TODO
    elif vm.started:
        fits = DONE
    else:
        fits = ("current", "Waiting for you", "") if vm.strong or vm.stretch else ("current", "None yet", "muted")
    applying = ("done", "Started", "ok") if vm.started else ("current", "Not started", "") if vm.sweep_done else TODO
    return (DONE if vm.profile_done else ("current", "Not saved yet", ""), sweep, DONE if vm.sweep_done else TODO, fits, applying)


def render(ctx: Ctx, vm: StartVM) -> Markup:
    done = vm.sweep_done
    states = step_states(vm)
    steps = el("ol",
               _step(1, states[0], "Profile saved",
                     el("p", "Your profile is saved. Change it any time in ", el("a", "Profile and answers", href="/profile"), ".")),
               _step(2, states[1], "First market sweep", _sweep_body(ctx, vm)),
               _step(3, states[2], "Jobs found", _found_body(vm)),
               _step(4, states[3], "Strong fits waiting", _fits_body(ctx, vm)),
               _step(5, states[4], "Applying", _apply_body(ctx, vm)),
               class_="journey__steps")
    head = page_head(TITLE, eyebrow="Your first run", lede="Here is where you are, and what to do next.",
                     actions=[link_button("/", "Open dashboard", "ghost", icon_name="dashboard")])
    box = el("div", steps, class_="journey", data_journey=True, data_poll=None if done else "1")
    night = _overnight.checklist(vm.overnight, eyebrow="Overnight") if vm.overnight is not None else None
    return document(ctx, TITLE, join([head, box, night, stats_card(vm.stats)]), heading=False)
