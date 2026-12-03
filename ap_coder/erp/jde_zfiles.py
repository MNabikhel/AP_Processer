"""The Z-files of a JD Edwards E1 voucher batch: the columns of F0411Z1 (pay items), F0911Z1 (G/L lines) and the PO
match file, the keys that tell a batch and a voucher from any other (``batch_number``, ``batch_site``,
``invoice_site``), one voucher's rows (``voucher_rows``) and the CSV files of a batch (``export_batch``). The field by
field mapping: ``docs/JDE_E1.md``.
"""

from __future__ import annotations

import csv
import dataclasses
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
    POINT,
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
    _entry_tax,
    _prepare,
    _Voucher,
    _vouchers,
    area_half,
    due_sent,
    is_progress_billing,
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
    due = due_sent(final, settings, vendor_an8, invoice)  # a credit: its invoice date; a guess: none (B-924)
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
        "VLDDJ": julian(due) if due is not None and due.year in E1_YEARS else "",
        "VLPST": settings.pay_status.strip(),
        **dict(zip(("VLPO", "VLPDCT", "VLPKCO"), order, strict=True)),
        "VLRMK": _pay_item_remark(v, settings),
    }  # fmt: skip
    if uses_glba(settings):  # the G/L bank account of the Pay from account (D-66; its company's, D-301); blank: AAI PB
        common["VLGLBA"] = glba(final, settings)
    if settings.send_gl_offset:  # the supplier's own G/L offset class, as entry defaults it (J-45); blank: none
        common["VLGLC"] = gl_offset_of(settings, vendor_an8)

    def amounts(gross: int, stam: int, atxa: int, accrued: int = 0) -> dict[str, Any]:
        return _amounts(v, settings, gross, stam, atxa, None, accrued)

    extras = dict(settings.po_extra_columns) if settings.po_matched else {}
    if settings.send_gl_offset:  # the supplier's own class, never one typed in the extra columns (D-378, B-3143)
        extras.pop("VLGLC", None)
    behind = entry_lines(v.entries, final.get("line_items") or [])
    line_codes = _line_codes(v, final, behind, settings.exempt_code.strip().upper())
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
        # One pay item per distribution line, each with its own line's amounts (``_line_pay_items``).
        items, meals, entries = _split_amounts(v, settings)
        line_codes = [item["VLEXR1"] for item in items]
        headers = [{**common, "VLEDLN": n, **item, **_nrta(v, settings, m), **extras}
                   for n, (item, m) in enumerate(zip(items, meals, strict=True), 1)]  # fmt: skip
        return headers, [dist_row(n, e) for n, e in enumerate(entries, 1)], []
    header = {**common, "VLEDLN": 1, **amounts(v.gross, v.stam, v.atxa, v.accrued),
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
    kept = [area_half(t, 10 ** (2 - v.decimals)) for t in stams]
    entries = [{**e, "cents": e["cents"] - int(e.get("nrta") or 0) + k} for e, k in zip(v.entries, kept, strict=True)]
    return grosses, kept, entries


def _amounts(v: _Voucher, settings: JdeSettings, gross: int, stam: int, atxa: int, code: str | None = None,
             accrued: int = 0) -> dict[str, Any]:  # fmt: skip
    """A pay item's gross, taxable, non-taxable and tax columns (the currency's own, J-08) for its amounts in cents
    under explanation code ``code`` (None: the voucher's)."""
    code = v.tax_code if code is None else code
    exempt = settings.exempt_code.strip().upper()
    use = settings.use_tax_code.strip().upper() if us_keyed(v.final, settings) else None  # (a US company's, D-312)
    out: dict[str, Any] = {}
    prefix = ("VLACR", "VLCTXA", "VLCTXN", "VLCTAM") if v.foreign else ("VLAG", "VLATXA", "VLATXN", "VLSTAM")
    if settings.amount_mode in (AMOUNT_GROSS, AMOUNT_GL):  # with the tax on G/L lines, E1 takes no tax amount
        out[prefix[0]] = _amount(gross, settings, v.decimals)
    elif code == use and atxa:  # use tax (D-312): taxable, JD Edwards' tax
        out.update({prefix[1]: _amount(atxa, settings, v.decimals),
                    prefix[2]: _amount(gross - atxa, settings, v.decimals),
                    prefix[3]: _amount(0, settings, v.decimals)})  # fmt: skip
    elif code in ("E", "", exempt) or not stam:
        out.update({prefix[1]: _amount(0, settings, v.decimals), prefix[2]: _amount(gross, settings, v.decimals),
                    prefix[3]: _amount(0, settings, v.decimals)})  # fmt: skip
    else:  # the PST E1 accrues (B, U) is in the tax amount, not in the gross: so the gross is sent (J-08, J-33)
        out.update({prefix[1]: _amount(atxa, settings, v.decimals),
                    prefix[2]: _amount(gross - atxa - stam + accrued, settings, v.decimals),
                    prefix[3]: _amount(stam, settings, v.decimals),
                    **({prefix[0]: _amount(gross, settings, v.decimals)} if accrued else {})})  # fmt: skip
    return out


def _split_amounts(v: _Voucher, settings: JdeSettings) -> tuple[list[dict[str, Any]], list[int],
                                                                 list[dict[str, Any]]]:  # fmt: skip
    """A voucher sent as a pay item a G/L line: (each pay item's explanation code and amounts, as ``_amounts`` sends
    them, the tax each keeps in the expense, the G/L lines) from ``_line_pay_items``."""
    grosses, stams, atxas, accrued, meals, entries, _fits = _line_pay_items(v, settings)
    codes = _item_codes(v, settings, stams)
    items = [{"VLEXR1": c, **_amounts(v, settings, g, s, a, c, u)}
             for c, g, s, a, u in zip(codes, grosses, stams, atxas, accrued, strict=True)]  # fmt: skip
    return items, meals, entries


def meals_area_kept_sent(final: dict[str, Any], settings: JdeSettings) -> float | None:
    """The share of the tax a meals tax area keeps in the expense on ``final``'s voucher as the batch files send it
    (``jde_voucher.meals_area_kept``): with a pay item a G/L line, each pay item's own share added up
    (``_pay_items_kept``, J-04), a cent or two more than the one pay item's; else the one pay item's. None on any
    other area. The ITC report claims the rest of an invoice sent in these files (B-3335)."""
    if not settings.meals_areas:
        return None
    v = _prepare({"final_output": final}, settings, "")
    if not v.nrta:
        return None
    if settings.line_numbering == MATCH_HEADER and len(v.entries) > 1 and not settings.tax_on_gl:
        return sum(_split_amounts(v, settings)[1]) / 100
    return v.nrta / 100


def _item_codes(v: _Voucher, settings: JdeSettings, stams: list[int]) -> list[str]:
    """Each pay item's explanation code (a pay item a G/L line): its line's own (``_line_codes``), an exempt line's
    the exempt code only when no tax is put on it (``stams``: each pay item's tax)."""
    from .exports import entry_lines

    exempt = settings.exempt_code.strip().upper()
    behind = entry_lines(v.entries, v.final.get("line_items") or [])
    codes = _line_codes(v, v.final, behind, exempt)
    return [c if c != exempt or not s else v.tax_code for c, s in zip(codes, stams, strict=True)]


def _sums(rows: list[dict[str, Any]], foreign: bool) -> tuple[Decimal, ...]:
    """(gross, taxable, non-taxable, tax) of pay items ``rows`` added up, each as its file holds it (J-08)."""
    gross_col = "VLACR" if foreign else "VLAG"
    parts = ("VLCTXA", "VLCTXN", "VLCTAM") if foreign else ("VLATXA", "VLATXN", "VLSTAM")
    out = [Decimal(0)] * 4
    for row in rows:
        each = [Decimal(str(row.get(p) or 0)) for p in parts]
        gross = Decimal(str(row[gross_col])) if row.get(gross_col) not in ("", None) else sum(each, Decimal(0))
        out = [a + b for a, b in zip(out, (gross, *each), strict=True)]
    return tuple(out)


def _line_pay_items(v: _Voucher, settings: JdeSettings) -> tuple[list[int], list[int], list[int], list[int],
                                                                  list[int], list[dict[str, Any]], bool]:  # fmt: skip
    """A voucher sent as a pay item a G/L line: (each pay item's gross, tax amount, taxable amount, PST JD Edwards
    accrues, tax kept in the expense, the G/L lines) and whether they are sound. Each pay item gets its share of each
    recoverable tax, split over the lines that carry that tax (an exempt line gets none). Its tax is that share plus
    the non-recoverable tax of the pay item already in its line (code C's PST, charged on some lines only); a tax the
    Tax setup keeps in the expense under code V, or one that is no Canadian tax (a US sales tax, a city's lodging
    tax), is not the pay item's (D-210, B-3263): it stays in the line's non-taxable amount. Its taxable amount is its
    own line's (``_taxable_shares``, B-3274), and the tax whose taxable amount that is goes by it (B-3284). Sound:
    each pay item's taxable, non-taxable and tax amounts as sent are of one sign, and the kept tax could be told line
    by line; else held (``split_held``)."""
    unit = 10 ** (2 - v.decimals)
    taxes = _entry_taxes(v.entries, v.final.get("line_items") or [])
    net = [_units(e.get("net_amount")) if e.get("kind") == "expense" else 0 for e in v.entries]
    weights = net if any(net) else [e["cents"] for e in v.entries]

    def carrying(tax_type: str) -> list[int]:
        w = [n if tax_type in t else 0 for n, t in zip(net, taxes, strict=True)]
        # (no line marked with it: by net amount; a line of a stay with its own taxes in this tax's base, B-3245)
        return [a + b for a, b in zip(w if any(w) else weights, _in_stay_base(v, tax_type), strict=True)]

    shares = [0] * len(v.entries)
    bases = _taxable_by_tax(v)
    widest = max(bases, key=lambda tax_type: abs(bases[tax_type]), default=None)
    on_widest = [0] * len(v.entries)  # (the shares of the recoverable tax whose taxable amount is VLATXA)
    for t in v.charged:
        if t["tax_type"] in v.recoverable_types:
            part = _split(_units(t.get("tax_amount"), v.decimals), carrying(t["tax_type"]), unit)
            shares = [a + b for a, b in zip(shares, part, strict=True)]
            if t["tax_type"] == widest:
                on_widest = [a + b for a, b in zip(on_widest, part, strict=True)]
    base = carrying(widest) if widest else weights  # the tax whose taxable amount is VLATXA
    # Half the tax on a meals line is in its expense amount (D-90): not E1's to post, so neither in its share of the
    # recoverable tax nor in its tax.
    meals = [_units(e.get("meals_tax"), v.decimals) if v.meals else 0 for e in v.entries]
    shares = [s - m for s, m in zip(shares, meals, strict=True)]
    own = _claimed_shares(v) if v.meals else None
    if own is not None:  # the distribution's own shares, not split again with other cents (B-867)
        shares = own
    # The PST E1 accrues (code B on an area that holds it): each line's share in its tax amount, not its gross.
    accrued = [int(e.get("accrued") or 0) for e in v.entries]
    # (on the meals' tax area, a line's tax amount is all its tax: D-372; can't be told: held, ``split_held``)
    kept = _kept_on_item(v, meals)
    stams = [s + k + u + (v.nrta and m)
             for s, k, m, u in zip(shares, kept or [0] * len(v.entries), meals, accrued, strict=True)]  # fmt: skip
    stams[max(range(len(base)), key=lambda i: abs(base[i]))] += v.stam - sum(stams)
    grosses, meals, entries = _pay_items_kept(v, shares, accrued, meals, stams)
    # A pay item sends a taxable amount only with a tax on it (or under the use tax code), as one pay item does
    # (``voucher_rows``' ``amounts``).
    use = settings.use_tax_code.strip().upper() if us_keyed(v.final, settings) else None
    taxed = v.tax_code not in ("E", "", settings.exempt_code.strip().upper())
    sends = [c == use or (taxed and bool(s)) for c, s in zip(_item_codes(v, settings, stams), stams, strict=True)]
    total = v.atxa if (v.tax_code == use and v.atxa) or (taxed and v.stam) else 0
    caps = [g - s + u for g, s, u in zip(grosses, stams, accrued, strict=True)]  # (the most it can hold)
    own_base = [b if on else 0 for b, on in zip(base, sends, strict=True)]
    atxas = _taxable_shares(total, own_base, caps, meals, v.decimals)
    if atxas is not None and any(on_widest) and own is None and not v.nrta and not any(meals):
        # That tax shared by the taxable amounts, as JD Edwards works it out from each (J-38, B-3284); a pay item's
        # amount without its tax, and so its non-taxable amount, stay as they are.
        moved = [a - b for a, b in zip(_split(sum(on_widest), atxas, unit), on_widest, strict=True)]
        again = [s + d for s, d in zip(stams, moved, strict=True)]
        if [bool(s) for s in again] == [bool(s) for s in stams]:
            stams, grosses = again, [g + d for g, d in zip(grosses, moved, strict=True)]
    sent = [(a, g - a - s + u, s) if on else (0, g, 0)
            for a, g, s, u, on in zip(atxas or own_base, grosses, stams, accrued, sends, strict=True)]  # fmt: skip
    fits = kept is not None and atxas is not None and all(min(t) >= 0 or max(t) <= 0 for t in sent)
    return grosses, stams, atxas or _split(v.atxa, base, unit), accrued, meals, entries, fits


def _taxable_shares(total: int, base: list[int], caps: list[int], meals: list[int],
                    decimals: int) -> list[int] | None:  # fmt: skip
    """Each pay item's taxable amount, ``total`` cents in all (B-3274): its own line's base (``base``: the line's
    amount and its part of a stay's taxes inside the tax's base; none on a line that sends no taxable amount), and
    what the lines' bases don't account for (a tax billed as a line inside the GST's base, a tax kept in the expense
    the GST was charged on too, a cent of rounding) on the lines with room for it: never past a line's amount
    without its tax (``caps``, so no non-taxable amount below zero) nor across zero, first off the half of a meal's
    tax kept in the expense (``meals``: no tax's base). None when the lines can't hold it so."""
    unit = 10 ** (2 - decimals)
    x = [_units(Decimal(b) / 100, decimals) for b in base]  # (in the currency's units)
    lows = [min(0, c) if b else 0 for b, c in zip(base, caps, strict=True)]
    highs = [max(0, c) if b else 0 for b, c in zip(base, caps, strict=True)]
    x = [min(max(a, lo), hi) for a, lo, hi in zip(x, lows, highs, strict=True)]
    for avoid in (meals, None):
        for _ in range(2 * len(x) + 2):
            gap = total - sum(x)
            if not gap:
                return x
            room = [hi - a if gap > 0 else a - lo for a, lo, hi in zip(x, lows, highs, strict=True)]
            if avoid is not None and (gap > 0) == (total > 0):
                room = [max(0, r - abs(m)) for r, m in zip(room, avoid, strict=True)]
            if not any(room):
                break
            part = _split(abs(gap), room, unit)
            x = [a + (min(p, r) if gap > 0 else -min(p, r)) for a, p, r in zip(x, part, room, strict=True)]
    return x if sum(x) == total else None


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


def _kept_on_item(v: _Voucher, meals: list[int]) -> list[int] | None:
    """Each distribution line's part of the non-recoverable tax that is the pay item's (code C's PST, the area's sales
    tax), in cents: the line's non-recoverable tax less its meals half (``meals``) and less its share of a tax not on
    the pay item (one that is no Canadian tax: on the lines as the GL distribution spreads it, ``tax.tax_shares``, or
    on a G/L line of its own). Nothing under a code whose pay item holds no such tax (V, B, E); None when the two
    can't be told apart (held from the batch files: ``split_held``)."""
    from ..coding.tax import invoice_tips, stay_parts, tax_shares
    from ..core.schema import InvoiceCoding
    from .exports import entry_lines

    on_item = {t["tax_type"] for t in v.charged} - v.expensed
    own = sum(_units(t.get("tax_amount"), v.decimals) for t in v.charged
              if t["tax_type"] in on_item - v.recoverable_types)  # fmt: skip
    if not own:
        return [0] * len(v.entries)
    room = [_units(e.get("non_recoverable_tax"), v.decimals) - m for e, m in zip(v.entries, meals, strict=True)]
    apart = {_entry_tax(e) for e in v.entries if e.get("kind") == "tax"} - on_item  # (on G/L lines of their own)
    kept = [0 if e.get("kind") == "tax" and _entry_tax(e) in apart else r for e, r in zip(v.entries, room, strict=True)]
    outside = [t for t in v.final.get("tax_lines") or [] if isinstance(t, dict) and _units(t.get("tax_amount"))
               and t.get("tax_type") not in on_item | apart]  # fmt: skip
    if outside:
        try:
            coding = InvoiceCoding.model_validate({k: x for k, x in v.final.items() if k != "gl_distribution"})
        except ValueError:
            return None
        items = v.final.get("line_items") or []
        if len(coding.line_items) != len(items):
            return None
        tips = invoice_tips(coding, {str(e.get("gl_code") or "").strip() for e in v.entries if e.get("meals_tax")})
        per_line = [0] * len(items)
        for tl in coding.tax_lines:
            if _units(tl.tax_amount) and tl.tax_type not in on_item | apart:
                stay = stay_parts(coding, tl, v.decimals, tips)
                for idx, share in tax_shares(coding.line_items, tl, v.decimals, coding.tax_lines, tips, stay):
                    per_line[idx] += _units(share, v.decimals)
        position = {id(li): i for i, li in enumerate(items)}
        behind = [position.get(id(li)) if li is not None else None for li in entry_lines(v.entries, items)]
        kept = [k - (per_line[i] if i is not None else 0) for k, i in zip(kept, behind, strict=True)]
    # (each between none and its line's room, by that line's sign: a discount line's is negative, B-3269)
    if sum(kept) != own or any(not min(0, r) <= k <= max(0, r) for k, r in zip(kept, room, strict=True)):
        return None
    return kept


def split_held(v: _Voucher, settings: JdeSettings) -> str:
    """Why a voucher sent as a pay item a G/L line (Settings → JD Edwards E1, ``MATCH_HEADER``) is held from the batch
    files and the API ("" for any other): the non-recoverable tax of its pay item (code C's PST) and a tax kept in the
    expense that is not (one that is no Canadian tax) can't be told apart line by line, so a pay item's tax amount
    would not be its own line's (B-3263); or the taxable amount can't be shared over the pay items without one of
    them sending an amount of the wrong sign (``_line_pay_items``, B-3274); or, whatever the cause, its pay items'
    gross, taxable, non-taxable or tax amounts don't add up to what it sends as one pay item (B-3294). The keying
    sheet keys it as one pay item."""
    if (settings.line_numbering != MATCH_HEADER or len(v.entries) < 2 or settings.tax_on_gl or v.po_matched
            or settings.amount_mode in (AMOUNT_GROSS, AMOUNT_GL)):  # fmt: skip
        return ""
    meals = [_units(e.get("meals_tax"), v.decimals) if v.meals else 0 for e in v.entries]
    if _kept_on_item(v, meals) is None:
        return ("a pay item a G/L line (Settings → JD Edwards E1): the tax kept in the expense on its lines can't be "
                "shared between the pay items' tax amounts and their non-taxable amounts line by line, so a pay item "
                "would not carry its own line's amounts: key it from the keying sheet, as one pay item")  # fmt: skip
    if not _line_pay_items(v, settings)[-1]:
        return ("a pay item a G/L line (Settings → JD Edwards E1): the taxable amount can't be shared over the pay "
                "items so that each keeps its own line's amounts, none of them below zero (or above zero on a "
                "credit): key it from the keying sheet, as one pay item")  # fmt: skip
    plain = dataclasses.replace(settings, decimals=POINT)  # (in the currency's units, to say them)
    one = _sums([_amounts(v, plain, v.gross, v.stam, v.atxa, None, v.accrued)], v.foreign)
    each = _sums(_split_amounts(v, plain)[0], v.foreign)
    if each == one:
        return ""
    names = ("gross", "taxable", "non-taxable", "tax")
    said = ", ".join(f"{name} {a:,.{v.decimals}f} against {b:,.{v.decimals}f}"
                     for name, a, b in zip(names, each, one, strict=True) if a != b)  # fmt: skip
    return (f"a pay item a G/L line (Settings → JD Edwards E1): its pay items add up to other amounts than the voucher "
            f"as one pay item ({said}), so JD Edwards would not take the voucher the keying sheet keys: key it from "
            f"the keying sheet, as one pay item")  # fmt: skip


def _claimed_shares(v: _Voucher) -> list[int] | None:
    """Each distribution line's claimable share of the recoverable taxes E1 posts, as the GL distribution has them
    (``tax.tax_shares``, half of a meals line's share: D-90), in the currency's units; None when the invoice's lines
    can't be read back or don't match the distribution lines (then the pay items split the tax themselves)."""
    from ..coding.tax import half_down, invoice_tips, is_meals, stay_parts, tax_shares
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
        stay = stay_parts(coding, tl, places, tips)  # (a stay's own taxes on its lines, B-3245)
        for idx, share in tax_shares(coding.line_items, tl, places, coding.tax_lines, tips, stay):
            meal = is_meals(coding.line_items[idx].predicted_gl_code, meals_codes)
            per_line[idx] += _units(half_down(share, places) if meal else share, v.decimals)
    shares = [per_line[i] if i is not None else 0 for i in lines]
    claimed = v.recoverable + v.nrta - v.meals if v.nrta else v.recoverable  # (the lines' halves, not the area's)
    return shares if sum(shares) == claimed else None


def _in_stay_base(v: _Voucher, tax_type: str) -> list[int]:
    """Each distribution line's part of the stay's own taxes ``tax_type`` is charged on too (``tax.stay_parts``:
    Vancouver's PST and MRDTs, a lodging tax; B-3245), in cents: with its net amount, what that tax and its taxable
    amount are split over the pay items by. Nothing on any other invoice."""
    from ..coding.tax import invoice_tips, stay_parts
    from ..core.schema import InvoiceCoding
    from .exports import entry_lines

    none = [0] * len(v.entries)
    if tax_type not in ("GST", "HST", "QST"):
        return none
    try:
        coding = InvoiceCoding.model_validate({k: x for k, x in v.final.items() if k != "gl_distribution"})
    except ValueError:
        return none
    meals_codes = {str(e.get("gl_code") or "").strip() for e in v.entries if e.get("meals_tax")}
    tips = invoice_tips(coding, meals_codes)
    parts: dict[int, float] = {}
    for tl in coding.tax_lines:
        if tl.tax_type == tax_type:
            for i, part in (stay_parts(coding, tl, v.decimals, tips) or {}).items():
                parts[i] = parts.get(i, 0.0) + part
    if not parts:
        return none
    items = v.final.get("line_items") or []
    position = {id(li): i for i, li in enumerate(items)}
    return [_units(parts.get(position[id(li)], 0.0)) if li is not None and id(li) in position else 0
            for li in entry_lines(v.entries, items)]  # fmt: skip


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
