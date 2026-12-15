"""Answer-key checking session: rules only, no HTTP or UI. Synthetic records throughout."""

import copy
import json
import os
import subprocess
from collections.abc import Collection
from pathlib import Path
from typing import cast

import pytest
from pydantic import JsonValue, ValidationError

from estratos.keycheck import (
    CatalogueChoice,
    CheckState,
    DecisionError,
    DraftFileError,
    FullCheckError,
    KeyReport,
    NewUnit,
    Pin,
    ReportState,
    SplitError,
    StateError,
    add_unit,
    choose_full_check,
    clear_decision,
    ensure_full_check,
    finalise,
    load_key_reports,
    load_state,
    mark_done,
    pending,
    record_decision,
    remove_unit,
    save_state,
    set_catalogue,
    set_pin,
    shared_error_stats,
    write_outputs,
)
from estratos.keymerge import (
    AssembleError,
    compare,
    unit_payloads,
    validate_edit,
)
from estratos.record import ExcavationRecord, without_quotes
from tests.test_keymerge import _write_form, item, rec, src  # pyright: ignore[reportPrivateUsage]

ROOT = Path(__file__).resolve().parent.parent
SECRET_A = "Valor Secreto A"
SECRET_B = "Valor Secreto B"
EDITED = "Valor Editado"


def sj(value: object) -> JsonValue:
    return cast(JsonValue, src(value))


def ij(**fields: object) -> JsonValue:
    return cast(JsonValue, item(**fields))


def _no_cause(d: dict[str, object]) -> None:
    d["cause"] = None


def _a(d: dict[str, object]) -> None:
    d["municipality"] = src(SECRET_A)
    d["modality"] = None
    d["site_names"] = [src("Nombre Secreto")]


def _b(d: dict[str, object]) -> None:
    d["municipality"] = src(SECRET_B)
    d["cause"] = None
    d["site_names"] = [src("Nombre Secreto")]


def _make(tmp_path: Path, handles: list[str], n_dev: int = 1) -> tuple[Path, Path]:
    drafts = tmp_path / "drafts"
    for side in ("a", "b"):
        (drafts / side).mkdir(parents=True, exist_ok=True)
    for h in handles:
        name = h.replace("/", "_") + ".json"

        def put(side: str, mut: object, h: str = h, name: str = name) -> None:
            def both(d: dict[str, object]) -> None:
                d["identity"]["handle"] = h  # type: ignore[index]
                if callable(mut):
                    mut(d)

            _write_form(drafts / side / name, both)

        put("a", _a)
        put("b", _b)
    split = tmp_path / "split.json"
    split.write_text(json.dumps({"dev": handles[:n_dev], "heldout": handles[n_dev:]}))
    return drafts, split


def _reports(
    tmp_path: Path, handles: list[str] | None = None, full: Collection[str] = ()
) -> list[KeyReport]:
    hs = handles or ["9/1", "9/2"]
    drafts, split = _make(tmp_path, hs)
    return load_key_reports(split, drafts, full)


FULL = ("9/1", "9/2")


# ---------------------------------------------------------------- loading


def test_load_key_reports_split_order_and_canonical_handle(tmp_path: Path) -> None:
    drafts, split = _make(tmp_path, ["9/1", "9/2", "9/3"], n_dev=2)
    # the drafts of the first handle are stored under a different identity handle
    _write_form(drafts / "a" / "9_1.json", lambda d: d["identity"].update(handle="x/1"))  # type: ignore[union-attr]
    _write_form(drafts / "b" / "9_1.json", lambda d: d["identity"].update(handle="x/1"))  # type: ignore[union-attr]
    reports = load_key_reports(split, drafts, ())
    assert [r.handle for r in reports] == ["9/1", "9/2", "9/3"]
    assert all(r.comparison.handle == r.handle for r in reports)
    assert reports[0].a == rec(lambda d: d["identity"].update(handle="x/1"))  # type: ignore[union-attr]
    assert {d.key for d in reports[1].comparison.diffs if d.status != "agree"} == {
        "municipality",
        "cause",
        "modality",
    }


def test_missing_draft_is_a_typed_error_naming_the_handle(tmp_path: Path) -> None:
    drafts, split = _make(tmp_path, ["9/1", "9/2"])
    (drafts / "b" / "9_2.json").unlink()
    with pytest.raises(DraftFileError, match="9/2") as info:
        load_key_reports(split, drafts, ())
    assert "draft b" in str(info.value)


def test_invalid_draft_names_field_paths_never_values(tmp_path: Path) -> None:
    drafts, split = _make(tmp_path, ["9/1"])
    (drafts / "a" / "9_1.json").write_text(json.dumps({"municipality": "Valor Secreto"}))
    with pytest.raises(DraftFileError, match="9/1") as info:
        load_key_reports(split, drafts, ())
    assert "municipality" in str(info.value)
    assert "Secreto" not in str(info.value)


def test_draft_that_is_not_json_does_not_leak(tmp_path: Path) -> None:
    drafts, split = _make(tmp_path, ["9/1"])
    (drafts / "a" / "9_1.json").write_text("Valor Secreto {")
    with pytest.raises(DraftFileError) as info:
        load_key_reports(split, drafts, ())
    assert "Secreto" not in str(info.value)


def test_drafts_of_different_reports_are_a_typed_error(tmp_path: Path) -> None:
    drafts, split = _make(tmp_path, ["9/1"])
    _write_form(drafts / "b" / "9_1.json", lambda d: d["identity"].update(handle="9/9"))  # type: ignore[union-attr]
    with pytest.raises(DraftFileError, match="different reports"):
        load_key_reports(split, drafts, ())


@pytest.mark.parametrize(
    "content",
    [
        None,
        "not json",
        json.dumps({"dev": "9/1", "heldout": []}),
        json.dumps({"dev": ["9/1"]}),
        json.dumps({"dev": [1], "heldout": []}),
        json.dumps({"dev": ["9/1"], "heldout": ["9/1"]}),
        json.dumps({"dev": ["9/1", "9/1"], "heldout": []}),
        json.dumps(["9/1"]),
    ],
)
def test_bad_split_is_a_typed_error(tmp_path: Path, content: str | None) -> None:
    split = tmp_path / "split.json"
    if content is not None:
        split.write_text(content)
    with pytest.raises(SplitError):
        load_key_reports(split, tmp_path, ())


# ---------------------------------------------------------------- full check


HANDLES = [f"9/{i}" for i in range(1, 31)]


def test_choose_full_check_is_deterministic_and_a_subset() -> None:
    first = choose_full_check(HANDLES, seed=7)
    assert first == choose_full_check(HANDLES, seed=7)
    assert len(first) == 10 and len(set(first)) == 10 and set(first) <= set(HANDLES)
    assert first != choose_full_check(HANDLES, seed=8)
    assert len(choose_full_check(HANDLES, n=3, seed=7)) == 3


def test_choose_full_check_does_not_depend_on_input_order() -> None:
    assert choose_full_check(HANDLES, seed=7) == choose_full_check(HANDLES[::-1], seed=7)


def test_ensure_full_check_writes_once(tmp_path: Path) -> None:
    path = tmp_path / "key" / "full-check.json"
    first = ensure_full_check(path, HANDLES, seed=7)
    stored = json.loads(path.read_text())
    assert set(stored) == {"seed", "created", "handles"}
    assert stored["seed"] == 7 and stored["handles"] == first
    again = ensure_full_check(path, HANDLES, seed=99)
    assert again == first
    assert json.loads(path.read_text()) == stored


def test_ensure_full_check_refuses_a_handle_outside_the_split(tmp_path: Path) -> None:
    path = tmp_path / "full-check.json"
    ensure_full_check(path, HANDLES, seed=7)
    with pytest.raises(FullCheckError, match="not in the split"):
        ensure_full_check(path, HANDLES[:5], seed=7)


def test_ensure_full_check_rejects_a_malformed_file(tmp_path: Path) -> None:
    path = tmp_path / "full-check.json"
    path.write_text(json.dumps({"seed": 1, "created": "x", "handles": "9/1"}))
    with pytest.raises(FullCheckError):
        ensure_full_check(path, HANDLES, seed=7)


# ---------------------------------------------------------------- state


def test_pin_is_range_checked() -> None:
    Pin(lat=37.5, lon=-4.7)
    for lat, lon in [(91, 0), (-91, 0), (0, 181), (0, -181)]:
        with pytest.raises(ValidationError):
            Pin(lat=lat, lon=lon)


def test_catalogue_choice_none_means_no_item() -> None:
    assert CatalogueChoice(iaph_id=None).iaph_id is None
    assert CatalogueChoice(iaph_id="12").iaph_id == "12"


def test_load_state_missing_file_is_empty(tmp_path: Path) -> None:
    state = load_state(tmp_path / "none" / "state.json")
    assert state == CheckState() and state.reports == {} and state.version == 1


def test_state_round_trips(tmp_path: Path) -> None:
    path = tmp_path / "d" / "state.json"
    state = CheckState(
        reports={
            "9/1": ReportState(
                pin=Pin(lat=1.5, lon=2.5), catalogue=CatalogueChoice(iaph_id=None), done=True
            )
        }
    )
    save_state(path, state)
    assert load_state(path) == state


def test_save_state_is_atomic(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "state.json"
    save_state(path, CheckState())
    before = path.read_text()
    replaced: list[tuple[str, str]] = []
    real = os.replace

    def spy(src_: str, dst: str) -> None:
        assert Path(src_).parent == Path(dst).parent and Path(src_).exists()
        replaced.append((src_, dst))
        real(src_, dst)

    monkeypatch.setattr(os, "replace", spy)
    save_state(path, CheckState(reports={"9/1": ReportState()}))
    assert len(replaced) == 1

    def boom(src_: str, dst: str) -> None:
        raise OSError("disk")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError):
        save_state(path, CheckState())
    assert "9/1" in path.read_text() and path.read_text() != before
    assert [p.name for p in tmp_path.iterdir()] == ["state.json"]


def test_corrupt_state_is_a_typed_error_without_values(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    path.write_text(json.dumps({"version": 1, "reports": {"9/1": {"pin": {"lat": "Secreto"}}}}))
    with pytest.raises(StateError) as info:
        load_state(path)
    assert "Secreto" not in str(info.value)
    path.write_text("Secreto {")
    with pytest.raises(StateError):
        load_state(path)


# ---------------------------------------------------------------- decisions

TABLE = [
    ("municipality", "a", "a", "b"),
    ("municipality", "b", "b", "a"),
    ("municipality", "edit", "edited", "both"),
    ("municipality", "drop", "drop", "both"),
    ("cause", "a", "a", "b"),
    ("cause", "drop", "drop", "a"),
    ("cause", "b", "b", "a"),
    ("cause", "edit", "edited", "both"),
    ("modality", "b", "b", "a"),
    ("modality", "drop", "drop", "b"),
    ("modality", "a", "a", "b"),
    ("modality", "edit", "edited", "both"),
    ("outcome", "confirm", "a", "none"),
    ("outcome", "edit", "edited", "both"),
    ("outcome", "drop", "drop", "both"),
]


def _edit_value(key: str) -> object:
    return {
        "municipality": src(EDITED),
        "cause": src(EDITED),
        "modality": src("preventive"),
        "outcome": src("negative"),
    }[key]


@pytest.mark.parametrize(("key", "action", "choice", "draft_error"), TABLE)
def test_draft_error_table(
    tmp_path: Path, key: str, action: str, choice: str, draft_error: str
) -> None:
    report = _reports(tmp_path)[0]
    state = CheckState()
    edited = _edit_value(key) if action == "edit" else None
    record_decision(state, report, key, action, edited)  # type: ignore[arg-type]
    stored = state.reports[report.handle].decisions[key]
    assert (stored.choice, stored.draft_error) == (choice, draft_error)


def test_decision_replaces_the_earlier_one(tmp_path: Path) -> None:
    report = _reports(tmp_path)[0]
    state = CheckState()
    record_decision(state, report, "municipality", "a")
    record_decision(state, report, "municipality", "b")
    decisions = state.reports[report.handle].decisions
    assert len(decisions) == 1 and decisions["municipality"].choice == "b"


def test_invalid_edit_raises_and_leaves_state_unchanged(tmp_path: Path) -> None:
    report = _reports(tmp_path)[0]
    state = CheckState()
    record_decision(state, report, "municipality", "a")
    before = state.model_copy(deep=True)
    with pytest.raises(AssembleError) as info:
        record_decision(state, report, "municipality", "edit", {"value": 5, "page": 0})
    assert state == before
    assert "municipality" in str(info.value)
    with pytest.raises(DecisionError):
        record_decision(state, report, "municipality", "edit", None)
    assert state == before


def test_confirm_only_on_agreed_units(tmp_path: Path) -> None:
    report = _reports(tmp_path)[0]
    state = CheckState()
    with pytest.raises(DecisionError, match="municipality"):
        record_decision(state, report, "municipality", "confirm")
    assert state == CheckState()


def test_unknown_key_and_wrong_action_on_agreed_unit(tmp_path: Path) -> None:
    report = _reports(tmp_path)[0]
    state = CheckState()
    with pytest.raises(DecisionError, match="nope"):
        record_decision(state, report, "nope", "a")
    with pytest.raises(DecisionError, match="outcome"):
        record_decision(state, report, "outcome", "a")
    with pytest.raises(DecisionError):
        record_decision(state, report, "municipality", "sideways")  # type: ignore[arg-type]
    assert state == CheckState()


# ---------------------------------------------------------------- added units

NEW_KILN = NewUnit(
    key="structure:kiln/roman", value=ij(type="kiln", period="roman", description="Horno")
)


def test_add_unit_stores_the_validated_form_only(tmp_path: Path) -> None:
    report = _reports(tmp_path, full=["9/1"])[0]
    state = CheckState()
    raw = ij(type="kiln", period="roman", description="Horno")
    assert isinstance(raw, dict)
    unit = NewUnit(key=NEW_KILN.key, value={**raw, "junk": "extra", "quote": "  texto  "})
    add_unit(state, report, unit)
    stored = state.reports[report.handle].decisions[NEW_KILN.key].edited
    assert isinstance(stored, dict)
    assert "junk" not in stored and stored["quote"] == "texto"


def test_add_unit_only_in_full_check_mode(tmp_path: Path) -> None:
    outside = _reports(tmp_path)[0]
    state = CheckState()
    with pytest.raises(DecisionError, match="full"):
        add_unit(state, outside, NEW_KILN)
    assert state == CheckState()
    report = _reports(tmp_path / "f", full=["9/1"])[0]
    add_unit(state, report, NEW_KILN)
    stored = state.reports[report.handle].decisions[NEW_KILN.key]
    assert stored.draft_error == "both" and stored.choice == "edited" and stored.added


def test_add_unit_validates_and_refuses_existing_units(tmp_path: Path) -> None:
    report = _reports(tmp_path, full=FULL)[0]
    state = CheckState()
    with pytest.raises(AssembleError):
        add_unit(state, report, NewUnit(key="structure:kiln/roman", value={"x": 1}))
    with pytest.raises(AssembleError, match="no longer matches"):
        add_unit(
            state,
            report,
            NewUnit(key="structure:pit/roman", value=NEW_KILN.value),
        )
    with pytest.raises(DecisionError, match="structure:wall/roman"):
        add_unit(
            state,
            report,
            NewUnit(
                key="structure:wall/roman",
                value=ij(type="wall", period="roman", description="x"),
            ),
        )
    with pytest.raises(DecisionError):
        add_unit(state, report, NewUnit(key="municipality", value=sj("x")))
    assert state == CheckState()


def _ready(report: KeyReport, state: CheckState, full: bool = False) -> None:
    record_decision(state, report, "municipality", "a")
    record_decision(state, report, "cause", "a")
    record_decision(state, report, "modality", "b")
    set_pin(state, report.handle, Pin(lat=37.5, lon=-4.7))
    set_catalogue(state, report.handle, CatalogueChoice(iaph_id="77"))
    if full:
        for d in report.comparison.diffs:
            if d.status == "agree":
                record_decision(state, report, d.key, "confirm")


def test_added_unit_ends_up_in_the_final_record_and_the_statistics(tmp_path: Path) -> None:
    report = _reports(tmp_path, full=FULL)[0]
    state = CheckState()
    _ready(report, state, full=True)
    add_unit(state, report, NEW_KILN)
    mark_done(state, report)
    record = finalise(report, state.reports[report.handle])
    assert ("kiln", "roman") in {(s.type.value, s.period.value) for s in record.structures}
    stats = shared_error_stats([report], state)
    agreed = sum(1 for d in report.comparison.diffs if d.status == "agree")
    assert stats.shared_errors == 1
    assert stats.agreed == agreed + 1
    assert stats.units == len(report.comparison.diffs) + 1
    assert stats.by_group["structures"].shared_errors == 1


def test_added_structure_needs_a_kept_period(tmp_path: Path) -> None:
    report = _reports(tmp_path, full=FULL)[0]
    state = CheckState()
    _ready(report, state)
    add_unit(
        state,
        report,
        NewUnit(
            key="structure:kiln/prehistoric",
            value=ij(type="kiln", period="prehistoric", description="Horno"),
        ),
    )
    with pytest.raises(AssembleError, match="period"):
        finalise(report, state.reports[report.handle])


# ---------------------------------------------------------------- done, pending


def test_pending_lists_what_is_left_in_order(tmp_path: Path) -> None:
    report = _reports(tmp_path)[0]
    state = CheckState()
    rs = state.reports.setdefault(report.handle, ReportState())
    assert pending(report, rs) == ["municipality", "modality", "cause", "pin", "catalogue"]
    record_decision(state, report, "cause", "a")
    set_pin(state, report.handle, Pin(lat=1, lon=1))
    assert pending(report, rs) == ["municipality", "modality", "catalogue"]
    full_report = _reports(tmp_path / "f", full=FULL)[0]
    full_state = CheckState()
    record_decision(full_state, full_report, "cause", "a")
    set_pin(full_state, full_report.handle, Pin(lat=1, lon=1))
    agreed = [d.key for d in full_report.comparison.diffs if d.status == "agree"]
    full = pending(full_report, full_state.reports[full_report.handle])
    assert full == ["municipality", "modality", *agreed, "catalogue"]


def test_pending_empty_exactly_when_it_can_be_finalised(tmp_path: Path) -> None:
    report = _reports(tmp_path)[0]
    state = CheckState()
    _ready(report, state)
    rs = state.reports[report.handle]
    assert pending(report, rs) == []
    finalise(report, rs)
    rs.pin = None
    assert pending(report, rs) == ["pin"]
    with pytest.raises(AssembleError, match="pin"):
        finalise(report, rs)
    rs.pin = Pin(lat=1, lon=1)
    rs.catalogue = None
    assert pending(report, rs) == ["catalogue"]
    with pytest.raises(AssembleError, match="catalogue"):
        finalise(report, rs)


def test_pending_full_check_needs_every_agreed_unit_confirmed(tmp_path: Path) -> None:
    report = _reports(tmp_path, full=FULL)[0]
    state = CheckState()
    _ready(report, state)
    assert pending(report, state.reports[report.handle]) != []
    _ready(report, state, full=True)
    assert pending(report, state.reports[report.handle]) == []


def test_mark_done_requires_nothing_pending(tmp_path: Path) -> None:
    report = _reports(tmp_path)[0]
    state = CheckState()
    record_decision(state, report, "municipality", "a")
    with pytest.raises(DecisionError, match="cause"):
        mark_done(state, report)
    assert not state.reports[report.handle].done


def test_mark_done_refuses_a_record_that_does_not_assemble(tmp_path: Path) -> None:
    report = _reports(tmp_path)[0]
    state = CheckState()
    _ready(report, state)
    record_decision(state, report, "period:roman", "drop")
    with pytest.raises(AssembleError):
        mark_done(state, report)
    assert not state.reports[report.handle].done


def _done_state(report: KeyReport) -> CheckState:
    state = CheckState()
    _ready(report, state, full=report.full_check)
    mark_done(state, report)
    assert state.reports[report.handle].done
    return state


@pytest.mark.parametrize("change", ["decision", "pin", "catalogue", "added"])
def test_changing_a_done_report_clears_done(tmp_path: Path, change: str) -> None:
    report = _reports(tmp_path, full=FULL if change == "added" else ())[0]
    state = _done_state(report)
    if change == "decision":
        record_decision(state, report, "municipality", "b")
    elif change == "pin":
        set_pin(state, report.handle, Pin(lat=2, lon=2))
    elif change == "catalogue":
        set_catalogue(state, report.handle, CatalogueChoice(iaph_id=None))
    else:
        add_unit(state, report, NEW_KILN)
    assert not state.reports[report.handle].done


def test_a_rejected_change_keeps_done(tmp_path: Path) -> None:
    report = _reports(tmp_path)[0]
    state = _done_state(report)
    with pytest.raises(AssembleError):
        record_decision(state, report, "municipality", "edit", {"value": 5})
    assert state.reports[report.handle].done


# ---------------------------------------------------------------- finalise


def test_finalise_sets_pin_catalogue_and_keeps_printed_url(tmp_path: Path) -> None:
    report = _reports(tmp_path)[0]
    state = CheckState()
    _ready(report, state)
    record = finalise(report, state.reports[report.handle])
    assert (record.location.lat, record.location.lon) == (37.5, -4.7)
    assert record.catalogue is not None and record.catalogue.iaph_id == "77"
    assert record.catalogue.iaph_url is not None
    assert record.municipality.value == SECRET_A
    assert record.modality is not None


def test_finalise_confirmed_no_item_keeps_url_or_drops_catalogue(tmp_path: Path) -> None:
    report = _reports(tmp_path)[0]
    state = CheckState()
    _ready(report, state)
    set_catalogue(state, report.handle, CatalogueChoice(iaph_id=None))
    kept = finalise(report, state.reports[report.handle])
    assert kept.catalogue is not None and kept.catalogue.iaph_id is None
    assert kept.catalogue.iaph_url is not None
    # no printed url in either draft: the catalogue goes
    drafts, split = _make(tmp_path / "n", ["9/1", "9/2"])
    for side in ("a", "b"):
        for name in ("9_1.json", "9_2.json"):
            data = json.loads((drafts / side / name).read_text())
            data["catalogue"] = None
            (drafts / side / name).write_text(json.dumps(data))
    other = load_key_reports(split, drafts, ())[0]
    s2 = CheckState()
    _ready(other, s2)
    set_catalogue(s2, other.handle, CatalogueChoice(iaph_id=None))
    assert finalise(other, s2.reports[other.handle]).catalogue is None
    set_catalogue(s2, other.handle, CatalogueChoice(iaph_id="5"))
    cat = finalise(other, s2.reports[other.handle]).catalogue
    assert cat is not None and cat.iaph_id == "5" and cat.iaph_url is None


def test_finalise_revalidates_and_names_the_problem(tmp_path: Path) -> None:
    report = _reports(tmp_path)[0]
    state = CheckState()
    _ready(report, state)
    record_decision(state, report, "period:roman", "drop")
    with pytest.raises(AssembleError, match="period"):
        finalise(report, state.reports[report.handle])


def test_finalise_uses_the_edited_value(tmp_path: Path) -> None:
    report = _reports(tmp_path)[0]
    state = CheckState()
    _ready(report, state)
    record_decision(state, report, "municipality", "edit", sj(EDITED))
    assert finalise(report, state.reports[report.handle]).municipality.value == EDITED


# ---------------------------------------------------------------- outputs


def test_write_outputs_for_done_reports_only_without_quotes(tmp_path: Path) -> None:
    reports = _reports(tmp_path, full=["9/1"])
    state = CheckState()
    _ready(reports[0], state, full=True)
    record_decision(state, reports[0], "municipality", "edit", sj(EDITED))
    mark_done(state, reports[0])
    _ready(reports[1], state)  # not marked done
    key_path, log_path = tmp_path / "out" / "key.json", tmp_path / "out" / "decisions.json"
    write_outputs(reports, state, key_path, log_path)
    key_text, log_text = key_path.read_text(), log_path.read_text()
    assert set(json.loads(key_text)) == {"9/1"}
    log = json.loads(log_text)
    assert set(log) == {"generated", "checked_in_full", "decisions"}
    assert log["checked_in_full"] == ["9/1"]
    assert set(log["decisions"]) == {"9/1"}
    entries = {e["key"]: e for e in log["decisions"]["9/1"]}
    assert set(entries["municipality"]) == {"key", "choice", "draft_error", "edited"}
    assert entries["municipality"]["edited"] is True
    assert entries["cause"]["edited"] is False and entries["cause"]["draft_error"] == "b"
    for text in (key_text, log_text):
        assert '"quote"' not in text
    for secret in (SECRET_A, SECRET_B, EDITED, "Nombre Secreto", "cita inventada", "Resumen"):
        assert secret not in log_text


def test_write_outputs_log_lists_only_done_full_check_reports(tmp_path: Path) -> None:
    reports = _reports(tmp_path, full=["9/2"])
    state = CheckState()
    _ready(reports[0], state)
    mark_done(state, reports[0])
    write_outputs(reports, state, tmp_path / "key.json", tmp_path / "decisions.json")
    log = json.loads((tmp_path / "decisions.json").read_text())
    assert log["checked_in_full"] == []


# ---------------------------------------------------------------- statistics


def test_shared_error_stats_use_the_shared_arithmetic(tmp_path: Path) -> None:
    reports = _reports(tmp_path, full=FULL)
    reports_nofull = _reports(tmp_path / "n")
    state = CheckState()
    _ready(reports[0], state, full=True)
    record_decision(state, reports[0], "outcome", "edit", sj("negative"))
    mark_done(state, reports[0])
    _ready(reports[1], state, full=True)  # not done: ignored
    stats = shared_error_stats(reports, state)
    agreed = sum(1 for d in reports[0].comparison.diffs if d.status == "agree")
    assert stats.agreed == agreed and stats.shared_errors == 1
    assert stats.units == len(reports[0].comparison.diffs)
    none = shared_error_stats(reports_nofull, state)
    assert none.units == 0 and none.shared_errors == 0


# ---------------------------------------------------------------- fix cycle 1


def _undo_state(report: KeyReport) -> CheckState:
    state = CheckState()
    _ready(report, state, full=report.full_check)
    return state


def test_clear_decision_removes_it_and_clears_done(tmp_path: Path) -> None:
    report = _reports(tmp_path)[0]
    state = _done_state(report)
    clear_decision(state, report, "municipality")
    rs = state.reports[report.handle]
    assert "municipality" not in rs.decisions and not rs.done
    assert pending(report, rs)[0] == "municipality"


def test_clear_decision_refuses_what_is_not_decided_or_was_added(tmp_path: Path) -> None:
    report = _reports(tmp_path, full=FULL)[0]
    state = _undo_state(report)
    add_unit(state, report, NEW_KILN)
    before = state.model_copy(deep=True)
    with pytest.raises(DecisionError, match="municipality"):
        clear_decision(CheckState(), report, "municipality")
    with pytest.raises(DecisionError, match=NEW_KILN.key):
        clear_decision(state, report, NEW_KILN.key)
    assert state == before


def test_remove_unit_drops_an_added_unit_everywhere(tmp_path: Path) -> None:
    report = _reports(tmp_path, full=FULL)[0]
    state = _undo_state(report)
    add_unit(state, report, NEW_KILN)
    mark_done(state, report)
    assert shared_error_stats([report], state).shared_errors == 1
    remove_unit(state, report, NEW_KILN.key)
    rs = state.reports[report.handle]
    assert NEW_KILN.key not in rs.decisions and not rs.done
    assert shared_error_stats([report], state).shared_errors == 0
    mark_done(state, report)
    out = tmp_path / "out"
    write_outputs([report], state, out / "key.json", out / "decisions.json")
    assert NEW_KILN.key not in (out / "decisions.json").read_text()
    kilns = json.loads((out / "key.json").read_text())["9/1"]["structures"]
    assert all(s["type"] != "kiln" for s in kilns)


def test_remove_unit_only_for_added_units(tmp_path: Path) -> None:
    report = _reports(tmp_path, full=FULL)[0]
    state = _undo_state(report)
    before = state.model_copy(deep=True)
    with pytest.raises(DecisionError, match="municipality"):
        remove_unit(state, report, "municipality")
    with pytest.raises(DecisionError, match="nope"):
        remove_unit(state, report, "nope")
    assert state == before


def test_decisions_log_has_the_added_unit_and_no_values(tmp_path: Path) -> None:
    report = _reports(tmp_path, full=FULL)[0]
    state = _undo_state(report)
    add_unit(
        state,
        report,
        NewUnit(
            key=NEW_KILN.key,
            value=ij(type="kiln", period="roman", description="Descripcion Secreta"),
        ),
    )
    mark_done(state, report)
    out = tmp_path / "out"
    write_outputs([report], state, out / "key.json", out / "decisions.json")
    log_text = (out / "decisions.json").read_text()
    entries = {e["key"]: e for e in json.loads(log_text)["decisions"]["9/1"]}
    assert entries[NEW_KILN.key] == {
        "key": NEW_KILN.key,
        "choice": "edited",
        "draft_error": "both",
        "edited": True,
    }
    assert list(entries)[-1] == NEW_KILN.key
    for text in (log_text, (out / "key.json").read_text()):
        assert '"quote"' not in text
    for secret in ("Descripcion Secreta", SECRET_A, SECRET_B, "cita inventada"):
        assert secret not in log_text


def test_the_full_check_flag_comes_from_the_stored_list(tmp_path: Path) -> None:
    reports = _reports(tmp_path, full=["9/2"])
    assert [r.full_check for r in reports] == [False, True]
    outside = reports[0]
    with pytest.raises(DecisionError, match="full"):
        add_unit(CheckState(), outside, NEW_KILN)


def test_mark_done_on_a_full_check_report_needs_every_confirmation(tmp_path: Path) -> None:
    report = _reports(tmp_path, full=FULL)[0]
    state = CheckState()
    _ready(report, state)  # pin, catalogue and disagreements only
    with pytest.raises(DecisionError, match="site_names"):
        mark_done(state, report)
    assert not state.reports[report.handle].done
    other = _reports(tmp_path / "n")[0]
    mark_done(_undo_state(other), other)


def _agree_absent(tmp_path: Path) -> KeyReport:
    drafts, split = _make(tmp_path, ["9/1"])

    def both(d: dict[str, object]) -> None:
        d["identity"]["handle"] = "9/1"  # type: ignore[index]
        d["location"]["address"] = None  # type: ignore[index]

    for side in ("a", "b"):
        _write_form(drafts / side / "9_1.json", both)
    return load_key_reports(split, drafts, ["9/1"])[0]


def test_dropping_a_unit_both_drafts_lack_is_not_a_shared_error(tmp_path: Path) -> None:
    report = _agree_absent(tmp_path)
    assert next(d.status for d in report.comparison.diffs if d.key == "address") == "agree"
    state = CheckState()
    record_decision(state, report, "address", "drop")
    assert state.reports["9/1"].decisions["address"].draft_error == "none"
    record_decision(state, report, "outcome", "drop")  # a unit both drafts have
    assert state.reports["9/1"].decisions["outcome"].draft_error == "both"
    record_decision(
        state, report, "address", "edit", sj("Calle Nueva")
    )  # adding a value both missed
    assert state.reports["9/1"].decisions["address"].draft_error == "both"


# ---------------------------------------------------------------- keymerge / record helpers


def test_unit_payloads_lists_present_units_as_json() -> None:
    payloads = unit_payloads(rec())
    assert "municipality" in payloads and "structure:wall/roman" in payloads
    assert payloads["municipality"]["value"] == "Villanueva del Ejemplo"  # type: ignore[index]
    assert payloads["municipality"]["quote"] == "cita inventada"  # type: ignore[index]
    assert payloads["structure:wall/roman"]["quote"] == "cita inventada"  # type: ignore[index]
    assert payloads["structure:wall/roman"]["page"] == 4  # type: ignore[index]
    json.dumps(payloads)
    assert "technique:excavation" in payloads
    no_cause = unit_payloads(rec(_no_cause))
    assert "cause" not in no_cause


def test_validate_edit_unknown_key_is_an_assemble_error() -> None:
    with pytest.raises(AssembleError, match="nope"):
        validate_edit("nope:1", sj("x"))


def test_validate_edit_public() -> None:
    validate_edit("municipality", sj("x"))
    with pytest.raises(AssembleError, match="municipality"):
        validate_edit("municipality", {"value": 1})
    with pytest.raises(AssembleError, match="no longer matches"):
        validate_edit("structure:pit/roman", NEW_KILN.value)


def test_without_quotes_is_public() -> None:
    assert without_quotes({"a": [{"quote": "q", "b": 1}], "quote": "z"}) == {"a": [{"b": 1}]}


def test_state_file_is_git_ignored() -> None:
    result = subprocess.run(
        ["git", "check-ignore", "-q", "data/key-check/state.json"], cwd=ROOT, check=False
    )
    assert result.returncode == 0


def test_compare_import_is_the_shared_one(tmp_path: Path) -> None:
    report = _reports(tmp_path)[0]
    assert report.comparison.diffs == compare(report.a, report.b).diffs
    assert isinstance(report.a, ExcavationRecord)
    assert copy.deepcopy(report) == report
