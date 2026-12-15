"""Per-request rendering context shared by the server, the shell and every view."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Optional, Tuple


def default_asset(name: str) -> str:
    """Plain static URL; the server replaces this with a content-hashed URL for cache busting."""
    return "/static/" + name.lstrip("/")


@dataclass
class Ctx:
    token: str = ""                 # per-run CSRF token, rendered into forms and <meta name="csrf">
    path: str = "/"                 # current path, used to mark the active nav item
    needs_count: int = 0            # jobs waiting for the user (nav badge)
    flash: str = ""                 # one-shot message shown at the top of main
    flash_kind: str = "info"        # info | ok | warn
    flash_undo: Optional[Tuple[str, Tuple[Tuple[str, str], ...]]] = None   # (POST path, hidden fields) of the flash's Undo button
    last_alert_id: int = 0          # newest alert id already delivered (for polling / SSE catch-up)
    status: Optional[dict] = None   # initial /api/status payload so the shell renders without waiting for JS
    asset: Callable[[str], str] = field(default_factory=lambda: default_asset)
