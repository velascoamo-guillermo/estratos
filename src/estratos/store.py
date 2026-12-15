import json
import sqlite3
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from estratos.models import PageText, PdfFile, Report, TextQuality

_SCHEMA = """
CREATE TABLE IF NOT EXISTS reports (
    handle TEXT PRIMARY KEY,
    aaa_id TEXT,
    title TEXT NOT NULL,
    authors TEXT NOT NULL,
    abstract TEXT,
    province TEXT,
    municipality TEXT,
    campaign_year INTEGER,
    issued_year INTEGER,
    licence TEXT,
    handle_url TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS pdfs (
    handle TEXT NOT NULL REFERENCES reports(handle) ON DELETE CASCADE,
    url TEXT NOT NULL,
    position INTEGER NOT NULL,
    name TEXT NOT NULL,
    md5 TEXT NOT NULL,
    size INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    local_path TEXT,
    PRIMARY KEY (handle, url)
);
CREATE TABLE IF NOT EXISTS text_files (
    handle TEXT NOT NULL REFERENCES reports(handle) ON DELETE CASCADE,
    file_index INTEGER NOT NULL,
    quality TEXT NOT NULL,
    PRIMARY KEY (handle, file_index)
);
CREATE TABLE IF NOT EXISTS pages (
    handle TEXT NOT NULL,
    file_index INTEGER NOT NULL,
    page INTEGER NOT NULL,
    text TEXT NOT NULL,
    failed INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (handle, file_index, page),
    FOREIGN KEY (handle, file_index) REFERENCES text_files(handle, file_index)
        ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS iaph_items (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    name_key TEXT NOT NULL,
    code TEXT,
    province TEXT,
    municipality TEXT,
    municipality_key TEXT,
    type TEXT
);
CREATE INDEX IF NOT EXISTS iaph_items_municipality ON iaph_items(municipality_key);
CREATE TABLE IF NOT EXISTS iaph_sync (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    items INTEGER NOT NULL
);
"""

_UNKNOWN = "?"
_IAPH_COLUMNS = "id, name, name_key, code, province, municipality, municipality_key, type"


def _like_escape(word: str) -> str:
    return word.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


@dataclass(frozen=True)
class IaphRow:
    """One heritage catalogue row; the `*_key` forms are accent- and case-folded for search."""

    id: str
    name: str
    name_key: str
    code: str | None
    province: str | None
    municipality: str | None
    municipality_key: str | None
    type: str | None


@dataclass(frozen=True)
class Counts:
    total: int
    by_province: dict[str, int]
    by_municipality: dict[str, int]
    by_campaign_year: dict[int, int]
    no_province: int
    no_pdf: int
    licences: dict[str, int]


@dataclass(frozen=True)
class PageCounts:
    total: int
    empty: int  # blank text, extraction did not fail
    failed: int


class Store:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path)
        self._db.execute("PRAGMA foreign_keys = ON")
        self._db.executescript(_SCHEMA)
        self._add_download_columns()
        self._add_page_failed_column()

    def _add_download_columns(self) -> None:
        # Databases created before PDF downloads existed lack these columns.
        cols = {row[1] for row in self._db.execute("PRAGMA table_info(pdfs)")}
        with self._db:
            if "status" not in cols:
                self._db.execute(
                    "ALTER TABLE pdfs ADD COLUMN status TEXT NOT NULL DEFAULT 'pending'"
                )
            if "local_path" not in cols:
                self._db.execute("ALTER TABLE pdfs ADD COLUMN local_path TEXT")

    def _add_page_failed_column(self) -> None:
        cols = {row[1] for row in self._db.execute("PRAGMA table_info(pages)")}
        if "failed" not in cols:
            with self._db:
                self._db.execute("ALTER TABLE pages ADD COLUMN failed INTEGER NOT NULL DEFAULT 0")

    def close(self) -> None:
        self._db.close()

    def upsert_report(self, r: Report) -> None:
        with self._db:
            # Text is keyed on file position: any change to the file list invalidates it.
            stored = self._db.execute(
                "SELECT url, md5 FROM pdfs WHERE handle = ? ORDER BY position", (r.handle,)
            ).fetchall()
            if [tuple(row) for row in stored] != [(p.url, p.md5) for p in r.pdfs]:
                self._db.execute("DELETE FROM text_files WHERE handle = ?", (r.handle,))
            self._db.execute(
                """
                INSERT INTO reports (handle, aaa_id, title, authors, abstract, province,
                    municipality, campaign_year, issued_year, licence, handle_url)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(handle) DO UPDATE SET
                    aaa_id = excluded.aaa_id, title = excluded.title,
                    authors = excluded.authors, abstract = excluded.abstract,
                    province = excluded.province, municipality = excluded.municipality,
                    campaign_year = excluded.campaign_year, issued_year = excluded.issued_year,
                    licence = excluded.licence, handle_url = excluded.handle_url
                """,
                (
                    r.handle,
                    r.aaa_id,
                    r.title,
                    json.dumps(list(r.authors), ensure_ascii=False),
                    r.abstract,
                    r.province,
                    r.municipality,
                    r.campaign_year,
                    r.issued_year,
                    r.licence,
                    r.handle_url,
                ),
            )
            urls = [p.url for p in r.pdfs]
            marks = ",".join("?" * len(urls))
            self._db.execute(
                f"DELETE FROM pdfs WHERE handle = ? AND url NOT IN ({marks})",
                (r.handle, *urls),
            )
            # A changed checksum means a different file: forget the old download.
            self._db.executemany(
                """
                INSERT INTO pdfs (handle, url, position, name, md5, size)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(handle, url) DO UPDATE SET
                    position = excluded.position, name = excluded.name, size = excluded.size,
                    status = CASE WHEN pdfs.md5 = excluded.md5 THEN pdfs.status ELSE 'pending' END,
                    local_path = CASE WHEN pdfs.md5 = excluded.md5 THEN pdfs.local_path END,
                    md5 = excluded.md5
                """,
                [(r.handle, p.url, i, p.name, p.md5, p.size) for i, p in enumerate(r.pdfs)],
            )

    def set_pdf_status(
        self, handle: str, url: str, status: Literal["ok", "failed"], local_path: Path | None
    ) -> None:
        with self._db:
            self._db.execute(
                "UPDATE pdfs SET status = ?, local_path = ? WHERE handle = ? AND url = ?",
                (status, str(local_path) if local_path else None, handle, url),
            )

    def pending_pdfs(self, *, province: str) -> list[tuple[str, PdfFile]]:
        rows = self._db.execute(
            "SELECT p.handle, p.url, p.name, p.md5, p.size FROM pdfs p"
            " JOIN reports r ON r.handle = p.handle"
            " WHERE r.province = ? AND p.status != 'ok' ORDER BY r.rowid, p.position",
            (province,),
        ).fetchall()
        return [(row[0], PdfFile(url=row[1], name=row[2], md5=row[3], size=row[4])) for row in rows]

    def local_pdfs(self, *, province: str) -> list[tuple[str, int, Path]]:
        rows = self._db.execute(
            "SELECT p.handle, p.position, p.local_path FROM pdfs p JOIN reports r ON r.handle = p.handle"
            " WHERE r.province = ? AND p.status = 'ok' AND p.local_path IS NOT NULL"
            " ORDER BY r.rowid, p.position",
            (province,),
        ).fetchall()
        return [(row[0], row[1], Path(row[2])) for row in rows]

    def has_text(self, handle: str, file_index: int) -> bool:
        row = self._db.execute(
            "SELECT 1 FROM text_files WHERE handle = ? AND file_index = ?", (handle, file_index)
        ).fetchone()
        return row is not None

    def save_pages(
        self, handle: str, file_index: int, pages: list[PageText], quality: TextQuality
    ) -> None:
        with self._db:
            self._db.execute(
                "DELETE FROM text_files WHERE handle = ? AND file_index = ?", (handle, file_index)
            )
            self._db.execute(
                "INSERT INTO text_files (handle, file_index, quality) VALUES (?, ?, ?)",
                (handle, file_index, quality),
            )
            self._db.executemany(
                "INSERT INTO pages (handle, file_index, page, text, failed) VALUES (?, ?, ?, ?, ?)",
                [(handle, file_index, p.page, p.text, int(p.failed)) for p in pages],
            )

    def pages(self, handle: str) -> list[PageText]:
        rows = self._db.execute(
            "SELECT page, text, failed FROM pages WHERE handle = ? ORDER BY file_index, page",
            (handle,),
        ).fetchall()
        return [PageText(page=row[0], text=row[1], failed=bool(row[2])) for row in rows]

    def page_counts(self, *, province: str) -> PageCounts:
        row = self._db.execute(
            "SELECT COUNT(*), COALESCE(SUM(p.failed = 0 AND TRIM(p.text) = ''), 0),"
            " COALESCE(SUM(p.failed), 0) FROM pages p JOIN reports r ON r.handle = p.handle"
            " WHERE r.province = ?",
            (province,),
        ).fetchone()
        return PageCounts(total=row[0], empty=row[1], failed=row[2])

    def text_qualities(self, *, province: str) -> dict[tuple[str, int], TextQuality]:
        rows = self._db.execute(
            "SELECT t.handle, t.file_index, t.quality FROM text_files t"
            " JOIN reports r ON r.handle = t.handle WHERE r.province = ?",
            (province,),
        ).fetchall()
        return {(row[0], row[1]): row[2] for row in rows}

    def quality_counts(self, *, province: str) -> dict[TextQuality, int]:
        rows = self._db.execute(
            "SELECT t.quality, COUNT(*) FROM text_files t JOIN reports r ON r.handle = t.handle"
            " WHERE r.province = ? GROUP BY t.quality",
            (province,),
        ).fetchall()
        return {row[0]: row[1] for row in rows}

    def replace_iaph(self, rows: list[IaphRow]) -> None:
        """Swap the whole local copy in one transaction and mark the sync as complete."""
        with self._db:
            self._db.execute("DELETE FROM iaph_items")
            self._db.executemany(
                "INSERT INTO iaph_items (id, name, name_key, code, province, municipality,"
                " municipality_key, type) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        r.id,
                        r.name,
                        r.name_key,
                        r.code,
                        r.province,
                        r.municipality,
                        r.municipality_key,
                        r.type,
                    )
                    for r in rows
                ],
            )
            self._db.execute(
                "INSERT INTO iaph_sync (id, items) VALUES (1, ?)"
                " ON CONFLICT(id) DO UPDATE SET items = excluded.items",
                (len(rows),),
            )

    def iaph_synced_items(self) -> int | None:
        """Item count of the last complete sync, or None if none has finished."""
        row = self._db.execute("SELECT items FROM iaph_sync WHERE id = 1").fetchone()
        return None if row is None else row[0]

    def iaph_get(self, item_id: str) -> IaphRow | None:
        row = self._db.execute(
            f"SELECT {_IAPH_COLUMNS} FROM iaph_items WHERE id = ?", (item_id,)
        ).fetchone()
        return None if row is None else IaphRow(*row)

    def iaph_search(
        self, name_words: list[str], municipality_key: str | None, limit: int
    ) -> list[IaphRow]:
        """Rows whose folded name contains every word, optionally in one municipality."""
        clauses = ["name_key LIKE ? ESCAPE '\\'" for _ in name_words]
        args: list[str | int] = [f"%{_like_escape(w)}%" for w in name_words]
        if municipality_key is not None:
            clauses.append("municipality_key = ?")
            args.append(municipality_key)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self._db.execute(
            f"SELECT {_IAPH_COLUMNS} FROM iaph_items {where} ORDER BY name_key, id LIMIT ?",
            (*args, limit),
        ).fetchall()
        return [IaphRow(*row) for row in rows]

    def reports(self, *, province: str | None = None) -> list[Report]:
        where, args = ("WHERE province = ?", (province,)) if province is not None else ("", ())
        rows = self._db.execute(
            "SELECT handle, aaa_id, title, authors, abstract, province, municipality,"
            f" campaign_year, issued_year, licence, handle_url FROM reports {where}"
            " ORDER BY rowid",
            args,
        ).fetchall()
        out: list[Report] = []
        for row in rows:
            pdf_rows = self._db.execute(
                "SELECT url, name, md5, size FROM pdfs WHERE handle = ? ORDER BY position",
                (row[0],),
            ).fetchall()
            out.append(
                Report(
                    handle=row[0],
                    aaa_id=row[1],
                    title=row[2],
                    authors=tuple(json.loads(row[3])),
                    abstract=row[4],
                    province=row[5],
                    municipality=row[6],
                    campaign_year=row[7],
                    issued_year=row[8],
                    licence=row[9],
                    handle_url=row[10],
                    pdfs=tuple(PdfFile(url=p[0], name=p[1], md5=p[2], size=p[3]) for p in pdf_rows),
                )
            )
        return out

    def counts(self, *, province: str | None = None) -> Counts:
        rs = self.reports(province=province)
        return Counts(
            total=len(rs),
            by_province=dict(Counter(r.province or _UNKNOWN for r in rs)),
            by_municipality=dict(Counter(r.municipality for r in rs if r.municipality)),
            by_campaign_year=dict(Counter(r.campaign_year for r in rs if r.campaign_year)),
            no_province=sum(1 for r in rs if r.province is None),
            no_pdf=sum(1 for r in rs if not r.pdfs),
            licences=dict(Counter(r.licence or _UNKNOWN for r in rs)),
        )
