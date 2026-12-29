"""Welcome (/welcome): the editorial landing page. How jobwatch works in four numbered steps, the optimal setup, what it cannot
do, and one call to action (create a profile, or open the dashboard once a profile exists). No hooks.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Sequence, Tuple

from ...applyqueue import MAX_WORKERS
from ..ui.components import link_button, page_head, section
from ..ui.context import Ctx
from ..ui.html import Markup, el, join
from ..ui.shell import document
from . import _overnight

TITLE = "How jobwatch works"


@dataclass(frozen=True)
class WelcomeVM:
    has_profile: bool = False
    market_size: Optional[int] = None    # companies in the built-in registry; None when unknown
    watch_every: str = "15 minutes"      # fmt_interval() of the profile's intervals
    market_every: str = "2 hours"
    overnight: Optional[_overnight.OvernightVM] = None     # the overnight checklist; None leaves it out


def fmt_interval(minutes: object) -> str:
    """15 -> "15 minutes", 60 -> "hour", 180 -> "3 hours", 1 -> "minute"."""
    try:
        m = float(minutes)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return "few minutes"
    if m >= 60 and (m / 60).is_integer():
        n = int(m // 60)
        return "hour" if n == 1 else "%d hours" % n
    if m == 1:
        return "minute"
    return "%g minutes" % m


def welcome_vm(profile: object, has_profile: bool, market_size: object) -> WelcomeVM:
    size = market_size if isinstance(market_size, int) and not isinstance(market_size, bool) and market_size > 0 else None
    return WelcomeVM(has_profile=bool(has_profile), market_size=size,
                     watch_every=fmt_interval(getattr(profile, "interval_minutes", 15)),
                     market_every=fmt_interval(getattr(profile, "market_interval_minutes", 120)))


def _steps(vm: WelcomeVM) -> Sequence[Tuple[str, str]]:
    size = "%d companies" % vm.market_size if vm.market_size else "the companies in its built-in registry"
    return (("Create your profile", "Your role, years of experience, the kinds of work and places you want. Optionally, where you "
             "have worked, so similar industries rank higher. Your details for application forms stay on this computer, "
             "except what you send with the optional AI answers (no contact details, only to the provider you chose)."),
            ("First market sweep", "jobwatch reads the public job boards of %s plus open job feeds and stores every software "
             "opening. The first sweep is quiet (no alerts) and can take several minutes. You watch its progress." % size),
            ("Review the ranked list", "Each job gets a score from 0 to 100 and a label: Excellent fit (90 and up), Strong fit (80 to "
             "89), Good fit (70 to 79), Stretch or Other, with the reasons shown. Start with the top of the list; the rest of "
             "the market is one click away. After the first sweep you are alerted the moment a new one fits."),
            ("Auto applies for you", "Review: jobwatch fills the form in your browser and you click Submit. Auto: it fills and "
             "submits, but only when every required question has an answer, never on a CAPTCHA, several at once. Off: alerts only."))


def _setup(vm: WelcomeVM) -> Sequence[Tuple[str, str]]:
    return (("Keep this window open", "jobwatch only works while it runs. It checks your watchlist every %s and sweeps the whole "
             "market every %s." % (vm.watch_every, vm.market_every)),
            ("Add your resume path", "Give the full path to your resume PDF so it can be uploaded. The form tells you at once "
             "whether the file is found."),
            ("Fill the answers bank once", "Notice period, expected pay, work authorization and the like live under Profile and "
             "answers. Anything missing is asked once on Needs you, then remembered."),
            ("Pick Review before Auto", "Watch a few applications being filled and submit them yourself. Switch to Auto when you "
             "trust the answers."),
            ("Set a daily cap", "Most applications per day sets how many go out each day. jobwatch also waits a random pause "
             "after each application and leaves a company alone for a cooldown, so job sites are not hit in bursts."),
            ("Choose how many at once", "In Auto mode several applications run at the same time, each in its own browser, hidden "
             "by default. Settings, Pacing sets how many (1 to %d) and whether the windows show." % MAX_WORKERS),
            ("Use exclude words", "List words that should rule a job out, such as a role type or technology you do not want."),
            ("Check Needs you daily", "Questions jobwatch will not guess wait there. Answer once and it remembers."),
            ("Click the page once for sound", "Browsers block sound until you interact with the page. One click anywhere turns "
             "alerts on."),
            ("On a work laptop", "If job boards fail with certificate errors, install truststore first. Settings has a "
             "last-resort switch."))


LIMITS = ("Sites that need a CAPTCHA, an emailed security code or a login come to you. jobwatch never solves or bypasses one; it "
          "stops and waits on Needs you.",
          "Naukri, Indeed and similar sites are never scraped, logged in to or read. jobwatch only opens search links for you "
          "to use yourself. LinkedIn is the same unless you switch on LinkedIn Easy Apply in Settings (off by default): then "
          "jobwatch opens only the LinkedIn job links you add, in its own browser window where you signed in yourself, and "
          "never logs in for you or reads search results.",
          "It never submits an application while a required question is unanswered, and never invents free-text answers.",
          "It never answers gender, race, disability or similar questions for you, other than choosing \"decline to self-identify\".",
          "It applies to nothing until you switch from Off to Review or Auto.")


def _cta(vm: WelcomeVM) -> Markup:
    if vm.has_profile:
        return link_button("/", "Open dashboard", "primary", icon_name="dashboard")
    return link_button("/onboarding", "Create my profile", "primary", icon_name="chevron-right")


def render(ctx: Ctx, vm: WelcomeVM) -> Markup:
    head = page_head("Every new software job, found while you work.", eyebrow="How it works",
                     lede="jobwatch watches public job boards, scores each opening against your profile, alerts you the moment a "
                          "new one fits, and fills the application in your own browser.",
                     actions=[_cta(vm)])
    fine = el("p", "Runs only on this computer. No account needed. Your details go only to the application forms you choose "
                   "to apply to. AI answers are optional and off until you add a key; then only form questions and your profile "
                   "and resume text, with your contact details removed, go to the AI provider you chose.",
              class_="welcome__fine")
    steps = el("ol", [el("li", el("span", "%02d" % i, class_="welcome__num", aria_hidden="true"),
                         el("div", el("h3", title, class_="welcome__step-title"), el("p", text), class_="welcome__step-body"),
                         class_="welcome__step") for i, (title, text) in enumerate(_steps(vm), 1)],
               class_="welcome__steps")
    tips = el("dl", [join([el("dt", t), el("dd", d)]) for t, d in _setup(vm)], class_="welcome__tips")
    limits = el("ul", [el("li", x) for x in LIMITS], class_="welcome__limits")
    if vm.has_profile:
        end = el("p", "Your profile is saved. ", el("a", "Change it under Profile and answers", href="/profile"),
                 ", or see where the first run stands on ", el("a", "Getting started", href="/start"), ".")
    else:
        end = el("p", el("a", "Create my profile", href="/onboarding"), " and the first market sweep starts when you finish.")
    body = join([head, fine,
                 section("Four steps", steps, eyebrow="How it works", id="steps"),
                 section("Optimal setup", tips, eyebrow="Use it optimally", id="setup",
                         lede="A few minutes of setup make the difference between a list of links and applications that go out "
                              "while you work."),
                 _overnight.checklist(vm.overnight, eyebrow="Overnight")
                 if vm.overnight is not None else None,
                 section("What it cannot do", limits, eyebrow="What it will never do", id="limits"),
                 el("div", end, class_="welcome__end")])
    return document(ctx, TITLE, el("div", body, class_="welcome"), heading=False)
