"""Setup (/setup): one page, top to bottom. Your browser (checked, with a Fix button), your resume (read for the facts below),
what you look for (roles, 3-8 stack words, years, places) and the facts forms ask that jobwatch never guesses. Each field shows
how to write it. Auto mode stays off until every part is filled."""
from __future__ import annotations

from dataclasses import dataclass, field as dc_field
from typing import Any, Dict, Mapping, Optional, Sequence, Tuple

from ..ui.components import (Choice, button, check, choices, csrf, field, fieldset, form_actions, hidden, notice, page_head,
                             section)
from ..ui.context import Ctx
from ..ui.html import Markup, el, join
from ..ui.shell import document
from ._profile_fields import FAMILY_LABELS

YES_NO = (Choice("yes", "Yes"), Choice("no", "No"))
BROWSER_TEXT = {"ok": "Your browser is ready: jobwatch can fill forms on this computer.",
                "playwright": "jobwatch needs Playwright to fill forms on this computer. Fix says what it would install first.",
                "browser": "Playwright is installed but no Chrome was found. Install Chrome yourself, or press Fix to see "
                           "what jobwatch would install instead."}


@dataclass(frozen=True)
class SetupVM:
    new: bool = True
    browser: str = "ok"
    fix: Optional[Mapping[str, Any]] = None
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
             browser: str, fix: Optional[Mapping[str, Any]], missing: Sequence[str]) -> SetupVM:
    a = dict(answers or {})
    values: Dict[str, Any] = {
        "current_title": getattr(profile, "current_title", "") if exists else "", "stack_words": ", ".join(stack),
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
    return SetupVM(new=not exists, browser=browser, fix=fix, missing=tuple(missing), values=values,
                   families=tuple(getattr(profile, "families", None) or ()) if exists else (), resume_found=found,
                   from_resume=tuple(filled))


def _browser(ctx: Ctx, vm: SetupVM) -> Markup:
    fix = vm.fix or {}
    lines = [el("p", BROWSER_TEXT.get(vm.browser, BROWSER_TEXT["playwright"]))]
    commands = el("ul", [el("li", el("code", c)) for c in fix.get("commands") or ()], class_="setup__commands")
    acts = [button("Check again", type_="submit", name="action", value="check")]
    if fix.get("running"):
        lines += [el("p", "Installing, step %d of %d: %s (started %s). This takes a few minutes; press Check again when it is "
                          "done." % (fix.get("step", 1), fix.get("total", 1), fix.get("label", ""), fix.get("started", "")),
                     class_="note"), commands]
    elif fix.get("asked") and vm.browser != "ok":
        lines += [el("p", el("strong", fix.get("question", "")), " jobwatch will run:"), commands]
        acts = [button("Install", kind="primary", type_="submit", name="action", value="fix"), hidden("confirm", "yes"),
                join([hidden("cmd", c) for c in fix.get("commands") or ()]),
                button("Cancel", type_="submit", name="action", value="cancel")]
    elif fix.get("ok") is True:
        lines.append(notice(Markup("The install finished. ") + (str(fix.get("text") or "") or "Press Check again."), "ok"))
    elif fix.get("ok") is False:
        lines += [notice(Markup("The install did not finish: ") + str(fix.get("text") or "no message") + ".", "warn"),
                  el("p", "You can run the same yourself in a terminal:", class_="note"), commands]
    if vm.browser != "ok" and not fix.get("running") and not fix.get("asked"):
        acts.insert(0, button("Fix", kind="primary", type_="submit", name="action", value="ask"))
    form = el("form", csrf(ctx), form_actions(*acts), method="post", action="/setup/browser", class_="inline-form")
    return section("1. Your browser", join(lines), form, id="browser")


def _resume(ctx: Ctx, vm: SetupVM) -> Markup:
    state = ("Your resume is saved: %s" % vm.values.get("resume_path")) if vm.resume_found else "No resume yet."
    form = el("form", csrf(ctx),
              el("input", type="file", name="resume_file", accept=".pdf,.docx,.doc,.rtf,.txt,.odt", class_="control",
                 data_upload="resume", aria_label="Your resume file"),
              hidden("resume_b64", ""), hidden("resume_name", ""),
              field("resume_path", "Or the path to the file on this computer", vm.values.get("resume_path", ""),
                    placeholder=r"C:\Users\you\Documents\resume.pdf", hint="PDF or Word, under 700 KB when you upload it."),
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
                    field("current_title", "Your current title", v.get("current_title"), placeholder="Software Engineer"),
                    field("stack_words", "Your stack: 3 to 8 words", v.get("stack_words"), placeholder="Go, Postgres, Kafka",
                          hint="Auto applies only to jobs that name at least one of these."),
                    field("yoe", "Years of experience", v.get("yoe"), kind="number", placeholder="4", step="0.5", min="0",
                          max="60"),
                    field("locations", "Where you want to work", v.get("locations"), placeholder="Bengaluru, Pune",
                          hint="Cities or countries, separated by commas."),
                    check("allow_remote", "Remote jobs too", bool(v.get("allow_remote"))),
                    id="looking")


def _facts(vm: SetupVM) -> Markup:
    v = vm.values

    def yn(key: str, label: str) -> Markup:
        return choices(label, key, YES_NO, v.get(key) or None)
    return fieldset("4. What forms ask",
                    field("first_name", "First name", v.get("first_name"), placeholder="Test", autocomplete="given-name"),
                    field("last_name", "Last name", v.get("last_name"), placeholder="User", autocomplete="family-name"),
                    field("email", "Email", v.get("email"), kind="email", placeholder="test@example.com", autocomplete="email"),
                    field("phone", "Phone", v.get("phone"), kind="tel", placeholder="+91 98765 43210", autocomplete="tel"),
                    yn("authorized_to_work", "Authorised to work in the country of the job"),
                    yn("needs_sponsorship", "Needs visa sponsorship"),
                    field("notice_days", "Notice period", v.get("notice_days"), placeholder="60 days",
                          hint="60 days, 8 weeks, 2 months or immediate."),
                    field("current_ctc", "Current CTC", v.get("current_ctc"), placeholder="18 LPA",
                          hint="Your yearly package: 18 LPA or 1800000."),
                    field("expected_ctc", "Expected CTC", v.get("expected_ctc"), placeholder="24 LPA"),
                    yn("willing_to_relocate", "Willing to relocate"),
                    field("available_from", "Earliest start date", v.get("available_from"), kind="date",
                          hint="For example 2027-02-01."),
                    yn("willing_onsite", "Willing to work on-site"),
                    lede="jobwatch never guesses these. An empty one waits for you instead.", id="facts")


def render(ctx: Ctx, vm: SetupVM) -> Markup:
    lede = ("Four parts, once. jobwatch starts in Review mode: it fills each form and you press Submit."
            if vm.new else "Change anything here; it applies from the next form.")
    head = page_head("Setup", lede=lede)
    status = (notice(Markup("Auto mode stays off until these are filled: ") + ", ".join(vm.missing) + ".", "info")
              if vm.missing and not vm.new else None)
    filled = (notice(Markup("Filled in from your resume: ") + ", ".join(k.replace("_", " ") for k in vm.from_resume) +
                     ". Check them, then save.", "ok") if vm.from_resume else None)
    form = el("form", csrf(ctx), hidden("resume_path", vm.values.get("resume_path", "")), _looking(vm), _facts(vm),
              form_actions(button("Save and start" if vm.new else "Save", kind="primary", type_="submit")),
              method="post", action="/setup", class_="setup__form")
    return document(ctx, "Setup", join([head, status, _browser(ctx, vm), _resume(ctx, vm), filled, form]),
                    active="/settings", heading=False)
