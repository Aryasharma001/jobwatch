"""Shared form pieces for onboarding, the profile page and the start page: profile fieldsets, the answers bank, the Auto mode
choice and the domain (industry) tools.

Pure: view-models in, Markup out. Field names are the legacy ones; routes/profile.save_profile_form reads them.
Hooks: input[data-check-path] + [data-check-path-status] (resume path check, forms.js); the domain add, re-detect, remove and
mode forms are form[data-enhance] (in-place submit, plain POST without JS).
"""
from __future__ import annotations

from dataclasses import dataclass, field as dc_field
from typing import Any, Mapping, Optional, Sequence, Tuple

from ...models import (AUTO_MIN_SCORE_DEFAULT, AUTO_MIN_SCORE_LIMITS, AUTO_SCOPE_DEFAULT, AUTO_SCOPES, FAMILIES,
                       MAX_APPLY_PER_DAY, POSTING_AGE_LIMITS)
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
    ("notice_days", "Notice period (days, weeks or months)", "60 days or 2 months"),
    ("current_ctc", "Current CTC per year, as you want it written", "18 LPA or 1800000"),
    ("expected_ctc", "Expected CTC per year", "24 LPA or 2400000"),
    ("how_heard", "How did you hear about us?", "Company website"),
    ("university", "University or college", ""), ("graduation_year", "Graduation year", ""),
    ("degree", "Degree", "B.Tech Computer Science"))
ANSWER_BOOL: Sequence[Tuple[str, str]] = (
    ("authorized_to_work", "Legally authorized to work in the country of the jobs you apply to?"),
    ("needs_sponsorship", "Need visa sponsorship?"), ("willing_to_relocate", "Willing to relocate?"),
    ("willing_onsite", "Willing to work from the office or hybrid?"),
    ("worked_here_before", "Answer Yes to 'have you worked here before?' questions"),
    ("adult", "Over 18?"))
# Optional answers some forms ask for: (key, label, placeholder, hint). Empty means "ask me", never a guess.
ANSWER_MORE: Sequence[Tuple[str, str, str, str]] = (
    ("region", "State, province or region (optional)", "e.g. Washington", ""),
    ("postal_code", "ZIP or postal code (optional)", "", ""),
    ("work_authorised_in", "Countries where you may legally work (optional)", "e.g. United States, Canada",
     "Comma separated. Questions about these countries are answered Yes; any country not in either list is left for you."),
    ("needs_sponsorship_in", "Countries where you would need visa sponsorship (optional)", "e.g. United Kingdom",
     "Comma separated. A country in both lists means you may work there now but will need sponsorship later."),
    ("work_status", "Your work status, country by country (optional)", "Canada: permanent resident\nUnited Kingdom: work visa",
     "One country per line as \"Country: status\". Statuses: citizen, permanent resident, work visa, student visa with work "
     "rights, no right to work yet. jobwatch answers \"authorised to work\", \"need sponsorship\" and status choices from this, "
     "only where a form's wording fits it exactly; a work visa holder counts as needing sponsorship only if the country is also in "
     "the sponsorship list above. Visa types such as H-1B or TN are always left for you."),
    ("available_from", "Earliest start date (optional)", "",
     "Used only when a form asks for a date. A date that has passed is never used."),
    ("expected_pay_other", "Expected pay in other currencies (optional)", "USD 150000\nEUR 120000",
     "One currency code and yearly amount per line, used only when a form asks in that currency. Expected CTC above is in "
     "your own country's currency. Asked for a pay range, jobwatch picks the one range that holds your number."),
    ("min_pay", "Lowest yearly pay you accept (optional)", "INR 1800000\nUSD 100000",
     "One currency code and yearly amount per line, the same way. jobwatch never answers a pay question below this, and a "
     "posting whose pay range tops out under it is left for you on Needs you, never answered with the posting's maximum."),
    ("field_of_study", "Field of study (optional)", "e.g. Computer Science", ""),
    ("graduation_month", "Graduation month (optional)", "", ""),
    ("languages", "Languages you can work in (optional)", "e.g. English, Hindi",
     "Comma separated, business fluent or better. Asked whether you work in another language at business level, jobwatch "
     "answers No; leave it empty to answer language questions yourself."),
    ("former_employers", "Companies you have worked for (optional)", "e.g. Acme Corp, Example Bank",
     "Comma separated, current and past. \"Have you worked at X before?\" is answered Yes for these and No for any other "
     "company. The employers on your resume count too only with \"Use answers from my resume without asking me\" on "
     "(Settings, Resume suggestions); questions about affiliates or relatives are left for you."),
    ("about_me", "About me (optional)", "e.g. Backend engineer who builds payment systems in Go and Python.",
     "In your own words, used exactly as written only for these questions in these words: \"Tell us about yourself\", "
     "\"Describe yourself\", \"Introduce yourself\", \"About you\"; a question asking for fewer words or characters than "
     "this text has waits for you. A text naming a company goes only to that company. Left empty, with AI answers on, "
     "\"Tell us about yourself\" gets one plain sentence from your title, years, employer and years with each skill."),
    ("why_looking", "Why I am looking (optional)", "e.g. I want to build developer tools with a small product team.",
     "In your own words, used exactly as written only for \"Why are you interested in this role?\", \"Why do you want to "
     "work here?\", \"Why this company?\" and the same with the company's own name; any question asking more waits for you. "
     "A text naming a company goes only to that company. Left empty, those questions wait for you."),
    ("projects", "Projects (optional)", "e.g. Payments ledger: rebuilt the settlement service in Go, cutting batch time "
     "from hours to minutes.",
     "In your own words, used exactly as written only for \"Describe a project\" and plain wordings like \"Describe a "
     "project you led\" or \"Describe a side project\"; a question about a failed, confidential or other kind of project "
     "waits for you. Left empty, project questions wait for you."))
MORE_KINDS = {"available_from": "date", "expected_pay_other": "textarea", "min_pay": "textarea", "work_status": "textarea",
              "graduation_month": "select", "projects": "textarea", "about_me": "textarea", "why_looking": "textarea"}
MORE_MAXLENGTH = {"projects": "2000", "about_me": "2000", "why_looking": "2000"}
MONTH_CHOICES = (("", "not answered (ask me)"),) + tuple(
    (str(i), m) for i, m in enumerate(("January", "February", "March", "April", "May", "June", "July", "August", "September",
                                       "October", "November", "December"), 1))
WORK_MODES = (Choice("remote", "Remote"), Choice("hybrid", "Hybrid"), Choice("onsite", "On-site"))
ESSENTIAL_KEYS = ("first_name", "last_name", "email", "phone", "city", "country", "notice_days", "expected_ctc")
AUTOCOMPLETE = {"first_name": "given-name", "last_name": "family-name", "email": "email", "phone": "tel", "city": "address-level2",
                "country": "country-name", "region": "address-level1", "postal_code": "postal-code"}
BOOL_CHOICES = (("", "not answered (ask me)"), ("yes", "Yes"), ("no", "No"))
# Facts about me: the answers to the questions jobwatch never guesses. (heading, answers keys, sent to a model: never, so
# always False) in the order shown; the keys keep their ans_<key> names.
FACT_GROUPS: Sequence[Tuple[str, Tuple[str, ...], bool]] = (
    ("Work authorisation",
     ("authorized_to_work", "needs_sponsorship", "work_authorised_in", "needs_sponsorship_in", "work_status"), False),
    ("Pay", ("current_ctc", "expected_ctc", "expected_pay_other", "min_pay"), False),
    ("You and the employer", ("adult", "worked_here_before"), False),
    ("Joining", ("notice_days", "available_from"), False),
    ("Where and how you work", ("willing_to_relocate", "willing_onsite"), False),
    ("In your own words", ("about_me", "why_looking", "projects"), True))
FACT_KEYS = frozenset(k for _h, keys, _sent in FACT_GROUPS for k in keys)
FACT_HINTS = {
    "notice_days": "Written as 60, 60 days, 8 weeks, 2 months or immediate; jobwatch keeps it in days (a month is 30 days). A "
                   "form asking in weeks or months gets a whole number only, never a rounded one.",
    "current_ctc": "Your whole yearly package in your own country's currency, written as forms should see it: 18 LPA or 1800000. "
                   "A box asking in lakhs gets 18. The fixed part alone is under Skill years and pay.",
    "expected_ctc": "The same way: 24 LPA or 2400000. A list of ranges gets the one range that holds it."}
LINKEDIN_HINT = ("On your LinkedIn profile page use More, Save to PDF, then choose that file here. jobwatch reads it on this "
                 "computer and, with AI answers on, sends your AI model its text without your contact details, like your "
                 "resume; jobwatch's own answers never come from it.")
FACTS_LEDE = ("Answered once, used on every form; jobwatch never guesses these, so leave one empty and that question waits for "
              "you on Needs you. Your work authorisation, pay, age and the other sensitive facts here are never sent to an AI "
              "model. With AI answers on, your own texts here, your title, employers, education, languages and years with each "
              "skill, and your resume and LinkedIn profile text without your contact details are what your AI model answers "
              "the other questions from.")
SENT_NOTE = "also given to your AI model as background when AI answers are on"
DEMOGRAPHICS_NOTE = ('Gender, race, disability, veteran status and similar questions: always "decline to self-identify" when the '
                     "form offers it, otherwise left for you. jobwatch never answers them any other way.")

MODES = ("off", "review", "auto")
MODE_CHOICES = (
    Choice("off", "Off", "jobwatch only alerts you. You apply yourself, with Assisted apply if you like."),
    Choice("review", "Review", "jobwatch fills the form in your browser and stops. You read it and click Submit."),
    Choice("auto", "Auto", "jobwatch fills and submits when every required question is answered, never on a CAPTCHA, "
                           "and runs several applications at once."))
# Profile.auto_scope: (value, label), in models.AUTO_SCOPES order.
SCOPE_CHOICES = (("strong", "Strong fits only"), ("stretch", "Strong and stretch fits"),
                 ("all", "Every software job that passes your location, level and role filters, best fit first"))
SCOPE_TEXT = dict(SCOPE_CHOICES)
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
    auto_min_score: int = 70
    auto_scope: str = AUTO_SCOPE_DEFAULT
    max_posting_age_days: int = 0


@dataclass(frozen=True)
class AnswersForm:
    text: Mapping[str, str] = dc_field(default_factory=dict)
    bools: Mapping[str, str] = dc_field(default_factory=dict)     # key -> "yes" | "no" | ""
    resume_path: str = ""
    resume_state: str = "empty"                                    # ok | missing | empty (checked by the route)
    linkedin_pdf: str = ""
    cover_letter_path: str = ""
    consent: bool = False
    work_modes: Tuple[str, ...] = ()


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
    try:
        min_score = int(g("auto_min_score", AUTO_MIN_SCORE_DEFAULT))
    except (TypeError, ValueError):
        min_score = AUTO_MIN_SCORE_DEFAULT
    scope = g("auto_scope", AUTO_SCOPE_DEFAULT)
    age = g("max_posting_age_days", 0)
    try:
        max_age = 0 if isinstance(age, bool) else max(POSTING_AGE_LIMITS[0], min(POSTING_AGE_LIMITS[1], int(age)))
    except (TypeError, ValueError, OverflowError):
        max_age = 0
    return ProfileForm(current_title=str(g("current_title", "") or ""), yoe=_num_text(g("yoe", 2.0)),
                       past_employers=_joined(g("past_employers")), families=tuple(str(f) for f in (g("families") or ())),
                       locations=_joined(g("locations")), allow_remote=bool(g("allow_remote", True)),
                       allow_intern=bool(g("allow_intern", False)), exclude_words=_joined(g("exclude_words")),
                       mode=mode if mode in MODES else "off", max_apply_per_day=cap,
                       auto_min_score=min_score, auto_scope=scope if scope in AUTO_SCOPES else AUTO_SCOPE_DEFAULT,
                       max_posting_age_days=max_age)


def answers_form(answers: Mapping[str, Any], resume_state: str) -> AnswersForm:
    a = answers if isinstance(answers, Mapping) else {}
    bools = {}
    for key, _label in ANSWER_BOOL:
        v = a.get(key)
        bools[key] = "yes" if v is True else "no" if v is False else ""
    modes = a.get("preferred_work_mode")
    keys = [k for k, _l, _p in ANSWER_TEXT] + [k for k, _l, _p, _h in ANSWER_MORE]
    return AnswersForm(text={k: str(a.get(k) or "") for k in keys}, bools=bools,
                       resume_path=str(a.get("resume_path") or ""), resume_state=resume_state,
                       linkedin_pdf=str(a.get("linkedin_pdf") or ""),
                       cover_letter_path=str(a.get("cover_letter_path") or ""), consent=bool(a.get("consent")),
                       work_modes=tuple(m for m in (modes if isinstance(modes, list) else []) if isinstance(m, str)))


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
                          hint="Ranks matches from similar industries higher and never hides a job. It stays on this computer, "
                               "except as background for the optional AI answers (sent only to the AI provider you chose)."),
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
                    field("auto_scope", "Which jobs to apply to automatically", vm.auto_scope, kind="select",
                          choices=SCOPE_CHOICES,
                          hint="The lowest fit score below counts only with Strong fits only; in every choice the company "
                               "cooldown (days, under Settings, Pacing) still limits how many roles at one company are applied to."),
                    field("auto_min_score", "Lowest fit score to apply to automatically", vm.auto_min_score, kind="number",
                          min=str(AUTO_MIN_SCORE_LIMITS[0]), max=str(AUTO_MIN_SCORE_LIMITS[1]), step="1",
                          hint="With Strong fits only, jobs below this score are never applied to for you. Strong fits score 70 "
                               "and up, so a value under 70 changes nothing; raise it to apply only to the best fits."),
                    field("max_posting_age_days", "Skip postings older than (days)", vm.max_posting_age_days, kind="number",
                          min=str(POSTING_AGE_LIMITS[0]), max=str(POSTING_AGE_LIMITS[1]), step="1",
                          hint="Skip postings older than this many days when applying automatically. 0 means no limit. Postings "
                               "with no date count from the day jobwatch first saw them."),
                    lede="Nothing is ever submitted while a required question is unanswered.", id=id)


def _text_field(vm: AnswersForm, key: str, label: str, ph: str, hint: str = "") -> Markup:
    return field("ans_" + key, label, vm.text.get(key, ""), placeholder=ph, maxlength="300", autocomplete=AUTOCOMPLETE.get(key),
                 hint=hint, wide=bool(hint))


def _bool_field(vm: AnswersForm, key: str, label: str) -> Markup:
    return field("ans_" + key, label, vm.bools.get(key, ""), kind="select", choices=BOOL_CHOICES)


def _more_field(vm: AnswersForm, key: str, label: str, ph: str, hint: str) -> Markup:
    kind = MORE_KINDS.get(key, "text")
    extra = {} if kind in ("select", "date") else {"maxlength": MORE_MAXLENGTH.get(key, "600" if kind == "textarea" else "300")}
    return field("ans_" + key, label, vm.text.get(key, ""), kind=kind, placeholder=ph, hint=hint,
                 choices=MONTH_CHOICES if kind == "select" else None, rows=3, wide=bool(hint) or kind == "textarea",
                 autocomplete=AUTOCOMPLETE.get(key), **extra)


def _consent_field(vm: AnswersForm) -> Markup:
    return el("div", check("ans_consent", 'Tick privacy, consent and "my information is accurate" boxes for me '
                                          "(only if you accept them)", vm.consent), class_="field--wide")


def _work_modes_field(vm: AnswersForm) -> Markup:
    return el("div", choices("Ways of working you accept (optional)", "ans_preferred_work_mode", WORK_MODES,
                             current=vm.work_modes, kind="checkbox",
                             hint="Checked with your on-site answer above when a form asks about remote, hybrid or "
                                  "on-site work."), class_="field--wide")


def facts_fields(vm: AnswersForm, id: Optional[str] = None) -> Markup:
    """Facts about me: FACT_GROUPS with the same ans_<key> fields answers_fields shows when facts_apart is off."""
    text = {k: (label, ph) for k, label, ph in ANSWER_TEXT}
    bools = dict(ANSWER_BOOL)
    more = {k: (label, ph, hint) for k, label, ph, hint in ANSWER_MORE}
    items: list = []
    for heading, keys, sent in [g for g in FACT_GROUPS if not g[2]] + [("Consent", (), False)] + [g for g in FACT_GROUPS if g[2]]:
        items.append(el("p", el("strong", heading), " (%s)" % SENT_NOTE if sent else None, class_="note field--wide"))
        for key in keys:
            if key in bools:
                items.append(_bool_field(vm, key, bools[key]))
            elif key in text:
                items.append(_text_field(vm, key, *text[key], hint=FACT_HINTS.get(key, "")))
            elif key in more:
                items.append(_more_field(vm, key, *more[key]))
        if heading == "Consent":
            items.append(_consent_field(vm))
        elif heading == "Where and how you work":
            items.append(_work_modes_field(vm))
    items.append(el("p", DEMOGRAPHICS_NOTE, class_="note field--wide"))
    return fieldset("Facts about me", *items, lede=FACTS_LEDE, id=id)


def answers_fields(vm: AnswersForm, essentials_only: bool = False, id: Optional[str] = None,
                   legend: str = "Answers for application forms", lede: str = "", facts_apart: bool = False) -> Markup:
    """facts_apart: leave out what facts_fields shows (the page renders that fieldset too)."""
    resume = el("div",
                field("ans_resume_path", "Full path to your resume (PDF)", vm.resume_path, id="resume_path",
                      placeholder="C:\\Users\\you\\resume.pdf or /Users/you/resume.pdf", describedby="resume-status",
                      data_check_path=True, autocomplete="off", spellcheck="false"),
                path_check(vm.resume_state, RESUME_NOTE, id="resume-status"),
                field("ans_linkedin_pdf", "LinkedIn profile (PDF, optional)", vm.linkedin_pdf, id="linkedin_pdf",
                      placeholder="C:\\Users\\you\\linkedin.pdf or /Users/you/linkedin.pdf", hint=LINKEDIN_HINT,
                      autocomplete="off", spellcheck="false"),
                class_="field--wide resume-field")
    items = [hidden("ans_present", "1"), resume]
    skip = FACT_KEYS if facts_apart else frozenset()
    for key, label, ph in ANSWER_TEXT:
        if (essentials_only and key not in ESSENTIAL_KEYS) or key in skip:
            continue
        items.append(_text_field(vm, key, label, ph))
    if not essentials_only:
        items.append(field("ans_cover_letter_path", "Cover letter file (optional)", vm.cover_letter_path, wide=True))
        items += [_bool_field(vm, key, label) for key, label in ANSWER_BOOL if key not in skip]
        if not facts_apart:
            items.append(_consent_field(vm))
        items.append(el("p", "Optional details some forms ask for. Anything left empty is asked on Needs you, never guessed.",
                        class_="note field--wide"))
        items += [_more_field(vm, key, label, ph, hint) for key, label, ph, hint in ANSWER_MORE if key not in skip]
        if not facts_apart:
            items.append(_work_modes_field(vm))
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
