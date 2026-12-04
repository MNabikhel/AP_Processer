"""``python -m ap_coder jde test|sync|status|import``: JD Edwards from the console: the API connection (D-104), and a
pull of its tables loaded from files.

* ``test``: AIS's version, a sign-in and a logout (only once an Admin switched a step on in Settings).
* ``sync``: step 1 now: suppliers, GL accounts, business units, open POs and vouchers, what changed since the last
  sync, with the report (``--only`` some of them; ``--full`` every one of them, as once a week, D-181). For a
  scheduled task, as the dashboard's nightly sync does while it runs.
* ``status``: the connection, the last test and sync, and the vouchers waiting for JD Edwards; ``--retry`` sends them.
* ``import PATH...``: a pull's files and folders (CSV parts, workbooks) loaded as the JD Edwards files page loads each
  report (``ops/jde_import``): ``--only`` some tables, ``--mode upsert|replace``, ``--by-company``, ``--yes``,
  ``--dry-run``, ``--json`` (each table's ``said`` too: B-3362), ``--chunk-rows``, ``--dates month-first|day-first``
  (``ops/jde_dates``); each flag's help says what ``jde_import`` does with it (B-3362). Nothing of the API is used.
"""

from __future__ import annotations

import argparse
from typing import Any

from ..core.store import Store
from ..erp import jde_ais, jde_post, jde_sync
from .console import write_line


class _Help(argparse.HelpFormatter):
    """The command's help, --only's tables named from the importer's registry (``jde_import.tables``) when the help
    is shown, so that building the parser never loads the importer (it reads with pandas): Python 3.14's argparse
    expands each help as it is added, before any help is shown (B-3137)."""

    showing = False  # (set once the whole help is being written: ``format_help``)

    def format_help(self) -> str:
        self.showing = True
        return super().format_help()

    def _get_help_string(self, action: argparse.Action) -> str | None:
        shown = action.help
        if self.showing and shown and TABLES in shown:
            from . import jde_import

            shown = shown.replace(TABLES, ", ".join(jde_import.tables()))
        return shown


TABLES = "{tables}"  # where --only's help names the tables the importer loads


def add_parser(sub: Any) -> None:
    p = sub.add_parser("jde", help="JD Edwards: the API connection (AIS: test, sync, status), or a pull's files "
                       "loaded (import)", formatter_class=_Help)  # fmt: skip
    p.add_argument("action", choices=["test", "sync", "status", "import"])
    p.add_argument("paths", nargs="*", metavar="PATH", help="import: the pull's files or folders (.csv, .xlsx)")
    p.add_argument("--only", nargs="+", help=f"sync: only these parts ({', '.join(jde_sync.PARTS)}); import: only "
                   f"these tables ({TABLES})")  # fmt: skip
    p.add_argument("--retry", action="store_true", help="status: send the vouchers waiting for JD Edwards now")
    p.add_argument(
        "--allow-mass-close",
        action="store_true",
        help="sync: close the POs (remove the vouchers) JD Edwards no longer lists even when that is most or all",
    )
    p.add_argument(
        "--full",
        action="store_true",
        help="sync: read everything again, not only what changed (what JDE deleted, closed or voided is seen only so)",
    )
    p.add_argument("--mode", choices=("upsert", "replace"), default="upsert",
                   help="import: upsert adds and updates, never closing or deleting (the default); replace makes the "
                   "pull the whole of each table it has: the voucher list and the receipts emptied first, the past "
                   "coding loaded again, the chart and the business units replaced company by company, the open "
                   "POs of its companies and order types it no longer lists closed; suppliers refused: never "
                   "deleted")  # fmt: skip
    p.add_argument("--by-company", action="store_true",
                   help="import, with --mode replace: empty only the pull's companies' vouchers and receipts, not "
                   "every company's, and replace only their rows of the companies and the AAIs (the chart and the "
                   "business units are replaced by company anyway; the past coding can't be: refused)")  # fmt: skip
    p.add_argument("--yes", action="store_true",
                   help="import: load all the same what is refused to keep from a mistake. With --mode replace: a "
                   "pull with fewer than half the vouchers, documents or receipts kept now for the companies it "
                   "covers; a file of the payment terms, tax areas, companies, AAIs or fiscal date patterns listing "
                   "under half of those loaded; under half the accounts of a company in the chart; one that would "
                   "leave a company under half its business units or close more open purchase orders than it lists; "
                   "the G/L lines or a printed Transaction Journal some rows of which cannot be read (the past coding "
                   "replaced without them); or a table whose numbered parts skip one (P01 and P03 without P02) or are "
                   "saved in two file types (P01.csv beside P02.xlsx, or one part saved as both). In any mode: a "
                   "table whose dates show the other order (day or month first) than its earlier loads "
                   "showed")  # fmt: skip
    p.add_argument("--dates", choices=("month-first", "day-first"),
                   help="import: how dates that read two ways (03/04/2026) are read when the pull does not show it "
                   "and no earlier pull of the table did (kept for the next pulls, as the JD Edwards files page's "
                   "Dates setting)")  # fmt: skip
    p.add_argument("--dry-run", action="store_true", help="import: tell and count every file, writing nothing")
    p.add_argument("--json", action="store_true",
                   help="import: say what was done as JSON, the only output on standard output: ok (every table "
                   "found loaded), tables (each table's files, read, imported, skipped, warnings and said: what its "
                   "load says beside them, as printed; and changed, only when its load changed what was kept), "
                   "unknown (the files that are none of the reports), busy (who is loading when refused because "
                   "another load runs, else empty) and, only when nothing was loaded for want of the order of dates "
                   "given with --dates or because the command was refused (exit code 2: no file of a report it "
                   "loads, options that do not go together), stopped (why) (a large table's start is said on "
                   "standard error; without --json each table's lines are printed as it is done)")  # fmt: skip
    p.add_argument("--wait", type=float, default=0, metavar="MINUTES",
                   help="import: when another load of JD Edwards' files is running (a command, or the JD Edwards "
                   "files page), wait up to this many minutes for it to finish (a scheduled task's choice); without "
                   "it the import is refused at once with exit code 3, nothing loaded")  # fmt: skip
    p.add_argument("--chunk-rows", type=int, default=5_000,
                   help="import: the rows loaded at once at most of the voucher list, the G/L lines, the suppliers, "
                   "the open PO lines and the receipts of CSV files, cut where a voucher, document, supplier or "
                   "order ends (a workbook's PO lines and receipts load as its sheets do)")  # fmt: skip


def main(args: argparse.Namespace) -> int:
    if args.action == "import":  # (imported here: the loaders read with pandas, which the other commands never need)
        from . import jde_import

        if wrong := sorted(set(args.only or ()) - set(jde_import.tables())):
            print(f"Not a table import loads: {', '.join(wrong)} (the tables: {', '.join(jde_import.tables())}).")
            return 2
        return jde_import.main(args.db, list(args.paths), only=args.only or (), mode=args.mode,
                               by_company=args.by_company, dry_run=args.dry_run, as_json=args.json,
                               chunk_rows=args.chunk_rows, yes=args.yes, dates=args.dates or "",
                               wait=args.wait)  # fmt: skip
    if wrong := sorted(set(args.only or ()) - set(jde_sync.PARTS)):
        print(f"Not a part sync reads: {', '.join(wrong)} (the parts: {', '.join(jde_sync.PARTS)}).")
        return 2
    store = Store(args.db)
    actor = "the console (jde)"
    cfg = jde_ais.load(store)
    if args.action == "test":
        found = jde_ais.connection_test(store, actor=actor)
        print(found.get("summary") if found.get("ok") else f"Not connected: {found.get('error')}")
        return 0 if found.get("ok") else 1
    if args.action == "sync":
        try:
            report = jde_sync.sync(
                store,
                parts=tuple(args.only or jde_sync.PARTS),
                actor=actor,
                allow_mass_close=bool(getattr(args, "allow_mass_close", False)),
                full=bool(getattr(args, "full", False)),
            )
        except jde_ais.AisError as exc:
            print(exc)
            return 1
        for line in jde_sync.report_lines(report, shown=50):
            write_line(line)
        return 0 if report["ok"] else 1
    from ..web.core import page_meta

    _, note = jde_ais.status(cfg, page_meta(store, "exports").title)
    print(f"JD Edwards API: {note}")
    if cfg.base_url:
        print(f"AIS address: {cfg.base_url} · environment {cfg.environment or '(none)'} · user "
              f"{cfg.username or '(none)'} · password {'saved' if cfg.password else 'not saved'}")  # fmt: skip
    tested = jde_ais.last_test(store)
    if tested:
        print(f"Last test {str(tested.get('at') or '')[:16]}: {tested.get('summary') or tested.get('error')}")
    synced = jde_sync.state(store)
    if synced.get("tried"):
        print(
            f"Last sync {synced['tried'][:16]}" + ("" if synced.get("at") == synced["tried"] else " (did not finish)")
        )
    waiting = jde_post.waiting(store)
    print(f"Vouchers waiting for JD Edwards: {len(waiting)}")
    for p in waiting:
        print(f"  AP Coder #{p['invoice_id']} (batch {p['batch']}): {jde_post.LABELS[p['status']]}"
              + (f" - {p['error']}" if p["error"] else ""))  # fmt: skip
    if args.retry and waiting:
        try:
            result = jde_post.retry_queue(store, actor=actor)
        except jde_ais.AisError as exc:
            print(exc)
            return 1
        print(f"Sent: {result['posted']} posted, {result['failed']} refused, {result['queued'] + result['unknown']} "
              "still waiting." + (f" {result['error']}" if result["error"] else ""))  # fmt: skip
        return 0 if not (result["queued"] or result["unknown"] or result["failed"]) else 1
    return 0
