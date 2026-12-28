"""Countries, regions, cities and currencies the resolver can recognise in a question and in the user's own answers.

Country keys are short lowercase ids ("us", "uk", "india"). Region ids are "<country>-<code>" ("us-wa", "in-mh"). City ids are the
lowercase display name. Only well-known facts are listed (state codes, city locations to about 10 km); anything else is unknown,
and an unknown place is always left for the human.
"""
from __future__ import annotations

import math
import re
import unicodedata
from dataclasses import dataclass
from typing import Dict, List, Optional, Set, Tuple

_COUNTRIES: Dict[str, str] = {
    "us": r"united states|u\.s\.a?\.?|usa|(?<!latin )(?<!south )(?<!north )(?<!central )america",
    "uk": r"united kingdom|great britain|britain|england|scotland|wales|northern ireland|\buk\b|u\.k\.",
    "india": r"india", "canada": r"canada", "germany": r"germany", "france": r"france", "spain": r"spain", "italy": r"italy",
    "netherlands": r"netherlands|holland", "ireland": r"(?<!northern )ireland", "poland": r"poland", "portugal": r"portugal",
    "sweden": r"sweden", "switzerland": r"switzerland", "australia": r"australia", "new zealand": r"new zealand",
    "singapore": r"singapore", "japan": r"japan", "korea": r"korea", "china": r"china", "hong kong": r"hong kong", "israel": r"israel",
    "uae": r"united arab emirates|\buae\b|dubai", "saudi arabia": r"saudi", "brazil": r"brazil", "mexico": r"mexico",
    "argentina": r"argentina", "colombia": r"colombia", "costa rica": r"costa rica", "chile": r"chile", "philippines": r"philippines",
    "indonesia": r"indonesia", "malaysia": r"malaysia", "vietnam": r"vietnam|viet nam", "thailand": r"thailand", "taiwan": r"taiwan",
    "turkey": r"turkey|türkiye", "romania": r"romania", "ukraine": r"ukraine", "egypt": r"egypt", "nigeria": r"nigeria",
    "south africa": r"south africa", "kenya": r"kenya", "pakistan": r"pakistan", "bangladesh": r"bangladesh", "sri lanka": r"sri lanka",
    "eu": r"european union|\beu\b|\bemea\b|\beea\b", "europe": r"europe", "americas": r"(?:north|south|central|latin) america|americas|latam",
    "asia": r"asia|apac", "africa": r"(?<!south )africa", "middle east": r"middle east|\bmena\b",
    "austria": r"austria", "belgium": r"belgium", "denmark": r"denmark", "finland": r"finland", "norway": r"norway",
    "greece": r"greece", "hungary": r"hungary", "czechia": r"czechia|czech republic", "slovakia": r"slovakia",
    "slovenia": r"slovenia", "croatia": r"croatia", "serbia": r"serbia", "bulgaria": r"bulgaria", "estonia": r"estonia",
    "latvia": r"latvia", "lithuania": r"lithuania", "luxembourg": r"luxembourg", "iceland": r"iceland", "malta": r"malta",
    "cyprus": r"cyprus", "georgia": r"georgia", "armenia": r"armenia", "kazakhstan": r"kazakhstan", "russia": r"russia|russian federation",
    "belarus": r"belarus", "peru": r"peru", "ecuador": r"ecuador", "uruguay": r"uruguay", "panama": r"panama",
    "guatemala": r"guatemala", "dominican republic": r"dominican republic", "puerto rico": r"puerto rico", "jamaica": r"jamaica",
    "cuba": r"cuba", "iran": r"iran", "iraq": r"iraq", "syria": r"syria", "lebanon": r"lebanon", "jordan": r"jordan",
    "qatar": r"qatar", "kuwait": r"kuwait", "bahrain": r"bahrain", "oman": r"oman", "morocco": r"morocco", "tunisia": r"tunisia",
    "ghana": r"ghana", "ethiopia": r"ethiopia", "uganda": r"uganda", "rwanda": r"rwanda", "nepal": r"nepal",
}
_COUNTRY_RXS = [(k, re.compile(r"\b(?:" + v + r")(?!\w)", re.I)) for k, v in _COUNTRIES.items()]
_DISPLAY = {"us": "United States", "uk": "United Kingdom", "uae": "United Arab Emirates", "eu": "European Union"}
GROUPS_OF_COUNTRIES = frozenset({"eu", "europe", "americas", "asia", "africa", "middle east"})


def countries_in(text: str) -> Set[str]:
    return {k for k, rx in _COUNTRY_RXS if rx.search(text or "")}


_LONG_NAMES = [(re.compile(r"\b" + long + r"(?!\w)", re.I), short) for long, short in (
    (r"united states of america", "United States"), (r"united kingdom of great britain and northern ireland", "United Kingdom"),
    (r"republic of india", "India"), (r"republic of ireland", "Ireland"), (r"commonwealth of australia", "Australia"),
    (r"kingdom of the netherlands", "Netherlands"), (r"people'?s republic of china", "China"),
    (r"federal republic of germany", "Germany"))]


def short_country_names(text: str) -> str:
    """`text` with a country's long official name ("Republic of India") replaced by its short name ("India")."""
    for rx, short in _LONG_NAMES:
        text = rx.sub(short, text)
    return text


def strip_countries(text: str) -> str:
    """`text` with every country name (long official names too), alias and code replaced by a space."""
    text = short_country_names(text)
    for _k, rx in _COUNTRY_RXS:
        text = rx.sub(" ", text)
    return text


def country_key(text: str) -> Optional[str]:
    """The one country a user-typed name means ("USA" -> "us"), or None."""
    keys = countries_in(text)
    return next(iter(keys)) if len(keys) == 1 else None


def country_name(key: str) -> str:
    return _DISPLAY.get(key) or " ".join(w.capitalize() for w in key.split())


def country_list(text: object) -> List[str]:
    """Comma, semicolon or newline separated country names -> keys (unrecognised names are dropped)."""
    out: List[str] = []
    for part in re.split(r"[,;\n]", str(text or "")):
        k = country_key(part.strip())
        if k and k not in out:
            out.append(k)
    return out


# ------------------------------------------------------------------------------------------------------------- regions
_REGION_TABLE = {
    "us": "AL Alabama|AK Alaska|AZ Arizona|AR Arkansas|CA California|CO Colorado|CT Connecticut|DE Delaware|"
          "DC District of Columbia|FL Florida|GA Georgia|HI Hawaii|ID Idaho|IL Illinois|IN Indiana|IA Iowa|KS Kansas|"
          "KY Kentucky|LA Louisiana|ME Maine|MD Maryland|MA Massachusetts|MI Michigan|MN Minnesota|MS Mississippi|"
          "MO Missouri|MT Montana|NE Nebraska|NV Nevada|NH New Hampshire|NJ New Jersey|NM New Mexico|NY New York|"
          "NC North Carolina|ND North Dakota|OH Ohio|OK Oklahoma|OR Oregon|PA Pennsylvania|RI Rhode Island|"
          "SC South Carolina|SD South Dakota|TN Tennessee|TX Texas|UT Utah|VT Vermont|VA Virginia|WA Washington|"
          "WV West Virginia|WI Wisconsin|WY Wyoming",
    "canada": "AB Alberta|BC British Columbia|MB Manitoba|NB New Brunswick|NL Newfoundland and Labrador|NS Nova Scotia|"
              "ON Ontario|PE Prince Edward Island|QC Quebec|SK Saskatchewan|NT Northwest Territories|NU Nunavut|YT Yukon",
    "india": "AP Andhra Pradesh|AR Arunachal Pradesh|AS Assam|BR Bihar|CG Chhattisgarh|GA Goa|GJ Gujarat|HR Haryana|"
             "HP Himachal Pradesh|JH Jharkhand|KA Karnataka|KL Kerala|MP Madhya Pradesh|MH Maharashtra|MN Manipur|"
             "ML Meghalaya|MZ Mizoram|NL Nagaland|OD Odisha|PB Punjab|RJ Rajasthan|SK Sikkim|TN Tamil Nadu|TS Telangana|"
             "TR Tripura|UP Uttar Pradesh|UK Uttarakhand|WB West Bengal|DL Delhi|JK Jammu and Kashmir|LA Ladakh|PY Puducherry|"
             "CH Chandigarh",
    "australia": "NSW New South Wales|VIC Victoria|QLD Queensland|WA Western Australia|SA South Australia|TAS Tasmania|"
                 "ACT Australian Capital Territory|NT Northern Territory",
    "germany": "BW Baden-Württemberg|BY Bavaria|BE Berlin|BB Brandenburg|HB Bremen|HH Hamburg|HE Hesse|"
               "MV Mecklenburg-Vorpommern|NI Lower Saxony|NW North Rhine-Westphalia|RP Rhineland-Palatinate|SL Saarland|"
               "SN Saxony|ST Saxony-Anhalt|SH Schleswig-Holstein|TH Thuringia",
}
_REGION_ALIASES = {"quebec": ("québec",), "odisha": ("orissa",), "delhi": ("new delhi", "nct of delhi"),
                   "district of columbia": ("washington d c", "washington dc"),
                   "bavaria": ("bayern",), "hesse": ("hessen",), "mecklenburg-vorpommern": ("mecklenburg-western pomerania",),
                   "lower saxony": ("niedersachsen",), "north rhine-westphalia": ("nordrhein-westfalen",),
                   "rhineland-palatinate": ("rheinland-pfalz",), "saxony": ("sachsen",), "saxony-anhalt": ("sachsen-anhalt",),
                   "thuringia": ("thüringen",)}


@dataclass(frozen=True)
class Region:
    id: str
    name: str
    code: str
    country: str


REGIONS: Dict[str, Region] = {}
for _c, _rows in _REGION_TABLE.items():
    for _row in _rows.split("|"):
        _code, _name = _row.split(" ", 1)
        _id = {"india": "in", "canada": "ca", "australia": "au", "germany": "de"}.get(_c, _c) + "-" + _code.lower()
        REGIONS[_id] = Region(_id, _name, _code, _c)


def fold(text: object) -> str:
    s = "".join(c for c in unicodedata.normalize("NFKD", str(text or "")) if not unicodedata.combining(c)).lower()
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", " ", s)).strip()


_REGION_BY_NAME: Dict[str, List[str]] = {}
for _r in REGIONS.values():
    for _n in (_r.name,) + _REGION_ALIASES.get(_r.name.lower(), ()):
        _REGION_BY_NAME.setdefault(fold(_n), []).append(_r.id)


def region_id(text: object, country: Optional[str] = None) -> Optional[str]:
    """A user-typed state / province ("Washington", "WA", "Maharashtra") -> region id. A code needs the country."""
    s = fold(text)
    if not s:
        return None
    ids = [i for i in _REGION_BY_NAME.get(s, []) if country in (None, REGIONS[i].country)]
    if not ids and country and re.fullmatch(r"[a-z]{2,3}", s):
        ids = [i for i, r in REGIONS.items() if r.country == country and r.code.lower() == s]
    return ids[0] if len(ids) == 1 else None


# -------------------------------------------------------------------------------------------------------------- cities
# name | aliases (; separated, all-caps aliases match case-sensitively) | region id | latitude | longitude
_CITY_TABLE = """\
Seattle||us-wa|47.61|-122.33
Bellevue||us-wa|47.61|-122.20
Redmond||us-wa|47.67|-122.12
Tacoma||us-wa|47.25|-122.44
Portland||us-or|45.52|-122.68
San Francisco|SF|us-ca|37.77|-122.42
San Jose||us-ca|37.34|-121.89
Mountain View||us-ca|37.39|-122.08
Palo Alto||us-ca|37.44|-122.14
Sunnyvale||us-ca|37.37|-122.04
Santa Clara||us-ca|37.35|-121.96
Menlo Park||us-ca|37.45|-122.18
Oakland||us-ca|37.80|-122.27
Los Angeles|LA|us-ca|34.05|-118.24
West Hollywood||us-ca|34.09|-118.36
Santa Monica||us-ca|34.02|-118.49
San Diego||us-ca|32.72|-117.16
Irvine||us-ca|33.68|-117.83
New York|New York City;NYC|us-ny|40.71|-74.01
Boston||us-ma|42.36|-71.06
Chicago||us-il|41.88|-87.63
Austin||us-tx|30.27|-97.74
Dallas||us-tx|32.78|-96.80
Houston||us-tx|29.76|-95.37
Denver||us-co|39.74|-104.99
Boulder||us-co|40.01|-105.27
Atlanta||us-ga|33.75|-84.39
Miami||us-fl|25.76|-80.19
Washington, D.C.|Washington D.C.;Washington DC|us-dc|38.91|-77.04
Philadelphia||us-pa|39.95|-75.17
Pittsburgh||us-pa|40.44|-79.99
Salt Lake City||us-ut|40.76|-111.89
Phoenix||us-az|33.45|-112.07
Raleigh||us-nc|35.78|-78.64
Minneapolis||us-mn|44.98|-93.27
Detroit||us-mi|42.33|-83.05
Nashville||us-tn|36.16|-86.78
Toronto||ca-on|43.65|-79.38
Ottawa||ca-on|45.42|-75.70
Waterloo||ca-on|43.46|-80.52
Montreal|Montréal|ca-qc|45.50|-73.57
Vancouver||ca-bc|49.28|-123.12
Calgary||ca-ab|51.05|-114.07
Bengaluru|Bangalore|in-ka|12.97|77.59
Mumbai|Bombay|in-mh|19.08|72.88
Pune||in-mh|18.52|73.86
Hyderabad||in-ts|17.39|78.49
Chennai|Madras|in-tn|13.08|80.27
Delhi|New Delhi|in-dl|28.61|77.21
Noida||in-up|28.54|77.39
Gurugram|Gurgaon|in-hr|28.46|77.03
Kolkata|Calcutta|in-wb|22.57|88.36
Ahmedabad||in-gj|23.02|72.57
Kochi|Cochin|in-kl|9.93|76.27
Jaipur||in-rj|26.91|75.79
Sydney||au-nsw|-33.87|151.21
Melbourne||au-vic|-37.81|144.96
London||uk|51.51|-0.13
Manchester||uk|53.48|-2.24
Edinburgh||uk|55.95|-3.19
Paris||france|48.86|2.35
Berlin||germany|52.52|13.40
Munich|München|germany|48.14|11.58
Amsterdam||netherlands|52.37|4.90
Dublin||ireland|53.35|-6.26
Madrid||spain|40.42|-3.70
Barcelona||spain|41.39|2.17
Lisbon||portugal|38.72|-9.14
Stockholm||sweden|59.33|18.07
Zurich|Zürich|switzerland|47.38|8.54
Warsaw||poland|52.23|21.01
Istanbul|İstanbul|turkey|41.01|28.98
Ankara||turkey|39.93|32.86
Izmir|İzmir|turkey|38.42|27.14
Tokyo||japan|35.68|139.69
Seoul||korea|37.57|126.98
Tel Aviv||israel|32.09|34.78
Dubai||uae|25.20|55.27
Singapore||singapore|1.35|103.82
São Paulo|Sao Paulo|brazil|-23.55|-46.63
Mexico City||mexico|19.43|-99.13
"""


@dataclass(frozen=True)
class City:
    id: str
    name: str
    region: Optional[str]
    country: str
    lat: float
    lon: float


CITIES: Dict[str, City] = {}
_CITY_NAMES: List[Tuple[str, str, bool]] = []     # (alias, city id, case-sensitive)
for _line in _CITY_TABLE.strip().splitlines():
    _name, _aliases, _where, _lat, _lon = _line.split("|")
    _cid = fold(_name)
    _reg = REGIONS.get(_where)
    CITIES[_cid] = City(_cid, _name, _reg.id if _reg else None, _reg.country if _reg else _where, float(_lat), float(_lon))
    for _a in [_name] + [a for a in _aliases.split(";") if a]:
        _CITY_NAMES.append((_a, _cid, _a.isupper() and len(_a) <= 3))

# Districts a location suggestion may name between a city and its state, by city id (only districts seen in real suggestion lists:
# Lever offered "Bengaluru, Bengaluru Urban, Karnataka, IND").
DISTRICTS: Dict[str, Tuple[str, ...]] = {"bengaluru": ("Bengaluru Urban",)}

BAY_AREA = ("san francisco", "san jose", "mountain view", "palo alto", "sunnyvale", "santa clara", "menlo park", "oakland")


def city_id(text: object, country: Optional[str] = None) -> Optional[str]:
    """A user-typed city -> city id when it is a listed city (in `country`, when given)."""
    s = fold(text)
    for alias, cid, _cs in _CITY_NAMES:
        if fold(alias) == s and country in (None, CITIES[cid].country):
            return cid
    return None


def city_names(cid: str) -> List[str]:
    """Every spelled out name of a listed city, its main name first (short codes such as "SF" left out)."""
    return [a for a, c, cs in _CITY_NAMES if c == cid and not cs]


def distance_km(a: City, b: City) -> float:
    p1, p2 = math.radians(a.lat), math.radians(b.lat)
    dl = math.radians(b.lon - a.lon)
    h = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 6371.0 * 2 * math.asin(min(1.0, math.sqrt(h)))


# ------------------------------------------------------------------------------------------------------------ mentions
@dataclass(frozen=True)
class Place:
    kind: str                 # country | region | city | area
    id: str


def _rx(alias: str, case_sensitive: bool) -> "re.Pattern[str]":
    body = r"[\s.]*".join(re.escape(w) for w in re.split(r"[\s.]+", alias.strip(". ")) if w)
    return re.compile(r"(?<![\w.])" + body + r"\.?(?!\w)", 0 if case_sensitive else re.I)


_PATTERNS: List[Tuple["re.Pattern[str]", Place]] = []
for _a, _cid, _cs in _CITY_NAMES:
    _PATTERNS.append((_rx(_a, _cs), Place("city", _cid)))
for _n, _ids in _REGION_BY_NAME.items():
    for _i in _ids:
        _PATTERNS.append((_rx(_n, False), Place("region", _i)))
for _alias in ("bay area", "silicon valley"):
    _PATTERNS.append((_rx(_alias, False), Place("area", "bay area")))
_CODE_AFTER = re.compile(r"\s*,\s*([A-Z]{2,3})\b")
_UNKNOWN_PLACE = re.compile(r"\b(?:in|of|near|out of|around|to|from)\s+(?:the\s+|our\s+)?([A-Z][\w'’.-]+)")
_NOT_PLACE_WORDS = {"Our", "One", "Any", "This", "That", "Your", "Office", "Offices", "Greater", "Metro", "Downtown", "Central",
                    "North", "South", "East", "West", "Northern", "Southern", "Eastern", "Western", "Area", "City", "State", "HQ"}


def mentions(text: str) -> Optional[List[List[Place]]]:
    """Every place named in `text`, each as its possible meanings ("Georgia" -> the US state and the country). Qualifiers merge
    into the place they qualify ("Atlanta, GA", "Bengaluru, India"). None when a capitalised name after "in / of / near" is not a
    known place (the question is then about somewhere this table does not know)."""
    found: List[Tuple[int, int, Place]] = []
    for rx, place in _PATTERNS:
        for m in rx.finditer(text):
            found.append((m.start(), m.end(), place))
    for key, rx in _COUNTRY_RXS:
        for m in rx.finditer(text):
            found.append((m.start(), m.end(), Place("country", key)))
    found.sort(key=lambda t: (t[0], -(t[1] - t[0])))
    spans: List[Tuple[int, int, List[Place]]] = []
    for s, e, p in found:
        if spans and s < spans[-1][1]:
            if (s, e) == spans[-1][:2] and p not in spans[-1][2]:
                spans[-1][2].append(p)
            continue
        spans.append((s, e, [p]))
    for m in _UNKNOWN_PLACE.finditer(text):
        word = m.group(1).rstrip(".")
        if word not in _NOT_PLACE_WORDS and not any(s <= m.start(1) < e for s, e, _ in spans):
            return None
    out: List[List[Place]] = []
    for i, (s, e, places) in enumerate(spans):
        code = _CODE_AFTER.match(text, e)
        if code:
            places = [p for p in places if p.kind != "city" or _code_fits(p.id, code.group(1))]
            if not places:
                return None
        if out and any(_within(p, q) for p in places for q in out[-1]) and _adjacent(spans[i - 1][1], s, text):
            continue
        if out and any(_within(q, p) for p in places for q in out[-1]) and _adjacent(spans[i - 1][1], s, text):
            out[-1] = [q for q in out[-1] if any(_within(q, p) for p in places)]
            continue
        out.append(places)
    return out


def _adjacent(end: int, start: int, text: str) -> bool:
    return re.fullmatch(r"[\s,()-]*", text[end:start]) is not None


def _code_fits(cid: str, code: str) -> bool:
    city = CITIES[cid]
    reg = REGIONS.get(city.region or "")
    return reg is not None and reg.code == code


def _within(inner: Place, outer: Place) -> bool:
    """`inner` lies inside `outer` (a city in its state or country, a state in its country)."""
    if inner.kind == "city":
        c = CITIES[inner.id]
        return (outer.kind == "region" and outer.id == c.region) or (outer.kind == "country" and outer.id == c.country)
    if inner.kind == "region":
        return outer.kind == "country" and outer.id == REGIONS[inner.id].country
    if inner.kind == "area":
        return (outer.kind == "region" and outer.id == "us-ca") or (outer.kind == "country" and outer.id == "us")
    return False


def _place_country(p: Place) -> str:
    if p.kind == "country":
        return p.id
    if p.kind == "region":
        return REGIONS[p.id].country
    return CITIES[p.id].country if p.kind == "city" else "us"


def country_of(location: object) -> Optional[str]:
    """The one country a job's own location means ("Bengaluru, Karnataka, India", "Remote - India", "Pune; Mumbai"), else None.
    Every part between ";", "|", "/", a line break or " or " must name a known place (a part that only says "Hybrid", "On-site" or
    "Office" is skipped; "Remote" alone is not a place), every place (each of its meanings) must be in that one country, and a
    group of countries ("EMEA", "APAC", "Europe") anywhere means None. Each comma part must be a known place, a way of working
    or a code meaning that same country ("Hyderabad, Sindh", "Victoria, Seychelles" and "Ontario, CA" are None, not India,
    Australia and Canada)."""
    text = str(location or "")
    if len(text) > 300:
        return None
    found: Set[str] = set()
    for part in re.split(r"[;|/\n]|\bor\b", text):
        if not part.strip() or re.fullmatch(r"\W*(?:hybrid|on-?site|in[- ]office|office)\W*", part, re.I):
            continue
        pieces = [_piece(p) for p in part.split(",")]
        named = mentions(part)
        if not named or any(p is None for p in pieces):
            return None
        here: Set[str] = set()
        for meanings in named:
            keys = {_place_country(p) for p in meanings}
            if len(keys) != 1 or keys & GROUPS_OF_COUNTRIES:
                return None
            here |= keys
        if any(p and not p & here for p in pieces):
            return None          # "Ontario, CA": CA is California, Ontario a Canadian province
        found |= here
    return next(iter(found)) if len(found) == 1 else None


_WORK_MODE = r"(?:remote|hybrid|on-?site|in[- ]office|office|work from home|wfh|flexible)"
_CODE3 = {"IND": "india", "USA": "us", "GBR": "uk", "CAN": "canada", "AUS": "australia", "DEU": "germany", "FRA": "france",
          "IRL": "ireland", "NLD": "netherlands", "SGP": "singapore"}


def _piece(part: str) -> Optional[Set[str]]:
    """One comma part of a job location: set() for a known place or a way of working, the countries a region or country code
    may mean ("CA": the US for California), None for anything this table does not know ("Sindh", "Seychelles")."""
    p = re.sub(r"\(\s*" + _WORK_MODE + r"\s*\)", " ", part).strip(" .-")
    if not p or re.fullmatch(r"\W*" + _WORK_MODE + r"\W*", p, re.I):
        return set()
    if mentions(p):
        return set()
    if re.fullmatch(r"[A-Z]{2,3}", p):
        means = {r.country for r in REGIONS.values() if r.code == p} | ({_CODE3[p]} if p in _CODE3 else set())
        return means or None
    return None


# ---------------------------------------------------------------------------------------------------------- currencies
_EURO = ("germany", "france", "spain", "italy", "netherlands", "ireland", "portugal", "austria", "belgium", "finland", "greece",
         "luxembourg", "slovakia", "slovenia", "estonia", "latvia", "lithuania", "malta", "cyprus", "croatia")
HOME_CURRENCY: Dict[str, str] = dict({k: "EUR" for k in _EURO}, us="USD", india="INR", uk="GBP", canada="CAD", australia="AUD",
                                     **{"new zealand": "NZD", "hong kong": "HKD", "saudi arabia": "SAR", "south africa": "ZAR",
                                        "sri lanka": "LKR", "costa rica": "CRC"},
                                     singapore="SGD", japan="JPY", china="CNY", switzerland="CHF", uae="AED", israel="ILS",
                                     brazil="BRL", mexico="MXN", sweden="SEK", norway="NOK", denmark="DKK", poland="PLN",
                                     czechia="CZK", hungary="HUF", romania="RON", turkey="TRY", korea="KRW", philippines="PHP",
                                     malaysia="MYR", indonesia="IDR", thailand="THB", vietnam="VND", argentina="ARS",
                                     colombia="COP", chile="CLP", egypt="EGP", nigeria="NGN", kenya="KES", pakistan="PKR",
                                     bangladesh="BDT", taiwan="TWD", ukraine="UAH")
CURRENCIES = frozenset(HOME_CURRENCY.values())
DOLLAR_CURRENCIES = frozenset({"USD", "CAD", "AUD", "NZD", "SGD", "HKD"})
_CODE_RX = re.compile(r"(?<![A-Za-z])(" + "|".join(sorted(CURRENCIES)) + r")(?![A-Za-z])")
_SIGNS = ((re.compile(r"US\s?\$"), "USD"), (re.compile(r"\b(?:C|CA|CAN)\s?\$"), "CAD"), (re.compile(r"\b(?:A|AU)\s?\$"), "AUD"),
          (re.compile(r"\bS\s?\$"), "SGD"), (re.compile(r"\bNZ\s?\$"), "NZD"), (re.compile("€|\\beuros?\\b", re.I), "EUR"),
          (re.compile("£|\\bpounds? sterling\\b|\\bsterling\\b", re.I), "GBP"),
          (re.compile("₹|\\brupees?\\b|\\blakhs?\\b|\\blacs?\\b|\\blpa\\b|\\binr\\b", re.I), "INR"))
_BARE_DOLLAR = re.compile(r"(?<![A-Za-z])\$|\bdollars?\b", re.I)


def currencies_in(text: str) -> Tuple[Set[str], bool]:
    """(currency codes named in `text`, whether a bare "$" / "dollars" names an unknown dollar)."""
    found = set(_CODE_RX.findall(text or ""))
    rest = text or ""
    for rx, code in _SIGNS:
        if rx.search(rest):
            found.add(code)
            rest = rx.sub(" ", rest)
    return found, _BARE_DOLLAR.search(rest) is not None


def pay_lines(text: object) -> Tuple[Dict[str, str], List[str]]:
    """"USD 150000" lines -> ({code: amount}, rejected lines). Commas and spaces in the amount are dropped; one line per code."""
    out: Dict[str, str] = {}
    bad: List[str] = []
    for line in re.split(r"[\n;]", str(text or "")):
        line = line.strip()
        if not line:
            continue
        m = re.fullmatch(r"([A-Za-z]{3})\s*[:=]?\s*(\d[\d,\s]{0,14}(?:\.\d{1,2})?)", line)
        code = m.group(1).upper() if m else ""
        amount = re.sub(r"[,\s]", "", m.group(2)) if m else ""
        if not m or code not in CURRENCIES or code in out or not 0 < float(amount) < 1e12:
            bad.append(line)
            continue
        out[code] = amount
    return out, bad


# ---------------------------------------------------------------------------------------------------------- dialling codes
DIAL_CODES: Dict[str, str] = dict(x.split("=") for x in (
    "us=1|canada=1|uk=44|india=91|germany=49|france=33|spain=34|italy=39|netherlands=31|ireland=353|poland=48|portugal=351|"
    "sweden=46|switzerland=41|australia=61|new zealand=64|singapore=65|japan=81|korea=82|china=86|hong kong=852|israel=972|"
    "uae=971|saudi arabia=966|brazil=55|mexico=52|argentina=54|colombia=57|chile=56|philippines=63|indonesia=62|malaysia=60|"
    "vietnam=84|thailand=66|taiwan=886|turkey=90|romania=40|ukraine=380|egypt=20|nigeria=234|south africa=27|kenya=254|"
    "pakistan=92|bangladesh=880|sri lanka=94|austria=43|belgium=32|denmark=45|finland=358|norway=47|greece=30|hungary=36|"
    "czechia=420|nepal=977").split("|"))
