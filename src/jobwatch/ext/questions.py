"""The open questions of the jobs waiting in Needs you, grouped so that one answer unblocks every job that asks the same thing.

A job's questions are what its last run stored, never a fetched page: the "needs you" rows of its latest answer summary since it
was last opened (with the kind and choices when the run kept them), then the other labels its note names ("missing: a; b [...]"
from jobwatch's browser, "Needs your answer: a; b." from the extension), minus what the answers bank answers now (with the
answers saved for that job alone). Questions are grouped by the resolver's own reuse classes (apply.resolver._reuse_class):
plain and essay questions by their concept words
(answers.concept_tokens), everything the resolver answers only by its exact wording (demographics, legal, work authorisation,
sponsorship, pay, consent, single checkboxes) by its plain wording, and always by the kind of control and the same choices.
Questions that belong to one job (a file, a question naming the employer, an essay about "this role", a generic follow-up
such as "If yes, please explain") are not grouped.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from ..apply import answers as answers_mod
from ..apply import resolver
from ..apply.forms import Question

EXT_NOTE = "browser extension"
MAX_PER_JOB = 40
MAX_JOBS = 1000
QUESTION_CATEGORIES = ("question", "essay")
# a stored wording this long may have been cut (record.MAX_LABEL): a longer one that begins with it is the same
CUT_LABEL = 150
CUT_KEY = 140       # plain wording characters that group a long question, cut or whole, as one
_ASKED_RE = re.compile(r"Needs your answer: (.+?)(\.(?= Not submitted because)|\.\s*$|$)", re.S)
_FAMILY = {"text": "text", "textarea": "text", "select": "choice", "bool": "choice", "checkbox": "choice", "radio": "choice",
           "multiselect": "multi"}
CONSENT = "consent or declaration"


def category(note: object, reason: object = "") -> str:
    """Needs you's group key for a waiting job, from its note and stored preflight reason: captcha, code, essay, question, other.
    A job opened for the person that closed without a confirmation (applyqueue.OPENED_NOTE) is "other": no answer sends it."""
    try:
        from ..applyqueue import OPENED_NOTE
    except Exception:
        OPENED_NOTE = None
    if OPENED_NOTE is not None and str(note or "") == OPENED_NOTE:
        return "other"
    t = ("%s %s" % (note or "", reason or "")).lower()
    asks = "missing:" in t and bool(re.search(r"\d+ required question\(s\) need you", t))
    if ("captcha" in t and not asks) or ("human" in t and "verify" in t):
        return "captcha"
    if re.search(r"security code|verification code|emailed code|code step", t):
        return "code"
    if "essay" in t or "free text" in t or "free-text" in t:
        return "essay"
    if "missing:" in t or "question" in t or "unknown" in t or "answer" in t:
        return "question"
    return "other"


@dataclass
class Group:
    key: str
    label: str
    kind: str
    options: Tuple[str, ...]
    sensitive: bool             # answered only by its exact wording: remembered only when the person ticks remember
    consent: bool               # a consent or declaration: never remembered, used only for the jobs listed
    members: List[Tuple[int, str]] = field(default_factory=list)    # (job id, the job's own wording)

    @property
    def job_ids(self) -> List[int]:
        return list(dict.fromkeys(j for j, _l in self.members))

    @property
    def labels(self) -> List[str]:
        return list(dict.fromkeys(label for _j, label in self.members))


def asked(store: Any, job: Dict[str, Any], cached: Optional[Sequence[Dict[str, Any]]] = None) -> List[Dict[str, Any]]:
    """Every question the job's last run could not answer: [{label, kind, options}] (kind "" when the run did not say)."""
    try:
        events = store.application_events(int(job["id"]))
    except Exception:
        events = []
    opened = max((i for i, e in enumerate(events) if e.get("kind") in ("opened", "started")), default=-1)
    rows = next((e["data"].get("rows") or [] for e in reversed(events[opened + 1:])
                 if e.get("kind") == "answer_summary" and isinstance(e.get("data"), dict)), [])
    out = [{"label": str(q.get("label")), "kind": str(q.get("kind") or ""), "options": [str(o) for o in q.get("options") or []]}
           for q in cached or [] if isinstance(q, dict) and q.get("label")]
    known = [q["label"] for q in out]
    for r in rows:
        if not (isinstance(r, dict) and r.get("source") == "needs you" and r.get("label")):
            continue
        label = str(r["label"])
        if len(label) >= CUT_LABEL and any(k != label and k.startswith(label) for k in known):
            continue                # a long wording the log kept cut: the whole one is already here
        out.append({"label": label, "kind": str(r.get("kind") or ""), "options": [str(o) for o in r.get("options") or []]})
        known.append(label)
    for label in _note_labels(str(job.get("app_note") or "")):
        if label and not any(k == label or k.startswith(label) for k in known):
            out.append({"label": label, "kind": "", "options": []})
            known.append(label)
    seen, unique = set(), []
    for q in out:
        if q["label"] not in seen:
            seen.add(q["label"])
            unique.append(q)
    return unique[:MAX_PER_JOB]


def _note_labels(note: str) -> List[str]:
    if note.startswith(EXT_NOTE):
        m = _ASKED_RE.search(note)
        if not m:
            return []
        labels = [x.strip() for x in m.group(1).split("; ")]
        return labels if m.group(2) else labels[:-1]
    s = note.strip()
    if s[:8].lower() != "missing:" or not s.endswith("]"):
        return []
    body = s[8:-1]
    start = body.find("[", body.rfind("]") + 1)    # the reason is the last "[...]", read without a backtracking pattern
    if start < 0 or start == len(body) - 1:
        return []
    return [x.strip() for x in body[:start].strip().split("; ")]


def question(q: Dict[str, Any]) -> Question:
    return Question(label=q["label"], required=True, kind=q.get("kind") or "text", name=q["label"],
                    options=list(q.get("options") or []))


_SEEN: Dict[tuple, bool] = {}
_SEEN_MAX = 50000       # MAX_JOBS jobs with up to MAX_PER_JOB questions each fit in one pass


def _stable(rules: Any) -> List[Any]:
    """Rules as they answer questions: an AI answer's marker (answers.AI) counts only by its profile fingerprint, never by
    when, by which model or with which quote it was made."""
    ai = answers_mod.AI
    return [dict(r, **{ai: {"profile_fp": r[ai].get("profile_fp")}}) if isinstance(r, dict) and isinstance(r.get(ai), dict)
            else r for r in rules or []]


def fingerprint(answers: Dict[str, Any]) -> str:
    """The answers bank's state without the answers saved for single jobs (job_fingerprint adds one job's), as it answers
    questions: AI answers made for another profile left out (answers.without_stale_ai) and the others counted by _stable."""
    bank: Dict[str, Any] = {}
    if isinstance(answers, dict):
        bank = {k: v for k, v in answers_mod.without_stale_ai(answers).items() if k != answers_mod.JOB_ANSWERS}
        if isinstance(bank.get("rules"), list):
            bank["rules"] = _stable(bank["rules"])
    return hashlib.sha1(json.dumps(bank, sort_keys=True, default=str).encode("utf-8")).hexdigest()


def job_fingerprint(answers: Dict[str, Any], job: Dict[str, Any], fp: str = "") -> str:
    """fingerprint(answers) (`fp` when given) plus the rules saved for this job alone (as fingerprint counts them), so saving
    one job's answers changes only that job's state."""
    fp = fp or fingerprint(answers)
    own = _stable(answers_mod.fresh_ai(answers_mod.job_rules(answers, job), answers))
    return fp + "+" + hashlib.sha1(json.dumps(own, sort_keys=True, default=str).encode("utf-8")).hexdigest()[:16] if own else fp


def answerable(q: Dict[str, Any], answers: Dict[str, Any], company: str, fp: str = "") -> bool:
    """The resolver answers this question now; an AI answer made for another profile never counts (answers.without_stale_ai).
    Remembered per answers bank (`fp`, fingerprint), so a page that lists the same jobs again does not resolve every question
    again."""
    key = (fp or fingerprint(answers), q["label"], q.get("kind") or "", tuple(q.get("options") or ()), company)
    ok = _SEEN.get(key)
    if ok is None:                  # read once into a local: another thread may clear the memo meanwhile
        try:
            ok = resolver.resolve(question(q), answers_mod.without_stale_ai(answers or {}), company) is not None
        except Exception:
            ok = False
        if len(_SEEN) >= _SEEN_MAX:
            _SEEN.clear()
        _SEEN[key] = ok
    return ok


def open_questions(store: Any, job: Dict[str, Any], answers: Dict[str, Any],
                   cached: Optional[Sequence[Dict[str, Any]]] = None, fp: str = "") -> List[Dict[str, Any]]:
    """The job's stored questions the answers bank does not answer now, with the answers saved for this job alone first.
    fp: fingerprint(answers), when the caller has it."""
    company, fp = str(job.get("company") or ""), job_fingerprint(answers, job, fp)
    own = answers_mod.job_rules(answers, job)
    if own:
        answers = dict(answers, rules=own + list(answers.get("rules") or []))
    return [q for q in asked(store, job, cached) if not answerable(q, answers, company, fp)]


def with_rules(answers: Dict[str, Any], rules: Iterable[Dict[str, Any]]) -> Dict[str, Any]:
    """The answers bank with answers for one run first (as the apply queue applies extra rules)."""
    extra = list(rules or [])
    return dict(answers or {}, rules=extra + list((answers or {}).get("rules") or [])) if extra else dict(answers or {})


def _employer_bound(label: str, kind: str, company: str) -> bool:
    if kind == "file":
        return True
    norm = re.sub(r"[^a-z0-9 ]+", " ", label.lower())
    name = re.sub(r"[^a-z0-9 ]+", " ", company.lower()).strip()
    if len(name) >= 3 and re.search(r"\b" + re.escape(name) + r"\b", norm):
        return True
    about, essay = getattr(resolver, "_ABOUT_EMPLOYER_RE", None), getattr(resolver, "_ESSAY_RE", None)
    return bool(about is not None and about.search(label.lower())
                and (kind == "textarea" or (essay is not None and essay.search(label.lower()))))


_SIGNATURES: Dict[tuple, Optional[Tuple[tuple, bool, bool]]] = {}
_SIGNATURES_MAX = 20000
_UNSET = object()


def signature(q: Dict[str, Any], company: str) -> Optional[Tuple[tuple, bool, bool]]:
    """(group key, sensitive, consent) of one question; None for a question that belongs to its job alone. Remembered per
    wording, kind, choices and company: it reads only those and the resolver's fixed patterns, and every page lists the same
    questions again."""
    label = q.get("label")
    label = label if isinstance(label, str) else "" if label is None else str(label)
    key = (label, str(q.get("kind") or ""), tuple(str(o) for o in q.get("options") or ()), str(company))
    sig = _SIGNATURES.get(key, _UNSET)
    if sig is _UNSET:               # read once into a local: another thread may clear the memo meanwhile
        sig = _signature(q, company)
        if len(_SIGNATURES) >= _SIGNATURES_MAX:
            _SIGNATURES.clear()
        _SIGNATURES[key] = sig
    return sig


def _signature(q: Dict[str, Any], company: str) -> Optional[Tuple[tuple, bool, bool]]:
    label, kind, options = q.get("label"), q.get("kind") or "", list(q.get("options") or [])
    label = label if isinstance(label, str) else "" if label is None else str(label)
    if not label.strip() or resolver.follow_up(label) or _employer_bound(label, kind, company):
        return None
    qq = question(q)
    try:
        cls = resolver._reuse_class(qq, resolver._norm_label(label), company)
    except Exception:
        cls = ""
    try:
        consent = resolver.learn_block(Question(label=label, required=True, kind="text", options=options), company) == CONSENT
    except Exception:
        consent = False
    family, opts = _FAMILY.get(kind, kind or "any"), tuple(answers_mod.option_key(options))
    if cls and not consent:
        return (cls, family, tuple(sorted(answers_mod.concept_tokens(label))), opts), False, False
    plain = answers_mod.plain_label(label)
    return ("exact", family, plain[:CUT_KEY] if len(plain) >= CUT_KEY else plain, opts), True, consent


def _key(sig: tuple) -> str:
    return hashlib.sha1(repr(sig).encode("utf-8")).hexdigest()[:12]


def groups(store: Any, jobs: Sequence[Dict[str, Any]], answers: Dict[str, Any],
           cached: Optional[Dict[int, Sequence[Dict[str, Any]]]] = None) -> List[Group]:
    """The open questions of `jobs` grouped, the group that unblocks the most jobs first (then the question text)."""
    found: Dict[tuple, Group] = {}
    fp = fingerprint(answers)
    prefetch = getattr(store, "prefetch_events", None)
    if prefetch is not None:
        prefetch([int(j["id"]) for j in list(jobs)[:MAX_JOBS]])     # one read for every job's application log (asked)
    for job in list(jobs)[:MAX_JOBS]:
        jid, company = int(job["id"]), str(job.get("company") or "")
        for q in open_questions(store, job, answers, (cached or {}).get(jid), fp):
            sig = signature(q, company)
            if sig is None:
                continue
            g = found.get(sig[0])
            if g is None:
                g = found[sig[0]] = Group(_key(sig[0]), q["label"], q.get("kind") or "", tuple(q.get("options") or ()),
                                          sig[1], sig[2])
            elif len(q["label"]) > len(g.label) and (q.get("kind") or not g.kind):
                g.label, g.kind, g.options = q["label"], q.get("kind") or g.kind, tuple(q.get("options") or g.options)
            if (jid, q["label"]) not in g.members:
                g.members.append((jid, q["label"]))
    return sorted(found.values(), key=lambda g: (-len(g.job_ids), g.label.lower()))


def waiting_jobs(store: Any, sets: Any) -> List[Dict[str, Any]]:
    """The jobs in Needs you that a question holds (category question or essay), best fit first, as Store.get_job rows."""
    cat = {int(r["job_id"]): category(r.get("note"), r.get("apply_reason")) for r in sets.rows if r.get("chip") == "NEEDS_HUMAN"}
    out: List[Dict[str, Any]] = []
    prefetch = getattr(store, "prefetch_jobs", None)
    if prefetch is not None:
        prefetch([int(j) for j in sets.needs_you_ids if cat.get(int(j)) in QUESTION_CATEGORIES])   # one read, not two a job
    for jid in sets.needs_you_ids:
        if cat.get(int(jid)) in QUESTION_CATEGORIES:
            job = store.get_job(int(jid))
            if job:
                out.append(job)
        if len(out) >= MAX_JOBS:
            break
    return out


_DONE_CHIPS = ("SUBMITTED", "UNCONFIRMED", "SKIPPED", "NOT_INTERESTED")


def kept_job_ids(sets: Any) -> set:
    """The jobs whose own saved answers are kept (answers.keep_job_rules): waiting in Needs you, queued, stalled, filled or
    failed (a failed one may be tried again). A job that went out, was skipped, turned down or applied to by hand is done."""
    return {int(r["job_id"]) for r in sets.rows
            if r.get("chip") not in _DONE_CHIPS and r.get("state") not in ("dismissed", "applied_manually")}
