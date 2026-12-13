import random
from dataclasses import replace
from pathlib import Path

from typer.testing import CliRunner

from estratos.cli import app
from estratos.models import PdfFile, Report, TextQuality
from estratos.sample import pick_sample
from estratos.store import Store

runner = CliRunner()


def _report(n: int, year: int | None, province: str = "Córdoba") -> Report:
    return Report(
        handle=f"1/{n:03d}",
        aaa_id=f"AAA-{n:03d}",
        title=f"Informe sintético {n}",
        authors=("Autora Inventada",),
        abstract=None,
        province=province,
        municipality=f"Municipio {n}",
        campaign_year=year,
        issued_year=None,
        licence=None,
        handle_url=f"https://example.invalid/handle/1/{n:03d}",
        pdfs=(PdfFile(url=f"https://example.invalid/{n}.pdf", name=f"{n}.pdf", md5="", size=1),),
    )


# 2 from the 1980s, 3 from the 1990s, 25 from the 2000s, 10 from the 2010s.
_YEARS = [1985] * 2 + [1995] * 3 + [2005] * 25 + [2015] * 10
REPORTS_40 = [_report(i, y) for i, y in enumerate(_YEARS)]


def test_sample_is_deterministic() -> None:
    assert pick_sample(REPORTS_40, 10) == pick_sample(REPORTS_40, 10)


def test_sample_does_not_depend_on_input_order() -> None:
    shuffled = list(REPORTS_40)
    random.Random(1).shuffle(shuffled)
    assert pick_sample(shuffled, 10) == pick_sample(REPORTS_40, 10)


def test_sample_covers_every_decade_present() -> None:
    picks = pick_sample(REPORTS_40, 10)
    decades = {r.campaign_year // 10 for r in picks if r.campaign_year is not None}
    assert decades == {198, 199, 200, 201}


def test_sample_takes_round_robin_oldest_first() -> None:
    years = [r.campaign_year for r in pick_sample(REPORTS_40, 6)]
    assert years == [1985, 1995, 2005, 2015, 1985, 1995]


def test_sample_smaller_pool_returns_all() -> None:
    assert len(pick_sample(REPORTS_40[:4], 10)) == 4


def test_sample_has_no_duplicates_and_respects_n() -> None:
    picks = pick_sample(REPORTS_40, 10)
    assert len(picks) == 10
    assert len({r.handle for r in picks}) == 10


def test_sample_uses_undated_reports_only_when_others_run_out() -> None:
    undated = [_report(100 + i, None) for i in range(3)]
    dated = REPORTS_40[:4]
    assert all(r.campaign_year is not None for r in pick_sample(dated + undated, 4))
    assert len(pick_sample(dated + undated, 6)) == 6
    assert [r.campaign_year for r in pick_sample(dated + undated, 6)][4:] == [None, None]


def test_sample_different_seed_changes_picks() -> None:
    assert pick_sample(REPORTS_40, 10, seed=1) != pick_sample(REPORTS_40, 10, seed=2)


def _seed(db: Path, tmp_path: Path, files: dict[str, list[tuple[str, TextQuality]]]) -> None:
    """files maps handle -> [(pdf status, text quality)] per PDF."""
    store = Store(db)
    try:
        for n, (handle, pdfs) in enumerate(files.items()):
            pdf_files = tuple(
                PdfFile(url=f"https://example.invalid/{n}-{i}.pdf", name="a.pdf", md5="", size=1)
                for i in range(len(pdfs))
            )
            report = replace(_report(n, 1995), handle=handle, pdfs=pdf_files)
            store.upsert_report(report)
            for i, (status, quality) in enumerate(pdfs):
                path = tmp_path / f"{n}-{i}.pdf"
                if status == "ok":
                    store.set_pdf_status(handle, report.pdfs[i].url, "ok", path)
                    store.save_pages(handle, i, [], quality)
                elif status == "failed":
                    store.set_pdf_status(handle, report.pdfs[i].url, "failed", None)
    finally:
        store.close()


def _sample(db: Path, *extra: str) -> str:
    result = runner.invoke(
        app, ["sample", "--province", "Córdoba", "--n", "10", "--db", str(db), *extra]
    )
    assert result.exit_code == 0, result.output
    return result.output


def test_sample_command_prints_eligible_report(tmp_path: Path) -> None:
    db = tmp_path / "t.db"
    _seed(db, tmp_path, {"1/900": [("ok", "good")]})
    fields = _sample(db).strip().split("\t")
    assert fields == ["1/900", "AAA-000", "1995", "Municipio 0", str(tmp_path / "0-0.pdf")]


def test_sample_command_skips_poor_and_incomplete_reports(tmp_path: Path) -> None:
    db = tmp_path / "t.db"
    _seed(
        db,
        tmp_path,
        {
            "1/901": [("ok", "good"), ("ok", "poor")],
            "1/902": [("ok", "good"), ("failed", "good")],
            "1/903": [("ok", "poor")],
            "1/904": [("ok", "good")],
        },
    )
    out = _sample(db)
    assert "1/904" in out
    assert not any(h in out for h in ("1/901", "1/902", "1/903"))


def test_sample_command_quality_option(tmp_path: Path) -> None:
    db = tmp_path / "t.db"
    _seed(db, tmp_path, {"1/905": [("ok", "poor")]})
    assert _sample(db).strip() == ""
    assert "1/905" in _sample(db, "--quality", "poor")
