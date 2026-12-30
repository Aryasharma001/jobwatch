"""The one status card at the top of Dashboard, Needs you and Applications: why applying is not moving (engine.queue_blockers),
what the browser extension is doing (engine.ext_health, when it is a banner) and, on the dashboard, why nothing on this computer
can fill forms. Every fact is said once, and the card offers one next action. No hooks; the sentence of the queue keeps the id
the page gave it before (dash-queue-status, needs-status, apps-status).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, List, Mapping, Optional, Tuple

from ..ui.components import link_button
from ..ui.html import Markup, el, tpl

RUNNER_CODES = ("no_browser", "extension")          # queue_blockers codes that are about what fills the forms
WARN_CODES = ("off", "setup", "checklist", "no_browser", "daily_cap", "needs_full", "extension", "questions")
EXT_HREF = "/settings#extension"
# blocker code -> (label, href) of the next action; a page leaves out an action that points at itself
ACTIONS = {"off": ("Choose Review or Auto", "/profile#applying"), "setup": ("Finish Setup", "/setup"),
           "checklist": ("Finish the checklist", "/start"),
           "no_browser": ("Browser extension settings", EXT_HREF), "extension": ("Browser extension settings", EXT_HREF),
           "daily_cap": ("Change the daily cap", "/settings#pacing"), "window": ("Change the applying hours", "/settings#pacing"),
           "needs_full": ("Open Needs you", "/needs-you"), "questions": ("Open Needs you", "/needs-you")}


@dataclass(frozen=True)
class RunStatus:
    code: str = ""                  # engine.queue_blockers code ("" when nothing holds the queue)
    text: str = ""                  # its sentence
    ext: Optional[Mapping[str, Any]] = None     # engine.ext_health when the pages show it as a banner
    runner: str = ""                # dashboard only: "playwright" (not installed) or "browser" (no Chrome), "" when one is there
    no_browser: int = 0             # dashboard only: applications that stopped with NO_BROWSER


def _ext_text(ext: Optional[Mapping[str, Any]]) -> str:
    return str(ext.get("text") or "").strip().rstrip(".") + "." if ext and ext.get("banner") and ext.get("text") else ""


def _install(runner: str) -> Optional[Markup]:
    if runner == "browser":
        return tpl("Playwright is installed, but no Chrome was found on this computer: install Chrome, or run {cmd}.",
                   cmd=el("code", "python -m playwright install chromium"))
    if runner == "playwright":
        return tpl("Filling forms on this computer needs Playwright, which is not installed. Run {pw}; jobwatch then drives your "
                   "own Chrome (without Chrome, also run {cr}). The browser extension works without either.",
                   pw=el("code", "pip install playwright"),
                   cr=el("code", "python -m playwright install chromium"))
    return None


def _action(st: RunStatus, here: str) -> Optional[Tuple[str, str]]:
    if st.code in ACTIONS:
        act = ACTIONS[st.code]
    elif st.runner or st.no_browser or _ext_text(st.ext):
        act = ("Browser extension settings", EXT_HREF)
    else:
        return None
    return None if act[1].split("#", 1)[0] == here else act


def card(st: RunStatus, here: str, line_id: str) -> Optional[Markup]:
    """div.status-card, or None when there is nothing to say. `here` is the page's own path (its action is left out); `line_id`
    is the id of the queue sentence."""
    lines: List[Markup] = []
    if st.text:
        lines.append(el("p", st.text, class_="status-card__head", id=line_id))
    ext = _ext_text(st.ext)
    if ext and st.code not in RUNNER_CODES:
        lines.append(el("p", ext, class_="status-card__head" if not lines else "status-card__line"))
    install = _install(st.runner)
    if install is not None:
        if not lines:
            lines.append(el("p", "Nothing on this computer can fill application forms right now.", class_="status-card__head"))
        lines.append(el("p", install, class_="status-card__line"))
    if st.no_browser:
        n = st.no_browser
        lines.append(el("p", "%d %s because no browser was available; Applications lists %s under No browser."
                        % (n, "application stopped" if n == 1 else "applications stopped", "it" if n == 1 else "them"),
                        class_="status-card__line"))
    if not lines:
        return None
    act = _action(st, here)
    warn = st.code in WARN_CODES or bool(st.runner) or bool(st.no_browser) or (bool(ext) and (st.ext or {}).get("state") != "filling")
    return el("div", el("div", lines, class_="status-card__text"),
              el("div", link_button(act[1], act[0], "secondary", "sm", icon_name="chevron-right"), class_="status-card__act")
              if act else None,
              class_="notice status-card notice--" + ("warn" if warn else "info"), role="status")
