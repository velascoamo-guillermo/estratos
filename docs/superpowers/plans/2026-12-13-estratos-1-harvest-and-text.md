# Estratos Plan 1: Harvest and Text — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A local, re-runnable tool that harvests every Anuario Arqueológico de Andalucía report for Córdoba province from Tabula, caches the PDFs, extracts page-numbered text with a quality flag, and picks the 10 reports used to freeze the record form.

**Architecture:** A Python package with one module per stage (OAI parsing, OAI client, store, PDF download, text, sampling) and a thin CLI. Stages talk only through a SQLite store, so each can be re-run alone. All tests run offline on synthetic fixtures; one final task runs against the live repository and records the real numbers.

**Tech Stack:** Python 3.13, `uv`, `httpx`, `pypdf`, `typer`, stdlib `sqlite3` and `xml.etree`. Dev: `pytest`, `respx`, `fpdf2` (to generate synthetic PDFs), `pyright` (strict), `ruff`.

**Spec:** `docs/superpowers/specs/2026-12-13-estratos-design.md`

**Where this sits:** the spec is delivered as five plans, each producing working software. This is plan 1 (spec stages 1–2 and "freeze the form against 10 reports" inputs). Later: 2 answer key and checking tool; 3 extraction and scoring; 4 citation check, locate and link; 5 dataset, website, MCP server. Plans 2–5 are written after this one runs, because they depend on what the real corpus looks like.

## Global Constraints

- Repository root: `/Users/guillermovelasco/Documents/Projects/AI/estratos`. Local git only; no GitHub remote is created in this plan (it needs Guille's go-ahead).
- Python via `uv`; `pyright` strict passes; `ruff check` passes; TDD (failing test first, shown failing).
- OAI-PMH base URL: `https://www.juntadeandalucia.es/cultura/tabula/oai/request`. AAA set: `com_20.500.11947_102`. Metadata format: `xoai`.
- Polite harvesting: at most 1 request per second, `User-Agent: estratos-harvester`, no personal details in any request. 3 retries with backoff on timeouts and 5xx.
- Licence line: PDFs, extracted text and real report metadata never enter git. `data/` is git-ignored. Committed fixtures are synthetic (invented titles, authors, text).
- Province is `dc.coverage.spatial`; municipality is `dc.coverage`; campaign year is `dc.coverage.temporal` (verified on a live record 2026-12-13).
- Commits: conventional commits in English, ending with `Co-Authored-By: Claude Fable 5.2 <noreply@anthropic.com>`.

## Review Focus

1. A harvest that dies midway (expired resumption token, network drop) and is re-run: it must finish without duplicate rows. Test in Task 3.
2. A record with no PDF, or with several PDFs: stored and counted, never a crash; download handles each file. Tests in Tasks 1 and 4.
3. Deleted records (`<header status="deleted">`) and records with no `dc.coverage.spatial`: deleted ones are skipped; missing-province ones are kept with `province=None` and reported by `stats`, not silently dropped. Tests in Tasks 1 and 3.
4. A scanned PDF with no text layer, and a corrupt or encrypted PDF: flagged `empty` or `unreadable`, never a crash, and the run continues. Test in Task 5.
5. A downloaded file whose MD5 does not match the repository's checksum: discarded and reported as failed, never cached as good. Test in Task 4.

---

## File Structure

```
pyproject.toml            project, deps, pyright/ruff/pytest config, `estratos` script entry
.gitignore                data/, .venv/, caches
README.md                 what it is, how to run the four commands
src/estratos/models.py    Report, PdfFile, PageText, TextQuality
src/estratos/oai.py       parse one xoai page; iterate a set with resumption
src/estratos/store.py     SQLite store: reports, pdf status, pages, quality
src/estratos/fetch.py     download one PDF with checksum verification
src/estratos/text.py      page text extraction and quality assessment
src/estratos/sample.py    stratified pick of reports
src/estratos/cli.py       harvest, fetch-pdfs, text, stats, sample
tests/fixtures/           synthetic xoai XML pages
tests/test_*.py           one test module per source module
docs/findings/            real-run numbers (counts only, no report content)
```

---

### Task 1: Project scaffold, models, xoai page parser

**Files:**
- Create: `pyproject.toml`, `.gitignore`, `README.md`, `src/estratos/__init__.py`, `src/estratos/models.py`, `src/estratos/oai.py`
- Create: `tests/fixtures/xoai_page.xml`, `tests/fixtures/xoai_last_page.xml`, `tests/test_oai_parse.py`

**Interfaces:**
- Produces, in `models.py` (all `@dataclass(frozen=True)`):
  - `PdfFile(url: str, name: str, md5: str, size: int)`
  - `Report(handle: str, aaa_id: str | None, title: str, authors: tuple[str, ...], abstract: str | None, province: str | None, municipality: str | None, campaign_year: int | None, issued_year: int | None, licence: str | None, handle_url: str, pdfs: tuple[PdfFile, ...])`
- Produces, in `oai.py`: `parse_xoai_page(xml: bytes) -> tuple[list[Report], str | None]` (reports, resumption token or `None` on the last page).

- [ ] **Step 1: Scaffold.** `git init`; `uv init --package --python 3.13`; add deps `httpx pypdf typer`, dev deps `pytest respx fpdf2 pyright ruff`; set pyright `typeCheckingMode = "strict"`; `.gitignore` contains `data/`, `.venv/`, `__pycache__/`, `.pytest_cache/`, `.ruff_cache/`. Commit the existing `docs/` with it.

- [ ] **Step 2: Write synthetic fixtures.** `xoai_page.xml` is an OAI-PMH `ListRecords` response in `xoai` format with four records and `<resumptionToken completeListSize="5" cursor="0">tok123</resumptionToken>`:
  1. Full record: handle `99.999/1`, `dc.identifier` `AAA_2005_001`, title "Excavación de prueba en calle Inventada 1", two authors, `coverage.spatial` "Córdoba", `coverage` "Baena", `coverage.temporal` "2005", `date.issued` "2010", `rights` "CC BY-NC-ND 4.0", `identifier.uri` `http://hdl.handle.net/99.999/1`, one ORIGINAL PDF bitstream (url, md5, size 1234), plus TEXT and THUMBNAIL bundles.
  2. Record with two PDFs in ORIGINAL, province "Sevilla".
  3. Record with no bundles and no `coverage.spatial`.
  4. `<header status="deleted">` record with no metadata.

  Element structure follows the live format: nested `<element name="dc"><element name="coverage"><element name="spatial"><element name="es_ES"><field name="value">…`, bundles as `<element name="bundles"><element name="bundle"><field name="name">ORIGINAL</field><element name="bitstreams"><element name="bitstream"><field name="url">…`. `xoai_last_page.xml` has one record and an empty `<resumptionToken/>`.

- [ ] **Step 3: Write the failing tests** in `tests/test_oai_parse.py`:

```python
def test_parses_full_record():
    reports, token = parse_xoai_page(fixture("xoai_page.xml"))
    r = reports[0]
    assert token == "tok123"
    assert (r.handle, r.aaa_id) == ("99.999/1", "AAA_2005_001")
    assert (r.province, r.municipality, r.campaign_year, r.issued_year) == (
        "Córdoba",
        "Baena",
        2005,
        2010,
    )
    assert len(r.authors) == 2 and r.licence == "CC BY-NC-ND 4.0"
    assert r.handle_url == "http://hdl.handle.net/99.999/1"
    assert [p.size for p in r.pdfs] == [1234]  # TEXT and THUMBNAIL excluded


def test_keeps_every_original_pdf():
    assert len(parse_xoai_page(fixture("xoai_page.xml"))[0][1].pdfs) == 2


def test_record_without_pdf_or_province_is_kept():
    r = parse_xoai_page(fixture("xoai_page.xml"))[0][2]
    assert r.pdfs == () and r.province is None


def test_deleted_records_are_skipped():
    assert len(parse_xoai_page(fixture("xoai_page.xml"))[0]) == 3


def test_last_page_has_no_token():
    assert parse_xoai_page(fixture("xoai_last_page.xml"))[1] is None
```

- [ ] **Step 4: Run** `uv run pytest tests/test_oai_parse.py -v`. Expected: FAIL, `parse_xoai_page` not defined.
- [ ] **Step 5: Implement** `models.py` and `parse_xoai_page` with `xml.etree.ElementTree`. Only bitstreams in the `ORIGINAL` bundle whose format is `application/pdf` become `PdfFile`. Non-numeric years become `None`.
- [ ] **Step 6: Run** `uv run pytest -v && uv run pyright && uv run ruff check`. Expected: 5 passed, 0 errors.
- [ ] **Step 7: Commit** `feat: project scaffold and xoai record parser`.

---

### Task 2: OAI client with resumption, rate limit and retries

**Files:**
- Modify: `src/estratos/oai.py`
- Test: `tests/test_oai_client.py`

**Interfaces:**
- Consumes: `parse_xoai_page`.
- Produces: `iter_reports(client: httpx.Client, base_url: str, set_spec: str, *, delay_s: float = 1.0, sleep: Callable[[float], None] = time.sleep) -> Iterator[Report]`; `class HarvestError(Exception)`.

- [ ] **Step 1: Write the failing tests** (use `respx`; pass a recording fake for `sleep`):

```python
def test_follows_resumption_tokens():
    # first call: verb=ListRecords&metadataPrefix=xoai&set=S -> xoai_page.xml
    # second call: verb=ListRecords&resumptionToken=tok123  -> xoai_last_page.xml
    assert len(list(iter_reports(client, BASE, "S", sleep=fake))) == 4
    assert "set" not in second_request.url.params  # token requests carry only the token


def test_waits_between_requests():
    list(iter_reports(client, BASE, "S", delay_s=1.0, sleep=fake))
    assert fake.calls == [1.0]  # one wait between two requests


def test_retries_then_succeeds_on_503():
    # 503, 503, then 200
    assert len(list(iter_reports(client, BASE, "S", sleep=fake))) >= 1


def test_gives_up_after_three_retries():
    with pytest.raises(HarvestError):
        list(iter_reports(client_always_503, BASE, "S", sleep=fake))


def test_oai_error_response_raises():
    # body contains <error code="badResumptionToken">
    with pytest.raises(HarvestError, match="badResumptionToken"):
        list(iter_reports(client, BASE, "S", sleep=fake))
```

- [ ] **Step 2: Run** `uv run pytest tests/test_oai_client.py -v`. Expected: FAIL, `iter_reports` not defined.
- [ ] **Step 3: Implement** `iter_reports`. Retry on `httpx.TimeoutException`, `httpx.TransportError` and status ≥ 500, with waits of 2, 4, 8 seconds through `sleep`; the fourth failure raises `HarvestError`. The caller builds the client with header `User-Agent: estratos-harvester` and a 60 s timeout.
- [ ] **Step 4: Run** the full check (`pytest`, `pyright`, `ruff`). Expected: all pass.
- [ ] **Step 5: Commit** `feat: OAI-PMH client with resumption and retries`.

---

### Task 3: Store and `harvest` / `stats` commands

**Files:**
- Create: `src/estratos/store.py`, `src/estratos/cli.py`
- Test: `tests/test_store.py`, `tests/test_cli_harvest.py`

**Interfaces:**
- Consumes: `Report`, `PdfFile`, `iter_reports`.
- Produces, in `store.py`:
  - `class Store: __init__(self, path: Path)`; `upsert_report(self, r: Report) -> None`; `reports(self, *, province: str | None = None) -> list[Report]`; `counts(self) -> Counts`
  - `Counts(total: int, by_province: dict[str, int], by_municipality: dict[str, int], by_campaign_year: dict[int, int], no_province: int, no_pdf: int, licences: dict[str, int])` — `by_province` uses key `"?"` for `None`; `by_municipality` and `by_campaign_year` take an optional province filter through `counts(self, *, province: str | None = None)`.
- Produces, in `cli.py` (typer app, entry point `estratos`):
  - `estratos harvest [--db data/estratos.db]` — stores every AAA record, all provinces (13,907 rows is small, and later provinces become a filter).
  - `estratos stats [--province NAME] [--db …]` — prints the `Counts` as plain text.

- [ ] **Step 1: Write the failing tests:**

```python
def test_upsert_is_idempotent(tmp_path):
    s = Store(tmp_path / "t.db")
    s.upsert_report(R1)
    s.upsert_report(R1)
    assert s.counts().total == 1


def test_upsert_updates_changed_fields(tmp_path):
    s.upsert_report(R1)
    s.upsert_report(replace(R1, title="nuevo"))
    assert s.reports()[0].title == "nuevo"


def test_roundtrip_preserves_report(tmp_path):
    s.upsert_report(R_TWO_PDFS)
    assert s.reports() == [R_TWO_PDFS]


def test_province_filter_and_counts(tmp_path):
    # R1 Córdoba/Baena/2005, R2 Sevilla, R3 province None and no pdf
    c = s.counts()
    assert c.by_province == {"Córdoba": 1, "Sevilla": 1, "?": 1}
    assert (c.no_province, c.no_pdf) == (1, 1)
    assert s.counts(province="Córdoba").by_municipality == {"Baena": 1}
    assert [r.handle for r in s.reports(province="Córdoba")] == [R1.handle]


def test_harvest_rerun_after_failure_has_no_duplicates(tmp_path):
    # run 1: page 1 ok, page 2 -> 503 forever  => exit code 1, 3 rows stored
    # run 2: both pages ok                      => exit code 0, 4 rows stored
    ...
```

- [ ] **Step 2: Run** `uv run pytest tests/test_store.py tests/test_cli_harvest.py -v`. Expected: FAIL, `Store` not defined.
- [ ] **Step 3: Implement** `Store` (tables `reports` keyed by `handle`, `pdfs` keyed by `(handle, url)`) and the two commands. `harvest` upserts each report as it arrives, so a failed run keeps what it got; on `HarvestError` it prints the error and exits 1.
- [ ] **Step 4: Run** the full check. Expected: all pass.
- [ ] **Step 5: Commit** `feat: SQLite store, harvest and stats commands`.

---

### Task 4: PDF download with checksum verification

**Files:**
- Create: `src/estratos/fetch.py`
- Modify: `src/estratos/store.py`, `src/estratos/cli.py`
- Test: `tests/test_fetch.py`

**Interfaces:**
- Consumes: `PdfFile`, `Store`.
- Produces, in `fetch.py`: `download_pdf(client: httpx.Client, pdf: PdfFile, dest: Path) -> bool` — `True` when `dest` now holds a file whose MD5 equals `pdf.md5`.
- Produces, in `store.py`: `set_pdf_status(self, handle: str, url: str, status: Literal["ok", "failed"], local_path: Path | None) -> None`; `pending_pdfs(self, *, province: str) -> list[tuple[str, PdfFile]]` (handle, file; everything not `ok`); `local_pdfs(self, *, province: str) -> list[tuple[str, Path]]`.
- Produces, in `cli.py`: `estratos fetch-pdfs --province NAME [--limit N] [--db …] [--dir data/pdfs]`. Files are saved as `<dir>/<handle with "/" replaced by "_">__<n>.pdf`, `n` being the file's position in the report.

- [ ] **Step 1: Write the failing tests:**

```python
def test_downloads_and_verifies(tmp_path):      # body md5 == pdf.md5
    assert download_pdf(client, PDF, tmp_path / "a.pdf") is True
    assert (tmp_path / "a.pdf").read_bytes() == BODY

def test_md5_mismatch_discards_file(tmp_path):
    assert download_pdf(client, replace(PDF, md5="0" * 32), tmp_path / "a.pdf") is False
    assert not (tmp_path / "a.pdf").exists()

def test_http_error_returns_false(tmp_path):    # 404
    assert download_pdf(client, PDF, tmp_path / "a.pdf") is False

def test_existing_good_file_is_not_downloaded_again(tmp_path):
    # dest already holds BODY; route asserts it is never called
    assert download_pdf(client, PDF, dest) is True

def test_fetch_pdfs_marks_status_and_continues(tmp_path):
    # report A: good file; report B: 404; report C: two files, both good
    # => exit code 0, A and C "ok", B "failed"; pending_pdfs lists only B
```

- [ ] **Step 2: Run** `uv run pytest tests/test_fetch.py -v`. Expected: FAIL, `download_pdf` not defined.
- [ ] **Step 3: Implement.** Download to `dest.with_suffix(".part")`, verify MD5, then rename. `fetch-pdfs` waits 1 second between downloads, prints a final line `ok=N failed=M`, and exits 0 even when some files failed (a re-run retries them).
- [ ] **Step 4: Run** the full check. Expected: all pass.
- [ ] **Step 5: Commit** `feat: PDF download with checksum verification`.

---

### Task 5: Page text extraction and quality flag

**Files:**
- Create: `src/estratos/text.py`
- Modify: `src/estratos/models.py`, `src/estratos/store.py`, `src/estratos/cli.py`
- Test: `tests/test_text.py`

**Interfaces:**
- Produces, in `models.py`: `PageText(page: int, text: str)` (pages numbered from 1, matching the PDF's own page order); `TextQuality = Literal["good", "poor", "empty", "unreadable"]`.
- Produces, in `text.py`: `extract_pages(pdf_path: Path) -> list[PageText]` (raises `UnreadablePdf` for corrupt or encrypted files); `assess(pages: list[PageText]) -> TextQuality`; `wordlike_ratio(text: str) -> float`.
- Produces, in `store.py`: `save_pages(self, handle: str, file_index: int, pages: list[PageText], quality: TextQuality) -> None` (replaces earlier pages for that file); `pages(self, handle: str) -> list[PageText]`; `quality_counts(self, *, province: str) -> dict[TextQuality, int]`.
- Produces, in `cli.py`: `estratos text --province NAME [--db …]`; `stats` also prints `quality_counts`.

Quality rules (calls, calibrated in Task 6):
- `empty`: mean characters per page below 200.
- `poor`: not empty, and `wordlike_ratio` of the whole text below 0.85. A token is word-like when it is 2–20 letters (Spanish alphabet, accents and ñ included) and contains at least one vowel; the ratio is word-like tokens over all alphabetic tokens of 2 or more characters.
- `good`: otherwise. `unreadable`: `extract_pages` raised.

- [ ] **Step 1: Write the failing tests** (PDFs are generated in the test with `fpdf2`):

```python
def test_extracts_text_per_page_with_numbers(tmp_path):
    pdf = make_pdf(tmp_path, ["Excavación en la muralla romana.", "Cerámica islámica del siglo X."])
    pages = extract_pages(pdf)
    assert [p.page for p in pages] == [1, 2]
    assert "muralla" in pages[0].text and "islámica" in pages[1].text

def test_wordlike_ratio():
    assert wordlike_ratio("la muralla romana de Córdoba") == 1.0
    assert wordlike_ratio("ttrgcnc xqzt muralla brrrt") == 0.25

def test_good_text_is_good():
    assert assess([PageText(1, SPANISH_PARAGRAPH * 3)]) == "good"     # > 200 chars

def test_garbled_text_is_poor():
    assert assess([PageText(1, "ttrgcnc xqzt brrrt wqpl " * 30)]) == "poor"

def test_pdf_without_text_layer_is_empty(tmp_path):
    assert assess(extract_pages(make_image_only_pdf(tmp_path))) == "empty"

def test_corrupt_pdf_raises_unreadable(tmp_path):
    (tmp_path / "bad.pdf").write_bytes(b"not a pdf")
    with pytest.raises(UnreadablePdf): extract_pages(tmp_path / "bad.pdf")

def test_text_command_continues_past_unreadable(tmp_path):
    # two local pdfs: one good, one corrupt => exit 0; quality_counts == {"good": 1, "unreadable": 1}
```

- [ ] **Step 2: Run** `uv run pytest tests/test_text.py -v`. Expected: FAIL, `extract_pages` not defined.
- [ ] **Step 3: Implement** with `pypdf`. Wrap `pypdf` errors and encrypted files in `UnreadablePdf`. `text` skips files already processed unless `--force`.
- [ ] **Step 4: Run** the full check. Expected: all pass.
- [ ] **Step 5: Commit** `feat: page text extraction with quality flag`.

---

### Task 6: Stratified sample, live run, findings

**Files:**
- Create: `src/estratos/sample.py`, `docs/findings/2026-12-córdoba-harvest.md`
- Modify: `src/estratos/cli.py`, `README.md`
- Test: `tests/test_sample.py`

**Interfaces:**
- Produces, in `sample.py`: `pick_sample(reports: list[Report], n: int, *, seed: int = 13) -> list[Report]` — deterministic; spreads picks across decades of `campaign_year` (round-robin over decades, oldest first, random within a decade); reports with `campaign_year=None` are only used when the others run out.
- Produces, in `cli.py`: `estratos sample --province NAME --n 10 [--quality good]` — prints handle, AAA id, year, municipality and local PDF path of each pick; considers only reports whose PDFs are `ok` and whose text quality matches.

- [ ] **Step 1: Write the failing tests:**

```python
def test_sample_is_deterministic():
    assert pick_sample(REPORTS_40, 10) == pick_sample(REPORTS_40, 10)


def test_sample_covers_every_decade_present():
    # REPORTS_40: 2 from 1980s, 3 from 1990s, 25 from 2000s, 10 from 2010s
    decades = {r.campaign_year // 10 for r in pick_sample(REPORTS_40, 10)}
    assert decades == {198, 199, 200, 201}


def test_sample_smaller_pool_returns_all():
    assert len(pick_sample(REPORTS_40[:4], 10)) == 4
```

- [ ] **Step 2: Run** `uv run pytest tests/test_sample.py -v`. Expected: FAIL. Then implement, run the full check, and commit `feat: stratified report sample`.

- [ ] **Step 3: Live harvest.** Run `uv run estratos harvest` (about 140 requests, 3–5 minutes), then `uv run estratos stats` and `uv run estratos stats --province Córdoba`. Expected: total near 13,907; a Córdoba province count; `no_province` and `no_pdf` reported. If `no_province` is above 1% of the total, stop and report: province detection needs another look before anything is downloaded.

- [ ] **Step 4: Live download and text.** Run `uv run estratos fetch-pdfs --province Córdoba --limit 30` and `uv run estratos text --province Córdoba` first. Open 3 `poor` or `empty` files and 3 `good` ones and confirm the flags agree with what a reader sees; adjust the two thresholds in `text.py` (with a test) if they do not. Then run `fetch-pdfs` without `--limit` (about 1 second per file) and `text` again. A second `fetch-pdfs` run must report `failed=0` or list the handles that still fail.

- [ ] **Step 5: Record findings** in `docs/findings/2026-12-córdoba-harvest.md`: counts only (province total, by municipality, by decade, licences, PDFs ok/failed, pages, quality counts, total size on disk, threshold changes made). No titles, authors or report text. Update `README.md` with the five commands. Run `uv run estratos sample --province Córdoba --n 10 --quality good` and paste only the handles into the findings file; these are the reports used to freeze the record form in plan 3.

- [ ] **Step 6: Commit** `docs: Córdoba harvest findings and usage`.

---

## Done when

- `uv run pytest`, `uv run pyright` and `uv run ruff check` all pass.
- `estratos stats --province Córdoba` prints real counts from a full harvest, and every Córdoba PDF is either cached and verified or listed as failed.
- The findings file exists and `git status` shows nothing from `data/`.
