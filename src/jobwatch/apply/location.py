"""Location type-ahead suggestions: what to type, and which suggestion is the user's own place.

queries(target)          the strings to type, in order: the city alone, then "City, Region", then "City, Country", each in
  the profile's spelling first and then every other name places.py lists for that city ("Bangalore", "Bengaluru", ...)
pick(options, target)    the one suggestion that is the user's place, or (None, why): never the first one by default.
  A suggestion counts only when its first comma part is the city (or another name of a listed city). Its other parts must not
  name another country or another region of the user's country; each part naming the user's region (by name or code) or
  country (name, alias or code) adds to its score; with a region in the profile, a part this module does not know scores 0 unless
  the suggestion also names that region. The best score must belong to one suggestion only; a bare city name with nothing after
  it is taken only when it is the only suggestion for that city. A tie is settled only among the tied suggestions that are
  nothing but the user's place (_strict_region), and only when they name one region: the one with fewest parts, then by name.
A suggestion the user (or an earlier unique pick) chose for the same query on the same site is reused when it is offered
(answers.remembered_place) and names no other region or country than the profile's (the person may have moved since).
"""
from __future__ import annotations

import re
from typing import Dict, List, Optional, Sequence, Tuple

from . import places
from .synonyms import GROUPS, group_of

AMBIGUOUS_NO_REGION = "several places match your city: add your region"
AMBIGUOUS = "several places match your city and region"
NO_MATCH = "no suggestion matches your city"

_ISO = {"US": "us", "GB": "uk", "UK": "uk", "IN": "india", "CA": "canada", "AU": "australia", "DE": "germany", "FR": "france",
        "ES": "spain", "IT": "italy", "NL": "netherlands", "IE": "ireland", "SG": "singapore", "JP": "japan", "BR": "brazil",
        "MX": "mexico", "PL": "poland", "PT": "portugal", "SE": "sweden", "CH": "switzerland", "NZ": "new zealand",
        "IL": "israel", "AE": "uae", "USA": "us", "IND": "india", "GBR": "uk", "CAN": "canada", "AUS": "australia",
        "DEU": "germany", "PK": "pakistan", "BD": "bangladesh", "LK": "sri lanka", "NP": "nepal", "CN": "china",
        "HK": "hong kong", "TW": "taiwan", "KR": "korea", "ZA": "south africa", "NG": "nigeria", "KE": "kenya",
        "PH": "philippines", "MY": "malaysia", "TH": "thailand", "VN": "vietnam", "ID": "indonesia", "AT": "austria",
        "BE": "belgium", "DK": "denmark", "FI": "finland", "NO": "norway", "GR": "greece", "AR": "argentina",
        "CO": "colombia", "CL": "chile", "PE": "peru", "EG": "egypt", "SA": "saudi arabia", "TR": "turkey", "RU": "russia",
        "UA": "ukraine", "RO": "romania", "CZ": "czechia", "HU": "hungary"}
# The UK's nations, and the counties and areas a suggestion may name, by the nation they lie in.
_UK_AREAS_TABLE = {
    "england": "England|ENG|Greater London|London|West Midlands|East Midlands|Greater Manchester|Merseyside|West Yorkshire|"
               "South Yorkshire|North Yorkshire|East Riding of Yorkshire|Yorkshire|Tyne and Wear|Northumberland|County Durham|"
               "Durham|Cumbria|Lancashire|Cheshire|Derbyshire|Nottinghamshire|Leicestershire|Lincolnshire|Northamptonshire|"
               "Staffordshire|Shropshire|Warwickshire|Worcestershire|Herefordshire|Gloucestershire|Oxfordshire|Buckinghamshire|"
               "Bedfordshire|Hertfordshire|Cambridgeshire|Norfolk|Suffolk|Essex|Kent|Surrey|East Sussex|West Sussex|Sussex|"
               "Hampshire|Berkshire|Wiltshire|Somerset|Dorset|Devon|Cornwall|Bristol|Isle of Wight|Rutland|South East England|"
               "South West England|North West England|North East England|East of England",
    "scotland": "Scotland|SCT|Perth and Kinross|City of Edinburgh|Edinburgh|Glasgow City|Glasgow|Aberdeenshire|Aberdeen City|"
                "Highland|Fife|Lothian|Lanarkshire|North Lanarkshire|South Lanarkshire|Dundee City|Stirling|Angus|"
                "Argyll and Bute|Renfrewshire|Ayrshire|Dumfries and Galloway|Scottish Borders|Moray",
    "wales": "Wales|WLS|Cardiff|Swansea|Gwynedd|Powys|Newport|Carmarthenshire|Pembrokeshire|Conwy|Denbighshire|Flintshire|"
             "Wrexham|Monmouthshire|Ceredigion|Anglesey|Vale of Glamorgan|Rhondda Cynon Taf|Bridgend|Neath Port Talbot|Caerphilly",
    "northern ireland": "Northern Ireland|NIR|County Antrim|Antrim|County Down|Down|County Armagh|Armagh|County Tyrone|Tyrone|"
                        "County Fermanagh|Fermanagh|County Londonderry|Londonderry|Derry|Belfast",
}
_UK_AREAS = {places.fold(a): n for n, rows in _UK_AREAS_TABLE.items() for a in rows.split("|")}
# A town's long official name that is the same town as its short one (never "Frankfurt (Oder)", another town).
_LONG_FORMS = {"frankfurt am main": "frankfurt", "frankfurt a m": "frankfurt"}


def target(answers: Dict[str, object]) -> Optional[Dict[str, str]]:
    """{city, region, country} from the profile, or None without a city and a country."""
    t = {k: re.sub(r"\s+", " ", str(answers.get(k) or "")).strip() for k in ("city", "region", "country")}
    return t if t["city"] and t["country"] else None


def _keys(t: Dict[str, str]) -> Tuple[Optional[str], Optional[str]]:
    ck = places.country_key(t.get("country", "")) or _country_of(t.get("country", ""))
    rid = places.region_id(t.get("region"), ck) if t.get("region") else None
    return ck, rid


def queries(t: Optional[Dict[str, str]]) -> List[str]:
    if not t or not t.get("city"):
        return []
    ck, rid = _keys(t)
    names = spellings(t["city"], ck)
    region = places.REGIONS[rid].name if rid else t.get("region", "")
    out = names + ([f"{n}, {region}" for n in names] if region else []) + \
        ([f"{n}, {t['country']}" for n in names] if t.get("country") else [])
    return list(dict.fromkeys(out))


def _listed(city: str, ck: Optional[str] = None) -> Optional[places.City]:
    """The listed city `city` names when places.py knows it by several names (none of them holding a comma)."""
    cid = places.city_id(city, ck)
    names = places.city_names(cid) if cid else []
    return places.CITIES[cid] if len(names) > 1 and not any("," in n for n in names) else None


def spellings(text: str, country: Optional[str] = None) -> List[str]:
    """`text`, then `text` with its city written each other way places.py lists: "Bangalore, India" -> [..., "Bengaluru, India"].
    Just [text] for a city listed under one name, or not listed."""
    head, sep, rest = text.partition(",")
    c = _listed(head.strip(), country)
    if c is None:
        return [text]
    return list(dict.fromkeys([text] + [n + sep + rest for n in places.city_names(c.id)]))


def place_of(text: str) -> Optional[Dict[str, str]]:
    """{city, region, country} of the listed city `text` starts with, when it has several names (spellings), else None."""
    c = _listed(_first(text).strip())
    if c is None:
        return None
    return {"city": c.name, "region": places.REGIONS[c.region].name if c.region else "", "country": places.country_name(c.country)}


def _country_of(part: str) -> Optional[str]:
    k = places.country_key(part)
    if k:
        return k
    g = group_of(part)
    if g is not None:
        k = places.country_key(GROUPS[g].split(";")[0])
        if k:
            return k
    return _ISO.get(part.strip().upper().replace(".", ""))


def _first(option: str) -> str:
    return option.split(",")[0]


def _same_city(part: str, city: str, ck: Optional[str]) -> bool:
    m = re.fullmatch(r"\s*(.*?)\s*\(([^)]*)\)\s*", part)
    if m:                                # "Bengaluru (Bangalore)" is the city; "Frankfurt (Oder)" is another town
        return _same_city(m.group(1), city, ck) and _same_city(m.group(2), city, ck)
    a, b = places.fold(part), places.fold(city)
    if not a or not b:
        return False
    if a == b or _LONG_FORMS.get(a, a) == _LONG_FORMS.get(b, b):
        return True
    ia, ib = places.city_id(part, ck), places.city_id(city, ck)
    return ia is not None and ia == ib


def score(option: str, t: Dict[str, str], city: bool = True) -> float:
    """0 when the suggestion is not the user's city or names another place; else 0.6 + 0.2 per matching region / country.
    city=False skips the city check (only "names another place" counts)."""
    ck, rid = _keys(t)
    if city and not _same_city(_first(option), t.get("city", ""), ck):
        return 0.0
    region_hit = country_hit = unknown = False
    region = places.fold(t.get("region", ""))
    home_nation = _UK_AREAS.get(region) if ck == "uk" else None
    districts = _districts(t, ck)
    for part in [p.strip() for p in option.split(",")[1:] if p.strip()]:
        if places.fold(part) in districts:
            continue
        prid = places.region_id(part, ck) if ck else None
        if prid:
            if rid and prid != rid:
                return 0.0
            region_hit = region_hit or prid == rid
            continue
        if region and not rid and places.fold(part) == region:
            region_hit = True
            continue
        nation = _UK_AREAS.get(places.fold(part))
        if nation:
            if ck and ck != "uk" or (home_nation and nation != home_nation):
                return 0.0
            region_hit = region_hit or nation == home_nation
            country_hit = country_hit or places.fold(part) in _UK_AREAS_TABLE
            continue
        pk = _country_of(part)
        if pk:
            if ck and pk != ck:
                return 0.0
            country_hit = country_hit or pk == ck
            continue
        other = places.region_id(part)
        if other and ck and places.REGIONS[other].country != ck:
            return 0.0
        if ck and re.fullmatch(r"[A-Za-z]{2,3}", part) and any(
                r.country != ck and r.code.lower() == part.lower() for r in places.REGIONS.values()):
            return 0.0
        if ck and re.fullmatch(r"[A-Z]{2,3}", part):
            return 0.0                   # a state, province or country code this table does not know: never the profile's
        unknown = True
    if unknown and not (region_hit or country_hit):
        return 0.0                       # a place this table does not know, with nothing of the profile's named: foreign
    if unknown and region and not region_hit:
        return 0.0                       # "Tamilnaadu" may be another state: never above a recognised wrong region (0)
    return round(0.6 + 0.2 * region_hit + 0.2 * country_hit, 2)


def _districts(t: Dict[str, str], ck: Optional[str]) -> set:
    cid = places.city_id(t.get("city", ""), ck)
    return {places.fold(d) for d in places.DISTRICTS.get(cid or "", ())}


def _strict_region(option: str, t: Dict[str, str]) -> Optional[str]:
    """The region id ("" for none) a suggestion names when every comma part of it is the user's city in a listed spelling, a
    district places.py lists for that city, the user's region (a region of the user's country when the profile has none) or the
    user's country; with a region in the profile the suggestion must name it. None for any other suggestion."""
    ck, rid = _keys(t)
    parts = [p.strip() for p in option.split(",")]
    if not ck or not _same_city(parts[0], t.get("city", ""), ck):
        return None
    districts = _districts(t, ck)
    named = set()
    for part in [p for p in parts[1:] if p]:
        prid = places.region_id(part, ck)
        if prid and (rid is None or prid == rid):
            named.add(prid)
        elif not (_same_city(part, t.get("city", ""), ck) or places.fold(part) in districts or _country_of(part) == ck):
            return None
    if len(named) > 1 or (t.get("region") and rid not in named):
        return None
    return next(iter(named), "")


_WORK_MODE = re.compile(r"(?:hybrid|remote|on[- ]?site|in[- ]office|office|flexible|work from home|wfh)", re.I)


def names_place(option: str, t: Dict[str, str]) -> bool:
    """The suggestion starts with the user's city and names no other region or country. A note in brackets after the city counts
    only when it is a work mode ("Bengaluru (Hybrid)"); "Kochi (Japan)" is another place."""
    first = _first(option)
    note = re.search(r"\(([^)]*)\)\s*$", first)
    if note and not _WORK_MODE.fullmatch(note.group(1).strip()):
        return False
    head = re.sub(r"\s*\([^)]*\)\s*$", "", first)
    return _same_city(head, t.get("city", ""), _keys(t)[0]) and score(option, t, city=False) > 0


def _same(a: str, b: str) -> bool:
    return re.sub(r"\s+", " ", a).strip().lower() == re.sub(r"\s+", " ", b).strip().lower()


def pick(options: Sequence[str], t: Dict[str, str], remembered: str = "") -> Tuple[Optional[str], str]:
    """(the suggestion to click, "") or (None, why)."""
    options = [o for o in options if o and o.strip()]
    if remembered:
        hit = [o for o in options if _same(o, remembered) and score(o, t, city=False) > 0]
        if hit:
            return hit[0], ""
    scored = [(score(o, t), o) for o in options]
    scored = [(s, o) for s, o in scored if s > 0]
    if not scored:
        return None, NO_MATCH
    best = max(s for s, _o in scored)
    top = [o for s, o in scored if s == best]
    if len(top) == 1 and (best > 0.6 or (len(scored) == 1 and (not t.get("region") or "," not in top[0]))):
        return top[0], ""
    if best > 0.6:                       # a tie: only suggestions that are nothing but the user's own place, all in one region
        strict = [(r, o) for r, o in ((_strict_region(o, t), o) for o in top) if r is not None]
        if strict and len({r for r, _o in strict if r}) <= 1:
            return min((o for _r, o in strict), key=lambda o: (o.count(","), places.fold(o))), ""
    return None, (AMBIGUOUS if t.get("region") else AMBIGUOUS_NO_REGION)
