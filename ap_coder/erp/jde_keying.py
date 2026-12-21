"""The JD Edwards keying sheet: what a person reads while typing vouchers into Standard Voucher Entry (D-210).

For the approved invoices of an export batch, one block per voucher, in the order the screen asks: the header
(supplier, company, invoice number, dates, currency), the pay item (gross amount, payment terms code, remark, due date,
tax explanation code, tax rate/area, tax and taxable amounts; the pay status and business unit when Settings set them;
the G/L bank account once bank accounts are entered, D-220), then its G/L distribution (the account string as it is
typed, ``BU.Object.Subsidiary``; the account's description; the amount, net of the tax JD Edwards posts itself, a
tax left in the expense inside it; the remark), a check line (G/L lines + recovered tax = gross) and, in words, what
a person would otherwise work out: a tax that is not recovered, what the tax amount holds, the meals' half, a
foreign currency, a PO number too long. An invoice the JD Edwards checks hold back is not dropped: it is on the
second sheet, "Not ready", with why.

Every figure is the voucher's own (``jde_voucher._prepare``, which the batch files are made of too), so the sheet and
the Z-files of a batch say the same. Every code is a text cell (a business unit, a PO number or an object account keeps
its leading zeros), amounts are numbers with two decimals and dates are dates. It prints on upright pages, the column
names on each page; a voucher that fits a page is never cut, a longer one only between G/L lines. There is no CSV of it:
a spreadsheet opening one reads an account or a PO number as a number (B-2151).

A PO-matched voucher (Settings → JD Edwards E1, D-264) has no G/L distribution: it is keyed in Voucher Match (P4314),
a row for each invoice line in the screen's order (the order number, type and company, the PO line's own number, the
quantity and amount matched, the unit of measure, the PO line's account, the tax, the remark), each line paired with
its open PO line as the purchase orders loaded have it (``coding.po.voucher_match``), each row's tax and the lines of
its own (a charge not on the PO, a tax its area does not hold) as ``jde_match.keyed_match`` keys them (D-265); its
check line is the amounts matched + the tax JD Edwards works out on them = the gross. One with a line that matches no
PO line is not ready, with why: no PO line is guessed. A subcontract's progress billing (D-273) has each row's
Retained Amount beside its Amount Matched (``jde_retainage``), the retained and the amount due under the gross, and
its check line is the amounts matched - the retained + the tax = the amount due as printed.

Entry points: ``vouchers`` (the values), ``po_matches`` (the voucher matches of a batch's invoices), ``match_problems``
(the PO-matched vouchers held for their match: the sheet's own hold, ``match_held``, and a kept match no longer offered;
what Ready to export, a new batch, the dry run, the batch files and the API hold), ``build_xlsx`` and ``build`` (a
batch's file), ``keying_batches``.
"""

from __future__ import annotations

import datetime as dt
import io
import math
import textwrap
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field, replace
from typing import Any

from ..coding import banks
from ..coding import po as po_mod
from ..coding.taxreturn import self_assessed_base, self_assessed_rates
from ..core.safe import neutralise_sheet, xlsx_row
from ..core.tax_setup import supplier_number
from . import (
    jde_accounts,
    jde_formats,
    jde_match,
    jde_remarks,
    jde_review,
    jde_settings,
    jde_tax_areas,
    jde_voucher,
    jde_zfiles,
)
from .exports import _sheet, entry_lines

FORMAT = jde_settings.FORMATS[1]  # "jde_keying": the export format (``exports.FORMATS`` says what it is)
SHEET, NOT_READY = "Keying sheet", "Not ready"
# The G/L distribution's columns, named on the frozen first row and at the top of each printed page.
LINE_COLUMNS = ["Account number", "Account description", "Amount", "Explanation -Remark-"]
WIDTHS = [26, 36, 16, 36]
NOTE_WIDTH = 84  # characters of a note's row: the three columns beside its label
# A G/L line's subledger, its type and its units, after its four columns, when a line of the sheet has any (an account
# whose posting edit code is L or U, D-268).
LEDGER_COLUMNS = ["Subledger", "Sub Type", "Units"]
# Voucher Match's grid (P4314), in its order: a PO-matched voucher's rows (D-264), over the sheet's columns A to L
# (and M and N, the PO line's subledger and its type, for a voucher whose PO lines have one: D-268); the widths of the
# columns after the G/L distribution's four.
MATCH_COLUMNS = ["Order Number", "Or Ty", "Order Co", "Line Number", "Quantity Matched", "UM", "Amount Matched",
                 "Account Number", "Tax Y/N", "Tax Expl", "Tax Area", "Remark"]  # fmt: skip
MATCH_LEDGER = ["Subledger", "Sub Type"]
RETAINED = "Retained Amount"  # a subcontract's row's, after its Amount Matched (D-273)
SUFFIX = "Sfx"  # a row's order suffix, after its Order Co, when a row is a change order's (suffix not 000: B-3072)
MATCH_WIDTHS = [16, 6, 10, 26, 10, 9, 10, 32, 10, 8]
NOT_ON_PO = "Not on the PO"  # a voucher match's G/L line of its own, in its Order Number column (D-265)
STANDARD_TYPE = "PV"  # Standard Voucher Entry's own document type: any other is said (B-2621)
APPROVED = "A"  # the pay status JD Edwards gives a voucher typed in: any other set is said (B-2948)
CREDIT_TERMS = "none (a credit)"  # a credit memo's Payment terms: none is typed, as the files send none (B-896)
# Rows of a printed page under the column names (upright Letter or A4 at full size; fewer than fit, to be safe): a
# voucher that would run over the page starts on the next one.
ROWS_A_PAGE = 42
MONEY_FORMAT, DATE_FORMAT, TEXT_FORMAT = "#,##0.00", "yyyy-mm-dd", "@"
LABEL, TEXT, MONEY, DATE, TITLE, PLAIN = "label", "text", "money", "date", "title", "plain"
NOT_READY_COLUMNS = [
    ("invoice_id", "AP Coder invoice"), ("supplier_number", "Supplier number"), ("supplier_name", "Supplier name"),
    ("invoice_number", "Invoice number"), ("invoice_date", "Invoice date"), ("gross", "Gross amount"),
    ("currency", "Currency"), ("why", "Why it is not ready"),
]  # fmt: skip


@dataclass
class Line:
    """One G/L distribution line as it is typed."""

    account: str  # BU.Object.Subsidiary, without padding
    description: str  # the account's
    amount: float  # net of the tax JD Edwards posts; a tax left in the expense is inside
    remark: str
    # what an account whose posting edit code is L or U requires (D-268): its subledger and type, its units
    subledger: str = ""
    subledger_type: str = ""
    units: float | None = None

    @property
    def ledger(self) -> bool:
        return bool(self.subledger or self.subledger_type or self.units)


@dataclass
class Voucher:
    """One voucher: its header and pay item fields, its G/L distribution (or, PO-matched, its voucher match rows) and
    what is said under it."""

    invoice_id: int
    supplier_number: str
    supplier_name: str
    company: str
    invoice_number: str
    invoice_date: dt.date | None
    gl_date: dt.date
    currency: str
    gross: float
    terms: str  # the JD Edwards terms code; "" when there is none (the printed terms are in a note, B-2618)
    remark: str
    due: dt.date | None  # None: JD Edwards works it out from the terms
    po_number: str
    tax_code: str
    tax_area: str
    tax: float | None  # None: no tax on the pay item
    taxable: float | None
    recovered: float  # the tax JD Edwards posts itself: not in the lines
    accrued: float = 0.0  # the PST JD Edwards accrues itself (code B, J-33): in the lines and the tax, not the gross
    po_matched: bool = False  # no G/L lines: JD Edwards distributes it from the receipts
    bank: tuple[str, str] | None = None  # (the G/L bank account as typed, its name); None: no bank account entered
    doc_type: str = STANDARD_TYPE  # the document type (VLDCT): said on the sheet when it is not PV (B-2621)
    pay_status: str = ""  # Settings' pay status (VLPST) when it is not A, approved; "": not said (B-2948)
    business_unit: str = ""  # the header business unit (VLMCU, its company's own: D-301); "": none set
    lines: list[Line] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    # PO-matched: the voucher match rows (``jde_match.keyed_match``), no G/L lines; the tax JD Edwards works out on
    # them, on top of the amounts matched (D-265)
    matches: list[jde_match.MatchLine] = field(default_factory=list)
    match_tax: float = 0.0
    # A subcontract's progress billing (D-273): the rows' Retained Amounts, and the amount due as printed (None: none)
    retained: float = 0.0
    amount_due: float | None = None
    # The Service/Tax date (VLDSVJ, the invoice date): JD Edwards takes the tax area's rate in force on it, the G/L
    # date's when it is left blank (J-63, B-3130)
    tax_date: dt.date | None = None

    @property
    def lines_total(self) -> float:
        return round(sum(line.amount for line in self.lines) + sum(m.amount for m in self.matches), 2)

    @property
    def added(self) -> float:
        """What the check line adds to the lines: the tax JD Edwards recovers itself (G/L lines), or every tax it works
        out on the voucher match rows (D-265)."""
        return self.match_tax if self.matches else self.recovered

    @property
    def balanced(self) -> bool:
        due = self.amount_due is None or round(self.lines_total - self.retained + self.added - self.amount_due, 2) == 0
        return round(self.lines_total + self.added - self.accrued - self.gross, 2) == 0 and due


@dataclass
class Held:
    """An invoice the JD Edwards checks hold back, and why."""

    invoice_id: int
    supplier_number: str
    supplier_name: str
    invoice_number: str
    invoice_date: str
    gross: float
    currency: str
    why: list[str]


def keying_batches(store: Any) -> set[int]:
    """The export batches made as a keying sheet (not undone): an invoice on one is to type into JD Edwards by hand,
    so where its export is said it is "on keying sheet 12", not "exported"."""
    return {int(b["id"]) for b in store.export_batches() if b["format"] == FORMAT and not b["undone_at"]}


def vouchers(
    invoices: list[dict[str, Any]], settings: jde_settings.JdeSettings,
    vendor_lookup: jde_accounts.VendorLookup = None, *,
    gl_names: Mapping[str, str] | None = None, on: dt.date | None = None,
    left_out: Mapping[int, list[str]] | None = None, fx_rates: Mapping[str, float] | None = None,
    warned: Mapping[int, list[str]] | None = None, bank_accounts: Mapping[str, dict[str, Any]] | None = None,
    po_matches: Mapping[int, po_mod.VoucherMatch] | None = None,
    offered: jde_tax_areas.Offered | None = None,
) -> tuple[list[Voucher], list[Held]]:  # fmt: skip
    """(the vouchers to type, the invoices not ready) of approved ``invoices``, in their order. ``gl_names``: each GL
    code's description; ``on``: the batch's day (the G/L date, when it is the export day); ``left_out``: {invoice:
    why} from the batch's own checks (a duplicate, a voucher JD Edwards has through the API), beside what each
    voucher's own check says here; ``fx_rates``: AP Coder's exchange rates, said on a foreign voucher; ``warned``:
    {invoice: warnings} said first under its voucher (a tax ID that differs from the supplier list's, D-219);
    ``bank_accounts``: our bank accounts by code, once one is entered: each voucher's header then carries its bank
    account (D-220), and one in a currency none of them is in says so; ``po_matches``: {invoice: its voucher match}
    (``po_matches``), given: a PO-matched voucher is keyed with its match rows, or not ready when it has none;
    ``offered``: what JD Edwards' voucher entry offers (the business unit's or the supplier's tax area, the supplier's
    explanation code), said when it is not what is keyed (``jde_tax_areas.offered_said``, J-74)."""
    ready: list[Voucher] = []
    held: list[Held] = []
    taken: dict[tuple[str, str, str, str], float] = {}  # the quantity matched on each PO line above on the sheet
    for inv, (an8, v) in zip(invoices, jde_voucher._vouchers(invoices, settings, vendor_lookup, on), strict=True):
        final = v.final
        why = list((left_out or {}).get(v.inv_id) or []) or (jde_voucher._accounts_once(v) if v.problems else [])
        keyed = _keyed(v, settings, po_matches)
        if keyed is not None:
            why = why or list(dict.fromkeys(keyed.held))
        if why:
            held.append(Held(v.inv_id, an8, str(final.get("vendor_name") or ""),
                             str(final.get("invoice_number") or "").strip(), str(final.get("invoice_date") or ""),
                             v.gross / 100, v.currency, why))  # fmt: skip
            continue
        tax, taxable = jde_review.pay_item_tax(v, settings)
        terms, key, source = jde_voucher.terms_code(final, settings, an8)
        if source == jde_voucher.TERMS_CREDIT:  # a credit memo goes with no terms code, as the files send it (B-896)
            terms = CREDIT_TERMS
        warnings, notes = _said(v, settings, tax is not None, fx_rates, matched=keyed is not None)
        warnings = [*((warned or {}).get(v.inv_id) or []), *warnings]
        if keyed is not None:
            warnings += keyed.warnings
            notes = [*keyed.notes, *notes]
            _match_said(po_matches.get(v.inv_id) if po_matches else None, warnings, notes, taken,
                        settings.po_subcontract_types)  # fmt: skip
        if offered is not None and keyed is None:  # (a voucher match's rows take the PO lines' own: J-74)
            if own := jde_tax_areas.offered_said(offered, an8, jde_zfiles.header_bu(final, settings), v.tax_area,
                                                 v.tax_code, v.province, settings):  # fmt: skip
                notes.append(own)
        printed = str(final.get("payment_terms") or "").strip()
        if source == jde_voucher.TERMS_GROUP:  # (the supplier master's mark, D-353; the code Settings', J-47)
            notes.insert(0, _group_terms(final, settings, an8, terms, key, printed))
        printed_due = str(final.get("due_date") or "").strip()
        if source == jde_voucher.TERMS_SUPPLIER and (printed or printed_due):  # (D-406)
            notes.insert(0, "Payment terms and Due date are left blank, as the batch files send them: JD Edwards "
                         "takes the supplier's own terms and works out the due date from them (Settings → Review). "
                         "Printed: " + ", ".join(([f"“{printed}”"] if printed else [])
                                                 + ([f"due {printed_due}"] if printed_due else [])) + ".")  # fmt: skip
        elif not terms and printed:  # never the printed terms in JD Edwards' 3-character code (B-2618)
            due = jde_voucher.due_sent(final, settings, an8, inv)  # keyed: used as given (J-65, B-3666)
            given = f"; the Due date keyed, {due}, is the invoice's, and JD Edwards uses it as given" if due else ""
            notes.insert(0, f"Payment terms “{printed}” are printed and have no JD Edwards code (Settings → JD Edwards "
                         "E1): Payment terms is left blank, as the batch files send it, so JD Edwards takes the "
                         f"supplier's own terms{given}. Type their code if they differ.")  # fmt: skip
        bank = None
        if bank_accounts:
            code = str(final.get("pay_from_account") or "")
            bank = banks.keyed(code, dict(bank_accounts), jde_zfiles.glba(final, settings))
            if not code:
                warnings.append(f"No bank account is entered for {v.currency}: this voucher has none. JD Edwards "
                                "takes its own default bank unless one is typed.")  # fmt: skip
        ready.append(Voucher(
            invoice_id=v.inv_id, supplier_number=an8, supplier_name=str(final.get("vendor_name") or ""),
            company=jde_settings.company_of(final, settings),
            invoice_number=str(final.get("invoice_number") or "").strip(),
            invoice_date=jde_formats._date(final.get("invoice_date")),
            gl_date=jde_settings.gl_date_of(final, settings, on)[0],
            currency=v.currency, gross=v.gross / 100,
            terms=terms,
            remark=jde_remarks.voucher_remark(inv),
            due=jde_voucher.due_sent(final, settings, an8, inv),
            po_number=str(final.get("po_number") or "").strip(), tax_code=v.tax_code, tax_area=v.tax_area,
            tax=None if tax is None else tax / 100, taxable=None if taxable is None else taxable / 100,
            recovered=v.recoverable / 100, accrued=v.accrued / 100, po_matched=v.po_matched, bank=bank,
            doc_type=jde_zfiles._doc_type(v, settings) or STANDARD_TYPE,
            pay_status="" if settings.pay_status.strip() in ("", APPROVED) else settings.pay_status.strip(),
            business_unit=jde_zfiles.header_bu(final, settings),
            lines=[Line(jde_accounts.ani(e["account"]),
                        str((gl_names or {}).get(str(e.get("gl_code") or "").strip()) or ""),
                        e["cents"] / 100, jde_remarks.line_remark(e), *_ledger(e, li))
                   for e, li in zip(v.entries, entry_lines(v.entries, final.get("line_items") or []),
                                    strict=True)],
            warnings=warnings, notes=notes,
            matches=keyed.rows if keyed is not None else [],
            match_tax=keyed.tax / 100 if keyed is not None else 0.0,
            retained=keyed.retained / 100 if keyed is not None else 0.0,
            amount_due=keyed.due / 100 if keyed is not None and keyed.due is not None and keyed.retained else None,
            tax_date=jde_formats._date(final.get("invoice_date")),
        ))  # fmt: skip
    return ready, held


def _group_terms(final: dict[str, Any], settings: jde_settings.JdeSettings, an8: str, code: str, key: str,
                 printed: str) -> str:  # fmt: skip
    """The note under a voucher of a company of the group: its terms code is Settings' intercompany one, not the code
    the printed terms would have had (or the supplier's own terms)."""
    other = jde_voucher.terms_code(final, replace(settings, intercompany_terms_code=""), an8)[0]
    why = settings.group_suppliers.get(supplier_number(an8), "")
    instead = (f"{key}'s {other}" if other and key else f"{other}" if other
               else f"the printed “{printed}”" if printed and not settings.due_from_supplier  # (D-406, B-3683)
               else "the supplier's own terms")  # fmt: skip
    return (
        f"Intercompany: the supplier master marks supplier {an8} a company of the group"
        f"{f' ({why})' if why else ''}, so Payment terms is {code} (Settings → JD Edwards E1), not {instead}."
    )


def _ledger(entry: dict[str, Any], line: dict[str, Any] | None) -> tuple[str, str, float | None]:
    """A G/L line's subledger, its type and its units (D-268): the invoice line's own subledger (its account's L),
    else the account mapping's; the line's units (its account's U) either way, as F0911Z1 sends them
    (``jde_zfiles._ledger``)."""
    line = line or {}
    units = line.get("units") or None
    if line.get("subledger"):
        return str(line["subledger"]), str(line.get("subledger_type") or ""), units
    account = entry.get("account")
    return (account.sbl, account.sblt, units) if account is not None else ("", "", units)


def po_matches(store: Any, invoices: list[dict[str, Any]], charge_account: str = "") -> dict[int, po_mod.VoucherMatch]:
    """{invoice: its voucher match} of the ``invoices`` that quote a PO: the one kept with it at its approval
    (``po.kept_voucher_match``, D-284; its PO lines' tax as loaded now, ``po.kept_as_loaded``), else each line paired
    with its PO line as the purchase orders loaded have it (``po.match_invoice``, the invoice's own lines left out of
    what was billed before); ``charge_account``: where a charge the PO has no line for goes (``JdeSettings.
    charge_account``, D-265)."""
    from ..core.schema import InvoiceCoding

    out: dict[int, po_mod.VoucherMatch] = {}
    for inv in invoices:
        final = inv.get("final_output") or {}
        number = str(final.get("po_number") or "").strip()
        if number and (kept := po_mod.kept_voucher_match(final)) is not None:
            out[int(inv.get("id") or 0)] = po_mod.kept_as_loaded(kept, store)
        elif number:
            coding = InvoiceCoding.model_validate({k: x for k, x in final.items() if k != "gl_distribution"})
            invoice_id = int(inv.get("id") or 0)
            out[invoice_id] = po_mod.voucher_match(po_mod.match_invoice(coding, store, invoice_id), number,
                                                   charge_account)  # fmt: skip
    for matched in out.values():  # (matched to receipts: what each PO line received, said on the sheet)
        matched.received = po_mod.received_now(matched, store)
    return out


def _keyed(v: jde_voucher._Voucher, settings: jde_settings.JdeSettings,
           po_matches: Mapping[int, po_mod.VoucherMatch] | None) -> jde_match.KeyedMatch | None:  # fmt: skip
    """A PO-matched voucher's rows as the sheet keys them (``jde_match.keyed_match``; ``held``: why it can't be),
    None for one keyed with its G/L lines (or with no ``po_matches`` given)."""
    if not v.po_matched or po_matches is None:
        return None
    matched = po_matches.get(v.inv_id) or po_mod.voucher_match(None, str(v.final.get("po_number") or ""))
    return jde_match.keyed_match(v, matched, settings)


def match_held(store: Any, invoices: list[dict[str, Any]], settings: jde_settings.JdeSettings,
               vendor_lookup: jde_accounts.VendorLookup = None) -> dict[int, list[str]]:  # fmt: skip
    """{invoice: why} of the PO-matched ``invoices`` whose voucher match the sheet would put on its "Not ready"
    sheet (a line no PO line matches, a PO not loaded...): what Ready to export and a new keying batch hold too,
    beside ``jde.validate``'s, so such a voucher is never batched as if keyed (B-3044). {} with PO-matched vouchers
    off."""
    if not settings.po_matched:
        return {}
    matches = po_matches(store, invoices, settings.charge_account)
    out: dict[int, list[str]] = {}
    for _an8, v in jde_voucher._vouchers(invoices, settings, vendor_lookup):
        if (keyed := _keyed(v, settings, matches)) is not None and keyed.held:
            out[v.inv_id] = list(dict.fromkeys(keyed.held))
    return out


def match_problems(store: Any, invoices: list[dict[str, Any]], settings: jde_settings.JdeSettings,
                   vendor_lookup: jde_accounts.VendorLookup = None,
                   made: bool = False) -> dict[int, list[str]]:  # fmt: skip
    """{invoice: why} of the PO-matched ``invoices`` whose voucher match can't be keyed or loaded as AP Coder has it:
    the one answer for Ready to export, a new batch of either format, the Exports page's dry run, the batch files of a
    batch made before and the API. The sheet's own hold (``match_held``) for every one of them; for a new batch
    (``made`` False), a kept match JD Edwards no longer offers too (``kept_not_offered``): a batch made already keys
    its kept rows as before (D-284). {} with PO-matched vouchers off."""
    if not settings.po_matched:
        return {}
    out = {} if made else kept_not_offered(store, invoices)
    for inv_id, why in match_held(store, invoices, settings, vendor_lookup).items():
        out[inv_id] = list(dict.fromkeys([*out.get(inv_id, []), *why]))
    return out


def kept_not_offered(store: Any, invoices: list[dict[str, Any]]) -> dict[int, list[str]]:
    """{invoice: why} of the ``invoices`` whose voucher match kept at approval (D-284) JD Edwards' Voucher Match no
    longer offers, as the purchase orders loaded now have it (``po.kept_not_offered``: its order closed, a line closed
    or cancelled since): what Ready to export and a new batch hold, of either format, as an invoice matched afresh is
    held. A batch made already keys its kept rows as before: its own vouchers keyed close its order (D-284)."""
    out: dict[int, list[str]] = {}
    for inv in invoices:
        final = inv.get("final_output") or {}
        if str(final.get("po_number") or "").strip() and (kept := po_mod.kept_voucher_match(final)) is not None:
            if why := po_mod.kept_not_offered(kept, store):
                out[int(inv.get("id") or 0)] = why
    return out


def _match_said(matched: po_mod.VoucherMatch | None, warnings: list[str], notes: list[str],
                taken: dict[tuple[str, str, str, str], float] | None = None,
                subcontracts: Collection[str] = (po_mod.SUBCONTRACT,)) -> None:  # fmt: skip
    """What a voucher match's rows need said: a quantity matched over what JD Edwards had open on its PO line
    (``warnings``: a credit gives back, never over, B-2647), and matched to receipts (3-way), over what it received
    (``VoucherMatch.received``); a PO line with no quantity in the purchase orders loaded,
    matched by amount, and one matched in part, left open for the rest (``notes``). What the rows match on a PO line
    is added up, and to what the vouchers above on the sheet match on it (``taken``, added to: B-2663).
    ``subcontracts``: Settings' order types of subcontracts, whose lump sums are matched by their amount alone."""
    taken = {} if taken is None else taken
    rows = [row for row in (matched.rows if matched is not None else []) if row.on_po]
    received = matched.received if matched is not None else {}
    mine: dict[tuple[str, str, str, str], float] = {}
    for row in rows:
        if not row.no_quantity and row.quantity is not None:
            key = (row.order_number, row.order_type, row.order_company, row.line)
            mine[key] = mine.get(key, 0.0) + row.quantity
    said: set[tuple[str, str, str, str]] = set()
    told: set[tuple[str, str, str, str]] = set()  # (what was received, said)
    for row in rows:
        where = f"Order {row.order_number} line {row.line}"
        key = (row.order_number, row.order_type, row.order_company, row.line)
        if row.no_quantity and (row.retainage or row.order_type.upper() in subcontracts):
            continue  # (a subcontract's lump sum: matched by its amount alone, D-273)
        count, cost = po_mod._qty(row.quantity or 0), f"{row.unit_cost or 0:,.4f}"
        cost = cost[:-2] + cost[-2:].rstrip("0")  # (to the cent, or the 4 decimals JD Edwards keeps: 0.045, B-2910)
        if row.quantity_from == "amount":  # a line printed with no quantity (D-283)
            notes.append(f"{where}: the invoice prints no quantity; Quantity Matched is {count}, its amount "
                         f"({row.amount:,.2f}) at the PO line's unit cost {cost}.")  # fmt: skip
        elif row.quantity_from == "one":
            notes.append(f"{where}: the invoice prints no quantity and its amount ({row.amount:,.2f}) is no whole "
                         f"number of the PO line's unit cost {cost}: Quantity Matched is {count}. Check the quantity "
                         "JD Edwards shows for it.")  # fmt: skip
        if row.no_quantity:
            typed = (f"the invoice's {po_mod._qty(row.quantity)}" if row.quantity is not None
                     else "left empty")  # fmt: skip
            notes.append(f"{where} has no quantity in the purchase orders loaded: it is matched by its amount "
                         f"({row.amount:,.2f}) and Quantity Matched is {typed}. Check the quantity JD Edwards "
                         "shows for it.")  # fmt: skip
            continue
        if key in received and key in mine and key not in told:  # matched to receipts (3-way, J-70)
            told.add(key)
            here, got = mine[key], received[key]
            total = here + taken.get(key, 0.0)
            if here > 0 and total > got + 1e-6:
                above = f", {po_mod._qty(total)} with the vouchers above on this sheet" if total != here else ""
                warnings.append(f"{where}: {po_mod._qty(here)} matched{above}, but only {po_mod._qty(got)} received "
                                "in the purchase orders loaded: matched to receipts, JD Edwards' Voucher Match "
                                f"matches no more than was received. Key the {po_mod._qty(got)} received, or wait for "
                                "the rest to be received.")  # fmt: skip
        if key in said or key not in mine or row.open_quantity is None:
            continue
        said.add(key)
        here, before, opened = mine[key], taken.get(key, 0.0), row.open_quantity
        total = here + before
        with_above = f", {po_mod._qty(total)} with the {po_mod._qty(before)} above on this sheet" if before else ""
        if here > 0 and total > opened + 1e-6:
            warnings.append(f"{where}: {po_mod._qty(here)} matched{with_above}, but JD Edwards had "
                            f"{po_mod._qty(opened)} open at the purchase orders' last load: it matches no more than is "
                            "open.")  # fmt: skip
        elif here > 0 and total < opened - 1e-6:
            notes.append(f"{where}: {po_mod._qty(here)} of the {po_mod._qty(opened)} open matched{with_above}; the "
                         f"line stays open for {po_mod._qty(opened - total)} (do not close it in Voucher "
                         "Match).")  # fmt: skip
    for key, quantity in mine.items():
        taken[key] = taken.get(key, 0.0) + quantity


def _said(v: jde_voucher._Voucher, settings: jde_settings.JdeSettings, taxed: bool,
          fx_rates: Mapping[str, float] | None, matched: bool = False) -> tuple[list[str], list[str]]:  # fmt: skip
    """(warnings, notes) under a voucher: what a person typing it would otherwise have to work out, or would not
    know to ask. ``matched``: keyed as voucher match rows, whose tax ``jde_match`` says (no G/L lines to keep a tax
    inside)."""

    def of(types: Any) -> str:  # the tax charged of these types
        cents = sum(jde_formats._units(t.get("tax_amount"), v.decimals) for t in v.charged if t["tax_type"] in types)
        return f"{cents / 100:,.2f}"

    def names(types: Any) -> str:
        return " and ".join(sorted(types))

    warnings = [f"{said[0].upper()}{said[1:]}."] if (said := jde_review.not_recovered(v)) else []
    notes: list[str] = []
    kept = v.expensed - {"GST", "HST"}  # the federal ones are the warning's
    if kept and not matched:
        notes.append(f"The {names(kept)} ({of(kept)}) is not recovered: it is inside the G/L lines, not in the tax "
                     "or taxable amount.")  # fmt: skip
    inside = {t["tax_type"] for t in v.charged} - v.recoverable_types - v.expensed
    us = jde_voucher.us_keyed(v.final, settings)  # a US company's tax keyed (D-312)
    if us and v.charged:
        notes.append(f"Code {v.tax_code}: the sales tax charged ({v.stam / 100:,.2f}) is the tax amount, and it stays "
                     "inside the G/L lines, as JD Edwards distributes a sales tax (not recovered).")  # fmt: skip
    elif us:
        rate, units = jde_voucher.use_tax(v.final, settings, v.decimals)
        notes.append(f"Code {v.tax_code}: no sales tax charged, so use tax may be due. JD Edwards works it out on the "
                     f"taxable amount at tax area {v.tax_area or '(none)'}'s rate and accrues it, not in the gross: "
                     "leave the tax amount blank"
                     + (f" (at {rate:g}%, Settings → JD Edwards E1, it is {units / 10 ** v.decimals:,.2f})."
                        if rate is not None else "."))  # fmt: skip
    # code C or B: the tax amount holds a tax JD Edwards does not post as recoverable
    if taxed and inside and not matched and not us:
        notes.append(f"The tax amount {v.stam / 100:,.2f} is {v.recoverable / 100:,.2f} that JD Edwards recovers and "
                     f"{of(inside)} of {names(inside)} that stays inside the G/L lines (code {v.tax_code}: the tax "
                     "area's sales tax).")  # fmt: skip
    if v.meals:
        lines = [str(n) for n, e in enumerate(v.entries, 1) if e.get("meals_tax") and e.get("kind") == "expense"]
        where = f"G/L line{'s' if len(lines) > 1 else ''} {', '.join(lines)}"
        if v.nrta:  # on the meals' tax area (D-372): JD Edwards keeps the half itself (J-37)
            notes.append(f"Meals: JD Edwards keeps {v.nrta / 100:,.2f} (50%) in the expense from {v.tax_area}'s "
                         f"VAT Expense line; it is inside {where}. The tax amount is all the tax. JD Edwards works "
                         f"the half out itself on the whole tax: 50% of {v.stam / 100:,.2f}, the half cent rounded "
                         "up, as AP Coder works it out. Oracle does not say how JD Edwards rounds it: if JD Edwards "
                         "shows a cent more or less to distribute, key the G/L lines to what it shows.")  # fmt: skip
        else:
            notes.append(f"Meals: half the tax on meals ({v.meals / 100:,.2f}) is not claimed. It is inside {where}, "
                         "and the tax amount is the claimed part only: less than the area's rate on the taxable "
                         "amount.")  # fmt: skip
    if v.foreign:
        home = jde_settings.domestic_of(v.final, settings)
        rate = jde_zfiles._rate(fx_rates, v.currency, home)
        notes.append(
            f"{v.currency} voucher: type the amounts as shown, in {v.currency} (foreign entry), not in {home}. "
            + (f"AP Coder's rate is {rate:.6g} {home} for 1 {v.currency} (Settings → Review; the batch file sends "
               "it): leave JD Edwards' own rate unless told to type one." if rate
               else "JD Edwards takes the exchange rate from its own table.")
        )  # fmt: skip
    po = str(v.final.get("po_number") or "").strip()
    if len(po) > jde_voucher.PO_WIDTH:
        notes.append(f"PO number {po} is longer than the {jde_voucher.PO_WIDTH} characters JD Edwards' purchase order "
                     "field holds: it cannot be typed there as it is.")  # fmt: skip
    credit = v.gross < 0  # (a credit's amounts are said as what it takes back, without a minus sign)
    if v.accrued:  # code B on an area that holds the PST: E1 accrues it (J-33, J-34)
        accrued = f"{abs(v.accrued) / 100:,.2f}"
        goods = sum(e["cents"] for e in v.entries) - v.accrued
        how = (f"this credit takes back {accrued} of {v.province} PST JD Edwards accrued" if credit
               else f"JD Edwards accrues {accrued} {v.province} PST")  # fmt: skip
        notes.append(f"Code {v.tax_code}: {how} (self-assessed): it is in the "
                     f"G/L lines and the tax amount, not the gross. If JD Edwards shows {goods / 100:,.2f} to "
                     f"distribute, not {(goods + v.accrued) / 100:,.2f}, it has added the PST itself: don't key it "
                     "again, key the lines without it.")  # fmt: skip
    # Code B on an area with no PST: E1 accrues none (B-2343); none owed (charged on every line): nothing to say
    # (Quebec's the QST, as the Self-assessment report lists it, said where the PST's note was, never more: not on a
    # tax on insurance premiums alone, which bears no QST, T-26; B-3582); only where that report lists it: never in
    # a province that levies none: an HST one, Alberta, the territories (T-02, T-15)
    own, lines = "QST" if v.province == "QC" else "PST", v.final.get("line_items") or []
    day = jde_formats._date(v.final.get("invoice_date"))
    if (
        jde_voucher.self_assessed_pst(v.final, settings)
        and own in self_assessed_rates(v.province, day, jde_voucher._rates())
        and abs(self_assessed_base(v.final, lines, "PST")) >= 0.005
        and abs(base := self_assessed_base(v.final, lines, own)) >= 0.005
    ):
        what, on = ("self-assessed to take back", f"a credit of {-base:,.2f}") if credit else ("to self-assess",
                                                                                         f"{base:,.2f}")  # fmt: skip
        notes.append(f"{own} {what}: {v.province} {own} on {on}. Tax area {v.tax_area} holds no {own}, so "
                     f"code {v.tax_code} has JD Edwards accrue none: book it from AP Coder's Self-assessment report, "
                     "which lists it.")  # fmt: skip
    exempt, pst = settings.exempt_code.strip().upper() or "E", any(t["tax_type"] == "PST" for t in v.charged)
    if v.tax_code == exempt and v.province in jde_settings.PST_PROVINCES and not pst:  # E1 accrues none (B-3120)
        base, owed = jde_voucher._accrued(v, v.final)
        if owed and credit:
            notes.append(f"PST {-owed / 100:,.2f} not charged comes off the PST owed ({v.province} PST on a credit "
                         f"of {-base / 100:,.2f}): book it from AP Coder's Self-assessment report, which lists "
                         "it.")  # fmt: skip
        elif owed:
            notes.append(f"PST {owed / 100:,.2f} is owed and not charged ({v.province} PST on {base / 100:,.2f}): book "
                         "it from AP Coder's Self-assessment report, which lists it.")  # fmt: skip
    if said := jde_review.area_mismatch(v, settings):  # the ship-to's area, another province's tax (B-2345)
        notes.append(f"{said[0].upper()}{said[1:]}.")
    elif v.area_off and not matched:  # a supplier's rounding: JD Edwards' tax rules may warn of it (J-81, B-3374)
        tax, area, rate = v.area_off
        kept = {c["tax_type"] for c in v.charged if c["tax_type"] not in v.expensed}
        on_item = " and ".join(t for t in jde_voucher.ORDER if t in kept)
        keyed = f"the {on_item} the supplier charged"  # (what the figure holds under each code: B-3449)
        if v.accrued:  # code B: the PST accrued is in it too (B-3421)
            keyed = (f"the {(tax - v.accrued) / 100:,.2f} of {on_item} the supplier charged and the "
                     f"{v.accrued / 100:,.2f} of {v.province} PST accrued")  # fmt: skip
        notes.append(f"JD Edwards may warn that the tax is not the area's: {tax / 100:,.2f} against {area / 100:,.2f} "
                     f"(tax area {v.tax_area} at {rate:g}% of {v.atxa / 100:,.2f}). The tax keyed is {keyed}; "
                     "how far it may differ before JD Edwards warns or refuses is set in its tax rules (P0022): if it "
                     "refuses, ask the pilot tester.")  # fmt: skip
    return warnings, notes


def _check(v: Voucher) -> str:
    """The check line's words: G/L lines + recovered tax = gross; amounts matched + the tax JD Edwards works out on
    them = gross (D-265)."""
    if v.po_matched and not v.matches:
        return "PO-matched voucher: JD Edwards distributes it from the receipts"
    if v.amount_due is not None:  # a subcontract's progress billing (D-273): what is paid now
        said = _sum_said(v.lines_total, -v.retained, v.added)
        return f"{said} = {v.amount_due:,.2f}: balanced" if v.balanced else f"{said} is not {v.amount_due:,.2f}"
    added = _sum_said(v.lines_total, v.added, *([-v.accrued] if v.accrued else []))
    return f"{added} = {v.gross:,.2f}: balanced" if v.balanced else f"{added} is not {v.gross:,.2f}"


def _sum_said(first: float, *terms: float) -> str:
    """ "1,200.00 + 60.00 - 84.00": each term after the first with the operator of its sign, so a credit's says
    "-1,200.00 - 60.00 + 84.00", never "+ -60.00" or "- -84.00" (a term taken off that is 0: "- 0.00", as -0.0)."""
    return f"{first:,.2f}" + "".join(f" {'-' if math.copysign(1, t) < 0 else '+'} {abs(t):,.2f}" for t in terms)


def match_columns(v: Voucher) -> list[str]:
    """A voucher match's columns on the sheet: Voucher Match's, a subcontract's Retained Amount after Amount Matched
    (D-273), the subledger's two when its PO lines have one (D-268)."""
    columns = list(MATCH_COLUMNS)
    if v.amount_due is not None:
        columns.insert(columns.index("Amount Matched") + 1, RETAINED)
    if _suffixes(v):
        columns.insert(columns.index("Order Co") + 1, SUFFIX)
    return columns + (MATCH_LEDGER if _match_ledger(v) else [])


Row = list[tuple[Any, str]]  # a sheet row: four (value, kind) cells


def _head(v: Voucher, title: str) -> list[Row]:
    """A voucher's title and its fields, two a row, in the order Standard Voucher Entry asks for them: the header,
    the pay item, then the G/L distribution's own (the purchase order)."""
    bank = [] if v.bank is None else [[("G/L bank account", LABEL), (v.bank[0], TEXT), ("Bank account", LABEL),
                                       (v.bank[1], PLAIN)]]  # fmt: skip
    kind = [] if v.doc_type == STANDARD_TYPE else [[("Document type", LABEL), (v.doc_type, TEXT), ("", PLAIN),
                                                    ("", PLAIN)]]  # fmt: skip
    # The pay item's pay status and business unit, as the batch files send them, when Settings set them (B-2948)
    pay = [*([("Pay status", LABEL), (v.pay_status, TEXT)] if v.pay_status else []),
           *([("Business unit", LABEL), (v.business_unit, TEXT)] if v.business_unit else [])]  # fmt: skip
    pay += [("", PLAIN)] * (4 - len(pay)) if pay else []
    return [
        [(title, TITLE), (f"AP Coder invoice {v.invoice_id}", TITLE), ("", TITLE), ("", TITLE)],
        [("Supplier number", LABEL), (v.supplier_number, TEXT), ("Supplier name", LABEL), (v.supplier_name, PLAIN)],
        [("Company", LABEL), (v.company, TEXT), ("Invoice number", LABEL), (v.invoice_number, TEXT)],
        *kind,
        [("Invoice date", LABEL), (v.invoice_date, DATE), ("G/L date", LABEL), (v.gl_date, DATE)],
        [("Currency", LABEL), (v.currency, TEXT), ("Gross amount", LABEL), (v.gross, MONEY)],
        [("Payment terms", LABEL), (v.terms, TEXT), ("Remark", LABEL), (v.remark, TEXT)],
        [("Due date", LABEL), (v.due, DATE), ("PO number", LABEL), (v.po_number, TEXT)],
        [("Tax explanation code", LABEL), (v.tax_code, TEXT), ("Tax rate/area", LABEL), (v.tax_area, TEXT)],
        [("Service/Tax date", LABEL), (v.tax_date, DATE),
         ("(the tax area's rate on this date)" if v.tax_area else "", PLAIN), ("", PLAIN)],
        [("Tax amount", LABEL), (v.tax, MONEY), ("Taxable amount", LABEL), (v.taxable, MONEY)],
        *([pay] if pay else []),
        *bank,
        *([[("Retained (held back)", LABEL), (v.retained, MONEY), ("Amount due now", LABEL), (v.amount_due, MONEY)]]
          if v.amount_due is not None else []),
        *([[("Voucher match", LABEL), ("", PLAIN), ("", PLAIN), ("", PLAIN)],
           [(name, LABEL) for name in match_columns(v)]] if v.matches
          else [[("G/L distribution", LABEL), ("", PLAIN), ("", PLAIN), ("", PLAIN)]]),
    ]  # fmt: skip


def _tail(v: Voucher) -> list[Row]:
    """The check line, then the warnings and notes, each wrapped over as many rows as it needs."""
    said = "Amounts matched + tax on the rows = gross" if v.matches else "G/L lines + recovered tax = gross"
    if v.accrued:
        said = "G/L lines + recovered tax - PST accrued = gross"
    if v.amount_due is not None:
        said = "Amounts matched - retained + tax on the rows = amount due"
    rows: list[Row] = [[("Check", LABEL), (said, PLAIN), (v.lines_total, MONEY), (_check(v), PLAIN)]]
    for label, texts in (("Warning", v.warnings), ("Note", v.notes)):
        for text in texts:
            for n, part in enumerate(textwrap.wrap(text, NOTE_WIDTH)):
                rows.append([("" if n else label, LABEL), (part, PLAIN), ("", PLAIN), ("", PLAIN)])
    return rows


def _suffixes(v: Voucher) -> bool:
    """Whether a voucher match's rows name a change order's line (an order suffix not 000): its Sfx column is shown."""
    return any(m.order_suffix for m in v.matches)


def _match_ledger(v: Voucher) -> bool:
    """Whether a voucher match's rows carry a subledger (its PO lines have one, D-268): its two columns are shown."""
    return any(m.subledger or m.subledger_type for m in v.matches)


def _parts(v: Voucher, n: int, count: int, ledger: bool = False) -> list[list[Row]]:
    """A voucher's rows (its title and fields, the G/L lines, the check line and what is said under it) as the parts
    that each fit a printed page: one, unless it is longer than a page. Then it is cut between G/L lines, each
    further part under the title and fields again ("Voucher 7 of 31, continued"), the check line with the last
    lines."""
    title = f"Voucher {n} of {count}"
    lines: list[Row] = [[(li.account, TEXT), (li.description, PLAIN), (li.amount, MONEY), (li.remark, TEXT),
                         *([(li.subledger, TEXT), (li.subledger_type, TEXT), (li.units, PLAIN)] if ledger else [])]
                        for li in v.lines]  # fmt: skip
    with_ledger, suffixes = _match_ledger(v), _suffixes(v)
    lines += [[(m.order_number, TEXT) if m.on_po else (NOT_ON_PO, LABEL), (m.order_type, TEXT),
               (m.order_company, TEXT), *([(m.order_suffix or "000" if m.on_po else "", TEXT)] if suffixes else []),
               (m.line, TEXT),
               (m.quantity, PLAIN), (m.uom, TEXT), (m.amount, MONEY),
               *([(m.retained, MONEY)] if v.amount_due is not None else []), (m.account, TEXT), (m.taxed, TEXT),
               (m.tax_code, TEXT), (m.tax_area, TEXT), (m.remark, TEXT),
               *([(m.subledger, TEXT), (m.subledger_type, TEXT)] if with_ledger else [])]
              for m in v.matches]  # fmt: skip
    head, tail = _head(v, title), _tail(v)
    room = ROWS_A_PAGE - len(head) - 1  # G/L lines (and the tail) a page holds under the fields, a blank row left
    parts: list[list[Row]] = []
    while len(lines) + len(tail) > room and len(lines) > 1:
        cut = max(1, min(room, len(lines) - 1))  # the last part keeps a line above the check line
        parts.append([*head, *lines[:cut]])
        head, lines = _head(v, f"{title}, continued"), lines[cut:]
    return [*parts, [*head, *lines, *tail]]


def build_xlsx(ready: list[Voucher], held: list[Held]) -> bytes:
    """The workbook: the vouchers a block each on the first sheet, the invoices not ready on the second."""
    from openpyxl import Workbook  # (here: no page needs it as AP Coder starts, B-4255)
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter
    from openpyxl.worksheet.pagebreak import Break

    wb = Workbook()
    ws = wb.active
    ws.title = SHEET
    ledger = any(li.ledger for v in ready for li in v.lines)  # (D-268)
    ws.append(LINE_COLUMNS + (LEDGER_COLUMNS if ledger else []))
    fill = PatternFill("solid", fgColor="E9EEF6")
    for cell in ws[1]:
        cell.font, cell.fill, cell.alignment = Font(bold=True), fill, Alignment(vertical="center")
    left = Alignment(horizontal="left")
    at, on_page = 1, 0  # the last row written; rows on the printed page so far
    for n, v in enumerate(ready, 1):
        for i, part in enumerate(_parts(v, n, len(ready), ledger)):
            # A part that would run over the page starts the next one, as each further part of a long voucher does
            # (B-2147: a break is written every time, so no stretch between two is longer than a page).
            if on_page and (i or on_page + len(part) + 1 > ROWS_A_PAGE):
                ws.row_breaks.append(Break(id=at))
                on_page = 0
            for row in part:
                ws.append(xlsx_row([None if value in ("", None) else value for value, _ in row]))
                at += 1
                pair = row[0][1] == LABEL and row[2][1] == LABEL  # the voucher's fields: read left to right
                for column, (_, kind) in enumerate(row, 1):
                    cell = ws.cell(row=at, column=column)
                    if kind in (LABEL, TITLE):
                        cell.font = Font(bold=True)
                    if kind == TITLE:
                        cell.fill = fill
                    if kind in (TEXT, MONEY, DATE):
                        cell.number_format = {TEXT: TEXT_FORMAT, MONEY: MONEY_FORMAT, DATE: DATE_FORMAT}[kind]
                    if pair:
                        cell.alignment = left
            on_page += len(part)
        ws.append([])
        at += 1
        on_page += 1
    if not ready:
        ws.append(["No voucher to type: see the sheet “Not ready”." if held else "No voucher to type."])
    for i, width in enumerate(WIDTHS + MATCH_WIDTHS, 1):
        ws.column_dimensions[get_column_letter(i)].width = width
    ws.freeze_panes = "A2"
    ws.print_title_rows = "1:1"
    # A voucher match's twelve columns print across the page (D-264); the G/L distribution's four upright
    ws.page_setup.orientation = "landscape" if any(v.matches for v in ready) else "portrait"
    ws.page_setup.fitToWidth, ws.page_setup.fitToHeight = 1, 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.oddFooter.center.text = "Page &P of &N"
    neutralise_sheet(ws)  # vendor names and remarks come from documents: never formulas

    other = wb.create_sheet()
    _sheet(other, NOT_READY, NOT_READY_COLUMNS, [{**vars(h), "why": "; ".join(h.why)} for h in held])
    for row in other.iter_rows(min_row=2):
        row[1].number_format, row[5].number_format = TEXT_FORMAT, MONEY_FORMAT
        row[-1].alignment = Alignment(wrap_text=True, vertical="top")
    other.page_setup.orientation = "landscape"  # one page wide, the reasons wrapped, not a column alone on a page
    other.page_setup.fitToWidth, other.page_setup.fitToHeight = 1, 0
    other.sheet_properties.pageSetUpPr.fitToPage = True
    other.print_title_rows = "1:1"
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def build(
    invoices: list[dict[str, Any]], settings: jde_settings.JdeSettings,
    vendor_lookup: jde_accounts.VendorLookup = None, *,
    batch: int | str = "", gl_names: Mapping[str, str] | None = None, on: dt.date | None = None,
    left_out: Mapping[int, list[str]] | None = None, fx_rates: Mapping[str, float] | None = None,
    warned: Mapping[int, list[str]] | None = None, bank_accounts: Mapping[str, dict[str, Any]] | None = None,
    po_matches: Mapping[int, po_mod.VoucherMatch] | None = None,
    offered: jde_tax_areas.Offered | None = None,
) -> tuple[bytes, str, str]:  # fmt: skip
    """(file bytes, file name, mime type) of a batch's keying sheet."""
    ready, held = vouchers(invoices, settings, vendor_lookup, gl_names=gl_names, on=on, left_out=left_out,
                           fx_rates=fx_rates, warned=warned, bank_accounts=bank_accounts,
                           po_matches=po_matches, offered=offered)  # fmt: skip
    name = f"ap_coder_jde_keying_{batch}.xlsx" if batch != "" else "ap_coder_jde_keying.xlsx"
    return build_xlsx(ready, held), name, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
