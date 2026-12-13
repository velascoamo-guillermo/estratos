import time
import xml.etree.ElementTree as ET
from collections.abc import Callable, Iterator
from dataclasses import dataclass

import httpx

from estratos.models import PdfFile, Report

_OAI = "{http://www.openarchives.org/OAI/2.0/}"
_XOAI = "{http://www.lyncode.com/xoai}"


def _child(node: ET.Element, name: str) -> ET.Element | None:
    for c in node.findall(f"{_XOAI}element"):
        if c.get("name") == name:
            return c
    return None


def _field(node: ET.Element, name: str) -> str | None:
    for f in node.findall(f"{_XOAI}field"):
        if f.get("name") == name and f.text and f.text.strip():
            return f.text.strip()
    return None


def _values(dc: ET.Element, *path: str) -> list[str]:
    """Every `value` field under the language element(s) at `path`, any language."""
    node: ET.Element | None = dc
    for name in path:
        node = _child(node, name) if node is not None else None
    if node is None:
        return []
    out: list[str] = []
    for lang in node.findall(f"{_XOAI}element"):
        for f in lang.findall(f"{_XOAI}field"):
            if f.get("name") == "value" and f.text and f.text.strip():
                out.append(f.text.strip())
    return out


def _first(dc: ET.Element, *path: str) -> str | None:
    vals = _values(dc, *path)
    return vals[0] if vals else None


def _year(value: str | None) -> int | None:
    return int(value) if value is not None and value.isascii() and value.isdigit() else None


def _pdfs(root: ET.Element) -> tuple[PdfFile, ...]:
    bundles = _child(root, "bundles")
    if bundles is None:
        return ()
    pdfs: list[PdfFile] = []
    for bundle in bundles.findall(f"{_XOAI}element"):
        if _field(bundle, "name") != "ORIGINAL":
            continue
        streams = _child(bundle, "bitstreams")
        if streams is None:
            continue
        for bs in streams.findall(f"{_XOAI}element"):
            url = _field(bs, "url")
            size = _field(bs, "size")
            if _field(bs, "format") != "application/pdf" or url is None:
                continue
            pdfs.append(
                PdfFile(
                    url=url,
                    name=_field(bs, "name") or "",
                    md5=_field(bs, "checksum") or "",
                    size=int(size) if size is not None and size.isascii() and size.isdigit() else 0,
                )
            )
    return tuple(pdfs)


def _is_deleted(record: ET.Element) -> bool:
    header = record.find(f"{_OAI}header")
    return header is not None and header.get("status") == "deleted"


def _parse_record(record: ET.Element) -> Report | None:
    outer = record.find(f"{_OAI}metadata")
    root = outer.find(f"{_XOAI}metadata") if outer is not None else None
    if root is None:
        return None
    dc = _child(root, "dc")
    others = _child(root, "others")
    handle = _field(others, "handle") if others is not None else None
    if dc is None or handle is None:
        return None
    return Report(
        handle=handle,
        aaa_id=_first(dc, "identifier"),
        title=_first(dc, "title") or "",
        authors=tuple(_values(dc, "contributor", "author")),
        abstract=_first(dc, "description", "abstract"),
        province=_first(dc, "coverage", "spatial"),
        municipality=_first(dc, "coverage"),
        campaign_year=_year(_first(dc, "coverage", "temporal")),
        issued_year=_year(_first(dc, "date", "issued")),
        licence=_first(dc, "rights"),
        handle_url=_first(dc, "identifier", "uri") or "",
        pdfs=_pdfs(root),
    )


@dataclass(frozen=True)
class ParsedPage:
    reports: list[Report]
    token: str | None
    deleted: int
    unparseable: int


@dataclass
class SkipCounts:
    deleted: int = 0
    unparseable: int = 0


def parse_xoai_page_detailed(xml: bytes) -> ParsedPage:
    """Parse one ListRecords page, counting the records that were skipped and why."""
    root = ET.fromstring(xml)
    reports: list[Report] = []
    deleted = unparseable = 0
    for record in root.iter(f"{_OAI}record"):
        if _is_deleted(record):
            deleted += 1
            continue
        report = _parse_record(record)
        if report is None:
            unparseable += 1
        else:
            reports.append(report)
    token = root.find(f".//{_OAI}resumptionToken")
    text = token.text.strip() if token is not None and token.text else ""
    return ParsedPage(reports, text or None, deleted, unparseable)


def parse_xoai_page(xml: bytes) -> tuple[list[Report], str | None]:
    """Parse one ListRecords page: (reports, resumption token or None on the last page)."""
    page = parse_xoai_page_detailed(xml)
    return page.reports, page.token


class HarvestError(Exception):
    """The harvest cannot continue: retries exhausted, HTTP 4xx, or an OAI-PMH error."""


_BACKOFF_S = (2.0, 4.0, 8.0)
_MAX_RETRY_AFTER_S = 60.0


def _retry_after(response: httpx.Response) -> float | None:
    value = response.headers.get("Retry-After", "").strip()
    if value.isascii() and value.isdigit():
        return min(float(value), _MAX_RETRY_AFTER_S)
    return None


def _get(
    client: httpx.Client, base_url: str, params: dict[str, str], sleep: Callable[[float], None]
) -> bytes:
    for wait in (*_BACKOFF_S, None):
        try:
            response = client.get(base_url, params=params)
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            failure = repr(exc)
        else:
            if response.status_code < 400:
                return response.content
            if response.status_code == 429:
                override = _retry_after(response)
                if override is not None and wait is not None:
                    wait = override
            elif response.status_code < 500:
                raise HarvestError(f"HTTP {response.status_code} from {base_url}")
            failure = f"HTTP {response.status_code}"
        if wait is None:
            raise HarvestError(f"giving up after {len(_BACKOFF_S)} retries: {failure}")
        sleep(wait)
    raise AssertionError("unreachable")


def _check_oai_error(xml: bytes) -> bool:
    """Raise on an OAI-PMH error; return True for `noRecordsMatch` (empty set)."""
    try:
        root = ET.fromstring(xml)
    except ET.ParseError as exc:
        raise HarvestError(f"malformed OAI-PMH response: {exc}") from exc
    error = root.find(f"{_OAI}error")
    if error is None:
        return False
    code = error.get("code", "")
    if code == "noRecordsMatch":
        return True
    raise HarvestError(f"OAI-PMH error {code}: {(error.text or '').strip()}")


def iter_reports(
    client: httpx.Client,
    base_url: str,
    set_spec: str,
    *,
    delay_s: float = 1.0,
    sleep: Callable[[float], None] = time.sleep,
    skips: SkipCounts | None = None,
) -> Iterator[Report]:
    """Walk every ListRecords page of a set, following resumption tokens."""
    params = {"verb": "ListRecords", "metadataPrefix": "xoai", "set": set_spec}
    first = True
    while True:
        if not first:
            sleep(delay_s)
        first = False
        xml = _get(client, base_url, params, sleep)
        if _check_oai_error(xml):
            return
        page = parse_xoai_page_detailed(xml)
        if skips is not None:
            skips.deleted += page.deleted
            skips.unparseable += page.unparseable
        yield from page.reports
        if page.token is None:
            return
        params = {"verb": "ListRecords", "resumptionToken": page.token}
