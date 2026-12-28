"""Personio public XML job feed (https://<slug>.jobs.personio.de/xml, no auth; .com variant tried second)."""
from __future__ import annotations

import xml.etree.ElementTree as ET
from typing import List

from jobwatch import net
from jobwatch.models import Company, Job
from jobwatch.sources._common import SourceInfo, clean, iso, tget

NAME = "personio"
INFO = SourceInfo(NAME, "ats", True, "<slug>.jobs.personio.de/xml public XML feed; browser fill supported, you submit")


def parse(xml_text: str, token: str, company: str, host: str = "jobs.personio.de") -> List[Job]:
    root = ET.fromstring(xml_text.strip())
    out = []
    for p in root.iter("position"):
        jid, name = (p.findtext("id") or "").strip(), (p.findtext("name") or "").strip()
        if not jid or not name:
            continue
        offices = [(p.findtext("office") or "").strip()] + [(o.text or "").strip() for o in p.iter("office") if o is not None]
        loc = "; ".join(dict.fromkeys(x for x in offices if x))
        desc = " ".join(clean(d.findtext("value")) for d in p.iter("jobDescription"))
        url = f"https://{token}.{host}/job/{jid}"
        out.append(Job(source=NAME, company=company, token=token, id=jid, title=name, location=loc, url=url,
                       apply_url=(p.findtext("applyUrl") or url).strip(), posted=iso(p.findtext("createdAt")),
                       description=desc.strip() or None, remote="remote" in loc.lower()))
    return out


def fetch(c: Company) -> List[Job]:
    for host in ("jobs.personio.de", "jobs.personio.com"):
        try:
            return parse(tget(f"https://{c.token}.{host}/xml"), c.token, c.name, host)
        except net.HttpError as e:
            if e.status != 404 or host.endswith(".com"):
                raise
    return []
