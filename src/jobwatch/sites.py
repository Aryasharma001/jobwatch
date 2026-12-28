"""Where jobwatch applies: what it CAN do on each site, derived from the code that does it, never typed by hand.

Every row comes from a constant or a behaviour that exists today:

* a vendor in `sources.ATS` is "Applies by itself" / "Fills the form, you submit" / "Alert only" from what `apply.runner.preflight`
  answers for that source (it reads `APPLY_SOURCES`, `ASSIST_ONLY_SOURCES`, `_ALERT_SOURCES`, `_ALERT_HOSTS` and the learned
  confirmations of `apply.learned`, which promote a vendor the person completed by hand while the owner trusts such vendors: its
  row says "learned from your own application on <date>") and from the source's `applyable` flag; the job feeds in
  `sources.FEEDS` are one grouped row, level worked out the same way;
* a vendor that only the runner knows (its hard-stop list) is an "Alert only" row with the runner's own reason;
* the signed-in sites (sessions.SITES, docs/SESSIONS.md, with the owner's state of each passed in as `sessions`, a {key: state}
  mapping from sessions.states): those that are on are one "Applies in your signed-in session" row (with every `host:` site
  that is on), the rest one "Asks you to sign in" row; the deny-listed boards (`sources._common.OFF_LIMITS`) the owner
  dismissed, and any deny-listed board that is not a signed-in site, are one "Never touched" row; with LinkedIn applying
  switched on (apply.linkedin.enabled, passed in as `linkedin`) LinkedIn has its own "Applies by itself" row;
* "Stops for you" rows come from the gates that exist: the CAPTCHA and code reasons of `ext.plan`, the account walls of the runner's
  hard-stop list and the resolver's own wording for what it never answers.

Public API: `site_levels(linkedin=False, sessions=None) -> List[SiteRow]`, `for_job(job, linkedin=False, sessions=None) -> SiteRow`,
`level_counts(rows)`, `summary(rows)`, `right_now(...)`.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, replace
from typing import Any, Dict, Iterable, List, Mapping, Tuple

from . import sources
from .apply import learned, resolver, runner
from .apply.forms import Question
from .ext import plan as ext_plan
from .ext import queue as ext_queue
from .ext import reasons
from .sources._common import OFF_LIMITS

APPLIES = "Applies by itself"
SIGNED_IN = "Applies in your signed-in session"
FILLS = "Fills the form, you submit"
ALERT = "Alert only: you apply"
ASKS = "Asks you to sign in"
STOPS = "Stops for you"
NEVER = "Never touched"
LEVELS = (APPLIES, SIGNED_IN, FILLS, ALERT, ASKS, STOPS, NEVER)

HOW = {
    APPLIES: "Reads the form, fills it in a browser and clicks Submit itself when every required answer is known.",
    SIGNED_IN: ("Opens each job in jobwatch's own window for the site, where you signed in yourself, and applies there in every "
                "fit tier, within your own filters and the site's daily limit."),
    FILLS: "Fills the form in a visible browser window and stops: you check it and click Submit.",
    ALERT: "Finds and ranks the job and sends you the link. jobwatch opens no form on this site.",
    ASKS: ("When jobs wait there, jobwatch asks you once to sign in to the site in its own window; until you do, it only sends "
           "you the link."),
}
SIGNED_IN_NOTES = ("You chose this in the site's notification or in Settings, Signed-in sites. jobwatch never types or stores "
                   "your password; a security check pauses the site for 6 hours.")
ASKS_NOTES = ("Their terms restrict automation, so a site may limit your account if you sign in; you carry that risk by "
              "accepting. Any other site without a form filler asks the same way once jobs wait there.")
DISMISSED_NOTE = "You chose Not this site for them (Settings, Signed-in sites)."
APPLIES_NOTES = ("Auto mode submits; Review mode fills and stops. Needs a browser installed (Playwright) or the paired extension, "
                 "which needs site access to the employer's page.")
ALERT_NOTES = ("The paired extension can still fill the form if you send the job to it from the job page: it never submits "
               "on a site like this.")
NO_FORM_FILLER = "No form filler for this site yet."
LEARNED_NOTE = ("Learned from your own application on %s: jobwatch recognised the confirmation you completed by hand, and you "
                "chose to trust such sites in Settings.")
NOT_ENABLED = "Reading the form works, but applying is switched off for this site."
NEVER_HOW = "jobwatch never opens, reads or automates these sites, and a link to one is never queued, not even for the extension."
NEVER_NOTES = "Their terms forbid automation."
LINKEDIN_HOW = ("In jobwatch's own LinkedIn window, where you signed in yourself, searches LinkedIn for your roles (Auto mode) and "
                "opens the jobs it finds and the links you add, one at a time; fills Easy Apply from your answers and submits when "
                "every required answer is known.")
LINKEDIN_NOTES = ("You switched this on in Settings (off by default). LinkedIn's terms restrict automation, so LinkedIn may limit "
                  "your account. jobwatch never signs in for you and never types your password; a security check pauses it "
                  "for 6 hours. The browser extension never takes LinkedIn jobs.")

_LABELS = {
    "greenhouse": "Greenhouse", "lever": "Lever", "ashby": "Ashby", "workable": "Workable", "recruitee": "Recruitee",
    "smartrecruiters": "SmartRecruiters", "workday": "Workday", "rippling": "Rippling", "radancy": "Radancy sites",
    "amazon": "Amazon jobs", "atlassian": "Atlassian careers", "teamtailor": "Teamtailor", "personio": "Personio", "breezy": "Breezy", "gem": "Gem",
    "bamboohr": "BambooHR", "icims": "iCIMS", "taleo": "Taleo", "successfactors": "SuccessFactors", "keka": "Keka",
    "darwinbox": "Darwinbox", "jazzhr": "JazzHR", "freshteam": "Freshteam", "pinpoint": "Pinpoint", "jobvite": "Jobvite",
    "zohorecruit": "Zoho Recruit", "oraclecloud": "Oracle",
    "sapsf": "SAP SuccessFactors", "hn_hiring": "Hacker News Who is hiring", "weworkremotely": "We Work Remotely",
    "remoteok": "Remote OK", "workingnomads": "Working Nomads", "himalayas": "Himalayas", "jobicy": "Jobicy",
    "arbeitnow": "Arbeitnow", "remotive": "Remotive",
}
# The domains of the application pages (ext.queue.offer_url) of every vendor that applies or fills by itself. The extension
# holds access to them from install (manifest host_permissions, kept equal to extension_host_patterns() by a test).
EXTENSION_HOSTS = {"ashby": ("ashbyhq.com",), "greenhouse": ("greenhouse.io",), "lever": ("lever.co",),
                   "recruitee": ("recruitee.com",), "workable": ("workable.com",)}
# Vendors that fill but give every company its own subdomain of a shared host (runner.HOSTING_SUFFIXES; Jobvite puts every
# company on jobs.jobvite.com under its own path, and jobs.jobvite.com is never followed from another site). They stay out of
# EXTENSION_HOSTS: any host listed there may be followed from any careers page (runner._may_follow, the extension's ATS_HOSTS),
# and one company's page must never lead to another company's. The extension asks for such a site when a job there is sent to it.
TENANT_HOSTS = {"breezy": "breezy.hr", "personio": "personio.de", "teamtailor": "teamtailor.com", "pinpoint": "pinpointhq.com",
                "keka": "keka.com", "freshteam": "freshteam.com", "jobvite": "jobvite.com", "jazzhr": "applytojob.com"}


@dataclass(frozen=True)
class SiteRow:
    key: str
    label: str
    level: str
    how: str
    notes: str = ""
    sources: Tuple[str, ...] = ()


def label_of(key: str) -> str:
    return _LABELS.get(key) or str(key).replace("_", " ").replace("-", " ").title()


def _stub(key: str) -> Dict[str, str]:
    return {"source": key, "token": "", "job_id": "", "url": "", "apply_url": ""}


def _sentence(text: str) -> str:
    text = str(text or "").strip()
    if text[:1].islower() and not text[1:2].isupper():
        text = text[0].upper() + text[1:]
    return text.rstrip(".") + "." if text else ""


def _join(*parts: str) -> str:
    return " ".join(p for p in parts if p)


def _source_level(key: str, info: Any) -> Tuple[str, str]:
    """(level, why) for one source key, from the runner's own verdict for a posting of that source and the `applyable` flag."""
    verdict, _reason = runner.preflight(_stub(key))
    if not bool(getattr(info, "applyable", False)) or verdict == "alert":
        hard = runner._ALERT_SOURCES.get(key, "")
        if hard:
            return ALERT, _sentence(hard)
        return ALERT, NOT_ENABLED if verdict != "alert" else NO_FORM_FILLER
    if verdict == "assist":
        return FILLS, _sentence(runner.ASSIST_ONLY_SOURCES.get(key, ""))
    return APPLIES, ""


def _vendor_row(key: str, info: Any) -> SiteRow:
    level, why = _source_level(key, info)
    since = learned.promoted_on(key) if level == APPLIES else ""
    notes = {APPLIES: _join(LEARNED_NOTE % since if since else "", APPLIES_NOTES),
             FILLS: _join(why, "Auto mode leaves it on Needs you; start it there and jobwatch fills the form in a visible window."),
             ALERT: _join(why, ALERT_NOTES)}[level]
    return SiteRow(key, label_of(key), level, HOW[level], notes, (key,))


def _feed_rows() -> List[SiteRow]:
    by_level: Dict[str, List[str]] = {}
    for key, mod in sources.FEEDS.items():
        by_level.setdefault(_source_level(key, mod.INFO)[0], []).append(key)
    out = []
    for i, (level, keys) in enumerate(by_level.items()):
        names = ", ".join(label_of(k) for k in keys)
        notes = _join("Read from public feeds: %s." % names, ALERT_NOTES if level == ALERT else "")
        out.append(SiteRow("feeds" if level == ALERT else "feeds-%d" % i, "Job feeds", level, HOW[level], notes, tuple(keys)))
    return out


def _host_names(pattern: str) -> List[str]:
    return re.findall(r"([a-z0-9]+)\\\.", pattern)


def _runner_only_rows(seen: Iterable[str]) -> List[SiteRow]:
    """Hard-stop vendors the runner knows that are not a job source: its `_ALERT_SOURCES` keys and the `_ALERT_HOSTS` rules."""
    known = set(seen)
    out = []
    for key, why in runner._ALERT_SOURCES.items():
        if key not in known:
            known.add(key)
            out.append(SiteRow(key, label_of(key), ALERT, HOW[ALERT], _join(_sentence(why), ALERT_NOTES), (key,)))
    for rx, why in runner._ALERT_HOSTS:
        if rx.search("linkedin.com"):
            continue
        if any(re.search(r"(?<![a-z0-9])%s(?![a-z0-9])" % re.escape(k), rx.pattern) for k in known):
            continue
        names = [n for n in _host_names(rx.pattern) if n not in known]
        if not names:
            continue
        known.update(names)
        out.append(SiteRow(names[0], ", ".join(label_of(n) for n in names), ALERT, HOW[ALERT], _join(_sentence(why), ALERT_NOTES),
                           tuple(names)))
    return out


def _sessions():
    from . import sessions
    return sessions


def _board_key(name: str) -> str:
    return next((k for k, s in _sessions().SITES.items() if s.label == name), "")


def _never_row(linkedin: bool = False, states: Mapping[str, str] = None) -> SiteRow:
    """Every deny-listed board, or with `states` (sessions.states) only those the owner dismissed and those that are no
    signed-in site."""
    names = [n for n in dict.fromkeys(OFF_LIMITS.values()) if not (linkedin and n == "LinkedIn")]
    if states is not None:
        names = [n for n in names if not _board_key(n) or states.get(_board_key(n)) == "dismissed"]
    dismissed = states is not None and any(states.get(_board_key(n)) == "dismissed" for n in names)
    return SiteRow("never", ", ".join(names), NEVER, NEVER_HOW, _join(NEVER_NOTES, DISMISSED_NOTE if dismissed else ""),
                   tuple(names))


def _session_rows(linkedin: bool, states: Mapping[str, str]) -> List[SiteRow]:
    """The "Applies in your signed-in session" row (sites that are on), the "Asks you to sign in" row (the known boards that
    are neither on nor dismissed) and the "Never touched" row, each only when it names a site."""
    sess = _sessions()
    on, ask = [], []
    for key, site in sess.SITES.items():
        state = states.get(key, "off")
        if key == "linkedin" and linkedin or state == "dismissed":
            continue
        (on if state == "on" and key != "linkedin" else ask).append(site.label)
    on += sorted(sess.label_of(k) for k, st in states.items() if k.startswith("host:") and st == "on")
    out = []
    if on:
        out.append(SiteRow("signed-in", ", ".join(on), SIGNED_IN, HOW[SIGNED_IN], SIGNED_IN_NOTES, tuple(on)))
    if ask:
        out.append(SiteRow("sign-in", ", ".join(ask), ASKS, HOW[ASKS], ASKS_NOTES, tuple(ask)))
    never = _never_row(linkedin, states)
    if never.sources:
        out.append(never)
    return out


def _linkedin_row() -> SiteRow:
    return SiteRow("linkedin", "LinkedIn (Easy Apply)", APPLIES, LINKEDIN_HOW, LINKEDIN_NOTES, ("linkedin",))


def _stop_rows() -> List[SiteRow]:
    out: List[SiteRow] = []
    if reasons.CAPTCHA in reasons.FIXED_CODES:
        out.append(SiteRow("stops-captcha", "CAPTCHA", STOPS, _sentence(ext_plan.CAPTCHA_REASON),
                           "jobwatch never solves or bypasses one. An invisible CAPTCHA does not stop Auto mode unless the strict "
                           "CAPTCHA rule in Pacing is on."))
    if reasons.EMAILED_CODE in reasons.FIXED_CODES:
        out.append(SiteRow("stops-code", "Emailed or texted code", STOPS, _sentence(ext_plan.CODE_REASON),
                           "The code goes to you, so only you can enter it."))
    walls = [label_of(k) for k, why in runner._ALERT_SOURCES.items() if re.search(r"account|log ?in", why, re.I)]
    if walls:
        out.append(SiteRow("stops-account", "Account or login wall", STOPS,
                           "jobwatch never creates an account or logs in for you. Turn such a site on under Settings, Signed-in sites, and "
                           "sign in or create your account in jobwatch's window yourself; until then it is alert only.",
                           "Sites with an account wall: %s." % ", ".join(walls)))
    essay = resolver.missing_reason(Question(label="Why do you want to work here?", required=True, kind="textarea"), {})
    upload = resolver.missing_reason(Question(label="Upload a copy of your ID or a video", required=True, kind="file"), {})
    out.append(SiteRow("stops-question", "A question only you can answer", STOPS,
                       "A required essay, an unrecognised question or an upload jobwatch does not hold (an ID, a video) is left "
                       "for you on Needs you.",
                       "Reported as: %s; %s. Answer a question once, tick remember, and it is not asked again." % (essay, upload)))
    return out


def site_levels(linkedin: bool = False, sessions: Mapping[str, str] = None) -> List[SiteRow]:
    """Every row of the table, most capable first: what jobwatch can do, not what is switched on right now, apart from LinkedIn
    (`linkedin`: the owner switched LinkedIn applying on) and the signed-in sites (`sessions`: sessions.states; None reads as
    every site still "off")."""
    states = dict(sessions or {})
    linkedin = bool(linkedin) or states.get("linkedin") == "on"
    rows = [_vendor_row(key, mod.INFO) for key, mod in sources.ATS.items()]
    rows += _feed_rows()
    rows += _runner_only_rows(r.key for r in rows)
    rows += _stop_rows()
    rows += _session_rows(linkedin, states)
    if linkedin:
        rows.append(_linkedin_row())
    return sorted(rows, key=lambda r: (LEVELS.index(r.level), r.label.lower()))


def extension_host_patterns() -> List[str]:
    """The extension's install-time host permissions after 127.0.0.1: `https://*.<domain>/*` for the vendors that apply or fill
    by themselves, apart from the TENANT_HOSTS vendors. A KeyError means such a vendor has no EXTENSION_HOSTS entry yet."""
    keys = sorted(k for r in site_levels() if r.level in (APPLIES, FILLS) for k in r.sources if k not in TENANT_HOSTS)
    return ["https://*.%s/*" % d for k in keys for d in EXTENSION_HOSTS[k]]


def level_counts(rows: Iterable[SiteRow]) -> Dict[str, int]:
    out = {level: 0 for level in LEVELS}
    for r in rows:
        out[r.level] += 1
    return out


def _plural(n: int, one: str, many: str) -> str:
    return "%d %s" % (n, one if n == 1 else many)


def summary(rows: Iterable[SiteRow]) -> str:
    c = level_counts(rows)
    a, f, k = c[APPLIES], c[FILLS], c[ALERT]
    return "%s by itself, %s and hand%s off, %s alert only." % (
        _plural(a, "site applies", "sites apply"), _plural(f, "fills", "fill"), "s" if f == 1 else "", k)


def right_now(mode: str, browser_missing: bool, ext: Mapping[str, Any]) -> str:
    """What the table means today, from the apply mode (off | review | auto), whether this computer has a browser to fill forms
    with and engine.ext_health (the extension's state and one-line text)."""
    state = str((ext or {}).get("state") or "unpaired")
    paired = state != "unpaired"
    if mode == "auto":
        head = ("Auto mode is on, so jobs on the sites that apply by themselves are submitted when every required answer is "
                "known; the rest wait for you.")
    elif mode == "review":
        head = "Review mode is on, so jobs on these sites are filled and left for you to submit."
    else:
        return "Applying is off, so jobwatch only alerts you about jobs on every site below, and you start any application yourself."
    if browser_missing and not paired:
        tail = "No browser is installed for jobwatch to fill forms with and the extension is not paired, so nothing can be filled yet."
    elif browser_missing:
        tail = "No browser is installed on this computer, so forms are filled by the extension only. %s." % _text(ext)
    elif paired:
        tail = "Browser extension: %s." % _text(ext)
    else:
        tail = "The browser extension is not paired, so jobwatch's own browser fills the forms."
    return _join(head, tail)


def _text(ext: Mapping[str, Any]) -> str:
    return str((ext or {}).get("text") or "not paired").rstrip(".")


def for_job(job: Mapping[str, Any], linkedin: bool = False, sessions: Mapping[str, str] = None) -> SiteRow:
    """The row that describes how jobwatch handles one job's site: a deny-listed link is the signed-in session's row while its
    site is on, "Never touched" once the owner dismissed it (or when it is no signed-in site), else "Asks you to sign in"; a job
    of a `host:` site that is on is the signed-in session's row; then the vendor's row for its source (made alert-only when the
    job's own page is on a hard-stop host) and an alert-only row for a source it does not know. `sessions`: sessions.states
    (None reads as every site "off")."""
    j = dict(job or {})
    states = dict(sessions or {})
    linkedin = bool(linkedin) or states.get("linkedin") == "on"
    if linkedin and str(j.get("source") or "") == "linkedin":
        return _linkedin_row()
    site = ext_queue.off_limits(j)
    if site:
        key = _board_key(site)
        state = states.get(key, "off") if key else "dismissed"
        if state == "on" and key != "linkedin":
            return SiteRow(key, site, SIGNED_IN, HOW[SIGNED_IN], SIGNED_IN_NOTES, (site,))
        if state == "dismissed" or (key == "linkedin" and linkedin):
            return replace(_never_row(), label=site, notes=_join(NEVER_NOTES, DISMISSED_NOTE if key else ""))
        return SiteRow(key, site, ASKS, HOW[ASKS], ASKS_NOTES, (site,))
    key = _sessions().site_for_job(j)
    if key and states.get(key) == "on":
        return SiteRow(key, _sessions().label_of(key), SIGNED_IN, HOW[SIGNED_IN], SIGNED_IN_NOTES, (key,))
    source = str(j.get("source") or "")
    row = next((r for r in site_levels() if source and source in r.sources and r.level in (APPLIES, FILLS, ALERT)), None)
    if row is None:
        return SiteRow(source or "unknown", label_of(source) if source else "This site", ALERT, HOW[ALERT],
                       _join(NO_FORM_FILLER, ALERT_NOTES), (source,) if source else ())
    verdict, why = runner.preflight(j)
    if verdict == "alert" and row.level != ALERT:
        return replace(row, level=ALERT, how=HOW[ALERT], notes=_join(_sentence(why), ALERT_NOTES))
    return row
