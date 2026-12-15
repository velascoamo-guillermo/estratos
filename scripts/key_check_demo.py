"""Run the key-check page on made-up data only, to look at the layout by hand.

    uv run python scripts/key_check_demo.py [--port 8765] [--no-browser]

Nothing is pre-set: place a pin on each report (click the map, then `s`, or `p` for the map
centre) and pick a catalogue item or `0` for none, then mark the report done. The drafts print
decimal coordinates (report 1), UTM coordinates (report 2) and only an address (report 3). The
catalogue is a small invented list handed to the server, so nothing needs `iaph-sync`. The map
tiles are the real OpenStreetMap ones, so the map needs a network connection.
The first two reports are checked in full (every
unit confirmed or corrected, a missed unit can be added); the third is a standard check. Everything is built in a temporary folder that is removed on exit: a split of three
invented handles, two draft sets that agree on some fields and disagree on others, and
small generated PDFs. Nothing here reads `data/` or any real report. It needs the dev
dependencies (fpdf2) and the repository checkout (it reuses the synthetic test records).
"""

import argparse
import json
import signal
import sys
import tempfile
import webbrowser
from pathlib import Path

from fpdf import FPDF

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "src")]

from estratos.iaph import ITEM_URL, IaphItem, fold
from estratos.keycheck_server import make_server
from estratos.models import PdfFile, Report
from estratos.store import Store
from tests.test_keymerge import item, rec, src

PROVINCE = "Provincia Inventada"
HANDLES = ["demo/1", "demo/2", "demo/3"]
PRINTED = ["37.88, -4.78", "343500 4196000 30", None]  # what each report's drafts print


class DemoCatalogue:
    """A few invented catalogue items; the same `search` and `get` as the real catalogue."""

    def __init__(self) -> None:
        names = [
            ("9001", "Villa de Prueba", "Villanueva A", "Villa"),
            ("9002", "Villa de Prueba Menor", "Villanueva A", "Villa"),
            ("9003", "Cortijo Ficticio", "Villanueva B", "Cortijo"),
            ("9004", "Necropolis Inventada", "Villanueva B", "Necropolis"),
            ("9005", "Torre Imaginaria", "Pueblo Nuevo", "Torre"),
        ]
        self.items = [
            IaphItem(i, n, None, PROVINCE, m, t, ITEM_URL.format(id=i)) for i, n, m, t in names
        ]

    def search(
        self, name: str, municipality: str | None = None, *, limit: int = 50
    ) -> list[IaphItem]:
        words = fold(name).split()
        town = fold(municipality) if municipality else None
        found = [
            i
            for i in self.items
            if all(w in fold(i.name) for w in words)
            and (town is None or town == fold(i.municipality or ""))
        ]
        return found[:limit]

    def get(self, item_id: str) -> IaphItem | None:
        return next((i for i in self.items if i.id == item_id), None)


def _pdf(path: Path, title: str, pages: int = 4) -> None:
    pdf = FPDF()
    pdf.set_font("Helvetica", size=16)
    for n in range(1, pages + 1):
        pdf.add_page()
        pdf.cell(0, 10, f"{title} - page {n} of {pages}", new_x="LMARGIN", new_y="NEXT")
        pdf.multi_cell(0, 8, "Invented text about an invented excavation. " * 12)
    pdf.output(str(path))


def _drafts(root: Path) -> None:
    for side in ("a", "b"):
        (root / side).mkdir(parents=True)
    for i, handle in enumerate(HANDLES):
        for side in ("a", "b"):

            def mutate(
                d: dict[str, object], side: str = side, i: int = i, handle: str = handle
            ) -> None:
                d["identity"]["handle"] = handle  # type: ignore[index]
                d["municipality"] = src("Villanueva A" if side == "a" or i == 2 else "Villanueva B")
                printed = PRINTED[i]
                location = d["location"]
                if printed is None:  # an address only
                    location["precision"] = "address"  # type: ignore[index]
                    location["printed_coordinates"] = None  # type: ignore[index]
                else:
                    location["printed_coordinates"] = src(printed)  # type: ignore[index]
                if side == "b":
                    d["periods"] = [
                        item(period="roman", evidence="occupation", date_from=50, date_to=300),
                        item(period="islamic", evidence="finds_only", page=2),
                    ]
                    d["modality"] = None
                if side == "a" and i == 1:
                    d["cause"] = None

            name = handle.replace("/", "_") + ".json"
            (root / side / name).write_text(rec(mutate).model_dump_json())


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()

    def _stop(signum: int, frame: object) -> None:
        raise KeyboardInterrupt  # SIGTERM stops like Ctrl-C, so the temp folder is removed

    signal.signal(signal.SIGTERM, _stop)
    with tempfile.TemporaryDirectory(prefix="key-check-demo-") as tmp_name:
        tmp = Path(tmp_name)
        _drafts(tmp / "drafts")
        split = tmp / "split.json"
        split.write_text(
            json.dumps({"province": PROVINCE, "dev": HANDLES[:1], "heldout": HANDLES[1:]})
        )
        db = tmp / "demo.db"
        store = Store(db)
        for i, handle in enumerate(HANDLES):
            files = 2 if i == 0 else 1  # the first report has two PDFs
            pdfs = tuple(
                PdfFile(
                    url=f"https://example.invalid/{i}/{n}.pdf", name=f"{n}.pdf", md5="x", size=1
                )
                for n in range(files)
            )
            store.upsert_report(
                Report(handle, None, "Informe inventado", ("Autora Inventada",), None, PROVINCE,
                       None, 2001, 2003, None, f"https://example.invalid/{i}", pdfs)
            )  # fmt: skip
            for n, pdf in enumerate(pdfs):
                path = tmp / f"report-{i}-{n}.pdf"
                _pdf(path, f"Demo report {i + 1} file {n + 1}")
                store.set_pdf_status(handle, pdf.url, "ok", path)
        store.close()
        (tmp / "full-check.json").write_text(
            json.dumps({"seed": 29, "created": "2026-01-01T00:00:00+00:00", "handles": HANDLES[:2]})
        )
        server = make_server(
            db=db,
            drafts=tmp / "drafts",
            split=split,
            state=tmp / "check" / "state.json",
            full_check=tmp / "full-check.json",
            key_out=tmp / "key.json",
            log_out=tmp / "decisions.json",
            port=args.port,
            catalogue=DemoCatalogue(),
        )
        try:
            print(f"Demo key check (made-up data) at {server.url}  Ctrl-C to stop")
            if not args.no_browser:
                webbrowser.open(server.url)
            server.serve_forever()
        except KeyboardInterrupt:
            print("Stopped.")
        finally:
            server.server_close()


if __name__ == "__main__":
    main()
