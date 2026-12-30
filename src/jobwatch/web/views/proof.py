"""The record of one sent application (/applications/<id>/proof, from proof.record): what was sent, from where each answer came,
the resume file and its fingerprint, the confirmation and the screenshot. An AI answer links to where it can be edited."""
from __future__ import annotations

from typing import Any, Dict

from ..ui.components import Column, external_link, ledger, meta_list, page_head, section
from ..ui.context import Ctx
from ..ui.html import Markup, el, join
from ..ui.shell import document


def render(ctx: Ctx, job_id: int, rec: Dict[str, Any]) -> Markup:
    title = str(rec.get("title") or "Application")
    head = page_head(title, eyebrow=str(rec.get("company") or ""),
                     lede="Sent %s." % str(rec.get("sent_at") or "")[:16].replace("T", " "),
                     actions=[external_link(rec["url"], "Open the posting")] if rec.get("url") else ())
    facts = meta_list([("Resume", str(rec.get("resume_name") or "not recorded")),
                       ("Resume fingerprint", str(rec.get("resume_sha256") or "")[:16] or "not recorded"),
                       ("Confirmation", str(rec.get("confirmation") or "none seen"))])
    rows = []
    for a in rec.get("answers") or []:
        source = str(a.get("source") or "")
        edit = el("a", "Edit", href="/ai-answers") if source == "AI" else None
        rows.append([str(a.get("label") or ""), str(a.get("answer") or ""), source, edit])
    answers = ledger([Column("Question"), Column("Answer"), Column("From"), Column("", hidden_label=True)], rows,
                     "Every answer sent", empty=el("p", "No answers were recorded.", class_="note"))
    shot = (el("img", src="/applications/%d/proof.jpg" % int(job_id), alt="The application as it was sent", class_="proof__shot")
            if rec.get("screenshot") else None)                  # routes.applications.proof_shot serves it by its file name
    desc = (section("The posting as it was", el("pre", str(rec.get("description_snapshot"))[:20000], class_="proof__desc"),
                    id="proof-posting", level=3) if rec.get("description_snapshot") else None)
    body = join([head, facts, section("Answers", answers, id="proof-answers", level=3), shot, desc,
                 el("p", el("a", "Back to Applications", href="/applications?bucket=applied"), class_="note")])
    return document(ctx, title, body, active="/applications", heading=False)
