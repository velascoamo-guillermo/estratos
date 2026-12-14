import copy
import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from estratos.cli import app
from estratos.keymerge import (
    SHARED_ERROR_THRESHOLD,
    AssembleError,
    Comparison,
    Decision,
    FieldDiff,
    assemble,
    compare,
    load_draft,
    public_key,
    shared_error_rate,
)
from estratos.record import ExcavationRecord

runner = CliRunner()
Q = "cita inventada"


def src(value: object, page: int = 3, quote: str = Q) -> dict[str, object]:
    return {"value": value, "page": page, "quote": quote}


def item(**fields: object) -> dict[str, object]:
    return {"page": 4, "quote": Q, **fields}


def base() -> dict[str, object]:
    return {
        "identity": {
            "handle": "9/1",
            "aaa_id": None,
            "handle_url": "https://example.invalid/9/1",
            "title": "Informe inventado",
            "authors": ["Autora Inventada"],
            "campaign_year": 2001,
            "issued_year": 2003,
        },
        "site_names": [src("Villa de Prueba")],
        "municipality": src("Villanueva del Ejemplo"),
        "fieldwork_years": item(start=2001, end=2001),
        "intervention_types": [item(value="excavation")],
        "modality": src("preventive"),
        "cause": src("Un sotano"),
        "outcome": src("positive"),
        "periods": [
            item(period="roman", evidence="occupation", date_from=50, date_to=200),
            item(period="islamic", evidence="finds_only"),
        ],
        "structures": [
            item(type="wall", period="roman", description="Muro"),
            item(type="pit", period="islamic", description="Foso"),
        ],
        "finds": [item(category="ceramics", period="roman", description="Cuencos")],
        "location": {
            "lat": None,
            "lon": None,
            "precision": "printed_coordinates",
            "printed_coordinates": src("37 30 N"),
            "address": src("Calle Inventada 1"),
        },
        "catalogue": {"iaph_id": None, "iaph_url": src("https://example.invalid/x")},
        "summary": "Resumen inventado.",
    }


def rec(mutate: object = None) -> ExcavationRecord:
    data = copy.deepcopy(base())
    if callable(mutate):
        mutate(data)
    return ExcavationRecord.model_validate(data)


def status_of(c: Comparison, key: str) -> str:
    return next(d.status for d in c.diffs if d.key == key)


def test_identical_records_all_agree() -> None:
    c = compare(rec(), rec())
    assert {d.status for d in c.diffs} == {"agree"}
    keys = [d.key for d in c.diffs]
    assert len(keys) == len(set(keys))
    assert "period:roman" in keys and "structure:wall/roman" in keys
    assert "find:ceramics/roman" in keys and "technique:excavation" in keys


def test_every_status() -> None:
    def a_side(d: dict[str, object]) -> None:
        d["municipality"] = src("Otro Lugar")
        d["intervention_types"] = [item(value="excavation"), item(value="survey")]

    def b_side(d: dict[str, object]) -> None:
        d["finds"] = [
            item(category="ceramics", period="roman", description="x"),
            item(category="metal", period="roman", description="y"),
        ]
        d["modality"] = None

    c = compare(rec(a_side), rec(b_side))
    assert status_of(c, "municipality") == "differ"
    assert status_of(c, "technique:survey") == "only_a"
    assert status_of(c, "find:metal/roman") == "only_b"
    assert status_of(c, "modality") == "only_a"
    assert status_of(c, "outcome") == "agree"
    diff = next(d for d in c.diffs if d.key == "technique:survey")
    assert diff.a is not None and diff.a.page == 4 and diff.a.quote == Q
    assert diff.b is None


def test_period_evidence_only_difference() -> None:
    def b_side(d: dict[str, object]) -> None:
        d["periods"] = [
            item(period="roman", evidence="finds_only", date_from=50, date_to=200),
            item(period="islamic", evidence="finds_only"),
        ]

    c = compare(rec(), rec(b_side))
    assert status_of(c, "period:roman") == "differ"
    assert status_of(c, "period:islamic") == "agree"


def test_period_date_only_difference() -> None:
    def b_side(d: dict[str, object]) -> None:
        d["periods"] = [
            item(period="roman", evidence="occupation", date_from=60, date_to=200),
            item(period="islamic", evidence="finds_only"),
        ]

    c = compare(rec(), rec(b_side))
    assert status_of(c, "period:roman") == "differ"


def test_single_value_ignores_page_and_quote() -> None:
    def b_side(d: dict[str, object]) -> None:
        d["municipality"] = src("Villanueva del Ejemplo", page=9, quote="otra cita")

    assert status_of(compare(rec(), rec(b_side)), "municipality") == "agree"


def test_free_text_never_a_disagreement() -> None:
    def b_side(d: dict[str, object]) -> None:
        d["summary"] = "Otro resumen."
        d["cause"] = src("Una causa distinta")
        d["structures"] = [
            item(type="wall", period="roman", description="Otra descripcion", count=2),
            item(type="pit", period="islamic", description="Foso"),
        ]
        d["location"]["address"] = src("Otra calle")  # type: ignore[index]

    c = compare(rec(), rec(b_side))
    assert {d.status for d in c.diffs} == {"agree"}


def test_absent_presence_fields() -> None:
    def a_side(d: dict[str, object]) -> None:
        d["cause"] = None
        d["catalogue"] = None

    c = compare(rec(a_side), rec())
    assert status_of(c, "cause") == "only_b"
    assert status_of(c, "catalogue_url") == "only_b"
    c2 = compare(rec(a_side), rec(a_side))
    assert status_of(c2, "cause") == "agree"


@pytest.mark.parametrize(
    ("b_name", "expected"),
    [
        ("VILLA DE PRUEBA", "agree"),
        ("Villá de Prueba.", "agree"),
        ("  villa,  de prueba ", "agree"),
        ("Villa Distinta", "differ"),
    ],
)
def test_site_name_matching(b_name: str, expected: str) -> None:
    def b_side(d: dict[str, object]) -> None:
        d["site_names"] = [src("Cortijo Aparte"), src(b_name)]

    c = compare(rec(), rec(b_side))
    # one name in common is enough
    assert status_of(c, "site_names") == expected


def test_assemble_agreed_takes_a_and_validates() -> None:
    a, b = rec(), rec()
    out = assemble(a, b, [])
    assert out == a


def test_assemble_refuses_undecided() -> None:
    def b_side(d: dict[str, object]) -> None:
        d["municipality"] = src("Otro")
        d["finds"] = []

    with pytest.raises(AssembleError) as exc:
        assemble(rec(), rec(b_side), [])
    assert "municipality" in str(exc.value) and "find:ceramics/roman" in str(exc.value)


def dec(key: str, choice: str, **kw: object) -> Decision:
    return Decision.model_validate({"key": key, "choice": choice, **kw})


def test_assemble_each_choice() -> None:
    def a_side(d: dict[str, object]) -> None:
        d["municipality"] = src("Lugar A")
        d["intervention_types"] = [item(value="excavation"), item(value="survey")]
        d["outcome"] = src("mixed")
        d["modality"] = src("urgent")

    def b_side(d: dict[str, object]) -> None:
        d["municipality"] = src("Lugar B")
        d["outcome"] = src("negative")
        d["modality"] = src("systematic")

    edited = src("Lugar Editado", quote="otra cita")
    out = assemble(
        rec(a_side),
        rec(b_side),
        [
            dec("municipality", "edited", edited=edited),
            dec("technique:survey", "drop"),
            dec("outcome", "b"),
            dec("modality", "a"),
        ],
    )
    assert out.municipality.value == "Lugar Editado"
    assert [t.value.value for t in out.intervention_types] == ["excavation"]
    assert out.outcome.value.value == "negative"
    assert out.modality is not None and out.modality.value.value == "urgent"


def test_assemble_choice_b_takes_only_b_item_and_a_omits() -> None:
    def b_side(d: dict[str, object]) -> None:
        d["finds"] = [
            item(category="ceramics", period="roman", description="x"),
            item(category="metal", period="roman", description="y"),
        ]

    out = assemble(rec(), rec(b_side), [dec("find:metal/roman", "b")])
    assert {f.category.value for f in out.finds} == {"ceramics", "metal"}
    out2 = assemble(rec(), rec(b_side), [dec("find:metal/roman", "a")])
    assert {f.category.value for f in out2.finds} == {"ceramics"}


def test_edited_requires_value_and_unknown_key_rejected() -> None:
    with pytest.raises(ValueError):
        dec("municipality", "edited")
    with pytest.raises(AssembleError, match="no.such"):
        assemble(rec(), rec(), [dec("no.such", "a")])


def test_dropping_a_period_still_used_raises_clear_error() -> None:
    def b_side(d: dict[str, object]) -> None:
        d["periods"] = [item(period="roman", evidence="occupation", date_from=50, date_to=200)]
        d["structures"] = [item(type="wall", period="roman", description="Muro")]

    # every unit is decided, so only the dropped-period check can raise
    with pytest.raises(AssembleError, match="is not kept but"):
        assemble(
            rec(),
            rec(b_side),
            [dec("period:islamic", "drop"), dec("structure:pit/islamic", "a")],
        )


def test_assemble_rejects_different_reports() -> None:
    def b_side(d: dict[str, object]) -> None:
        d["identity"]["handle"] = "9/9"  # type: ignore[index]

    with pytest.raises(AssembleError, match="different reports"):
        assemble(rec(), rec(b_side), [])


def test_compare_rejects_different_reports() -> None:
    def b_side(d: dict[str, object]) -> None:
        d["identity"]["handle"] = "9/9"  # type: ignore[index]

    with pytest.raises(ValueError, match="different reports"):
        compare(rec(), rec(b_side))


def test_two_decisions_for_one_unit_rejected() -> None:
    with pytest.raises(AssembleError, match="two decisions"):
        assemble(rec(), rec(), [dec("outcome", "a"), dec("outcome", "b")])


def test_edited_item_must_keep_its_unit_key() -> None:
    edited = item(period="islamic", evidence="occupation")
    with pytest.raises(AssembleError, match="no longer matches"):
        assemble(rec(), rec(), [dec("period:roman", "edited", edited=edited)])


def test_assemble_invalid_result_is_an_assemble_error() -> None:
    with pytest.raises(AssembleError):
        assemble(rec(), rec(), [dec("municipality", "drop")])


def test_assemble_location_and_catalogue_choices() -> None:
    def a_side(d: dict[str, object]) -> None:
        d["location"]["precision"] = "address"  # type: ignore[index]
        d["location"]["printed_coordinates"] = None  # type: ignore[index]
        d["catalogue"] = None

    def b_side(d: dict[str, object]) -> None:
        d["location"]["precision"] = "printed_coordinates"  # type: ignore[index]

    out = assemble(
        rec(a_side),
        rec(b_side),
        [
            dec("location.precision", "b"),
            dec("printed_coordinates", "b"),
            dec("catalogue_url", "b"),
        ],
    )
    assert out.location.precision.value == "printed_coordinates"
    assert out.catalogue is not None and out.catalogue.iaph_url is not None


def test_shared_error_arithmetic() -> None:
    def b_side(d: dict[str, object]) -> None:
        d["municipality"] = src("Otro")

    c = compare(rec(), rec(b_side))
    c = c.model_copy(update={"handle": "r1"})
    n_units = len(c.diffs)
    n_agreed = n_units - 1
    decisions = {
        "r1": [
            dec("outcome", "a", draft_error="both"),
            dec("period:roman", "a", draft_error="a"),
            dec("municipality", "a", draft_error="b"),
        ]
    }
    stats = shared_error_rate([c], decisions, {"r1"})
    assert stats.units == n_units
    assert stats.agreed == n_agreed
    assert stats.shared_errors == 1
    assert stats.rate == pytest.approx(1 / n_agreed)
    assert stats.trusted == (1 / n_agreed <= SHARED_ERROR_THRESHOLD)
    assert stats.by_group["single"].shared_errors == 1
    assert stats.by_group["periods"].shared_errors == 0
    assert set(stats.by_group) == {"single", "techniques", "periods", "structures", "finds"}


def test_shared_error_ignores_reports_not_checked_in_full() -> None:
    c = compare(rec(), rec()).model_copy(update={"handle": "r1"})
    decisions = {"r1": [dec("outcome", "a", draft_error="both")]}
    stats = shared_error_rate([c], decisions, set())
    assert stats.units == 0 and stats.agreed == 0 and stats.rate == 0.0
    assert stats.trusted is False


def test_fully_checked_report_without_decisions_counts() -> None:
    c = compare(rec(), rec()).model_copy(update={"handle": "r1"})
    stats = shared_error_rate([c], {}, {"r1"})
    assert stats.units == len(c.diffs) and stats.agreed == len(c.diffs)
    assert stats.shared_errors == 0 and stats.trusted is True


def test_shared_error_unknown_decision_key_rejected() -> None:
    c = compare(rec(), rec()).model_copy(update={"handle": "r1"})
    with pytest.raises(ValueError, match="no.such"):
        shared_error_rate([c], {"r1": [dec("no.such", "a", draft_error="both")]}, {"r1"})


def test_trusted_false_above_threshold() -> None:
    c = compare(rec(), rec()).model_copy(update={"handle": "r1"})
    ds = [dec(d.key, "a", draft_error="both") for d in c.diffs[:4]]
    ds += [dec(d.key, "a") for d in c.diffs[4:]]
    stats = shared_error_rate([c], {"r1": ds}, {"r1"})
    assert stats.rate > SHARED_ERROR_THRESHOLD and stats.trusted is False


def test_trusted_at_exactly_the_threshold() -> None:
    diffs = [
        FieldDiff(key=f"technique:k{i}", group="techniques", status="agree", a=None, b=None)
        for i in range(20)
    ]
    c = Comparison(handle="r1", diffs=diffs)
    stats = shared_error_rate([c], {"r1": [dec("technique:k0", "a", draft_error="both")]}, {"r1"})
    assert stats.rate == SHARED_ERROR_THRESHOLD and stats.trusted is True


def test_public_key_has_no_quote() -> None:
    key = public_key(rec())
    text = json.dumps(key)
    assert "quote" not in text and Q not in text
    assert key["summary"] == "Resumen inventado."


def _write_form(path: Path, mutate: object = None) -> None:
    path.write_text(rec(mutate).model_dump_json())


def test_load_draft_roundtrip(tmp_path: Path) -> None:
    p = tmp_path / "f.json"
    _write_form(p)
    assert load_draft(p) == rec()


def _setup(tmp_path: Path, handles: list[str]) -> tuple[Path, Path]:
    drafts = tmp_path / "drafts"
    for side in ("a", "b"):
        (drafts / side).mkdir(parents=True)
    for i, h in enumerate(handles):
        name = h.replace("/", "_") + ".json"

        def a_side(d: dict[str, object], i: int = i) -> None:
            d["municipality"] = src("Valor Secreto A")
            d["site_names"] = [src("Nombre Secreto")]

        def b_side(d: dict[str, object], i: int = i) -> None:
            d["municipality"] = src("Valor Secreto B" if i == 0 else "Valor Secreto A")
            d["site_names"] = [src("Nombre Secreto")]

        _write_form(drafts / "a" / name, a_side)
        _write_form(drafts / "b" / name, b_side)
    split = tmp_path / "split.json"
    split.write_text(json.dumps({"dev": handles[:1], "heldout": handles[1:]}))
    return drafts, split


def test_cli_prints_counts_only(tmp_path: Path) -> None:
    drafts, split = _setup(tmp_path, ["9/1", "9/2"])
    result = runner.invoke(app, ["key-compare", "--drafts", str(drafts), "--split", str(split)])
    assert result.exit_code == 0, result.output
    for secret in ("Secreto", "Villa", Q, "Villanueva", "Sotano"):
        assert secret not in result.output
    assert "9/1" in result.output and "9/2" in result.output
    assert "%" in result.output


def test_cli_fails_on_missing_form(tmp_path: Path) -> None:
    drafts, split = _setup(tmp_path, ["9/1", "9/2"])
    (drafts / "b" / "9_2.json").unlink()
    result = runner.invoke(app, ["key-compare", "--drafts", str(drafts), "--split", str(split)])
    assert result.exit_code == 1
    assert "9/2" in result.output


def test_cli_fails_on_invalid_form_without_leaking(tmp_path: Path) -> None:
    drafts, split = _setup(tmp_path, ["9/1"])
    (drafts / "a" / "9_1.json").write_text(json.dumps({"municipality": "Valor Secreto"}))
    result = runner.invoke(app, ["key-compare", "--drafts", str(drafts), "--split", str(split)])
    assert result.exit_code == 1
    assert "Secreto" not in result.output


def test_save_key_writes_public_json(tmp_path: Path) -> None:
    from estratos.keymerge import save_key

    out = tmp_path / "k" / "key.json"
    save_key(out, {"9/1": public_key(rec())})
    text = out.read_text()
    assert "quote" not in text and json.loads(text)["9/1"]["identity"]["handle"] == "9/1"


def test_technique_agrees_whatever_the_page_or_quote() -> None:
    def b_side(d: dict[str, object]) -> None:
        d["intervention_types"] = [
            {"value": "excavation", "page": 9, "quote": "otra cita distinta"}
        ]

    assert status_of(compare(rec(), rec(b_side)), "technique:excavation") == "agree"


def test_cli_fails_when_drafts_are_of_different_reports(tmp_path: Path) -> None:
    drafts, split = _setup(tmp_path, ["9/1"])

    def other(d: dict[str, object]) -> None:
        d["identity"]["handle"] = "9/9"  # type: ignore[index]

    _write_form(drafts / "b" / "9_1.json", other)
    result = runner.invoke(app, ["key-compare", "--drafts", str(drafts), "--split", str(split)])
    assert result.exit_code == 1
    assert "different reports" in result.output and "Traceback" not in result.output


def test_cli_missing_split_file(tmp_path: Path) -> None:
    result = runner.invoke(
        app, ["key-compare", "--drafts", str(tmp_path), "--split", str(tmp_path / "none.json")]
    )
    assert result.exit_code == 1
    assert "split" in result.output
    assert isinstance(result.exception, SystemExit)


def test_cli_split_without_heldout(tmp_path: Path) -> None:
    split = tmp_path / "split.json"
    split.write_text(json.dumps({"dev": ["9/1"]}))
    result = runner.invoke(app, ["key-compare", "--drafts", str(tmp_path), "--split", str(split)])
    assert result.exit_code == 1
    assert "heldout" in result.output
    assert isinstance(result.exception, SystemExit)


def test_shared_error_unknown_checked_handle_rejected() -> None:
    c = compare(rec(), rec()).model_copy(update={"handle": "r1"})
    with pytest.raises(ValueError, match="r1x"):
        shared_error_rate([c], {}, {"r1", "r1x"})


def test_shared_error_decisions_for_unknown_handle_rejected() -> None:
    c = compare(rec(), rec()).model_copy(update={"handle": "r1"})
    with pytest.raises(ValueError, match="r2"):
        shared_error_rate([c], {"r2": [dec("outcome", "a", draft_error="both")]}, {"r1"})


@pytest.mark.parametrize("bad", [{"dev": "9/1", "heldout": []}, {"dev": [], "heldout": "9/2"}])
def test_cli_split_value_must_be_a_list(tmp_path: Path, bad: dict[str, object]) -> None:
    drafts, _ = _setup(tmp_path, ["9/1"])
    split = tmp_path / "bad-split.json"
    split.write_text(json.dumps(bad))
    result = runner.invoke(app, ["key-compare", "--drafts", str(drafts), "--split", str(split)])
    assert result.exit_code == 1
    assert "split" in result.output and "lists" in result.output
    assert isinstance(result.exception, SystemExit)


def test_cli_split_list_of_non_strings_rejected(tmp_path: Path) -> None:
    drafts, _ = _setup(tmp_path, ["9/1"])
    split = tmp_path / "bad-split.json"
    split.write_text(json.dumps({"dev": [1], "heldout": []}))
    result = runner.invoke(app, ["key-compare", "--drafts", str(drafts), "--split", str(split)])
    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit)


def test_cli_unrelated_value_error_is_not_reported_as_different_reports(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    drafts, split = _setup(tmp_path, ["9/1"])

    def boom(a: object, b: object) -> object:
        raise ValueError("unrelated")

    monkeypatch.setattr("estratos.cli.compare", boom)
    result = runner.invoke(app, ["key-compare", "--drafts", str(drafts), "--split", str(split)])
    assert "different reports" not in result.output
    assert isinstance(result.exception, ValueError)
    assert not isinstance(result.exception, SystemExit)
