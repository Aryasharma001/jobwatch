"""The answers bank: what the user wants typed into application forms. Stored as JSON at paths.answers_path().

Unknown/empty values are never guessed: a required question without an answer goes to the "needs you" queue.
Tri-state booleans use None for "not answered yet" (so a required Yes/No question becomes a missing answer instead of a wrong one).
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import threading
import time
import unicodedata
from typing import Any, Dict, List, Optional, Tuple

from .. import paths

SKIP = "__skip__"   # rule answer: leave a conditional question alone
MAX_PENDING = 100
MAX_LEARNED = 300   # rules learned from typing; the oldest go first, rules the person saved are never dropped
JOB_ANSWERS = "job_answers"     # {"<job id>": [rule, ...]}: answers the person gave for that one job, kept until it is done
MAX_JOB_ANSWER_JOBS = 1000
MAX_JOB_RULES = 40
_LOCK = threading.RLock()
LOCK = _LOCK   # held around every load_answers -> save_answers sequence, here and in callers that edit the bank themselves
AI = "ai"      # a rule's marker when the owner's AI model gave the answer: {provider, model, quote, at, profile_fp, question}
STORE_COMPANIES = "_store_companies"   # a caller's own list of company names for the resolver; never saved or sent
COMPANIES_TTL_S = 300.0
_COMPANIES: Dict[str, Any] = {"store": None, "at": 0.0, "names": frozenset()}


def label_regex(label: str) -> str:
    return re.escape(re.sub(r"\s+", " ", re.sub(r"[*:]", "", str(label).lower())).strip())


def option_key(options: Any) -> List[str]:
    """The sorted, punctuation-insensitive option texts that identify one question among look-alikes with other choices."""
    return sorted({re.sub(r"[^a-z0-9]+", " ", str(o).lower()).strip() for o in (options or []) if str(o).strip()})


_CONTRACTIONS = ((r"\bwon[\u2019']t\b", "will not"), (r"\bcan[\u2019']t\b", "can not"), (r"n[\u2019']t\b", " not"),
                 (r"[\u2019'](s|re|m|ve|ll|d)\b", ""))
_JOINED = ((r"\btime ?zones?\b", "timezone"), (r"\bfull[ -]time\b", "fulltime"), (r"\bpart[ -]time\b", "parttime"),
           (r"\be-mail\b", "email"), (r"\bcannot\b", "can not"))
_STOP = frozenset("""a an the and or of to for in on at by with from into about as is are am be been being do does did have has had
having hold holds possess possesses own owns access you your yours yourself we us our ours i me my it its this that these those
there here which what who whom whose how many much per please kindly provide enter select choose specify indicate tell list give
currently current presently any some all if so such than then also just only very would will can could should shall may might
must open willing willingness able comfortable happy prepared ready okay ok available availability time url link links profile
address handle username page id optional required answer question""".split())
_GRADE_WORDS = frozenset("class category cat level tier grade type visa band group licence license plan part section schedule "
                         "division endorsement".split())
_NEGATIONS = frozenset(("not", "no", "never", "non", "without", "neither", "nor", "except"))
_CANON = {"licence": "license", "driver": "drive", "driv": "drive", "preferred": "prefer", "preferr": "prefer", "preference": "prefer",
          "look": "prefer", "seek": "prefer", "travell": "travel", "authorised": "authorized", "organisation": "organization",
          "favourite": "favorite", "colour": "color", "programme": "program", "enrol": "enroll"}


def plain_label(label: Any) -> str:
    """A question's wording without case, accents, curly quotes, punctuation, asterisks or an "(optional)" / "required" mark."""
    s = "".join(c for c in unicodedata.normalize("NFKD", str(label or "")) if not unicodedata.combining(c)).lower()
    s = re.sub(r"(?<![\w+#])([a-z])#", r"\1sharp", re.sub(r"(?<![\w+#])([a-z])\+\+", r"\1plusplus", s)).replace("#", " number ")
    s = re.sub(r"\((?:optional|required)\)|\brequired\s*$|\boptional\s*$", " ", s.replace("\u2019", "'").replace("\u2018", "'"))
    return re.sub(r"\s+", " ", re.sub(r"[^\w%']+|_", " ", s)).replace(" '", " ").strip(" '")


def _stem(t: str) -> str:
    for suffix, n in (("ies", 5), ("ing", 6), ("ed", 5), ("s", 4)):
        if len(t) >= n and t.endswith(suffix) and not t.endswith("ss"):
            t = t[:-len(suffix)] + ("y" if suffix == "ies" else "")
            break
    return _CANON.get(t, t)


_DISTINCT = ((re.compile(r"\b(?:e\.g|i\.e)\.?", re.I), " "), (re.compile(r"\(s\)", re.I), "s"),
             (re.compile(r"(?i:\bu\.\s?s\.(?:\s?a\.?)?|\bu\.s\b|\busa\b|\bunited states(?: of america)?\b)|\bUS\b"), " unitedstates "),
             (re.compile(r"\bu\.\s?k\b\.?|\buk\b|\bunited kingdom\b|\bgreat britain\b", re.I), " unitedkingdom "))


def concept_tokens(label: Any) -> frozenset:
    """The words that carry a question's meaning: no stop words, no "please provide", plural and -ing forms folded, numbers and
    negations kept. Two wordings of one plain question ("Are you open to working night shifts?" / "Can you work night shifts?")
    give the same set. Single letters, C++ / C#, and the US and the UK are distinguishing tokens; only the article "a" (and a
    lone "I") is dropped, and a capital "A" after the first word ("an A level") is a grade."""
    raw = str(label or "")
    for rx, to in _DISTINCT:
        raw = rx.sub(to, raw)
    grade_a = bool(re.search(r"\S[\s/-]+A(?![A-Za-z0-9'\u2019])", raw))
    s = plain_label(raw)
    for rx, to in _CONTRACTIONS + _JOINED:
        s = re.sub(rx, to, s)
    out = set()
    words = re.findall(r"[a-z0-9]+", s)
    keep_id = bool(re.search(r"\b(licen[cs]es?|passports?|permits?|ssn|national|aadhaa?r|pan|tax|dl)\b", s))
    for i, t in enumerate(words):
        if len(t) == 1 and not t.isdigit() and ((i and words[i - 1] in _GRADE_WORDS) or t not in "ai" or (t == "a" and grade_a)):
            out.add(t)
            continue
        if (t in _STOP and not (keep_id and t == "id")) or (len(t) == 1 and not t.isdigit()):
            continue
        t = _CANON.get(t, t) if t.isdigit() else _stem(_CANON.get(t, t))
        if t not in _STOP or t == "id":
            out.add(t)
    return frozenset(out)


def negated(tokens: frozenset) -> bool:
    return bool(tokens & _NEGATIONS)


def rule_label(rule: Any) -> str:
    """The question wording a remembered rule was saved for: its `label`, or the literal text of a `label_regex` pattern; "" for a
    hand-written pattern."""
    if not isinstance(rule, dict):
        return ""
    if isinstance(rule.get("label"), str) and rule["label"].strip():
        return rule["label"]
    m = str(rule.get("match") or "")
    text = re.sub(r"\\(.)", r"\1", m)
    return text if text and re.escape(text) == m and len(text) >= 3 else ""

_STRING_KEYS = ("first_name", "last_name", "email", "phone", "linkedin", "github", "website", "resume_path", "cover_letter_path",
                "city", "country", "current_company", "current_title", "notice_days", "current_ctc", "expected_ctc",
                "how_heard", "university", "graduation_year", "degree",
                "region", "postal_code", "work_authorised_in", "needs_sponsorship_in", "work_status", "available_from",
                "expected_pay_other", "min_pay", "field_of_study", "graduation_month", "languages", "former_employers",
                "projects", "about_me", "why_looking", "linkedin_pdf")
_BOOL_KEYS = ("authorized_to_work", "needs_sponsorship", "willing_to_relocate", "willing_onsite", "worked_here_before", "adult")


def default_answers() -> Dict[str, Any]:
    a: Dict[str, Any] = {k: "" for k in _STRING_KEYS}
    a["yoe"] = None
    for k in _BOOL_KEYS:
        a[k] = None
    a["preferred_work_mode"] = []   # any of "remote", "hybrid", "onsite"; empty = not answered
    a["consent"] = False   # only ever ticks privacy/consent/"information is accurate" boxes when the user turned this on
    a["resume_auto"] = False   # resume answers fill required questions by themselves only when the user turned this on
    a["rules"] = []
    a["pending_rules"] = []   # answers learned from the user's own typing in a form, waiting for the user's approval
    a["place_choices"] = []   # location suggestions chosen per site and typed query: {host, query, option, learned?}
    return a


def load_answers() -> Dict[str, Any]:
    """Saved answers merged over defaults (so new keys always exist). A missing or corrupt file yields the defaults."""
    a = default_answers()
    p = paths.answers_path()
    try:
        saved = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return a
    if isinstance(saved, dict):
        a.update(saved)
    for key in ("rules", "pending_rules", "place_choices"):
        if not isinstance(a.get(key), list):
            a[key] = []
    return a


REPLACE_TRIES = 8
REPLACE_WAIT_S = 0.05
STALE_TMP_S = 86400


def _clean_stale_temps(p: Any) -> None:
    """Temporary files of writes that were killed before their replace, older than a day (a fresh one may be in flight)."""
    cutoff = time.time() - STALE_TMP_S
    for old in p.parent.glob(p.name + ".*.tmp"):
        try:
            if old.stat().st_mtime < cutoff:
                old.unlink()
        except OSError:
            continue


def save_answers(a: Dict[str, Any]) -> None:
    """Write the whole bank through a temporary file of its own in the same folder, flushed to disk, then replace answers.json
    at once. The replace is tried REPLACE_TRIES times REPLACE_WAIT_S apart while another program holds the file open
    (PermissionError on Windows); when it still fails the old file stays as it was, the temporary file is removed and the error
    is raised."""
    p = paths.answers_path()
    data = json.dumps({k: v for k, v in a.items() if k != STORE_COMPANIES}, indent=2, ensure_ascii=False)
    _clean_stale_temps(p)
    fd, tmp = tempfile.mkstemp(prefix=p.name + ".", suffix=".tmp", dir=str(p.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        for attempt in range(REPLACE_TRIES):
            try:
                os.replace(tmp, str(p))
                break
            except PermissionError:
                if attempt == REPLACE_TRIES - 1:
                    raise
                time.sleep(REPLACE_WAIT_S)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def add_rule(match_regex: str, answer: Any, kind_hint: Optional[str] = None, options: Optional[List[str]] = None,
             exact: bool = False, ai: Optional[Dict[str, Any]] = None, load: Any = None, save: Any = None) -> bool:
    """Remember an answer for any question whose (lowercased) label matches `match_regex`.

    answer may be a string, bool, list (multi-select) or SKIP. kind_hint (text|textarea|select|multiselect|bool|checkbox|file)
    limits the rule to that kind of question; options (the question's choice texts) limits it to questions offering exactly those
    choices. A rule with the same regex, hint and options is replaced, not duplicated, and so is a rule learned from typing for
    the same question whatever its options. exact: `match_regex` is `label_regex(label)` of the question the person answered; the
    rule is marked `exact` and answers only that whole label. A generic follow-up ("If yes, please explain") is never saved.
    ai: the answer came from the owner's AI model; kept as the rule's AI marker (ai.answer). load / save: the answers store to
    use. Returns whether the rule was saved.
    """
    re.compile(match_regex, re.I)   # raises re.error for a bad pattern before anything is saved
    rule: Dict[str, Any] = {"match": match_regex, "answer": answer}
    if kind_hint:
        rule["kind"] = kind_hint
    if options:
        rule["options"] = option_key(options)
    if exact:
        from .resolver import follow_up
        if follow_up(re.sub(r"\\(.)", r"\1", match_regex)):
            return False
        rule["exact"] = True
    if ai:
        rule[AI] = dict(ai)
    same = plain_label(re.sub(r"\\(.)", r"\1", match_regex))

    def replaced(r: Any) -> bool:
        if not isinstance(r, dict):
            return False
        if r.get("match") == match_regex and r.get("kind") == rule.get("kind") and r.get("options") == rule.get("options"):
            return True
        return bool(r.get("learned")) and (not kind_hint or not r.get("kind") or r.get("kind") == kind_hint) \
            and (r.get("match") == match_regex or (exact and plain_label(rule_label(r)) == same))
    with _LOCK:
        a = (load or load_answers)() or {}
        a["rules"] = [r for r in a.get("rules") or [] if not replaced(r)]
        a["rules"].append(rule)
        (save or save_answers)(a)
    return True


def add_pending(candidates: List[Dict[str, Any]]) -> int:
    """Take answers learned from the user's own typing. A candidate is {match, answer, kind, options, label, company, learned} and
    becomes a remembered rule at once (kept with its label, company and date so the user can see and remove it); one marked
    `pending` (it would change an answer already remembered) waits for the user's approval instead. A question (regex, kind,
    options) that already has a rule or a pending entry is dropped. Returns how many were taken."""
    added = 0
    with _LOCK:
        a = load_answers()
        seen = {(r.get("match"), r.get("kind"), tuple(r.get("options") or ())) for r in a["pending_rules"]}
        ruled = {(r.get("match"), r.get("kind"), tuple(r.get("options") or ())) for r in a["rules"] if isinstance(r, dict)}
        for c in candidates:
            sig = (c.get("match"), c.get("kind"), tuple(c.get("options") or ()))
            if sig in seen or (not c.get("pending") and sig in ruled):
                continue
            seen.add(sig)
            entry = {k: v for k, v in c.items() if k != "pending" and (v or k == "answer")}
            if c.get("pending"):
                if len(a["pending_rules"]) >= MAX_PENDING:
                    continue
                a["pending_rules"].append(entry)
            else:
                a["rules"].append(entry)
            added += 1
        if added:
            learned = [i for i, r in enumerate(a["rules"]) if isinstance(r, dict) and r.get("learned")]
            drop = set(learned[:max(0, len(learned) - MAX_LEARNED)])
            a["rules"] = [r for i, r in enumerate(a["rules"]) if i not in drop]
            save_answers(a)
    return added


def delete_rule(index: int, match: str, load: Any = None, save: Any = None) -> bool:
    """Forget the remembered rule at `index`, only when it still has the pattern the user saw there. load / save: the answers
    store to use (the web app passes its apply facade's)."""
    with _LOCK:
        a = (load or load_answers)() or {}
        rules = list(a.get("rules") or [])
        if not 0 <= index < len(rules) or not isinstance(rules[index], dict) or rules[index].get("match") != match:
            return False
        rules.pop(index)
        a["rules"] = rules
        (save or save_answers)(a)
    return True


def resolve_pending(index: int, approve: bool) -> bool:
    """Approve (becomes a saved rule, replacing one for the same question) or discard the pending entry at `index`."""
    with _LOCK:
        a = load_answers()
        if not 0 <= index < len(a["pending_rules"]):
            return False
        c = a["pending_rules"].pop(index)
        if approve:
            rule: Dict[str, Any] = {"match": c["match"], "answer": c["answer"]}
            if c.get("kind"):
                rule["kind"] = c["kind"]
            if c.get("options"):
                rule["options"] = list(c["options"])
            rule.update({k: c[k] for k in ("label", "company") if c.get(k)})
            rule["exact"] = True        # approved by the person: a saved rule for that wording, never evicted as learned
            a["rules"] = [r for r in a["rules"] if not (r.get("match") == rule["match"] and r.get("kind") == rule.get("kind")
                                                        and r.get("options") == rule.get("options"))]
            a["rules"].append(rule)
        save_answers(a)
    return True


def job_rules(answers: Any, job: Any) -> List[Dict[str, Any]]:
    """The rules saved for this one job (JOB_ANSWERS); none for a job you are not interested in or applied to yourself."""
    if not isinstance(answers, dict) or not isinstance(job, dict) or job.get("state") in ("dismissed", "applied_manually"):
        return []
    saved = answers.get(JOB_ANSWERS)
    try:
        rules = saved.get(str(int(job["id"]))) if isinstance(saved, dict) else None
    except (KeyError, TypeError, ValueError):
        return []
    return [r for r in rules if isinstance(r, dict) and r.get("match")] if isinstance(rules, list) else []


def keep_job_rules(by_job: Dict[int, List[Dict[str, Any]]], keep: Any = None, load: Any = None, save: Any = None) -> None:
    """Save each job's rules (`by_job`: job id -> rules) as answers for that job alone, a rule replacing the job's earlier one
    for the same pattern. keep: ids of the jobs whose answers may still be needed; the others' are dropped (None drops
    nothing). At most MAX_JOB_RULES rules per job and MAX_JOB_ANSWER_JOBS jobs, the job saved longest ago dropped first.
    load / save: the answers store to use. Raises what saving raises."""
    with _LOCK:
        a = (load or load_answers)() or {}
        old = a.get(JOB_ANSWERS)
        bank = {str(k): list(v) for k, v in old.items() if isinstance(v, list)} if isinstance(old, dict) else {}
        for jid, rules in by_job.items():
            key, new = str(int(jid)), [dict(r) for r in rules if isinstance(r, dict) and r.get("match")]
            if not new:
                continue
            matches = {r["match"] for r in new}
            kept = [r for r in bank.pop(key, []) if isinstance(r, dict) and r.get("match") not in matches]
            bank[key] = (kept + new)[-MAX_JOB_RULES:]
        if keep is not None:
            live = {str(int(j)) for j in keep} | {str(int(j)) for j in by_job}
            bank = {k: v for k, v in bank.items() if k in live}
        a[JOB_ANSWERS] = dict(list(bank.items())[-MAX_JOB_ANSWER_JOBS:])
        (save or save_answers)(a)


MAX_PLACES = 200


def _place_key(host: Any, query: Any) -> tuple:
    return (str(host or "").strip().lower().rstrip("."), re.sub(r"\s+", " ", str(query or "")).strip().lower())


def remembered_place(answers: Dict[str, Any], host: str, query: str) -> str:
    """The suggestion text chosen before on this site for this typed query ("" when none)."""
    want = _place_key(host, query)
    for c in answers.get("place_choices") or []:
        if isinstance(c, dict) and _place_key(c.get("host"), c.get("query")) == want and isinstance(c.get("option"), str):
            return c["option"]
    return ""


def remember_place(host: str, query: str, option: str, learned: str = "") -> bool:
    """Keep the suggestion chosen for `query` on `host` (replacing an older choice for the same pair)."""
    key = _place_key(host, query)
    option = re.sub(r"\s+", " ", str(option or "")).strip()[:200]
    if not key[0] or not key[1] or not option:
        return False
    with _LOCK:
        a = load_answers()
        kept = [c for c in a["place_choices"] if isinstance(c, dict) and _place_key(c.get("host"), c.get("query")) != key]
        entry = {"host": key[0], "query": re.sub(r"\s+", " ", str(query)).strip()[:120], "option": option}
        if learned:
            entry["learned"] = learned
        a["place_choices"] = (kept + [entry])[-MAX_PLACES:]
        save_answers(a)
    return True


def forget_place(index: int, host: str, query: str, load: Any = None, save: Any = None) -> bool:
    """Forget the remembered suggestion at `index`, only when it is still the one for this host and query."""
    with _LOCK:
        a = (load or load_answers)() or {}
        items = list(a.get("place_choices") or [])
        if not 0 <= index < len(items) or not isinstance(items[index], dict) \
                or _place_key(items[index].get("host"), items[index].get("query")) != _place_key(host, query):
            return False
        items.pop(index)
        a["place_choices"] = items
        (save or save_answers)(a)
    return True


def place_choice_label(entry: Dict[str, Any]) -> str:
    """One remembered suggestion in words: '"Springfield" on jobs.example.com: Springfield, MO, USA'."""
    return f"\"{entry.get('query', '')}\" on {entry.get('host', '')}: {entry.get('option', '')}"


MAX_VARIANTS = 6
MAX_VARIANT_LABEL = 40
MAX_VARIANT_KEYWORDS = 10
VARIANT_KEY = "_resume_variant"     # only on the per-job copy answers_for_job returns, never saved
DEFAULT_RESUME = "default resume"


def resume_file_problem(path: Any) -> str:
    """'' when `path` is a resume jobwatch may upload (an existing, readable, regular .pdf, .doc, .docx, .txt or .rtf file of at
    most 8 MB, the extension's own rule), else a short reason that never quotes the path."""
    from ..ext import files
    try:
        why = files.problem({"resume_path": path})
        if not why and not os.access(files.checked_path({"resume_path": path}) or "", os.R_OK):
            why = "the resume file cannot be read"
    except (OSError, ValueError, TypeError):
        why = "the resume file does not exist"
    return why


def _title_text(s: Any) -> str:
    return re.sub(r"[\s/_-]+", " ", str(s or "").lower()).strip()


def saved_variants(answers: Any) -> List[Dict[str, Any]]:
    """The resume variants of the answers bank, in the person's order: the first MAX_VARIANTS items that are objects."""
    v = answers.get("resume_variants") if isinstance(answers, dict) else None
    return [x for x in v[:MAX_VARIANTS] if isinstance(x, dict)] if isinstance(v, list) else []


def chosen_variant(answers: Any, job: Any) -> Optional[Dict[str, Any]]:
    """The first saved resume variant (in the person's order) one of whose families is one of the job's families, or one of
    whose keywords is a whole word (or run of words) of the job title; None when none is."""
    if not isinstance(job, dict):
        return None
    fams = job.get("families")
    fams = {f.lower() for f in fams if isinstance(f, str)} if isinstance(fams, (list, tuple)) else set()
    title = _title_text(job.get("title"))
    for v in saved_variants(answers):
        if not isinstance(v.get("path"), str) or not v["path"].strip():
            continue
        vf, kws = v.get("families"), v.get("keywords")
        if isinstance(vf, list) and fams & {f.lower() for f in vf if isinstance(f, str)}:
            return v
        for k in kws if isinstance(kws, list) else []:
            k = _title_text(k) if isinstance(k, str) else ""
            if k and re.search(r"(?<!\w)" + re.escape(k) + r"(?!\w)", title):
                return v
    return None


def _stale_ai(rule: Any, fp: str) -> bool:
    return isinstance(rule, dict) and AI in rule and not (fp and isinstance(rule[AI], dict) and rule[AI].get("profile_fp") == fp)


def _has_ai(rules: Any) -> bool:
    return isinstance(rules, list) and any(isinstance(r, dict) and AI in r for r in rules)


def _current_fp(answers: Any) -> str:
    try:
        from ..ai.answer import profile_fingerprint
        return profile_fingerprint(answers)
    except Exception:
        return ""


def fresh_ai(rules: Any, answers: Any, fp: Optional[str] = None) -> Any:
    """`rules` without the AI answers (rule[AI]) made for another profile fingerprint than the current one (`fp`, else
    ai.answer.profile_fingerprint of `answers`); without every AI answer when that cannot be read. The same list when it
    holds no AI answer. Never raises."""
    if not _has_ai(rules):
        return rules
    fp = _current_fp(answers) if fp is None else fp
    return [r for r in rules if not _stale_ai(r, fp)]


def without_stale_ai(answers: Any) -> Dict[str, Any]:
    """A copy of `answers` with fresh_ai applied to its rules and to every job's own answers."""
    a = dict(answers) if isinstance(answers, dict) else {}
    saved = a.get(JOB_ANSWERS) if isinstance(a.get(JOB_ANSWERS), dict) else {}
    if not _has_ai(a.get("rules")) and not any(_has_ai(v) for v in saved.values()):
        return a
    fp = _current_fp(a)
    a["rules"] = fresh_ai(list(a.get("rules") or []), a, fp)
    if saved:
        a[JOB_ANSWERS] = {k: fresh_ai(v, a, fp) for k, v in saved.items()}
    return a


def note_store(store: Any) -> None:
    """The job store whose company names the resolver reads (store_companies), read again after COMPANIES_TTL_S."""
    _COMPANIES.update(store=store, at=0.0, names=frozenset())


def store_companies() -> frozenset:
    """The noted job store's company names as written (at most COMPANIES_TTL_S old; a failed read is tried again on the next
    call); empty without one. Kept in memory only. Never raises."""
    store = _COMPANIES.get("store")
    if store is None:
        return frozenset()
    if time.time() - float(_COMPANIES.get("at") or 0.0) > COMPANIES_TTL_S:
        try:
            names = frozenset(re.sub(r"\s+", " ", str(n)).strip() for n in store.company_names() if str(n).strip())
        except Exception:
            return frozenset()
        _COMPANIES.update(at=time.time(), names=names)
    return _COMPANIES["names"]


def answers_for_job(answers: Any, job: Any) -> Dict[str, Any]:
    """A shallow copy of `answers` for applying to one job: the rules saved for this job alone (job_rules) come first and the
    other jobs' are left out (no JOB_ANSWERS key), AI answers made for another profile than the current one left out
    (fresh_ai); with resume variants saved, `resume_path` becomes the chosen variant's file
    and VARIANT_KEY names it (DEFAULT_RESUME when no variant fits or its file cannot be sent right now, and `resume_path` stays
    as it was). Never raises."""
    a = dict(answers) if isinstance(answers, dict) else {}
    try:
        own = job_rules(a, job)
        a.pop(JOB_ANSWERS, None)
        if own:
            a["rules"] = own + list(a.get("rules") or [])
        kept = fresh_ai(a.get("rules"), a)
        if kept is not a.get("rules"):
            a["rules"] = kept
        if not saved_variants(a):
            return a
        a[VARIANT_KEY] = DEFAULT_RESUME
        v = chosen_variant(a, job)
        if v is not None and not resume_file_problem(v["path"]):
            label = re.sub(r"\s+", " ", str(v.get("label") or "")).strip()[:MAX_VARIANT_LABEL] or "resume variant"
            a["resume_path"], a[VARIANT_KEY] = v["path"], label
    except Exception:
        pass
    return a


def new_resume_variant(existing: List[Dict[str, Any]], label: Any, path: Any, families: Any,
                       keywords: Any) -> Tuple[Optional[Dict[str, Any]], str]:
    """A resume variant to add after `existing`, or (None, a plain reason it was not added). families: keys of models.FAMILIES
    (others are dropped); keywords: words or short phrases matched against job titles, stored in lower case."""
    from ..models import FAMILIES
    label = re.sub(r"\s+", " ", str(label or "")).strip()
    path = os.path.expanduser(str(path or "").strip().strip('"').strip("'").strip())
    if len(existing) >= MAX_VARIANTS:
        return None, f"You can keep up to {MAX_VARIANTS} resume variants. Remove one first."
    if not label:
        return None, "Give the resume a short name, for example Backend."
    if len(label) > MAX_VARIANT_LABEL:
        return None, f"Keep the name to {MAX_VARIANT_LABEL} characters or fewer."
    if label.lower() == DEFAULT_RESUME or any(str(v.get("label") or "").lower() == label.lower() for v in existing):
        return None, f"You already have a resume called {label}. Pick another name."
    if not path:
        return None, "Type the full path to the resume file."
    why = resume_file_problem(path)
    if why:
        return None, f"Not added: {why}."
    picked = {str(f) for f in (families or [])}
    fams = [f for f in FAMILIES if f in picked]
    words = [w for w in dict.fromkeys(_title_text(k) for k in (keywords or [])) if w]
    if len(words) > MAX_VARIANT_KEYWORDS or any(len(w) > MAX_VARIANT_LABEL for w in words):
        return None, f"Use at most {MAX_VARIANT_KEYWORDS} title words, each under {MAX_VARIANT_LABEL} characters."
    if not fams and not words:
        return None, "Pick at least one kind of work or type a title word, otherwise this resume is never chosen."
    return {"label": label, "path": path, "families": fams, "keywords": words}, ""
