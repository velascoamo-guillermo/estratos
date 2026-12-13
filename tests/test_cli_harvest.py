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
    assert Store(db).counts().total == 3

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
    assert Store(db).counts().total == 4


@respx.mock
def test_harvest_sends_user_agent(tmp_path: Path) -> None:
    route = respx.get(BASE_URL).mock(
        return_value=httpx.Response(200, content=fixture("xoai_last_page.xml"))
    )
    result = runner.invoke(app, ["harvest", "--db", str(tmp_path / "t.db")])
    assert result.exit_code == 0
    request = cast(httpx.Request, route.calls[0].request)  # pyright: ignore[reportUnknownMemberType]
    assert request.headers["User-Agent"] == "estratos-harvester"


@respx.mock
def test_stats_prints_counts(tmp_path: Path) -> None:
    db = tmp_path / "t.db"
    respx.get(BASE_URL).mock(
        side_effect=[
            httpx.Response(200, content=fixture("xoai_page.xml")),
            httpx.Response(200, content=fixture("xoai_last_page.xml")),
        ]
    )
    runner.invoke(app, ["harvest", "--db", str(db)])
    result = runner.invoke(app, ["stats", "--db", str(db)])
    assert result.exit_code == 0
    assert "total: 4" in result.output
