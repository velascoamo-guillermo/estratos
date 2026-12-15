"""The key-check server: local only, read only. Synthetic data throughout."""

import http.client
import json
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass
from importlib import resources
from pathlib import Path

import httpx
import pytest
from typer.testing import CliRunner

from estratos import cli
from estratos.iaph import ITEM_URL, IaphItem, fold
from estratos.keycheck import (
    FULL_CHECK_SEED,
    CatalogueChoice,
    Pin,
    ReportState,
    choose_full_check,
    load_key_reports,
    load_state,
    save_state,
    set_catalogue,
    set_pin,
)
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


def _item(item_id: str, name: str, municipality: str, kind: str = "Villa") -> IaphItem:
    return IaphItem(
        id=item_id,
        name=name,
        code=None,
        province=PROVINCE,
        municipality=municipality,
        type=kind,
        url=ITEM_URL.format(id=item_id),
    )


class FakeCatalogue:
    """A made-up catalogue: the same `search` and `get` as the real one, nothing synced."""

    def __init__(self) -> None:
        self.items = [
            _item("100", "Villa Inventada", "Villanueva"),
            _item("101", "Villa Imaginaria", "Villanueva"),
            _item("102", "Cortijo Ficticio", "Pueblo Nuevo", "Cortijo"),
            _item("103", "Villa Inventada Menor", "Pueblo Nuevo"),
        ]
        self.searches: list[tuple[str, str | None]] = []

    def search(
        self, name: str, municipality: str | None = None, *, limit: int = 50
    ) -> list[IaphItem]:
        self.searches.append((name, municipality))
        words = fold(name).split()
        town = fold(municipality) if municipality else None
        found = [
            i
            for i in self.items
            if all(w in fold(i.name) for w in words)
            and (town is None or town == fold(i.municipality or ""))
        ]
        return found[:limit]

    def get(self, item_id: str) -> IaphItem | None:
        return next((i for i in self.items if i.id == item_id), None)


def _start(
    tmp: Path, full: list[str] | None = None, catalogue: FakeCatalogue | None = None
) -> Iterator[Env]:
    db, split, drafts = _build_inputs(tmp)
    if full is not None:  # a kept full-check list that covers only some of the reports
        (tmp / "kept").mkdir()
        listed = {"seed": FULL_CHECK_SEED, "created": "2026-01-01T00:00:00+00:00", "handles": full}
        (tmp / "kept" / "full-check.json").write_text(json.dumps(listed))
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
        catalogue=catalogue,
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
    yield from _start(tmp_path, catalogue=FakeCatalogue())


@pytest.fixture
def bare(tmp_path: Path) -> Iterator[Env]:
    """No catalogue given and none synced into the db: the catalogue is not available."""
    yield from _start(tmp_path)


@pytest.fixture
def partial(tmp_path: Path) -> Iterator[Env]:
    """9/1 is checked in full; 9/2 and 9/3 are not."""
    yield from _start(tmp_path, ["9/1"])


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
        assert response.status_code == 405  # not a write route; the checks did not stop it
    assert env.client.post("/api/reports", json={}).status_code == 405  # no Origin at all


# ---------------------------------------------------------------- static files


def test_every_allowlisted_asset_loads_from_the_package(env: Env) -> None:
    assert STATIC_FILES  # which paths are listed is pinned by the allowlist test below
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


# ---------------------------------------------------------------- ticket 25: resolving

SECRET_EDIT = "Valor Editado Secreto"
STATE_FILE = "check/state.json"


def _state_file(env: Env) -> Path:
    return env.tmp / STATE_FILE


def _decide(
    env: Env, i: int, key: str, action: str, edited: object = None, **kw: object
) -> httpx.Response:
    body: dict[str, object] = {"key": key, "action": action}
    if edited is not None:
        body["edited"] = edited
    return env.client.post(f"/api/reports/{i}/decisions", json=body, **kw)  # pyright: ignore[reportArgumentType]


def _pin_and_catalogue(env: Env, handle: str) -> None:
    """The map pin and the catalogue choice come from a later ticket: set them directly."""
    path = _state_file(env)
    state = load_state(path)
    set_pin(state, handle, Pin(lat=37.5, lon=-4.7))
    set_catalogue(state, handle, CatalogueChoice(iaph_id=None))
    save_state(path, state)


def _resolve_all(env: Env, i: int, edit_municipality: bool = False) -> None:
    detail = env.client.get(f"/api/reports/{i}").json()
    for diff in detail["diffs"]:
        if diff["key"] in detail["decisions"]:
            continue
        key, status = diff["key"], diff["status"]
        if key == "municipality" and edit_municipality:
            edited = {"value": SECRET_EDIT, "page": 4, "quote": None}
            assert _decide(env, i, key, "edit", edited).status_code == 200
        elif status == "agree":
            assert _decide(env, i, key, "confirm").status_code == 200
        else:
            assert _decide(env, i, key, "b" if status == "only_b" else "a").status_code == 200


def test_decision_round_trip_is_saved_at_once(env: Env) -> None:
    response = _decide(env, 0, "municipality", "b")
    assert response.status_code == 200
    detail = response.json()
    assert detail["handle"] == "9/1" and detail["decisions"]["municipality"]["choice"] == "b"
    assert detail["decisions"]["municipality"]["draft_error"] == "a"
    assert "municipality" not in detail["pending"]
    saved = json.loads(_state_file(env).read_text())
    assert saved["reports"]["9/1"]["decisions"]["municipality"]["choice"] == "b"
    assert env.client.get("/api/reports/0").json()["decisions"] == detail["decisions"]
    assert env.client.get("/api/reports").json()[0]["pending"] == len(detail["pending"])


def test_a_later_decision_replaces_and_clear_undoes(env: Env) -> None:
    _decide(env, 0, "municipality", "a")
    _decide(env, 0, "municipality", "b")
    assert _decide(env, 0, "municipality", "clear").json()["decisions"] == {}
    saved = json.loads(_state_file(env).read_text())
    assert saved["reports"]["9/1"]["decisions"] == {}
    assert _decide(env, 0, "municipality", "clear").status_code == 422  # nothing to clear


def test_invalid_edit_is_422_and_the_file_is_unchanged(env: Env) -> None:
    _decide(env, 0, "municipality", "a")
    before = _state_file(env).read_bytes()
    bad = _decide(env, 0, "municipality", "edit", {"value": 5, "page": 0, "quote": "x"})
    assert bad.status_code == 422
    assert "municipality" in bad.json()["error"]
    assert _state_file(env).read_bytes() == before
    missing = _decide(env, 0, "nope", "a")
    assert missing.status_code == 422 and "nope" in missing.json()["error"]
    assert _state_file(env).read_bytes() == before


def test_bad_requests_are_4xx_and_leave_the_state_alone(env: Env) -> None:
    bodies: list[object] = [[], {"key": 1, "action": "a"}, {"key": "municipality"}, {"action": "a"}]
    for body in bodies:
        assert env.client.post("/api/reports/0/decisions", json=body).status_code == 422
    raw = env.client.post(
        "/api/reports/0/decisions", content=b"{", headers={"Content-Type": "application/json"}
    )
    assert raw.status_code == 400
    assert _decide(env, 9, "municipality", "a").status_code == 404
    assert not _state_file(env).exists()


def test_blank_quote_is_stored_as_the_fixed_marker(env: Env) -> None:
    edited = {"value": SECRET_EDIT, "page": 4, "quote": "   "}
    detail = _decide(env, 0, "municipality", "edit", edited).json()
    stored = detail["decisions"]["municipality"]["edited"]
    assert stored["quote"] == "checked by hand" and stored["value"] == SECRET_EDIT
    kept = _decide(env, 0, "municipality", "edit", {**edited, "quote": "texto del informe"})
    assert kept.json()["decisions"]["municipality"]["edited"]["quote"] == "texto del informe"


def test_done_is_refused_while_anything_is_pending(env: Env) -> None:
    before = env.client.get("/api/reports/0").json()["pending"]
    response = env.client.post("/api/reports/0/done", json={})
    assert response.status_code == 409
    assert response.json()["pending"] == before and "pin" in before
    assert not _state_file(env).exists()
    assert not (env.tmp / "key.json").exists()
    _resolve_all(env, 0)  # the pin and the catalogue are still missing
    again = env.client.post("/api/reports/0/done", json={})
    assert again.status_code == 409 and again.json()["pending"] == ["pin", "catalogue"]
    assert env.client.get("/api/reports/0").json()["done"] is False


def test_done_that_does_not_assemble_is_422(env: Env) -> None:
    _resolve_all(env, 0)
    _decide(env, 0, "outcome", "drop")  # an outcome is required by the record
    _pin_and_catalogue(env, "9/1")
    response = env.client.post("/api/reports/0/done", json={})
    assert response.status_code == 422
    assert "outcome" in response.json()["error"]
    assert env.client.get("/api/reports/0").json()["done"] is False
    assert not (env.tmp / "key.json").exists()


def test_done_writes_the_key_and_the_log_without_quotes_or_values(env: Env) -> None:
    _resolve_all(env, 0, edit_municipality=True)
    _pin_and_catalogue(env, "9/1")
    response = env.client.post("/api/reports/0/done", json={})
    assert response.status_code == 200 and response.json()["done"] is True
    assert load_state(_state_file(env)).reports["9/1"].done is True
    key_text = (env.tmp / "key.json").read_text()
    log_text = (env.tmp / "decisions.json").read_text()
    key = json.loads(key_text)
    assert list(key) == ["9/1"] and key["9/1"]["municipality"]["value"] == SECRET_EDIT
    for text in (key_text, log_text):
        assert '"quote"' not in text and "checked by hand" not in text
    for secret in (SECRET_EDIT, SECRET_A_VALUE, SECRET_B_VALUE):
        assert secret not in log_text
    log = json.loads(log_text)
    entry = next(d for d in log["decisions"]["9/1"] if d["key"] == "municipality")
    assert entry == {
        "key": "municipality",
        "choice": "edited",
        "draft_error": "both",
        "edited": True,
    }
    assert env.client.get("/api/reports").json()[0]["done"] is True


SECRET_A_VALUE = "Valor Secreto A"
SECRET_B_VALUE = "Valor Secreto B"


def test_changing_a_done_report_keeps_the_key_current(env: Env) -> None:
    _resolve_all(env, 0)
    _pin_and_catalogue(env, "9/1")
    env.client.post("/api/reports/0/done", json={})
    assert "9/1" in json.loads((env.tmp / "key.json").read_text())
    reopened = _decide(env, 0, "municipality", "b").json()
    assert reopened["done"] is False
    assert json.loads((env.tmp / "key.json").read_text()) == {}


def test_stats_after_one_shared_error(env: Env) -> None:
    empty = env.client.get("/api/stats").json()
    assert empty["agreed"] == 0 and empty["trusted"] is False and empty["shared_errors"] == 0
    assert empty["progress"] == {
        "reports_done": 0,
        "reports_total": 3,
        "full_check_done": 0,
        "full_check_total": 3,
    }
    _resolve_all(env, 0)
    detail = env.client.get("/api/reports/0").json()
    agree = "fieldwork_years"  # the drafts agree on it and it is optional
    assert any(d["key"] == agree and d["status"] == "agree" for d in detail["diffs"])
    _decide(env, 0, agree, "drop")  # the drafts agreed and both were wrong
    _pin_and_catalogue(env, "9/1")
    assert env.client.post("/api/reports/0/done", json={}).status_code == 200
    stats = env.client.get("/api/stats").json()
    assert stats["shared_errors"] == 1 and stats["agreed"] >= 1
    assert stats["rate"] == stats["shared_errors"] / stats["agreed"]
    assert stats["threshold"] == 0.05 and stats["trusted"] is False  # one in a handful
    assert set(stats["by_group"]) == {"single", "techniques", "periods", "structures", "finds"}
    assert stats["progress"]["reports_done"] == 1
    assert stats["progress"]["full_check_done"] == 1


def test_units_left_counts_units_only(env: Env) -> None:
    detail = env.client.get("/api/reports/0").json()
    assert detail["units_left"] == len(
        [k for k in detail["pending"] if k not in ("pin", "catalogue")]
    )
    after = _decide(env, 0, "municipality", "a").json()
    assert after["units_left"] == detail["units_left"] - 1


# ---------------------------------------------------------------- the write guards

WRITE_ROUTES = ["/api/reports/0/decisions", "/api/reports/0/done", "/api/reports/0/units"]


def _write_body(path: str) -> dict[str, object]:
    if path.endswith("decisions"):
        return {"key": "municipality", "action": "a"}
    return {"key": KILN_KEY, "value": _kiln()} if path.endswith("units") else {}


@pytest.mark.parametrize("path", WRITE_ROUTES)
def test_write_routes_refuse_a_foreign_host(env: Env, path: str) -> None:
    for host in ("evil.example", f"evil.example:{env.port}", "127.0.0.1"):
        response = env.client.post(path, json=_write_body(path), headers={"Host": host})
        assert response.status_code == 403, host
    assert not _state_file(env).exists()


@pytest.mark.parametrize("path", WRITE_ROUTES)
def test_write_routes_need_json(env: Env, path: str) -> None:
    body = json.dumps(_write_body(path)).encode()
    for content_type in ("text/plain", "application/x-www-form-urlencoded", "multipart/form-data"):
        response = env.client.post(path, content=body, headers={"Content-Type": content_type})
        assert response.status_code == 415, content_type
    assert not _state_file(env).exists()


@pytest.mark.parametrize("path", WRITE_ROUTES)
def test_write_routes_refuse_a_foreign_origin(env: Env, path: str) -> None:
    for origin in ("http://evil.example", f"http://evil.example:{env.port}", "null"):
        response = env.client.post(path, json=_write_body(path), headers={"Origin": origin})
        assert response.status_code == 403, origin
    assert not _state_file(env).exists()


def test_write_routes_accept_own_origin_and_no_origin(env: Env) -> None:
    for origin in (f"http://127.0.0.1:{env.port}", f"http://localhost:{env.port}"):
        assert _decide(env, 0, "municipality", "a", headers={"Origin": origin}).status_code == 200


def test_unknown_post_routes_stay_405(env: Env) -> None:
    for path in ("/api/reports", "/api/stats", "/api/reports/0", "/api/reports/0/other"):
        assert env.client.post(path, json={}).status_code == 405, path
    assert env.client.post("/api/reports/9/done", json={}).status_code == 404


def test_get_on_a_write_route_is_404(env: Env) -> None:
    assert env.client.get("/api/reports/0/decisions").status_code == 404
    assert env.client.get("/api/reports/0/done").status_code == 404


def test_oversized_body_is_refused(env: Env) -> None:
    response = env.client.post("/api/reports/0/decisions", content=b" " * 300_000, headers={
        "Content-Type": "application/json"})  # fmt: skip
    assert response.status_code == 413
    assert not _state_file(env).exists()


# ---------------------------------------------------------------- the lock


def test_concurrent_writes_are_not_lost(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    """Two writes at the same moment: read-modify-write is inside one lock."""
    real = save_state

    def slow(path: Path, state: object) -> None:
        time.sleep(0.15)  # a window in which the other request would read the old file
        real(path, state)  # pyright: ignore[reportArgumentType]

    monkeypatch.setattr("estratos.keycheck_server.save_state", slow)
    results: dict[str, int] = {}

    def go(key: str) -> None:
        with httpx.Client(base_url=env.base) as client:
            r = client.post("/api/reports/0/decisions", json={"key": key, "action": "a"})
            results[key] = r.status_code

    threads = [threading.Thread(target=go, args=(k,)) for k in ("municipality", "cause")]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results == {"municipality": 200, "cause": 200}
    assert sorted(load_state(_state_file(env)).reports["9/1"].decisions) == [
        "cause",
        "municipality",
    ]


# ---------------------------------------------------------------- errors


def test_a_write_failure_is_generic_and_quiet(
    env: Env, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    def boom(*_args: object) -> None:
        raise OSError(f"{env.tmp}/{SECRET_EDIT}")

    monkeypatch.setattr("estratos.keycheck_server.save_state", boom)
    response = _decide(env, 0, "municipality", "a")
    assert response.status_code == 500
    assert response.headers["content-type"] == "application/json"
    assert str(env.tmp) not in response.text and SECRET_EDIT not in response.text
    err = capfd.readouterr().err
    assert str(env.tmp) not in err and SECRET_EDIT not in err
    assert "Traceback" not in err and len(err.splitlines()) <= 2


def test_validation_errors_do_not_echo_the_values(env: Env) -> None:
    response = _decide(env, 0, "municipality", "edit", {"value": [SECRET_EDIT], "page": 1})
    assert response.status_code == 422
    assert SECRET_EDIT not in response.text


# ---------------------------------------------------------------- key-stats


def _stats_args(env: Env) -> list[str]:
    return [
        "key-stats",
        "--split", str(env.tmp / "split.json"),
        "--drafts", str(env.tmp / "drafts"),
        "--state", str(_state_file(env)),
        "--full-check", str(env.tmp / "kept" / "full-check.json"),
    ]  # fmt: skip


def test_key_stats_prints_counts_only(env: Env) -> None:
    _resolve_all(env, 0, edit_municipality=True)
    detail = env.client.get("/api/reports/0").json()
    assert any(d["key"] == "fieldwork_years" for d in detail["diffs"])
    _decide(env, 0, "fieldwork_years", "drop")
    _pin_and_catalogue(env, "9/1")
    env.client.post("/api/reports/0/done", json={})
    api = env.client.get("/api/stats").json()
    result = runner.invoke(cli.app, _stats_args(env))
    assert result.exit_code == 0
    out = result.output
    assert "reports done  1/3" in out
    assert f"units  {api['units']}" in out and f"agreed  {api['agreed']}" in out
    assert f"shared errors  {api['shared_errors']}" in out
    assert "not trusted" in out
    for secret in (SECRET_EDIT, SECRET_A_VALUE, SECRET_B_VALUE, "9/1", str(env.tmp)):
        assert secret not in out


def test_key_stats_with_nothing_done_exits_0(env: Env) -> None:
    result = runner.invoke(cli.app, _stats_args(env))
    assert result.exit_code == 0 and "reports done  0/3" in result.output
    assert "not trusted" not in result.output  # no data yet is not a failed check


def test_key_stats_without_a_full_check_list_still_exits_0(tmp_path: Path) -> None:
    _db, split, drafts = _build_inputs(tmp_path)
    result = runner.invoke(
        cli.app,
        [
            "key-stats", "--split", str(split), "--drafts", str(drafts),
            "--state", str(tmp_path / "s.json"), "--full-check", str(tmp_path / "none.json"),
        ],
    )  # fmt: skip
    assert result.exit_code == 0  # the ticket says it exits 0: no list yet means nothing counted
    assert "reports done  0/3" in result.output and "no data yet" in result.output
    assert "full-check list is missing" in result.output


# ---------------------------------------------------------------- fix cycle 1


def _post_raw(env: Env, path: str, lines: list[tuple[str, str]], body: bytes) -> tuple[int, bytes]:
    conn = http.client.HTTPConnection("127.0.0.1", env.port, timeout=5)
    try:
        conn.putrequest("POST", path, skip_host=True, skip_accept_encoding=True)
        for name, value in [("Host", f"127.0.0.1:{env.port}"), *lines]:
            conn.putheader(name, value)
        conn.endheaders(body)
        response = conn.getresponse()
        return response.status, response.read()
    finally:
        conn.close()


JSON_TYPE = ("Content-Type", "application/json")


@pytest.mark.parametrize("path", WRITE_ROUTES)
def test_a_null_or_empty_body_gets_a_json_error(env: Env, path: str) -> None:
    for body in (b"null", b"", b"[]", b"7"):
        lines = [JSON_TYPE, ("Content-Length", str(len(body)))]
        status, raw = _post_raw(env, path, lines, body)
        if path.endswith("done") and body in (b"[]", b"7", b"null"):
            assert status in (400, 409), body  # the done route reads no body
            continue
        assert status in (400, 422), body
        assert "error" in json.loads(raw)
    assert not _state_file(env).exists()


@pytest.mark.parametrize("path", WRITE_ROUTES)
def test_no_length_or_chunked_gets_411(env: Env, path: str) -> None:
    status, raw = _post_raw(env, path, [JSON_TYPE], b"")
    assert status == 411 and "error" in json.loads(raw)
    chunked = [JSON_TYPE, ("Transfer-Encoding", "chunked")]
    status, raw = _post_raw(env, path, chunked, b"0\r\n\r\n")
    assert status == 411 and "error" in json.loads(raw)
    assert not _state_file(env).exists()


def test_a_deeply_nested_body_is_a_client_error(
    env: Env, capfd: pytest.CaptureFixture[str]
) -> None:
    deep = b"[" * 20000
    for body in (
        deep,
        b'{"key":"municipality","action":"edit","edited":' + b"[" * 900 + b"]" * 900 + b"}",
    ):
        lines = [JSON_TYPE, ("Content-Length", str(len(body)))]
        status, raw = _post_raw(env, "/api/reports/0/decisions", lines, body)
        assert status in (400, 422), len(body)  # never a 500
        assert "state file" not in json.loads(raw)["error"]
    assert not _state_file(env).exists()
    assert "Traceback" not in capfd.readouterr().err
    assert env.client.get("/api/reports").status_code == 200


def test_done_cannot_interleave_with_a_decision(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    """The done request saves, then writes the key; a decision must not slip in between."""
    from estratos import keycheck_server

    _resolve_all(env, 0)
    _pin_and_catalogue(env, "9/1")
    real = keycheck_server.write_outputs
    first = threading.Event()

    def slow(*args: object, **kwargs: object) -> None:
        if not first.is_set():
            first.set()
            time.sleep(0.3)  # the window between the saved state and the written key
        real(*args, **kwargs)  # pyright: ignore[reportArgumentType]

    monkeypatch.setattr(keycheck_server, "write_outputs", slow)
    codes: dict[str, int] = {}

    def done() -> None:
        with httpx.Client(base_url=env.base) as c:
            codes["done"] = c.post("/api/reports/0/done", json={}).status_code

    def decide() -> None:
        with httpx.Client(base_url=env.base) as c:
            r = c.post("/api/reports/0/decisions", json={"key": "municipality", "action": "b"})
            codes["decide"] = r.status_code

    t1 = threading.Thread(target=done)
    t1.start()
    assert first.wait(5), "the done request never reached the key write"
    time.sleep(0.05)
    t2 = threading.Thread(target=decide)
    t2.start()
    t1.join()
    t2.join()
    assert codes == {"done": 200, "decide": 200}
    assert load_state(_state_file(env)).reports["9/1"].done is False  # reopened by the decision
    assert json.loads((env.tmp / "key.json").read_text()) == {}  # and the key agrees


def test_save_key_is_atomic(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from estratos import keymerge

    path = tmp_path / "key.json"
    path.write_text("old")

    def boom(*_a: object) -> None:
        raise OSError("disk")

    monkeypatch.setattr("os.replace", boom)
    with pytest.raises(OSError, match="disk"):
        keymerge.save_key(path, {"9/1": {"x": 1}})
    assert path.read_text() == "old"
    assert [p.name for p in tmp_path.iterdir()] == ["key.json"]  # no half-written temp left


def test_startup_rewrites_key_and_log_from_the_state(env: Env) -> None:
    _resolve_all(env, 0)
    _pin_and_catalogue(env, "9/1")
    assert env.client.post("/api/reports/0/done", json={}).status_code == 200
    good_key = (env.tmp / "key.json").read_text()
    (env.tmp / "key.json").write_text("{}")  # a crash between the state and the outputs
    (env.tmp / "decisions.json").unlink()
    server = make_server(
        db=env.tmp / "t.db",
        drafts=env.tmp / "drafts",
        split=env.tmp / "split.json",
        state=_state_file(env),
        full_check=env.tmp / "kept" / "full-check.json",
        key_out=env.tmp / "key.json",
        log_out=env.tmp / "decisions.json",
        port=0,
    )
    server.server_close()
    assert (env.tmp / "key.json").read_text() == good_key
    assert (env.tmp / "decisions.json").exists()


def _start_on(env: Env) -> KeyCheckServer:
    return make_server(
        db=env.tmp / "t.db",
        drafts=env.tmp / "drafts",
        split=env.tmp / "split.json",
        state=_state_file(env),
        full_check=env.tmp / "kept" / "full-check.json",
        key_out=env.tmp / "key.json",
        log_out=env.tmp / "decisions.json",
        port=0,
    )


def test_startup_never_shrinks_a_key_the_state_cannot_explain(env: Env) -> None:
    _decide(env, 0, "municipality", "a")  # a state exists, but nothing is done
    kept = '{"9/2": {"x": 1}}\n'
    (env.tmp / "key.json").write_text(kept)
    with pytest.raises(ServerSetupError, match="9/2") as info:
        _start_on(env).server_close()
    assert "9/1" not in str(info.value) and "x" not in str(info.value).split("9/2")[1]
    assert (env.tmp / "key.json").read_text() == kept  # untouched
    result = runner.invoke(
        cli.app,
        [*_args(env.tmp, env.tmp / "t.db", env.tmp / "split.json", env.tmp / "drafts")],
    )
    assert result.exit_code == 1 and "9/2" in result.output


def test_startup_with_nothing_done_proceeds(env: Env) -> None:
    _decide(env, 0, "municipality", "a")
    _start_on(env).server_close()  # no key.json at all
    assert not (env.tmp / "key.json").exists()
    (env.tmp / "key.json").write_text("{}\n")  # or an empty one
    _start_on(env).server_close()
    assert (env.tmp / "key.json").read_text() == "{}\n"


def test_startup_without_a_state_file_writes_nothing(tmp_path: Path) -> None:
    db, split, drafts = _build_inputs(tmp_path)
    server = make_server(
        db=db, drafts=drafts, split=split, state=tmp_path / "s" / "state.json",
        full_check=tmp_path / "f.json", key_out=tmp_path / "key.json",
        log_out=tmp_path / "d.json", port=0,
    )  # fmt: skip
    server.server_close()
    assert not (tmp_path / "key.json").exists() and not (tmp_path / "d.json").exists()


def test_only_the_validated_form_of_an_edit_is_stored(env: Env) -> None:
    edited = {"value": SECRET_EDIT, "page": 4, "quote": "  texto  ", "junk": "extra", "n": [1]}
    detail = _decide(env, 0, "municipality", "edit", edited).json()
    stored = detail["decisions"]["municipality"]["edited"]
    assert stored == {"value": SECRET_EDIT, "page": 4, "quote": "texto"}
    saved = json.loads(_state_file(env).read_text())
    assert saved["reports"]["9/1"]["decisions"]["municipality"]["edited"] == stored
    assert "junk" not in _state_file(env).read_text()
    precision = _decide(env, 0, "location.precision", "edit", "address").json()
    assert precision["decisions"]["location.precision"]["edited"] == "address"


# ---------------------------------------------------------------- the page (static checks)


def _asset(name: str) -> str:
    return (resources.files("estratos") / "keycheck_static" / name).read_text()


def test_page_never_inserts_html_or_loads_remote_things() -> None:
    js, html, css = _asset("app.js"), _asset("index.html"), _asset("app.css")
    for banned in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval("):
        assert banned not in js and banned not in _asset("map.js")
    for text in (js, html, css):
        assert "http://" not in text and "https://" not in text and "@import" not in text


def test_page_has_every_shortcut_and_a_button_per_action() -> None:
    js = _asset("app.js")
    for key in ('"j"', '"k"', '"1"', '"a"', '"2"', '"b"', '"e"', '"x"', '"u"', '"]"', '"["', '"?"'):
        assert key in js, key
    assert "ctrlKey" in js and '"Enter"' in js
    assert "checked by hand" not in js  # the marker is the server's rule
    html = _asset("index.html")
    assert "not trusted" in js and 'id="stats"' in html and 'id="done-button"' in html
    assert 'id="help"' in html


def test_only_the_edit_form_swallows_keys_and_focus_returns_to_the_page() -> None:
    js = _asset("app.js")
    assert 'closest("input, select, textarea")' not in js  # a checkbox must not swallow keys
    assert "form.edit input" in js and "form.edit textarea" in js
    assert "window.focus()" in js
    assert js.count("focusPage()") >= 5  # jump, load, form closed, help closed, checkbox


def test_no_decision_key_runs_while_the_edit_form_is_open() -> None:
    js = _asset("app.js")
    # a smoke guard only: the behaviour is shown by the headless-browser run in the PR
    assert "if (formOpen()) return;" in js  # in the key handler, before any shortcut
    assert 'if (formOpen() || !$("help").hidden) return;' in js  # focusPage leaves the form
    # the add form and the place panel's text boxes count as forms
    assert "return view.editing !== null || view.adding || placePanel.typing();" in js


def test_page_jump_makes_a_fresh_viewer_instead_of_navigating_a_live_one() -> None:
    js = _asset("app.js")
    assert 'el("iframe"' in js
    assert '$("pdf").src' not in js  # a live viewer that is not ready ignores a new src


# ---------------------------------------------------------------- check in full (ticket 26)

KILN_KEY = "structure:kiln/roman"
SECRET_DESCRIPTION = "Descripcion Secreta Del Horno"


def _kiln(**over: object) -> dict[str, object]:
    return {
        "type": "kiln", "period": "roman", "description": SECRET_DESCRIPTION,
        "page": 5, "quote": "texto del informe", **over,
    }  # fmt: skip


def _add(
    env: Env, i: int, key: str = KILN_KEY, value: object = None, **kw: object
) -> httpx.Response:
    body = {"key": key, "value": _kiln() if value is None else value}
    return env.client.post(f"/api/reports/{i}/units", json=body, **kw)  # pyright: ignore[reportArgumentType]


def _agreed(env: Env, i: int) -> list[str]:
    diffs = env.client.get(f"/api/reports/{i}").json()["diffs"]
    return [d["key"] for d in diffs if d["status"] == "agree"]


def _resolve_differing(env: Env, i: int) -> None:
    detail = env.client.get(f"/api/reports/{i}").json()
    for diff in detail["diffs"]:
        if diff["status"] != "agree" and diff["key"] not in detail["decisions"]:
            pick = "b" if diff["status"] == "only_b" else "a"
            assert _decide(env, i, diff["key"], pick).status_code == 200


def test_done_is_refused_until_every_agreed_unit_of_a_full_check_report_is_confirmed(
    env: Env,
) -> None:
    _resolve_differing(env, 0)
    _pin_and_catalogue(env, "9/1")
    agreed = _agreed(env, 0)
    assert len(agreed) >= 2
    refused = env.client.post("/api/reports/0/done", json={})
    assert refused.status_code == 409 and refused.json()["pending"] == agreed
    for key in agreed[:-1]:
        assert _decide(env, 0, key, "confirm").status_code == 200
    last = env.client.post("/api/reports/0/done", json={})
    assert last.status_code == 409 and last.json()["pending"] == [agreed[-1]]
    _decide(env, 0, agreed[-1], "confirm")
    assert env.client.post("/api/reports/0/done", json={}).status_code == 200


def test_an_agreed_unit_needs_no_confirmation_outside_full_check(partial: Env) -> None:
    assert partial.client.get("/api/reports").json()[1]["full_check"] is False
    _resolve_differing(partial, 1)
    _pin_and_catalogue(partial, "9/2")
    assert partial.client.post("/api/reports/1/done", json={}).status_code == 200


def test_a_confirmation_is_persisted_and_costs_no_shared_error(env: Env) -> None:
    key = _agreed(env, 0)[0]
    detail = _decide(env, 0, key, "confirm").json()
    assert key not in detail["pending"]
    saved = json.loads(_state_file(env).read_text())["reports"]["9/1"]["decisions"][key]
    assert saved["choice"] == "a" and saved["draft_error"] == "none" and saved["added"] is False
    assert env.client.get("/api/reports/0").json()["decisions"][key]["choice"] == "a"


def test_the_detail_tells_which_reports_are_checked_in_full(partial: Env) -> None:
    listed = partial.client.get("/api/reports").json()
    assert [r["full_check"] for r in listed] == [True, False, False]
    assert partial.client.get("/api/reports/0").json()["full_check"] is True
    assert partial.client.get("/api/reports/1").json()["full_check"] is False


def test_adding_a_unit_is_saved_as_a_shared_miss(env: Env) -> None:
    response = _add(env, 0)
    assert response.status_code == 200
    stored = response.json()["decisions"][KILN_KEY]
    assert stored["added"] is True and stored["draft_error"] == "both"
    assert stored["choice"] == "edited" and stored["edited"]["description"] == SECRET_DESCRIPTION
    saved = json.loads(_state_file(env).read_text())["reports"]["9/1"]["decisions"][KILN_KEY]
    assert saved["added"] is True and saved["draft_error"] == "both"
    assert KILN_KEY not in [d["key"] for d in response.json()["diffs"]]  # not a draft unit


def test_an_added_unit_is_logged_and_counted_without_its_values(env: Env) -> None:
    _resolve_differing(env, 0)
    for key in _agreed(env, 0):
        _decide(env, 0, key, "confirm")
    base = env.client.get("/api/stats").json()
    assert _add(env, 0).status_code == 200
    _pin_and_catalogue(env, "9/1")
    assert env.client.post("/api/reports/0/done", json={}).status_code == 200
    log_text = (env.tmp / "decisions.json").read_text()
    entries = json.loads(log_text)["decisions"]["9/1"]
    assert {
        "key": KILN_KEY, "choice": "edited", "draft_error": "both", "edited": True,
    } in entries  # fmt: skip
    assert SECRET_DESCRIPTION not in log_text and "texto del informe" not in log_text
    stats = env.client.get("/api/stats").json()
    assert stats["shared_errors"] == base["shared_errors"] + 1
    assert stats["agreed"] == len(_agreed(env, 0)) + 1
    assert stats["by_group"]["structures"]["shared_errors"] == 1
    key = json.loads((env.tmp / "key.json").read_text())["9/1"]
    assert any(s["type"] == "kiln" for s in key["structures"])


def test_a_unit_can_be_added_in_every_group(env: Env) -> None:
    period = {"period": "modern", "evidence": "finds_only", "page": 3, "quote": "quote text"}
    find = {
        "category": "coins",
        "period": "roman",
        "description": "x",
        "page": 3,
        "quote": "quote text",
    }
    for key, value in (("period:modern", period), ("find:coins/roman", find)):
        response = _add(env, 0, key, value)
        assert response.status_code == 200, response.text
        assert response.json()["decisions"][key]["draft_error"] == "both"


def test_adding_a_unit_outside_full_check_is_422_and_changes_nothing(partial: Env) -> None:
    response = _add(partial, 1)
    assert response.status_code == 422 and "full" in response.json()["error"]
    assert SECRET_DESCRIPTION not in response.text
    assert not _state_file(partial).exists()


def test_an_invalid_unit_is_422_and_changes_nothing_and_echoes_no_value(env: Env) -> None:
    _decide(env, 0, "municipality", "a")
    before = _state_file(env).read_bytes()
    bodies: list[tuple[str, object]] = [
        (
            KILN_KEY,
            {"type": "kiln", "period": "roman", "description": SECRET_DESCRIPTION},
        ),  # no page
        (KILN_KEY, _kiln(page=0)),
        ("structure:pit/roman", _kiln()),  # the key does not match the value
        ("municipality", {"value": SECRET_DESCRIPTION, "page": 1, "quote": "q"}),  # not addable
        ("structure:wall/roman", _kiln(type="wall")),  # a draft already has it
        ("nonsense", _kiln()),
    ]
    for key, value in bodies:
        response = _add(env, 0, key, value)
        assert response.status_code == 422, key
        assert SECRET_DESCRIPTION not in response.text
    shapes: list[object] = [[], {"key": 1, "value": {}}, {"value": _kiln()}, {"key": KILN_KEY}]
    for shape in shapes:
        assert env.client.post("/api/reports/0/units", json=shape).status_code == 422
    assert _state_file(env).read_bytes() == before


def test_adding_a_unit_to_an_unknown_report_is_404(env: Env) -> None:
    assert _add(env, 9).status_code == 404


def test_a_unit_added_by_mistake_can_be_removed_and_counts_nowhere(env: Env) -> None:
    _resolve_differing(env, 0)
    for key in _agreed(env, 0):
        _decide(env, 0, key, "confirm")
    _add(env, 0)
    detail = _decide(env, 0, KILN_KEY, "remove").json()
    assert KILN_KEY not in detail["decisions"]
    _pin_and_catalogue(env, "9/1")
    assert env.client.post("/api/reports/0/done", json={}).status_code == 200
    log = json.loads((env.tmp / "decisions.json").read_text())["decisions"]["9/1"]
    assert KILN_KEY not in [d["key"] for d in log]
    assert env.client.get("/api/stats").json()["shared_errors"] == 0
    assert _decide(env, 0, KILN_KEY, "remove").status_code == 422  # nothing left to remove
    assert _decide(env, 0, "municipality", "remove").status_code == 422  # not an added unit


def test_removing_an_added_unit_reopens_a_done_report_and_the_key_follows(env: Env) -> None:
    _resolve_differing(env, 0)
    for key in _agreed(env, 0):
        _decide(env, 0, key, "confirm")
    _add(env, 0)
    _pin_and_catalogue(env, "9/1")
    env.client.post("/api/reports/0/done", json={})
    assert "9/1" in json.loads((env.tmp / "key.json").read_text())
    assert _decide(env, 0, KILN_KEY, "remove").json()["done"] is False
    assert json.loads((env.tmp / "key.json").read_text()) == {}


def test_adding_a_unit_reopens_a_done_report_and_the_key_follows(env: Env) -> None:
    _resolve_differing(env, 0)
    for key in _agreed(env, 0):
        _decide(env, 0, key, "confirm")
    _pin_and_catalogue(env, "9/1")
    env.client.post("/api/reports/0/done", json={})
    assert _add(env, 0).json()["done"] is False
    assert json.loads((env.tmp / "key.json").read_text()) == {}


def test_a_unit_write_failure_is_generic_and_quiet(
    env: Env, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    def boom(*_args: object) -> None:
        raise OSError(f"{env.tmp}/{SECRET_DESCRIPTION}")

    monkeypatch.setattr("estratos.keycheck_server.save_state", boom)
    response = _add(env, 0)
    assert response.status_code == 500
    assert str(env.tmp) not in response.text and SECRET_DESCRIPTION not in response.text
    err = capfd.readouterr().err
    assert str(env.tmp) not in err and SECRET_DESCRIPTION not in err and "Traceback" not in err


def test_adding_a_unit_cannot_interleave_with_a_decision(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = save_state

    def slow(path: Path, state: object) -> None:
        time.sleep(0.15)
        real(path, state)  # pyright: ignore[reportArgumentType]

    monkeypatch.setattr("estratos.keycheck_server.save_state", slow)
    codes: dict[str, int] = {}

    def add() -> None:
        with httpx.Client(base_url=env.base) as c:
            codes["add"] = c.post(
                "/api/reports/0/units", json={"key": KILN_KEY, "value": _kiln()}
            ).status_code

    def decide() -> None:
        with httpx.Client(base_url=env.base) as c:
            codes["decide"] = c.post(
                "/api/reports/0/decisions", json={"key": "municipality", "action": "a"}
            ).status_code

    threads = [threading.Thread(target=add), threading.Thread(target=decide)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert codes == {"add": 200, "decide": 200}
    assert sorted(load_state(_state_file(env)).reports["9/1"].decisions) == [
        "municipality",
        KILN_KEY,
    ]


def test_the_full_check_file_is_read_back_unchanged(env: Env) -> None:
    path = env.tmp / "kept" / "full-check.json"  # written by the first start
    written = path.read_bytes()
    assert json.loads(written)["seed"] == FULL_CHECK_SEED
    assert json.loads(written)["handles"] == choose_full_check(HANDLES, FULL_CHECK_SEED)
    _start_on(env).server_close()  # a second start reads it and does not touch it
    assert path.read_bytes() == written


def test_the_kept_full_check_list_is_ten_reports_drawn_with_the_pinned_seed() -> None:
    root = Path(__file__).resolve().parent.parent / "eval" / "key"
    kept = json.loads((root / "full-check.json").read_text())
    handles = json.loads((root / "split.json").read_text())
    pool = [*handles["dev"], *handles["heldout"]]
    assert kept["seed"] == FULL_CHECK_SEED and len(kept["handles"]) == 10
    assert kept["handles"] == choose_full_check(pool, FULL_CHECK_SEED)


def test_the_page_has_the_mode_badge_the_add_control_and_the_enter_and_add_keys() -> None:
    html, js = _asset("index.html"), _asset("app.js")
    assert 'id="mode-badge"' in html and 'id="add-unit-button"' in html and 'id="add-box"' in html
    assert "/units" in js and '"Enter"' in js and '"n"' in js
    assert "formKey" in js  # a plain Enter never submits a form; Esc and Ctrl+Enter do


# ---------------------------------------------------------------- carried over from reviews


def test_a_blank_quote_on_an_added_unit_is_stored_as_the_fixed_marker(env: Env) -> None:
    for blank in ("   ", None, ""):
        response = _add(env, 0, KILN_KEY, _kiln(quote=blank))
        assert response.status_code == 200, blank
        stored = response.json()["decisions"][KILN_KEY]["edited"]
        assert stored["quote"] == "checked by hand" and stored["description"] == SECRET_DESCRIPTION
        assert env.client.post(
            "/api/reports/0/decisions", json={"key": KILN_KEY, "action": "remove"}
        ).status_code == 200  # fmt: skip
    kept = _add(env, 0, KILN_KEY, _kiln(quote="texto del informe"))
    assert kept.json()["decisions"][KILN_KEY]["edited"]["quote"] == "texto del informe"


def test_a_deeply_nested_unit_value_is_a_client_error(
    env: Env, capfd: pytest.CaptureFixture[str]
) -> None:
    for depth in (300, 900, 5000):
        value = b"[" * depth + b"]" * depth
        body = b'{"key":"' + KILN_KEY.encode() + b'","value":' + value + b"}"
        status, raw = _post_raw(
            env,
            "/api/reports/0/units",
            [JSON_TYPE, ("Content-Length", str(len(body)))],
            body,
        )
        assert status in (400, 422), depth  # never a 500
        assert "state file" not in json.loads(raw)["error"]
    assert not _state_file(env).exists()
    assert "Traceback" not in capfd.readouterr().err
    assert env.client.get("/api/reports").status_code == 200


# ---------------------------------------------------------------- the map pin


def _pin(
    env: Env, i: int, lat: object = 37.88, lon: object = -4.78, **kw: object
) -> httpx.Response:
    return env.client.post(f"/api/reports/{i}/pin", json={"lat": lat, "lon": lon}, **kw)  # pyright: ignore[reportArgumentType]


def _choose(env: Env, i: int, iaph_id: object, **kw: object) -> httpx.Response:
    return env.client.post(f"/api/reports/{i}/catalogue", json={"iaph_id": iaph_id}, **kw)  # pyright: ignore[reportArgumentType]


def test_a_pin_is_saved_and_comes_back_in_the_detail(env: Env) -> None:
    response = _pin(env, 0, 37.884321, -4.779012)
    assert response.status_code == 200
    assert response.json()["pin"] == {"lat": 37.884321, "lon": -4.779012}
    assert env.client.get("/api/reports/0").json()["pin"] == {"lat": 37.884321, "lon": -4.779012}
    assert load_state(_state_file(env)).reports["9/1"].pin == Pin(lat=37.884321, lon=-4.779012)
    assert env.client.get("/api/reports/1").json()["pin"] is None  # only that report
    assert "pin" in env.client.get("/api/reports/1").json()["pending"]
    assert "pin" not in env.client.get("/api/reports/0").json()["pending"]


def test_a_later_pin_replaces_the_earlier_one(env: Env) -> None:
    _pin(env, 0, 37.5, -4.7)
    _pin(env, 0, 37.6, -4.6)
    assert load_state(_state_file(env)).reports["9/1"].pin == Pin(lat=37.6, lon=-4.6)


def test_a_pin_is_stored_to_six_decimals(env: Env) -> None:
    _pin(env, 0, 37.88432123456789, -4.77901298765)
    assert load_state(_state_file(env)).reports["9/1"].pin == Pin(lat=37.884321, lon=-4.779013)


BAD_PINS: list[tuple[object, object]] = [
    (91, -4.7),
    (-91, -4.7),
    (37.5, 181),
    (37.5, -181),
    ("37.5", "-4.7"),
    (True, False),
    (None, None),
    (37.5, None),
    (float("nan"), -4.7),
    (float("inf"), -4.7),
    (0, 0),  # inside the globe, far outside Andalusia
    (-4.7, 37.5),  # latitude and longitude swapped
    (37.5, 4.7),  # a lost minus sign
    (45.0, -4.7),
    (343500, 4196000),  # UTM typed into the pin box
]


@pytest.mark.parametrize(("lat", "lon"), BAD_PINS)
def test_a_pin_out_of_range_or_outside_andalusia_is_422_and_changes_nothing(
    env: Env, lat: object, lon: object
) -> None:
    _pin(env, 0, 37.5, -4.7)
    before = _state_file(env).read_bytes()
    response = env.client.post(
        "/api/reports/0/pin", content=json.dumps({"lat": lat, "lon": lon}).encode(),
        headers={"Content-Type": "application/json"},
    )  # fmt: skip
    assert response.status_code == 422, (lat, lon)
    assert "error" in response.json()
    assert _state_file(env).read_bytes() == before


def test_a_pin_needs_both_numbers_and_ignores_nothing_else(env: Env) -> None:
    shapes: list[object] = [{}, {"lat": 37.5}, {"lon": -4.7}, [], "x", 7]
    for shape in shapes:
        assert env.client.post("/api/reports/0/pin", json=shape).status_code == 422, shape
    assert not _state_file(env).exists()


def test_the_edges_of_andalusia_are_accepted(env: Env) -> None:
    for lat, lon in ((35.9, -7.5), (38.8, -1.6), (37.3, -5.9), (36.1, -5.35)):
        assert _pin(env, 0, lat, lon).status_code == 200, (lat, lon)


def test_a_pin_on_an_unknown_report_is_404(env: Env) -> None:
    assert _pin(env, 9).status_code == 404


def test_changing_the_pin_of_a_done_report_reopens_it_and_the_key_follows(env: Env) -> None:
    _resolve_all(env, 0)
    _pin(env, 0)
    _choose(env, 0, None)
    assert env.client.post("/api/reports/0/done", json={}).status_code == 200
    assert "9/1" in json.loads((env.tmp / "key.json").read_text())
    response = _pin(env, 0, 37.6, -4.6)
    assert response.json()["done"] is False
    assert json.loads((env.tmp / "key.json").read_text()) == {}
    assert load_state(_state_file(env)).reports["9/1"].pin == Pin(lat=37.6, lon=-4.6)


def test_the_key_holds_the_pin_as_a_fact_and_the_log_no_value(env: Env) -> None:
    _resolve_all(env, 0)
    _pin(env, 0, 37.884321, -4.779012)
    _choose(env, 0, "100")
    assert env.client.post("/api/reports/0/done", json={}).status_code == 200
    key = json.loads((env.tmp / "key.json").read_text())["9/1"]
    assert key["location"]["lat"] == 37.884321 and key["location"]["lon"] == -4.779012
    assert key["catalogue"]["iaph_id"] == "100"
    log = (env.tmp / "decisions.json").read_text()
    assert "37.884321" not in log and "-4.779012" not in log


def test_a_pin_write_failure_is_generic_and_quiet(
    env: Env, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    def boom(*_args: object) -> None:
        raise OSError(f"{env.tmp}/secret-place")

    monkeypatch.setattr("estratos.keycheck_server.save_state", boom)
    response = _pin(env, 0)
    assert response.status_code == 500
    assert str(env.tmp) not in response.text
    err = capfd.readouterr().err
    assert str(env.tmp) not in err and "Traceback" not in err


def _interleave_with_a_decision(
    env: Env, monkeypatch: pytest.MonkeyPatch, path: str, body: dict[str, object]
) -> None:
    """A write on `path` and a decision at the same moment: neither may be lost."""
    real = save_state

    def slow(state_path: Path, state: object) -> None:
        time.sleep(0.15)
        real(state_path, state)  # pyright: ignore[reportArgumentType]

    monkeypatch.setattr("estratos.keycheck_server.save_state", slow)
    codes: dict[str, int] = {}

    def write() -> None:
        with httpx.Client(base_url=env.base) as c:
            codes["write"] = c.post(path, json=body).status_code

    def decide() -> None:
        with httpx.Client(base_url=env.base) as c:
            codes["decide"] = c.post(
                "/api/reports/0/decisions", json={"key": "municipality", "action": "a"}
            ).status_code

    threads = [threading.Thread(target=write), threading.Thread(target=decide)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert codes == {"write": 200, "decide": 200}


def test_a_pin_cannot_interleave_with_a_decision(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    _interleave_with_a_decision(env, monkeypatch, "/api/reports/0/pin", {"lat": 37.5, "lon": -4.7})
    saved = load_state(_state_file(env)).reports["9/1"]
    assert saved.pin == Pin(lat=37.5, lon=-4.7) and "municipality" in saved.decisions


def test_a_catalogue_choice_cannot_interleave_with_a_decision(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    _interleave_with_a_decision(env, monkeypatch, "/api/reports/0/catalogue", {"iaph_id": "100"})
    saved = load_state(_state_file(env)).reports["9/1"]
    assert saved.catalogue == CatalogueChoice(iaph_id="100") and "municipality" in saved.decisions


# ---------------------------------------------------------------- parse-position


def _parse(env: Env, text: object, **kw: object) -> httpx.Response:
    return env.client.post("/api/parse-position", json={"text": text}, **kw)  # pyright: ignore[reportArgumentType]


def test_parse_position_reads_decimal_degrees_without_a_datum_note(env: Env) -> None:
    response = _parse(env, "37,88 -4,78")
    assert response.status_code == 200
    assert response.json() == {
        "lat": 37.88, "lon": -4.78, "datum": None, "zone": None, "zone_assumed": False,
    }  # fmt: skip


def test_parse_position_converts_utm_and_labels_the_datum(env: Env) -> None:
    body = _parse(env, "343500 4196000 30").json()
    assert body["lat"] == pytest.approx(37.898076, abs=1e-5)
    assert body["lon"] == pytest.approx(-4.779983, abs=1e-5)
    assert body["datum"] == "ETRS89 assumed"
    assert body["zone"] == 30 and body["zone_assumed"] is False


def test_parse_position_says_when_the_zone_was_assumed(env: Env) -> None:
    body = _parse(env, "343500 4196000").json()
    assert body["zone"] == 30 and body["zone_assumed"] is True
    other = _parse(env, "700000 4200000 29S").json()
    assert other["zone"] == 29 and other["zone_assumed"] is False and other["lat"] > 0


@pytest.mark.parametrize(
    "text", ["", "hello", "52.5", "37 52 48 -4 46 48", "50000 4196000", "x" * 500]
)
def test_parse_position_garbage_is_422_naming_the_formats(env: Env, text: str) -> None:
    response = _parse(env, text)
    assert response.status_code == 422
    assert "decimal degrees" in response.json()["error"] and "UTM" in response.json()["error"]
    assert text[:20] not in response.json()["error"] or text == ""  # the text is not echoed


def test_parse_position_needs_text(env: Env) -> None:
    shapes: list[object] = [{}, {"text": 5}, {"text": None}, [], "x"]
    for shape in shapes:
        assert env.client.post("/api/parse-position", json=shape).status_code == 422, shape
    assert not _state_file(env).exists()


# ---------------------------------------------------------------- catalogue search and choice


def test_search_returns_the_catalogue_results_in_the_documented_shape(env: Env) -> None:
    response = env.client.get("/api/catalogue", params={"q": "villa inventada"})
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/json"
    body = response.json()
    assert body["available"] is True
    assert body["items"] == [
        {
            "id": "100", "name": "Villa Inventada", "municipality": "Villanueva",
            "type": "Villa", "url": ITEM_URL.format(id="100"),
        },
        {
            "id": "103", "name": "Villa Inventada Menor", "municipality": "Pueblo Nuevo",
            "type": "Villa", "url": ITEM_URL.format(id="103"),
        },
    ]  # fmt: skip


def test_search_filters_by_municipality_and_passes_accents_through(env: Env) -> None:
    body = env.client.get("/api/catalogue", params={"q": "VILLA", "municipality": "pueblo nuevo"})
    assert [i["id"] for i in body.json()["items"]] == ["103"]
    accented = env.client.get(
        "/api/catalogue", params={"q": "Cortijo", "municipality": "Pueblo Nuévo"}
    )
    assert [i["id"] for i in accented.json()["items"]] == ["102"]
    assert env.server.catalogue.searches[-1] == ("Cortijo", "Pueblo Nuévo")  # type: ignore[attr-defined]


def test_search_with_nothing_to_search_is_empty_without_asking_the_catalogue(env: Env) -> None:
    for query in ("", "q=", "q=%20%20", "municipality=Villanueva"):
        body = env.client.get(f"/api/catalogue?{query}").json()
        assert body == {"available": True, "items": []}, query
    assert isinstance(env.server.catalogue, FakeCatalogue) and env.server.catalogue.searches == []


@pytest.mark.parametrize(
    "query",
    [
        "q=" + "a" * 201,
        "q=a&municipality=" + "b" * 101,
        "q=a&q=b",
        "q=a%00b",
        "q=a&municipality=a&municipality=b",
    ],
)
def test_search_validates_and_bounds_its_query(env: Env, query: str) -> None:
    response = env.client.get(f"/api/catalogue?{query}")
    assert response.status_code == 422
    assert response.headers["content-type"] == "application/json"
    assert "error" in response.json()


def test_search_is_capped(env: Env) -> None:
    assert isinstance(env.server.catalogue, FakeCatalogue)
    env.server.catalogue.items = [_item(str(n), f"Villa {n}", "Villanueva") for n in range(200)]
    assert len(env.client.get("/api/catalogue", params={"q": "villa"}).json()["items"]) == 20


def test_search_has_the_usual_headers_and_host_check(env: Env) -> None:
    response = env.client.get("/api/catalogue", params={"q": "villa"})
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["cache-control"] == "no-store"
    assert (
        env.client.get("/api/catalogue?q=villa", headers={"Host": "evil.example"}).status_code
        == 403
    )


def test_search_says_when_the_catalogue_was_never_synced(bare: Env) -> None:
    response = bare.client.get("/api/catalogue", params={"q": "villa"})
    assert response.status_code == 200
    assert response.json() == {"available": False, "items": []}


def test_choosing_in_a_never_synced_catalogue_is_422_but_no_item_is_fine(bare: Env) -> None:
    assert _choose(bare, 0, "100").status_code == 422
    assert _choose(bare, 0, None).status_code == 200


def test_a_synced_local_copy_is_searched_by_default(tmp_path: Path) -> None:
    from estratos.store import IaphRow

    db, split, drafts = _build_inputs(tmp_path)
    store = Store(db)
    row = IaphRow(
        id="555", name="Casa Inventada", name_key=fold("Casa Inventada"), code=None,
        province=PROVINCE, municipality="Villanueva", municipality_key="villanueva", type="Casa",
    )  # fmt: skip
    store.replace_iaph([row])
    store.close()
    server = make_server(
        db=db, drafts=drafts, split=split, state=tmp_path / "s.json",
        full_check=tmp_path / "f.json", key_out=tmp_path / "k.json",
        log_out=tmp_path / "l.json", port=0,
    )  # fmt: skip
    thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
    thread.start()
    try:
        with httpx.Client(base_url=f"http://127.0.0.1:{server.port}") as client:
            body = client.get("/api/catalogue", params={"q": "casa", "municipality": "Villanueva"})
            assert body.json()["available"] is True
            assert [i["id"] for i in body.json()["items"]] == ["555"]
            assert (
                client.post("/api/reports/0/catalogue", json={"iaph_id": "555"}).status_code == 200
            )
            assert (
                client.post("/api/reports/0/catalogue", json={"iaph_id": "556"}).status_code == 422
            )
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_a_known_catalogue_id_is_saved(env: Env) -> None:
    response = _choose(env, 0, "101")
    assert response.status_code == 200
    assert response.json()["catalogue"] == {"iaph_id": "101"}
    assert load_state(_state_file(env)).reports["9/1"].catalogue == CatalogueChoice(iaph_id="101")
    assert "catalogue" not in env.client.get("/api/reports/0").json()["pending"]


def test_the_detail_carries_the_chosen_item_for_the_page(env: Env) -> None:
    assert env.client.get("/api/reports/0").json()["catalogue_item"] is None
    _choose(env, 0, "102")
    item = env.client.get("/api/reports/0").json()["catalogue_item"]
    assert item == {
        "id": "102", "name": "Cortijo Ficticio", "municipality": "Pueblo Nuevo",
        "type": "Cortijo", "url": ITEM_URL.format(id="102"),
    }  # fmt: skip


def test_an_unknown_catalogue_id_is_422_and_changes_nothing(env: Env) -> None:
    _choose(env, 0, "100")
    before = _state_file(env).read_bytes()
    for bad in ("999", "", " ", "100 ", "x" * 500, 100, True, ["100"], {"a": 1}):
        response = _choose(env, 0, bad)
        assert response.status_code == 422, bad
        assert "error" in response.json()
    assert env.client.post("/api/reports/0/catalogue", json={}).status_code == 422
    assert env.client.post("/api/reports/0/catalogue", json=[]).status_code == 422
    assert _state_file(env).read_bytes() == before


def test_null_means_confirmed_no_catalogue_item(env: Env) -> None:
    response = _choose(env, 0, None)
    assert response.status_code == 200
    assert response.json()["catalogue"] == {"iaph_id": None}
    assert load_state(_state_file(env)).reports["9/1"].catalogue == CatalogueChoice(iaph_id=None)
    assert "catalogue" not in response.json()["pending"]
    _choose(env, 0, "100")
    assert _choose(env, 0, None).json()["catalogue"] == {"iaph_id": None}


def test_a_catalogue_choice_on_an_unknown_report_is_404(env: Env) -> None:
    assert _choose(env, 9, None).status_code == 404


def test_changing_the_catalogue_of_a_done_report_reopens_it_and_the_key_follows(env: Env) -> None:
    _resolve_all(env, 0)
    _pin(env, 0)
    _choose(env, 0, None)
    assert env.client.post("/api/reports/0/done", json={}).status_code == 200
    response = _choose(env, 0, "100")
    assert response.json()["done"] is False
    assert json.loads((env.tmp / "key.json").read_text()) == {}


def test_the_catalogue_check_happens_inside_the_server_not_the_page(env: Env) -> None:
    assert isinstance(env.server.catalogue, FakeCatalogue)
    env.server.catalogue.items = []
    assert _choose(env, 0, "100").status_code == 422


# ---------------------------------------------------------------- hints from the drafts


def test_the_detail_lists_what_the_drafts_print_for_the_map_and_the_catalogue(env: Env) -> None:
    hints = env.client.get("/api/reports/0").json()["hints"]
    assert hints["printed_coordinates"] == ["37 30 N"]
    assert hints["address"] == ["Calle Inventada 1"]
    assert hints["site_names"] == ["Nombre Secreto"]
    assert hints["municipality"] == ["Valor Secreto A", "Valor Secreto B"]
    assert hints["iaph_url"] == ["https://example.invalid/x"]


# ---------------------------------------------------------------- guards on the new routes

NEW_ROUTES = ["/api/reports/0/pin", "/api/reports/0/catalogue", "/api/parse-position"]


def _new_body(path: str) -> dict[str, object]:
    if path.endswith("pin"):
        return {"lat": 37.5, "lon": -4.7}
    return {"iaph_id": "100"} if path.endswith("catalogue") else {"text": "37.5 -4.7"}


@pytest.mark.parametrize("path", NEW_ROUTES)
def test_new_routes_refuse_a_foreign_host(env: Env, path: str) -> None:
    for host in ("evil.example", f"evil.example:{env.port}", "127.0.0.1"):
        assert (
            env.client.post(path, json=_new_body(path), headers={"Host": host}).status_code == 403
        )
    assert not _state_file(env).exists()


@pytest.mark.parametrize("path", NEW_ROUTES)
def test_new_routes_need_json(env: Env, path: str) -> None:
    body = json.dumps(_new_body(path)).encode()
    for content_type in ("text/plain", "application/x-www-form-urlencoded", "multipart/form-data"):
        response = env.client.post(path, content=body, headers={"Content-Type": content_type})
        assert response.status_code == 415, content_type
    assert not _state_file(env).exists()


@pytest.mark.parametrize("path", NEW_ROUTES)
def test_new_routes_refuse_a_foreign_origin(env: Env, path: str) -> None:
    for origin in ("http://evil.example", f"http://evil.example:{env.port}", "null"):
        response = env.client.post(path, json=_new_body(path), headers={"Origin": origin})
        assert response.status_code == 403, origin
    assert not _state_file(env).exists()


@pytest.mark.parametrize("path", NEW_ROUTES)
def test_new_routes_accept_own_origin_and_no_origin(env: Env, path: str) -> None:
    for origin in (f"http://127.0.0.1:{env.port}", f"http://localhost:{env.port}"):
        assert (
            env.client.post(path, json=_new_body(path), headers={"Origin": origin}).status_code
            == 200
        )
    assert env.client.post(path, json=_new_body(path)).status_code == 200


@pytest.mark.parametrize("path", NEW_ROUTES)
def test_new_routes_answer_bad_bodies_with_json_4xx(env: Env, path: str) -> None:
    for body in (b"null", b"", b"[]", b"7", b"{", b'"x"'):
        lines = [JSON_TYPE, ("Content-Length", str(len(body)))]
        status, raw = _post_raw(env, path, lines, body)
        assert status in (400, 422), body
        assert "error" in json.loads(raw)
    status, raw = _post_raw(env, path, [JSON_TYPE], b"")
    assert status == 411 and "error" in json.loads(raw)
    status, raw = _post_raw(env, path, [JSON_TYPE, ("Transfer-Encoding", "chunked")], b"0\r\n\r\n")
    assert status == 411 and "error" in json.loads(raw)
    big = env.client.post(
        path, content=b" " * 300_000, headers={"Content-Type": "application/json"}
    )
    assert big.status_code == 413
    assert not _state_file(env).exists()


@pytest.mark.parametrize("path", NEW_ROUTES)
def test_new_routes_treat_a_deeply_nested_body_as_a_client_error(
    env: Env, path: str, capfd: pytest.CaptureFixture[str]
) -> None:
    for body in (b"[" * 20000, b'{"lat":' + b"[" * 900 + b"]" * 900 + b"}"):
        lines = [JSON_TYPE, ("Content-Length", str(len(body)))]
        status, raw = _post_raw(env, path, lines, body)
        assert status in (400, 422), len(body)
        assert "state file" not in json.loads(raw)["error"]
    assert not _state_file(env).exists()
    assert "Traceback" not in capfd.readouterr().err


def test_get_on_the_new_write_routes_is_404(env: Env) -> None:
    for path in ("/api/reports/0/pin", "/api/reports/0/catalogue", "/api/parse-position"):
        assert env.client.get(path).status_code == 404


def test_post_on_the_search_route_stays_405(env: Env) -> None:
    assert env.client.post("/api/catalogue", json={}).status_code == 405


# ---------------------------------------------------------------- leaflet and the page headers

VENDOR = "vendor/leaflet"
LEAFLET_FILES = [
    "leaflet.js",
    "leaflet.css",
    "images/layers-2x.png",
    "images/layers.png",
    "images/marker-icon-2x.png",
    "images/marker-icon.png",
    "images/marker-shadow.png",
]
CONTENT_TYPES = {
    ".js": "text/javascript",
    ".css": "text/css",
    ".png": "image/png",
}


@pytest.mark.parametrize("name", LEAFLET_FILES)
def test_leaflet_assets_are_served_with_the_right_content_type(env: Env, name: str) -> None:
    response = env.client.get(f"/{VENDOR}/{name}")
    assert response.status_code == 200
    expected = CONTENT_TYPES[Path(name).suffix]
    assert response.headers["content-type"].startswith(expected)
    packaged = resources.files("estratos") / "keycheck_static" / "vendor" / "leaflet"
    for part in name.split("/"):
        packaged = packaged / part
    assert response.content == packaged.read_bytes() and response.content
    assert response.headers["x-content-type-options"] == "nosniff"


def test_the_map_script_is_served(env: Env) -> None:
    response = env.client.get("/map.js")
    assert response.status_code == 200 and response.headers["content-type"].startswith(
        "text/javascript"
    )
    assert response.content == _asset("map.js").encode()


def test_the_allowlist_is_exactly_the_page_the_scripts_and_leaflet() -> None:
    assert set(STATIC_FILES) == {
        "/", "/app.js", "/app.css", "/map.js", *(f"/{VENDOR}/{n}" for n in LEAFLET_FILES),
    }  # fmt: skip


@pytest.mark.parametrize(
    "path",
    [
        f"/{VENDOR}/LICENSE",
        f"/{VENDOR}/NOTICE.md",
        f"/{VENDOR}/leaflet-src.js",
        f"/{VENDOR}/leaflet.js.map",
        f"/{VENDOR}/images/../leaflet.js",
        f"/{VENDOR}/images/%2e%2e/leaflet.js",
        f"/{VENDOR}/images/",
        f"/{VENDOR}/images/other.png",
        "/vendor/leaflet/",
        "/vendor/",
        "/vendor/other/leaflet.js",
        "/vendor/leaflet/../../app.py",
        "/keycheck_static/vendor/leaflet/leaflet.js",
    ],
)
def test_no_other_vendored_path_is_served(env: Env, path: str) -> None:
    status, _ = raw_get(env, path)
    assert status == 404


def test_the_vendored_files_match_the_hashes_recorded_beside_them() -> None:
    import hashlib
    import re

    root = resources.files("estratos") / "keycheck_static" / "vendor" / "leaflet"
    notice = (root / "NOTICE.md").read_text()
    rows = re.findall(r"^\| `([^`]+)` \| `([0-9a-f]{64})` \|$", notice, re.MULTILINE)
    recorded = {name: digest for name, digest in rows}
    assert set(LEAFLET_FILES) | {"LICENSE"} == set(recorded)
    assert "1.9.4" in notice
    for name, digest in recorded.items():
        path = root
        for part in name.split("/"):
            path = path / part
        assert hashlib.sha256(path.read_bytes()).hexdigest() == digest, name


def test_the_page_may_load_tiles_from_openstreetmap_and_nothing_else_remote(env: Env) -> None:
    csp = env.client.get("/").headers["content-security-policy"]
    directives = {d.split()[0]: d.split()[1:] for d in csp.split("; ") if d}
    assert directives["img-src"] == ["'self'", "https://tile.openstreetmap.org"]
    assert directives["default-src"] == ["'self'"]
    assert "connect-src" not in directives and "script-src" not in directives
    remote = [t for tokens in directives.values() for t in tokens if "://" in t]
    assert remote == ["https://tile.openstreetmap.org"]


def test_the_page_sends_no_path_or_query_to_the_tile_host(env: Env) -> None:
    assert env.client.get("/").headers["referrer-policy"] == "origin"


def test_remote_hosts_in_the_page_files_are_the_two_known_ones() -> None:
    for name in ("app.js", "index.html", "app.css"):
        text = _asset(name)
        assert "http://" not in text and "https://" not in text, name
    js = _asset("map.js")
    assert "http://" not in js
    hosts = {h for h in __import__("re").findall(r"https://([a-z.]+)/", js)}
    assert hosts == {"tile.openstreetmap.org", "guiadigital.iaph.es", "www.openstreetmap.org"}
    assert "innerHTML" not in js and "outerHTML" not in js and "eval(" not in js
