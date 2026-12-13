import json
import sqlite3
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from estratos.models import PdfFile, Report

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
    PRIMARY KEY (handle, url)
);
"""

_UNKNOWN = "?"


@dataclass(frozen=True)
class Counts:
    total: int
    by_province: dict[str, int]
    by_municipality: dict[str, int]
    by_campaign_year: dict[int, int]
    no_province: int
    no_pdf: int
    licences: dict[str, int]


class Store:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path)
        self._db.execute("PRAGMA foreign_keys = ON")
        self._db.executescript(_SCHEMA)

    def close(self) -> None:
        self._db.close()

    def upsert_report(self, r: Report) -> None:
        with self._db:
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
            self._db.execute("DELETE FROM pdfs WHERE handle = ?", (r.handle,))
            self._db.executemany(
                "INSERT OR REPLACE INTO pdfs (handle, url, position, name, md5, size)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                [(r.handle, p.url, i, p.name, p.md5, p.size) for i, p in enumerate(r.pdfs)],
            )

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
