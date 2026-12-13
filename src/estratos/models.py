from dataclasses import dataclass
from typing import Literal

TextQuality = Literal["good", "poor", "empty", "unreadable"]


@dataclass(frozen=True)
class PdfFile:
    url: str
    name: str
    md5: str
    size: int


@dataclass(frozen=True)
class Report:
    handle: str
    aaa_id: str | None
    title: str
    authors: tuple[str, ...]
    abstract: str | None
    province: str | None
    municipality: str | None
    campaign_year: int | None
    issued_year: int | None
    licence: str | None
    handle_url: str
    pdfs: tuple[PdfFile, ...]


@dataclass(frozen=True)
class PageText:
    page: int
    text: str
    failed: bool = False
