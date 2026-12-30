"""The permanent record of each sent application. Owner: proof stream (MVP v2, workstream D).

capture(store, job_id) runs where an application run ends SUBMITTED or UNCONFIRMED (applyqueue, linkedinlane, sessionlane, the
extension's result, "marked as applied" on a job page). It writes one `proofs` row with what was sent: title, company, address,
a snapshot of the description, the resume file's name and sha256, every answer sent with its source (your facts, saved answer,
AI, you typed), the confirmation wording and the times, and the name of the run's one small picture (a viewport JPEG the runner
takes at the confirmation or at an UNCONFIRMED end, kept in screenshots/sent for paths.SENT_SCREENSHOT_DAYS; never a full-page
screenshot, never a path). The row is never pruned (the application log is), stays with its job on `--new-profile
--keep-history` and moves away with everything else on a plain `--new-profile`.

The answers come from the application log's answer_summary rows, so record.py's privacy rule already applies: a sensitive
answer is never stored, a file is kept by name only. record() and recent() are what the Applications page reads.
"""
from __future__ import annotations

import hashlib
import os
import re
from typing import Any, Dict, List, Optional

from . import diagnostics, paths

SENT = ("SUBMITTED", "UNCONFIRMED")
BUCKETS = {"SUBMITTED": "applied", "UNCONFIRMED": "sent_unconfirmed"}     # without engine.bucket
MAX_DESCRIPTION = 20000
EDIT = {"AI": "/ai-answers", "saved answer": "/profile#rules"}
_STATUS_KINDS = ("queued", "needs_you", "filled", "submitted", "unconfirmed", "not_sent", "failed", "skipped", "not_interested",
                 "restored", "released")
_SAVED = ("saved rule", "saved answer", "answers")
_YOU = ("you", "you typed", "typed by you")
_AI_FALLBACK = ("your AI model", "your skill years and answers", "your title, years, employer and skill years")
_SHOT_RX = re.compile(r"screenshot: .+?\.(?:png|jpe?g)", re.I)


def capture(store: Any, job_id: int, shot: str = "") -> Optional[int]:
    """Write the record of the job's newest application when it is SUBMITTED or UNCONFIRMED -> the record's id (the same id
    when this application already has one), None when there is nothing sent to record. `shot`: the small picture the runner
    took when the run ended UNCONFIRMED (its "sent_screenshot" record), a name in screenshots/sent. Never raises."""
    try:
        jid = int(job_id)
        last = (store.application_history(jid, 1) or [None])[0]
        if not last or last.get("status") not in SENT:
            return None
        old = store.proofs_for([jid]).get(jid)
        if old and old["status"] == last["status"] and (old.get("data") or {}).get("sent_at") == last.get("time"):
            return int(old["id"])
        data = _build(store, jid, shot)
        if not data:
            return None
        pid = store.add_proof(jid, data["status"], data)
        paths.sweep_sent_screenshots()
        return pid
    except Exception as e:
        try:
            diagnostics.log_exception("proof", e)
        except Exception:
            pass
        return None


def record(store: Any, job_id: int) -> Dict[str, Any]:
    """The record of the job's sent application: {job_id, title, company, location, url, source, description_snapshot,
    resume_name, resume_sha256, answers: [{label, answer, source, detail, sensitive, verified, edit}], confirmation,
    confirmation_url, status, note, via, sent_at, screenshot (its file name in screenshots/sent while kept, else ""),
    recorded (False: shown from what the log still holds, for an application sent before records were written)}.
    {} for a job never sent."""
    try:
        jid = int(job_id)
        row = store.proofs_for([jid]).get(jid)
        if row:
            return _shown(row.get("data") or {}, True)
        data = _build(store, jid)
        return _shown(data, False) if data else {}
    except Exception:
        return {}


def recent(store: Any, bucket: str, limit: int = 50, offset: int = 0) -> List[Dict[str, Any]]:
    """Records of the sent applications in `bucket` ("applied" or "sent_unconfirmed"; engine.bucket decides when it exists),
    newest first, each with its `bucket` and `apply_again` False: a sent application is never offered for applying again.
    Any other bucket -> []. Never raises."""
    try:
        rows = [r for r in store.latest_applications() if r.get("status") in SENT and _bucket(r) == bucket]
        rows.sort(key=lambda r: (str(r.get("time") or ""), int(r.get("job_id") or 0)), reverse=True)
        start = max(0, int(offset))
        rows = rows[start:start + max(0, int(limit))]
        stored = store.proofs_for([int(r["job_id"]) for r in rows])
        out = []
        for r in rows:
            jid = int(r["job_id"])
            p = stored.get(jid)
            shown = _shown(p.get("data") or {}, True) if p else _shown(_build(store, jid), False)
            out.append(dict(shown, job_id=jid, bucket=bucket, apply_again=False))
        return out
    except Exception:
        return []


def _bucket(row: Dict[str, Any]) -> str:
    from . import engine
    fn = getattr(engine, "bucket", None)
    if callable(fn):
        try:
            return str(fn(row))
        except Exception:
            pass
    return BUCKETS.get(str(row.get("status") or ""), "")


def _shown(data: Dict[str, Any], recorded: bool) -> Dict[str, Any]:
    out = dict(data or {})
    out["screenshot"] = _kept(out.get("screenshot"))
    out["note"] = _without_paths(out.get("note"))
    out["recorded"] = recorded
    return out


def _kept(name: Any) -> str:
    """The file name when screenshots/sent still holds it, else "" (never a path)."""
    name = str(name or "").replace("\\", "/").rpartition("/")[2]
    return name if name and (paths.sent_screenshots_dir() / name).is_file() else ""


def _without_paths(note: Any) -> str:
    return _SHOT_RX.sub("screenshot taken", str(note or ""))


def _build(store: Any, jid: int, shot: str = "") -> Dict[str, Any]:
    job = store.get_job(jid)
    last = (store.application_history(jid, 1) or [None])[0]
    if not job or not last or last.get("status") not in SENT:
        return {}
    events = store.application_events(jid)
    end = max((i for i, e in enumerate(events) if e.get("kind") in ("submitted", "unconfirmed")), default=None)
    rows: List[Dict[str, Any]] = []
    conf: Dict[str, Any] = {}
    via = "server"
    if end is not None:
        via = str(events[end].get("via") or via)
        start = max((i for i in range(end) if events[i].get("kind") in _STATUS_KINDS), default=-1)
        summary = next((e for e in reversed(events[start + 1:end]) if e.get("kind") == "answer_summary"), None)
        rows = [r for r in ((summary or {}).get("data") or {}).get("rows") or [] if isinstance(r, dict)]
        conf = next((e for e in events[end + 1:] if e.get("kind") == "confirmation"), None) or {}
    sent = [r for r in rows if r.get("filled")]
    conf_data = conf.get("data") if isinstance(conf.get("data"), dict) else {}
    resume_name, resume_sha = _resume(job, sent)
    return {"job_id": jid, "title": str(job.get("title") or ""), "company": str(job.get("company") or ""),
            "location": str(job.get("location") or ""), "url": str(job.get("url") or job.get("apply_url") or ""),
            "source": str(job.get("source") or ""),
            "description_snapshot": str(job.get("description") or "")[:MAX_DESCRIPTION],
            "resume_name": resume_name, "resume_sha256": resume_sha, "answers": [_answer(r) for r in sent],
            "confirmation": str(conf.get("text") or ""), "confirmation_url": str(conf_data.get("url") or ""),
            "status": str(last["status"]), "note": _without_paths(last.get("note")), "via": via,
            "sent_at": str(last.get("time") or ""),
            "screenshot": _kept(conf_data.get("screenshot")) or _kept(shot)}


def _ai_sources() -> tuple:
    try:
        from .ai import answer as ai_answer
        return (ai_answer.SOURCE, ai_answer.SOURCE_CODE, ai_answer.SOURCE_TEMPLATE)
    except Exception:
        return _AI_FALLBACK


def _source(row: Dict[str, Any]) -> str:
    s = str(row.get("source") or "")
    if s in _ai_sources():
        return "AI"
    if s in _SAVED:
        return "saved answer"
    if s in _YOU:
        return "you typed"
    return "your facts"


def _answer(row: Dict[str, Any]) -> Dict[str, Any]:
    source = _source(row)
    return {"label": str(row.get("label") or ""), "answer": "" if row.get("sensitive") else str(row.get("answer") or ""),
            "source": source, "detail": str(row.get("basis") or ""), "sensitive": bool(row.get("sensitive")),
            "verified": row.get("verified") if isinstance(row.get("verified"), bool) else None, "edit": EDIT.get(source, "")}


def _resume(job: Dict[str, Any], sent: List[Dict[str, Any]]) -> tuple:
    """(file name, sha256) of the resume this application uploaded; the hash only when the file jobwatch would send for this job
    now is the one named in the log, else ("named file", "")."""
    up = next((r for r in sent if str(r.get("basis") or "").startswith("resume file") or r.get("answer") == "resume file"), None)
    if up is None:
        return "", ""
    named = str(up.get("answer") or "")
    path = _resume_path(job)
    if path and named in ("", "resume file", os.path.basename(path)):
        return os.path.basename(path), _sha256(path)
    return ("" if named == "resume file" else named), ""


def _resume_path(job: Dict[str, Any]) -> str:
    try:
        from . import engine
        from .apply import answers as answers_mod
        from .ext import files
        a = answers_mod.answers_for_job(engine.apply_api().load_answers() or {}, job)
        return files.checked_path(a, "resume") or ""
    except Exception:
        return ""


def _sha256(path: str) -> str:
    h = hashlib.sha256()
    try:
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
    except OSError:
        return ""
    return h.hexdigest()
