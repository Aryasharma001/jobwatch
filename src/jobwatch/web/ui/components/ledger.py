"""The ledger table: sticky header on --sunken, hairline rows, tabular numerals, right-aligned numbers. No hooks."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Sequence, Union

from ..html import Markup, classes, el


@dataclass(frozen=True)
class Column:
    label: str
    numeric: bool = False      # right-aligned, tabular
    mono: bool = False         # mono metadata (dates, ids, board tokens)
    hidden_label: bool = False  # header text only for screen readers (action columns)


@dataclass(frozen=True)
class Row:
    cells: Sequence[object]
    attention: bool = False    # signal wash for rows that need the user
    muted: bool = False        # turned off / dismissed rows


def _cell_class(col: Column) -> Optional[str]:
    return classes(col.numeric and "num", col.mono and "mono") or None


def ledger(columns: Sequence[Column], rows: Sequence[Union[Row, Sequence[object]]], caption: str,
           empty: Optional[Markup] = None, caption_visible: bool = False) -> Markup:
    """Scrollable, keyboard-focusable table region. caption names the table (visually hidden unless caption_visible)."""
    if not rows and empty is not None:
        return empty
    head = el("tr", [el("th", el("span", c.label, class_="visually-hidden") if c.hidden_label else c.label, scope="col",
                        class_=_cell_class(c)) for c in columns])
    body = []
    for r in rows:
        row = r if isinstance(r, Row) else Row(cells=list(r))
        cells = [el("td", cell, class_=_cell_class(col)) for col, cell in zip(columns, row.cells)]
        body.append(el("tr", cells, class_=classes(row.attention and "is-attention", row.muted and "is-muted") or None))
    table = el("table", el("caption", caption, class_=None if caption_visible else "visually-hidden"),
               el("thead", head), el("tbody", body), class_="ledger")
    return el("div", table, class_="ledger-wrap", role="region", aria_label=caption, tabindex="0")
