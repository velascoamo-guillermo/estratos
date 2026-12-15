import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from typer.testing import CliRunner

from estratos import cli
from estratos.cli import app
from estratos.iaph import (
    DATASET_URL,
    HeritageCatalogue,
    IaphCatalogue,
    IaphItem,
    IaphSyncError,
    sync_iaph,
)
from estratos.store import Store

runner = CliRunner()


def _doc(n: int, name: str, municipality: str = "Villa Ficticia", **extra: Any) -> dict[str, Any]:
    return {
        "id": str(n),
        "denominacion": name,
        "codigo": f"99{n:08d}",
        "provincia": "Provincia Ficticia",
        "municipio": municipality,
        "caracterizacion": "Arquitectura religiosa",
        **extra,
    }


DOCS = [
    _doc(1, "Iglesia de San Ángel"),
    _doc(2, "Torre del Reloj", municipality="Ciudad Écija Falsa"),
    _doc(3, "Ermita de San Ángel", municipality="Otra Villa"),
    _doc(4, "Castillo de la Peña"),
]


def _page(docs: list[dict[str, Any]], *, start: int, found: int) -> httpx.Response:
    body = {
        "responseHeader": {"status": 0},
        "response": {"numFound": found, "start": start, "docs": docs},
    }
    return httpx.Response(200, content=json.dumps(body).encode())


def _mock_pages(docs: list[dict[str, Any]], rows: int) -> respx.Route:
    def handler(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params["page"])
        assert request.url.params["rows"] == str(rows)
        assert request.url.params["format"] == "json"
        return _page(docs[page * rows : (page + 1) * rows], start=page * rows, found=len(docs))

    return respx.get(DATASET_URL).mock(side_effect=handler)


@pytest.fixture
def client() -> Iterator[httpx.Client]:
    with httpx.Client() as c:
        yield c


def _instant(seconds: float) -> None:
    pass


@respx.mock
def test_sync_pages_whole_dataset_and_pauses_between_requests(
    client: httpx.Client, store: Store
) -> None:
    route = _mock_pages(DOCS, rows=3)
    pauses: list[float] = []
    result = sync_iaph(client, store, rows=3, sleep=pauses.append)
    assert result.downloaded is True
    assert result.items == 4
    assert route.call_count == 2
    assert pauses == [1.0]
    assert len(IaphCatalogue(store).search("")) == 4


@respx.mock
def test_rerun_does_not_download_unless_forced(client: httpx.Client, store: Store) -> None:
    route = _mock_pages(DOCS, rows=3)
    sync_iaph(client, store, rows=3, sleep=_instant)
    calls = route.call_count
    again = sync_iaph(client, store, rows=3, sleep=_instant)
    assert again.downloaded is False
    assert again.items == 4
    assert route.call_count == calls
    forced = sync_iaph(client, store, rows=3, sleep=_instant, force=True)
    assert forced.downloaded is True
    assert route.call_count == calls * 2
    assert len(IaphCatalogue(store).search("")) == 4


@respx.mock
def test_failed_sync_keeps_previous_copy_and_is_not_marked_done(
    client: httpx.Client, store: Store
) -> None:
    _mock_pages(DOCS, rows=3)
    sync_iaph(client, store, rows=3, sleep=_instant)
    respx.reset()
    respx.get(DATASET_URL).mock(
        side_effect=[_page(DOCS[:3], start=0, found=4), httpx.Response(503)]
    )
    with pytest.raises(IaphSyncError):
        sync_iaph(client, store, rows=3, sleep=_instant, force=True)
    assert len(IaphCatalogue(store).search("")) == 4


@respx.mock
def test_first_sync_failure_leaves_nothing_marked_done(client: httpx.Client, store: Store) -> None:
    respx.get(DATASET_URL).mock(return_value=httpx.Response(503))
    with pytest.raises(IaphSyncError):
        sync_iaph(client, store, rows=3, sleep=_instant)
    respx.reset()
    _mock_pages(DOCS, rows=3)
    assert sync_iaph(client, store, rows=3, sleep=_instant).downloaded is True


@respx.mock
@pytest.mark.parametrize(
    "body",
    [
        b"not json",
        b'{"response": {"docs": []}}',
        b'{"response": {"numFound": 1, "docs": [{"denominacion": "Sin id"}]}}',
    ],
)
def test_unexpected_shape_fails_loudly(client: httpx.Client, store: Store, body: bytes) -> None:
    respx.get(DATASET_URL).mock(return_value=httpx.Response(200, content=body))
    with pytest.raises(IaphSyncError):
        sync_iaph(client, store, rows=3, sleep=_instant)


@respx.mock
def test_entries_without_a_name_are_skipped_and_counted(client: httpx.Client, store: Store) -> None:
    _mock_pages([*DOCS, {"id": "8"}, {"id": "9", "denominacion": "  "}], rows=4)
    result = sync_iaph(client, store, rows=4, sleep=_instant)
    assert (result.items, result.skipped_nameless) == (4, 2)
    assert IaphCatalogue(store).get("8") is None


@respx.mock
def test_short_dataset_is_an_error(client: httpx.Client, store: Store) -> None:
    # Server claims 5 items but pages run dry after 4: the copy would be incomplete.
    def handler(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params["page"])
        return _page(DOCS[page * 3 : (page + 1) * 3], start=page * 3, found=5)

    respx.get(DATASET_URL).mock(side_effect=handler)
    with pytest.raises(IaphSyncError):
        sync_iaph(client, store, rows=3, sleep=_instant)


@pytest.fixture
def catalogue(store: Store) -> IaphCatalogue:
    with respx.mock:
        _mock_pages(DOCS, rows=10)
        with httpx.Client() as c:
            sync_iaph(c, store, rows=10, sleep=_instant)
    return IaphCatalogue(store)


def test_search_ignores_accents_and_case(catalogue: IaphCatalogue) -> None:
    ids = {i.id for i in catalogue.search("san angel")}
    assert ids == {"1", "3"}
    assert {i.id for i in catalogue.search("SAN ÁNGEL")} == {"1", "3"}


def test_search_matches_every_word_in_any_order(catalogue: IaphCatalogue) -> None:
    assert [i.id for i in catalogue.search("angel iglesia")] == ["1"]
    assert catalogue.search("iglesia castillo") == []


def test_search_filters_by_municipality_ignoring_accents(catalogue: IaphCatalogue) -> None:
    assert [i.id for i in catalogue.search("san angel", municipality="otra villa")] == ["3"]
    assert [i.id for i in catalogue.search("torre", municipality="ciudad ecija falsa")] == ["2"]
    assert catalogue.search("torre", municipality="Villa Ficticia") == []


def test_search_treats_like_wildcards_literally(catalogue: IaphCatalogue) -> None:
    assert catalogue.search("%") == []
    assert catalogue.search("_") == []


def test_search_limit(catalogue: IaphCatalogue) -> None:
    assert len(catalogue.search("", limit=2)) == 2


def test_get_returns_typed_item_with_public_url(catalogue: IaphCatalogue) -> None:
    item = catalogue.get("2")
    assert item == IaphItem(
        id="2",
        name="Torre del Reloj",
        code="9900000002",
        province="Provincia Ficticia",
        municipality="Ciudad Écija Falsa",
        type="Arquitectura religiosa",
        url="https://guiadigital.iaph.es/bien/inmueble/2",
    )
    assert catalogue.get("nope") is None


@respx.mock
def test_missing_optional_fields_become_none(client: httpx.Client, store: Store) -> None:
    _mock_pages([{"id": "7", "denominacion": "Pozo"}], rows=3)
    sync_iaph(client, store, rows=3, sleep=_instant)
    item = IaphCatalogue(store).get("7")
    assert item is not None
    assert (item.code, item.province, item.municipality, item.type) == (None, None, None, None)


def test_catalogue_satisfies_the_lookup_interface(catalogue: IaphCatalogue) -> None:
    lookup: HeritageCatalogue = catalogue
    assert lookup.get("1") is not None


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch: pytest.MonkeyPatch) -> None:  # pyright: ignore[reportUnusedFunction]
    monkeypatch.setattr(cli, "_sleep", _instant)


@respx.mock
def test_cli_sync_search_get(tmp_path: Path) -> None:
    db = tmp_path / "t.db"
    route = _mock_pages(DOCS, rows=1000)
    first = runner.invoke(app, ["iaph-sync", "--db", str(db)])
    assert first.exit_code == 0, first.output
    assert "items=4" in first.output
    again = runner.invoke(app, ["iaph-sync", "--db", str(db)])
    assert "already synced" in again.output
    assert route.call_count == 1
    forced = runner.invoke(app, ["iaph-sync", "--force", "--db", str(db)])
    assert forced.exit_code == 0
    assert route.call_count == 2

    found = runner.invoke(
        app, ["iaph-search", "san angel", "--municipality", "otra villa", "--db", str(db)]
    )
    assert found.exit_code == 0
    assert "Ermita de San Ángel" in found.output
    assert "Iglesia" not in found.output

    one = runner.invoke(app, ["iaph-get", "1", "--db", str(db)])
    assert one.exit_code == 0
    assert "https://guiadigital.iaph.es/bien/inmueble/1" in one.output
    missing = runner.invoke(app, ["iaph-get", "zzz", "--db", str(db)])
    assert missing.exit_code == 1


@respx.mock
def test_cli_sync_failure_exits_1(tmp_path: Path) -> None:
    respx.get(DATASET_URL).mock(return_value=httpx.Response(503))
    result = runner.invoke(app, ["iaph-sync", "--db", str(tmp_path / "t.db")])
    assert result.exit_code == 1
    assert "iaph sync failed" in result.output
