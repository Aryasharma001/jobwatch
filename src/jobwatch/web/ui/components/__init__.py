"""Component library. Every function is pure and returns Markup; data goes through esc/tpl/el."""
from __future__ import annotations

from .buttons import actions, button, csrf, external_link, hidden, is_web_url, link_button, post_form
from .chips import ChipLink, chip, chip_bar, chip_link, domain_chips
from .data import FunnelStep, briefing, fig, funnel, sparkline, stat, stats
from .feedback import AlertItem, alert_feed, alert_item, empty, flash, notice
from .fit import fit_meter, ticks_on
from .forms import (Choice, check, choices, field, fieldset, form_actions, meter, options, path_check, progress_bar,
                    search_field)
from .icons import ICON_NAMES, icon
from .layout import meta_list, page_head, page_index, pager, prose, section
from .ledger import Column, Row, ledger
from .stamps import (PRACTICE_LABEL, STATE_LABELS, STATUS_LABELS, TIER_LABELS, VERDICT_LABELS, count_badge, fit_label, stamp,
                     state_stamp, status_label, status_stamp, tier_stamp, verdict_note, verdict_stamp)
from .reject import reject_button, reject_menu, reject_name, restore_button
from .tally import Tally, tally
from .sweep import SweepView, derive as derive_sweep, mmss, sweep
from .wire import WireJob, wire, wire_row

__all__ = [
    "actions", "button", "csrf", "external_link", "hidden", "is_web_url", "link_button", "post_form",
    "ChipLink", "chip", "chip_bar", "chip_link", "domain_chips",
    "FunnelStep", "briefing", "fig", "funnel", "sparkline", "stat", "stats",
    "AlertItem", "alert_feed", "alert_item", "empty", "flash", "notice",
    "fit_meter", "ticks_on",
    "Choice", "check", "choices", "field", "fieldset", "form_actions", "meter", "options", "path_check", "progress_bar",
    "search_field",
    "ICON_NAMES", "icon",
    "meta_list", "page_head", "page_index", "pager", "prose", "section",
    "Column", "Row", "ledger",
    "PRACTICE_LABEL", "STATE_LABELS", "STATUS_LABELS", "TIER_LABELS", "VERDICT_LABELS", "count_badge", "fit_label", "stamp",
    "state_stamp", "status_label", "status_stamp", "tier_stamp", "verdict_note", "verdict_stamp",
    "SweepView", "derive_sweep", "mmss", "sweep",
    "reject_button", "reject_menu", "reject_name", "restore_button",
    "Tally", "tally",
    "WireJob", "wire", "wire_row",
]
