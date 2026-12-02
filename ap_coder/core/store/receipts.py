"""JD Edwards' receipts of purchase order lines (the receivers, F43121: ``coding/receipts.py`` reads them), kept by the
table's own key (J-29), and what each PO line received, its receipts less their reversals, for the 3-way match."""

from __future__ import annotations

import json
from collections.abc import Iterable
from typing import Any

from ..keys import company_code, po_key
from . import dialect
from ._base import _in_list, _now

# Made at every start (``migrations._po_receipts``), no schema version of its own: an older AP Coder leaves it be. Its
# key is F43121's (J-29): match type, order (number, type, company, suffix), line, number of lines, receipt document.
RECEIPTS = (
    "CREATE TABLE IF NOT EXISTS po_receipts (match_type TEXT NOT NULL, number_key TEXT NOT NULL, "
    "order_type TEXT NOT NULL DEFAULT '', order_company TEXT NOT NULL DEFAULT '', "
    "order_suffix TEXT NOT NULL DEFAULT '', erp_line TEXT NOT NULL, line_count TEXT NOT NULL DEFAULT '', "
    "document TEXT NOT NULL DEFAULT '', order_number TEXT NOT NULL, document_type TEXT NOT NULL DEFAULT '', "
    "document_company TEXT NOT NULL DEFAULT '', received_quantity REAL, received_amount REAL, open_quantity REAL, "
    "open_amount REAL, received_on TEXT NOT NULL DEFAULT '', invoice_number TEXT NOT NULL DEFAULT '', "
    "unit_price REAL, currency TEXT NOT NULL DEFAULT '', updated_on TEXT NOT NULL DEFAULT '', "
    "loaded_at TEXT NOT NULL, PRIMARY KEY (match_type, number_key, order_type, order_company, order_suffix, "
    "erp_line, line_count, document))",
    "CREATE INDEX IF NOT EXISTS po_receipts_order ON po_receipts (number_key, order_type, order_company)",
)
_KEY = ("match_type", "number_key", "order_type", "order_company", "order_suffix", "erp_line", "line_count", "document")
_COLUMNS = (*_KEY, "order_number", "document_type", "document_company", "received_quantity", "received_amount",
            "open_quantity", "open_amount", "received_on", "invoice_number", "unit_price", "currency", "updated_on",
            "loaded_at")  # fmt: skip
# A receipt (match type 1) adds what it received, a reversal (4) takes it off whatever its sign; NULL when no row of
# the line gives it.
_NET = "SUM(CASE WHEN {0} IS NULL THEN NULL WHEN match_type = '1' THEN {0} ELSE -ABS({0}) END)"


class ReceiptsMixin:
    def import_receipts(self, rows: list[dict[str, Any]], replace: bool = False,
                        actor: str | None = None) -> dict[str, int]:  # fmt: skip
        """Keep receipt rows (``receipts.rows_from_records``' rows), each by F43121's key: a row loaded again replaces
        itself. ``replace``: every receipt kept before is cleared first. {rows, added, updated}."""
        now = _now()
        with self._conn() as conn:  # type: ignore[attr-defined]
            if replace:
                conn.execute("DELETE FROM po_receipts")
            added = updated = 0
            for row in rows:
                values = {**row, "number_key": po_key(row["order_number"]), "loaded_at": now}
                key = tuple(values[c] for c in _KEY)
                there = conn.execute(f"SELECT 1 FROM po_receipts WHERE {' AND '.join(f'{c} = ?' for c in _KEY)}",
                                     key).fetchone()  # fmt: skip
                added, updated = (added, updated + 1) if there else (added + 1, updated)
                conn.execute(dialect.upsert("po_receipts", _COLUMNS, _KEY), tuple(values[c] for c in _COLUMNS))
            counts = {"rows": len(rows), "added": added, "updated": updated}
            detail = {**counts, "replace": replace}
            self._log(conn, "receipts_imported", actor=actor, detail=detail)  # type: ignore[attr-defined]
        return counts

    def receipt_count(self, companies: Iterable[str] | None = None) -> int:
        """How many receipt rows are kept (receipts and their reversals); ``companies``: of these orders' companies
        ("210" or "00210") only."""
        where, args = _of_companies(companies)
        with self._conn() as conn:  # type: ignore[attr-defined]
            return int(conn.execute(f"SELECT COUNT(*) FROM po_receipts {where}", args).fetchone()[0])

    def clear_receipts(self, companies: Iterable[str] | None = None, actor: str | None = None) -> int:
        """Take every receipt row out, or those of these orders' companies only (``companies``). How many went."""
        where, args = _of_companies(companies)
        with self._conn() as conn:  # type: ignore[attr-defined]
            gone = conn.execute(f"DELETE FROM po_receipts {where}", args).rowcount
            detail = {"cleared": gone, "companies": None if companies is None else sorted(companies)}
            self._log(conn, "receipts_imported", actor=actor, detail=detail)  # type: ignore[attr-defined]
        return gone

    def receipts_of(self, order: dict[str, Any]) -> dict[tuple[str, str], tuple[float | None, float | None]]:
        """What each line of ``order`` (a ``purchase_order``) received, by its (order suffix, JD Edwards' line
        "1.000"): (quantity, amount), its receipts less their reversals; a line with none is not there. An order kept
        without its type or company takes the receipts of its number's."""
        kind, company = order.get("order_type") or "", company_code(order.get("order_company"))
        with self._conn() as conn:  # type: ignore[attr-defined]
            found = conn.execute(
                f"SELECT order_suffix, erp_line, {_NET.format('received_quantity')} AS quantity, "
                f"{_NET.format('received_amount')} AS amount FROM po_receipts WHERE number_key = ? "
                "AND (? = '' OR order_type = ?) AND (? = '' OR order_company = ?) AND match_type IN ('1', '4') "
                "GROUP BY order_suffix, erp_line",
                (po_key(order.get("po_number")), kind, kind, company, company),
            ).fetchall()  # fmt: skip
        return {(r["order_suffix"], r["erp_line"]): (_rounded(r["quantity"]), _rounded(r["amount"])) for r in found}


def _of_companies(companies: Iterable[str] | None) -> tuple[str, tuple[str, ...]]:
    """(the WHERE clause and its argument) of the receipts of these orders' companies; every receipt for None."""
    if companies is None:
        return "", ()
    return f"WHERE {_in_list('order_company')}", (json.dumps(sorted({company_code(c) for c in companies})),)


def _rounded(value: float | None) -> float | None:
    return None if value is None else round(value, 6)
