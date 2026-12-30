"""Shared data contracts. Every module imports these; nobody redefines them. Owner: lead (do not edit)."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import List, Optional

# Fit tiers produced by matching.score(): strong > stretch > other. "excluded" = not a software/engineering role.
TIERS = ("strong", "stretch", "other", "excluded")
# Application lifecycle statuses stored in the DB (applications table).
APP_STATUSES = ("QUEUED", "NEEDS_HUMAN", "FILLED", "SUBMITTED", "UNCONFIRMED", "ERROR", "NO_BROWSER", "SKIPPED", "NOT_INTERESTED")
# Application statuses that end a job's story: a not-interested click never replaces them, and a dismissed job may still get them.
FINAL_APP_STATUSES = ("SUBMITTED", "UNCONFIRMED", "NOT_INTERESTED")
# Why a job was marked not interested (jobs.dismiss_reason): (key, label).
NOT_INTERESTED_REASONS = (("wrong_role", "Wrong role"), ("wrong_location", "Wrong location"), ("wrong_seniority", "Wrong seniority"),
                          ("company", "Not this company"), ("other", "Other"))
# What the user did with a job in the UI.
JOB_STATES = ("new", "seen", "saved", "applied_manually", "dismissed")
FAMILIES = ("backend", "fullstack", "frontend", "fde", "ml", "data", "devops", "mobile", "security", "qa", "embedded", "generic")
LEVELS = ("intern", "entry", "mid", "senior", "staff", "management")
# Highest "most applications per day" the profile page, Settings and the engine accept.
MAX_APPLY_PER_DAY = 10000
# Lowest fit score jobwatch applies to by itself (Profile.auto_min_score): the strong band starts at 70, so lower values change nothing.
AUTO_MIN_SCORE_LIMITS = (40, 100)
AUTO_MIN_SCORE_DEFAULT = 70
# Which jobs auto mode applies to (Profile.auto_scope): "strong" = strong fits scoring at least auto_min_score; "stretch" = strong
# and stretch fits; "all" = every software job jobwatch can fill that passes the profile's own location, level and role filters
# (strong, stretch and other fits with only soft gaps), best fit first. In no scope does a job that breaks those filters qualify.
AUTO_SCOPES = ("strong", "stretch", "all")
AUTO_SCOPE_DEFAULT = "all"
# Oldest posting (days) auto mode applies to (Profile.max_posting_age_days): 0 = no limit, else clamped to this range.
POSTING_AGE_LIMITS = (0, 365)


@dataclass
class Company:
    name: str
    ats: str              # source name, e.g. greenhouse | lever | ashby | rippling | radancy | smartrecruiters | amazon | ...
    token: str            # board slug / site base url / search query, depending on `ats`
    enabled: bool = True
    tier: str = "watch"   # "watch" = polled every cycle (default 15 min); "market" = polled on the slow market sweep

    def asdict(self):
        return asdict(self)


@dataclass
class Job:
    source: str           # "greenhouse", "ashby", "remoteok", "hn_hiring", ...
    company: str
    token: str            # board token / feed id this job came from
    id: str               # id unique within (source, token)
    title: str
    location: str = ""
    url: str = ""         # human-readable posting page
    apply_url: str = ""   # direct application page if known (else same as url)
    posted: str = ""      # ISO date/time if known, else ""
    description: Optional[str] = None   # plain text. None = not fetched yet (use sources.get_description)
    remote: bool = False
    salary: str = ""
    posted_conf: str = ""  # posting_time confidence when the adapter knows it; "" = infer from `posted`

    @property
    def key(self) -> str:
        return f"{self.source}:{self.token}:{self.id}"

    def asdict(self):
        d = asdict(self)
        d["key"] = self.key
        return d


@dataclass
class Profile:
    """What the user is looking for. Stored as JSON in the user's home dir; never committed."""
    yoe: float = 2.0
    families: List[str] = field(default_factory=lambda: ["backend"])
    locations: List[str] = field(default_factory=lambda: ["India"])   # "India" also matches Indian cities
    allow_remote: bool = True            # only plain "Remote"/"Remote - <one of locations>" counts
    exclude_words: List[str] = field(default_factory=list)
    allow_intern: bool = False
    current_title: str = ""
    interval_minutes: float = 15.0       # watchlist poll interval
    market_interval_minutes: float = 120.0   # slower sweep of the broad market registry
    auto_apply: bool = False
    auto_submit: bool = False            # False = fill the form and wait for the human to click Submit
    max_apply_per_day: int = 10
    auto_min_score: int = AUTO_MIN_SCORE_DEFAULT   # scope "strong": only jobs scoring at least this are applied to automatically
    auto_scope: str = AUTO_SCOPE_DEFAULT  # one of AUTO_SCOPES
    max_posting_age_days: int = 0        # auto mode skips postings older than this many days; 0 = no limit
    past_employers: List[str] = field(default_factory=list)   # free text, optional; used only to infer domains
    domains: List[str] = field(default_factory=list)          # keys of domains.DOMAINS; filled automatically, user may edit
    domain_mode: str = "prefer"          # "prefer" (boost matches) | "focus" (non-matches cannot be strong) | "off"
    domains_auto: bool = True            # re-infer domains after each sweep / profile change
    stack_words: List[str] = field(default_factory=list)   # 3-8 skills from Setup; Auto needs one in the job text (matching)
    skills: List[str] = field(default_factory=list)        # every skill from the resume (or typed), in resume order; ranking

    def asdict(self):
        return asdict(self)


@dataclass
class Fit:
    tier: str                      # one of TIERS
    score: int                     # 0-100, higher = better fit; used for sorting
    level: Optional[str] = None    # one of LEVELS or None when the title states no level
    families: List[str] = field(default_factory=list)   # role families detected from the title
    required_yoe: Optional[int] = None                  # minimum years parsed from the description
    reasons: List[str] = field(default_factory=list)    # short human-readable bullets for the UI
    needs_description: bool = False   # True when a decision needs the description and it has not been fetched
    domains: List[str] = field(default_factory=list)    # top domain keys detected for the job/company (may be empty)

    def asdict(self):
        return asdict(self)
