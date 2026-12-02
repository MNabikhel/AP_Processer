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
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import pytest

from ap_coder.coding.tax import OUTSIDE_CANADA, check_taxes
from ap_coder.core.schema import PROGRESS_BILLING, InvoiceCoding
from ap_coder.core.store import Store
from ap_coder.erp import jde, jde_keying, jde_prototype, jde_review, jde_settings, jde_voucher, jde_zfiles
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
    shared by AB, BC, SK, MB, QC and the territories, the PST and QST kept in the expense."""
    js = jde_prototype.prototype_settings(jde_settings.JdeSettings(company="00001", default_bu="HQ",
                                                                   terms_codes={"Net 30": "N30"}, **kw))  # fmt: skip
    for province, row in js.tax_map.items():
        if row.tax_area == jde_prototype.PROTOTYPE_GST_AREA:
            js.tax_map[province] = jde_settings.TaxArea("ZGST", "V")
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
    Case("the_gst_alone_on_a_supply_in_ontario_goes_to_the_gst_only_area", ab_gst_shipped_to_ontario,
         lambda: company(gst_only_area="ZGST"), "V", {**v("V", "ZGST", None, 186000, 0, 9300), **PV}, 186000,
         ("V", "ZGST", 93.0, 1860.0, [1860.0], "1,860.00 + 93.00 = 1,953.00: balanced"),
         notes=("a supply in ON, where HST is charged",)),
    Case("the_gst_alone_on_a_supply_in_ontario_without_a_gst_only_area_is_held", ab_gst_shipped_to_ontario, company,
         "held", held=(("JDE_TAX_RATE", "JDE_TAX_RATE"),)),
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
    assert (said["read"], said["skipped"]) == (5, 0) and "2 rows skipped" in said["said"][0]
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


def test_the_parts_of_a_table_load_as_one_table_each_row_once(tmp_path, truth):
    """A pull of every table, the voucher list, the G/L lines and the chart cut into parts of 50 rows (a voucher's
    rows split across two parts where the count falls): each table is one load, every voucher once, as many as the
    made-up company has."""
    from ap_coder.bench import jde_exports as made

    written = made.pull_csvs(tmp_path / "pull", truth, part_rows=50)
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
