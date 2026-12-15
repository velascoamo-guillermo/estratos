"""The key-check server: a local page over the checking session rules.

Reading is open to the page; writing is three routes (a decision, a unit the drafts both
missed, a report done), each behind
the Host, Content-Type and Origin checks, and each one read-modify-write under one lock.
It binds to 127.0.0.1 only, refuses any Host that is not itself, serves a fixed list of
static files, and serves a PDF only from the list the database gave for a split handle.
No path is ever built from a request. It decides nothing: it calls `keycheck`.
Logs and errors carry handles, field names and unit keys only.
"""

import json
import re
import sqlite3
import sys
import threading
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
    Action,
    CheckState,
    DecisionError,
    KeyCheckError,
    KeyReport,
    NewUnit,
    ReportState,
    SplitError,
    add_unit,
    clear_decision,
    ensure_full_check,
    load_key_reports,
    load_split,
    load_state,
    mark_done,
    pending,
    progress,
    record_decision,
    remove_unit,
    save_state,
    shared_error_stats,
    with_hand_marker,
    write_outputs,
)
from estratos.keymerge import GROUPS, AssembleError, unit_payloads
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
_WRITE = re.compile(r"/api/reports/([0-9]{1,6})/(decisions|done|units)")
MAX_BODY = 64 * 1024
_ACTIONS: frozenset[str] = frozenset({"a", "b", "edit", "drop", "confirm", "clear", "remove"})
_FAILED = "the request failed: the state file or a report could not be read or written"

_PAGE_CSP = (
    "default-src 'self'; frame-src 'self'; object-src 'none'; base-uri 'none'; "
    "form-action 'none'; frame-ancestors 'self'"
)


class ServerSetupError(KeyCheckError):
    """An input the server needs is missing or unusable."""


class _Refused(Exception):
    """A request to answer with an error status and a short message."""

    def __init__(self, status: HTTPStatus, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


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
        self.write_lock = threading.Lock()  # one read-modify-write of the state at a time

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


def _reconcile_outputs(
    reports: list[KeyReport], state_path: Path, key_out: Path, log_out: Path
) -> None:
    """Rewrite the key and the log from the state, but never shrink them.

    A key that holds a report the state does not have as done is the only copy of finished
    work (the state may have been lost): refuse to start and name the handles.
    """
    try:
        state = load_state(state_path)
        done = {r.handle for r in reports if state.reports.get(r.handle, ReportState()).done}
        kept: set[str] = set()
        if key_out.exists():
            kept = set(cast(dict[str, object], json.loads(key_out.read_text())))
        stale = sorted(kept - done)
        if stale:
            raise ServerSetupError(
                "the key holds reports the state does not have as done: "
                + ", ".join(stale)
                + ". Restore the state or move the key aside, then start again"
            )
        if done:
            write_outputs(reports, state, key_out, log_out)
    except (AssembleError, OSError, ValueError, TypeError) as exc:
        raise ServerSetupError("the key and the log could not be rewritten from the state") from exc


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
    if state.exists():  # a crash between saving the state and writing the outputs
        _reconcile_outputs(reports, state, key_out, log_out)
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


_NOT_UNITS = ("pin", "catalogue")


def _stats(source: _Source, state: CheckState) -> dict[str, JsonValue]:
    stats = shared_error_stats(source.reports, state).model_dump(mode="json")
    return {**stats, "progress": progress(source.reports, state).model_dump(mode="json")}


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
        "units_left": len([k for k in pending(report, rs) if k not in _NOT_UNITS]),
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
            self._internal_error(exc)

    def _internal_error(self, exc: Exception) -> None:
        print(f"request failed: {type(exc).__name__}", file=sys.stderr)
        body = json.dumps({"error": _FAILED}).encode()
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
        if path == "/api/stats":
            self._json(_stats(source, load_state(source.state_path)))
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
        match = _WRITE.fullmatch(urlsplit(self.path).path)
        if match is None:
            self._reply(
                HTTPStatus.METHOD_NOT_ALLOWED, b"Method Not Allowed", "text/plain", {"Allow": "GET"}
            )
            return
        index = int(match.group(1))
        if index >= len(self.server.source.reports):
            self._fail(HTTPStatus.NOT_FOUND)
            return
        try:
            body = self._body()
            if match.group(2) == "decisions":
                self._decide(index, body)
            elif match.group(2) == "units":
                self._add_unit(index, body)
            else:
                self._done(index)
        except _Refused as refused:
            self._error(refused.status, refused.message)
        except RecursionError:  # a body nested too deeply is the client's mistake
            self._error(HTTPStatus.BAD_REQUEST, "the body is nested too deeply")
        except Exception as exc:  # noqa: BLE001 - one short line and a generic 500
            self._internal_error(exc)

    def _error(self, status: HTTPStatus, message: str, **extra: JsonValue) -> None:
        self._reply(status, json.dumps({"error": message, **extra}).encode(), "application/json")

    def _body(self) -> JsonValue:
        """The JSON body; `_Refused` for a body that cannot be read."""
        raw_length = self.headers.get("Content-Length")
        if raw_length is None or self.headers.get("Transfer-Encoding") is not None:
            self.close_connection = True
            raise _Refused(HTTPStatus.LENGTH_REQUIRED, "the body needs a Content-Length")
        try:
            length = int(raw_length)
        except ValueError:
            length = -1
        if length < 0:
            self.close_connection = True
            raise _Refused(HTTPStatus.BAD_REQUEST, "the body length is not valid")
        if length > MAX_BODY:
            self.close_connection = True
            self.rfile.read(min(length, 16 * MAX_BODY))
            raise _Refused(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "the body is too large")
        try:
            return cast(JsonValue, json.loads(self.rfile.read(length)))
        except ValueError as exc:  # RecursionError is not one: do_POST answers it
            raise _Refused(HTTPStatus.BAD_REQUEST, "the body is not valid JSON") from exc

    def _decide(self, index: int, body: JsonValue) -> None:
        source = self.server.source
        report = source.reports[index]
        key = body.get("key") if isinstance(body, dict) else None
        action = body.get("action") if isinstance(body, dict) else None
        edited = body.get("edited") if isinstance(body, dict) else None
        if not isinstance(key, str) or not isinstance(action, str) or action not in _ACTIONS:
            self._error(HTTPStatus.UNPROCESSABLE_ENTITY, "the request needs a key and an action")
            return
        with self.server.write_lock:
            state = load_state(source.state_path)
            was_done = state.reports.get(report.handle, ReportState()).done
            try:
                if action == "clear":
                    clear_decision(state, report, key)
                elif action == "remove":
                    remove_unit(state, report, key)
                else:
                    value = with_hand_marker(edited) if action == "edit" else None
                    record_decision(state, report, key, cast(Action, action), value)
            except (DecisionError, AssembleError) as exc:
                self._error(HTTPStatus.UNPROCESSABLE_ENTITY, str(exc))
                return
            save_state(source.state_path, state)
            if was_done:  # the report is open again: the key must not keep it
                write_outputs(source.reports, state, source.key_out, source.log_out)
            detail = _detail(source, index, state)
        self._json(detail)

    def _add_unit(self, index: int, body: JsonValue) -> None:
        """A unit neither draft has; every rule (mode, key, validation) is `add_unit`'s."""
        source = self.server.source
        report = source.reports[index]
        key = body.get("key") if isinstance(body, dict) else None
        if not isinstance(body, dict) or not isinstance(key, str) or "value" not in body:
            self._error(HTTPStatus.UNPROCESSABLE_ENTITY, "the request needs a key and a value")
            return
        with self.server.write_lock:
            state = load_state(source.state_path)
            was_done = state.reports.get(report.handle, ReportState()).done
            try:
                add_unit(state, report, NewUnit(key=key, value=with_hand_marker(body["value"])))
            except (DecisionError, AssembleError) as exc:
                self._error(HTTPStatus.UNPROCESSABLE_ENTITY, str(exc))
                return
            save_state(source.state_path, state)
            if was_done:  # the report is open again: the key must not keep it
                write_outputs(source.reports, state, source.key_out, source.log_out)
            detail = _detail(source, index, state)
        self._json(detail)

    def _done(self, index: int) -> None:
        source = self.server.source
        report = source.reports[index]
        with self.server.write_lock:
            state = load_state(source.state_path)
            left = pending(report, state.reports.get(report.handle, ReportState()))
            if left:
                self._error(
                    HTTPStatus.CONFLICT,
                    f"{report.handle}: still pending: {', '.join(left)}",
                    pending=cast(JsonValue, left),
                )
                return
            try:
                mark_done(state, report)
            except (DecisionError, AssembleError) as exc:
                self._error(HTTPStatus.UNPROCESSABLE_ENTITY, str(exc))
                return
            save_state(source.state_path, state)
            write_outputs(source.reports, state, source.key_out, source.log_out)
            detail = _detail(source, index, state)
        self._json(detail)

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
