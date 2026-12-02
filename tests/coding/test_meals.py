"""Meals and entertainment (D-90): only half the GST/HST (and QST) paid on them is claimable (ITA s.67.1, ETA s.236);
the other half is expensed with the line, in the posting, the JD Edwards voucher, the Excel/CSV export and the
sales-tax report."""

from __future__ import annotations

import datetime as dt
import json

import pytest

from ap_coder.ai.pipeline import finalise_coding
from ap_coder.coding import taxreturn
from ap_coder.coding.money import split
from ap_coder.coding.tax import TaxRateTable, TaxSetup, build_gl_distribution, load_tax_mapping
from ap_coder.coding.taxmath import invoice_taxes
from ap_coder.core.config import Settings
from ap_coder.core.reference_data import load_reference_data
from ap_coder.core.schema import InvoiceCoding
from ap_coder.core.store import Store, load_sample_setup
from ap_coder.erp import exports, jde, jde_review, jde_settings, jde_voucher, jde_zfiles
from tests.conftest import DATA
from tests.webclient import gt as _gt

ON, QC, BC = "northwind_ON_HST_NW-2026-0912", "montroyal_QC_TPS_TVQ_ACMR-2026-1187", "pacific_BC_GST_PST_PO-77120"
MEALS = "6320"
YEAR = (dt.date(2020, 1, 1), dt.date(2030, 12, 31))


def _setup(meals=(MEALS,)):
    return TaxSetup(TaxRateTable.load(DATA / "canada_tax_rates.csv"), load_tax_mapping(DATA / "tax_gl_mapping.csv"),
                    meals_gl_codes=frozenset(meals))  # fmt: skip


def _on(lines, hst):
    """An Ontario invoice of ``lines`` [(amount, gl, description)], all charged HST, ``hst`` as printed."""
    gt = _gt(ON)
    item = gt["line_items"][0]
    gt["line_items"] = [
        {**item, "line_number": n, "quantity": 1, "unit_price": a, "amount": a, "predicted_gl_code": gl,
         "description": text}
        for n, (a, gl, text) in enumerate(lines, 1)
    ]  # fmt: skip
    subtotal = round(sum(a for a, _, _ in lines), 2)
    gt["tax_lines"] = [{"tax_type": "HST", "province": "ON", "rate": 0.13, "taxable_amount": subtotal,
                        "tax_amount": hst}]  # fmt: skip
    gt.update(subtotal=subtotal, tax_total=hst, grand_total=round(subtotal + hst, 2))
    return gt


def _dist(doc, setup=None):
    return build_gl_distribution(InvoiceCoding.model_validate(doc), setup or _setup())


def _split(dist):
    expense = [(e["gl_code"], e["non_recoverable_tax"], e["amount"]) for e in dist if e["kind"] == "expense"]
    tax = [(e["gl_code"], e["amount"]) for e in dist if e["kind"] == "tax"]
    return expense, tax


# --- The arithmetic ------------------------------------------------------------------------------------------------


def test_hst_13_on_a_meal_half_is_expensed_with_the_line():
    """HST 11.37 on a 87.43 dinner: 5.68 is claimable (half, never rounded up), 5.69 is expensed with the line."""
    doc = _on([(87.43, MEALS, "Client dinner")], 11.37)
    dist = _dist(doc)
    assert _split(dist) == ([(MEALS, 5.69, 93.12)], [("2310", 5.68)])
    assert dist[0]["meals_tax"] == 5.69 and dist[1]["meals_tax"] == 5.69
    assert round(sum(e["amount"] for e in dist), 2) == doc["grand_total"] == 98.80


@pytest.mark.parametrize(
    ("hst", "claimed", "expensed"),
    [(13.00, 6.50, 6.50), (0.01, 0.0, 0.01), (0.03, 0.01, 0.02), (-11.37, -5.68, -5.69)],
)
def test_the_claimable_half_is_rounded_down_to_the_cent(hst, claimed, expensed):
    """Cent rounding: the claim is half the tax, cut to the cent (a credit note's too: its reversal is no larger); the
    rest is expensed, so the two always add up to the tax."""
    amount = round(hst / 0.13, 2)
    doc = _on([(amount, MEALS, "Lunch meeting")], hst)
    expense, tax = _split(_dist(doc))
    assert expense[0][1] == expensed
    assert sum(a for _, a in tax) == pytest.approx(claimed)
    assert round(expensed + claimed, 2) == hst


def test_only_the_tax_on_the_meal_line_is_halved():
    """A 100.00 lunch and 100.00 of office supplies, HST 26.00: only the 13.00 on the lunch is halved."""
    dist = _dist(_on([(100.0, "6000", "Paper"), (100.0, MEALS, "Team lunch")], 26.0))
    assert _split(dist) == ([("6000", 0.0, 100.0), (MEALS, 6.50, 106.50)], [("2310", 19.50)])


def test_a_tip_line_carries_no_tax_to_halve():
    """Voluntary tips are not taxed: the HST printed is all on the meal, so half of all of it is expensed with the
    meal, none with the tip, even when the tip is coded elsewhere."""
    dist = _dist(_on([(100.0, MEALS, "Dinner for 4"), (15.0, "6900", "Tip")], 13.0))
    expense, tax = _split(dist)
    assert expense == [(MEALS, 6.50, 106.50), ("6900", 0.0, 15.0)] and tax == [("2310", 6.50)]


@pytest.mark.parametrize("marked", [[], ["GST", "PST"]])
def test_a_tip_line_takes_none_of_the_pst_kept_in_the_expense(marked):
    """B-2169: a Saskatchewan dinner and its tip, PST 6.00 kept in the expense: all of it is on the dinner, as the
    GST is (one rule for a line's share of a tax, ``tax_shares``), none on the tip coded elsewhere; whether no line is
    marked with the tax or every line is."""
    doc = _on([(100.0, "6000", "Dinner for 4"), (15.0, "6900", "Tip")], 0.0)
    for line in doc["line_items"]:
        line.update(taxes_applied=marked, tax_exempt=[], tax_status="")
    doc.update(supplier_province="SK", ship_to_province="SK", tax_total=11.0, grand_total=126.0, tax_lines=[
        {"tax_type": "GST", "province": "", "rate": 0.05, "taxable_amount": 100.0, "tax_amount": 5.0},
        {"tax_type": "PST", "province": "SK", "rate": 0.06, "taxable_amount": 100.0, "tax_amount": 6.0},
    ])  # fmt: skip
    expense, tax = _split(_dist(doc, _setup(meals=())))
    assert expense == [("6000", 6.0, 106.0), ("6900", 0.0, 15.0)] and tax == [("2310", 5.0)]


def test_gst_and_qst_on_a_quebec_client_cocktail():
    """The Montreal invoice's client cocktail (2,550.00, GST 5% and QST 9.975%): half of each is expensed with it,
    63.75 GST and 127.18 QST; the other lines keep their full credits and refunds."""
    doc = _gt(QC)
    dist = _dist(doc)
    meal = next(e for e in dist if e["kind"] == "expense" and e["gl_code"] == MEALS)
    assert meal["non_recoverable_tax"] == 190.93 and meal["amount"] == 2740.93
    assert {(e["gl_code"], e["amount"]) for e in dist if e["kind"] == "tax"} == {("2310", 874.65), ("2320", 1744.93)}
    assert all(e["non_recoverable_tax"] == 0 for e in dist if e["kind"] == "expense" and e["gl_code"] != MEALS)
    assert round(sum(e["amount"] for e in dist), 2) == doc["grand_total"]


def test_pst_is_not_halved_and_without_meals_nothing_changes():
    gt = _gt(BC)
    gt["line_items"][0]["predicted_gl_code"] = MEALS
    dist = _dist(gt)
    plain = _dist(gt, _setup(meals=()))
    assert [e for e in plain if e["kind"] == "expense"][0]["non_recoverable_tax"] == 62.30  # the PST alone
    gst = gt["tax_lines"][0]
    assert gst["tax_type"] == "GST"
    share = round(gst["tax_amount"] * gt["line_items"][0]["amount"] / gt["subtotal"], 2)
    assert dist[0]["non_recoverable_tax"] == round(62.30 + share - int(share * 50) / 100, 2)
    assert "meals_tax" not in json.dumps(plain)  # nothing added when no line is a meal
    assert round(sum(e["amount"] for e in dist), 2) == gt["grand_total"]


# --- The setting: a GL account attribute -----------------------------------------------------------------------------


def test_the_sample_meals_account_has_the_flag_and_the_import_reads_a_column(tmp_path):
    reference = load_reference_data(DATA / "chart_of_accounts.csv", None, DATA / "tax_gl_mapping.csv")
    assert reference.tax.meals_gl_codes == frozenset({MEALS})
    assert all("meals" not in row for row in reference.chart_of_accounts.rows)  # not a column for the AI

    store = Store(tmp_path / "t.db")
    load_sample_setup(store)
    assert store.reference_data().tax.meals_gl_codes == frozenset({MEALS})
    rows = [{"Account": "7100", "Name": "Client meals", "M&E": "yes"},
            {"Account": "7110", "Name": "Staff party", "M&E": "no"}]  # fmt: skip
    store.import_accounts("gl_accounts", rows, "Account", "Name", meals_column="M&E")
    flags = {a["code"]: a["meals"] for a in store.list_accounts("gl_accounts")}
    assert flags["7100"] is True and flags["7110"] is False and flags[MEALS] is True
    assert store.reference_data().tax.meals_gl_codes == frozenset({MEALS, "7100"})
    # The grid saves it: unticked, the account is no longer a meals one.
    store.save_accounts(
        "gl_accounts", [{**a, "meals": a["code"] == "7100"} for a in store.list_accounts("gl_accounts")]
    )
    assert store.reference_data().tax.meals_gl_codes == frozenset({"7100"})


def test_replacing_the_list_without_a_meals_column_keeps_the_meals_ticks(tmp_path):
    store = Store(tmp_path / "t.db")
    store.import_accounts("gl_accounts", [{"code": "6000", "description": "Office"},
                                          {"code": MEALS, "description": "Meals", "M&E": "yes"}],
                          "code", "description", meals_column="M&E")  # fmt: skip
    # The monthly chart from the ERP, "Replace the list" ticked: it has no meals column.
    store.import_accounts("gl_accounts", [{"code": "6000", "description": "Office"},
                                          {"code": MEALS, "description": "Meals & ent."},
                                          {"code": "6400", "description": "Rent"}],
                          "code", "description", replace_all=True)  # fmt: skip
    flags = {a["code"]: a["meals"] for a in store.list_accounts("gl_accounts")}
    assert flags == {"6000": False, MEALS: True, "6400": False}
    # A save whose rows don't say (a list kept from before the flag) keeps it too; a row that says is followed.
    store.save_accounts("gl_accounts", [{"code": "6000", "description": "Office", "category": ""},
                                        {"code": MEALS, "description": "Meals", "category": ""}])  # fmt: skip
    assert store.reference_data().tax.meals_gl_codes == frozenset({MEALS})
    store.save_accounts("gl_accounts", [{"code": MEALS, "description": "Meals", "category": "", "meals": False}])
    assert store.reference_data().tax.meals_gl_codes == frozenset()


def test_the_accounts_page_ticks_and_saves_the_meals_flag(tmp_path):
    from tests.webclient import client_for, follow, post

    store = Store(tmp_path / "t.db")
    load_sample_setup(store)
    client = client_for(store)
    page = client.get("/accounts?tab=gl").text
    assert "Meals &amp; entertainment (50% tax credit)" in page
    accounts = store.list_accounts("gl_accounts")
    meals_row = next(n for n, a in enumerate(accounts) if a["code"] == MEALS)
    form = {"version": page.split('name="version" value="')[1].split('"')[0],
            "code": [a["code"] for a in accounts], "description": [a["description"] for a in accounts],
            "category": [a["category"] for a in accounts], "meals": [str(meals_row), "0"]}  # fmt: skip
    follow(client, post(client, "/accounts/gl_accounts/save", form))
    assert {a["code"] for a in store.list_accounts("gl_accounts") if a["meals"]} == {MEALS, accounts[0]["code"]}


# --- Where the split matters ------------------------------------------------------------------------------------


def _jde_invoice(stem=QC, **changes):
    doc = {**_gt(stem), **changes}
    doc["gl_distribution"] = _dist(doc)
    return {"id": 1, "final_output": doc}


@pytest.mark.parametrize("numbering", [jde_settings.SEQUENTIAL, jde_settings.MATCH_HEADER])
def test_the_jde_voucher_balances_with_the_meals_half_in_the_expense_line(numbering):
    inv = _jde_invoice()
    settings = jde_settings.JdeSettings(
        amount_mode=jde_settings.AMOUNT_TAX, decimals=jde_settings.POINT, line_numbering=numbering
    )
    assert jde.validate([inv], settings, lambda f: "10023") == {}
    headers, dists, _ = jde_zfiles.voucher_rows(inv, "10023", settings)
    gross = sum(float(h["VLATXA"]) + float(h["VLATXN"]) + float(h["VLSTAM"]) for h in headers)
    tax = sum(float(h["VLSTAM"]) for h in headers)
    assert round(gross, 2) == 21578.51
    assert round(tax, 2) == round(874.65 + 1744.93, 2)  # what E1 posts as recoverable: the claimable part only
    assert round(sum(float(d["VNAA"]) for d in dists), 2) == round(21578.51 - tax, 2)
    meal = next(d for d in dists if d["VNANI"].endswith(f".{MEALS}"))
    assert meal["VNAA"] == "2740.93"


def test_in_gross_mode_a_meals_voucher_is_held_back():
    """B-866: with gross amounts only, E1 works out the tax itself and claims the full ITC while AP Coder expenses half
    of it: the GL and the ITC report disagree. It was a warning; it is now a blocker, before approval and at export."""
    inv = _jde_invoice()
    settings = jde_settings.JdeSettings(amount_mode=jde_settings.AMOUNT_GROSS, an8_overrides={})
    findings = jde_review.voucher_findings(inv["final_output"], settings, "10023")
    meals = [f for f in findings if f[1] == "JDE_MEALS_GROSS"]
    assert meals and meals[0][0] == "error" and "Settings → JD Edwards E1" in meals[0][2]
    assert "tax amounts" in meals[0][2]
    assert 1 in jde.validate([inv], settings, lambda f: "10023")  # held back from the batch
    tax_mode = jde_settings.JdeSettings(amount_mode=jde_settings.AMOUNT_TAX)
    assert not [
        f for f in jde_review.voucher_findings(inv["final_output"], tax_mode, "10023") if f[1] == "JDE_MEALS_GROSS"
    ]
    from ap_coder.ops.help import help_for

    assert "would not balance" not in help_for("JDE_MEALS_GROSS").meaning
    assert "full ITC" in help_for("JDE_MEALS_GROSS").meaning


def _dinner_and_paper(**changes):
    """An Ontario invoice: an 87.43 client dinner (meals) and 100.00 of paper, HST 24.37."""
    doc = _on([(87.43, MEALS, "Client dinner"), (100.0, "6000", "Paper")], 24.37)
    doc.update(changes)
    doc["gl_distribution"] = _dist(doc)
    return {"id": 1, "final_output": doc}


@pytest.mark.parametrize("mode", [jde_settings.AMOUNT_TAX, jde_settings.AMOUNT_GROSS])
def test_a_po_matched_meals_voucher_is_held_back(mode):
    """B-865: a PO-matched voucher has no G/L lines of ours (E1 distributes from the receipts), so the half of the HST
    on the dinner that is not claimable could not be expensed: VLSTAM went out at the full 24.37, with no finding."""
    inv = _dinner_and_paper(po_number="4500012")
    settings = jde_settings.JdeSettings(an8_overrides={}, po_matched=True, amount_mode=mode)
    findings = [
        f for f in jde_review.voucher_findings(inv["final_output"], settings, "10023") if f[1] == "JDE_MEALS_PO"
    ]
    assert findings and findings[0][0] == "error" and "PO" in findings[0][2]
    assert 1 in jde.validate([inv], settings, lambda f: "10023")
    plain = _dinner_and_paper(po_number="4500012")
    doc = {k: v for k, v in plain["final_output"].items() if k != "gl_distribution"}
    plain["final_output"]["gl_distribution"] = _dist(doc, _setup(meals=()))
    assert not [
        f for f in jde_review.voucher_findings(plain["final_output"], settings, "10023") if f[1] == "JDE_MEALS_PO"
    ]


def test_one_pay_item_per_line_takes_the_tax_of_the_distribution():
    """B-867: with one pay item per line, the tax was split again by JD Edwards' own rounding: the dinner got 5.67 and
    the paper 13.01, while the GL distribution has 5.68 claimable on the dinner and 13.00 on the paper."""
    inv = _dinner_and_paper()
    settings = jde_settings.JdeSettings(
        amount_mode=jde_settings.AMOUNT_TAX, decimals=jde_settings.POINT, line_numbering=jde_settings.MATCH_HEADER
    )
    headers, dists, _ = jde_zfiles.voucher_rows(inv, "10023", settings)
    assert [h["VLSTAM"] for h in headers] == ["5.68", "13.00"]
    assert [d["VNAA"] for d in dists] == ["93.12", "100.00"]
    gross = [round(float(h["VLATXA"]) + float(h["VLATXN"]) + float(h["VLSTAM"]), 2) for h in headers]
    assert gross == [98.80, 113.00]


def test_a_meal_with_the_hst_of_another_province_keeps_half_of_its_own_tax():
    """B-2482: Ontario HST 13% on 1,000.00 of paper and Nova Scotia HST 14% on a 500.00 dinner: each HST line was
    spread by amount over both lines, so the dinner took 66.66 of HST and 33.34 was expensed, the ITC over-claimed by
    1.66. The lines' amounts tell which HST is on which line: the dinner's 70.00, half of it (35.00) expensed with
    it, and the pay items take the same."""
    doc = _on([(1000.0, "6000", "Paper"), (500.0, MEALS, "Client dinner")], 0.0)
    doc.update(tax_total=200.0, grand_total=1700.0, tax_lines=[
        {"tax_type": "HST", "province": "ON", "rate": 0.13, "taxable_amount": 1000.0, "tax_amount": 130.0},
        {"tax_type": "HST", "province": "NS", "rate": 0.14, "taxable_amount": 500.0, "tax_amount": 70.0},
    ])  # fmt: skip
    dist = _dist(doc)
    assert _split(dist) == ([("6000", 0.0, 1000.0), (MEALS, 35.0, 535.0)], [("2310", 130.0), ("2310", 35.0)])
    inv = {"id": 1, "final_output": {**doc, "gl_distribution": dist}}
    settings = jde_settings.JdeSettings(
        amount_mode=jde_settings.AMOUNT_TAX, decimals=jde_settings.POINT, line_numbering=jde_settings.MATCH_HEADER
    )
    headers, dists, _ = jde_zfiles.voucher_rows(inv, "10023", settings)
    assert [h["VLSTAM"] for h in headers] == ["130.00", "35.00"]
    assert [d["VNAA"] for d in dists] == ["1000.00", "535.00"]


def test_a_meal_sharing_the_tax_with_unmarked_lines_is_to_confirm():
    """B-868: a 100.00 catered lunch and 100.00 of groceries (zero-rated), HST 13.00, no line marked: the tax was
    spread over both, so only 3.25 was expensed instead of 6.50. A finding asks which lines carry the tax."""
    from ap_coder.coding.tax import check_taxes

    doc = _on([(100.0, MEALS, "Catered lunch"), (100.0, "6000", "Coffee beans")], 13.0)
    for li in doc["line_items"]:
        li["taxes_applied"] = []
    codes = {(f.code, f.line_number) for f in check_taxes(InvoiceCoding.model_validate(doc), _setup())}
    assert ("MEALS_TAX_LINES", 1) in codes
    doc["line_items"][1]["tax_status"] = "zero_rated"  # marked: the tax is all on the lunch
    assert not {
        c
        for c, _ in {(f.code, f.line_number) for f in check_taxes(InvoiceCoding.model_validate(doc), _setup())}
        if c == "MEALS_TAX_LINES"
    }
    expense, _ = _split(_dist(doc))
    assert expense[0][1] == 6.50


def test_a_tip_written_another_way_carries_no_tax():
    """B-869: "Server - thank you" is a tip too."""
    dist = _dist(_on([(100.0, MEALS, "Dinner for 4"), (15.0, "6900", "Server - thank you")], 13.0))
    assert _split(dist)[0] == [(MEALS, 6.50, 106.50), ("6900", 0.0, 15.0)]


# --- A tip is told by the invoice it is on, not by its words alone (D-310) ------------------------------------------

# The tips the word rules tried on 2026-11-12 and 13 had to keep, and the owner's two (the last).
TIPS = (
    "Tip", "Tips", "Server - thank you", "Gratuity 18%", "Driver tip", "Pourboire - merci!", "Gratuité", "Tip amount",
    "Tip total", "Tip - Visa", "Credit card tip", "Tip (cash)", "Tip: Server John", "Tip for Maria", "Tip to driver",
    "Tip per server", "Gratuity - Table 5", "Pourboire - Table 12", "Pourboire inclus", "Pourboire facultatif",
    "Pourboire pour le serveur", "Pourboire du personnel", "Gratuité incluse", "Gratuité suggérée", "Merci beaucoup",
    "Auto-gratuity 18% large party", "Driver tip - Uber Eats", "Thank you for your business", "18% gratuity",
    "Tip $5.00", "Cash tip for Maria", "Staff tips for December", "Driver tip for delivery", "Included gratuity at 15%",
    "Mandatory gratuity for large party", "Server tip included", "Le pourboire pour Marie", "The tip is included",
    "Le pourboire est inclus", "Employee tip distribution", "Staff tips Dec", "Credit card tips paid out",
    "Dinner gratuity at 18%", "Taxi tip at airport", "Taxi tip to airport", "Uber tip for driver",
    "Service tip to server", "Bellhop tip for bags", "Hotel housekeeping tips for stay", "Lunch and tip for team",
    "Thank you for dining", "Thank you for dining with us", "Holiday tip for the driver",
    "Repas et pourboire pour le serveur", "Dinner tip for Mike", "Hotel tip for the maid", "Christmas tip for Joe",
    "Souper pourboire pour Marie", "Thank you for visiting", "Tip for tour guide", "Guide tip for Maria",
    "Card tip for server", "Delivery fee and tip", "Tip for bags", "Tip jar donation", "Nail tip for technician",
    "Gratuité de 18%", "Gratuité pour le personnel", "Livraison pourboire au livreur",
    "Merci beaucoup pour votre pourboire", "Tip paid by card", "Ski lift ticket and tip for instructor",
    "Gratuity on 100.00", "Gratuity set at 18%", "Tip set to 15%", "Three-course dinner tip",
    "Cooking class instructor tip",
)  # fmt: skip


def _tips(doc, setup=None):
    """Each line of ``doc`` as the Tax check has it: (a tip, its share of the invoice's first tax)."""
    found = invoice_taxes(InvoiceCoding.model_validate(doc), setup or _setup())
    return [(line.tip, line.taxes[0].amount) for line in found.lines]


def test_a_tip_on_an_invoice_that_takes_tips_carries_no_tax():
    """D-310: a line with a tip word is a tip on an invoice that takes tips, whatever else its words say: one with a
    line coded to a meals account (its tax all on the meal: half of all 13.00 expensed), from a supplier whose name
    says a meal, a stay, a ride or a personal service, or with a line that does. 12.34 is no share of the 100.00."""
    lost = []
    for text in TIPS:
        dist = _dist(_on([(100.0, MEALS, "Client evening"), (12.34, "6900", text)], 13.0))
        if _split(dist) != ([(MEALS, 6.50, 106.50), ("6900", 0.0, 12.34)], [("2310", 6.50)]):
            lost.append(("meals account", text))
        for vendor, first in (("Riverbend Bistro", "Order 4471"), (_gt(ON)["vendor_name"], "Dinner for 4")):
            doc = {**_on([(100.0, "6100", first), (12.34, "6900", text)], 13.0), "vendor_name": vendor}
            if _tips(doc) != [(False, 13.0), (True, 0.0)]:
                lost.append((vendor, first, text))
    assert lost == []


def test_a_tip_that_is_a_share_of_the_lines_before_it_carries_no_tax():
    """D-310: on an invoice that says nothing of its kind, a tip word's line printed after the lines and a whole 10 to
    25% of them, before the tax or with it, is a tip: 18% of 1,000.00 of event services, 15% of 100.00 + 13.00 HST."""
    lost = []
    for text in TIPS:
        for lines, hst in (([(1000.0, "6100", "Event services"), (180.0, "6900", text)], 130.0),
                           ([(100.0, "6100", "Event services"), (16.95, "6900", text)], 13.0)):  # fmt: skip
            if _tips(_on(lines, hst)) != [(False, hst), (True, 0.0)]:
                lost.append((lines[-1][0], text))
    assert lost == []


def _party(gratuity, gst):
    """An Alberta dinner for a party of 12: 340.00 of food and ``gratuity`` on the meals account, both
    marked GST as the reader marks them, ``gst`` printed."""
    from tests.erp.test_jde_gl_mode import doc, line, tl

    lines = [line(1, 340.0, MEALS, ["GST"], desc="Food"),
             line(2, gratuity, MEALS, ["GST"], desc="Gratuity 15% (party of 12)")]  # fmt: skip
    return doc(lines, [tl("GST", "", 0.05, 340.0 + gratuity, gst)], prov="AB", vendor_name="Riverbend Bistro")


def test_a_gratuity_the_bill_taxes_is_a_service_charge_and_a_voluntary_tip_carries_no_tax():
    """B-3095, B-3177 (T-06): a gratuity the bill imposes is consideration for the meal and taxed with it (CRA
    Notice 340; Revenu Quebec, Tips and service charges); only a voluntary tip is not. GST 19.55 on 340.00 of food and
    a 15% large-party gratuity of 51.00 is 5% of both, yet the gratuity was taken for a tip by its words: all 19.55
    went on the food, in the posting and the JD Edwards pay items. Told by the arithmetic (D-310's): the tax printed is
    the rate on the lines with it, a service charge; on the other lines alone (17.00), a tip, whatever its words."""
    charged = _party(51.0, 19.55)
    assert _tips(charged) == [(False, 17.0), (False, 2.55)]
    # (the claim cut down to the cent: 8.50 of 17.00 and 1.27 of 2.55; Σ 348.50 + 52.28 + 9.77 = 410.55)
    assert _split(_dist(charged)) == ([(MEALS, 8.5, 348.5), (MEALS, 1.28, 52.28)], [("2310", 9.77)])
    final = {**charged, "gl_distribution": _dist(charged)}
    settings = jde_settings.JdeSettings(amount_mode=jde_settings.AMOUNT_TAX)
    voucher = jde_voucher._prepare({"id": 1, "final_output": final}, settings, "10023")
    assert (voucher.gross, voucher.atxa, voucher.stam) == (41055, 39100, 977)
    assert jde_zfiles._claimed_shares(voucher) == [850, 127]
    # The same words, the GST 5% of the food alone: a voluntary tip, none of the tax on it
    voluntary = _party(51.0, 17.0)
    assert _tips(voluntary) == [(False, 17.0), (True, 0.0)]
    assert _split(_dist(voluntary)) == ([(MEALS, 8.5, 348.5), (MEALS, 0.0, 51.0)], [("2310", 8.5)])


def test_a_gratuity_the_bill_taxes_beside_an_exempt_line_or_a_second_gratuity_is_a_service_charge():
    """B-3102 (B-3095's rule): the tax printed was compared with its rate on every other line of the bill, a line
    marked exempt from it too, and on one tip-worded line at a time. So a gratuity taxed with the meal beside a
    zero-rated line, or a banquet's two gratuities (food's and drinks') taxed with it, were still tips: all the tax
    on the food, as before B-3095. A line marked exempt from a tax is left out of that tax's sum, and the bill's
    tip-worded lines are tried together too; a voluntary tip beside them stays one, and when two ways of them make
    the tax (two equal gratuities, one taxed) the arithmetic can't say which: tips, as before."""
    from tests.erp.test_jde_gl_mode import doc, line, tl

    def taxes(lines, gst, *more, prov="AB"):
        printed = [tl("GST", "", 0.05, 0.0, gst), *more]
        found = invoice_taxes(InvoiceCoding.model_validate(doc(lines, printed, prov=prov)), _setup())
        return [(ln.tip, [t.amount for t in ln.taxes]) for ln in found.lines]

    food, water = line(1, 340.0, MEALS, ["GST"], desc="Food"), line(2, 60.0, MEALS, exempt=["GST"], desc="Water")
    gratuity = line(3, 51.0, MEALS, ["GST"], desc="Gratuity 15% (party of 12)")
    assert taxes([food, water, gratuity], 19.55) == [(False, [17.0]), (False, []), (False, [2.55])]
    tip = line(3, 51.0, MEALS, desc="Tip")
    assert taxes([food, water, tip], 17.0) == [(False, [17.0]), (False, []), (True, [])]
    banquet = [line(1, 1240.0, MEALS, ["GST"], desc="Banquet dinner"), line(2, 360.0, MEALS, ["GST"], desc="Bar"),
               line(3, 186.0, MEALS, ["GST"], desc="Gratuity on food 15%"),
               line(4, 54.0, MEALS, ["GST"], desc="Gratuity on beverages 15%")]  # fmt: skip
    assert taxes(banquet, 92.0) == [(False, [62.0]), (False, [18.0]), (False, [9.3]), (False, [2.7])]
    assert [t for t, _ in taxes([*banquet, line(5, 40.0, MEALS, desc="Tip")], 92.0)] == [False] * 4 + [True]
    twins = [food, line(2, 51.0, MEALS, desc="Gratuity"), line(3, 51.0, MEALS, desc="Gratuity")]
    assert [t for t, _ in taxes(twins, 19.55)] == [False, True, True]
    # Each tax on its own: in BC the PST on the wine alone (the food marked PST-exempt) leaves the GST to say
    bc = [line(1, 100.0, MEALS, ["GST"], exempt=["PST"], desc="Food"), line(2, 50.0, MEALS, ["GST", "PST"]),
          line(3, 30.0, MEALS, ["GST"], desc="Gratuity 20%")]  # fmt: skip
    assert taxes(bc, 9.0, tl("PST", "BC", 0.1, 50.0, 5.0), prov="BC") == [
        (False, [5.0]), (False, [2.5, 5.0]), (False, [1.5])]  # fmt: skip


def _bc(vendor, lines):
    """A British Columbia invoice from ``vendor`` of ``lines`` [(quantity, unit price, account, description)], each
    line charged GST and PST."""
    doc = _on([(round(q * p, 2), gl, text) for q, p, gl, text in lines], 0.0)
    for item, (q, p, _, _) in zip(doc["line_items"], lines, strict=True):
        item.update(quantity=q, unit_price=p, taxes_applied=["GST", "PST"], tax_exempt=[], tax_status="")
    base = doc["subtotal"]
    gst, pst = round(base * 0.05, 2), round(base * 0.07, 2)
    doc.update(vendor_name=vendor, supplier_province="BC", ship_to_province="BC", tax_total=round(gst + pst, 2),
               grand_total=round(base + gst + pst, 2), tax_lines=[
        {"tax_type": "GST", "province": "", "rate": 0.05, "taxable_amount": base, "tax_amount": gst},
        {"tax_type": "PST", "province": "BC", "rate": 0.07, "taxable_amount": base, "tax_amount": pst},
    ])  # fmt: skip
    return doc


# What a tip word names on an invoice that takes no tips (the owner's four), and a count of something bought from a
# supplier whose name says restaurant: each is a purchase.
PURCHASES = (
    ("Lakeside Learning Centre", [(1, 450.0, "6150", "Excel tips workshop"), (1, 36.0, "6150", "Course workbook")]),
    ("Norfield Scientific", [(2, 14.25, "6400", "Nitrile gloves, box"), (1, 64.8, "6400", "Pipette tips for lab")]),
    ("Ridgeback Disposal", [(1, 185.0, "6500", "Bin rental, 20 yd"), (1, 140.0, "6500", "Haul to landfill"),
                            (1, 62.4, "6500", "Tip fee at landfill")]),
    ("Harbour Stationers", [(10, 8.99, "6000", "Printer paper, ream"), (1, 21.5, "6000", "Thank you cards")]),
    ("Brightwater Restaurant Supply", [(1, 240.0, "6000", "Sheet pans"), (3, 12.0, "6000", "Piping tips set")]),
)  # fmt: skip


@pytest.mark.parametrize(("vendor", "lines"), PURCHASES, ids=[vendor for vendor, _ in PURCHASES])
def test_a_purchase_named_with_a_tip_word_takes_its_share_of_the_tax(vendor, lines):
    """B-2860: any line with a tip word was a tip, so "Excel tips workshop", "Pipette tips for lab", "Tip fee at
    landfill" or "Thank you cards" took none of the tax printed: the PST kept in the expense was all posted to the
    invoice's other lines. On an invoice that takes no tips, or bought by the count, each takes its share (D-310)."""
    doc = _bc(vendor, lines)
    expense, _ = _split(_dist(doc, _setup(meals=())))
    amounts = [li["amount"] for li in doc["line_items"]]
    assert [kept for _, kept, _ in expense] == split(doc["tax_lines"][1]["tax_amount"], amounts)
    assert [tip for tip, _ in _tips(doc)] == [False] * len(lines)


def test_the_pst_owed_on_a_voucher_leaves_out_the_tips_the_posting_does():
    """D-310: GST charged and no PST, the JD Edwards voucher self-assesses the PST only when every line owes it, tips
    left out: "Thank you cards" marked PST-exempt beside paper that owes it is a mix (held back), while a bistro's
    tip marked so is left out, as the posting leaves it out (its GST, 5% of the order alone: a voluntary tip, T-06)."""

    def charged_gst_only(vendor, lines, charged=None):
        doc = _bc(vendor, lines)
        for item, exempt in zip(doc["line_items"], ([], ["PST"]), strict=True):
            item.update(taxes_applied=["GST"], tax_exempt=exempt)
        gst = {**doc["tax_lines"][0], **({"tax_amount": charged} if charged is not None else {})}
        doc.update(
            tax_lines=[gst], tax_total=gst["tax_amount"], grand_total=round(doc["subtotal"] + gst["tax_amount"], 2)
        )
        return InvoiceCoding.model_validate(doc).model_dump()

    cards = charged_gst_only("Harbour Stationers", PURCHASES[3][1])
    tip = charged_gst_only("Riverbend Bistro", [(1, 100.0, "6100", "Order 4471"), (1, 12.34, "6900", "Tip")], 5.0)
    assert (jde_voucher.pst_owed(cards), jde_voucher.pst_owed(tip)) == (jde_voucher.SOME_OWED, jde_voucher.ALL_OWED)


def test_a_voucher_match_keys_the_tip_the_posting_leaves_untaxed_with_no_tax():
    """B-2862: a staff dinner on PO 4100, all on the meals account: the posting and the review screen take its
    gratuity for a tip (D-310), but the voucher match read the lines with a Tax setup of no meals account, so the
    gratuity took 52.00 of the HST and was keyed Tax Y. The match takes the meals accounts the posting halved."""
    from ap_coder.coding.po import MatchRow, VoucherMatch
    from ap_coder.erp import jde_match

    doc = _on([(1625.0, MEALS, "Set menu"), (480.0, MEALS, "Beverages"), (400.0, MEALS, "Gratuity")], 273.65)
    doc["line_items"][0].update(quantity=25, unit_price=65.0)
    doc["tax_lines"][0]["taxable_amount"] = 2105.0
    doc.update(vendor_name="Cedarline Kitchen & Bar", po_number="4100")
    coding = InvoiceCoding.model_validate(doc)
    final = {**coding.model_dump(), "gl_distribution": build_gl_distribution(coding, _setup())}
    settings = jde_settings.JdeSettings(amount_mode=jde_settings.AMOUNT_TAX)
    voucher = jde_voucher._prepare({"id": 1, "final_output": final}, settings, "10023")
    rows = [MatchRow(n, li["description"], "4100", "OP", "00001", f"{n}.000", None, "", li["amount"], "100.6320",
                     None, tax=("Y", "", "")) for n, li in enumerate(final["line_items"], 1)]  # fmt: skip
    keyed = jde_match.keyed_match(voucher, VoucherMatch(rows=rows), settings)
    assert [(row.amount, row.taxed) for row in keyed.rows] == [(1625.0, "Y"), (480.0, "Y"), (400.0, "N")]
    assert keyed.tax == 27365 and keyed.warnings == []


def test_the_excel_and_csv_lines_carry_the_meals_half():
    inv = _jde_invoice()
    rows = exports.line_rows([inv])
    meal = next(r for r in rows if r["gl_code"] == MEALS)
    assert meal["non_recoverable_tax"] == 190.93 and meal["amount"] == 2740.93 and meal["net_amount"] == 2550.0
    taxes = {r["gl_code"]: r["amount"] for r in rows if r["kind"] == "Recoverable tax"}
    assert taxes == {"2310": 874.65, "2320": 1744.93}
    assert round(sum(r["amount"] for r in rows), 2) == 21578.51
    assert any("meals" in r["description"].lower() for r in rows if r["kind"] == "Recoverable tax")


def test_the_sales_tax_report_claims_half_and_says_why(tmp_path):
    store = Store(tmp_path / "t.db")
    load_sample_setup(store)
    output, _ = finalise_coding(InvoiceCoding.model_validate(_gt(QC)), store.reference_data(), Settings(), store=store)
    invoice_id = store.add_invoice(tmp_path / "qc.pdf", output, {})
    store.approve_invoice(invoice_id, output, "Jane")
    report = taxreturn.build(store, *YEAR)
    claims = {c.tax_type: c for c in report.claims}
    assert claims["GST"].amount == 874.65 and claims["QST"].amount == 1744.93
    assert claims["GST"].meals == 63.75 and claims["QST"].meals == 127.18
    assert taxreturn.MEALS in claims["GST"].issues and report.at_risk() == []  # a reason, not a risk
    assert report.meals_totals() == {"GST/HST": {"CAD": 63.75}, "QST": {"CAD": 127.18}}
    text = taxreturn.to_csv(report).decode("utf-8-sig")
    assert "Not claimed: meals & entertainment (50%)" in text and "63.75" in text and "874.65" in text
    from tests.webclient import client_for

    page = client_for(store).get("/sales-tax?start=2020-01-01&end=2030-12-31").text
    assert "meals and entertainment" in page and "63.75" in page


def test_the_review_screen_notes_a_meals_line(tmp_path):
    """The line coded to the meals account says only half its tax is claimable; the other lines say nothing."""
    from tests.webclient import add_clean, client_for

    store = Store(tmp_path / "t.db")
    load_sample_setup(store)
    invoice_id = add_clean(store, QC)
    page = client_for(store).get(f"/review/{invoice_id}").text
    notes = page.split("data-meals-note")[1:]
    assert len(notes) == len(_gt(QC)["line_items"]) + 1  # each line, and the template of a new one
    shown = [n for n in notes if " hidden" not in n.split(">")[0]]
    assert len(shown) == 1 and "Meals: 50% of the GST and QST is claimable" in shown[0]


def test_the_meals_totals_keep_each_currency_apart(tmp_path):
    """B-870: a USD invoice's meals tax was added to the CAD one."""
    store = Store(tmp_path / "t.db")
    load_sample_setup(store)
    for n, currency in enumerate(("CAD", "USD")):
        doc = {**_gt(QC), "currency": currency, "invoice_number": f"M-{n}"}
        output, _ = finalise_coding(InvoiceCoding.model_validate(doc), store.reference_data(), Settings(), store=store)
        store.approve_invoice(store.add_invoice(tmp_path / f"{n}.pdf", output, {}), output, "Jane")
    totals = taxreturn.build(store, *YEAR).meals_totals()
    assert totals == {"GST/HST": {"CAD": 63.75, "USD": 63.75}, "QST": {"CAD": 127.18, "USD": 127.18}}


def test_the_report_says_the_claim_is_already_net():
    assert "no add-back" in taxreturn.MEALS_WHY and "line 106" in taxreturn.MEALS_WHY


def test_the_line_note_points_to_the_other_account():
    from ap_coder.coding.tax import meals_note

    assert meals_note("ON") == ("Meals: 50% of the GST/HST is claimable. Billed to a client, a staff event, or meals "
                                "at a remote or special work site (a camp)? Use the other account.")  # fmt: skip


def test_the_line_note_names_meals_at_a_remote_or_special_work_site():
    """B-3096 (T-05): meals at a remote or special work site keep their whole ITC (ITA s.67.1(2), CRA Memorandum 8.2
    paras 60-63), as a meal billed to a client or a staff event does, but the note on a meals line named only those
    two: a construction camp's catering coded to the meals account lost half its GST/HST. It names the camp too."""
    from ap_coder.coding.tax import meals_note

    for province, taxes in (("AB", "GST/HST"), ("QC", "GST and QST")):
        note = meals_note(province)
        assert note.startswith(f"Meals: 50% of the {taxes} is claimable.")
        assert "remote or special work site" in note and note.endswith("Use the other account.")


def test_a_meals_invoice_whose_tax_lines_are_a_guess_never_goes_touchless():
    """MEALS_TAX_LINES: the half expensed rests on which lines carry the tax, a guess; a person confirms it (B-891)."""
    from ap_coder.capture.supplier import ALWAYS_A_PERSON_RULES, touchless_gates

    assert touchless_gates([{"code": "MEALS_TAX_LINES", "severity": "warning"}], grand_total=100)
    assert "meals" in dict(ALWAYS_A_PERSON_RULES)["Tax to look at"]


def test_a_cent_of_tax_on_a_meal_is_not_claimed_in_the_tax_report(tmp_path):
    """HST 0.01 on a meal: the posting expenses the cent and claims nothing, and so does the sales-tax report, which
    read the meals amount from the tax entry the posting leaves out when nothing is left to claim (B-893)."""
    doc = _on([(0.08, MEALS, "Mint")], 0.01)
    dist = _dist(doc)
    assert _split(dist) == ([(MEALS, 0.01, 0.09)], [])
    assert taxreturn.meals_by_tax_line({**doc, "gl_distribution": dist}) == {0: 0.01}
    store = Store(tmp_path / "t.db")
    load_sample_setup(store)
    output, _ = finalise_coding(InvoiceCoding.model_validate(doc), store.reference_data(), Settings(), store=store)
    store.approve_invoice(store.add_invoice(tmp_path / "mint.pdf", output, {}), output, "Jane")
    claims = taxreturn.build(store, *YEAR).claims
    assert [(c.amount, c.meals) for c in claims] == [(0.0, 0.01)]
