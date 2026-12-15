# IAPH heritage catalogue: what the open-data endpoint offers

Estratos looks up heritage items (name, municipality) in the IAPH "Patrimonio Inmueble de
Andalucía" catalogue. Only free, keyless sources are used.

## Source used

Open-data portal of the Junta de Andalucía, dataset "Patrimonio Inmueble de Andalucía"
(<https://www.juntadeandalucia.es/datosabiertos/portal/dataset/patrimonio-inmueble-de-andalucia>).

    GET https://www.juntadeandalucia.es/datosabiertos/portal/iaph/dataset/bien/inmueble
        ?page=N&rows=R&format=json

Checked 2026-12-15: HTTP 200 with no key, no account, no auth header.

- **Shape.** Solr-style JSON: `responseHeader` and `response`, where `response` holds
  `numFound` (30028 on that date), `start` and `docs[]`.
- **Fields per doc.** `id`, `denominacion` (name), `codigo`, `provincia`, `municipio`,
  `caracterizacion` (type). Nothing else: **no coordinates**, so Estratos has none.
- **Paging.** `page` is 0-based and `start = page * rows`. Results are sorted by `codigo`.
  Walking the whole dataset with `rows=1000` (31 requests) returned every item exactly once
  (30028 distinct ids, equal to `numFound`).
- **`rows` cap.** `rows=5000` worked. A very large value (100000) answered 200 with an empty
  `docs`, so there is a cap somewhere between; Estratos uses `rows=1000`.
- **Gaps in the data.** On 2026-12-15, 7456 items had no `provincia`/`municipio`, 131 no
  `caracterizacion`, and 5 had neither `denominacion` nor `codigo`. Absent fields are simply
  missing from the doc. Estratos stores missing fields as empty and skips (and counts) items
  with no name, since they cannot be searched.
- **Licence.** The dataset page states `cc-by` (field `dc:rights`; schema.org `license`).
  Credit the Instituto Andaluz del Patrimonio Histórico / Junta de Andalucía when reusing.
- **Public item page.** `https://guiadigital.iaph.es/bien/inmueble/{id}` answers 200 and
  redirects to the canonical slug URL. This is the URL Estratos reports for an item.

## Out of scope

The keyed API (`guiadigital.iaph.es/api/1.0`, WSO2 store, bearer token) answers 401 without a
token. It is not used.

## How Estratos uses it

- `estratos iaph-sync [--force]` pages the whole dataset into the local SQLite database
  (tables `iaph_items`, `iaph_sync`), at most one request per second. The old copy is replaced
  only after every page arrived and the count matched `numFound`. A re-run does nothing unless
  `--force` is given.
- `estratos iaph-search NAME [--municipality M]` and `estratos iaph-get ID` answer from the
  local copy. Name search ignores accents and case and needs every word of the query to appear
  in the name; `--municipality` matches the whole municipality name, also ignoring accents
  and case.
- In code, `estratos.iaph.HeritageCatalogue` is the small interface (`search`, `get`) that the
  checking tool should depend on; `IaphCatalogue` is the local-copy implementation and tests
  can pass a fake.
