import sqlite3
from dataclasses import replace
from pathlib import Path

from estratos.models import PageText, PdfFile, Report
from estratos.store import Store


def _report(handle: str, **kw: object) -> Report:
    base = Report(
        handle=handle,
        aaa_id=None,
        title="Informe sintetico",
        authors=("Autor Uno",),
        abstract=None,
        province=None,
        municipality=None,
        campaign_year=None,
        issued_year=None,
        licence=None,
        handle_url=f"https://example.test/handle/{handle}",
        pdfs=(),
    )
    return replace(base, **kw)  # pyright: ignore[reportArgumentType]


_PDF_A = PdfFile(url="https://example.test/a.pdf", name="a.pdf", md5="aa", size=10)
_PDF_B = PdfFile(url="https://example.test/b.pdf", name="b.pdf", md5="bb", size=20)

R1 = _report(
    "1/1",
    province="Córdoba",
    municipality="Baena",
    campaign_year=2005,
    licence="CC-BY",
    pdfs=(_PDF_A,),
)
R2 = _report("1/2", province="Sevilla", municipality="Écija", licence="CC-BY", pdfs=(_PDF_B,))
R3 = _report("1/3", province=None)
R_TWO_PDFS = _report(
    "1/4",
    aaa_id="AAA-4",
    authors=("Zeta Autor", "Alfa Autor", "Mu Autor"),
    abstract="Resumen",
    province="Jaén",
    municipality="Baeza",
    campaign_year=1999,
    issued_year=2001,
    licence="CC-BY",
    pdfs=(_PDF_B, _PDF_A),
)


def test_upsert_is_idempotent(store: Store) -> None:
    s = store
    s.upsert_report(R1)
    s.upsert_report(R1)
    assert s.counts().total == 1


def test_upsert_updates_changed_fields(store: Store) -> None:
    s = store
    s.upsert_report(R1)
    changed = replace(
        R1,
        title="nuevo",
        province="Sevilla",
        licence="CC-BY-NC",
        campaign_year=2010,
        municipality="Écija",
    )
    s.upsert_report(changed)
    assert s.reports() == [changed]


def test_roundtrip_preserves_report(store: Store) -> None:
    s = store
    s.upsert_report(R_TWO_PDFS)
    assert s.reports() == [R_TWO_PDFS]


def test_province_filter_and_counts(store: Store) -> None:
    s = store
    for r in (R1, R2, R3):
        s.upsert_report(r)
    c = s.counts()
    assert c.by_province == {"Córdoba": 1, "Sevilla": 1, "?": 1}
    assert (c.no_province, c.no_pdf) == (1, 1)
    assert s.counts(province="Córdoba").by_municipality == {"Baena": 1}
    assert [r.handle for r in s.reports(province="Córdoba")] == [R1.handle]


def test_filtered_counts_cover_only_that_province(store: Store) -> None:
    s = store
    for r in (R1, R2, R3):
        s.upsert_report(r)
    c = s.counts(province="Córdoba")
    assert c.total == 1
    assert c.by_province == {"Córdoba": 1}
    assert c.by_campaign_year == {2005: 1}
    assert (c.no_province, c.no_pdf) == (0, 0)
    assert c.licences == {"CC-BY": 1}


def test_upsert_replaces_pdfs(store: Store) -> None:
    s = store
    s.upsert_report(R_TWO_PDFS)
    s.upsert_report(replace(R_TWO_PDFS, pdfs=(_PDF_A,)))
    assert s.reports()[0].pdfs == (_PDF_A,)


def test_pending_excludes_ok_and_local_lists_ok(store: Store, tmp_path: Path) -> None:
    store.upsert_report(R1)
    store.upsert_report(R2)
    assert store.pending_pdfs(province="Córdoba") == [("1/1", _PDF_A)]
    assert store.local_pdfs(province="Córdoba") == []
    path = tmp_path / "a.pdf"
    store.set_pdf_status("1/1", _PDF_A.url, "ok", path)
    assert store.pending_pdfs(province="Córdoba") == []
    assert store.local_pdfs(province="Córdoba") == [("1/1", 0, path)]
    assert store.pending_pdfs(province="Sevilla") == [("1/2", _PDF_B)]


def test_failed_pdf_stays_pending(store: Store) -> None:
    store.upsert_report(R1)
    store.set_pdf_status("1/1", _PDF_A.url, "failed", None)
    assert store.pending_pdfs(province="Córdoba") == [("1/1", _PDF_A)]
    assert store.local_pdfs(province="Córdoba") == []


def test_upsert_keeps_download_status_of_unchanged_pdf(store: Store, tmp_path: Path) -> None:
    store.upsert_report(R_TWO_PDFS)
    path = tmp_path / "b.pdf"
    store.set_pdf_status("1/4", _PDF_B.url, "ok", path)
    store.upsert_report(R_TWO_PDFS)
    assert store.local_pdfs(province="Jaén") == [("1/4", 0, path)]
    assert store.pending_pdfs(province="Jaén") == [("1/4", _PDF_A)]
    assert store.reports() == [R_TWO_PDFS]


def test_upsert_drops_status_of_removed_pdf_and_resets_changed_md5(
    store: Store, tmp_path: Path
) -> None:
    store.upsert_report(R_TWO_PDFS)
    store.set_pdf_status("1/4", _PDF_A.url, "ok", tmp_path / "a.pdf")
    store.set_pdf_status("1/4", _PDF_B.url, "ok", tmp_path / "b.pdf")
    changed_b = replace(_PDF_B, md5="cc")
    store.upsert_report(replace(R_TWO_PDFS, pdfs=(changed_b,)))
    assert store.reports()[0].pdfs == (changed_b,)
    assert store.local_pdfs(province="Jaén") == []
    assert store.pending_pdfs(province="Jaén") == [("1/4", changed_b)]


def test_save_pages_replaces_and_orders_by_file_then_page(store: Store) -> None:
    store.upsert_report(R_TWO_PDFS)
    store.save_pages("1/4", 1, [PageText(1, "b1"), PageText(2, "b2")], "good")
    store.save_pages("1/4", 0, [PageText(1, "a1"), PageText(2, "a2")], "good")
    assert [p.text for p in store.pages("1/4")] == ["a1", "a2", "b1", "b2"]
    store.save_pages("1/4", 0, [PageText(1, "new")], "poor")
    assert [p.text for p in store.pages("1/4")] == ["new", "b1", "b2"]


def test_quality_counts_per_file_only_occurring_and_province(store: Store) -> None:
    store.upsert_report(R_TWO_PDFS)
    store.upsert_report(R2)
    store.save_pages("1/4", 0, [PageText(1, "x")], "poor")
    store.save_pages("1/4", 1, [], "unreadable")
    store.save_pages("1/2", 0, [PageText(1, "y")], "good")
    assert store.quality_counts(province="Jaén") == {"poor": 1, "unreadable": 1}
    assert store.quality_counts(province="Sevilla") == {"good": 1}
    assert store.quality_counts(province="Córdoba") == {}


def test_save_pages_with_no_pages_stores_quality_only(store: Store) -> None:
    store.upsert_report(R1)
    store.save_pages("1/1", 0, [], "empty")
    assert store.pages("1/1") == []
    assert store.quality_counts(province="Córdoba") == {"empty": 1}
    assert store.has_text("1/1", 0)
    assert not store.has_text("1/1", 1)


def _with_text(s: Store, report: Report) -> None:
    s.upsert_report(report)
    s.save_pages(report.handle, 0, [PageText(1, "texto")], "good")


def test_unchanged_upsert_keeps_text(store: Store) -> None:
    _with_text(store, R_TWO_PDFS)
    store.upsert_report(R_TWO_PDFS)
    assert store.has_text("1/4", 0)
    assert store.pages("1/4") == [PageText(1, "texto")]


def test_changed_md5_drops_text(store: Store) -> None:
    _with_text(store, R_TWO_PDFS)
    changed = replace(_PDF_B, md5="cc")
    store.upsert_report(replace(R_TWO_PDFS, pdfs=(changed, _PDF_A)))
    assert not store.has_text("1/4", 0)
    assert store.pages("1/4") == []


def test_removed_first_pdf_drops_text(store: Store) -> None:
    _with_text(store, R_TWO_PDFS)
    store.upsert_report(replace(R_TWO_PDFS, pdfs=(_PDF_A,)))
    assert not store.has_text("1/4", 0)
    assert store.pages("1/4") == []


def test_failed_flag_roundtrips_and_page_counts(store: Store) -> None:
    store.upsert_report(R1)
    store.save_pages(
        "1/1",
        0,
        [PageText(1, "texto"), PageText(2, "  "), PageText(3, "", failed=True)],
        "good",
    )
    assert [p.failed for p in store.pages("1/1")] == [False, False, True]
    counts = store.page_counts(province="Córdoba")
    assert (counts.total, counts.empty, counts.failed) == (3, 1, 1)
    other = store.page_counts(province="Sevilla")
    assert (other.total, other.empty, other.failed) == (0, 0, 0)


def test_failed_column_is_added_to_an_existing_database(tmp_path: Path) -> None:
    path = tmp_path / "old.db"
    db = sqlite3.connect(path)
    db.executescript(
        """
        CREATE TABLE reports (handle TEXT PRIMARY KEY, aaa_id TEXT, title TEXT NOT NULL,
            authors TEXT NOT NULL, abstract TEXT, province TEXT, municipality TEXT,
            campaign_year INTEGER, issued_year INTEGER, licence TEXT, handle_url TEXT NOT NULL);
        CREATE TABLE text_files (handle TEXT NOT NULL, file_index INTEGER NOT NULL,
            quality TEXT NOT NULL, PRIMARY KEY (handle, file_index));
        CREATE TABLE pages (handle TEXT NOT NULL, file_index INTEGER NOT NULL,
            page INTEGER NOT NULL, text TEXT NOT NULL,
            PRIMARY KEY (handle, file_index, page));
        INSERT INTO reports VALUES ('1/1', NULL, 't', '[]', NULL, 'Córdoba', NULL, NULL, NULL,
            NULL, 'u');
        INSERT INTO text_files VALUES ('1/1', 0, 'good');
        INSERT INTO pages VALUES ('1/1', 0, 1, 'viejo');
        """
    )
    db.commit()
    db.close()
    for _ in range(2):  # idempotent
        s = Store(path)
        try:
            assert s.pages("1/1") == [PageText(1, "viejo", failed=False)]
        finally:
            s.close()
