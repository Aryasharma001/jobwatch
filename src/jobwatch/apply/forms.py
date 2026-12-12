"""Read an application form's questions from the ATS' public, read-only JSON (Greenhouse job-board API, Ashby job-posting API).

Nothing here submits anything. The parsers (`parse_greenhouse`, `parse_ashby`) take the already-fetched JSON so they can be tested
offline against recorded fixtures.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List
from urllib.parse import quote

from .. import net

QUESTION_KINDS = ("text", "textarea", "select", "multiselect", "bool", "checkbox", "file", "other")
APPLY_SOURCES = ("greenhouse", "ashby")


@dataclass
class Question:
    label: str
    required: bool
    kind: str                       # one of QUESTION_KINDS
    name: str = ""                  # DOM id / field path used to find the control on the page
    options: List[str] = field(default_factory=list)
    ftype: str = ""                 # the ATS' own field type (informational)

    def asdict(self) -> Dict[str, Any]:
        return asdict(self)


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


def apply_url(job: Any) -> str:
    """The canonical application page for a Greenhouse/Ashby job ('' for other sources)."""
    r = job_ref(job)
    if r["source"] == "greenhouse":
        return f"https://job-boards.greenhouse.io/{r['token']}/jobs/{r['id']}"
    if r["source"] == "ashby":
        return f"https://jobs.ashbyhq.com/{r['token']}/{r['id']}/application"
    return ""


def parse_greenhouse(d: Dict[str, Any]) -> List[Question]:
    """Greenhouse `jobs/{id}?questions=true` -> questions. Hidden fields are dropped; optional voluntary (compliance/EEO) questions
    are left out because leaving them blank is valid and every extra field is one more thing that can fail."""
    qs: List[Question] = []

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


def parse_ashby(d: Dict[str, Any]) -> List[Question]:
    jp = ((d or {}).get("data") or {}).get("jobPosting")
    if not jp:
        raise RuntimeError("Ashby returned no form for this job (closed or not found)")
    qs: List[Question] = []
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


def read_form(job: Any) -> List[Question]:
    r = job_ref(job)
    if r["source"] == "greenhouse":
        d = net.get_json(f"https://boards-api.greenhouse.io/v1/boards/{quote(r['token'])}/jobs/{quote(r['id'])}?questions=true")
        return parse_greenhouse(d)  # type: ignore[arg-type]
    if r["source"] == "ashby":
        d = net.post_json(ASHBY_ENDPOINT, {"operationName": "ApiJobPosting", "variables": {"o": r["token"], "i": r["id"]},
                                           "query": ASHBY_QUERY})
        return parse_ashby(d)  # type: ignore[arg-type]
    raise ValueError(f"auto-apply supports {', '.join(APPLY_SOURCES)}, not {r['source'] or 'this source'}")
