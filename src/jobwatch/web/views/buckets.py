"""Applications by where they ended (/applications): Applied with proof, Sent with no confirmation seen, Waiting for you (the
questions that unlock the most jobs, the checks only you can do, the forms ready for your Submit), Manual (Open the posting,
Copy answers, I applied) and Failed (the reason and the link). The old list by status is one link away (?status=)."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Optional, Tuple

from ..ui.components import (ChipLink, chip_bar, empty, external_link, link_button, page_head, pager, post_form, section,
                             status_label)
from ..ui.context import Ctx
from ..ui.html import Markup, el, join
from ..ui.shell import document
from . import _mvp, _status

PER_PAGE = 25
LEDE = {"applied": "Sent and confirmed by the site. Each has its record: what was sent, when, and the confirmation.",
        "sent_unconfirmed": "Sent, but no confirmation page was seen: check your email or the employer's site. jobwatch never "
                            "sends these again.",
        "waiting": "Answer a question once and every job it holds goes again; the checks need you in the browser.",
        "manual": "jobwatch cannot finish these by itself; each says why. Open the posting, paste your answers, send it "
                  "yourself, then press I applied: jobwatch records it and never sends it again.",
        "failed": "These stopped with an error. The reason is on each one."}
CHECK_WORDS = {"code": "needs the emailed code", "captcha": "shows a CAPTCHA only you can solve",
               "signin": "needs you to sign in", "opened": "was opened for you and closed without a confirmation"}


@dataclass(frozen=True)
class Item:
    job_id: int
    title: str
    company: str = ""
    when: str = ""
    note: str = ""
    status: str = ""
    url: str = ""
    proof: bool = False


@dataclass(frozen=True)
class BucketsVM:
    bucket: str
    counts: Dict[str, int] = field(default_factory=dict)
    items: Tuple[Item, ...] = ()
    page: int = 1
    pages: int = 1
    groups: Tuple[Dict[str, Any], ...] = ()       # waiting: engine.inbox groups
    checks: Tuple[Tuple[Item, str], ...] = ()     # waiting: (job, kind)
    held: Tuple[Item, ...] = ()                   # waiting: the jobs a question holds
    more_groups: int = 0
    copy_text: str = ""                           # manual: the answers to paste
    status_code: str = ""                         # engine.queue_blockers: what holds the queue now (the status card)
    status_line: str = ""
    ext_health: Optional[Dict[str, Any]] = None


def _url(bucket: str, page: int = 1) -> str:
    return "/applications?bucket=%s" % bucket + ("&page=%d" % page if page > 1 else "")


def _title(i: Item) -> Markup:
    return el("a", i.title or "(untitled job)", href="/job/%d" % i.job_id, class_="bucket__title")


def _line(i: Item, *extra: Optional[Markup]) -> Markup:
    return el("li", el("div", _title(i), el("span", " · ".join(x for x in (i.company, i.when) if x), class_="bucket__meta"),
                       class_="bucket__head"),
              el("p", i.note, class_="bucket__note") if i.note else None,
              el("div", list(extra), class_="bucket__actions") if any(extra) else None, class_="bucket__item")


def _open(i: Item) -> Optional[Markup]:
    return external_link(i.url, "Open") if i.url else None


def _waiting(vm: BucketsVM) -> Markup:
    groups = [el("li", el("a", "Answer 1, unlock %d" % int(g.get("unlocks") or len(g.get("job_ids") or ())),
                          href="/needs-you#asked-q-%s" % g.get("key", ""), class_="bucket__unlock"),
                  el("span", str(g.get("label") or ""), class_="bucket__question"), class_="bucket__item")
              for g in vm.groups]
    more = el("p", "%d more questions are on Needs you." % vm.more_groups, class_="note") if vm.more_groups else None
    held = (el("ul", [_line(i, _open(i)) for i in vm.held], class_="bucket", aria_label="Jobs these questions hold")
            if vm.held else None)
    questions = section("Questions", el("ul", groups, class_="bucket") if groups else
                        el("p", "No question holds a job." if not vm.held else "Their questions are on Needs you.",
                           class_="note"), more, held, id="waiting-questions", level=3)
    checks = [_line(i, _open(i), el("span", CHECK_WORDS.get(kind, kind), class_="bucket__why")) for i, kind in vm.checks]
    checked = section("Checks only you can do", el("ul", checks, class_="bucket") if checks else
                      el("p", "No check waits for you.", class_="note"), id="waiting-checks", level=3,
                      actions=[link_button("/needs-you", "Open Needs you", "ghost", "sm")] if checks else ())
    ready = [_line(i, _open(i)) for i in vm.items]
    finish = section("Ready to finish", el("ul", ready, class_="bucket") if ready else
                     el("p", "No form waits for you to finish it.", class_="note"), id="waiting-ready", level=3,
                     lede="A filled form waiting for your Submit, or a step jobwatch could not do: open it and finish there.")
    pages = pager(vm.page, vm.pages, lambda n: _url("waiting", n)) if vm.pages > 1 else None
    return join([questions, checked, finish, pages])


def _list(ctx: Ctx, vm: BucketsVM) -> Markup:
    if not vm.items:
        return empty("Nothing here.", LEDE.get(vm.bucket, ""))
    if vm.bucket == "applied":
        rows = [_line(i, link_button("/applications/%d/proof" % i.job_id, "Proof", "ghost", "sm") if i.proof else None, _open(i))
                for i in vm.items]
    elif vm.bucket == "manual":
        rows = [_line(i, _open(i), post_form(ctx, "/job/%d/applied" % i.job_id, "I applied", next_url=_url("manual", vm.page),
                                             palette="Mark %s as applied" % (i.title or "this job")))
                for i in vm.items]
    elif vm.bucket == "failed":
        rows = [_line(Item(i.job_id, i.title, i.company, i.when, i.note or status_label(i.status), i.status, i.url), _open(i))
                for i in vm.items]
    else:
        rows = [_line(i, _open(i)) for i in vm.items]
    copy = _mvp.copy_button(vm.copy_text, id="manual-copy") if vm.bucket == "manual" and vm.copy_text else None
    return join([copy, el("ul", rows, class_="bucket"),
                 pager(vm.page, vm.pages, lambda n: _url(vm.bucket, n)) if vm.pages > 1 else None])


def render(ctx: Ctx, vm: BucketsVM) -> Markup:
    chips = chip_bar([ChipLink(_url(k), label, current=k == vm.bucket, count=vm.counts.get(k, 0)) for k, label in _mvp.BUCKETS],
                     "Applications by where they ended")
    head = page_head("Applications", lede=LEDE.get(vm.bucket, ""),
                     actions=[link_button("/applications?status=", "Every application", "ghost", "sm"),
                              link_button("/applications.csv", "Download CSV", "ghost", "sm", icon_name="download")])
    body = _waiting(vm) if vm.bucket == "waiting" else _list(ctx, vm)
    progress = vm.counts.get("in_progress", 0)
    busy = el("p", "%d in progress now." % progress, class_="note") if progress else None
    status = _status.card(_status.RunStatus(vm.status_code, vm.status_line, vm.ext_health), "/applications", "apps-status")
    return document(ctx, "Applications", join([head, status, chips, busy, body]), active="/applications", heading=False)


def answers_text(answers: Dict[str, Any]) -> str:
    """The answers a person pastes into a form jobwatch does not fill, one per line; empty ones left out."""
    def yes_no(v: Any) -> str:
        return "" if v is None else ("Yes" if v else "No")
    rows = [("Name", " ".join(str(answers.get(k) or "") for k in ("first_name", "last_name")).strip()),
            ("Email", answers.get("email")), ("Phone", answers.get("phone")),
            ("Location", ", ".join(str(answers.get(k)) for k in ("city", "country") if answers.get(k))),
            ("LinkedIn", answers.get("linkedin")), ("GitHub", answers.get("github")), ("Website", answers.get("website")),
            ("Current title", answers.get("current_title")), ("Years of experience", answers.get("yoe")),
            ("Notice period (days)", answers.get("notice_days")), ("Available from", answers.get("available_from")),
            ("Current CTC", answers.get("current_ctc")), ("Expected CTC", answers.get("expected_ctc")),
            ("Authorised to work", yes_no(answers.get("authorized_to_work"))),
            ("Needs sponsorship", yes_no(answers.get("needs_sponsorship"))),
            ("Willing to relocate", yes_no(answers.get("willing_to_relocate"))),
            ("Willing to work on-site", yes_no(answers.get("willing_onsite")))]
    return "\n".join("%s: %s" % (k, v) for k, v in rows if v not in (None, ""))
