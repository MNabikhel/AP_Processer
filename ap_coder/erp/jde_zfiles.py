"""The Z-files of a JD Edwards E1 voucher batch: the columns of F0411Z1 (pay items), F0911Z1 (G/L lines) and the PO
match file, the keys that tell a batch and a voucher from any other (``batch_number``, ``batch_site``,
``invoice_site``), one voucher's rows (``voucher_rows``) and the CSV files of a batch (``export_batch``). The field by
field mapping: ``docs/JDE_E1.md``.
"""

from __future__ import annotations

import csv
import datetime as dt
import hashlib
import io
from collections.abc import Iterable, Mapping
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from ..coding.line_tax import exempt_of, legacy_basis
from .jde_accounts import VendorLookup, ani
from .jde_formats import E1_YEARS, _date, _norm, _plain, _split, _text, _units, jde_amount, julian
from .jde_remarks import _pay_item_remark, line_remark
from .jde_settings import (
    ACCOUNT_ANI,
    AMOUNT_GL,
    AMOUNT_GROSS,
    AMOUNT_TAX,
    IMPLIED,
    MATCH_HEADER,
    REMARKS_TYPED,
    GlMap,
    JdeSettings,
    company_of,
    domestic_of,
    for_voucher,
    gl_date_of,
    gl_offset_of,
    uses_glba,
)
from .jde_voucher import (
    EXEMPT_STATUSES,
    PO_WIDTH,
    PTC_WIDTH,
    _prepare,
    _Voucher,
    _vouchers,
    area_half,
    is_progress_billing,
    sent_due,
    terms_code,
    us_keyed,
)

if TYPE_CHECKING:
    from ..coding.po import MatchRow, VoucherMatch

HEADER_COLUMNS = [
    "VLEDUS", "VLEDBT", "VLEDTN", "VLEDLN", "VLEDSP", "VLEDTC", "VLEDTR",
    "VLDCT", "VLCO", "VLMCU", "VLAN8",
    "VLVINV", "VLDIVJ", "VLDGJ", "VLDSVJ",
    "VLAG", "VLATXA", "VLATXN", "VLSTAM", "VLTXA1", "VLEXR1",
    "VLCRRM", "VLCRCD", "VLCRR", "VLACR", "VLCTXA", "VLCTXN", "VLCTAM",
    "VLPTC", "VLDDJ", "VLPST",
    "VLPO", "VLPDCT", "VLPKCO", "VLRMK",
]  # fmt: skip
DIST_COLUMNS = [
    "VNEDUS", "VNEDBT", "VNEDTN", "VNEDLN", "VNEDSP", "VNEDTC", "VNEDTR",
    "VNCO", "VNDGJ", "VNDCT",
    "VNAM", "VNANI", "VNMCU", "VNOBJ", "VNSUB", "VNSBL", "VNSBLT", "VNU",
    "VNLT", "VNAA", "VNCRCD", "VNACR", "VNEXA", "VNEXR", "VNTXA1", "VNEXR1",
]  # fmt: skip
# PO receipt-match lines: the layout is NOT a standard Oracle table; to be confirmed with the JDE team.
MATCH_COLUMNS = [
    "EDUS", "EDBT", "EDTN", "EDLN", "DOCO", "DCTO", "KCOO", "LNID", "LITM", "DSC1", "UORG", "PRRC", "AEXP", "CRCD",
    "SBL", "SBLT",
]  # fmt: skip
# A match row's order suffix (SFXO, part of an order line's key: J-29), after KCOO, only in a batch with a change
# order's row (suffix not 000): this file's layout is to be confirmed with the JDE team, so nothing else changes.
SUFFIX_COLUMN = "SFXO"

NRTA_COLUMNS = ("VLNRTA", "VLFNRT")  # the share not recoverable, domestic and foreign (J-37): with meals_areas only
HEADER_FILE, DIST_FILE, MATCH_FILE = "F0411Z1.csv", "F0911Z1.csv", "F0411Z1T.csv"
# The text columns filled from invoice text, at their Z-table widths.
TEXT_WIDTHS = {"VLVINV": 25, "VLRMK": 30, "VNEXA": 30, "VNEXR": 30, "DSC1": 30}


def _amount(cents: int, settings: JdeSettings, decimals: int) -> int | str:
    return jde_amount(Decimal(cents) / 100, settings.decimals == IMPLIED, decimals)


def _code(*parts: Any) -> str:
    """A short code of what makes a batch or an invoice that one and no other, in any data folder (D-182, R6)."""
    return hashlib.blake2b("|".join(str(p or "") for p in parts).encode(), digest_size=4).hexdigest().upper()


def batch_site(batch: Mapping[str, Any], invoices: Iterable[Mapping[str, Any]]) -> str:
    """The code of export batch ``batch`` (its row) in VLEDBT: when it was made, its number and its invoices (their
    ``invoice_site``), so another data folder's batch of that number, or the one a database put back from a backup
    hands that number to again, has another (D-182)."""
    return _code(batch.get("created_at"), batch.get("id"), *sorted(invoice_site(i) for i in invoices))


def invoice_site(invoice: Mapping[str, Any]) -> str:
    """The code of an invoice in VLEDTN: its file and when it was added (as a restore knows an invoice again, D-105):
    the same each time it is sent or downloaded, another for another invoice under the same number (D-182)."""
    return _code(invoice.get("file_sha256"), invoice.get("created_at"))


def batch_number(settings: JdeSettings, batch: int | str, site: str = "") -> str:
    """VLEDBT (15 characters): the prefix and AP Coder's batch number, then a dash and the batch's code
    (``batch_site``), as many of its 4 characters as there is room for (none with a long prefix and number)."""
    head = f"{settings.batch_prefix.strip()}{batch}"
    room = min(4, 15 - len(head) - 1)
    return f"{head}-{site[:room]}" if site and room >= 2 else head[:15]


def _keys(prefix: str, settings: JdeSettings, batch: int | str, invoice: Mapping[str, Any], inv_id: int,
          site: str = "") -> dict[str, Any]:  # fmt: skip
    return {
        f"{prefix}EDUS": settings.user.strip()[:10],
        f"{prefix}EDBT": batch_number(settings, batch, site),
        f"{prefix}EDTN": f"APC{inv_id}-{invoice_site(invoice)}"[:22],
        f"{prefix}EDSP": "0",
        f"{prefix}EDTC": "A",
        f"{prefix}EDTR": "V",
    }


def _rate(fx_rates: Mapping[str, float] | None, currency: str, domestic: str) -> float | None:
    """VLCRR: units of the domestic currency per unit of ``currency``. AP Coder's rates are CAD per unit (Settings →
    Review), so with books in another currency it is the rate across CAD (USD books, a CAD invoice: 1 / 1.37), and
    None (left blank: E1's exchange-rate table) without a rate for both."""
    rates = {"CAD": 1.0, **(fx_rates or {})}
    foreign, home = rates.get(_norm(currency)), rates.get(_norm(domestic))
    return foreign / home if foreign and home else None


def _doc_type(v: _Voucher, settings: JdeSettings) -> str:
    """VLDCT and VNDCT of a voucher (one value for both: J-20): a credit's type, a subcontract's progress billing's
    (D-379), else Settings' document type."""
    if v.gross < 0 and settings.credit_document_type.strip():
        return settings.credit_document_type.strip().upper()
    if settings.progress_document_type and is_progress_billing(v.final, settings):
        return settings.progress_document_type
    return settings.document_type.strip().upper()


def voucher_rows(
    invoice: dict[str, Any], vendor_an8: str, settings: JdeSettings, *, batch: int | str = "",
    fx_rates: Mapping[str, float] | None = None, on: dt.date | None = None, prepared: _Voucher | None = None,
    site: str = "", matched: VoucherMatch | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:  # fmt: skip
    """(F0411Z1 rows, F0911Z1 rows, match rows) of one approved invoice, as {column: value}. Check it with
    ``validate`` first: an invoice with problems gives incomplete rows. ``prepared``: its voucher already prepared
    for ``vendor_an8`` (``_vouchers``), not prepared again. ``site``: the batch's code (``batch_site``) in VLEDBT.
    ``matched``: a PO-matched voucher's voucher match (``jde_keying.po_matches``, as its keying sheet keys it): the
    order's number, type and company, and each match row's PO line, are its (D-284, B-2921)."""
    from .exports import entry_lines

    v = prepared if prepared is not None else _prepare(invoice, settings, str(vendor_an8 or "").strip(), on)
    final = v.final
    keys = _keys("VL", settings, batch, invoice, v.inv_id, site)
    invoice_date = _date(final.get("invoice_date")) or (on or dt.date.today())
    gl_date = gl_date_of(final, settings, on)[0]  # in the open period (D-182)
    due = sent_due(final, invoice)  # a credit note: its invoice date; a guessed one is not sent (B-924)
    doc_type = _doc_type(v, settings)
    po = str(final.get("po_number") or "").strip()
    # VLPO, VLPDCT and VLPKCO go together (B-457); a PO longer than VLPO is not sent, only kept in the remark (D-87).
    send_po = bool(po) and (v.po_matched or (settings.send_po_reference and len(po) <= PO_WIDTH))
    order = _order_of(po, final, settings, matched) if send_po else ("", "", "")
    typed = settings.remarks == REMARKS_TYPED  # VNEXR: the line's remark, not the invoice number (D-210)
    rate = _rate(fx_rates, v.currency, domestic_of(final, settings)) if v.foreign else None
    common = {
        **keys, "VLDCT": doc_type, "VLCO": company_of(final, settings), "VLMCU": header_bu(final, settings),
        "VLAN8": str(vendor_an8 or "").strip(), "VLVINV": str(final.get("invoice_number") or "").strip()[:25],
        "VLDIVJ": julian(invoice_date), "VLDGJ": julian(gl_date), "VLDSVJ": julian(invoice_date),
        "VLTXA1": v.tax_area, "VLEXR1": v.tax_code, "VLCRRM": "F" if v.foreign else "D", "VLCRCD": v.currency,
        "VLCRR": _plain(rate, 7) if rate else "", "VLPTC": terms_code(final, settings, vendor_an8)[0][:PTC_WIDTH],
        # A due date E1 cannot hold is left blank, not an error: a batch downloaded again is not checked again (B-21),
        # and ``validate`` lists it for the README's "check before loading".
        "VLDDJ": julian(due) if settings.send_due_date and due is not None and due.year in E1_YEARS else "",
        "VLPST": settings.pay_status.strip(),
        **dict(zip(("VLPO", "VLPDCT", "VLPKCO"), order, strict=True)),
        "VLRMK": _pay_item_remark(v, settings),
    }  # fmt: skip
    if uses_glba(settings):  # the G/L bank account of the Pay from account (D-66; its company's, D-301); blank: AAI PB
        common["VLGLBA"] = glba(final, settings)
    if settings.send_gl_offset:  # the supplier's own G/L offset class, as entry defaults it (J-45); blank: none
        common["VLGLC"] = gl_offset_of(settings, vendor_an8)

    def amounts(gross: int, stam: int, atxa: int, code: str | None = None, accrued: int = 0) -> dict[str, Any]:
        out: dict[str, Any] = {}
        prefix = ("VLACR", "VLCTXA", "VLCTXN", "VLCTAM") if v.foreign else ("VLAG", "VLATXA", "VLATXN", "VLSTAM")
        if settings.amount_mode in (AMOUNT_GROSS, AMOUNT_GL):  # with the tax on G/L lines, E1 takes no tax amount
            out[prefix[0]] = _amount(gross, settings, v.decimals)
        elif (v.tax_code if code is None else code) == use and atxa:  # use tax (D-312): taxable, JD Edwards' tax
            out.update({prefix[1]: _amount(atxa, settings, v.decimals),
                        prefix[2]: _amount(gross - atxa, settings, v.decimals),
                        prefix[3]: _amount(0, settings, v.decimals)})  # fmt: skip
        elif (v.tax_code if code is None else code) in ("E", "", exempt) or not stam:
            out.update({prefix[1]: _amount(0, settings, v.decimals), prefix[2]: _amount(gross, settings, v.decimals),
                        prefix[3]: _amount(0, settings, v.decimals)})  # fmt: skip
        else:  # the PST E1 accrues (B, U) is in the tax amount, not in the gross: so the gross is sent (J-08, J-33)
            out.update({prefix[1]: _amount(atxa, settings, v.decimals),
                        prefix[2]: _amount(gross - atxa - stam + accrued, settings, v.decimals),
                        prefix[3]: _amount(stam, settings, v.decimals),
                        **({prefix[0]: _amount(gross, settings, v.decimals)} if accrued else {})})  # fmt: skip
        return out

    extras = dict(settings.po_extra_columns) if settings.po_matched else {}
    if settings.send_gl_offset:  # the supplier's own class, never one typed in the extra columns (D-378, B-3143)
        extras.pop("VLGLC", None)
    exempt = settings.exempt_code.strip().upper()
    use = settings.use_tax_code.strip().upper() if us_keyed(final, settings) else None  # (a US company's, D-312)
    behind = entry_lines(v.entries, final.get("line_items") or [])
    line_codes = _line_codes(v, final, behind, exempt)
    if v.po_matched:
        header = {**common, "VLEDLN": 1, **amounts(v.gross, v.stam, v.atxa), **extras}
        return [header], [], _match_rows(v, keys, common, settings, matched)

    def dist_row(n: int, e: dict[str, Any]) -> dict[str, Any]:
        account: GlMap | None = e["account"]
        acct = account or GlMap(e.get("gl_code") or "")
        amount = _amount(e["cents"], settings, v.decimals)
        row = {
            **_keys("VN", settings, batch, invoice, v.inv_id, site), "VNEDLN": n, "VNCO": company_of(final, settings),
            "VNDGJ": julian(gl_date), "VNDCT": doc_type, "VNLT": "AA",
            "VNAA": "" if v.foreign else amount, "VNCRCD": v.currency, "VNACR": amount if v.foreign else "",
            "VNEXA": line_remark(e),
            "VNEXR": line_remark(e) if typed else str(final.get("invoice_number") or "").strip()[:30],
            **_ledger(behind[n - 1] or {}, acct),
            "VNTXA1": v.tax_area if settings.dist_tax_columns else "",
            "VNEXR1": line_codes[n - 1] if settings.dist_tax_columns else "",
        }  # fmt: skip
        if settings.account_mode == ACCOUNT_ANI:
            row.update({"VNAM": "2", "VNANI": ani(acct) if account else ""})
        else:
            row.update({"VNMCU": acct.bu, "VNOBJ": acct.obj, "VNSUB": acct.sub})
        return row

    if settings.line_numbering == MATCH_HEADER and len(v.entries) > 1 and settings.tax_on_gl:
        # One pay item per G/L line, the line's own amount: the tax lines are lines like the others (D-93).
        headers = [{**common, "VLEDLN": n, "VLEXR1": v.tax_code, **amounts(e["cents"], 0, 0), **extras}
                   for n, e in enumerate(v.entries, 1)]  # fmt: skip
        return headers, [dist_row(n, e) for n, e in enumerate(v.entries, 1)], []
    if settings.line_numbering == MATCH_HEADER and len(v.entries) > 1:
        # One pay item per distribution line: each gets its share of each recoverable tax and of the taxable amount,
        # split over the lines that carry that tax (an exempt line gets none). Its tax is that share plus the
        # non-recoverable tax already in its line (e.g. PST charged on some lines only); a tax the Tax setup keeps
        # in the expense under code V is not the pay item's (D-210): its tax is that share alone.
        unit = 10 ** (2 - v.decimals)
        taxes = _entry_taxes(v.entries, final.get("line_items") or [])
        net = [_units(e.get("net_amount")) if e.get("kind") == "expense" else 0 for e in v.entries]
        weights = net if any(net) else [e["cents"] for e in v.entries]

        def carrying(tax_type: str) -> list[int]:
            w = [n if tax_type in t else 0 for n, t in zip(net, taxes, strict=True)]
            return w if any(w) else weights  # no line marked with it: by net amount

        shares = [0] * len(v.entries)
        for t in v.charged:
            if t["tax_type"] in v.recoverable_types:
                part = _split(_units(t.get("tax_amount"), v.decimals), carrying(t["tax_type"]), unit)
                shares = [a + b for a, b in zip(shares, part, strict=True)]
        bases = _taxable_by_tax(v)
        widest = max(bases, key=lambda tax_type: abs(bases[tax_type]), default=None)
        base = carrying(widest) if widest else weights  # the tax whose taxable amount is VLATXA
        atxas = _split(v.atxa, base, unit)
        # Half the tax on a meals line is in its expense amount (D-90): not E1's to post, so neither in its share
        # of the recoverable tax nor in its tax.
        meals = [_units(e.get("meals_tax"), v.decimals) if v.meals else 0 for e in v.entries]
        shares = [s - m for s, m in zip(shares, meals, strict=True)]
        own = _claimed_shares(v) if v.meals else None
        if own is not None:  # the distribution's own shares, not split again with other cents (B-867)
            shares = own
        # The PST E1 accrues (code B on an area that holds it): each line's share in its tax amount, not its gross.
        accrued = [int(e.get("accrued") or 0) for e in v.entries]
        # (on the meals' tax area, a line's tax amount is all its tax: D-372)
        stams = [(s if v.expensed else s + _units(e.get("non_recoverable_tax"), v.decimals) - m) + u + (v.nrta and m)
                 for e, s, m, u in zip(v.entries, shares, meals, accrued, strict=True)]  # fmt: skip
        stams[max(range(len(base)), key=lambda i: abs(base[i]))] += v.stam - sum(stams)
        grosses, meals, entries = _pay_items_kept(v, shares, accrued, meals, stams)
        # An exempt line's pay item says so (its own VLEXR1) only when no tax is put on it.
        line_codes = [c if c != exempt or not s else v.tax_code for c, s in zip(line_codes, stams, strict=True)]
        headers = [
            {**common, "VLEDLN": n, "VLEXR1": line_codes[n - 1], **amounts(g, s, a, line_codes[n - 1], u),
             **_nrta(v, settings, m), **extras}
            for n, (g, s, a, u, m) in enumerate(zip(grosses, stams, atxas, accrued, meals, strict=True), 1)
        ]  # fmt: skip
        return headers, [dist_row(n, e) for n, e in enumerate(entries, 1)], []
    header = {**common, "VLEDLN": 1, **amounts(v.gross, v.stam, v.atxa, accrued=v.accrued),
              **_nrta(v, settings, v.nrta), **extras}  # fmt: skip
    return [header], [dist_row(n, e) for n, e in enumerate(v.entries, 1)], []


def _order_of(po: str, final: Mapping[str, Any], settings: JdeSettings,
              matched: VoucherMatch | None) -> tuple[str, str, str]:  # fmt: skip
    """(VLPO, VLPDCT, VLPKCO) of a voucher sent with its PO ``po``: the order its voucher match's rows name, its number,
    type and company as the PO file has them and the keying sheet keys them (not the PO as typed, "PO-40917", which
    names no order: D-284, B-2921); else the PO as typed and Settings' type and company (the company's when Settings
    names none)."""
    row = next((r for r in (matched.rows if matched is not None else []) if r.on_po), None)
    company = settings.po_company.strip()
    company = (company.zfill(5) if company.isdigit() else company) or company_of(final, settings)
    if row is None:
        return po[:PO_WIDTH], settings.po_document_type.strip(), company
    return (row.order_number[:PO_WIDTH], row.order_type or settings.po_document_type.strip(),
            row.order_company or company)  # fmt: skip


def _match_rows(v: _Voucher, keys: Mapping[str, Any], common: Mapping[str, Any], settings: JdeSettings,
                matched: VoucherMatch | None) -> list[dict[str, Any]]:  # fmt: skip
    """F0411Z1T's rows of a PO-matched voucher, one an invoice line, its order number VLPO's and its order type and
    company VLPDCT's and VLPKCO's (``_order_of``): with its voucher match (``matched``) each line's LNID the PO line's
    own number ("12.000", as the keying sheet keys it; blank for a line on no PO line, a charge keyed on an account of
    its own, D-265); without its rows (the PO not loaded) the invoice's line number, as before (D-284)."""
    final = v.final
    items = final.get("line_items") or []
    rows = None
    if matched is not None and matched.rows:
        rows = {at: row for row, at in zip(matched.rows, row_lines(items, matched.rows), strict=True) if at is not None}
    out = []
    for n, li in enumerate(items):
        row = rows.get(n) if rows is not None else None
        on_po = row is not None and row.on_po
        out.append({
            "EDUS": keys["VLEDUS"], "EDBT": keys["VLEDBT"], "EDTN": keys["VLEDTN"], "EDLN": 1,
            "DOCO": common["VLPO"], "DCTO": common["VLPDCT"], "KCOO": common["VLPKCO"],
            "LNID": (row.line if on_po else "") if rows is not None else li.get("line_number") or "", "LITM": "",
            **({SUFFIX_COLUMN: row.order_suffix} if on_po and row.order_suffix else {}),
            "DSC1": _text(li.get("description"), 30), "UORG": _plain(li.get("quantity")),
            "PRRC": _plain(li.get("unit_price"), 4), "AEXP": _amount(_units(li.get("amount")), settings, v.decimals),
            "CRCD": v.currency, "SBL": li.get("subledger") or "", "SBLT": li.get("subledger_type") or ""})  # fmt: skip
    return out


def row_lines(items: list[dict[str, Any]], rows: list[MatchRow]) -> list[int | None]:
    """The position in ``items`` (the invoice's lines) of the line each voucher match row was made from (None: none).
    The rows are made from the lines in their order, at most one a line (none for a line on no PO line), so a row
    takes the next line of its number and description: never a line found by its number alone, which an invoice may
    repeat (page 2 starting again at 1, B-2920). The Z-files and the keying sheet (``jde_match``) both ask here."""
    out: list[int | None] = []
    start = 0
    for row in rows:
        mine = (row.invoice_line, row.description)
        at = next((n for n in range(start, len(items))
                   if (items[n].get("line_number"), items[n].get("description")) == mine), None)  # fmt: skip
        out.append(at)
        start = start if at is None else at + 1
    return out


def _ledger(line: dict[str, Any], account: GlMap) -> dict[str, str]:
    """A G/L line's VNSBL, VNSBLT and VNU: the invoice line's own subledger and units, its account's L or U (D-268);
    else the account mapping's subledger, and no units."""
    if line.get("subledger"):
        sbl, sblt = str(line["subledger"]), str(line.get("subledger_type") or "")
    else:
        sbl, sblt = account.sbl, account.sblt
    return {"VNSBL": sbl, "VNSBLT": sblt, "VNU": _plain(line.get("units"), 4) if line.get("units") else ""}


def _line_codes(v: _Voucher, final: dict[str, Any], behind: list[dict[str, Any] | None], exempt: str) -> list[str]:
    """Each distribution line's own explanation code (D-64): a line marked exempt or zero-rated, on an invoice whose
    code handles tax, is the exempt code when nothing of the tax is put on it; the others keep the invoice's.
    ``behind``: the invoice line behind each (``exports.entry_lines``)."""
    kinds = sorted({t["tax_type"] for t in v.charged})
    basis = legacy_basis(final.get("line_items") or [], final.get("tax_lines") or [])
    stated = [li is not None and not (li.get("taxes_applied") or [])
              and (li.get("tax_status") in EXEMPT_STATUSES
                   or (bool(kinds) and not li.get("tax_status") and set(kinds) <= set(exempt_of(li, basis))))
              for li in behind]  # fmt: skip
    return [exempt if no_tax and v.tax_code not in ("", exempt) else v.tax_code for no_tax in stated]


def _pay_items_kept(v: _Voucher, shares: list[int], accrued: list[int], meals: list[int],
                    stams: list[int]) -> tuple[list[int], list[int], list[dict[str, Any]]]:  # fmt: skip
    """(each pay item's gross, the share of its tax kept in the expense, the G/L lines) of a voucher with a pay item a
    G/L line: on the meals' tax area JD Edwards keeps the area's share of each pay item's own whole tax (J-04, B-3172)
    in its G/L line; a line the voucher's share moved a cent onto (``_keep_area_half``) still has its goods and its
    tax as its gross. Else each line's ``meals`` and the G/L lines as they are."""
    moved = [int(e.get("nrta") or 0) - m if v.nrta else 0 for e, m in zip(v.entries, meals, strict=True)]
    grosses = [e["cents"] - u + s - c for e, s, u, c in zip(v.entries, shares, accrued, moved, strict=True)]
    if not v.nrta:
        return grosses, meals, v.entries
    kept = [area_half(t) for t in stams]
    entries = [{**e, "cents": e["cents"] - int(e.get("nrta") or 0) + k} for e, k in zip(v.entries, kept, strict=True)]
    return grosses, kept, entries


def _nrta(v: _Voucher, settings: JdeSettings, cents: int) -> dict[str, Any]:
    """On the meals' tax area (D-372), a pay item's tax amount is all its tax: the half JD Edwards keeps in the expense
    is VLNRTA, VLFNRT in a foreign currency (J-37); none on any other voucher."""
    if not v.nrta or settings.amount_mode != AMOUNT_TAX:
        return {}
    return {"VLFNRT" if v.foreign else "VLNRTA": _amount(cents, settings, v.decimals)}


def _taxable_by_tax(v: _Voucher) -> dict[str, int]:
    """Each tax's taxable amount on the voucher, its tax lines added up, as VLATXA is (B-923, B-2488)."""
    bases: dict[str, int] = {}
    for t in v.charged:
        if t["tax_type"] not in v.expensed:
            bases[t["tax_type"]] = bases.get(t["tax_type"], 0) + _units(t.get("taxable_amount"), v.decimals)
    return bases


def _claimed_shares(v: _Voucher) -> list[int] | None:
    """Each distribution line's claimable share of the recoverable taxes E1 posts, as the GL distribution has them
    (``tax.tax_shares``, half of a meals line's share: D-90), in the currency's units; None when the invoice's lines
    can't be read back or don't match the distribution lines (then the pay items split the tax themselves)."""
    from ..coding.tax import half_down, invoice_tips, is_meals, tax_shares
    from ..core.schema import InvoiceCoding
    from .exports import entry_lines

    try:
        coding = InvoiceCoding.model_validate({k: x for k, x in v.final.items() if k != "gl_distribution"})
    except ValueError:
        return None
    items = v.final.get("line_items") or []
    behind = entry_lines(v.entries, items)
    position = {id(li): i for i, li in enumerate(items)}
    lines = [position.get(id(li)) if li is not None else None for li in behind]
    if len(coding.line_items) != len(items):
        return None
    meals_codes = {str(e.get("gl_code") or "").strip() for e in v.entries if e.get("meals_tax")}
    places = v.decimals
    tips = invoice_tips(coding, meals_codes)  # a meals line is on it: the tips the distribution has (D-310)
    per_line = [0] * len(items)
    for tl in coding.tax_lines:
        if tl.tax_type not in v.recoverable_types or abs(tl.tax_amount) < 0.005:
            continue
        for idx, share in tax_shares(coding.line_items, tl, places, coding.tax_lines, tips):
            meal = is_meals(coding.line_items[idx].predicted_gl_code, meals_codes)
            per_line[idx] += _units(half_down(share, places) if meal else share, v.decimals)
    shares = [per_line[i] if i is not None else 0 for i in lines]
    claimed = v.recoverable + v.nrta - v.meals if v.nrta else v.recoverable  # (the lines' halves, not the area's)
    return shares if sum(shares) == claimed else None


def _entry_taxes(entries: list[dict[str, Any]], items: list[dict[str, Any]]) -> list[set[str]]:
    """The taxes the invoice line behind each distribution line is marked with (none for a tax line)."""
    from .exports import entry_lines

    return [set((li or {}).get("taxes_applied") or []) for li in entry_lines(entries, items)]


def header_bu(final: dict[str, Any], settings: JdeSettings) -> str:
    """VLMCU of an invoice: the header business unit of its company (D-301), else Settings'."""
    return for_voucher(final, settings).header_bu.strip()


def glba(final: dict[str, Any], settings: JdeSettings) -> str:
    """VLGLBA of an invoice: the value mapped to its Pay from account for its company (D-301), else in Settings, the
    code's case aside ("" when none)."""
    mapped = {k.upper(): v for k, v in for_voucher(final, settings).bank_glba.items()}
    return mapped.get(str(final.get("pay_from_account") or "").strip().upper(), "")


def bank_notes(invoices: list[dict[str, Any]], settings: JdeSettings) -> dict[int, list[str]]:
    """{invoice id: [note]} for the invoices whose Pay from account has no G/L bank account mapped, while the mapping
    is in use (B-684): their VLGLBA is blank and E1 pays them from its default bank (AAI PB), which may not be the
    account AP chose. A note to check before loading, never a reason to hold an invoice back."""
    if not uses_glba(settings):
        return {}
    out: dict[int, list[str]] = {}
    for inv in invoices:
        final = inv.get("final_output") or {}
        if glba(final, settings):
            continue
        code = str(final.get("pay_from_account") or "").strip()
        inv_id = int(inv.get("id") or 0)
        out[inv_id] = [  # whole sentences (B-689)
            f"AP Coder #{inv_id} is paid from {code}, which has no G/L bank account (VLGLBA) mapped: E1 pays it from "
            "its default bank (AAI PB), which may not be that account."
            if code
            else f"AP Coder #{inv_id} has no Pay from account: E1 pays it from its default bank (AAI PB)."
        ]
    return out


def header_columns(settings: JdeSettings) -> list[str]:
    extra = [c for c in settings.po_extra_columns if c not in HEADER_COLUMNS] if settings.po_matched else []
    bank = ["VLGLBA"] if uses_glba(settings) and "VLGLBA" not in extra else []
    offset = ["VLGLC"] if settings.send_gl_offset and "VLGLC" not in extra else []
    columns = HEADER_COLUMNS + bank + offset + extra
    if settings.meals_areas:  # the meals' half JD Edwards keeps (D-372): after the tax amount, in either currency
        columns = [c for c in columns if c not in NRTA_COLUMNS]
        for after, column in zip(("VLSTAM", "VLCTAM"), NRTA_COLUMNS, strict=True):
            columns.insert(columns.index(after) + 1, column)
    return columns


def match_columns(rows: list[dict[str, Any]]) -> list[str]:
    """F0411Z1T's columns for these match rows: ``MATCH_COLUMNS``, with SFXO after KCOO when a row has an order
    suffix (a change order's line, B-3072)."""
    if not any(r.get(SUFFIX_COLUMN) for r in rows):
        return MATCH_COLUMNS
    at = MATCH_COLUMNS.index("KCOO") + 1
    return [*MATCH_COLUMNS[:at], SUFFIX_COLUMN, *MATCH_COLUMNS[at:]]


def _csv(columns: list[str], rows: list[dict[str, Any]]) -> bytes:
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\r\n")
    writer.writerow(columns)
    for r in rows:
        values = ["" if r.get(c) is None else r.get(c) for c in columns]
        # The text as it is: a database loader reads the Z-files, not Excel, so no spreadsheet quoting (an
        # apostrophe before "+A-100" would be loaded with it and JDE's supplier + invoice number check would miss).
        writer.writerow([v[: TEXT_WIDTHS[c]] if c in TEXT_WIDTHS and isinstance(v, str) else v
                         for c, v in zip(columns, values, strict=True)])  # fmt: skip
    return buf.getvalue().encode("utf-8")  # no BOM: database loaders read the first header as-is


def export_batch(
    invoices: list[dict[str, Any]], settings: JdeSettings, vendor_lookup: VendorLookup = None, *,
    batch: int | str = "", fx_rates: Mapping[str, float] | None = None, on: dt.date | None = None,
    prepared: list[tuple[str, _Voucher]] | None = None, site: str = "",
    po_matches: Mapping[int, VoucherMatch] | None = None,
) -> dict[str, bytes]:  # fmt: skip
    """{"F0411Z1.csv": …, "F0911Z1.csv": …[, "F0411Z1T.csv": …]} for these invoices (validated first).
    ``po_matches``: {invoice: its voucher match} (``jde_keying.po_matches``) of the PO-matched ones (D-284)."""
    headers: list[dict[str, Any]] = []
    dists: list[dict[str, Any]] = []
    matches: list[dict[str, Any]] = []
    if prepared is None:
        prepared = _vouchers(invoices, settings, vendor_lookup, on)
    for inv, (an8, v) in zip(invoices, prepared, strict=True):
        h, d, m = voucher_rows(inv, an8, settings, batch=batch, fx_rates=fx_rates, on=on, prepared=v, site=site,
                               matched=(po_matches or {}).get(v.inv_id))  # fmt: skip
        headers += h
        dists += d
        matches += m
    files = {HEADER_FILE: _csv(header_columns(settings), headers), DIST_FILE: _csv(DIST_COLUMNS, dists)}
    if settings.po_matched and matches:
        files[MATCH_FILE] = _csv(match_columns(matches), matches)
    return files
