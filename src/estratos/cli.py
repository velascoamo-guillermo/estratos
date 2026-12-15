import json
import time
import webbrowser
from collections import Counter
from datetime import date
from pathlib import Path
from typing import Annotated

import httpx
import typer

from estratos.fetch import download_pdf
from estratos.iaph import IaphCatalogue, IaphItem, IaphSyncError, sync_iaph
from estratos.keycheck import (
    FULL_CHECK_SEED,
    DraftFileError,
    KeyCheckError,
    SplitError,
    ensure_full_check,
    load_draft_pair,
    load_key_reports,
    load_split,
    load_state,
    progress,
    shared_error_stats,
)
from estratos.keycheck_server import make_server
from estratos.keymerge import (
    GROUPS,
    LIST_GROUPS,
    Comparison,
    DifferentReportsError,
    compare,
)
from estratos.keysplit import pick_key_split
from estratos.models import Report, TextQuality
from estratos.oai import HarvestError, SkipCounts, iter_reports
from estratos.sample import pick_sample
from estratos.store import Store
from estratos.text import UnreadablePdf, assess, extract_pages

BASE_URL = "https://www.juntadeandalucia.es/cultura/tabula/oai/request"
SET_SPEC = "com_20.500.11947_102"
USER_AGENT = "estratos-harvester"

_sleep = time.sleep

app = typer.Typer(no_args_is_help=True, add_completion=False)

DbOption = Annotated[Path, typer.Option("--db", help="SQLite database path.")]


def _client() -> httpx.Client:
    return httpx.Client(headers={"User-Agent": USER_AGENT}, timeout=60.0, follow_redirects=True)


@app.callback()
def main() -> None:
    """Harvest Andalusian excavation reports."""


def _harvest_summary(stored: int, skips: SkipCounts) -> str:
    return f"harvested={stored} deleted={skips.deleted} unparseable={skips.unparseable}"


@app.command()
def harvest(db: DbOption = Path("data/estratos.db")) -> None:
    """Harvest every AAA record into the local database."""
    store = Store(db)
    stored = 0
    skips = SkipCounts()
    try:
        with _client() as client:
            for report in iter_reports(client, BASE_URL, SET_SPEC, sleep=_sleep, skips=skips):
                store.upsert_report(report)
                stored += 1
    except HarvestError as exc:
        typer.echo(f"harvest failed: {exc}", err=True)
        typer.echo(_harvest_summary(stored, skips))
        raise typer.Exit(1) from exc
    finally:
        store.close()
    typer.echo(_harvest_summary(stored, skips))


@app.command()
def stats(
    province: Annotated[str | None, typer.Option(help="Only this province.")] = None,
    db: DbOption = Path("data/estratos.db"),
) -> None:
    """Print counts of the stored reports."""
    if not db.exists():
        typer.echo(f"error: database not found: {db}", err=True)
        raise typer.Exit(1)
    store = Store(db)
    try:
        c = store.counts(province=province)
        quality = store.quality_counts(province=province) if province is not None else {}
        page_counts = store.page_counts(province=province) if province is not None else None
    finally:
        store.close()
    typer.echo(f"total: {c.total}")
    typer.echo(f"no province: {c.no_province}")
    typer.echo(f"no pdf: {c.no_pdf}")
    sections: list[tuple[str, dict[str, int] | dict[int, int]]] = [
        ("by province", c.by_province),
        ("by municipality", c.by_municipality),
        ("by campaign year", c.by_campaign_year),
        ("licences", c.licences),
    ]
    for title, data in sections:
        typer.echo(f"{title}:")
        for key, n in sorted(data.items(), key=lambda kv: (-kv[1], str(kv[0]))):
            typer.echo(f"  {key}: {n}")
    if quality:
        typer.echo("text quality:")
        for label, n in sorted(quality.items(), key=lambda kv: (-kv[1], kv[0])):
            typer.echo(f"  {label}: {n}")
    if page_counts is not None and page_counts.total:
        typer.echo("pages:")
        typer.echo(f"  total: {page_counts.total}")
        typer.echo(f"  empty: {page_counts.empty}")
        typer.echo(f"  failed: {page_counts.failed}")


@app.command("fetch-pdfs")
def fetch_pdfs(
    province: Annotated[str, typer.Option(help="Province whose PDFs to download.")],
    limit: Annotated[int | None, typer.Option(min=1, help="Max files to attempt.")] = None,
    db: DbOption = Path("data/estratos.db"),
    dest_dir: Annotated[Path, typer.Option("--dir", help="PDF output directory.")] = Path(
        "data/pdfs"
    ),
) -> None:
    """Download the PDFs of a province, verifying their MD5 checksums."""
    store = Store(db)
    ok = failed = unverified = 0
    try:
        positions = {
            (r.handle, p.url): n
            for r in store.reports(province=province)
            for n, p in enumerate(r.pdfs, start=1)
        }
        pending = store.pending_pdfs(province=province)[:limit]
        with _client() as client:
            for i, (handle, pdf) in enumerate(pending):
                if i > 0:
                    _sleep(1.0)
                name = f"{handle.replace('/', '_')}__{positions[(handle, pdf.url)]}.pdf"
                path = (dest_dir / name).resolve()
                if download_pdf(client, pdf, path):
                    store.set_pdf_status(handle, pdf.url, "ok", path)
                    ok += 1
                    unverified += pdf.md5 == ""
                else:
                    store.set_pdf_status(handle, pdf.url, "failed", None)
                    failed += 1
    finally:
        store.close()
    typer.echo(f"ok={ok} failed={failed} unverified={unverified}")


@app.command()
def text(
    province: Annotated[str, typer.Option(help="Province whose PDFs to extract.")],
    force: Annotated[bool, typer.Option(help="Re-extract files already processed.")] = False,
    db: DbOption = Path("data/estratos.db"),
) -> None:
    """Extract page-numbered text from downloaded PDFs and flag its quality."""
    store = Store(db)
    done: Counter[TextQuality] = Counter()
    missing = 0
    try:
        for handle, index, path in store.local_pdfs(province=province):
            if not force and store.has_text(handle, index):
                continue
            if not path.exists():
                # Not evidence about the PDF itself (wrong cwd, moved directory): store nothing.
                missing += 1
                continue
            try:
                pages = extract_pages(path)
            except UnreadablePdf:
                store.save_pages(handle, index, [], "unreadable")
                done["unreadable"] += 1
                continue
            quality = assess(pages)
            store.save_pages(handle, index, [] if quality == "empty" else pages, quality)
            done[quality] += 1
    finally:
        store.close()
    typer.echo(
        f"good={done['good']} poor={done['poor']} empty={done['empty']}"
        f" unreadable={done['unreadable']} missing={missing}"
    )


@app.command()
def sample(
    province: Annotated[str, typer.Option(help="Province to sample from.")],
    n: Annotated[int, typer.Option(min=1, help="Number of reports to pick.")] = 10,
    quality: Annotated[TextQuality, typer.Option(help="Required text quality.")] = "good",
    db: DbOption = Path("data/estratos.db"),
) -> None:
    """Print a spread of reports across decades whose files are downloaded and readable."""
    eligible, local = _eligible(db, province, quality)
    for r in pick_sample(eligible, n):
        fields = [r.handle, r.aaa_id or "", str(r.campaign_year or ""), r.municipality or ""]
        typer.echo("\t".join([*fields, str(local[(r.handle, 0)])]))


def _eligible(
    db: Path, province: str, quality: TextQuality
) -> tuple[list[Report], dict[tuple[str, int], Path]]:
    """Reports whose every PDF is downloaded and has the required text quality."""
    store = Store(db)
    try:
        reports = store.reports(province=province)
        local = {(h, i): path for h, i, path in store.local_pdfs(province=province)}
        qualities = store.text_qualities(province=province)
    finally:
        store.close()
    eligible = [
        r
        for r in reports
        if r.pdfs
        and all(
            (r.handle, i) in local and qualities.get((r.handle, i)) == quality
            for i in range(len(r.pdfs))
        )
    ]
    return eligible, local


@app.command("key-split")
def key_split(
    province: Annotated[str, typer.Option(help="Province to draw the answer key from.")],
    db: DbOption = Path("data/estratos.db"),
    out: Annotated[Path, typer.Option(help="Output JSON path.")] = Path("eval/key/split.json"),
    seed: Annotated[int, typer.Option(help="Random seed.")] = 29,
    exclude_file: Annotated[Path, typer.Option(help="Handles to exclude, one per line.")] = Path(
        "eval/key/form-freeze-handles.txt"
    ),
    force: Annotated[bool, typer.Option(help="Overwrite an existing output file.")] = False,
) -> None:
    """Choose the answer-key reports once and write the dev / held-out handles."""
    if out.exists() and not force:
        typer.echo(f"{out} exists; the split is chosen once. Use --force to replace it.", err=True)
        raise typer.Exit(1)
    exclude = {line.strip() for line in exclude_file.read_text().splitlines() if line.strip()}
    eligible, _ = _eligible(db, province, "good")
    split = pick_key_split(eligible, exclude=exclude, seed=seed)
    out.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "seed": seed,
        "created": date.today().isoformat(),
        "province": province,
        "dev": split.dev,
        "heldout": split.heldout,
    }
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    typer.echo(f"dev={len(split.dev)} heldout={len(split.heldout)} -> {out}")


@app.command("key-compare")
def key_compare(
    drafts: Annotated[Path, typer.Option(help="Folder with the a/ and b/ drafts.")] = Path(
        "data/key-drafts"
    ),
    split: Annotated[Path, typer.Option(help="Answer-key split JSON.")] = Path(
        "eval/key/split.json"
    ),
) -> None:
    """Compare the two drafts of every key report. Prints counts only, never values."""
    try:
        handles = load_split(split)
    except SplitError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from exc
    comparisons: list[Comparison] = []
    for handle in handles:
        try:
            a, b = load_draft_pair(drafts, handle)
        except DraftFileError as exc:
            typer.echo(str(exc), err=True)
            raise typer.Exit(1) from exc
        try:
            comparison = compare(a, b)
        except DifferentReportsError as exc:
            typer.echo(f"{handle}: {exc}", err=True)
            raise typer.Exit(1) from exc
        comparisons.append(comparison.model_copy(update={"handle": handle}))

    typer.echo("report  units  disagreements")
    for c in comparisons:
        off = sum(1 for d in c.diffs if d.status != "agree")
        typer.echo(f"{c.handle}  {len(c.diffs)}  {off}")
    typer.echo("group  units  disagreements")
    for group in GROUPS:
        diffs = [d for c in comparisons for d in c.diffs if d.group == group]
        off = sum(1 for d in diffs if d.status != "agree")
        typer.echo(f"{group}  {len(diffs)}  {off}")
    typer.echo("list items  in both  in one only  agreement")
    for group in LIST_GROUPS:
        diffs = [d for c in comparisons for d in c.diffs if d.group == group]
        both = sum(1 for d in diffs if d.status in ("agree", "differ"))
        one = len(diffs) - both
        pct = f"{100 * both / len(diffs):.0f}%" if diffs else "n/a"
        typer.echo(f"{group}  {both}  {one}  {pct}")


@app.command("key-check")
def key_check(
    db: DbOption = Path("data/estratos.db"),
    drafts: Annotated[Path, typer.Option(help="Folder with the a/ and b/ drafts.")] = Path(
        "data/key-drafts"
    ),
    split: Annotated[Path, typer.Option(help="Answer-key split JSON.")] = Path(
        "eval/key/split.json"
    ),
    state: Annotated[Path, typer.Option(help="Working state file.")] = Path(
        "data/key-check/state.json"
    ),
    full_check: Annotated[
        Path, typer.Option(help="The kept full-check draw (created once, then kept in the repo).")
    ] = Path("eval/key/full-check.json"),
    key_out: Annotated[Path, typer.Option(help="Where the finished key is written.")] = Path(
        "eval/key/key.json"
    ),
    log_out: Annotated[Path, typer.Option(help="Where the decision log is written.")] = Path(
        "eval/key/decisions.json"
    ),
    port: Annotated[int, typer.Option(min=0, max=65535, help="Port on 127.0.0.1.")] = 8765,
    no_browser: Annotated[
        bool, typer.Option("--no-browser", help="Do not open a browser.")
    ] = False,
) -> None:
    """Check the answer key in a local page: the PDF beside the two drafts. Local only.

    The page is checked in Chrome; Firefox and Safari are unchecked.
    """
    try:
        server = make_server(
            db=db,
            drafts=drafts,
            split=split,
            state=state,
            full_check=full_check,
            key_out=key_out,
            log_out=log_out,
            port=port,
        )
    except (KeyCheckError, OSError) as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from exc
    try:
        typer.echo(f"Key check at {server.url} (Ctrl-C to stop)")
        if not no_browser:
            webbrowser.open(server.url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            typer.echo("Stopped.")
    finally:
        server.server_close()


@app.command("key-stats")
def key_stats(
    drafts: Annotated[Path, typer.Option(help="Folder with the a/ and b/ drafts.")] = Path(
        "data/key-drafts"
    ),
    split: Annotated[Path, typer.Option(help="Answer-key split JSON.")] = Path(
        "eval/key/split.json"
    ),
    state: Annotated[Path, typer.Option(help="Working state file.")] = Path(
        "data/key-check/state.json"
    ),
    full_check: Annotated[Path, typer.Option(help="The kept full-check draw.")] = Path(
        "eval/key/full-check.json"
    ),
) -> None:
    """Print the shared-error rate of the answer key as counts. Never prints a value."""
    try:
        handles = load_split(split)
        # Without the kept list nothing is counted yet: still a report, not an error.
        stored = (
            ensure_full_check(full_check, handles, FULL_CHECK_SEED) if full_check.is_file() else []
        )
        reports = load_key_reports(split, drafts, stored)
        checks = load_state(state)
    except (KeyCheckError, OSError) as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from exc
    stats = shared_error_stats(reports, checks)
    done = progress(reports, checks)
    if not full_check.is_file():
        typer.echo("the full-check list is missing: run key-check once first")
    typer.echo(f"reports done  {done.reports_done}/{done.reports_total}")
    typer.echo(f"full check done  {done.full_check_done}/{done.full_check_total}")
    typer.echo(f"units  {stats.units}")
    typer.echo(f"agreed  {stats.agreed}")
    typer.echo(f"shared errors  {stats.shared_errors}")
    typer.echo(f"rate  {100 * stats.rate:.1f}%")
    typer.echo(f"threshold  {100 * stats.threshold:.1f}%")
    if stats.agreed == 0:
        typer.echo("trust  no data yet")
    elif stats.trusted:
        typer.echo("trust  trusted")
    else:
        typer.echo("trust  not trusted: re-check the other reports")
    typer.echo("group  units  agreed  shared errors  rate")
    for group in GROUPS:
        g = stats.by_group[group]
        typer.echo(f"{group}  {g.units}  {g.agreed}  {g.shared_errors}  {100 * g.rate:.1f}%")


@app.command("iaph-sync")
def iaph_sync(
    force: Annotated[bool, typer.Option(help="Download again even if a copy exists.")] = False,
    db: DbOption = Path("data/estratos.db"),
) -> None:
    """Copy the IAPH heritage catalogue (open data, no key) into the local database."""
    store = Store(db)
    try:
        with _client() as client:
            result = sync_iaph(client, store, force=force, sleep=_sleep)
    except IaphSyncError as exc:
        typer.echo(f"iaph sync failed: {exc}", err=True)
        raise typer.Exit(1) from exc
    finally:
        store.close()
    if result.downloaded:
        typer.echo(f"items={result.items} nameless_skipped={result.skipped_nameless}")
    else:
        typer.echo(f"already synced: items={result.items} (use --force to download again)")


def _echo_iaph_item(item: IaphItem) -> None:
    where = ", ".join(p for p in (item.municipality, item.province) if p)
    typer.echo(f"{item.id}  {item.name}  [{where}]  {item.type or '-'}  {item.url}")


@app.command("iaph-search")
def iaph_search(
    name: Annotated[str, typer.Argument(help="Words of the name; accents and case ignored.")],
    municipality: Annotated[str | None, typer.Option(help="Only this municipality.")] = None,
    db: DbOption = Path("data/estratos.db"),
) -> None:
    """Search the local copy of the IAPH catalogue by name and municipality."""
    if not db.exists():
        typer.echo(f"error: database not found: {db}", err=True)
        raise typer.Exit(1)
    store = Store(db)
    try:
        items = IaphCatalogue(store).search(name, municipality)
    finally:
        store.close()
    for item in items:
        _echo_iaph_item(item)
    if not items:
        typer.echo("no matches")


@app.command("iaph-get")
def iaph_get(
    item_id: Annotated[str, typer.Argument(help="IAPH item id.")],
    db: DbOption = Path("data/estratos.db"),
) -> None:
    """Show one item of the local copy of the IAPH catalogue."""
    if not db.exists():
        typer.echo(f"error: database not found: {db}", err=True)
        raise typer.Exit(1)
    store = Store(db)
    try:
        item = IaphCatalogue(store).get(item_id)
    finally:
        store.close()
    if item is None:
        typer.echo(f"error: no item {item_id}", err=True)
        raise typer.Exit(1)
    _echo_iaph_item(item)
