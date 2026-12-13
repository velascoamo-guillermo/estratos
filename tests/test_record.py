import json
from enum import StrEnum
from pathlib import Path

import pytest
from pydantic import ValidationError

from estratos.record import (
    LABELS,
    ExcavationRecord,
    FindCategory,
    InterventionType,
    LocationPrecision,
    Modality,
    Outcome,
    Period,
    PeriodEvidence,
    StructureType,
    label_for,
    record_json_schema,
)

QUOTE = "cita inventada del informe"
DOC_PATH = Path(__file__).parent.parent / "docs" / "record-form.md"
SCHEMA_PATH = Path(__file__).parent.parent / "schemas" / "record.schema.json"


def sourced(value: object, page: int = 3, quote: str = "texto inventado") -> dict[str, object]:
    return {"value": value, "page": page, "quote": quote}


def make_record(**overrides: object) -> dict[str, object]:
    data: dict[str, object] = {
        "identity": {
            "handle": "20.500.11947/0",
            "aaa_id": None,
            "handle_url": "https://example.invalid/handle/20.500.11947/0",
            "title": "Informe inventado",
            "authors": ["Autora Inventada"],
            "campaign_year": 2001,
            "issued_year": 2003,
        },
        "site_names": [sourced("Villa de Prueba")],
        "municipality": sourced("Villanueva del Ejemplo"),
        "intervention_types": [sourced("excavation")],
        "modality": sourced("preventive"),
        "cause": sourced("Construccion de un sotano"),
        "outcome": sourced("positive"),
        "periods": [
            {
                "period": "roman",
                "date_from": 50,
                "date_to": 200,
                "dates_text": "siglos I-II d.C.",
                "evidence": "occupation",
                "page": 4,
                "quote": QUOTE,
            }
        ],
        "structures": [
            {
                "type": "wall",
                "period": "roman",
                "description": "Muro de sillares",
                "page": 4,
                "quote": QUOTE,
            }
        ],
        "finds": [
            {
                "category": "ceramics",
                "period": "roman",
                "description": "Ceramica comun",
                "page": 5,
                "quote": QUOTE,
            }
        ],
        "location": {
            "lat": 37.5,
            "lon": -4.5,
            "precision": "printed_coordinates",
            "printed_coordinates": sourced("37 30 N 4 30 W"),
            "address": None,
        },
        "catalogue": None,
        "summary": "Excavacion de un solar. Se documento un muro romano.",
    }
    data.update(overrides)
    return data


def test_valid_record_parses() -> None:
    record = ExcavationRecord.model_validate(make_record())
    assert record.site_names[0].value == "Villa de Prueba"
    assert [i.value for i in record.intervention_types] == [InterventionType.EXCAVATION]
    assert record.periods[0].period is Period.ROMAN


def test_page_must_be_at_least_one() -> None:
    with pytest.raises(ValidationError):
        ExcavationRecord.model_validate(make_record(municipality=sourced("X", page=0)))


def test_page_must_be_at_least_one_on_list_items() -> None:
    data = make_record()
    finds = data["finds"]
    assert isinstance(finds, list)
    finds[0]["page"] = 0
    with pytest.raises(ValidationError):
        ExcavationRecord.model_validate(data)


def test_quote_is_required_and_kept_in_the_record() -> None:
    record = ExcavationRecord.model_validate(make_record())
    assert record.municipality.quote == "texto inventado"
    assert '"quote"' in json.dumps(record.model_dump(mode="json"))


def test_quote_is_required_everywhere() -> None:
    data = make_record()
    del data["municipality"]["quote"]  # type: ignore[index]
    with pytest.raises(ValidationError):
        ExcavationRecord.model_validate(data)
    periods = [{"period": "roman", "evidence": "occupation", "page": 2}]
    with pytest.raises(ValidationError):
        ExcavationRecord.model_validate(make_record(periods=periods))


@pytest.mark.parametrize("quote", ["", "ab", "  ab   ", "a  "])
def test_quote_needs_three_characters_after_stripping(quote: str) -> None:
    with pytest.raises(ValidationError):
        ExcavationRecord.model_validate(make_record(municipality=sourced("X", quote=quote)))


def test_quote_of_exactly_three_characters_is_accepted() -> None:
    ExcavationRecord.model_validate(make_record(municipality=sourced("X", quote="  123 ")))


def test_json_schema_requires_quote() -> None:
    schema = json.loads(record_json_schema())
    for name in ("Sourced_str_", "PeriodEntry", "Structure", "Find"):
        definition = schema["$defs"][name]
        assert "quote" in definition["properties"], name
        assert "quote" in definition["required"], name


def test_to_public_has_no_quote_anywhere() -> None:
    data = make_record(
        location={
            "precision": "address",
            "address": sourced("Calle Inventada 1", quote="direccion inventada impresa"),
        }
    )
    public = ExcavationRecord.model_validate(data).to_public()
    dumped = json.dumps(public)
    assert "quote" not in dumped
    assert "texto inventado" not in dumped
    assert QUOTE not in dumped
    assert "direccion inventada impresa" not in dumped
    assert public["municipality"] == {"value": "Villanueva del Ejemplo", "page": 3}


def test_period_dates_must_be_ordered() -> None:
    periods = [
        {
            "period": "roman",
            "evidence": "occupation",
            "date_from": 200,
            "date_to": 50,
            "page": 4,
            "quote": QUOTE,
        }
    ]
    with pytest.raises(ValidationError, match="date_from"):
        ExcavationRecord.model_validate(make_record(periods=periods))


def test_period_dates_may_be_before_common_era_and_partial() -> None:
    periods = [
        {
            "period": "protohistoric",
            "evidence": "occupation",
            "date_from": -1500,
            "page": 2,
            "quote": QUOTE,
        },
        {"period": "islamic", "evidence": "occupation", "page": 2, "quote": QUOTE},
    ]
    record = ExcavationRecord.model_validate(make_record(periods=periods, structures=[], finds=[]))
    assert record.periods[0].date_to is None


def test_a_period_is_listed_once() -> None:
    periods = [
        {"period": "roman", "evidence": "occupation", "page": 2, "quote": QUOTE},
        {"period": "roman", "evidence": "occupation", "page": 3, "quote": QUOTE},
    ]
    with pytest.raises(ValidationError, match="once"):
        ExcavationRecord.model_validate(make_record(periods=periods))


@pytest.mark.parametrize(("lat", "lon"), [(91.0, 0.0), (-91.0, 0.0), (0.0, 181.0), (0.0, -181.0)])
def test_coordinates_must_be_in_range(lat: float, lon: float) -> None:
    location = {"lat": lat, "lon": lon, "precision": "site_named"}
    with pytest.raises(ValidationError):
        ExcavationRecord.model_validate(make_record(location=location))


def test_lat_and_lon_come_together() -> None:
    location = {"lat": 37.5, "precision": "municipality"}
    with pytest.raises(ValidationError, match="together"):
        ExcavationRecord.model_validate(make_record(location=location))


def test_printed_coordinates_precision_needs_the_printed_text() -> None:
    location = {"lat": 37.5, "lon": -4.5, "precision": "printed_coordinates"}
    with pytest.raises(ValidationError, match="printed"):
        ExcavationRecord.model_validate(make_record(location=location))


def test_address_precision_needs_an_address() -> None:
    location = {"precision": "address"}
    with pytest.raises(ValidationError, match="address"):
        ExcavationRecord.model_validate(make_record(location=location))


def test_municipality_precision_needs_no_coordinates() -> None:
    record = ExcavationRecord.model_validate(make_record(location={"precision": "municipality"}))
    assert record.location.precision is LocationPrecision.MUNICIPALITY
    assert record.location.lat is None


def test_at_least_one_site_name() -> None:
    with pytest.raises(ValidationError):
        ExcavationRecord.model_validate(make_record(site_names=[]))


def test_a_survey_may_list_many_sites() -> None:
    sites = [sourced(f"Sitio {i}", page=3 + i) for i in range(5)]
    record = ExcavationRecord.model_validate(
        make_record(site_names=sites, location={"precision": "municipality"})
    )
    assert len(record.site_names) == 5


def test_summary_length_is_capped() -> None:
    with pytest.raises(ValidationError):
        ExcavationRecord.model_validate(make_record(summary="x" * 601))
    ExcavationRecord.model_validate(make_record(summary="x" * 600))


def test_summary_is_not_empty() -> None:
    with pytest.raises(ValidationError):
        ExcavationRecord.model_validate(make_record(summary=""))


def test_negative_outcome_may_have_empty_lists() -> None:
    record = ExcavationRecord.model_validate(
        make_record(outcome=sourced("negative"), periods=[], structures=[], finds=[])
    )
    assert record.outcome.value is Outcome.NEGATIVE


def test_negative_outcome_may_list_recent_remains() -> None:
    record = ExcavationRecord.model_validate(make_record(outcome=sourced("negative")))
    assert record.structures and record.finds and record.periods


def test_unknown_enum_value_is_rejected() -> None:
    with pytest.raises(ValidationError):
        ExcavationRecord.model_validate(make_record(intervention_types=[sourced("dig")]))


def test_catalogue_link_needs_an_id_or_a_printed_url() -> None:
    with pytest.raises(ValidationError, match="catalogue"):
        ExcavationRecord.model_validate(make_record(catalogue={}))
    record = ExcavationRecord.model_validate(make_record(catalogue={"iaph_id": "20157"}))
    assert record.catalogue is not None


ALL_ENUMS: list[type[StrEnum]] = [
    Period,
    PeriodEvidence,
    InterventionType,
    Modality,
    Outcome,
    FindCategory,
    StructureType,
    LocationPrecision,
]


@pytest.mark.parametrize("enum", ALL_ENUMS)
def test_every_list_value_has_both_labels(enum: type[StrEnum]) -> None:
    assert set(LABELS[enum]) == {member.value for member in enum}
    for member in enum:
        label = label_for(member)
        assert label.es.strip()
        assert label.en.strip()


def test_other_members_keep_their_own_labels() -> None:
    assert label_for(FindCategory.OTHER).es == "Otros"
    assert label_for(StructureType.OTHER).es == "Otra"


def test_enum_values_are_stable_ascii_identifiers() -> None:
    for enum in ALL_ENUMS:
        for member in enum:
            assert member.value.isascii()
            assert member.value == member.value.lower()


def test_fixed_lists_keep_values_until_the_answer_key_exists() -> None:
    assert {"kiln", "defence", "production", "mining"} <= {m.value for m in StructureType}
    assert "botanical" in {m.value for m in FindCategory}
    assert "not_stated" in {m.value for m in Outcome}


def test_new_list_values_exist() -> None:
    assert Outcome("mixed") is Outcome.MIXED
    assert Period("medieval_unspecified") is Period.MEDIEVAL_UNSPECIFIED
    assert Modality("one_off") is Modality.ONE_OFF
    for value in ("conservation", "rock_art_study", "materials_study"):
        assert InterventionType(value)
    assert StructureType("hearth") is StructureType.HEARTH
    assert StructureType("floor")


def test_every_fixed_list_has_an_escape_value() -> None:
    assert InterventionType.OTHER and Modality.OTHER
    assert StructureType.OTHER and FindCategory.OTHER
    assert Period.UNDETERMINED and Outcome.NOT_STATED


def _item(kind: str, value: str, period: str, **extra: object) -> dict[str, object]:
    return {
        kind: value,
        "period": period,
        "description": "Descripcion inventada",
        "page": 4,
        "quote": QUOTE,
        **extra,
    }


def test_two_structures_cannot_share_type_and_period() -> None:
    structures = [_item("type", "wall", "roman"), _item("type", "wall", "roman")]
    with pytest.raises(ValidationError, match="structure"):
        ExcavationRecord.model_validate(make_record(structures=structures))


def test_structures_of_same_type_in_different_periods_are_fine() -> None:
    periods = [
        {"period": "roman", "evidence": "occupation", "page": 4, "quote": QUOTE},
        {"period": "islamic", "evidence": "occupation", "page": 4, "quote": QUOTE},
    ]
    structures = [_item("type", "wall", "roman"), _item("type", "wall", "islamic")]
    record = ExcavationRecord.model_validate(make_record(periods=periods, structures=structures))
    assert len(record.structures) == 2


def test_two_finds_cannot_share_category_and_period() -> None:
    finds = [_item("category", "coins", "roman"), _item("category", "coins", "roman")]
    with pytest.raises(ValidationError, match="find"):
        ExcavationRecord.model_validate(make_record(finds=finds))


def test_structure_period_must_be_listed_in_periods() -> None:
    structures = [_item("type", "wall", "islamic")]
    with pytest.raises(ValidationError, match="periods"):
        ExcavationRecord.model_validate(make_record(structures=structures))


def test_find_period_must_be_listed_in_periods() -> None:
    finds = [_item("category", "coins", "modern")]
    with pytest.raises(ValidationError, match="periods"):
        ExcavationRecord.model_validate(make_record(finds=finds))


def test_structure_count_is_optional_and_at_least_one() -> None:
    ok = [_item("type", "burial", "roman", count=12)]
    record = ExcavationRecord.model_validate(make_record(structures=ok))
    assert record.structures[0].count == 12
    assert ExcavationRecord.model_validate(make_record()).structures[0].count is None
    for bad in (0, -3):
        with pytest.raises(ValidationError):
            ExcavationRecord.model_validate(
                make_record(structures=[_item("type", "burial", "roman", count=bad)])
            )


def test_committed_json_schema_is_up_to_date() -> None:
    assert SCHEMA_PATH.read_text(encoding="utf-8") == record_json_schema()


def test_techniques_are_cited_one_by_one_and_may_combine() -> None:
    record = ExcavationRecord.model_validate(
        make_record(
            intervention_types=[
                sourced("survey", page=2, quote="prospeccion"),
                sourced("excavation", page=5, quote="excavacion"),
            ]
        )
    )
    assert [i.value for i in record.intervention_types] == [
        InterventionType.SURVEY,
        InterventionType.EXCAVATION,
    ]
    assert record.intervention_types[1].page == 5


def test_techniques_cannot_be_empty() -> None:
    with pytest.raises(ValidationError):
        ExcavationRecord.model_validate(make_record(intervention_types=[]))


def test_techniques_cannot_repeat() -> None:
    with pytest.raises(ValidationError, match="duplicate"):
        ExcavationRecord.model_validate(
            make_record(intervention_types=[sourced("survey"), sourced("survey", page=4)])
        )


def test_technique_items_need_a_quote() -> None:
    with pytest.raises(ValidationError):
        ExcavationRecord.model_validate(
            make_record(intervention_types=[{"value": "survey", "page": 2}])
        )


def test_building_analysis_technique_exists() -> None:
    assert InterventionType("building_analysis") is InterventionType.BUILDING_ANALYSIS


def test_modality_stays_a_single_value() -> None:
    with pytest.raises(ValidationError):
        ExcavationRecord.model_validate(make_record(modality=sourced(["urgent"])))


@pytest.mark.parametrize("enum", ALL_ENUMS)
def test_form_doc_lists_every_fixed_list_value(enum: type[StrEnum]) -> None:
    doc = DOC_PATH.read_text(encoding="utf-8")
    for member in enum:
        assert f"`{member.value}`" in doc, member


def test_form_doc_has_coding_rules_and_final_counts() -> None:
    doc = DOC_PATH.read_text(encoding="utf-8")
    assert "## Coding rules" in doc
    assert "intervention_types" in doc
    assert "`intervention_type`" not in doc
    assert "not yet valid" not in doc
    assert "counts pending" not in doc
    assert "recomputed from the 10 final forms" in doc
    assert "has not yet been checked by a person" in doc


def test_period_evidence_is_required_and_fixed() -> None:
    record = ExcavationRecord.model_validate(make_record())
    assert record.periods[0].evidence is PeriodEvidence.OCCUPATION
    assert PeriodEvidence("finds_only") is PeriodEvidence.FINDS_ONLY
    for bad in (None, "surface"):
        entry: dict[str, object] = {"period": "roman", "page": 2, "quote": QUOTE, "evidence": bad}
        with pytest.raises(ValidationError):
            ExcavationRecord.model_validate(make_record(periods=[entry], structures=[], finds=[]))
    missing: dict[str, object] = {"period": "roman", "page": 2, "quote": QUOTE}
    with pytest.raises(ValidationError):
        ExcavationRecord.model_validate(make_record(periods=[missing], structures=[], finds=[]))


def test_structure_individuals_is_optional_and_at_least_one() -> None:
    ok = [_item("type", "burial", "roman", count=3, individuals=5)]
    record = ExcavationRecord.model_validate(make_record(structures=ok))
    assert record.structures[0].individuals == 5
    assert ExcavationRecord.model_validate(make_record()).structures[0].individuals is None
    with pytest.raises(ValidationError):
        ExcavationRecord.model_validate(
            make_record(structures=[_item("type", "burial", "roman", individuals=0)])
        )


def _years(start: int, end: int) -> dict[str, object]:
    return {"start": start, "end": end, "page": 2, "quote": "campana de 1998"}


def test_fieldwork_years_are_optional_cited_and_ordered() -> None:
    assert ExcavationRecord.model_validate(make_record()).fieldwork_years is None
    record = ExcavationRecord.model_validate(make_record(fieldwork_years=_years(1998, 1999)))
    assert record.fieldwork_years is not None
    assert (record.fieldwork_years.start, record.fieldwork_years.end) == (1998, 1999)
    assert record.fieldwork_years.page == 2
    ExcavationRecord.model_validate(make_record(fieldwork_years=_years(1900, 2100)))
    for start, end in ((1999, 1998), (1899, 1900), (2000, 2101)):
        with pytest.raises(ValidationError):
            ExcavationRecord.model_validate(make_record(fieldwork_years=_years(start, end)))
    no_quote = {"start": 1998, "end": 1998, "page": 2}
    with pytest.raises(ValidationError):
        ExcavationRecord.model_validate(make_record(fieldwork_years=no_quote))


def test_to_public_drops_quotes_from_techniques_and_fieldwork_years() -> None:
    public = ExcavationRecord.model_validate(
        make_record(fieldwork_years=_years(1998, 1998))
    ).to_public()
    assert "quote" not in json.dumps(public)
    assert public["fieldwork_years"] == {"start": 1998, "end": 1998, "page": 2}


def test_form_doc_covers_the_new_rules() -> None:
    doc = DOC_PATH.read_text(encoding="utf-8")
    assert "## Deliberately not captured" in doc
    assert "fieldwork_years" in doc
    assert "evidence" in doc
    assert "at least 3 characters" in doc
    assert "at least 10" not in doc
    assert "Pending analyses" in doc


def test_only_the_defence_label_mentions_defence() -> None:
    for member in StructureType:
        if member is StructureType.DEFENCE:
            continue
        label = label_for(member)
        assert "defen" not in label.es.lower()
        assert "defen" not in label.en.lower()


def test_conservation_label_does_not_mention_cleaning() -> None:
    label = label_for(InterventionType.CONSERVATION)
    assert "limpieza" not in label.es.lower()
    assert "cleaning" not in label.en.lower()
    assert "consolid" in label.es.lower()
    assert "restor" in label.en.lower()
