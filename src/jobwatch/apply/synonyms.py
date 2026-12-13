"""Option names that mean the same thing ("USA" / "United States of America"), mirrored in extension/src/shared/options.js.

A known name only ever reaches its own group, and decline wording only ever reaches decline wording. Unique result or None.
"""
from __future__ import annotations

import re
import unicodedata
from typing import Any, Optional, Sequence

GROUPS = (
    "United States;United States of America;USA;US;U.S.;U.S.A.;The United States",
    "United States Minor Outlying Islands;U.S. Minor Outlying Islands",
    "United Kingdom;UK;U.K.;Great Britain;Britain;GB;United Kingdom of Great Britain and Northern Ireland",
    "Northern Ireland",
    "Ireland;Republic of Ireland;Ireland, Republic of",
    "South Korea;Korea, Republic of;Republic of Korea;Korea, South",
    "North Korea;Korea, Democratic People's Republic of;Democratic People's Republic of Korea;DPRK;Korea, North",
    "Korea",
    "Turkey;Türkiye;Republic of Türkiye",
    "Czechia;Czech Republic",
    "Russia;Russian Federation",
    "Iran;Iran, Islamic Republic of;Islamic Republic of Iran",
    "Syria;Syrian Arab Republic",
    "Vietnam;Viet Nam",
    "Laos;Lao People's Democratic Republic;Lao PDR",
    "Moldova;Moldova, Republic of;Republic of Moldova",
    "Tanzania;Tanzania, United Republic of;United Republic of Tanzania",
    "Bolivia;Bolivia, Plurinational State of;Plurinational State of Bolivia",
    "Venezuela;Venezuela, Bolivarian Republic of;Bolivarian Republic of Venezuela",
    "China;People's Republic of China;China, People's Republic of;PRC;Mainland China",
    "Taiwan;Taiwan, Province of China",
    "Hong Kong;Hong Kong SAR;Hong Kong, China;Hong Kong SAR, China",
    "Macao;Macau;Macao SAR;Macau SAR;Macao, China;Macao SAR, China",
    "Brunei;Brunei Darussalam",
    "Micronesia;Micronesia, Federated States of;Federated States of Micronesia",
    "Palestine;Palestine, State of;State of Palestine",
    "Netherlands;The Netherlands;Netherlands, Kingdom of the",
    "Caribbean Netherlands;Bonaire, Sint Eustatius and Saba",
    "Cape Verde;Cabo Verde",
    "Ivory Coast;Côte d'Ivoire",
    "Eswatini;Swaziland",
    "North Macedonia;Macedonia;Republic of North Macedonia;Macedonia, the former Yugoslav Republic of",
    "Myanmar;Burma",
    "Timor-Leste;East Timor",
    "Republic of the Congo;Congo, Republic of the;Republic of Congo;Congo (Brazzaville)",
    "Democratic Republic of the Congo;Congo, Democratic Republic of the;Congo, The Democratic Republic of the;Democratic Republic of Congo;DR Congo;DRC;Congo (Kinshasa)",
    "Congo",
    "Gambia;The Gambia;Gambia, The",
    "Bahamas;The Bahamas;Bahamas, The",
    "United Arab Emirates;UAE;U.A.E.",
    "Holy See;Vatican;Vatican City;Holy See (Vatican City State)",
    "Guinea",
    "Guinea-Bissau",
    "Equatorial Guinea",
    "Papua New Guinea",
    "Sudan",
    "South Sudan",
    "Samoa",
    "American Samoa",
    "Georgia",
    "South Georgia and the South Sandwich Islands",
    "Virgin Islands",
    "British Virgin Islands;Virgin Islands, British;Virgin Islands (British)",
    "U.S. Virgin Islands;US Virgin Islands;United States Virgin Islands;Virgin Islands, U.S.;Virgin Islands (U.S.)",
    "Cyprus",
    "Northern Cyprus",
)
DECLINE_RE = re.compile(r"\b(?:decline|prefer not|(?:do not|don t) (?:wish|want)|rather not|choose not)\b.*\b(?:say|answer|disclose|specify|identify|state|share|respond)\b")


def _plain(text: Any) -> str:
    s = "".join(c for c in unicodedata.normalize("NFKD", str(text).lower()) if not unicodedata.combining(c))
    s = re.sub(r"\+\s*\d[\d\s-]*", " ", s.replace("&", " and "))
    return re.sub(r"\bst\b", "saint", re.sub(r"[\W_]+", " ", s)).strip()


def _bare(text: Any) -> str:
    return _plain(re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", str(text)))


_GROUP = {_plain(name): i for i, g in enumerate(GROUPS) for name in g.split(";")}


def group_of(text: Any) -> Optional[int]:
    return _GROUP.get(_plain(text), _GROUP.get(_bare(text)))


def is_decline(text: Any) -> bool:
    return DECLINE_RE.search(_plain(text)) is not None


def crosses(value: Any, option: Any) -> bool:
    """True when `option` is a different known name than `value`, or only one of them is decline wording."""
    if is_decline(value) != is_decline(option):
        return True
    g = group_of(option)
    return g is not None and g != group_of(value)


def pick_synonym(value: Any, options: Sequence[str]) -> Optional[str]:
    """The single option in `value`'s group (or the single decline option when `value` is decline wording), else None."""
    g = group_of(value)
    if g is None and not is_decline(value):
        return None
    hits = [o for o in options if not crosses(value, o) and (is_decline(value) or group_of(o) == g)]
    return hits[0] if len(hits) == 1 else None
