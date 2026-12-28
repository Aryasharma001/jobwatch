"""Read an application form's questions from the ATS' public, read-only pages/JSON. Nothing here submits anything.

* Greenhouse: job-board API `jobs/{id}?questions=true` (JSON).
* Ashby: `non-user-graphql` ApiJobPosting (JSON; a read-only GraphQL query sent as POST, as the public page itself does).
* Lever: the public `jobs.lever.co/<site>/<id>/apply` page is static server-rendered HTML; its form is parsed (GET only).
* Workable: `GET apply.workable.com/api/v1/jobs/<shortcode>/form` (JSON field list).
* Recruitee: `GET <company>.recruitee.com/api/offers/` (JSON; the offer's `open_questions` and `options_*` switches).
* Breezy: `GET <board>.breezy.hr/p/<id>-<slug>/apply` (HTML; the questions are JSON in script#portal-data).
* Teamtailor: `GET <job link>/applications/new`; Personio: `GET <board>.jobs.personio.de/job/<id>/apply?display=en` (server-rendered
  HTML forms, read by htmlform).
* Pinpoint: `GET <board>.pinpointhq.com/en/postings/<uuid>/applications/new` (server-rendered inputs plus the JSON props of its React
  fields); Keka: `GET <tenant>.keka.com/careers/applyjob/<id>` (HTML) and `/careers/<id>/2/applicationform` (JSON field list);
  Freshteam: the posting page (the field list is JSON in the submit button's onclick); Jobvite: `GET jobs.jobvite.com/<company>/job/<id>/apply`
  (the questions are JSON in `preloadedData.applyFields`); JazzHR: the posting page `<board>.applytojob.com/apply/<id>/<slug>` (HTML).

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
APPLY_SOURCES = ("greenhouse", "ashby", "lever", "workable", "recruitee", "breezy", "teamtailor", "personio", "pinpoint", "keka",
                 "freshteam", "jobvite", "jazzhr")
# How the runner finds a control (Question.widget):
#   ""               id / name / visible label (Greenhouse, Ashby, plain inputs and <select>s)
#   "radio"          one <input type=radio name=NAME value=OPTION> per option (Lever cards: value == visible text)
#   "checkboxes"     one <input type=checkbox name=NAME value=OPTION> per option (Lever multiple-select cards)
#   "group"          a <fieldset> whose <legend> is the label, radios/checkboxes named by their <label> (Recruitee)
#   "lever-location" Lever's location autocomplete (type, then click a `.dropdown-location` suggestion)
WIDGETS = ("", "radio", "checkboxes", "group", "lever-location")
GONE_STATUSES = (404, 410)
PER_JOB_URL_SOURCES = ("greenhouse", "lever", "workable", "breezy", "teamtailor", "personio", "pinpoint", "keka", "freshteam",
                       "jobvite", "jazzhr")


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
                "Url": "text", "LongText": "textarea", "Boolean": "bool", "ValueSelect": "select", "MultiValueSelect": "multiselect",
                "File": "file"}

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
    if src in _VENDOR_APPLY_URL:
        return _VENDOR_APPLY_URL[src](r)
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
# Types seen in real form JSON (2026-12-28): text, email, phone, paragraph, file, dropdown, boolean, date, multiple, group.
# "date" and "multiple" (a multiple choice with singleOption false) were never seen rendered, so they stay "other": a person answers.
_WORKABLE_KINDS = {"text": "text", "email": "text", "phone": "text", "paragraph": "textarea", "boolean": "bool", "file": "file",
                   "date": "other", "multiple": "other"}


def parse_workable(d: Any) -> Form:
    """`GET apply.workable.com/api/v1/jobs/<shortcode>/form` -> questions. The answer is a list of sections with `fields`;
    optional profile groups (education/experience entries) are left out, required ones go to the human (kind "other").
    `privacy_policy` (an onlyTrueAllowed boolean without a label) is the shape of an earlier recorded form; the three forms read
    on 2026-12-28 had none."""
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
    # Recruitee apply pages load hCaptcha in explicit mode with a hidden challenge frame (seen 2026-12-28): present, not shown.
    qs = Form(meta={"captcha": "hcaptcha-invisible"})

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
    if src in _VENDOR_PARSERS:
        return _read_vendor_page(job)
    raise ValueError(f"auto-apply supports {', '.join(APPLY_SOURCES)}, not {src or 'this source'}")


# ------------------------------------------------------------------------------------------- breezy / teamtailor / personio
# Apply pages read by plain GET (recorded 2026-12-28). Breezy's answer is an empty shell whose script#portal-data holds the form
# settings and questions as JSON; Teamtailor and Personio render the form on the server and are read by htmlform.
_BREEZY_STANDARD = (("name", "Full Name", "text", "cName"), ("email_address", "Email Address", "text", "cEmail"),
                    ("phone_number", "Phone Number", "text", "cPhoneNumber"), ("resume", "Resume", "file", "cResume"),
                    ("summary", "Experience Summary", "textarea", "cSummary"), ("cover_letter", "Cover Letter", "textarea", "cCoverLetter"))
# Standard Breezy fields that are click-driven sub-forms or were never seen on a page: a person fills them when they are required.
_BREEZY_FOR_A_PERSON = (("work_history", "Work History"), ("education", "Education"), ("headline", "Headline"),
                        ("profile_photo", "Profile photo"), ("address", "Address"), ("salary", "Desired salary"))
_BREEZY_KINDS = {"multiplechoice": ("select", "radio"), "text": ("text", "")}
_TEAMTAILOR_FORM = dict(form_id="job-application-form", skip_ids=r"^iti-", drop_optional=r"^candidate\[consent_given_",
                        mandatory_attr="data-question-mandatory", hidden_classes=("hidden",), style_hides=False,
                        upload_attr="data-forms--inputs--upload-required-value")
_TURNSTILE_RE = re.compile(r"id=\"cf-turnstile\"|turnstileSiteKey|challenges\.cloudflare\.com/turnstile")
_NO_APPLY_URL = {
    "breezy": "this Breezy job has no posting address on a breezy.hr board, so its application page is not known",
    "teamtailor": "this Teamtailor job has no posting address on a teamtailor.com career site, so its application form is not known",
    "personio": "this Personio job has no id or no board on jobs.personio.de, so its application page is not known",
    "pinpoint": "this Pinpoint job has no posting address on a pinpointhq.com board, so its application page is not known",
    "keka": "this Keka job has no id or no careers site on keka.com, so its application page is not known",
    "freshteam": "this Freshteam job has no posting address on a freshteam.com site, so its application form is not known",
    "jobvite": "this Jobvite job has no posting address on jobs.jobvite.com, so its application page is not known",
    "jazzhr": "this JazzHR job has no posting address on an applytojob.com board, so its application form is not known",
}


def parse_breezy(html: str) -> Form:
    """A Breezy apply page (raw answer) -> questions, from script#portal-data: the position's standard fields (`required`,
    `optional` or `hidden` each) and the questionnaire, whose n-th question of a section is the control named
    `section_<section id>_question_<n>`. The off-screen honeypot and the form token are not questions; the SMS opt-in is left out."""
    import json
    m = re.search(r"<script\b[^>]*\bid=\"portal-data\"[^>]*>(.*?)</script>", html or "", re.S)
    try:
        d = json.loads(m.group(1)).get("data") if m else None
    except (ValueError, AttributeError):
        d = None
    pos = d.get("position") if isinstance(d, dict) else None
    form = pos.get("application_form") if isinstance(pos, dict) else None
    if not isinstance(form, dict):
        raise RuntimeError("Breezy returned no application form for this job (closed or not found)")
    qs = Form(meta={"captcha": captcha_from_html(html)})
    for key, label, kind, name in _BREEZY_STANDARD:
        if form.get(key) in ("required", "optional"):
            qs.append(Question(label, form[key] == "required", kind, name, ftype=key))
    places = [str(x.get("name") or "") for x in pos.get("locations") or [] if isinstance(x, dict) and x.get("name")]
    if d.get("showPreferredLocation") and places:
        qs.append(Question("Which location are you applying for", False, "select", "cLocation", places, ftype="preferred_location"))
    for key, label in _BREEZY_FOR_A_PERSON:
        if form.get(key) == "required":
            qs.append(Question(label, True, "other", "", ftype=key))
    for s in d.get("questions") or []:
        if not isinstance(s, dict):
            continue
        for n, q in enumerate(s.get("questions") or []):
            if not isinstance(q, dict):
                continue
            typ = q.get("type")
            t = str(typ.get("id") or "text") if isinstance(typ, dict) else "text"
            kind, widget = _BREEZY_KINDS.get(t, ("other", ""))
            opts = [_strip_html(str(o.get("text", ""))) for o in q.get("options") or [] if isinstance(o, dict)] if kind == "select" else []
            qs.append(Question(_strip_html(str(q.get("text", ""))), bool(q.get("required")), kind, f"section_{s.get('_id')}_question_{n}",
                               opts, ftype=t, widget=widget))
    return qs


def parse_teamtailor(html: str) -> Form:
    """A Teamtailor `<job link>/applications/new` page -> questions (htmlform). Required is the page's asterisk and "Required" text
    (only the CV input carries the attribute); the hidden behaviour-telemetry fields are never questions, and the optional
    future-jobs and SMS consents are left out."""
    from . import htmlform
    if "id=\"job-application-form\"" not in (html or ""):
        raise RuntimeError("Teamtailor returned no application form for this job (closed or not found)")
    return Form(htmlform.read(html, htmlform.Vendor(**_TEAMTAILOR_FORM)), meta={"captcha": captcha_from_html(html)})


def parse_personio(html: str) -> Form:
    """A Personio `/job/<id>/apply` page -> questions (htmlform). Required is the page's asterisk and "(required)" text (no control
    carries the attribute). The Turnstile container next to the form is recorded as the page's CAPTCHA."""
    from . import htmlform
    if "<form" not in (html or ""):
        raise RuntimeError("Personio returned no application form for this job (closed or not found)")
    captcha = "turnstile-invisible" if _TURNSTILE_RE.search(html) else captcha_from_html(html)
    return Form(htmlform.read(html, htmlform.Vendor()), meta={"captcha": captcha})


def _path(url: str) -> str:
    try:
        return urlparse(url).path
    except ValueError:
        return ""


def _breezy_apply_url(r: Dict[str, str]) -> str:
    """`https://<board>.breezy.hr/p/<id>-<slug>/apply`, from the posting address the board's feed gives."""
    given = r["apply_url"] or r["url"]
    host, path = _host(given), re.sub(r"/apply$", "", _path(given).rstrip("/"))
    m = re.fullmatch(r"/p/(([0-9a-z]+)(-[^/]*)?)", path, re.I)
    if not re.fullmatch(r"[a-z0-9-]+\.breezy\.hr", host) or not m or (r["id"] and m.group(2).lower() != r["id"].lower()):
        return ""
    return f"https://{host}/p/{m.group(1)}/apply"


def _teamtailor_apply_url(r: Dict[str, str]) -> str:
    """`<job link>/applications/new` on a teamtailor.com career site (the address the job page itself names)."""
    given = r["apply_url"] or r["url"]
    host, path = _host(given), re.sub(r"/applications/new$", "", _path(given).rstrip("/"))
    if not re.fullmatch(r"[a-z0-9-]+\.teamtailor\.com", host) or not re.fullmatch(r"/jobs/\d+(-[^/]*)?", path):
        return ""
    return f"https://{host}{path}/applications/new"


def _personio_apply_url(r: Dict[str, str]) -> str:
    """`https://<board>.jobs.personio.de/job/<id>/apply?display=en` (the feed has no apply address; the board comes from the job's
    own posting address, so a board that only answers on jobs.personio.com is not guessed)."""
    host = _host(r["url"] or r["apply_url"])
    if not re.fullmatch(r"[a-z0-9-]+\.jobs\.personio\.de", host) or not re.fullmatch(r"\d+", r["id"]):
        return ""
    return f"https://{host}/job/{r['id']}/apply?display=en"


# --------------------------------------------------------------------- pinpoint / keka / freshteam / jobvite / jazzhr
# Read by plain GET from pages recorded on 2026-12-28 (one tenant each). Consent and terms boxes and CAPTCHA inputs are never
# questions: jobwatch never touches them and the person does (the reason each vendor is assist-only). Optional equal-opportunity
# fields are left out; a required field of a kind not seen on a real page goes to the person (kind "other").
_REACT_PROPS_RE = re.compile(r"<script\b[^>]*\bdata-component-name=\"([^\"]+)\"[^>]*\bdata-dom-id=\"([^\"]*)\"[^>]*>(.*?)</script>", re.S)
_PINPOINT_ADDRESS = (("country", "Country", True), ("addressOne", "Address Line 1", True), ("addressTwo", "Address Line 2", False),
                     ("town", "Town", True), ("postcode", "Postcode", True))
_PINPOINT_NEVER = ("application_process_information",)


def _json_at(text: str, start: int) -> Any:
    import json
    try:
        return json.JSONDecoder().raw_decode(text, start)[0]
    except ValueError:
        return None


def _positioned(html: str, qs: List[Question]) -> List[tuple]:
    return [(max(html.find('id="%s"' % q.name), 0), q) for q in qs]


def parse_pinpoint(html: str) -> Form:
    """A Pinpoint `/applications/new` page (raw answer) -> questions. Name, email, LinkedIn and the summary are server-rendered
    inputs (htmlform); phone, address, CV and the posting's questions are React fields whose props are JSON in the page. Yes/No
    questions are radios valued `true` / `false`. The required data-processing box is never a question, nor are the optional
    diversity selects. Address fields other than Line 2 and the CV are required as the rendered page showed them."""
    import json
    from . import htmlform
    if "id=\"application-form\"" not in (html or ""):
        raise RuntimeError("Pinpoint returned no application form for this job (closed or not found)")
    root = htmlform.parse(html)
    by_id = {n.get("id"): n for n in root.walk() if n.get("id")}
    found = [(p, q) for p, q in _positioned(html, htmlform.read(html, htmlform.Vendor(form_id="application-form")))
             if q.name not in _PINPOINT_NEVER]
    for m in _REACT_PROPS_RE.finditer(html):
        kind, dom_id = m.group(1), m.group(2)
        try:
            d = json.loads(m.group(3))
        except ValueError:
            continue
        at = m.start()
        if kind == "Shared::Form::Phonenumberinput":
            found.append((at, Question("Phone", bool(d.get("required")), "text", str(d.get("id") or d.get("name") or ""), ftype="phone")))
        elif kind == "Shared::Form::Address":
            names, words = d.get("fieldNames") or {}, d.get("translations") or {}
            countries = [str(o.get("label", "")) for o in d.get("countryOptions") or [] if isinstance(o, dict)]
            for key, label, req in _PINPOINT_ADDRESS:
                if names.get(key):
                    found.append((at, Question(str(words.get(key) or label), req, "select" if key == "country" else "text",
                                               str(names[key]), countries if key == "country" else [], ftype=key)))
        elif kind == "Shared::Form::Filefield":
            box = by_id.get(dom_id)
            col = box.parent if box is not None else None
            req = col is not None and any("external-form__label--required" in n.get("class").split() for n in col.walk())
            label = re.sub(r"^Attach\s+", "", str(d.get("labelText") or "Resume / CV"))
            found.append((at, Question(label, req, "file", str(d.get("name") or ""), ftype="file")))
        elif isinstance(d.get("questionDetails"), dict):
            q = d["questionDetails"]
            title, req, idx = _strip_html(str(q.get("title") or "")), bool(q.get("required")), q.get("index")
            if kind == "Shared::Form::Questions::Boolean" and isinstance(idx, int):
                name = f"application_form[application][answers_attributes][{idx}][boolean_answer]"
                found.append((at, Question(title, req, "select", name, ["true", "false"], ftype="boolean", widget="radio")))
            elif kind == "Shared::Form::Questions::Longtext" and d.get("id"):
                found.append((at, Question(title, req, "textarea", str(d["id"]), ftype="long_text")))
            elif req:
                found.append((at, Question(title, True, "other", "", ftype=str(q.get("questionType") or kind))))
        elif d.get("required") and kind.startswith("External::Jobs::Equalitymonitoring"):
            found.append((at, Question(str(d.get("id") or "Diversity question"), True, "other", "", ftype="equality_monitoring")))
    return Form([q for _, q in sorted(found, key=lambda x: x[0])], meta={"captcha": captcha_from_html(html)})


_KEKA_NEVER = ("captcha", "termsCheckbox", "candidateConsent", "workExperience.months", "skills")
_KEKA_CONTROL = {"phone": "mobilePhone.number"}
_KEKA_FOR_A_PERSON = ("educationDetails", "skills")


def parse_keka(html: str, fields: Any) -> Form:
    """A Keka `/careers/applyjob/<id>` page plus its `/careers/<id>/2/applicationform` field list -> questions. The list gives the
    order, labels and required flags; the page gives the controls. Required is either source (the page and the list were seen to
    differ). The resume upload is the first file input; the image CAPTCHA, the terms and the data-processing boxes are never
    questions; education rows and the skills tag box are sub-forms a person fills when required. The months half of Experience
    starts at 0, so it is left as the page shows it."""
    from . import htmlform
    if "id=\"jobApplicationForm\"" not in (html or ""):
        raise RuntimeError("Keka returned no application form for this job (closed or not found)")
    if not isinstance(fields, list):
        raise RuntimeError("Keka returned no field list for this job (closed or not found)")
    page = {q.name: q for q in htmlform.read(html, htmlform.Vendor(form_id="jobApplicationForm", hidden_classes=("d-none",)))
            if q.name and q.name not in _KEKA_NEVER}
    qs = Form(meta={"captcha": captcha_from_html(html)})
    used: set = set()
    for f in fields:
        if not isinstance(f, dict):
            continue
        ident, label, req = str(f.get("identifier") or ""), str(f.get("fieldName") or "").strip(), bool(f.get("required"))
        if ident == "resume":
            if "id=\"resume-upload\"" in html:
                qs.append(Question(label or "Resume", req, "file", "resume-upload", ftype="resume"))
            elif req:
                qs.append(Question(label or "Resume", True, "other", "", ftype="resume"))
            continue
        q = None if ident in _KEKA_FOR_A_PERSON else page.get(_KEKA_CONTROL.get(ident, ident))
        if q is None:
            if req:
                qs.append(Question(label or ident, True, "other", "", ftype=ident))
            continue
        used.add(q.name)
        qs.append(Question(label or q.label, req or q.required, q.kind, q.name, q.options, ftype=ident, widget=q.widget, hints=q.hints))
    for name, q in page.items():
        if name not in used and q.required:
            qs.append(q)
    return qs


_FRESHTEAM_TEXT = ("first_name", "middle_name", "last_name", "email", "mobile", "phone")


def parse_freshteam(html: str) -> Form:
    """A Freshteam posting page -> questions, from the field list Freshteam embeds in the submit button's onclick
    (`validateform(event, [...])`; required = `field_options.required_in_external_form`). Standard text fields are found by their
    `applicant[lead_attributes[...]]` name; the resume upload comes first and is required when the hidden `#required_resume` says
    so. Employer and education rows (added by a click) and fields whose controls were never seen go to the person when required."""
    m = re.search(r"onclick=\"return validateform\(event,\s*([^\"]*)\"", html or "")
    defs = _json_at(unescape(m.group(1)), 0) if m else None
    if "id=\"applicant-form\"" not in (html or "") or not isinstance(defs, list):
        raise RuntimeError("Freshteam returned no application form for this job (closed or not found)")
    qs = Form(meta={"captcha": captcha_from_html(html)})
    if "id=\"uploadFile\"" in html:
        req = bool(re.search(r"<input\b(?=[^>]*\bid=\"required_resume\")(?=[^>]*\bvalue=\"true\")[^>]*>", html))
        qs.append(Question("Resume", req, "file", "uploadFile", ftype="resume"))
    sections = {x.get("id"): str(x.get("label") or "").strip() for x in defs if isinstance(x, dict) and x.get("field_type") == 21}
    for f in sorted((x for x in defs if isinstance(x, dict)), key=lambda x: x.get("position") or 0):
        if f.get("deleted") or f.get("internal") or f.get("external_field") is False or f.get("field_type") == 21:
            continue
        name, label = str(f.get("name") or ""), str(f.get("label") or "").strip()
        if sections.get(f.get("parent_id")):
            label = f"{sections[f['parent_id']]}: {label}"
        req = bool((f.get("field_options") or {}).get("required_in_external_form"))
        control = f"applicant[lead_attributes[{name}]]" if name in _FRESHTEAM_TEXT else \
            "applicant[lead_attributes][profile_links][][url]" if name == "profile_links" else ""
        if control and f.get("column_name", "default") == "default" and re.search(r"name=[\"']%s[\"']" % re.escape(control), html):
            qs.append(Question(label or name, req, "text", control, ftype=name))
        elif req:
            qs.append(Question(label or name, True, "other", "", ftype=name))
    return qs


_JOBVITE_TEXT = ("Name", "Email", "Phone", "Text")


def parse_jobvite(html: str) -> Form:
    """A Jobvite `/job/<id>/apply` page -> the questions of its first step, from `preloadedData.applyFields` (the page renders them
    with AngularJS: text and selects are named `input-<viewFieldEId>`, a radio group `<viewFieldEId>` valued by each option's key).
    The resume goes into the page's first hidden file input (`#file-input-0`). Later steps (a pre-screening question, voluntary
    self-identification) are reached with Next and are left to the person."""
    m = re.search(r"constant\(\s*'preloadedData'\s*,\s*\{\s*applyFields\s*:\s*", html or "")
    fields = _json_at(html, m.end()) if m else None
    if not isinstance(fields, list):
        raise RuntimeError("Jobvite returned no application form for this job (closed or not found)")
    qs = Form(meta={"captcha": captcha_from_html(html)})
    if "jv-add-attachment" in html:
        qs.append(Question("Resume", True, "file", "file-input-0", ftype="resume"))
    for f in fields:
        if not isinstance(f, dict) or not f.get("viewFieldEId"):
            continue
        t, eid, label, req = str(f.get("fieldType") or ""), str(f["viewFieldEId"]), _strip_html(str(f.get("name") or "")), bool(f.get("required"))
        values = [v for v in f.get("values") or [] if isinstance(v, dict)]
        if t in _JOBVITE_TEXT:
            qs.append(Question(label, req, "text", f"input-{eid}", ftype=t, hints={"autocomplete": str(f["autoComplete"])}
                               if f.get("autoComplete") else {}))
        elif t == "Radio" and values and not f.get("multiSelect"):
            qs.append(Question(label, req, "select", eid, [str(v.get("key", "")) for v in values], ftype=t, widget="radio"))
        elif t == "DropDown" and values and not f.get("multiSelect"):
            qs.append(Question(label, req, "select", f"input-{eid}", [str(v.get("value", "")) for v in values], ftype=t))
        elif req:
            qs.append(Question(label, True, "other", "", ftype=t))
    return qs


_JAZZHR_FORM = dict(form_id="form_submit_new_resume", no_choice=r"resumator_no_selection",
                    drop_optional=r"^resumator-(resumetext|xml)-value$")
_JAZZHR_BOX_RE = re.compile(r"^resumator-checkbox-(\d+)-\d+$")


def parse_jazzhr(html: str) -> Form:
    """A JazzHR posting page (the form is on it) -> questions (htmlform). Required is the label's asterisk only (no control
    carries the attribute). A question answered with a row of checkboxes (their choice is copied into a hidden field by the page's
    script) goes to the person; the "-- No answer --" entry is never an option; the paste-a-resume box is left out."""
    from . import htmlform
    if "id=\"form_submit_new_resume\"" not in (html or ""):
        raise RuntimeError("JazzHR returned no application form for this job (closed or not found)")
    root = htmlform.parse(html)
    labels = {n.get("for"): htmlform.label_text(n) for n in root.walk() if n.tag == "label" and n.get("for")}
    qs = Form(meta={"captcha": captcha_from_html(html)})
    boxed: set = set()
    for q in htmlform.read(html, htmlform.Vendor(**_JAZZHR_FORM)):
        m = _JAZZHR_BOX_RE.match(q.name)
        if not m:
            qs.append(q)
        elif m.group(1) not in boxed:
            boxed.add(m.group(1))
            label, marked = labels.get(f"resumator-questionnaire-q{m.group(1)}", ("", False))
            qs.append(Question(label or q.label, marked, "other", f"resumator-questionnaire-q{m.group(1)}", ftype="checkboxes"))
    return qs


def _pinpoint_apply_url(r: Dict[str, str]) -> str:
    """`https://<board>.pinpointhq.com/en/postings/<uuid>/applications/new` (the posting's own "Apply Now" address)."""
    given = r["apply_url"] or r["url"]
    m = re.fullmatch(r"(?:/[a-z]{2}(?:-[A-Za-z]{2})?)?/postings/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})"
                     r"(?:/applications/new)?/?", _path(given), re.I)
    host = _host(given)
    if not re.fullmatch(r"[a-z0-9-]+\.pinpointhq\.com", host) or not m or (r["id"] and r["id"].lower() != m.group(1).lower()):
        return ""
    return f"https://{host}/en/postings/{m.group(1).lower()}/applications/new"


def _keka_host_id(r: Dict[str, str]) -> tuple:
    given = r["url"] or r["apply_url"]
    m = re.fullmatch(r"/careers/(?:jobdetails|applyjob)/(\d+)/?", _path(given))
    host = _host(given)
    if not re.fullmatch(r"[a-z0-9-]+\.keka\.com", host) or not m or (r["id"] and r["id"] != m.group(1)):
        return "", ""
    return host, m.group(1)


def _keka_apply_url(r: Dict[str, str]) -> str:
    """`https://<tenant>.keka.com/careers/applyjob/<id>` (where the posting's Apply button goes)."""
    host, jid = _keka_host_id(r)
    return f"https://{host}/careers/applyjob/{jid}" if host else ""


def _freshteam_apply_url(r: Dict[str, str]) -> str:
    """The posting page `https://<site>.freshteam.com/jobs/<id>/<slug>` with `#applicant-form`, which makes the page show its form."""
    given = r["apply_url"] or r["url"]
    m = re.fullmatch(r"/jobs/([A-Za-z0-9]+)(/[^/]+)?/?", _path(given))
    host = _host(given)
    if not re.fullmatch(r"[a-z0-9-]+\.freshteam\.com", host) or not m or (r["id"] and r["id"] != m.group(1)):
        return ""
    return f"https://{host}/jobs/{m.group(1)}{m.group(2) or ''}#applicant-form"


def _jobvite_apply_url(r: Dict[str, str]) -> str:
    """`https://jobs.jobvite.com/<company>/job/<id>/apply` (the posting's Apply link)."""
    given = r["apply_url"] or r["url"]
    m = re.fullmatch(r"/([\w-]+)/job/([A-Za-z0-9]+)(?:/apply)?/?", _path(given))
    if _host(given) != "jobs.jobvite.com" or not m or (r["id"] and r["id"] != m.group(2)):
        return ""
    return f"https://jobs.jobvite.com/{m.group(1)}/job/{m.group(2)}/apply"


def _jazzhr_apply_url(r: Dict[str, str]) -> str:
    """The posting page `https://<board>.applytojob.com/apply/<id>/<slug>` (the form is on it)."""
    given = r["apply_url"] or r["url"]
    m = re.fullmatch(r"/apply/([A-Za-z0-9]{6,})/([^/]+)/?", _path(given))
    host = _host(given)
    if not re.fullmatch(r"[a-z0-9-]+\.applytojob\.com", host) or not m or (r["id"] and r["id"] != m.group(1)):
        return ""
    return f"https://{host}/apply/{m.group(1)}/{m.group(2)}"


_VENDOR_APPLY_URL = {"breezy": _breezy_apply_url, "teamtailor": _teamtailor_apply_url, "personio": _personio_apply_url,
                     "pinpoint": _pinpoint_apply_url, "keka": _keka_apply_url, "freshteam": _freshteam_apply_url,
                     "jobvite": _jobvite_apply_url, "jazzhr": _jazzhr_apply_url}
_VENDOR_PARSERS = {"breezy": parse_breezy, "teamtailor": parse_teamtailor, "personio": parse_personio, "pinpoint": parse_pinpoint,
                   "keka": parse_keka, "freshteam": parse_freshteam, "jobvite": parse_jobvite, "jazzhr": parse_jazzhr}


def _read_vendor_page(job: Any) -> Form:
    src = job_ref(job)["source"]
    url = apply_url(job)
    if not url:
        raise RuntimeError(_NO_APPLY_URL[src])
    if src == "keka":
        host, jid = _keka_host_id(job_ref(job))
        return parse_keka(net.http_get(url), net.get_json(f"https://{host}/careers/{jid}/2/applicationform"))
    return _VENDOR_PARSERS[src](net.http_get(url.split("#")[0]))
