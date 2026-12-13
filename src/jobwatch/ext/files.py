"""The resume / cover-letter files the extension may upload: only existing regular document files of a sane size."""
from __future__ import annotations

import base64
import os
import stat
from typing import Any, Dict, Optional

from ..web.routing import clean_path

MAX_FILE = 8 * 1024 * 1024
TYPES = {".pdf": "application/pdf", ".doc": "application/msword",
         ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document", ".txt": "text/plain",
         ".rtf": "application/rtf"}
KEYS = {"resume": "resume_path", "cover_letter": "cover_letter_path"}


def checked_path(answers: Dict[str, Any], which: str = "resume") -> Optional[str]:
    if problem(answers, which):
        return None
    return os.path.realpath(os.path.expanduser(clean_path(answers.get(KEYS[which]))))


def problem(answers: Dict[str, Any], which: str = "resume") -> str:
    """'' when the file can be sent, else a short reason (never the path itself)."""
    raw = clean_path(answers.get(KEYS[which]))
    label = "resume" if which == "resume" else "cover letter"
    if not raw:
        return f"no {label} file is set in your answers"
    p = os.path.realpath(os.path.expanduser(raw))
    try:
        st = os.stat(p)
    except (OSError, ValueError):
        return f"the {label} file does not exist"
    if not stat.S_ISREG(st.st_mode):
        return f"the {label} path is not a regular file"
    if os.path.splitext(p)[1].lower() not in TYPES:
        return f"the {label} must be a .pdf, .doc, .docx, .txt or .rtf file"
    if st.st_size > MAX_FILE:
        return f"the {label} file is larger than 8 MB"
    return ""


def payload(answers: Dict[str, Any], which: str = "resume") -> Optional[Dict[str, Any]]:
    p = checked_path(answers, which)
    if p is None:
        return None
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(p, flags)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > MAX_FILE:   # checked on the open file: the path may have been swapped
            return None
        with os.fdopen(fd, "rb", closefd=False) as f:
            data = f.read(MAX_FILE + 1)
    finally:
        os.close(fd)
    if len(data) > MAX_FILE:
        return None
    return {"name": os.path.basename(p), "type": TYPES[os.path.splitext(p)[1].lower()], "size": len(data),
            "data_b64": base64.b64encode(data).decode("ascii")}
