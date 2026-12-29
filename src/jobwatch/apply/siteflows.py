"""Site flows of the signed-in lane (docs/SESSIONS.md, "Site flows", binding): from a job page open in the owner's signed-in
window to the application, which the generic applier (apply/generic.py) fills.

* `run(page, job, answers, *, site, auto_submit, practice, on_event, on_record, should_stop, check_job, expected_url, store)`
  -> Result, never raises. The page must still be on the job's own site (`expected_url`, default the job's own address) and show
  this job (the site's job id of the address), else NEEDS_HUMAN and nothing is read, typed or pressed. It reads the posting (its
  JSON-LD JobPosting, else its one heading outside the page's top bar) and hands it to check_job first, then finds the job's
  own Apply control (`pick`) and follows flow_for(site): a known board's row of FLOWS, a `host:` key on myworkdayjobs.com
  "workday", on icims.com "icims", any other site the generic rules alone. No readable title: Auto leaves the last step to you.
* The Apply control, on every site: never inside the page's navigation or its own header and footer (a header holding the job's
  own title, or one inside sectioning content, is the job's, as on Glassdoor; a logo heading is not), never inside another
  job's card (the part of the page around a link to another job of the site: sitesearch's job link rules, else a job-like
  path), never inside a list item or article that links elsewhere on the site, never a control whose words say similar, all,
  bulk, save, share, refer, alert, follow, subscribe, sign in, log in or register (nor generic._NEVER_RE: back, cancel, apply
  with ...). Where a site's own selector (Flow.apply_css) matches, word matches do not count. Only provable copies count once:
  links to one address, Wellfound's buttons with one target, Cutshort's own selector (its recorded page shows two). Exactly
  one, else NEEDS_HUMAN; "Applied" on the job's own control or its own status (never a tab, a menu, a count, a link to another
  page or a list item elsewhere): SKIPPED (never another card's Apply); only "Sign in to apply": signed out.
* The probe, on every site (no site's signed-in apply flow was ever seen): its first automatic submission is its probe
  (`probe_due`, `probe_result`); when it ends unconfirmed or needing you after a press that may have sent, jobwatch fills and
  leaves the last step to you there until `probe_reset` (you applied to one there, or turned the site on again). Unverified
  sites (UNVERIFIED and every `host:` key) also press or submit only when the one Apply control sits in the job's main area
  and the address names this job.
* What the one control does: a link to another site -> Result.external (the lane routes it); a same-site link the site is known
  to open its application with (Flow.get_re; Wellfound's "target") -> a GET, never a submission, then the tenant's steps and
  generic.apply_page; anything else may apply by itself when pressed (one-click unknown): practice and review mode never press
  it ("ready: press Apply yourself"); Auto mode: generic.one_click (the "submitting" record first, one press, SUBMITTED only on
  the site's own applied wording after a form request, a form that opens goes to apply_page, else UNCONFIRMED). A press after
  which only a form, a sign-in box or a password field showed and no form request was seen sent nothing: the "nothing_sent"
  record follows (a sign-in box: signed out); one that led to a posting on a vendor jobwatch fills: Result.external too.
* Any page the job's address, a GET or a press landed on that is a posting of a vendor jobwatch fills (`vendor_url`):
  Result.external with that address.
* Workday tenants (myworkdayjobs.com and myworkdaysite.com): the Apply link (<posting>/apply) by GET, then in Auto mode "Apply
  Manually" (a navigation choice; never "Autofill with Resume", which uploads the resume before jobwatch has read the form,
  never "Use My Last Application", which carries over answers the owner did not give for this job), then the wizard with
  generic's step words (Save and Continue, Next, Review) and its final Submit; practice, review and a hand-over stop at that
  start page and press nothing (FILLED CHOICE_YOURS_NOTE). A sign-in or create-account page: signed out (the owner signs in
  or creates that tenant's account).
* iCIMS tenants: the Apply link by GET (a same-site frame holding the form is opened by GET too); a DNS or connection failure on
  an icims.com host is OFFLINE_NOTE (ERROR, nothing pressed), never a failed application; a sign-in page: signed out.
* UNVERIFIED: the boards whose job pages could not be seen at all (bot walls): only the generic rules apply there.
"""
from __future__ import annotations

import html as _html
import json
import re
from datetime import datetime
from typing import Any, Callable, Dict, List, NamedTuple, Optional, Pattern, Set, Tuple
from urllib.parse import parse_qsl, urljoin, urlsplit, urlunsplit

from .. import sessions
from . import generic, runner, sitesearch
from . import linkedin as _li

UNVERIFIED = frozenset(("linkedin", "naukri", "indeed"))
MAX_LINKS = 3000
MAX_CONTROLS = 60
GOTO_TIMEOUT_MS = 60000

MANY_NOTE = ("missing: jobwatch could not tell which Apply control belongs to this job ({n} on the page); open the posting and "
             "apply yourself [needs review]")
NONE_NOTE = "missing: jobwatch found no Apply control for this job on the page; open the posting and apply yourself [needs review]"
NO_ADDRESS_NOTE = ("missing: the Apply button leads to the employer's own site without showing its address; open the posting and "
                   "apply there yourself [needs review]")
STAYED_NOTE = ("missing: the Apply link said it leads to the employer's site but stayed on {label}; open the posting and apply "
               "yourself [needs review]")
EXTERNAL_NOTE = "the Apply button leads to {host}"
LANDED_NOTE = "the job's page moved to {host}, whose forms jobwatch fills"
APPLIED_NOTE = "{label} shows you already applied to this job"
OFFLINE_NOTE = "{host} is offline right now (its address does not answer), so nothing was sent; jobwatch tries again later"
TENANT_SIGNIN_NOTE = ("{host} asks you to sign in or to create your account for this employer. Sign in or create it yourself in "
                      "jobwatch's {host} window (Settings, Signed-in sites, Sign in), then press I'm signed in; in Auto mode jobwatch "
                      "tries this job again by itself. jobwatch never creates accounts and never types or stores passwords.")
CHOICE_NOTE = ("missing: the Workday 'Apply Manually' choice could not be pressed, so nothing was filled; open the posting and "
               "apply yourself [needs review]")
CHOICE_YOURS_NOTE = ("ready for you: the Workday application starts with its 'Apply Manually' choice; jobwatch pressed nothing, "
                     "so that choice and the form are yours")
OTHER_JOB_NOTE = ("missing: the site showed a different job at this job's address, so nothing was filled or pressed; open the "
                  "posting and apply yourself [needs review]")
CHANGED_NOTE = generic.CHANGED_NOTE
UNREAD_NOTE = ("ready for you: jobwatch could not read this job's title on its page, so it did not send the application; check "
               "the page and finish it yourself")
UNSURE_NOTE = ("ready for you: on {label} jobwatch sends an application by itself only when the page shows one Apply control "
               "for this job in its main part and its address names this job; check the page and finish it yourself")
HANDOVER_NOTE = ("ready for you: jobwatch's first application on {label} could not be confirmed, so there it fills and leaves the "
                 "last step to you until you apply to one there yourself or turn {label} on again")
HOST_OPENS_NOTE = "jobwatch opens {host} in its own window; sign in there if it asks you to"
PROBE_PREFIX = "siteprobe:"


class Result(NamedTuple):
    status: str
    note: str
    external: str = ""        # the job's Apply control leads to this address on another site
    pause: bool = False       # a security check showed: the lane pauses the site
    signed_out: bool = False  # the site's window is not signed in


class Flow(NamedTuple):
    key: str
    apply_css: Tuple[str, ...] = ()           # the job's own Apply control as the recon saw it
    title_css: Tuple[str, ...] = ("h1",)      # the job's own heading (another job's card never reaches past it)
    get_re: Optional[Pattern[str]] = None     # a same-site Apply link (path and query) that opens the application by GET
    target: bool = False                      # Wellfound: the Apply button opens <job address>?autoOpenApplication=true
    seen: str = ""


# What the signed-out recon of 2026-12-28 saw (no signed-in page of any of them was seen).
FLOWS: Dict[str, Flow] = {f.key: f for f in (
    Flow("instahyre", ('button[id="job_details_top"]',),
         seen='job page: button#job_details_top "Apply now" (signed out it opens a sign-up box)'),
    Flow("wellfound", ("button[data-job-apply]",), target=True,
         seen='job page: two button[data-job-apply] "Apply Now" going to <job address>?autoOpenApplication=true'),
    Flow("cutshort", ('button[label="Apply to this job"]',),
         seen='job page: "Apply to this job" buttons without an address; "Apply now" on the similar-job cards'),
    Flow("glassdoor", ('button[data-test="easyApply"]',),
         seen='search page detail pane: button[data-test=easyApply] "Sign in to apply"; the job page itself was blocked'),
    Flow("workday", ('a[data-automation-id="adventureButton"]',), ('[data-automation-id="jobPostingHeader"]', "h1"),
         get_re=re.compile(r"/apply/?(?:[?#]|$)", re.I),
         seen='posting: a[data-automation-id=adventureButton] "Apply" linking to <posting>/apply; Sign In in the top bar'),
    Flow("icims", get_re=re.compile(r"[?&]mode=apply(?:[&#]|$)|/apply/?(?:[?#]|$)", re.I),
         seen="the tenant host did not resolve (vendor outage); the apply address shape was read from an employer's page"),
    Flow("linkedin"), Flow("naukri"), Flow("indeed"),
)}
GENERIC = Flow("")

_TAIL = r"\s*[!.>\u203a\u2192]*\s*$"
APPLY_RE = re.compile(r"^\s*(?:easy |quick |one[- ]click )?(?:apply|apply now|apply for this (?:job|position|role)(?: online)?|"
                      r"apply to this (?:job|position|role)|apply here|apply online|start (?:your |my )?application|"
                      r"i.?m interested)" + _TAIL, re.I)
EXTERNAL_RE = re.compile(r"^\s*(?:apply|continue)\s+(?:now\s+)?(?:on|at|to)\s+(?:the\s+)?(?:company|employer|recruiter)(?:.s)?\s+"
                         r"(?:own\s+)?(?:site|website|page|careers? (?:site|page))" + _TAIL + r"|^\s*apply externally" + _TAIL, re.I)
SIGN_IN_RE = re.compile(r"\b(?:sign ?in|log ?in|sign ?up|register|join)(?: now)? to apply\b", re.I)
NEVER_RE = re.compile(r"\b(?:similar|all|bulk|save[ds]?|saving|share|refer(?:ral)?|alerts?|follow|subscribe|sign ?in|log ?in|"
                      r"login|sign ?up|register|registration)\b", re.I)
APPLIED_RE = re.compile(r"^\s*(?:already applied|applied(?!\s+jobs?\b)|you(?:.ve| have)? applied|application (?:sent|submitted|received))\b",
                        re.I)
MANUAL_RE = re.compile(r"^\s*apply manually\s*$", re.I)
OFFLINE_RE = re.compile(r"net::ERR_(?:NAME_NOT_RESOLVED|NAME_RESOLUTION_FAILED|CONNECTION_(?:REFUSED|TIMED_OUT|RESET|CLOSED|FAILED)|"
                        r"ADDRESS_UNREACHABLE)\b")
_PREFILTER = r"appl|interested"
_SIGNIN_PATH_RE = re.compile(r"/(?:login|log-in|logon|signin|sign-in|sign_in|signup|sign-up|register|createaccount|create-account)"
                             r"(?=[/?#]|$)", re.I)
_SIGNIN_HEAD_RE = re.compile(r"^\s*(?:candidate |applicant )?(?:sign ?in|log ?in|login|sign ?up|register|create (?:an |your )?"
                             r"account)\b", re.I)
_NOT_SIGNIN_RE = re.compile(r"\b(?:alerts?|newsletter|updates|talent community)\b", re.I)
_JOBISH_RE = re.compile(r"/(?:jobs?|job-listing|careers?|positions?|openings?|vacanc(?:y|ies)|postings?|requisitions?)/[^/?#]+|"
                        r"/job-\d+", re.I)
_LANG_RE = re.compile(r"^(?:/[a-z]{2}(?:[-_][a-z]{2})?)+(?=/)", re.I)
_ID_RE = re.compile(r"(?<!\d)\d{5,}(?!\d)")
_ID_PARAM_RE = re.compile(r"^(?:id|jid|jobid|job_id|gh_jid|reqid|req_id|requisitionid|requisition_id|postingid|posting_id|"
                          r"jobpostingid|jl|jk|currentjobid)$", re.I)
_TARGET_RE = re.compile(r"""['"]((?:https?://|/)[^'"\s]+)['"]""")
_SIGNED_OUT_RE = re.compile("^" + re.escape(generic.SIGNED_OUT_NOTE).replace(re.escape("{host}"), ".+") + "$")
_COUNT_RE = re.compile(r"\d")
_PAUSE_NOTES = (runner.CAPTCHA_PAGE_NOTE, generic.CODE_NOTE, generic.SECURITY_NOTE)

# One pass over the page: its links, the job's heading, the places another job's card stops at, and every control that may be
# an Apply control (marked data-jw-apply="<n>" so it can be pressed later). Element ids are positions in `chain` lists, self first.
_FACTS_JS = r"""(cfg) => {
  const ids = new Map();
  const id = (n) => { let v = ids.get(n); if (v === undefined) { v = ids.size; ids.set(n, v); } return v; };
  const chain = (el) => { const out = []; for (let n = el; n && n.nodeType === 1; n = n.parentElement) out.push(id(n)); return out; };
  const clean = (s) => String(s || '').replace(/\s+/g, ' ').trim();
  const all = (s) => { try { return Array.from(document.querySelectorAll(s)); } catch (e) { return []; } };
  const shown = (el) => {
    const r = el.getBoundingClientRect();
    if (r.width < 2 || r.height < 2) return false;
    if (typeof el.checkVisibility === 'function' && !el.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true })) return false;
    const s = getComputedStyle(el);
    return s.visibility !== 'hidden' && s.display !== 'none' && !el.closest('[aria-hidden="true"], [inert]');
  };
  const LAND = 'nav, [role="banner"], [role="contentinfo"], [role="navigation"], [role="search"]';
  const TABS = '[role="tab"], [role="tablist"], [role="menu"], [role="menubar"], [role="menuitem"]';
  const SECT = 'article, aside, main, nav, section, [role="main"], [role="article"], [role="region"]';
  for (const n of all('[data-jw-apply]')) n.removeAttribute('data-jw-apply');
  const links = all('a[href]').slice(0, cfg.max_links).map((a) => ({ href: String(a.href || ''), chain: chain(a) }));
  const heads = cfg.title_css.flatMap((s) => all(s)).slice(0, 20);
  const titles = heads.map(chain);
  // A header or footer is page chrome unless it sits inside sectioning content or holds a heading with the job's own title
  // (a logo in an h1 is chrome).
  const own = clean(cfg.title).toLowerCase();
  const titled = (h) => own.length >= 3 && clean(h.innerText || h.textContent).toLowerCase().includes(own);
  const chrome = (el) => {
    if (el.closest(LAND)) return true;
    for (let n = el.closest('header, footer'); n; n = n.parentElement ? n.parentElement.closest('header, footer') : null) {
      if (!(n.parentElement && n.parentElement.closest(SECT)) && !heads.some((h) => n.contains(h) && titled(h))) return true;
    }
    return false;
  };
  const has_main = all('main, [role="main"]').length > 0;
  const stops = [document.body, document.documentElement, ...all('main, [role="main"]')].filter(Boolean).map(id);
  const words = new RegExp(cfg.words, 'i');
  const css = new Set(cfg.css.flatMap((s) => all(s)));
  const seen = new Set(), controls = [];
  const take = (el, mine) => {
    if (seen.has(el) || controls.length >= cfg.max_controls) return;
    seen.add(el);
    const text = clean(el.innerText || el.textContent || el.value).slice(0, 200);
    const aria = clean(el.getAttribute('aria-label')).slice(0, 200), title = clean(el.getAttribute('title')).slice(0, 200);
    if (!mine && !words.test([text, aria, title].join(' '))) return;
    const n = controls.length, tag = el.tagName.toLowerCase(), item = el.closest('li, [role="listitem"], article, [role="article"]');
    el.setAttribute('data-jw-apply', String(n));
    controls.push({ n, chain: chain(el), tag, text, aria, title, css: mine,
                    href: tag === 'a' && el.hasAttribute('href') ? String(el.href || '') : '', raw_href: el.getAttribute('href') || '',
                    target: el.getAttribute('target') || '', chrome: chrome(el), shown: shown(el),
                    disabled: Boolean(el.disabled) || el.getAttribute('aria-disabled') === 'true', item: item ? id(item) : -1,
                    go: el.getAttribute('data-apply-target') || el.getAttribute('onclick') || '',
                    main: Boolean(el.closest('main, [role="main"]')),
                    tab: Boolean(el.closest(TABS)) });
  };
  for (const el of css) take(el, true);
  for (const el of all('button, a[href], [role="button"], [role="link"], input[type="submit"], input[type="button"]')) take(el, false);
  return { url: String(location.href), links, titles, stops, controls, has_main };
}"""

# The job's headings, each with `chrome`: inside the navigation or a landmark, or in a header or footer outside sectioning
# content (a top bar whose logo is an h1).
_DETAILS_JS = r"""(css) => {
  const clean = (s) => String(s || '').replace(/\s+/g, ' ').trim();
  const SECT = 'article, aside, main, nav, section, [role="main"], [role="article"], [role="region"]';
  const chrome = (el) => {
    if (el.closest('nav, [role="banner"], [role="contentinfo"], [role="navigation"], [role="search"]')) return true;
    for (let n = el.closest('header, footer'); n; n = n.parentElement ? n.parentElement.closest('header, footer') : null) {
      if (!(n.parentElement && n.parentElement.closest(SECT))) return true;
    }
    return false;
  };
  const heads = [];
  for (const s of css) { try { for (const n of document.querySelectorAll(s)) { const t = clean(n.innerText || n.textContent);
    if (t) heads.push({ text: t.slice(0, 300), chrome: chrome(n) }); } } catch (e) {} }
  return { ld: Array.from(document.querySelectorAll('script[type="application/ld+json"]')).slice(0, 12)
             .map((s) => String(s.textContent || '').slice(0, 300000)), heads: heads.slice(0, 6) };
}"""


def flow_for(site: str) -> Flow:
    """FLOWS[site]; a Workday (myworkdayjobs.com, myworkdaysite.com) or iCIMS tenant (`host:` key) is "workday" / "icims";
    anything else GENERIC."""
    f = FLOWS.get(str(site or ""))
    if f is not None:
        return f
    host = str(site)[5:] if str(site or "").startswith("host:") else ""
    if host.endswith((".myworkdayjobs.com", ".myworkdaysite.com")):
        return FLOWS["workday"]
    if host == "icims.com" or host.endswith(".icims.com"):
        return FLOWS["icims"]
    return GENERIC


def offline(error: Any, url: str) -> bool:
    """A DNS or connection failure (`error`, as the browser words it) while opening `url` on an icims.com host: the vendor is
    offline, which is no failed application."""
    host = runner._hostname(url)
    return (host == "icims.com" or host.endswith(".icims.com")) and bool(OFFLINE_RE.search(str(error or "")))


def signed_out_note(site: str) -> str:
    if site.startswith("host:") and flow_for(site).key in ("workday", "icims"):
        return TENANT_SIGNIN_NOTE.format(host=sessions.label_of(site))
    return sessions.signed_out_note(site)


def sign_in_hint(site: str) -> str:
    """What to say about signing in to `site` before any of its pages said so: a `host:` site that is no Workday or iCIMS tenant
    may need no sign-in at all (HOST_OPENS_NOTE); "" for the boards and the tenants, which do."""
    s = str(site or "")
    return HOST_OPENS_NOTE.format(host=sessions.label_of(s)) if s.startswith("host:") and flow_for(s) is GENERIC else ""


def vendor_url(url: str) -> str:
    """`url` when it is a posting of a vendor jobwatch fills (https, apply/linkedin.fillable_vendor), else "": the lane hands
    such a job to the apply queue (Result.external) instead of leaving it to you."""
    u = str(url or "")
    return u if u and _li.fillable_vendor(u) else ""


# ------------------------------------------------------------------------------------------------------- the posting
def _strip(s: Any) -> str:
    return re.sub(r"\s+", " ", _html.unescape(re.sub(r"<[^>]+>", " ", _html.unescape(str(s or ""))))).strip()


def _place(loc: Any) -> str:
    loc = loc[0] if isinstance(loc, list) and loc else loc
    addr = loc.get("address") if isinstance(loc, dict) else None
    if not isinstance(addr, dict):
        return ""
    country = addr.get("addressCountry")
    country = country.get("name") if isinstance(country, dict) else country
    parts = [_strip(x) for x in (addr.get("addressLocality"), addr.get("addressRegion"), country)]
    return ", ".join(dict.fromkeys(p for p in parts if p))[:300]


def details_of(raw: Any, title: str = "") -> Dict[str, str]:
    """Pure: _DETAILS_JS's answer -> {title, company, location, description} ("" where unknown). One JSON-LD JobPosting, else the
    job's heading when the page shows exactly one outside its top bar and navigation (a heading there counts only when it holds
    the job's known `title`)."""
    raw = raw if isinstance(raw, dict) else {}
    posts = []
    for t in (raw.get("ld") or [])[:12]:
        try:
            data = json.loads(str(t))
        except ValueError:
            continue
        for obj in sitesearch._ld_items(data):
            kind = obj.get("@type")
            if kind == "JobPosting" or (isinstance(kind, list) and "JobPosting" in kind):
                posts.append(obj)
    out = {"title": "", "company": "", "location": "", "description": ""}
    if len(posts) == 1:
        p, org = posts[0], posts[0].get("hiringOrganization")
        out.update(title=_strip(p.get("title"))[:300], company=_strip(org.get("name") if isinstance(org, dict) else org)[:300],
                   location=_place(p.get("jobLocation")), description=_strip(p.get("description"))[:20000])
    shown = []
    for h in raw.get("heads") or []:
        text = _strip(h.get("text") if isinstance(h, dict) else h)
        if text and not (isinstance(h, dict) and h.get("chrome") and not generic.titled(text, title)):
            shown.append(text)
    heads = list(dict.fromkeys(shown))
    if not out["title"] and len(heads) == 1:
        out["title"] = heads[0][:300]
    return out


def read_details(page, flow: Flow = GENERIC, title: str = "") -> Dict[str, str]:
    try:
        raw = page.evaluate(_DETAILS_JS, list(flow.title_css))
    except Exception:
        raw = None
    return details_of(raw, title)


# ---------------------------------------------------------------------------------------------------- the Apply control
class Choice(NamedTuple):
    kind: str                                  # "one" | "none" | "many" | "signed_out" | "applied"
    control: Optional[Dict[str, Any]] = None
    count: int = 0
    main: bool = True                          # "one": the page has no main landmark, or the control sits inside it


def _no_fragment(url: str) -> str:
    return str(url or "").split("#", 1)[0]


def _job_key(href: str, start: str, site: str) -> str:
    """"id:<site id>" (sitesearch's job link rule of a known board), "path:<path>" (a job-like path, with its id parameters such
    as ?id= or ?gh_jid= when it has any), "" for anything else."""
    if not href or not generic.same_site(href, start):
        return ""
    a = sitesearch.ADAPTERS.get(site)
    sid = a.site_id(href) if a is not None else ""
    if sid:
        return "id:" + sid
    try:
        parts = urlsplit(href)
        path = _LANG_RE.sub("", parts.path).rstrip("/")
        ids = sorted(f"{k.lower()}={v}" for k, v in parse_qsl(parts.query) if _ID_PARAM_RE.match(k) and v)
    except ValueError:
        return ""
    return "path:" + path.lower() + ("?" + "&".join(ids) if ids else "") if _JOBISH_RE.search(path) else ""


def own_keys(job: Dict[str, Any], start: str, site: str) -> Set[str]:
    """The job's own keys: its stored addresses and `start` (the address the job was opened at, never a page it moved to)."""
    return {k for k in (_job_key(u, start, site) for u in (start, job.get("url"), job.get("apply_url")) if u) if k}


def _number(path: str) -> Optional[Tuple[str, List[str]]]:
    """The last 5+ digit number of a path and the segments after the one holding it ("/jobs/30031/apply" -> 30031, ["apply"])."""
    segs = [s for s in path.split("?", 1)[0].split("/") if s]
    for i in range(len(segs) - 1, -1, -1):
        found = _ID_RE.findall(segs[i])
        if found:
            return found[-1], segs[i + 1:]
    return None


def _canon(key: str, own: Set[str]) -> str:
    """"self" for a link to this job (its own page, a page under it such as .../apply, or the job's own number with the same
    page after it, as /jobs/30031/apply for /jobs/30031-data-engineer), else `key`. A number shared further up the path (a
    company id) never makes another job this one."""
    if not key or key in own:
        return "self" if key else ""
    if key.startswith("path:"):
        p, n = key[5:], _number(key[5:])
        for o in own:
            if not o.startswith("path:"):
                continue
            if "?" not in p and "?" not in o and (p.startswith(o[5:] + "/") or o[5:].startswith(p + "/")):
                return "self"
            m = _number(o[5:])
            if n and m and n[0] == m[0] and (n[1][:len(m[1])] == m[1] or m[1][:len(n[1])] == n[1]) and \
                    p.partition("?")[2] == o[5:].partition("?")[2]:
                return "self"
    return key


def same_job(url: str, start: str, site: str, own: Set[str]) -> Optional[bool]:
    """Is the page at `url` this job: True / False (the site's job id, or its job path, names another job) / None (the address
    names no job jobwatch can read)."""
    key = _job_key(url, start, site)
    kind = key.partition(":")[0]
    mine = {o for o in own if o.partition(":")[0] == kind}
    if not key or not mine:
        return None
    return _canon(key, mine) == "self"


# What may follow a job's own number in its address: the job's own pages ("/jobs/90001/apply", "/jobs/90001/thanks").
_JOB_PAGE_SEG_RE = re.compile(r"^(?:apply|application|applications|applied|thanks|thank[-_]?you|confirmation|confirm|submit|"
                              r"submitted|success|done|complete|view|details|received|"
                              r"application[-_](?:received|submitted|sent))$",
                              re.I)


def _ids(key: str) -> Set[str]:
    """The job ids an address key names: an "id:" key itself, else the numbers of its id parameters (?jobId=90001) and the
    last 5+ digit number of its path when only the job's own pages follow it (_JOB_PAGE_SEG_RE: "/jobs/90001-x/apply"); a
    number with other pages after it ("/company/55555/jobs/x") is a company's or a list's, no job id."""
    if key.startswith("id:"):
        return {key}
    if not key.startswith("path:"):
        return set()
    path, _, query = key[5:].partition("?")
    out: Set[str] = set()
    n = _number(path)
    if n and all(_JOB_PAGE_SEG_RE.match(seg) for seg in n[1]):
        out.add(n[0])
    for pair in query.split("&"):
        out.update(_ID_RE.findall(pair.partition("=")[2]))
    return out


def names_other_job(url: str, start: str, site: str, own: Set[str]) -> bool:
    """Does the page at `url` name another job of the site: a job address (_job_key) that is not this job's (_canon) and
    either names job ids (_ids) none of which is this job's, or, without ids to compare, is no confirmation address
    (runner.GENERIC_CONFIRM_URL_RE: /thank-you, /confirmation, /submitted, /thanks, /success). So "/jobs/thank-you" and this
    job's form at "/jobs/apply?jobId=<its id>" name no other job, and "/jobs/data-engineer-globex" or
    "/company/55555/jobs/data-engineer" (a company number shared with this job) do. Never while this job has no key of
    that kind."""
    key = _job_key(url, start, site)
    if not key or _canon(key, own) == "self":
        return False
    kind = key.partition(":")[0]
    same = [o for o in own if o.partition(":")[0] == kind]
    if not same:
        return False
    theirs = _ids(key)
    mine: Set[str] = set()
    for o in same:
        mine |= _ids(o)
    if theirs and mine:
        return not (theirs & mine)
    return not runner.GENERIC_CONFIRM_URL_RE.search(runner.urlsplit_path(url))


def _link(c: Dict[str, Any]) -> str:
    raw, href = str(c.get("raw_href") or "").strip(), str(c.get("href") or "")
    if c.get("tag") != "a" or not raw or raw.startswith("#") or raw.lower().startswith("javascript:"):
        return ""
    return href if href.lower().startswith(("http://", "https://")) else ""


def _name(c: Dict[str, Any]) -> str:
    return str(c.get("text") or c.get("aria") or c.get("title") or "")


def classify(c: Dict[str, Any]) -> str:
    """"apply" | "external" | "signin" | "applied" | "" (never pressed) from a control's words, aria-label and title."""
    name = _name(c)
    words = " ".join(str(c.get(k) or "") for k in ("text", "aria", "title")).strip()
    if EXTERNAL_RE.match(name):
        return "external"
    if SIGN_IN_RE.search(words):
        return "signin"
    if APPLIED_RE.match(name):
        return "applied"
    if NEVER_RE.search(words) or generic._NEVER_RE.search(words) or c.get("disabled"):
        return ""
    return "apply" if c.get("css") or APPLY_RE.match(name) else ""


def _action(c: Dict[str, Any], site: str = "", start: str = "") -> tuple:
    """What pressing `c` does, so that only provable copies count once: a link (its address), Wellfound's Apply (the address it
    is opened at), Cutshort's own selector (its recorded page shows two such buttons); any other control is its own element."""
    link = _link(c)
    if link:
        return "link", _no_fragment(link)
    if c.get("css") and flow_for(site).target:
        return "link", _no_fragment(_target(c, start))
    if c.get("css") and site == "cutshort":
        return ("cutshort",)
    return "element", c.get("n"), tuple(c.get("chain") or ())


def pick(facts: Any, *, site: str, start: str, own: Set[str]) -> Choice:
    """Pure: the job's one Apply control among _FACTS_JS's controls (see the module docstring)."""
    facts = facts if isinstance(facts, dict) else {}
    links = [(str(x.get("href") or ""), [int(i) for i in x.get("chain") or []]) for x in facts.get("links") or []
             if isinstance(x, dict)]
    titles = {int(i) for ch in facts.get("titles") or [] for i in ch}
    stops = {int(i) for i in facts.get("stops") or []}
    keyed = [(k, ch) for k, ch in ((_canon(_job_key(h, start, site), own), ch) for h, ch in links) if k and ch]
    under: Dict[int, Set[str]] = {}
    for k, ch in keyed:
        for node in ch:
            under.setdefault(node, set()).add(k)
    cards: Set[int] = set()
    for k, ch in keyed:
        if k == "self":
            continue
        card = ch[0]
        for parent in ch[1:]:
            if parent in stops or parent in titles or under.get(parent, set()) - {k}:
                break
            card = parent
        cards.add(card)
    controls = [c for c in facts.get("controls") or [] if isinstance(c, dict) and c.get("chain")]
    items = {int(c.get("item", -1)) for c in controls if int(c.get("item", -1)) >= 0}
    here = _no_fragment(start)
    elsewhere: Dict[int, Set[str]] = {}
    for h, ch in links:
        if not h.lower().startswith(("http://", "https://")) or _no_fragment(h) == here or not generic.same_site(h, start) \
                or _canon(_job_key(h, start, site), own) == "self":
            continue
        for node in ch:
            if node in items:
                elsewhere.setdefault(node, set()).add(_no_fragment(h))
    marks = {int(c["chain"][0]) for c in controls}
    found: Dict[str, List[Dict[str, Any]]] = {"apply": [], "external": [], "signin": [], "applied": [], "disabled": []}
    for c in controls:
        chain = [int(i) for i in c["chain"]]
        if c.get("chrome") or not c.get("shown") or cards.intersection(chain) or marks.intersection(chain[1:]):
            continue
        item = int(c.get("item", -1))
        if item >= 0 and item not in titles and elsewhere.get(item, set()) - {_no_fragment(_link(c))}:
            continue
        kind = classify(c)
        if kind:
            found[kind].append(c)
        elif c.get("disabled") and classify(dict(c, disabled=False)) == "apply":
            found["disabled"].append(c)           # the job's own Apply, greyed out: never a reason to press another one
    mine = any(c.get("css") for k in ("apply", "applied", "disabled") for c in found[k])
    applied = [c for c in found["applied"] if c.get("css") or (not mine and _own_status(c, titles, bool(facts.get("has_main"))))]
    if applied:
        return Choice("applied")                  # the job's own control says Applied: never another card's Apply
    cands = found["apply"] + found["external"]
    if any(c.get("css") for c in found["apply"]):
        cands = [c for c in found["apply"] if c.get("css")]
    unique: Dict[tuple, Dict[str, Any]] = {}
    for c in cands:
        unique.setdefault(_action(c, site, start), c)
    greyed = [c for c in found["disabled"] if c.get("css") or not mine]
    n = len(unique) + len({_action(c, site, start) for c in found["signin"]}) + len(greyed)
    if not unique:
        if found["signin"] and not greyed:
            return Choice("signed_out")
        return Choice("many", count=n) if n > 1 else Choice("none")
    if n > 1:
        return Choice("many", count=n)
    one = next(iter(unique.values()))
    return Choice("one", one, 1, not facts.get("has_main") or bool(one.get("main")))


def _own_status(c: Dict[str, Any], titles: Set[int], has_main: bool) -> bool:
    """An "Applied" control (no site selector) that is this job's own status: no tab or menu entry, no count ("Applied (3)"
    lists your applications), no link to another page, in no list item or article other than the job's own and, where the
    page has a main area, inside it."""
    item = int(c.get("item", -1))
    return not (c.get("tab") or _COUNT_RE.search(_name(c)) or _link(c) or (item >= 0 and item not in titles)
                or (has_main and not c.get("main")))


def facts(page, flow: Flow = GENERIC, title: str = "") -> Dict[str, Any]:
    raw = page.evaluate(_FACTS_JS, {"css": list(flow.apply_css), "title_css": list(flow.title_css), "words": _PREFILTER,
                                    "max_links": MAX_LINKS, "max_controls": MAX_CONTROLS, "title": str(title or "")})
    return raw if isinstance(raw, dict) else {}


# --------------------------------------------------------------------------------------------------------- the probe
def unverified(site: str) -> bool:
    """A site whose signed-in pages jobwatch never saw: UNVERIFIED, every `host:` site (and the bare generic rules)."""
    s = str(site or "")
    return not s or s in UNVERIFIED or s.startswith("host:")


def probe_state(store, key: str) -> str:
    """"due" (the site's next automatic application is its probe), "passed" (its probe was confirmed), "handover" (its probe
    ended unconfirmed or needing you after a press: jobwatch fills and leaves the last step to you there). Every site, the
    seven boards included (LinkedIn's own lane reads key "linkedin"): no site's signed-in apply flow was ever seen."""
    try:
        raw = store.get_setting(PROBE_PREFIX + str(key), {}) or {}
    except Exception:
        raw = {}
    st = raw.get("state") if isinstance(raw, dict) else None
    return st if st in ("passed", "handover") else "due"


def probe_due(store, key: str) -> bool:
    """The next automatic application on `key` is its probe (the first one jobwatch sends there by itself)."""
    return probe_state(store, key) == "due"


def may_submit(store, key: str) -> bool:
    """May Auto mode send an application by itself on `key` (False once its probe was not confirmed)."""
    return probe_state(store, key) != "handover"


def probe_result(store, key: str, status: str, pressed: bool = True) -> str:
    """The lane's report of an automatic run on `key` that pressed Apply, a step or Submit (`pressed`; a press the
    "nothing_sent" record cleared is none): the site's probe decides once.
    SUBMITTED -> "passed"; UNCONFIRMED, NEEDS_HUMAN or ERROR after a press -> "handover". Returns the state now."""
    st = probe_state(store, key)
    if st != "due" or not pressed:
        return st
    new = "passed" if status == "SUBMITTED" else "handover" if status in ("UNCONFIRMED", "NEEDS_HUMAN", "ERROR") else ""
    if not new:
        return st
    try:
        store.set_setting(PROBE_PREFIX + str(key), {"state": new, "status": str(status),
                                                    "at": datetime.now().isoformat(timespec="seconds")})
    except Exception:
        return st
    return new


def probe_reset(store, key: str) -> None:
    """You applied to one there yourself, or turned the site on again: its next automatic application is a probe again."""
    try:
        store.set_setting(PROBE_PREFIX + str(key), {"state": "due", "at": datetime.now().isoformat(timespec="seconds")})
    except Exception:
        pass


# ------------------------------------------------------------------------------------------------------------ the flow
def _quiet(level: str, message: str) -> None:
    pass


def run(page, job: Dict[str, Any], answers: Dict[str, Any], *, site: str = "", auto_submit: bool = False, practice: bool = False,
        on_event: Optional[Callable[[str, str], None]] = None, on_record: Optional[Callable[[str, Any], None]] = None,
        should_stop: Optional[Callable[[], bool]] = None,
        check_job: Optional[Callable[[Dict[str, str], str], Optional[Tuple[str, str]]]] = None, expected_url: str = "",
        store: Any = None, **_unused: Any) -> Result:
    """The job page `page` (open in the site's signed-in window) to its application, filled and, only with auto_submit outside
    practice, submitted. `expected_url`: the address the lane opened (default the job's own address); `store`: where the
    site's probe state is read (see probe_state). See the module docstring. Never raises."""
    on_event = on_event or _quiet
    try:
        return _run(page, dict(job or {}), answers or {}, str(site or ""), bool(auto_submit) and not practice, bool(practice),
                    on_event, on_record, should_stop, check_job, str(expected_url or ""), store)
    except runner._Stopped:
        on_event("warn", runner.STOPPED_NOTE)
        return Result("ERROR", runner.STOPPED_NOTE)
    except Exception as e:
        from .. import diagnostics
        diagnostics.log_exception("site flow", e)
        on_event("error", f"{type(e).__name__}: {e}")
        return Result("ERROR", f"{type(e).__name__}: {str(e)[:200]}")


def _result(status: str, note: str, site: str) -> Result:
    if status == "NEEDS_HUMAN" and _SIGNED_OUT_RE.match(note or ""):
        return Result(status, signed_out_note(site), signed_out=True)
    if generic.is_verify_note(note):          # a code control in this job's form: this job's own step, no site pause
        return Result(status, note)
    if status == "NEEDS_HUMAN" and (note in _PAUSE_NOTES or str(note).endswith(("[captcha]", "[code]"))):
        return Result(status, note, pause=True)
    return Result(status, note)


def on_site(url: str, expected: str, site: str) -> bool:
    """May the page at `url` be read, filled or pressed for a job of `site` opened at `expected`: the same site as that address
    (generic.same_site), or an address of the site itself (sessions.site_key)."""
    url = str(url or "")
    if not url or url == "about:blank":
        return False
    if generic.same_site(url, expected):
        return True
    key = sessions.site_key(url)
    return bool(key) and key == site


def _to_vendor(url: str, on_event, note: str = LANDED_NOTE) -> Result:
    host = runner._hostname(url) or "another site"
    on_event("info", f"the job leads to {host}, whose forms jobwatch fills")
    return Result("SKIPPED", note.format(host=host), external=url)


def _moved(page, on_event, what: str = "nothing was filled or pressed") -> Result:
    there = str(getattr(page, "url", "") or "")
    host = runner._hostname(there) or there[:80] or "a page that did not load"
    on_event("warn", f"the job's page moved to another site ({host}): left for you, {what}")
    return Result("NEEDS_HUMAN", runner.MOVED_NOTE.format(host=host))


def _expected(job: Dict[str, Any], page) -> str:
    return sessions.address(job) or str(job.get("apply_url") or job.get("url") or "") or str(getattr(page, "url", "") or "")


def _run(page, job, answers, site, submit, practice, on_event, on_record, should_stop, check_job, expected, store) -> Result:
    flow = flow_for(site)
    expected = expected or _expected(job, page)
    start = str(getattr(page, "url", "") or "")
    label = sessions.label_of(site) or runner._hostname(expected) or "the site"
    runner._check_stop(should_stop)
    if vendor_url(start) and not on_site(start, expected, site):
        return _to_vendor(start, on_event)
    if not on_site(start, expected, site):
        return _moved(page, on_event)
    own = own_keys(job, expected, site)
    this = same_job(start, expected, site, own)
    if this is False:
        on_event("warn", "the site showed a different job at this job's address: left for you, nothing was pressed")
        return Result("NEEDS_HUMAN", OTHER_JOB_NOTE)
    hold = ""                   # why Auto mode leaves the last step to you on this run
    if submit and store is not None and not may_submit(store, site):
        hold = HANDOVER_NOTE.format(label=label)
    elif submit and unverified(site) and this is not True:
        hold = UNSURE_NOTE.format(label=label)
    known = "" if sessions.placeholder(job) else str(job.get("title") or "")
    details = read_details(page, flow, known)
    titles = tuple(t for t in (str(job.get("title") or ""), details["title"]) if t)
    if check_job is not None and details["title"]:
        held = check_job(details, _li._notice_text(page, titles))
        if held:
            return Result(str(held[0]), str(held[1] or ""))
    if submit and not details["title"] and not hold:
        hold = UNREAD_NOTE
    job.update({k: details[k] for k in ("title", "company", "location") if details[k]})
    runner._check_stop(should_stop)
    # the stored title (a check page's own heading, "Oops!", read as the job's title would hide the page's words); a job
    # without one (a pasted link) uses the title read from the page
    check_titles = (known,) if known else tuple(t for t in (details["title"],) if t)
    if known and _near_title(known, details["title"]):
        check_titles += (details["title"],)             # "Backend Engineer" on the page of "Senior Backend Engineer"
    job_text = runner._body(page) or ""
    blocked = generic._blocked(page, job_text, check_titles)
    if blocked:
        return _result(blocked[0], blocked[1], site)
    title = details["title"] or known
    choice = pick(facts(page, flow, title), site=site, start=expected, own=own)
    if choice.kind == "one" and submit and unverified(site) and not choice.main and not hold:
        hold = UNSURE_NOTE.format(label=label)
    if hold and submit:
        submit = False
        on_event("info", hold)
    elif submit and store is not None and probe_due(store, site):
        on_event("info", f"jobwatch's first application on {label} by itself: it checks how this one ends before it sends "
                         "another there")
    got = _apply_choice(page, job, answers, flow, choice, titles, label, expected, own, title, submit=submit, practice=practice,
                        on_event=on_event, on_record=on_record, should_stop=should_stop, site=site, before=job_text,
                        store=store)
    if hold and got.status == "FILLED":
        return got._replace(note=hold)
    return got


def _apply_choice(page, job, answers, flow, choice: Choice, titles, label, expected, own, title, *, submit, practice, on_event,
                  on_record, should_stop, site, before: str = "", store: Any = None) -> Result:
    if choice.kind == "signed_out":
        on_event("warn", f"{label} asks you to sign in before applying: left for you")
        return Result("NEEDS_HUMAN", signed_out_note(site), signed_out=True)
    if choice.kind == "applied":
        return Result("SKIPPED", APPLIED_NOTE.format(label=label))
    if choice.kind == "none":
        return Result("NEEDS_HUMAN", NONE_NOTE)
    if choice.kind == "many":
        on_event("warn", f"{choice.count} Apply controls could belong to this job: left for you, nothing was pressed")
        return Result("NEEDS_HUMAN", MANY_NOTE.format(n=choice.count))
    c = choice.control or {}
    href = _link(c)
    if href and not generic.same_site(href, expected):
        host = runner._hostname(href) or "another site"
        on_event("info", f"the Apply button leads to {host}")
        return Result("SKIPPED", EXTERNAL_NOTE.format(host=host), external=href)
    if classify(c) == "external":
        if not href:
            return Result("NEEDS_HUMAN", NO_ADDRESS_NOTE)
        _open(page, href, on_record)
        there = str(getattr(page, "url", "") or "")
        if there and not generic.same_site(there, expected):
            return Result("SKIPPED", EXTERNAL_NOTE.format(host=runner._hostname(there) or "another site"), external=there)
        return Result("NEEDS_HUMAN", STAYED_NOTE.format(label=label))
    kw = dict(submit=submit, practice=practice, on_event=on_event, on_record=on_record, should_stop=should_stop, site=site,
              expected=expected, store=store)
    if flow.target and c.get("css"):
        _open(page, _target(c, str(getattr(page, "url", "") or "") or expected), on_record)
        return _application(page, job, answers, flow, titles, before=before, **kw)
    if flow.get_re is not None and href and flow.get_re.search(runner.urlsplit_path(href)):
        try:
            _open(page, href, on_record)
        except Exception as e:
            if offline(e, href):
                host = runner._hostname(href)
                on_event("warn", f"{host} does not answer (the site is offline): nothing was pressed, jobwatch tries again later")
                return Result("ERROR", OFFLINE_NOTE.format(host=host))
            raise
        return _application(page, job, answers, flow, titles, before=before, **kw)
    return _press(page, c, job, answers, flow=flow, own=own, title=title, **kw)


def _open(page, url: str, on_record) -> None:
    """A GET of `url` in the same window (opening a page, never a submission)."""
    runner._emit(on_record, "opened", {"url": url})
    page.goto(url, wait_until="domcontentloaded", timeout=GOTO_TIMEOUT_MS)
    generic._settled(page)


def _target(c: Dict[str, Any], start: str) -> str:
    """Wellfound: the address the Apply button goes to (its onclick), else the job's own address with autoOpenApplication."""
    go = str(c.get("go") or "").strip()
    m = None if go.startswith(("/", "http://", "https://")) else _TARGET_RE.search(go)
    there = urljoin(start, m.group(1) if m else go) if go else ""
    if there and generic.same_site(there, start) and "autoOpenApplication=true" in there:
        return there
    p = urlsplit(start)
    return urlunsplit((p.scheme, p.netloc, p.path, "autoOpenApplication=true", ""))


def _sign_in_page(page, titles: Tuple[str, ...]) -> bool:
    """A sign-in or create-account page: a sign-in address, a visible password field, sign-in wording or a sign-in heading."""
    if _SIGNIN_PATH_RE.search(urlsplit(str(getattr(page, "url", "") or "")).path):
        return True
    try:
        if generic.scan(page).meta.get("password"):
            return True
    except Exception:
        pass
    if runner.LOGIN_RE.search(runner._body(page) or ""):
        return True
    return any(_SIGNIN_HEAD_RE.match(p) and not _NOT_SIGNIN_RE.search(p) for p in _li._notice_text(page, titles).splitlines())


def _manual(page):
    """Workday's "Apply Manually" choice, or None when the page does not offer it."""
    for loc in (page.locator('[data-automation-id="applyManually"]'), page.get_by_role("button", name=MANUAL_RE),
                page.get_by_role("link", name=MANUAL_RE)):
        try:
            for i in range(min(loc.count(), 5)):
                if loc.nth(i).is_visible():
                    return loc.nth(i)
        except Exception:
            continue
    return None


def _near_title(stored: str, shown: str) -> bool:
    """Is the title the page shows a near copy of the stored one: the words of one hold all of the other's, at least two
    ("Backend Engineer" for "Senior Backend Engineer (Remote)"), never a check page's own heading such as "Oops!"."""
    a, b = set(runner._norm(stored).split()), set(runner._norm(shown).split())
    return min(len(a), len(b)) >= 2 and (a <= b or b <= a)


def _application(page, job, answers, flow: Flow, titles, *, submit, practice, on_event, on_record, should_stop, site,
                 expected, before: str = "", store: Any = None) -> Result:
    """After the GET that opened the application: the tenant's own steps, then generic.apply_page. The page must still be on
    the job's site before anything is chosen or typed. `before` (the job page's text) tells what the new page brought: the
    site's chrome on both is never read as a check (runner._gate)."""
    runner._check_stop(should_stop)
    here = str(getattr(page, "url", "") or "")
    if not on_site(here, expected, site):
        return _to_vendor(here, on_event) if vendor_url(here) else _moved(page, on_event)
    blocked = generic._blocked(page, runner._body(page) or "", titles, before)
    if blocked:
        return _result(blocked[0], blocked[1], site)
    if flow.key == "icims":
        framed = runner._form_frame_url(page)
        if framed and generic.same_site(framed, expected):
            try:
                _open(page, framed, on_record)
            except Exception as e:
                if offline(e, framed):
                    return Result("ERROR", OFFLINE_NOTE.format(host=runner._hostname(framed)))
                raise
            here = str(getattr(page, "url", "") or "")
            if not on_site(here, expected, site):
                return _to_vendor(here, on_event) if vendor_url(here) else _moved(page, on_event)
    choice = _manual(page) if flow.key == "workday" and not _password(page) else None
    if choice is not None and not submit:       # practice, review and a hand-over press nothing, not even this choice
        on_event("info", "Workday shows its start page: choosing Apply Manually and the form are left for you")
        return Result("FILLED", f"{generic._practice_note()}; {CHOICE_YOURS_NOTE}" if practice else CHOICE_YOURS_NOTE)
    if choice is not None:
        runner._check_stop(should_stop)
        on_event("info", "choosing Apply Manually (jobwatch reads and answers every question itself)")
        try:
            choice.click(timeout=runner.ACTION_TIMEOUT_MS)
        except Exception as e:
            on_event("warn", f"'Apply Manually' could not be pressed ({type(e).__name__}): left for you")
            return Result("NEEDS_HUMAN", CHOICE_NOTE)
        generic._settled(page)
        here = str(getattr(page, "url", "") or "")
        if not on_site(here, expected, site):
            return _to_vendor(here, on_event) if vendor_url(here) else _moved(page, on_event)
    if _sign_in_page(page, titles):
        on_event("warn", f"{runner._hostname(here) or 'the site'} shows a sign-in or create-account page: left for you")
        return Result("NEEDS_HUMAN", signed_out_note(site), signed_out=True)
    status, note = generic.apply_page(page, job, answers, auto_submit=submit, practice=practice, on_event=on_event,
                                      on_record=on_record, should_stop=should_stop, expected_url=expected, before_text=before,
                                      store=store)
    return _result(status, note, site)


def _password(page) -> bool:
    try:
        return bool(generic.scan(page).meta.get("password"))
    except Exception:
        return False


_SAME_KEYS = ("n", "tag", "text", "aria", "title", "href", "css", "main", "go")


def _still(page, flow: Flow, c: Dict[str, Any], *, site: str, expected: str, own: Set[str], title: str) -> bool:
    """Right before the press: the page is still this job on its site and the job's one Apply control is the same one (the
    same words, address and position among the page's Apply controls). Its mark is set again on that control."""
    try:
        here = str(getattr(page, "url", "") or "")
        if not on_site(here, expected, site) or same_job(here, expected, site, own) is False:
            return False
        again = pick(facts(page, flow, title), site=site, start=expected, own=own)
    except Exception:
        return False
    d = again.control or {}
    return again.kind == "one" and all(d.get(k) == c.get(k) for k in _SAME_KEYS)


def _press(page, c: Dict[str, Any], job, answers, *, submit, practice, on_event, on_record, should_stop, site, expected, flow,
           own, title, store: Any = None) -> Result:
    """A control whose press may itself apply (one-click unknown): generic.one_click, which never presses it in practice or
    review mode, looks again that it is the same control (`_still`) and writes the "submitting" record before its one press."""
    loc = page.locator('[data-jw-apply="%d"]' % int(c.get("n", -1)))
    if _link(c) and c.get("target"):
        try:
            loc.evaluate("e => e.removeAttribute('target')")      # the page opens in jobwatch's window, not a new tab
        except Exception:
            pass
    sent = runner._Watch(lambda addr: True, "")
    sent.current = page
    if submit:
        sent.arm(str(getattr(page, "url", "") or ""))
    seen: Dict[str, str] = {}
    try:
        status, note = generic.one_click(page, loc, auto_submit=submit, practice=practice, on_record=on_record, on_event=on_event,
                                         should_stop=should_stop, job=job, answers=answers, expected_url=expected,
                                         same=lambda: _still(page, flow, c, site=site, expected=expected, own=own, title=title),
                                         seen=seen, store=store)
    finally:
        runner._listen(page, sent._request, False)
    there = vendor_url(seen.get("left", "")) if status == "NEEDS_HUMAN" and not sent.sent() else ""
    if there:
        runner._emit(on_record, "nothing_sent", {"url": there, "why": "vendor"})
        return _to_vendor(there, on_event, EXTERNAL_NOTE)
    if submit and status == "UNCONFIRMED" and not sent.sent() and _password(page):
        on_event("warn", "pressing Apply showed a sign-in box and nothing was sent: left for you")
        runner._emit(on_record, "nothing_sent", {"url": str(getattr(page, "url", "") or ""), "why": "sign-in"})
        return Result("NEEDS_HUMAN", signed_out_note(site), signed_out=True)
    if status == "UNCONFIRMED" and not generic.is_verify_note(note) and \
            any(p in note for p in _PAUSE_NOTES + ("[captcha]", "[code]")):
        return Result(status, note, pause=True)
    return _result(status, note, site)


__all__ = ["FLOWS", "GENERIC", "OFFLINE_NOTE", "Result", "UNVERIFIED", "classify", "details_of", "facts", "flow_for", "may_submit",
           "offline", "on_site", "own_keys", "pick", "probe_due", "probe_reset", "probe_result", "probe_state", "read_details",
           "run", "same_job", "sign_in_hint", "signed_out_note", "unverified", "vendor_url"]
