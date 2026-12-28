"""The "Tonight" card (dashboard and Before tonight): about how many applications will go out by themselves and how many will need
you (forecast.tonight's expected_by_itself and expected_need_you, from the measured share of forms that finish without you), the
one limit that binds it, how many jobs need a person, and the links that move it. Until that share is measured the card prints
no figure, only the forecast's own sentence. In Off and Review mode it offers the switch to Auto mode (POST /start/mode, the
control /start uses). Only numbers the forecast gives are shown. Pure: view-model in, Markup out.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Mapping, Optional

from ..ui.components import fig, link_button, post_form
from ..ui.context import Ctx
from ..ui.html import Markup, el, tpl

LIMITS_HREF = "/settings#limits"
BEFORE_HREF = "/before-tonight"
NO_NUMBER = ("off", "review")          # bindings where nothing goes out by itself: the forecast's sentence, no figure
MODE_HREF = "/start/mode"              # the mode switch of /start (routes/onboarding.start_mode), with its CSRF token
AUTO_TEXT = ("In Auto mode jobwatch sends a form by itself when every required answer is known and the site confirms it; a "
             "form with a question it cannot answer waits for you in Needs you.")


@dataclass(frozen=True)
class Tonight:
    expected: int = 0
    binding: str = ""
    limit_text: str = ""
    headline: str = ""
    practice: bool = False
    needs_person: int = 0
    needs_alert: int = 0              # on sites jobwatch cannot fill
    needs_assist: int = 0             # on sites where you check the form and submit it
    when: str = ""                    # "from now until 07:00", from the forecast's window
    by_itself: Optional[int] = None   # about how many go out (practice: are filled completely) by themselves; None: not measured
    need_you: Optional[int] = None    # about how many will stop on a question and need you; None: not measured


def _int(v: Any) -> int:
    try:
        return max(0, int(v or 0))
    except (TypeError, ValueError):
        return 0


def _hm(iso: Any) -> str:
    try:
        return datetime.fromisoformat(str(iso)[:19]).strftime("%H:%M")
    except ValueError:
        return ""


def tonight_vm(t: Optional[Mapping[str, Any]]) -> Optional[Tonight]:
    """forecast.tonight -> view-model; None when it could not be read."""
    if not isinstance(t, Mapping) or "expected" not in t:
        return None
    w = t.get("window") if isinstance(t.get("window"), Mapping) else {}
    np = t.get("needs_person") if isinstance(t.get("needs_person"), Mapping) else {}
    begin, end = _hm(w.get("begin")), _hm(w.get("end"))
    if w.get("all_day"):
        when = "until midnight"
    elif w.get("open_now"):
        when = "from now until %s" % end if end else ""
    else:
        when = "from %s to %s" % (begin, end) if begin and end else ""
    known = t.get("fillable_share") is not None and t.get("expected_by_itself") is not None
    return Tonight(expected=_int(t.get("expected")), binding=str(t.get("binding") or ""), limit_text=str(t.get("limit_text") or ""),
                   headline=str(t.get("headline") or ""), practice=bool(t.get("practice")), needs_person=_int(np.get("total")),
                   needs_alert=_int(np.get("alert")), needs_assist=_int(np.get("assist")), when=when,
                   by_itself=_int(t.get("expected_by_itself")) if known else None,
                   need_you=_int(t.get("expected_need_you")) if known else None)


def _figure(t: Tonight) -> list:
    """The measured figure: about N go out by themselves (practice: are filled completely), about M will need you."""
    n = t.by_itself or 0
    if t.practice:
        what = ("form" if n == 1 else "forms") + " filled completely"
    else:
        what = ("application goes" if n == 1 else "applications go") + " out by themselves"
    what += (" " + t.when if t.when else "") + ("; nothing is sent" if t.practice else "")
    need = "about %d will stop on a question and need you" % (t.need_you or 0)
    return [el("p", el("span", "About", class_="tonight__about"), el("span", str(n), class_="tonight__n"),
               el("span", what, class_="tonight__what"), class_="tonight__figure"),
            el("p", need[:1].upper() + need[1:] + ".", class_="tonight__line"),
            el("p", "The limit tonight: ", t.limit_text, ".", class_="tonight__line")]


def card(t: Optional[Tonight], with_before: bool = True, id: str = "tonight", ctx: Optional[Ctx] = None,
         next_url: str = "/") -> Markup:
    """section.tonight: the figure and its limit (or the forecast's sentence while nothing is measured), the jobs that need a
    person, the switch to Auto mode in Off and Review mode (with `ctx`), links to the limits and to Before tonight."""
    if t is None:
        return el("section", el("h2", "Tonight", class_="tonight__title", id=id + "-title"),
                  el("p", "The forecast for tonight could not be read right now.", class_="note"), class_="tonight", id=id,
                  aria_labelledby=id + "-title")
    if t.binding in NO_NUMBER or t.by_itself is None:
        body = [el("p", t.headline, class_="tonight__line")]
    else:
        body = _figure(t)
    if t.needs_person:
        body.append(el("p", tpl("{n} in your scope need a person: {a} on sites jobwatch cannot fill, {s} where you check the form "
                                "and submit it.", n=fig("%d %s" % (t.needs_person, "job" if t.needs_person == 1 else "jobs"), True),
                                a=str(t.needs_alert), s=str(t.needs_assist)), class_="tonight__line"))
    if t.binding in NO_NUMBER and ctx is not None:
        body.append(el("p", AUTO_TEXT, class_="tonight__line"))
        body.append(el("div", post_form(ctx, MODE_HREF, "Switch to Auto", next_url, kind="primary", fields={"auto_mode": "auto"}),
                       class_="tonight__links"))
    links = [link_button(LIMITS_HREF, "See limits", "ghost", "sm")]
    if with_before:
        links.append(link_button(BEFORE_HREF, "Answer what blocks most", "ghost", "sm", icon_name="chevron-right"))
    body.append(el("div", links, class_="tonight__links"))
    return el("section", el("h2", "Tonight", class_="tonight__title", id=id + "-title"), body, class_="tonight", id=id,
              aria_labelledby=id + "-title")
