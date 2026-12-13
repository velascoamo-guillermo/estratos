import xml.etree.ElementTree as ET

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
    return int(value) if value is not None and value.isdigit() else None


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
                    size=int(size) if size is not None and size.isdigit() else 0,
                )
            )
    return tuple(pdfs)


def _parse_record(record: ET.Element) -> Report | None:
    header = record.find(f"{_OAI}header")
    if header is not None and header.get("status") == "deleted":
        return None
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


def parse_xoai_page(xml: bytes) -> tuple[list[Report], str | None]:
    """Parse one ListRecords page: (reports, resumption token or None on the last page)."""
    root = ET.fromstring(xml)
    reports: list[Report] = []
    for record in root.iter(f"{_OAI}record"):
        report = _parse_record(record)
        if report is not None:
            reports.append(report)
    token = root.find(f".//{_OAI}resumptionToken")
    text = token.text.strip() if token is not None and token.text else ""
    return reports, text or None
