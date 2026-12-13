import logging
import re
from pathlib import Path

from pypdf import PdfReader

from estratos.models import PageText, TextQuality

# pypdf logs recoverable problems in odd PDFs as warnings; keep real errors only.
logging.getLogger("pypdf").setLevel(logging.ERROR)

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
        return [
            PageText(page=n, text=page.extract_text() or "")
            for n, page in enumerate(reader.pages, start=1)
        ]
    except UnreadablePdf:
        raise
    except Exception as exc:  # pypdf raises assorted types on malformed input
        raise UnreadablePdf(f"{pdf_path.name}: {exc}") from exc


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
