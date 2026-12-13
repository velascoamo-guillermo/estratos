import hashlib
from pathlib import Path

import httpx

from estratos.models import PdfFile


def _md5(path: Path) -> str:
    h = hashlib.md5(usedforsecurity=False)
    with path.open("rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def _is_good(path: Path, pdf: PdfFile) -> bool:
    """A file is good if its MD5 matches, or, with no repository checksum, it is non-empty."""
    if not path.is_file():
        return False
    if pdf.md5 == "":
        return path.stat().st_size > 0
    return _md5(path) == pdf.md5


def download_pdf(client: httpx.Client, pdf: PdfFile, dest: Path) -> bool:
    """Download `pdf` to `dest`; True when `dest` holds a verified file."""
    if _is_good(dest, pdf):
        return True
    part = dest.with_suffix(".part")
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        with client.stream("GET", pdf.url) as response:
            response.raise_for_status()
            with part.open("wb") as f:
                for chunk in response.iter_bytes():
                    f.write(chunk)
        if not _is_good(part, pdf):
            return False
        part.replace(dest)
        return True
    except (httpx.HTTPError, OSError):
        return False
    finally:
        part.unlink(missing_ok=True)
