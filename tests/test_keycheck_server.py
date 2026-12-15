"""The key-check server: local only, read only. Synthetic data throughout."""

import http.client
import json
import threading
from collections.abc import Iterator
from dataclasses import dataclass
from importlib import resources
from pathlib import Path

import httpx
import pytest
from typer.testing import CliRunner

from estratos import cli
from estratos.keycheck import FULL_CHECK_SEED, ReportState, choose_full_check, load_key_reports
from estratos.keycheck_server import (
    STATIC_FILES,
    KeyCheckServer,
    ServerSetupError,
    make_server,
)
from estratos.models import PdfFile, Report
from estratos.store import Store
from tests.test_keycheck import _make  # pyright: ignore[reportPrivateUsage]

HANDLES = ["9/1", "9/2", "9/3"]
PROVINCE = "Provincia Inventada"
PDF_BYTES = b"%PDF-1.4 synthetic one"
PDF_BYTES_2 = b"%PDF-1.4 synthetic two"
OUTSIDE_BYTES = b"%PDF-1.4 outside the pdf folder"
runner = CliRunner()


@dataclass
class Env:
    server: KeyCheckServer
    client: httpx.Client
    base: str
    port: int
    tmp: Path
    outside: Path


def _report(handle: str, pdfs: int) -> Report:
    return Report(
        handle=handle,
        aaa_id=None,
        title="Informe inventado",
        authors=("Autora Inventada",),
        abstract=None,
        province=PROVINCE,
        municipality=None,
        campaign_year=2001,
        issued_year=2003,
        licence=None,
        handle_url=f"https://example.invalid/{handle}",
        pdfs=tuple(
            PdfFile(
                url=f"https://example.invalid/{handle}/{i}.pdf", name=f"{i}.pdf", md5="x", size=1
            )
            for i in range(pdfs)
        ),
    )


def _build_inputs(tmp: Path) -> tuple[Path, Path, Path]:
    """The db, the split and the drafts folder, for three made-up reports."""
    drafts, split = _make(tmp, HANDLES)
    split.write_text(json.dumps({"province": PROVINCE, "dev": HANDLES[:1], "heldout": HANDLES[1:]}))
    pdf_dir = tmp / "pdfs"
    pdf_dir.mkdir()
    db = tmp / "t.db"
    store = Store(db)
    try:
        for handle, count in (("9/1", 2), ("9/2", 1), ("9/3", 1)):
            report = _report(handle, count)
            store.upsert_report(report)
            for i, pdf in enumerate(report.pdfs):
                path = pdf_dir / f"{handle.replace('/', '_')}-{i}.pdf"
                if handle != "9/3":  # 9/3 is listed in the db but its file is gone
                    path.write_bytes(PDF_BYTES if i == 0 else PDF_BYTES_2)
                store.set_pdf_status(handle, pdf.url, "ok", path)
    finally:
        store.close()
    return db, split, drafts


def _start(tmp: Path) -> Iterator[Env]:
    db, split, drafts = _build_inputs(tmp)
    (tmp / "outside.pdf").write_bytes(OUTSIDE_BYTES)
    server = make_server(
        db=db,
        drafts=drafts,
        split=split,
        state=tmp / "check" / "state.json",
        full_check=tmp / "kept" / "full-check.json",
        key_out=tmp / "key.json",
        log_out=tmp / "decisions.json",
        port=0,
    )
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{port}"
    client = httpx.Client(base_url=base)
    try:
        yield Env(server, client, base, port, tmp, tmp / "outside.pdf")
    finally:
        client.close()
        server.shutdown()
        server.server_close()
        thread.join()


@pytest.fixture
def env(tmp_path: Path) -> Iterator[Env]:
    yield from _start(tmp_path)


def raw_get(env: Env, path: str, headers: dict[str, str] | None = None) -> tuple[int, bytes]:
    """A GET with the path exactly as given (no client-side normalisation)."""
    conn = http.client.HTTPConnection("127.0.0.1", env.port, timeout=5)
    try:
        conn.putrequest("GET", path, skip_host=True)
        for name, value in {"Host": f"127.0.0.1:{env.port}", **(headers or {})}.items():
            conn.putheader(name, value)
        conn.endheaders()
        response = conn.getresponse()
        return response.status, response.read()
    finally:
        conn.close()


# ---------------------------------------------------------------- binding and headers


def test_binds_to_loopback_only(env: Env) -> None:
    assert env.server.server_address[0] == "127.0.0.1"


def test_foreign_host_header_is_refused(env: Env) -> None:
    for host in ("evil.example", "evil.example:80", f"evil.example:{env.port}", "127.0.0.1"):
        assert env.client.get("/api/reports", headers={"Host": host}).status_code == 403
    assert raw_get(env, "/", {"Host": "rebind.example"})[0] == 403


def test_loopback_and_localhost_hosts_are_accepted(env: Env) -> None:
    for host in (f"127.0.0.1:{env.port}", f"localhost:{env.port}"):
        assert env.client.get("/api/reports", headers={"Host": host}).status_code == 200


def test_post_needs_json_content_type(env: Env) -> None:
    assert env.client.post("/api/reports", content=b"{}").status_code == 415
    text = env.client.post("/api/reports", content=b"{}", headers={"Content-Type": "text/plain"})
    assert text.status_code == 415
    form = env.client.post("/api/reports", data={"a": "b"})
    assert form.status_code == 415


def test_post_with_foreign_origin_is_refused(env: Env) -> None:
    for origin in ("http://evil.example", f"http://evil.example:{env.port}", "null"):
        response = env.client.post("/api/reports", json={}, headers={"Origin": origin})
        assert response.status_code == 403


def test_post_with_own_origin_passes_the_checks(env: Env) -> None:
    for origin in (f"http://127.0.0.1:{env.port}", f"http://localhost:{env.port}"):
        response = env.client.post("/api/reports", json={}, headers={"Origin": origin})
        assert response.status_code == 405  # no write routes yet; the checks did not stop it
    assert env.client.post("/api/reports", json={}).status_code == 405  # no Origin at all


# ---------------------------------------------------------------- static files


def test_every_allowlisted_asset_loads_from_the_package(env: Env) -> None:
    assert set(STATIC_FILES) == {"/", "/app.js", "/app.css"}
    for url, (name, content_type) in STATIC_FILES.items():
        packaged = (resources.files("estratos") / "keycheck_static" / name).read_bytes()
        assert packaged
        response = env.client.get(url)
        assert response.status_code == 200
        assert response.headers["content-type"].startswith(content_type)
        assert response.content == packaged


def test_static_ignores_a_query_string(env: Env) -> None:
    assert env.client.get("/app.js?nonce=123").status_code == 200


@pytest.mark.parametrize(
    "path",
    [
        "/index.html",
        "/static/app.js",
        "/../pyproject.toml",
        "/%2e%2e/pyproject.toml",
        "/..%2fpyproject.toml",
        "/app.js/../../pyproject.toml",
        "//etc/passwd",
        "/etc/passwd",
        "/keycheck_static/app.js",
        "/app.py",
        "/nothing",
    ],
)
def test_other_paths_are_404(env: Env, path: str) -> None:
    status, _ = raw_get(env, path)
    assert status == 404


# ---------------------------------------------------------------- pdf


def test_pdf_is_served_inline_for_a_db_listed_file(env: Env) -> None:
    first = env.client.get("/pdf/0/0")
    assert first.status_code == 200
    assert first.headers["content-type"] == "application/pdf"
    assert first.headers["content-disposition"].startswith("inline")
    assert first.content == PDF_BYTES
    assert env.client.get("/pdf/0/1").content == PDF_BYTES_2
    assert env.client.get("/pdf/1/0?nonce=7").content == PDF_BYTES


def test_pdf_unknown_or_missing_is_404(env: Env) -> None:
    for path in (
        "/pdf/0/2",
        "/pdf/3/0",
        "/pdf/99/0",
        "/pdf/2/0",
        "/pdf/0/-1",
        "/pdf/a/0",
        "/pdf/0",
    ):
        assert env.client.get(path).status_code == 404, path


def test_only_db_listed_files_are_reachable(env: Env) -> None:
    for path in (
        "/pdf/0/../../outside.pdf",
        "/pdf/0/..%2f..%2foutside.pdf",
        "/pdf/%2e%2e/outside.pdf",
        f"/pdf/0/{env.outside}",
        "/pdf/0/%2Fpdfs%2F9_1-0.pdf",
        "/pdfs/9_1-0.pdf",
        "/outside.pdf",
    ):
        status, body = raw_get(env, path)
        assert status == 404, path
        assert OUTSIDE_BYTES not in body


# ---------------------------------------------------------------- api


def test_reports_list(env: Env) -> None:
    body = env.client.get("/api/reports").json()
    reports = load_key_reports(
        env.tmp / "split.json",
        env.tmp / "drafts",
        json.loads((env.tmp / "kept" / "full-check.json").read_text())["handles"],
    )
    assert [r["handle"] for r in body] == HANDLES
    assert [r["index"] for r in body] == [0, 1, 2]
    assert [r["split"] for r in body] == ["dev", "heldout", "heldout"]
    assert all(r["full_check"] is True for r in body)  # 3 reports: all of them are drawn
    assert all(r["done"] is False for r in body)
    assert [r["pending"] for r in body] == [len(_pending(reports[i])) for i in range(3)]
    assert body[0]["pending"] > 2  # disagreements plus pin and catalogue


def _pending(report: object) -> list[str]:
    from estratos.keycheck import KeyReport, pending

    assert isinstance(report, KeyReport)
    return pending(report, ReportState())


def test_report_detail(env: Env) -> None:
    detail = env.client.get("/api/reports/0").json()
    assert detail["index"] == 0 and detail["handle"] == "9/1" and detail["split"] == "dev"
    assert detail["full_check"] is True and detail["done"] is False
    assert detail["groups"] == ["single", "techniques", "periods", "structures", "finds"]
    assert detail["files"] == [{"n": 0, "name": "9_1-0.pdf"}, {"n": 1, "name": "9_1-1.pdf"}]
    diffs = {d["key"]: d for d in detail["diffs"]}
    assert diffs["municipality"]["status"] == "differ"
    assert diffs["municipality"]["a"]["value"] == "Valor Secreto A"
    assert diffs["municipality"]["b"]["value"] == "Valor Secreto B"
    assert diffs["municipality"]["a"]["page"] == 3
    assert diffs["modality"]["status"] == "only_b"
    assert diffs["modality"]["a"] is None
    assert diffs["cause"]["status"] == "only_a"
    assert detail["payloads"]["a"]["municipality"]["value"] == "Valor Secreto A"
    assert detail["payloads"]["b"]["municipality"]["value"] == "Valor Secreto B"
    assert "quote" in detail["payloads"]["a"]["municipality"]
    assert detail["decisions"] == {} and detail["pin"] is None and detail["catalogue"] is None
    assert "pin" in detail["pending"] and "catalogue" in detail["pending"]
    assert "municipality" in detail["pending"]
    period = detail["labels"]["Period"]["roman"]
    assert period == {"es": "Romano", "en": "Roman"}


def test_report_detail_unknown_index_is_404(env: Env) -> None:
    for path in ("/api/reports/3", "/api/reports/-1", "/api/reports/x", "/api/reports/0/1"):
        assert env.client.get(path).status_code == 404, path


def test_resumes_on_the_first_report_that_is_not_done(env: Env) -> None:
    state: dict[str, object] = {
        "version": 1,
        "reports": {"9/1": {"decisions": {}, "pin": None, "catalogue": None, "done": True}},
    }
    (env.tmp / "check").mkdir(exist_ok=True)
    (env.tmp / "check" / "state.json").write_text(json.dumps(state))
    body = env.client.get("/api/reports").json()
    assert [r["done"] for r in body] == [True, False, False]
    assert env.client.get("/api/reports/0").json()["done"] is True


def test_only_full_check_json_is_written(env: Env) -> None:
    env.client.get("/api/reports")
    env.client.get("/api/reports/0")
    env.client.get("/pdf/0/0")
    assert sorted(p.name for p in (env.tmp / "kept").iterdir()) == ["full-check.json"]
    assert not (env.tmp / "check").exists()  # the state file's folder is not touched
    assert not (env.tmp / "key.json").exists() and not (env.tmp / "decisions.json").exists()


# ---------------------------------------------------------------- setup errors and cli


def test_make_server_names_what_is_missing(tmp_path: Path) -> None:
    db, split, drafts = _build_inputs(tmp_path)

    def start(db: Path, drafts: Path, split: Path) -> KeyCheckServer:
        return make_server(
            db=db,
            drafts=drafts,
            split=split,
            state=tmp_path / "s" / "state.json",
            full_check=tmp_path / "s" / "full-check.json",
            key_out=tmp_path / "k.json",
            log_out=tmp_path / "d.json",
            port=0,
        )

    with pytest.raises(ServerSetupError, match="database"):
        start(tmp_path / "none.db", drafts, split)
    with pytest.raises(ServerSetupError, match="split"):
        start(db, drafts, tmp_path / "none.json")
    with pytest.raises(ServerSetupError, match="drafts"):
        start(db, tmp_path / "none", split)
    assert not (tmp_path / "none.db").exists()  # a missing db is not created


def _args(tmp: Path, db: Path, split: Path, drafts: Path) -> list[str]:
    return [
        "key-check",
        "--db", str(db),
        "--split", str(split),
        "--drafts", str(drafts),
        "--state", str(tmp / "check" / "state.json"),
        "--full-check", str(tmp / "kept" / "full-check.json"),
        "--key-out", str(tmp / "key.json"),
        "--log-out", str(tmp / "decisions.json"),
        "--port", "0",
        "--no-browser",
    ]  # fmt: skip


def test_cli_exits_1_when_inputs_are_missing(tmp_path: Path) -> None:
    db, split, drafts = _build_inputs(tmp_path)
    for label, args in (
        ("database", _args(tmp_path, tmp_path / "none.db", split, drafts)),
        ("split", _args(tmp_path, db, tmp_path / "none.json", drafts)),
        ("drafts", _args(tmp_path, db, split, tmp_path / "none")),
    ):
        result = runner.invoke(cli.app, args)
        assert result.exit_code == 1, label
        assert label in result.output


def test_cli_has_no_host_option(tmp_path: Path) -> None:
    db, split, drafts = _build_inputs(tmp_path)
    result = runner.invoke(cli.app, [*_args(tmp_path, db, split, drafts), "--host", "0.0.0.0"])
    assert result.exit_code == 2


def test_cli_prints_url_and_stops_cleanly_on_ctrl_c(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def interrupt(self: KeyCheckServer, poll_interval: float = 0.5) -> None:
        raise KeyboardInterrupt

    opened: list[str] = []
    monkeypatch.setattr(KeyCheckServer, "serve_forever", interrupt)

    def record_open(url: str) -> bool:
        opened.append(url)
        return True

    monkeypatch.setattr(cli.webbrowser, "open", record_open)
    db, split, drafts = _build_inputs(tmp_path)
    result = runner.invoke(cli.app, _args(tmp_path, db, split, drafts))
    assert result.exit_code == 0
    assert "http://127.0.0.1:" in result.output
    assert opened == []  # --no-browser
    args = [a for a in _args(tmp_path, db, split, drafts) if a != "--no-browser"]
    result = runner.invoke(cli.app, args)
    assert result.exit_code == 0
    assert len(opened) == 1 and opened[0].startswith("http://127.0.0.1:")


# ---------------------------------------------------------------- fix cycle 1


def test_full_check_path_is_explicit_and_defaults_to_the_repo() -> None:
    import inspect

    default = inspect.signature(cli.key_check).parameters["full_check"].default
    assert default == Path("eval/key/full-check.json")


def test_full_check_seed_is_pinned() -> None:
    assert FULL_CHECK_SEED == 29
    handles = [f"h/{i}" for i in range(30)]
    assert choose_full_check(handles, FULL_CHECK_SEED) == [
        "h/10", "h/17", "h/19", "h/2", "h/23", "h/24", "h/26", "h/6", "h/7", "h/8",
    ]  # fmt: skip


def test_post_needs_an_own_host(env: Env) -> None:
    for host in ("evil.example", f"evil.example:{env.port}", "127.0.0.1"):
        response = env.client.post("/api/reports", json={}, headers={"Host": host})
        assert response.status_code == 403, host
    conn = http.client.HTTPConnection("127.0.0.1", env.port, timeout=5)
    try:  # no Host header at all
        conn.putrequest("POST", "/api/reports", skip_host=True)
        conn.putheader("Content-Type", "application/json")
        conn.putheader("Content-Length", "2")
        conn.endheaders(b"{}")
        assert conn.getresponse().status == 403
    finally:
        conn.close()


def test_security_headers_on_every_kind_of_response(env: Env) -> None:
    for path in ("/", "/app.js", "/api/reports", "/pdf/0/0", "/nothing"):
        headers = env.client.get(path).headers
        assert headers["x-content-type-options"] == "nosniff", path
        assert headers["cache-control"] == "no-store", path
    csp = env.client.get("/").headers["content-security-policy"]
    assert "default-src 'self'" in csp and "frame-src 'self'" in csp
    assert "content-security-policy" not in env.client.get("/app.js").headers


def test_pdf_ignores_a_path_in_the_query_string(env: Env) -> None:
    for query in (f"?file={env.outside}", "?path=../outside.pdf", f"?nonce={env.outside}"):
        response = env.client.get("/pdf/0/0" + query)
        assert response.content == PDF_BYTES
    assert env.client.get(f"/pdf/0/9?file={env.outside}").status_code == 404


BAD_STATE_VALUE = "valor-secreto-del-estado"


def test_a_corrupt_state_file_gives_a_json_error_and_a_quiet_stderr(
    env: Env, capfd: pytest.CaptureFixture[str]
) -> None:
    state = env.tmp / "check" / "state.json"
    state.parent.mkdir(exist_ok=True)
    state.write_text(json.dumps({"version": 1, "reports": {"9/1": {"done": BAD_STATE_VALUE}}}))
    for path in ("/api/reports", "/api/reports/0"):
        response = env.client.get(path)
        assert response.status_code == 500
        assert response.headers["content-type"] == "application/json"
        message = response.json()["error"]
        assert str(env.tmp) not in message and BAD_STATE_VALUE not in message
    err = capfd.readouterr().err
    assert str(env.tmp) not in err and BAD_STATE_VALUE not in err
    assert "Traceback" not in err and len(err.splitlines()) <= 2
    assert env.client.get("/").status_code == 200  # the server keeps going


def test_an_unexpected_handler_error_prints_one_line_only(
    env: Env, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    def boom(*_args: object) -> None:
        raise RuntimeError(BAD_STATE_VALUE)

    monkeypatch.setattr("estratos.keycheck_server._summary", boom)
    response = env.client.get("/api/reports")
    assert response.status_code == 500
    err = capfd.readouterr().err
    assert BAD_STATE_VALUE not in err and "Traceback" not in err and len(err.splitlines()) <= 2


def test_an_empty_split_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def interrupt(self: KeyCheckServer, poll_interval: float = 0.5) -> None:
        raise KeyboardInterrupt  # so that a server that did start would not hang the test

    monkeypatch.setattr(KeyCheckServer, "serve_forever", interrupt)
    db, split, drafts = _build_inputs(tmp_path)
    split.write_text(json.dumps({"province": PROVINCE, "dev": [], "heldout": []}))
    result = runner.invoke(cli.app, _args(tmp_path, db, split, drafts))
    assert result.exit_code == 1
    assert "no reports" in result.output


def test_the_page_opens_the_first_listed_file_not_position_zero() -> None:
    js = (resources.files("estratos") / "keycheck_static" / "app.js").read_text()
    assert "files[0].n" in js
