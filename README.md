# Estratos

Harvests Andalusian archaeological excavation reports from a public OAI-PMH
repository, stores their metadata in SQLite, downloads the PDFs and extracts text.

Reports, extracted text and real metadata are never committed: `data/` is git-ignored.

```
uv run pytest && uv run pyright && uv run ruff check
```
