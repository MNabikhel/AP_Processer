"""``python -m ap_coder jde test|sync|status|import``: JD Edwards from the console: the API connection (D-104), and a
pull of its tables loaded from files.

* ``test``: AIS's version, a sign-in and a logout (only once an Admin switched a step on in Settings).
* ``sync``: step 1 now: suppliers, GL accounts, business units, open POs and vouchers, what changed since the last
  sync, with the report (``--only`` some of them; ``--full`` every one of them, as once a week, D-181). For a
  scheduled task, as the dashboard's nightly sync does while it runs.
* ``status``: the connection, the last test and sync, and the vouchers waiting for JD Edwards; ``--retry`` sends them.
* ``import PATH...``: a pull's files and folders (CSV parts, workbooks) loaded as the JD Edwards files page loads each
  report (``ops/jde_import``): ``--only`` some tables, ``--mode upsert|replace``, ``--by-company``, ``--dry-run``,
  ``--json``, ``--chunk-rows``. Nothing of the API is used.
"""

from __future__ import annotations

import argparse
from typing import Any

from ..core.store import Store
from ..erp import jde_ais, jde_post, jde_sync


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
                   "pull the whole of each table it has (the POs it no longer lists closed, the voucher list and the "
                   "past coding loaded again; suppliers refused: never deleted)")  # fmt: skip
    p.add_argument("--by-company", action="store_true",
                   help="import, with --mode replace: replace only the pull's companies' vouchers")  # fmt: skip
    p.add_argument("--yes", action="store_true",
                   help="import, with --mode replace: replace a table even when the pull has fewer than half the "
                   "vouchers, documents or receipts kept now for its companies")  # fmt: skip
    p.add_argument("--dry-run", action="store_true", help="import: tell and count every file, writing nothing")
    p.add_argument("--json", action="store_true", help="import: say what was done as JSON")
    p.add_argument("--chunk-rows", type=int, default=5_000,
                   help="import: the rows of a voucher list, G/L lines or supplier file loaded at once at most "
                   "(cut where a voucher or supplier ends; the purchase order lines are one load: memory as their "
                   "lines)")  # fmt: skip


def main(args: argparse.Namespace) -> int:
    if args.action == "import":  # (imported here: the loaders read with pandas, which the other commands never need)
        from . import jde_import

        if wrong := sorted(set(args.only or ()) - set(jde_import.tables())):
            print(f"Not a table import loads: {', '.join(wrong)} (the tables: {', '.join(jde_import.tables())}).")
            return 2
        return jde_import.main(args.db, list(args.paths), only=args.only or (), mode=args.mode,
                               by_company=args.by_company, dry_run=args.dry_run, as_json=args.json,
                               chunk_rows=args.chunk_rows, yes=args.yes)  # fmt: skip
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
            print(line)
        return 0 if report["ok"] else 1
    _, note = jde_ais.status(cfg)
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
