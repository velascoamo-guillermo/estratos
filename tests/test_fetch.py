import hashlib
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import httpx
import pytest
import respx
from typer.testing import CliRunner

from estratos import cli
from estratos.cli import app
from estratos.fetch import download_pdf
from estratos.models import PdfFile, Report
from estratos.store import Store

runner = CliRunner()

BODY = b"%PDF-1.4 synthetic body"
URL = "https://files.example.test/a.pdf"


def _pdf(url: str, body: bytes = BODY, *, md5: str | None = None) -> PdfFile:
    digest = hashlib.md5(body).hexdigest() if md5 is None else md5
    return PdfFile(url=url, name=url.rsplit("/", 1)[-1], md5=digest, size=len(body))


PDF = _pdf(URL)


@pytest.fixture
def client() -> Iterator[httpx.Client]:
    with httpx.Client() as c:
        yield c


@respx.mock
def test_downloads_and_verifies(client: httpx.Client, tmp_path: Path) -> None:
    respx.get(URL).mock(return_value=httpx.Response(200, content=BODY))
    dest = tmp_path / "a.pdf"
    assert download_pdf(client, PDF, dest) is True
    assert dest.read_bytes() == BODY
    assert not dest.with_suffix(".part").exists()


@respx.mock
def test_md5_mismatch_discards_file(client: httpx.Client, tmp_path: Path) -> None:
    respx.get(URL).mock(return_value=httpx.Response(200, content=BODY))
    dest = tmp_path / "a.pdf"
    assert download_pdf(client, replace(PDF, md5="0" * 32), dest) is False
    assert not dest.exists()
    assert not dest.with_suffix(".part").exists()


@respx.mock
def test_http_error_returns_false(client: httpx.Client, tmp_path: Path) -> None:
    respx.get(URL).mock(return_value=httpx.Response(404))
    dest = tmp_path / "a.pdf"
    assert download_pdf(client, PDF, dest) is False
    assert not dest.exists()
    assert not dest.with_suffix(".part").exists()


@respx.mock
def test_network_error_returns_false(client: httpx.Client, tmp_path: Path) -> None:
    respx.get(URL).mock(side_effect=httpx.ConnectError("boom"))
    assert download_pdf(client, PDF, tmp_path / "a.pdf") is False


@respx.mock
def test_existing_good_file_is_not_downloaded_again(client: httpx.Client, tmp_path: Path) -> None:
    route = respx.get(URL).mock(return_value=httpx.Response(500))
    dest = tmp_path / "a.pdf"
    dest.write_bytes(BODY)
    assert download_pdf(client, PDF, dest) is True
    assert route.call_count == 0


@respx.mock
def test_existing_corrupt_file_is_replaced(client: httpx.Client, tmp_path: Path) -> None:
    respx.get(URL).mock(return_value=httpx.Response(200, content=BODY))
    dest = tmp_path / "a.pdf"
    dest.write_bytes(b"truncated")
    assert download_pdf(client, PDF, dest) is True
    assert dest.read_bytes() == BODY


@respx.mock
def test_empty_md5_accepts_non_empty_download(client: httpx.Client, tmp_path: Path) -> None:
    respx.get(URL).mock(return_value=httpx.Response(200, content=BODY))
    dest = tmp_path / "a.pdf"
    assert download_pdf(client, replace(PDF, md5=""), dest) is True
    assert dest.read_bytes() == BODY


@respx.mock
def test_empty_md5_rejects_empty_download(client: httpx.Client, tmp_path: Path) -> None:
    respx.get(URL).mock(return_value=httpx.Response(200, content=b""))
    dest = tmp_path / "a.pdf"
    assert download_pdf(client, replace(PDF, md5=""), dest) is False
    assert not dest.exists()


# --- fetch-pdfs command ---------------------------------------------------

DB_NAME = "t.db"


def _report(handle: str, *pdfs: PdfFile, province: str = "Córdoba") -> Report:
    return Report(
        handle=handle,
        aaa_id=None,
        title="Informe sintetico",
        authors=("Autor Uno",),
        abstract=None,
        province=province,
        municipality=None,
        campaign_year=None,
        issued_year=None,
        licence=None,
        handle_url=f"https://example.test/handle/{handle}",
        pdfs=pdfs,
    )


@pytest.fixture
def sleeps(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    calls: list[float] = []
    monkeypatch.setattr(cli, "_sleep", calls.append)
    return calls


def _seed(tmp_path: Path, *reports: Report) -> Path:
    db = tmp_path / DB_NAME
    s = Store(db)
    try:
        for r in reports:
            s.upsert_report(r)
    finally:
        s.close()
    return db


def _fetch(db: Path, out: Path, *extra: str) -> "tuple[int, str]":
    result = runner.invoke(
        app, ["fetch-pdfs", "--province", "Córdoba", "--db", str(db), "--dir", str(out), *extra]
    )
    return result.exit_code, result.output


A = _pdf("https://files.example.test/A.pdf", b"body-a")
B = _pdf("https://files.example.test/B.pdf", b"body-b")
C1 = _pdf("https://files.example.test/C1.pdf", b"body-c1")
C2 = _pdf("https://files.example.test/C2.pdf", b"body-c2")


def _mock_all() -> None:
    respx.get(A.url).mock(return_value=httpx.Response(200, content=b"body-a"))
    respx.get(B.url).mock(return_value=httpx.Response(404))
    respx.get(C1.url).mock(return_value=httpx.Response(200, content=b"body-c1"))
    respx.get(C2.url).mock(return_value=httpx.Response(200, content=b"body-c2"))


@respx.mock
def test_fetch_pdfs_marks_status_and_continues(tmp_path: Path, sleeps: list[float]) -> None:
    db = _seed(tmp_path, _report("1/A", A), _report("1/B", B), _report("1/C", C1, C2))
    _mock_all()
    out = tmp_path / "pdfs"
    code, output = _fetch(db, out)
    assert code == 0
    assert "ok=3 failed=1 unverified=0" in output.splitlines()[-1]
    assert sorted(p.name for p in out.iterdir()) == ["1_A__1.pdf", "1_C__1.pdf", "1_C__2.pdf"]
    assert (out / "1_C__2.pdf").read_bytes() == b"body-c2"
    s = Store(db)
    try:
        assert s.pending_pdfs(province="Córdoba") == [("1/B", B)]
        assert [(h, i, p.name) for h, i, p in s.local_pdfs(province="Córdoba")] == [
            ("1/A", 0, "1_A__1.pdf"),
            ("1/C", 0, "1_C__1.pdf"),
            ("1/C", 1, "1_C__2.pdf"),
        ]
    finally:
        s.close()
    assert sleeps == [1.0, 1.0, 1.0]


@respx.mock
def test_fetch_pdfs_rerun_retries_only_failed(tmp_path: Path, sleeps: list[float]) -> None:
    db = _seed(tmp_path, _report("1/A", A), _report("1/B", B))
    _mock_all()
    out = tmp_path / "pdfs"
    _fetch(db, out)
    respx.reset()
    route_a = respx.get(A.url).mock(return_value=httpx.Response(200, content=b"body-a"))
    respx.get(B.url).mock(return_value=httpx.Response(200, content=b"body-b"))
    code, output = _fetch(db, out)
    assert code == 0
    assert output.splitlines()[-1] == "ok=1 failed=0 unverified=0"
    assert route_a.call_count == 0


@respx.mock
def test_fetch_pdfs_limit_caps_attempts(tmp_path: Path, sleeps: list[float]) -> None:
    db = _seed(tmp_path, _report("1/A", A), _report("1/C", C1, C2))
    _mock_all()
    out = tmp_path / "pdfs"
    code, output = _fetch(db, out, "--limit", "2")
    assert code == 0
    assert output.splitlines()[-1] == "ok=2 failed=0 unverified=0"
    assert sorted(p.name for p in out.iterdir()) == ["1_A__1.pdf", "1_C__1.pdf"]
    assert sleeps == [1.0]


@respx.mock
def test_fetch_pdfs_counts_unverified(tmp_path: Path, sleeps: list[float]) -> None:
    no_sum = replace(A, md5="")
    db = _seed(tmp_path, _report("1/A", no_sum), _report("1/C", C1))
    _mock_all()
    code, output = _fetch(db, tmp_path / "pdfs")
    assert code == 0
    assert output.splitlines()[-1] == "ok=2 failed=0 unverified=1"


@respx.mock
def test_fetch_pdfs_uses_position_in_report_and_province(
    tmp_path: Path, sleeps: list[float]
) -> None:
    other = _report("2/X", _pdf("https://files.example.test/X.pdf"), province="Sevilla")
    db = _seed(tmp_path, _report("1/C", C1, C2), other)
    _mock_all()
    s = Store(db)
    try:
        s.set_pdf_status("1/C", C1.url, "ok", tmp_path / "pdfs" / "1_C__1.pdf")
    finally:
        s.close()
    out = tmp_path / "pdfs"
    code, output = _fetch(db, out)
    assert code == 0
    assert output.splitlines()[-1] == "ok=1 failed=0 unverified=0"
    assert [p.name for p in out.iterdir()] == ["1_C__2.pdf"]


@respx.mock
def test_fetch_pdfs_stores_absolute_local_path(
    tmp_path: Path, sleeps: list[float], monkeypatch: pytest.MonkeyPatch
) -> None:
    db = _seed(tmp_path, _report("1/A", A))
    _mock_all()
    monkeypatch.chdir(tmp_path)
    code, _ = _fetch(db, Path("rel-pdfs"))
    assert code == 0
    s = Store(db)
    try:
        [(_, _, path)] = s.local_pdfs(province="Córdoba")
    finally:
        s.close()
    assert path.is_absolute()
    assert path == (tmp_path / "rel-pdfs" / "1_A__1.pdf").resolve()
