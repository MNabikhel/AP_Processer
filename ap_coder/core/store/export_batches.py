"""ERP export batches (marking approved invoices as one batch, its totals, undoing it) and the lines a fixed coding
rule set on the review screen (the rules themselves: ``rules.py``)."""

from __future__ import annotations

import json
from typing import Any

from ._base import APPROVED, PARKED, PENDING, REVIEW, _now
from .dialect import begin_write
from .summary import fetch_rows


class ExportBatchesMixin:
    # --- ERP export batches -------------------------------------------------------------------------

    def unexported_approved(self) -> list[dict[str, Any]]:
        """Approved invoices that have not been in an export batch yet (oldest approval first)."""
        with self._conn() as conn:
            self._summary_fresh(conn)
            return fetch_rows(
                conn,
                """SELECT id, vendor_name, invoice_number, invoice_date, currency, grand_total, reviewer,
                          reviewed_at, second_reviewer FROM invoice_summary WHERE status = ? AND export_batch IS NULL
                   ORDER BY reviewed_at, id""",
                (APPROVED,),
            )

    def not_exported(self) -> list[dict[str, Any]]:
        """Every invoice not yet in an export batch (in the queue, parked, waiting for its second approval, or
        approved), the newest first: its vendor, number, total and currency as its coding has them now."""
        with self._conn() as conn:
            self._summary_fresh(conn)
            return fetch_rows(
                conn,
                "SELECT id, status, vendor_name, invoice_number, grand_total, currency, created_at "
                "FROM invoice_summary WHERE status IN (?, ?, ?, ?) AND export_batch IS NULL "
                "ORDER BY COALESCE(created_at, '') DESC, id DESC",
                (REVIEW, PARKED, PENDING, APPROVED),
            )

    def ready_to_export_count(self) -> int:
        """How many invoices ``unexported_approved`` lists (counted on the summary's index)."""
        with self._conn() as conn:
            self._summary_fresh(conn)
            return conn.execute("SELECT COUNT(*) FROM invoice_summary WHERE status = ? AND export_batch IS NULL",
                                (APPROVED,)).fetchone()[0]  # fmt: skip

    def create_export_batch(self, invoice_ids: list[int], fmt: str, actor: str | None = None) -> int:
        """Mark approved, not yet exported invoices as one batch. Returns the batch number. Two people exporting
        at once never put the same invoice in two batches: the write lock is taken before the invoices are
        read, and each is taken only if it is still approved and not exported."""
        with self._conn() as conn:
            begin_write(conn)  # the write lock from the read to the marks
            # The ids as one JSON list: one '?' however many are ticked (SQLite takes only so many bound variables).
            eligible = conn.execute(
                "SELECT id, grand_total, currency FROM invoices WHERE id IN (SELECT value FROM json_each(?)) "
                "AND status = ? AND export_batch IS NULL ORDER BY id",
                (json.dumps([int(i) for i in invoice_ids]), APPROVED),
            ).fetchall()
            if not eligible:
                raise ValueError("none of these invoices can be exported (not approved, or already exported)")
            cur = conn.execute(
                "INSERT INTO export_batches (created_at, actor, format, invoices, total) VALUES (?, ?, ?, ?, ?)",
                (_now(), actor, fmt, 0, 0.0),
            )
            batch = int(cur.lastrowid)
            taken = []
            for r in eligible:
                cur = conn.execute(
                    "UPDATE invoices SET export_batch = ? WHERE id = ? AND status = ? AND export_batch IS NULL",
                    (batch, r["id"], APPROVED),
                )
                if cur.rowcount:
                    taken.append(r)
            if not taken:
                raise ValueError("none of these invoices can be exported (not approved, or already exported)")
            currencies = {(r["currency"] or "").strip().upper() or "CAD" for r in taken}
            total = round(sum(r["grand_total"] or 0 for r in taken), 2) if len(currencies) == 1 else None
            conn.execute(  # no total across currencies: dollars and euros do not add up
                "UPDATE export_batches SET invoices = ?, total = ? WHERE id = ?", (len(taken), total, batch)
            )
            for r in taken:  # the amount and currency, so an undone batch still shows what went out
                self._log(conn, "exported", r["id"], actor, {
                    "batch": batch, "format": fmt, "total": r["grand_total"],
                    "currency": (r["currency"] or "").strip().upper() or "CAD",
                })  # fmt: skip
        return batch

    def export_batches(self) -> list[dict[str, Any]]:
        with self._conn() as conn:
            return [dict(r) for r in conn.execute("SELECT * FROM export_batches ORDER BY id DESC")]

    def export_batch(self, batch_id: int) -> dict[str, Any] | None:
        """Export batch ``batch_id`` as ``export_batches`` lists it, or None when there is none."""
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM export_batches WHERE id = ?", (batch_id,)).fetchone()
        return dict(row) if row else None

    # --- The lines a fixed coding rule set (the rules: rules.py) ----------------------------------------

    def add_rules_applied(self, invoice_id: int, changes: list[dict[str, Any]]) -> None:
        """Remember lines a fixed coding rule set on the review screen (as rules applied at processing are), so
        the AI's accuracy is measured on its own answer for them."""
        with self._conn() as conn:
            # The write lock from the read to the write: a background check's notes saved in between are kept (B-658).
            begin_write(conn)
            row = conn.execute("SELECT meta FROM invoices WHERE id = ?", (invoice_id,)).fetchone()
            if row is None:
                return
            meta = json.loads(row["meta"] or "{}") or {}
            known = {c["line_number"]: c for c in meta.get("rules_applied") or []}
            for c in changes:
                first = known.get(c["line_number"])
                # The AI's own answer stays the one recorded first.
                known[c["line_number"]] = (
                    {**c, "gl_from": first["gl_from"], "cc_from": first["cc_from"]} if first else c
                )
            meta["rules_applied"] = sorted(known.values(), key=lambda c: c["line_number"])
            conn.execute("UPDATE invoices SET meta = ? WHERE id = ?", (json.dumps(meta), invoice_id))

    def delete_empty_batches(self, batches: set[int]) -> int:
        """Delete these export batches if no invoice belongs to them any more (e.g. demo invoices removed)."""
        removed = 0
        with self._conn() as conn:
            for batch in batches:
                if not conn.execute("SELECT 1 FROM invoices WHERE export_batch = ? LIMIT 1", (batch,)).fetchone():
                    removed += conn.execute("DELETE FROM export_batches WHERE id = ?", (batch,)).rowcount
        return removed

    def batch_totals(self) -> dict[int, dict[str, float]]:
        """{batch: {currency: total}} of the invoices in each batch (an undone batch has none any more): read again once
        an invoice changed (``summary_memo``). Shared: read it, don't change it."""
        return self.summary_memo("batch_totals", self._batch_totals, "batches")

    def _batch_totals(self) -> dict[int, dict[str, float]]:
        with self._conn() as conn:
            self._summary_fresh(conn)
            rows = conn.execute(
                "SELECT export_batch, COALESCE(NULLIF(currency, ''), 'CAD') AS cur, SUM(grand_total) AS total "
                "FROM invoice_summary WHERE export_batch IS NOT NULL GROUP BY export_batch, cur"
            ).fetchall()
        out: dict[int, dict[str, float]] = {}
        for r in rows:
            out.setdefault(r["export_batch"], {})[r["cur"]] = round(r["total"] or 0, 2)
        return out

    def exported_totals(self) -> dict[int, dict[str, float]]:
        """{batch: {currency: total}} of what each batch held when it was exported, from the audit trail: an
        undone batch's invoices are back in the ready list, but what went out is still shown per currency. An
        export recorded by an older version (without the amount) counts the invoice's amount as it is now; a
        batch with such an invoice since deleted is left out (its total is not known). Read again once an invoice or
        the audit trail changed (``summary_memo``). Shared: read it, don't change it."""
        return self.summary_memo("exported_totals", self._exported_totals, "batches", "exported")

    def _exported_totals(self) -> dict[int, dict[str, float]]:
        with self._conn() as conn:
            self._summary_fresh(conn)
            rows = conn.execute(
                "SELECT e.detail, i.id, i.currency, i.grand_total FROM events e "
                "LEFT JOIN invoice_summary i ON i.id = e.invoice_id WHERE e.action = 'exported'"
            ).fetchall()
        out: dict[int, dict[str, float]] = {}
        unknown: set[int] = set()
        for r in rows:
            detail = json.loads(r["detail"] or "{}") or {}
            if detail.get("batch") is None:
                continue
            batch = int(detail["batch"])
            if "currency" in detail:
                currency, amount = detail["currency"], detail.get("total")
            elif r["id"] is not None:
                currency, amount = (r["currency"] or "").strip().upper() or "CAD", r["grand_total"]
            else:
                unknown.add(batch)
                continue
            totals = out.setdefault(batch, {})
            totals[currency] = round(totals.get(currency, 0.0) + float(amount or 0), 2)
        return {batch: totals for batch, totals in out.items() if batch not in unknown}

    def batch_invoice_ids(self, batch: int) -> list[int]:
        with self._conn() as conn:
            self._summary_fresh(conn)
            return [
                r["id"]
                for r in conn.execute("SELECT id FROM invoice_summary WHERE export_batch = ? ORDER BY id", (batch,))
            ]

    def undo_export_batch(self, batch: int, actor: str | None = None, guard: Any = None) -> int:
        """The ERP import failed: put the batch's invoices back in the ready-to-export list. ValueError when the
        batch was undone already (two clicks at once: the second must not log a second undo). ``guard(conn)`` runs
        first in the same write transaction (``BEGIN IMMEDIATE``) and may refuse with ValueError: the JD Edwards
        vouchers' check that none of the batch's is, or may be, in JDE (D-105)."""
        with self._conn() as conn:
            begin_write(conn)
            if guard is not None:
                guard(conn)
            claimed = conn.execute(
                "UPDATE export_batches SET undone_at = ?, undone_by = ? WHERE id = ? AND undone_at IS NULL",
                (_now(), actor, batch),
            )
            if claimed.rowcount == 0:
                raise ValueError(f"export batch {batch} is unknown or already undone")
            ids = [r["id"] for r in conn.execute("SELECT id FROM invoices WHERE export_batch = ?", (batch,))]
            conn.execute("UPDATE invoices SET export_batch = NULL WHERE export_batch = ?", (batch,))
            self._log(conn, "export_undone", actor=actor, detail={"batch": batch, "invoices": len(ids)})
        return len(ids)
