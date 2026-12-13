import json
import random
from dataclasses import replace
from pathlib import Path

from typer.testing import CliRunner

from estratos.cli import app
from estratos.keysplit import KeySplit, pick_key_split
from estratos.models import PdfFile, Report
from estratos.store import Store

runner = CliRunner()


def _report(n: int, year: int | None, urban: bool) -> Report:
    return Report(
        handle=f"1/{n:03d}",
        aaa_id=f"AAA-{n:03d}",
        title=f"Informe sintético {n}",
        authors=("Autora Inventada",),
        abstract=None,
        province="Córdoba",
        municipality="Córdoba" if urban else f"Municipio {n}",
        campaign_year=year,
        issued_year=None,
        licence=None,
        handle_url=f"https://example.invalid/handle/1/{n:03d}",
        pdfs=(PdfFile(url=f"https://example.invalid/{n}.pdf", name=f"{n}.pdf", md5="", size=1),),
    )


def _pool() -> list[Report]:
    """Four decades, each with urban and rural reports, 12 per decade."""
    reports: list[Report] = []
    n = 0
    for year in (1985, 1995, 2005, 2015):
        for k in range(12):
            reports.append(_report(n, year, urban=k % 2 == 0))
            n += 1
    return reports


POOL = _pool()
BY_HANDLE = {r.handle: r for r in POOL}


def _decades(handles: list[str]) -> set[int]:
    return {(BY_HANDLE[h].campaign_year or 0) // 10 for h in handles}


def test_sizes_default_to_10_and_20() -> None:
    split = pick_key_split(POOL, exclude=set())
    assert (len(split.dev), len(split.heldout)) == (10, 20)


def test_deterministic_for_seed() -> None:
    assert pick_key_split(POOL, exclude=set()) == pick_key_split(POOL, exclude=set())


def test_different_seed_changes_split() -> None:
    assert pick_key_split(POOL, exclude=set(), seed=1) != pick_key_split(
        POOL, exclude=set(), seed=2
    )


def test_independent_of_input_order() -> None:
    shuffled = list(POOL)
    random.Random(5).shuffle(shuffled)
    assert pick_key_split(shuffled, exclude=set()) == pick_key_split(POOL, exclude=set())


def test_sets_are_disjoint_and_duplicate_free() -> None:
    split = pick_key_split(POOL, exclude=set())
    assert len(set(split.dev) | set(split.heldout)) == 30


def test_excluded_handles_are_never_picked() -> None:
    first = pick_key_split(POOL, exclude=set())
    exclude = set(first.dev[:5]) | set(first.heldout[:5])
    again = pick_key_split(POOL, exclude=exclude)
    assert not exclude & (set(again.dev) | set(again.heldout))
    assert len(again.dev) + len(again.heldout) == 30


def test_every_decade_appears_in_both_sets() -> None:
    split = pick_key_split(POOL, exclude=set())
    assert _decades(split.dev) == {198, 199, 200, 201}
    assert _decades(split.heldout) == {198, 199, 200, 201}


def test_urban_and_rural_both_present_in_each_set() -> None:
    split = pick_key_split(POOL, exclude=set())
    for handles in (split.dev, split.heldout):
        urban = {BY_HANDLE[h].municipality == "Córdoba" for h in handles}
        assert urban == {True, False}


def test_undated_reports_are_never_picked() -> None:
    undated = [_report(500 + i, None, urban=True) for i in range(10)]
    split = pick_key_split(POOL + undated, exclude=set())
    assert not {r.handle for r in undated} & set(split.dev + split.heldout)


def test_small_pool_returns_what_exists() -> None:
    split = pick_key_split(POOL[:5], exclude=set())
    assert len(split.dev) + len(split.heldout) == 5


def _seed_db(db: Path, tmp_path: Path) -> None:
    store = Store(db)
    try:
        for r in POOL:
            store.upsert_report(r)
            path = tmp_path / f"{r.handle.replace('/', '_')}.pdf"
            store.set_pdf_status(r.handle, r.pdfs[0].url, "ok", path)
            store.save_pages(r.handle, 0, [], "good")
        poor = replace(_report(900, 1995, True), handle="1/900")
        store.upsert_report(poor)
        store.set_pdf_status("1/900", poor.pdfs[0].url, "ok", tmp_path / "p.pdf")
        store.save_pages("1/900", 0, [], "poor")
    finally:
        store.close()


def _run(db: Path, out: Path, exclude_file: Path, *extra: str) -> tuple[int, str]:
    result = runner.invoke(
        app,
        [
            "key-split", "--province", "Córdoba", "--db", str(db), "--out", str(out),
            "--exclude-file", str(exclude_file), *extra,
        ],
    )  # fmt: skip
    return result.exit_code, result.output


def test_command_writes_json_with_handles_only(tmp_path: Path) -> None:
    db, out, ex = tmp_path / "t.db", tmp_path / "split.json", tmp_path / "ex.txt"
    _seed_db(db, tmp_path)
    ex.write_text("1/000\n1/001\n")
    code, output = _run(db, out, ex)
    assert code == 0, output
    data = json.loads(out.read_text())
    assert set(data) == {"seed", "created", "province", "dev", "heldout"}
    assert data["seed"] == 29 and data["province"] == "Córdoba"
    assert len(data["dev"]) == 10 and len(data["heldout"]) == 20
    picked = set(data["dev"]) | set(data["heldout"])
    assert not picked & {"1/000", "1/001", "1/900"}


def test_command_refuses_to_overwrite_without_force(tmp_path: Path) -> None:
    db, out, ex = tmp_path / "t.db", tmp_path / "split.json", tmp_path / "ex.txt"
    _seed_db(db, tmp_path)
    ex.write_text("")
    assert _run(db, out, ex)[0] == 0
    before = out.read_text()
    code, _ = _run(db, out, ex, "--seed", "3")
    assert code != 0
    assert out.read_text() == before
    assert _run(db, out, ex, "--seed", "3", "--force")[0] == 0
    assert json.loads(out.read_text())["seed"] == 3


def test_keysplit_type_is_exported() -> None:
    assert KeySplit(dev=["a"], heldout=["b"]).dev == ["a"]
