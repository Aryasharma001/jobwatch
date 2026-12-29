"""Static files: traversal-safe serving from `static/` (subdirectories allowed), the CSS bundle, ETag/304, gzip, ctx.asset().

`/static/app.css` is not a file: it is the `@layer` declaration line followed by the files listed in `static/css/manifest.txt`
(one path per line, relative to the manifest's directory or to `static/`; blank lines and `#` comments ignored; order matters).
A missing manifest gives an empty bundle (just the layer line). Every other `/static/<path>` is a file below the static root:
no `..`, no absolute or backslash paths, no dotfiles, and symlinks may not lead outside the root.

Cache validation is by (mtime, size) of every source file, so edits show up without restarting. One `Assets` instance owns its
caches (the App creates one); nothing is module-level state.

Versions: url() adds `?v=<8 hex>`, the hash of the content (of a script: of every script it reaches through its relative
imports). A request whose `v` is the current version may be kept by the browser for a year (`immutable`); anything else is
revalidated each time (`no-cache` + ETag). A script is served with `?v=` added to each relative import, so a module that changes
gets a new address, and so does every script that imports it.
"""
from __future__ import annotations

import gzip
import hashlib
import posixpath
import re
import threading
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from .routing import Resp

STATIC_DIR = Path(__file__).resolve().parent / "static"
LAYER_LINE = "@layer reset, tokens, base, layout, components, pages, utilities;"
BUNDLE_NAME = "app.css"
MANIFEST = "css/manifest.txt"
_SEGMENT = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*")
_TYPES = {".css": "text/css; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".mjs": "text/javascript; charset=utf-8",
          ".svg": "image/svg+xml", ".json": "application/json; charset=utf-8", ".woff2": "font/woff2", ".png": "image/png",
          ".ico": "image/x-icon", ".txt": "text/plain; charset=utf-8", ".html": "text/html; charset=utf-8", ".map": "application/json"}
_COMPRESSIBLE = (".css", ".js", ".mjs", ".svg", ".json", ".txt", ".html", ".map")
_MAX_CACHE = 256
_SCRIPTS = (".js", ".mjs")
# a relative static import, re-export or dynamic import: from "./x.js", import "./x.js", import("../x.js")
_IMPORT_RE = re.compile(rb"""(\b(?:from|import)\s*\(?\s*)(["'])(\.\.?/[^"'?#\s\\]+\.m?js)\2""")
IMMUTABLE = "public, max-age=31536000, immutable"

Sig = Tuple[Tuple[str, int, int], ...]
Module = Tuple[Tuple[str, int, int], bytes, Tuple[str, ...], bytes]     # stat, bytes, imported static paths, sha256 of the bytes


class _Entry:
    __slots__ = ("sig", "data", "digest", "ctype", "gz", "version")

    def __init__(self, sig: Sig, data: bytes, ctype: str, version: str = ""):
        self.sig, self.data, self.ctype = sig, data, ctype
        self.digest = hashlib.sha256(data).hexdigest()
        self.version = version or self.digest[:8]
        self.gz: Optional[bytes] = None


def _import_target(rel: str, spec: str) -> str:
    """The static path a relative import in `rel` names ("" when it leaves the static root)."""
    target = posixpath.normpath(posixpath.join(posixpath.dirname(rel), spec))
    return target if valid_rel(target) else ""


def valid_rel(rel: str) -> bool:
    """True for a plain relative path of safe segments (no .., no dotfiles, no empty segments, no backslashes)."""
    if not rel or len(rel) > 200 or "\\" in rel or "\x00" in rel:
        return False
    return all(_SEGMENT.fullmatch(seg) for seg in rel.split("/"))


def accepts_gzip(header: str) -> bool:
    for part in (header or "").split(","):
        name, _, params = part.strip().partition(";")
        if name.strip().lower() in ("gzip", "x-gzip"):
            q = re.search(r"q\s*=\s*([0-9.]+)", params)
            try:
                return float(q.group(1)) > 0 if q else True
            except ValueError:
                return False
    return False


def _etag_matches(header: str, etag: str) -> bool:
    if not header:
        return False
    for tok in header.split(","):
        tok = tok.strip()
        if tok in ("*", etag) or (tok.startswith("W/") and tok[2:] == etag):
            return True
    return False


class Assets:
    def __init__(self, root: Optional[Path] = None):
        self.root = Path(root) if root else STATIC_DIR
        self._lock = threading.Lock()
        self._cache: Dict[str, _Entry] = {}
        self._modules: Dict[str, Module] = {}
        self._manifest: Optional[Tuple[Tuple[int, int], List[str]]] = None

    # --------------------------------------------------------------------------------------------- locating files
    def _file(self, rel: str) -> Optional[Path]:
        """The real file for a relative path, or None (invalid, missing, not a file, or escaping the root through a symlink)."""
        if not valid_rel(rel):
            return None
        try:
            root = self.root.resolve()
            p = (root / rel).resolve()
            p.relative_to(root)
            return p if p.is_file() else None
        except (OSError, ValueError, RuntimeError):
            return None

    @staticmethod
    def _stat(p: Path) -> Tuple[str, int, int]:
        st = p.stat()
        return (str(p), st.st_mtime_ns, st.st_size)

    def _manifest_files(self) -> Tuple[List[Path], Sig]:
        """Files of the CSS bundle in order, plus the signature that includes the manifest itself."""
        mp = self._file(MANIFEST)
        if mp is None:
            return [], ()
        msig = self._stat(mp)
        key = (msig[1], msig[2])
        with self._lock:
            cached = self._manifest
        if cached is None or cached[0] != key:
            names = []
            for line in mp.read_text(encoding="utf-8", errors="replace").splitlines():
                line = line.strip()
                if line and not line.startswith("#"):
                    names.append(line)
            with self._lock:
                self._manifest = (key, names)
        else:
            names = cached[1]
        files, sigs = [], [msig]
        for name in names:
            f = self._file(MANIFEST.rsplit("/", 1)[0] + "/" + name) or self._file(name)
            if f is not None:
                files.append(f)
                sigs.append(self._stat(f))
        return files, tuple(sigs)

    def _module(self, rel: str) -> Optional[Module]:
        f = self._file(rel)
        if f is None:
            return None
        st = self._stat(f)
        with self._lock:
            hit = self._modules.get(rel)
        if hit is not None and hit[0] == st:
            return hit
        try:
            raw = f.read_bytes()
        except OSError:
            return None
        targets = tuple(
            t for t in (_import_target(rel, m.group(3).decode("ascii", "replace")) for m in _IMPORT_RE.finditer(raw)) if t)
        hit = (st, raw, targets, hashlib.sha256(raw).digest())
        with self._lock:
            if len(self._modules) >= _MAX_CACHE:
                self._modules.clear()
            self._modules[rel] = hit
        return hit

    def _graph(self, rel: str) -> Dict[str, Module]:
        """Every script `rel` reaches through its relative imports, itself included."""
        seen: Dict[str, Module] = {}
        stack = [rel]
        while stack:
            r = stack.pop()
            if r in seen or not r.endswith(_SCRIPTS):
                continue
            m = self._module(r)
            if m is not None:
                seen[r] = m
                stack.extend(m[2])
        return seen

    @staticmethod
    def _version(graph: Dict[str, Module]) -> str:
        h = hashlib.sha256()
        for r in sorted(graph):
            h.update(r.encode("utf-8") + b"\0" + graph[r][3])
        return h.hexdigest()[:8]

    def _script(self, rel: str) -> Optional[_Entry]:
        graph = self._graph(rel)
        if rel not in graph:
            return None
        sig = tuple(graph[r][0] for r in sorted(graph))
        with self._lock:
            hit = self._cache.get(rel)
        if hit is not None and hit.sig == sig:
            return hit

        def versioned(m: "re.Match[bytes]") -> bytes:
            target = _import_target(rel, m.group(3).decode("ascii", "replace"))
            if target not in graph:
                return m.group(0)
            v = self._version({r: graph[r] for r in self._graph(target)})
            return m.group(1) + m.group(2) + m.group(3) + b"?v=" + v.encode("ascii") + m.group(2)

        entry = _Entry(sig, _IMPORT_RE.sub(versioned, graph[rel][1]), _TYPES[".js"], self._version(graph))
        with self._lock:
            if len(self._cache) >= _MAX_CACHE:
                self._cache.clear()
            self._cache[rel] = entry
        return entry

    # -------------------------------------------------------------------------------------------------- entries
    def _entry(self, rel: str) -> Optional[_Entry]:
        if rel.endswith(_SCRIPTS):
            return self._script(rel)
        if rel == BUNDLE_NAME:
            files, sig = self._manifest_files()
        else:
            f = self._file(rel)
            if f is None:
                return None
            files, sig = [f], (self._stat(f),)
        with self._lock:
            hit = self._cache.get(rel)
        if hit is not None and hit.sig == sig:
            return hit
        try:
            if rel == BUNDLE_NAME:
                parts = [LAYER_LINE + "\n"]
                for f in files:
                    text = f.read_text(encoding="utf-8", errors="replace")
                    parts.append(text if text.endswith("\n") else text + "\n")
                data, ctype = "".join(parts).encode("utf-8"), _TYPES[".css"]
            else:
                data = files[0].read_bytes()
                ctype = _TYPES.get(files[0].suffix.lower(), "application/octet-stream")
        except OSError:
            return None
        entry = _Entry(sig, data, ctype)
        with self._lock:
            if len(self._cache) >= _MAX_CACHE:
                self._cache.clear()
            self._cache[rel] = entry
        return entry

    # ------------------------------------------------------------------------------------------------ public API
    def url(self, name: str) -> str:
        """`/static/<name>?v=<version>` (8 hex of the content hash, see the module docstring); the plain URL when the file is
        unknown. This is ctx.asset."""
        name = str(name or "").lstrip("/")
        e = self._entry(name)
        return f"/static/{name}" + (f"?v={e.version}" if e else "")

    def serve(self, rel: str, headers=None, version: str = "") -> Resp:
        """The response for GET /static/<rel>?v=<version>: 404 / 304 / 200 (gzip when the client accepts it and the type
        compresses); kept for a year when `version` is the current one, revalidated otherwise."""
        e = self._entry(rel) if valid_rel(rel) else None
        if e is None:
            return Resp(404, "Not found", "text/plain; charset=utf-8", {"Cache-Control": "no-store"})
        get = (lambda k: (headers.get(k) if headers is not None else None) or "")
        gz = accepts_gzip(get("Accept-Encoding")) and ("." + rel.rsplit(".", 1)[-1].lower() in _COMPRESSIBLE or rel == BUNDLE_NAME)
        etag = '"%s%s"' % (e.digest[:16], "-gz" if gz else "")
        out = {"ETag": etag, "Cache-Control": IMMUTABLE if version and version == e.version else "no-cache",
               "Vary": "Accept-Encoding"}
        if _etag_matches(get("If-None-Match"), etag):
            return Resp(304, b"", e.ctype, out)
        body = e.data
        if gz:
            with self._lock:
                if e.gz is None:
                    e.gz = gzip.compress(e.data, 6, mtime=0)
                body = e.gz
            out["Content-Encoding"] = "gzip"
        return Resp(200, body, e.ctype, out)
