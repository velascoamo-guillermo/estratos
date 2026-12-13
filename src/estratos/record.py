"""The excavation record: the fixed form shared by extraction, the answer key and scoring."""

import json
from enum import StrEnum
from typing import Annotated, NamedTuple, cast

from pydantic import BaseModel, Field, JsonValue, StringConstraints, model_validator

SUMMARY_MAX_CHARS = 600
QUOTE_MIN_CHARS = 3


class Label(NamedTuple):
    es: str
    en: str


class Period(StrEnum):
    PREHISTORIC = "prehistoric"
    PROTOHISTORIC = "protohistoric"
    ROMAN = "roman"
    LATE_ANTIQUE = "late_antique"
    ISLAMIC = "islamic"
    MEDIEVAL_CHRISTIAN = "medieval_christian"
    MEDIEVAL_UNSPECIFIED = "medieval_unspecified"
    MODERN = "modern"
    CONTEMPORARY = "contemporary"
    UNDETERMINED = "undetermined"


class PeriodEvidence(StrEnum):
    OCCUPATION = "occupation"
    FINDS_ONLY = "finds_only"


class InterventionType(StrEnum):
    EXCAVATION = "excavation"
    SURVEY = "survey"
    MONITORING = "monitoring"
    BUILDING_ANALYSIS = "building_analysis"
    CONSERVATION = "conservation"
    ROCK_ART_STUDY = "rock_art_study"
    MATERIALS_STUDY = "materials_study"
    OTHER = "other"


class Modality(StrEnum):
    PREVENTIVE = "preventive"
    URGENT = "urgent"
    SYSTEMATIC = "systematic"
    ONE_OFF = "one_off"
    OTHER = "other"


class Outcome(StrEnum):
    POSITIVE = "positive"
    NEGATIVE = "negative"
    MIXED = "mixed"
    NOT_STATED = "not_stated"


class FindCategory(StrEnum):
    CERAMICS = "ceramics"
    COINS = "coins"
    INSCRIPTIONS = "inscriptions"
    HUMAN_REMAINS = "human_remains"
    LITHICS = "lithics"
    METAL = "metal"
    GLASS = "glass"
    FAUNA = "fauna"
    BOTANICAL = "botanical"
    ARCHITECTURAL = "architectural"
    OTHER = "other"


class StructureType(StrEnum):
    WALL = "wall"
    FLOOR = "floor"
    HEARTH = "hearth"
    BURIAL = "burial"
    WELL_OR_CISTERN = "well_or_cistern"
    PIT = "pit"
    ROAD = "road"
    WATER_WORKS = "water_works"
    DWELLING = "dwelling"
    RELIGIOUS = "religious"
    BRIDGE = "bridge"
    KILN = "kiln"
    DEFENCE = "defence"
    PRODUCTION = "production"
    MINING = "mining"
    OTHER = "other"


class LocationPrecision(StrEnum):
    PRINTED_COORDINATES = "printed_coordinates"
    ADDRESS = "address"
    SITE_NAMED = "site_named"
    MUNICIPALITY = "municipality"


LABELS: dict[type[StrEnum], dict[str, Label]] = {
    Period: {
        Period.PREHISTORIC.value: Label("Prehistoria", "Prehistoric"),
        Period.PROTOHISTORIC.value: Label("Protohistoria / Ibérico", "Protohistoric / Iberian"),
        Period.ROMAN.value: Label("Romano", "Roman"),
        Period.LATE_ANTIQUE.value: Label("Antigüedad tardía", "Late Antique"),
        Period.ISLAMIC.value: Label("Islámico", "Islamic"),
        Period.MEDIEVAL_CHRISTIAN.value: Label("Medieval cristiano", "Medieval Christian"),
        Period.MEDIEVAL_UNSPECIFIED.value: Label(
            "Medieval sin especificar", "Medieval, unspecified"
        ),
        Period.MODERN.value: Label("Moderno", "Modern"),
        Period.CONTEMPORARY.value: Label("Contemporáneo", "Contemporary"),
        Period.UNDETERMINED.value: Label("Indeterminado", "Undetermined"),
    },
    InterventionType: {
        InterventionType.EXCAVATION.value: Label(
            "Excavación (incluye sondeos)", "Excavation (incl. test pits)"
        ),
        InterventionType.SURVEY.value: Label("Prospección", "Survey"),
        InterventionType.MONITORING.value: Label(
            "Control de movimiento de tierras", "Earthworks monitoring"
        ),
        InterventionType.BUILDING_ANALYSIS.value: Label(
            "Análisis de estructuras en pie", "Analysis of standing structures"
        ),
        InterventionType.CONSERVATION.value: Label(
            "Conservación (consolidación, limpieza o restauración)",
            "Conservation (consolidation, cleaning or restoration)",
        ),
        InterventionType.ROCK_ART_STUDY.value: Label("Estudio de arte rupestre", "Rock art study"),
        InterventionType.MATERIALS_STUDY.value: Label("Estudio de materiales", "Materials study"),
        InterventionType.OTHER.value: Label("Otra", "Other"),
    },
    Modality: {
        Modality.PREVENTIVE.value: Label("Preventiva", "Preventive"),
        Modality.URGENT.value: Label("De urgencia", "Urgent"),
        Modality.SYSTEMATIC.value: Label("Sistemática / de investigación", "Systematic / research"),
        Modality.ONE_OFF.value: Label("Actividad puntual", "One-off activity"),
        Modality.OTHER.value: Label("Otra", "Other"),
    },
    Outcome: {
        Outcome.POSITIVE.value: Label("Positivo", "Positive"),
        Outcome.NEGATIVE.value: Label("Negativo (sin restos)", "Negative (no remains)"),
        Outcome.MIXED.value: Label("Mixto (positivo y negativo)", "Mixed (positive and negative)"),
        Outcome.NOT_STATED.value: Label("No indicado", "Not stated"),
    },
    FindCategory: {
        FindCategory.CERAMICS.value: Label("Cerámica", "Ceramics"),
        FindCategory.COINS.value: Label("Monedas", "Coins"),
        FindCategory.INSCRIPTIONS.value: Label("Inscripciones", "Inscriptions"),
        FindCategory.HUMAN_REMAINS.value: Label("Restos humanos", "Human remains"),
        FindCategory.LITHICS.value: Label("Industria lítica", "Lithics"),
        FindCategory.METAL.value: Label("Metal", "Metal"),
        FindCategory.GLASS.value: Label("Vidrio", "Glass"),
        FindCategory.FAUNA.value: Label("Fauna", "Fauna"),
        FindCategory.ARCHITECTURAL.value: Label(
            "Elementos constructivos y decorativos", "Architectural elements"
        ),
        FindCategory.OTHER.value: Label("Otros", "Other"),
        FindCategory.BOTANICAL.value: Label(
            "Restos botánicos (semillas, cereal carbonizado, madera)",
            "Botanical remains (seeds, charred cereal, wood)",
        ),
    },
    StructureType: {
        StructureType.WALL.value: Label(
            "Muro, cimentación o defensa", "Wall, foundation or defence"
        ),
        StructureType.FLOOR.value: Label("Pavimento o mosaico", "Floor or mosaic"),
        StructureType.HEARTH.value: Label("Hogar", "Hearth"),
        StructureType.BURIAL.value: Label("Enterramiento", "Burial"),
        StructureType.WELL_OR_CISTERN.value: Label("Pozo, aljibe o cisterna", "Well or cistern"),
        StructureType.PIT.value: Label("Fosa, silo o basurero", "Pit, silo or refuse pit"),
        StructureType.ROAD.value: Label("Calle o calzada", "Street or road"),
        StructureType.WATER_WORKS.value: Label("Canalización o acueducto", "Channel or aqueduct"),
        StructureType.DWELLING.value: Label("Vivienda", "Dwelling"),
        StructureType.RELIGIOUS.value: Label("Edificio religioso", "Religious building"),
        StructureType.BRIDGE.value: Label("Puente", "Bridge"),
        StructureType.OTHER.value: Label("Otra", "Other"),
        StructureType.KILN.value: Label("Horno", "Kiln"),
        StructureType.DEFENCE.value: Label("Defensa", "Defence"),
        StructureType.PRODUCTION.value: Label(
            "Instalación productiva (no horno)", "Production installation (not a kiln)"
        ),
        StructureType.MINING.value: Label("Minería", "Mining"),
    },
    PeriodEvidence: {
        PeriodEvidence.OCCUPATION.value: Label("Ocupación", "Occupation"),
        PeriodEvidence.FINDS_ONLY.value: Label("Solo materiales", "Finds only"),
    },
    LocationPrecision: {
        LocationPrecision.PRINTED_COORDINATES.value: Label(
            "Coordenadas impresas", "Printed coordinates"
        ),
        LocationPrecision.ADDRESS.value: Label("Dirección", "Address"),
        LocationPrecision.SITE_NAMED.value: Label("Yacimiento nombrado", "Named site"),
        LocationPrecision.MUNICIPALITY.value: Label("Municipio", "Municipality"),
    },
}


def label_for(member: StrEnum) -> Label:
    return LABELS[type(member)][member.value]


class Cited(BaseModel):
    """A fact with its source: the 1-based page in the PDF's own order.

    `quote` is the supporting text (at least 3 characters once stripped). It is kept
    in the stored record for checking; `ExcavationRecord.to_public()` is the only
    place quotes are removed.
    """

    page: int = Field(ge=1)
    quote: Annotated[str, StringConstraints(strip_whitespace=True, min_length=QUOTE_MIN_CHARS)]


class Sourced[T](Cited):
    value: T


class FieldworkYears(Cited):
    """The years the report prints for the fieldwork (not the repository's campaign year)."""

    start: int = Field(ge=1900, le=2100)
    end: int = Field(ge=1900, le=2100)

    @model_validator(mode="after")
    def _ordered(self) -> "FieldworkYears":
        if self.start > self.end:
            raise ValueError("start must not be after end")
        return self


class Identity(BaseModel):
    handle: str
    aaa_id: str | None
    handle_url: str
    title: str
    authors: list[str]
    campaign_year: int | None
    issued_year: int | None


class PeriodEntry(Cited):
    period: Period
    evidence: PeriodEvidence
    date_from: int | None = None
    date_to: int | None = None
    dates_text: str | None = None

    @model_validator(mode="after")
    def _dates_in_order(self) -> "PeriodEntry":
        if (
            self.date_from is not None
            and self.date_to is not None
            and self.date_from > self.date_to
        ):
            raise ValueError("date_from must not be after date_to")
        return self


class Structure(Cited):
    type: StructureType
    period: Period
    description: str
    count: int | None = Field(default=None, ge=1)
    individuals: int | None = Field(default=None, ge=1)


class Find(Cited):
    category: FindCategory
    period: Period
    description: str


class Location(BaseModel):
    lat: float | None = Field(default=None, ge=-90, le=90)
    lon: float | None = Field(default=None, ge=-180, le=180)
    precision: LocationPrecision
    printed_coordinates: Sourced[str] | None = None
    address: Sourced[str] | None = None

    @model_validator(mode="after")
    def _consistent(self) -> "Location":
        if (self.lat is None) != (self.lon is None):
            raise ValueError("lat and lon must be given together")
        if (
            self.precision is LocationPrecision.PRINTED_COORDINATES
            and self.printed_coordinates is None
        ):
            raise ValueError("printed_coordinates precision needs the printed coordinate text")
        if self.precision is LocationPrecision.ADDRESS and self.address is None:
            raise ValueError("address precision needs an address")
        return self


class CatalogueLink(BaseModel):
    iaph_id: str | None = None
    iaph_url: Sourced[str] | None = None

    @model_validator(mode="after")
    def _has_a_link(self) -> "CatalogueLink":
        if self.iaph_id is None and self.iaph_url is None:
            raise ValueError("a catalogue link needs an iaph_id or a printed iaph_url")
        return self


class ExcavationRecord(BaseModel):
    identity: Identity
    site_names: list[Sourced[str]] = Field(min_length=1)
    municipality: Sourced[str]
    fieldwork_years: FieldworkYears | None = None
    intervention_types: list[Sourced[InterventionType]] = Field(min_length=1)
    modality: Sourced[Modality] | None = None
    cause: Sourced[str] | None = None
    outcome: Sourced[Outcome]
    periods: list[PeriodEntry]
    structures: list[Structure]
    finds: list[Find]
    location: Location
    catalogue: CatalogueLink | None = None
    summary: str = Field(min_length=1, max_length=SUMMARY_MAX_CHARS)

    @model_validator(mode="after")
    def _consistent(self) -> "ExcavationRecord":
        techniques = [item.value for item in self.intervention_types]
        if len(techniques) != len(set(techniques)):
            raise ValueError("intervention types must not contain duplicates")
        seen = [entry.period for entry in self.periods]
        if len(seen) != len(set(seen)):
            raise ValueError("each period is listed once")
        structure_keys = [(item.type, item.period) for item in self.structures]
        if len(structure_keys) != len(set(structure_keys)):
            raise ValueError("no two structures may share a type and a period")
        find_keys = [(item.category, item.period) for item in self.finds]
        if len(find_keys) != len(set(find_keys)):
            raise ValueError("no two finds may share a category and a period")
        used = {item.period for item in self.structures} | {item.period for item in self.finds}
        if not used <= set(seen):
            raise ValueError("every period used by a structure or find must be listed in periods")
        return self

    def to_public(self) -> dict[str, JsonValue]:
        """The record as published: JSON-ready, with every quote removed."""
        return cast(dict[str, JsonValue], _without_quotes(self.model_dump(mode="json")))


def _without_quotes(node: JsonValue) -> JsonValue:
    if isinstance(node, dict):
        return {key: _without_quotes(value) for key, value in node.items() if key != "quote"}
    if isinstance(node, list):
        return [_without_quotes(value) for value in node]
    return node


def record_json_schema() -> str:
    return json.dumps(ExcavationRecord.model_json_schema(), indent=2, ensure_ascii=False) + "\n"
