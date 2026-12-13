"""Shared form pieces for onboarding, the profile page and the start page: profile fieldsets, the answers bank, the Auto mode
choice and the domain (industry) tools.

Pure: view-models in, Markup out. Field names are the legacy ones; routes/profile.save_profile_form reads them.
Hooks: input[data-check-path] + [data-check-path-status] (resume path check, forms.js); the domain add, re-detect, remove and
mode forms are form[data-enhance] (in-place submit, plain POST without JS).
"""
from __future__ import annotations

from dataclasses import dataclass, field as dc_field
from typing import Any, Mapping, Optional, Sequence, Tuple

from ...models import FAMILIES, MAX_APPLY_PER_DAY
from ..ui.components import (Choice, button, check, choices, csrf, domain_chips, empty, field, fieldset, form_actions, hidden,
                             path_check, post_form)
from ..ui.context import Ctx
from ..ui.html import Markup, el, join

FAMILY_LABELS = {"backend": "Backend", "fullstack": "Full stack", "frontend": "Frontend", "fde": "Forward deployed / solutions engineer",
                 "ml": "Machine learning / AI", "data": "Data engineering", "devops": "DevOps / SRE / platform",
                 "mobile": "Mobile", "security": "Security", "qa": "QA / SDET", "embedded": "Embedded / systems",
                 "generic": "Generalist software engineer"}

# (key, label, placeholder): strings saved into the answers bank as ans_<key>.
ANSWER_TEXT: Sequence[Tuple[str, str, str]] = (
    ("first_name", "First name", ""), ("last_name", "Last name", ""), ("email", "Email", "you@example.com"),
    ("phone", "Phone (with country code)", "+91 98765 43210"), ("linkedin", "LinkedIn URL", ""),
    ("github", "GitHub URL (optional)", ""), ("website", "Portfolio or website (optional)", ""),
    ("city", "Current city", ""), ("country", "Country", ""), ("current_company", "Current company", ""),
    ("notice_days", "Notice period in days", "30"), ("current_ctc", "Current CTC, as you want it written", ""),
    ("expected_ctc", "Expected CTC", ""), ("how_heard", "How did you hear about us?", "Company website"),
    ("university", "University or college", ""), ("graduation_year", "Graduation year", ""),
    ("degree", "Degree", "B.Tech Computer Science"))
ANSWER_BOOL: Sequence[Tuple[str, str]] = (
    ("authorized_to_work", "Legally authorized to work in the country of the jobs you apply to?"),
    ("needs_sponsorship", "Need visa sponsorship?"), ("willing_to_relocate", "Willing to relocate?"),
    ("willing_onsite", "Willing to work from the office or hybrid?"),
    ("worked_here_before", "Answer Yes to 'have you worked here before?' questions"),
    ("adult", "Over 18?"))
ESSENTIAL_KEYS = ("first_name", "last_name", "email", "phone", "city", "country", "notice_days", "expected_ctc")
AUTOCOMPLETE = {"first_name": "given-name", "last_name": "family-name", "email": "email", "phone": "tel", "city": "address-level2",
                "country": "country-name"}
BOOL_CHOICES = (("", "not answered (ask me)"), ("yes", "Yes"), ("no", "No"))

MODES = ("off", "review", "auto")
MODE_CHOICES = (
    Choice("off", "Off", "jobwatch only alerts you. You apply yourself, with Assisted apply if you like."),
    Choice("review", "Review", "jobwatch fills the form in your browser and stops. You read it and click Submit."),
    Choice("auto", "Auto", "jobwatch fills and submits when every required question is answered, never on a CAPTCHA, "
                           "and runs several applications at once."))
DOMAIN_MODES = (
    Choice("prefer", "Prefer", "Jobs from your industries rank higher. Nothing is ever hidden or demoted."),
    Choice("focus", "Focus", "A strong fit from a different industry is shown as a stretch. Jobs with no clear industry are not affected."),
    Choice("off", "Off", "Industry plays no part in matching."))
RESUME_NOTE = "jobwatch only checks that the file exists. It is uploaded only to forms you apply to."


def _num_text(v: Any) -> str:
    try:
        return "%g" % float(v)
    except (TypeError, ValueError):
        return ""


def _joined(values: Any) -> str:
    return ", ".join(str(v) for v in (values or []))


# ------------------------------------------------------------------------------------------------- view-models
@dataclass(frozen=True)
class ProfileForm:
    current_title: str = ""
    yoe: str = "2"
    past_employers: str = ""
    families: Tuple[str, ...] = ()
    locations: str = ""
    allow_remote: bool = True
    allow_intern: bool = False
    exclude_words: str = ""
    mode: str = "off"
    max_apply_per_day: int = 10


@dataclass(frozen=True)
class AnswersForm:
    text: Mapping[str, str] = dc_field(default_factory=dict)
    bools: Mapping[str, str] = dc_field(default_factory=dict)     # key -> "yes" | "no" | ""
    resume_path: str = ""
    resume_state: str = "empty"                                    # ok | missing | empty (checked by the route)
    cover_letter_path: str = ""
    consent: bool = False


@dataclass(frozen=True)
class DomainsForm:
    selected: Tuple[str, ...]
    labels: Tuple[Tuple[str, str], ...]                           # the whole taxonomy, in order
    mode: str = "prefer"
    auto: bool = True
    next_url: str = "/profile#background"


def profile_form(profile: Any, mode: str) -> ProfileForm:
    """Build the form view-model from an engine Profile (attributes only, nothing is loaded here)."""
    g = lambda k, d=None: getattr(profile, k, d)   # noqa: E731
    try:
        cap = int(g("max_apply_per_day", 10))
    except (TypeError, ValueError):
        cap = 10
    return ProfileForm(current_title=str(g("current_title", "") or ""), yoe=_num_text(g("yoe", 2.0)),
                       past_employers=_joined(g("past_employers")), families=tuple(str(f) for f in (g("families") or ())),
                       locations=_joined(g("locations")), allow_remote=bool(g("allow_remote", True)),
                       allow_intern=bool(g("allow_intern", False)), exclude_words=_joined(g("exclude_words")),
                       mode=mode if mode in MODES else "off", max_apply_per_day=cap)


def answers_form(answers: Mapping[str, Any], resume_state: str) -> AnswersForm:
    a = answers if isinstance(answers, Mapping) else {}
    bools = {}
    for key, _label in ANSWER_BOOL:
        v = a.get(key)
        bools[key] = "yes" if v is True else "no" if v is False else ""
    return AnswersForm(text={k: str(a.get(k) or "") for k, _l, _p in ANSWER_TEXT}, bools=bools,
                       resume_path=str(a.get("resume_path") or ""), resume_state=resume_state,
                       cover_letter_path=str(a.get("cover_letter_path") or ""), consent=bool(a.get("consent")))


def domains_form(domains: Sequence[str], labels: Mapping[str, str], mode: str = "prefer", auto: bool = True,
                 next_url: str = "/profile#background") -> Optional[DomainsForm]:
    """None when the taxonomy is not available (the section is then left out). Unknown keys are dropped."""
    if not labels:
        return None
    return DomainsForm(selected=tuple(k for k in (domains or []) if k in labels), labels=tuple((str(k), str(v)) for k, v in labels.items()),
                       mode=mode if mode in ("prefer", "focus", "off") else "prefer", auto=bool(auto), next_url=next_url)


# ---------------------------------------------------------------------------------------------------- fieldsets
def about_fields(vm: ProfileForm, id: Optional[str] = None) -> Markup:
    return fieldset("About you",
                    field("current_title", "Your current role or title", vm.current_title, placeholder="e.g. Software Engineer",
                          maxlength="120", autocomplete="organization-title"),
                    field("yoe", "Years of experience", vm.yoe, kind="number", required=True, step="0.5", min="0", max="60",
                          inputmode="decimal"),
                    field("past_employers", "Where have you worked? (comma separated, optional)", vm.past_employers,
                          placeholder="e.g. Acme Corp, Example Bank", wide=True,
                          hint="Only used to rank matches from similar industries higher. It never hides a job and stays on this computer."),
                    id=id)


def looking_fields(vm: ProfileForm, id: Optional[str] = None) -> Markup:
    fams = [Choice(f, FAMILY_LABELS.get(f, f)) for f in FAMILIES]
    return fieldset("What you are looking for",
                    choices("Kinds of work", "families", fams, current=vm.families, kind="checkbox",
                            hint="Pick every area you would take a job in. Jobs in other areas are still stored, under "
                                 "all software jobs."),
                    field("locations", "Locations (comma separated)", vm.locations, placeholder="India, Bengaluru, Pune", wide=True),
                    check("allow_remote", "Include remote jobs", vm.allow_remote),
                    check("allow_intern", "Include internships", vm.allow_intern),
                    field("exclude_words", "Skip jobs containing these words (comma separated, optional)", vm.exclude_words,
                          wide=True, hint="For example a role type or a technology you do not want."),
                    id=id)


def mode_choice(current: str, legend: str = "Auto mode") -> Markup:
    return choices(legend, "auto_mode", MODE_CHOICES, current=current if current in MODES else "off",
                   hint="Off, Review or Auto. You can change it any time.")


def applying_fields(vm: ProfileForm, id: Optional[str] = None) -> Markup:
    return fieldset("Applying",
                    mode_choice(vm.mode),
                    field("max_apply_per_day", "Most applications per day", vm.max_apply_per_day, kind="number", min="0",
                          max=str(MAX_APPLY_PER_DAY), step="1", hint="The daily cap. Pauses, parallel applications and the hidden window are "
                                                    "under Settings, Pacing."),
                    lede="Nothing is ever submitted while a required question is unanswered.", id=id)


def answers_fields(vm: AnswersForm, essentials_only: bool = False, id: Optional[str] = None,
                   legend: str = "Answers for application forms", lede: str = "") -> Markup:
    resume = el("div",
                field("ans_resume_path", "Full path to your resume (PDF)", vm.resume_path, id="resume_path",
                      placeholder="C:\\Users\\you\\resume.pdf or /Users/you/resume.pdf", describedby="resume-status",
                      data_check_path=True, autocomplete="off", spellcheck="false"),
                path_check(vm.resume_state, RESUME_NOTE, id="resume-status"),
                class_="field--wide resume-field")
    items = [hidden("ans_present", "1"), resume]
    for key, label, ph in ANSWER_TEXT:
        if essentials_only and key not in ESSENTIAL_KEYS:
            continue
        items.append(field("ans_" + key, label, vm.text.get(key, ""), placeholder=ph, maxlength="300",
                           autocomplete=AUTOCOMPLETE.get(key)))
    if not essentials_only:
        items.append(field("ans_cover_letter_path", "Cover letter file (optional)", vm.cover_letter_path, wide=True))
        for key, label in ANSWER_BOOL:
            items.append(field("ans_" + key, label, vm.bools.get(key, ""), kind="select", choices=BOOL_CHOICES))
        items.append(el("div", check("ans_consent", 'Tick privacy, consent and "my information is accurate" boxes for me '
                                                    "(only if you accept them)", vm.consent), class_="field--wide"))
        items.append(el("p", "Gender, race, disability and similar questions are never answered for you except by choosing "
                             '"decline to self-identify".', class_="note field--wide"))
    return fieldset(legend, *items, lede=lede or "Stored only on this computer, in your jobwatch folder.", id=id)


# ------------------------------------------------------------------------------------------------ domain tools
def domain_tools(ctx: Ctx, vm: DomainsForm) -> Markup:
    """Chips with remove forms, an add form for the industries not chosen yet, and Re-detect."""
    labels = dict(vm.labels)
    chips = domain_chips(ctx, list(vm.selected), labels, vm.next_url)
    avail = [(k, v) for k, v in vm.labels if k not in vm.selected]
    add = None
    if avail:
        add = el("form", csrf(ctx), hidden("action", "add"), hidden("next", vm.next_url),
                 field("domain", "Add a domain", "", kind="select", choices=avail, id="domain-add"),
                 button("Add domain", type_="submit", icon_name="plus"),
                 method="post", action="/profile/domains", class_="domain-tools__add", data_enhance=True)
    redo = post_form(ctx, "/profile/domains", "Re-detect", vm.next_url, kind="ghost", size="md", icon_name="refresh",
                     fields={"action": "redetect"})
    return join([chips, el("div", add, redo, class_="domain-tools")])


def domain_mode_form(ctx: Ctx, vm: DomainsForm) -> Markup:
    return el("form", csrf(ctx), hidden("action", "mode"), hidden("auto_present", "1"), hidden("next", vm.next_url),
              choices("How should industry count?", "domain_mode", DOMAIN_MODES, current=vm.mode),
              check("domains_auto", "Detect my industries automatically after each sweep", vm.auto),
              form_actions(button("Save", "primary", type_="submit")),
              method="post", action="/profile/domains", class_="form domain-mode", data_enhance=True)


def no_rules() -> Markup:
    return empty("No remembered answers yet.",
                 "When Needs you asks a question and you tick remember, the answer is kept here and used on every form.")
