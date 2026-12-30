"""Not interested: the one-click icon button, the Restore button, and the reason menu (job page, and compact on a list row).

Hooks: details.reject > summary + .reject__panel; the panel holds form[data-enhance] with one submit button per reason
(name="reason") and, apart from them, the company button, a form with data-confirm. Everything is a plain POST form, so it works
without JS.
"""
from __future__ import annotations

from typing import Optional

from ....models import NOT_INTERESTED_REASONS
from ..context import Ctx
from ..html import Markup, el
from .buttons import button, csrf, hidden, post_form
from .icons import icon

NO_REASON = "No reason"


def _who(title: str, company: str) -> str:
    return ", ".join(x for x in (title, company) if x)


def reject_name(title: str, company: str) -> str:
    """The accessible name of a job's Not interested control: unique per row."""
    return "Not interested: " + (_who(title, company) or "this job")


def reject_button(ctx: Ctx, job_id: int, title: str, company: str, next_url: str) -> Markup:
    """One click, icon only (wire rows). Never carries the company option: that one needs a visible label and a confirmation."""
    return post_form(ctx, "/job/%d/not-interested" % job_id, reject_name(title, company), next_url, kind="ghost",
                     icon_name="dismiss", icon_only=True, key_action="dismiss")


def restore_button(ctx: Ctx, job_id: int, title: str, company: str, next_url: str, icon_only: bool = False,
                   kind: str = "ghost", size: str = "sm") -> Markup:
    label = "Restore" + (": " + _who(title, company) if icon_only and _who(title, company) else "")
    return post_form(ctx, "/job/%d/not-interested/undo" % job_id, label, next_url, kind=kind, size=size, icon_name="refresh",
                     icon_only=icon_only, key_action="dismiss" if icon_only else None)


def reject_menu(ctx: Ctx, job_id: int, title: str, company: str, next_url: str, kind: str = "ghost", size: str = "sm",
                compact: bool = False) -> Markup:
    """details.reject: "Not interested" opens the reasons (each its own button) and, under them, a separate "Not interested in
    <company>" button that asks for confirmation. compact=True (a list row): the summary is the icon alone, and the reasons form
    carries data-key-action="dismiss", so the d key turns the job down with no reason."""
    who = _who(title, company)
    if compact:
        summary = el("summary", icon("dismiss"), el("span", reject_name(title, company), class_="visually-hidden"),
                     class_="btn btn--ghost btn--icon btn--sm", title="Not interested")
    else:
        summary = el("summary", icon("dismiss"), el("span", "Not interested", class_="btn__label"),
                     el("span", ": " + who, class_="visually-hidden") if who else None,
                     class_="btn btn--%s%s" % (kind, " btn--sm" if size == "sm" else ""))
    reasons = el("form", csrf(ctx), hidden("next", next_url) if next_url else None,
                 [button(label, kind="ghost", size="sm", type_="submit", name="reason", value=key)
                  for key, label in NOT_INTERESTED_REASONS] + [button(NO_REASON, kind="ghost", size="sm", type_="submit")],
                 method="post", action="/job/%d/not-interested" % job_id, class_="inline-form reject__reasons", data_enhance=True,
                 data_key_action="dismiss" if compact else None)
    other: Optional[Markup] = None
    if company:
        other = post_form(ctx, "/job/%d/not-interested" % job_id, "Not interested in " + company, next_url, kind="danger",
                          fields={"company": "1", "reason": "company"}, extra_class="reject__company",
                          confirm="Not interested in any job at %s? You can undo this right after, or remove the company "
                                  "in Settings." % company)
    return el("details", summary,
              el("div", el("p", "Why? (optional)", class_="reject__lead"), reasons, other, class_="reject__panel"),
              class_="reject" + (" reject--row" if compact else ""))
