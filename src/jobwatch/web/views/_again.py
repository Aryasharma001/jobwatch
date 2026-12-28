"""The guard for a job whose Submit was already clicked once (engine.submit_clicked), on the job page and on Needs you: a warning
and an "Apply again anyway" checkbox (field apply_again) instead of a one-click retry. The routes start the job again, and pass
its id to engine.requeue_answered as apply_again, only when the box is ticked. Pure; no hooks.
"""
from __future__ import annotations

from ..ui.components import button, check, csrf, hidden
from ..ui.context import Ctx
from ..ui.html import Markup, el

CLICKED_TEXT = "A Submit click was already sent for this job; applying again may send a second application"
FIELD = "apply_again"
LABEL = "Apply again anyway"


def warning() -> Markup:
    return el("p", CLICKED_TEXT + ".", class_="again__warn")


def tick(job_id: int, prefix: str) -> Markup:
    return check(FIELD, LABEL, id="%s-again-%d" % (prefix, int(job_id)))


def job_form(ctx: Ctx, job_id: int, next_url: str) -> Markup:
    """The job page's Assisted apply for such a job (POST /job/<id>/apply with apply_again)."""
    return el("form", csrf(ctx), hidden("next", next_url), warning(),
              el("div", tick(job_id, "jd"), button("Assisted apply", "secondary", type_="submit", icon_name="bolt"),
                 class_="again__row"),
              method="post", action="/job/%d/apply" % int(job_id), class_="again")
