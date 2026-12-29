"""POST /api/ext/plan: the fields the extension read from a page -> what to fill, through the apply resolver and preflight."""
from __future__ import annotations

import re
from typing import Any, Dict, List, Tuple

from ..apply import answers as answers_mod
from ..apply import labels, location, resolver, runner
from ..apply.forms import Question
from ..apply.options import band
from . import files
from .queue import host, off_limits, off_limits_url, offer_url

FIELD_KINDS = ("text", "textarea", "select", "multiselect", "radio", "checkbox", "file", "date", "other")
SIGNALS = ("label", "aria", "placeholder", "name", "id", "autocomplete", "legend", "section", "automation")
HINTS = ("autocomplete", "automation")
MAX_AUTOMATION = 80
MAX_FIELDS = 300
MAX_OPTIONS = 300
_PLACEHOLDER_RE = re.compile(r"^\s*(select|choose|please select|--)", re.I)
_RESUME_RE = re.compile(r"resume|résumé|curriculum vitae|(?<![a-z])cv(?![a-z])", re.I)
_COVER_RE = re.compile(r"cover", re.I)
CAPTCHA_REASON = "the page shows a CAPTCHA: you solve it and click Submit"
CODE_REASON = "the site asks for an emailed security code: you enter it and click Submit"
OFF_VENDOR_REASON = "this form is not on the job site's own address: jobwatch fills it, you check and submit"
REVIEW_REASON = "review mode is on: check the form and click Submit yourself"
AI_DEADLINE_S = 6.0         # the extension waits 10 s for a plan: the AI step gets this much of it
NOT_APPLICATION_REASON = "this page is not the job's application form (only search, sign-up or cookie fields): open the application yourself"
_NOISE_RE = re.compile(r"newsletter|subscri|(?<![a-z])search|cookie|log[\s_-]?in|sign[\s_-]?(?:in|up)|password|username|promo|footer|navbar",
                       re.I)
_IDENTITY_RE = re.compile(r"first[\s_-]?name|last[\s_-]?name|full[\s_-]?name|given[\s_-]?name|family[\s_-]?name|surname|"
                          r"(?<![a-z])name(?![a-z])|e-?mail|phone|mobile", re.I)
_CITY_HOW_RE = re.compile(r"profile: city\b")
_IDENTITY_AUTOCOMPLETE = re.compile(r"(?:^|\s)(?:given-name|family-name|name|email|tel(?:-national)?)$", re.I)


class BadPlan(ValueError):
    pass


def _s(v: Any, n: int = 500) -> str:
    return str(v)[:n] if isinstance(v, (str, int, float)) and not isinstance(v, bool) else ""


def _signals(f: Dict[str, Any]) -> Dict[str, str]:
    sig = f.get("signals") if isinstance(f.get("signals"), dict) else {}
    return {k: _s(sig.get(k), MAX_AUTOMATION if k == "automation" else 500).strip() for k in SIGNALS}


def _options(f: Dict[str, Any]) -> List[Tuple[str, str]]:
    out: List[Tuple[str, str]] = []
    for o in (f.get("options") or [])[:MAX_OPTIONS] if isinstance(f.get("options"), list) else []:
        if not isinstance(o, dict):
            continue
        value, text = _s(o.get("value")), re.sub(r"\s+", " ", _s(o.get("text"))).strip()
        text = text or value.strip()
        if not text or (not value and _PLACEHOLDER_RE.match(text)):
            continue
        out.append((value or text, text))
    return out


def _label(f: Dict[str, Any], sig: Dict[str, str], opts: List[Tuple[str, str]]) -> str:
    """The page's own question text; "" when it gives none (then _relabel reads the field's name / id)."""
    for v in (_s(f.get("label")).strip(), sig["label"], sig["aria"], sig["legend"]):
        if v:
            return re.sub(r"\s+", " ", v)
    if sig["placeholder"] and not labels.example_placeholder(sig["placeholder"]):
        return re.sub(r"\s+", " ", sig["placeholder"])
    if f.get("kind") == "checkbox" and len(opts) == 1:
        return opts[0][1]
    return ""


def _relabel(fds: List[Dict[str, Any]]) -> None:
    """Fields without question text: their name / id as words, minus the words most of this form's fields share; then the
    rationalise step (labels.rationalise). A field with no usable words keeps its raw name / id and counts as unlabelled."""
    common = labels.common_tokens([fd["signals"]["name"] or fd["signals"]["id"] for fd in fds])
    for fd in fds:
        if fd["label"]:
            continue
        sig = fd["signals"]
        words = labels.from_name(sig["name"], common) or labels.from_name(sig["id"], common)
        fd["label"], fd["weak"] = (words, False) if words else (sig["name"] or sig["id"], True)
    labels.rationalise(fds)


def _field(raw: Any) -> Dict[str, Any]:
    if not isinstance(raw, dict):
        raise BadPlan("each field must be an object")
    ref = _s(raw.get("ref"), 200)
    if not ref:
        raise BadPlan("each field needs a ref")
    kind = raw.get("kind") if raw.get("kind") in FIELD_KINDS else "other"
    sig = _signals(raw)
    opts = _options(dict(raw, kind=kind))
    return {"ref": ref, "kind": kind, "signals": sig, "options": opts, "required": raw.get("required") is True,
            "type": _s(raw.get("type"), 40), "label": _label(dict(raw, kind=kind), sig, opts)}


def to_question(fd: Dict[str, Any]) -> Question:
    kind, texts = fd["kind"], [t for _v, t in fd["options"]]
    if kind == "radio":
        qkind = "select"
    elif kind == "checkbox":
        qkind = "multiselect" if len(texts) > 1 else "checkbox"
    elif kind in ("text", "textarea", "select", "multiselect", "file"):
        qkind = kind
    else:
        qkind = "other"
    return Question(label=fd["label"], required=fd["required"], kind=qkind, name=fd["ref"],
                    options=texts if qkind in ("select", "multiselect") else [], ftype=fd["type"] or kind,
                    hints={k: fd["signals"][k].strip().lower() for k in HINTS if fd["signals"].get(k, "").strip()})


def _site(h: str) -> str:
    return ".".join(h.split(".")[-2:])


def _on_job_site(job: Dict[str, Any], url: str) -> bool:
    page = host(url)
    return bool(page) and any(_site(host(u)) == _site(page) for u in (job.get("apply_url"), job.get("url"), offer_url(job)) if host(u))


def _application_field(fd: Dict[str, Any]) -> bool:
    """A field only an application asks for: a file, a resume, a name, email or phone, or any required question, unless its
    signals say it belongs to a search box, a newsletter, a cookie banner, a login or the page footer."""
    sig = fd["signals"]
    text = " ".join([fd["label"], sig["aria"], sig["placeholder"], sig["name"], sig["id"]])
    if fd["type"] == "search" or _NOISE_RE.search(" ".join([text, sig["autocomplete"], sig["automation"]])):
        return False
    return (fd["kind"] == "file" or fd["required"] or bool(_RESUME_RE.search(text))
            or (fd["kind"] == "text" and bool(_IDENTITY_RE.search(text) or _IDENTITY_AUTOCOMPLETE.search(sig["autocomplete"]))))


def _source(how: str) -> str:
    if how.startswith("saved rule"):
        return "answers"
    if how in ("resume file", "cover letter file") or how.startswith("resume:"):
        return "resume"
    return "profile" if how.startswith("profile") else "rule"


def _confidence(how: str, src: str) -> float:
    if "closest" in how:
        return 0.6
    if how.startswith("resume:"):
        from ..apply import resume_infer
        return resume_infer.FILL_CONFIDENCE
    return 0.95 if src == "answers" else 1.0


class _Out(dict):
    """A planned fill as sent to the extension; `how` (the resolver's provenance text) stays on the server for the application log."""
    how = ""


def _out_fill(fill: resolver.Fill, fd: Dict[str, Any], answers: Dict[str, Any], site: str = "") -> Dict[str, Any]:
    value_of = {t: v for v, t in reversed(fd["options"])}
    src = _source(fill.how)
    conf = round(min(_confidence(fill.how, src), float(getattr(fill, "confidence", 1.0))), 2)
    out = _Out({"ref": fd["ref"], "action": "fill", "value": "", "option_value": "", "source": src, "confidence": conf})
    if band(conf) == "review":
        out["review"] = True            # filled, but a person checks it: never submitted unattended (it is also in missing)
    out.how = fill.how
    kind = fd["kind"]
    if kind in ("multiselect",) or (kind == "checkbox" and len(fd["options"]) > 1):
        chosen = list(fill.options or [])
        out.update(action="select" if kind == "multiselect" else "check", value=chosen,
                   option_value=[value_of.get(c, c) for c in chosen])
    elif kind in ("select", "radio"):
        out.update(action="select" if kind == "select" else "check", value=fill.option or "",
                   option_value=value_of.get(fill.option or "", fill.option or ""))
    elif kind == "checkbox":
        on = fill.value is True
        out.update(action="check" if on else "skip", value=on, option_value=fd["options"][0][0] if fd["options"] else "")
    else:
        out["value"] = "" if fill.value is None else str(fill.value)
        place = {k: _s(answers.get(k), 200).strip() for k in ("city", "country", "region")}
        if kind == "text" and _CITY_HOW_RE.match(fill.how) and place["city"] and place["country"]:
            # a suggestion list offering several towns of this name is narrowed to the profile country, then its region
            out["context"] = {k: v for k, v in place.items() if v}
            qs = location.queries(dict(place))
            out["context"]["queries"] = qs
            chosen = {q: c for q in qs for c in [answers_mod.remembered_place(answers, site, q)]
                      if c and location.score(c, dict(place), city=False) > 0}
            if chosen:
                out["context"]["remembered"] = chosen
    return out


def _file_plan(fds: List[Dict[str, Any]], answers: Dict[str, Any]):
    fills: List[Dict[str, Any]] = []
    missing: List[Tuple[Question, str]] = []
    have = {w: files.checked_path(answers, w) is not None for w in ("resume", "cover_letter")}
    for fd in fds:
        text = " ".join([fd["label"]] + list(fd["signals"].values()))
        cover = bool(_COVER_RE.search(text))
        resume = not cover and (bool(_RESUME_RE.search(text)) or len(fds) == 1)
        which = "resume" if resume else ("cover_letter" if cover else "")
        if which and have[which]:
            up = _Out({"ref": fd["ref"], "action": "upload", "value": which, "option_value": "", "source": "resume",
                       "confidence": 1.0})
            if which == "resume" and answers.get(answers_mod.VARIANT_KEY):
                up.how = f"resume file ({answers[answers_mod.VARIANT_KEY]})"
            fills.append(up)
            continue
        fills.append({"ref": fd["ref"], "action": "skip", "value": "", "option_value": "", "source": "rule", "confidence": 1.0})
        if fd["required"]:
            q = to_question(fd)
            probe = Question(label={"resume": "resume", "cover_letter": "cover letter"}.get(which, q.label), required=True,
                             kind="file", name=q.name)
            missing.append((q, resolver.missing_reason(probe, answers)))
    return fills, missing


def _page_vendor(url: str) -> str:
    """The form vendor whose domain serves the page (runner.VENDOR_DOMAINS), "" for any other site."""
    h = host(url)
    return next((src for src, ds in runner.VENDOR_DOMAINS.items() if h and any(h == d or h.endswith("." + d) for d in ds)), "")


def build(job: Dict[str, Any], body: Dict[str, Any], answers: Dict[str, Any], mode: str, store: Any = None) -> Dict[str, Any]:
    """The /plan response. store: required questions the plan misses are first answered from the owner's data or by their AI
    model (ai.answer.plan_again, within AI_DEADLINE_S). Raises BadPlan for a malformed request."""
    url = _s(body.get("url"), 2000)
    if not re.match(r"https?://[^/\s]+", url):
        raise BadPlan("url must be an http(s) address")
    raw = body.get("fields")
    if not isinstance(raw, list) or len(raw) > MAX_FIELDS:
        raise BadPlan(f"fields must be a list of at most {MAX_FIELDS}")
    fds = [_field(f) for f in raw]
    _relabel(fds)
    captcha, code_gate = body.get("captcha") is True, body.get("code_gate") is True
    site = off_limits_url(url) or off_limits(job)
    if site:
        return {"fills": [], "missing": [], "verdict": "alert", "submit_allowed": False,
                "reason": f"{site} pages are never automated: apply there yourself"}
    if not _on_job_site(job, url) and not any(_application_field(fd) for fd in fds):
        return {"fills": [], "missing": [], "verdict": "assist", "submit_allowed": False, "reason": NOT_APPLICATION_REASON}
    by_ref = {fd["ref"]: fd for fd in fds}
    plain = [fd for fd in fds if fd["kind"] != "file"]
    asked = [to_question(fd) for fd in plain]
    plan = resolver.build_plan(job, answers, questions=asked)
    if plan.missing and store is not None:
        from ..ai import answer as _ai
        plan, answers = _ai.plan_again(store, job, plan, answers, lambda more: resolver.build_plan(job, more, questions=asked),
                                       AI_DEADLINE_S)
    fills = [_out_fill(f, by_ref[f.name], answers, host(url)) for f in plan.fills if f.name in by_ref]
    file_fills, file_missing = _file_plan([fd for fd in fds if fd["kind"] == "file"], answers)
    fills += file_fills
    for q, why in file_missing:
        plan.missing.append(q)
        plan.why[q.label] = why
    verdict, reason = runner.preflight(dict(job, apply_url=url), plan)
    if verdict == "alert":
        verdict = "assist"
    for src in (str(job.get("source") or ""), _page_vendor(url)):     # learned promotion is for jobwatch's own browsers only
        if verdict == "auto" and src in runner.ASSIST_ONLY_SOURCES:
            verdict, reason = "assist", runner.ASSIST_ONLY_SOURCES[src]
    if verdict == "auto" and _page_vendor(url) != str(job.get("source") or ""):
        verdict, reason = "assist", OFF_VENDOR_REASON         # a form on any other site is never submitted by the extension
    reasons = [reason] if reason else []
    if captcha or code_gate:
        if verdict == "auto":
            verdict, reasons = "assist", []
        reasons += [r for on, r in ((captcha, CAPTCHA_REASON), (code_gate, CODE_REASON)) if on]
    submit_allowed = verdict == "auto" and not plan.missing and not captcha and not code_gate and mode == "auto"
    if verdict == "auto" and mode != "auto":
        reasons.append(REVIEW_REASON)
    order = {fd["ref"]: i for i, fd in enumerate(fds)}
    fills.sort(key=lambda x: order.get(x["ref"], 0))
    missing = sorted(({"ref": q.name, "label": q.label[:200], "category": plan.why.get(q.label, "unknown question")}
                      for q in plan.missing), key=lambda m: order.get(m["ref"], 0))
    return {"fills": fills, "missing": missing, "verdict": verdict, "reason": "; ".join(reasons), "submit_allowed": submit_allowed}

