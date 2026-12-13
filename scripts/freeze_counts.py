"""Print aggregate counts over the frozen record forms in data/form-freeze/.

Only counts are printed, never field values. Run from anywhere:
    uv run python scripts/freeze_counts.py
"""

import statistics
from collections import Counter
from collections.abc import Callable, Iterable
from pathlib import Path

from estratos.record import ExcavationRecord

FREEZE_DIR = Path(__file__).resolve().parent.parent / "data" / "form-freeze"


def show(name: str, counter: Counter[str]) -> None:
    print(name, dict(sorted(counter.items())))


def per_record(
    records: list[ExcavationRecord], values: Callable[[ExcavationRecord], Iterable[str]]
) -> Counter[str]:
    return Counter(v for r in records for v in set(values(r)))


def main() -> None:
    paths = sorted(FREEZE_DIR.glob("20.500.11947_*.json"))
    records = [ExcavationRecord.model_validate_json(p.read_text()) for p in paths]
    print("records", len(records))
    show("technique", per_record(records, lambda r: (i.value.value for i in r.intervention_types)))
    show(
        "modality",
        Counter(r.modality.value.value if r.modality else "none" for r in records),
    )
    show("outcome", Counter(r.outcome.value.value for r in records))
    show("precision", Counter(r.location.precision.value for r in records))
    print("printed_coordinates", sum(r.location.printed_coordinates is not None for r in records))
    print("catalogue", sum(r.catalogue is not None for r in records))
    print("fieldwork_years", sum(r.fieldwork_years is not None for r in records))
    print("empty_cause", sum(r.cause is None for r in records))
    show("period_any", per_record(records, lambda r: (p.period.value for p in r.periods)))
    show(
        "period_occupation",
        per_record(
            records,
            lambda r: (p.period.value for p in r.periods if p.evidence.value == "occupation"),
        ),
    )
    show(
        "period_finds_only",
        per_record(
            records,
            lambda r: (p.period.value for p in r.periods if p.evidence.value == "finds_only"),
        ),
    )
    show("structure_type", per_record(records, lambda r: (s.type.value for s in r.structures)))
    show("find_category", per_record(records, lambda r: (f.category.value for f in r.finds)))
    escape: Counter[str] = Counter()
    for r in records:
        flags: set[str] = set()
        if any(i.value.value == "other" for i in r.intervention_types):
            flags.add("technique:other")
        if r.modality and r.modality.value.value == "other":
            flags.add("modality:other")
        if r.outcome.value.value == "not_stated":
            flags.add("outcome:not_stated")
        if any(p.period.value == "undetermined" for p in r.periods):
            flags.add("period:undetermined")
        if any(s.type.value == "other" for s in r.structures):
            flags.add("structure:other")
        if any(f.category.value == "other" for f in r.finds):
            flags.add("find:other")
        escape.update(flags)
    show("escape", escape)
    sizes: list[tuple[str, Callable[[ExcavationRecord], int]]] = [
        ("periods", lambda r: len(r.periods)),
        ("structures", lambda r: len(r.structures)),
        ("finds", lambda r: len(r.finds)),
    ]
    for name, size in sizes:
        values = [size(r) for r in records]
        print(name, "min/median/max", min(values), statistics.median(values), max(values))
    print(
        "records_with_finds_only",
        sum(any(p.evidence.value == "finds_only" for p in r.periods) for r in records),
    )


if __name__ == "__main__":
    main()
