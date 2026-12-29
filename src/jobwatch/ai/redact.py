"""What may leave the computer: redact(text) removes e-mail addresses, phone numbers, web addresses, street-address lines,
long digit runs (postcodes, account numbers) and id-like codes (capital letters with four or more digits, such as a tax id) and
keeps everything else. `private` adds literal values (the person's own name, for
example) to remove as whole words. Pure; never raises."""
from __future__ import annotations

import re
from typing import Any, Iterable

_EMAIL = re.compile(r"[\w.+%-]+(?:@|%40|\s\[at\]\s)[\w-]+(?:\.[\w-]+)+", re.I)
_TLDS = "com|org|net|io|dev|me|in|co|ai|app|info|tech|site|page|xyz|uk|us|de"
_URL = re.compile(r"(?i:\b(?:https?|ftp)://|\bwww\.)[^\s<>\"')\]]+"
                  r"|\b[\w-]+(?:\.[\w-]+)*\.(?:%s)/[^\s<>\"')\]]*" % _TLDS
                  + r"|\b[\w.-]+\.(?:github\.io|gitlab\.io|vercel\.app|netlify\.app|pages\.dev)\b")
_PHONE_LABEL = re.compile(r"(?<![a-z])((?:phone|mobile|mob|tel|telephone|cell|whatsapp)(?:[ _-]?(?:number|no))?\.?"
                          r"\s*[:=-]?\s*)\+?[\d ().-]{6,}\d", re.I)
_PHONE = re.compile(r"(?<![\w/.-])\+?\(?\d[\d ().-]{6,}\d(?![\w/])")
_DIGITS = re.compile(r"\d{6,}")
_ID = re.compile(r"\b(?=(?:[A-Z]*\d){4})(?=[A-Z0-9]*[A-Z])[A-Z0-9]{8,20}\b")
_DATE = re.compile(r"\b(?:19|20)\d{2}\s*[-–]\s*(?:(?:19|20)\d{2}|present|now)\b|\d{1,2}[./-]\d{1,2}[./-]\d{2,4}", re.I)
_STREET = "Street|Road|Avenue|Lane|Drive|Boulevard|Nagar|Marg|Main|Layout|Colony|Highway"
_STREET_ABBR = "St|Rd|Ave|Ln|Blvd|Dr"
_ADDRESS_LINE = (
    re.compile(r"^\s*(?:home |current |permanent |postal |mailing )?(?:address|addr)\b\s*[:-]", re.I),
    re.compile(r"\b(?:flat|apt|apartment|house|h\.?\s?no|door|plot|suite|unit)\.?\s*(?:no\.?\s*)?#?\s*\d", re.I),
    re.compile(r"^\s*#\s*\d+[A-Za-z]?\s*,"),
    re.compile(r"(?:^|[\s,#])\d{1,5}[A-Za-z]?(?:[/-]\d+[A-Za-z]?)?,?\s+(?:[A-Za-z0-9][\w.'-]*\s+){0,4}"
               r"(?:(?:%s)(?![\w-])|(?:%s)\.?(?=\s*(?:,|$)))" % (_STREET, _STREET_ABBR)),
    re.compile(r"^[A-Z][A-Za-z .'-]+,\s*[A-Z]{2}\s+\d{5}(?:-\d{4})?\s*$"),
)
_ADDRESS_MAX = 160


def _phone(m: "re.Match") -> str:
    s = m.group(0)
    if _DATE.search(s):
        return s
    digits = sum(c.isdigit() for c in s)
    return "" if (digits >= (8 if s.lstrip("(").startswith("+") else 10)) and digits <= 15 else s


def _address(line: str) -> bool:
    return len(line.strip()) <= _ADDRESS_MAX and any(rx.search(line) for rx in _ADDRESS_LINE)


def _tidy(line: str) -> str:
    line = re.sub(r"[ \t]{2,}", " ", line)
    line = re.sub(r"(?:\s*[|,;·•]\s*){2,}", " | ", line)
    return re.sub(r"^\s*[|,;·•]\s*|\s*[|,;·•]\s*$", "", line).rstrip()


def redact(text: Any, private: Iterable[str] = ()) -> str:
    try:
        s = _EMAIL.sub("", str(text or ""))
        s = _URL.sub("", s)
        s = _PHONE_LABEL.sub(lambda m: m.group(1).rstrip(), s)
        s = _PHONE.sub(_phone, s)
        s = _DIGITS.sub("", s)
        s = _ID.sub("", s)
        for v in sorted({str(x).strip() for x in private if x and len(str(x).strip()) >= 2}, key=len, reverse=True):
            s = re.sub(r"(?<!\w)%s(?!\w)" % re.escape(v), "", s, flags=re.I)
        s = "\n".join(_tidy(ln) for ln in s.splitlines() if not _address(ln))
        return re.sub(r"\n{3,}", "\n\n", s).strip()
    except Exception:
        return ""
