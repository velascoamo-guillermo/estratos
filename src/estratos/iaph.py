"""Heritage catalogue lookups (IAPH, "Patrimonio Inmueble de Andalucía").

The keyless open-data dataset is paged once into the local database; `search` and `get`
are then answered from that copy. See docs/iaph-api.md for what the endpoint offers.
"""

import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol, cast

import httpx

from estratos.store import IaphRow, Store

DATASET_URL = "https://www.juntadeandalucia.es/datosabiertos/portal/iaph/dataset/bien/inmueble"
ITEM_URL = "https://guiadigital.iaph.es/bien/inmueble/{id}"
PAGE_ROWS = 1000
PAUSE_SECONDS = 1.0
DEFAULT_LIMIT = 50


class IaphSyncError(Exception):
    """The dataset could not be downloaded or did not have the expected shape."""


@dataclass(frozen=True)
class IaphItem:
    id: str
    name: str
    code: str | None
    province: str | None
    municipality: str | None
    type: str | None
    url: str


@dataclass(frozen=True)
class SyncResult:
    items: int
    downloaded: bool
    skipped_nameless: int = 0  # entries with no name cannot be searched or checked


class HeritageCatalogue(Protocol):
    """What the checking tool needs; tests can supply a fake."""

    def search(
        self, name: str, municipality: str | None = None, *, limit: int = DEFAULT_LIMIT
    ) -> list[IaphItem]: ...

    def get(self, item_id: str) -> IaphItem | None: ...


def fold(text: str) -> str:
    """Lower-case, accent-free form used for matching."""
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(c for c in decomposed if not unicodedata.combining(c)).casefold().strip()


def _item(row: IaphRow) -> IaphItem:
    return IaphItem(
        id=row.id,
        name=row.name,
        code=row.code,
        province=row.province,
        municipality=row.municipality,
        type=row.type,
        url=ITEM_URL.format(id=row.id),
    )


class IaphCatalogue:
    """`HeritageCatalogue` backed by the local copy."""

    def __init__(self, store: Store) -> None:
        self._store = store

    def search(
        self, name: str, municipality: str | None = None, *, limit: int = DEFAULT_LIMIT
    ) -> list[IaphItem]:
        words = fold(name).split()
        key = fold(municipality) if municipality else None
        return [_item(r) for r in self._store.iaph_search(words, key, limit)]

    def get(self, item_id: str) -> IaphItem | None:
        row = self._store.iaph_get(item_id)
        return None if row is None else _item(row)


def _optional(doc: dict[str, object], field: str) -> str | None:
    value = doc.get(field)
    if value is None:
        return None
    if not isinstance(value, str):
        raise IaphSyncError(f"field {field!r} is not text")
    return value.strip() or None


def _row(raw: object) -> IaphRow | None:
    """The row for one entry, or None when it has no name."""
    if not isinstance(raw, dict):
        raise IaphSyncError("a catalogue entry is not an object")
    doc = cast("dict[str, object]", raw)
    raw_id = doc.get("id")
    if isinstance(raw_id, bool) or not isinstance(raw_id, (str, int)) or str(raw_id) == "":
        raise IaphSyncError("a catalogue entry has no id")
    name = _optional(doc, "denominacion")
    if name is None:
        return None
    municipality = _optional(doc, "municipio")
    return IaphRow(
        id=str(raw_id),
        name=name,
        name_key=fold(name),
        code=_optional(doc, "codigo"),
        province=_optional(doc, "provincia"),
        municipality=municipality,
        municipality_key=None if municipality is None else fold(municipality),
        type=_optional(doc, "caracterizacion"),
    )


def _fetch_page(client: httpx.Client, page: int, rows: int) -> tuple[int, list[object]]:
    try:
        response = client.get(DATASET_URL, params={"page": page, "rows": rows, "format": "json"})
        response.raise_for_status()
        body: object = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise IaphSyncError(f"page {page}: {exc}") from exc
    if not isinstance(body, dict):
        raise IaphSyncError(f"page {page}: unexpected response")
    inner = cast("dict[str, object]", body).get("response")
    if not isinstance(inner, dict):
        raise IaphSyncError(f"page {page}: no 'response' object")
    data = cast("dict[str, object]", inner)
    found, docs = data.get("numFound"), data.get("docs")
    if isinstance(found, bool) or not isinstance(found, int) or not isinstance(docs, list):
        raise IaphSyncError(f"page {page}: no numFound/docs")
    return found, cast("list[object]", docs)


def sync_iaph(
    client: httpx.Client,
    store: Store,
    *,
    force: bool = False,
    rows: int = PAGE_ROWS,
    sleep: Callable[[float], None],
) -> SyncResult:
    """Copy the whole dataset into `store`; a finished copy is kept unless `force`.

    The old copy is replaced only after every page arrived and the count matches, so a
    failed run leaves the previous data in place.
    """
    done = store.iaph_synced_items()
    if done is not None and not force:
        return SyncResult(items=done, downloaded=False)
    items: dict[str, IaphRow] = {}
    total: int | None = None
    received = 0
    page = 0
    while total is None or page * rows < total:
        if page:
            sleep(PAUSE_SECONDS)
        found, docs = _fetch_page(client, page, rows)
        if total is None:
            total = found
        if not docs:
            break
        for doc in docs:
            received += 1
            row = _row(doc)
            if row is not None:
                items[row.id] = row
        page += 1
    if received != total:
        raise IaphSyncError(f"expected {total} items, received {received}")
    store.replace_iaph(list(items.values()))
    return SyncResult(items=len(items), downloaded=True, skipped_nameless=received - len(items))
