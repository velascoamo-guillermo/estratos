import logging
from collections.abc import Callable
from pathlib import Path

import pytest
from fpdf import FPDF
from pypdf import PageObject
from pypdf.errors import LimitReachedError
from typer.testing import CliRunner

from estratos.cli import app
from estratos.models import PageText, PdfFile, Report, TextQuality
from estratos.store import Store
from estratos.text import UnreadablePdf, assess, extract_pages, wordlike_ratio

runner = CliRunner()

SPANISH_PARAGRAPH = (
    "Durante la campaña se excavó un sondeo junto a la muralla romana, donde apareció "
    "un estrato de cenizas con cerámica islámica y restos de fauna. La secuencia "
    "estratigráfica confirma la reocupación del solar en época medieval. "
)


def make_pdf(tmp_path: Path, pages: list[str], name: str = "doc.pdf") -> Path:
    pdf = FPDF()
    pdf.set_font("Helvetica", size=12)
    for text in pages:
        pdf.add_page()
        pdf.multi_cell(0, 6, text)
    path = tmp_path / name
    pdf.output(str(path))
    return path


def make_image_only_pdf(tmp_path: Path) -> Path:
    pdf = FPDF()
    pdf.add_page()
    pdf.rect(20, 20, 100, 60, style="F")
    path = tmp_path / "image-only.pdf"
    pdf.output(str(path))
    return path


def test_extracts_text_per_page_with_numbers(tmp_path: Path) -> None:
    pdf = make_pdf(tmp_path, ["Excavación en la muralla romana.", "Cerámica islámica del siglo X."])
    pages = extract_pages(pdf)
    assert [p.page for p in pages] == [1, 2]
    assert "muralla" in pages[0].text and "islámica" in pages[1].text


def test_wordlike_ratio() -> None:
    assert wordlike_ratio("la muralla romana de Córdoba") == 1.0
    assert wordlike_ratio("ttrgcnc xqzt muralla brrrt") == 0.25


def test_good_text_is_good() -> None:
    assert assess([PageText(1, SPANISH_PARAGRAPH * 3)]) == "good"


def test_garbled_text_is_poor() -> None:
    assert assess([PageText(1, "ttrgcnc xqzt brrrt wqpl " * 30)]) == "poor"


def test_no_pages_is_empty() -> None:
    assert assess([]) == "empty"


def test_pdf_without_text_layer_is_empty(tmp_path: Path) -> None:
    assert assess(extract_pages(make_image_only_pdf(tmp_path))) == "empty"


def test_corrupt_pdf_raises_unreadable(tmp_path: Path) -> None:
    (tmp_path / "bad.pdf").write_bytes(b"not a pdf")
    with pytest.raises(UnreadablePdf):
        extract_pages(tmp_path / "bad.pdf")


def test_missing_file_raises_unreadable(tmp_path: Path) -> None:
    with pytest.raises(UnreadablePdf):
        extract_pages(tmp_path / "gone.pdf")


def test_encrypted_pdf_raises_unreadable(tmp_path: Path) -> None:
    pdf = FPDF()
    pdf.set_font("Helvetica", size=12)
    pdf.add_page()
    pdf.cell(text="Informe cifrado")
    pdf.set_encryption(owner_password="secreto")
    path = tmp_path / "enc.pdf"
    pdf.output(str(path))
    with pytest.raises(UnreadablePdf):
        extract_pages(path)


def _fail_pages(monkeypatch: pytest.MonkeyPatch, failing: Callable[[int], bool]) -> None:
    original = PageObject.extract_text

    def patched(self: PageObject, *args: object, **kwargs: object) -> str:
        if failing(self.page_number or 0):
            raise LimitReachedError("x")
        return original(self, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(PageObject, "extract_text", patched)


def test_page_that_fails_to_extract_becomes_empty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    pdf = make_pdf(tmp_path, ["Primera pagina.", "Segunda pagina.", "Tercera pagina."])
    _fail_pages(monkeypatch, lambda n: n == 1)
    with caplog.at_level(logging.WARNING, logger="estratos.text"):
        pages = extract_pages(pdf)
    assert [p.page for p in pages] == [1, 2, 3]
    assert pages[1].text == "" and pages[1].failed
    assert [p.failed for p in pages] == [False, True, False]
    assert "Primera" in pages[0].text and "Tercera" in pages[2].text
    warnings = [r for r in caplog.records if r.name == "estratos.text"]
    assert len(warnings) == 1
    assert warnings[0].levelno == logging.WARNING
    assert "doc.pdf" in warnings[0].getMessage() and "2" in warnings[0].getMessage()


def test_all_pages_failing_is_unreadable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    pdf = make_pdf(tmp_path, ["Uno.", "Dos."])
    _fail_pages(monkeypatch, lambda n: True)
    with caplog.at_level(logging.WARNING, logger="estratos.text"), pytest.raises(UnreadablePdf):
        extract_pages(pdf)


def _pdf(n: int) -> PdfFile:
    return PdfFile(url=f"https://example.test/{n}.pdf", name=f"{n}.pdf", md5="", size=1)


def _seed(db: Path, paths: list[Path], province: str = "Córdoba") -> None:
    store = Store(db)
    try:
        pdfs = tuple(_pdf(i) for i in range(len(paths)))
        store.upsert_report(
            Report(
                handle="1/1",
                aaa_id=None,
                title="Informe sintetico",
                authors=("Autor Uno",),
                abstract=None,
                province=province,
                municipality=None,
                campaign_year=None,
                issued_year=None,
                licence=None,
                handle_url="https://example.test/handle/1/1",
                pdfs=pdfs,
            )
        )
        for pdf, path in zip(pdfs, paths, strict=True):
            store.set_pdf_status("1/1", pdf.url, "ok", path)
    finally:
        store.close()


def _text(db: Path, *extra: str) -> tuple[int, str]:
    result = runner.invoke(app, ["text", "--province", "Córdoba", "--db", str(db), *extra])
    return result.exit_code, result.output


def _quality(db: Path) -> dict[TextQuality, int]:
    store = Store(db)
    try:
        return dict(store.quality_counts(province="Córdoba"))
    finally:
        store.close()


def test_text_command_continues_past_unreadable(tmp_path: Path) -> None:
    good = make_pdf(tmp_path, [SPANISH_PARAGRAPH * 2], "good.pdf")
    bad = tmp_path / "bad.pdf"
    bad.write_bytes(b"not a pdf")
    db = tmp_path / "t.db"
    _seed(db, [good, bad])
    code, output = _text(db)
    assert code == 0
    assert output.splitlines()[-1] == "good=1 poor=0 empty=0 unreadable=1 missing=0"
    assert _quality(db) == {"good": 1, "unreadable": 1}


def test_text_command_skips_missing_local_file(tmp_path: Path) -> None:
    good = make_pdf(tmp_path, [SPANISH_PARAGRAPH * 2], "good.pdf")
    db = tmp_path / "t.db"
    _seed(db, [tmp_path / "gone.pdf", good])
    code, output = _text(db)
    assert code == 0
    assert output.splitlines()[-1] == "good=1 poor=0 empty=0 unreadable=0 missing=1"
    assert _quality(db) == {"good": 1}


def test_text_force_with_missing_file_keeps_stored_text(tmp_path: Path) -> None:
    doc = make_pdf(tmp_path, [SPANISH_PARAGRAPH * 2], "doc.pdf")
    db = tmp_path / "t.db"
    _seed(db, [doc])
    assert _text(db)[0] == 0
    doc.unlink()
    code, output = _text(db, "--force")
    assert code == 0
    assert output.splitlines()[-1] == "good=0 poor=0 empty=0 unreadable=0 missing=1"
    assert _quality(db) == {"good": 1}
    store = Store(db)
    try:
        assert [p.page for p in store.pages("1/1")] == [1]
    finally:
        store.close()


def test_text_command_stores_pages_and_counts_empty(tmp_path: Path) -> None:
    good = make_pdf(tmp_path, [SPANISH_PARAGRAPH, SPANISH_PARAGRAPH], "good.pdf")
    blank = make_image_only_pdf(tmp_path)
    db = tmp_path / "t.db"
    _seed(db, [blank, good])
    code, output = _text(db)
    assert code == 0
    assert output.splitlines()[-1] == "good=1 poor=0 empty=1 unreadable=0 missing=0"
    store = Store(db)
    try:
        assert [p.page for p in store.pages("1/1")] == [1, 2]
        assert _quality(db) == {"good": 1, "empty": 1}
    finally:
        store.close()


def test_text_command_skips_processed_unless_forced(tmp_path: Path) -> None:
    good = make_pdf(tmp_path, [SPANISH_PARAGRAPH * 2], "good.pdf")
    db = tmp_path / "t.db"
    _seed(db, [good])
    assert _text(db)[1].splitlines()[-1] == "good=1 poor=0 empty=0 unreadable=0 missing=0"
    assert _text(db)[1].splitlines()[-1] == "good=0 poor=0 empty=0 unreadable=0 missing=0"
    assert (
        _text(db, "--force")[1].splitlines()[-1] == "good=1 poor=0 empty=0 unreadable=0 missing=0"
    )


def test_stats_prints_text_quality(tmp_path: Path) -> None:
    good = make_pdf(tmp_path, [SPANISH_PARAGRAPH * 2], "good.pdf")
    db = tmp_path / "t.db"
    _seed(db, [good])
    _text(db)
    result = runner.invoke(app, ["stats", "--province", "Córdoba", "--db", str(db)])
    assert result.exit_code == 0
    assert "text quality:" in result.output
    assert "  good: 1" in result.output
    assert "pages:" in result.output
    assert "  total: 1" in result.output


def test_text_command_keeps_pages_around_a_failing_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    doc = make_pdf(tmp_path, [SPANISH_PARAGRAPH * 3, "pagina de dibujos", SPANISH_PARAGRAPH * 3])
    db = tmp_path / "t.db"
    _seed(db, [doc])
    _fail_pages(monkeypatch, lambda n: n == 1)
    with caplog.at_level(logging.WARNING, logger="estratos.text"):
        code, output = _text(db)
    assert code == 0
    assert output.splitlines()[-1] == "good=1 poor=0 empty=0 unreadable=0 missing=0"
    store = Store(db)
    try:
        pages = store.pages("1/1")
        assert [p.page for p in pages] == [1, 2, 3]
        assert pages[1].text == "" and pages[1].failed
        assert _quality(db) == {"good": 1}
        counts = store.page_counts(province="Córdoba")
        assert (counts.total, counts.empty, counts.failed) == (3, 0, 1)
    finally:
        store.close()
