"""Static files: traversal-safe serving from `static/` (subdirectories allowed), the CSS bundle, ETag/304, gzip, ctx.asset().

`/static/app.css` is not a file: it is the `@layer` declaration line followed by the files listed in `static/css/manifest.txt`
(one path per line, relative to the manifest's directory or to `static/`; blank lines and `#` comments ignored; order matters).
A missing manifest gives an empty bundle (just the layer line). Every other `/static/<path>` is a file below the static root:
no `..`, no absolute or backslash paths, no dotfiles, and symlinks may not lead outside the root.

Cache validation is by (mtime, size) of every source file, so edits show up without restarting. One `Assets` instance owns its
caches (the App creates one); nothing is module-level state.
"""
from __future__ import annotations

import gzip
import hashlib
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

Sig = Tuple[Tuple[str, int, int], ...]


class _Entry:
    __slots__ = ("sig", "data", "digest", "ctype", "gz")

    def __init__(self, sig: Sig, data: bytes, ctype: str):
        self.sig, self.data, self.ctype = sig, data, ctype
        self.digest = hashlib.sha256(data).hexdigest()
        self.gz: Optional[bytes] = None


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

    # -------------------------------------------------------------------------------------------------- entries
    def _entry(self, rel: str) -> Optional[_Entry]:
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
        """`/static/<name>?v=<8 hex of the content hash>`; the plain URL when the file is unknown. This is ctx.asset."""
        name = str(name or "").lstrip("/")
        e = self._entry(name)
        return f"/static/{name}" + (f"?v={e.digest[:8]}" if e else "")

    def serve(self, rel: str, headers=None) -> Resp:
        """The response for GET /static/<rel>: 404 / 304 / 200 (gzip when the client accepts it and the type compresses)."""
        e = self._entry(rel) if valid_rel(rel) else None
        if e is None:
            return Resp(404, "Not found", "text/plain; charset=utf-8", {"Cache-Control": "no-store"})
        get = (lambda k: (headers.get(k) if headers is not None else None) or "")
        gz = accepts_gzip(get("Accept-Encoding")) and ("." + rel.rsplit(".", 1)[-1].lower() in _COMPRESSIBLE or rel == BUNDLE_NAME)
        etag = '"%s%s"' % (e.digest[:16], "-gz" if gz else "")
        out = {"ETag": etag, "Cache-Control": "no-cache", "Vary": "Accept-Encoding"}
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
