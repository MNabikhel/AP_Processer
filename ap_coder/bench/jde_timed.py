"""How long a pull of JD Edwards' tables takes to load and the first invoices after it to open, as docs/SCALE.md
measures them, on made-up data only (``jde_exports``' volume pull):

    python -m ap_coder.bench.jde_timed load DB PULL [--only TABLE ...] [--mode upsert|replace] [--dry-run]
    python -m ap_coder.bench.jde_timed first DB [--pages]

``load``: ``jde import`` of PULL into the database DB in this process, each table's seconds (from its first pass over
its rows to the next table's), the seconds of what the past coding and the chart give as wholes worked out once
loaded, the total and the process's peak memory. ``first``: the dashboard on DB in this process (no chat model, no
page reader), made-up invoices added (two of suppliers the past coding does not have, the rest of one it has), each
opened in turn (the first, the second, ..., the tenth), then with ``--pages`` the pages SCALE.md lists; each timed,
then the peak memory. Exit 0 when every table loaded and every page answered. Nothing here touches the network."""

from __future__ import annotations

import argparse
import contextlib
import sys
import time
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

from ..core import paths

# The pages SCALE.md times after a load ("{invoice}": the first invoice added)
PAGES = ("/", "/review", "/jde-files", "/exports", "/purchase-orders", "/vendors", "/settings/jde",
         "/jde-files/loaded/chart", "/jde-files/loaded/units", "/jde-files/loaded/suppliers",
         "/jde-files/loaded/vouchers", "/jde-files/loaded/journal", "/review/{invoice}")  # fmt: skip
INVOICES = 10
SAMPLE = paths.PROJECT_DIR / "samples" / "chinook_AB_GST_CCO-26-10418.pdf"  # (a file for each invoice: a copy)


def peak_mb() -> float:
    """The peak memory of this process in MB (0 where the system does not say: Windows)."""
    try:
        import resource
    except ImportError:
        return 0.0
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return peak / (1024 * 1024) if sys.platform == "darwin" else peak / 1024


@contextlib.contextmanager
def _marked(owner: Any, name: str, marks: list[tuple[str, float]], label: Callable[..., str]) -> Iterator[None]:
    """``owner.name`` marking the time it is called (``label`` of its arguments) while the block runs."""
    real = getattr(owner, name)

    def marking(*args: Any, **named: Any) -> Any:
        marks.append((label(*args), time.perf_counter()))
        return real(*args, **named)

    setattr(owner, name, marking)
    try:
        yield
    finally:
        setattr(owner, name, real)


def load(db: str, pull: list[str], only: list[str], mode: str, dry_run: bool) -> tuple[bool, list[str]]:
    """(every table loaded, what to print) of ``jde import`` of ``pull`` into ``db``, each table timed."""
    from ..core.store import Store
    from ..ops import jde_import, journal_cmd

    marks: list[tuple[str, float]] = []
    started = time.perf_counter()
    store = None if dry_run else Store(db)
    parts, unknown = jde_import.discover(pull)
    marks.append(("telling the files", started))
    with (_marked(jde_import, "_count", marks, lambda run, table, *_rest: table),
          _marked(journal_cmd, "learned", marks, lambda *_store: "what the loads give as wholes")):  # fmt: skip
        result = jde_import.run(store, parts, unknown=unknown, only=only, mode=mode, dry_run=dry_run, yes=True)
    ended = time.perf_counter()
    marks.append(("", ended))
    lines = jde_import.report_lines(result, dry_run)
    lines += [f"{what}: {after - at:.1f} s" for (what, at), (_next, after) in zip(marks, marks[1:], strict=False)]
    lines.append(f"Total: {ended - started:.1f} s; peak memory {peak_mb():.0f} MB.")
    return bool(result["ok"]), lines


def _invoice(n: int, vendor: str) -> dict[str, Any]:
    """A made-up invoice of ``vendor``, two lines, GST at 5%."""
    items = [{"line_number": k, "description": what, "quantity": 1, "unit_price": amount, "amount": amount,
              "taxes_applied": ["GST"], "tax_exempt": [], "tax_status": ""}
             for k, (what, amount) in enumerate((("Site supplies", 140.0 + n), ("Delivery", 26.5)), 1)]  # fmt: skip
    subtotal = round(sum(item["amount"] for item in items), 2)
    tax = round(subtotal * 0.05, 2)
    return {"vendor_name": vendor, "invoice_number": f"TIMED-{n:04d}", "invoice_date": "2025-12-01",
            "po_number": "", "payment_terms": "Net 30", "due_date": "2025-12-31", "currency": "CAD",
            "supplier_province": "AB", "ship_to_province": "AB", "gst_hst_registration_number": "",
            "subtotal": subtotal, "tax_lines": [{"tax_type": "GST", "province": "AB", "rate": 0.05,
                                                 "taxable_amount": subtotal, "tax_amount": tax}],
            "tax_total": tax, "grand_total": round(subtotal + tax, 2), "confidence_score": 0.9,
            "line_items": items}  # fmt: skip


def first(db: str, pages: bool) -> tuple[bool, list[str]]:
    """(every page answered, what to print) of the first invoices opened after a load, and the pages."""
    from fastapi.testclient import TestClient

    from ..core.config import Settings
    from ..core.store import Store
    from ..web.app import create_app

    lines: list[str] = []
    ok = True

    def timed(label: str, url: str) -> None:
        nonlocal ok
        at = time.perf_counter()
        status = client.get(url).status_code
        ok = ok and status == 200
        lines.append(f"{label}: {time.perf_counter() - at:.2f} s" + ("" if status == 200 else f" (status {status})"))

    store = Store(db)
    settings = Settings()
    at = time.perf_counter()
    client = TestClient(create_app(replace(settings, llm=replace(settings.llm, provider="off")), store,
                                   start_reader=False), base_url="http://localhost")  # fmt: skip
    lines.append(f"The app made: {time.perf_counter() - at:.2f} s")
    known = next((str(row["supplier_name"]) for row in store.journal_supplier_names() if row["supplier_name"]), "")
    folder = Path(db).parent / "timed invoices"
    folder.mkdir(exist_ok=True)
    ids = []
    for n in range(1, INVOICES + 1):
        vendor = f"QUILLFEATHER PAVING {n} LTD" if n <= 2 or not known else known
        (path := folder / f"timed-{n:04d}.pdf").write_bytes(SAMPLE.read_bytes() + f"\n%{n}\n".encode())
        ids.append(store.add_invoice(path, _invoice(n, vendor), {"requires_review": True,
                                                                  "adjusted_confidence": 0.9}))  # fmt: skip
    for n, invoice in enumerate(ids, 1):
        timed(f"Invoice {n} ({'a supplier the past coding does not have' if n <= 2 or not known else known})",
              f"/review/{invoice}")  # fmt: skip
    for page in PAGES if pages else ():
        timed(page.format(invoice=ids[0]), page.format(invoice=ids[0]))
    lines.append(f"Peak memory {peak_mb():.0f} MB.")
    return ok, lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Time a JD Edwards pull's load, and the first invoices after it.")
    commands = parser.add_subparsers(dest="command", required=True)
    loading = commands.add_parser("load", help="jde import in this process, each table timed")
    loading.add_argument("db")
    loading.add_argument("pull", nargs="+")
    loading.add_argument("--only", nargs="*", default=[])
    loading.add_argument("--mode", choices=("upsert", "replace"), default="upsert")
    loading.add_argument("--dry-run", action="store_true")
    opening = commands.add_parser("first", help="the first invoices opened after a load, and the pages")
    opening.add_argument("db")
    opening.add_argument("--pages", action="store_true")
    args = parser.parse_args(argv)
    if args.command == "load":
        ok, lines = load(args.db, args.pull, args.only, args.mode, args.dry_run)
    else:
        ok, lines = first(args.db, args.pages)
    print("\n".join(lines))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
