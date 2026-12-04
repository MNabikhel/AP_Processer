"""Is AP Coder's JD Edwards E1 data layer ready for a pilot: the vouchers it keys, the files it loads and a pull of
JD Edwards' tables, end to end on made-up data.

1. **The tax cases**: one table (``CASES``) of every way a voucher's taxes are keyed, each over both outputs to the
   cent: the keying sheet (``jde_keying.vouchers``: tax area, code, tax amount, taxable, each G/L line, the check
   line, the notes or the hold) and the batch files (``jde_zfiles.voucher_rows``: the pay item's gross, taxable,
   non-taxable, tax and non-recoverable amounts, document type, terms code, offset class, currency columns, and the
   sum of the G/L lines). A case that is held says its check code, and no batch file holds it. The identity each
   code's amounts must satisfy (Oracle's, J-07, J-31 to J-37) is asserted apart from the figures
   (``test_each_tax_case_keeps_its_codes_identity``).
2. **The import cases**: each kind of row the readers must keep or leave out, through the real importer.
3. **A pull in parts**: the made-up company's tables as CSV parts loaded by ``jde import``.

Every company, supplier, tax area, order and amount here is made up; the rates and the dates of a rate change are the
law's (T-01, T-05, T-07, T-08, T-14). Each expected value was worked out by hand from docs/JDE_E1_FACTS.md and
docs/TAX_LAW_FACTS.md."""

from __future__ import annotations

import dataclasses
import datetime as dt
import json
import random
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import pytest

from ap_coder.coding.tax import OUTSIDE_CANADA, check_taxes
from ap_coder.core.schema import COMPANY_TAX, PROGRESS_BILLING, InvoiceCoding
from ap_coder.core.store import Store
from ap_coder.erp import jde, jde_keying, jde_prototype, jde_review, jde_settings, jde_voucher, jde_zfiles
from ap_coder.ops import jde_loads
from tests.erp.test_jde_gl_mode import _setup, coded, doc, line, tl
from tests.erp.test_jde_tax_areas import SUITE_F4008, f4008, qst_kept

SUPPLIER, GROUP = "10023", "20001"
DAY = "2026-03-12"  # the invoices' date, unless the date is the point


# --- The made-up company ---------------------------------------------------------------------------------------------


def company(**kw: Any) -> jde_settings.JdeSettings:
    """Tax amounts on the pay item, company 00001, a pay item numbered in sequence, Net 30 keyed N30, a made-up tax map
    and JD Edwards' tax areas (F4008) loaded."""
    given = {"amount_mode": jde_settings.AMOUNT_TAX, "company": "00001", "default_bu": "HQ",
             "terms_codes": {"Net 30": "N30"}, **kw}  # fmt: skip
    js = jde_settings.JdeSettings(**given)
    area = jde_settings.TaxArea
    js.tax_map.update(AB=area("ZGST", "V"), ON=area("ZONH", "V"), NB=area("ZNBH", "V"), NS=area("ZNSH", "V"),
                      BC=area("ZBCGP", "C"), QC=area("ZQCGQ", "V"))  # fmt: skip
    js.tax_areas = f4008(*SUITE_F4008)
    return js


def prototype(**kw: Any) -> jde_settings.JdeSettings:
    """The pilot's own set-up (``jde_prototype.prototype_settings``): code V everywhere, one GST-only area (ZGST)
    shared by AB, BC, SK, MB, QC and the territories, the PST and QST kept in the expense; ON, NB and NS on the
    made-up HST areas JD Edwards' tax areas hold (a voucher on an area they don't hold is held, B-3305)."""
    js = jde_prototype.prototype_settings(jde_settings.JdeSettings(company="00001", default_bu="HQ",
                                                                   terms_codes={"Net 30": "N30"}, **kw))  # fmt: skip
    for province, row in js.tax_map.items():
        if row.tax_area == jde_prototype.PROTOTYPE_GST_AREA:
            js.tax_map[province] = jde_settings.TaxArea("ZGST", "V")
    js.tax_map.update(ON=jde_settings.TaxArea("ZONH", "V"), NB=jde_settings.TaxArea("ZNBH", "V"),
                      NS=jde_settings.TaxArea("ZNSH", "V"))  # fmt: skip
    js.tax_areas = f4008(*SUITE_F4008)
    return js


def invoice(lines: list[dict], taxes: list[dict], prov: str = "AB", setup: Any = None, **kw: Any) -> dict[str, Any]:
    """An invoice as read and coded: dated ``DAY``, printing Net 30."""
    given = {"invoice_date": DAY, "payment_terms": "Net 30", **kw}
    return coded(doc(lines, taxes, prov=prov, **given), setup)


def meals_setup() -> Any:
    """GL accounts & tax with 6510 a meals account (T-05, D-90)."""
    return _setup(meals=("6510",))


# --- The invoices of the cases ----------------------------------------------------------------------------------------


def ab_two_lines() -> dict:
    return invoice([line(1, 812.40, taxes=["GST"]), line(2, 365.20, taxes=["GST"])],
                   [tl("GST", "", 0.05, 1177.60, 58.88)])  # fmt: skip


def ab_gst_no_taxable() -> dict:
    return invoice([line(1, 640.0, taxes=["GST"])], [tl("GST", "", 0.05, 0.0, 32.0)])


def ns_hst(day: str, tax: float) -> dict:
    return invoice([line(1, 2340.0, taxes=["HST"])], [tl("HST", "NS", round(tax / 2340.0, 4), 2340.0, tax)],
                   prov="NS", invoice_date=day)  # fmt: skip


def bc_gst_pst() -> dict:
    return invoice([line(1, 1460.0, taxes=["GST", "PST"])],
                   [tl("GST", "", 0.05, 1460.0, 73.0), tl("PST", "BC", 0.07, 1460.0, 102.20)], prov="BC")  # fmt: skip


def bc_gst_only_pst_owed() -> dict:
    """The GST charged alone, the PST owed on every line (self-assessed)."""
    return invoice([line(1, 1968.0, "6010", ["GST"]), line(2, 1312.0, "6020", ["GST"])],
                   [tl("GST", "", 0.05, 3280.0, 164.0)], prov="BC")  # fmt: skip


def bc_gst_only_pst_exempt() -> dict:
    return invoice([line(1, 1460.0, taxes=["GST"], exempt=["PST"])], [tl("GST", "", 0.05, 1460.0, 73.0)], prov="BC")


def bc_pst_on_one_line_of_three() -> dict:
    """B-3173: 1,180.00 with the GST and the PST, 420.00 with the GST alone (exempt from the PST), 95.00 exempt from
    both: the GST on 1,600.00, the PST on 1,180.00 of it."""
    lines = [line(1, 1180.0, taxes=["GST", "PST"]), line(2, 420.0, taxes=["GST"], exempt=["PST"]),
             line(3, 95.0, status="exempt")]  # fmt: skip
    return invoice(lines, [tl("GST", "", 0.05, 1600.0, 80.0), tl("PST", "BC", 0.07, 1180.0, 82.60)], prov="BC")


def qc_gst_qst(setup: Any = None) -> dict:
    return invoice([line(1, 2150.0, taxes=["GST", "QST"])],
                   [tl("GST", "", 0.05, 2150.0, 107.50), tl("QST", "QC", 0.09975, 2150.0, 214.46)], prov="QC",
                   setup=setup, qst_registration_number="1234567890TQ0001")  # fmt: skip


def qc_gst_only() -> dict:
    return invoice([line(1, 2150.0, taxes=["GST"], exempt=["QST"])], [tl("GST", "", 0.05, 2150.0, 107.50)],
                   prov="QC", qst_registration_number="1234567890TQ0001")  # fmt: skip


def a_meal() -> dict:
    return invoice([line(1, 340.0, "6510", ["GST"])], [tl("GST", "", 0.05, 340.0, 17.0)], setup=meals_setup())


def a_meal_and_supplies() -> dict:
    return invoice([line(1, 340.0, "6510", ["GST"]), line(2, 160.0, "6010", ["GST"])],
                   [tl("GST", "", 0.05, 500.0, 25.0)], setup=meals_setup())  # fmt: skip


def a_meal_and_a_tip() -> dict:
    """A voluntary tip carries no GST (T-06)."""
    return invoice([line(1, 340.0, "6510", ["GST"]), line(2, 45.0, "6510", desc="Tip")],
                   [tl("GST", "", 0.05, 340.0, 17.0)], setup=meals_setup())  # fmt: skip


def a_meal_and_a_gratuity() -> dict:
    """A gratuity the bill imposes is part of the meal's price: taxed, and inside the 50% rule (T-05, T-06)."""
    gratuity = line(2, 61.20, "6510", ["GST"], desc="Gratuity 18% (party of 10)")
    return invoice([line(1, 340.0, "6510", ["GST"]), gratuity], [tl("GST", "", 0.05, 401.20, 20.06)],
                   setup=meals_setup())  # fmt: skip


def four_meals_with_odd_cents() -> dict:
    """B-3172: four meals lines whose GST is an odd number of cents each (0.61, 1.67, 0.29, 1.03): the lines' halves
    rounded up add to 1.82, half the whole 3.60 is 1.80 (J-04)."""
    lines = [line(1, 12.2, "6510", ["GST"]), line(2, 33.4, "6510", ["GST"]), line(3, 5.8, "6510", ["GST"]),
             line(4, 20.6, "6510", ["GST"])]  # fmt: skip
    return invoice(lines, [tl("GST", "", 0.05, 72.0, 3.60)], setup=meals_setup())


def a_release() -> dict:
    """The holdback of earlier billings released, on an invoice of its own with its GST (T-18)."""
    inv = invoice([line(1, 1240.0, taxes=["GST"], desc="Release of holdback")], [tl("GST", "", 0.05, 1240.0, 62.0)])
    inv["final_output"][PROGRESS_BILLING] = {"this_period": 1240.0, "holdback": 0.0, "taxes": {"GST": 62.0},
                                             "amount_due": 1302.0, "release": True, "adds_up": True}  # fmt: skip
    return inv


def a_credit() -> dict:
    return invoice([line(1, -640.0, taxes=["GST"])], [tl("GST", "", 0.05, -640.0, -32.0)])


def from_the_us(amount: float, prov: str, currency: str = "CAD") -> dict:
    """A supplier outside Canada ships goods to ``prov`` and charges nothing."""
    return invoice([line(1, amount)], [], prov=prov, currency=currency, supplier_province=OUTSIDE_CANADA,
                   gst_hst_registration_number="")  # fmt: skip


def from_the_group(taxes: tuple = ()) -> dict:
    """Supplier 20001, a company of the group: 8,750.00 of shared services."""
    return invoice([line(1, 8750.0, "5100", [t["tax_type"] for t in taxes])], list(taxes),
                   vendor_name="Northgate Group Services Ltd")  # fmt: skip


def a_taxed_and_an_exempt_line() -> dict:
    return invoice([line(1, 2400.0, taxes=["GST"]), line(2, 760.0, status="exempt")],
                   [tl("GST", "", 0.05, 2400.0, 120.0)])  # fmt: skip


def on_hst_shipped_to_alberta(currency: str = "CAD") -> dict:
    """An Ontario supplier ships goods to Alberta and charges Ontario's HST (T-14)."""
    return invoice([line(1, 1860.0, taxes=["HST"])], [tl("HST", "ON", 0.13, 1860.0, 241.80)], supplier_province="ON",
                   currency=currency)  # fmt: skip


def on_hst_shipped_to_british_columbia() -> dict:
    """An Ontario supplier ships goods to British Columbia and charges Ontario's HST, no PST (T-14): code B."""
    return invoice([line(1, 2310.0, taxes=["HST"])], [tl("HST", "ON", 0.13, 2310.0, 300.30)], prov="BC",
                   supplier_province="ON", ship_to_province="BC")  # fmt: skip


def qc_gst_qst_shipped_to_british_columbia() -> dict:
    """A Quebec supplier ships goods to British Columbia and charges the GST and Quebec's QST, which is not payable
    there (T-14); the QST kept in the expense, no PST charged, so it is owed: code B."""
    return invoice([line(1, 3160.0, taxes=["GST", "QST"])],
                   [tl("GST", "", 0.05, 3160.0, 158.0), tl("QST", "QC", 0.09975, 3160.0, 315.21)], prov="BC",
                   setup=qst_kept(), supplier_province="QC", ship_to_province="BC",
                   qst_registration_number="1234567890TQ0001")  # fmt: skip


def ab_gst_shipped_to_ontario() -> dict:
    """An Alberta supplier ships goods to Ontario and charges the GST alone (T-14)."""
    return invoice([line(1, 1860.0, taxes=["GST"])], [tl("GST", "", 0.05, 1860.0, 93.0)], prov="ON",
                   supplier_province="AB")  # fmt: skip


# --- Purchase orders: a matched order and a subcontract's progress billing -----------------------------------------

ORDER, SUBCONTRACT = "4500017", "4500023"


def an_order(store: Store) -> None:
    """Order 4500017 (OP, company 00001): line 1.000, 60 EA at 31.75; no freight line."""
    store.import_purchase_orders([
        {"po_number": ORDER, "vendor_name": "Acme Ltd", "supplier_number": SUPPLIER, "order_type": "OP",
         "order_company": "00001", "line_number": 1, "erp_line": "1.000", "description": "Anchor bolts", "quantity": 60,
         "unit_price": 31.75, "amount": 1905.0, "open_quantity": 60, "uom": "EA", "gl_code": "6010",
         "cost_center": "HQ", "status": "open", "tax_flag": "Y", "tax_code": "V", "tax_area": "ZGST",
         "currency": "CAD"}])  # fmt: skip


def a_subcontract(store: Store) -> None:
    """Subcontract 4500023 (OS): one lump-sum line of 60,000.00 holding back 10% of each billing."""
    store.import_purchase_orders([
        {"po_number": SUBCONTRACT, "vendor_name": "Acme Ltd", "supplier_number": SUPPLIER, "order_type": "OS",
         "order_company": "00001", "line_number": 1, "erp_line": "1.000", "description": "Site servicing",
         "quantity": 1.0, "unit_price": 60000.0, "amount": 60000.0, "open_amount": 60000.0, "amount_only": True,
         "open_quantity": 0.0, "uom": "", "gl_code": "6010", "cost_center": "HQ", "status": "open",
         "tax_flag": "Y", "tax_code": "V", "tax_area": "ZGST", "currency": "CAD", "retainage": 10.0,
         "retainage_flag": "Y"}])  # fmt: skip


def matched_order() -> dict:
    """60 anchor bolts at 31.75 on order 4500017, and freight the order has no line for, with their GST."""
    bolts = {**line(1, 1905.0, "6010", ["GST"], desc="Anchor bolts"), "quantity": 60, "unit_price": 31.75}
    return invoice([bolts, line(2, 85.0, "5410", ["GST"], desc="Freight")], [tl("GST", "", 0.05, 1990.0, 99.50)],
                   po_number=ORDER)  # fmt: skip


QUEBEC_ORDER = "4500041"


def a_quebec_order(store: Store) -> None:
    """Order 4500041 (OP, company 00001): line 1.000, 48 EA at 26.50, on Quebec's tax area ZQCGQ (the GST and the
    QST) with code V."""
    store.import_purchase_orders([
        {"po_number": QUEBEC_ORDER, "vendor_name": "Acme Ltd", "supplier_number": SUPPLIER, "order_type": "OP",
         "order_company": "00001", "line_number": 1, "erp_line": "1.000", "description": "Shelf brackets",
         "quantity": 48, "unit_price": 26.5, "amount": 1272.0, "open_quantity": 48, "uom": "EA", "gl_code": "6010",
         "cost_center": "HQ", "status": "open", "tax_flag": "Y", "tax_code": "V", "tax_area": "ZQCGQ",
         "currency": "CAD"}])  # fmt: skip


def quebec_matched_order() -> dict:
    """48 shelf brackets at 26.50 on order 4500041, billed in Quebec: 1,272.00 + GST 63.60 + QST 126.88."""
    brackets = {**line(1, 1272.0, "6010", ["GST", "QST"], desc="Shelf brackets"), "quantity": 48, "unit_price": 26.5}
    return invoice([brackets], [tl("GST", "", 0.05, 1272.0, 63.60), tl("QST", "QC", 0.09975, 1272.0, 126.88)],
                   prov="QC", po_number=QUEBEC_ORDER, qst_registration_number="1234567890TQ0001")  # fmt: skip


def progress_billing(gst: float) -> dict:
    """A progress billing on subcontract 4500023: 12,400.00 of work, 1,240.00 held back, and its GST."""
    inv = invoice([line(1, 12400.0, "6010", ["GST"], desc="Site servicing progress")],
                  [tl("GST", "", 0.05, 12400.0 if gst == 620.0 else 11160.0, gst)], po_number=SUBCONTRACT)  # fmt: skip
    inv["final_output"][PROGRESS_BILLING] = {"this_period": 12400.0, "holdback": 1240.0, "holdback_rate": 10.0,
                                             "taxes": {"GST": gst}, "amount_due": round(12400.0 - 1240.0 + gst, 2),
                                             "release": False, "adds_up": True}  # fmt: skip
    return inv


# --- The table -----------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Case:
    """One way a voucher's taxes are keyed. ``kind``: the identity its amounts satisfy ("V", "C", "B", "U", "E", "NR"
    for a share not recoverable, "PO" for a PO-matched voucher, "held"). ``files``: the pay item's columns as F0411Z1
    sends them (cents); ``total``: the sum of its G/L lines (F0911Z1), None when there are none. ``sheet``: the
    keying sheet's (code, area, tax, taxable, G/L lines, check line). ``held``: the check codes that hold it, as the
    voucher and the review screen say them. ``findings``: the tax checks' codes said (or, prefixed "-", not said)."""

    id: str
    make: Callable[[], dict]
    settings: Callable[[], jde_settings.JdeSettings]
    kind: str
    files: dict[str, Any] = field(default_factory=dict)
    total: int | None = None
    sheet: tuple | None = None
    notes: tuple[str, ...] = ()
    held: tuple[tuple[str, str], ...] = ()
    findings: tuple[str, ...] = ()
    store: Callable[[Store], None] | None = None
    an8: str = SUPPLIER
    elected: tuple[str, ...] = ()
    more: Callable[[Outcome], None] | None = None  # what else the case asserts of its outcome


def v(code: str, area: str, ag: int | None, atxa: int, atxn: int, stam: int, **more: Any) -> dict[str, Any]:
    return {"VLEXR1": code, "VLTXA1": area, "VLAG": ag, "VLATXA": atxa, "VLATXN": atxn, "VLSTAM": stam, **more}


PV = {"VLDCT": "PV", "VLPTC": "N30", "VLCRRM": "D", "VLCRCD": "CAD"}


def group_company(**kw: Any) -> jde_settings.JdeSettings:
    """The made-up company, the companies of the group keyed with terms code IM and their own G/L offset class sent:
    20001's is ZIC (as the supplier master loaded gives them, ``jde_settings.load``)."""
    js = company(intercompany_terms_code="IM", send_gl_offset=True, **kw)
    js.group_suppliers = {GROUP: "its G/L offset class ZIC"}
    js.gl_offsets = {GROUP: "ZIC"}
    return js


# fmt: off
CASES = [
    Case("alberta_two_lines_and_their_gst", ab_two_lines, company, "V",
         {**v("V", "ZGST", None, 117760, 0, 5888), **PV}, 117760,
         ("V", "ZGST", 58.88, 1177.60, [812.40, 365.20], "1,177.60 + 58.88 = 1,236.48: balanced")),
    Case("a_po_matched_voucher_with_freight_the_order_has_no_line_for", matched_order,
         lambda: company(po_matched=True, po_charges=jde_settings.CHARGES_GL, po_charge_account="HQ.5410"), "PO",
         {**v("V", "ZGST", None, 199000, 0, 9950), **PV, "VLPO": ORDER, "VLPDCT": "OP"}, None,
         ("V", "ZGST", 99.50, 1990.0, [], "1,990.00 + 99.50 = 2,089.50: balanced"), store=an_order,
         more=lambda got: match_rows(got, [(True, "1.000", 1905.0, "HQ.6010"), (False, "", 85.0, "HQ.5410")],
                                     [("1.000", 190500), ("", 8500)])),
    Case("a_po_matched_voucher_in_quebec_on_its_own_gst_and_qst_area", quebec_matched_order,
         lambda: company(po_matched=True), "PO",
         {**v("V", "ZQCGQ", None, 127200, 0, 19048), **PV, "VLPO": QUEBEC_ORDER, "VLPDCT": "OP"}, None,
         ("V", "ZQCGQ", 190.48, 1272.0, [], "1,272.00 + 190.48 = 1,462.48: balanced"), store=a_quebec_order,
         more=lambda got: match_rows(got, [(True, "1.000", 1272.0, "HQ.6010")], [("1.000", 127200)])),
    Case("nova_scotia_hst_at_15_before_the_rate_change", lambda: ns_hst("2025-03-20", 351.0), company, "V",
         {**v("V", "ZNSH", None, 234000, 0, 35100), **PV}, 234000,
         ("V", "ZNSH", 351.0, 2340.0, [2340.0], "2,340.00 + 351.00 = 2,691.00: balanced"),
         more=lambda got: tax_date(got, "2025-03-20")),
    Case("nova_scotia_hst_at_14_after_the_rate_change", lambda: ns_hst("2025-04-22", 327.60), company, "V",
         {**v("V", "ZNSH", None, 234000, 0, 32760), **PV}, 234000,
         ("V", "ZNSH", 327.60, 2340.0, [2340.0], "2,340.00 + 327.60 = 2,667.60: balanced"),
         more=lambda got: tax_date(got, "2025-04-22")),
    Case("nova_scotia_old_rate_after_the_change_is_held_to_key_by_hand", lambda: ns_hst("2025-04-22", 351.0),
         company, "held", held=(("JDE_TAX_RATE", "TAX_RATE_BY_HAND"),), findings=("TAX_RATE_NONSTANDARD",)),
    Case("british_columbia_gst_and_pst_under_code_c", bc_gst_pst, company, "C",
         {**v("C", "ZBCGP", None, 146000, 0, 17520), **PV}, 156220,
         ("C", "ZBCGP", 175.20, 1460.0, [1562.20], "1,562.20 + 73.00 = 1,635.20: balanced")),
    Case("british_columbia_pst_owed_jd_edwards_accrues_under_code_b", bc_gst_only_pst_owed, company, "B",
         {**v("B", "ZBCGP", 344400, 328000, 0, 39360), **PV}, 350960,
         ("B", "ZBCGP", 393.60, 3280.0, [2105.76, 1403.84], "3,509.60 + 164.00 - 229.60 = 3,444.00: balanced"),
         notes=("Code B: JD Edwards accrues 229.60 BC PST (self-assessed)",)),
    Case("code_b_on_the_pilots_gst_only_area_leaves_the_pst_to_the_report", bc_gst_only_pst_owed,
         lambda: prototype_with(BC="B"), "V",
         {**v("B", "ZGST", None, 328000, 0, 16400), **PV}, 328000,
         ("B", "ZGST", 164.0, 3280.0, [1968.0, 1312.0], "3,280.00 + 164.00 = 3,444.00: balanced"),
         notes=("book it from AP Coder's Self-assessment report",)),
    Case("quebec_gst_and_qst_both_recovered", qc_gst_qst, company, "V",
         {**v("V", "ZQCGQ", None, 215000, 0, 32196), **PV}, 215000,
         ("V", "ZQCGQ", 321.96, 2150.0, [2150.0], "2,150.00 + 321.96 = 2,471.96: balanced")),
    Case("quebec_qst_kept_in_the_expense_on_an_area_that_holds_it_is_held", lambda: qc_gst_qst(qst_kept()),
         company, "held", held=(("JDE_TAX_AREA", "TAX_AREA_BY_HAND"),)),
    Case("the_pilots_qst_kept_in_the_expense_on_its_gst_only_area", lambda: qc_gst_qst(qst_kept()), prototype, "V",
         {**v("V", "ZGST", None, 215000, 21446, 10750), **PV}, 236446,
         ("V", "ZGST", 107.50, 2150.0, [2364.46], "2,364.46 + 107.50 = 2,471.96: balanced"), notes=("214.46",)),
    Case("british_columbia_pst_on_some_lines_under_code_c_is_held_to_key_by_hand", bc_pst_on_one_line_of_three,
         company, "held", held=(("JDE_TAX_AREA", "TAX_AREA_BY_HAND"),)),
    Case("british_columbia_pst_on_some_lines_with_a_pay_item_a_line_is_held_to_key_by_hand",
         bc_pst_on_one_line_of_three, lambda: company(line_numbering=jde_settings.MATCH_HEADER, gst_only_area="ZGST"),
         "held", held=(("JDE_TAX_AREA", "TAX_AREA_BY_HAND"),)),
    Case("the_pilots_pst_on_some_lines_kept_in_the_expense_on_its_gst_only_area", bc_pst_on_one_line_of_three,
         prototype, "V", {**v("V", "ZGST", None, 160000, 17760, 8000), **PV}, 177760,
         ("V", "ZGST", 80.0, 1600.0, [1262.60, 420.0, 95.0], "1,777.60 + 80.00 = 1,857.60: balanced")),
    Case("a_recovered_qst_on_the_pilots_gst_only_area_is_held", qc_gst_qst, prototype, "held",
         held=(("JDE_TAX_AREA", "TAX_AREA_BY_HAND"),)),
    Case("british_columbia_under_code_v_on_an_area_that_holds_the_pst_is_held", bc_gst_pst,
         lambda: company_with(BC=("ZBCGP", "V")), "held", held=(("JDE_TAX_AREA", "TAX_AREA_BY_HAND"),)),
    Case("a_meal_keeps_half_its_gst_in_the_expense_on_the_regular_area", a_meal, company, "V",
         {**v("V", "ZGST", None, 34000, 850, 850), **PV}, 34850,
         ("V", "ZGST", 8.50, 340.0, [348.50], "348.50 + 8.50 = 357.00: balanced")),
    Case("a_meal_on_the_meals_area_sends_the_half_as_not_recoverable", a_meal,
         lambda: company(meals_areas={"AB": "ZGSTNR"}), "NR",
         {**v("V", "ZGSTNR", None, 34000, 0, 1700), **PV, "VLNRTA": 850}, 34850,
         ("V", "ZGSTNR", 17.0, 340.0, [348.50], "348.50 + 8.50 = 357.00: balanced")),
    Case("a_meal_and_another_taxed_line_stay_on_the_regular_area", a_meal_and_supplies,
         lambda: company(meals_areas={"AB": "ZGSTNR"}), "V",
         {**v("V", "ZGST", None, 50000, 850, 1650), **PV, "VLNRTA": None}, 50850,
         ("V", "ZGST", 16.50, 500.0, [348.50, 160.0], "508.50 + 16.50 = 525.00: balanced")),
    Case("a_meal_with_a_voluntary_tip_on_the_meals_area", a_meal_and_a_tip,
         lambda: company(meals_areas={"AB": "ZGSTNR"}), "NR",
         {**v("V", "ZGSTNR", None, 34000, 4500, 1700), **PV, "VLNRTA": 850}, 39350,
         ("V", "ZGSTNR", 17.0, 340.0, [348.50, 45.0], "393.50 + 8.50 = 402.00: balanced")),
    Case("a_meal_with_a_taxed_gratuity_on_the_meals_area", a_meal_and_a_gratuity,
         lambda: company(meals_areas={"AB": "ZGSTNR"}), "NR",
         {**v("V", "ZGSTNR", None, 40120, 0, 2006), **PV, "VLNRTA": 1003}, 41123,
         ("V", "ZGSTNR", 20.06, 401.20, [348.50, 62.73], "411.23 + 10.03 = 421.26: balanced")),
    Case("several_meals_lines_with_odd_cents_on_the_meals_area_keep_half_the_whole_tax", four_meals_with_odd_cents,
         lambda: company(meals_areas={"AB": "ZGSTNR"}), "NR",
         {**v("V", "ZGSTNR", None, 7200, 0, 360), **PV, "VLNRTA": 180}, 7380,
         ("V", "ZGSTNR", 3.60, 72.0, [12.51, 34.22, 5.95, 21.12], "73.80 + 1.80 = 75.60: balanced")),
    Case("a_progress_billing_taxed_on_the_work_less_the_holdback", lambda: progress_billing(558.0),
         lambda: subcontracts(jde_settings.RETAINAGE_TAX_NET), "PB",
         {**v("V", "ZGST", None, 1116000, 124000, 55800), **PV, "VLDCT": "ZP", "VLPO": SUBCONTRACT, "VLPDCT": "OS"},
         None, ("V", "ZGST", 558.0, 11160.0, [], "12,400.00 - 1,240.00 + 558.00 = 11,718.00: balanced"),
         store=a_subcontract, more=lambda got: retained(got, 1240.0, 11718.0), findings=("-TAX_BASE_MISMATCH",)),
    Case("a_progress_billing_taxed_on_the_whole_work", lambda: progress_billing(620.0),
         lambda: subcontracts(jde_settings.RETAINAGE_TAX_WHOLE), "PB",
         {**v("V", "ZGST", None, 1240000, 0, 62000), **PV, "VLDCT": "ZP", "VLPO": SUBCONTRACT, "VLPDCT": "OS"},
         None, ("V", "ZGST", 620.0, 12400.0, [], "12,400.00 - 1,240.00 + 620.00 = 11,780.00: balanced"),
         store=a_subcontract, more=lambda got: retained(got, 1240.0, 11780.0)),
    Case("a_holdback_release_is_a_plain_voucher_with_its_gst", a_release, company, "V",
         {**v("V", "ZGST", None, 124000, 0, 6200), **PV}, 124000,
         ("V", "ZGST", 62.0, 1240.0, [1240.0], "1,240.00 + 62.00 = 1,302.00: balanced")),
    Case("a_credit_note_with_its_own_document_type_and_no_terms", a_credit, lambda: company(credit_document_type="PD"),
         "V", {**v("V", "ZGST", None, -64000, 0, -3200), **PV, "VLDCT": "PD", "VLPTC": ""}, -64000,
         ("V", "ZGST", -32.0, -640.0, [-640.0], "-640.00 - 32.00 = -672.00: balanced")),
    Case("a_us_supplier_in_us_dollars_charging_nothing", lambda: from_the_us(3175.0, "AB", "USD"), company, "E",
         {"VLEXR1": "E", "VLTXA1": "ZGST", "VLDCT": "PV", "VLPTC": "N30", "VLCRRM": "F", "VLCRCD": "USD",
          "VLACR": None, "VLCTXA": 0, "VLCTXN": 317500, "VLCTAM": 0, "VLAG": None, "VLATXA": None, "VLSTAM": None},
         317500, ("E", "ZGST", None, None, [3175.0], "3,175.00 + 0.00 = 3,175.00: balanced"),
         more=lambda got: foreign(got)),
    Case("a_company_of_the_group_in_the_election_charging_nothing", from_the_group, group_company, "E",
         {**v("E", "ZGST", None, 0, 875000, 0), **PV, "VLPTC": "IM", "VLGLC": "ZIC"}, 875000,
         ("E", "ZGST", None, None, [8750.0], "8,750.00 + 0.00 = 8,750.00: balanced"),
         an8=GROUP, elected=(GROUP,), findings=("-NO_TAX_CHARGED", "-INTERCOMPANY_TAX_NOT_PAYABLE")),
    Case("a_company_of_the_group_not_in_the_election_charging_nothing_is_told", from_the_group, group_company, "E",
         {**v("E", "ZGST", None, 0, 875000, 0), **PV, "VLPTC": "IM", "VLGLC": "ZIC"}, 875000,
         ("E", "ZGST", None, None, [8750.0], "8,750.00 + 0.00 = 8,750.00: balanced"), an8=GROUP,
         findings=("NO_TAX_CHARGED",)),
    Case("a_company_of_the_group_in_the_election_charging_gst_is_warned",
         lambda: from_the_group((tl("GST", "", 0.05, 8750.0, 437.50),)), group_company, "V",
         {**v("V", "ZGST", None, 875000, 0, 43750), **PV, "VLPTC": "IM", "VLGLC": "ZIC"}, 875000,
         ("V", "ZGST", 437.50, 8750.0, [8750.0], "8,750.00 + 437.50 = 9,187.50: balanced"), an8=GROUP,
         elected=(GROUP,), findings=("INTERCOMPANY_TAX_NOT_PAYABLE",)),
    Case("a_taxed_and_an_exempt_line", a_taxed_and_an_exempt_line, company, "V",
         {**v("V", "ZGST", None, 240000, 76000, 12000), **PV}, 316000,
         ("V", "ZGST", 120.0, 2400.0, [2400.0, 760.0], "3,160.00 + 120.00 = 3,280.00: balanced")),
    Case("the_gst_alone_on_an_area_that_holds_the_pst_goes_exempt_with_the_gst_on_a_line", bc_gst_only_pst_exempt,
         company, "E", {**v("E", "ZBCGP", None, 0, 153300, 0), **PV}, 153300,
         ("E", "ZBCGP", None, None, [1460.0, 73.0], "1,533.00 + 0.00 = 1,533.00: balanced")),
    Case("the_gst_alone_goes_to_the_gst_only_area_under_code_v", bc_gst_only_pst_exempt,
         lambda: company(gst_only_area="ZGST"), "V", {**v("V", "ZGST", None, 146000, 0, 7300), **PV}, 146000,
         ("V", "ZGST", 73.0, 1460.0, [1460.0], "1,460.00 + 73.00 = 1,533.00: balanced")),
    Case("the_gst_alone_on_an_area_that_holds_the_qst_is_held", qc_gst_only, company, "held",
         held=(("JDE_TAX_AREA", "TAX_AREA_BY_HAND"),)),
    Case("the_pilots_gst_alone_in_british_columbia_keeps_code_v", bc_gst_only_pst_exempt, prototype, "V",
         {**v("V", "ZGST", None, 146000, 0, 7300), **PV}, 146000,
         ("V", "ZGST", 73.0, 1460.0, [1460.0], "1,460.00 + 73.00 = 1,533.00: balanced")),
    Case("goods_from_the_us_to_british_columbia_jd_edwards_accrues_the_pst_under_code_u",
         lambda: from_the_us(4120.0, "BC"), lambda: company(pst_use_tax_areas={"BC": "ZBCUSE"}), "U",
         {**v("U", "ZBCUSE", 412000, 412000, 0, 28840), **PV}, 440840,
         ("U", "ZBCUSE", 288.40, 4120.0, [4408.40], "4,408.40 + 0.00 - 288.40 = 4,120.00: balanced"),
         notes=("Code U: JD Edwards accrues 288.40 BC PST (self-assessed)",)),
    Case("goods_from_the_us_to_british_columbia_without_a_use_tax_area_go_exempt_with_a_note",
         lambda: from_the_us(4120.0, "BC"), company, "E", {**v("E", "ZBCGP", None, 0, 412000, 0), **PV}, 412000,
         ("E", "ZBCGP", None, None, [4120.0], "4,120.00 + 0.00 = 4,120.00: balanced"),
         notes=("PST 288.40 is owed and not charged (BC PST on 4,120.00): book it from AP Coder's Self-assessment "
                "report, which lists it.",)),
    Case("ontario_hst_on_goods_shipped_to_alberta_is_held", on_hst_shipped_to_alberta, company, "held",
         held=(("JDE_TAX_RATE", "JDE_TAX_RATE"),)),
    Case("ontario_hst_on_goods_shipped_to_alberta_in_us_dollars_is_held", lambda: on_hst_shipped_to_alberta("USD"),
         company, "held", held=(("JDE_TAX_RATE", "JDE_TAX_RATE"),)),
    # B-3189: under code B too, the tax charged is checked against the area's rate
    Case("ontario_hst_on_goods_shipped_to_british_columbia_under_code_b_is_held", on_hst_shipped_to_british_columbia,
         prototype, "held", held=(("JDE_TAX_RATE", "JDE_TAX_RATE"),)),
    Case("ontario_hst_on_goods_shipped_to_british_columbia_on_an_area_that_holds_the_pst_is_held",
         on_hst_shipped_to_british_columbia, company, "held", held=(("JDE_TAX_RATE", "JDE_TAX_RATE"),)),
    # a QST charged on a supply in BC under code B: kept in the expense on an area that holds no PST, as under V;
    # held on one that holds the PST, where JD Edwards would accrue the PST beside a tax amount of 14.975% (B-3234)
    Case("a_qst_charged_in_british_columbia_under_code_b_on_the_pilots_gst_only_area_stays_in_the_expense",
         qc_gst_qst_shipped_to_british_columbia, prototype, "V",
         {**v("B", "ZGST", None, 316000, 31521, 15800), **PV}, 347521,
         ("B", "ZGST", 158.0, 3160.0, [3475.21], "3,475.21 + 158.00 = 3,633.21: balanced"),
         notes=("315.21", "book it from AP Coder's Self-assessment report")),
    Case("a_qst_charged_in_british_columbia_under_code_b_on_an_area_that_holds_the_pst_is_held",
         qc_gst_qst_shipped_to_british_columbia, company, "held", held=(("JDE_TAX_RATE", "JDE_TAX_RATE"),)),
    Case("the_gst_alone_on_a_supply_in_ontario_goes_to_the_gst_only_area", ab_gst_shipped_to_ontario,
         lambda: company(gst_only_area="ZGST"), "V", {**v("V", "ZGST", None, 186000, 0, 9300), **PV}, 186000,
         ("V", "ZGST", 93.0, 1860.0, [1860.0], "1,860.00 + 93.00 = 1,953.00: balanced"),
         notes=("a supply in ON, where HST is charged",)),
    Case("the_gst_alone_on_a_supply_in_ontario_without_a_gst_only_area_is_held_to_key_by_hand",
         ab_gst_shipped_to_ontario, company, "held", held=(("JDE_TAX_RATE", "TAX_RATE_BY_HAND"),)),
    # A tax line whose taxable amount was not read: JD Edwards works a tax out from the taxable amount (J-08), so a
    # tax on 0.00 taxable is held to key by hand (B-3228), on the pilot's own set-up too
    Case("a_tax_with_no_taxable_amount_is_held_to_key_by_hand", ab_gst_no_taxable, company, "held",
         held=(("JDE_TAX_BASE", "TAX_BASE_BY_HAND"),), findings=("TAX_BASE_MISMATCH",)),
    Case("a_tax_with_no_taxable_amount_on_the_pilots_set_up_is_held_to_key_by_hand", ab_gst_no_taxable, prototype,
         "held", held=(("JDE_TAX_BASE", "TAX_BASE_BY_HAND"),)),
]
# fmt: on


def prototype_with(**codes: str) -> jde_settings.JdeSettings:
    js = prototype()
    for province, code in codes.items():
        js.tax_map[province] = jde_settings.TaxArea(js.tax_map[province].tax_area, code)
    return js


def company_with(**rows: tuple[str, str]) -> jde_settings.JdeSettings:
    js = company()
    for province, (area, code) in rows.items():
        js.tax_map[province] = jde_settings.TaxArea(area, code)
    return js


def subcontracts(tax_on: str) -> jde_settings.JdeSettings:
    """PO-matched vouchers, subcontract progress billings on, their tax on ``tax_on``, keyed with document type ZP."""
    return company(po_matched=True, po_subcontracts=True, retainage_tax=tax_on, progress_document_type="ZP")


# --- Running a case ----------------------------------------------------------------------------------------------


@dataclass
class Outcome:
    """What a case's invoice gives: the batch files' pay items, G/L lines and match rows, the keying sheet's voucher
    (or why it is held), what holds it from the batch files, the voucher's hold codes, the review screen's error
    codes and the tax checks' codes."""

    headers: list[dict[str, Any]]
    dist: list[dict[str, Any]]
    match: list[dict[str, Any]]
    voucher: jde_keying.Voucher | None
    why: list[str]
    files_held: list[str]
    held: list[str]
    said: list[str]
    findings: set[str]


def outcome(case: Case, tmp_path) -> Outcome:
    js = case.settings()
    inv = case.make()
    lookup = lambda final: case.an8  # noqa: E731
    matches = None
    if case.store is not None:
        store = Store(tmp_path / "ap.db")
        case.store(store)
        matches = jde_keying.po_matches(store, [inv], js.charge_account)
    ready, not_ready = jde_keying.vouchers([inv], js, lookup, po_matches=matches)
    headers, dist, match = jde_zfiles.voucher_rows(inv, case.an8, js, matched=(matches or {}).get(1))
    held = [code for code, _line in jde_voucher._prepare(inv, js, case.an8).codes]
    said = [code for severity, code, _m, _l in jde_review.voucher_findings(inv["final_output"], js, case.an8)
            if severity == "error"]  # fmt: skip
    setup = dataclasses.replace(_setup(), elected=frozenset(case.elected))
    read = {k: val for k, val in inv["final_output"].items() if k in InvoiceCoding.model_fields}
    # (as the real path checks it: a progress billing's holdback as read, kept beside its coding, B-3171)
    holdback = (inv["final_output"].get(PROGRESS_BILLING) or {}).get("holdback") or 0.0
    taxes = {f.code for f in check_taxes(InvoiceCoding.model_validate(read), setup, holdback=holdback,
                                         supplier=case.an8)}  # fmt: skip
    return Outcome(headers, dist, match, ready[0] if ready else None, not_ready[0].why if not_ready else [],
                   jde.validate([inv], js, lookup).get(1, []), held, said, taxes)  # fmt: skip


def held_as_said(got: Outcome, pairs: tuple[tuple[str, str], ...]) -> None:
    """The voucher's hold codes and the review screen's are ``pairs``' (hold code, review code), each list whole."""
    assert (got.held, got.said) == ([c for c, _r in pairs], [r for _c, r in pairs]), (got.held, got.said)


def total_of(dist: list[dict[str, Any]]) -> int:
    return sum(int(r.get("VNAA") or r.get("VNACR") or 0) for r in dist)


@pytest.mark.parametrize("case", CASES, ids=[c.id for c in CASES])
def test_each_tax_case_on_the_keying_sheet_and_the_batch_files_to_the_cent(case, tmp_path):
    got = outcome(case, tmp_path)
    for code in case.findings:
        if code.startswith("-"):
            assert code[1:] not in got.findings, got.findings
        else:
            assert code in got.findings, got.findings
    if case.kind == "held":
        assert got.voucher is None and got.why and got.files_held == got.why
        held_as_said(got, case.held)
        return
    assert got.said == [], got.said  # a voucher ready to key: the review screen holds nothing either (B-3171)
    (header,) = got.headers
    assert {k: header.get(k) for k in case.files} == case.files
    if case.total is None:
        assert got.dist == []
    else:
        assert total_of(got.dist) == case.total
    voucher = got.voucher
    assert voucher is not None, got.why
    lines = [li.amount for li in voucher.lines] if not voucher.matches else []
    assert (voucher.tax_code, voucher.tax_area, voucher.tax, voucher.taxable, lines, jde_keying._check(voucher)) == \
        case.sheet  # fmt: skip
    said = " ".join(voucher.notes + voucher.warnings)
    for note in case.notes:
        assert note in said, said
    assert got.files_held == ([] if case.kind != "PB" else got.files_held)
    if case.more is not None:
        case.more(got)


def test_the_hold_codes_are_compared_whole_so_a_code_more_on_either_side_fails():
    """B-3169: the voucher's hold codes and the review screen's were paired, the longer list cut to the shorter
    unseen; a code more on either side now fails the case."""
    pairs = (("JDE_TAX_RATE", "TAX_RATE_BY_HAND"),)
    got = Outcome([], [], [], None, ["held"], ["held"], ["JDE_TAX_RATE"], ["TAX_RATE_BY_HAND"], set())
    held_as_said(got, pairs)
    for held, said in ((["JDE_TAX_RATE"], ["TAX_RATE_BY_HAND", "JDE_TAX_AREA"]),
                       (["JDE_TAX_RATE", "JDE_TAX_AREA"], ["TAX_RATE_BY_HAND"])):  # fmt: skip
        with pytest.raises(AssertionError):
            held_as_said(dataclasses.replace(got, held=held, said=said), pairs)


FITTINGS = "4500031"


def fittings_order(store: Store) -> None:
    """Order 4500031 (OP, company 00001): 24 pipe fittings at 52.50 and 15 tubes of sealant at 14.00, on BC's own
    tax area ZBCG."""
    store.import_purchase_orders([
        {"po_number": FITTINGS, "vendor_name": "Acme Ltd", "supplier_number": SUPPLIER, "order_type": "OP",
         "order_company": "00001", "line_number": n, "erp_line": f"{n}.000", "description": what, "quantity": qty,
         "unit_price": price, "amount": round(qty * price, 2), "open_quantity": qty, "uom": "EA", "gl_code": gl,
         "cost_center": "HQ", "status": "open", "tax_flag": "Y", "tax_code": "V", "tax_area": "ZBCG",
         "currency": "CAD"}
        for n, (what, qty, price, gl) in enumerate((("Pipe fittings", 24, 52.5, "6010"),
                                                    ("Sealant", 15, 14.0, "6020")), 1)])  # fmt: skip


def fittings(*taxes: str, po: bool) -> dict:
    """The order's two lines billed in BC (1,470.00): their GST 73.50, and BC's PST 102.90 when ``taxes`` has it."""
    lines = [
        {**line(1, 1260.0, "6010", list(taxes), desc="Pipe fittings"), "quantity": 24, "unit_price": 52.5},
        {**line(2, 210.0, "6020", list(taxes), desc="Sealant"), "quantity": 15, "unit_price": 14.0},
    ]
    charged = [tl("GST", "", 0.05, 1470.0, 73.50)] + [tl("PST", "BC", 0.07, 1470.0, 102.90)] * ("PST" in taxes)
    return invoice(lines, charged, prov="BC", **({"po_number": FITTINGS} if po else {}))


def bc_own_gst_area(code: str) -> jde_settings.JdeSettings:
    """PO-matched vouchers, BC on its own tax area ZBCG under ``code``, which JD Edwards' tax areas as loaded say
    holds the GST alone."""
    js = company_with(BC=("ZBCG", code))
    js.po_matched = True
    js.tax_areas = f4008(*SUITE_F4008, ("ZBCG", "2013-04-01", "", [5], 0))
    return js


@pytest.mark.parametrize("code", ["V", "C", "B"])
def test_a_po_matched_voucher_and_its_twin_agree_on_a_provinces_own_area_that_holds_the_gst_alone(code, tmp_path):
    """B-3241: on BC's own tax area, which JD Edwards' tax areas as loaded say holds the GST alone, a PO-matched voucher
    was decided by the tax map's shape (BC alone on it: taken to hold the PST): under V held for an untrue reason,
    under C ready with the PST in the tax amount JD Edwards would work out at 5%. It now agrees with the same invoice
    not matched to its order: under V ready, the PST kept in the expense (on G/L lines of their own, Tax N, on a
    voucher match); under C held to key by hand; under B (the GST alone, the PST owed) ready, the PST left to the
    Self-assessment report."""
    taxes = ("GST",) if code == "B" else ("GST", "PST")
    setup = (lambda: bc_own_gst_area("C")) if code == "B" else (lambda: bc_own_gst_area(code))
    got = {po: outcome(Case(f"{code}-{po}", lambda po=po: fittings(*taxes, po=po), setup, "",
                            store=fittings_order if po else None), tmp_path)
           for po in (True, False)}  # fmt: skip
    if code == "C":
        for po, one in got.items():
            assert one.voucher is None and one.why, po
            assert "ZBCG holds the GST" in " ".join(one.why), one.why
        return
    for po, one in got.items():
        assert one.why == [] and one.said == [], (po, one.why, one.said)
        (header,) = one.headers
        sent = ({"VLEXR1": "V", "VLTXA1": "ZBCG", "VLATXA": 147000, "VLATXN": 10290, "VLSTAM": 7350} if code == "V"
                else {"VLEXR1": "B", "VLTXA1": "ZBCG", "VLATXA": 147000, "VLATXN": 0, "VLSTAM": 7350})  # fmt: skip
        assert {k: header.get(k) for k in sent} == sent, (po, header)
        assert one.voucher.tax == 73.5 and one.voucher.balanced
    matched = got[True].voucher
    if code == "V":  # (the PST on the PO lines' accounts, Tax N: 1,260.00 and 210.00 at 7%)
        assert [(m.on_po, m.amount, m.taxed) for m in matched.matches] == [
            (True, 1260.0, "Y"),
            (True, 210.0, "Y"),
            (False, 88.2, "N"),
            (False, 14.7, "N"),
        ]
        assert jde_keying._check(matched) == "1,572.90 + 73.50 = 1,646.40: balanced"
    else:
        assert "PST to self-assess: BC PST on 1,470.00. Tax area ZBCG holds no PST" in " ".join(matched.notes)


VALVES = "4500077"


def valves_order(store: Store) -> None:
    """Order 4500077 (OP, company 00001): 18 ball valves at 41.25 and 9 gaskets at 12.40, on tax area ZBCGP (the GST
    and BC's PST) with code B."""
    store.import_purchase_orders([
        {"po_number": VALVES, "vendor_name": "Acme Ltd", "supplier_number": SUPPLIER, "order_type": "OP",
         "order_company": "00001", "line_number": n, "erp_line": f"{n}.000", "description": what, "quantity": qty,
         "unit_price": price, "amount": round(qty * price, 2), "open_quantity": qty, "uom": "EA", "gl_code": gl,
         "cost_center": "HQ", "status": "open", "tax_flag": "Y", "tax_code": "B", "tax_area": "ZBCGP",
         "currency": "CAD"}
        for n, (what, qty, price, gl) in enumerate((("Ball valves", 18, 41.25, "6010"),
                                                    ("Gaskets", 9, 12.4, "6020")), 1)])  # fmt: skip


def valves(gst: bool, po: bool) -> dict:
    """The order's two lines billed in BC (854.10), BC's PST charged on both (59.79), the GST (42.71) when ``gst``."""
    taxes = ["GST", "PST"] if gst else ["PST"]
    lines = [
        {**line(1, 742.5, "6010", taxes, desc="Ball valves"), "quantity": 18, "unit_price": 41.25},
        {**line(2, 111.6, "6020", taxes, desc="Gaskets"), "quantity": 9, "unit_price": 12.4},
    ]
    charged = [tl("GST", "", 0.05, 854.1, 42.71)] * gst + [tl("PST", "BC", 0.07, 854.1, 59.79)]
    return invoice(lines, charged, prov="BC", **({"po_number": VALVES} if po else {}))


@pytest.mark.parametrize("gst", [True, False], ids=["gst-and-pst", "pst-alone"])
def test_a_po_matched_voucher_and_its_twin_are_both_held_under_code_b_with_the_pst_charged(gst, tmp_path):
    """B-3261: under code B on an area that holds the PST, JD Edwards accrues the PST on the taxable amount (J-33):
    with the PST charged, it would be paid twice. The voucher not matched to its order was held to key by hand, but
    its PO-matched twin went ready, the PST charged on a G/L line of its own beside the pay item JD Edwards accrues it
    on. The twins now agree: both held, from the keying sheet and the batch files alike."""

    def settings() -> jde_settings.JdeSettings:
        js = company_with(BC=("ZBCGP", "B"))
        js.po_matched = True
        return js

    for po in (True, False):
        got = outcome(Case(f"B-{po}", lambda po=po: valves(gst, po), settings, "",
                           store=valves_order if po else None), tmp_path)  # fmt: skip
        assert got.voucher is None and got.why, (po, got.voucher.notes if got.voucher else None)
        if not po:
            assert got.files_held and got.said == ["TAX_AREA_BY_HAND"], got
            continue
        assert "accrue the PST itself (self-assessed, J-33), so it would be paid twice" in " ".join(got.why), got.why
        store = Store(tmp_path / "ap.db")  # (the outcome's, with the order: the batch files hold it too)
        assert jde_keying.match_problems(store, [valves(gst, po)], settings(), lambda final: SUPPLIER) == {1: got.why}


@pytest.mark.parametrize("gst", [True, False], ids=["gst-and-pst", "pst-alone"])
def test_no_pst_to_self_assess_is_said_on_an_area_with_no_pst_when_every_line_is_charged_it(gst):
    """B-3262: under code B on BC's own tax area that holds the GST alone, with BC's PST charged on every line, the
    keying sheet said "PST to self-assess: BC PST on 0.00 ... book it from AP Coder's Self-assessment report" (code E
    with the PST alone): nothing is owed, so nothing is said of it. The PST charged is said as kept in the expense;
    a line that owes the PST still has it said."""
    js = company_with(BC=("ZBCG", "B"))
    js.tax_areas = f4008(*SUITE_F4008, ("ZBCG", "2013-04-01", "", [5], 0))
    (voucher,), held = jde_keying.vouchers([valves(gst, po=False)], js, lambda final: SUPPLIER)
    assert held == [] and voucher.tax_code == ("B" if gst else "E"), voucher
    assert not [n for n in voucher.notes if "self-assess" in n], voucher.notes
    assert "The PST (59.79) is not recovered: it is inside the G/L lines" in " ".join(voucher.notes), voucher.notes
    # (the gaskets not charged the PST: 7% of 111.60 owed, 7.81)
    lines = [
        line(1, 742.5, "6010", ["GST", "PST"], desc="Ball valves"),
        line(2, 111.6, "6020", ["GST"], desc="Gaskets"),
    ]
    part = invoice(lines, [tl("GST", "", 0.05, 854.1, 42.71), tl("PST", "BC", 0.07, 742.5, 51.98)], prov="BC")
    (voucher,), _ = jde_keying.vouchers([part], js, lambda final: SUPPLIER)
    assert "PST to self-assess: BC PST on 111.60. Tax area ZBCG holds no PST" in " ".join(voucher.notes), voucher.notes


def _two_lines_and_a_tax_kept(case: str) -> tuple[dict, jde_settings.JdeSettings, list[tuple[int, int, int]]]:
    """An invoice of two lines charged a tax kept in the expense (no Canadian tax: a city's lodging tax, a US sales
    tax), its settings and each pay item's (taxable, non-taxable, tax) in cents, each its own line's."""
    if case == "toronto-stay":  # two nights at 189.00: MAT 6% 22.68 (11.34 a night), the HST 13% on both, 52.09
        nights = [line(n, 189.0, "6400", ["HST"], desc=f"Room night {n}") for n in (1, 2)]
        taxes = [tl("OTHER", "", 0.06, 378.0, 22.68), tl("HST", "ON", 0.13, 400.68, 52.09)]
        made = invoice(nights, taxes, prov="ON", vendor_name="Harbourfront Hotel", invoice_date="2026-09-14")
        return made, prototype(), [(20034, 0, 2604), (20034, 0, 2605)]  # (the odd cent on the last)
    if case == "bc-pst-and-us-tax":  # code C: 500.00 and 300.00, 4% 32.00 (20.00, 12.00), GST 40.00, PST 56.00
        lines = [line(1, 500.0, taxes=["GST", "PST"], desc="Pump"), line(2, 300.0, taxes=["GST", "PST"], desc="Hose")]
        taxes = [
            tl("OTHER", "", 0.04, 800.0, 32.0),
            tl("GST", "", 0.05, 800.0, 40.0),
            tl("PST", "BC", 0.07, 800.0, 56.0),
        ]
        made = invoice(lines, taxes, prov="BC", vendor_name="Ridge Tools Inc")
        return made, company(), [(50000, 2000, 6000), (30000, 1200, 3600)]  # (the PST the area's: in the tax)
    sign = -1 if case == "us-sales-tax-credit" else 1  # 420.00 and 180.00: 6.5% 39.00 (27.30, 11.70), GST 30.00
    lines = [line(1, sign * 420.0, desc="Licence A"), line(2, sign * 180.0, desc="Licence B")]
    lines = [{**li, "taxes_applied": ["GST"]} for li in lines]
    taxes = [tl("OTHER", "", 0.065, sign * 600.0, sign * 39.0), tl("GST", "", 0.05, sign * 600.0, sign * 30.0)]
    made = invoice(lines, taxes, prov="AB", vendor_name="Ridge Tools Inc")
    return made, prototype(), [(sign * 42000, sign * 2730, sign * 2100), (sign * 18000, sign * 1170, sign * 900)]


@pytest.mark.parametrize("case", ["toronto-stay", "us-sales-tax", "us-sales-tax-credit", "bc-pst-and-us-tax"])
def test_a_pay_item_a_line_has_its_own_lines_amounts_with_a_tax_kept_in_the_expense_on_every_line(case):
    """B-3263: with a pay item a G/L line, under code V, a tax kept in the expense that is no Canadian tax (Toronto's
    MAT, a US sales tax) on two lines went into the lines' tax amounts and the gap onto the largest line: uneven tax
    amounts and a negative non-taxable amount. Each pay item now has its own line's taxable, non-taxable and tax
    amounts, together what one pay item sends to the cent; the keying sheet (one pay item) is as it was."""
    made, js, expected = _two_lines_and_a_tax_kept(case)
    columns = ("VLATXA", "VLATXN", "VLSTAM")
    (one,), _, _ = jde_zfiles.voucher_rows(made, SUPPLIER, js)
    js.line_numbering = jde_settings.MATCH_HEADER
    headers, _, _ = jde_zfiles.voucher_rows(made, SUPPLIER, js)
    got = [tuple(h[c] for c in columns) for h in headers]
    assert got == expected, got
    assert tuple(sum(row[i] for row in got) for i in range(3)) == tuple(one[c] for c in columns), one
    assert jde.validate([made], js, lambda final: SUPPLIER) == {}
    (voucher,), _ = jde_keying.vouchers([made], js, lambda final: SUPPLIER)
    assert (round(voucher.tax * 100), round(voucher.taxable * 100)) == (one["VLSTAM"], one["VLATXA"])


def test_a_pay_item_a_line_whose_kept_tax_cant_be_shared_is_held_from_the_batch_files():
    """B-3263: when a line's non-recoverable tax can't be told apart into its pay item's (code C's PST) and the tax
    kept in the expense beside it (here a distribution edited so the first line holds less than its share of the 4%
    tax), the voucher is held from the batch files with why, never sent with a negative amount; the keying sheet keys
    it as one pay item."""
    made, js, _ = _two_lines_and_a_tax_kept("bc-pst-and-us-tax")
    pump, hose = made["final_output"]["gl_distribution"][:2]
    for e, moved in ((pump, -40.0), (hose, 40.0)):
        e["non_recoverable_tax"], e["amount"] = (
            round(e["non_recoverable_tax"] + moved, 2),
            round(e["amount"] + moved, 2),
        )
    js.line_numbering = jde_settings.MATCH_HEADER
    (why,) = jde.validate([made], js, lambda final: SUPPLIER)[1]
    assert why.startswith("a pay item a G/L line (Settings → JD Edwards E1): the tax kept in the expense"), why
    (voucher,), held = jde_keying.vouchers([made], js, lambda final: SUPPLIER)
    assert held == [] and (voucher.tax, voucher.taxable) == (96.0, 800.0)


@pytest.mark.parametrize("other", [False, True], ids=["pst", "pst-and-a-4%-tax"])
def test_a_pay_item_a_line_with_a_discount_line_under_code_c_is_sent_with_its_own_lines_amounts(other):
    """B-3269 (B-3263): under code C with a pay item a G/L line, a discount line (a negative line on an invoice) was
    held from the batch files as a voucher whose kept tax can't be shared, its PST part (negative) taken as outside
    0 and the line's room by the invoice's sign. Its pay item carries its own line's negative amounts, as before."""
    lines = [line(1, 820.0, taxes=["GST", "PST"], desc="Pump"),
             line(2, -82.0, taxes=["GST", "PST"], desc="Volume discount 10%")]  # fmt: skip
    taxes = [tl("GST", "", 0.05, 738.0, 36.90), tl("PST", "BC", 0.07, 738.0, 51.66)]  # (41.00 - 4.10, 57.40 - 5.74)
    if other:  # 4% of 738.00: 29.52 (32.80 - 3.28), left in each line's non-taxable amount
        taxes.insert(0, tl("OTHER", "", 0.04, 738.0, 29.52))
    made, js = invoice(lines, taxes, prov="BC", vendor_name="Ridge Tools Inc"), company()
    js.line_numbering = jde_settings.MATCH_HEADER
    assert jde.validate([made], js, lambda final: SUPPLIER) == {}
    headers, _, _ = jde_zfiles.voucher_rows(made, SUPPLIER, js)
    kept = 3280 if other else 0
    assert [tuple(h[c] for c in ("VLATXA", "VLATXN", "VLSTAM")) for h in headers] == [
        (82000, kept, 9840),
        (-8200, -kept // 10, -984),
    ]


def pay_items_against_one(made: dict, js: jde_settings.JdeSettings, an8: str = SUPPLIER,
                          matched: Any = None) -> list[tuple[int, int, int]]:  # fmt: skip
    """Each pay item's (taxable, non-taxable, tax) with a pay item a G/L line, after asserting that the three amounts of
    each share one sign (a discount line's all at or below zero) and that together they are what one pay item sends."""
    columns = (("VLCTXA", "VLCTXN", "VLCTAM"), ("VLATXA", "VLATXN", "VLSTAM"))

    def rows(numbering: str) -> list[tuple[int, int, int]]:
        headers, _, _ = jde_zfiles.voucher_rows(made, an8, dataclasses.replace(js, line_numbering=numbering),
                                                matched=matched)  # fmt: skip
        return [tuple(int(h.get(c) or 0) for c in columns[h.get("VLCRRM") != "F"]) for h in headers]

    def grosses(numbering: str) -> int:
        headers, _, _ = jde_zfiles.voucher_rows(made, an8, dataclasses.replace(js, line_numbering=numbering),
                                                matched=matched)  # fmt: skip
        return sum(int(jde._gross_of(h, h.get("VLCRRM") == "F") or 0) for h in headers)

    (one,) = rows(jde_settings.SEQUENTIAL)
    each = rows(jde_settings.MATCH_HEADER)
    assert all(min(row) >= 0 or max(row) <= 0 for row in each), each
    assert tuple(sum(row[i] for row in each) for i in range(3)) == one, (each, one)
    assert grosses(jde_settings.MATCH_HEADER) == grosses(jde_settings.SEQUENTIAL)
    return each


def test_a_pay_item_a_line_of_a_lodging_tax_billed_as_a_line_inside_the_gsts_base_keeps_its_own_taxable_amount():
    """B-3274: a stay in Vancouver while the Major Events MRDT is in force, the MRDT (3%) and the Major Events MRDT
    (2.5%) billed as lines of their own and the PST (8%) as a tax, the GST charged on the room and all three taxes
    (T-22): 410.00, PST 32.80, MRDTs 12.30 and 10.25, GST 5% of 465.35 = 23.27. The taxable amount was shared by the
    lines' amounts, so each MRDT's pay item took a part of the PST's base and went out with a non-taxable amount below
    zero (12.30 taxable 13.23). Each pay item's taxable amount is now its own line's: the room's with the PST it keeps
    in the expense (442.80), each MRDT's its amount."""
    lines = [line(1, 410.0, "6431", ["GST", "PST"], desc="Room, 2 nights"),
             line(2, 12.30, "6431", ["GST"], desc="Municipal and regional district tax 3%"),
             line(3, 10.25, "6431", ["GST"], desc="Major events MRDT 2.5%")]  # fmt: skip
    taxes = [tl("PST", "BC", 0.08, 410.0, 32.80), tl("GST", "", 0.05, 465.35, 23.27)]
    made = invoice(lines, taxes, prov="BC", vendor_name="False Creek Suites", invoice_date="2026-04-08")
    js = prototype(line_numbering=jde_settings.MATCH_HEADER)
    assert jde.validate([made], js, lambda final: SUPPLIER) == {}
    # (the GST shared by the taxable amounts: 22.14, 0.62, 0.51, B-3284)
    assert pay_items_against_one(made, js) == [(44280, 0, 2214), (1230, 0, 62), (1025, 0, 51)]


def test_a_pay_item_a_lines_tax_amount_is_the_gst_on_its_own_taxable_amount():
    """B-3284: a pay item's tax amount is what JD Edwards works out from its taxable amount, so no pay item is off by
    the company's tax tolerance (J-38). A stay in Vancouver while the Major Events MRDT is in force (T-22): a room of
    380.00, PST 8% 30.40, the MRDT 3% 11.40 and the Major Events MRDT 2.5% 9.50 billed as lines of their own, GST 5% of
    431.30 = 21.57. The taxable amounts are 410.40, 11.40 and 9.50; the GST shared by the lines' amounts (20.45, 0.61,
    0.51) left the MRDT's pay item 0.04 over 5% of its 11.40. Shared by the taxable amounts: 20.52, 0.57 and 0.48."""
    lines = [line(1, 380.0, "6431", ["GST", "PST"], desc="Room, 2 nights"),
             line(2, 11.40, "6431", ["GST"], desc="Municipal and regional district tax 3%"),
             line(3, 9.50, "6431", ["GST"], desc="Major events MRDT 2.5%")]  # fmt: skip
    taxes = [tl("PST", "BC", 0.08, 380.0, 30.40), tl("GST", "", 0.05, 431.30, 21.57)]
    made = invoice(lines, taxes, prov="BC", vendor_name="Seawall Inn", invoice_date="2026-05-19")
    js = prototype(line_numbering=jde_settings.MATCH_HEADER)
    assert jde.validate([made], js, lambda final: SUPPLIER) == {}
    assert pay_items_against_one(made, js) == [(41040, 0, 2052), (1140, 0, 57), (950, 0, 48)]


def test_a_pay_item_a_line_of_a_meal_beside_a_stay_with_a_tax_inside_the_gsts_base_keeps_its_own_taxable_amount():
    """B-3274: in BC a room of 600.00 (PST 8% 48.00) with a 3% tax on it of 18.00 that the lodging taxes don't name,
    charged the GST with the room, and a dinner of 60.00 on a meals account: GST 5% of 678.00 = 33.90. The 18.00 inside
    the GST's base was shared over both lines, so the dinner's pay item had 61.64 taxable and -0.10 non-taxable. The
    room's taxable amount is now 618.00 and the dinner's 60.00, its non-taxable amount the half of its GST not claimed
    (D-90)."""
    lines = [line(1, 600.0, "6431", ["GST", "PST"], desc="Room, 3 nights"),
             line(2, 60.0, "6510", ["GST"], exempt=["PST"], desc="Dinner")]  # fmt: skip
    taxes = [tl("PST", "BC", 0.08, 600.0, 48.0), tl("OTHER", "BC", 0.03, 600.0, 18.0),
             tl("GST", "", 0.05, 678.0, 33.90)]  # fmt: skip
    made = invoice(lines, taxes, prov="BC", setup=meals_setup(), vendor_name="Kelp Bay Lodge", invoice_date=DAY)
    js = prototype(line_numbering=jde_settings.MATCH_HEADER)
    assert jde.validate([made], js, lambda final: SUPPLIER) == {}
    # (the GST 30.90 and 3.00, 5% of the dinner's own 60.00, half of it claimed: 1.50, B-3299)
    assert pay_items_against_one(made, js) == [(61800, 4800, 3090), (6000, 150, 150)]


def _yen_washers(small: float, gst: float, pst: float, big: float = 1400.0) -> dict:
    """Three small lines in yen with the GST and BC's PST, a pump with the GST alone, its distribution spread in cents
    (as one coded before a currency was read): each small line's PST rounded to the yen adds up to more than the PST,
    so the pump's G/L line is a yen short."""
    lines = [line(n, small, "6010", ["GST", "PST"], desc=f"Washer pack {n}") for n in (1, 2, 3)]
    lines.append(line(4, big, "6020", ["GST"], exempt=["PST"], desc="Pump"))
    taxes = [tl("GST", "", 0.05, 3 * small + big, gst), tl("PST", "BC", 0.07, 3 * small, pst)]
    made = invoice(lines, taxes, prov="BC", vendor_name="Kiso Seiki")
    made["final_output"]["currency"] = "JPY"
    return made


def test_a_pay_item_a_line_in_yen_puts_the_yen_left_over_where_no_amount_goes_below_zero():
    """B-3274: 11 yen three times with PST 2 yen (0.67 a line, a yen each), and 1,400 yen: GST 5% of 1,433 = 72. The
    pump's G/L line is 1,399 yen, and with the taxable amount shared by the lines' amounts its pay item went out 1,400
    taxable, -1 non-taxable. The yen goes onto a line with room for it."""
    made = _yen_washers(11.0, 72.0, 2.0)
    js = jde_settings.JdeSettings(currencies=["CAD", "JPY"], amount_mode=jde_settings.AMOUNT_TAX,
                                  line_numbering=jde_settings.MATCH_HEADER)  # fmt: skip
    js.tax_map["BC"] = jde_settings.TaxArea("ZGST", "V")
    assert jde.validate([made], js, lambda final: SUPPLIER) == {}
    assert pay_items_against_one(made, js) == [(12, 0, 1), (11, 1, 1), (11, 1, 1), (1399, 0, 69)]


def test_a_pay_item_a_line_whose_taxable_amount_cant_be_shared_soundly_is_held_from_the_batch_files():
    """B-3274: 8 yen three times, a GST of 0.4 yen each that rounds to none: such a pay item sends no taxable amount,
    and the pump's line has no room for the 24 yen, so no pay item a line can carry the GST's base without an amount
    below zero. Held from the batch files with why; the keying sheet keys it as one pay item."""
    made = _yen_washers(8.0, 71.0, 2.0)
    js = jde_settings.JdeSettings(currencies=["CAD", "JPY"], amount_mode=jde_settings.AMOUNT_TAX,
                                  line_numbering=jde_settings.MATCH_HEADER)  # fmt: skip
    js.tax_map["BC"] = jde_settings.TaxArea("ZGST", "V")
    (why,) = jde.validate([made], js, lambda final: SUPPLIER)[1]
    assert why.startswith("a pay item a G/L line (Settings → JD Edwards E1): the taxable amount"), why
    assert jde.validate([made], js, lambda final: SUPPLIER, files=False) == {}


def _us_use_tax(*lines: dict) -> tuple[dict, jde_settings.JdeSettings]:
    """A US company's invoice charging no tax, its use tax keyed on the voucher (D-312), a pay item a G/L line."""
    made = invoice(list(lines), [], prov="BC", company="00777", vendor_name="Larch Pumps",
                   **{COMPANY_TAX: {"tax_area": "ZUSA", "from": "the supplier's default"}})  # fmt: skip
    js = jde_settings.JdeSettings(amount_mode=jde_settings.AMOUNT_TAX, us_tax=jde_settings.US_TAX_KEYED,
                                  line_numbering=jde_settings.MATCH_HEADER,
                                  company_currencies={"00777": "USD"})  # fmt: skip
    made["final_output"]["currency"] = "USD"
    return made, js


def test_a_use_tax_voucher_with_a_line_marked_exempt_is_held_from_the_batch_files():
    """B-3294: a US company's use tax voucher, a valve kit of 1,240.00 and manuals of 515.00 marked exempt: as one pay
    item the whole 1,755.00 is taxable (D-312), but with a pay item a line the manuals' pay item went with the exempt
    code and no taxable amount, the pay items 1,240.00 taxable in all. Both now take each line's own code, and as the
    lines can't carry the voucher's taxable amount it is held from the batch files with why; the keying sheet keys
    it."""
    made, js = _us_use_tax(line(1, 1240.0, "6010", desc="Valve kit"),
                           line(2, 515.0, "6010", status="exempt", desc="Manuals"))  # fmt: skip
    (why,) = jde.validate([made], js, lambda final: SUPPLIER)[1]
    assert why.startswith("a pay item a G/L line (Settings → JD Edwards E1): the taxable amount"), why
    assert jde.validate([made], js, lambda final: SUPPLIER, files=False) == {}
    every = _us_use_tax(line(1, 1240.0, "6010", desc="Valve kit"), line(2, 515.0, "6010", desc="Manuals"))
    assert jde.validate([every[0]], every[1], lambda final: SUPPLIER) == {}
    assert pay_items_against_one(*every) == [(124000, 0, 0), (51500, 0, 0)]


def test_a_voucher_whose_pay_items_dont_add_up_to_one_pay_item_is_held_from_the_batch_files(monkeypatch):
    """B-3294: whatever puts them out, pay items a line that add up to other amounts than the voucher as one pay item
    are held from the batch files and the API with why, never sent: here a cent taken off the first pay item's tax."""
    made = invoice([line(1, 418.60, taxes=["GST"]), line(2, 77.40, taxes=["GST"])],
                   [tl("GST", "", 0.05, 496.0, 24.80)])  # fmt: skip
    js = company(line_numbering=jde_settings.MATCH_HEADER)
    assert jde.validate([made], js, lambda final: SUPPLIER) == {}
    split = jde_zfiles._line_pay_items

    def a_cent_off(v, settings):
        grosses, stams, *rest = split(v, settings)
        return (grosses, [stams[0] - 1, *stams[1:]], *rest)

    monkeypatch.setattr(jde_zfiles, "_line_pay_items", a_cent_off)
    (why,) = jde.validate([made], js, lambda final: SUPPLIER)[1]
    assert why == (
        "a pay item a G/L line (Settings → JD Edwards E1): its pay items add up to other amounts than the "
        "voucher as one pay item (non-taxable 0.01 against 0.00, tax 24.79 against 24.80), so JD Edwards "
        "would not take the voucher the keying sheet keys: key it from the keying sheet, as one pay item"
    )
    assert jde.validate([made], js, lambda final: SUPPLIER, files=False) == {}


SWEEP_TAXES = {
    "AB": [("GST", "", 0.05)],
    "ON": [("HST", "ON", 0.13)],
    "BC": [("GST", "", 0.05), ("PST", "BC", 0.07)],
    "QC": [("GST", "", 0.05), ("QST", "QC", 0.09975)],
    "MB": [("GST", "", 0.05), ("PST", "MB", 0.07)],
}


def _swept(seed: int) -> dict:
    """A made-up invoice of 2 to 5 lines drawn from ``seed``: some lines exempt, some free of the second tax, some on a
    meals account, now and then a discount line or a credit."""
    draw = random.Random(seed)
    prov = draw.choice(sorted(SWEEP_TAXES))
    sign = -1 if draw.random() < 0.15 else 1
    lines, bases = [], {}
    for n in range(1, draw.randint(2, 5) + 1):
        amount = sign * round(draw.uniform(0.4, 700), 2)
        if n > 1 and sign > 0 and draw.random() < 0.1:
            amount = -round(amount / 8, 2)
        gl = "6510" if draw.random() < 0.2 else "6010"
        if draw.random() < 0.1:
            lines.append(line(n, amount, gl, status="exempt"))
            continue
        types = [t for t, _, _ in SWEEP_TAXES[prov]]
        free = types[1:] if len(types) > 1 and (gl == "6510" or draw.random() < 0.3) else []
        lines.append(line(n, amount, gl, [t for t in types if t not in free], exempt=free))
        for t in types:
            if t not in free:
                bases[t] = round(bases.get(t, 0) + amount, 2)
    taxes = [tl(t, p, r, bases[t], round(bases[t] * r, 2)) for t, p, r in SWEEP_TAXES[prov] if bases.get(t)]
    return invoice(lines, taxes, prov=prov, setup=meals_setup())


@pytest.mark.parametrize("code", ["V", "C", "B", "E", "prototype"])
def test_a_seeded_sweep_of_each_code_sent_with_a_pay_item_a_line_adds_up_to_one_pay_item(code):
    """B-3274, B-3294: made-up invoices drawn from fixed seeds under each code (and the pilot's own set-up): each one
    the batch files take with a pay item a G/L line has pay items of one sign each, together what one pay item
    sends."""
    if code == "prototype":
        js = prototype()
    else:
        js = company()
        for province in ("BC", "QC"):
            js.tax_map[province] = jde_settings.TaxArea(js.tax_map[province].tax_area, code)
    sent = 0
    for seed in range(30):
        made = _swept(seed)
        if not jde.validate([made], dataclasses.replace(js, line_numbering=jde_settings.MATCH_HEADER),
                            lambda final: SUPPLIER):  # fmt: skip
            pay_items_against_one(made, js)
            sent += 1
    assert sent


@pytest.mark.parametrize("case", CASES, ids=[c.id for c in CASES])
def test_each_tax_case_sent_with_a_pay_item_a_line_has_no_amount_of_the_wrong_sign(case, tmp_path):
    """B-3274: every case of the table with a pay item a G/L line, unless held from the batch files: each pay item's
    taxable, non-taxable and tax amounts share one sign, and together they are what one pay item sends."""
    js, made = case.settings(), case.make()
    matched = None
    if case.store is not None:
        store = Store(tmp_path / "ap.db")
        case.store(store)
        matched = jde_keying.po_matches(store, [made], js.charge_account).get(1)
    if jde.validate([made], dataclasses.replace(js, line_numbering=jde_settings.MATCH_HEADER), lambda f: case.an8):
        return
    pay_items_against_one(made, js, case.an8, matched)


def test_each_invoice_of_the_made_up_day_sent_with_a_pay_item_a_line_has_no_amount_of_the_wrong_sign(chart_company):
    """B-3274: the made-up company's day of invoices (``bench.jde_invoices.NAMED``), each as read and coded, sent with
    a pay item a G/L line and tax amounts on the pay item: no amount of the wrong sign, together what one pay item
    sends (an invoice with an account left for a person is held, as it would be)."""
    store = chart_company.store
    js = dataclasses.replace(jde_settings.load(store), amount_mode=jde_settings.AMOUNT_TAX)
    sent = 0
    for _name, (_truth, invoice_id) in chart_company.invoices.items():
        stored = store.get_invoice(invoice_id)
        made = {**stored, "final_output": stored["ai_output"]}
        lookup = lambda final: SUPPLIER  # noqa: E731
        if not jde.validate([made], dataclasses.replace(js, line_numbering=jde_settings.MATCH_HEADER), lookup):
            pay_items_against_one(made, js)
            sent += 1
    assert sent


def match_rows(got: Outcome, rows: list[tuple], files: list[tuple]) -> None:
    """A PO-matched voucher: the keying sheet's Voucher Match rows (on the order, line, amount, account) and
    F0411Z1T's (line, amount); no G/L line of its own."""
    assert [(m.on_po, m.line, m.amount, m.account) for m in got.voucher.matches] == rows
    assert [(m["LNID"], m["AEXP"]) for m in got.match] == files


def retained(got: Outcome, held_back: float, due: float) -> None:
    """A subcontract's progress billing: its row retains the holdback, the sheet says the amount due now, and the
    batch files never carry it (the Retained Amount is keyed from the sheet, D-323)."""
    voucher = got.voucher
    assert [m.retained for m in voucher.matches] == [held_back]
    assert (voucher.retained, voucher.amount_due) == (held_back, due)
    assert voucher.doc_type == "ZP"
    assert len(got.files_held) == 1 and got.files_held[0].startswith(f"retains {held_back:,.2f}: the batch files")


def tax_date(got: Outcome, day: str) -> None:
    """The sheet says the Service/Tax date beside the tax area, the batch files send it (VLDSVJ): JD Edwards takes the
    area's rate in force on it (J-63, T-01)."""
    from ap_coder.erp import jde_formats

    assert got.voucher.tax_date == dt.date.fromisoformat(day)
    assert got.headers[0]["VLDSVJ"] == jde_formats.julian(day)


def foreign(got: Outcome) -> None:
    """A foreign voucher: its G/L lines' foreign amount (VNACR) and currency, the domestic one blank for R04110ZA to
    work out, and no rate mode on them (J-17)."""
    (line,) = got.dist
    assert (line["VNAA"], line["VNACR"], line["VNCRCD"]) == ("", 317500, "USD") and "VNCRRM" not in line


def charged(case: Case, *types: str) -> int:
    """The tax of ``types`` the case's invoice charges, in cents."""
    return round(100 * sum(t["tax_amount"] for t in case.make()["final_output"]["tax_lines"] if t["tax_type"] in types))


def amounts(header: dict[str, Any]) -> tuple[int, int, int, int]:
    """(gross, taxable, non-taxable, tax) of a pay item, from the currency's own columns (J-08)."""
    foreign = header["VLCRRM"] == "F"
    parts = ("VLCTXA", "VLCTXN", "VLCTAM") if foreign else ("VLATXA", "VLATXN", "VLSTAM")
    return (int(jde._gross_of(header, foreign)), *(int(header[p] or 0) for p in parts))


@pytest.mark.parametrize("case", [c for c in CASES if c.kind != "held"], ids=[c.id for c in CASES if c.kind != "held"])
def test_each_tax_case_keeps_its_codes_identity(case, tmp_path):
    """Each code's amounts as Oracle's tables have them (J-07, J-31 to J-37), whatever the figures: V (and B on an
    area that holds no PST, which accrues nothing) the gross = taxable + non-taxable + tax, the G/L lines the taxable
    and non-taxable; C the same, the PST charged in the G/L lines too; B the gross = taxable + non-taxable + the GST,
    the tax the GST and the use tax, the G/L lines taxable + non-taxable + the use tax; U the gross = taxable +
    non-taxable, the G/L lines the gross and the use tax; a share not recoverable (VLNRTA) in the G/L lines, the
    whole tax on the pay item; E no tax; a PO-matched voucher no G/L lines, its rows and the tax the gross; and on the
    keying sheet the G/L lines (or the rows) and the tax added, the PST JD Edwards accrues taken off, the gross."""
    got = outcome(case, tmp_path)
    (header,) = got.headers
    gross, taxable, other, tax = amounts(header)
    total = total_of(got.dist)
    gst = charged(case, "GST", "HST")
    if case.kind == "V":
        assert gross == taxable + other + tax and total == taxable + other
    elif case.kind == "C":
        assert gross == taxable + other + tax and tax == gst + charged(case, "PST")
        assert total == taxable + other + charged(case, "PST")
    elif case.kind == "B":
        use = tax - gst
        assert use == round(taxable * 7 / 100)  # (BC's PST, 7%, on what it is owed on)
        assert gross == taxable + other + gst and total == taxable + other + use
    elif case.kind == "U":
        assert gst == 0 and tax == round(taxable * 7 / 100)
        assert gross == taxable + other and total == gross + tax
    elif case.kind == "NR":
        share = int(header["VLNRTA"])
        assert gross == taxable + other + tax and total == taxable + other + share
        assert share == (tax + 1) // 2  # (the area's 50% of the whole tax, the half cent rounded up: J-04, T-05)
    elif case.kind == "E":
        assert tax == 0 and gross == taxable + other and total == gross
    elif case.kind in ("PO", "PB"):
        assert got.dist == [] and gross == taxable + other + tax
        assert sum(int(m["AEXP"]) for m in got.match) + tax == gross
    voucher = got.voucher
    assert voucher.balanced
    assert round(voucher.lines_total + voucher.added - voucher.accrued, 2) == voucher.gross == gross / 100
    if voucher.amount_due is not None:
        assert round(voucher.lines_total - voucher.retained + voucher.added, 2) == voucher.amount_due


# --- 2. The import cases: each kind of row through the real importer -----------------------------------------------


def pulled(tmp_path, store: Store, key: str, records: list[dict[str, Any]], **options: Any) -> dict[str, Any]:
    """``records`` (by JD Edwards' field names) as a pull's CSV file of report ``key``, titled as the build sheet
    titles it, loaded by ``jde import`` (``ops/jde_import``): what the run said of it."""
    from ap_coder.bench.jde_exports import BUILD_SHEET, write_pull
    from ap_coder.ops import jde_import

    folder = tmp_path / key
    write_pull(folder, key, [[r.get(f, "") for f, _title in BUILD_SHEET[key]] for r in records], "00001")
    parts, unknown = jde_import.discover([str(folder)])
    result = jde_import.run(store, parts, unknown=unknown, actor="test", **options)
    assert result["ok"], result
    (table,) = result["tables"].values()
    return table


def test_tax_areas_by_date_load_with_their_rates_dates_and_description(tmp_path):
    """J-01 to J-03: F4008 keeps a row an area a range of dates (EFTJ effective, EFDJ expired), its description in
    TAXA and its rates as percents. A made-up Nova Scotia area of two rows (15% until 31 March 2025, 14% from 1 April:
    T-01's dates) and a two-tax area: every row kept, and the area holds the rate of its row in force on the day."""
    from ap_coder.erp import jde_tax_areas

    store = Store(tmp_path / "ap.db")
    ns = {"TATXA1": "ZNSH", "TATAXA": "Nova Scotia HST (made up)", "TATA1": "9001"}
    said = pulled(tmp_path, store, "tax_areas", [
        {**ns, "TATXR1": 15, "TAEFTJ": "2010-07-01", "TAEFDJ": "2025-03-31"},
        {**ns, "TATXR1": 14, "TAEFTJ": "2025-04-01", "TAEFDJ": "2040-12-31"},
        {"TATXA1": "ZBCGP", "TATAXA": "BC GST and PST (made up)", "TATA1": "9002", "TATXR1": 5, "TATA2": "9003",
         "TATXR2": 7, "TAEFTJ": "2013-04-01", "TAEFDJ": "2040-12-31"}])  # fmt: skip
    assert (said["read"], said["imported"], said["skipped"]) == (3, 3, 0)
    areas = jde_settings.load(store).tax_areas
    assert areas["ZNSH"]["description"] == "Nova Scotia HST (made up)"
    assert [(e["effective"], e["expired"], e["rates"]) for e in areas["ZNSH"]["eras"]] == [
        ("2010-07-01", "2025-03-31", [15.0]), ("2025-04-01", "2040-12-31", [14.0])]  # fmt: skip
    js = jde_settings.load(store)
    held = {day: jde_tax_areas.area_taxes("ZNSH", "NS", dt.date.fromisoformat(day), js).rates
            for day in ("2025-03-31", "2025-04-01")}  # fmt: skip
    assert held == {"2025-03-31": {"HST": 15.0}, "2025-04-01": {"HST": 14.0}}
    assert jde_tax_areas.area_taxes("ZBCGP", "BC", dt.date(2026, 3, 12), js).rates == {"GST": 5.0, "PST": 7.0}


def test_payment_terms_a_blank_code_immediate_payment_and_a_discount_with_a_proximate_day_all_load(tmp_path):
    """J-57: a blank terms code is a row of F0014 (the commonest terms); a code for immediate payment (made-up IM,
    J-58) and a discount with a proximate day (made-up Z2: 2% by 10 days, due the 15th of the next month) are read
    as JD Edwards has them, none dropped."""
    from ap_coder.coding.terms import jde_meaning, payment

    store = Store(tmp_path / "ap.db")
    said = pulled(tmp_path, store, "payment_terms", [
        {"PNPTC": "", "PNPTD": "Commonest terms (made up)", "PNNDTP": 30},
        {"PNPTC": "IM", "PNPTD": "Immediate", "PNNDTP": 0},
        {"PNPTC": "Z2", "PNPTD": "2% 10, 15th prox", "PNDCP": ".02", "PNDCD": 10, "PNNDTP": 0, "PNPXDM": 1,
         "PNPXDD": 15}])  # fmt: skip
    assert (said["read"], said["imported"], said["skipped"]) == (3, 3, 0)
    table = store.jde_terms_table()
    assert sorted(table) == ["", "IM", "Z2"]
    issued = {"invoice_date": "2026-03-12", "grand_total": 500.0, "subtotal": 500.0}
    due = {code: payment(issued, 30, jde_meaning(code, table)) for code in table}
    assert {code: (p.due, p.discount_by, p.discount_amount) for code, p in due.items()} == {
        "": (dt.date(2026, 4, 11), None, 0.0), "IM": (dt.date(2026, 3, 12), None, 0.0),
        "Z2": (dt.date(2026, 4, 15), dt.date(2026, 3, 22), 10.0)}  # fmt: skip


def test_the_chart_keeps_posting_edit_x_and_a_code_outside_oracles_list_and_leaves_out_a_model_account(tmp_path):
    """J-24: posting edit code X takes postings; J-25: a code that is not Oracle's is kept and not posted to until
    the pilot tester decides on it; J-41: FMOD M marks a model account, a template never posted to, left out with its
    reason."""
    store = Store(tmp_path / "ap.db")
    row = {"GMCO": "00001", "GMMCU": "HQ", "GMLDA": 7}
    said = pulled(tmp_path, store, "chart", [
        {**row, "GMOBJ": "", "GMDL01": "Head office", "GMLDA": 3, "GMPEC": "N"},
        {**row, "GMOBJ": "6010", "GMDL01": "Supplies"}, {**row, "GMOBJ": "6020", "GMDL01": "Rentals", "GMPEC": "X"},
        {**row, "GMOBJ": "6030", "GMDL01": "Old code", "GMPEC": "Q"},
        {**row, "GMMCU": "ZMODEL", "GMOBJ": "6010", "GMDL01": "Model supplies", "GMFMOD": "M"}])  # fmt: skip
    assert said["read"] == 5
    assert [(r.bu, r.object, r.posting_edit) for r in store.chart_accounts()] == [
        ("HQ", "", "N"), ("HQ", "6010", ""), ("HQ", "6020", "X"), ("HQ", "6030", "Q")]  # fmt: skip
    text = " ".join(said["said"])
    assert "Rejected (model accounts (Model/Consolidated M), never posted to): 1" in text
    assert "Q 1 (not yet decided" in text and "X 1 (posted to)" in text
    pairs = store.account_pairs()
    assert [pairs.status("HQ", code) for code in ("6010", "6020", "6030")] == ["ok", "ok", "not_postable"]


def test_purchase_order_lines_keep_a_change_order_and_a_foreign_order_and_leave_out_what_is_no_orders_line(tmp_path):
    """J-53: a row of order number 0 is no order's line; J-52: a text line (line type T) orders nothing: both left
    out, counted. J-29: the order suffix is in F4311's key, so a change order's line 1.000 (suffix 001) is kept beside
    the order's own; J-56: a foreign order is kept in its own currency, from its foreign columns."""
    from ap_coder.coding.po import po_key

    store = Store(tmp_path / "ap.db")
    line_of = {"PDKCOO": "00001", "PDAN8": SUPPLIER, "ABALPH": "ACME LTD", "PDLNTY": "J", "PDUOM": "EA",
               "PDANI": "HQ.6010", "PDOMCU": "HQ", "PDOBJ": "6010", "PDTX": "Y", "PDEXR1": "V", "PDTXA1": "ZGST",
               "PDLTTR": "400", "PDNXTR": "510", "PDCRCD": "CAD", "PDTRDJ": "2026-02-02", "PDSFXO": "000"}  # fmt: skip
    said = pulled(tmp_path, store, "purchase_orders", [
        {**line_of, "PDDOCO": 0, "PDDCTO": "ZM", "PDLNID": 0, "PDDSC1": "PLACEHOLDER", "PDUORG": 0, "PDAEXP": 0},
        {**line_of, "PDDOCO": 4500031, "PDDCTO": "ZM", "PDLNID": 1, "PDDSC1": "GRAVEL 20 MM", "PDUORG": 40,
         "PDUOPN": 40, "PDPRRC": 18.5, "PDAEXP": 740, "PDAOPN": 740},
        {**line_of, "PDDOCO": 4500031, "PDDCTO": "ZM", "PDLNID": 2, "PDLNTY": "T", "PDDSC1": "DELIVER TO GATE 3",
         "PDUORG": 0, "PDAEXP": 0},
        {**line_of, "PDDOCO": 4500031, "PDDCTO": "ZM", "PDSFXO": "001", "PDLNID": 1, "PDDSC1": "GRAVEL EXTRA LOADS",
         "PDUORG": 10, "PDUOPN": 10, "PDPRRC": 18.5, "PDAEXP": 185, "PDAOPN": 185},
        {**line_of, "PDDOCO": 4500032, "PDDCTO": "ZB", "PDLNID": 1, "PDDSC1": "PUMP SEALS", "PDCRCD": "USD",
         "PDUORG": 12, "PDUOPN": 12, "PDPRRC": 54.0, "PDAEXP": 648, "PDAOPN": 648, "PDFRRC": 40.5, "PDFEA": 486,
         "PDFAP": 486}])  # fmt: skip
    # (the two rows skipped are counted so, not as loaded: B-3487)
    assert (said["read"], said["imported"], said["skipped"]) == (5, 3, 2) and "2 rows skipped" in said["said"][0]
    gravel = store.purchase_order(po_key("4500031"))
    assert [(li["erp_line"], li["order_suffix"], li["amount"]) for li in gravel["lines"]] == [
        ("1.000", "", 740.0), ("1.000", "001", 185.0)]  # fmt: skip
    seals = store.purchase_order(po_key("4500032"))
    assert (seals["order_type"], seals["currency"], [(li["unit_price"], li["amount"]) for li in seals["lines"]]) == (
        "ZB", "USD", [(40.5, 486.0)])  # fmt: skip
    assert store.purchase_order(po_key("0")) is None and store.open_po_count() == 2


def test_the_voucher_list_keeps_a_pay_items_extension_and_a_voided_voucher_is_never_a_duplicate(tmp_path):
    """J-29: the pay item extension (SFXE) is in F0411's key, so a posted voucher's adjusting row (extension 1, its
    adjusting document type) is its own row, not a second voucher; J-11: a voided pay item (VOD set) leaves the list,
    so an invoice whose only voucher was voided is no duplicate of it, whether its gross went to 0.00 or the list kept
    it (then only the flag tells). J-27: the voided voucher's G/L lines (Reverse or Void V) teach nothing."""
    store = Store(tmp_path / "ap.db")
    pay_item = {"RPDCT": "PV", "RPKCO": "00001", "RPSFX": "001", "RPAN8": SUPPLIER, "RPALPH": "ACME LTD",
                "RPCRCD": "CAD", "RPPST": "P", "RPICU": "7001", "RPMCU": "HQ", "RPAAP": 0}  # fmt: skip
    said = pulled(tmp_path, store, "vouchers", [
        {**pay_item, "RPDOC": 7101, "RPSFXE": 0, "RPVINV": "ZX-881", "RPDIVJ": "2026-01-08", "RPDGJ": "2026-01-08",
         "RPAG": 1312.50},
        {**pay_item, "RPDOC": 7101, "RPSFXE": 1, "RPDCTA": "PE", "RPVINV": "ZX-881", "RPDIVJ": "2026-01-08",
         "RPDGJ": "2026-01-20", "RPAG": -12.50},
        {**pay_item, "RPDOC": 7102, "RPSFXE": 0, "RPVINV": "ZX-882", "RPDIVJ": "2026-01-09", "RPDGJ": "2026-01-09",
         "RPAG": 0, "RPVOD": "V"},
        {**pay_item, "RPDOC": 7103, "RPSFXE": 0, "RPVINV": "ZX-883", "RPDIVJ": "2026-01-12", "RPDGJ": "2026-01-12",
         "RPAG": 455.0, "RPVOD": "V"}])  # fmt: skip
    assert (said["read"], said["skipped"]) == (4, 0)
    assert store.erp_register_count() == 1
    assert [v["total"] for v in store.in_erp("ACME LTD", "ZX-881", 1300.0)] == [1300.0]  # (the gross as changed)
    assert store.in_erp("ACME LTD", "ZX-882", 640.0) == [] and store.in_erp("ACME LTD", "ZX-883", 455.0) == []
    gl_line = {"GLDCT": "PV", "GLKCO": "00001", "GLAN8": SUPPLIER, "ABALPH": "ACME LTD", "GLCRCD": "CAD",
               "GLLT": "AA", "GLEXA": "ACME LTD"}  # fmt: skip
    said = pulled(tmp_path, store, "gl_lines", [
        {**gl_line, "GLDOC": 7101, "GLDGJ": "2026-01-08", "GLJELN": 1, "GLANI": "HQ.6010", "GLAA": 1250.0,
         "GLEXR": "GRAVEL", "GLVINV": "ZX-881"},
        {**gl_line, "GLDOC": 7102, "GLDGJ": "2026-01-09", "GLJELN": 1, "GLANI": "HQ.6020", "GLAA": 609.52,
         "GLEXR": "RENTAL", "GLVINV": "ZX-882", "GLRE": "V"},
        {**gl_line, "GLDOC": 7102, "GLDGJ": "2026-01-15", "GLJELN": 2, "GLANI": "HQ.6020", "GLAA": -609.52,
         "GLEXR": "VOID", "GLVINV": "ZX-882", "GLRE": "V"}])  # fmt: skip
    assert said["read"] == 3
    assert [li["remark"] for v in store.journal_vouchers() for li in v["lines"]] == ["GRAVEL"]


# --- 3. A pull in parts: the made-up company's tables as CSV parts, loaded by ``jde import`` ------------------------


@pytest.fixture(scope="module")
def truth():
    from ap_coder.bench import jde_company

    return jde_company.build(1, "small", 2024)


def run_pull(store: Store | None, folder, **options: Any) -> dict[str, Any]:
    from ap_coder.ops import jde_import

    parts, unknown = jde_import.discover([str(folder)])
    return jde_import.run(store, parts, unknown=unknown, actor="test", **options)


def kept(store: Store) -> dict[str, int]:
    """What a pull left in the database, table by table."""
    return {"accounts": len(store.chart_accounts()), "suppliers": store.master_vendor_count(),
            "vouchers": store.erp_register_count(), "coding": len(store.journal_vouchers()),
            "orders": store.open_po_count(), "terms": len(store.jde_terms_table()),
            "areas": len(jde_settings.load(store).tax_areas)}  # fmt: skip


def field_at(key: str, name: str) -> int:
    """Where JD Edwards' field ``name`` is in a row of report ``key`` (the build sheet's order)."""
    from ap_coder.bench.jde_exports import BUILD_SHEET

    return [f for f, _title in BUILD_SHEET[key]].index(name)


@pytest.mark.parametrize("display", [False, True], ids=["plain", "as-displayed"])
def test_the_parts_of_a_table_load_as_one_table_each_row_once(tmp_path, truth, display):
    """A pull of every table, the voucher list, the G/L lines and the chart cut into parts of 50 rows (a voucher's
    rows split across two parts where the count falls): each table is one load, every voucher once, as many as the
    made-up company has; written plainly or as a report writer displays each cell (``display``)."""
    from ap_coder.bench import jde_exports as made

    written = made.pull_csvs(tmp_path / "pull", truth, part_rows=50, display=display)
    assert all(len(written[key]) > 2 for key in ("vouchers", "gl_lines", "chart")), written
    store = Store(tmp_path / "ap.db")
    result = run_pull(store, tmp_path / "pull")
    assert result["ok"] and result["unknown"] == [], result
    rows = made.pull_rows(truth)
    assert result["tables"]["vouchers"]["read"] == len(rows["vouchers"])
    assert result["tables"]["journal"]["read"] == len(rows["gl_lines"])
    got = kept(store)
    assert got["coding"] == len(truth.vouchers) and got["vouchers"] == len({(v.supplier, v.invoice_number)
                                                                            for v in truth.vouchers})  # fmt: skip
    assert got["orders"] == len({li.order for li in made.open_po_lines(truth)}) and all(got.values()), got
    again = run_pull(store, tmp_path / "pull")
    assert again["ok"] and kept(store) == got


def test_a_second_pull_adds_its_new_rows_takes_a_changed_order_and_a_void_and_nothing_twice(tmp_path, truth):
    """The pull of the next day: the vouchers of November and December (new), one of January's voided (its pay item
    at 0.00 with the void flag, J-11; its G/L lines marked V, J-27), and an order whose first line was changed (twice
    the quantity). Nothing is lost or counted twice; the void leaves the voucher list and the learning; the order is
    as changed; loaded again, nothing changes."""
    from ap_coder.bench import jde_exports as made
    from ap_coder.coding.po import po_key

    rows = made.pull_rows(truth)
    early = {str(v.document) for v in truth.vouchers if v.gl_date.month <= 10}
    first, second = tmp_path / "first", tmp_path / "second"
    for key in ("vouchers", "gl_lines"):
        made.write_pull(first, key, [r for r in rows[key] if str(r[0]) in early], "00210", part_rows=40)
    made.write_pull(first, "purchase_orders", rows["purchase_orders"], "00210")
    store = Store(tmp_path / "ap.db")
    assert run_pull(store, first)["ok"]
    before = kept(store)
    assert before["coding"] == len(early)

    voided = next(v for v in truth.vouchers if str(v.document) in early)
    gross, vod, re_ = field_at("vouchers", "RPAG"), field_at("vouchers", "RPVOD"), field_at("gl_lines", "GLRE")
    void_items = [[*r[:gross], 0.0, 0.0, *r[gross + 2 : vod], "V", *r[vod + 1 :]]
                  for r in rows["vouchers"] if str(r[0]) == str(voided.document)]  # fmt: skip
    void_lines = [[*r[:re_], "V", *r[re_ + 1 :]] for r in rows["gl_lines"] if str(r[0]) == str(voided.document)]
    late = {key: [r for r in rows[key] if str(r[0]) not in early] for key in ("vouchers", "gl_lines")}
    made.write_pull(second, "vouchers", [*void_items, *late["vouchers"]], "00210", part_rows=40)
    made.write_pull(second, "gl_lines", [*void_lines, *late["gl_lines"]], "00210", part_rows=40)
    order = rows["purchase_orders"][0]
    at = {name: field_at("purchase_orders", name) for name in ("PDUORG", "PDUOPN", "PDAEXP", "PDAOPN")}
    changed = list(order)
    for n in at.values():
        changed[n] = 2 * order[n]
    made.write_pull(second, "purchase_orders", [changed, *rows["purchase_orders"][1:]], "00210")
    result = run_pull(store, second)
    assert result["ok"], result
    after = kept(store)
    assert after["coding"] == len(truth.vouchers) - 1  # (the void teaches nothing, B-3107)
    assert after["vouchers"] == len({(v.supplier, v.invoice_number) for v in truth.vouchers}) - 1
    assert after["orders"] == before["orders"]
    line = next(li for li in store.purchase_order(po_key(str(order[0])))["lines"] if li["line_number"] == 2)
    assert (line["quantity"], line["amount"]) == (2 * order[at["PDUORG"]], 2 * order[at["PDAEXP"]])
    assert run_pull(store, second)["ok"] and kept(store) == after


def kept_rows(store: Store) -> dict[str, list[tuple]]:
    """The register and the past coding row by row, as the checks and the learning read them: each voucher of JD
    Edwards (its key, bill, dates, document, batch, currency) and each bill (with its copies); each voucher of the past
    coding counted (its document, date, supplier, amounts, flags and identity) with its lines."""
    with store._conn() as conn:
        vouchers = sorted(tuple(r) for r in conn.execute(
            "SELECT erp_key, vendor_key, number_key, total, invoice_date, document, batch, currency, gl_date "
            "FROM erp_vouchers"))  # fmt: skip
        bills = sorted(tuple(r) for r in conn.execute(
            "SELECT vendor_key, number_key, total, vendor_name, invoice_number, invoice_date, copies, an8 "
            "FROM erp_invoices"))  # fmt: skip
        coding = sorted(tuple(r) for r in conn.execute(
            "SELECT v.company, v.doc_type, v.document, v.gl_date, v.supplier_key, v.gross, v.tax, v.affiliate, "
            "v.credit, v.balanced, v.coding_lines, v.identity, (SELECT json_group_array(json_array(l.account, "
            "l.amount, l.remark, l.kind, l.subledger, l.subledger_type, l.units, l.line_number)) FROM (SELECT * FROM "
            "journal_lines WHERE voucher_id = v.id ORDER BY account, amount, remark) l) FROM journal_vouchers v "
            "WHERE v.counted = 1"))  # fmt: skip
    return {"vouchers": vouchers, "bills": bills, "coding": coding}


@pytest.mark.parametrize("display", [False, True], ids=["plain", "as-displayed"])
def test_a_delta_pull_of_the_rows_changed_since_keeps_what_a_whole_pull_of_the_same_state_keeps(
        tmp_path, truth, display):  # fmt: skip
    """A company refreshing by the rows changed since its last pull (Date Updated, J-71), loaded in the default mode:
    a whole pull in parts, then a delta holding one pay item of a voucher of three (paid: its open amount 0.00 and pay
    status P, J-72), one changed line of a document of four, a new voucher and a void (its pay items at 0.00 with the
    void flag, J-11; its G/L lines marked V, J-27). The register and the past coding are, row by row, what a whole
    pull of the same final state keeps; the same delta again, and cut into other parts, grows nothing (B-3257,
    B-3259, B-3260). The set-up tables' rows changed since come with it (a new dated row of a tax area, at another
    rate, and another area's description changed; a payment term changed; a new AAI): each is merged by its table's
    key, as a whole pull of the final state keeps it (J-95, B-3414). Each pull written plainly, or as a report writer
    displays each cell (``display``)."""
    from collections import Counter

    from ap_coder.bench import jde_exports as made

    rows = made.pull_rows(truth)
    items, lines = Counter(str(r[0]) for r in rows["vouchers"]), Counter(str(r[0]) for r in rows["gl_lines"])
    paid = next(doc for doc, n in items.items() if n == 3)
    changed = next(doc for doc, n in lines.items() if n >= 4 and doc != paid)
    new, void = [doc for doc in items if doc not in (paid, changed) and items[doc] == 1][:2]
    keys = ("vouchers", "gl_lines")
    setup = ("tax_areas", "payment_terms", "aai")
    at = {key: {name: field_at(key, name) for name, _title in made.BUILD_SHEET[key]} for key in (*keys, *setup)}

    def set_(row: list, key: str, **cells: Any) -> list:
        row = list(row)
        for name, value in cells.items():
            row[at[key][name]] = value
        return row

    first_item = next(r for r in rows["vouchers"] if str(r[0]) == paid)
    first_line = next(r for r in rows["gl_lines"] if str(r[0]) == changed)
    delta = {
        "vouchers": [set_(first_item, "vouchers", RPAAP=0.0, RPPST="P"),
                     *[r for r in rows["vouchers"] if str(r[0]) == new],
                     *[set_(r, "vouchers", RPAG=0.0, RPAAP=0.0, RPVOD="V") for r in rows["vouchers"]
                       if str(r[0]) == void]],
        "gl_lines": [set_(first_line, "gl_lines", GLEXR="Changed since the last pull"),
                     *[r for r in rows["gl_lines"] if str(r[0]) == new],
                     *[set_(r, "gl_lines", GLRE="V") for r in rows["gl_lines"] if str(r[0]) == void]],
    }  # fmt: skip
    final = {key: [next((d for d in delta[key] if d[0] == r[0] and d[3:5] == r[3:5] and (
        key == "vouchers" or d[at[key]["GLJELN"]] == r[at[key]["GLJELN"]])), r) for r in rows[key]]
        for key in keys}  # fmt: skip
    areas = {str(r[0]): r for r in rows["tax_areas"]}
    setup_delta = {
        "tax_areas": [set_(areas["ON-HST"], "tax_areas", TATXR1=14, TAEFTJ=made._date(dt.date(2041, 1, 1)),
                           TAEFDJ=made._date(dt.date(2045, 12, 31))),
                      set_(areas["CDNGST"], "tax_areas", TATAXA="GST only, renamed")],
        "payment_terms": [set_(rows["payment_terms"][1], "payment_terms", PNNDTP=60)],
        "aai": [set_(rows["aai"][0], "aai", KGITEM="PCRETN", KGOBJ="2115", KGDL01="Retainage payable")],
    }  # fmt: skip
    setup_final = {
        "tax_areas": [setup_delta["tax_areas"][1] if r is areas["CDNGST"] else r for r in rows["tax_areas"]]
        + setup_delta["tax_areas"][:1],
        "payment_terms": [setup_delta["payment_terms"][0] if n == 1 else r
                          for n, r in enumerate(rows["payment_terms"])],
        "aai": [*rows["aai"], *setup_delta["aai"]],
    }  # fmt: skip
    for key in setup:
        made.write_pull(tmp_path / "whole", key, rows[key], "00210", display=display)
        made.write_pull(tmp_path / "delta", key, setup_delta[key], "00210", display=display)
        made.write_pull(tmp_path / "again", key, setup_delta[key], "00210", display=display)
        made.write_pull(tmp_path / "final", key, setup_final[key], "00210", display=display)
    for key in keys:
        whole = [r for r in rows[key] if str(r[0]) != new]
        made.write_pull(tmp_path / "whole", key, whole, "00210", part_rows=40, display=display)
        made.write_pull(tmp_path / "delta", key, delta[key], "00210", display=display)
        made.write_pull(tmp_path / "again", key, delta[key], "00210", part_rows=2, display=display)
        made.write_pull(tmp_path / "final", key, final[key], "00210", part_rows=40, display=display)
    store = Store(tmp_path / "ap.db")
    assert run_pull(store, tmp_path / "whole")["ok"]
    result = run_pull(store, tmp_path / "delta")
    assert result["ok"], result
    fresh = Store(tmp_path / "fresh.db")
    assert run_pull(fresh, tmp_path / "final")["ok"]
    expected = kept_rows(fresh)
    assert kept_rows(store) == expected

    def tables(kept: Store) -> dict[str, Any]:
        return {card: kept.get_setting(jde_loads.TABLE_SETTING[card]) for card in ("areas", "terms", "aai")}

    assert tables(store) == tables(fresh)
    assert len(json.loads(tables(store)["areas"])["ON-HST"]["eras"]) == 2
    assert void not in {r[5] for r in expected["vouchers"]} and new in {r[5] for r in expected["vouchers"]}
    assert result["tables"]["journal"]["changed"]["first"] == [changed], result["tables"]["journal"]

    def sizes(kept: Store) -> tuple[int, ...]:
        tables = ("erp_vouchers", "erp_invoices", "journal_vouchers", "journal_lines")
        with kept._conn() as conn:
            return tuple(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] for table in tables)

    before = sizes(store)
    for again in ("delta", "again"):
        assert run_pull(store, tmp_path / again)["ok"]
        assert kept_rows(store) == expected and sizes(store) == before, again
        assert tables(store) == tables(fresh), again


# What differs between two loads of the same rows and is no reading of them: when, by which file, a random mark (and
# what was worked out of them kept under the database's own marks: ``learned_whole``'s stamp, D-396).
LOAD_MARKS = {"id", "seen", "items_seen", "hash", "detail", "file_id", "voucher_id", "stamp"}
# (and the order a file's dates showed: a plain one's YYYY-MM-DD show none)
SETTINGS_MARKS = {"chart_active", "chart_hash", "rule_use_since", "summary_id", "seen_files", "jde_date_orders"}
PAGE_MARKS = {"ephemeral"}  # (what a page shows of a load once, under a random token)


def every_row(store: Store) -> dict[str, list[str]]:
    """Every table of the database row by row, sorted, but what marks a load rather than what it read
    (``LOAD_MARKS``, ``SETTINGS_MARKS``, ``PAGE_MARKS``, a time a row was written)."""
    import sqlite3

    out = {}
    with sqlite3.connect(store.path) as conn:
        for (table,) in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'"):
            names = [r[1] for r in conn.execute(f"PRAGMA table_info({table})")]
            kept = [n for n in names if n not in LOAD_MARKS and not n.endswith(("_at", "_id"))]
            where = f" WHERE key NOT IN ({', '.join(repr(k) for k in SETTINGS_MARKS)})" if table == "settings" else ""
            if kept and table not in PAGE_MARKS:
                cells = ", ".join(f'"{n}"' for n in kept)
                out[table] = sorted(repr(r) for r in conn.execute(f"SELECT {cells} FROM {table}{where}"))
    return out


def resaved_in_excel(folder, to) -> None:
    """A pull's CSV files as Excel saves them again: an amount of 1,000 or more with thousands separators, a date
    YYYY-MM-DD."""
    import csv
    import io
    import re

    to.mkdir()
    for path in sorted(folder.iterdir()):
        rows = list(csv.reader(io.StringIO(path.read_bytes().decode("utf-8-sig"))))
        for row in rows[1:]:
            for n, cell in enumerate(row):
                if re.fullmatch(r"-?\d*\.\d\d", cell) and abs(float(cell)) >= 1000:
                    row[n] = f"{float(cell):,.2f}"
                elif day := re.fullmatch(r"(\d\d)/(\d\d)/(\d{4})", cell):
                    row[n] = f"{day[3]}-{day[1]}-{day[2]}"
        text = io.StringIO()
        csv.writer(text, lineterminator="\r\n").writerows(rows)
        (to / path.name).write_bytes(text.getvalue().encode("utf-8-sig"))


def odd_lines(truth) -> list:
    """The made-up company's open PO lines with one of them line .999, half a unit at 1.48 (0.74, under 1: '.74'), its
    order dated so its receipt shows the month first (09/23)."""
    from decimal import Decimal

    from ap_coder.bench import jde_exports as made

    lines = made.open_po_lines(truth)
    lines[0] = dataclasses.replace(lines[0], line=Decimal("0.999"), ordered=Decimal("0.5"), unit_cost=Decimal("1.48"),
                                   received=Decimal("0.5"), order_date=dt.date(2026, 9, 16))  # fmt: skip
    return lines


COMPANY_ROW = {"CCCO": "00210", "CCNAME": "Maple Ridge Holdings Ltd.", "CCCRCD": "CAD", "ALCTR": "CA", "CCDTPN": "R",
               "CCDFYJ": dt.datetime(2024, 1, 1)}  # fmt: skip


def test_a_pull_as_a_report_writer_displays_it_or_resaved_in_excel_keeps_what_the_plain_pull_keeps(
        tmp_path, truth):  # fmt: skip
    """The made-up company's whole pull written three ways and loaded by ``jde import``: plainly (2024-01-15, 0, 1),
    as a report writer displays each cell (amounts '.00' and '-86.40', a PO line '.999' and '2.000', a G/L line
    '1.0', quantities '.5000', dates 01/15/2024 and empty when unset, pay item '001'), and that saved again by Excel
    (1,234.56, 2024-01-15). Every table of the three databases is the same row by row: a voucher's rows kept with
    their dates as dates and their amounts as numbers, whichever way the file wrote them (B-3271)."""
    from ap_coder.bench import jde_exports as made

    rows = made.pull_rows(truth, odd_lines(truth), [COMPANY_ROW])
    kept = {}
    for name, display in (("plain", False), ("displayed", True)):
        for key, table in rows.items():
            made.write_pull(tmp_path / name, key, table, "00210", part_rows=40, display=display)
    resaved_in_excel(tmp_path / "displayed", tmp_path / "excel")
    assert ".999," in (tmp_path / "displayed" / "F4311_00210_P01.csv").read_text("utf-8-sig")
    for name in ("plain", "displayed", "excel"):
        store = Store(tmp_path / f"{name}.db")
        result = run_pull(store, tmp_path / name)
        assert result["ok"] and result["unknown"] == [], result
        kept[name] = every_row(store)
    assert kept["plain"]["po_receipts"] and kept["plain"]["erp_vouchers"]
    for name in ("displayed", "excel"):
        differ = [t for t in kept["plain"] if kept[name].get(t) != kept["plain"][t]]
        assert not differ, (name, {t: [r for r in kept[name][t] if r not in kept["plain"][t]][:2] for t in differ})


def test_replace_by_company_keeps_another_companys_vouchers_and_a_dry_run_writes_nothing(tmp_path, truth):
    """``--mode replace --by-company`` empties the vouchers of the pull's companies only (D-369); ``--dry-run`` counts
    each table's rows and writes nothing, the database file unchanged to the byte."""
    import contextlib
    import hashlib
    import io
    import json

    from ap_coder.bench import jde_exports as made
    from ap_coder.ops import cli

    rows = made.pull_rows(truth)["vouchers"]
    company = field_at("vouchers", "RPKCO")
    other = [[*r[:company], "00299", *r[company + 1 :]] for r in rows[:30]]
    made.write_pull(tmp_path / "both", "vouchers", [*rows, *other], "00210", part_rows=50)
    store = Store(tmp_path / "ap.db")
    assert run_pull(store, tmp_path / "both")["ok"]
    theirs = {b["invoice_number"] for b in store.erp_register(companies=True) if "00299" in b["companies"]}
    assert len(theirs) == len({r[field_at("vouchers", "RPVINV")] for r in other})
    made.write_pull(tmp_path / "ours", "vouchers", rows, "00210", part_rows=50)
    assert run_pull(store, tmp_path / "ours", mode="replace", by_company=True)["ok"]
    assert {b["invoice_number"] for b in store.erp_register(companies=True) if "00299" in b["companies"]} == theirs

    db = tmp_path / "dry.db"
    Store(db)
    made.pull_csvs(tmp_path / "pull", truth, part_rows=50)
    digest = hashlib.sha256(db.read_bytes()).hexdigest()
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = cli.main(["--db", str(db), "jde", "import", str(tmp_path / "pull"), "--dry-run", "--json"])
    said = json.loads(out.getvalue())
    assert code == 0 and said["ok"] and said["tables"]["journal"]["read"] == len(made.pull_rows(truth)["gl_lines"])
    assert all(t["imported"] == 0 for t in said["tables"].values())
    assert hashlib.sha256(db.read_bytes()).hexdigest() == digest and not Store(db).erp_register_count()


@pytest.mark.slow
def test_the_groups_whole_set_as_a_pull_of_10000_row_parts_loads_in_chunks_with_memory_bounded(tmp_path, monkeypatch):
    """The made-up group's whole set (``jde_group.with_history``: over 10,000 rows of the voucher list, the open PO
    lines and the receipts, over 20,000 G/L lines) as a pull in parts of 10,000 rows, loaded with chunks of 2,000 rows:
    every table in several parts loads whole, each chunk of the voucher list and the G/L lines at most 2,000 rows and
    cut where a voucher ends, tracemalloc's peak under 80 MB (about 50 MB, most of it the open PO lines, which load as
    one because an order's lines replace its own). About 40 s."""
    import time
    import tracemalloc

    from ap_coder.bench import jde_group
    from ap_coder.ops import jde_import

    books = jde_group.with_history(jde_group.construction_books(1, dt.date(2026, 12, 2)))
    written = jde_group.pull_csvs(tmp_path / "pull", books, whole=True, part_rows=10_000)
    rows = jde_group.pull_rows(books, whole=True)
    assert {key: len(written[key]) for key in ("vouchers", "gl_lines", "purchase_orders", "receivers")} == {
        "vouchers": 2, "gl_lines": 3, "purchase_orders": 2, "receivers": 2}  # fmt: skip
    sizes: dict[str, list[int]] = {"journal": [], "vouchers": []}
    journal, vouchers = jde_import.journal_cmd.load, Store.import_erp_vouchers

    def journal_chunk(store, data, name, **kwargs):
        sizes["journal"].append(data.count(b"\n") - 1)
        return journal(store, data, name, **kwargs)

    def voucher_chunk(store, found, *args, **kwargs):
        found = list(found)
        sizes["vouchers"].append(len(found))
        return vouchers(store, found, *args, **kwargs)

    monkeypatch.setattr(jde_import.journal_cmd, "load", journal_chunk)
    monkeypatch.setattr(Store, "import_erp_vouchers", voucher_chunk)
    store = Store(tmp_path / "ap.db")
    started = time.monotonic()
    tracemalloc.start()
    try:
        result = run_pull(store, tmp_path / "pull", chunk_rows=2_000)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert result["ok"], result
    assert {t: result["tables"][t]["read"] for t in ("vouchers", "journal", "pos", "receivers")} == {
        "vouchers": len(rows["vouchers"]), "journal": len(rows["gl_lines"]), "pos": len(rows["purchase_orders"]),
        "receivers": len(rows["receivers"])}  # fmt: skip
    assert sum(sizes["journal"]) == len(rows["gl_lines"]) and max(sizes["journal"]) <= 2_000
    assert len(sizes["journal"]) >= len(rows["gl_lines"]) // 2_000 and max(sizes["vouchers"]) <= 2_000
    assert len(store.journal_vouchers()) == len(books.vouchers)
    assert peak < 80 * 2**20, f"{peak / 2**20:.1f} MB in {time.monotonic() - started:.0f} s"


@pytest.mark.slow
def test_a_small_pilot_day_loaded_from_a_pull_in_parts_is_the_day_loaded_from_the_workbook(tmp_path):
    """The rehearsal in small (D-386: ``python -m ap_coder.bench pilotday --whole-set --load pull``): the made-up
    group's whole set, with a little history, loaded once from the master workbook as the guide has it and once by
    ``jde import`` from CSV parts of 150 rows; a few invoices of the day each way. The scorecard, the misses, which
    invoices were approved and every cell of the keying sheet are the same, and every check line balances."""
    import io
    import json

    import openpyxl

    from ap_coder.bench import pilot_day

    counts = {category: 0 for category, _n, _what in pilot_day.CATEGORIES}
    counts.update(po=2, office=2, jobs=1, credit=1, us=1)
    days = {}
    for load in ("workbook", "pull"):
        out = tmp_path / load
        report = pilot_day.run(out, seed=3, counts=counts, scanned=0.0, on=dt.date(2026, 12, 2), load=load,
                               whole=True, history=12, part_rows=150)  # fmt: skip
        book = openpyxl.load_workbook(io.BytesIO((out / "keying_sheet.xlsx").read_bytes()), read_only=True)
        sheet = [[list(r) for r in ws.iter_rows(values_only=True)] for ws in book.worksheets]
        days[load] = (report, sheet)
    (book, book_sheet), (pull, pull_sheet) = days["workbook"], days["pull"]
    assert all(n > 1 for n in [t["parts"] for t in pull["pull"]["tables"].values() if t["rows"] > 150])
    assert pull["pull"]["tables"]["F0911"]["parts"] > 2
    assert (pull["scorecard"], pull["approved"]) == (book["scorecard"], book["approved"])
    assert sorted(json.dumps(m, sort_keys=True) for m in pull["misses"]) == sorted(
        json.dumps(m, sort_keys=True) for m in book["misses"])  # fmt: skip
    assert pull_sheet == book_sheet
    checks = [r for r in pull_sheet[0] if r and r[0] == "Check"]
    assert checks and all(str(r[3]).endswith(": balanced") for r in checks), checks
