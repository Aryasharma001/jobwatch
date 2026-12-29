"""One answer to "what is queued, what needs you, what is stalled": every count, badge, chip and list in the app is read from
the QueueSets built here, from ONE store query (Store.latest_applications: the latest application row of every job joined with the
job's state) and the jobs the apply queue is really working on (ApplyWorker.live_ids).

Definitions (nothing else may redefine them):
  needs you   latest row NEEDS_HUMAN and the job is not dismissed or applied by hand. A job waiting on a resume suggestion or
              handed to the browser extension stays in. Best fit first (engine.apply_order_key).
  queued      latest row QUEUED and the job is waiting or running in this process, or waits in the browser extension's queue.
  stalled     latest row QUEUED but nothing works on it (jobwatch was closed or restarted, or its entry in the extension's queue is
              gone); shown as "Stalled", never counted as queued, released as ERROR by engine.recover_interrupted.
  filled      latest row FILLED: the form is ready and waits for your Submit click.
  not interested  latest row NOT_INTERESTED: the user turned the job down while it had a row that was not final. It is in no queue and
              in no other count; the Applications list shows it under its own chip and not under All.
A NEEDS_HUMAN row of a dismissed or hand-applied job is not shown anywhere in the tracker. The rows of the Applications list and its
chips come from the same snapshot, so a chip's number is always the length of the list behind it.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any, Dict, Iterable, List, Optional, Tuple

from .db import ReadScope

HIDDEN_STATES = ("dismissed", "applied_manually")
STALLED = "STALLED"
NOT_INTERESTED = "NOT_INTERESTED"
DONE_STATUSES = ("SUBMITTED", "UNCONFIRMED", "ERROR", "NO_BROWSER", "SKIPPED")
CHIP_ORDER = ("QUEUED", STALLED, "NEEDS_HUMAN", "FILLED") + DONE_STATUSES + (NOT_INTERESTED,)


@dataclass(frozen=True)
class QueueSets:
    rows: Tuple[Dict[str, Any], ...] = ()           # the tracker rows, newest activity first; each has "chip" (a CHIP_ORDER key)
    needs_you_ids: Tuple[int, ...] = ()
    queued_ids: Tuple[int, ...] = ()
    stalled_ids: Tuple[int, ...] = ()
    filled_ids: Tuple[int, ...] = ()
    done: Dict[str, int] = field(default_factory=dict)     # DONE_STATUSES -> jobs whose latest row has that status
    auto_running: int = 0                           # unattended lane: running now / waiting to start
    auto_waiting: int = 0
    assist_running: int = 0                         # assist lane (your visible browser)
    assist_waiting: int = 0
    chips: Dict[str, int] = field(default_factory=dict)    # CHIP_ORDER key -> number of tracker rows with that chip

    def rows_for(self, chip: str = "") -> Tuple[Dict[str, Any], ...]:
        """The tracker rows behind one chip ("" = all of them except the not-interested ones)."""
        return tuple(r for r in self.rows if (r["chip"] == chip if chip else r["chip"] != NOT_INTERESTED))

    @property
    def total(self) -> int:
        return len(self.rows_for())

    @property
    def in_pipeline(self) -> int:
        """Jobs jobwatch took on and that are still queued or got further: queued, needing you, filled, submitted, not
        confirmed. Stalled, failed and skipped ones are not (the dashboard funnel's Queued step)."""
        return sum(self.chips.get(c, 0) for c in ("QUEUED", "NEEDS_HUMAN", "FILLED", "SUBMITTED", "UNCONFIRMED"))


def _engine():
    from . import engine
    return engine


def _lanes(apply: Any) -> Tuple[int, int, int, int]:
    try:
        lanes = apply.status()["lanes"]
        u, a = lanes["unattended"], lanes["assist"]
        return int(u["running"]), int(u["queued"]), int(a["running"]), int(a["queued"])
    except Exception:
        return 0, 0, 0, 0


def _copy(sets: QueueSets) -> QueueSets:
    return replace(sets, rows=tuple(dict(r) for r in sets.rows), done=dict(sets.done), chips=dict(sets.chips))


def queue_sets(store: Any, live: Optional[Iterable[int]] = None) -> QueueSets:
    """Build the sets. `live`: ids of the jobs the apply queue is working on (default: the engine's APPLY, read before and after the
    query so a job that starts or ends meanwhile is never taken for stalled). Inside a db.ReadScope they are built once while
    nothing is written and the live jobs and lanes stay the same."""
    eng = _engine()
    if not ReadScope.active() or not hasattr(store, "memo"):
        return _queue_sets(store, live, eng)
    if live is not None:
        live = frozenset(int(i) for i in live)
    ids = live if live is not None else frozenset(eng.APPLY.live_ids()) | frozenset(eng.ext_waiting_ids(store))
    return store.memo(("queue_sets", live is None, ids, _lanes(eng.APPLY)), lambda: _queue_sets(store, live, eng), _copy)


def _queue_sets(store: Any, live: Optional[Iterable[int]], eng: Any) -> QueueSets:
    before = set(eng.APPLY.live_ids()) if live is None else None
    latest = store.latest_applications()
    live_set = {int(i) for i in live} if live is not None else (
        before | set(eng.APPLY.live_ids()) | set(eng.ext_waiting_ids(store)))
    key = eng.apply_order_key
    rows: List[Dict[str, Any]] = []
    for r in latest:
        status = str(r.get("status") or "")
        if status == "NEEDS_HUMAN" and r.get("state") in HIDDEN_STATES:
            continue
        chip = status
        if status == "QUEUED" and int(r["job_id"]) not in live_set:
            chip = STALLED
        rows.append(dict(r, chip=chip))
    rows.sort(key=lambda r: -int(r["app_id"]))
    by_chip: Dict[str, List[Dict[str, Any]]] = {}
    for r in rows:
        by_chip.setdefault(r["chip"], []).append(r)

    def ids(chip: str, ordered: bool = False) -> Tuple[int, ...]:
        part = by_chip.get(chip, [])
        return tuple(int(r["job_id"]) for r in (sorted(part, key=key) if ordered else part))

    chips = {c: len(by_chip.get(c, ())) for c in CHIP_ORDER}
    for extra in by_chip:
        chips.setdefault(extra, len(by_chip[extra]))
    ar, aw, sr, sw = _lanes(eng.APPLY)
    return QueueSets(rows=tuple(rows), needs_you_ids=ids("NEEDS_HUMAN", True), queued_ids=ids("QUEUED", True),
                     stalled_ids=ids(STALLED), filled_ids=ids("FILLED"), done={s: chips[s] for s in DONE_STATUSES},
                     auto_running=ar, auto_waiting=aw, assist_running=sr, assist_waiting=sw, chips=chips)
