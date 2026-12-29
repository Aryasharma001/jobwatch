"""Resume-derived answers. Legal, consent, EEO, sponsorship, work authorisation, notice, salary, relocation and essays are never
inferred: a wrong value there is worse than a question left for the human."""
from __future__ import annotations

import copy
import io
import math
import os
import re
import stat
import threading
import unicodedata
import xml.etree.ElementTree as ET
import zipfile
import zlib
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from .forms import Question
from .resolver import (_EEO_RE, _ESSAY_RE, _MARKETING_RE, _QUESTION_FORM_RE, _STD_RX, Fill, _as_question, _choose, _norm_label,
                       _passes, _threshold, _vs)

FILL_CONFIDENCE = 0.85
_MAX_TEXT = 400_000
_MAX_PART = 16_000_000
_MAX_INFLATE = 24_000_000
_MAX_STREAM = 8_000_000
_MAX_OBJECTS = 20_000
_MAX_ZIP_ENTRIES = 2_000
_MAX_CONTENT = 3_000_000

# ------------------------------------------------------------------------------------------------------------ text extraction


def read_resume_text(path: Any, *, max_bytes: int = 8_000_000) -> str:
    try:
        p = os.fspath(path)
        st = os.stat(p)
        if not stat.S_ISREG(st.st_mode) or st.st_size > max_bytes:
            return ""
        with open(p, "rb") as f:
            data = f.read(max_bytes + 1)
        if len(data) > max_bytes:
            return ""
        ext = os.path.splitext(p)[1].lower()
        if ext not in (".pdf", ".docx", ".rtf", ".txt", ".md", ".text"):
            ext = ".pdf" if data[:5] == b"%PDF-" else ".docx" if data[:4] == b"PK\x03\x04" else \
                ".rtf" if data[:5] == b"{\\rtf" else ".txt"
        if data[:4] == b"\xd0\xcf\x11\xe0":
            return ""
        if ext == ".pdf":
            text = _pdf_text(data)
        elif ext == ".docx":
            text = _docx_text(data)
        elif ext == ".rtf":
            text = _rtf_text(_decode_bytes(data))
        else:
            text = _decode_bytes(data)
            if ext == ".md":
                text = re.sub(r"!?\[([^\]]*)\]\(([^)\s]*)\)", r"\1 \2", text)
        ctrl = sum(1 for c in text[:200_000] if c not in "\n\r\t\f" and unicodedata.category(c) == "Cc")
        if ctrl * 50 > min(len(text), 200_000):
            return ""
        text = _clean(text)
        return text if _looks_like_text(text) else ""
    except Exception:
        return ""


def _decode_bytes(data: bytes) -> str:
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return data.decode("utf-16", errors="replace")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace")


def _clean(text: str) -> str:
    text = unicodedata.normalize("NFKC", text[:_MAX_TEXT * 2]).replace("\r\n", "\n").replace("\r", "\n")
    text = "".join(c for c in text if c in "\n\t" or (unicodedata.category(c)[0] != "C" and c != "\ufffd"))
    lines = [re.sub(r"[ \t\u00a0]+", " ", ln).strip() for ln in text.split("\n")]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()[:_MAX_TEXT]


def _looks_like_text(text: str) -> bool:
    chars = [c for c in text if not c.isspace()]
    if len(chars) < 20:
        return False
    if sum(c.isalnum() for c in chars) / len(chars) < 0.6:
        return False
    words = re.findall(r"[^\W\d_]{3,}", text)
    if not words:
        return False
    vowel = sum(1 for w in words if re.search(r"[aeiouyAEIOUY]", w) or not w.isascii())
    return vowel / len(words) >= 0.6


_RTF_TOKEN = re.compile(r"\\([a-zA-Z]{1,32})(-?\d{1,10})? ?|\\'([0-9a-fA-F]{2})|\\([^a-zA-Z])|([{}])|[\r\n]+|([^\\{}\r\n]+)")
_RTF_DESTINATIONS = {"fonttbl", "colortbl", "stylesheet", "info", "pict", "header", "footer", "headerl", "headerr", "footerl",
                     "footerr", "listtable", "listoverridetable", "rsidtbl", "generator", "xmlnstbl", "themedata",
                     "colorschememapping", "latentstyles", "datastore", "object", "fldinst", "filetbl", "revtbl"}
_RTF_BREAKS = {"par": "\n", "line": "\n", "sect": "\n", "page": "\n", "row": "\n", "tab": "\t", "cell": " | ", "emdash": "—",
               "endash": "–", "bullet": "•", "lquote": "‘", "rquote": "’", "ldblquote": "“", "rdblquote": "”"}


def _rtf_text(rtf: str) -> str:
    links = re.findall(r'HYPERLINK\s+"([^"]{1,300})"', rtf)
    stack: List[Tuple[bool, int]] = []
    ignorable, uc, skip = False, 1, 0
    out: List[str] = []
    for m in _RTF_TOKEN.finditer(rtf):
        word, arg, hexc, sym, brace, plain = m.groups()
        if brace == "{":
            stack.append((ignorable, uc))
            continue
        if brace == "}":
            if stack:
                ignorable, uc = stack.pop()
            continue
        if sym is not None:
            if sym == "*":
                ignorable = True
            elif sym in "\\{}" and not ignorable:
                out.append(sym)
            elif sym == "~" and not ignorable:
                out.append(" ")
            elif sym in "\n\r" and not ignorable:
                out.append("\n")
            continue
        if word is not None:
            if word in _RTF_DESTINATIONS:
                ignorable = True
            elif ignorable:
                pass
            elif word == "uc" and arg:
                uc = int(arg)
            elif word == "u" and arg:
                n = int(arg)
                out.append(chr(n + 65536 if n < 0 else n) if 0 < (n + 65536 if n < 0 else n) < 0x110000 else "")
                skip = uc
            elif word in _RTF_BREAKS:
                out.append(_RTF_BREAKS[word])
            continue
        if hexc is not None:
            if skip:
                skip -= 1
            elif not ignorable:
                out.append(bytes([int(hexc, 16)]).decode("cp1252", errors="replace"))
            continue
        if plain is not None and not ignorable:
            if skip:
                n = min(skip, len(plain))
                plain, skip = plain[n:], skip - n
            out.append(plain)
    text = "".join(out)
    extra = [u for u in links if u not in text]
    return text + ("\n" + "\n".join(extra) if extra else "")


_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_PKG_REL = "{http://schemas.openxmlformats.org/package/2006/relationships}"


def _zip_read(zf: zipfile.ZipFile, name: str, cap: int = _MAX_PART) -> Optional[bytes]:
    try:
        info = zf.getinfo(name)
    except KeyError:
        return None
    if info.file_size > cap:
        return None
    with zf.open(info) as f:
        data = f.read(cap + 1)
    return data if len(data) <= cap else None


class _DoctypeRefused(Exception):
    pass


class _NoDoctype(ET.TreeBuilder):
    """Refuses any DOCTYPE as the parser meets it (before an entity is declared), whatever the document's encoding."""

    def doctype(self, name, pubid, system):
        raise _DoctypeRefused()


def _xml(data: Optional[bytes]) -> Optional[ET.Element]:
    if data is None:
        return None
    parser = ET.XMLParser(target=_NoDoctype())
    try:
        parser.feed(data)
        return parser.close()
    except _DoctypeRefused:
        return None


def _docx_text(data: bytes) -> str:
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        infos = zf.infolist()
        if len(infos) > _MAX_ZIP_ENTRIES:
            return ""
        names = [i.filename for i in infos]
        # Page headers come first and footers last, as on the page: a contact block often lives in the header.
        parts = (sorted(n for n in names if re.fullmatch(r"word/header\d*\.xml", n)) + ["word/document.xml"] +
                 sorted(n for n in names if re.fullmatch(r"word/footer\d*\.xml", n)))
        budget = _MAX_PART
        lines: List[str] = []
        links: List[str] = []
        for part in parts:
            raw = _zip_read(zf, part, budget)
            if raw is None:
                if part == "word/document.xml":
                    return ""
                continue
            budget -= len(raw)
            root = _xml(raw)
            if root is None:
                return ""
            rels = _docx_rels(zf, "word/_rels/" + part.rsplit("/", 1)[1] + ".rels")
            body = root.find(_W + "body")
            _docx_walk(body if body is not None else root, rels, lines, links)
    text = "\n".join(lines)
    extra = [u for u in dict.fromkeys(links) if u not in text]
    return text + ("\n" + "\n".join(extra) if extra else "")


def _docx_rels(zf: zipfile.ZipFile, name: str) -> Dict[str, str]:
    root = _xml(_zip_read(zf, name, 2_000_000))
    if root is None:
        return {}
    return {r.get("Id", ""): r.get("Target", "") for r in root.iter(_PKG_REL + "Relationship")
            if r.get("TargetMode") == "External"}


def _docx_para(p: ET.Element, rels: Dict[str, str], links: List[str]) -> str:
    buf: List[str] = []
    for el in p.iter():
        tag = el.tag
        if tag == _W + "t":
            buf.append(el.text or "")
        elif tag == _W + "tab":
            buf.append("\t")
        elif tag in (_W + "br", _W + "cr"):
            buf.append("\n")
        elif tag == _W + "hyperlink":
            target = rels.get(el.get(_R + "id", ""), "")
            if target.startswith(("http://", "https://", "mailto:")):
                links.append(target[7:] if target.startswith("mailto:") else target)
        elif tag == _W + "instrText" and el.text:
            links.extend(re.findall(r'HYPERLINK\s+"([^"]{1,300})"', el.text))
    return "".join(buf)


def _docx_walk(el: ET.Element, rels: Dict[str, str], lines: List[str], links: List[str]) -> None:
    for child in el:
        if child.tag == _W + "p":
            lines.append(_docx_para(child, rels, links))
        elif child.tag == _W + "tbl":
            for tr in child.iter(_W + "tr"):
                cells = [" ".join(_docx_para(p, rels, links) for p in tc.iter(_W + "p")).strip() for tc in tr.findall(_W + "tc")]
                lines.append(" | ".join(c for c in cells if c))
        else:
            _docx_walk(child, rels, lines, links)


# ---------------------------------------------------------------------------------------------------------------------- PDF
_PDF_OBJ = re.compile(rb"(\d{1,10})\s+\d{1,5}\s+obj\b")
_PDF_STREAM = re.compile(rb">>\s*stream(?:\r\n|\n|\r)")
_PDF_REF = rb"(\d{1,10})\s+\d{1,5}\s+R"


class _Budget:
    def __init__(self, n: int):
        self.left = n


def _inflate(raw: bytes, budget: _Budget) -> Optional[bytes]:
    cap = min(_MAX_STREAM, budget.left)
    if cap <= 0:
        return None
    try:
        d = zlib.decompressobj()
        out = d.decompress(raw, cap)
    except zlib.error:
        return None
    if d.unconsumed_tail:
        budget.left = 0
        return None
    budget.left -= len(out)
    return out


def _pdf_stream(dict_part: bytes, raw: bytes, budget: _Budget) -> Optional[bytes]:
    filt = re.search(rb"/Filter\s*(\[[^\]]*\]|/\w+)", dict_part)
    if not filt:
        return raw
    names = re.findall(rb"/(\w+)", filt.group(1))
    if names in ([b"FlateDecode"], [b"Fl"]) and b"/Predictor" not in dict_part:
        return _inflate(raw, budget)
    return None


def _pdf_objects(data: bytes, budget: _Budget) -> Tuple[Dict[int, bytes], Dict[int, bytes]]:
    bodies: Dict[int, bytes] = {}
    streams: Dict[int, bytes] = {}
    heads = []
    for m in _PDF_OBJ.finditer(data):
        heads.append(m)
        if len(heads) >= _MAX_OBJECTS:
            break
    for i, m in enumerate(heads):
        end = heads[i + 1].start() if i + 1 < len(heads) else len(data)
        chunk = data[m.end():end]
        num = int(m.group(1))
        s = _PDF_STREAM.search(chunk)
        if not s:
            bodies[num] = chunk[:20_000]
            continue
        dict_part = chunk[:s.start() + 2]
        bodies[num] = dict_part
        e = chunk.rfind(b"endstream")
        raw = chunk[s.end():e] if e > s.end() else chunk[s.end():]
        if re.search(rb"/Subtype\s*/Image|/Length[123]\b|/Type\s*/XRef", dict_part):
            continue
        dec = _pdf_stream(dict_part, raw.rstrip(b"\r\n"), budget)
        if dec is None:
            continue
        if re.search(rb"/Type\s*/ObjStm", dict_part):
            _pdf_objstm(dict_part, dec, bodies)
        else:
            streams[num] = dec
    return bodies, streams


def _pdf_objstm(dict_part: bytes, dec: bytes, bodies: Dict[int, bytes]) -> None:
    first = re.search(rb"/First\s+(\d+)", dict_part)
    if not first:
        return
    off0 = int(first.group(1))
    nums = [int(x) for x in re.findall(rb"\d+", dec[:off0])]
    pairs = list(zip(nums[0::2], nums[1::2]))[:_MAX_OBJECTS]
    for k, (num, off) in enumerate(pairs):
        end = pairs[k + 1][1] if k + 1 < len(pairs) else len(dec) - off0
        bodies.setdefault(num, dec[off0 + off:off0 + end][:20_000])


def _parse_cmap(data: bytes) -> Optional[Tuple[int, Dict[int, str]]]:
    table: Dict[int, str] = {}
    width = 0

    def uni(h: bytes) -> str:
        h = re.sub(rb"\s", b"", h)
        if len(h) % 4:
            h = h.rjust(len(h) + 4 - len(h) % 4, b"0")
        return bytes.fromhex(h.decode()).decode("utf-16-be", errors="ignore")

    for block in re.findall(rb"beginbfchar(.*?)endbfchar", data, re.S):
        for src, dst in re.findall(rb"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f\s]*)>", block):
            width = width or (len(src) + 1) // 2
            table[int(src, 16)] = uni(dst)
    for block in re.findall(rb"beginbfrange(.*?)endbfrange", data, re.S):
        for lo, hi, rest in re.findall(rb"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>\s*(<[0-9A-Fa-f\s]*>|\[[^\]]*\])", block):
            width = width or (len(lo) + 1) // 2
            a, b = int(lo, 16), int(hi, 16)
            if b < a or b - a > 65_535 or len(table) > 200_000:
                continue
            if rest.startswith(b"["):
                for k, h in enumerate(re.findall(rb"<([0-9A-Fa-f\s]*)>", rest)):
                    table[a + k] = uni(h)
            else:
                base = uni(rest[1:-1])
                if not base:
                    continue
                for k in range(b - a + 1):
                    table[a + k] = base[:-1] + chr(min(ord(base[-1]) + k, 0x10FFFF))
    return (width or 1, table) if table else None


def _pdf_fonts(bodies: Dict[int, bytes], streams: Dict[int, bytes]) -> Dict[bytes, Optional[Tuple[int, Dict[int, str]]]]:
    # Resource names are resolved globally, so a name bound to fonts with different maps is ambiguous (None).
    cmaps: Dict[int, Optional[Tuple[int, Dict[int, str]]]] = {}

    def font_cmap(num: int):
        if num not in cmaps:
            m = re.search(rb"/ToUnicode\s+" + _PDF_REF, bodies.get(num, b""))
            cmaps[num] = _parse_cmap(streams.get(int(m.group(1)), b"")) if m else None
        return cmaps[num]

    out: Dict[bytes, Any] = {}
    seen: Dict[bytes, int] = {}
    for body in bodies.values():
        for m in re.finditer(rb"/Font\s*(<<(?:[^<>]|<<[^<>]*>>)*>>|" + _PDF_REF + rb")", body):
            entries = m.group(1)
            if not entries.startswith(b"<<"):
                entries = bodies.get(int(m.group(2)), b"")
            for name, num in re.findall(rb"/([^\s/<>\[\]()]+)\s+" + _PDF_REF, entries):
                num_i = int(num)
                if name in seen and seen[name] != num_i and font_cmap(seen[name]) != font_cmap(num_i):
                    out[name] = None
                    continue
                seen[name] = num_i
                out.setdefault(name, font_cmap(num_i))
    return out


def _pdf_text(data: bytes) -> str:
    if re.search(rb"/Encrypt\b", data):
        return ""
    budget = _Budget(_MAX_INFLATE)
    bodies, streams = _pdf_objects(data, budget)
    fonts = _pdf_fonts(bodies, streams)
    content: List[int] = []
    for body in bodies.values():
        if not re.search(rb"/Type\s*/Page\b", body):
            continue
        m = re.search(rb"/Contents\s*(\[[^\]]*\]|" + _PDF_REF + rb")", body)
        if m:
            content.extend(int(x) for x in re.findall(_PDF_REF, m.group(1)))
    if not content:
        content = [n for n, s in sorted(streams.items()) if re.search(rb"\bBT\b", s) and re.search(rb"T[Jj]\b|'|\"", s)]
    pages, left = [], _MAX_CONTENT
    for n in dict.fromkeys(content):
        if n in streams and left > 0:
            pages.append(_pdf_content_text(streams[n][:left], fonts))
            left -= len(streams[n])
    return "\n".join(pages)


_PDF_WS = b" \t\r\n\x0c\x00"
_PDF_DELIM = b"()<>[]{}/%"
_PDF_ESC = {ord("n"): b"\n", ord("r"): b"\r", ord("t"): b"\t", ord("b"): b"\b", ord("f"): b"\f"}


def _pdf_literal(data: bytes, i: int) -> Tuple[bytes, int]:
    out = bytearray()
    depth = 1
    i += 1
    n = len(data)
    while i < n:
        c = data[i]
        if c == 0x5C:
            i += 1
            if i >= n:
                break
            c = data[i]
            if c in _PDF_ESC:
                out += _PDF_ESC[c]
            elif 0x30 <= c <= 0x37:
                j = i
                while j < n and j < i + 3 and 0x30 <= data[j] <= 0x37:
                    j += 1
                out.append(int(data[i:j], 8) & 0xFF)
                i = j - 1
            elif c == 0x0D:
                if i + 1 < n and data[i + 1] == 0x0A:
                    i += 1
            elif c != 0x0A:
                out.append(c)
        elif c == 0x28:
            depth += 1
            out.append(c)
        elif c == 0x29:
            depth -= 1
            if depth == 0:
                return bytes(out), i + 1
            out.append(c)
        else:
            out.append(c)
        i += 1
    return bytes(out), i


def _pdf_decode(b: bytes, cmap: Optional[Tuple[int, Dict[int, str]]]) -> str:
    if cmap:
        width, table = cmap
        codes = [int.from_bytes(b[k:k + width], "big") for k in range(0, len(b) - width + 1, width)]
        return "".join(table.get(c, "") for c in codes)
    if b.count(0) * 4 > len(b):     # two-byte glyph ids with no ToUnicode map: unrecoverable, never emit garbage
        return ""
    return b.decode("cp1252", errors="replace")


def _pdf_content_text(data: bytes, fonts: Dict[bytes, Any]) -> str:
    out: List[str] = []
    ops: List[Any] = []
    arrays: List[List[Any]] = []
    cmap = None
    y = 0.0
    leading = 0.0
    last_y: Optional[float] = None
    moved = False
    i, n = 0, len(data)

    def show(s: str) -> None:
        nonlocal last_y, moved
        if not s:
            return
        if last_y is not None and abs(y - last_y) > 1.0:
            out.append("\n")
        elif moved and out and not out[-1].endswith((" ", "\n")) and not s.startswith(" "):
            out.append(" ")
        last_y, moved = y, False
        out.append(s)

    def num(k: int) -> float:
        v = ops[k] if -len(ops) <= k < len(ops) else 0.0
        return v if isinstance(v, float) else 0.0

    while i < n:
        c = data[i]
        if c in _PDF_WS:
            i += 1
        elif c == 0x25:
            while i < n and data[i] not in b"\r\n":
                i += 1
        elif c == 0x28:
            s, i = _pdf_literal(data, i)
            (arrays[-1] if arrays else ops).append(s)
        elif c == 0x3C:
            if data[i + 1:i + 2] == b"<":
                i += 2
                continue
            j = data.find(b">", i)
            j = n if j < 0 else j
            h = re.sub(rb"[^0-9A-Fa-f]", b"", data[i + 1:j])
            (arrays[-1] if arrays else ops).append(bytes.fromhex((h + b"0" if len(h) % 2 else h).decode()))
            i = j + 1
        elif c == 0x3E:
            i += 1
        elif c == 0x5B:
            arrays.append([])
            i += 1
        elif c == 0x5D:
            arr = arrays.pop() if arrays else []
            (arrays[-1] if arrays else ops).append(arr)
            i += 1
        elif c == 0x2F:
            j = i + 1
            while j < n and data[j] not in _PDF_WS and data[j] not in _PDF_DELIM:
                j += 1
            (arrays[-1] if arrays else ops).append(("name", data[i + 1:j]))
            i = j
        elif c in b"+-.0123456789":
            j = i + 1
            while j < n and data[j] in b"0123456789.":
                j += 1
            try:
                v: Any = float(data[i:j])
            except ValueError:
                v = 0.0
            (arrays[-1] if arrays else ops).append(v)
            i = j
        else:
            j = i
            while j < n and data[j] not in _PDF_WS and data[j] not in _PDF_DELIM:
                j += 1
            op = data[i:j] or data[i:i + 1]
            i = max(j, i + 1)
            if op == b"ID":
                k = re.search(rb"\sEI(?=[\s]|$)", data[i:])
                i = n if k is None else i + k.end()
            elif op == b"Tf":
                name = next((o[1] for o in ops if isinstance(o, tuple)), None)
                cmap = fonts.get(name) if name is not None else None
            elif op == b"BT":
                y = 0.0
            elif op in (b"Td", b"TD"):
                ty = num(-1)
                y += ty
                if op == b"TD":
                    leading = -ty
                moved = True
            elif op == b"Tm":
                y = num(-1)
                moved = True
            elif op == b"TL":
                leading = num(-1)
            elif op == b"T*":
                y -= leading or 12.0
                moved = True
            elif op in (b"Tj", b"'", b'"'):
                if op != b"Tj":
                    y -= leading or 12.0
                s = next((o for o in reversed(ops) if isinstance(o, bytes)), b"")
                show(_pdf_decode(s, cmap))
            elif op == b"TJ":
                arr = next((o for o in reversed(ops) if isinstance(o, list)), [])
                parts = []
                for item in arr:
                    if isinstance(item, bytes):
                        parts.append(_pdf_decode(item, cmap))
                    elif isinstance(item, float) and item < -250 and parts and not parts[-1].endswith(" "):
                        parts.append(" ")
                show("".join(parts))
            ops = []
            arrays = []
    return "".join(out)


# ------------------------------------------------------------------------------------------------------------------- facts


@dataclass
class Fact:
    value: Any
    evidence: str = ""
    confidence: float = 0.0


@dataclass
class Role:
    title: str
    company: str
    start: str
    end: Optional[str]
    evidence: str = ""
    confidence: float = 0.0
    months: int = 0
    span: Tuple[int, int] = (0, 0)
    precise: bool = False
    line: int = -1


@dataclass
class Education:
    degree: str
    level: str
    field: str = ""
    institution: str = ""
    graduation_year: Optional[int] = None
    evidence: str = ""
    confidence: float = 0.0


@dataclass
class Skill:
    name: str
    evidence: str = ""
    confidence: float = 0.0
    years: Optional[float] = None
    years_evidence: str = ""
    years_confidence: float = 0.0


@dataclass
class ResumeFacts:
    name: Optional[Fact] = None
    emails: List[Fact] = field(default_factory=list)
    phones: List[Fact] = field(default_factory=list)
    links: Dict[str, Fact] = field(default_factory=dict)
    city: Optional[Fact] = None
    region: Optional[Fact] = None
    postal_code: Optional[Fact] = None
    country: Optional[Fact] = None
    years_experience: Optional[Fact] = None
    roles: List[Role] = field(default_factory=list)
    education: List[Education] = field(default_factory=list)
    skills: Dict[str, Skill] = field(default_factory=dict)
    certifications: List[Fact] = field(default_factory=list)


# canonical -> (aliases matched case-insensitively anywhere, aliases matched case-sensitively only as list items)
SKILLS: Dict[str, Tuple[Tuple[str, ...], Tuple[str, ...]]] = {
    "python": (("python", "python3"), ()), "java": (("java",), ()), "javascript": (("javascript", "js", "ecmascript", "es6"), ()),
    "typescript": (("typescript",), ("TS",)), "go": (("golang",), ("Go",)), "rust": (("Rust",), ()), "c": ((), ("C",)),
    "c++": (("c++", "cpp"), ()), "c#": (("c#", "csharp"), ()), "ruby": (("ruby",), ()), "php": (("php",), ()),
    "kotlin": (("kotlin",), ()), "swift": ((), ("Swift",)), "scala": (("scala",), ()), "r": ((), ("R",)), "sql": (("sql",), ()),
    "bash": (("bash", "shell scripting"), ()), "perl": (("perl",), ()), "elixir": (("elixir",), ()), "haskell": (("haskell",), ()),
    "dart": ((), ("Dart",)), "objective-c": (("objective-c",), ()), "lua": (("lua",), ()), "matlab": (("matlab",), ()),
    "react": (("React", "react.js", "reactjs"), ()), "react native": (("react native",), ()),
    "angular": (("angular", "angularjs"), ()), "vue": (("vue", "vue.js", "vuejs"), ()), "next.js": (("next.js", "nextjs"), ()),
    "node.js": (("node.js", "nodejs", "Node"), ()), "express": (("express.js", "expressjs"), ("Express",)),
    "django": (("django",), ()), "flask": (("flask",), ()), "fastapi": (("fastapi",), ()),
    "spring": (("spring boot", "spring framework"), ("Spring",)), "rails": (("ruby on rails", "rails"), ()),
    ".net": ((".net", "dotnet", "asp.net"), ()), "laravel": (("laravel",), ()), "svelte": (("svelte",), ()),
    "flutter": (("flutter",), ()), "pytorch": (("pytorch",), ()), "tensorflow": (("tensorflow",), ()), "keras": (("keras",), ()),
    "scikit-learn": (("scikit-learn", "sklearn"), ()), "pandas": (("pandas",), ()), "numpy": (("numpy",), ()),
    "spark": (("apache spark", "pyspark", "Spark"), ()), "hadoop": (("hadoop",), ()), "kafka": (("apache kafka", "kafka"), ()),
    "graphql": (("graphql",), ()), "grpc": (("grpc",), ()), "redux": (("redux",), ()), "celery": (("celery",), ()),
    "html": (("html", "html5"), ()), "css": (("css", "css3"), ()), "sass": (("sass", "scss"), ()),
    "tailwind": (("tailwind", "tailwindcss"), ()),
    "postgresql": (("postgresql", "postgres", "psql"), ()), "mysql": (("mysql",), ()), "mongodb": (("mongodb", "mongo"), ()),
    "redis": (("redis",), ()), "sqlite": (("sqlite",), ()), "oracle": (("oracle db", "oracle database"), ("Oracle",)),
    "sql server": (("sql server", "mssql"), ()), "cassandra": (("cassandra",), ()), "dynamodb": (("dynamodb",), ()),
    "elasticsearch": (("elasticsearch", "elastic search"), ()), "snowflake": (("snowflake",), ()),
    "bigquery": (("bigquery",), ()), "neo4j": (("neo4j",), ()), "mariadb": (("mariadb",), ()),
    "aws": (("aws", "amazon web services"), ()), "gcp": (("gcp", "google cloud", "google cloud platform"), ()),
    "azure": (("azure", "microsoft azure"), ()),
    "docker": (("docker",), ()), "kubernetes": (("kubernetes", "k8s"), ()), "terraform": (("terraform",), ()),
    "ansible": (("ansible",), ()), "jenkins": (("jenkins",), ()), "git": (("git",), ()), "github actions": (("github actions",), ()),
    "circleci": (("circleci",), ()), "linux": (("linux",), ()), "nginx": (("nginx",), ()),
    "airflow": (("apache airflow", "Airflow"), ()), "helm": (("Helm",), ()), "prometheus": (("prometheus",), ()),
    "grafana": (("grafana",), ()), "rabbitmq": (("rabbitmq",), ()), "webpack": (("webpack",), ()),
    "selenium": (("selenium",), ()), "cypress": (("cypress",), ()), "jest": (("Jest",), ()), "pytest": (("pytest",), ()),
}
_NOT_FOLLOWED = {"react": r"(?!\s+native)"}


def _alias_rx(alias: str) -> str:
    # Capitalised aliases ("React", "Helm") are common English words in lower case, so they match case-sensitively.
    tail = r"(?![\w+#])" if alias[-1] in "+#" else r"(?![\w+#]|\.\w)"
    body = re.escape(alias) + _NOT_FOLLOWED.get(alias.lower(), "")
    return r"(?<![\w+#.])" + (body if alias != alias.lower() else "(?i:" + body + ")") + tail


_SKILL_RX = {canon: re.compile("|".join(_alias_rx(a) for a in loose)) for canon, (loose, _) in SKILLS.items() if loose}
_SKILL_LABEL_RX = {canon: re.compile("|".join(_alias_rx(a.lower()) for a in loose)) for canon, (loose, _) in SKILLS.items() if loose}
_SKILL_STRICT_RX = {canon: re.compile("|".join(r"(?:^|(?<=[,|/;•·:(])|(?<=[,|/;•·:(]\s))" + re.escape(a) + r"(?=\s*(?:[,|/;)]|$))"
                                               for a in strict))
                    for canon, (_, strict) in SKILLS.items() if strict}
_SKILL_LABEL_STRICT_RX = {canon: re.compile("|".join(r"\b(?:with|in|using|of|on)\s+" + re.escape(a.lower()) +
                                                     r"(?=\s*(?:\?|$|,|\)|\s+(?:and|or|experience|programming|language|development)\b))"
                                                     for a in strict))
                          for canon, (_, strict) in SKILLS.items() if strict}

_MONTHS = {"jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6, "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12}
_MON = r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\.?"
_DATE = r"(?:" + _MON + r"\s*,?\s*(?:19|20)\d{2}|(?:0?[1-9]|1[0-2])\s*[/.]\s*(?:19|20)\d{2}|(?:19|20)\d{2}\s*[/.-]\s*(?:0[1-9]|1[0-2])(?!\d)|(?:19|20)\d{2})"
_PRESENT = r"(?:present|current(?:ly)?|now|today|ongoing|till date|to date|date)"
_RANGE_RE = re.compile(r"(?<![\w/])(?P<s>" + _DATE + r")\s*(?:-|–|—|−|~|to|until|till|through)\s*(?P<e>" + _DATE + r"|" + _PRESENT +
                       r")(?![\w/])", re.I)
_YEAR_RE = re.compile(r"(?<!\d)((?:19|20)\d{2})(?!\d)")
_EMAIL_RE = re.compile(r"(?<![\w.+-])[\w.+-]{1,64}@[A-Za-z0-9-]{1,63}(?:\.[A-Za-z0-9-]{1,63})*\.[A-Za-z]{2,24}(?![\w-])")
_PHONE_RE = re.compile(r"(?<![\w+])(\+?\d[\d ().-]{6,18}\d)(?!\w)")
_URL_RE = re.compile(r"(?<![\w@./-])((?:https?://)?(?:www\.)?[A-Za-z0-9-]{1,63}(?:\.[A-Za-z0-9-]{1,63})*\.[A-Za-z]{2,24}"
                     r"(?:/[^\s)\]>,;\"'|]*)?)", re.I)
_LINKEDIN_RE = re.compile(r"(?:https?://)?(?:[a-z]{2,3}\.)?linkedin\.com/in/([\w%-]{2,100})/?", re.I)
_GITHUB_RE = re.compile(r"(?:https?://)?(?:www\.)?github\.com/([A-Za-z0-9-]{1,39})(?![\w-])/?", re.I)
_GITHUB_RESERVED = {"orgs", "features", "about", "pricing", "topics", "collections", "marketplace", "sponsors", "settings", "login"}
_NOT_WEBSITE = re.compile(r"linkedin\.com|github\.com|gmail\.com|outlook\.com|yahoo\.com|hotmail\.com", re.I)
_WEBSITE_LABEL = re.compile(r"\b(portfolio|website|web site|blog|personal (?:site|page)|homepage|home page)\b", re.I)
_BULLET_RE = re.compile(r"^\s*[•\-*▪◦●·‣–—>]\s*")
_TITLE_RE = re.compile(r"\b(engineer|developer|programmer|architect|manager|lead|analyst|scientist|consultant|intern|designer|"
                       r"director|administrator|specialist|sde|sre|devops|head|vp|vice president|officer|researcher|tester|"
                       r"qa|technician|associate|founder|co-founder|cto|ceo|principal|staff|fellow|trainee|apprentice|"
                       r"member of technical staff|mts)\b", re.I)
_INSTITUTION_RE = re.compile(r"(?i:\b(?:university|universit[aéy]|college|institute|institution|school|academy|polytechnic)\b)|"
                             r"\b(?:IIT|NIT|IIIT|BITS)\b")
_DEGREES: List[Tuple[str, "re.Pattern[str]"]] = [
    ("doctor", re.compile(r"\bPh\.?\s?D\b\.?|(?i:\bdoctor(?:ate)? of [a-z]+|\bdoctorate\b)")),
    ("master", re.compile(r"(?i:\bmaster'?s?(?: degree)?(?: of [a-z]+(?: (?:and|&) [a-z]+)?(?: administration)?)?)|"
                          r"\bM\.?\s?Tech\b\.?|\bM\.?\s?Sc?\b\.?|\bM\.?\s?E\b\.?|\bM\.?\s?Eng\b\.?|\bMBA\b|\bMCA\b|\bM\.?\s?A\b\.?")),
    ("bachelor", re.compile(r"(?i:\bbachelor'?s?(?: degree)?(?: of [a-z]+(?: (?:and|&) [a-z]+)?)?)|"
                            r"\bB\.?\s?Tech\b\.?|\bB\.?\s?Sc?\b\.?|\bB\.?\s?E\b\.?|\bB\.?\s?Eng\b\.?|\bBCA\b|\bB\.?\s?A\b\.?")),
    ("associate", re.compile(r"(?i:\bassociate'?s? (?:degree|of [a-z]+))")),
    ("diploma", re.compile(r"(?i:\bdiploma\b)")),
]
_LEVEL_RANK = {"doctor": 5, "master": 4, "bachelor": 3, "associate": 2, "diploma": 1}
_EXPLICIT_YOE_RE = re.compile(r"(?:over|more than|nearly|almost|about|around|~)?\s*(\d{1,2}(?:\.\d)?)\s*(\+)?\s*(?:years?|yrs?)\b"
                              r"(?:\s+of)?(?:\s+(?:professional|industry|hands-on|relevant|total|overall|software|work|"
                              r"engineering|development|it|combined))*\s+experience\b(?P<after>.{0,60})", re.I)
_YEARS_NUM = r"(\d{1,2}(?:\.\d)?)\s*\+?\s*(?:years?|yrs?)\b"
_SKILL_YEARS_AFTER = re.compile(r"^\s*(?:[(:\-–—,]\s*)" + _YEARS_NUM, re.I)
_SKILL_YEARS_BEFORE = re.compile(_YEARS_NUM + r"(?:\s+of)?(?:\s+(?:professional|hands-on|production|commercial|industry|working))*"
                                 r"(?:\s+experience)?(?:\s+(?:with|in|using|on|of))?\s*$", re.I)

_SECTIONS: List[Tuple[str, "re.Pattern[str]"]] = [(k, re.compile(r"^(?:" + rx + r")$", re.I)) for k, rx in [
    ("experience", r"(?:work |professional |employment |career |relevant |industry )?(?:experience|history)|employment(?: history)?|"
                   r"work history|career history|experience (?:and|&) projects"),
    ("education", r"education(?:al)?(?: (?:background|history|(?:and|&) (?:training|certifications?)))?|academics?|"
                  r"academic (?:background|qualifications?)|qualifications"),
    ("skills", r"(?:technical |core |key |professional )?(?:skills|competencies|technologies|tech stack|toolbox|expertise|"
               r"skills (?:and|&) (?:tools|technologies|expertise))(?: summary)?"),
    ("projects", r"(?:personal |selected |side |key |academic |open source )?projects"),
    ("certifications", r"certifications?(?: (?:and|&) (?:licenses|courses|training))?|licenses(?: (?:and|&) certifications)?|"
                       r"courses|training"),
    ("summary", r"(?:professional |career )?(?:summary|profile|objective)|about(?: me)?|overview"),
    ("other", r"awards|honou?rs|achievements|publications|volunteer(?:ing)?(?: experience)?|interests|hobbies|languages|"
              r"references|activities|leadership|extracurricular\w*|contact(?: information)?|personal (?:details|information)"),
]]
_SKILL_LINE_RE = re.compile(r"^(?:technical skills|skills|languages|programming languages|frameworks|libraries|databases|cloud|tools|"
                            r"technologies|tech stack|platforms|devops|infrastructure|data)\b[^:]{0,30}:", re.I)

_CITIES: Dict[str, str] = {
    "bengaluru": "India", "bangalore": "India", "hyderabad": "India", "pune": "India", "mumbai": "India", "new delhi": "India",
    "delhi": "India", "gurugram": "India", "gurgaon": "India", "noida": "India", "chennai": "India", "kolkata": "India",
    "ahmedabad": "India", "kochi": "India", "jaipur": "India", "chandigarh": "India", "indore": "India",
    "london": "United Kingdom", "manchester": "United Kingdom", "edinburgh": "United Kingdom", "berlin": "Germany",
    "munich": "Germany", "hamburg": "Germany", "amsterdam": "Netherlands", "dublin": "Ireland", "paris": "France",
    "madrid": "Spain", "barcelona": "Spain", "lisbon": "Portugal", "warsaw": "Poland", "stockholm": "Sweden", "zurich": "Switzerland",
    "toronto": "Canada", "vancouver": "Canada", "montreal": "Canada", "san francisco": "United States",
    "new york": "United States", "seattle": "United States", "austin": "United States", "boston": "United States",
    "chicago": "United States", "los angeles": "United States", "san jose": "United States", "sydney": "Australia",
    "melbourne": "Australia", "singapore": "Singapore", "tokyo": "Japan", "dubai": "United Arab Emirates", "tel aviv": "Israel",
    "sao paulo": "Brazil", "são paulo": "Brazil", "mexico city": "Mexico", "nairobi": "Kenya", "lagos": "Nigeria",
}
_COUNTRIES: Dict[str, str] = {
    "india": "India", "united states": "United States", "usa": "United States", "u.s.a.": "United States",
    "united kingdom": "United Kingdom", "uk": "United Kingdom", "england": "United Kingdom", "germany": "Germany",
    "netherlands": "Netherlands", "ireland": "Ireland", "france": "France", "spain": "Spain", "portugal": "Portugal",
    "poland": "Poland", "sweden": "Sweden", "switzerland": "Switzerland", "canada": "Canada", "australia": "Australia",
    "singapore": "Singapore", "japan": "Japan", "united arab emirates": "United Arab Emirates", "uae": "United Arab Emirates",
    "israel": "Israel", "brazil": "Brazil", "mexico": "Mexico", "kenya": "Kenya", "nigeria": "Nigeria",
}
_PLACE_RX = re.compile(r"(?<![\w-])(" + "|".join(re.escape(k) for k in sorted({**_CITIES, **_COUNTRIES}, key=len, reverse=True)) +
                       r")(?![\w-])", re.I)

# State and province codes: USPS, Canada Post, Australian states and territories, ISO 3166-2:IN. Mirrored in
# extension/src/shared/options.js.
_US_STATES = {
    "AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas", "CA": "California", "CO": "Colorado", "CT": "Connecticut",
    "DE": "Delaware", "FL": "Florida", "GA": "Georgia", "HI": "Hawaii", "ID": "Idaho", "IL": "Illinois", "IN": "Indiana",
    "IA": "Iowa", "KS": "Kansas", "KY": "Kentucky", "LA": "Louisiana", "ME": "Maine", "MD": "Maryland", "MA": "Massachusetts",
    "MI": "Michigan", "MN": "Minnesota", "MS": "Mississippi", "MO": "Missouri", "MT": "Montana", "NE": "Nebraska", "NV": "Nevada",
    "NH": "New Hampshire", "NJ": "New Jersey", "NM": "New Mexico", "NY": "New York", "NC": "North Carolina", "ND": "North Dakota",
    "OH": "Ohio", "OK": "Oklahoma", "OR": "Oregon", "PA": "Pennsylvania", "RI": "Rhode Island", "SC": "South Carolina",
    "SD": "South Dakota", "TN": "Tennessee", "TX": "Texas", "UT": "Utah", "VT": "Vermont", "VA": "Virginia", "WA": "Washington",
    "WV": "West Virginia", "WI": "Wisconsin", "WY": "Wyoming", "DC": "District of Columbia",
}
_CA_PROVINCES = {
    "AB": "Alberta", "BC": "British Columbia", "MB": "Manitoba", "NB": "New Brunswick", "NL": "Newfoundland and Labrador",
    "NS": "Nova Scotia", "NT": "Northwest Territories", "NU": "Nunavut", "ON": "Ontario", "PE": "Prince Edward Island",
    "QC": "Quebec", "SK": "Saskatchewan", "YT": "Yukon",
}
_AU_STATES = {
    "NSW": "New South Wales", "VIC": "Victoria", "QLD": "Queensland", "SA": "South Australia", "WA": "Western Australia",
    "TAS": "Tasmania", "ACT": "Australian Capital Territory", "NT": "Northern Territory",
}
# TG, the earlier ISO code for Telangana, is kept: it clashes with no other table.
_IN_STATES = {
    "AN": "Andaman and Nicobar Islands", "AP": "Andhra Pradesh", "AR": "Arunachal Pradesh", "AS": "Assam", "BR": "Bihar",
    "CH": "Chandigarh", "CG": "Chhattisgarh", "DH": "Dadra and Nagar Haveli and Daman and Diu", "DL": "Delhi", "GA": "Goa",
    "GJ": "Gujarat", "HR": "Haryana", "HP": "Himachal Pradesh", "JK": "Jammu and Kashmir", "JH": "Jharkhand", "KA": "Karnataka",
    "KL": "Kerala", "LA": "Ladakh", "LD": "Lakshadweep", "MP": "Madhya Pradesh", "MH": "Maharashtra", "MN": "Manipur",
    "ML": "Meghalaya", "MZ": "Mizoram", "NL": "Nagaland", "OD": "Odisha", "PB": "Punjab", "PY": "Puducherry", "RJ": "Rajasthan",
    "SK": "Sikkim", "TN": "Tamil Nadu", "TS": "Telangana", "TG": "Telangana", "TR": "Tripura", "UP": "Uttar Pradesh",
    "UK": "Uttarakhand", "WB": "West Bengal",
}
_REGION_EXTRA_NAMES = {"orissa": ("India", "Odisha"), "pondicherry": ("India", "Puducherry"), "uttaranchal": ("India", "Uttarakhand"),
                       "newfoundland": ("Canada", "Newfoundland and Labrador")}
_PRIMARY_REGIONS = ("United States", "Canada")
_REGION_ALSO_COUNTRY = {"georgia", "punjab"}       # a state elsewhere too: the country is never read from these names alone


def _fold(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", s.casefold()) if not unicodedata.combining(c)).strip()


_REGION_CODES: Dict[str, List[Tuple[str, str]]] = {}
_REGION_NAMES: Dict[str, List[Tuple[str, str]]] = {}
for _country, _table in (("United States", _US_STATES), ("Canada", _CA_PROVINCES), ("Australia", _AU_STATES), ("India", _IN_STATES)):
    for _code, _name in _table.items():
        _REGION_CODES.setdefault(_code, []).append((_country, _name))
        if (_country, _name) not in _REGION_NAMES.setdefault(_fold(_name), []):
            _REGION_NAMES[_fold(_name)].append((_country, _name))
for _k, _v in _REGION_EXTRA_NAMES.items():
    _REGION_NAMES.setdefault(_k, []).append(_v)
del _country, _table, _code, _name, _k, _v

_COUNTRY_CODES = {"US": "United States", "U.S.": "United States", "GB": "United Kingdom", "AU": "Australia"}
_TRAILING_CODES = {"CA": "Canada", "IN": "India"}  # also state codes: a country only after a city and a state
_POSTAL_RX = [(country, re.compile(r"(?:(.*?\S)\s+)?(" + rx + ")")) for country, rx in (
    ("Canada", r"[ABCEGHJ-NPRSTVXY]\d[ABCEGHJ-NPRSTV-Z] ?\d[ABCEGHJ-NPRSTV-Z]\d"),
    ("United Kingdom", r"[A-PR-UWYZ][A-HK-Y]?\d[A-Z\d]? ?\d[ABD-HJLNP-UW-Z]{2}"),
    ("", r"\d{5}(?:-\d{4})?"),          # a US ZIP code, but also the shape of many other countries' codes
    ("", r"\d{3} ?\d{3}"),              # an Indian PIN code, but also Singapore's and others'
)]
_AU_POSTAL = re.compile(r"(?:(.*\S)\s+)?(" + "|".join(_AU_STATES) + r")\s+(\d{4})")
_LOC_LABEL = re.compile(r"^(?:(?:current|present|home|residential|mailing)\s+)?(?:location|address|city|residence)\s*[:\-–—]\s*|"
                        r"(?:^|\s)(?:(?:currently|presently)\s+)?(?:based|located|living|residing|lives|resides)\s+(?:in|at)\s+|"
                        r"(?:^|\s)(?:currently|presently)\s+in\s+", re.I)
_LOC_STOP = re.compile(r"\s+(?:with|and|for|since|who|where|while|working|building|seeking|looking)\b|[;!?]|(?<!\bSt)(?<!\bMt)(?<!\bFt)\.\s")
_NOT_CURRENT = re.compile(r"relocat|open to|willing|prefer|target|desired|seeking|looking for|citizen|nationality|visa|authori[sz]|"
                          r"permit|sponsor|passport|born|birth|hometown|native|permanent|origin|\blanguages?\b|travel|interests?\b|"
                          r"hobbies", re.I)
_OTHER_LABEL = re.compile(r"^[^\W\d_][\w ./&-]{0,30}:")
_NOT_CITY = re.compile(r"(?i)\b(?:corp(?:oration)?|inc|llc|ltd|limited|labs?|technolog(?:y|ies)|solutions|systems|group|company|pvt|"
                       r"gmbh|software|services|consulting|bank|road|street|avenue|lane|drive|apt|apartment|flat|suite|floor|block|"
                       r"sector|building|tower|resume|curriculum|vitae|email|phone|mobile|page)\b")
_CITY_SHAPE = re.compile(r"[^\W\d_][^\W\d_'’.-]*(?:[ '’.-]+[^\W\d_][^\W\d_'’.-]*){0,3}")
_CONTACT_HEADING = re.compile(r"^\W*(?:contact|personal)\b", re.I)
_ENTRY_SECTIONS = ("experience", "education", "projects")
_LOC_FIELDS = ("city", "region", "postal_code", "country")


def _snip(line: str, m: Optional["re.Match[str]"] = None) -> str:
    line = line.strip()
    if len(line) <= 80:
        return line
    if m is None:
        return line[:80]
    start = max(0, min(m.start() - 20, len(line) - 80))
    return line[start:start + 80]


def _now_month(now: Any) -> int:
    d = now or date.today()
    if isinstance(d, datetime):
        d = d.date()
    return d.year * 12 + d.month - 1


def _parse_date(s: str) -> Tuple[Optional[int], bool]:
    s = s.strip().lower()
    y = _YEAR_RE.search(s)
    if not y:
        return None, False
    year = int(y.group(1))
    mon = re.match(r"[a-z]{3}", s)
    if mon and mon.group(0) in _MONTHS:
        return year * 12 + _MONTHS[mon.group(0)] - 1, True
    m = re.match(r"(\d{1,2})\s*[/.]", s) or re.search(r"(?:19|20)\d{2}\s*[/.-]\s*(\d{2})", s)
    if m and 1 <= int(m.group(1)) <= 12:
        return year * 12 + int(m.group(1)) - 1, True
    return year * 12, False


def _range_months(m: "re.Match[str]", now_idx: int) -> Optional[Tuple[int, int, bool, bool]]:
    start, sp = _parse_date(m.group("s"))
    if start is None:
        return None
    e = m.group("e")
    if re.fullmatch(_PRESENT, e.strip(), re.I):
        end, ep, present = now_idx + 1, True, True
    else:
        end, ep = _parse_date(e)
        if end is None:
            return None
        end, present = (end + 1 if ep else end), False
    end = min(end, now_idx + 1)
    if start < 1960 * 12 or end <= start or end - start > 50 * 12:
        return None
    return start, end, sp and ep, present


def _union_months(intervals: Iterable[Tuple[int, int]]) -> int:
    total, cur = 0, None
    for s, e in sorted(intervals):
        if cur is None or s > cur[1]:
            if cur:
                total += cur[1] - cur[0]
            cur = [s, e]
        else:
            cur[1] = max(cur[1], e)
    return total + (cur[1] - cur[0] if cur else 0)


def _fmt_month(idx: int) -> str:
    return f"{idx // 12:04d}-{idx % 12 + 1:02d}"


def _sections(lines: List[str]) -> List[str]:
    out, cur = [], ""
    for ln in lines:
        head = re.sub(r"^[#=*\s]+|[:#=*\s]+$", "", ln).strip()
        if 0 < len(head) <= 45 and not _BULLET_RE.match(ln):
            hit = next((k for k, rx in _SECTIONS if rx.match(head)), None)
            if hit:
                cur = hit
                out.append("heading")
                continue
        out.append(cur)
    return out


def _is_list_line(line: str) -> bool:
    return bool(_SKILL_LINE_RE.match(line)) or len(re.findall(r"[,|/;•·]", line)) >= 2


def _split_parts(s: str) -> List[str]:
    parts = re.split(r"\s+[|•·]\s+|\s*\|\s*|\s+[-–—]\s+|,\s+|\t+|\s{3,}", s)
    return [p.strip(" ()[]-–—|,.:") for p in parts if p and p.strip(" ()[]-–—|,.:")]


def _title_company(context: str) -> Tuple[str, str]:
    m = re.search(r"\s(?:at|@)\s", context)
    if m:
        title = _split_parts(context[:m.start()])
        company = _split_parts(context[m.end():])
        return (title[-1] if title else ""), (company[0] if company else "")
    title, company = "", ""
    for part in _split_parts(context):
        if _PLACE_RX.fullmatch(part) or re.fullmatch(r"(?i)remote|hybrid|on-?site", part):
            continue
        if not title and _TITLE_RE.search(part):
            title = part
        elif not company and not _TITLE_RE.search(part):
            company = part
    return title, company


def extract_facts(text: str, *, now: Any = None) -> ResumeFacts:
    facts = ResumeFacts()
    text = (text or "")[:_MAX_TEXT]
    lines = [ln.strip() for ln in text.split("\n")]
    secs = _sections(lines)
    now_idx = _now_month(now)
    first_heading = next((i for i, s in enumerate(secs) if s == "heading"), len(lines))
    header_idx = [i for i in range(min(first_heading, 12)) if lines[i]]

    _contacts(facts, lines, header_idx)
    _location(facts, lines, secs, header_idx)
    if header_idx:
        cand = lines[header_idx[0]]
        if (re.fullmatch(r"[^\W\d_][^\W\d_.'-]*(?:[ .'-]+[^\W\d_][^\W\d_.'-]*){1,3}\.?", cand) and len(cand) <= 50
                and not _TITLE_RE.search(cand) and not re.search(r"(?i)resume|curriculum|vitae", cand)):
            facts.name = Fact(cand, _snip(cand), 0.6)

    has_exp = "experience" in secs
    _roles(facts, lines, secs, now_idx, has_exp)
    _total_years(facts, lines, secs)
    _education(facts, lines, secs, now_idx)
    _skills(facts, lines, secs)
    for i, ln in enumerate(lines):
        if not ln or secs[i] == "heading":
            continue
        if secs[i] == "certifications" or (secs[i] != "education" and re.search(r"(?i)\bcertified\b", ln)):
            v = _BULLET_RE.sub("", ln)[:120]
            if all(c.value != v for c in facts.certifications):
                facts.certifications.append(Fact(v, _snip(ln), 0.9 if secs[i] == "certifications" else 0.7))
    return facts


def _contacts(facts: ResumeFacts, lines: List[str], header_idx: List[int]) -> None:
    header = set(header_idx)
    seen: set = set()
    websites: List[Tuple[str, str, bool, bool]] = []
    for i, ln in enumerate(lines):
        for m in _EMAIL_RE.finditer(ln):
            v = m.group(0).lower()
            if v not in seen:
                seen.add(v)
                facts.emails.append(Fact(v, _snip(ln, m), 0.95))
        bare = _EMAIL_RE.sub(" ", ln)
        for m in _PHONE_RE.finditer(bare):
            raw = m.group(1)
            digits = re.sub(r"\D", "", raw)
            if not 10 <= len(digits) <= 15 or _RANGE_RE.search(raw) or re.fullmatch(r"[\d.]+", raw):
                continue
            if digits not in seen:
                seen.add(digits)
                facts.phones.append(Fact(raw.strip(), _snip(ln, m), 0.9))
        m = _LINKEDIN_RE.search(bare)
        if m and "linkedin" not in facts.links:
            facts.links["linkedin"] = Fact("https://www.linkedin.com/in/" + m.group(1), _snip(ln, m), 0.95)
        m = _GITHUB_RE.search(bare)
        if m and "github" not in facts.links and m.group(1).lower() not in _GITHUB_RESERVED:
            facts.links["github"] = Fact("https://github.com/" + m.group(1), _snip(ln, m), 0.95 if i in header else 0.85)
        for m in _URL_RE.finditer(bare):
            url = m.group(1).rstrip(".")
            explicit = bool(re.match(r"(?i)https?://|www\.", url))
            if _NOT_WEBSITE.search(url) or re.fullmatch(r"[\d.]+", url) or \
                    (not explicit and re.search(r"(?i)\.(?:js|net|py|ts|md|txt|pdf|docx?)$", url)):
                continue
            labelled = bool(_WEBSITE_LABEL.search(ln))
            if (explicit and i in header) or labelled:
                websites.append((url if url.lower().startswith("http") else "https://" + url, _snip(ln, m), i in header, labelled))
    if websites:
        url, ev, _, labelled = websites[0]
        facts.links["website"] = Fact(url, ev, 0.9 if labelled or len({w[0] for w in websites}) == 1 else 0.6)


_SKILL_WORDS = {_fold(a) for loose, strict in SKILLS.values() for a in loose + strict} | set(SKILLS)
_LOC_CONF = {1: 0.8, 2: 0.75, 3: 0.7, 4: 0.4}    # never at the fill threshold: a resume location is only ever a suggestion


def _country_token(p: str) -> str:
    name = _COUNTRIES.get(_fold(p)) or _COUNTRIES.get(_fold(p) + ".")
    if name and (len(p.rstrip(".")) > 3 or p.isupper()):
        return name
    return _COUNTRY_CODES.get(p, "")


def _region_token(p: str) -> bool:
    return p in _REGION_CODES or _fold(p) in _REGION_NAMES


def _city_name(p: str, labelled: bool) -> Tuple[str, bool]:
    """(city, in the city table) or ("", False) when the text does not look like a town name."""
    if _fold(p) in _CITIES:
        return p, True
    words = p.split()
    if len(words) >= 3:
        for n in (3, 2, 1):
            tail = " ".join(words[-n:])
            if n < len(words) and _fold(tail) in _CITIES:   # a name run into the town on one PDF line
                return tail, True
        if not labelled:
            return "", False
    if (not _CITY_SHAPE.fullmatch(p) or not p[0].isupper() or not 3 <= len(p) <= 40 or _NOT_CITY.search(p) or _TITLE_RE.search(p)
            or _INSTITUTION_RE.search(p) or _fold(p) in _COUNTRIES or _fold(p) in _SKILL_WORDS):
        return "", False
    return p, False


def _resolve_region(raw: str, kind: str, strong: str, hints: Sequence[str]) -> Tuple[str, str, bool]:
    """(region, country it names or "", verified): a code or name from the tables, narrowed by the country evidence."""
    if kind == "text":
        return raw, "", False
    cands = list(_REGION_CODES.get(raw, []) if kind == "code" else _REGION_NAMES.get(_fold(raw), []))
    if strong:
        cands = [c for c in cands if c[0] == strong]
        if not cands:
            return "", "", False
    else:
        for h in hints:
            near = [c for c in cands if c[0] == h]
            if h and near:
                cands = near
                break
    if len(cands) > 1:
        top = [c for c in cands if c[0] in _PRIMARY_REGIONS]
        cands = top if len(top) == 1 else cands
    if len(cands) != 1:
        return raw, "", False
    country, name = cands[0]
    if kind == "name" and _fold(raw) in _REGION_ALSO_COUNTRY and not strong:
        return name, "", True
    return name, country, True


def _parse_place(seg: str, labelled: bool = False, name_line: bool = False) -> Optional[Dict[str, Any]]:
    """City, region, postal code and country read right to left from one place ("Seattle, WA 98101", "Pune 411001, India")."""
    s = re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", seg)
    s = re.sub(r"\s+[-–—]\s+|(?<=[^\W\d_])\s*[-–—]\s*(?=\d)", ", ", s)
    parts = [p.strip(" ;:") for p in s.split(",")]
    parts = [p for p in parts if p and not re.fullmatch(r"(?i)remote|hybrid|on-?site|in-?office|\.+", p)]
    if not parts or len(parts) > 6:
        return None
    city = region = postal = explicit = postal_country = postal_hint = kind = ""
    work = parts
    while work:
        p = work[-1]
        rest: Optional[str] = None
        country = "" if explicit else (_country_token(p) or
                                       (_TRAILING_CODES.get(p, "") if len(work) >= 3 and _region_token(work[-2]) else ""))
        au = None if postal or region else _AU_POSTAL.fullmatch(p)
        pm = None if postal else next(((pc, m) for pc, rx in _POSTAL_RX if (m := rx.fullmatch(p))), None)
        code = None if region else re.fullmatch(r"(?:(.*?\S)\s+)?([A-Z]{2,3})", p)
        if country:
            explicit, rest = country, ""
            if len(work) == 1 and _fold(p) in _CITIES:
                city = p
        elif au:
            rest, region, kind, postal, postal_hint = au.group(1) or "", au.group(2), "code", au.group(3), "Australia"
        elif pm:
            postal_country, m = pm
            rest, postal = m.group(1) or "", m.group(2)
            digits = re.sub(r"\D", "", postal)
            postal_hint = postal_country or ("United States" if len(digits) in (5, 9) else "India" if len(digits) == 6 else "")
        elif code and code.group(2) in _REGION_CODES:
            rest, region, kind = code.group(1) or "", code.group(2), "code"
        elif not region and _fold(p) in _REGION_NAMES and (len(work) > 1 or _fold(p) not in _CITIES):
            rest, region, kind = "", p, "name"
        elif not region and len(work) >= 2 and _fold(p) not in _CITIES and (
                re.fullmatch(r"[A-Z]{2,3}", p) or (explicit and len(work) == 2 and _city_name(p, False)[0])):
            rest, region, kind = "", p, "text"
        if rest is None:
            break
        if rest:
            work[-1] = rest
        else:
            work.pop()
    known = False
    if work and not city:
        part = work[-1]
        lead = None if postal else re.fullmatch(r"(\d{4,6})\s+(.+)", part)
        if lead:
            postal, part = lead.group(1), lead.group(2)
        city, known = _city_name(part, labelled)
        if city.isupper() and len(city) > 3:
            city = city.title()
    elif city:
        known = True
    city_country = _CITIES.get(_fold(city), "") if known else ""
    region, region_country, verified = _resolve_region(region, kind, explicit or postal_country, (postal_hint, city_country)) \
        if region else ("", "", False)
    if kind == "code" and not (city or explicit or postal):
        return None
    if name_line and not (known or explicit or postal):
        return None
    if not (explicit or verified or known or (postal_country and city) or (labelled and city)):
        return None
    if not (city or region or explicit):
        return None
    country = explicit or postal_country or region_country or city_country
    return {"city": city, "region": region, "postal_code": postal.upper(), "country": country,
            "penalty": {"city": 0.0, "postal_code": 0.0, "region": 0.0 if verified else 0.1,
                        "country": 0.0 if explicit or postal_country else 0.05}}


def _loc_segments(line: str) -> List[str]:
    bare = _URL_RE.sub(" | ", _EMAIL_RE.sub(" | ", _RANGE_RE.sub(" | ", line)))
    bare = _PHONE_RE.sub(lambda m: " | " if 10 <= len(re.sub(r"\D", "", m.group(1))) <= 15 else m.group(0), bare)
    return [s for s in (x.strip() for x in re.split(r"\s*[|•·●▪◦♦◆\u2600-\u27bf\U0001f300-\U0001faff]\s*|\t+|\s{3,}", bare)) if s]


def _place_key(field_name: str, v: str) -> str:
    return re.sub(r"\s+", "", v.upper()) if field_name == "postal_code" else _fold(v)


def _merge_places(cands: List[Tuple[Dict[str, Any], str]]) -> Optional[Dict[str, Tuple[str, str, float]]]:
    """field -> (value, evidence, penalty); None when two places disagree on any part."""
    out: Dict[str, Tuple[str, str, float]] = {}
    for f in _LOC_FIELDS:
        for place, ev in cands:
            v = place[f]
            if not v:
                continue
            if f in out and _place_key(f, out[f][0]) != _place_key(f, v):
                return None
            if f not in out or place["penalty"][f] < out[f][2]:
                out[f] = (v, ev, place["penalty"][f])
    return out


def _location(facts: ResumeFacts, lines: List[str], secs: List[str], header_idx: List[int]) -> None:
    """The candidate's own location: a labelled line (1), the header block (2), a contact line, contact section or the last
    lines (3). A place inside an experience or education entry (4) is used only when it is the only place in the resume."""
    header = set(header_idx)
    first = header_idx[0] if header_idx else -1
    contact: set = set()
    in_contact = False
    for i, ln in enumerate(lines):
        if secs[i] == "heading":
            in_contact = bool(_CONTACT_HEADING.match(ln))
        elif in_contact:
            contact.add(i)
    tail = set([i for i, ln in enumerate(lines) if ln][-3:])
    tiers: Dict[int, List[Tuple[Dict[str, Any], str]]] = {1: [], 2: [], 3: [], 4: []}
    for i, ln in enumerate(lines):
        if not ln or secs[i] == "heading":
            continue
        dated = bool(_RANGE_RE.search(ln))
        entry = secs[i] in _ENTRY_SECTIONS or dated or bool(_INSTITUTION_RE.search(ln)) or \
            bool(_TITLE_RE.search(ln) and re.search(r"\s(?:at|@)\s", ln))
        contacty = not dated and bool(_EMAIL_RE.search(ln) or _LINKEDIN_RE.search(ln) or _GITHUB_RE.search(ln) or any(
            10 <= len(re.sub(r"\D", "", m.group(1))) <= 15 for m in _PHONE_RE.finditer(_EMAIL_RE.sub(" ", ln))))
        segs = _loc_segments(ln)
        for n, seg in enumerate(segs):
            label = None if entry else _LOC_LABEL.search(seg)
            text = _LOC_STOP.split(seg[label.end():], 1)[0] if label else seg
            if _NOT_CURRENT.search(text) or (not label and _OTHER_LABEL.match(text)):
                continue
            if label:
                tier = 1
            elif entry and not contacty:
                tier = 4
            elif i in header:
                tier = 2
            elif contacty or i in contact or (i in tail and len(segs) == 1):
                tier = 3
            else:
                continue
            place = _parse_place(text, labelled=bool(label), name_line=i == first and n == 0 and not label)
            if place:
                tiers[tier].append((place, _snip(ln)))
    best = next((t for t in (1, 2, 3, 4) if tiers[t]), None)
    if best is None:
        return
    merged = _merge_places(tiers[best])
    if not merged:
        return
    conf = _LOC_CONF[best]
    others = [p for t in (1, 2, 3) if t > best for p, _ in tiers[t]]
    if any(p[f] and f in merged and _place_key(f, p[f]) != _place_key(f, merged[f][0]) for p in others for f in ("city", "country")):
        conf = min(conf, 0.6)      # another part of the resume names a different place
    for f, (value, ev, penalty) in merged.items():
        setattr(facts, f, Fact(value, ev, round(conf - penalty, 2)))


def _roles(facts: ResumeFacts, lines: List[str], secs: List[str], now_idx: int, has_exp: bool) -> None:
    for i, ln in enumerate(lines):
        if not ln or secs[i] == "heading":
            continue
        if has_exp and secs[i] != "experience":
            continue
        if not has_exp and (secs[i] in ("education", "projects", "certifications", "other") or _INSTITUTION_RE.search(ln)
                            or any(rx.search(ln) for _, rx in _DEGREES[:3])):
            continue
        m = _RANGE_RE.search(ln)
        if not m:
            continue
        rng = _range_months(m, now_idx)
        if rng is None:
            continue
        start, end, precise, present = rng
        rest = (ln[:m.start()] + "   " + ln[m.end():]).strip(" ()[]|,-–—:")
        context = rest
        if len(_split_parts(rest)) < 2 and not re.search(r"\s(?:at|@)\s", rest):
            prev: List[str] = []
            j = i - 1
            while j >= 0 and len(prev) < 2 and lines[j] and secs[j] == secs[i] and not _BULLET_RE.match(lines[j]) \
                    and not _RANGE_RE.search(lines[j]):
                prev.insert(0, lines[j])
                j -= 1
            context = "   ".join(prev + ([rest] if rest else []))
        title, company = _title_company(context)
        conf = (0.9 if precise else 0.8) if title and company else 0.6
        facts.roles.append(Role(title=title, company=company, start=_fmt_month(start), end=None if present else _fmt_month(end - 1),
                                evidence=_snip(ln, m), confidence=conf, months=end - start, span=(start, end), precise=precise,
                                line=i))


def _total_years(facts: ResumeFacts, lines: List[str], secs: List[str]) -> None:
    work = [r for r in facts.roles if not re.search(r"(?i)\b(intern|internship|trainee|apprentice)\b", r.title)]
    computed = _union_months(r.span for r in work) / 12.0 if work else None
    precise = bool(work) and all(r.precise for r in work)

    explicit: List[Tuple[float, bool, str]] = []
    for i, ln in enumerate(lines):
        if secs[i] in ("education", "heading"):
            continue
        for m in _EXPLICIT_YOE_RE.finditer(ln):
            after = m.group("after")
            sm = re.match(r"\s*((?:with|in|using|on|of)\s+\S+(?:\s+\S+)?)", after)
            if sm and _skills_in_label(sm.group(1).lower()):
                continue
            explicit.append((float(m.group(1)), bool(m.group(2)), _snip(ln, m)))
    exp = explicit[0] if explicit and len({e[0] for e in explicit}) == 1 else None

    if computed is not None and exp is not None:
        val, plus, ev = exp
        agree = abs(computed - val) <= 1.0 or (plus and computed >= val)
        facts.years_experience = Fact(round(computed, 2) if agree else min(computed, val), ev, 0.95 if agree else 0.6)
    elif computed is not None:
        ev = "; ".join(r.evidence for r in work)[:80]
        facts.years_experience = Fact(round(computed, 2), ev, 0.85 if precise else 0.75)
    elif exp is not None:
        facts.years_experience = Fact(exp[0], exp[2], 0.8)
    elif explicit:
        facts.years_experience = Fact(min(e[0] for e in explicit), explicit[0][2], 0.5)


def _education(facts: ResumeFacts, lines: List[str], secs: List[str], now_idx: int) -> None:
    scope = [i for i, s in enumerate(secs) if s == "education"] if "education" in secs else \
        [i for i, s in enumerate(secs) if s not in ("experience", "heading")]
    scope_set = set(scope)
    hits: List[Tuple[int, str, "re.Match[str]"]] = []
    for i in scope:
        for level, rx in _DEGREES:
            m = rx.search(lines[i])
            if m:
                hits.append((i, level, m))
                break
    max_year = now_idx // 12 + 6
    # "Institution / Degree / Year" vs "Degree / Institution / Year": decided once from the first entry, so neighbours never mix.
    inst_first = bool(hits) and hits[0][0] - 1 in scope_set and bool(_INSTITUTION_RE.search(lines[hits[0][0] - 1])) \
        and not any(rx.search(lines[hits[0][0] - 1]) for _, rx in _DEGREES)
    for k, (i, level, m) in enumerate(hits):
        nxt = hits[k + 1][0] - (1 if inst_first else 0) if k + 1 < len(hits) else len(lines)
        lo = i - 1 if inst_first else i
        window = [j for j in [i] + list(range(lo, min(nxt, i + 3))) if j in scope_set and lines[j]]
        window = list(dict.fromkeys(window))
        line = lines[i]
        degree = m.group(0).strip().rstrip(",")
        after = line[m.end():]
        fm = re.match(r"\s*(?:\(|,|in\b|of\b|-|–|—|:)?\s*(?:in\s+)?([A-Za-z][A-Za-z &/]{1,60}?)\s*(?:\)|,|\||–|—|\s-\s|\(|\d|$)", after)
        fld = fm.group(1).strip() if fm and not _INSTITUTION_RE.search(fm.group(1)) and fm.group(1).lower() not in ("from", "at") \
            else ""
        institution = ""
        for j in window:
            for part in (_split_parts(lines[j]) if j != i else _split_parts(line[m.end():]) + _split_parts(line[:m.start()])):
                if _INSTITUTION_RE.search(part) and not any(rx.search(part) for _, rx in _DEGREES[:3]):
                    institution = re.sub(r"^(?i:from|at)\s+|\s*\(?(?:19|20)\d{2}.*$", "", part).strip(" ,-–—(")
                    break
            if institution:
                break
        year = None
        expected = False
        for j in window:
            rm = _RANGE_RE.search(lines[j])
            ys = [int(y) for y in _YEAR_RE.findall(lines[j]) if int(y) <= max_year]
            if rm and not re.fullmatch(_PRESENT, rm.group("e").strip(), re.I):
                year = int(_YEAR_RE.findall(rm.group("e"))[-1])
            elif ys and not rm:
                year = max(ys)
            if year is not None:
                expected = bool(re.search(r"(?i)expected|anticipated|pursuing", lines[j])) or year * 12 > now_idx
                break
        conf = 0.9 if institution and year else (0.75 if institution or year else 0.6)
        if expected:
            conf = min(conf, 0.8)
        facts.education.append(Education(degree=degree, level=level, field=fld, institution=institution, graduation_year=year,
                                          evidence=_snip(line, m), confidence=conf))


def _skills(facts: ResumeFacts, lines: List[str], secs: List[str]) -> None:
    roles = sorted(facts.roles, key=lambda r: r.line)
    starts = []
    for r in roles:
        b = r.line
        while b - 1 >= 0 and r.line - b < 2 and lines[b - 1] and secs[b - 1] == secs[r.line] and not _BULLET_RE.match(lines[b - 1]) \
                and not _RANGE_RE.search(lines[b - 1]):
            b -= 1
        starts.append(b)
    role_lines: Dict[int, List[Role]] = {}
    for k, r in enumerate(roles):
        for j in range(starts[k], starts[k + 1] if k + 1 < len(roles) else len(lines)):
            if secs[j] != secs[r.line]:
                break
            role_lines.setdefault(j, []).append(r)

    role_skills: Dict[str, List[Role]] = {}
    for i, ln in enumerate(lines):
        if not ln or secs[i] == "heading":
            continue
        body = _BULLET_RE.sub("", ln)
        listy = secs[i] == "skills" or _is_list_line(body)
        found: List[Tuple[str, "re.Match[str]"]] = []
        for canon, rx in _SKILL_RX.items():
            m = rx.search(body)
            if m:
                found.append((canon, m))
        if listy:
            for canon, rx in _SKILL_STRICT_RX.items():
                m = rx.search(body)
                if m and not any(c == canon for c, _ in found):
                    found.append((canon, m))
        for canon, m in found:
            conf = 0.9 if secs[i] == "skills" or _SKILL_LINE_RE.match(body) else 0.85
            sk = facts.skills.get(canon)
            if sk is None:
                sk = facts.skills[canon] = Skill(name=canon, evidence=_snip(body, m), confidence=conf)
            elif conf > sk.confidence:
                sk.confidence, sk.evidence = conf, _snip(body, m)
            yrs = _stated_years(body, m)
            if yrs is not None and sk.years_confidence < 0.9:
                sk.years, sk.years_evidence, sk.years_confidence = yrs, _snip(body, m), 0.9
            for r in role_lines.get(i, []):
                if r not in role_skills.setdefault(canon, []):
                    role_skills[canon].append(r)
    for canon, rs in role_skills.items():
        sk = facts.skills[canon]
        if sk.years_confidence >= 0.9:
            continue
        sk.years = round(_union_months(r.span for r in rs) / 12.0, 2)
        sk.years_evidence = "; ".join(f"{r.title or r.company} {r.start}..{r.end or 'present'}" for r in rs)[:80]
        sk.years_confidence = 0.8 if all(r.precise for r in rs) else 0.7


def _stated_years(line: str, m: "re.Match[str]") -> Optional[float]:
    a = _SKILL_YEARS_AFTER.match(line[m.end():])
    if a:
        return float(a.group(1))
    b = _SKILL_YEARS_BEFORE.search(line[:m.start()])
    if b:
        return float(b.group(1))
    return None


# ------------------------------------------------------------------------------------------------------------- suggestions


@dataclass
class Suggestion:
    key: str                     # an answers.json key, or "rule:<skill>" whose value is a list of rules to append
    value: Any
    source: str = "resume"
    confidence: float = 0.0
    evidence: str = ""
    needs_confirmation: bool = True


SUGGESTABLE_KEYS = ("linkedin", "github", "website", "yoe", "graduation_year", "university", "degree", "city", "region",
                    "postal_code", "country", "current_company", "current_title")
NEVER_INFERRED = ("needs_sponsorship", "authorized_to_work", "notice_days", "expected_ctc", "current_ctc", "willing_to_relocate",
                  "willing_onsite", "consent", "adult", "worked_here_before", "how_heard", "resume_path", "cover_letter_path")
_EXCLUDED_LABEL_RE = re.compile(r"sponsor|visa|authori[sz]|right to work|eligib|work permit|citizen|clearance|notice|"
                                r"salary|\bctc\b|compensation|\bpay\b|remunerat|relocat|consent|\bagree\b|acknowledg|certify|privacy|"
                                r"terms|gdpr|criminal|convict|background check|drug|felony|on-?site|hybrid|in-person|"
                                r"how did you (hear|find)|referr", re.I)
_YEARS_CUE = re.compile(r"\b(years?|yrs?|how (many|long)|number of)\b", re.I)
_Q_FORM = r"(?:do|does|did|have|has|are|is|can|could|will|would)\b"
_ESSAYISH = r"(?:why|describe|tell us|explain|share|example|projects?|elaborate|summari[sz]e)\b"


def _empty(v: Any) -> bool:
    return v is None or (isinstance(v, str) and not v.strip())


def _same_place(key: str, typed: str, value: str) -> bool:
    a, b = typed.strip(), value.strip()
    if _place_key(key, a) == _place_key(key, b):
        return True
    if key == "country":
        return (_country_token(a) or a) == b
    if key == "region":
        names = {_fold(n) for _, n in _REGION_CODES.get(a.upper(), []) + _REGION_NAMES.get(_fold(a), [])}
        return _fold(b) in names
    return False


def _yoe_value(years: float) -> Any:
    if years >= 1:
        return int(math.floor(years + 1e-9))
    return round(years, 1)


def skill_rule_regex(canon: str) -> str:
    # Yes/no wording is excluded so threshold questions keep using the total yoe; essay wording is never answered with a number.
    loose, strict = SKILLS[canon]
    esc = [re.escape(a.lower()).replace("\\ ", r"\s+") + _NOT_FOLLOWED.get(a.lower(), "") for a in loose]
    alts = [r"(?<![\w+#.])(?:" + "|".join(esc) + r")(?![\w+#])"] if esc else []
    alts += [r"\b(?:with|in|using|of|on)\s+(?:" + "|".join(re.escape(a.lower()) for a in strict) + r")(?![\w+#])"] if strict else []
    return (r"^(?!" + _Q_FORM + r")(?!.*\b" + _ESSAYISH + r")(?=.*\b(?:years?|yrs?|how (?:many|long))\b).*(?:" +
            "|".join(alts) + r")")


def _labels(questions: Optional[Sequence[Any]]) -> Optional[List[str]]:
    if questions is None:
        return None
    return [_norm_label(q if isinstance(q, str) else _as_question(q).label) for q in questions]


def _best_education(facts: ResumeFacts) -> Optional[Education]:
    if not facts.education:
        return None
    top = max(_LEVEL_RANK.get(e.level, 0) for e in facts.education)
    best = [e for e in facts.education if _LEVEL_RANK.get(e.level, 0) == top]
    best.sort(key=lambda e: (e.graduation_year or 0, e.confidence), reverse=True)
    e = best[0]
    if len(best) > 1 and best[1].graduation_year == e.graduation_year and best[1].institution != e.institution:
        return Education(e.degree, e.level, e.field, e.institution, e.graduation_year, e.evidence, min(e.confidence, 0.6))
    return e


def _current_role(facts: ResumeFacts) -> Tuple[Optional[Role], float]:
    current = [r for r in facts.roles if r.end is None]
    if not current:
        return None, 0.0
    r = max(current, key=lambda x: (x.start, x.confidence))
    return r, (r.confidence if len(current) == 1 else min(r.confidence, 0.6))


def suggest_answers(facts: ResumeFacts, answers: Dict[str, Any], questions: Optional[Sequence[Any]] = None) -> List[Suggestion]:
    out: List[Suggestion] = []

    def add(key: str, value: Any, conf: float, evidence: str) -> None:
        if key in NEVER_INFERRED or key not in SUGGESTABLE_KEYS or _empty(value) or not _empty(answers.get(key)):
            return
        out.append(Suggestion(key, value, "resume", round(conf, 2), evidence[:80], conf < FILL_CONFIDENCE))

    for k in ("linkedin", "github", "website"):
        f = facts.links.get(k)
        if f:
            add(k, f.value, f.confidence, f.evidence)
    if facts.years_experience is not None:
        add("yoe", _yoe_value(float(facts.years_experience.value)), facts.years_experience.confidence, facts.years_experience.evidence)
    edu = _best_education(facts)
    if edu is not None:
        if edu.graduation_year:
            add("graduation_year", str(edu.graduation_year), edu.confidence, edu.evidence)
        if edu.institution:
            add("university", edu.institution, edu.confidence, edu.evidence)
        add("degree", f"{edu.degree} in {edu.field}" if edu.field else edu.degree, edu.confidence, edu.evidence)
    place = {k: getattr(facts, k) for k in _LOC_FIELDS if getattr(facts, k)}
    if not any(not _empty(answers.get(k)) and not _same_place(k, str(answers.get(k)), f.value) for k, f in place.items()):
        for k, f in place.items():      # a resume place that disagrees with one the user typed suggests none of its parts
            add(k, f.value, f.confidence, f.evidence)
    role, rconf = _current_role(facts)
    if role is not None:
        if role.company:
            add("current_company", role.company, rconf, role.evidence)
        if role.title:
            add("current_title", role.title, rconf, role.evidence)

    labels = _labels(questions)
    existing = {(r.get("match"), r.get("kind")) for r in answers.get("rules") or [] if isinstance(r, dict)}
    for canon in sorted(facts.skills):
        sk = facts.skills[canon]
        if sk.years is None or sk.years < 1:
            continue
        rx = skill_rule_regex(canon)
        if labels is not None and not any(re.search(rx, lb, re.I) for lb in labels):
            continue
        if (rx, "text") in existing or (rx, "select") in existing:
            continue
        ans = str(int(math.floor(sk.years + 1e-9)))
        rules = [{"match": rx, "answer": ans, "kind": "text"}, {"match": rx, "answer": ans, "kind": "select"}]
        out.append(Suggestion("rule:" + canon, rules, "resume", round(sk.years_confidence, 2), sk.years_evidence[:80],
                              sk.years_confidence < FILL_CONFIDENCE))
    return out


def apply_suggestions(answers: Dict[str, Any], suggestions: Iterable[Suggestion], accept_keys: Iterable[str]) -> Dict[str, Any]:
    out = copy.deepcopy(answers)
    accept = set(accept_keys)
    for s in suggestions:
        if s.key not in accept or s.source != "resume":
            continue
        if s.key.startswith("rule:"):
            if not isinstance(out.get("rules"), list):
                out["rules"] = []
            have = {(r.get("match"), r.get("kind")) for r in out["rules"] if isinstance(r, dict)}
            for r in s.value or []:
                if (r.get("match"), r.get("kind")) not in have:
                    out["rules"].append(dict(r))
        elif s.key in SUGGESTABLE_KEYS and s.key not in NEVER_INFERRED and _empty(out.get(s.key)):
            out[s.key] = s.value
    return out


# ------------------------------------------------------------------------------------------------------------------ resolver


def _skills_in_label(label: str) -> List[str]:
    found = [c for c, rx in _SKILL_LABEL_RX.items() if rx.search(label)]
    found += [c for c, rx in _SKILL_LABEL_STRICT_RX.items() if c not in found and rx.search(label)]
    if "react native" in found and "react" in found:
        found.remove("react")
    return found


_SKILL_YEARS_LINE = re.compile(r"([A-Za-z0-9][A-Za-z0-9 +#./-]{0,39}?)\s*:\s*(\d{1,2}(?:\.\d{1,2})?)\s*(?:years?|yrs?)?", re.I)
_SKILL_NAMES = {a.lower(): canon for canon, (loose, strict) in SKILLS.items() for a in (canon,) + tuple(loose) + tuple(strict)}


def parse_skill_years(text: Any) -> Tuple[Dict[str, float], List[str]]:
    """The person's own "skill: years" lines (answers.json `skill_years`: "Python: 4; AWS: 3" or one per line) -> ({skill: years},
    rejected lines). A skill is the canonical name of a known skill (any alias: "k8s" is kubernetes), else the name in lower case
    with its spaces folded. A line is kept only when it is one name (letters, digits, spaces, + # . / -, at most 40 characters)
    and one number of years from 0 to 60, optionally followed by "years"; the same skill twice is rejected the second time."""
    out: Dict[str, float] = {}
    bad: List[str] = []
    for line in re.split(r"[\n;]", str(text or ""))[:200]:
        line = line.strip()
        if not line:
            continue
        m = _SKILL_YEARS_LINE.fullmatch(line)
        name = " ".join(m.group(1).lower().split()) if m else ""
        key = _SKILL_NAMES.get(name, name) if re.search(r"[a-z]", name) else ""
        if not key or key in out or float(m.group(2)) > 60:
            bad.append(line[:40])
            continue
        out[key] = float(m.group(2))
    return out, bad


def skills_named(label: str, declared: Sequence[str] = ()) -> List[str]:
    """Every skill a lowercased question names: known skills (SKILLS) and the person's own declared names that are not known
    skills, each as a whole word."""
    found = _skills_in_label(label)
    for name in declared:
        if name not in SKILLS and name not in found and \
                re.search(r"(?<![\w+#.])" + re.escape(name).replace(r"\ ", r"\s+") + r"(?![\w+#])", label):
            found.append(name)
    return found


def _never_from_resume(q: Question, label: str) -> bool:
    return q.kind in ("file", "other", "textarea") or not label or bool(
        _EEO_RE.search(label) or _MARKETING_RE.search(label) or _EXCLUDED_LABEL_RE.search(label) or _ESSAY_RE.search(label))


def resolve_from_resume(question: Any, facts: Optional[ResumeFacts]) -> Optional[Fill]:
    if facts is None:
        return None
    q: Question = _as_question(question)
    label = _norm_label(q.label)
    if _never_from_resume(q, label):
        return None
    yes_no = q.kind in ("bool", "checkbox") or (q.kind == "select" and any(re.match(r"\s*(yes|no)\b", o, re.I) for o in q.options)) \
        or (q.kind == "text" and _QUESTION_FORM_RE.match(label) is not None)

    skills = _skills_in_label(label)
    if skills:
        if len(skills) != 1:
            return None
        sk = facts.skills.get(skills[0])
        if sk is None:
            return None
        n = _threshold(label, q)
        if n is not None:
            if sk.years is None or sk.years_confidence < FILL_CONFIDENCE or not _passes(sk.years, n, label):
                return None      # the resume may give a Yes, never a No
            return _choose(q, True, f"resume: {sk.name} {_num(sk.years)} yrs vs {_vs(n, label)}", key="threshold")
        if yes_no:
            if _YEARS_CUE.search(label) or sk.confidence < FILL_CONFIDENCE:
                return None
            return _choose(q, True, f"resume: {sk.name} listed")
        if _YEARS_CUE.search(label) and q.kind in ("text", "select"):
            if sk.years is None or sk.years < 1 or sk.years_confidence < FILL_CONFIDENCE or re.search(r"\b(?:months?|weeks?|days?)\b", label):
                return None
            yrs = str(int(math.floor(sk.years + 1e-9)))
            return _choose(q, yrs, f"resume: {sk.name} {yrs} yrs", unit="years")
        return None

    if yes_no or q.kind == "multiselect":
        return None
    key = next((k for rx, k in _STD_RX if rx.search(label)), None)
    if key not in ("degree", "graduation_year", "university"):
        return None
    edu = _best_education(facts)
    if edu is None or edu.confidence < FILL_CONFIDENCE:
        return None
    if key == "degree":
        return _choose(q, f"{edu.degree} in {edu.field}" if edu.field and q.kind == "text" else edu.degree,
                       f"resume: degree ({edu.level})", key="degree")
    if key == "graduation_year":
        return _choose(q, str(edu.graduation_year), "resume: graduation year") if edu.graduation_year else None
    return _choose(q, edu.institution, "resume: university") if edu.institution else None


def _num(x: float) -> str:
    return str(int(x)) if float(x) == int(x) else f"{x:.1f}"


def suggestion_for(question: Any, answers: Dict[str, Any], facts: Optional[ResumeFacts]) -> Optional[Suggestion]:
    """The resume suggestion that would answer this question once the user confirms it, or None."""
    if facts is None:
        return None
    q: Question = _as_question(question)
    label = _norm_label(q.label)
    if _never_from_resume(q, label):
        return None
    skills = _skills_in_label(label)
    if skills:
        if len(skills) != 1 or q.kind not in ("text", "select"):
            return None
        want: Optional[str] = "rule:" + skills[0]
    elif q.kind in ("bool", "checkbox", "multiselect"):
        return None
    else:
        want = next((k for rx, k in _STD_RX if rx.search(label)), None)
    if want is None:
        return None
    return next((s for s in suggest_answers(facts, answers, [q]) if s.key == want and _to_confirm(s, answers)), None)


# ------------------------------------------------------------------------------------------------------------------- cache
_FACTS_CACHE: Dict[Tuple[str, int, int], Optional[ResumeFacts]] = {}
_FACTS_LOCK = threading.Lock()
_FACTS_MAX = 8


def facts_for_answers(answers: Any) -> Optional[ResumeFacts]:
    """Facts from answers['resume_path'], parsed once per file version. None when there is no readable resume. Never raises."""
    try:
        raw = answers.get("resume_path") if isinstance(answers, dict) else None
        if not isinstance(raw, (str, os.PathLike)) or _empty(os.fspath(raw)):
            return None
        p = os.path.abspath(os.fspath(raw))
        st = os.stat(p)
        if not stat.S_ISREG(st.st_mode):
            return None
        key = (p, st.st_mtime_ns, st.st_size)
        with _FACTS_LOCK:
            if key in _FACTS_CACHE:
                return _FACTS_CACHE[key]
        text = read_resume_text(p)
        facts = extract_facts(text) if text else None
        with _FACTS_LOCK:
            for k in [k for k in _FACTS_CACHE if k[0] == p]:
                del _FACTS_CACHE[k]
            while len(_FACTS_CACHE) >= _FACTS_MAX:
                del _FACTS_CACHE[next(iter(_FACTS_CACHE))]
            _FACTS_CACHE[key] = facts
        return facts
    except Exception:
        return None


def _to_confirm(s: Suggestion, answers: Dict[str, Any]) -> bool:
    """Every suggestion waits for the person's OK unless they turned on answers["resume_auto"]; then only the weak ones do."""
    return s.needs_confirmation or not (isinstance(answers, dict) and answers.get("resume_auto") is True)


def pending_suggestions(answers: Dict[str, Any]) -> List[Suggestion]:
    """Resume suggestions the person should confirm: all of them, or with answers["resume_auto"] on only the ones too weak to
    fill on their own."""
    try:
        facts = facts_for_answers(answers)
        if facts is None:
            return []
        return [s for s in suggest_answers(facts, answers) if _to_confirm(s, answers)]
    except Exception:
        return []
