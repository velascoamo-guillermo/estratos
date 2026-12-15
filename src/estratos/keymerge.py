"""Answer key assembly: compare two drafts unit by unit, apply a person's decisions.

Pure functions over `ExcavationRecord`s. The only I/O is `load_draft` and `save_key`.
Comparison keys follow `docs/record-form.md`: single-value fields by value, techniques by
value, periods by period, structures by (type, period), finds by (category, period).
"""

import json
import os
import re
import tempfile
import unicodedata
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, cast

from pydantic import (
    BaseModel,
    JsonValue,
    TypeAdapter,
    ValidationError,
    model_validator,
)

from estratos.record import (
    CatalogueLink,
    Cited,
    ExcavationRecord,
    FieldworkYears,
    Find,
    InterventionType,
    Location,
    LocationPrecision,
    Modality,
    Outcome,
    PeriodEntry,
    Sourced,
    Structure,
)

SHARED_ERROR_THRESHOLD = 0.05

Status = Literal["agree", "differ", "only_a", "only_b"]
Choice = Literal["a", "b", "edited", "drop"]
DraftError = Literal["none", "a", "b", "both"]
Group = Literal["single", "techniques", "periods", "structures", "finds"]
GROUPS: tuple[Group, ...] = ("single", "techniques", "periods", "structures", "finds")
LIST_GROUPS: tuple[Group, ...] = ("techniques", "periods", "structures", "finds")


class AssembleError(ValueError):
    """The decisions do not produce a valid record."""


class DifferentReportsError(ValueError):
    """The two drafts are of different reports."""


class Side(BaseModel):
    value: JsonValue
    page: int | None
    quote: str | None


class FieldDiff(BaseModel):
    key: str
    group: Group
    status: Status
    a: Side | None
    b: Side | None


class Comparison(BaseModel):
    handle: str
    diffs: list[FieldDiff]


class Decision(BaseModel):
    key: str
    choice: Choice
    edited: JsonValue = None
    draft_error: DraftError = "none"

    @model_validator(mode="after")
    def _edited_needs_value(self) -> "Decision":
        if self.choice == "edited" and self.edited is None:
            raise ValueError("an edited decision needs the edited value")
        return self


class GroupStats(BaseModel):
    units: int
    agreed: int
    shared_errors: int
    rate: float


class SharedErrorStats(BaseModel):
    units: int
    agreed: int
    shared_errors: int
    rate: float
    threshold: float
    trusted: bool
    by_group: dict[str, GroupStats]


# ---------------------------------------------------------------- units


@dataclass(frozen=True)
class _Unit:
    key: str
    group: Group
    value: JsonValue
    cmp: object
    page: int | None
    quote: str | None
    payload: object  # the model (or enum) the unit contributes to a record; None when absent
    present: bool


def normalise_name(name: str) -> str:
    """Lower-case, strip accents and punctuation, collapse spaces (the site-name rule)."""
    decomposed = unicodedata.normalize("NFD", name.casefold())
    bare = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return " ".join(re.sub(r"[^\w\s]", " ", bare).split())


def _single(key: str, item: Sourced[object] | Cited | None, value: JsonValue, cmp: object) -> _Unit:
    if item is None:
        return _Unit(key, "single", None, None, None, None, None, False)
    return _Unit(key, "single", value, cmp, item.page, item.quote, item, True)


def _presence(key: str, item: Sourced[str] | None) -> _Unit:
    return _single(key, item, None if item is None else item.value, True)


def _units(r: ExcavationRecord) -> dict[str, _Unit]:
    out: dict[str, _Unit] = {}

    def add(unit: _Unit) -> None:
        out[unit.key] = unit

    names = r.site_names
    first = names[0]
    add(
        _Unit(
            "site_names",
            "single",
            [n.value for n in names],
            frozenset(normalise_name(n.value) for n in names),
            first.page,
            first.quote,
            list(names),
            True,
        )
    )
    add(_single("municipality", r.municipality, r.municipality.value, r.municipality.value))
    fy = r.fieldwork_years
    add(
        _single(
            "fieldwork_years",
            fy,
            None if fy is None else [fy.start, fy.end],
            None if fy is None else (fy.start, fy.end),
        )
    )
    mod = r.modality
    add(_single("modality", mod, None if mod is None else mod.value.value, mod and mod.value))
    add(_presence("cause", r.cause))
    out_ = r.outcome
    add(_single("outcome", out_, out_.value.value, out_.value))
    prec = r.location.precision
    add(_Unit("location.precision", "single", prec.value, prec, None, None, prec, True))
    add(_presence("printed_coordinates", r.location.printed_coordinates))
    add(_presence("address", r.location.address))
    add(_presence("catalogue_url", None if r.catalogue is None else r.catalogue.iaph_url))
    for t in r.intervention_types:
        add(_list_unit(f"technique:{t.value.value}", "techniques", t.value.value, t, True))
    for p in r.periods:
        sub = (p.evidence, p.date_from, p.date_to)
        value: JsonValue = {
            "evidence": p.evidence.value,
            "date_from": p.date_from,
            "date_to": p.date_to,
        }
        add(_list_unit(f"period:{p.period.value}", "periods", value, p, sub))
    for s in r.structures:
        add(_list_unit(f"structure:{s.type.value}/{s.period.value}", "structures", True, s, True))
    for f in r.finds:
        add(_list_unit(f"find:{f.category.value}/{f.period.value}", "finds", True, f, True))
    return out


def _list_unit(key: str, group: Group, value: JsonValue, item: Cited, cmp: object) -> _Unit:
    return _Unit(key, group, value, cmp, item.page, item.quote, item, True)


def _status(a: _Unit | None, b: _Unit | None) -> Status:
    a_there = a is not None and a.present
    b_there = b is not None and b.present
    if a is not None and b is not None and not a_there and not b_there:
        return "agree"
    if a_there and not b_there:
        return "only_a"
    if b_there and not a_there:
        return "only_b"
    assert a is not None and b is not None
    if a.key == "site_names":
        assert isinstance(a.cmp, frozenset) and isinstance(b.cmp, frozenset)
        return "agree" if a.cmp & b.cmp else "differ"  # type: ignore[operator]
    return "agree" if a.cmp == b.cmp else "differ"


def _side(unit: _Unit | None) -> Side | None:
    if unit is None or not unit.present:
        return None
    return Side(value=unit.value, page=unit.page, quote=unit.quote)


def _ordered_keys(ua: Mapping[str, _Unit], ub: Mapping[str, _Unit]) -> list[str]:
    return [*ua, *(k for k in ub if k not in ua)]


def _same_report(
    a: ExcavationRecord, b: ExcavationRecord, error: type[ValueError] = DifferentReportsError
) -> None:
    if a.identity.handle != b.identity.handle:
        raise error(f"drafts are of different reports: {a.identity.handle} and {b.identity.handle}")


def _dump(payload: object) -> JsonValue:
    if isinstance(payload, BaseModel):
        return cast(JsonValue, payload.model_dump(mode="json"))
    if isinstance(payload, list):
        return [_dump(p) for p in cast(list[object], payload)]
    return cast(JsonValue, getattr(payload, "value", payload))


def unit_payloads(record: ExcavationRecord) -> dict[str, JsonValue]:
    """Each unit the record has, by comparison key, as JSON-ready data (quotes included)."""
    return {k: _dump(u.payload) for k, u in _units(record).items() if u.present}


def compare(a: ExcavationRecord, b: ExcavationRecord) -> Comparison:
    """Field-by-field comparison of two drafts of one report."""
    _same_report(a, b)
    ua, ub = _units(a), _units(b)
    diffs: list[FieldDiff] = []
    for key in _ordered_keys(ua, ub):
        x, y = ua.get(key), ub.get(key)
        group = (x or y).group  # type: ignore[union-attr]
        diffs.append(FieldDiff(key=key, group=group, status=_status(x, y), a=_side(x), b=_side(y)))
    return Comparison(handle=a.identity.handle, diffs=diffs)


# ---------------------------------------------------------------- assemble


def _make[T](kind: type[T]) -> TypeAdapter[object]:
    return cast(TypeAdapter[object], TypeAdapter(kind))


_ADAPTERS: dict[str, TypeAdapter[object]] = {
    "site_names": _make(list[Sourced[str]]),
    "municipality": _make(Sourced[str]),
    "fieldwork_years": _make(FieldworkYears),
    "modality": _make(Sourced[Modality]),
    "cause": _make(Sourced[str]),
    "outcome": _make(Sourced[Outcome]),
    "location.precision": _make(LocationPrecision),
    "printed_coordinates": _make(Sourced[str]),
    "address": _make(Sourced[str]),
    "catalogue_url": _make(Sourced[str]),
    "technique": _make(Sourced[InterventionType]),
    "period": _make(PeriodEntry),
    "structure": _make(Structure),
    "find": _make(Find),
}


def _adapter(key: str) -> TypeAdapter[object]:
    return _ADAPTERS[key.split(":", 1)[0]]


def _unit_key(key: str, value: object) -> str | None:
    """The unit key a list item belongs under; None for single-value units."""
    if isinstance(value, PeriodEntry):
        return f"period:{value.period.value}"
    if isinstance(value, Structure):
        return f"structure:{value.type.value}/{value.period.value}"
    if isinstance(value, Find):
        return f"find:{value.category.value}/{value.period.value}"
    if key.startswith("technique:") and isinstance(value, Sourced):
        inner = cast(Sourced[InterventionType], value).value
        return f"technique:{inner.value}"
    return None


def validate_edit(key: str, value: JsonValue) -> object:
    """Validate an edited value for a unit; returns the model. Raises `AssembleError`."""
    try:
        adapter = _adapter(key)
    except KeyError as exc:
        raise AssembleError(f"unknown unit: {key}") from exc
    try:
        checked = adapter.validate_python(value)
    except ValidationError as exc:
        raise AssembleError(
            f"edited value for {key} is invalid: {_validation_message(exc)}"
        ) from exc
    actual = _unit_key(key, checked)
    if actual is not None and actual != key:
        raise AssembleError(f"edited item for {key} no longer matches its unit ({actual})")
    return checked


def _validation_message(exc: ValidationError) -> str:
    return "; ".join(
        f"{'.'.join(str(p) for p in e['loc']) or 'record'}: {e['msg']}" for e in exc.errors()
    )


def _chosen(
    key: str, ua: Mapping[str, _Unit], ub: Mapping[str, _Unit], decision: Decision | None
) -> object:
    x, y = ua.get(key), ub.get(key)
    if decision is None or decision.choice == "a":
        return x.payload if x else None
    if decision.choice == "b":
        return y.payload if y else None
    if decision.choice == "drop":
        return None
    return validate_edit(key, decision.edited)


def _items[T](chosen: Mapping[str, object], prefix: str, kind: type[T]) -> list[T]:
    return [v for k, v in chosen.items() if k.startswith(prefix) and isinstance(v, kind)]


def assemble(
    a: ExcavationRecord, b: ExcavationRecord, decisions: Sequence[Decision]
) -> ExcavationRecord:
    """The final record: agreed units from draft A, the rest as decided.

    Location lat/lon always come from draft A: they are not comparison units.
    """
    _same_report(a, b, AssembleError)
    ua, ub = _units(a), _units(b)
    keys = _ordered_keys(ua, ub)
    by_key: dict[str, Decision] = {}
    for d in decisions:
        if d.key not in keys:
            raise AssembleError(f"decision for unknown unit: {d.key}")
        if d.key in by_key:
            raise AssembleError(f"two decisions for the same unit: {d.key}")
        by_key[d.key] = d
    undecided = [k for k in keys if k not in by_key and _status(ua.get(k), ub.get(k)) != "agree"]
    if undecided:
        raise AssembleError("undecided units: " + ", ".join(undecided))

    chosen = {k: _chosen(k, ua, ub, by_key.get(k)) for k in keys}
    periods = _items(chosen, "period:", PeriodEntry)
    structures = _items(chosen, "structure:", Structure)
    finds = _items(chosen, "find:", Find)
    listed = {p.period for p in periods}
    for unit_key, period in [
        *((k, v.period) for k, v in chosen.items() if isinstance(v, Structure | Find))
    ]:
        if period not in listed:
            raise AssembleError(f"period {period.value} is not kept but {unit_key} uses it")

    def one[T](key: str, kind: type[T]) -> T | None:
        value = chosen[key]
        return value if isinstance(value, kind) else None

    names = chosen["site_names"]
    iaph_url = cast(Sourced[str] | None, one("catalogue_url", Sourced))
    iaph_id = a.catalogue.iaph_id if a.catalogue else (b.catalogue.iaph_id if b.catalogue else None)
    try:
        location = Location(
            lat=a.location.lat,
            lon=a.location.lon,
            precision=chosen["location.precision"],  # type: ignore[arg-type]
            printed_coordinates=one("printed_coordinates", Sourced),  # type: ignore[arg-type]
            address=one("address", Sourced),  # type: ignore[arg-type]
        )
        catalogue = (
            CatalogueLink(iaph_id=iaph_id, iaph_url=iaph_url)  # type: ignore[arg-type]
            if iaph_id or iaph_url
            else None
        )
        return ExcavationRecord(
            identity=a.identity,
            site_names=names if isinstance(names, list) else [],  # type: ignore[arg-type]
            municipality=one("municipality", Sourced),  # type: ignore[arg-type]
            fieldwork_years=one("fieldwork_years", FieldworkYears),
            intervention_types=_items(chosen, "technique:", Sourced),  # type: ignore[arg-type]
            modality=one("modality", Sourced),  # type: ignore[arg-type]
            cause=one("cause", Sourced),  # type: ignore[arg-type]
            outcome=one("outcome", Sourced),  # type: ignore[arg-type]
            periods=periods,
            structures=structures,
            finds=finds,
            location=location,
            catalogue=catalogue,
            summary=a.summary,
        )
    except ValidationError as exc:
        raise AssembleError(f"assembled record is invalid: {_validation_message(exc)}") from exc


# ---------------------------------------------------------------- statistics


def _rate(shared: int, agreed: int) -> float:
    return shared / agreed if agreed else 0.0


def shared_error_rate(
    comparisons: Sequence[Comparison],
    decisions: Mapping[str, Sequence[Decision]],
    checked_in_full: Collection[str],
) -> SharedErrorStats:
    """Shared errors over the reports checked in full.

    A report counts when its handle is in `checked_in_full`, even with no decisions.
    A decision key the comparison does not contain is an error, and so is a handle in
    `checked_in_full` or in `decisions` that matches no comparison.
    Agreed units without a decision are taken as correct.
    `trusted` needs at least one agreed unit and a rate not above the threshold.
    """
    counts: dict[str, list[int]] = {g: [0, 0, 0] for g in GROUPS}
    handles = {c.handle for c in comparisons}
    for handle in sorted(set(checked_in_full) - handles):
        raise ValueError(f"{handle}: checked in full but matches no comparison")
    for handle in sorted(set(decisions) - handles):
        raise ValueError(f"{handle}: decisions for a report that matches no comparison")
    for comparison in comparisons:
        ds = decisions.get(comparison.handle, [])
        known = {d.key for d in comparison.diffs}
        for d in ds:
            if d.key not in known:
                raise ValueError(f"{comparison.handle}: decision for unknown unit {d.key}")
        if comparison.handle not in checked_in_full:
            continue
        both = {d.key for d in ds if d.draft_error == "both"}
        for diff in comparison.diffs:
            c = counts[diff.group]
            c[0] += 1
            if diff.status == "agree":
                c[1] += 1
                if diff.key in both:
                    c[2] += 1
    units = sum(c[0] for c in counts.values())
    agreed = sum(c[1] for c in counts.values())
    shared = sum(c[2] for c in counts.values())
    rate = _rate(shared, agreed)
    return SharedErrorStats(
        units=units,
        agreed=agreed,
        shared_errors=shared,
        rate=rate,
        threshold=SHARED_ERROR_THRESHOLD,
        trusted=agreed > 0 and rate <= SHARED_ERROR_THRESHOLD,
        by_group={
            g: GroupStats(units=c[0], agreed=c[1], shared_errors=c[2], rate=_rate(c[2], c[1]))
            for g, c in counts.items()
        },
    )


# ---------------------------------------------------------------- output and I/O


def public_key(record: ExcavationRecord) -> dict[str, JsonValue]:
    """The record without any quote, for `eval/key/key.json`."""
    return record.to_public()


def load_draft(path: Path) -> ExcavationRecord:
    return ExcavationRecord.model_validate_json(path.read_text())


def write_atomic(path: Path, text: str) -> None:
    """Write a file whole or not at all: a temp file in the same folder, then a rename."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as handle:
            handle.write(text)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def save_key(path: Path, keys: Mapping[str, dict[str, JsonValue]]) -> None:
    write_atomic(path, json.dumps(keys, ensure_ascii=False, indent=2, sort_keys=True) + "\n")
