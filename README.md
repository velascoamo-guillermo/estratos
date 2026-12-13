# Estratos

[![CI](https://github.com/velascoamo-guillermo/estratos/actions/workflows/ci.yml/badge.svg)](https://github.com/velascoamo-guillermo/estratos/actions/workflows/ci.yml)

Harvests Andalusian archaeological excavation reports from a public OAI-PMH
repository, stores their metadata in SQLite, downloads the PDFs and extracts text.

Reports, extracted text and real metadata are never committed: `data/` is git-ignored.

## Usage

```
uv run estratos harvest                          # all Anuario records into data/estratos.db (about 5 minutes)
uv run estratos stats --province Córdoba         # counts, and text quality once extracted
uv run estratos fetch-pdfs --province Córdoba    # download and verify PDFs; safe to stop and re-run
uv run estratos text --province Córdoba          # page-numbered text with a quality flag per file
uv run estratos sample --province Córdoba --n 10 # a spread of readable reports across decades
```

Harvesting is deliberately slow: one request per second. Numbers from the first full run are in `docs/findings/`.

## Development

```
uv run pytest && uv run pyright && uv run ruff check
```
