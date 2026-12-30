"""Setup (/setup): one page, top to bottom. 1. The jobwatch extension for Chrome (optional: the install steps and one-click
Connect), 2. your resume (read for the facts below), 3. what you look for (roles, 3-8 core stack words, every skill, years,
places) and 4. the facts forms ask that jobwatch never guesses. Each field shows how to write it."""
from __future__ import annotations

from dataclasses import dataclass, field as dc_field
from typing import Any, Dict, Mapping, Optional, Sequence, Tuple

from ..ui.components import (Choice, button, check, choices, csrf, field, fieldset, form_actions, hidden, notice, page_head,
                             section)
from ..ui.context import Ctx
from ..ui.html import Markup, el, join
from ..ui.shell import document
from . import _ext
from ._profile_fields import FAMILY_LABELS

YES_NO = (Choice("yes", "Yes"), Choice("no", "No"))


@dataclass(frozen=True)
class SetupVM:
    new: bool = True
    extension: _ext.ExtensionVM = _ext.ExtensionVM()
    missing: Tuple[str, ...] = ()
    values: Dict[str, Any] = dc_field(default_factory=dict)     # field name -> value shown
    families: Tuple[str, ...] = ()
    resume_found: bool = False
    from_resume: Tuple[str, ...] = ()                            # the fields the last resume read filled in


def _text(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v)


def _yes_no(v: Any) -> str:
    return "" if v is None else ("yes" if v else "no")


def setup_vm(profile: Any, answers: Mapping[str, Any], stack: Sequence[str], prefill: Mapping[str, Any], exists: bool,
             missing: Sequence[str], skills: Sequence[str] = (), extension: Optional[_ext.ExtensionVM] = None) -> SetupVM:
    a = dict(answers or {})
    values: Dict[str, Any] = {
        "current_title": getattr(profile, "current_title", "") if exists else "", "stack_words": ", ".join(stack),
        "skills": ", ".join(skills),
        "yoe": _text(getattr(profile, "yoe", "")) if exists else "",
        "locations": ", ".join(getattr(profile, "locations", None) or []) if exists else "",
        "allow_remote": bool(getattr(profile, "allow_remote", False)) if exists else True,
        "resume_path": a.get("resume_path") or ""}
    for k in ("first_name", "last_name", "email", "phone", "notice_days", "current_ctc", "expected_ctc", "available_from"):
        values[k] = _text(a.get(k))
    for k in ("authorized_to_work", "needs_sponsorship", "willing_to_relocate", "willing_onsite"):
        values[k] = _yes_no(a.get(k))
    filled = []
    for k, v in (prefill or {}).items():
        if k in values and not values.get(k) and v not in (None, ""):
            values[k] = _text(v)
            filled.append(k)
    found = bool(a.get("resume_path"))
    try:
        import os
        found = found and os.path.isfile(os.path.expanduser(str(a.get("resume_path"))))
    except (OSError, ValueError):
        found = False
    return SetupVM(new=not exists, extension=extension or _ext.ExtensionVM(), missing=tuple(missing), values=values,
                   families=tuple(getattr(profile, "families", None) or ()) if exists else (), resume_found=found,
                   from_resume=tuple(filled))


def _extension(ctx: Ctx, vm: SetupVM) -> Markup:
    ext = vm.extension
    state = (el("p", "The extension is connected. Assisted apply opens each application in a new tab next to jobwatch and types "
                     "your details in; you press Submit.", class_="note") if ext.paired else
             el("p", "Without it, Assisted apply opens the posting in a new tab and shows your answers here to copy.",
                class_="note"))
    return section("1. Add the jobwatch extension to Chrome (optional)", state, _ext.port_line(ext.port_note),
                   _ext.install_steps(), _ext.code_box(ext),
                   _ext.connect_form(ctx, ext, "/setup#extension"), id="extension",
                   lede="It types your details into application forms in your own Chrome, in a new tab next to jobwatch. It "
                        "never presses Submit.")


def _resume(ctx: Ctx, vm: SetupVM) -> Markup:
    state = ("Your resume is saved: %s" % vm.values.get("resume_path")) if vm.resume_found else "No resume yet."
    form = el("form", csrf(ctx),
              el("input", type="file", name="resume_file", accept=".pdf,.docx,.doc,.rtf,.txt,.odt", class_="control",
                 data_upload="resume", aria_label="Your resume file"),
              hidden("resume_b64", ""), hidden("resume_name", ""),
              field("resume_path", "Or the path to the file on this computer", vm.values.get("resume_path", ""),
                    placeholder=r"e.g. C:\Users\you\Documents\resume.pdf", hint="PDF or Word, under 700 KB when you upload it."),
              form_actions(button("Read my resume", kind="primary", type_="submit")),
              method="post", action="/setup/resume", class_="setup__form")
    return section("2. Your resume", el("p", state, class_="note"), form, id="resume",
                   lede="jobwatch reads it on this computer and fills in what it can below; you check each field.")


def _looking(vm: SetupVM) -> Markup:
    v = vm.values
    roles = choices("Roles you want", "families", [Choice(k, label) for k, label in FAMILY_LABELS.items()], list(vm.families),
                    kind="checkbox")
    return fieldset("3. What you look for",
                    roles,
                    field("current_title", "Your current title", v.get("current_title"), placeholder="e.g. Software Engineer"),
                    field("stack_words", "Your core stack: 3 to 8 words", v.get("stack_words"),
                          placeholder="e.g. Go, Postgres, Kafka",
                          hint="The skills you want most. Jobs that name them rank higher."),
                    field("skills", "All your skills", v.get("skills"), kind="textarea", rows=3,
                          placeholder="e.g. Go, Postgres, Kafka, Docker, gRPC, Redis",
                          hint="Every skill your resume lists, separated by commas. Jobs that name more of them rank higher."),
                    field("yoe", "Years of experience", v.get("yoe"), kind="number", placeholder="e.g. 4", step="0.5", min="0",
                          max="60"),
                    field("locations", "Where you want to work", v.get("locations"), placeholder="e.g. Bengaluru, Pune",
                          hint="Cities or countries, separated by commas."),
                    check("allow_remote", "Remote jobs too", bool(v.get("allow_remote"))),
                    id="looking")


def _facts(vm: SetupVM) -> Markup:
    v = vm.values

    def yn(key: str, label: str) -> Markup:
        return choices(label, key, YES_NO, v.get(key) or None)
    return fieldset("4. What forms ask",
                    field("first_name", "First name", v.get("first_name"), placeholder="As on your resume",
                          autocomplete="given-name"),
                    field("last_name", "Last name", v.get("last_name"), placeholder="As on your resume",
                          autocomplete="family-name"),
                    field("email", "Email", v.get("email"), kind="email", placeholder="e.g. you@example.com",
                          autocomplete="email"),
                    field("phone", "Phone", v.get("phone"), kind="tel", placeholder="e.g. +1 555 0100",
                          hint="With the country code.", autocomplete="tel"),
                    yn("authorized_to_work", "Authorised to work in the country of the job"),
                    yn("needs_sponsorship", "Needs visa sponsorship"),
                    field("notice_days", "Notice period", v.get("notice_days"), placeholder="e.g. 30 days",
                          hint="60 days, 8 weeks, 2 months or immediate."),
                    field("current_ctc", "Current CTC", v.get("current_ctc"), placeholder="e.g. 18 LPA",
                          hint="Your yearly package: 18 LPA or 1800000."),
                    field("expected_ctc", "Expected CTC", v.get("expected_ctc"), placeholder="e.g. 24 LPA"),
                    yn("willing_to_relocate", "Willing to relocate"),
                    field("available_from", "Earliest start date", v.get("available_from"), kind="date",
                          hint="For example 2027-02-01."),
                    yn("willing_onsite", "Willing to work on-site"),
                    lede="jobwatch never guesses these. An empty one waits for you instead.", id="facts")


def render(ctx: Ctx, vm: SetupVM) -> Markup:
    lede = ("Four parts, once. Then jobwatch searches the whole market and ranks every job for you; Assisted apply types your "
            "details into the forms and you press Submit." if vm.new else "Change anything here; it applies from the next form.")
    head = page_head("Setup", lede=lede)
    status = (notice(Markup("Still to fill: ") + ", ".join(vm.missing) + ". Until then, those questions wait for you in each "
                                                                         "form.", "info")
              if vm.missing and not vm.new else None)
    filled = (notice(Markup("Filled in from your resume: ") + ", ".join(k.replace("_", " ") for k in vm.from_resume) +
                     ". Check them, then save.", "ok") if vm.from_resume else None)
    form = el("form", csrf(ctx), hidden("resume_path", vm.values.get("resume_path", "")), _looking(vm), _facts(vm),
              form_actions(button("Save and start" if vm.new else "Save", kind="primary", type_="submit")),
              method="post", action="/setup", class_="setup__form")
    return document(ctx, "Setup", join([head, status, _extension(ctx, vm), _resume(ctx, vm), filled, form]),
                    active="/settings", heading=False)
