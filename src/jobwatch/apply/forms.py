"""Read an application form's questions from the ATS' public, read-only pages/JSON. Nothing here submits anything.

* Greenhouse: job-board API `jobs/{id}?questions=true` (JSON).
* Ashby: `non-user-graphql` ApiJobPosting (JSON; a read-only GraphQL query sent as POST, as the public page itself does).
* Lever: the public `jobs.lever.co/<site>/<id>/apply` page is static server-rendered HTML; its form is parsed (GET only).
* Workable: `GET apply.workable.com/api/v1/jobs/<shortcode>/form` (JSON field list).
* Recruitee: `GET <company>.recruitee.com/api/offers/` (JSON; the offer's `open_questions` and `options_*` switches).

The parsers (`parse_greenhouse`, `parse_ashby`, `parse_lever`, `parse_workable`, `parse_recruitee`) take already-fetched data so
they can be tested offline against recorded fixtures. They return a `Form` (a list of Question with a `meta` dict, e.g. the
CAPTCHA kind seen on the page) so every existing caller that expects a list keeps working.
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from html import unescape
from html.parser import HTMLParser
from typing import Any, Dict, List, Optional
from urllib.parse import quote, urlparse

from .. import net

QUESTION_KINDS = ("text", "textarea", "select", "multiselect", "bool", "checkbox", "file", "other")
# Sources the browser filler supports. The one list the apply package controls (sources/ keeps its own `applyable` flags).
APPLY_SOURCES = ("greenhouse", "ashby", "lever", "workable", "recruitee")
# How the runner finds a control (Question.widget):
#   ""               id / name / visible label (Greenhouse, Ashby, plain inputs and <select>s)
#   "radio"          one <input type=radio name=NAME value=OPTION> per option (Lever cards: value == visible text)
#   "checkboxes"     one <input type=checkbox name=NAME value=OPTION> per option (Lever multiple-select cards)
#   "group"          a <fieldset> whose <legend> is the label, radios/checkboxes named by their <label> (Recruitee)
#   "lever-location" Lever's location autocomplete (type, then click a `.dropdown-location` suggestion)
WIDGETS = ("", "radio", "checkboxes", "group", "lever-location")
GONE_STATUSES = (404, 410)
PER_JOB_URL_SOURCES = ("greenhouse", "lever", "workable")


class PostingGone(RuntimeError):
    """The vendor answered clearly that this posting does not exist any more (never raised for an unreadable or failed answer)."""


@dataclass
class Question:
    label: str
    required: bool
    kind: str                       # one of QUESTION_KINDS
    name: str = ""                  # DOM id / field path used to find the control on the page
    options: List[str] = field(default_factory=list)
    ftype: str = ""                 # the ATS' own field type (informational)
    widget: str = ""                # one of WIDGETS
    hints: Dict[str, str] = field(default_factory=dict)   # the page's own "autocomplete" / "automation" attribute values

    def asdict(self) -> Dict[str, Any]:
        return asdict(self)


class Form(list):
    """A list of Question plus `meta` about the page (e.g. {"captcha": "hcaptcha-invisible"})."""

    def __init__(self, questions=(), meta: Optional[Dict[str, Any]] = None):
        super().__init__(questions)
        self.meta: Dict[str, Any] = dict(meta or {})


_GH_KINDS = {"input_text": "text", "textarea": "textarea", "input_file": "file", "multi_value_single_select": "select",
             "multi_value_multi_select": "multiselect"}
_ASHBY_KINDS = {"String": "text", "Email": "text", "Phone": "text", "Number": "text", "Date": "text", "Location": "text",
                "LongText": "textarea", "Boolean": "bool", "ValueSelect": "select", "MultiValueSelect": "multiselect", "File": "file"}

ASHBY_QUERY = ("query ApiJobPosting($o: String!, $i: String!) { jobPosting(organizationHostedJobsPageName: $o, jobPostingId: $i) "
               "{ id title applicationForm { sections { title fieldEntries { ... on FormFieldEntry { isRequired field } } } } } }")
ASHBY_ENDPOINT = "https://jobs.ashbyhq.com/api/non-user-graphql?op=ApiJobPosting"


def job_ref(job: Any) -> Dict[str, str]:
    """Accept a models.Job or a Store row (dict) and return {source, token, id, url, apply_url}."""
    if isinstance(job, dict):
        jid = job.get("job_id") or job.get("id") or ""      # Store rows: `id` is the DB row id, `job_id` the ATS id
        return {"source": str(job.get("source", "")), "token": str(job.get("token", "")), "id": str(jid),
                "url": str(job.get("url", "") or ""), "apply_url": str(job.get("apply_url", "") or "")}
    return {"source": job.source, "token": job.token, "id": str(job.id), "url": job.url or "", "apply_url": job.apply_url or ""}


def _host(url: str) -> str:
    try:
        return (urlparse(url).hostname or "").lower()
    except ValueError:
        return ""


def apply_url(job: Any) -> str:
    """The canonical application page for a supported job ('' for other sources)."""
    r = job_ref(job)
    src, tok, jid, given = r["source"], r["token"], r["id"], r["apply_url"] or r["url"]
    if src == "greenhouse":
        return f"https://job-boards.greenhouse.io/{tok}/jobs/{jid}"
    if src == "ashby":
        return f"https://jobs.ashbyhq.com/{tok}/{jid}/application"
    if src == "lever":
        if re.fullmatch(r"jobs(\.eu)?\.lever\.co", _host(given)):        # keeps the EU data centre when the feed said so
            base = re.sub(r"/apply/?$", "", given.split("?")[0].rstrip("/"))
            return base + "/apply"
        return f"https://jobs.lever.co/{tok}/{jid}/apply"
    if src == "workable":
        return f"https://apply.workable.com/{tok}/j/{jid}/apply/"
    if src == "recruitee":
        if given:                                                        # careers_apply_url (may be a custom careers domain)
            u = given.split("?")[0].rstrip("/")
            return u if u.endswith("/c/new") else u + "/c/new"
        return ""
    return ""


# ------------------------------------------------------------------------------------------------------ greenhouse / ashby
def parse_greenhouse(d: Dict[str, Any]) -> Form:
    """Greenhouse `jobs/{id}?questions=true` -> questions. Hidden fields are dropped; optional voluntary (compliance/EEO) questions
    are left out because leaving them blank is valid and every extra field is one more thing that can fail."""
    qs = Form()

    def add(q: Dict[str, Any], only_if_required: bool = False) -> None:
        fields = [f for f in (q.get("fields") or []) if isinstance(f, dict)]
        fields = [f for f in fields if f.get("type") != "input_hidden"]
        if not fields or (only_if_required and not q.get("required")):
            return
        f = next((x for x in fields if x.get("type") == "input_file"), fields[0])
        qs.append(Question(label=str(q.get("label", "")), required=bool(q.get("required")), kind=_GH_KINDS.get(f.get("type"), "other"),
                           name=str(f.get("name", "")), options=[str(v.get("label", "")) for v in (f.get("values") or []) if isinstance(v, dict)],
                           ftype=str(f.get("type", ""))))

    for q in (d.get("questions") or []) + (d.get("location_questions") or []):
        if isinstance(q, dict):
            add(q)
    for block in d.get("compliance") or []:
        for q in (block.get("questions") or []) if isinstance(block, dict) else []:
            if isinstance(q, dict):
                add(q, only_if_required=True)
    return qs


def parse_ashby(d: Dict[str, Any]) -> Form:
    jp = ((d or {}).get("data") or {}).get("jobPosting")
    if not jp:
        data = d.get("data") if isinstance(d, dict) else None
        if isinstance(data, dict) and "jobPosting" in data and not d.get("errors"):
            raise PostingGone("Ashby returned no form for this job (closed or not found)")
        raise RuntimeError("Ashby returned no form for this job (closed or not found)")
    qs = Form()
    for s in (jp.get("applicationForm") or {}).get("sections") or []:
        for e in s.get("fieldEntries") or []:
            f = e.get("field") if isinstance(e, dict) else None
            if not isinstance(f, dict):
                continue
            opts = [str(o.get("label", "")) for o in (f.get("selectableValues") or f.get("options") or []) if isinstance(o, dict)]
            qs.append(Question(label=str(f.get("title", "")), required=bool(e.get("isRequired")),
                               kind=_ASHBY_KINDS.get(f.get("type"), "other"), name=str(f.get("path", "")), options=opts,
                               ftype=str(f.get("type", ""))))
    return qs


# ------------------------------------------------------------------------------------------------------------------ captcha
_CAPTCHA_TAG_RE = re.compile(r"<(?:div|span)\b[^>]*\bclass=\"[^\"]*\b(g-recaptcha|h-captcha|cf-turnstile)\b[^\"]*\"[^>]*>", re.I)


def captcha_from_html(html: str) -> str:
    """What CAPTCHA a page embeds, from its markup (CSS rules mentioning a class name do not count):
    "" none | "<vendor>-invisible" (runs by itself; must not block automation) | "<vendor>-checkbox" (a visible box the human ticks).
    vendor: recaptcha | hcaptcha | turnstile. An hCaptcha/reCAPTCHA widget driven by `.execute(` on submit is invisible."""
    m = _CAPTCHA_TAG_RE.search(html or "")
    if not m:
        return ""
    vendor = {"g-recaptcha": "recaptcha", "h-captcha": "hcaptcha", "cf-turnstile": "turnstile"}[m.group(1).lower()]
    tag = m.group(0)
    invisible = re.search(r"data-size=\"invisible\"", tag, re.I) or \
        (vendor in ("recaptcha", "hcaptcha") and re.search(r"\b(grecaptcha|hcaptcha)\.execute\(", html))
    if vendor == "turnstile" and not re.search(r"data-appearance=\"(always)\"", tag):
        invisible = True        # Turnstile's default "managed" mode only shows a box when Cloudflare decides to challenge
    return f"{vendor}-{'invisible' if invisible else 'checkbox'}"


# -------------------------------------------------------------------------------------------------------------------- lever
_VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
_LEVER_DROP_OPTIONAL = re.compile(r"^(pronouns|eeo\[|surveysResponses\[|consent\[)")


class _LeverParser(HTMLParser):
    """Collects `.application-question` blocks inside `form#application-form` (markup recorded from real Lever pages)."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack: List[set] = []          # flags per open (non-void) element
        self.q: Optional[Dict[str, Any]] = None
        self.blocks: List[Dict[str, Any]] = []
        self.opt: Optional[Dict[str, str]] = None

    def _flags(self) -> set:
        out: set = set()
        for f in self.stack:
            out |= f
        return out

    def handle_starttag(self, tag, attrs):
        a = {k: (v if v is not None else "") for k, v in attrs}
        cls = a.get("class", "").split()
        flags: set = set()
        inside = self._flags()
        if tag == "form" and a.get("id") == "application-form":
            flags.add("form")
        if tag in ("script", "style") or (tag == "a" and "eeo-more-info-button" in cls):
            flags.add("skip")
        if "form" in inside or "form" in flags:
            if "application-question" in cls and self.q is None:
                self.q = {"label": [], "required": False, "controls": []}
                flags.add("question")
            if self.q is not None:
                if "application-label" in cls:
                    flags.add("label")
                if tag == "span" and "required" in cls:
                    flags.add("required")
                    if "label" in inside:
                        self.q["required"] = True
                if tag in ("input", "select", "textarea"):
                    t = (a.get("type") or ("select" if tag == "select" else tag)).lower()
                    if t != "hidden" and a.get("name"):
                        self.q["controls"].append({"tag": tag, "type": t, "name": a["name"], "value": a.get("value", ""),
                                                   "required": "required" in a, "multiple": "multiple" in a, "options": []})
                if tag == "option" and self.q["controls"]:
                    self.opt = {"value": a.get("value", ""), "text": ""}
                    flags.add("option")
        if tag not in _VOID:
            self.stack.append(flags)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in _VOID:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        if tag in _VOID or not self.stack:
            return
        flags = self.stack.pop()
        if "option" in flags and self.opt is not None and self.q and self.q["controls"]:
            if self.opt["value"] != "":                               # value="" is the "Select..." placeholder
                self.q["controls"][-1]["options"].append(re.sub(r"\s+", " ", self.opt["text"]).strip())
            self.opt = None
        if "question" in flags and self.q is not None:
            self.blocks.append(self.q)
            self.q = None

    def handle_data(self, data):
        f = self._flags()
        if "skip" in f or self.q is None:
            return
        if "option" in f and self.opt is not None:
            self.opt["text"] += data
        elif "label" in f and "required" not in f:
            self.q["label"].append(data)


def parse_lever(html: str) -> Form:
    """Lever's static `/apply` page -> questions. Optional demographic surveys, pronouns and the marketing opt-in are left out
    (blank is valid; nothing is gained by touching them)."""
    p = _LeverParser()
    p.feed(html or "")
    if "application-form" not in (html or ""):
        raise RuntimeError("Lever returned no application form for this job (closed or not found)")
    qs = Form(meta={"captcha": captcha_from_html(html)})
    for b in p.blocks:
        ctrls = b["controls"]
        if not ctrls:
            continue
        c = ctrls[0]
        label = re.sub(r"\s+", " ", "".join(b["label"])).strip().rstrip("✱*").strip()
        group = [x for x in ctrls if x["name"] == c["name"]]
        required = b["required"] or any(x["required"] for x in group)
        if _LEVER_DROP_OPTIONAL.match(c["name"]) and not required:
            continue
        t, widget, opts = c["type"], "", []
        if t == "file":
            kind = "file"
        elif c["tag"] == "textarea":
            kind = "textarea"
        elif c["tag"] == "select":
            kind, opts = ("multiselect" if c["multiple"] else "select"), c["options"]
        elif t == "radio":
            kind, widget, opts = "select", "radio", [x["value"] for x in group]
        elif t == "checkbox":
            kind, widget, opts = ("multiselect", "checkboxes", [x["value"] for x in group]) if len(group) > 1 else ("checkbox", "", [])
        elif t in ("text", "email", "tel", "url", "number", "search"):
            kind = "text"
            if c["name"] == "location":
                widget = "lever-location"
        else:
            kind = "other"
        qs.append(Question(label=label or c["name"], required=required, kind=kind, name=c["name"], options=opts,
                           ftype=t, widget=widget))
    return qs


# ----------------------------------------------------------------------------------------------------------------- workable
_WORKABLE_KINDS = {"text": "text", "email": "text", "phone": "text", "paragraph": "textarea", "boolean": "bool", "file": "file"}


def parse_workable(d: Any) -> Form:
    """`GET apply.workable.com/api/v1/jobs/<shortcode>/form` -> questions. The answer is a list of sections with `fields`;
    optional profile groups (education/experience entries) are left out, required ones go to the human (kind "other")."""
    sections = d if isinstance(d, list) else (d or {}).get("sections") or []
    if not sections:
        raise RuntimeError("Workable returned no form for this job (closed or not found)")
    qs = Form(meta={"captcha": "turnstile-invisible"})   # apply pages ship Cloudflare Turnstile (window.careers features flag)
    for s in sections:
        for f in (s.get("fields") or []) if isinstance(s, dict) else []:
            if not isinstance(f, dict) or f.get("omit"):
                continue
            fid, t, req = str(f.get("id", "")), str(f.get("type", "")), bool(f.get("required"))
            label = str(f.get("label") or "").strip()
            if fid == "privacy_policy" or (t == "boolean" and f.get("onlyTrueAllowed") and not label):
                qs.append(Question(label or "I have read and agree to the privacy policy", req, "checkbox", fid, ftype=t))
                continue
            if t == "group":
                if req:
                    qs.append(Question(label or fid, True, "other", fid, ftype=t))
                continue
            if t == "dropdown":
                kind = "select" if f.get("singleOption", True) else "multiselect"
            else:
                kind = _WORKABLE_KINDS.get(t, "other")
            opts = [str(o.get("value", "")).strip() for o in (f.get("options") or []) if isinstance(o, dict)]
            qs.append(Question(label or fid, req, kind, fid, opts, ftype=t))
    return qs


# ---------------------------------------------------------------------------------------------------------------- recruitee
_RECRUITEE_KINDS = {"boolean": ("bool", "group"), "single_choice": ("select", "group"), "string": ("text", ""), "text": ("textarea", "")}


def _strip_html(s: str) -> str:
    return re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", " ", s or ""))).strip()


def parse_recruitee(d: Dict[str, Any], offer_id: str) -> Form:
    """Recruitee `/api/offers/` (list) or `/api/offers/<slug>` -> the form of one offer.

    The standard fields and their labels/names are as rendered on a real Recruitee apply page. Open-question ids in the API do NOT
    match the ids in the page's field names, so open questions are located by their label/legend (name stays "")."""
    offers = (d or {}).get("offers") or ([d["offer"]] if isinstance((d or {}).get("offer"), dict) else [])
    o = next((x for x in offers if str(x.get("id")) == str(offer_id) or str(x.get("slug")) == str(offer_id)), None)
    if not o:
        if isinstance(d, dict) and isinstance(d.get("offers"), list) and d["offers"]:
            raise PostingGone("Recruitee has no open offer with this id (closed or not found)")
        raise RuntimeError("Recruitee has no open offer with this id (closed or not found)")
    qs = Form(meta={"captcha": ""})

    def opt(key: str, label: str, kind: str, name: str) -> None:
        v = str(o.get(key) or "off")
        if v != "off":
            qs.append(Question(label, v == "required", kind, name, ftype=key))

    qs.append(Question("Full name", True, "text", "candidate.name", ftype="name"))
    qs.append(Question("Email address", True, "text", "candidate.email", ftype="email"))
    opt("options_phone", "Phone number", "text", "candidate.phone")
    opt("options_cv", "CV or resume", "file", "candidate.cv")
    opt("options_cover_letter", "Cover letter", "file", "candidate.coverLetterFile")
    opt("options_photo", "Photo", "other", "candidate.photo")          # not seen on a real page: left to the human if required
    opt("options_salutation", "Salutation", "other", "")
    opt("options_title", "Title", "other", "")
    if o.get("location_question_visible"):
        qs.append(Question(str(o.get("locations_question") or "Preferred location"), bool(o.get("locations_question_required")),
                           "other", "", ftype="locations_question"))
    for q in sorted((x for x in o.get("open_questions") or [] if isinstance(x, dict)), key=lambda x: x.get("position") or 0):
        k = str(q.get("kind", ""))
        if k == "infobox":
            continue
        kind, widget = _RECRUITEE_KINDS.get(k, ("other", ""))
        opts = [_strip_html(str(x.get("body", ""))) for x in q.get("open_question_options") or [] if isinstance(x, dict)]
        qs.append(Question(_strip_html(str(q.get("body", ""))), bool(q.get("required")), kind, "", opts, ftype=k, widget=widget))
    return qs


# -------------------------------------------------------------------------------------------------------------------- read
def read_form(job: Any) -> Form:
    try:
        return _read_form(job)
    except net.HttpError as e:
        if e.status in GONE_STATUSES and _own_job_url(job):
            raise PostingGone(f"the vendor says this posting does not exist (HTTP {e.status})") from None
        raise


def _own_job_url(job: Any) -> bool:
    """True when a 404 or 410 from this job's read says something about the job itself: the address is the job's own (not a board or
    a fixed endpoint) and was built from the vendor's own id (never from jobwatch's row number)."""
    own = job.get("job_id") if isinstance(job, dict) else job.id
    return job_ref(job)["source"] in PER_JOB_URL_SOURCES and bool(own)


def _read_form(job: Any) -> Form:
    r = job_ref(job)
    src = r["source"]
    if src == "greenhouse":
        d = net.get_json(f"https://boards-api.greenhouse.io/v1/boards/{quote(r['token'])}/jobs/{quote(r['id'])}?questions=true")
        return parse_greenhouse(d)  # type: ignore[arg-type]
    if src == "ashby":
        d = net.post_json(ASHBY_ENDPOINT, {"operationName": "ApiJobPosting", "variables": {"o": r["token"], "i": r["id"]},
                                           "query": ASHBY_QUERY})
        return parse_ashby(d)  # type: ignore[arg-type]
    if src == "lever":
        return parse_lever(net.http_get(apply_url(job)))
    if src == "workable":
        return parse_workable(net.get_json(f"https://apply.workable.com/api/v1/jobs/{quote(r['id'])}/form"))
    if src == "recruitee":
        return parse_recruitee(net.get_json(f"https://{quote(r['token'])}.recruitee.com/api/offers/"), r["id"])  # type: ignore[arg-type]
    raise ValueError(f"auto-apply supports {', '.join(APPLY_SOURCES)}, not {src or 'this source'}")
