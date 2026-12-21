"""What the supplier prior reads (``ai/supplier_prior.py``, D-212): how a supplier's lines were coded, counted. The
journal's own lines come from ``journal.journal_lines_for``; here are the reads it has no method for: the names the
journal prints its suppliers under (to find a vendor with no supplier number), the vendor list's rows that go by one
name, a vendor's approved lines counted by account (never every row: the biggest vendor has 50,000), and the
journal's remarks counted by supplier and account (what a supplier it does not have is offered from, D-226).

``prior_stamp`` tells whether what was worked out from these is still right. What the supplier prior works out of
the journal as a whole (its names, the words of its offices, its latest date, the journal as a whole for a supplier it
does not have) and the chart's codes offered are kept in ``learned_whole`` under the stamp they were worked out with
(``learned``, ``keep_learned``): another stamp, and they are worked out again. Nothing else here writes.
"""

from __future__ import annotations

import json
import sqlite3
from collections import Counter
from collections.abc import Iterator
from itertools import groupby
from operator import itemgetter
from typing import Any

from .dialect import in_list
from .journal import VERSION_KEY, of_the_pilot, without_voids
from .summary import fetch_rows

DESCRIPTIONS_READ = 400  # of a vendor's approved lines, the latest different ones: what its accounts are told apart by
_APPROVED = """SELECT final_gl, COALESCE(final_cc, '') AS final_cc, outcome, COUNT(*) AS lines,
    COUNT(DISTINCT invoice_id) AS invoices, MAX(created_at) AS last_at, MAX(id) AS newest
    FROM feedback WHERE vendor_key = ? AND final_gl NOT IN ('', 'UNASSIGNED')
    GROUP BY final_gl, COALESCE(final_cc, ''), outcome"""
_DESCRIPTIONS = """SELECT final_gl, COALESCE(final_cc, '') AS final_cc, description, outcome, COUNT(*) AS lines,
    MAX(id) AS newest FROM feedback WHERE vendor_key = ? AND final_gl NOT IN ('', 'UNASSIGNED')
    GROUP BY final_gl, COALESCE(final_cc, ''), description, outcome ORDER BY newest DESC LIMIT ?"""
_REMARKS = """SELECT final_gl, COALESCE(final_cc, '') AS final_cc, final_remark, remark_from, outcome,
    COUNT(*) AS lines, MAX(id) AS newest FROM feedback WHERE vendor_key = ? AND final_gl NOT IN ('', 'UNASSIGNED')
    AND final_remark != '' GROUP BY final_gl, COALESCE(final_cc, ''), final_remark, remark_from, outcome
    ORDER BY newest DESC LIMIT ?"""
_LEDGERS = """SELECT final_gl, COALESCE(final_cc, '') AS final_cc, final_subledger, final_subledger_type, final_units,
    ledger_from, outcome, COUNT(*) AS lines, MAX(id) AS newest FROM feedback WHERE vendor_key = ?
    AND final_gl NOT IN ('', 'UNASSIGNED') AND (final_subledger != '' OR final_units IS NOT NULL)
    GROUP BY final_gl, COALESCE(final_cc, ''), final_subledger, final_subledger_type, final_units, ledger_from, outcome
    ORDER BY newest DESC LIMIT ?"""
_NAMES = """SELECT supplier_key, MAX(supplier_number) AS supplier_number, supplier_name, COUNT(*) AS vouchers
    FROM journal_vouchers WHERE counted = 1 AND supplier_key != '' GROUP BY supplier_key, supplier_name
    ORDER BY supplier_key, supplier_name"""
_LAST_DATE = "SELECT MAX(gl_date) FROM journal_vouchers WHERE counted = 1 AND gl_date != ''"
_LEARNED = """FROM journal_vouchers v JOIN journal_lines l ON l.voucher_id = v.id
    WHERE v.counted = 1 AND v.affiliate = 0 AND v.balanced = 1 AND l.kind = 'coding'"""
_LEARNED_SUPPLIERS = "SELECT DISTINCT supplier_key FROM journal_vouchers WHERE counted = 1 ORDER BY supplier_key"
# (every supplier's lines counted by SQL, by company too: the pilot's are told by ``of_the_pilot``, with their least
# amount: of those with a negative coding line, whose voids are told line by line, ``without_voids``, their lines)
_REMARKED = f"""SELECT v.supplier_key, v.company, l.business_unit, l.object, l.subsidiary, l.remark, l.account,
    l.amount {_LEARNED} AND {in_list("v.supplier_key")} ORDER BY v.supplier_key, v.gl_date, v.id, l.n"""
_REMARKS_COUNTED = f"""SELECT v.supplier_key, v.company, l.business_unit, l.object, l.subsidiary, l.remark,
    COUNT(*) AS lines, MIN(l.amount) AS least {_LEARNED} AND {in_list("v.supplier_key")}
    GROUP BY v.supplier_key, v.company, l.business_unit, l.object, l.subsidiary, l.remark"""
SUPPLIERS_AT_ONCE = 2_000  # the journal's suppliers whose remarks are counted at a time
_REMARK_KEY = ("supplier_key", "business_unit", "object", "subsidiary", "remark")


class PriorMixin:
    def learned(self, what: str, stamp: str) -> bytes | None:
        """What was worked out as a whole and kept under ``what`` (``keep_learned``), when it was kept under ``stamp``;
        None when nothing is, or under another stamp."""
        with self._conn() as conn:
            row = conn.execute("SELECT stamp, value FROM learned_whole WHERE what = ?", (what,)).fetchone()
        return bytes(row["value"]) if row is not None and row["stamp"] == stamp else None

    def learned_stamps(self) -> dict[str, str]:
        """{what: the stamp it is kept under} of what is kept as a whole (``keep_learned``)."""
        with self._conn() as conn:
            return {row[0]: row[1] for row in conn.execute("SELECT what, stamp FROM learned_whole")}

    def keep_learned(self, kept: dict[str, tuple[str, bytes]], wait: bool = False) -> bool:
        """Keep each of ``kept`` ({what: (its stamp, its value)}) in place of what was kept under it; False when the
        database was busy or could not be written just now (then it is worked out again when next asked). ``wait``: as
        long as any write waits for another (a load's), else a moment at most (a page's: never held up by a load)."""

        def write() -> bool:
            with self._conn() as conn:
                conn.executemany(
                    "INSERT INTO learned_whole (what, stamp, value) VALUES (?, ?, ?) ON CONFLICT(what) DO UPDATE SET "
                    "stamp = excluded.stamp, value = excluded.value",
                    [(what, stamp, value) for what, (stamp, value) in kept.items()],
                )
            return True

        if not wait:
            return self._briefly_or(write, False)
        try:
            return write()
        except sqlite3.Error:
            return False

    def prior_stamp(self, key: str) -> tuple[Any, ...]:
        """What tells whether a supplier's prior worked out before is still right: the journal's stamp
        (``journal_stamp``), the database's ``summary_id`` (another after a restore, which puts the counts back to
        the backup's: a journal loaded after it is never taken for the one it took out, B-2995) and the companies in
        the pilot as saved (only theirs are learned from: ``of_the_pilot``), its first three, which say what is
        learned of the journal; the count of the vendor list's changes (a supplier number given or changed) and the
        vendor's lessons (their count, the highest id, the newest one: ``_lessons_stamp``). ``key``: the vendor's."""
        with self._conn() as conn:
            row = conn.execute("SELECT (SELECT value FROM settings WHERE key = ?), (SELECT value FROM settings WHERE "
                               "key = 'summary_id'), (SELECT value FROM settings WHERE key = 'pilot_companies'), "
                               "(SELECT value FROM settings WHERE key = 'changes/vendors')",
                               (VERSION_KEY,)).fetchone()  # fmt: skip
            lessons = self._lessons_stamp(conn, key, conn.in_transaction)
        return (int(row[0] or 0), str(row[1] or ""), str(row[2] or ""), str(row[3] or ""), *lessons)

    def journal_supplier_names(self) -> list[dict[str, Any]]:
        """The suppliers of the journal by the names it prints them under (26 characters at most, as printed):
        {"supplier_key" (the number as it is compared), "supplier_number" (as printed), "supplier_name", "vouchers"},
        a row for each name a number was printed with. Vouchers with no supplier number are left out."""
        with self._conn() as conn:
            return fetch_rows(conn, _NAMES)

    def journal_last_date(self) -> str:
        """The latest G/L date of the journal's vouchers counted (YYYY-MM-DD; "" when none has one): a line's age is
        measured from it (``supplier_prior.age_weight``, D-251), not from today."""
        with self._conn() as conn:
            row = conn.execute(_LAST_DATE).fetchone()
        return str(row[0] or "") if row else ""

    def journal_remarks(self) -> Iterator[dict[str, Any]]:
        """``journal_remark_counts``' rows as {"supplier_key", "business_unit", "object", "subsidiary", "remark",
        "lines"}."""
        for *key, n in self.journal_remark_counts():
            yield {**dict(zip(_REMARK_KEY, key, strict=True)), "lines": n}

    def journal_remark_counts(self) -> Iterator[tuple[Any, ...]]:
        """The journal's coding lines counted by supplier, account and remark, as ``journal_lines_for`` reads them
        (an affiliate's voucher, one that does not balance and one of a company outside the pilot left out):
        (supplier_key, business_unit, object, subsidiary, remark, lines), in that order, one at a time; a
        voucher voided and its void left out (``without_voids``). A year of 25,000 lines is a few thousand rows. Never
        every line or row at once (a large group's 2,000,000 lines come to over a million rows): ``SUPPLIERS_AT_ONCE``
        suppliers at a time, counted by SQL, but a supplier with a negative coding line, whose lines are read and its
        voids told line by line."""
        pilot = self.chart_settings().pilot
        with self._conn() as conn:
            suppliers = [row[0] for row in conn.execute(_LEARNED_SUPPLIERS)]
        for start in range(0, len(suppliers), SUPPLIERS_AT_ONCE):
            some = json.dumps(suppliers[start : start + SUPPLIERS_AT_ONCE])
            counted: Counter[tuple[Any, ...]] = Counter()
            with self._conn() as conn:
                rows = conn.execute(_REMARKS_COUNTED, (some,)).fetchall()
                voiding = {row[0] for row in rows if row[7] is not None and row[7] < 0}  # (a negative coding line)
                for row in of_the_pilot(rows, pilot):
                    if row[0] not in voiding:  # (supplier_key, company, business_unit, object, subsidiary, remark)
                        counted[(row[0], row[2], row[3], row[4], row[5])] += row[6]
                for _, lines in groupby(conn.execute(_REMARKED, (json.dumps(sorted(voiding)),)),
                                        key=itemgetter("supplier_key")):  # fmt: skip
                    counted.update(tuple(line[k] for k in _REMARK_KEY)
                                   for line in without_voids(of_the_pilot(lines, pilot)))  # fmt: skip
            for key, n in sorted(counted.items()):
                yield (*key, n)

    def vendors_named(self, key: str) -> list[dict[str, Any]]:
        """The vendor list's rows that go by one name: the vendor under ``key`` and those kept under "<key> #<ERP
        ID>" (two suppliers whose names read alike, B-930), in the order they were kept: {"vendor_key",
        "display_name", "erp_id"}."""
        with self._conn() as conn:
            return fetch_rows(
                conn,
                "SELECT vendor_key, display_name, erp_id FROM vendors WHERE vendor_key = ? OR (vendor_key >= ? AND "
                "vendor_key < ?) ORDER BY rowid",
                (key, f"{key} #", f"{key} $"),
            )

    def approved_coding(self, key: str) -> dict[str, Any]:
        """A vendor's lessons counted, for the supplier prior: {"accounts": a row for each GL code, cost center and
        outcome ({"final_gl", "final_cc" ("" for none), "outcome", "lines", "invoices", "last_at", "newest": the
        highest lesson id}), "descriptions": the latest ``DESCRIPTIONS_READ`` different lines of them ({"final_gl",
        "final_cc", "description", "outcome", "lines", "newest"}, the newest first), "remarks": the latest different
        remarks approved with them ({"final_gl", "final_cc", "final_remark", "remark_from", "outcome", "lines",
        "newest"}, the newest first; D-213), "ledgers": the subledgers and units approved with them ({"final_gl",
        "final_cc", "final_subledger", "final_subledger_type", "final_units", "ledger_from" ("person": typed; "split": a
        split line's share of its units), "outcome", "lines", "newest"}, the newest first; B-2830)}. Lines left without
        an account are not counted."""
        with self._conn() as conn:
            return {"accounts": fetch_rows(conn, _APPROVED, (key,)),
                    "descriptions": fetch_rows(conn, _DESCRIPTIONS, (key, DESCRIPTIONS_READ)),
                    "remarks": fetch_rows(conn, _REMARKS, (key, DESCRIPTIONS_READ)),
                    "ledgers": fetch_rows(conn, _LEDGERS, (key, DESCRIPTIONS_READ))}  # fmt: skip
