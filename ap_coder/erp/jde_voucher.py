"""One JD Edwards E1 voucher, worked out once from an invoice (``_prepare``): its amounts in cents, its tax area and
explanation code, its payment terms code and due date (``terms_code``, ``sent_due``), its G/L distribution lines with
their accounts, and why it can't go (its problems, each with a check code). The Z-files, the keying sheet, the review
screen, the checks over a batch and the dry run all read this one voucher (``_vouchers``: each invoice's, prepared
once). How the distribution balances under each tax explanation code: ``jde.py``'s first lines.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterable
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from types import SimpleNamespace
from typing import Any

from ..coding.line_tax import exempt_of, legacy_basis
from ..coding.tax import CANADIAN_TAX_TYPES, OUTSIDE_CANADA, PLACE_OF_SUPPLY, PROVINCES
from ..coding.terms import terms_key
from ..core.chart import BU_MOST, OBJECT_MOST, SUBSIDIARY_MOST
from ..core.schema import COMPANY_TAX, PROGRESS_BILLING
from .jde_accounts import VendorLookup, account_for, ani, resolve_an8
from .jde_formats import E1_YEARS, NO_DECIMAL_CURRENCIES, _date, _negative, _norm, _split, _units
from .jde_settings import (
    AMOUNT_GROSS,
    HST_PROVINCES,
    PST_PROVINCES,
    US_TAX_KEYED,
    JdeSettings,
    TaxArea,
    company_of,
    domestic_of,
    for_voucher,
    gl_date_of,
    is_group_supplier,
    period_problem,
)
from .jde_tax_areas import ORDER, AreaTaxes, Period, _federal, area_taxes, misfit, periods

# The two reasons an invoice is held back for its supplier number: the Exports page links them to Settings → JD
# Edwards E1 → Supplier address numbers (``an8_problem``).
NO_AN8 = "no JDE supplier number (AN8)"
# What to do about it, in the words of the pages that do it (B-2602)
NO_AN8_FIX = (
    "pick the vendor from the vendor list, or add its number in Settings → JD Edwards E1 → Supplier address numbers"
)
BAD_AN8 = "is not a JDE address number"
# An invoice approved while AP Coder knew one company, JD Edwards' companies loaded since (D-267): its voucher would go
# under Settings' company, whichever company it is (B-2698).
NO_COMPANY = ("approved before its company was decided (JD Edwards' companies were loaded since): reopen it to pick "
              "its company")  # fmt: skip

EXEMPT_STATUSES = ("exempt", "zero_rated")  # a line's tax_status that E1 takes as exempt (D-64)

# Which taxes E1 itself posts (so they are NOT in the distribution), by tax explanation code.
RECOVERABLE_BY_CODE: dict[str, frozenset[str]] = {
    "V": frozenset({"GST", "HST", "QST", "PST"}),
    "C": frozenset({"GST", "HST"}),
    "B": frozenset({"GST", "HST"}),
    "U": frozenset(),  # a PST self-assessed (use tax): nothing charged, E1 accrues it (J-35)
    "S": frozenset(),  # a sales tax: in the expense (a US company's, D-312)
    "E": frozenset(),
    "": frozenset(),
}
# The codes a province's row of the tax map may hold (Settings → JD Edwards E1 → tax areas): U is taken only through
# the PST use tax areas (``JdeSettings.pst_use_tax_areas``), with nothing charged.
MAP_CODES = frozenset({"V", "C", "B", "E", ""})

# Where a voucher's terms code comes from (``terms_code``); a credit memo is sent without one (B-896).
TERMS_TABLE, TERMS_DEFAULT, TERMS_CREDIT, TERMS_GROUP = "table", "default", "credit", "group"
PTC_WIDTH = 3  # VLPTC


@dataclass
class _Voucher:
    inv_id: int
    final: dict[str, Any]
    problems: list[str]
    codes: list[tuple[str, int | None]] = field(default_factory=list)  # each problem's check code and invoice line
    currency: str = "CAD"
    foreign: bool = False
    decimals: int = 2
    province: str = ""
    tax_area: str = ""
    tax_code: str = ""
    gross: int = 0  # cents
    stam: int = 0
    atxa: int = 0
    recoverable: int = 0
    charged: list[dict[str, Any]] = field(default_factory=list)  # Canadian tax lines with an amount
    recoverable_types: frozenset[str] = frozenset()
    # The taxes the code would have E1 post that the Tax setup keeps in the expense (D-210): not on the pay item.
    expensed: frozenset[str] = frozenset()
    entries: list[dict[str, Any]] = field(default_factory=list)  # distribution lines (cents in "cents")
    po_matched: bool = False
    # The GST/HST/QST on meals not claimable (D-90): in the expense lines, so E1 must not post it as recoverable.
    meals: int = 0
    # On the meals' tax area (``_meals_area``, D-372): the tax amount is all the tax, and this, the meals' half, is
    # what JD Edwards keeps in the expense from the area's VAT Expense line (VLNRTA, J-37). 0: not on it.
    nrta: int = 0
    # The PST JD Edwards accrues itself (use tax: code B on an area that holds the PST, J-33): in the tax amount and the
    # G/L lines (each expense entry's "accrued" share), not in the gross. 0: none.
    accrued: int = 0
    # The tax on the pay item at a rate no tax area has on the day (``_check_area_rate``): said, not held. "": none.
    rate_said: str = ""
    # The tax holds that tell the person to key the voucher by hand (a rate before a change, T-01; a tax area that
    # doesn't fit the pay item's taxes, B-3129): approved anyway with a reason as a holdback is, still never batched.
    by_hand: list[str] = field(default_factory=list)
    gl_moved: dt.date | None = None  # a G/L date in a closed period, moved to ``gl_day`` (D-182)
    gl_day: dt.date | None = None

    def add(self, problem: str, code: str = "JDE_VOUCHER", line: int | None = None) -> None:
        """A problem that holds the voucher back, with its check code and the invoice line it is on."""
        self.problems.append(problem)
        self.codes.append((code, line))


def _place_of_supply(final: dict[str, Any]) -> str:
    for key in ("ship_to_province", PLACE_OF_SUPPLY, "supplier_province"):  # printed, worked out, the vendor's
        prov = _norm(final.get(key))
        if prov in PROVINCES:
            return prov
    if OUTSIDE_CANADA in (_norm(final.get("ship_to_province")), _norm(final.get("supplier_province"))):
        return OUTSIDE_CANADA
    return ""


def _distribution(final: dict[str, Any]) -> list[dict[str, Any]]:
    # Not stored (an old invoice): rebuilt with the default tax treatments (``exports.distribution``); recoverable
    # taxes are dropped from the F0911Z1 lines anyway, so their GL accounts do not matter here.
    from .exports import distribution

    return distribution(final)


def meals_accounts(final: dict[str, Any]) -> frozenset[str]:
    """The accounts the invoice's G/L distribution kept half a meal's tax on (D-90): its meals accounts as the posting
    had them, so a voucher takes the tips the posting left out (D-310)."""
    return frozenset(str(e.get("gl_code") or "").strip() for e in _distribution(final) if e.get("meals_tax"))


def _is_recoverable_entry(e: dict[str, Any]) -> bool:
    return e.get("kind") == "tax" and abs(float(e.get("non_recoverable_tax") or 0)) < 0.005


def _entry_tax(e: dict[str, Any]) -> str:
    """The tax of a tax distribution line ("HST"), from its description ("HST ON 13% (recoverable)")."""
    words = str(e.get("description") or "").split()
    return words[0].upper() if words else ""


def _recovered_types(dist: list[dict[str, Any]], final: dict[str, Any]) -> set[str]:
    """The taxes the G/L distribution recovers, as the Tax setup said when the invoice was coded: each has its own
    recoverable tax line, or, all of it on a meal with nothing left to claim (a cent), is kept on the meals lines."""
    found = {_entry_tax(e) for e in dist if _is_recoverable_entry(e)}
    tax_lines = final.get("tax_lines") or []
    for e in dist:
        for position in e.get("meals_tax_lines") or {}:
            if str(position).isdigit() and int(position) < len(tax_lines):
                found.add(str(tax_lines[int(position)].get("tax_type") or ""))
    return found


def sent_due(final: dict[str, Any], invoice: dict[str, Any] | None = None) -> dt.date | None:
    """The due date a voucher sends (VLDDJ, B-924): printed on the invoice, or worked out from the terms printed; None
    when there are none (or none understood), so E1 works it out from the supplier's own terms instead of being told
    AP Coder's default days to pay. A credit memo: its invoice date, as E1 needs one."""
    from ..coding.terms import payment

    invoice_date = _date(final.get("invoice_date"))
    if _negative(final.get("grand_total")):
        return invoice_date
    printed = _date(final.get("due_date"))
    if printed is not None:
        return printed
    if payment(final).source != "terms":  # no terms printed, or not understood: the due date would be a guess
        return None
    return _date((invoice or {}).get("due_date")) or payment(final).due


def terms_code(final: dict[str, Any], settings: JdeSettings, an8: str = "") -> tuple[str, str, str]:
    """(VLPTC, the meaning of the printed terms, where the code comes from) of a voucher (D-91) for supplier ``an8``:
    a company of the group's, Settings' intercompany terms code (``TERMS_GROUP``); else the code of the printed terms'
    meaning in the table ("30 days" and "N30" are "Net 30"), else the default code, else blank (E1 takes the
    supplier's own terms). A credit memo: blank, as its due date is not sent: a code can carry a discount (2/10 Net
    30) that E1 would work out on the credit (B-896; to confirm with the JDE team, D-91)."""
    key = terms_key(str(final.get("payment_terms") or ""))
    if _negative(final.get("grand_total")):
        return "", key, TERMS_CREDIT
    if settings.intercompany_terms_code and is_group_supplier(settings, an8):
        return settings.intercompany_terms_code, key, TERMS_GROUP
    code = settings.terms_codes.get(key, "").strip() if key else ""
    if code:
        return code, key, TERMS_TABLE
    default = settings.payment_terms_code.strip()
    return (default, key, TERMS_DEFAULT) if default else ("", key, "")


def terms_unmapped(final: dict[str, Any], settings: JdeSettings, an8: str = "") -> str:
    """The meaning of the printed terms when the terms table is in use and has no code for them, nor a default: ""
    otherwise (no table: E1 takes the supplier's own terms, as before D-91; terms not understood: TERMS_NOT_FOUND)."""
    code, key, source = terms_code(final, settings, an8)
    return key if settings.terms_codes and key and not code and source != TERMS_CREDIT else ""


def an8_problem(reason: str) -> bool:
    """Whether a reason ``validate`` gives is about the supplier's address number (set in Settings → JD Edwards E1)."""
    return reason.startswith(NO_AN8) or BAD_AN8 in reason


def us_keyed(final: dict[str, Any], settings: JdeSettings) -> bool:
    """Whether a US company's voucher (its company not checked for Canadian tax, ``schema.COMPANY_TAX``) has its tax
    keyed as Settings → JD Edwards E1's US sales and use tax has it for its company (D-312): the sales tax charged as
    the voucher's tax, or none charged and use tax due. Never with the tax coded to G/L accounts (JD Edwards works out
    none), nor on a PO-matched voucher (its tax stays as charged on a G/L line of its own): keyed as before."""
    return (isinstance(final.get(COMPANY_TAX), dict) and for_voucher(final, settings).us_tax == US_TAX_KEYED
            and not settings.tax_on_gl
            and not (settings.po_matched and str(final.get("po_number") or "").strip()))  # fmt: skip


def _taxes_charged(final: dict[str, Any]) -> list[dict[str, Any]]:
    """Every tax line the invoice charges, with an amount (a US company's: its sales tax, of type OTHER)."""
    return [t for t in final.get("tax_lines") or [] if isinstance(t, dict) and t.get("tax_type")
            and abs(float(t.get("tax_amount") or 0)) > 0.004]  # fmt: skip


def use_tax(final: dict[str, Any], settings: JdeSettings, decimals: int = 2) -> tuple[float | None, int]:
    """(the rate Settings → JD Edwards E1 gives the voucher's tax area for the use tax, a percent: None when it gives
    none; the use tax at that rate on the whole amount, in the currency's units) of a US company's voucher (D-312)."""
    area = str((final.get(COMPANY_TAX) or {}).get("tax_area") or "").strip().upper()
    rate = for_voucher(final, settings).use_tax_rates.get(area) if area else None
    if rate is None:
        return None, 0
    gross = Decimal(_units(final.get("grand_total"), decimals))
    return rate, int((gross * Decimal(str(rate)) / 100).quantize(Decimal(1), ROUND_HALF_UP))


def _tax_area_code(final: dict[str, Any], settings: JdeSettings) -> tuple[list[dict[str, Any]], str, str, str]:
    """The Canadian tax lines charged, the province of supply, and the JDE tax area and explanation code for it. A
    company not checked for Canadian tax (a US one, D-267): the tax area its PO line or its supplier gives
    (``schema.COMPANY_TAX``) and the exempt code, none charged (E1 works out no tax: the tax stays as charged); its tax
    keyed (``us_keyed``, D-312): the tax charged with the sales tax code, or none and the use tax code."""
    other = final.get(COMPANY_TAX)
    if isinstance(other, dict):
        area = str(other.get("tax_area") or "").strip()
        if us_keyed(final, settings):
            charged = _taxes_charged(final)
            code = settings.sales_tax_code if charged else settings.use_tax_code
            return charged, "", area, code.strip().upper()
        return [], "", area, settings.exempt_code.strip().upper()
    charged = [
        t for t in final.get("tax_lines") or []
        if t.get("tax_type") in CANADIAN_TAX_TYPES and abs(float(t.get("tax_amount") or 0)) > 0.004
    ]  # fmt: skip
    types = {t["tax_type"] for t in charged}
    province = _place_of_supply(final)
    if settings.tax_on_gl:  # the tax is on its own G/L lines: no tax area, nothing for E1 to work out (D-93)
        return charged, province, "", settings.gl_tax_code
    row = settings.tax_map.get(province) or TaxArea("", "")
    area, code = row.tax_area.strip(), row.code.strip().upper()
    if charged and province in ("", OUTSIDE_CANADA):
        pass
    elif not charged and province != OUTSIDE_CANADA:
        code = settings.exempt_code.strip().upper()  # nothing charged: exempt (keeps the area)
        use_area = settings.pst_use_tax_areas.get(province, "")
        # The PST owed and not charged, accrued by E1 with code U on the province's use tax area (J-35); not on a
        # PO-matched voucher (keyed as before); lines all exempt from it owe none; a mix is held (``PST_MIX_USE``).
        po_matched = settings.po_matched and str(final.get("po_number") or "").strip()
        if use_area and not po_matched and pst_owed(final) != NONE_OWED:
            area, code = use_area, settings.use_tax_code.strip().upper()
    elif province in PST_PROVINCES and types & {"GST", "HST"} and "PST" not in types:
        # PST to self-assess: E1 accrues it (B) on the whole voucher, so only when every line owes it; on lines all
        # exempt from it there is none, and E1 handles no tax (the GST goes on its own G/L line, B-922): on an area
        # that holds the PST, where E1 would split the GST between the two (J-39). One that holds none has nothing
        # to split: the map's code V or C, the GST on the pay item (B-3128). A mix is held back (``PST_MIX``).
        # With a GST-only tax area set, the GST alone goes there with code V instead (D-368).
        owes = pst_owed(final)
        if owes != NONE_OWED:
            code = settings.self_assessed_code.strip().upper()
        elif settings.gst_only_area and _holds_pst(province, area, settings):
            area, code = settings.gst_only_area, "V"
        elif code not in ("V", "C") or _holds_pst(province, area, settings):
            code = settings.exempt_code.strip().upper()
    elif province in HST_PROVINCES and types == {"GST"} and settings.gst_only_area and code in ("V", "C"):
        # The GST alone on a supply where the HST is charged: keyed on the GST-only tax area, so JD Edwards takes the
        # GST as charged; the sheet still says the tax is not the province's (B-2345, D-368).
        area, code = settings.gst_only_area, "V"
    return charged, province, area, code


ALL_OWED, NONE_OWED, SOME_OWED = "all", "none", "some"


def pst_owed(final: dict[str, Any]) -> str:
    """Whether the PST not charged is owed on every line of the invoice (ALL_OWED), on none (NONE_OWED: each exempt,
    zero-rated or out of scope) or on some only (SOME_OWED). Lines with no amount, and tips, don't count."""
    from ..coding.line_tax import NOT_DUE, tax_state
    from ..coding.tax import tip_lines

    lines = [li for li in final.get("line_items") or [] if isinstance(li, dict)]
    tips = tip_lines([SimpleNamespace(**li) for li in lines], str(final.get("vendor_name") or ""),
                     meals_accounts(final), float(final.get("tax_total") or 0),
                     [SimpleNamespace(**t) for t in final.get("tax_lines") or [] if isinstance(t, dict)])  # fmt: skip
    items = [li for i, li in enumerate(lines) if abs(_units(li.get("amount"))) and i not in tips] or [
        li for li in lines if abs(_units(li.get("amount")))
    ]
    if not items:
        return ALL_OWED
    basis = legacy_basis(items, final.get("tax_lines") or [])
    exempt = [tax_state(li, "PST", basis) == NOT_DUE for li in items]
    return NONE_OWED if all(exempt) else SOME_OWED if any(exempt) else ALL_OWED


def accrues_use_tax(final: dict[str, Any], settings: JdeSettings) -> bool:
    """True when this invoice goes to JD Edwards with the self-assessed code (B) on a tax area that holds the PST, or
    with the use tax code (U) on its province's PST use tax area: E1 accrues the PST (use tax) itself, so the
    Self-assessment report must not have it booked again (B-716, B-722). Code B on an area that does not hold it
    accrues nothing: the report lists it (``self_assessed_pst``, B-2343)."""
    return _code_b(final, settings) is True or _pst_use(final, settings)


def _pst_use(final: dict[str, Any], settings: JdeSettings) -> bool:
    """Whether a Canadian voucher goes with the use tax code on its province's PST use tax area (D-362)."""
    if settings.tax_on_gl or isinstance(final.get(COMPANY_TAX), dict) or not settings.pst_use_tax_areas:
        return False
    charged, province, area, code = _tax_area_code(final, settings)
    return (not charged and bool(area) and area == settings.pst_use_tax_areas.get(province)
            and code == settings.use_tax_code.strip().upper())  # fmt: skip


def self_assessed_pst(final: dict[str, Any], settings: JdeSettings) -> bool:
    """True when this invoice goes with the self-assessed code (B) on a tax area that holds no PST (the prototype's
    GST-only area, D-210): JD Edwards accrues none, the PST is AP's to self-assess (B-2343)."""
    return _code_b(final, settings) is False


def _code_b(final: dict[str, Any], settings: JdeSettings) -> bool | None:
    """With the self-assessed code (B), whether its tax area holds the PST; None: not code B."""
    if settings.tax_on_gl:  # no code B: the Self-assessment report has the PST (D-93)
        return None
    _charged, province, area, code = _tax_area_code(final, settings)
    if not code or code != settings.self_assessed_code.strip().upper():
        return None
    return _holds_pst(province, area, settings)


def _holds_pst(province: str, area: str, settings: JdeSettings) -> bool:
    """Whether a PST province's tax area holds its PST: an area that province's supplies alone go to. One shared with
    other provinces (the prototype's GST-only area for AB, BC, MB, SK...) holds only the tax they have in common, the
    GST: their PSTs differ, Alberta has none (D-227). The GST-only tax area set in Settings holds none (D-368)."""
    if area and area == settings.gst_only_area:
        return False
    return bool(area) and all(row.tax_area.strip() != area for p, row in settings.tax_map.items() if p != province)


PO_WIDTH = 8  # VLPO


def po_not_sent(final: dict[str, Any], settings: JdeSettings) -> bool:
    """Whether the PO number is left out of the voucher's PO reference because VLPO can't hold it (D-87): longer than
    8 characters, sent as a reference only (not a PO-matched voucher, where it holds the voucher back)."""
    po = str(final.get("po_number") or "").strip()
    return len(po) > PO_WIDTH and settings.send_po_reference and not settings.po_matched


# Why a voucher with meals on it is held back (D-90): E1 would claim the full ITC on them while AP Coder expenses half
# of it, so the GL and the ITC report would disagree.
MEALS_GROSS = (
    "meals and entertainment: with the gross amount only, JD Edwards works out the tax itself and would claim all of "
    "it, not half: switch to sending tax amounts in Settings → JD Edwards E1 (Amounts)"
)
MEALS_PO = (
    "meals and entertainment on a PO-matched voucher: JD Edwards distributes it from the receipts and would claim all "
    "the tax on the meals, not half: send it without the PO match, or post the half by hand in JD Edwards"
)
# With the tax coded to G/L accounts (D-93), a PO-matched voucher has no G/L lines of ours to put the tax on.
GL_PO = (
    "tax on a PO-matched voucher: JD Edwards distributes it from the receipts, and with the tax coded to G/L accounts "
    "it posts no tax of its own, so the tax would go nowhere: send it without the PO match"
)
# A billing that holds part of its total back (D-273, D-274), on a voucher of its own: none of JD Edwards' standard
# voucher's amounts retains a holdback, so its gross would pay the supplier the holdback too (B-2945, D-323).
HOLDBACK = "HOLDBACK_BY_HAND"
# How near the invoice date a rate change is for a tax at the rate before (or after) it to be the change's
# transition (``_near_change``, T-01, B-3139), in days.
TRANSITION_DAYS = 366
# Code B accrues the PST on the whole voucher (B-922).
PST_MIX = (
    "PST is owed on some lines and not on others (exempt): with code B JD Edwards would accrue PST on every line. "
    "Check the lines' tax codes, or send it with the tax coded to G/L accounts and book the PST from the "
    "Self-assessment report"
)
PST_MIX_USE = (
    "PST is owed on some lines and not on others (exempt): with code U JD Edwards would accrue PST on every line. "
    "Check the lines' tax codes, or key it by hand with the PST on the lines that owe it and book the rest from the "
    "Self-assessment report"
)


def _area_types(province: str, code: str, on: dt.date | None) -> list[str]:
    """The taxes E1 works out of a gross amount for a tax area (gross mode): the province's VAT (HST; else GST, and QST
    in Quebec) and, with code C, its PST; code B accrues the PST on top (not in the gross); E or blank: none."""
    if code not in ("V", "C", "B") or province not in PROVINCES:
        return []
    rates = _rates()
    levied = [t for t in ("HST", "GST", "QST", "PST") if rates.rate_for(t, province, on) is not None]
    if "HST" in levied:
        return ["HST"]
    return [t for t in levied if t != "PST" or code in ("V", "C")]


_RATES: dict[str, Any] = {}


def _rates() -> Any:
    """The tax rate table (``data/canada_tax_rates.csv``, or the data folder's), read once per file change."""
    from ..coding.tax import TaxRateTable, rates_path

    path = rates_path()
    try:
        stamp = f"{path}:{path.stat().st_mtime_ns}"
    except OSError:
        stamp = str(path)
    if _RATES.get("stamp") != stamp:
        _RATES.update(stamp=stamp, table=TaxRateTable.load(path))
    return _RATES["table"]


def _gross_problems(v: _Voucher, final: dict[str, Any]) -> list[str]:
    """Why a voucher sent with the gross amount only would have E1 work out another tax than the invoice charges
    (B-921): a line exempt or zero-rated (E1 taxes the whole gross), or the tax charged not the area's rate on the
    gross."""
    on = _date(final.get("invoice_date"))
    types = _area_types(v.province, v.tax_code, on)
    if not types:
        return []
    if v.expensed:  # E1 would work the recovered tax out of an amount that holds the other (D-210)
        left = sorted(v.expensed)
        return [
            f"the {' and '.join(left)} {'is' if len(left) == 1 else 'are'} left in the expense (GL accounts & tax): "
            "with the gross amount only JD Edwards works the tax out of the whole amount, that tax included. Code "
            "the tax to G/L accounts or send tax amounts (Amounts): set it in Settings → JD Edwards E1, or ask "
            "whoever sets up AP Coder"
        ]
    items = final.get("line_items") or []
    basis = legacy_basis(items, final.get("tax_lines") or [])
    kinds = sorted({t["tax_type"] for t in v.charged})
    for li in items:
        if not isinstance(li, dict) or not abs(_units(li.get("amount"))) or li.get("taxes_applied"):
            continue
        if li.get("tax_status") in EXEMPT_STATUSES or (
            kinds and not li.get("tax_status") and set(kinds) <= set(exempt_of(li, basis))
        ):
            return [
                f"line {li.get('line_number') or '?'} carries no tax (exempt or zero-rated): with the gross amount "
                "only JD Edwards would tax it too. Code the tax to G/L accounts or send tax amounts (Amounts): set "
                "it in Settings → JD Edwards E1, or ask whoever sets up AP Coder"
            ]
    rates = _rates()
    rate = Decimal(str(round(sum(rates.rate_for(t, v.province, on) or 0.0 for t in types), 6)))
    charged = sum(_units(t.get("tax_amount"), v.decimals) for t in v.charged)
    works_out = int((Decimal(v.gross) * rate / (1 + rate)).quantize(Decimal(1), ROUND_HALF_UP))
    if abs(works_out - charged) <= 10 ** (2 - v.decimals) * (len(v.charged) + 1):  # a cent a tax line, rounding
        return []
    return [
        f"with the gross amount only, JD Edwards works out {float(rate) * 100:.4g}% tax for "
        f"{v.tax_area or v.province} ({works_out / 100:,.2f}), but the invoice charges {charged / 100:,.2f}. Check "
        "the tax, or ask the pilot tester to code the tax to G/L accounts or send tax amounts (Settings → JD Edwards "
        "E1, Amounts)"
    ]


def _two_tax_areas(v: _Voucher, final: dict[str, Any], settings: JdeSettings) -> str:
    """Why a voucher whose recovered GST/HST is charged at more than one rate is held back ("" otherwise): its lines
    were supplied in two provinces (the GST on some and the HST on others, or the HST at 13% and at 15%), a pay item
    has one tax area, and AP Coder makes one pay item. The reason spells out the pay items to key by hand, each with
    its tax area, taxable and tax amounts, and its lines where the lines' tax codes or amounts tell (B-2152): the
    figures are ``taxmath.invoice_taxes``'s ``areas``, as the review screen's Tax check has them (B-2227).

    Told from the tax lines' types and rates alone. Not seen: two provinces of one federal rate (Alberta and British
    Columbia or Quebec: the same GST, the provincial tax on some lines only, as on an invoice with exempt lines)."""

    def rate_of(t: dict[str, Any]) -> float:
        return round(float(t.get("rate") or 0), 5)

    federal = [t for t in v.charged if t["tax_type"] in ("GST", "HST") and t["tax_type"] in v.recoverable_types]
    rated = sorted({rate_of(t) for t in federal if t["tax_type"] == "HST"} - {0}) or [0.0]
    kinds = [("GST", 0.05)] if any(t["tax_type"] == "GST" for t in federal) else []
    kinds += [("HST", rate) for rate in rated if any(t["tax_type"] == "HST" for t in federal)]
    if len(kinds) < 2:
        return ""
    on = _date(final.get("invoice_date"))
    areas = _federal_taxes(final)
    labels, items = [], []
    for n, (kind, rate) in enumerate(kinds, 1):
        # (an HST line whose rate was not read goes with the first rate; the GST has one)
        mine = [t for t in federal if t["tax_type"] == kind and (kind == "GST" or (rate_of(t) or rated[0]) == rate)]
        province = next((p for p in (_norm(t.get("province")) for t in mine) if p in PROVINCES), "")
        if not province and kind in _area_types(v.province, "V", on):
            province = v.province
        row = settings.tax_map.get(province) or TaxArea("", "")
        label = f"{kind} {rate * 100:.6g}%" if rate else kind
        theirs = [a for a in areas if a.tax_type == kind and (kind == "GST" or (round(a.rate, 5) or rated[0]) == rate)]
        numbers = sorted({x for a in theirs for x in a.line_numbers})
        taxable, tax = (sum(_units(getattr(a, key), v.decimals) for a in theirs) for key in ("taxable", "tax"))
        labels.append(label)
        items.append(
            f"Pay item {n:03d}: tax area {row.tax_area.strip() or 'the one of the province it was supplied in'}, "
            f"code {row.code.strip().upper() or 'V'}, taxable amount {taxable / 100:,.2f}, tax amount "
            f"{tax / 100:,.2f} ({label}{': ' + _lines_said([x for x in numbers if x]) if any(numbers) else ''})"
        )
    count = {2: "two", 3: "three"}.get(len(kinds), str(len(kinds)))
    return (f"{' and '.join(labels)} are {'both' if len(kinds) == 2 else 'all'} charged (lines supplied in {count} "
            f"provinces): a pay item has one tax area, so this voucher is {count} pay items, to key by hand with the "
            f"G/L lines as coded. {'. '.join(items)}")  # fmt: skip


def _federal_taxes(final: dict[str, Any]) -> tuple[Any, ...]:
    """The GST and each province's HST the invoice charges, with the lines that carry each
    (``taxmath.invoice_taxes``'s ``areas``)."""
    from ..coding.tax import TaxSetup
    from ..coding.taxmath import invoice_taxes
    from ..core.schema import InvoiceCoding

    coding = InvoiceCoding.model_validate({k: x for k, x in final.items() if k != "gl_distribution"})
    return invoice_taxes(coding, TaxSetup(_rates(), {})).areas


def _prepare(inv: dict[str, Any], settings: JdeSettings, an8: str, on: dt.date | None = None) -> _Voucher:
    """The voucher of ``inv`` for ``an8``, checked; ``on``: the batch's day (else today), its G/L date's when that
    is the export day, in the open period or not (B-2490)."""
    final = inv.get("final_output") or {}
    settings = for_voucher(final, settings)  # its company's own open period and default business unit (D-301)
    v = _Voucher(int(inv.get("id") or 0), final, [])
    add = v.add
    po = _check_header(v, final, settings, an8, on)
    charged = _check_tax_area(v, final, settings)
    on_gl = settings.tax_on_gl
    dist = _distribution(final)
    recoverable = _tax_amounts(v, final, inv, settings, charged, dist)
    _check_area_fits(v, final, settings)
    _check_area_rate(v, final, settings)
    if two := _two_tax_areas(v, final, settings):  # a pay item has one tax area: held, the two spelled out
        add(two, "JDE_TAX_AREA")

    # Meals (D-90): half the tax on a meals line is not claimable, and is in its expense line, not E1's to post.
    meals = sum(_units(e.get("meals_tax"), v.decimals) for e in dist if e.get("kind") == "expense")
    if v.recoverable_types and meals:
        v.meals = meals
        v.recoverable -= meals
        if area := _meals_area(v, final, settings, bool(po)):  # the full tax, JD Edwards keeping the half (D-372)
            # (a rate no area has: said of the area it is keyed on, at the regular area's rate)
            v.rate_said = v.rate_said.replace(f"tax area {v.tax_area} is", f"tax area {area} is", 1)
            # (JD Edwards keeps the area's share of the pay item's whole tax, not the meals lines' halves added: J-04)
            v.tax_area, v.nrta = area, area_half(v.stam)
            v.recoverable += meals - v.nrta
        else:
            v.stam -= meals
    v.po_matched = bool(settings.po_matched and po)
    if meals and v.po_matched:  # no G/L lines of ours: E1 distributes from the receipts (B-865)
        add(MEALS_PO, "JDE_MEALS_PO")
    elif meals and settings.amount_mode == AMOUNT_GROSS:  # E1 works out the tax and claims all of it (B-866)
        add(MEALS_GROSS, "JDE_MEALS_GROSS")
    if on_gl and v.po_matched and charged:  # no G/L lines of ours, and no tax E1 would post either (D-93)
        add(GL_PO, "JDE_GL_PO")
    if settings.amount_mode == AMOUNT_GROSS and charged and not meals:
        for problem in _gross_problems(v, final):  # E1 would work the tax out other than charged (B-921)
            add(problem, "JDE_GROSS_TAX")
    if v.po_matched:
        items = final.get("line_items") or []
        lines = sum(_units(li.get("amount")) for li in items)
        if not items:
            add("PO-matched voucher without invoice lines to match", "JDE_UNBALANCED")
        elif abs(lines - _units(final.get("subtotal"))) > len(items):
            add(
                f"the lines add up to {lines / 100:,.2f}, not the subtotal {float(final.get('subtotal') or 0):,.2f}",
                "SUBTOTAL_MISMATCH",
            )
        return v

    if why := _held_back(v, final):
        add(why, HOLDBACK)
    if accrues_use_tax(final, settings):  # (not on a PO-matched voucher: Voucher Match works it out on the rows)
        base, v.accrued = _accrued(v, final)
        v.stam += v.accrued
        if not charged:  # code U: the taxable amount is what the PST is owed on (J-35)
            v.atxa = base
    _check_distribution(v, final, settings, dist, recoverable)
    return v


def _accrued(v: _Voucher, final: dict[str, Any]) -> tuple[int, int]:
    """(what the PST is owed on, the PST JD Edwards accrues) on a voucher, in cents: the province's rate on the invoice
    date of what the Self-assessment report says it is owed on (``self_assessed_base``, D-64), half up, as the report
    works it out."""
    from ..coding.money import times
    from ..coding.taxreturn import self_assessed_base

    rate = _rates().rate_for("PST", v.province, _date(final.get("invoice_date")))
    base = self_assessed_base(final, final.get("line_items") or [], "PST")
    return _units(base, v.decimals), _units(times(base, rate or 0.0, v.decimals), v.decimals)


def _spread_accrued(v: _Voucher, final: dict[str, Any]) -> None:
    """The PST accrued (``v.accrued``) put on the expense lines of the invoice lines that owe it, by their net amounts,
    what is left over on the largest: JD Edwards' voucher entry puts the use tax on the G/L lines (J-34)."""
    from ..coding.line_tax import NOT_DUE, tax_state
    from .exports import entry_lines

    items = final.get("line_items") or []
    basis = legacy_basis(items, final.get("tax_lines") or [])
    expense = [_units(e.get("net_amount")) if e.get("kind") == "expense" else 0 for e in v.entries]
    owing = [n if li is not None and tax_state(li, "PST", basis) != NOT_DUE else 0
             for n, li in zip(expense, entry_lines(v.entries, items), strict=True)]  # fmt: skip
    weights = owing if any(owing) else expense if any(expense) else [abs(e["cents"]) for e in v.entries]
    for e, share in zip(v.entries, _split(v.accrued, weights, 10 ** (2 - v.decimals)), strict=True):
        e["accrued"] = share
        e["cents"] += share


def _held_back(v: _Voucher, final: dict[str, Any]) -> str:
    """Why a voucher of a billing that holds part of its total back (its progress billing as read, D-274) is keyed by
    hand ("" for any other): its gross is the total before the holdback, which a standard voucher would pay in full.
    Voucher Match retains it on a subcontract's rows (D-273: ``jde_retainage``), a PO-matched voucher's own check."""
    held = _holdback(v)
    if held <= 0:
        return ""
    due = (final.get(PROGRESS_BILLING) or {}).get("amount_due")
    owed = f", not the {float(due):,.2f} due" if due is not None else ""
    return (f"a billing that holds back {held / 100:,.2f}: keyed at its gross {v.gross / 100:,.2f}, the supplier would "
            f"be paid the holdback too{owed}. Key it by hand, as JD Edwards keys a holdback (Voucher Match's Retained "
            "Amount on its subcontract)")  # fmt: skip


def _holdback(v: _Voucher) -> int:
    """The holdback of the voucher's billing as read (``PROGRESS_BILLING``, D-274), in cents: 0 for any other."""
    return _units((v.final.get(PROGRESS_BILLING) or {}).get("holdback") or 0, v.decimals)


def is_progress_billing(final: dict[str, Any], settings: JdeSettings) -> bool:
    """Whether an invoice is a subcontract's progress billing: read as one (``PROGRESS_BILLING``, D-274), or its kept
    voucher match keys a row of a subcontract (an order type of Settings' subcontracts, or a line holding back a
    retainage percent: ``po.is_subcontract``'s rule, D-273)."""
    from ..coding.po import kept_voucher_match

    if final.get(PROGRESS_BILLING):
        return True
    kept = kept_voucher_match(final)
    types = {t.upper() for t in settings.po_subcontract_types}
    return kept is not None and any(r.on_po and (r.retainage or r.order_type.upper() in types) for r in kept.rows)


def files_held(v: _Voucher) -> str:
    """Why a PO-matched voucher is held from the batch files and the API ("" for any other): its billing holds part
    of its total back, which its Voucher Match rows retain on the keying sheet (D-273), but F0411Z1T carries no
    Retained Amount until the JD Edwards team confirms how: loaded, the voucher would pay the holdback too (B-2950,
    D-323). A voucher keyed by hand for it is held already (``_held_back``)."""
    held = _holdback(v)
    if not v.po_matched or held <= 0:
        return ""
    return (f"retains {held / 100:,.2f}: the batch files can't carry the Retained Amount yet (until the JD Edwards "
            "team confirms how F0411Z1T does): key it from the keying sheet")  # fmt: skip


def _matched_order(final: dict[str, Any]) -> str:
    """The number of the order a PO-matched voucher's kept voucher match names (``schema.VOUCHER_MATCH``, D-284), as
    VLPO sends it (``jde_zfiles._order_of``); "" when none is kept."""
    from ..coding.po import kept_voucher_match

    kept = kept_voucher_match(final)
    row = next((r for r in kept.rows if r.on_po), None) if kept is not None else None
    return row.order_number.strip() if row is not None else ""


def _check_header(v: _Voucher, final: dict[str, Any], settings: JdeSettings, an8: str,
                  on: dt.date | None = None) -> str:  # fmt: skip
    """The supplier number, invoice number, PO number, dates and currency; the PO number."""
    add = v.add
    if not an8:
        add(f"{NO_AN8}: {NO_AN8_FIX}", "JDE_NO_AN8")
    elif not an8.isdigit() or len(an8) > 8:
        add(f"supplier number {an8!r} {BAD_AN8} (digits only, up to 8)", "JDE_BAD_AN8")
    number = str(final.get("invoice_number") or "").strip()
    if not number:
        add("no invoice number (VLVINV)", "MISSING_INVOICE_NUMBER")
    elif len(number) > 25:
        add(f"invoice number {number!r} is longer than 25 characters (VLVINV)", "JDE_INVOICE_NUMBER_LONG")
    po = str(final.get("po_number") or "").strip()
    # A PO-matched voucher is matched to E1's order by its number: one longer than VLPO holds can't be, unless it
    # matched an order (its voucher match kept), whose number VLPO sends (B-2921, B-2951). As a reference only, it is
    # left out of VLPO and kept in AP Coder (``po_not_sent``, D-87).
    if po and len(po) > PO_WIDTH and settings.po_matched and len(_matched_order(final) or po) > PO_WIDTH:
        add(f"PO number {po!r} is longer than 8 characters (VLPO)", "JDE_PO_LONG")
    invoice_date = _date(final.get("invoice_date"))
    if invoice_date is None:
        add("no invoice date", "INVOICE_DATE_INVALID")
    elif invoice_date.year not in E1_YEARS:
        add(f"invoice date {invoice_date} is outside what JD Edwards dates hold (1900 to 2899)", "JDE_DATE_RANGE")
    else:  # the open period (D-182): the batch's day (``on``, else today) for a G/L date of the export day
        day, v.gl_moved = gl_date_of(final, settings, on)
        if why := period_problem(day, settings):
            add(why, "JDE_PERIOD_CLOSED")
        elif v.gl_moved:
            v.gl_day = day

    home = domestic_of(final, settings)  # the company's own (D-267)
    v.currency = _norm(final.get("currency")) or home
    allowed = {_norm(c) for c in settings.currencies} | {_norm(settings.domestic_currency), home}
    if v.currency not in allowed:
        add(f"currency {v.currency} is not set up for JD Edwards (Settings → JD Edwards → currencies)", "JDE_CURRENCY")
    v.foreign = v.currency != home
    v.decimals = NO_DECIMAL_CURRENCIES.get(v.currency, 2)
    return po


def _check_tax_area(v: _Voucher, final: dict[str, Any], settings: JdeSettings) -> list[dict[str, Any]]:
    """The tax area and explanation code (``v``'s), and the Canadian tax lines charged."""
    add = v.add
    # Tax area and explanation code from the province of supply.
    # With the tax coded to G/L accounts (D-93) there is no tax area: none of these is asked.
    charged, v.province, v.tax_area, v.tax_code = _tax_area_code(final, settings)
    on_gl = settings.tax_on_gl
    use = _pst_use(final, settings)  # code U on the province's PST use tax area
    if isinstance(final.get(COMPANY_TAX), dict):  # a US company's (D-267): its area from the PO line or the supplier
        canadian = {row.tax_area.strip().upper() for row in settings.tax_map.values() if row.tax_area.strip()}
        if not v.tax_area:
            add(
                f"no tax area for company {company_of(final, settings)}'s voucher: neither its PO line nor the "
                "supplier's default (JD Edwards' supplier master, Tax Rate/Area) gives one",
                "JDE_TAX_AREA",
            )
        elif v.tax_area.upper() in canadian and us_keyed(final, settings):  # (a Canadian supplier's default, D-312)
            add(f"tax area {v.tax_area} is a Canadian province's (Settings → JD Edwards E1 → tax areas), but company "
                f"{company_of(final, settings)}'s {'sales' if charged else 'use'} tax is keyed on its voucher: give "
                "its PO line or the supplier the US tax area of where it is delivered", "JDE_TAX_AREA")  # fmt: skip
    elif on_gl:
        pass
    elif charged and v.province in ("", OUTSIDE_CANADA):
        add("province of supply unknown: no JDE tax area for the Canadian tax charged", "JDE_TAX_AREA")
    elif v.tax_code not in MAP_CODES and not (v.tax_code in RECOVERABLE_BY_CODE and use):
        add(
            f"tax explanation code {v.tax_code!r} is not one AP Coder can balance (V, C, B, E or blank)", "JDE_TAX_AREA"
        )
    elif charged and v.tax_code in ("V", "C", "B") and not v.tax_area:
        add(f"no JDE tax area for {v.province} (Settings → JD Edwards → tax areas)", "JDE_TAX_AREA")
    elif v.tax_code == settings.self_assessed_code.strip().upper() and pst_owed(final) == SOME_OWED:
        add(PST_MIX, "JDE_TAX_AREA")
    elif use and pst_owed(final) == SOME_OWED:
        add(PST_MIX_USE, "JDE_TAX_AREA")
    return charged


def _check_area_fits(v: _Voucher, final: dict[str, Any], settings: JdeSettings) -> None:
    """Under code V or C, that the tax area holds the taxes on the pay item, no more and no fewer (``jde_tax_areas``,
    B-3129): JD Edwards shares a tax amount out between an area's taxes (J-39), so the GST alone on an area that holds
    the PST or the QST too loses part of its credit, and a QST on an area that holds the GST alone is taken as GST.
    Never under B or U, whose area's extra tax is the PST JD Edwards accrues (J-33, J-35). An area whose taxes can't
    be told (a rate no tax has), or a tax only believed held (a province's own area, F4008 not loaded), holds
    nothing back."""
    if settings.tax_on_gl or isinstance(final.get(COMPANY_TAX), dict) or v.tax_code not in ("V", "C"):
        return
    if settings.po_matched and str(final.get("po_number") or "").strip():
        return  # (Voucher Match works the tax out on the rows: ``jde_match`` checks its area)
    on_item = [t["tax_type"] for t in v.charged if t["tax_type"] not in v.expensed]
    held = area_taxes(v.tax_area, v.province, _date(final.get("invoice_date")), settings, _rates())
    if not on_item or held is None:
        return
    more, missing = misfit(on_item, held)
    carried = " and ".join(t for t in ORDER if t in on_item)
    if more and set(on_item) == {"GST"} and settings.gst_only_area and v.tax_area != settings.gst_only_area:
        v.tax_area, v.tax_code = settings.gst_only_area, "V"  # the GST alone: on the GST-only tax area (D-368)
        _check_area_fits(v, final, settings)  # (checked as any area: F4008 may say it holds more)
    elif more:
        kept = " and ".join(t for t in ORDER if t in v.expensed)
        why = f" (the {kept} kept in the expense: GL accounts & tax)" if kept else ""
        # What lets it go: a GST-only tax area takes the GST alone, and only one that holds the GST alone (B-3136)
        if set(on_item) != {"GST"}:
            then = "posting part of it as a tax not charged, so key it by hand"
        elif v.tax_area == settings.gst_only_area:
            then = (f"losing part of the tax credit. But the GST-only tax area set in Settings → JD Edwards E1 "
                    f"({v.tax_area}) holds more than the GST in JD Edwards' tax areas: set one that holds the GST "
                    "alone, or key it by hand")  # fmt: skip
        else:
            then = (
                "losing part of the tax credit. Set a GST-only tax area in Settings → JD Edwards E1, or key it by hand"
            )
        v.add(f"tax area {v.tax_area} holds the {held.said()}, but this voucher's tax amount is the {carried} only"
              f"{why}: JD Edwards would share it out between the area's taxes, {then}", "JDE_TAX_AREA")  # fmt: skip
        v.by_hand.append(v.problems[-1])
    elif missing:
        extra = " and ".join(missing)
        v.add(f"tax area {v.tax_area} holds the {held.said()} only, but this voucher's tax amount has the {extra} too: "
              f"JD Edwards would take it as the area's tax. Give {v.province} a tax area that holds the {extra} in "
              "Settings → JD Edwards E1 → tax areas, or key it by hand", "JDE_TAX_AREA")  # fmt: skip
        v.by_hand.append(v.problems[-1])
    else:
        _check_one_base(v, held, settings)


def _check_one_base(v: _Voucher, held: AreaTaxes, settings: JdeSettings) -> None:
    """That each tax of the area the pay item carries is charged on all of its taxable amount (VLATXA): with a tax
    amount, JD Edwards works every tax of the area out on that one amount (J-08, J-39), so a PST charged on some lines
    only would be worked out on all of them. Held to key by hand (B-3144) when not. The keying sheet keys the voucher
    as one pay item, so a voucher split into a pay item a line is held too. Not with the gross alone (no tax amount:
    B-921's check), nor with the GST and the HST both on it (two tax areas, held as such)."""
    on_item = {t["tax_type"] for t in v.charged if t["tax_type"] not in v.expensed}
    if settings.amount_mode == AMOUNT_GROSS or {"GST", "HST"} <= on_item:
        return
    bases: dict[str, int] = {}
    for t in v.charged:
        if t["tax_type"] not in v.expensed and _federal(t["tax_type"]) in {_federal(h) for h in held.taxes}:
            bases[t["tax_type"]] = bases.get(t["tax_type"], 0) + _units(t.get("taxable_amount"), v.decimals)
    slack = 10 ** (2 - v.decimals)  # (a cent of rounding in a taxable amount printed)
    short = {t: b for t, b in bases.items() if b and abs(v.atxa - b) > slack}
    if not short:
        return
    whole = f"{v.atxa / 100:,.{v.decimals}f}"
    parts = " and ".join(f"the {t} is charged on {b / 100:,.{v.decimals}f} of it" for t, b in short.items())
    v.add(f"tax area {v.tax_area} holds the {held.said()}, and JD Edwards works each of them out on the pay item's one "
          f"taxable amount, {whole}, but {parts}: JD Edwards would work the {' and '.join(short)} out on all {whole}. "
          "Check the lines' tax codes, or key it by hand as a pay item for each set of lines that carry the same "
          "taxes (exempt lines in the non-taxable amount)", "JDE_TAX_AREA")  # fmt: skip
    v.by_hand.append(v.problems[-1])


def _check_area_rate(v: _Voucher, final: dict[str, Any], settings: JdeSettings) -> None:
    """Under code V or C with tax amounts, that the tax on the pay item (all of it: the meals' half not yet taken off)
    is its tax area's rate of the taxable amount on the invoice date, a cent a tax line and one more of rounding (as
    ``_gross_problems``). JD Edwards takes the area's rate on the Service/Tax date (J-63), so a tax at another rate is
    a voucher JD Edwards would post wrong: held (``JDE_TAX_RATE``, D-371) when it is the same area's rate before or
    after a change (T-01: lawful when the tax was due then, so keyed by hand) or another area's of the tax map that
    holds the pay item's taxes (T-14: the ship-to or the tax charged is wrong); at a rate no area has, said
    (``rate_said``, a warning: part of a tax, an odd lawful rate). Not on a credit, a PO-matched voucher
    (``jde_match`` says its rows' rate), a US company's, nor a voucher already held for its tax area."""
    if settings.tax_on_gl or settings.amount_mode == AMOUNT_GROSS or v.tax_code not in ("V", "C"):
        return
    if isinstance(final.get(COMPANY_TAX), dict) or (settings.po_matched and str(final.get("po_number") or "").strip()):
        return
    on = _date(final.get("invoice_date"))
    if on is None or v.gross < 0 or v.atxa <= 0 or v.stam <= 0 or any(c == "JDE_TAX_AREA" for c, _ in v.codes):
        return
    rates = _rates()
    held = area_taxes(v.tax_area, v.province, on, settings, rates)
    if held is None:
        return
    item = {_federal(t["tax_type"]) for t in v.charged if t["tax_type"] not in v.expensed}
    rate = round(sum(r for t, r in held.rates.items() if _federal(t) in item), 4)
    slack = 10 ** (2 - v.decimals) * (len(item) + 1)

    def fits(percent: float) -> bool:
        works_out = (Decimal(v.atxa) * Decimal(str(percent)) / 100).quantize(Decimal(1), ROUND_HALF_UP)
        return abs(int(works_out) - v.stam) <= slack

    if fits(rate):
        return
    amounts = f"({v.stam / 100:,.2f} on {v.atxa / 100:,.2f})"
    own = sorted((p for p in periods(v.tax_area, v.province, settings, rates)
                  if fits(p.rate) and p.rate != rate and _near_change(p, on)),
                 key=lambda p: abs(((p.end or p.start or on) - on).days))  # fmt: skip
    if own:
        then = own[0]
        if then.end is not None and then.end < on:
            when, was = f"until {then.end}", "was"
            how = "before the change"
        else:
            when, was = f"from {then.start}", "is"
            how = "on or after the change"
        v.add(f"{_pct(then.rate)} {was} {v.tax_area}'s rate {when}; on {on} it is {_pct(rate)}. If the supply was made "
              f"or paid for {how}, key this voucher by hand with the Service/Tax date of the supply; otherwise ask "
              "the supplier for a corrected invoice", "JDE_TAX_RATE")  # fmt: skip
        v.by_hand.append(v.problems[-1])
        return
    supplier = _norm(final.get("supplier_province"))
    for province, row in sorted(settings.tax_map.items(), key=lambda pr: pr[0] != supplier):
        area = row.tax_area.strip().upper()
        if not area or area == v.tax_area.upper() or province not in PROVINCES:
            continue
        other = area_taxes(area, province, on, settings, rates)  # (one of the pay item's taxes: no PST in part)
        if other is not None and {_federal(t) for t in other.taxes} == item and fits(other.rate):
            v.add(f"the tax charged is {_pct(other.rate)} {amounts}: that is {area}'s rate ({province}), but this "
                  f"voucher's tax area {v.tax_area} is {_pct(rate)} on {on}. Check the ship-to, or ask the supplier "
                  "for a corrected invoice", "JDE_TAX_RATE")  # fmt: skip
            return
    v.rate_said = (f"the tax on the pay item is {_pct(round(100 * v.stam / v.atxa, 3))} {amounts}, but tax area "
                   f"{v.tax_area} is {_pct(rate)} on {on}, and no other tax area in Settings has that rate: JD "
                   "Edwards may work the tax out at the area's rate and find it different. Check the tax charged "
                   "before typing it (or ask the pilot tester)")  # fmt: skip


def _meals_area(v: _Voucher, final: dict[str, Any], settings: JdeSettings, po: bool) -> str:
    """The tax area Settings gives the province's meals (``meals_areas``, D-372) when this voucher goes on it ("" when
    not): with tax amounts under code V, not PO-matched, every line that carries tax a meals line (T-05: only the
    meals' tax is halved, and the area halves the whole tax), the pay item's tax the GST or the HST alone, and the
    area, in JD Edwards' tax areas as loaded, of that one tax on the invoice date, with 50% kept on its VAT Expense
    line (J-04: the share is of the whole tax, against the first authority, so never a two-tax area: Quebec's meals
    stay as they are). Its rate on the invoice date must be the regular area's: one left at a rate before a change
    would have JD Edwards work the tax out at it, so the voucher is held (``JDE_TAX_RATE``) and stays where it is."""
    area = settings.meals_areas.get(v.province, "")
    if not area or v.tax_code != "V" or settings.tax_on_gl or settings.amount_mode == AMOUNT_GROSS:
        return ""
    if (settings.po_matched and po) or isinstance(final.get(COMPANY_TAX), dict):
        return ""
    item = {t["tax_type"] for t in v.charged if t["tax_type"] not in v.expensed}
    if len(item) != 1 or not item <= {"GST", "HST"} or any(t["tax_type"] == "QST" for t in v.charged):
        return ""
    on = _date(final.get("invoice_date"))
    held = area_taxes(area, v.province, on, settings, _rates())
    if held is None or not held.loaded or held.taxes != item or abs(held.kept - 50) > 0.0005:
        return ""
    if not _meals_only(final):
        return ""
    (tax,) = item
    regular = area_taxes(v.tax_area, v.province, on, settings, _rates())
    was = regular.rates.get(tax) if regular is not None else None
    if was is not None and abs(was - held.rates[tax]) > 0.0005:
        # (which is out of date: the one not at the law's rate that day; the meals area when the law tells neither)
        law = round(100 * (_rates().rate_for(tax, v.province, on) or 0.0), 4)
        behind = [a for a, rate in ((area, held.rates[tax]), (v.tax_area, was)) if abs(rate - law) > 0.0005]
        behind = behind if law and behind else [area]
        why = (f"{' and '.join(behind)} {'is' if len(behind) == 1 else 'are'} out of date (the law's rate is "
               f"{_pct(law)}). " if law else "")  # fmt: skip
        owners = " and ".join(f"{a}'s" for a in behind)
        # (taking the meals area out helps only when it alone is behind: else the voucher goes on a stale area)
        out = f", or take {area} out of Settings → JD Edwards E1 → tax areas" if behind == [area] else ""
        v.add(f"the meals tax area {area} is {_pct(held.rates[tax])} on {on} in JD Edwards' tax areas as loaded, but "
              f"{v.tax_area} is {_pct(was)}: JD Edwards would work the meals' tax out at the wrong rate. {why}Have "
              f"{owners} {'rate' if len(behind) == 1 else 'rates'} brought up to date in JD Edwards and its tax "
              f"areas loaded again{out}", "JDE_TAX_RATE")  # fmt: skip
        return ""
    return area


def area_half(tax: int) -> int:
    """The share a meals tax area keeps of a pay item's whole tax ``tax`` (in the currency's units): 50% of it rounded
    once, the half unit away from zero (J-04: JD Edwards multiplies the area's percent by the whole tax; Oracle's page
    does not say how it rounds, so half up is AP Coder's guess, said on the keying sheet)."""
    return (abs(tax) + 1) // 2 * (1 if tax >= 0 else -1)


def _keep_area_half(v: _Voucher) -> None:
    """On the meals' tax area: each meals G/L line keeps its own half of its tax (its "nrta"), and the largest the
    difference to what JD Edwards keeps of the whole tax (``v.nrta``), so the lines carry exactly that between them."""
    kept = [_units(e.get("meals_tax"), v.decimals) if e.get("kind") == "expense" else 0 for e in v.entries]
    if not any(kept):
        return
    largest = max(range(len(kept)), key=lambda i: (kept[i] != 0, abs(v.entries[i]["cents"])))
    moved = v.nrta - sum(kept)
    kept[largest] += moved
    v.entries[largest]["cents"] += moved
    for e, part in zip(v.entries, kept, strict=True):
        e["nrta"] = part


def _meals_only(final: dict[str, Any]) -> bool:
    """Whether every line that takes a share of a tax charged is coded to a meals account (a tip takes none)."""
    from ..coding.tax import invoice_tips, is_meals, tax_shares
    from ..core.schema import InvoiceCoding

    codes = meals_accounts(final)
    coding = InvoiceCoding.model_validate({k: x for k, x in final.items() if k != "gl_distribution"})
    tips = invoice_tips(coding, codes)
    for tl in coding.tax_lines:
        if abs(tl.tax_amount) < 0.005:
            continue
        for idx, share in tax_shares(coding.line_items, tl, 2, coding.tax_lines, tips):
            if abs(share) >= 0.005 and not is_meals(coding.line_items[idx].predicted_gl_code, codes):
                return False
    return True


def _near_change(period: Period, on: dt.date) -> bool:
    """Whether ``period`` ended before ``on``, or begins after it, by a year at most: a tax due at its rate may still be
    on an invoice dated ``on`` (T-01's transition). A rate of years before is no transition (B-3139): an Ontario
    supplier's 13% on goods shipped to NS is Ontario's area's rate, not NS's of 2010."""
    if period.end is not None and period.end < on:
        return (on - period.end).days <= TRANSITION_DAYS
    return period.start is not None and period.start > on and (period.start - on).days <= TRANSITION_DAYS


def _pct(rate: float) -> str:
    return f"{rate:g}%"


def _tax_amounts(v: _Voucher, final: dict[str, Any], inv: dict[str, Any], settings: JdeSettings,
                 charged: list[dict[str, Any]], dist: list[dict[str, Any]]) -> list[dict[str, Any]]:  # fmt: skip
    """The gross, the due date, the tax and its taxable amount, and the recoverable tax (``v``'s); the
    recoverable tax lines."""
    add = v.add
    on_gl = settings.tax_on_gl
    # In the currency's own units: whole yen are sent as whole yen, so the voucher balances as E1 reads it.
    v.gross = _units(final.get("grand_total"), v.decimals)
    due = sent_due(final, inv)
    if settings.send_due_date and v.gross >= 0 and due is not None and due.year not in E1_YEARS:
        # (a credit's is not sent)
        add(f"due date {due} is outside what JD Edwards dates hold (1900 to 2899)", "JDE_DATE_RANGE")
    recovers = frozenset() if on_gl else RECOVERABLE_BY_CODE.get(v.tax_code, frozenset())
    # Code V has E1 post every tax on the pay item as recoverable: one the Tax setup keeps in the expense (the QST
    # not recovered, the GST still claimed) is not the pay item's. It stays in the G/L lines, in the non-taxable
    # amount (D-210, B-2086). Codes C and B keep the provincial tax in the tax amount: the area's sales tax.
    if v.tax_code == "V" and dist:
        v.expensed = frozenset(t["tax_type"] for t in charged) & (recovers - _recovered_types(dist, final))
    on_item = [t for t in charged if t["tax_type"] not in v.expensed]
    if v.expensed and not on_item:  # no tax left on the pay item: the exempt code, as when none is charged (B-2150)
        v.tax_code, recovers = settings.exempt_code.strip().upper(), frozenset()
    v.stam = sum(_units(t.get("tax_amount"), v.decimals) for t in on_item)
    # The taxable amount of each tax, a tax printed twice (goods, freight) added up (B-923); GST and QST on the same
    # lines have the same one: the widest.
    bases: dict[str, int] = {}
    for t in on_item:
        bases[t["tax_type"]] = bases.get(t["tax_type"], 0) + _units(t.get("taxable_amount"), v.decimals)
    v.atxa = max(bases.values(), key=abs, default=0)
    v.charged, v.recoverable_types = charged, recovers - v.expensed
    recoverable = [t for t in charged if t["tax_type"] in v.recoverable_types]
    v.recoverable = sum(_units(t.get("tax_amount"), v.decimals) for t in recoverable)
    if not charged and v.tax_code == settings.use_tax_code.strip().upper() and us_keyed(final, settings):
        v.atxa = v.gross  # use tax due on the whole amount (D-312): JD Edwards accrues it, not in the gross
    return recoverable


def _check_distribution(v: _Voucher, final: dict[str, Any], settings: JdeSettings, dist: list[dict[str, Any]],
                        recoverable: list[dict[str, Any]]) -> None:  # fmt: skip
    """The G/L distribution's entries (``v.entries``), and that they balance the gross less the recoverable tax."""
    add = v.add
    if not dist:
        add("no GL distribution to post", "NO_LINE_ITEMS")
    total = sum(_units(e.get("amount")) for e in dist)
    gross_cents = _units(final.get("grand_total"))
    if dist and total != gross_cents:
        add(
            f"the GL distribution adds up to {total / 100:,.2f}, not the invoice total {v.gross / 100:,.2f}",
            "POSTING_UNBALANCED",
        )
    _distribution_entries(v, settings, dist)
    if v.accrued and v.entries:
        _spread_accrued(v, final)
    if v.nrta:
        _keep_area_half(v)
    from .exports import entry_lines

    for e, li in zip(v.entries, entry_lines(v.entries, final.get("line_items") or []), strict=True):
        if li is not None and li.get("remark"):  # the invoice line's own remark (``line_remark``, D-213)
            e["remark"] = li["remark"]
        elif li is not None and li.get("remark_from") == "person":  # emptied on purpose: keyed empty (D-229, B-2489)
            e["remark"], e["remark_from"] = "", "person"
    expected = v.gross - v.recoverable + v.accrued
    kept = sum(e["cents"] for e in v.entries)
    kept_cents = sum(_units(e.get("amount")) for e in v.entries)
    if v.decimals < 2 and v.entries and kept != expected:
        # Whole units (yen): a distribution spread in cents (coded before tax was spread in whole units) balances
        # in cents, but its lines each rounded to the yen can be a yen or two off: the largest line takes it.
        if kept_cents == gross_cents - sum(_units(t.get("tax_amount")) for t in recoverable):
            biggest = max(range(len(v.entries)), key=lambda i: abs(v.entries[i]["cents"]))
            v.entries[biggest]["cents"] += expected - kept
            kept = expected
    # A line with no GL account, or a province of supply not read, is said by its own finding and holds the voucher
    # back by itself: the imbalance it causes is no Tax setup problem to send the clerk to (B-812).
    said = {code for code, _ in v.codes} & {"GL_UNASSIGNED", "JDE_TAX_AREA", "TAX_GL_UNMAPPED"}
    if dist and total == gross_cents and kept != expected and not said:
        add(
            f"unbalanced: the distribution is {kept / 100:,.2f} but gross {v.gross / 100:,.2f} minus recoverable "
            f"tax {v.recoverable / 100:,.2f} (code {v.tax_code or 'blank'}) is {expected / 100:,.2f}: check the Tax "
            "setup against the JDE tax explanation code",
            "JDE_UNBALANCED",
        )


def _distribution_entries(v: _Voucher, settings: JdeSettings, dist: list[dict[str, Any]]) -> None:
    """Each G/L line with its JD Edwards account (``v.entries``), or the problem that holds it back."""
    add = v.add
    for e in dist:
        if _is_recoverable_entry(e) and v.recoverable_types:
            continue  # E1 posts recoverable tax itself (tax AAIs); with code E (or the tax on G/L) it is ours to post
        where = f"GL {e.get('gl_code') or '(none)'}" + (f" / {e['cost_center']}" if e.get("cost_center") else "")
        if e.get("kind") == "tax":
            where = f"GL {e.get('gl_code') or '(none)'} (the {_entry_tax(e) or 'tax'} tax account)"
        if e.get("kind") == "tax" and not str(e.get("gl_code") or "").strip():
            add(
                f"the {_entry_tax(e) or 'tax'} tax line has no GL account: set it in GL accounts & tax",
                "TAX_GL_UNMAPPED",
            )
            v.entries.append({**e, "cents": _units(e.get("amount"), v.decimals), "account": None})
            continue
        if str(e.get("gl_code") or "").strip().upper() in ("", "UNASSIGNED"):
            add(
                f"a line has no GL account ({e.get('description') or 'no description'}): code it in the review screen",
                "GL_UNASSIGNED",
                e.get("line_number"),
            )
            continue
        account = account_for(e.get("gl_code") or "", e.get("cost_center") or "", settings)
        if account is None:
            add(
                f"{where}{NO_ACCOUNT_SAID}",
                "JDE_NO_ACCOUNT",
                e.get("line_number"),
            )
        elif len(account.bu) > BU_MOST or len(account.obj) > OBJECT_MOST or len(account.sub) > SUBSIDIARY_MOST:
            add(
                f"{where}: JDE account {ani(account)} is too long (BU 12, object 6, subsidiary 8 characters)",
                "JDE_NO_ACCOUNT",
                e.get("line_number"),
            )
        elif len(account.sbl) > 8 or len(account.sblt) > 1:
            add(
                f"{where}: JDE account {ani(account)} has a subledger too long ({account.sbl or 'blank'}, type "
                f"{account.sblt or 'blank'}: subledger 8, type 1 character)",
                "JDE_NO_ACCOUNT",
                e.get("line_number"),
            )
        v.entries.append({**e, "cents": _units(e.get("amount"), v.decimals), "account": account})


def sent_tax(invoice: dict[str, Any], settings: JdeSettings, an8: str = "") -> float | None:
    """The tax a voucher gives JD Edwards (pilot-score, B-934): with tax amounts, VLSTAM (the claimable tax: half of it
    on meals, D-90; all of it on the meals' tax area, D-372, JD Edwards keeping the half); with the tax coded to G/L
    accounts, the recoverable tax on its own G/L lines; with the gross only None (E1 works it out from the tax
    area)."""
    if settings.amount_mode == AMOUNT_GROSS:
        return None
    v = _prepare(invoice, settings, an8)
    if settings.tax_on_gl:
        cents = sum(e["cents"] for e in v.entries if _is_recoverable_entry(e))
    else:
        cents = v.stam
    return round(cents / 100, 2)


def _vouchers(invoices: list[dict[str, Any]], settings: JdeSettings, vendor_lookup: VendorLookup,
              on: dt.date | None = None) -> list[tuple[str, _Voucher]]:  # fmt: skip
    """Each invoice's (supplier number, voucher), in their order: prepared once for a whole check, export or dry run,
    then handed to ``validate``, ``voucher_rows`` and ``dry_run`` as ``prepared``. With several companies, one with
    no company of its own (approved before they were loaded) is held (``NO_COMPANY``): the review screen holds an
    invoice in review with none already (``COMPANY_UNKNOWN``)."""
    out = []
    for inv in invoices:
        final = inv.get("final_output") or {}
        an8 = resolve_an8(final, vendor_lookup, settings)
        v = _prepare(inv, settings, an8, on)
        if settings.several_companies and not str(final.get("company") or "").strip():
            v.add(NO_COMPANY, "JDE_NO_COMPANY")
        out.append((an8, v))
    return out


NO_ACCOUNT_SAID = " has no JDE account (BU.Object.Subsidiary): add it to the account mapping"


def _lines_said(numbers: Iterable[int]) -> str:
    """The invoice lines a problem is on, in the order given: "line 3", "lines 1, 3"."""
    said = [str(n) for n in numbers]
    return f"line{'s' if len(said) > 1 else ''} {', '.join(said)}"


def _accounts_once(v: _Voucher) -> list[str]:
    """A voucher's problems, an account without a JDE account said once with the lines posting to it ("GL 1500 has no
    JDE account (lines 1, 3): …"), not once a line (B-1301)."""
    lines: dict[str, list[int]] = {}
    for problem, (code, line) in zip(v.problems, v.codes, strict=True):
        if code == "JDE_NO_ACCOUNT":
            lines.setdefault(problem, []).extend([line] if line else [])
    out: list[str] = []
    for problem in dict.fromkeys(v.problems):
        numbers = sorted(set(lines.get(problem) or []))
        if not numbers:
            out.append(problem)
            continue
        said = _lines_said(numbers)
        if problem.endswith(NO_ACCOUNT_SAID):
            out.append(f"{problem.removesuffix(NO_ACCOUNT_SAID)} has no JDE account ({said}): add it to the account "
                       "mapping (BU.Object.Subsidiary)")  # fmt: skip
        else:
            out.append(f"{problem} ({said})")
    return out
