"""What the four places (Today, Matches, Applications, Settings) and Setup read from the other parts of jobwatch, each with a
quiet fallback while that part is not there yet: the engine's buckets, inbox and pause (engine.bucket, bucket_counts, inbox,
paused, set_paused), the ranking's explanation and Auto gate (matching.explain, auto_ok, Profile.stack_words) and the proof
records (proof.record). Also the one rule that keeps Auto off until Setup is complete (setup_missing). Not an area (no ROUTES)."""
from __future__ import annotations

import re
import weakref
from typing import Any, Dict, List, Optional, Sequence, Tuple

from ... import engine, funnel
from ...apply import answers as answers_mod
from ..views._mvp import BUCKETS

BUCKET_LABELS = dict(BUCKETS, in_progress="In progress")
_CHIP_BUCKET = {"SUBMITTED": "applied", "UNCONFIRMED": "sent_unconfirmed", "NEEDS_HUMAN": "waiting", "FILLED": "waiting",
                "QUEUED": "in_progress", "STALLED": "in_progress", "ERROR": "failed", "NO_BROWSER": "failed", "SKIPPED": "manual"}
_CHECK_KINDS = {"captcha": "captcha", "code": "code", "sign-in": "signin", "opened": "opened"}
STACK_KEY = "stack_words"           # settings: the stack words while Profile has no stack_words field
PAUSED_KEY = "paused_mode"          # settings: the mode to go back to while paused (engine.set_paused not there yet)
STACK_MIN, STACK_MAX = 3, 8
_LAST_INBOX: "weakref.WeakKeyDictionary" = weakref.WeakKeyDictionary()     # store -> job ids of its last inbox read


# ---------------------------------------------------------------------------------------------------------------- setup
def stack_words(store: Any, profile: Any) -> List[str]:
    words = getattr(profile, "stack_words", None)
    if words is None:
        try:
            words = store.get_setting(STACK_KEY, []) or []
        except Exception:
            words = []
    return [str(w) for w in words if str(w).strip()][:STACK_MAX]


def set_stack_words(store: Any, profile: Any, words: Sequence[str]) -> None:
    """On the profile when it has the field (engine.save_profile then keeps it), else in the settings."""
    words = list(words)[:STACK_MAX]
    if hasattr(profile, "stack_words"):
        profile.stack_words = words
    else:
        store.set_setting(STACK_KEY, words)


def split_words(text: Any) -> List[str]:
    """"Go, Postgres; Kafka" -> ["Go", "Postgres", "Kafka"] (each once, as typed)."""
    out: List[str] = []
    for w in re.split(r"[,;\n]+", str(text or "")):
        w = " ".join(w.split())[:40]
        if w and w.lower() not in {x.lower() for x in out}:
            out.append(w)
    return out


def _set(v: Any) -> bool:
    return v is not None and str(v).strip() != ""


def setup_missing(store: Any, profile: Any, answers: Optional[Dict[str, Any]]) -> List[str]:
    """What Setup still needs before Auto may be switched on, in Setup's order and words ([] when complete)."""
    a = answers or {}
    out = []
    if not engine.profile_exists():
        return ["Setup has not been saved yet"]
    if not next((c["ok"] for c in engine.setup_checklist(a) if c["key"] == "resume"), False):
        out.append("your resume file")
    if not (a.get("first_name") and a.get("last_name") and "@" in str(a.get("email") or "") and a.get("phone")):
        out.append("your name, email and phone")
    if not (getattr(profile, "families", None) or getattr(profile, "current_title", "")):
        out.append("the roles you want")
    if len(stack_words(store, profile)) < STACK_MIN:
        out.append("%d to %d stack words" % (STACK_MIN, STACK_MAX))
    if not (getattr(profile, "locations", None) or getattr(profile, "allow_remote", False)):
        out.append("where you want to work")
    for key, label in (("authorized_to_work", "work authorisation"), ("needs_sponsorship", "sponsorship"),
                       ("notice_days", "notice period"), ("current_ctc", "current CTC"), ("expected_ctc", "expected CTC"),
                       ("willing_to_relocate", "relocation"), ("available_from", "start date"),
                       ("willing_onsite", "on-site work")):
        if not _set(a.get(key)):
            out.append(label)
    return out


def auto_refused(store: Any, profile: Any, answers: Optional[Dict[str, Any]]) -> str:
    """The sentence that refuses Auto mode, "" when Setup is complete."""
    missing = setup_missing(store, profile, answers)
    if not missing:
        return ""
    return "Auto mode needs Setup first: %s. Review mode stays on; jobwatch fills and you press Submit." % ", ".join(missing)


def load_answers() -> Dict[str, Any]:
    try:
        return engine.apply_api().load_answers() or {}
    except Exception:
        return {}


def save_answers(values: Dict[str, Any]) -> None:
    api = engine.apply_api()
    with answers_mod.LOCK:
        a = api.load_answers() or {}
        a.update(values)
        api.save_answers(a)


# ---------------------------------------------------------------------------------------------------------------- pause
def paused(store: Any) -> bool:
    fn = getattr(engine, "paused", None)
    if fn is not None:
        try:
            return bool(fn(store))
        except Exception:
            return False
    try:
        return bool(store.get_setting(PAUSED_KEY, ""))
    except Exception:
        return False


def set_paused(store: Any, on: bool) -> None:
    """engine.set_paused, or else: Off mode now and the mode it had back on Resume."""
    fn = getattr(engine, "set_paused", None)
    if fn is not None:
        fn(store, bool(on))
        return
    profile = engine.load_profile()
    if on and not store.get_setting(PAUSED_KEY, ""):
        store.set_setting(PAUSED_KEY, engine.auto_mode(profile) or "review")
        engine.set_auto_mode(profile, "off")
        engine.save_profile(profile)
    elif not on:
        back = store.get_setting(PAUSED_KEY, "")
        if back:
            engine.set_auto_mode(profile, back if back in ("review", "auto") else "review")
            engine.save_profile(profile)
        store.set_setting(PAUSED_KEY, "")
    engine.APPLY.poke()


# ---------------------------------------------------------------------------------------------------- buckets and inbox
def bucket_of(row: Dict[str, Any], inbox_ids: Optional[set] = None) -> Optional[str]:
    """engine.bucket for one queue-sets row (`inbox_ids`: the jobs the capped inbox holds), or the same split from its chip;
    None for a job you turned down."""
    fn = getattr(engine, "bucket", None)
    if fn is not None:
        try:
            return fn(row, inbox_ids) or None
        except Exception:
            pass
    return _CHIP_BUCKET.get(str(row.get("chip") or row.get("status") or ""))


def inbox_ids(box: Dict[str, Any]) -> set:
    return {int(j) for g in box.get("groups") or () for j in g.get("job_ids") or ()} | \
           {int(c["job_id"]) for c in box.get("checks") or ()}


def bucket_rows(store: Any, sets: Any, ids: Optional[set] = None) -> Dict[str, List[Dict[str, Any]]]:
    """{bucket: rows, newest activity first} for every bucket of BUCKETS and in_progress: the queue-sets rows, and with the
    engine's buckets also the strong jobs on sites jobwatch cannot fill that have no application yet (Manual, as
    engine.bucket_counts counts them), so every count is the length of its list."""
    out: Dict[str, List[Dict[str, Any]]] = {k: [] for k in BUCKET_LABELS}
    rows = list(getattr(sets, "rows", ()) or ())
    for r in rows:
        b = bucket_of(r, ids)
        if b in out:
            out[b].append(r)
    if getattr(engine, "bucket_counts", None) is not None:
        have = {int(r["job_id"]) for r in rows}
        try:
            alerts = store.alert_jobs(1000)
        except Exception:
            alerts = []
        out["manual"] += [dict(j, job_id=int(j["id"]), chip="", time=j.get("first_seen"), note="")
                          for j in alerts if int(j["id"]) not in have]
    return out


def last_inbox_ids(store: Any, cached: Optional[dict] = None) -> Optional[set]:
    """The jobs the inbox holds now. engine.inbox builds it again only when the answers, the applications or the jobs the AI
    model answers change, or after INBOX_TTL_S, so the live status reads it cheaply (under a millisecond in a read scope).
    `cached`: the fresh form plans the pages pass, so both read the same memo. Without it, the ids the last page read."""
    fn = getattr(engine, "inbox", None)
    if fn is not None:
        try:
            _remember(store, fn(store, cached=cached) if cached else fn(store))
        except Exception:
            pass
    return _LAST_INBOX.get(store)


def _remember(store: Any, box: Dict[str, Any]) -> None:
    try:
        _LAST_INBOX[store] = inbox_ids(box)
    except TypeError:
        pass


def waiting_count(store: Any, sets: Any, cached: Optional[dict] = None) -> int:
    """The Waiting for you jobs. The badge on Applications, Today's two counts and the bucket chip all count them this way."""
    ids = last_inbox_ids(store, cached)
    return sum(1 for r in getattr(sets, "rows", ()) or () if bucket_of(r, ids) == "waiting")


def bucket_counts(store: Any, sets: Any = None, ids: Optional[set] = None) -> Dict[str, int]:
    sets = sets if sets is not None else engine.queue_sets(store)
    return {k: len(v) for k, v in bucket_rows(store, sets, ids).items()}


def inbox(app: Any, sets: Any = None) -> Dict[str, Any]:
    """engine.inbox, or the same shape from Needs you's grouping: the 10 question groups that unlock the most jobs and the
    jobs that wait on a check (CAPTCHA, emailed code, sign-in, opened without a confirmation)."""
    box = _inbox(app, sets)
    _remember(app.store, box)
    return box


def _inbox(app: Any, sets: Any = None) -> Dict[str, Any]:
    from . import _shared
    fn = getattr(engine, "inbox", None)
    if fn is not None:
        try:
            return fn(app.store, cached=_shared.fresh_plans(app))
        except TypeError:
            return fn(app.store)
        except Exception:
            pass
    try:
        groups = _shared.question_groups(app)
    except Exception:
        groups = []
    shown = [{"key": g.key, "label": g.label, "kind": g.kind, "options": list(g.options), "sensitive": bool(g.sensitive),
              "unlocks": len(g.job_ids), "job_ids": list(g.job_ids)} for g in groups[:10]]
    sets = sets if sets is not None else engine.queue_sets(app.store)
    checks = []
    for r in sets.rows_for("NEEDS_HUMAN"):
        kind = _CHECK_KINDS.get(funnel.reason_of(r.get("note"), r.get("apply_reason")))
        if kind:
            checks.append({"job_id": int(r["job_id"]), "kind": kind, "note": str(r.get("note") or "")})
    return {"groups": shown, "checks": checks, "more": max(0, len(groups) - len(shown))}


# ------------------------------------------------------------------------------------------------------------- matches
def explain(job: Dict[str, Any], profile: Any) -> List[str]:
    """matching.explain, or the checkable facts jobwatch already has: the fit reasons, the place and the posting age."""
    from ... import matching
    fn = getattr(matching, "explain", None)
    if fn is not None:
        try:
            return [str(x) for x in fn(job, profile)][:6]
        except Exception:
            pass
    facts = [str(r) for r in (job.get("reasons") or [])][:3]
    if job.get("location"):
        facts.append(str(job["location"]))
    try:
        import time
        from ..views import jobs as jobs_view
        age = jobs_view.posted_phrase(jobs_view.job_row(job, {}), time.time())
        if age:
            facts.append(age)
    except Exception:
        pass
    return facts


def auto_ok(job: Dict[str, Any], profile: Any) -> Tuple[bool, str]:
    from ... import matching
    fn = getattr(matching, "auto_ok", None)
    if fn is not None:
        try:
            ok, why = fn(job, profile)
            return bool(ok), str(why or "")
        except Exception:
            pass
    if str(job.get("tier") or "") == "strong":
        return True, ""
    return False, "jobwatch applies by itself only to strong fits"


CLEARS_BY_ITSELF = {"description not read yet": "Checking", "add your stack words in Setup": "Waiting for Setup"}


def match_tag(app: Any, job: Dict[str, Any], profile: Any, answers: Dict[str, Any], states: Any = None, *,
              setup_left: Optional[Sequence[str]] = None, paused: bool = False) -> Tuple[str, str]:
    """(one tag, why): "Auto apply", "Needs N answers" (the form asks what your answers do not hold), "Checking" (its
    description is not read yet: the backfill reads it, then Auto decides), "Waiting for Setup" (Auto takes it once Setup is
    complete) or "Manual" (only a refusal that never clears by itself: a site jobwatch does not fill, or a job the Auto rules
    leave out). `setup_left`: setup_missing, read once by the page (read here when None)."""
    from ... import sites
    from ..views import _mvp as tags
    try:
        level = sites.for_job(job, sessions=states).level
    except Exception:
        level = ""
    if level not in (sites.APPLIES, sites.FILLS, sites.STOPS):
        return "Manual", level or "jobwatch does not fill forms on this site"
    try:
        left = list(setup_missing(getattr(app, "store", None), profile, answers) if setup_left is None else setup_left)
    except Exception:
        left = []
    ok, why = auto_ok(job, profile)
    if not ok:
        tag = CLEARS_BY_ITSELF.get(why, "Manual")
        if tag == "Checking":
            return tag, tags.CHECKING_WHY
        if tag != "Manual":
            return tag, "Finish Setup (%s) and Auto applies to it." % ", ".join(left or ["your stack words"])
        return "Manual", why
    if left:
        return "Waiting for Setup", "Finish Setup (%s) and Auto applies to it." % ", ".join(left)
    from . import _shared
    try:
        missing = _shared.fresh_plans(app).get(int(job.get("id") or 0)) or []     # only plans already read: no form fetch here
    except Exception:
        missing = []
    if missing:
        n = len(missing)
        return "Needs %d %s" % (n, "answer" if n == 1 else "answers"), "; ".join(str(q.get("label", "")) for q in missing[:3])
    return "Auto apply", tags.PAUSED_WHY if paused else ""


def waiting_parts(rows: Sequence[Dict[str, Any]], box: Dict[str, Any]) -> Tuple[list, list, list]:
    """The Waiting for you rows, each in one list: (checks only you can do [(row, kind)], jobs a question holds, ready to finish:
    a filled form, a Submit that could not be clicked, every other step you finish in the form). Applications' Waiting tab
    lists all three and Today counts need = checks + questions, ready = the third, so the chip is their sum."""
    try:
        from ...applyqueue import _passing_fill_failure as fill_failure
    except ImportError:
        def fill_failure(note: object) -> bool:
            return False
    kinds = {int(c["job_id"]): str(c.get("kind") or "") for c in box.get("checks") or ()}
    asked = {int(j) for g in box.get("groups") or () for j in g.get("job_ids") or ()}
    checks: list = []
    held: list = []
    ready: list = []
    for r in rows:
        jid, note = int(r["job_id"]), r.get("note")
        reason = funnel.reason_of(note, r.get("apply_reason")) if r.get("chip") == "NEEDS_HUMAN" else ""
        kind = kinds.get(jid) or _CHECK_KINDS.get(reason)
        if kind:
            checks.append((r, kind))
        elif jid in asked or (reason in ("question", "essay") and not fill_failure(note)):
            held.append(r)
        else:
            ready.append(r)
    return checks, held, ready


def proof_record(store: Any, job_id: int) -> Optional[Dict[str, Any]]:
    try:
        from ... import proof
    except ImportError:
        return None
    fn = getattr(proof, "record", None)
    if fn is None:
        return None
    try:
        return fn(store, int(job_id)) or None
    except Exception:
        return None
