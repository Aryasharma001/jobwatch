"""Job-board search links: pure URL building for boards jobwatch never reads.

The user's own browser opens each link when they click it. Nothing here makes a request or imports the network layer; the only
inputs are a few search words, a place and a time window, all cleaned and percent-encoded before they reach a URL.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, replace
from typing import Any, Dict, List, Mapping, Optional, Tuple
from urllib.parse import quote, urlsplit

WINDOWS: Tuple[Tuple[str, str], ...] = (("1h", "Past hour"), ("3h", "Past 3 hours"), ("6h", "Past 6 hours"),
                                         ("12h", "Past 12 hours"), ("24h", "Past day"), ("3d", "Past 3 days"),
                                         ("7d", "Past week"), ("30d", "Past month"))
WINDOW_KEYS = tuple(k for k, _l in WINDOWS)
DEFAULT_WINDOW = "7d"
SECONDS = {"1h": 3600, "3h": 3 * 3600, "6h": 6 * 3600, "12h": 12 * 3600, "24h": 86400, "3d": 3 * 86400, "7d": 7 * 86400,
           "14d": 14 * 86400, "15d": 15 * 86400, "30d": 30 * 86400}
MAX_FIELD = 100
GOOGLE_MAX_WORDS = 32              # Google reads the first 32 words of a query and drops the rest
ALLOWED_HOSTS = frozenset({"www.linkedin.com", "in.indeed.com", "www.naukri.com", "www.glassdoor.com", "www.google.com",
                           "www.instahyre.com", "www.cutshort.io"})
ROLE_TERMS = {"backend": "backend engineer", "fullstack": "full stack engineer", "frontend": "frontend engineer",
              "fde": "forward deployed engineer", "ml": "machine learning engineer", "data": "data engineer",
              "devops": "devops engineer", "mobile": "mobile engineer", "security": "security engineer", "qa": "sdet",
              "embedded": "embedded engineer", "generic": "software engineer"}

PRIVACY = ("Your browser sends these search words and location to the site you open. jobwatch sends nothing and never opens "
           "these sites.")
NOTE_UNCONFIRMED = "Time filter is not confirmed by the site; if results look unfiltered, set it on the site."
NOTE_NO_FILTER = "No date filter on this site, sort by newest there."
NOTE_NO_PLACE = "The place is not carried over; set it on the site."
NOTE_NO_SEARCH = "Search words are not carried over; type them on the site."

# window -> (value the site takes, confirmed by the site's own interface). False means only third-party sources agree.
_LINKEDIN = {"1h": ("r3600", False), "3h": ("r10800", False), "6h": ("r21600", False), "12h": ("r43200", False),
             "24h": ("r86400", True), "3d": ("r259200", False), "7d": ("r604800", True), "30d": ("r2592000", True)}
_INDEED = {"24h": ("1", False), "3d": ("3", False), "7d": ("7", False), "14d": ("14", False)}
_NAUKRI = {"24h": ("1", False), "3d": ("3", False), "7d": ("7", False), "15d": ("15", False), "30d": ("30", False)}
_GLASSDOOR = {"24h": ("1", False), "3d": ("3", False), "7d": ("7", False), "14d": ("14", False), "30d": ("30", False)}
_GOOGLE = {"1h": ("h", True), "3h": ("h3", False), "6h": ("h6", False), "12h": ("h12", False), "24h": ("d", True),
           "3d": ("d3", False), "7d": ("w", True), "30d": ("m", True)}
# The Search the web panel's Google searches of a board's job pages (board, label, the site part of the query).
SITE_SEARCHES = (("linkedin", "LinkedIn", "site:linkedin.com/jobs/view"), ("naukri", "Naukri", "site:naukri.com/job-listings"),
                 ("yc", "YC Work at a Startup", "(site:workatastartup.com/jobs OR site:ycombinator.com/companies) jobs"))


@dataclass(frozen=True)
class BoardLink:
    board: str
    label: str
    url: str
    applied_window: str = ""      # the window the link really filters by ("" when the site has no date filter)
    note: str = ""


def window_label(key: str) -> str:
    known = dict(WINDOWS)
    if key in known:
        return known[key]
    return "Past %d days" % (SECONDS[key] // 86400) if key in SECONDS else ""


def clean(text: Any) -> str:
    """Printable single-line text of at most MAX_FIELD characters."""
    s = "".join(ch for ch in str(text or "") if unicodedata.category(ch)[0] != "C" or ch.isspace())
    return " ".join(s.split())[:MAX_FIELD].strip()


def phrase(text: Any, limit: int = 10) -> str:
    """Search words as Google reads them, at most `limit` words: several words in quotes, unless they carry their own quotes
    or OR."""
    t = " ".join(clean(text).split()[:max(1, limit)])
    return t if '"' in t or " OR " in t or " " not in t else '"%s"' % t


def google_words(query: str) -> int:
    """The words Google counts in a query (site:x, OR and each word of a quoted phrase are one each)."""
    return len(re.findall(r'[^\s()"]+', str(query or "")))


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def is_board_url(url: Any) -> bool:
    try:
        p = urlsplit(str(url))
        return p.scheme == "https" and p.hostname in ALLOWED_HOSTS and not p.username and p.port is None
    except ValueError:
        return False


def _query(*pairs: Tuple[str, str]) -> str:
    return "&".join("%s=%s" % (k, quote(v, safe="")) for k, v in pairs if v)


def _span(key: str) -> str:
    return window_label(key).lower().replace("past ", "")


def resolve_window(table: Mapping[str, Tuple[str, bool]], window: str) -> Optional[str]:
    """The asked window if the site has it, else the nearest larger one it has, else None."""
    if window in table:
        return window
    larger = sorted((SECONDS[k], k) for k in table if SECONDS[k] > SECONDS[window])
    return larger[0][1] if larger else None


def _applied(table: Mapping[str, Tuple[str, bool]], window: str) -> Tuple[str, str, str]:
    """(applied window key, site value, note); the key and value are empty when the site cannot filter that wide."""
    got = resolve_window(table, window)
    if got is None:
        return "", "", "This site cannot filter by the past %s, so it shows every date; sort by newest there." % _span(window)
    value, confirmed = table[got]
    notes = []
    if got != window:
        notes.append("This site has no filter for the past %s; closest is the past %s." % (_span(window), _span(got)))
    if not confirmed:
        notes.append(NOTE_UNCONFIRMED)
    return got, value, " ".join(notes)


def _join(*notes: str) -> str:
    return " ".join(n for n in notes if n)


def google_link(board: str, label: str, query: str, window: str, note: str = "") -> BoardLink:
    """A Google search of `query` limited to the past `window` by Google's own time filter (tbs=qdr:)."""
    got, value, wnote = _applied(_GOOGLE, window)
    url = "https://www.google.com/search?" + _query(("q", query), ("tbs", "qdr:" + value if value else ""))
    return BoardLink(board, label, url, got, _join(note, wnote))


def board_links(keywords: str, location: str = "", remote_only: bool = False, window: str = DEFAULT_WINDOW) -> List[BoardLink]:
    words, place = clean(keywords), clean(location)
    if not words:
        return []
    window = window if window in WINDOW_KEYS else DEFAULT_WINDOW
    if remote_only:
        words = clean(words + " remote")
    out: List[BoardLink] = []

    got, value, note = _applied(_LINKEDIN, window)
    where = place or ("Remote" if remote_only else "")
    out.append(BoardLink("linkedin", "LinkedIn", "https://www.linkedin.com/jobs/search/?" + _query(("keywords", words), ("location", where),
                                                                                                ("f_TPR", value)), got, note))

    got, value, note = _applied(_INDEED, window)
    out.append(BoardLink("indeed", "Indeed", "https://in.indeed.com/jobs?" + _query(("q", words), ("l", place), ("fromage", value),
                                                                                 ("sort", "date")), got, note))

    path, place_slug = slug(words), slug(place)
    if path:
        got, value, note = _applied(_NAUKRI, window)
        path = path + ("-jobs-in-" + place_slug if place_slug else "-jobs")
        out.append(BoardLink("naukri", "Naukri", "https://www.naukri.com/%s?%s" % (path, _query(("jobAge", value))), got, note))

    got, value, note = _applied(_GLASSDOOR, window)
    out.append(BoardLink("glassdoor", "Glassdoor", "https://www.glassdoor.com/Job/jobs.htm?" + _query(("sc.keyword", words), ("fromAge", value)),
                         got, _join(note, NOTE_NO_PLACE if place else "")))

    query = " ".join(x for x in ("site:wellfound.com", words, place) if x)
    out.append(google_link("wellfound", "Wellfound", query, window, "Opens a Google search limited to Wellfound."))

    out.append(BoardLink("instahyre", "Instahyre", "https://www.instahyre.com/search-jobs/", "", _join(NOTE_NO_FILTER, NOTE_NO_SEARCH)))
    out.append(BoardLink("cutshort", "Cutshort", "https://www.cutshort.io/jobs", "", _join(NOTE_NO_FILTER, NOTE_NO_SEARCH)))
    return [b for b in out if is_board_url(b.url)]


def web_links(keywords: Any, location: Any = "", window: str = DEFAULT_WINDOW) -> List[Tuple[str, List[BoardLink]]]:
    """The Search the web panel's board searches, grouped by site: a Google search of the site's job pages and, for LinkedIn
    and Naukri, the site's own search (board_links). Empty without search words."""
    words, place = phrase(keywords), phrase(location, 4)
    if not words:
        return []
    window = window if window in WINDOW_KEYS else DEFAULT_WINDOW
    own = {b.board: b for b in board_links(keywords, location, False, window)}
    out = []
    for board, label, site in SITE_SEARCHES:
        links = [google_link(board, "Job pages on Google", " ".join(x for x in (site, words, place) if x), window)]
        if board in own:
            links.append(replace(own[board], label=label + " search"))
        out.append((label, [b for b in links if is_board_url(b.url)]))
    return out


def search_defaults(profile: Any) -> Dict[str, Any]:
    """Prefill from the profile: its first role family (else the current title), its first place, and the remote box only when
    remote work is allowed and no place is named (a named place already narrows the search)."""
    fams = [f for f in (getattr(profile, "families", None) or ()) if f in ROLE_TERMS]
    keywords = ROLE_TERMS[fams[0]] if fams else clean(getattr(profile, "current_title", ""))
    places = [clean(x) for x in (getattr(profile, "locations", None) or ()) if clean(x) and clean(x).lower() != "remote"]
    remote = bool(getattr(profile, "allow_remote", False)) and not places
    return {"keywords": keywords, "location": places[0] if places else "", "remote": remote}
