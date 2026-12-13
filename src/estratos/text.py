import logging
import re
from pathlib import Path

from pypdf import PdfReader

from estratos.models import PageText, TextQuality

# pypdf logs recoverable problems in odd PDFs as warnings; keep real errors only.
logging.getLogger("pypdf").setLevel(logging.ERROR)
logger = logging.getLogger("estratos.text")

_LETTERS = "A-Za-zÁÉÍÓÚÜÑáéíóúüñ"
_TOKEN = re.compile(f"[{_LETTERS}]{{2,}}")
_VOWEL = re.compile("[aeiouáéíóúüAEIOUÁÉÍÓÚÜ]")
_MAX_WORD_LENGTH = 20
_MIN_CHARS_PER_PAGE = 200
_MIN_WORDLIKE_RATIO = 0.85


class UnreadablePdf(Exception):
    """The file is corrupt, encrypted or missing."""


def extract_pages(pdf_path: Path) -> list[PageText]:
    try:
        reader = PdfReader(pdf_path)
        if reader.is_encrypted:
            raise UnreadablePdf(f"{pdf_path.name} is encrypted")
        pdf_pages = list(reader.pages)
    except UnreadablePdf:
        raise
    except Exception as exc:  # pypdf raises assorted types on malformed input
        raise UnreadablePdf(f"{pdf_path.name}: {exc}") from exc
    if not pdf_pages:
        raise UnreadablePdf(f"{pdf_path.name} has no pages")
    pages: list[PageText] = []
    failed = 0
    for n, page in enumerate(pdf_pages, start=1):
        try:
            pages.append(PageText(page=n, text=page.extract_text() or ""))
        except Exception as exc:  # noqa: BLE001 - e.g. LimitReachedError on dense vector drawings
            failed += 1
            logger.warning("%s: page %d failed to extract: %s", pdf_path.name, n, exc)
            pages.append(PageText(page=n, text="", failed=True))
    if failed == len(pdf_pages):
        raise UnreadablePdf(f"{pdf_path.name}: every page failed to extract")
    return pages


def wordlike_ratio(text: str) -> float:
    tokens = _TOKEN.findall(text)
    if not tokens:
        return 0.0
    wordlike = sum(1 for t in tokens if len(t) <= _MAX_WORD_LENGTH and _VOWEL.search(t))
    return wordlike / len(tokens)


def assess(pages: list[PageText]) -> TextQuality:
    if not pages:
        return "empty"
    chars = sum(len(p.text.strip()) for p in pages)
    if chars / len(pages) < _MIN_CHARS_PER_PAGE:
        return "empty"
    if wordlike_ratio("\n".join(p.text for p in pages)) < _MIN_WORDLIKE_RATIO:
        return "poor"
    return "good"
