"""Canadian sales tax: GST, HST, PST (incl. Manitoba RST) and QST.

Three responsibilities, all deterministic (the LLM only reads what is printed):

* **Rates**: an effective-dated rate table (``data/canada_tax_rates.csv``)
  that finance can edit when a province changes its rate.
* **Checks**: tax amount = taxable amount x rate, rate matches the official
  rate for the province on the invoice date, the tax types charged match the
  province of supply (HST vs GST+PST vs GST+QST), QST is charged on the
  pre-GST amount, tax lines add up, and the supplier's GST/HST and QST
  registration numbers are present (needed to claim input tax credits).
* **GL distribution**: each tax type is posted according to a user-defined
  treatment: recoverable taxes (GST/HST ITCs, QST ITRs) go to their own GL
  account, while non-recoverable PST is added to the cost of the expense
  lines it applies to, or to its own expense account.

Entry points: ``TaxRateTable`` and ``TaxSetup`` (kept in ``core/tax_setup.py`` with the store's reference data,
D-192: their names here too), ``supply_source`` / ``place_of_supply``, ``check_taxes`` and ``build_gl_distribution``;
line by line, the tax codes are ``line_tax.py``'s.
"""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass, field
from itertools import combinations
from typing import Any

from ..core.tax_setup import (  # noqa: F401  (the names this module had: imported from here too)
    CANADIAN_TAX_TYPES,
    DEFAULT_RATES_PATH,
    DEFAULT_TREATMENTS,
    EXPENSE_SEPARATE,
    EXPENSE_TO_LINE,
    OUTSIDE_CANADA,
    PLACE_OF_SUPPLY,
    PROVINCE_NAMES,
    PROVINCES,
    RATES_FILE,
    RECOVERABLE,
    TAX_TYPES,
    TREATMENTS,
    TaxRate,
    TaxRateTable,
    TaxSetup,
    TaxTreatment,
    exempt_code,
    load_tax_mapping,
    rates_path,
)
from .money import CENT, add_up, half_up, in_cents, nil, per_line, split, tax_band, tax_right, times, within


def province_label(code: str, unknown: str = "Province unknown") -> str:
    """Display name for a province code, including outside-Canada suppliers."""
    if code == OUTSIDE_CANADA:
        return "Outside Canada"
    return PROVINCE_NAMES.get(code, unknown) if code else unknown


# Sales taxes normally charged on a taxable supply made in each province.
REGIME: dict[str, frozenset[str]] = {
    **{p: frozenset({"HST"}) for p in ("ON", "NB", "NL", "NS", "PE")},
    **{p: frozenset({"GST", "PST"}) for p in ("BC", "SK", "MB")},
    "QC": frozenset({"GST", "QST"}),
    **{p: frozenset({"GST"}) for p in ("AB", "NT", "NU", "YT")},
}

# Currencies with no cents: amounts are whole units (an ERP rejects or rounds 0.50 yen).
ZERO_DECIMAL_CURRENCIES = frozenset({"JPY", "KRW", "CLP", "ISK"})

ERROR, WARNING, INFO = "error", "warning", "info"
EXEMPT, ZERO_RATED = "exempt", "zero_rated"  # a line's tax_status (line_tax.py, D-64)
_GST_NUMBER = re.compile(r"^\d{9}RT\d{4}$")
_QST_NUMBER = re.compile(r"^\d{10}TQ\d{4}$")

# --- Helpers ---------------------------------------------------------------------------------


def normalise_registration(number: str) -> str:
    return re.sub(r"[\s\-]", "", number or "").upper()


def valid_gst_number(number: str) -> bool:
    return bool(_GST_NUMBER.match(normalise_registration(number)))


def gst_check_digit_ok(number: str) -> bool:
    """Whether the 9-digit Business Number of a GST/HST number passes the CRA's check digit (the Luhn formula
    the CRA uses on its Business Numbers). A number that fails it was misread, mistyped or made up."""
    digits = normalise_registration(number)[:9]
    if len(digits) != 9 or not digits.isdigit():
        return False
    total = 0
    for i, ch in enumerate(reversed(digits)):
        n = int(ch) * (2 if i % 2 else 1)
        total += n - 9 if n > 9 else n
    return total % 10 == 0


def valid_qst_number(number: str) -> bool:
    return bool(_QST_NUMBER.match(normalise_registration(number)))


def regime_on(province: str, on: dt.date | None, rates: TaxRateTable) -> frozenset[str]:
    """The taxes normally charged in a province on a date: ``REGIME``, except where the rate table has HST in
    force in a GST + PST province (British Columbia from 2010-07-01 to 2013-03-31)."""
    usual = REGIME.get(province, frozenset())
    if usual and "HST" not in usual and on is not None and rates.rate_for("HST", province, on) is not None:
        return frozenset({"HST"})
    return usual


# Where a place of supply came from (``supply_source``), as the review screen says it.
SUPPLY_PRINTED, SUPPLY_SITE, SUPPLY_OURS, SUPPLY_VENDOR = "printed", "site", "ours", "vendor"


def stored_supply(doc: dict[str, Any]) -> str:
    """The place of supply of a stored invoice: the ship-to printed, else the one worked out when it was coded, else
    the vendor's province."""
    return str(doc.get("ship_to_province") or doc.get(PLACE_OF_SUPPLY) or doc.get("supplier_province") or "")


def supply_source(coding: Any, setup: TaxSetup | None = None) -> tuple[str, str]:
    """(province, where it came from) of the place of supply, the province whose sales tax applies.

    Goods are taxed where they are delivered to the buyer, services (generally) where the buyer is (Excise Tax Act,
    Schedule IX; CRA GST/HST Memoranda 3-3-3 and 3-3-6; the BC, Saskatchewan and Manitoba PST acts follow the same
    idea). Neither the vendor's province nor where the goods were shipped from decides it: an Ontario vendor shipping
    from BC to our site in Alberta charges GST only. So, in order: the ship-to read on the invoice (or set by the
    reviewer); the province of the cost center the lines are coded to (one site, one province); our default ship-to
    province; and only when none is known, the vendor's province (often the same, never sure). A cost center not in
    the site list (or none) is one of our home sites, in our province: a site's province decides only when every
    line goes to it."""
    printed = getattr(coding, "ship_to_province", "") or ""
    if printed in PROVINCES:
        return printed, SUPPLY_PRINTED
    if setup is not None:
        # A cost center whatever its case or spaces: "cc400=BC" typed in Settings is cost center CC400.
        listed = {str(code).strip().upper(): province for code, province in setup.site_provinces.items()}
        sites = {listed.get(str(getattr(li, "predicted_cost_center", "") or "").strip().upper()) or setup.our_province
                 for li in getattr(coding, "line_items", []) or []} - {None, ""}  # fmt: skip
        if len(sites) == 1 and (site := next(iter(sites))) in PROVINCES and site != setup.our_province:
            return site, SUPPLY_SITE
        if setup.our_province in PROVINCES:
            return setup.our_province, SUPPLY_OURS
    supplier = getattr(coding, "supplier_province", "") or ""
    if supplier in PROVINCES:
        return supplier, SUPPLY_VENDOR
    return "", ""


def place_of_supply(coding: Any, setup: TaxSetup | None = None) -> str:
    return supply_source(coding, setup)[0]


def _invoice_date(coding: Any) -> dt.date | None:
    try:
        return dt.date.fromisoformat(coding.invoice_date)
    except (TypeError, ValueError):
        return None


# --- Checks ----------------------------------------------------------------------------------


@dataclass
class TaxFinding:
    severity: str
    code: str
    message: str
    line_number: int | None = None


def pct(rate: float) -> str:
    """A rate as the clerk reads it: 0.13 is "13%", 0.09975 "9.975%" (B-1028)."""
    return f"{round(float(rate) * 100, 4):g}%"


@dataclass
class _TaxCheck:
    """One invoice's tax check as it goes (``check_taxes``): what each step reads, and the findings so far."""

    coding: Any
    setup: TaxSetup
    on: dt.date | None  # the invoice date: the rates in force
    prov: str  # the place of supply
    assumed: str  # how it was assumed when no ship-to is printed, said in the warnings (D-61)
    tax_lines: list[Any]
    charged: set[str]  # Canadian taxes actually charged (a printed "GST 0.00" on an exempt invoice is not a charge)
    posted: set[str]  # every tax charged, non-Canadian too
    n_items: int
    tol: float  # per-line rounding on the vendor's side
    findings: list[TaxFinding] = field(default_factory=list)
    foreign: float = 0.0  # non-Canadian tax charged (OTHER): US sales tax, said once
    not_charged: set[str] = field(default_factory=set)  # taxes lines are marked with that the invoice does not charge
    two_provinces: bool = False  # GST lines and HST lines, each tax on lines of its own: said once
    holdback: float = 0.0  # a progress billing's holdback as read off it (D-274): a tax may be charged on the rest
    elected: frozenset[str] = frozenset()  # the taxes its supplier's election with us covers (T-16)
    exempt_code: str = ""  # its supplier's exempt tax explanation code in JD Edwards, taken as charging no tax (D-410)

    def add(self, severity: str, code: str, message: str, line: int | None = None) -> None:
        self.findings.append(TaxFinding(severity, code, message, line))


def check_taxes(coding: Any, setup: TaxSetup, known_gl_codes: set[str] | None = None,
                erp_posts: frozenset[str] = frozenset(), canadian: bool = True,
                holdback: float = 0.0, supplier: str = "", supplier_code: str = "") -> list[TaxFinding]:  # fmt: skip
    """The tax findings of an invoice as coded, in the order the review screen lists them: the tax lines' sums,
    each tax line's amount, rate and province, which lines carry each tax, the regime of the place of supply, a
    non-Canadian tax, exemptions to confirm, the registration numbers and the GL accounts the taxes post to.
    ``erp_posts``: the taxes JD Edwards posts itself from the voucher's pay item (``jde_review.taxes_e1_posts``).
    ``canadian``: False for a company not checked for Canadian tax (a US one, D-267): its tax lines' sums only.
    ``holdback``: a progress billing's holdback as read off it (D-274), 0 for any other invoice. ``supplier``: its
    supplier's number in the vendor master, for the closely related election (``TaxSetup.elected``, T-16).
    ``supplier_code``: its tax explanation code in JD Edwards' supplier master, read only with GL accounts & tax's
    switch on (``TaxSetup.supplier_exempt``, D-410)."""
    check = _start_tax_check(coding, setup)
    check.elected = setup.elected_taxes(supplier)
    check.exempt_code = supplier_code.strip().upper() if setup.supplier_exempt and exempt_code(supplier_code) else ""
    check.holdback = holdback
    _tax_lines_add_up(check)
    if not canadian:
        return check.findings
    _lines_for_two_provinces(check)
    _each_tax_line(check)
    _lines_carry_each_tax(check)
    _lines_marked_with_a_tax_not_charged(check)
    _qst_before_gst(check)
    _regime_of_the_place_of_supply(check)
    _elected_charged(check)
    _foreign_tax(check)
    _exemptions_to_confirm(check)
    _registration_numbers(check)
    _tax_accounts(check, known_gl_codes, erp_posts)
    return check.findings


def _start_tax_check(coding: Any, setup: TaxSetup) -> _TaxCheck:
    prov, source = supply_source(coding, setup)
    # Where the place of supply came from, when no ship-to is printed: the warnings say it was assumed (D-61).
    assumed = {
        SUPPLY_OURS: " (your province in Settings: no ship-to or bill-to printed)",
        SUPPLY_VENDOR: " (only the vendor's province: no ship-to or bill-to printed)",
    }.get(source, "")
    if assumed and (getattr(coding, "ship_to_province", "") or "") == OUTSIDE_CANADA:  # printed, not missing (B-673)
        where = "your province in Settings" if source == SUPPLY_OURS else "only the vendor's province"
        assumed = f" (the ship-to printed is outside Canada: checked against {where})"
    tax_lines = list(coding.tax_lines)
    n_items = max(1, len(coding.line_items))
    return _TaxCheck(
        coding=coding, setup=setup, on=_invoice_date(coding), prov=prov, assumed=assumed, tax_lines=tax_lines,
        charged={tl.tax_type for tl in tax_lines if not nil(tl.tax_amount) and tl.tax_type != "OTHER"},
        posted={tl.tax_type for tl in tax_lines if not nil(tl.tax_amount)},
        n_items=n_items, tol=per_line(n_items),
    )  # fmt: skip


def _tax_lines_add_up(check: _TaxCheck) -> None:
    """The tax lines add up to the tax total."""
    coding = check.coding
    lines_total = add_up(tl.tax_amount for tl in check.tax_lines)
    if not within(lines_total, coding.tax_total, CENT):
        check.add(
            ERROR,
            "TAX_LINES_TOTAL_MISMATCH",
            f"the tax lines add up to {lines_total:.2f} but the tax total is {coding.tax_total:.2f}",
        )


def _lines_for_two_provinces(check: _TaxCheck) -> None:
    """GST on some lines and HST on others (or the HST of two provinces), each at a rate in force and on lines of
    its own (``taxmath.invoice_taxes``'s ``areas``): the invoice has lines for two provinces. Said once, in place of
    what each of its tax lines would say held against the one place of supply: HST not levied there, the tax of
    another province, an input tax credit at risk (B-2226)."""
    federal = {(t.tax_type, t.province if t.tax_type == "HST" else "", round(t.rate, 6))
               for t in check.tax_lines if t.tax_type in ("GST", "HST") and not nil(t.tax_amount)}  # fmt: skip
    items = check.coding.line_items
    if len(federal) < 2 or any({"GST", "HST"} <= set(li.taxes_applied) for li in items):
        return
    from .taxmath import invoice_taxes

    areas = invoice_taxes(check.coding, check.setup).areas
    marked = {li.line_number: li for li in items}

    def plain(area: Any) -> bool:
        where = [area.province] if area.province or area.tax_type == "GST" else list(PROVINCE_NAMES)
        in_force = any(abs((check.setup.rates.rate_for(area.tax_type, p, check.on) or 0.0) - area.rate) <= 1e-6
                       for p in where)  # fmt: skip
        its = [marked[n] for n in area.line_numbers if area.tax_type in marked[n].taxes_applied]
        on_its_lines = within(add_up(li.amount for li in its), area.taxable, check.tol)
        return bool(its) and len(its) == len(area.line_numbers) and in_force and on_its_lines

    if len(areas) < 2 or not all(plain(a) for a in areas):
        return
    check.two_provinces = True
    said = [f"{PROVINCE_NAMES.get(a.province, '')} {a.tax_type} {pct(a.rate)}".strip()
            + f" on {'line' if len(a.line_numbers) == 1 else 'lines'} {', '.join(map(str, a.line_numbers))} "
            f"({a.taxable:,.2f})" for a in areas]  # fmt: skip
    count = {2: "two", 3: "three"}.get(len(areas), str(len(areas)))
    check.add(WARNING, "TAX_TWO_PROVINCES",
              f"this invoice has lines for {count} provinces: {' and '.join(said)}. Check that each line's tax code "
              "is the tax of where it was supplied")  # fmt: skip


def _each_tax_line(check: _TaxCheck) -> None:
    """Each tax line: its amount at its rate, the rate in force where it is charged, the province it names."""
    places = currency_places(getattr(check.coding, "currency", ""))
    for tl in check.tax_lines:
        _tax_line_amount(check, tl, places)
        if tl.tax_type == "OTHER":
            # (BC's own tax on accommodation, or a lodging tax of ``lodging_taxes``: kept in the expense, nothing to
            # say)
            if not _bc_mrdt(check, tl) and lodging_tax(check.coding, check.prov, tl) is None:
                check.foreign += tl.tax_amount if not nil(tl.tax_amount) else 0.0  # said once, below (B-814)
            continue
        if nil(tl.tax_amount):
            continue  # "GST 0.00" / "exempt" printed: nothing charged, nothing to allocate or verify
        if check.two_provinces and tl.tax_type in ("GST", "HST"):
            continue  # each at a rate in force where its own lines were supplied (TAX_TWO_PROVINCES)
        _tax_line_rate(check, tl)


def tax_line_ways(coding: Any, tl: Any, places: int, prov: str | None = None) -> list[float]:
    """The ways a tax line's tax is worked out: once on its taxable amount, and line by line, each line rounded
    (``money.tax_right`` holds the tax to them): on the lines marked with its tax when it is the only line of its
    tax that charges something (a line of 0.00 charges nothing, B-2485), else on its own lines
    (``_line_by_line_on_its_lines``, B-2484). The GST on a BC stay whose provincial taxes are in its base: also on
    its lines and those taxes, and a GST, HST or QST on a stay whose lodging tax is in its base, likewise
    (``stay_taxes_in_base``; ``prov``: the place of supply, else worked out)."""
    ways = [times(tl.taxable_amount, tl.rate, places)]
    flagged = [li for li in coding.line_items if tl.tax_type in li.taxes_applied]
    if sum(1 for t in coding.tax_lines if t.tax_type == tl.tax_type and on_its_lines(t, places)) == 1:
        if flagged:
            ways.append(add_up((times(li.amount, tl.rate, places) for li in flagged), places))
        kept = stay_taxes_in_base(coding, place_of_supply(coding) if prov is None else prov, tl.tax_type)
        if flagged and kept:
            ways.append(times(add_up(li.amount for li in flagged) + kept, tl.rate, places))
    elif (by_line := _line_by_line_on_its_lines(flagged, tl, places)) is not None:
        ways.append(by_line)
    return ways


def on_its_lines(tl: Any, places: int = 2) -> bool:
    """Whether a tax line is charged on lines of the invoice: it charges something, or its rate on its taxable
    amount rounds to nothing (GST 5% on 0.06). A line of 0.00 at no rate (GST 0% on a zero-rated line), or at a rate
    that would charge something, is on no line (B-2485)."""
    return not nil(tl.tax_amount) or (tl.rate > 0 and nil(times(tl.taxable_amount, tl.rate, places)))


def _line_by_line_on_its_lines(flagged: list[Any], tl: Any, places: int) -> float | None:
    """A tax line's tax rounded line by line on the lines marked with its tax whose amounts make its taxable amount
    (to the cent, as the Tax check tells the lines of each rate apart), when every such set of lines gives the same
    tax (eight lines of 10.05, four at each rate); None when no set does, the sets differ, or there are too many to
    count."""
    from .line_tax import subset_solutions
    from .taxmath import MAX_RATE_LINES

    if not flagged or len(flagged) > MAX_RATE_LINES:
        return None
    found, total = subset_solutions([in_cents(li.amount) for li in flagged], in_cents(tl.taxable_amount), 1, cap=500)
    sums = {add_up((times(flagged[k].amount, tl.rate, places) for k in s.lines), places) for s in found if s.lines}
    return sums.pop() if len(sums) == 1 and total == len(found) else None


def _tax_line_amount(check: _TaxCheck, tl: Any, places: int) -> None:
    """Tax is worked out once on the taxable amount (a cent of rounding), or line by line and added up (each line
    rounded). An amount neither way gives is a wrong charge: an error, or a warning when it is within what half a
    cent of rounding per line could add up to (tax rounded per unit, a line marked wrongly), never silently."""
    coding, tol = check.coding, check.tol
    unit = 10.0**-places
    rounding = tax_band(unit, check.n_items)
    label = f"{tl.tax_type}{' ' + tl.province if tl.province else ''}"
    ways = tax_line_ways(coding, tl, places, check.prov)
    expected = ways[0]
    # A tax printed at 0.00 is nothing charged (LINE_TAX_NOT_CHARGED and the self-assessment say what follows).
    if nil(tl.tax_amount) or tax_right(tl.tax_amount, ways, places):
        return
    # The taxable is the lines marked with the tax (it follows them on the review screen) and one line's amount is
    # the difference: the tax charged is right for the other lines, a line's tax code is what to look at (a warning
    # that names it), not the vendor's arithmetic.
    marked = [li for li in coding.line_items if tl.tax_type in li.taxes_applied]
    # Worked in the size of the amounts: a credit note reverses an invoice line for line (ETA s.232).
    sign = -1 if (tl.taxable_amount or tl.tax_amount) < 0 else 1
    gap = sign * half_up((tl.tax_amount - expected) / tl.rate) if tl.rate else 0.0
    suspect = None
    if marked and within(add_up(li.amount for li in marked), tl.taxable_amount, tol) and gap:
        suspect = (_gap_line(marked, -gap, tol, sign) if gap < 0 else
                   _gap_line([li for li in coding.line_items if tl.tax_type not in li.taxes_applied], gap, tol,
                             sign))  # fmt: skip
    name = tax_name(tl.tax_type, tl.province or check.prov)
    if suspect is not None:
        said = f"line {suspect.line_number} ({short(suspect.description)}, {suspect.amount:,.2f})"
        hint = f": {said} may be exempt from {name}" if gap < 0 else f": {said} may carry {name} too"
    else:
        hint, explained = _unexplained(coding.line_items, tl.tax_type, tl.tax_amount, tl.rate, name)
        suspect = suspect if not explained else True  # a choice of lines makes it: a warning, no error
    check.add(
        WARNING if within(expected, tl.tax_amount, rounding) or suspect is not None else ERROR,
        "TAX_CALC_MISMATCH",
        f"{label}: {tl.taxable_amount:.2f} x {pct(tl.rate)} = {expected:.2f} "
        f"but invoice charges {tl.tax_amount:.2f}{hint}",
    )


def _tax_line_rate(check: _TaxCheck, tl: Any) -> None:
    """A Canadian tax charged: levied where it is charged, at the rate in force on the invoice date, in the province
    of supply."""
    coding, prov = check.coding, check.prov
    label = f"{tl.tax_type}{' ' + tl.province if tl.province else ''}"
    rate_province = tl.province or prov
    if tl.tax_type != "GST" and not rate_province:
        check.add(WARNING, "TAX_PROVINCE_UNKNOWN", f"{tl.tax_type}: province unknown, rate cannot be verified")
    else:
        official = check.setup.rates.rate_for(tl.tax_type, rate_province, check.on)
        if official is None:
            premium = _premium_tax(check, tl)
            if premium and rate_province == "QC":  # (read as the QST, most likely: ``quebec_premium_tax``)
                check.add(INFO, "QC_PREMIUM_TAX",
                          f"{tl.tax_amount:,.2f} at {pct(tl.rate)} is Quebec's tax on insurance premiums, not the "
                          "QST (insurance is exempt from it): kept in the expense, never claimed as an input tax "
                          "refund")  # fmt: skip
            elif not premium and _premium_shape(check, tl):  # the premium tax's rate, its words not insurance's
                where = PROVINCE_NAMES.get(rate_province, rate_province)
                check.add(WARNING, "TAX_PREMIUM_TO_CONFIRM",
                          f"{tl.tax_amount:,.2f} at {pct(tl.rate)} is {where}'s retail sales tax on insurance premiums "
                          "and benefit plans only if this bill is for insurance or a benefit plan, though its words "
                          f"don't say so: confirm it is (kept in the expense, no tax credit), else {where} levies no "
                          "PST and the vendor should correct the invoice")  # fmt: skip
            elif not premium and not (tl.tax_type == "HST" and _gst_under_hst(check)):
                # (the GST under the HST's name: said once, by the regime's check)
                where = PROVINCE_NAMES.get(rate_province, rate_province or "this province")
                check.add(ERROR, "TAX_TYPE_NOT_LEVIED", f"{tl.tax_type} is not levied in {where}")
        elif abs(official - tl.rate) > 1e-6 and not _lawful_other_rate(check, tl, rate_province):
            check.add(
                WARNING,
                "TAX_RATE_NONSTANDARD",
                f"{label} rate {pct(tl.rate)} differs from the official {pct(official)} on {coding.invoice_date}",
            )
    if prov and tl.province and tl.tax_type != "GST" and tl.province != prov:
        check.add(WARNING, "TAX_PROVINCE_DIFFERS", f"{label} charged but place of supply is {prov}{check.assumed}")


def _lawful_other_rate(check: _TaxCheck, tl: Any, province: str) -> bool:
    """``lawful_other_rate`` of a tax line of the invoice checked."""
    return lawful_other_rate(check.coding, tl, province, check.prov, check.on)


def lawful_other_rate(coding: Any, tl: Any, province: str, prov: str, on: dt.date | None) -> bool:
    """Whether a tax line's rate is one its province (``province``) lawfully charges besides its general one
    (``LAWFUL_OTHER_RATES``); BC's PST on accommodation only on a bill that is a stay (``ON_A_STAY``): its supplier
    or a line says so, or an MRDT line is beside it (T-22; ``prov``, the place of supply, on ``on``)."""
    rate = round(tl.rate, 6)
    if rate not in LAWFUL_OTHER_RATES.get((tl.tax_type, province), ()):
        return False
    if rate != ON_A_STAY.get((tl.tax_type, province)):
        return True
    return bool(_STAY.search(_bill_words(coding))) or any(
        t.tax_type == "OTHER" and is_mrdt(coding, prov, on, t) for t in coding.tax_lines
    )


def stay_tax_name(coding: Any, prov: str, on: dt.date | None, tl: Any) -> str:
    """The name of the tax on a stay OTHER tax line ``tl`` is, as the checks take it (no foreign tax): BC's MRDT
    (``is_mrdt``, T-22) or a lodging tax (``lodging_tax``, T-28, T-29); "" for any other."""
    if tl.tax_type != "OTHER":
        return ""
    if is_mrdt(coding, prov, on, tl):
        return "BC MRDT"
    row = lodging_tax(coding, prov, tl)
    return row.name if row is not None else ""


def other_tax_name(coding: Any, prov: str, on: dt.date | None) -> str:
    """What the review screen calls the invoice's OTHER taxes when each is a tax on a stay the checks name
    (``stay_tax_name``: BC's MRDT, T-22; a lodging tax, T-28, T-29), their names; "" when one is not (a foreign
    tax)."""
    names = [stay_tax_name(coding, prov, on, t) for t in coding.tax_lines if t.tax_type == "OTHER"
             and not nil(t.tax_amount)]  # fmt: skip
    if not names or not all(names):
        return ""
    return " and ".join(dict.fromkeys(name[:1].upper() + name[1:] for name in names))


def _bill_words(coding: Any) -> str:
    """What a bill says it is for: its supplier's name and its lines' descriptions."""
    return " ".join([str(coding.vendor_name or ""), *(str(li.description or "") for li in coding.line_items)])


def _premium_tax(check: _TaxCheck, tl: Any) -> bool:
    """Whether a PST line is its province's retail sales tax on insurance premiums (``premium_tax_rate``, T-26): a
    provincial tax kept in the expense, as a PST is."""
    rate = premium_tax_rate(check.coding, tl, check.prov, check.on)
    return rate is not None and abs(rate - tl.rate) <= 1e-6


def _premium_shape(check: _TaxCheck, tl: Any) -> bool:
    """``premium_shape_rate`` of a tax line of the invoice checked."""
    return premium_shape_rate(check.coding, tl, check.prov, check.on) is not None


def premium_shape_rate(coding: Any, tl: Any, prov: str, on: dt.date | None) -> float | None:
    """The rate of a PST line that has the shape of its province's (``prov`` when it names none) retail sales tax on
    insurance premiums (T-26), whatever its bill's words: that tax's rate in force (``_premium_rate``), on lines that
    carry no GST or HST (B-3239); None otherwise. Its words not insurance's: TAX_PREMIUM_TO_CONFIRM, and the review
    screen's Tax check shows it to confirm (B-3253)."""
    if tl.tax_type != "PST" or _premium_lines(coding) is None:
        return None
    rate = _premium_rate(tl.province or prov, tl.rate, on)
    return rate if rate is not None and abs(rate - tl.rate) <= 1e-6 else None


def premium_tax_rate(coding: Any, tl: Any, prov: str, on: dt.date | None) -> float | None:
    """The rate of the retail sales tax on insurance premiums of a PST line's province (``prov`` when it names none)
    in force on ``on`` in the premium taxes' table (``premium_taxes``, T-26), on a bill for insurance
    (``_a_premium``); None otherwise. The tax is due when the premium is paid (Quebec's 9.975% on premiums paid
    after 31 December 2026), so the rate of a change within ``PREMIUM_PAID_WITHIN`` days after ``on`` is the line's
    when it charges it."""
    province = tl.province or prov
    if tl.tax_type != "PST" or not _a_premium(coding, named=_QC_INSURER if province == "QC" else None):
        return None
    return _premium_rate(province, tl.rate, on)


def _premium_rate(province: str, charged: float, on: dt.date | None) -> float | None:
    """``province``'s rate of the tax on insurance premiums on ``on``, or ``PREMIUM_PAID_WITHIN`` days later when
    that one is the rate ``charged``."""
    table, on = premium_taxes(), on or dt.date.today()
    rate = table.rate_for("PST", province, on)
    later = table.rate_for("PST", province, on + dt.timedelta(days=PREMIUM_PAID_WITHIN))
    return later if later is not None and abs(later - charged) <= 1e-6 else rate


def _premium_lines(coding: Any, tax: str = "PST") -> list[Any] | None:
    """The lines a bill's ``tax`` is on (every line when none is marked); None when one carries the GST or HST
    (insurance is exempt from them)."""
    lines = [li for li in coding.line_items if tax in li.taxes_applied] or list(coding.line_items)
    return None if any(t in li.taxes_applied for li in lines for t in ("GST", "HST")) else lines


def _a_premium(coding: Any, tax: str = "PST", named: re.Pattern[str] | None = None) -> bool:
    """Whether the lines a bill's ``tax`` is on are insurance (``_premium_lines``): its supplier's name says it is an
    insurer (``named``: ``_INSURER``; "assurance" or "insured" alone is a quality assurance lab or a mover as often,
    B-3239), or each of those lines says insurance, a premium, a policy or what it covers (B-3207: a shipping
    insurance line beside office chairs is not)."""
    lines = _premium_lines(coding, tax)
    if lines is None:
        return False
    named = named or _INSURER
    if named.search(str(coding.vendor_name or "")):
        return True
    return bool(lines) and all(_PREMIUM_LINE.search(text) or named.search(text)
                               for text in (str(li.description or "") for li in lines))  # fmt: skip


def quebec_premium_tax(coding: Any) -> bool:
    """On a bill for insurance (``_a_premium``), a QST line at the rate of Quebec's tax on insurance premiums
    (``_premium_rate``, T-26) is that tax, not the QST (insurance is exempt from it): it is made a PST line of
    Quebec, as Ontario's tax on premiums is read, so it is kept in the expense and never claimed as an input tax
    refund, and its lines are marked exempt from the QST. Whether one was."""
    if not _a_premium(coding, "QST", _QC_INSURER):  # (in French, "Assurances ..." is an insurer)
        return False
    on = _invoice_date(coding)
    premiums = [tl for tl in coding.tax_lines if tl.tax_type == "QST" and (rate := _premium_rate("QC", tl.rate, on))
                is not None and abs(rate - tl.rate) <= 1e-6]  # fmt: skip
    if not premiums or len(premiums) != sum(tl.tax_type == "QST" for tl in coding.tax_lines):
        return False
    for tl in premiums:
        tl.tax_type, tl.province = "PST", "QC"
    for li in coding.line_items:
        if "QST" in li.taxes_applied:
            li.taxes_applied = [("PST" if t == "QST" else t) for t in li.taxes_applied]
            li.tax_exempt = [t for t in TAX_TYPES if t in {*(li.tax_exempt or []), "QST"}]
            if li.taxes_read and "QST" in li.taxes_read:
                li.taxes_read = {("PST" if t == "QST" else t): a for t, a in li.taxes_read.items()}
    return True


def _premium_types(check: _TaxCheck) -> set[str]:
    """The taxes charged whose every line has the shape of a retail sales tax on insurance premiums
    (``_premium_shape``: its words, when not insurance's, are TAX_PREMIUM_TO_CONFIRM, B-3239)."""
    charged = [tl for tl in check.tax_lines if tl.tax_type in check.charged and not nil(tl.tax_amount)]
    return {t for t in check.charged
            if all(_premium_shape(check, tl) for tl in charged if tl.tax_type == t)}  # fmt: skip


# The retail sales tax some provinces charge on insurance premiums, with no PST of their own (T-26): its rates by date.
PREMIUM_TAXES_PATH = DEFAULT_RATES_PATH.parent / "insurance_premium_taxes.csv"
# A premium billed before a change of rate and paid after it is taxed at the new rate (T-26): a bill's tax at the rate
# of a change within these days after its date is taken as the tax on its premium (AP Coder's own reach).
PREMIUM_PAID_WITHIN = 90
# An insurer, as its supplier's name says (B-3239: not "assurance" or "insured" alone, a quality assurance lab's or a
# mover's name as often). In Quebec "assurance" is French for insurance, but not as "assurance qualite" (quality
# assurance): Quebec's tax on premiums, its rewrite and its check, take that word too (B-3251).
_INSURER_WORDS = r"insurance|insurers?|underwrit\w*|assureurs?"
_INSURER = re.compile(rf"(?i)\b(?:{_INSURER_WORDS})\b")
_QC_INSURER = re.compile(rf"(?i)\b(?:{_INSURER_WORDS}|(?<!quality\s)assurances?(?!\s+qualit))\b")
# A line of an insurance bill: insurance, its premium, its policy in an insurance policy's words (its number, fee,
# term or renewal, a kind of policy, a policyholder: a policy fee is part of the premium; "policy" alone is a privacy
# or travel policy as often, B-3265), or what it covers in words no other bill uses (a group benefits plan is taxed as
# insurance in Ontario, T-26).
_POLICY = r"polic(?:y|ies)"
_PREMIUM_LINE = re.compile(
    rf"(?i)\b(?:{_INSURER_WORDS}|premiums?|group\s+benefits?|benefits?\s+plans?|surety|fidelity\s+bonds?"
    r"|(?:general|professional|commercial|umbrella)\s+liability|errors\s*(?:&|and)\s*omissions"
    rf"|{_POLICY}\s*(?:#|no\b\.?|number)?\s*:?\s*[a-z]*\d[\w-]*"
    rf"|{_POLICY}\s+(?:fees?|renewals?|terms?|periods?|limits?|endorsements?)"
    rf"|(?:renewal|endorsement|cancellation)\s+of\s+(?:the\s+|your\s+)?{_POLICY}|policyholders?"
    rf"|(?:auto|fleet|property|cargo|marine|life|home|tenants?|travel\s+medical)\s+{_POLICY})\b"
)


def premium_taxes() -> TaxRateTable:
    """The rates of ``PREMIUM_TAXES_PATH``: a few rows, read only for a PST line on a bill for insurance."""
    return TaxRateTable.load(PREMIUM_TAXES_PATH)


def _gst_under_hst(check: _TaxCheck) -> float | None:
    """The GST rate, when every HST charged is at it on a supply where HST is not levied and no GST is charged beside
    it: the GST printed under the HST's name (an Alberta supplier's "HST Tax" at 5%), all of it claimable as GST
    (B-2640). None otherwise: GST and HST both charged is the GST charged twice (B-2780)."""
    rates, prov = check.setup.rates, check.prov
    gst = rates.rate_for("GST", prov, check.on) if prov else None
    hst = [tl for tl in check.tax_lines if tl.tax_type == "HST" and not nil(tl.tax_amount)]
    if not gst or not hst or "GST" in check.charged or rates.rate_for("HST", prov, check.on) is not None:
        return None
    return gst if all(abs(tl.rate - gst) <= 0.0005 for tl in hst) else None


def _lines_carry_each_tax(check: _TaxCheck) -> None:
    """Which invoice lines carry each tax (their tax code, D-64), and does their sum match the taxable amount?
    Compared per tax type, because the same tax can be printed more than once (e.g. on goods and on freight). A tax
    line of nothing (GST 0.00 on a zero-rated line) is on no line: its taxable amount is not counted (B-2485). A
    progress billing may charge it on the work less its holdback (the Excise Tax Act's holdback rule, D-273): the
    lines less the holdback are its taxable amount too."""
    coding, tol = check.coding, check.tol
    places = currency_places(getattr(coding, "currency", ""))
    for tax_type in sorted(check.charged):
        name = tax_name(tax_type, check.prov)
        flagged = [li for li in coding.line_items if tax_type in li.taxes_applied]
        taxes = [t for t in check.tax_lines if t.tax_type == tax_type and on_its_lines(t, places)]
        taxable = add_up(t.taxable_amount for t in taxes)
        if not flagged:
            check.add(WARNING, "TAX_NOT_ALLOCATED",
                      f"{name} is charged but no line is marked with it: pick the tax code of the lines it applies "
                      "to")  # fmt: skip
            continue
        base = add_up(li.amount for li in flagged)
        if within(base, taxable, tol) or (check.holdback and within(base - check.holdback, taxable, tol)):
            continue
        if (kept := stay_taxes_in_base(coding, check.prov, tax_type)) and within(base + kept, taxable, tol):
            continue  # (on a stay's own taxes too: Vancouver's PST and MRDTs, T-22; a lodging tax, T-28, T-29)
        # In the size of the amounts: a credit note reverses an invoice line for line (ETA s.232).
        sign = -1 if (taxable or base) < 0 else 1
        gap = sign * half_up(taxable - base)
        # A line marked exempt or zero-rated (from this tax, or from all) whose amount makes the tax add up: the
        # vendor taxed it, or it is not exempt after all (EXEMPT_LINE_TAXED says so instead of the difference).
        stated = [li for li in coding.line_items if tax_type not in li.taxes_applied
                  and (li.tax_status in (EXEMPT, ZERO_RATED) or tax_type in (li.tax_exempt or []))]  # fmt: skip
        taxed = _gap_line(stated, gap, tol, sign) if gap > 0 else None
        if taxed is not None:
            what = "zero-rated" if taxed.tax_status == ZERO_RATED else "exempt"
            check.add(WARNING, "EXEMPT_LINE_TAXED",
                      f"marked {what}, but the {name} charged adds up only with this line ({taxed.amount:,.2f}): "
                      f"the vendor charged {name} on it, or it is not {what}", taxed.line_number)  # fmt: skip
            continue
        # Name the line whose amount is the difference: marked and maybe exempt, or not marked and maybe taxed.
        suspect = (
            _gap_line(flagged, -gap, tol, sign)
            if gap < 0
            else _gap_line([li for li in coding.line_items if tax_type not in li.taxes_applied], gap, tol, sign)
        )
        if suspect is not None:
            said = f"line {suspect.line_number} ({short(suspect.description)}, {suspect.amount:,.2f})"
            hint = f": {said} may be exempt from {name}" if gap < 0 else f": {said} may carry {name} too"
        else:
            charged_amount = add_up(t.tax_amount for t in taxes)
            rates = {round(t.rate, 6) for t in taxes}
            hint = (_unexplained(coding.line_items, tax_type, charged_amount, rates.pop(), name)[0]
                    if len(rates) == 1
                    else f": check the lines' tax codes, or the {name} the vendor charged")  # fmt: skip
        check.add(
            WARNING,
            "TAX_BASE_MISMATCH",
            f"lines marked {name} total {base:,.2f} but the {name} is charged on {taxable:,.2f} "
            f"({abs(gap):,.2f} {'more' if gap < 0 else 'less'} on the lines){hint}",
        )


def _lines_marked_with_a_tax_not_charged(check: _TaxCheck) -> None:
    """Lines marked with a tax the invoice does not charge (an invoice of before printing "PST 0.00" with every line
    ticked): once per tax, the lines listed. A provincial tax due and not collected is self-assessed: the code that
    says so keeps it in the self-assessment, where "exempt" would take it out (B-708)."""
    prov = check.prov
    for tax_type in TAX_TYPES:
        lines = [li for li in check.coding.line_items if tax_type in li.taxes_applied]
        if not lines or tax_type in check.posted:
            continue
        check.not_charged.add(tax_type)
        name = tax_name(tax_type, prov)
        if tax_type == "PST":
            # "GST only": the province's other tax, as the dropdown says it
            todo = (f"if they are taxable, the {name} is due: choose “GST only · {name} not "
                    f"charged (self-assess)” and self-assess it ({SELF_ASSESS_LAW.get(prov, 'the provincial act')}); "
                    f"if they are exempt, choose “GST only · {name} exempt”")  # fmt: skip
        elif tax_type == "QST":
            todo = (f"choose “GST only · QST not charged” if they are taxable ({QST_NOT_CHARGED}), or “GST only · "
                    "QST exempt” if they are exempt")  # fmt: skip
        else:
            todo = "choose the code of what was charged, or ask the vendor"
        check.add(WARNING, "LINE_TAX_NOT_CHARGED",
                  f"{_which_lines(lines)} marked {name}, but no {name} is charged: {todo}")  # fmt: skip


def _qst_before_gst(check: _TaxCheck) -> None:
    """QST is calculated on the price excluding GST (no tax-on-tax since 2013): every QST line's base against every
    GST line's, each tax printed on goods and on freight alike (B-2483)."""
    places = currency_places(getattr(check.coding, "currency", ""))
    gst = [t for t in check.tax_lines if t.tax_type == "GST" and on_its_lines(t, places)]
    qst = [t for t in check.tax_lines if t.tax_type == "QST" and on_its_lines(t, places)]
    if not any(not nil(t.tax_amount) for t in gst) or not any(not nil(t.tax_amount) for t in qst):
        return
    gst_base, qst_base = add_up(t.taxable_amount for t in gst), add_up(t.taxable_amount for t in qst)
    if not within(qst_base, gst_base, check.tol):
        if within(qst_base, add_up([gst_base, *(t.tax_amount for t in gst)]), check.tol):
            check.add(ERROR, "QST_ON_GST_INCLUSIVE",
                      "QST was calculated on the GST-inclusive amount; it must exclude GST")  # fmt: skip


def _regime_of_the_place_of_supply(check: _TaxCheck) -> None:
    """Do the taxes charged match the province of supply?"""
    coding, prov, charged = check.coding, check.prov, check.charged
    if not prov:
        if charged:
            check.add(WARNING, "PROVINCE_UNKNOWN", "province of supply unknown; tax regime cannot be verified")
        return
    if nil(coding.subtotal):  # credit notes (negative) are checked too
        return
    expected_types = regime_on(prov, check.on, check.setup.rates)
    name = PROVINCE_NAMES[prov] + check.assumed
    # Every line says why it carries no tax (exempt, zero-rated, out of scope): no provincial tax was due either.
    all_stated = bool(coding.line_items) and all(not li.taxes_applied and li.tax_status for li in coding.line_items)
    elected = bool(check.elected & {"GST", "HST"})  # its supplier in the closely related election (T-16)
    if not charged and _taxes_together(check):
        pass  # the GST and the province's tax in one amount, said as that
    elif not charged and not nil(check.foreign):
        # A foreign vendor's own tax, none of Canada's: one finding, not "no sales tax charged" beside it (B-814).
        owed = " and ".join(tax_name(t, prov) for t in sorted(expected_types))
        check.add(
            WARNING,
            "TAX_NON_CANADIAN",
            f"non-Canadian tax of {check.foreign:.2f} charged (e.g. US sales tax) and no Canadian tax, on a supply "
            f"in {name}: the foreign tax is not recoverable here and is added to the expense lines, so confirm the "
            f"vendor should have charged it. {owed or 'Canadian tax'} may still be due: on goods it is paid at "
            "the border (the customs entry); on services, check whether you must self-assess it",
        )
        check.foreign = 0.0
    elif not charged and not elected:  # under the election none is due (T-16)
        abroad = coding.supplier_province == OUTSIDE_CANADA
        if check.exempt_code and not abroad and not expected_types & {"PST", "QST"}:  # (D-410: none to self-assess)
            check.add(INFO, "NO_TAX_CHARGED", f"no sales tax charged on a supply in {name}: the supplier is on tax "
                      f"explanation code {check.exempt_code} in JD Edwards' supplier master, which GL accounts & tax "
                      "takes as charging no tax")  # fmt: skip
        else:
            check.add(WARNING, "NO_TAX_CHARGED", f"no sales tax charged on a supply in {name}; "
                      + ("every line is marked exempt, zero-rated or out of scope: confirm it" if all_stated
                         else _nothing_charged(prov, expected_types, abroad)))  # fmt: skip
    premium = _premium_types(check)
    for extra in sorted(charged - expected_types - premium):
        if check.two_provinces and extra in ("GST", "HST"):
            continue
        gst = _gst_under_hst(check) if extra == "HST" else None
        check.add(
            WARNING,
            "TAX_REGIME_MISMATCH",
            f"{extra} charged but {name} normally charges {' + '.join(sorted(expected_types))}"
            + (f": at {pct(gst)}, the GST rate, it is the GST under the HST's name, claimable as GST" if gst else ""),
        )
    if charged or elected:  # nothing charged by a supplier in the election: its provincial tax, said here
        _provincial_tax_due(check, expected_types, name, all_stated)
    if charged and not check.two_provinces:
        _hst_where_it_applies(check, expected_types, name)


def _taxes_together(check: _TaxCheck) -> bool:
    """Whether the one tax charged, of no type, is to the cent the GST and a province's own tax ("GST/PST 22.00"), at
    their rates on the whole subtotal or on all the invoice charges, in the place of supply or, failing that, another
    province, the supplier's first: said so, for a person to split (D-437). Never for a supplier outside Canada: its
    own country's sales tax may come to the same rate; nor when a province's HST fits it better, or as well in
    another province than the place of supply ("Tax 6.00" on 40.00 is the HST at 15%, a cent off Quebec's two taxes,
    B-3886)."""
    coding, charged = check.coding, check.foreign
    if coding.supplier_province == OUTSIDE_CANADA or nil(charged):
        return False
    hst = {rate for p in REGIME if (rate := check.setup.rates.rate_for("HST", p, check.on))}
    for prov in sorted(REGIME, key=lambda p: (p != check.prov, p != coding.supplier_province)):
        rates = {t: check.setup.rates.rate_for(t, prov, check.on) for t in sorted(REGIME[prov])}
        if len(rates) != 2 or not all(rates.values()):
            continue
        for base in (coding.subtotal, half_up(coding.grand_total - charged)):
            gst, own = (times(base, rate) for rate in rates.values())
            off = abs(gst + own - charged)
            as_hst = min((abs(times(base, rate) - charged) for rate in hst), default=float("inf"))
            if off <= 0.011 and off < as_hst + (0.005 if prov == check.prov else -0.005):
                names = [tax_name(t, prov) for t in rates]
                check.add(WARNING, "TAXES_TOGETHER",
                          f"one tax of {charged:,.2f} is charged: to the cent, {PROVINCE_NAMES[prov]}'s {names[0]} and "
                          f"{names[1]} together. Check the page and enter them as two taxes, {names[0]} {gst:,.2f} and "
                          f"{names[1]} {charged - gst:,.2f}: as one amount, no input tax credit is claimed for it and "
                          "all of it is added to the expense lines")  # fmt: skip
                check.foreign = 0.0
                return True
    return False


def _elected_charged(check: _TaxCheck) -> None:
    """A tax charged by a supplier in a closely related election with us (GL accounts & tax, T-16): ETA s.156(2)
    deems the supply made for no consideration (the QST's own election, form FP-4616-V, likewise), so the tax isn't
    payable and can't be claimed (ETA s.169)."""
    taxes = [t for t in ("GST", "HST", "QST") if t in check.charged & check.elected]
    if not taxes:
        return
    names = " and ".join(tax_name(t, check.prov) for t in taxes)
    law = "; ".join(([] if taxes == ["QST"] else ["ETA s.156"]) + (["the QST's: form FP-4616-V"] * ("QST" in taxes)))
    check.add(WARNING, "INTERCOMPANY_TAX_NOT_PAYABLE",
              f"{names} charged by a supplier in a closely related election with you ({law}, listed on GL accounts & "
              f"tax): the supply is deemed made for no consideration, so the {names} isn't payable and can't be "
              "claimed. Ask the supplier for a corrected invoice, or take it off the list if the election has "
              "ended")  # fmt: skip


def _nothing_charged(prov: str, expected_types: set[str], abroad: bool = False) -> str:
    """What to confirm when an invoice charges no tax at all, and what is still due (B-1520): the provincial tax of a
    PST province is self-assessed on the taxable lines whoever the vendor is (the self-assessment report counts it).
    ``abroad``: a supplier outside Canada, whose GST/HST not charged is paid at the border or self-assessed (B-2875)."""
    why = ("a supplier outside Canada not registered for GST/HST charges none: the GST/HST is paid at the border on "
           "goods (the customs entry), and self-assessed on services when it is due" if abroad
           else "a small supplier, no GST/HST number printed: no GST/HST is due")  # fmt: skip
    text = f"confirm it is exempt or zero-rated, or that the vendor is not registered for GST/HST ({why})"
    for provincial in [t for t in ("PST", "QST") if t in expected_types]:
        pname = tax_name(provincial, prov)
        if provincial == "QST":
            text += f"; the {pname} on taxable lines: {QST_NOT_CHARGED}"
        else:
            text += (f"; the {pname} is still due on its taxable lines: self-assess it "
                     f"({SELF_ASSESS_LAW.get(prov, 'the provincial act')}), unless they are marked exempt")  # fmt: skip
    return text


def _provincial_tax_due(check: _TaxCheck, expected_types: set[str], name: str, all_stated: bool) -> None:
    """A provincial tax due on lines the vendor did not charge it on (an out-of-province or unregistered vendor, or a
    line it missed), charged elsewhere on the invoice or not: self-assessed, line by line."""
    coding, prov = check.coding, check.prov
    for provincial in [t for t in ("PST", "QST") if t in expected_types and t not in check.not_charged | check.elected]:
        tips = untaxed_tips(coding, provincial, prov, check.setup.meals_gl_codes)  # (a tip bears none: T-30)
        due = [li for i, li in enumerate(coding.line_items)
               if i not in tips and tax_state(li, provincial, sorted(check.charged)) == DUE]  # fmt: skip
        if not due or all_stated:
            continue
        base = add_up(li.amount for li in due)
        pname = tax_name(provincial, prov)
        where = f"{_which_lines(due, all_of=coding.line_items)} ({base:,.2f}) of a supply in {name}"
        if provincial == "QST":  # B-718: a registrant generally owes nothing net
            message = (f"no QST charged on {where}: {QST_NOT_CHARGED}; mark the lines exempt from QST "
                       "if they are")  # fmt: skip
        else:
            message = (f"no {pname} charged on {where}: it is due, self-assess it "
                       f"({SELF_ASSESS_LAW.get(prov, 'the provincial act')}), or mark the lines exempt "
                       f"from {pname} if they are")  # fmt: skip
        check.add(WARNING, "PROVINCIAL_TAX_NOT_CHARGED", message)


def _hst_where_it_applies(check: _TaxCheck, expected_types: set[str], name: str) -> None:
    """HST missing where it applies, or charged where it does not."""
    charged, prov = check.charged, check.prov
    for missing in sorted(expected_types - charged):
        if missing == "HST" and "GST" not in charged and not charged <= _premium_types(check):  # (no HST on one)
            check.add(WARNING, "TAX_REGIME_MISMATCH", f"{name} is an HST province but no HST was charged")
    # Only the tax properly payable is claimable as an input tax credit (ETA s.169): HST charged where GST applies
    # is a risk to the claim, said apart (never booked otherwise).
    if "HST" in charged and "HST" not in expected_types and not _gst_under_hst(check):
        check.add(WARNING, "ITC_AT_RISK",
                  f"HST charged on a supply in {name}, where it is not payable: only the tax properly payable is "
                  "claimable (ETA s.169), so claim the GST part only or get a corrected invoice")  # fmt: skip
    # GST beside the HST on a line (18% in Ontario): the HST holds the federal part, so the GST is charged in error,
    # not claimable, and the HST was charged (B-2609).
    beside = "HST" in charged and any({"GST", "HST"} <= set(li.taxes_applied) for li in check.coding.line_items)
    if "GST" in charged and expected_types == {"HST"} and beside:
        check.add(WARNING, "ITC_AT_RISK",
                  f"GST charged beside the HST on a supply in {name}: the HST already holds the federal part, so the "
                  "GST is not payable and can't be claimed (ETA s.169): claim the HST only, or get a corrected "
                  "invoice")  # fmt: skip
    # GST alone where HST applies is no risk to the claim: the GST charged is claimable (B-717); the recipient stays
    # liable for the HST payable (s.165), not a s.218.1 self-assessment (B-721).
    elif "GST" in charged and expected_types == {"HST"}:
        hst = check.setup.rates.rate_for("HST", prov, check.on)
        rate = f" ({prov} {hst * 100:.4g}%)" if hst else ""
        check.add(WARNING, "HST_NOT_CHARGED",
                  f"the vendor should have charged HST{rate} on a supply in {name}; the GST is claimable. You "
                  "remain liable for the provincial part (ETA s.165): ask for a corrected invoice")  # fmt: skip


def _foreign_tax(check: _TaxCheck) -> None:
    """A non-Canadian tax charged beside Canada's (said with the regime when it is the only tax)."""
    if not nil(check.foreign) and (check.charged or not _taxes_together(check)):
        check.add(WARNING, "TAX_NON_CANADIAN",
                  f"non-Canadian tax of {check.foreign:.2f} charged (e.g. US sales tax); it is not recoverable here "
                  "and is added to the expense lines. Confirm it should have been charged")  # fmt: skip


def _exemptions_to_confirm(check: _TaxCheck) -> None:
    """A PST exemption inferred from the vendor charging the PST on other lines: a person confirms it (B-715). A
    provincial tax's exemption taken from the vendor's history (D-70): it saves typing, and a person still looks:
    never approved without one (``supplier.ALWAYS_A_PERSON``, D-80)."""
    from .line_tax import PROVINCIAL, STATED, exemption_to_confirm, tax_learned

    prov = check.prov
    for li in check.coding.line_items:
        inferred = exemption_to_confirm(li)
        if inferred:
            check.add(WARNING, "PST_EXEMPTION_TO_CONFIRM",
                      f"{inferred} exemption inferred (charged on the other lines, not this one): confirm it is "
                      f"exempt, or pick “not charged (self-assess)”", li.line_number)  # fmt: skip
    for li in check.coding.line_items:
        if not tax_learned(li):
            continue
        free = [t for t in PROVINCIAL if t in REGIME.get(prov, ()) and t not in li.taxes_applied
                and (li.tax_status in STATED or t in (li.tax_exempt or []))]  # fmt: skip
        if free:
            names = " and ".join(tax_name(t, prov) for t in free)
            check.add(INFO, "TAX_EXEMPTION_LEARNED",
                      f"{names} exemption learned from earlier approvals of this vendor's lines: confirm it applies "
                      "to this line", li.line_number)  # fmt: skip


def _registration_numbers(check: _TaxCheck) -> None:
    """Registration numbers needed to claim input tax credits: printed wrong, whatever the amount; missing, from the
    documentary threshold (``taxreturn.document_threshold``: $100 since 20 April 2021, $30 before; B-2486)."""
    from .taxreturn import document_threshold

    coding = check.coding
    needed = abs(coding.grand_total) >= document_threshold(coding.invoice_date)
    if check.charged & {"GST", "HST"}:
        number = coding.gst_hst_registration_number
        if not number.strip():
            if needed:
                check.add(WARNING, "GST_HST_NUMBER_MISSING",
                          "supplier GST/HST registration number not found (needed for ITC)")  # fmt: skip
        elif not valid_gst_number(number):
            check.add(WARNING, "GST_HST_NUMBER_FORMAT", "GST/HST number is not in the format 123456789RT0001")
        elif not gst_check_digit_ok(number):
            check.add(WARNING, "GST_NUMBER_CHECK_DIGIT",
                      "GST/HST number fails the CRA check digit: misread, mistyped or not a real number")  # fmt: skip
    if "QST" in check.charged:
        number = coding.qst_registration_number
        if not number.strip():
            if needed:
                check.add(WARNING, "QST_NUMBER_MISSING",
                          "supplier QST registration number not found (needed for ITR)")  # fmt: skip
        elif not valid_qst_number(number):
            check.add(WARNING, "QST_NUMBER_FORMAT", "QST number is not in the format 1234567890TQ0001")


def _tax_accounts(check: _TaxCheck, known_gl_codes: set[str] | None, erp_posts: frozenset[str]) -> None:
    """Every tax charged must have a GL treatment the user has set up. Non-Canadian tax (OTHER) too: set up to post
    to its own account, it would otherwise post to a blank GL. Meals (D-90): half the tax on a meals line is
    expensed, so which lines carry the tax decides how much (B-868). A recovered tax JD Edwards posts itself from
    the pay item (``erp_posts``) posts to no account of ours: a missing one is not asked for (B-2259)."""
    setup = check.setup
    for tax_type in sorted(check.posted):
        t = setup.treatment(tax_type)
        if t.needs_gl and not t.gl_code:
            if tax_type in erp_posts:
                continue
            check.add(ERROR, "TAX_GL_UNMAPPED", f"no GL account is set for {tax_type}: set it in GL accounts & tax")
        elif t.needs_gl and known_gl_codes is not None and t.gl_code not in known_gl_codes:
            check.add(
                ERROR,
                "TAX_GL_UNKNOWN",
                f"{tax_type} posts to GL account {t.gl_code}, which is not in your GL accounts: fix it in "
                "GL accounts & tax",
            )
    for tax_type in sorted(check.posted & set(MEALS_RESTRICTED)):
        if setup.treatment(tax_type).treatment != RECOVERABLE:
            continue
        tips = invoice_tips(check.coding, setup.meals_gl_codes)
        for number in meals_unsure(check.coding.line_items, tax_type, setup.meals_gl_codes, tips):
            check.add(WARNING, "MEALS_TAX_LINES",
                      f"meals line: the {tax_name(tax_type, check.prov)} is spread over lines not marked with it, so "
                      "the half not claimable is a guess. Confirm which lines carry the tax (each line's tax code)",
                      number)  # fmt: skip


def gap_lines(lines: list[Any], gap: float, tol: float, sign: int = 1) -> list[Any]:
    """The lines whose amount is ``gap`` (within ``tol``; ``sign`` -1 on a credit note, whose amounts are negative):
    the lines a tax that does not add up may be missing, or carry wrongly (the Tax check's too, ``taxmath``)."""
    return [li for li in lines if within(sign * li.amount, gap, tol) and not nil(li.amount)]


def _gap_line(lines: list[Any], gap: float, tol: float, sign: int = 1) -> Any:
    """The one line of ``gap_lines``, None when none or several are."""
    found = gap_lines(lines, gap, tol, sign)
    return found[0] if len(found) == 1 else None


# Where a provincial tax not collected by the vendor is self-assessed.
SELF_ASSESS_LAW = {"BC": "BC PSTA s.37 and s.49; Bulletins PST 310 and PST 501",
                   "SK": "The Provincial Sales Tax Act (SK)",
                   "MB": "The Retail Sales Tax Act (MB)", "QC": "the QST Act"}  # fmt: skip
# QST due and not charged: in law the buyer self-assesses it, but a registrant buying for its commercial activities
# claims it back as an input tax refund and generally owes nothing net (B-718).
QST_NOT_CHARGED = (
    "a QST registrant buying for its commercial activities generally owes nothing net; otherwise self-assess it "
    "(the QST Act)"
)
# Rates a province lawfully charges besides its general one: BC PST on short-term accommodation is 8% (BC, "PST on
# accommodation"; the MRDT beside it is a tax of its own), on liquor 10%.
LAWFUL_OTHER_RATES = {("PST", "BC"): (0.08, 0.1)}
ON_A_STAY = {("PST", "BC"): 0.08}  # of those, the rate on accommodation: lawful only on a stay (T-22)
MRDT_MOST = 0.03  # BC's Municipal and Regional District Tax on accommodation: up to 3% (T-22)
# Vancouver's Major Events MRDT beside it, 2.5% from 1 February 2023 to 31 January 2030 (T-22, B-3176)
MAJOR_EVENTS = (0.025, dt.date(2023, 2, 1), dt.date(2030, 1, 31))
# BC's PST and MRDTs on a stay are in the GST's base once together over 12% (T-22)
GST_ON_BC_TAXES_OVER = 0.12


def _bc_mrdt(check: _TaxCheck, tl: Any) -> bool:
    """Whether a tax line read as OTHER (no GST, HST, PST or QST) is BC's Municipal and Regional District Tax on
    accommodation (T-22): a provincial tax apart from the PST, not recoverable, so kept in the expense as a foreign tax
    is, but none to warn of (``is_mrdt``)."""
    return is_mrdt(check.coding, check.prov, check.on, tl)


def is_mrdt(coding: Any, prov: str, on: dt.date | None, tl: Any) -> bool:
    """Whether OTHER tax line ``tl`` of ``coding`` is BC's MRDT (T-22). On a supply in BC (``prov``): named BC at a
    rate it can have on ``on`` (3% at most, 5.5% while Vancouver's Major Events MRDT is in force: B-3176; a rate not
    read, worked out from the amount and its base), or from a supplier in Canada at the MRDT's rate or less beside the
    PST (charged on accommodation as the MRDT is)."""
    if prov != "BC" or tl.province not in ("BC", ""):
        return False
    abroad = coding.supplier_province == OUTSIDE_CANADA
    if tl.province == "BC":
        rate = _rate_of(tl)
        extra, start, end = MAJOR_EVENTS
        most = MRDT_MOST + (extra if on is not None and start <= on <= end else 0.0)
        return rate <= most + 0.0005  # (a rate worked out from rounded amounts)
    pst = any(t.tax_type == "PST" and not nil(t.tax_amount) for t in coding.tax_lines)
    return not abroad and pst and 0 < tl.rate <= MRDT_MOST + 1e-9


def _rate_of(tl: Any) -> float:
    """A tax line's rate: as read, else worked out from its amount and its base."""
    return tl.rate or (abs(tl.tax_amount / tl.taxable_amount) if tl.taxable_amount else 0.0)


def gst_on_bc_stay_taxes(coding: Any, prov: str) -> float:
    """The provincial taxes on a BC stay the GST is charged on as well (T-22): the PST on the accommodation (its 8%,
    ``ON_A_STAY``; liquor's 10% is no tax on the stay, B-3206) and the MRDTs printed, once their rates add up to more
    than BC's 12%, on a bill dated while the Major Events MRDT is in force (in the City of Vancouver; ETA s.154(2) and
    the Taxes, Duties and Fees (GST/HST) Regulations leave them out of the GST's base up to it). 0.0 when they do
    not, or on a supply elsewhere."""
    return add_up(t.tax_amount for t in _bc_stay_taxes(coding, prov))


def _bc_stay_taxes(coding: Any, prov: str) -> list[Any]:
    """The tax lines of ``gst_on_bc_stay_taxes``: none when the GST is not charged on them."""
    on = _invoice_date(coding)
    _extra, start, end = MAJOR_EVENTS
    if prov != "BC" or on is None or not start <= on <= end:
        return []
    stay = ON_A_STAY[("PST", "BC")]
    pst = [t for t in coding.tax_lines if t.tax_type == "PST" and t.province in ("BC", "") and not nil(t.tax_amount)
           and abs(_rate_of(t) - stay) <= 0.0005]  # fmt: skip
    mrdt = [t for t in coding.tax_lines
            if t.tax_type == "OTHER" and not nil(t.tax_amount) and is_mrdt(coding, prov, on, t)]  # fmt: skip
    if not pst or not mrdt or sum(_rate_of(t) for t in (*pst, *mrdt)) <= GST_ON_BC_TAXES_OVER + 1e-6:
        return []
    return [*pst, *mrdt]


def stay_tax_bases(coding: Any, prov: str) -> dict[str, float]:
    """{tax: its taxable amount} of each GST, HST or QST on a stay whose own taxes are in its base
    (``stay_taxes_in_base``: BC's, T-22; a lodging tax, T-28, T-29): the lines marked with it and those taxes, when
    its one line charged is their rate (a cent of rounding). What the voucher sends as the taxable amount, so JD
    Edwards' rate gives the tax charged."""
    out = {}
    for tax_type in ("GST", "HST", "QST"):
        kept = stay_taxes_in_base(coding, prov, tax_type)
        charged = [t for t in coding.tax_lines if t.tax_type == tax_type and not nil(t.tax_amount)]
        if not kept or len(charged) != 1:
            continue
        base = add_up([*(li.amount for li in coding.line_items if tax_type in li.taxes_applied), kept])
        if within(times(base, charged[0].rate), charged[0].tax_amount, CENT):
            out[tax_type] = base
    return out


def stay_taxes_in_base(coding: Any, prov: str, tax_type: str) -> float:
    """The taxes on a stay that ``tax_type`` (GST, HST or QST) is charged on too: BC's PST and MRDTs, for the GST
    (``gst_on_bc_stay_taxes``, T-22), and each lodging tax whose row puts it in that tax's base (``lodging_tax``:
    Toronto's municipal accommodation tax in the HST's, T-28; Quebec's tax on lodging in the GST's and the QST's,
    T-29). 0.0 when none is."""
    return add_up(t.tax_amount for t in _stay_taxes(coding, prov, tax_type))


def _stay_taxes(coding: Any, prov: str, tax_type: str) -> list[Any]:
    """The tax lines of ``stay_taxes_in_base``."""
    bc = _bc_stay_taxes(coding, prov) if tax_type == "GST" else []
    return [*bc, *(t for t in coding.tax_lines
                   if not nil(t.tax_amount) and (row := lodging_tax(coding, prov, t)) is not None
                   and tax_type in row.in_base)]  # fmt: skip


def stay_parts(coding: Any, tl: Any, places: int = 2, tips: Any = ()) -> dict[int, float] | None:
    """How a stay's own taxes are shared over its lines (B-3245), for ``tax_shares``: an OTHER line that is a tax on
    the stay (``stay_tax_name``) is on the stay's lines only (``_stay_lines``), one no table names on that GST's
    lines for it when a GST is charged on it, else on the lines its own taxable amount makes (``_unnamed_lines``):
    {their positions: 0.0}; a GST, HST or QST charged on the stay's own taxes too (``stay_taxes_in_base``) takes the
    part on them from the lines they are on: {position: that line's share of those taxes}, added to its amount. None
    for any other tax line, or when the stay's lines can't be told (shared by the lines' amounts, as before)."""
    prov, on = place_of_supply(coding), _invoice_date(coding)
    if tl.tax_type == "OTHER":
        if nil(tl.tax_amount):
            return None
        if not stay_tax_name(coding, prov, on, tl):  # (one no table names: on its own lines, B-3311, B-3333)
            return _unnamed_lines(coding, prov, tl)
        stay = _stay_lines(coding, tl)
        return None if stay is None else dict.fromkeys(stay, 0.0)
    taxes = _stay_taxes(coding, prov, tl.tax_type) if tl.tax_type in ("GST", "HST", "QST") else []
    unnamed = _unnamed_in_base(coding, tl, taxes) if tl.tax_type in ("GST", "HST", "QST") else []
    if not taxes and not unnamed:
        return None
    parts: dict[int, float] = {}
    for t, own in [*((t, stay_parts(coding, t, places, tips)) for t in taxes), *unnamed]:
        for i, share in tax_shares(coding.line_items, t, places, coding.tax_lines, tips, own):
            parts[i] = add_up([parts.get(i, 0.0), share])
    return parts


def _unnamed_lines(coding: Any, prov: str, tl: Any) -> dict[int, float] | None:
    """The lines of OTHER tax line ``tl``, one no table names, as ``stay_parts`` gives them: when a GST, HST or QST is
    charged on it too (``_unnamed_in_base``), the lines that GST's part on it goes to, so the tax and the GST on it
    are on the same lines (B-3311); else the one set of lines its own taxable amount makes (``_stay_lines``, B-3333:
    a levy on the room outside the GST's base). None when neither tells (shared by the lines' amounts, as before)."""
    for t in coding.tax_lines:
        if t.tax_type in ("GST", "HST", "QST") and not nil(t.tax_amount):
            for other, own in _unnamed_in_base(coding, t, _stay_taxes(coding, prov, t.tax_type)):
                if other is tl:
                    return dict(own)
    lines = _stay_lines(coding, tl, worded=False)
    return None if lines is None else dict.fromkeys(lines, 0.0)


def _unnamed_in_base(coding: Any, tl: Any, named: list[Any]) -> list[tuple[Any, dict[int, float]]]:
    """The OTHER taxes the GST, HST or QST line ``tl`` is charged on too that no table names (``named``: those it
    does), each with its lines as ``stay_parts`` gives them: when the taxable amount ``tl`` prints is its lines' and
    the named taxes', and these taxes' to the cent, each on the one set of lines its own taxable amount makes. So a
    line beside them (a meal on a stay's bill) takes the tax on its own amount, not a part of theirs. None else."""
    marked = [li.amount for li in coding.line_items if tl.tax_type in li.taxes_applied]
    if not marked or nil(tl.taxable_amount):
        return []
    gap = add_up([tl.taxable_amount, -add_up(marked), -add_up(t.tax_amount for t in named)])
    others = [t for t in coding.tax_lines if t.tax_type == "OTHER" and not nil(t.tax_amount)
              and not any(t is n for n in named)]  # fmt: skip
    if nil(gap) or not others or not within(add_up(t.tax_amount for t in others), gap, CENT):
        return []
    out = []
    for t in others:
        lines = _stay_lines(coding, t, worded=False)
        if lines is None:
            return []
        out.append((t, dict.fromkeys(lines, 0.0)))
    return out


def _stay_lines(coding: Any, tl: Any, worded: bool = True) -> list[int] | None:
    """The positions of the lines a tax on a stay is charged on: the one set of lines whose amounts make its taxable
    amount (to the cent), else (``worded``) the lines that say they are the stay (``_STAY``); None when neither
    tells."""
    from .line_tax import subset_solutions
    from .taxmath import MAX_RATE_LINES

    lines = coding.line_items
    if not nil(tl.taxable_amount) and len(lines) <= MAX_RATE_LINES:
        found, total = subset_solutions([in_cents(li.amount) for li in lines], in_cents(tl.taxable_amount), 0, cap=2)
        if total == 1 and found[0].lines:
            return sorted(found[0].lines)
    if not worded:
        return None
    said = [i for i, li in enumerate(lines) if _STAY.search(str(li.description or ""))]
    return said or None


# Taxes on a stay that are inside the GST/HST and QST base, by province, rate and dates (T-28, T-29).
LODGING_TAXES_PATH = DEFAULT_RATES_PATH.parent / "lodging_taxes.csv"
# A folio is dated when the stay ends: a rate in force up to these days before its date may still be the stay's.
STAY_BILLED_WITHIN = 30


@dataclass(frozen=True)
class LodgingTax:
    """A row of ``LODGING_TAXES_PATH``: a tax on a stay, its province and rate from ``start`` to ``end`` (none: still
    in force), and the taxes (GST, HST, QST) charged on it too (``in_base``)."""

    name: str
    province: str
    rate: float
    start: dt.date
    end: dt.date | None
    in_base: frozenset[str]


def lodging_taxes() -> tuple[LodgingTax, ...]:
    """The rows of ``LODGING_TAXES_PATH``: a few, read only for a tax line on a stay (as ``premium_taxes``)."""
    from ..core.csvio import parse_date, read_csv_rows

    rows = []
    for n, row in enumerate(read_csv_rows(LODGING_TAXES_PATH), start=2):  # row 1 is the header
        where = f"{LODGING_TAXES_PATH} row {n}"
        end = (row.get("effective_to") or "").strip()
        rows.append(LodgingTax(str(row.get("tax") or "").strip(), str(row.get("province") or "").strip().upper(),
                               float(row.get("rate") or 0), parse_date(row.get("effective_from") or "", where),
                               parse_date(end, where) if end else None,
                               frozenset(str(row.get("in_base") or "").upper().split())))  # fmt: skip
    return tuple(rows)


def lodging_tax(coding: Any, prov: str, tl: Any) -> LodgingTax | None:
    """The lodging tax (``lodging_taxes``) OTHER tax line ``tl`` is: on a supply in its province (``prov``; the line
    names it, or none) from a supplier in Canada, on a bill that is a stay (its supplier or a line says so,
    ``_STAY``, or its own taxable amount is one set of some of the bill's lines, ``_stay_lines``: B-3331), at its
    rate (as read, else worked out from its amount and base) in force on the invoice date or up to
    ``STAY_BILLED_WITHIN`` days before. None otherwise (T-28, T-29)."""
    on = _invoice_date(coding)
    if tl.tax_type != "OTHER" or on is None or not prov or tl.province not in (prov, ""):
        return None
    if coding.supplier_province == OUTSIDE_CANADA:
        return None
    rate, earliest = _rate_of(tl), on - dt.timedelta(days=STAY_BILLED_WITHIN)
    row = next((row for row in lodging_taxes() if row.province == prov and abs(row.rate - rate) <= 0.0005
                and row.start <= on and (row.end is None or earliest <= row.end)), None)  # fmt: skip
    if row is None or _STAY.search(_bill_words(coding)):
        return row
    lines = _stay_lines(coding, tl, worded=False)  # (some of the lines: one on every line says nothing of a stay)
    return row if lines is not None and len(lines) < len(coding.line_items) else None


def _unexplained(lines: list[Any], tax_type: str, tax: float, rate: float, name: str) -> tuple[str, bool]:
    """(what to say, explained) of a tax no single line explains: a choice of the lines can make it (the lines
    marked are wrong, not the vendor: B-714), or none can (the vendor's arithmetic; a recoverable tax charged in error
    can't be claimed, ETA s.169: never said of PST, which is not recoverable)."""
    from .line_tax import can_explain

    explained = can_explain([li.amount for li in lines], tax, rate)
    if explained:
        return f": the lines marked don't make the {name} charged ({tax:,.2f}), pick which lines carry {name}", True
    if explained is None:
        return f": check which lines carry {name}, or the {name} the vendor charged", True
    claim = " (tax charged in error can't be claimed)" if tax_type in ("GST", "HST", "QST") else ""
    return f": the {name} charged looks wrong, ask the vendor for a corrected invoice{claim}", False


def _which_lines(lines: list[Any], all_of: list[Any] | None = None) -> str:
    if all_of is not None and len(lines) == len(all_of) and len(lines) > 1:
        return "every line"
    numbers = [str(li.line_number) for li in lines]
    return f"line {numbers[0]}" if len(numbers) == 1 else f"lines {', '.join(numbers)}"


def short(text: Any, size: int = 32) -> str:
    """``text`` on one line, cut to ``size`` characters with "…" (a line's description in a finding)."""
    text = " ".join(str(text or "").split())
    return text if len(text) <= size else text[: size - 1].rstrip() + "…"


def tax_name(tax_type: str, province: str = "") -> str:
    """A tax as said there: PST is RST in Manitoba, OTHER is a foreign tax (``line_tax.tax_name``)."""
    from .line_tax import tax_name as name

    return name(tax_type, province)


def tax_state(line: Any, tax_type: str, charged: Any = ()) -> str:
    from .line_tax import tax_state as state

    return state(line, tax_type, charged)


DUE, NOT_DUE = "due", "not_due"  # line_tax's states of a tax on a line


def follow_supply(
    taxes: list[dict[str, Any]], province: str, on: dt.date | None = None, rates: TaxRateTable | None = None
) -> list[dict[str, Any]]:
    """The review screen's tax rows once the place of supply is changed to ``province`` (B-935): a provincial tax row
    (HST, PST, QST) put in another province only as the place of supply was then, whose rate is the one levied in
    the new province, is that province's ("PST ON 7%" with Manitoba: RST MB 7%). A rate the new province does not levy
    stays as charged, for the tax check to say (HST 13% on a BC supply). Rows as given otherwise; ``rates``: the rate
    table (the data folder's by default)."""
    if province not in PROVINCES:
        return taxes
    table = rates or TaxRateTable.load()
    out = []
    for row in taxes:
        row = dict(row)
        kind = str(row.get("tax_type") or "").upper()
        if kind in ("HST", "PST", "QST") and str(row.get("province") or "") != province:
            try:
                rate = float(row.get("rate_pct") or 0) / 100
            except (TypeError, ValueError):
                rate = 0.0
            levied = table.rate_for(kind, province, on)
            if levied is not None and rate and abs(levied - rate) < 1e-6:
                row["province"] = province
        out.append(row)
    return out


# --- GL distribution --------------------------------------------------------------------------


def currency_places(currency: str | None) -> int:
    """Decimal places of an amount in this currency: 0 for the yen and the like, else 2."""
    return 0 if str(currency or "").strip().upper() in ZERO_DECIMAL_CURRENCIES else 2


def build_gl_distribution(coding: Any, setup: TaxSetup) -> list[dict[str, Any]]:
    """Posting lines that add up to the grand total (what the ERP voucher would contain). Tax spread over the
    lines is spread in whole units for a currency without cents (the yen), so each line posts as printed."""
    places = currency_places(getattr(coding, "currency", ""))
    entries: dict[int, dict[str, Any]] = {}  # keyed by position: line numbers may repeat
    for idx, li in enumerate(coding.line_items):
        entries[idx] = {
            "kind": "expense",
            "line_number": li.line_number,
            "gl_code": li.predicted_gl_code,
            "cost_center": li.predicted_cost_center,
            "description": li.description,
            "net_amount": half_up(li.amount),
            "non_recoverable_tax": 0.0,
            "amount": half_up(li.amount),
        }
    tax_entries = []
    tips = invoice_tips(coding, setup.meals_gl_codes)
    for position, tl in enumerate(coding.tax_lines):
        if nil(tl.tax_amount):
            continue
        t = setup.treatment(tl.tax_type)
        label = f"{tl.tax_type}{' ' + tl.province if tl.province else ''} {tl.rate * 100:.6g}%"  # QST 9.975%
        stay = stay_parts(coding, tl, places, tips)  # a stay's own taxes on its lines (B-3245)
        if t.treatment == EXPENSE_TO_LINE and coding.line_items:
            for idx, share in tax_shares(coding.line_items, tl, places, coding.tax_lines, tips, stay):  # a tip: none
                e = entries[idx]
                e["non_recoverable_tax"] = half_up(e["non_recoverable_tax"] + share)
                e["amount"] = half_up(e["amount"] + share)
            continue
        moved = 0.0
        parts: list[tuple[dict[str, Any], float]] = []
        if t.treatment == RECOVERABLE and tl.tax_type in MEALS_RESTRICTED and setup.meals_gl_codes:
            for idx, part in meals_parts(coding.line_items, tl, setup.meals_gl_codes, places, coding.tax_lines, tips,
                                         stay):  # fmt: skip
                e = entries[idx]
                e["non_recoverable_tax"] = half_up(e["non_recoverable_tax"] + part)
                e["amount"] = half_up(e["amount"] + part)
                e["meals_tax"] = half_up(e.get("meals_tax", 0.0) + part)
                moved = half_up(moved + part)
                parts.append((e, part))
        claimed = half_up(tl.tax_amount - moved)
        if moved and nil(claimed):
            # A cent of tax on a meal: nothing left to claim, so no tax entry. The meals lines keep which tax line
            # their part came from, for the sales-tax report (``taxreturn.meals_by_tax_line``, B-893).
            for e, part in parts:
                held = e.setdefault("meals_tax_lines", {})
                held[str(position)] = half_up(held.get(str(position), 0.0) + part)
            continue
        entry = {
            "kind": "tax",
            "line_number": None,
            "gl_code": t.gl_code,
            "cost_center": "",
            "description": f"{label} ({'recoverable' if t.treatment == RECOVERABLE else 'non-recoverable'}"
            + (", less 50% on meals" if moved else "")
            + ")",
            "net_amount": 0.0,
            "non_recoverable_tax": half_up(tl.tax_amount) if t.treatment != RECOVERABLE else 0.0,
            "amount": claimed,
        }
        if moved:  # the half of this tax line's tax on meals that is expensed instead (D-90)
            entry.update(meals_tax=moved, tax_line=position)
        tax_entries.append(entry)
    return [*entries.values(), *tax_entries]


# --- Meals and entertainment: 50% of the tax claimable (D-90) ------------------------------------------------------

# ITA s.67.1 limits meals and entertainment to 50%, and ETA s.236 claws back half the GST/HST input tax credits on
# them (Quebec's QST Act does the same for the QST input tax refunds). PST is never recoverable: nothing to halve.
MEALS_RESTRICTED = ("GST", "HST", "QST")
# Kept whole (ITA s.67.1(2), CRA Memorandum 8.2 paras 60-63): a meal billed to a client, a staff event, and meals at a
# remote or special work site (a construction camp's catering, T-05), each coded to an account not marked meals.
MEALS_NOTE = ("Meals: 50% of the {taxes} is claimable. Billed to a client, a staff event, or meals at a remote or "
              "special work site (a camp)? Use the other account.")  # fmt: skip
# A tip or gratuity line: a voluntary tip is not taxed, so none of the tax printed is on it. Its words alone don't make
# one ("Excel tips workshop", "Pipette tips for lab", "Tip fee at landfill"): the invoice it is on does (``tip_lines``),
# and a gratuity the bill taxes is a service charge, taxed as the meal is (CRA Notice 340; T-06: ``_taxed_charge``).
_TIP = re.compile(r"\b(tips?|gratuit(?:y|ies|[ée]s?)|pourboires?|thank\s*you|merci)\b", re.I)
# A stay, as its supplier's name or one of its lines says (a tip's bill, BC's PST on accommodation: T-22).
_STAY_WORDS = (
    r"h[ôo]tels?|motels?|inns?|auberges?|lodges?|resorts?|accommodations?|lodging|h[ée]bergement"
    r"|room\s+(?:charge|rate|service)|\d+\s+nights?"
    r"|chambres?(?!\s+de\s+commerce)|nuit[ée]es?|\d+\s+nuits?|s[ée]jours?"  # a French folio (B-3331)
)
_STAY = re.compile(rf"(?i)\b(?:{_STAY_WORDS})\b")
# An invoice that takes tips, as its supplier's name or one of its lines says: a meal, a stay, a ride or a personal
# service. Not a driver, a delivery, hair, nails or a room alone: a supplies invoice says those too.
_TAKES_TIPS = re.compile(
    r"(?i)\b(?:restaurants?|resto|bistro|brasserie|caf[ée]s?|d[îi]ners?|grill|pubs?|taverne?s?|eatery|pizzeria"
    r"|steakhouse|sushi|pizzas?|burgers?|catering|caterer|traiteur|banquets?|buffet|breakfasts?|brunch|lunch(?:es|eon)?"
    r"|dinners?|d[ée]jeuners?|suppers?|soupers?|meals?|repas|food|drinks?|boissons?|beers?|bi[èe]res?|wines?"
    r"|cocktails?|appeti[sz]ers?|entr[ée]es?|desserts?|bar\s+tab|open\s+bar|large\s+party|party\s+of\s+\d+"
    r"|" + _STAY_WORDS + r"|housekeeping|bellhops?|bell\s*(?:man|men|staff)|valet|concierge"
    r"|porters?|taxis?|uber|lyft|limo(?:usine)?s?|chauffeurs?|shuttles?|fares?|rides?|livreurs?|salons?|spas?"
    r"|barber(?:shop)?s?|haircuts?|stylists?|coiffure|coiffeur|massages?|manicures?|pedicures?|tours?|guided"
    r"|excursions?|instructors?|movers)\b"
)


def meals_note(province: str) -> str:
    """The review screen's note on a line coded to a meals account."""
    return MEALS_NOTE.format(taxes="GST and QST" if province == "QC" else "GST/HST")


def is_meals(gl_code: Any, meals_gl_codes: Any) -> bool:
    return bool(meals_gl_codes) and str(gl_code or "").strip() in meals_gl_codes


def half_down(amount: float, places: int = 2) -> float:
    """Half of ``amount``, cut (toward zero) to the cent: the claim is never more than half the tax."""
    from decimal import ROUND_DOWN, Decimal

    unit = Decimal(1).scaleb(-places)
    return float((Decimal(str(amount)) / 2).quantize(unit, rounding=ROUND_DOWN))


def tax_shares(lines: list[Any], tax_line: Any, places: int = 2, tax_lines: Any = (), tips: Any = (),
               stay: dict[int, float] | None = None) -> list[tuple[int, float]]:  # fmt: skip
    """(line position, its share of ``tax_line``'s tax): spread over the lines that carry it, the tip lines (``tips``,
    their positions: ``invoice_tips``) left out (a voluntary tip is not taxed), in cents. A tax kept in the expense is
    added to the lines by these shares (``build_gl_distribution``, B-2169), and the JD Edwards pay items take the
    same (B-867; a pay item per line, by the same rule, B-1889). ``tax_lines``, the invoice's: a tax printed at two
    rates or for two provinces is spread over the lines its rate was charged on, when their amounts tell which
    (``taxmath._lines_of_each_rate``, B-2482). ``stay``: a stay's own taxes' parts (``stay_parts``, B-3245): a tax on
    the stay on its lines only, a tax on those taxes too by the lines' amounts and their parts of them."""
    items = list(enumerate(lines))
    tax_type = tax_line.tax_type
    # The lines whose tax code carries it; none marked: the lines not marked exempt, zero-rated or out of scope
    # (never spread onto a line that says it carries no tax), else every line.
    targets = (
        [(i, li) for i, li in items if tax_type in li.taxes_applied]
        or [(i, li) for i, li in items if tax_state(li, tax_type) != NOT_DUE]
        or items
    )
    own = _lines_of_its_rate(lines, tax_line, tax_lines)
    if own is not None:
        targets = [(i, lines[i]) for i in own]
    if stay is not None and tax_type == "OTHER":
        targets = [(i, lines[i]) for i in sorted(stay)]
    untipped = [(i, li) for i, li in targets if i not in tips]
    targets = untipped or targets
    extra = stay or {}
    shares = split(tax_line.tax_amount, [add_up([li.amount, extra.get(i, 0.0)]) for i, li in targets], places)
    return [(idx, share) for (idx, _li), share in zip(targets, shares, strict=True)]


def _lines_of_its_rate(lines: list[Any], tax_line: Any, tax_lines: Any) -> list[int] | None:
    """The positions of the lines ``tax_line`` was charged on, when its tax is printed at two rates or for two
    provinces among ``tax_lines`` and the lines marked with it tell which (the Tax check's rule); else None."""
    from .taxmath import _lines_of_each_rate, _rate_groups

    groups = _rate_groups([t for t in tax_lines if t.tax_type == tax_line.tax_type])
    if len(groups) < 2:
        return None
    marked = [i for i, li in enumerate(lines) if tax_line.tax_type in li.taxes_applied]
    told = _lines_of_each_rate(lines, marked, groups)
    if told is None:
        return None
    return next((mine for taxes, mine in zip(groups, told, strict=True) if any(t is tax_line for t in taxes)), None)


def tip_lines(lines: list[Any], vendor: str = "", meals_gl_codes: Any = (), tax: float = 0.0,
              tax_lines: Any = ()) -> frozenset[int]:  # fmt: skip
    """The positions of the tips among an invoice's ``lines`` (D-310): a line whose words say tip or gratuity
    (``_TIP``), not a count of something at a price, on an invoice that takes tips (a line coded to a meals account,
    or the supplier's name ``vendor`` or a line saying a meal, a stay, a ride or a personal service: ``_TAKES_TIPS``);
    on another, only after the other lines of its bill and a whole 10 to 25% of them, before the tax printed on them
    or with it (``_bill``: the invoice's lines and ``tax``, or on an expense claim its receipt's). Never a gratuity
    the bill taxes, as the invoice's ``tax_lines`` say (``_taxed_charge``, T-06)."""
    texts = [str(getattr(li, "description", "") or "") for li in lines]
    worded = {i for i, text in enumerate(texts) if _TIP.search(text) and not _counted(lines[i])}
    worded -= {i for i in worded if _taxed_charge(lines, texts, worded, i, tax_lines)}
    if not worded:
        return frozenset()
    if any(is_meals(getattr(li, "predicted_gl_code", ""), meals_gl_codes) for li in lines) or any(
        _TAKES_TIPS.search(text) for text in (vendor, *texts)
    ):
        return frozenset(worded)
    tips = set()
    for i in worded:
        bill, taxed = _bill(lines, texts, i, tax)
        others = [k for k in bill if k not in worded]
        before = add_up(lines[k].amount for k in others)
        if others and i > others[-1] and _a_share(lines[i].amount, (in_cents(before), in_cents(before + taxed))):
            tips.add(i)
    return frozenset(tips)


# A line of an expense claim: its receipt's merchant, then the line ("Cedarline Kitchen & Bar: Tip", D-216).
_OF_RECEIPT = re.compile(r"[^:]+: ")


def _bill(lines: list[Any], texts: list[str], i: int, tax: float) -> tuple[range, float]:
    """The positions of the lines a tip at ``i`` would be on and the tax printed on them: on an expense claim, its
    receipt's (the lines in a row named with its merchant, ``claim.claim_coding``) and the tax read on them
    (``LineItem.taxes_read``); else every line of the invoice and ``tax``."""
    named = _OF_RECEIPT.match(texts[i])
    if named:
        start, end = i, i + 1
        while start and texts[start - 1].startswith(named.group()):
            start -= 1
        while end < len(texts) and texts[end].startswith(named.group()):
            end += 1
        if 1 < end - start < len(texts):
            read = [v for k in range(start, end) for v in (getattr(lines[k], "taxes_read", None) or {}).values()]
            return range(start, end), add_up(read)
    return range(len(lines)), tax


# Tip-worded lines on one bill tried together at most (2**8 ways); more (a lab's "Pipette tips" lines), one at a time.
_MOST_WORDED_TOGETHER = 8


def _taxed_charge(lines: list[Any], texts: list[str], worded: set[int], i: int, tax_lines: Any) -> bool:
    """Whether the tip-worded line at ``i`` is a service charge its bill taxes, not a voluntary tip (T-06): a gratuity
    the bill imposes or suggests ("15% for parties of 12") is consideration for the meal and taxed with it, a voluntary
    one is not (CRA Notice 340; Revenu Quebec, Tips and service charges). Told by the arithmetic, never by its words:
    a tax printed on its bill (``_printed``) is not its rate on the bill's other lines that may carry it (not marked
    exempt, zero-rated or out of scope from it) and is its rate on them and this one, alone or with the bill's other
    tip-worded lines (a banquet's gratuities on food and on drinks). When two ways of the tip-worded lines make it and
    this line is in one only (two equal gratuities, one taxed), the arithmetic can't say: a tip, as before (B-3102)."""
    bill, _ = _bill(lines, texts, i, 0.0)
    printed = _printed(lines, bill, tax_lines)
    mine = [k for k in bill if k in worded]
    if len(mine) == len(bill) or not printed:
        return False

    others = {kind: [lines[k].amount for k in bill if k not in worded and tax_state(lines[k], kind) != NOT_DUE]
              for kind, _, _ in printed}  # fmt: skip

    def on(kind: str, rate: float, tax: float, added: tuple[int, ...]) -> bool:  # once on the sum, or line by line
        amounts = [*others[kind], *(lines[k].amount for k in added)]
        return tax_right(tax, (times(add_up(amounts), rate), add_up(times(a, rate) for a in amounts)))

    # Each tax on its own: BC's PST on the wine alone says nothing of the GST on the food and the gratuity.
    unexplained = [printed_tax for printed_tax in printed if not on(*printed_tax, ())]
    sizes = range(1, len(mine) + 1) if len(mine) <= _MOST_WORDED_TOGETHER else (1,)
    ways = [way for n in sizes for way in combinations(mine, n) if any(on(*t, way) for t in unexplained)]
    return bool(ways) and all(i in way for way in ways)


def _printed(lines: list[Any], bill: range, tax_lines: Any) -> list[tuple[str, float, float]]:
    """(kind, rate, tax) of each tax printed on a ``bill`` (``_bill``): the invoice's ``tax_lines``; on an expense
    claim's receipt, the tax of each kind read on its lines (``LineItem.taxes_read``) at the claim's one rate of that
    kind."""
    charged = [(str(getattr(t, "tax_type", "")), float(getattr(t, "rate", 0) or 0),
                float(getattr(t, "tax_amount", 0) or 0)) for t in tax_lines]  # fmt: skip
    if len(bill) == len(lines):
        return [(kind, rate, tax) for kind, rate, tax in charged if rate > 0 and not nil(tax)]
    rates: dict[str, set[float]] = {}
    for kind, rate, _ in charged:
        rates.setdefault(kind, set()).add(rate)
    read: dict[str, float] = {}
    for k in bill:
        for kind, tax in (getattr(lines[k], "taxes_read", None) or {}).items():
            read[kind] = add_up([read.get(kind, 0.0), tax or 0.0])
    return [(kind, min(rates[kind]), tax) for kind, tax in read.items()
            if len(rates.get(kind, ())) == 1 and min(rates[kind]) > 0 and not nil(tax)]  # fmt: skip


def invoice_tips(coding: Any, meals_gl_codes: Any = ()) -> frozenset[int]:
    """``tip_lines`` of an invoice (``InvoiceCoding``): the same tips for its posting, its Tax check and its voucher."""
    return tip_lines(coding.line_items, coding.vendor_name, meals_gl_codes, coding.tax_total, coding.tax_lines)


# Where a tip (``tip_lines``: a gratuity the bill does not tax) is confirmed to bear no provincial tax, so none is
# self-assessed on it (T-06, T-30): the QST (Revenu Quebec: a voluntary tip is not taxable), BC's PST (a gratuity, even
# a mandatory one, is not part of the purchase price) and Manitoba's RST (a gratuity shown on the bill is not part of
# the selling price). Saskatchewan's PST: its own word not found, its tips still counted.
TIPS_UNTAXED = {"QST": None, "PST": frozenset({"BC", "MB"})}  # None: in every province it is levied in
# The taxes that still take a gratuity the bill imposes, as a service charge (T-06: the QST, Revenu Quebec), and the
# words that say a tip line was imposed (B-3252).
IMPOSED_TIPS_TAXED = frozenset({"QST"})
_IMPOSED = re.compile(
    r"(?i)\b(?:mandatory|automatic(?:ally)?|auto[-\s]?grat\w*|obligatoires?|automatiques?|automatiquement"
    r"|impos[ée]e?s?|party\s+of\s+\d+|groupe?s?\s+de\s+\d+)\b"
)


def untaxed_tips(coding: Any, tax_type: str, prov: str, meals_gl_codes: Any = ()) -> frozenset[int]:
    """The positions of the tips (``invoice_tips``) that bear no ``tax_type`` in province ``prov`` (``TIPS_UNTAXED``,
    T-30): left out of what that tax is due on and not charged. Under a tax that takes a gratuity the bill imposes
    (``IMPOSED_TIPS_TAXED``), a tip whose words say it was imposed (``_IMPOSED``) is not one of them (B-3252); under
    one that leaves even an imposed gratuity out (BC's PST, Manitoba's RST), a gratuity the bill taxes with the GST is
    (``imposed_gratuities``, B-3334, B-3336)."""
    if tax_type not in TIPS_UNTAXED or (TIPS_UNTAXED[tax_type] is not None and prov not in TIPS_UNTAXED[tax_type]):
        return frozenset()
    tips = invoice_tips(coding, meals_gl_codes)
    if tax_type not in IMPOSED_TIPS_TAXED:
        return tips | imposed_gratuities(coding.line_items, coding.vendor_name, meals_gl_codes, coding.tax_total)
    return frozenset(i for i in tips if not _IMPOSED.search(str(coding.line_items[i].description or "")))


# A tip or gratuity by its words alone: a thank-you is none (B-3336).
_GRATUITY = re.compile(r"\b(tips?|gratuit(?:y|ies|[ée]s?)|pourboires?)\b", re.I)


def imposed_gratuities(lines: list[Any], vendor: str = "", meals_gl_codes: Any = (),
                       tax: float = 0.0) -> frozenset[int]:  # fmt: skip
    """The positions of the gratuities a bill imposes and taxes with the GST (T-06) that BC's PST and Manitoba's RST
    still leave out of the price (T-30, B-3334): a tip-worded line ``tip_lines`` takes but for the tax on it, that says
    tip or gratuity (``_GRATUITY``: a thank-you or a merci is none) and is a whole 10 to 25% of the rest of its bill,
    as a set percent is (``_a_share``). A line that is neither stays in the PST's base, as before (B-3336)."""
    texts = [str(getattr(li, "description", "") or "") for li in lines]
    found = set()
    for i in tip_lines(lines, vendor, meals_gl_codes, tax):
        if not _GRATUITY.search(texts[i]):
            continue
        bill, taxed = _bill(lines, texts, i, tax)
        before = add_up(lines[k].amount for k in bill if k != i and not _TIP.search(texts[k]))
        if _a_share(lines[i].amount, (in_cents(before), in_cents(before + taxed))):
            found.add(i)
    return frozenset(found)


def _counted(line: Any) -> bool:
    """Whether ``line`` is a count of something at a price (3 x 12.00), as a purchase may be and a tip never is."""
    quantity = float(getattr(line, "quantity", 0) or 0)
    return abs(quantity) > 1 and within(quantity * float(getattr(line, "unit_price", 0) or 0), line.amount, CENT)


def _a_share(amount: float, bases: tuple[int, ...]) -> bool:
    """Whether ``amount`` is a whole 10 to 25% of one of ``bases`` (in cents), to the cent: a tip on a bill."""
    cents = in_cents(amount)
    return any(base and abs(100 * cents - pct * base) <= 100 for base in bases for pct in range(10, 26))


def meals_parts(lines: list[Any], tax_line: Any, meals_gl_codes: Any, places: int = 2, tax_lines: Any = (),
                tips: Any = (), stay: dict[int, float] | None = None) -> list[tuple[int, float]]:  # fmt: skip
    """(line position, the tax not claimable) of each meals line for one recoverable tax line: half of each meals
    line's share (``tax_shares``), rounded so the claim is never more than half, is not claimable."""
    if not any(is_meals(getattr(li, "predicted_gl_code", ""), meals_gl_codes) for li in lines):
        return []
    out = []
    for idx, share in tax_shares(lines, tax_line, places, tax_lines, tips, stay):
        if is_meals(lines[idx].predicted_gl_code, meals_gl_codes) and not nil(share):
            out.append((idx, half_up(share - half_down(share, places))))
    return out


def meals_unsure(lines: list[Any], tax_type: str, meals_gl_codes: Any, tips: Any = ()) -> list[int]:
    """The meals lines' numbers whose share of ``tax_type`` is a guess (B-868): no line is marked with that tax, so it
    is spread over every line not marked as carrying none, and other lines (not meals, not a tip) are among them. A
    zero-rated line left unmarked (groceries) would take part of the tax, and less of it would be expensed."""
    if not any(is_meals(getattr(li, "predicted_gl_code", ""), meals_gl_codes) for li in lines):
        return []
    if any(tax_type in li.taxes_applied for li in lines):
        return []
    open_lines = [li for i, li in enumerate(lines) if tax_state(li, tax_type) != NOT_DUE and i not in tips]
    meals = [li for li in open_lines if is_meals(li.predicted_gl_code, meals_gl_codes)]
    others = [li for li in open_lines if not is_meals(li.predicted_gl_code, meals_gl_codes)]
    return [li.line_number for li in meals] if meals and others else []
