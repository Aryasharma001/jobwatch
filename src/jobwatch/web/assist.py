"""Assisted apply, page side: the jobs whose filled tab was closed with no Submit seen (application event "closed_unsent"),
for the "Did you submit ...?" prompt every jobwatch tab shows, and the answers a person pastes when the extension is not there.

Only reads. Never raises: a store that cannot be read gives no prompt."""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Dict, List, Mapping, Optional

UNSENT_KIND = "closed_unsent"
WINDOW_H = 12                  # a closed tab is asked about for this long
SCAN_ROWS = 3000               # only the newest rows of the application log are read (rowid range, so it stays fast)
LIMIT = 5
DONE_KINDS = ("submitted", "confirmation")


def _read(store: Any, now: datetime) -> List[Dict[str, Any]]:
    cutoff = (now - timedelta(hours=WINDOW_H)).isoformat(timespec="seconds")
    sql = ("SELECT e.id, e.job_id, j.title, j.company FROM application_events e JOIN jobs j ON j.id = e.job_id "
           "WHERE e.id > (SELECT COALESCE(MAX(id), 0) FROM application_events) - ? AND e.kind = ? AND e.time >= ? "
           "AND COALESCE(j.app_status, '') NOT IN ('SUBMITTED', 'UNCONFIRMED') "
           "AND j.state NOT IN ('applied_manually', 'dismissed') "
           "AND NOT EXISTS (SELECT 1 FROM application_events f WHERE f.job_id = e.job_id AND f.id > e.id AND f.kind IN (?, ?)) "
           "ORDER BY e.id DESC LIMIT ?")
    with store._lock:
        rows = store._conn.execute(sql, (SCAN_ROWS, UNSENT_KIND, cutoff, *DONE_KINDS, LIMIT * 4)).fetchall()
    out, seen = [], set()
    for r in rows:
        jid = int(r[1])
        if jid in seen:
            continue
        seen.add(jid)
        out.append({"id": int(r[0]), "job_id": jid, "title": str(r[2] or ""), "company": str(r[3] or "")})
    return out[:LIMIT]


def unsent(store: Any, now: Optional[datetime] = None) -> List[Dict[str, Any]]:
    """[{"id": event id, "job_id", "title", "company"}], newest first: tabs closed with no Submit seen in the last WINDOW_H hours,
    for jobs not applied since (not Submitted, not Confirmed, not marked applied) and not turned down."""
    try:
        when = now or datetime.now()
        memo = getattr(store, "memo", None)
        if memo is None or now is not None:
            return _read(store, when)
        return memo(("assist_unsent",), lambda: _read(store, when), list)
    except Exception:
        return []


def answers_text(answers: Mapping[str, Any]) -> str:
    """The answers a person pastes into a form by hand, one per line; empty ones left out."""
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
