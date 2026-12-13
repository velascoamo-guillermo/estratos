from pathlib import Path
from typing import cast

import httpx
import pytest
import respx
from typer.testing import CliRunner

from estratos import cli
from estratos.cli import BASE_URL, app
from estratos.store import Store
from tests.conftest import fixture

runner = CliRunner()


def _instant(seconds: float) -> None:
    pass


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch: pytest.MonkeyPatch) -> None:  # pyright: ignore[reportUnusedFunction]
    monkeypatch.setattr(cli, "_sleep", _instant)


def _total(db: Path) -> int:
    s = Store(db)
    try:
        return s.counts().total
    finally:
        s.close()


@respx.mock
def test_harvest_rerun_after_failure_has_no_duplicates(tmp_path: Path) -> None:
    db = tmp_path / "t.db"
    respx.get(BASE_URL).mock(
        side_effect=[
            httpx.Response(200, content=fixture("xoai_page.xml")),
            *[httpx.Response(503)] * 4,
        ]
    )
    first = runner.invoke(app, ["harvest", "--db", str(db)])
    assert first.exit_code == 1
    assert "harvested=3" in first.output
    assert _total(db) == 3

    respx.reset()
    respx.get(BASE_URL).mock(
        side_effect=[
            httpx.Response(200, content=fixture("xoai_page.xml")),
            httpx.Response(200, content=fixture("xoai_last_page.xml")),
        ]
    )
    second = runner.invoke(app, ["harvest", "--db", str(db)])
    assert second.exit_code == 0
    assert "harvested=4" in second.output
    assert _total(db) == 4


@respx.mock
def test_harvest_sends_user_agent(tmp_path: Path) -> None:
    route = respx.get(BASE_URL).mock(
        return_value=httpx.Response(200, content=fixture("xoai_last_page.xml"))
    )
    result = runner.invoke(app, ["harvest", "--db", str(tmp_path / "t.db")])
    assert result.exit_code == 0
    request = cast(httpx.Request, route.calls[0].request)  # pyright: ignore[reportUnknownMemberType]
    assert request.headers["User-Agent"] == "estratos-harvester"


@pytest.fixture
def harvested_db(tmp_path: Path) -> Path:
    db = tmp_path / "t.db"
    with respx.mock:
        respx.get(BASE_URL).mock(
            side_effect=[
                httpx.Response(200, content=fixture("xoai_page.xml")),
                httpx.Response(200, content=fixture("xoai_last_page.xml")),
            ]
        )
        runner.invoke(app, ["harvest", "--db", str(db)])
    return db


def test_stats_prints_counts(harvested_db: Path) -> None:
    result = runner.invoke(app, ["stats", "--db", str(harvested_db)])
    assert result.exit_code == 0
    assert "total: 4" in result.output
    assert result.output.count("by province:") == 1


def test_stats_province_filters(harvested_db: Path) -> None:
    result = runner.invoke(app, ["stats", "--province", "Córdoba", "--db", str(harvested_db)])
    assert result.exit_code == 0
    assert "total: 1" in result.output
    assert result.output.count("by province:") == 1
    assert "  Córdoba: 1" in result.output
    assert "Sevilla" not in result.output


@respx.mock
def test_harvest_final_line_reports_skips(tmp_path: Path) -> None:
    respx.get(BASE_URL).mock(
        side_effect=[
            httpx.Response(200, content=fixture("xoai_page.xml")),
            httpx.Response(200, content=fixture("xoai_unparseable_page.xml")),
        ]
    )
    result = runner.invoke(app, ["harvest", "--db", str(tmp_path / "t.db")])
    assert result.exit_code == 0
    assert result.output.splitlines()[-1] == "harvested=3 deleted=1 unparseable=1"


def test_stats_on_missing_db_fails_without_creating_it(tmp_path: Path) -> None:
    missing = tmp_path / "nope.db"
    result = runner.invoke(app, ["stats", "--db", str(missing)])
    assert result.exit_code == 1
    assert str(missing) in result.output
    assert not missing.exists()
