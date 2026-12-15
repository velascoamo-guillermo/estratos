"""The answer-key checking session: every rule, no HTTP and no UI.

A server or page built on this module only passes requests in and renders what comes
back; it never decides a key value. Errors name handles, field paths and unit keys, never
values or quotes.
"""

import json
import math
import random
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, cast

from pydantic import BaseModel, Field, JsonValue, ValidationError

from estratos.keymerge import (
    AssembleError,
    Choice,
    Comparison,
    Decision,
    DifferentReportsError,
    DraftError,
    FieldDiff,
    Group,
    SharedErrorStats,
    Status,
    assemble,
    compare,
    load_draft,
    public_key,
    save_key,
    shared_error_rate,
    unit_payloads,
    validate_edit,
    write_atomic,
)
from estratos.record import ExcavationRecord

Action = Literal["a", "b", "edit", "drop", "confirm"]
FULL_CHECK_SIZE = 10
FULL_CHECK_SEED = 29  # the one seed that draws the full-check reports; never change it
HAND_CHECKED_QUOTE = "checked by hand"  # stored when an edit leaves its quote blank

_CHOICE: dict[str, Choice] = {"a": "a", "b": "b", "edit": "edited", "drop": "drop", "confirm": "a"}
_TABLE: dict[Status, dict[str, DraftError]] = {
    "differ": {"a": "b", "b": "a", "edit": "both", "drop": "both"},
    "only_a": {"a": "b", "drop": "a", "b": "a", "edit": "both"},
    "only_b": {"b": "a", "drop": "b", "a": "b", "edit": "both"},
    "agree": {"confirm": "none", "edit": "both", "drop": "both"},
}
_ADDED_GROUPS: dict[str, Group] = {
    "structure": "structures",
    "period": "periods",
    "find": "finds",
}


class KeyCheckError(Exception):
    """Base of the errors this module raises for bad input files."""


class SplitError(KeyCheckError):
    """The split file is missing or malformed."""


class DraftFileError(KeyCheckError):
    """A draft is missing, invalid or belongs to another report."""


class FullCheckError(KeyCheckError):
    """The full-check file is malformed or disagrees with the split."""


class StateError(KeyCheckError):
    """The working state file is malformed."""


class DecisionError(KeyCheckError):
    """A requested decision is not allowed."""


# ---------------------------------------------------------------- loading


@dataclass(frozen=True)
class KeyReport:
    """One key report: both drafts and their comparison, under the split handle."""

    handle: str
    a: ExcavationRecord
    b: ExcavationRecord
    comparison: Comparison
    full_check: bool = False  # in the stored full-check list: every unit is confirmed


def draft_path(root: Path, side: str, handle: str) -> Path:
    return root / side / (handle.replace("/", "_") + ".json")


def load_split(path: Path) -> list[str]:
    """The dev handles then the heldout handles, in file order."""
    bad = f"split file {path} is missing or lacks dev/heldout lists"
    handles: list[str] = []
    try:
        data = cast(object, json.loads(path.read_text()))
        if not isinstance(data, dict):
            raise TypeError("not an object")
        split = cast(dict[str, object], data)
        for name in ("dev", "heldout"):
            listed = split[name]
            if not isinstance(listed, list):
                raise TypeError(f"{name} is not a list of handles")
            for entry in cast(list[object], listed):
                if not isinstance(entry, str):
                    raise TypeError(f"{name} is not a list of handles")
                handles.append(entry)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise SplitError(bad) from exc
    seen: set[str] = set()
    for handle in handles:
        if handle in seen:
            raise SplitError(f"split file {path} lists a handle twice: {handle}")
        seen.add(handle)
    return handles


def load_draft_pair(drafts: Path, handle: str) -> tuple[ExcavationRecord, ExcavationRecord]:
    records: list[ExcavationRecord] = []
    for side in ("a", "b"):
        path = draft_path(drafts, side, handle)
        if not path.exists():
            raise DraftFileError(f"{handle}: draft {side} form is missing")
        try:
            records.append(load_draft(path))
        except ValidationError as exc:
            places = sorted({".".join(str(p) for p in e["loc"]) or "(file)" for e in exc.errors()})
            raise DraftFileError(
                f"{handle}: draft {side} form is invalid at: {', '.join(places)}"
            ) from exc
    return records[0], records[1]


def load_key_reports(
    split_path: Path, drafts_dir: Path, full_check: Collection[str]
) -> list[KeyReport]:
    """Every key report in split order, compared with the split handle as canonical.

    `full_check` is the stored full-check list; its handles are checked in full.
    """
    reports: list[KeyReport] = []
    for handle in load_split(split_path):
        a, b = load_draft_pair(drafts_dir, handle)
        try:
            comparison = compare(a, b)
        except DifferentReportsError as exc:
            raise DraftFileError(f"{handle}: {exc}") from exc
        reports.append(
            KeyReport(
                handle,
                a,
                b,
                comparison.model_copy(update={"handle": handle}),
                handle in full_check,
            )
        )
    return reports


# ---------------------------------------------------------------- full check


class _FullCheckFile(BaseModel):
    seed: int
    created: str
    handles: list[str]


def choose_full_check(handles: Sequence[str], seed: int, n: int = FULL_CHECK_SIZE) -> list[str]:
    """`n` handles drawn with `seed`; the same for any order of the input."""
    pool = sorted(set(handles))
    return sorted(random.Random(seed).sample(pool, min(n, len(pool))))


def ensure_full_check(path: Path, handles: Sequence[str], seed: int) -> list[str]:
    """The stored full-check handles; the file is written only when it is absent."""
    if path.exists():
        try:
            stored = _FullCheckFile.model_validate_json(path.read_text())
        except (OSError, ValidationError) as exc:
            raise FullCheckError("the full-check file is malformed") from exc
        outside = sorted(set(stored.handles) - set(handles))
        if outside:
            raise FullCheckError(f"full-check handles not in the split: {', '.join(outside)}")
        return stored.handles
    chosen = choose_full_check(handles, seed)
    body = _FullCheckFile(
        seed=seed, created=datetime.now(UTC).isoformat(timespec="seconds"), handles=chosen
    )
    write_atomic(path, body.model_dump_json(indent=2) + "\n")
    return chosen


# ---------------------------------------------------------------- state


class Pin(BaseModel):
    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)


class CatalogueChoice(BaseModel):
    iaph_id: str | None  # None: confirmed, there is no catalogue item


class NewUnit(BaseModel):
    """A unit neither draft has: its comparison key and the value it takes."""

    key: str
    value: JsonValue


class StoredDecision(Decision):
    added: bool = False


class ReportState(BaseModel):
    decisions: dict[str, StoredDecision] = Field(default_factory=dict)
    pin: Pin | None = None
    catalogue: CatalogueChoice | None = None
    done: bool = False


class CheckState(BaseModel):
    version: Literal[1] = 1
    reports: dict[str, ReportState] = Field(default_factory=dict)


def load_state(path: Path) -> CheckState:
    if not path.exists():
        return CheckState()
    try:
        return CheckState.model_validate_json(path.read_text())
    except ValidationError as exc:
        places = sorted({".".join(str(p) for p in e["loc"]) or "(file)" for e in exc.errors()})
        raise StateError(f"the state file is invalid at: {', '.join(places)}") from exc


def save_state(path: Path, state: CheckState) -> None:
    write_atomic(path, state.model_dump_json(indent=2) + "\n")


def _entry(state: CheckState, handle: str) -> ReportState:
    entry = state.reports.setdefault(handle, ReportState())
    entry.done = False
    return entry


def set_pin(state: CheckState, handle: str, pin: Pin) -> None:
    _entry(state, handle).pin = pin


# A pin outside this box (Andalusia and a margin) is a typo: swapped or unsigned numbers, UTM
# typed as degrees. The reports are all Andalusian, so such a pin is refused, not saved.
PIN_LAT_RANGE = (35.7, 39.0)
PIN_LON_RANGE = (-7.8, -1.2)
PIN_DECIMALS = 6  # about 0.1 m


def place_pin(state: CheckState, handle: str, lat: object, lon: object) -> Pin:
    """Save a map pin the checker placed; only finite numbers inside the Andalusian box pass."""
    numbers: list[float] = []
    for value in (lat, lon):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise DecisionError("the pin needs a numeric latitude and longitude")
        if not math.isfinite(value):
            raise DecisionError("the pin needs a finite latitude and longitude")
        numbers.append(round(float(value), PIN_DECIMALS))
    lat_ok = PIN_LAT_RANGE[0] <= numbers[0] <= PIN_LAT_RANGE[1]
    lon_ok = PIN_LON_RANGE[0] <= numbers[1] <= PIN_LON_RANGE[1]
    if not (lat_ok and lon_ok):
        raise DecisionError(
            "the pin is outside Andalusia (latitude "
            f"{PIN_LAT_RANGE[0]} to {PIN_LAT_RANGE[1]}, longitude "
            f"{PIN_LON_RANGE[0]} to {PIN_LON_RANGE[1]}): check the order and the signs"
        )
    pin = Pin(lat=numbers[0], lon=numbers[1])
    set_pin(state, handle, pin)
    return pin


def set_catalogue(state: CheckState, handle: str, choice: CatalogueChoice) -> None:
    _entry(state, handle).catalogue = choice


# ---------------------------------------------------------------- decisions


def _present(report: KeyReport, key: str) -> bool:
    return key in unit_payloads(report.a) or key in unit_payloads(report.b)


def _validated_form(checked: object) -> JsonValue:
    """What validation kept of an edit: no unknown fields, quotes stripped, enums as text."""
    if isinstance(checked, BaseModel):
        return checked.model_dump(mode="json")
    if isinstance(checked, list):
        return [_validated_form(item) for item in cast(list[object], checked)]
    return cast(JsonValue, getattr(checked, "value", checked))


def record_decision(
    state: CheckState,
    report: KeyReport,
    key: str,
    action: Action,
    edited: JsonValue = None,
) -> None:
    """Record (or replace) the decision for one unit. Invalid input leaves state unchanged."""
    status: Status | None = next((d.status for d in report.comparison.diffs if d.key == key), None)
    if status is None:
        raise DecisionError(f"{report.handle}: unknown unit {key}")
    draft_error = _TABLE[status].get(action)
    if draft_error is None:
        raise DecisionError(f"{report.handle}: {action} is not allowed on {key} ({status})")
    if action == "edit":
        if edited is None:
            raise DecisionError(f"{report.handle}: an edit of {key} needs the edited value")
        edited = _validated_form(validate_edit(key, edited))
    if status == "agree" and action == "drop" and not _present(report, key):
        draft_error = "none"  # nothing to remove: not a shared error
    decision = StoredDecision(
        key=key,
        choice=_CHOICE[action],
        edited=edited if action == "edit" else None,
        draft_error=draft_error,
    )
    _entry(state, report.handle).decisions[key] = decision


def with_hand_marker(edited: JsonValue) -> JsonValue:
    """An edited value whose blank quotes hold the fixed marker; the input is not changed."""
    if isinstance(edited, list):
        return [with_hand_marker(item) for item in edited]
    if isinstance(edited, dict):
        quote = edited.get("quote", "")
        blank = quote is None or (isinstance(quote, str) and not quote.strip())
        return {**edited, "quote": HAND_CHECKED_QUOTE} if blank else dict(edited)
    return edited


def add_unit(state: CheckState, report: KeyReport, unit: NewUnit) -> None:
    """Record a structure, period or find that neither draft has (a shared miss)."""
    if not report.full_check:
        raise DecisionError(f"{report.handle}: units are added only in check-in-full mode")
    group = _ADDED_GROUPS.get(unit.key.split(":", 1)[0]) if ":" in unit.key else None
    if group is None:
        raise DecisionError(f"{report.handle}: {unit.key} is not a structure, period or find")
    if any(d.key == unit.key for d in report.comparison.diffs):
        raise DecisionError(f"{report.handle}: {unit.key} is already a unit; decide it instead")
    kept = _validated_form(validate_edit(unit.key, unit.value))
    decision = StoredDecision(
        key=unit.key, choice="edited", edited=kept, draft_error="both", added=True
    )
    _entry(state, report.handle).decisions[unit.key] = decision


def clear_decision(state: CheckState, report: KeyReport, key: str) -> None:
    """Undo the decision for one unit (an added unit is undone with `remove_unit`)."""
    rs = state.reports.get(report.handle)
    decision = None if rs is None else rs.decisions.get(key)
    if rs is None or decision is None:
        raise DecisionError(f"{report.handle}: no decision for {key}")
    if decision.added:
        raise DecisionError(f"{report.handle}: {key} was added; remove it with remove_unit")
    del rs.decisions[key]
    rs.done = False


def remove_unit(state: CheckState, report: KeyReport, key: str) -> None:
    """Take back a unit added by mistake."""
    rs = state.reports.get(report.handle)
    decision = None if rs is None else rs.decisions.get(key)
    if rs is None or decision is None or not decision.added:
        raise DecisionError(f"{report.handle}: {key} is not an added unit")
    del rs.decisions[key]
    rs.done = False


def pending(report: KeyReport, rs: ReportState) -> list[str]:
    """What is left before the report can be finalised (unit keys, then pin, catalogue)."""
    diffs = [d for d in report.comparison.diffs if d.key not in rs.decisions]
    left = [d.key for d in diffs if d.status != "agree"]
    if report.full_check:
        left += [d.key for d in diffs if d.status == "agree"]
    if rs.pin is None:
        left.append("pin")
    if rs.catalogue is None:
        left.append("catalogue")
    return left


def _message(exc: ValidationError) -> str:
    return "; ".join(
        f"{'.'.join(str(p) for p in e['loc']) or 'record'}: {e['msg']}" for e in exc.errors()
    )


def finalise(report: KeyReport, rs: ReportState) -> ExcavationRecord:
    """The final record: assembled decisions, then the pin and the catalogue choice."""
    if rs.pin is None:
        raise AssembleError(f"{report.handle}: the pin is missing")
    if rs.catalogue is None:
        raise AssembleError(f"{report.handle}: the catalogue choice is missing")
    decided = [d for d in rs.decisions.values() if not d.added]
    data = assemble(report.a, report.b, decided).model_dump(mode="python")
    for d in rs.decisions.values():
        if d.added:
            checked = validate_edit(d.key, d.edited)
            group = _ADDED_GROUPS[d.key.split(":", 1)[0]]
            data[group].append(cast(BaseModel, checked).model_dump(mode="python"))
    data["location"]["lat"] = rs.pin.lat
    data["location"]["lon"] = rs.pin.lon
    printed = data["catalogue"]["iaph_url"] if data["catalogue"] else None
    if rs.catalogue.iaph_id is None and printed is None:
        data["catalogue"] = None
    else:
        data["catalogue"] = {"iaph_id": rs.catalogue.iaph_id, "iaph_url": printed}
    try:
        return ExcavationRecord.model_validate(data)
    except ValidationError as exc:
        raise AssembleError(f"{report.handle}: final record is invalid: {_message(exc)}") from exc


def mark_done(state: CheckState, report: KeyReport) -> None:
    """Mark a report done once nothing is pending and the record assembles."""
    rs = state.reports.get(report.handle, ReportState())
    left = pending(report, rs)
    if left:
        raise DecisionError(f"{report.handle}: still pending: {', '.join(left)}")
    finalise(report, rs)
    state.reports.setdefault(report.handle, rs).done = True


# ---------------------------------------------------------------- outputs and statistics


def _is_done(state: CheckState, report: KeyReport) -> bool:
    rs = state.reports.get(report.handle)
    return rs is not None and rs.done


def _ordered(report: KeyReport, rs: ReportState) -> list[StoredDecision]:
    keys = [d.key for d in report.comparison.diffs]
    known = [rs.decisions[k] for k in keys if k in rs.decisions]
    return [*known, *(d for d in rs.decisions.values() if d.added)]


def write_outputs(
    reports: Sequence[KeyReport],
    state: CheckState,
    key_path: Path,
    log_path: Path,
) -> None:
    """Write `key.json` and the decisions log for the done reports. No quotes, no values."""
    done = [r for r in reports if _is_done(state, r)]
    save_key(key_path, {r.handle: public_key(finalise(r, state.reports[r.handle])) for r in done})
    log = {
        "generated": datetime.now(UTC).date().isoformat(),
        "checked_in_full": [r.handle for r in done if r.full_check],
        "decisions": {
            r.handle: [
                {
                    "key": d.key,
                    "choice": d.choice,
                    "draft_error": d.draft_error,
                    "edited": d.choice == "edited",
                }
                for d in _ordered(r, state.reports[r.handle])
            ]
            for r in done
        },
    }
    write_atomic(log_path, json.dumps(log, ensure_ascii=False, indent=2) + "\n")


def shared_error_stats(reports: Sequence[KeyReport], state: CheckState) -> SharedErrorStats:
    """Shared-error statistics over the done full-check reports, added units included."""
    counted = [r for r in reports if r.full_check and _is_done(state, r)]
    comparisons: list[Comparison] = []
    decisions: dict[str, Sequence[Decision]] = {}
    for r in counted:
        rs = state.reports[r.handle]
        extra = [
            FieldDiff(
                key=d.key,
                group=_ADDED_GROUPS[d.key.split(":", 1)[0]],
                status="agree",
                a=None,
                b=None,
            )
            for d in rs.decisions.values()
            if d.added
        ]
        comparisons.append(r.comparison.model_copy(update={"diffs": [*r.comparison.diffs, *extra]}))
        decisions[r.handle] = list(rs.decisions.values())
    return shared_error_rate(comparisons, decisions, {r.handle for r in counted})


class Progress(BaseModel):
    reports_done: int
    reports_total: int
    full_check_done: int
    full_check_total: int


def progress(reports: Sequence[KeyReport], state: CheckState) -> Progress:
    """How many reports are done, overall and among the full-check ones."""
    full = [r for r in reports if r.full_check]
    return Progress(
        reports_done=sum(1 for r in reports if _is_done(state, r)),
        reports_total=len(reports),
        full_check_done=sum(1 for r in full if _is_done(state, r)),
        full_check_total=len(full),
    )
