# Córdoba harvest: findings (2026-12-13)

Counts only. No titles, authors or report text are recorded here.

## Whole Anuario (all provinces)

| | |
|---|---|
| Records in the set | 13,907 |
| Deleted at the source (skipped) | 23 |
| Records the parser could not read | 0 |
| Reports harvested | 13,884 |
| Without a province | 25 (0.18%) |
| Without a PDF | 4 |

By province: Granada 2,719 · Málaga 2,661 · Sevilla 2,097 · Jaén 2,077 · Córdoba 1,549 · Cádiz 1,500 · Almería 672 · Huelva 584.

## Córdoba province

| | |
|---|---|
| Reports | 1,549 |
| Municipalities | 74 (Córdoba city 996; Baena 39) |
| Reports with a PDF | 1,548 (one PDF each) |
| PDFs downloaded and checksum-verified | 1,548 (0 failed) |
| Size on disk | 5.9 GB |
| Licence | CC BY-NC-ND 4.0 on 1,548; one report under the Consejería's own public-use licence |

By decade of campaign: 1980s 91 · 1990s 117 · 2000s 601 · 2010s 450 · 2020s 278 · no year 12.

A handful of records carry a municipality from another province (metadata errors in the source). They are kept as harvested.

## Text

| | |
|---|---|
| Pages | 23,922 (median 13 per report, 90th percentile 29, maximum 102) |
| Characters | 45.2 million (mean 29,000 per report) |
| Files with good text | 1,541 |
| Files with no text layer (`empty`) | 7 (campaign years 1992 ×2, 1999 ×2, 2009, 2019, 2020) |
| Files flagged `poor` or `unreadable` | 0 |
| Blank pages | 1,327 (5.5%), mostly plates and drawings |
| Pages that failed to extract | 35, stored as empty and flagged in the database |

Quality by decade (share of word-like tokens, median): 1980s 0.994 · 1990s 0.994 · 2000s 0.997 · 2010s 0.996 · 2020s 0.994. The lowest non-empty file scores 0.865, above the 0.85 `poor` threshold. Old scans are in better shape than expected.

## Decisions taken from the run

- Thresholds unchanged: `empty` below 200 characters per page on average, `poor` below 0.85 word-like ratio.
- Defect found and fixed: a page of dense vector drawings made the PDF library give up, and the whole report was discarded. Pages that fail now become empty pages and the rest of the report is kept.
- The 7 `empty` files need OCR or explicit exclusion. That is decided in a later plan; the count is published either way.
- Second defect class fixed after the whole-branch review: a missing local file is now skipped and counted instead of being recorded as unreadable; stored text is dropped when a report's PDFs change; skipped records and failed pages are counted in the database. The harvest and text steps were re-run with the fixed code and gave the same totals.
- Page counts cover the 1,541 files with text; the 7 `empty` files store no pages.
- Extraction cost can be estimated from these sizes: a typical report is about 29,000 characters.

## Sample for freezing the record form

Ten reports, spread across decades, all with good text (`estratos sample --province Córdoba --n 10 --quality good`, seed 13):

`20.500.11947/13781` · `20.500.11947/7536` · `20.500.11947/2996` · `20.500.11947/38304` · `20.500.11947/37481` · `20.500.11947/11002` · `20.500.11947/11243` · `20.500.11947/5334` · `20.500.11947/5903` · `20.500.11947/37943`
