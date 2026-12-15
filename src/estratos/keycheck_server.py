"""The key-check server: a local, read-only page over the checking session rules.

It binds to 127.0.0.1 only, refuses any Host that is not itself, serves a fixed list of
static files, and serves a PDF only from the list the database gave for a split handle.
No path is ever built from a request. It decides nothing: it calls `keycheck`.
Logs and errors carry handles, field names and unit keys only.
"""

import json
import re
import sqlite3
import sys
from dataclasses import dataclass
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from pathlib import Path
from typing import cast
from urllib.parse import urlsplit

from pydantic import JsonValue

from estratos.keycheck import (
    FULL_CHECK_SEED,
    CheckState,
    KeyCheckError,
    KeyReport,
    ReportState,
    SplitError,
    ensure_full_check,
    load_key_reports,
    load_split,
    load_state,
    pending,
)
from estratos.keymerge import GROUPS, unit_payloads
from estratos.record import LABELS
from estratos.store import Store

HOST = "127.0.0.1"

# url path -> (resource name in estratos/keycheck_static, content type). Nothing else is served.
STATIC_FILES: dict[str, tuple[str, str]] = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/app.css": ("app.css", "text/css; charset=utf-8"),
}

_PDF = re.compile(r"/pdf/([0-9]{1,6})/([0-9]{1,6})")
_REPORT = re.compile(r"/api/reports/([0-9]{1,6})")

_PAGE_CSP = (
    "default-src 'self'; frame-src 'self'; object-src 'none'; base-uri 'none'; "
    "form-action 'none'; frame-ancestors 'self'"
)


class ServerSetupError(KeyCheckError):
    """An input the server needs is missing or unusable."""


@dataclass(frozen=True)
class _Source:
    """What the server was started with. The state file is read again on every request."""

    reports: list[KeyReport]
    dev: frozenset[str]
    pdfs: dict[str, dict[int, Path]]  # handle -> file position -> local file, from the db only
    state_path: Path
    key_out: Path
    log_out: Path


def _split_meta(path: Path) -> tuple[str, frozenset[str]]:
    """The split's province and its dev handles."""
    try:
        data = cast(dict[str, object], json.loads(path.read_text()))
        province = data["province"]
        dev = cast(list[object], data["dev"])
        if not isinstance(province, str) or not all(isinstance(h, str) for h in dev):
            raise TypeError("bad province or dev list")
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise SplitError("the split file has no usable province and dev list") from exc
    return province, frozenset(cast(list[str], dev))


def _local_pdfs(db: Path, province: str) -> dict[str, dict[int, Path]]:
    try:
        store = Store(db)
    except sqlite3.Error as exc:
        raise ServerSetupError("the database cannot be opened") from exc
    try:
        found: dict[str, dict[int, Path]] = {}
        for handle, position, path in store.local_pdfs(province=province):
            found.setdefault(handle, {})[position] = path
        return found
    except sqlite3.Error as exc:
        raise ServerSetupError("the database cannot be read") from exc
    finally:
        store.close()


class KeyCheckServer(ThreadingHTTPServer):
    """Loopback-only server; `source` is what the pages are built from."""

    daemon_threads = True

    def __init__(self, port: int, source: _Source) -> None:
        super().__init__((HOST, port), _Handler)
        self.source = source

    def handle_error(self, request: object, client_address: object) -> None:
        """One short line, never a traceback: tracebacks carry paths and values."""
        exc = sys.exc_info()[1]
        print(f"request failed: {type(exc).__name__}", file=sys.stderr)

    @property
    def port(self) -> int:
        return self.server_address[1]

    @property
    def url(self) -> str:
        return f"http://{HOST}:{self.port}/"


def make_server(
    *,
    db: Path,
    drafts: Path,
    split: Path,
    state: Path,
    full_check: Path,
    key_out: Path,
    log_out: Path,
    port: int,
) -> KeyCheckServer:
    """Check the inputs, store the full-check list if it is absent, and bind the server.

    The only file this writes is `full_check` (the kept full-check draw), and only when absent.
    """
    if not db.is_file():
        raise ServerSetupError("the database is missing: run harvest and fetch-pdfs first")
    if not split.is_file():
        raise ServerSetupError("the split file is missing: run key-split first")
    if not drafts.is_dir():
        raise ServerSetupError("the drafts folder is missing")
    handles = load_split(split)
    if not handles:
        raise ServerSetupError("the split lists no reports")
    province, dev = _split_meta(split)
    stored = ensure_full_check(full_check, handles, FULL_CHECK_SEED)
    reports = load_key_reports(split, drafts, stored)
    source = _Source(reports, dev, _local_pdfs(db, province), state, key_out, log_out)
    return KeyCheckServer(port, source)


def _files(source: _Source, report: KeyReport) -> list[dict[str, JsonValue]]:
    listed = source.pdfs.get(report.handle, {})
    return [{"n": n, "name": listed[n].name} for n in sorted(listed)]


def _summary(source: _Source, index: int, state: CheckState) -> dict[str, JsonValue]:
    report = source.reports[index]
    rs = state.reports.get(report.handle, ReportState())
    return {
        "index": index,
        "handle": report.handle,
        "split": "dev" if report.handle in source.dev else "heldout",
        "full_check": report.full_check,
        "done": rs.done,
        "pending": len(pending(report, rs)),
    }


def _labels() -> dict[str, JsonValue]:
    return {
        enum.__name__: {value: {"es": label.es, "en": label.en} for value, label in labels.items()}
        for enum, labels in LABELS.items()
    }


def _detail(source: _Source, index: int, state: CheckState) -> dict[str, JsonValue]:
    report = source.reports[index]
    rs = state.reports.get(report.handle, ReportState())
    return {
        **_summary(source, index, state),
        "files": cast(JsonValue, _files(source, report)),
        "groups": list(GROUPS),
        "diffs": [d.model_dump(mode="json") for d in report.comparison.diffs],
        "payloads": {"a": unit_payloads(report.a), "b": unit_payloads(report.b)},
        "decisions": {k: d.model_dump(mode="json") for k, d in rs.decisions.items()},
        "pin": None if rs.pin is None else rs.pin.model_dump(mode="json"),
        "catalogue": None if rs.catalogue is None else rs.catalogue.model_dump(mode="json"),
        "pending": cast(JsonValue, pending(report, rs)),
        "labels": _labels(),
    }


class _Handler(BaseHTTPRequestHandler):
    server: KeyCheckServer  # pyright: ignore[reportIncompatibleVariableOverride]

    # ------------------------------------------------------------ checks

    def _own_hosts(self) -> set[str]:
        return {f"{HOST}:{self.server.port}", f"localhost:{self.server.port}"}

    def _reply(
        self,
        status: HTTPStatus,
        body: bytes,
        content_type: str,
        extra: dict[str, str] | None = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        for name, value in (extra or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def _fail(self, status: HTTPStatus) -> None:
        self._reply(status, status.phrase.encode(), "text/plain; charset=utf-8")

    def _json(self, data: object) -> None:
        self._reply(HTTPStatus.OK, json.dumps(data).encode(), "application/json")

    def _host_ok(self) -> bool:
        if self.headers.get("Host") in self._own_hosts():
            return True
        self._fail(HTTPStatus.FORBIDDEN)
        return False

    # ------------------------------------------------------------ routes

    def do_GET(self) -> None:
        try:
            self._get()
        except Exception as exc:  # noqa: BLE001 - any failure becomes one short line and a 500
            # The message of the error is not sent: it may name a path or a value.
            print(f"request failed: {type(exc).__name__}", file=sys.stderr)
            body = json.dumps(
                {"error": "the request failed: the state file or a report could not be read"}
            ).encode()
            self._reply(HTTPStatus.INTERNAL_SERVER_ERROR, body, "application/json")

    def _get(self) -> None:
        if not self._host_ok():
            return
        path = urlsplit(self.path).path  # the query (the iframe nonce) is ignored
        static = STATIC_FILES.get(path)
        if static is not None:
            self._static(*static)
            return
        source = self.server.source
        if path == "/api/reports":
            state = load_state(source.state_path)
            self._json([_summary(source, i, state) for i in range(len(source.reports))])
            return
        if (m := _REPORT.fullmatch(path)) and int(m.group(1)) < len(source.reports):
            self._json(_detail(source, int(m.group(1)), load_state(source.state_path)))
            return
        if m := _PDF.fullmatch(path):
            self._pdf(int(m.group(1)), int(m.group(2)))
            return
        self._fail(HTTPStatus.NOT_FOUND)

    def do_POST(self) -> None:
        if not self._host_ok():
            return
        media = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if media != "application/json":
            self._fail(HTTPStatus.UNSUPPORTED_MEDIA_TYPE)
            return
        origin = self.headers.get("Origin")
        if origin is not None and origin not in {f"http://{h}" for h in self._own_hosts()}:
            self._fail(HTTPStatus.FORBIDDEN)
            return
        # No write routes in this version of the tool.
        self._reply(
            HTTPStatus.METHOD_NOT_ALLOWED, b"Method Not Allowed", "text/plain", {"Allow": "GET"}
        )

    def _static(self, name: str, content_type: str) -> None:
        body = (resources.files("estratos") / "keycheck_static" / name).read_bytes()
        extra = {"Content-Security-Policy": _PAGE_CSP} if name == "index.html" else None
        self._reply(HTTPStatus.OK, body, content_type, extra)

    def _pdf(self, index: int, n: int) -> None:
        source = self.server.source
        if index >= len(source.reports):
            self._fail(HTTPStatus.NOT_FOUND)
            return
        local = source.pdfs.get(source.reports[index].handle, {}).get(n)
        if local is None:
            self._fail(HTTPStatus.NOT_FOUND)
            return
        try:
            body = local.read_bytes()
        except OSError:
            self._fail(HTTPStatus.NOT_FOUND)
            return
        self._reply(
            HTTPStatus.OK,
            body,
            "application/pdf",
            {"Content-Disposition": "inline; filename=report.pdf"},
        )

    def log_message(self, format: str, *args: object) -> None:
        """No request log: nothing to leak, nothing to clutter the terminal."""
