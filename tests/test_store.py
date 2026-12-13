from dataclasses import replace

from estratos.models import PdfFile, Report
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
