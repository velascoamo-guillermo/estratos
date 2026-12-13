from estratos.oai import _year, parse_xoai_page, parse_xoai_page_detailed  # pyright: ignore[reportPrivateUsage]
from tests.conftest import fixture


def test_parses_full_record() -> None:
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


def test_keeps_every_original_pdf() -> None:
    assert len(parse_xoai_page(fixture("xoai_page.xml"))[0][1].pdfs) == 2


def test_record_without_pdf_or_province_is_kept() -> None:
    r = parse_xoai_page(fixture("xoai_page.xml"))[0][2]
    assert r.pdfs == () and r.province is None
    assert r.campaign_year is None  # non-numeric year


def test_deleted_records_are_skipped() -> None:
    assert len(parse_xoai_page(fixture("xoai_page.xml"))[0]) == 3


def test_last_page_has_no_token() -> None:
    assert parse_xoai_page(fixture("xoai_last_page.xml"))[1] is None


def test_detailed_counts_deleted_records() -> None:
    page = parse_xoai_page_detailed(fixture("xoai_page.xml"))
    assert (len(page.reports), page.token) == (3, "tok123")
    assert (page.deleted, page.unparseable) == (1, 0)


def test_detailed_counts_record_without_handle_as_unparseable() -> None:
    page = parse_xoai_page_detailed(fixture("xoai_unparseable_page.xml"))
    assert page.reports == []
    assert (page.deleted, page.unparseable) == (0, 1)


def test_year_rejects_non_ascii_digits() -> None:
    assert _year("²") is None
    assert _year("2005") == 2005


def test_pdf_size_with_non_ascii_digit_does_not_crash() -> None:
    xml = fixture("xoai_page.xml").replace(
        b'<field name="size">1234</field>', '<field name="size">²</field>'.encode()
    )
    reports, _ = parse_xoai_page(xml)
    assert [p.size for p in reports[0].pdfs] == [0]
