"""Canadian sales tax: rates, calculation checks, regime checks and GL distribution."""

import copy
import datetime as dt

import pytest

from ap_coder.coding.tax import (
    EXPENSE_SEPARATE,
    TaxRateTable,
    TaxSetup,
    TaxTreatment,
    build_gl_distribution,
    check_taxes,
    valid_gst_number,
    valid_qst_number,
)
from ap_coder.coding.taxmath import math_check
from ap_coder.coding.validation import validate_coding
from ap_coder.core.schema import InvoiceCoding
from tests.erp.test_jde_gl_mode import doc, line, tl
from tests.webclient import gt as _gt

QC = "laurentides_QC_TPS_TVQ_SIL-4471"
BC = "pacific_BC_GST_PST_PO-77120"
ON = "northwind_ON_HST_NW-2026-0912"


def _codes(coding_dict, reference):
    return {f.code for f in check_taxes(InvoiceCoding.model_validate(coding_dict), reference.tax, None)}


# --- Rates ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("tax_type", "province", "date", "rate"),
    [
        ("GST", "AB", "2026-01-01", 0.05),
        ("HST", "ON", "2026-01-01", 0.13),
        ("HST", "NS", "2025-03-31", 0.15),
        ("HST", "NS", "2025-04-01", 0.14),
        ("PST", "BC", "2026-01-01", 0.07),
        ("PST", "MB", "2019-06-30", 0.08),
        ("PST", "MB", "2019-07-01", 0.07),
        ("QST", "QC", "2026-01-01", 0.09975),
        ("PST", "ON", "2026-01-01", None),
        ("HST", "AB", "2026-01-01", None),
        # history: Saskatchewan's PST, BC's HST years, Manitoba's 8%
        ("PST", "SK", "2017-03-22", 0.05),
        ("PST", "SK", "2017-03-23", 0.06),
        ("HST", "BC", "2012-06-01", 0.12),
        ("PST", "BC", "2012-06-01", None),
        ("PST", "BC", "2010-06-30", 0.07),
        ("PST", "BC", "2013-04-01", 0.07),
        ("HST", "BC", "2013-04-01", None),
        ("PST", "MB", "2013-06-30", 0.07),
        ("PST", "MB", "2013-07-01", 0.08),
        # the Atlantic HST's past rates
        ("HST", "NB", "2009-05-01", 0.13),
        ("HST", "NL", "2012-05-01", 0.13),
        ("HST", "NS", "2009-05-01", 0.13),
        ("HST", "NS", "2011-05-01", 0.15),
        ("HST", "NS", "2025-05-01", 0.14),
    ],
)
def test_effective_dated_rates(tax_type, province, date, rate):
    assert TaxRateTable.load().rate_for(tax_type, province, dt.date.fromisoformat(date)) == rate


@pytest.mark.parametrize(
    ("number", "gst_ok", "qst_ok"),
    [
        ("123456789 RT0001", True, False),
        ("123456789-RT-0001", True, False),
        ("12345678 RT0001", False, False),
        ("1234567890 TQ0001", False, True),
        ("", False, False),
    ],
)
def test_registration_number_formats(number, gst_ok, qst_ok):
    assert valid_gst_number(number) is gst_ok
    assert valid_qst_number(number) is qst_ok


# --- Checks -------------------------------------------------------------------------------


@pytest.mark.parametrize("name", [ON, QC, BC])
def test_sample_invoices_pass_all_tax_checks(reference, name):
    assert _codes(_gt(name), reference) == set()


def test_tax_amount_must_equal_base_times_rate(reference):
    gt = _gt(ON)
    gt["tax_lines"][0]["tax_amount"] = 2000.00
    gt["tax_total"], gt["grand_total"] = 2000.00, 17945.00
    assert "TAX_CALC_MISMATCH" in _codes(gt, reference)


def test_wrong_rate_for_province(reference):
    gt = _gt(ON)
    gt["tax_lines"][0].update(rate=0.15, tax_amount=2391.75)
    gt["tax_total"], gt["grand_total"] = 2391.75, 18336.75
    assert "TAX_RATE_NONSTANDARD" in _codes(gt, reference)


def test_gst_only_charged_in_hst_province(reference):
    gt = _gt(ON)
    gt["tax_lines"] = [
        {"tax_type": "GST", "province": "", "rate": 0.05, "taxable_amount": 15945.0, "tax_amount": 797.25}
    ]
    gt["tax_total"], gt["grand_total"] = 797.25, 16742.25
    for li in gt["line_items"]:
        li["taxes_applied"] = ["GST"]
    assert "TAX_REGIME_MISMATCH" in _codes(gt, reference)


def test_tax_not_levied_in_province(reference):
    gt = _gt(ON)
    gt["tax_lines"].append({"tax_type": "PST", "province": "ON", "rate": 0.08, "taxable_amount": 100, "tax_amount": 8})
    assert "TAX_TYPE_NOT_LEVIED" in _codes(gt, reference)


def test_hst_at_the_gst_rate_where_only_gst_is_levied_is_one_warning_not_an_error(reference):
    """B-2640: an Alberta supplier's 5% printed under "HST Tax" on goods delivered in Alberta was an error (HST is
    not levied in Alberta, approved only with "Approve anyway") and a risk to the claim ("claim the GST part only"),
    though 5% is the GST, all of it claimable. One warning says so; HST at an HST rate there is still an error."""
    ab = _gt("chinook_AB_GST_CCO-26-10418")
    ab["tax_lines"] = [{"tax_type": "HST", "province": "AB", "rate": 0.05, "taxable_amount": 1746.0,
                        "tax_amount": 87.3}]  # fmt: skip
    for li in ab["line_items"]:
        li["taxes_applied"] = ["HST"]
    found = check_taxes(InvoiceCoding.model_validate(ab), reference.tax, None)
    assert [(f.severity, f.code) for f in found] == [("warning", "TAX_REGIME_MISMATCH")]
    assert "5%, the GST rate" in found[0].message
    ab["tax_lines"][0].update(rate=0.13, tax_amount=226.98)
    ab["tax_total"], ab["grand_total"] = 226.98, 1972.98
    assert {"TAX_TYPE_NOT_LEVIED", "ITC_AT_RISK"} <= _codes(ab, reference)


def test_gst_and_hst_both_at_the_gst_rate_where_only_gst_is_levied_is_the_gst_charged_twice(reference):
    """B-2780: GST 5% and HST 5% both charged on goods delivered in Alberta (10% of tax, the GST twice) got B-2640's
    one warning, the HST "claimable as GST": the error and the risk to the claim were lost. Only a lone 5% "HST" is
    the GST under the HST's name."""
    ab = _gt("chinook_AB_GST_CCO-26-10418")
    ab["tax_lines"] = [{"tax_type": t, "province": "", "rate": 0.05, "taxable_amount": 1746.0, "tax_amount": 87.3}
                       for t in ("GST", "HST")]  # fmt: skip
    ab["tax_total"], ab["grand_total"] = 174.6, 1920.6
    for li in ab["line_items"]:
        li["taxes_applied"] = ["GST", "HST"]
    found = check_taxes(InvoiceCoding.model_validate(ab), reference.tax, None)
    assert {("error", "TAX_TYPE_NOT_LEVIED"), ("warning", "ITC_AT_RISK")} <= {(f.severity, f.code) for f in found}
    assert not any("claimable as GST" in f.message for f in found)
    report = validate_coding(InvoiceCoding.model_validate(ab), reference)
    assert {"TAX_TYPE_NOT_LEVIED", "ITC_AT_RISK"} <= {i.code for i in report.issues}


def test_qst_on_gst_inclusive_amount_is_an_error(reference):
    gt = _gt(QC)
    qst = gt["tax_lines"][1]
    qst.update(taxable_amount=2520.00, tax_amount=251.37)
    gt["tax_total"], gt["grand_total"] = 371.37, 2771.37
    assert "QST_ON_GST_INCLUSIVE" in _codes(gt, reference)


def _findings(d, reference):
    return {(f.code, f.severity) for f in check_taxes(InvoiceCoding.model_validate(d), reference.tax, None)}


def test_qst_is_held_to_every_gst_line_not_only_the_first(reference):
    """B-2483: the QST's base was held to the first GST line only. GST 50.00 on goods 1,000.00 and 2.50 on freight
    50.00, QST 104.74 on 1,050.00 (right: the price before GST) was an error, QST_ON_GST_INCLUSIVE, and QST 109.97 on
    1,102.50 (the GST-inclusive price) was not said. Every GST line is added up, and every QST line."""
    goods = [line(1, 1000.0, "5100", ["GST", "QST"]), line(2, 50.0, "5200", ["GST", "QST"], desc="Freight")]
    gst = [tl("GST", "", 0.05, 1000.0, 50.0), tl("GST", "", 0.05, 50.0, 2.5)]
    right = doc(goods, [*gst, tl("QST", "QC", 0.09975, 1050.0, 104.74)], prov="QC",
                qst_registration_number="1234567890TQ0001")  # fmt: skip
    assert not [c for c, s in _findings(right, reference) if s == "error"]
    assert "QST_ON_GST_INCLUSIVE" not in {c for c, _ in _findings(right, reference)}
    on_gst = doc(goods, [*gst, tl("QST", "QC", 0.09975, 1102.5, 109.97)], prov="QC",
                 qst_registration_number="1234567890TQ0001")  # fmt: skip
    assert ("QST_ON_GST_INCLUSIVE", "error") in _findings(on_gst, reference)


@pytest.mark.parametrize(("pst_10", "said"), [(4.04, False), (4.02, False), (4.06, True)])
def test_a_tax_at_two_rates_may_be_rounded_line_by_line_on_each_rates_lines(reference, pst_10, said):
    """B-2484: tax rounded on each line was allowed only when a tax has one tax line. Eight lines of 10.05 in BC, four
    at PST 7% (40.20 → 2.80) and four at PST 10% (40.20 → 1.01 a line, 4.04): TAX_CALC_MISMATCH said the 10% PST of
    4.04 was wrong (40.20 x 10% = 4.02). Each tax line's own lines, rounded line by line, are a way too; a tax neither
    way gives is still said."""
    lines = [line(n, 10.05, "5100", ["GST", "PST"]) for n in range(1, 9)]
    d = doc(lines, [tl("GST", "", 0.05, 80.4, 4.02), tl("PST", "BC", 0.07, 40.2, 2.8),
                    tl("PST", "BC", 0.10, 40.2, pst_10)], prov="BC")  # fmt: skip
    assert ("TAX_CALC_MISMATCH" in {c for c, _ in _findings(d, reference)}) is said


def test_a_tax_line_printed_at_nothing_adds_no_taxable_amount(reference):
    """B-2485: a GST line printed at 0.00 on a zero-rated line (GST 0% on 20.00) beside the GST charged on the other
    lines added its 20.00 to the GST's taxable amount: the zero-rated line looked taxed (EXEMPT_LINE_TAXED) and the
    Tax check's GST row was ✕. A tax line of nothing charges nothing, on no line."""
    lines = [line(1, 100.0, "5100", ["GST"]), line(2, 20.0, "5200", [], status="zero_rated", desc="Milk")]
    d = doc(lines, [tl("GST", "", 0.05, 100.0, 5.0), tl("GST", "", 0.0, 20.0, 0.0)], prov="AB")
    assert not {c for c, _ in _findings(d, reference)} & {"EXEMPT_LINE_TAXED", "TAX_BASE_MISMATCH", "TAX_CALC_MISMATCH"}
    assert math_check(InvoiceCoding.model_validate(d), reference.tax)["ok"]
    # GST rounded on each line (8 x 10.10: 0.51 a line, 4.08; 80.80 x 5% = 4.04) is right beside the GST 0.00 line
    eight = [line(n, 10.1, "5100", ["GST"]) for n in range(1, 9)]
    rounded = doc([*eight, line(9, 20.0, "5200", [], status="zero_rated")],
                  [tl("GST", "", 0.05, 80.8, 4.08), tl("GST", "", 0.0, 20.0, 0.0)], prov="AB")  # fmt: skip
    assert not {c for c, _ in _findings(rounded, reference)} & {"EXEMPT_LINE_TAXED", "TAX_CALC_MISMATCH"}
    assert math_check(InvoiceCoding.model_validate(rounded), reference.tax)["ok"]
    # GST 5% on a line of 0.06 is 0.00, and right: that line carries the GST, its tax line counts
    tiny = doc([line(1, 100.0, "5100", ["GST"]), line(2, 0.06, "5200", ["GST"])],
               [tl("GST", "", 0.05, 100.0, 5.0), tl("GST", "", 0.05, 0.06, 0.0)], prov="AB")  # fmt: skip
    assert not {c for c, _ in _findings(tiny, reference)} & {"TAX_BASE_MISMATCH", "TAX_CALC_MISMATCH"}
    assert math_check(InvoiceCoding.model_validate(tiny), reference.tax)["ok"]


def test_missing_pst_suggests_self_assessment(reference):
    gt = _gt(BC)
    gt["tax_lines"] = gt["tax_lines"][:1]
    gt["tax_total"], gt["grand_total"] = 136.30, 2862.30
    for li in gt["line_items"]:
        li["taxes_applied"] = ["GST"]
    assert "PROVINCIAL_TAX_NOT_CHARGED" in _codes(gt, reference)


def test_bc_self_assessment_cites_the_purchase_and_bringing_in_sections_and_their_bulletins(reference):
    """B-3090: the messages telling AP to self-assess BC PST cited "BC PSTA s.49, Bulletin PST 400": PST 400 is BC's
    PST refunds bulletin, and s.49 covers only goods brought into BC. They now cite s.37 (tax on a purchase) and s.49,
    and Bulletins PST 310 (goods brought into BC) and PST 501 (contractors), in each message that carries it."""
    law = "BC PSTA s.37 and s.49; Bulletins PST 310 and PST 501"
    gst_only = doc([line(1, 1000.0, "5100", ["GST"])], [tl("GST", "", 0.05, 1000.0, 50.0)], prov="BC",
                   supplier_province="AB")  # fmt: skip
    marked_pst = doc([line(1, 1000.0, "5100", ["GST", "PST"])], [tl("GST", "", 0.05, 1000.0, 50.0)], prov="BC")
    nothing = doc([line(1, 1000.0, "5100")], [], prov="BC", gst_hst_registration_number="")
    for d, code in ((gst_only, "PROVINCIAL_TAX_NOT_CHARGED"), (marked_pst, "LINE_TAX_NOT_CHARGED"),
                    (nothing, "NO_TAX_CHARGED")):  # fmt: skip
        (message,) = [f.message for f in check_taxes(InvoiceCoding.model_validate(d), reference.tax) if f.code == code]
        assert law in message and "PST 400" not in message, (code, message)


def test_registration_numbers_needed_for_credits(reference):
    gt = _gt(QC)
    gt["gst_hst_registration_number"] = ""
    gt["qst_registration_number"] = "12345"
    assert {"GST_HST_NUMBER_MISSING", "QST_NUMBER_FORMAT"} <= _codes(gt, reference)


@pytest.mark.parametrize(
    ("amount", "date", "said"),
    [(40.0, "2026-03-02", False), (-40.0, "2026-03-02", False), (95.0, "2026-03-02", True),
     (40.0, "2020-12-31", True), (20.0, "2020-12-31", False)],
)  # fmt: skip
def test_a_receipt_under_the_documentary_threshold_needs_no_registration_number(reference, amount, date, said):
    """B-2486: GST_HST_NUMBER_MISSING (and QST_NUMBER_MISSING) warned on a 42.00 receipt, while no registration number
    is needed to claim the tax under $100 from 20 April 2021 ($30 before: ``taxreturn.document_threshold``, which the
    sales tax return already follows). From the threshold on (95.00 + tax), it is still said."""
    gst, qst = round(amount * 0.05, 2), round(amount * 0.09975, 2)
    d = doc([line(1, amount, "5100", ["GST", "QST"])],
            [tl("GST", "", 0.05, amount, gst), tl("QST", "QC", 0.09975, amount, qst)], prov="QC",
            invoice_date=date, gst_hst_registration_number="", qst_registration_number="")  # fmt: skip
    codes = {c for c, _ in _findings(d, reference)}
    assert ("GST_HST_NUMBER_MISSING" in codes, "QST_NUMBER_MISSING" in codes) == (said, said)
    # A number printed wrong is still said, whatever the amount
    wrong = {**d, "gst_hst_registration_number": "12345", "qst_registration_number": "12345"}
    assert {"GST_HST_NUMBER_FORMAT", "QST_NUMBER_FORMAT"} <= {c for c, _ in _findings(wrong, reference)}


def test_a_gst_hst_number_is_needed_from_a_total_of_the_documentary_threshold_itself(reference):
    """From $100 (Input Tax Credit Information Regulations s.3, T-35), not only over it: an Alberta bill of 95.24 +
    GST 4.76 = 100.00 with no GST/HST number is said; one of 95.23 + 4.76 = 99.99 is not."""
    for amount, said in ((95.24, True), (95.23, False)):
        d = doc([line(1, amount, "5100", ["GST"])], [tl("GST", "", 0.05, amount, 4.76)], prov="AB",
                gst_hst_registration_number="")  # fmt: skip
        assert d["grand_total"] == round(amount + 4.76, 2)
        assert ("GST_HST_NUMBER_MISSING" in {c for c, _ in _findings(d, reference)}) is said, amount


def test_tax_lines_must_add_to_tax_total(reference):
    gt = _gt(QC)
    gt["tax_total"] = 300.00
    assert "TAX_LINES_TOTAL_MISMATCH" in _codes(gt, reference)


def test_tax_lines_off_the_tax_total_keep_the_invoice_for_a_person_when_all_else_adds_up(reference):
    """The lines are within a cent each of the subtotal, the subtotal and the tax total printed make the total and the
    GL posting balances, but the HST line (3.90) is three cents from the tax total printed (3.87): an error, never an
    invoice approved untouched."""
    d = doc([line(n, 10.0, taxes=["HST"], cc="CC400") for n in (1, 2, 3)], [tl("HST", "ON", 0.13, 30.0, 3.90)],
            subtotal=30.03, tax_total=3.87, grand_total=33.90)  # fmt: skip
    report = validate_coding(InvoiceCoding.model_validate(d), reference)
    assert [(i.severity, i.code) for i in report.issues] == [("error", "TAX_LINES_TOTAL_MISMATCH")]
    assert report.requires_review is True


def test_taxable_base_must_match_flagged_lines(reference):
    gt = _gt(BC)
    gt["line_items"][2]["taxes_applied"] = ["GST"]  # paper no longer marked PST
    assert "TAX_BASE_MISMATCH" in _codes(gt, reference)


def test_unmapped_tax_gl_is_an_error(reference):
    gt = _gt(QC)
    setup = TaxSetup(reference.tax.rates, {})  # nothing mapped
    codes = {f.code for f in check_taxes(InvoiceCoding.model_validate(gt), setup, None)}
    assert "TAX_GL_UNMAPPED" in codes


@pytest.mark.parametrize(("gl_code", "code"), [("", "TAX_GL_UNMAPPED"), ("9999", "TAX_GL_UNKNOWN")])
def test_non_canadian_tax_posted_to_its_own_gl_must_be_mapped(reference, gl_code, code):
    us = _gt(BC)
    us.update(supplier_province="OUTSIDE_CANADA", ship_to_province="", currency="USD", gst_hst_registration_number="")
    us["tax_lines"] = [{"tax_type": "OTHER", "province": "", "rate": 0.08, "taxable_amount": 2726.0,
                        "tax_amount": 218.08}]  # fmt: skip
    us["tax_total"], us["grand_total"] = 218.08, 2944.08
    for li in us["line_items"]:
        li["taxes_applied"] = ["OTHER"]
    treatments = {**reference.tax.treatments, "OTHER": TaxTreatment("OTHER", EXPENSE_SEPARATE, gl_code)}
    setup = TaxSetup(reference.tax.rates, treatments)
    findings = check_taxes(InvoiceCoding.model_validate(us), setup, set(reference.chart_of_accounts.codes))
    assert {f.code: f.severity for f in findings}.get(code) == "error"  # not a silent posting to a blank GL


def test_line_coded_to_tax_account_is_an_error(reference):
    gt = _gt(ON)
    gt["line_items"][0]["predicted_gl_code"] = "2310"
    report = validate_coding(InvoiceCoding.model_validate(gt), reference)
    assert "GL_IS_TAX_ACCOUNT" in {i.code for i in report.issues}


# --- GL distribution -----------------------------------------------------------------------


def test_hst_goes_to_recoverable_account(reference):
    dist = build_gl_distribution(InvoiceCoding.model_validate(_gt(ON)), reference.tax)
    tax = [e for e in dist if e["kind"] == "tax"]
    assert tax == [
        {
            "kind": "tax",
            "line_number": None,
            "gl_code": "2310",
            "cost_center": "",
            "description": "HST ON 13% (recoverable)",
            "net_amount": 0.0,
            "non_recoverable_tax": 0.0,
            "amount": 2072.85,
        }
    ]
    assert round(sum(e["amount"] for e in dist), 2) == 18017.85


def test_gst_and_qst_post_to_separate_accounts(reference):
    dist = build_gl_distribution(InvoiceCoding.model_validate(_gt(QC)), reference.tax)
    assert {(e["gl_code"], e["amount"]) for e in dist if e["kind"] == "tax"} == {("2310", 120.0), ("2320", 239.4)}


def test_pst_is_added_to_expense_lines_pro_rata(reference):
    dist = build_gl_distribution(InvoiceCoding.model_validate(_gt(BC)), reference.tax)
    expense = [(e["gl_code"], e["non_recoverable_tax"], e["amount"]) for e in dist if e["kind"] == "expense"]
    assert expense == [("6000", 62.30, 952.30), ("6010", 92.12, 1408.12), ("6000", 36.40, 556.40)]
    assert round(sum(e["amount"] for e in dist), 2) == 3053.12


def test_pst_only_allocated_to_lines_it_applies_to(reference):
    gt = _gt(BC)
    gt["line_items"][2]["taxes_applied"] = ["GST"]
    dist = build_gl_distribution(InvoiceCoding.model_validate(gt), reference.tax)
    assert dist[2]["non_recoverable_tax"] == 0.0
    assert round(dist[0]["non_recoverable_tax"] + dist[1]["non_recoverable_tax"], 2) == 190.82


def test_pst_to_its_own_expense_account(reference):
    setup = TaxSetup(
        reference.tax.rates, {**reference.tax.treatments, "PST": TaxTreatment("PST", EXPENSE_SEPARATE, "6900")}
    )
    dist = build_gl_distribution(InvoiceCoding.model_validate(_gt(BC)), setup)
    pst = [e for e in dist if e["kind"] == "tax" and e["gl_code"] == "6900"]
    assert pst and pst[0]["amount"] == 190.82 and pst[0]["non_recoverable_tax"] == 190.82


def test_rounding_remainder_keeps_total_exact(reference):
    gt = copy.deepcopy(_gt(BC))
    gt["tax_lines"][1]["tax_amount"] = 190.83  # a cent of vendor rounding
    gt["tax_total"], gt["grand_total"] = 327.13, 3053.13
    dist = build_gl_distribution(InvoiceCoding.model_validate(gt), reference.tax)
    assert round(sum(e["amount"] for e in dist), 2) == 3053.13


def _on_lines(amounts, hst):
    """The Ontario sample with its lines replaced: ``amounts``, all charged HST, and ``hst`` as printed."""
    gt = _gt(ON)
    item = gt["line_items"][0]
    gt["line_items"] = [
        {**item, "line_number": n, "quantity": 1, "unit_price": a, "amount": a} for n, a in enumerate(amounts, 1)
    ]
    subtotal = round(sum(amounts), 2)
    gt["tax_lines"] = [
        {"tax_type": "HST", "province": "ON", "rate": 0.13, "taxable_amount": subtotal, "tax_amount": hst}
    ]
    gt.update(subtotal=subtotal, tax_total=hst, grand_total=round(subtotal + hst, 2))
    return gt


def _findings(coding_dict, reference):
    return {(f.code, f.severity) for f in check_taxes(InvoiceCoding.model_validate(coding_dict), reference.tax, None)}


@pytest.mark.parametrize(
    ("amounts", "hst", "severity"),
    [
        ([200.0] * 5, 130.05, "error"),  # 5 cents over on 1,000.00: no rounding explains it
        ([200.0] * 40, 1040.40, "error"),  # 40 cents over on a long invoice
        ([100.01] * 40, 520.15, "warning"),  # 0.10 off: within half a cent a line, but still shown
    ],
)
def test_tax_overcharge_is_never_passed_silently(reference, amounts, hst, severity):
    assert ("TAX_CALC_MISMATCH", severity) in _findings(_on_lines(amounts, hst), reference)


@pytest.mark.parametrize(
    ("amounts", "hst"),
    [
        ([200.0] * 5, 130.00),  # worked out once on the taxable amount
        ([200.0] * 5, 130.01),  # a cent of rounding
        ([0.35] * 10, 0.50),  # worked out line by line (0.0455 → 0.05 each), not 0.46 on the total
    ],
)
def test_correctly_rounded_tax_passes(reference, amounts, hst):
    assert _codes(_on_lines(amounts, hst), reference) == set()


def test_a_tax_that_does_not_add_up_compares_no_two_lines_however_many(reference, monkeypatch):
    """B-1913: the lines a tax may be missing from were found with ``li not in marked``, each line compared with
    each marked line field by field: 0.4 s at 1,000 lines and 6.6 s at 4,000, at every check of the invoice."""
    from ap_coder.core.schema import LineItem

    lines = [{"line_number": n, "description": f"Part {n}", "quantity": 1, "unit_price": 10.0, "amount": 10.0,
              "predicted_gl_code": "6010", "taxes_applied": ["HST"] if n % 2 else []}
             for n in range(1, 601)]  # fmt: skip
    coding = InvoiceCoding.model_validate({
        "vendor_name": "Vendor", "invoice_number": "1", "invoice_date": "2026-10-05", "currency": "CAD",
        "supplier_province": "ON", "ship_to_province": "ON", "subtotal": 6000.0, "tax_total": 400.0,
        "grand_total": 6400.0, "line_items": lines, "gst_hst_registration_number": "123456782RT0001",
        "confidence_score": 1.0,
        "tax_lines": [{"tax_type": "HST", "province": "ON", "rate": 0.13, "taxable_amount": 3000.0,
                       "tax_amount": 400.0}]})  # fmt: skip
    compared = []
    real = LineItem.__eq__
    monkeypatch.setattr(LineItem, "__eq__", lambda a, b: compared.append(b) or real(a, b))
    assert "TAX_CALC_MISMATCH" in {f.code for f in check_taxes(coding, reference.tax, None)}  # 390.00 expected
    assert len(compared) < 10, len(compared)


def test_older_invoices_check_against_the_rates_of_their_day(reference):
    sk = _gt("prairie_SK_GST_PST_PNS-104882")
    pst = next(t for t in sk["tax_lines"] if t["tax_type"] == "PST")
    old = round(pst["taxable_amount"] * 0.05, 2)
    sk["tax_total"] = round(sk["tax_total"] - pst["tax_amount"] + old, 2)
    sk["grand_total"] = round(sk["subtotal"] + sk["tax_total"], 2)
    pst.update(rate=0.05, tax_amount=old)
    sk["invoice_date"] = "2016-05-02"
    assert _codes(sk, reference) == set()
    # British Columbia charged HST (12%) from July 2010 to March 2013, instead of GST + PST.
    bc = _gt(BC)
    bc["tax_lines"] = [
        {"tax_type": "HST", "province": "BC", "rate": 0.12, "taxable_amount": 2726.0, "tax_amount": 327.12}
    ]
    for li in bc["line_items"]:
        li["taxes_applied"] = ["HST"]
    assert _codes({**bc, "invoice_date": "2012-01-16"}, reference) == set()
    assert {"TAX_TYPE_NOT_LEVIED", "TAX_REGIME_MISMATCH"} <= _codes(bc, reference)  # the same invoice in 2026


def test_qst_rate_keeps_its_three_decimals_in_the_posting(reference):
    dist = build_gl_distribution(InvoiceCoding.model_validate(_gt(QC)), reference.tax)
    assert any("QST QC 9.975%" in e["description"] for e in dist)
    assert not any("9.98%" in e["description"] for e in dist)


def test_tax_spread_over_lines_in_whole_yen(reference):
    gt = _gt(BC)
    gt["line_items"] = gt["line_items"][:3]
    for li, amount in zip(gt["line_items"], (891.0, 1317.0, 519.0), strict=True):
        li.update(quantity=1, unit_price=amount, amount=amount, taxes_applied=["GST", "PST"])
    subtotal = 2727.0
    gt["tax_lines"] = [
        {"tax_type": "GST", "province": "", "rate": 0.05, "taxable_amount": subtotal, "tax_amount": 136.0},
        {"tax_type": "PST", "province": "BC", "rate": 0.07, "taxable_amount": subtotal, "tax_amount": 191.0},
    ]
    gt.update(currency="JPY", subtotal=subtotal, tax_total=327.0, grand_total=subtotal + 327.0)
    dist = build_gl_distribution(InvoiceCoding.model_validate(gt), reference.tax)
    assert all(e["amount"] == round(e["amount"]) for e in dist)  # the PST (spread over the lines) in whole yen
    assert sum(e["non_recoverable_tax"] for e in dist if e["kind"] == "expense") == 191.0
    assert sum(e["amount"] for e in dist) == gt["grand_total"]


# --- Place of supply: where it is delivered to us, not where the vendor is ---------------------------------------


def _supply(ship_to="", supplier="", centers=()):
    from types import SimpleNamespace

    lines = [SimpleNamespace(predicted_cost_center=c) for c in centers]
    return SimpleNamespace(ship_to_province=ship_to, supplier_province=supplier, line_items=lines)


def test_place_of_supply_is_where_it_is_delivered_to_us():
    from ap_coder.coding.tax import TaxRateTable, TaxSetup, supply_source

    setup = TaxSetup(TaxRateTable.load(), our_province="BC", site_provinces={"CC500": "ON", "CC600": "AB"})
    # A vendor in Ontario shipping from BC to our BC site: BC (GST + PST), never Ontario's HST.
    assert supply_source(_supply(supplier="ON"), setup) == ("BC", "ours")
    assert supply_source(_supply(ship_to="AB", supplier="ON"), setup) == ("AB", "printed")  # a ship-to printed wins
    assert supply_source(_supply(supplier="ON", centers=["CC500", "CC500"]), setup) == ("ON", "site")
    assert supply_source(_supply(supplier="ON", centers=["CC500", "CC600"]), setup) == ("BC", "ours")  # two sites
    assert supply_source(_supply(supplier="ON"), TaxSetup(TaxRateTable.load())) == ("ON", "vendor")  # last resort
    assert supply_source(_supply(), TaxSetup(TaxRateTable.load())) == ("", "")


def test_a_line_on_an_unlisted_site_is_delivered_to_our_province():
    """B-133: a cost center not in the site list (or none) is one of our home sites: one line to our BC site and
    one to an Alberta site is not "every line to BC", so the place of supply stays ours, in the tax checks and in the
    tax return alike (one rule, B-13)."""
    from ap_coder.coding import taxreturn
    from ap_coder.coding.tax import TaxRateTable, TaxSetup, supply_source

    setup = TaxSetup(TaxRateTable.load(), our_province="AB", site_provinces={"CC400": "BC"})
    assert supply_source(_supply(supplier="BC", centers=["CC400", "CC100"]), setup) == ("AB", "ours")
    assert supply_source(_supply(supplier="BC", centers=["CC400", ""]), setup) == ("AB", "ours")
    assert supply_source(_supply(supplier="ON", centers=["CC400", "CC400"]), setup) == ("BC", "site")
    doc = {"supplier_province": "BC", "line_items": [{"predicted_cost_center": "CC400"}, {"predicted_cost_center": ""}]}
    assert taxreturn.supply_province(doc, setup) == "AB"
    # Without our province set, an unlisted cost center says nothing: the listed site still decides.
    no_home = TaxSetup(TaxRateTable.load(), site_provinces={"CC400": "BC"})
    assert supply_source(_supply(supplier="ON", centers=["CC400", "CC100"]), no_home) == ("BC", "site")


def test_a_site_typed_in_lower_case_is_still_that_cost_center():
    """B-134: "cc400=BC" typed in Settings → Review is cost center CC400 (cost centers compare as the JD Edwards
    mapping does, whatever their case): its lines are delivered to BC, not silently to our province."""
    from ap_coder.coding.tax import TaxRateTable, TaxSetup, supply_source

    setup = TaxSetup(TaxRateTable.load(), our_province="AB", site_provinces={"cc400 ": "BC"})
    assert supply_source(_supply(supplier="ON", centers=["CC400"]), setup) == ("BC", "site")
    assert supply_source(_supply(supplier="ON", centers=[" Cc400"]), setup) == ("BC", "site")


def test_an_invoice_without_a_ship_to_is_taxed_where_we_are(ground_truth, reference):
    from dataclasses import replace

    from ap_coder.ai.pipeline import finalise_coding
    from ap_coder.core.config import Settings

    doc = InvoiceCoding.model_validate({**ground_truth, "ship_to_province": "", "supplier_province": "ON"})
    # HST charged by an Ontario vendor on goods delivered to us in BC: the wrong tax.
    ours = replace(reference, tax=replace(reference.tax, our_province="BC"))
    output, report = finalise_coding(doc, ours, Settings())
    assert output["place_of_supply"] == "BC" and output["ship_to_province"] == ""  # worked out, never "printed"
    assert "TAX_REGIME_MISMATCH" in {i.code for i in report.issues}
    output, _ = finalise_coding(doc, reference, Settings())  # no province of ours: left as printed (none)
    assert output["ship_to_province"] == "" and "place_of_supply" not in output


def test_a_worked_out_place_of_supply_follows_the_recoded_lines(reference):
    """S2-T1: the province worked out from the cost center is not stored as the printed ship-to, so recoding the
    lines to a site in another province moves it, and the review screen says where it came from."""
    from dataclasses import replace

    from ap_coder.ai.pipeline import finalise_coding
    from ap_coder.core.config import Settings
    from ap_coder.web.invoice_grid import supply_line

    ours = replace(reference, tax=replace(reference.tax, our_province="AB", site_provinces={"CC400": "BC"}))
    doc = _gt("chinook_AB_GST_CCO-26-10418")
    doc = {**doc, "ship_to_province": "", "line_items": [{**li, "predicted_cost_center": "CC400"}
                                                         for li in doc["line_items"]]}  # fmt: skip
    out1, rep1 = finalise_coding(InvoiceCoding.model_validate(doc), ours, Settings())
    assert out1["ship_to_province"] == "" and out1["place_of_supply"] == "BC"
    assert "PROVINCIAL_TAX_NOT_CHARGED" in {i.code for i in rep1.issues}
    # The reviewer recodes every line to head office (AB); the form posts back the header as stored.
    edited = {k: v for k, v in out1.items() if k != "gl_distribution"}
    edited["line_items"] = [{**li, "predicted_cost_center": "CC100"} for li in edited["line_items"]]
    out2, rep2 = finalise_coding(InvoiceCoding.model_validate(edited), ours, Settings())
    assert out2["place_of_supply"] == "AB"
    assert "PROVINCIAL_TAX_NOT_CHARGED" not in {i.code for i in rep2.issues}
    line = supply_line(edited, edited["line_items"], ours.tax)
    assert line["province"] == "AB" and line["why"] == "your province (Settings): no ship-to or bill-to printed"
    # And back to the BC site: BC PST missing is flagged again.
    back = {**edited, "line_items": [{**li, "predicted_cost_center": "CC400"} for li in edited["line_items"]]}
    out3, rep3 = finalise_coding(InvoiceCoding.model_validate(back), ours, Settings())
    assert out3["place_of_supply"] == "BC" and "PROVINCIAL_TAX_NOT_CHARGED" in {i.code for i in rep3.issues}
    assert supply_line(back, back["line_items"], ours.tax)["why"].startswith("the province of the cost center")
    # A ship-to printed (or set by the reviewer) to our own province is said to be the ship-to, not Settings.
    printed = {**back, "ship_to_province": "AB"}
    why = supply_line(printed, printed["line_items"], ours.tax)["why"]
    assert why == "the invoice's ship-to, else its bill-to (or as you set it)"


def test_a_new_rate_row_wins_over_an_old_one_left_open():
    from ap_coder.coding.tax import TaxRate

    table = TaxRateTable.load()
    # Finance appends Saskatchewan's new rate but forgets to close the old row.
    newer = TaxRateTable(table.rates + (TaxRate("PST", "SK", 0.07, dt.date(2026, 7, 1), None),))
    assert newer.rate_for("PST", "SK", dt.date(2026, 9, 1)) == 0.07
    assert newer.rate_for("PST", "SK", dt.date(2026, 6, 30)) == 0.06
    shown = [r for r in newer.to_markdown(dt.date(2026, 9, 1)).splitlines() if "| PST | SK |" in r]
    assert shown == ["| PST | SK | 0.07 |"]  # one row, the rate in force
    assert newer.overlaps() and not table.overlaps()


@pytest.mark.parametrize("rate", ["nan", "inf", "-inf", "Infinity", "NaN%"])
def test_a_rate_that_is_not_a_finite_number_is_refused(tmp_path, rate):
    """float() reads "nan" and "inf": a rate like that is refused like any other text that is not a number."""
    path = tmp_path / "rates.csv"
    path.write_text(f"tax_type,province,rate,effective_from,effective_to\nGST,,{rate},2008-01-01,\n", encoding="utf-8")
    with pytest.raises(ValueError, match="is not a number"):
        TaxRateTable.load(path)


def test_a_rate_written_with_a_percent_sign_is_always_a_percentage(tmp_path):
    path = tmp_path / "rates.csv"
    path.write_text(
        "tax_type,province,rate,effective_from,effective_to\nPST,BC,0.5%,2026-01-01,\nGST,,5%,2008-01-01,\n",
        encoding="utf-8",
    )
    table = TaxRateTable.load(path)
    assert table.rate_for("PST", "BC", dt.date(2026, 2, 1)) == pytest.approx(0.005)
    assert table.rate_for("GST", "BC", dt.date(2026, 2, 1)) == pytest.approx(0.05)


def test_no_tax_charged_says_what_is_still_due_and_why_none_may_be_charged(reference):
    """B-1520: a BC invoice that charges no tax at all said only "confirm it is exempt or zero-rated", while the
    self-assessment report counts its lines as PST due: the clerk was not told the PST is due unless the lines are
    exempt, nor that a vendor not registered for GST (a small supplier) rightly charges none."""
    gt = _gt(BC)
    gt["tax_lines"], gt["tax_total"], gt["grand_total"] = [], 0.0, gt["subtotal"]
    gt["gst_hst_registration_number"] = ""
    for li in gt["line_items"]:
        li["taxes_applied"], li["tax_status"], li["tax_exempt"] = [], "", []
    found = [
        f for f in check_taxes(InvoiceCoding.model_validate(gt), reference.tax, None) if f.code == "NO_TAX_CHARGED"
    ]
    message = found[0].message
    assert "confirm it is exempt or zero-rated" in message  # as before
    assert "not registered for GST" in message and "PST" in message and "self-assess" in message
    alberta = {**_gt(ON), "tax_lines": [], "tax_total": 0.0, "ship_to_province": "AB"}
    alberta["grand_total"] = alberta["subtotal"]
    for li in alberta["line_items"]:
        li["taxes_applied"] = []
    message = next(f.message for f in check_taxes(InvoiceCoding.model_validate(alberta), reference.tax, None)
                   if f.code == "NO_TAX_CHARGED")  # fmt: skip
    assert "not registered for GST" in message and "self-assess" not in message  # no provincial tax in Alberta


def test_no_tax_charged_by_a_supplier_outside_canada_says_its_gst_is_self_assessed_or_paid_at_the_border(reference):
    """B-2875: a US supplier billing a Canadian company charges no GST/HST when it is not registered for it, but the
    finding gave only a small supplier as why none is charged, with "no GST/HST is due". A supplier outside Canada is
    said so: the GST/HST is paid at the border on goods, self-assessed on services when due."""
    alberta = {**_gt(ON), "tax_lines": [], "tax_total": 0.0, "ship_to_province": "AB",
               "supplier_province": "OUTSIDE_CANADA", "gst_hst_registration_number": ""}  # fmt: skip
    alberta["grand_total"] = alberta["subtotal"]
    for li in alberta["line_items"]:
        li["taxes_applied"] = []
    message = next(f.message for f in check_taxes(InvoiceCoding.model_validate(alberta), reference.tax, None)
                   if f.code == "NO_TAX_CHARGED")  # fmt: skip
    assert message == (
        "no sales tax charged on a supply in Alberta; confirm it is exempt or zero-rated, or that the vendor is not "
        "registered for GST/HST (a supplier outside Canada not registered for GST/HST charges none: the GST/HST is "
        "paid at the border on goods (the customs entry), and self-assessed on services when it is due)")  # fmt: skip


def test_a_billing_charging_its_gst_on_the_work_less_the_holdback_is_no_tax_base_mismatch(
    chart_company, chart_company_client, tmp_path
):
    """B-3045: a subcontractor's progress billing charging the GST on its work less the holdback (60,000.00 of work,
    6,000.00 held back, the GST on 54,000.00, as the Excise Tax Act's holdback rule allows: D-273) was told "the GST
    charged looks wrong, ask the vendor for a corrected invoice" (TAX_BASE_MISMATCH) on default settings: the lines
    were compared with the GST's base and the holdback read off the billing never taken off. Read from its PDF, it
    has no such warning now; the same billing charged the GST on another base still has it."""
    from ap_coder.ai.extraction import kept_extraction
    from ap_coder.ai.pipeline import InvoicePipeline
    from ap_coder.bench import jde_po_vouchers
    from tests.review_page import ReviewPage
    from tests.webclient import web_settings

    store = chart_company.store
    folder = tmp_path / "set"
    jde_po_vouchers.write_progress(folder, chart_company.truth)
    pipeline = InvoicePipeline(web_settings(), store.reference_data(), store=store)
    invoice_id = pipeline.process(folder / "gst_on_net.pdf").invoice_id
    page = ReviewPage(chart_company_client, invoice_id)
    assert "HOLDBACK_BY_HAND" in page.findings and "TAX_BASE_MISMATCH" not in page.findings, page.findings

    inv = store.get_invoice(invoice_id)
    read = {k: v for k, v in inv["ai_output"].items() if k != "gl_distribution"}
    (gst,) = read["tax_lines"]
    assert (gst["taxable_amount"], gst["tax_amount"], read["progress_billing"]["holdback"]) == (54000, 2700, 6000)
    wrong = {**read, "tax_lines": [{**gst, "taxable_amount": 50000.0, "tax_amount": 2500.0}], "tax_total": 2500.0,
             "grand_total": read["subtotal"] + 2500.0}  # fmt: skip
    report = validate_coding(InvoiceCoding.model_validate(wrong), store.reference_data(), kept_extraction(inv))
    (found,) = [i.message for i in report.issues if i.code == "TAX_BASE_MISMATCH"]
    assert found.startswith("lines marked GST total 60,000.00 but the GST is charged on 50,000.00"), found


def test_bcs_municipal_and_regional_district_tax_on_a_hotel_bill_is_no_foreign_tax(reference):
    """B-3150 (T-22): a BC hotel bill charges the GST, the 8% PST on accommodation and the Municipal and Regional
    District Tax (up to 3%, a provincial tax apart from the PST), which a reading gives as an OTHER tax line. It was
    said to be a non-Canadian tax (TAX_NON_CANADIAN, "e.g. US sales tax"): it is BC's, not recoverable and kept in
    the expense, with nothing to warn of. Named BC, or on a BC supply from a supplier in Canada at 3% or less beside
    the PST, it is the MRDT; a US supplier's sales tax on a BC supply, or 3% alone from a supplier in Canada, is still
    said."""
    room = 420.0
    taxes = [tl("GST", "", 0.05, room, 21.0), tl("PST", "BC", 0.08, room, 33.6)]
    for province in ("BC", ""):
        mrdt = tl("OTHER", province, 0.03, room, 12.6)
        hotel = doc([line(1, room, "6431", ["GST", "PST", "OTHER"], desc="Room, 2 nights")], [*taxes, mrdt],
                    prov="BC", vendor_name="Harbourview Hotel")  # fmt: skip
        found = _codes(hotel, reference)
        assert "TAX_NON_CANADIAN" not in found, (province, found)
    us = doc([line(1, room, "6431", ["OTHER"])], [tl("OTHER", "", 0.025, room, 10.5)], prov="BC",
             supplier_province="OUTSIDE_CANADA", gst_hst_registration_number="")  # fmt: skip
    assert "TAX_NON_CANADIAN" in _codes(us, reference)
    alone = doc([line(1, room, "6431", ["OTHER"])], [tl("OTHER", "", 0.03, room, 12.6)], prov="BC")
    assert "TAX_NON_CANADIAN" in _codes(alone, reference)


def test_an_other_tax_named_bc_is_the_mrdt_only_at_a_rate_it_can_have(reference):
    """B-3176 (T-22): BC's own page puts the MRDT at 3% at most, and Vancouver's Major Events MRDT at 2.5% beside it
    from 1 February 2023 to 31 January 2030: an OTHER line named BC on a BC hotel bill is taken for them up to 3%, or
    5.5% while the Major Events MRDT is in force; at 6% or 8.25% it is no such tax, and the foreign-tax warning is said
    as before (B-3150's MRDT read at any rate)."""
    room = 260.0
    taxes = [tl("GST", "", 0.05, room, 13.0), tl("PST", "BC", 0.08, room, 20.8)]

    def said(rate: float, day: str) -> bool:
        other = tl("OTHER", "BC", rate, room, round(room * rate, 2))
        hotel = doc([line(1, room, "6431", ["GST", "PST", "OTHER"], desc="Room, 1 night")], [*taxes, other],
                    prov="BC", vendor_name="Inlet Suites", invoice_date=day)  # fmt: skip
        return "TAX_NON_CANADIAN" in _codes(hotel, reference)

    assert not said(0.025, "2026-05-01") and not said(0.03, "2026-05-01") and not said(0.055, "2026-05-01")
    assert said(0.055, "2022-06-14") and said(0.055, "2030-02-01")  # (before and after the Major Events MRDT)
    assert said(0.06, "2026-05-01") and said(0.0825, "2026-05-01")


def test_gst_on_a_vancouver_stay_is_charged_on_the_room_and_its_provincial_taxes(reference):
    """B-3190 (T-22): in the City of Vancouver, while the Major Events MRDT is in force, the PST (8%), the MRDT (3%)
    and the Major Events MRDT (2.5%) add up to more than 12%, so the GST is charged on the room and on those taxes. A
    room of 560.00: 44.80 + 16.80 + 14.00 = 75.60, GST 5% of 635.60 = 31.78. Read with the GST's taxable amount as the
    room or as printed, it is no wrong GST; the voucher's taxable amount is 635.60, which JD Edwards' 5% gives 31.78
    on. Without the Major Events MRDT (8% + 3% = 11%) a GST on the PST and MRDT is still said to be wrong."""
    from ap_coder.erp import jde_voucher
    from tests.erp.test_e1_readiness import invoice, prototype

    room = 560.0
    provincial = [tl("PST", "BC", 0.08, room, 44.8), tl("OTHER", "BC", 0.03, room, 16.8),
                  tl("OTHER", "BC", 0.025, room, 14.0)]  # fmt: skip

    def stay(gst_base: float, gst: float, taxes: list) -> dict:
        return doc([line(1, room, "6431", ["GST", "PST", "OTHER"], desc="Room, 4 nights")],
                   [*taxes, tl("GST", "", 0.05, gst_base, gst)], prov="BC", vendor_name="False Creek Suites",
                   invoice_date="2026-05-01")  # fmt: skip

    wrong_gst = {"TAX_CALC_MISMATCH", "TAX_BASE_MISMATCH"}
    for gst_base in (room, 635.6):
        assert not _codes(stay(gst_base, 31.78, provincial), reference) & wrong_gst, gst_base
    assert "TAX_CALC_MISMATCH" in _codes(stay(room, 33.5, provincial), reference)  # (a GST no base gives)
    victoria = provincial[:2]  # 8% + 3%: within 12%, the GST is on the room alone
    assert _codes(stay(room, 31.08, victoria), reference) & wrong_gst
    final = invoice(
        [line(1, room, "6431", ["GST", "PST", "OTHER"], desc="Room, 4 nights")],
        [*provincial, tl("GST", "", 0.05, room, 31.78)],
        prov="BC",
        vendor_name="False Creek Suites",
    )
    v = jde_voucher._prepare(final, prototype(), "10023")
    assert (v.atxa, v.stam, v.rate_said, v.codes) == (63560, 3178, "", [])


def test_bc_pst_at_the_accommodation_rate_is_quiet_only_on_a_stay(reference):
    """B-3193 (T-22): BC's 8% PST is short-term accommodation's rate: on a bill that is a stay (its supplier or a line
    says so, or an MRDT line is beside it) it is no odd rate; on goods it is a point over the 7% and is said
    (TAX_RATE_NONSTANDARD), as it was before 8% was taken for accommodation."""
    goods = doc([line(1, 2360.0, "6010", ["GST", "PST"], desc="Shelving units")],
                [tl("GST", "", 0.05, 2360.0, 118.0), tl("PST", "BC", 0.08, 2360.0, 188.8)], prov="BC",
                vendor_name="Coastal Fixtures Ltd")  # fmt: skip
    assert "TAX_RATE_NONSTANDARD" in _codes(goods, reference)
    room = 315.0
    taxes = [tl("GST", "", 0.05, room, 15.75), tl("PST", "BC", 0.08, room, 25.2)]
    worded = doc([line(1, room, "6431", ["GST", "PST"], desc="Room, 2 nights")], taxes, prov="BC",
                 vendor_name="Kootenay Lodge")  # fmt: skip
    beside = doc([line(1, room, "6431", ["GST", "PST", "OTHER"], desc="Conference package")],
                 [*taxes, tl("OTHER", "BC", 0.03, room, 9.45)], prov="BC", vendor_name="Seaside Centre")  # fmt: skip
    assert "TAX_RATE_NONSTANDARD" not in _codes(worded, reference) | _codes(beside, reference)


def test_a_provinces_retail_sales_tax_on_an_insurance_premium_is_no_tax_not_levied(reference):
    """B-3200 (T-26): Ontario charges its 8% retail sales tax on insurance premiums, and Newfoundland and Labrador 15%
    from 1 July 2016, though neither has a PST: a premium with that tax is lawful, kept in the expense, and is neither
    a tax not levied (an error) nor a tax beside the HST's regime; the rates are those of the data table. The same tax
    on goods, at another rate, or before it was in force, is said as before."""

    def premium(prov: str, rate: float, amount: float, tax: float, desc: str = "Commercial property insurance",
                day: str = "2026-05-01") -> set:  # fmt: skip
        bill = doc([line(1, amount, "6620", ["PST"], desc=desc)], [tl("PST", prov, rate, amount, tax)], prov=prov,
                   vendor_name="Harbour Mutual Insurance", invoice_date=day)  # fmt: skip
        return _codes(bill, reference)

    said = {"TAX_TYPE_NOT_LEVIED", "TAX_REGIME_MISMATCH"}
    assert not premium("ON", 0.08, 4250.0, 340.0) & said
    assert not premium("NL", 0.15, 3180.0, 477.0) & said
    assert "TAX_TYPE_NOT_LEVIED" in premium("NL", 0.15, 3180.0, 477.0, day="2015-05-01")  # (before 1 July 2016)
    assert "TAX_TYPE_NOT_LEVIED" in premium("ON", 0.07, 4250.0, 297.5)
    goods = doc([line(1, 1150.0, "6010", ["PST"], desc="Office chairs")], [tl("PST", "ON", 0.08, 1150.0, 92.0)],
                prov="ON", vendor_name="Lakeshore Office Supply")  # fmt: skip
    assert "TAX_PREMIUM_TO_CONFIRM" in _codes(goods, reference)  # (the premium tax's shape: a person confirms, B-3239)
    from ap_coder.web.invoice_totals import tax_check

    bill = doc([line(1, 4250.0, "6620", ["PST"], desc="Commercial property insurance")],
               [tl("PST", "ON", 0.08, 4250.0, 340.0)], prov="ON", vendor_name="Harbour Mutual Insurance")  # fmt: skip
    (row,) = tax_check(InvoiceCoding.model_validate(bill), reference)  # the review screen's Tax check
    assert (row["official"], row["rate_ok"]) == ("8.000%", True)


def test_the_review_screens_tax_check_takes_a_stays_lawful_taxes_as_the_checks_do(reference):
    """B-3242 (T-22, T-28): the review screen's Tax check marked a lawful BC stay's PST at 8% wrong against 7%,
    and its MRDT lines and a Toronto stay's municipal accommodation tax wrong as "not levied", though the tax checks
    said nothing: each row now answers from the checks' own rules, the stay's rate and the tax's name. The same 8% on
    goods, and a foreign tax, are still marked wrong."""
    from ap_coder.web.invoice_totals import tax_check

    def rows(lines: list, taxes: list, prov: str, vendor: str) -> list:
        coding = InvoiceCoding.model_validate(doc(lines, taxes, prov=prov, vendor_name=vendor,
                                                  invoice_date="2026-06-02"))  # fmt: skip
        return [(r["tax"], r["rate_ok"], r["official"], r["math_ok"]) for r in tax_check(coding, reference)]

    # Vancouver: room 512.00, PST 40.96, MRDT 15.36 and 12.80; GST 5% of 581.12 = 29.06
    stay = rows([line(1, 512.0, "6431", ["GST", "PST"], desc="Room, 2 nights")],
                [tl("PST", "BC", 0.08, 512.0, 40.96), tl("OTHER", "BC", 0.03, 512.0, 15.36),
                 tl("OTHER", "BC", 0.025, 512.0, 12.8), tl("GST", "", 0.05, 512.0, 29.06)], "BC",
                "Seawall Suites")  # fmt: skip
    assert [ok for _, ok, _, _ in stay] == [True] * 4 and all(math for *_, math in stay), stay
    assert stay[0][2] == "8.000%" and "MRDT" in stay[1][2] and "MRDT" in stay[2][2]
    # Toronto: room 438.00, MAT 8.5% 37.23, HST 13% of 475.23 = 61.78
    toronto = rows([line(1, 438.0, "6431", ["HST"], desc="Room, 2 nights")],
                   [tl("OTHER", "ON", 0.085, 438.0, 37.23), tl("HST", "ON", 0.13, 438.0, 61.78)], "ON",
                   "Spadina Grand Hotel")  # fmt: skip
    assert toronto[0][1:3] == (True, "municipal accommodation tax") and toronto[1][1] and toronto[1][3]
    goods = rows([line(1, 900.0, "6010", ["GST", "PST"], desc="Shelving")],
                 [tl("PST", "BC", 0.08, 900.0, 72.0), tl("GST", "", 0.05, 900.0, 45.0)], "BC",
                 "Coast Fixtures")  # fmt: skip
    assert goods[0][1:3] == (False, "7.000%")
    foreign = rows([line(1, 300.0, "6010", [], desc="Software")], [tl("OTHER", "", 0.0725, 300.0, 21.75)], "BC",
                   "Valley Apps Inc")  # fmt: skip
    assert foreign[0][1:3] == (False, "not levied")


def test_a_premium_tax_is_told_by_its_shape_and_confirmed_by_its_words(reference):
    """B-3239 (T-26): Ontario's 8% retail sales tax on insurance premiums and benefit plans is told by its shape (the
    premium rate in force, on lines carrying no HST), not by three words: a broker's or a benefits administrator's
    bill whose lines say what it covers is quiet; one whose words don't say insurance gets a warning that names the
    tax and asks to confirm it, never the error "not levied". A supplier named "assurance" or "insured" alone (a
    quality assurance lab, a mover) is not taken as an insurer: its 8% is that warning, no longer passed."""

    def said(vendor: str, desc: str) -> dict:
        bill = doc([line(1, 6420.0, "6620", ["PST"], desc=desc)], [tl("PST", "ON", 0.08, 6420.0, 513.6)], prov="ON",
                   vendor_name=vendor, invoice_date="2026-04-14")  # fmt: skip
        found = check_taxes(InvoiceCoding.model_validate(bill), reference.tax, None)
        return {f.code: (f.severity, f.message) for f in found}

    loud = {"TAX_TYPE_NOT_LEVIED", "TAX_REGIME_MISMATCH", "TAX_PREMIUM_TO_CONFIRM"}
    for desc in ("Commercial general liability 2026-27", "Group benefits plan - May (dental, LTD)",
                 "Surety bond no. 5512", "Errors & omissions, annual"):  # fmt: skip
        assert not set(said("Birchmount Risk Partners Ltd", desc)) & loud, desc
    for vendor, desc in (("Birchmount Risk Partners Ltd", "Annual account services"),
                         ("Tamarack Quality Assurance Labs", "Soil testing, 9 samples"),
                         ("Insured Haulage Ltd", "Warehouse move, 3 trucks")):  # fmt: skip
        codes = said(vendor, desc)
        assert not {"TAX_TYPE_NOT_LEVIED", "TAX_REGIME_MISMATCH"} & set(codes), (vendor, codes)
        severity, message = codes["TAX_PREMIUM_TO_CONFIRM"]
        assert severity == "warning" and "retail sales tax on insurance premiums and benefit plans" in message
    # The same 8% on lines that carry the HST is no premium: a tax not levied, as before.
    hst =doc([line(1, 900.0, "6010", ["HST", "PST"], desc="Soil testing")],
              [tl("HST", "ON", 0.13, 900.0, 117.0), tl("PST", "ON", 0.08, 900.0, 72.0)], prov="ON",
              vendor_name="Tamarack Quality Assurance Labs")  # fmt: skip
    assert "TAX_TYPE_NOT_LEVIED" in _codes(hst, reference)
    assert "TAX_PREMIUM_TO_CONFIRM" not in _codes(hst, reference)


@pytest.mark.parametrize("prov, rate", [("ON", 0.08), ("NL", 0.15)])
def test_the_word_policy_alone_is_no_insurance_beside_a_premium_tax(prov, rate, reference):
    """B-3265 (B-3239): a line saying "policy" was taken as insurance, so a training firm's "Policy review workshop"
    charged Ontario's 8% (or Newfoundland and Labrador's 15%) was quiet. Only the words of an insurance policy (its
    number, fee, term or renewal, a kind of policy, a policyholder) are; the rest gets the warning to confirm."""

    def codes(desc: str) -> set[str]:
        bill = doc([line(1, 2750.0, "6620", ["PST"], desc=desc)], [tl("PST", prov, rate, 2750.0, 2750.0 * rate)],
                   prov=prov, vendor_name="Lakeshore Training Group", invoice_date="2026-06-09")  # fmt: skip
        return _codes(bill, reference)

    loud = {"TAX_TYPE_NOT_LEVIED", "TAX_REGIME_MISMATCH", "TAX_PREMIUM_TO_CONFIRM"}
    for desc in ("Policy review workshop", "Privacy policy drafting, 6 hours", "Travel policy update"):
        found = codes(desc)
        assert "TAX_PREMIUM_TO_CONFIRM" in found and not {"TAX_TYPE_NOT_LEVIED", "TAX_REGIME_MISMATCH"} & found, desc
    for desc in (
        "Policy no. 88-4410, 2026-27 term",
        "Policy #CX20931 renewal",
        "Policy 3307-B",
        "Policy fee",
        "Fleet auto policy",
        "Renewal of policy 4410",
        "Policyholder: Lakeshore Training Group",
        "Policy period 2026-06-09",
    ):
        assert not codes(desc) & loud, desc


def test_a_quebec_insurer_named_in_french_is_an_insurer_to_the_check_as_to_the_rewrite(reference):
    """B-3251 (B-3239 in Quebec): "Assurances ..." is an insurer in French, and Quebec's tax on premiums read as the QST
    was made a PST line of Quebec on such a bill (``quebec_premium_tax``), but the check then took the name with
    English words only and warned it as a tax on premiums to confirm, the Tax check marking it wrong. Both now take
    the same words: an insurer or a group plan in French is quiet, while "assurance qualite" (quality assurance) or
    "insured" in a name is no insurer, its 9% left a QST at an odd rate, still said."""
    from ap_coder.ai.pipeline import finalise_coding
    from ap_coder.core.config import Settings
    from ap_coder.web.invoice_totals import tax_check

    def run(vendor: str, desc: str) -> tuple[dict, set]:
        bill = doc([line(1, 3860.0, "6620", ["QST"], desc=desc)], [tl("QST", "QC", 0.09, 3860.0, 347.4)], prov="QC",
                   vendor_name=vendor, invoice_date="2026-05-19")  # fmt: skip
        output, report = finalise_coding(InvoiceCoding.model_validate(bill), reference, Settings())
        return output, {i.code for i in report.issues}

    for vendor, desc in (("Assurances Boreal inc.", "Responsabilite civile, renouvellement annuel"),
                         ("Gestion Avantages Nordik", "Regime d'assurance collective - mai")):  # fmt: skip
        output, codes = run(vendor, desc)
        assert [t["tax_type"] for t in output["tax_lines"]] == ["PST"], vendor
        assert "QC_PREMIUM_TAX" in codes and "TAX_PREMIUM_TO_CONFIRM" not in codes, (vendor, codes)
        (row,) = tax_check(InvoiceCoding.model_validate({k: v for k, v in output.items() if k != "gl_distribution"}),
                           reference)  # fmt: skip
        assert (row["rate_ok"], row["official"]) == (True, "9.000%"), (vendor, row)
    for vendor, desc in (("Groupe Assurance Qualite Tremblay", "Essais de sol, 9 echantillons"),
                         ("Tamarack Quality Assurance Labs", "Soil testing, 9 samples"),
                         ("Insured Haulage Ltd", "Warehouse move, 3 trucks")):  # fmt: skip
        output, codes = run(vendor, desc)
        assert [t["tax_type"] for t in output["tax_lines"]] == ["QST"], vendor
        assert "QC_PREMIUM_TAX" not in codes and "TAX_RATE_NONSTANDARD" in codes, (vendor, codes)


def test_quebecs_tax_on_insurance_premiums_read_as_the_qst_is_kept_in_the_expense_never_claimed(reference):
    """B-3217: Quebec's tax on insurance premiums (T-26: 9%, 9.975% on premiums paid after 31 December 2026) is no QST
    (insurance is exempt from it) and gives no input tax refund, but read as the QST it was claimed as one, and from
    2027 at the QST's very rate no rate warning said it. On a bill for insurance whose lines carry no GST, a QST line
    at that tax's rate is now Quebec's tax on premiums: a PST line of Quebec's, as Ontario's is read, kept in the
    expense, never claimed, its lines exempt from the QST, and said on the review screen. A bill that is not
    insurance, or whose lines carry the GST, is untouched."""
    from ap_coder.ai.pipeline import finalise_coding
    from ap_coder.core.config import Settings
    from ap_coder.web.invoice_totals import tax_check

    def bill(rate: float, amount: float, day: str, vendor: str = "Laurentian Mutual Assurance",
             desc: str = "Commercial liability policy renewal", taxes: tuple = ("QST",)) -> InvoiceCoding:  # fmt: skip
        taxed = [tl("QST", "QC", rate, amount, round(amount * rate, 2))]
        if "GST" in taxes:
            taxed.append(tl("GST", "", 0.05, amount, round(amount * 0.05, 2)))
        return InvoiceCoding.model_validate(doc([line(1, amount, "6620", list(taxes), desc=desc)], taxed, prov="QC",
                                                vendor_name=vendor, invoice_date=day))  # fmt: skip

    said = {"TAX_TYPE_NOT_LEVIED", "TAX_RATE_NONSTANDARD", "TAX_REGIME_MISMATCH", "PROVINCIAL_TAX_NOT_CHARGED"}
    for rate, amount, tax, day in ((0.09, 2740.0, 246.6, "2026-06-15"), (0.09975, 1880.0, 187.53, "2027-02-03"),
                                   (0.09975, 3120.0, 311.22, "2026-12-08")):  # (paid after the change)  # fmt: skip
        coding = bill(rate, amount, day)
        output, report = finalise_coding(coding, reference, Settings())
        assert [(t["tax_type"], t["province"], t["tax_amount"]) for t in output["tax_lines"]] == [("PST", "QC", tax)]
        assert output["line_items"][0]["taxes_applied"] == ["PST"] and "QST" in output["line_items"][0]["tax_exempt"]
        (expense,) = output["gl_distribution"]  # (no tax recovered: all of it in the expense)
        assert (expense["non_recoverable_tax"], expense["amount"]) == (tax, round(amount + tax, 2))
        codes = {i.code: i.message for i in report.issues}
        assert not set(codes) & said, codes
        assert "Quebec's tax on insurance premiums" in codes["QC_PREMIUM_TAX"]
        (row,) = tax_check(
            InvoiceCoding.model_validate({k: v for k, v in output.items() if k != "gl_distribution"}), reference
        )
        assert row["rate_ok"], row
    for coding in (bill(0.09975, 1880.0, "2027-02-03", vendor="Rive-Sud Bureau Inc.", desc="Office chairs"),
                   bill(0.09975, 1880.0, "2027-02-03", taxes=("GST", "QST")),
                   bill(0.09, 2740.0, "2014-06-15")):  # (not insurance; the GST on it; before 2015)  # fmt: skip
        output, report = finalise_coding(coding, reference, Settings())
        assert "QST" in {t["tax_type"] for t in output["tax_lines"]}
        assert "QC_PREMIUM_TAX" not in {i.code for i in report.issues}


def test_gst_on_a_bc_stay_takes_in_only_the_accommodation_taxes_while_the_major_events_mrdt_is_in_force(reference):
    """B-3206 (T-22): only the PST and MRDTs on the accommodation, while the Major Events MRDT is in force, are in the
    GST's base. A PST at another rate on the same bill (liquor's 10%) is no tax on the stay: summed with the room's
    8% and a 3% MRDT it made 21%, so a Victoria bill's GST charged on its taxes too was taken as lawful; nor are two
    MRDT lines after the Major Events MRDT ends. A Vancouver bill with wine: the GST on the room, the wine, the
    room's PST and both MRDTs, not on the wine's PST."""
    from ap_coder.erp import jde_voucher
    from tests.erp.test_e1_readiness import invoice, prototype

    wrong_gst = {"TAX_CALC_MISMATCH", "TAX_BASE_MISMATCH"}
    lines = [line(1, 520.0, "6431", ["GST", "PST", "OTHER"], desc="Room, 2 nights"),
             line(2, 64.0, "6431", ["GST", "PST"], desc="Wine")]  # fmt: skip
    room_pst, wine_pst = tl("PST", "BC", 0.08, 520.0, 41.6), tl("PST", "BC", 0.1, 64.0, 6.4)
    mrdt = tl("OTHER", "BC", 0.03, 520.0, 15.6)

    def bill(taxes: list, gst: float, day: str = "2026-07-14", vendor: str = "Inner Harbour Inn") -> set:
        return _codes(doc(lines, [*taxes, tl("GST", "", 0.05, 584.0, gst)], prov="BC", vendor_name=vendor,
                          invoice_date=day), reference)  # fmt: skip

    # Victoria: 8% + 3% on the room, within 12%: the GST is 5% of 584.00 = 29.20, not of 647.60 = 32.38
    assert not bill([room_pst, wine_pst, mrdt], 29.2) & wrong_gst
    assert "TAX_CALC_MISMATCH" in bill([room_pst, wine_pst, mrdt], 32.38)
    # Vancouver: + Major Events MRDT 13.00; the GST on 584.00 + 41.60 + 15.60 + 13.00 = 654.20 is 32.71
    major = tl("OTHER", "BC", 0.025, 520.0, 13.0)
    vancouver = [room_pst, wine_pst, mrdt, major]
    assert not bill(vancouver, 32.71, vendor="Burrard Suites") & wrong_gst
    assert "TAX_CALC_MISMATCH" in bill(vancouver, 33.03, vendor="Burrard Suites")  # (on the wine's PST too: 660.60)
    # After 31 January 2030 there is no Major Events MRDT: the GST on the room's taxes too (654.20) is said
    assert "TAX_CALC_MISMATCH" in bill([room_pst, mrdt, major], 32.71, day="2030-03-04", vendor="Burrard Suites")
    final = invoice(lines, [*vancouver, tl("GST", "", 0.05, 584.0, 32.71)], prov="BC", vendor_name="Burrard Suites")
    v = jde_voucher._prepare(final, prototype(), "10023")
    assert (v.atxa, v.stam, v.codes) == (65420, 3271, [])


def test_a_stays_own_taxes_and_the_gst_on_them_go_to_the_stays_lines_not_a_meal_billed_beside_it():
    """B-3245 (T-22, T-05): a Vancouver folio with a room-service dinner on a meals account: the room's MRDTs and the
    GST on the room's PST and MRDTs were shared over both lines by amount, so the dinner's half of the GST was a few
    cents over and part of the room's MRDT went to the meals account. Room 492.00: PST 39.36, MRDT 14.76, Major
    Events MRDT 12.30; dinner 74.00; GST 5% of 632.42 = 31.62. The dinner's GST is 3.70, its half 1.85, the claim
    29.77; the room's expense 558.42, the dinner's 75.85. The keying sheet and the batch files, one pay item or one a
    line, say the same, no pay item's taxable amount more than its line."""
    from ap_coder.erp import jde_keying, jde_settings, jde_zfiles
    from tests.erp.test_e1_readiness import invoice, meals_setup, prototype

    final = invoice([line(1, 492.0, "6431", ["GST", "PST"], desc="Room, 2 nights"),
                     line(2, 74.0, "6510", ["GST"], exempt=["PST"], desc="Room service dinner")],
                    [tl("PST", "BC", 0.08, 492.0, 39.36), tl("OTHER", "BC", 0.03, 492.0, 14.76),
                     tl("OTHER", "BC", 0.025, 492.0, 12.3), tl("GST", "", 0.05, 632.42, 31.62)], prov="BC",
                    vendor_name="Seawall Suites", invoice_date="2026-04-08", setup=meals_setup())  # fmt: skip
    dist = final["final_output"]["gl_distribution"]
    assert [(e["kind"], e["amount"], e.get("meals_tax", 0.0)) for e in dist] == [
        ("expense", 558.42, 0.0), ("expense", 75.85, 1.85), ("tax", 29.77, 1.85)]  # fmt: skip
    for js in (prototype(), prototype(line_numbering=jde_settings.MATCH_HEADER)):
        (sheet,), held = jde_keying.vouchers([final], js, lambda f: "10023")
        assert not held and (sheet.tax, [x.amount for x in sheet.lines]) == (29.77, [558.42, 75.85])
        headers, _dist, _match = jde_zfiles.voucher_rows(final, "10023", js)
        assert sum(int(h["VLSTAM"]) for h in headers) == 2977
        if len(headers) == 2:
            assert [(int(h["VLATXA"]), int(h["VLATXN"]), int(h["VLSTAM"])) for h in headers] == [
                (55842, 0, 2792), (7400, 185, 185)]  # fmt: skip


def test_a_meal_beside_a_stay_with_a_tax_inside_the_gsts_base_takes_the_gst_on_its_own_amount():
    """B-3299 (T-05): a BC folio, a room of 720.00 with PST 8% 57.60 and a 3% tax of 21.60 that the lodging taxes
    don't name, inside the GST's base as the invoice prints it, and a dinner of 84.00 on a meals account: GST 5% of
    825.60 = 41.28. The dinner's GST was shared by the lines' amounts (4.31, its half 2.16); it is 5% of its own 84.00,
    4.20, its half 2.10, the room's 37.08 (5% of 741.60). The G/L lines, the keying sheet and the batch files, one pay
    item or one a line, say the same."""
    from ap_coder.erp import jde_keying, jde_settings, jde_zfiles
    from tests.erp.test_e1_readiness import invoice, meals_setup, prototype

    final = invoice([line(1, 720.0, "6431", ["GST", "PST"], desc="Room, 4 nights"),
                     line(2, 84.0, "6510", ["GST"], exempt=["PST"], desc="Dinner")],
                    [tl("PST", "BC", 0.08, 720.0, 57.60), tl("OTHER", "BC", 0.03, 720.0, 21.60),
                     tl("GST", "", 0.05, 825.60, 41.28)], prov="BC", vendor_name="Tidewater Lodge",
                    invoice_date="2026-03-12", setup=meals_setup())  # fmt: skip
    dist = final["final_output"]["gl_distribution"]
    assert [(e["kind"], e["amount"], e.get("meals_tax", 0.0)) for e in dist] == [
        ("expense", 799.20, 0.0), ("expense", 86.10, 2.10), ("tax", 39.18, 2.10)]  # fmt: skip
    for js in (prototype(), prototype(line_numbering=jde_settings.MATCH_HEADER)):
        (sheet,), held = jde_keying.vouchers([final], js, lambda f: "10023")
        assert not held and (sheet.tax, [x.amount for x in sheet.lines]) == (39.18, [799.20, 86.10])
        headers, _dist, _match = jde_zfiles.voucher_rows(final, "10023", js)
        assert sum(int(h["VLSTAM"]) for h in headers) == 3918
        if len(headers) == 2:
            assert [(int(h["VLATXA"]), int(h["VLATXN"]), int(h["VLSTAM"])) for h in headers] == [
                (74160, 5760, 3708), (8400, 210, 210)]  # fmt: skip


def test_a_tax_on_a_stay_no_table_names_inside_the_hsts_base_is_on_its_own_lines_as_the_hst_on_it():
    """B-3311: an Ontario hotel's bill, a room of 389.00 with a 4% tax of 15.56 no table names (an OTHER line), a
    dinner of 47.50 and parking of 30.00, the HST 13% on 482.06 (the lines and that tax) = 62.67. The HST on the 4% tax
    went to the room (B-3299), but the tax itself was spread over all three lines, so with a pay item a line the
    room's HST was 52.59 on 402.87 and the parking's 3.90 on 31.00, neither its area's rate. The 4% tax is on the room
    alone: the room 404.56 (HST 52.59, 13%), the dinner 47.50 + its half of 6.18 = 50.59, the parking 30.00 (HST 3.90);
    the tax line 62.67 - 3.09 = 59.58."""
    from ap_coder.erp import jde_keying, jde_settings, jde_zfiles
    from tests.erp.test_e1_readiness import invoice, meals_setup, prototype

    final = invoice([line(1, 389.0, "6431", ["HST"], desc="Room, 2 nights"),
                     line(2, 47.50, "6510", ["HST"], desc="Dinner"), line(3, 30.0, "6440", ["HST"], desc="Parking")],
                    [tl("OTHER", "ON", 0.04, 389.0, 15.56), tl("HST", "ON", 0.13, 482.06, 62.67)], prov="ON",
                    vendor_name="Rideau Lock Hotel", setup=meals_setup())  # fmt: skip
    dist = final["final_output"]["gl_distribution"]
    assert [(e["kind"], e["amount"], e.get("meals_tax", 0.0)) for e in dist] == [
        ("expense", 404.56, 0.0), ("expense", 50.59, 3.09), ("expense", 30.0, 0.0), ("tax", 59.58, 3.09)]  # fmt: skip
    for js in (prototype(), prototype(line_numbering=jde_settings.MATCH_HEADER)):
        (sheet,), held = jde_keying.vouchers([final], js, lambda f: "10023")
        assert not held and (sheet.tax, [x.amount for x in sheet.lines]) == (59.58, [404.56, 50.59, 30.0])
        headers, _dist, _match = jde_zfiles.voucher_rows(final, "10023", js)
        assert sum(int(h["VLSTAM"]) for h in headers) == 5958
        if len(headers) == 3:
            assert [(int(h["VLATXA"]), int(h["VLATXN"]), int(h["VLSTAM"])) for h in headers] == [
                (40456, 0, 5259), (4750, 309, 309), (3000, 0, 390)]  # fmt: skip


def test_a_tax_on_a_stay_no_table_names_outside_the_gsts_base_is_on_the_lines_its_taxable_amount_makes():
    """B-3333: an Alberta lodge's bill, a room of 286.00 with a 4% levy of 11.44 no table names (an OTHER line, its
    own taxable amount the room's) outside the GST's base, a dinner of 58.00 on a meals account, the GST 5% of 344.00
    = 17.20. The levy was shared over the room and the dinner by their amounts, as before B-3311, which only put such
    a tax on its own lines when the GST was charged on it too. It now goes on the lines its own taxable amount makes,
    whatever the GST: the room 286.00 + 11.44 = 297.44, the dinner 58.00 + half its 2.90 of GST = 59.45; with a pay
    item a line, the room's non-taxable amount is the levy and the dinner's the meals' half."""
    from ap_coder.erp import jde_keying, jde_settings, jde_zfiles
    from tests.erp.test_e1_readiness import invoice, meals_setup, prototype

    final = invoice([line(1, 286.0, "6431", ["GST"], desc="Room, 2 nights"),
                     line(2, 58.0, "6510", ["GST"], desc="Dinner")],
                    [tl("OTHER", "AB", 0.04, 286.0, 11.44), tl("GST", "", 0.05, 344.0, 17.2)], prov="AB",
                    vendor_name="Bow Valley Lodge", setup=meals_setup())  # fmt: skip
    dist = final["final_output"]["gl_distribution"]
    assert [(e["kind"], e["amount"], e.get("meals_tax", 0.0)) for e in dist] == [
        ("expense", 297.44, 0.0), ("expense", 59.45, 1.45), ("tax", 15.75, 1.45)]  # fmt: skip
    for js in (prototype(), prototype(line_numbering=jde_settings.MATCH_HEADER)):
        (sheet,), held = jde_keying.vouchers([final], js, lambda f: "10023")
        assert not held and (sheet.tax, [x.amount for x in sheet.lines]) == (15.75, [297.44, 59.45])
        headers, _dist, _match = jde_zfiles.voucher_rows(final, "10023", js)
        if js.line_numbering == jde_settings.MATCH_HEADER:
            assert [(int(h["VLATXA"]), int(h["VLATXN"]), int(h["VLSTAM"])) for h in headers] == [
                (28600, 1144, 1430), (5800, 145, 145)]  # fmt: skip
    # Manitoba: a city's 5% of a room of 318.00 = 15.90, no table names it, beside parking of 42.00 (its own amount)
    mb = invoice([line(1, 318.0, "6431", ["GST"], desc="Room, 1 night"),
                  line(2, 42.0, "6440", ["GST"], desc="Parking")],
                 [tl("OTHER", "MB", 0.05, 318.0, 15.9), tl("GST", "", 0.05, 360.0, 18.0)], prov="MB",
                 vendor_name="Assiniboine Suites")  # fmt: skip
    assert [e["amount"] for e in mb["final_output"]["gl_distribution"] if e["kind"] == "expense"] == [333.9, 42.0]


def test_a_lodging_tax_inside_the_hst_or_the_gst_and_qst_base_is_no_wrong_tax_nor_a_foreign_one(reference):
    """B-3240 (T-28, T-29): Toronto's municipal accommodation tax is subject to the HST, and Quebec's tax on lodging
    is in the GST's and the QST's base: read as an OTHER tax line on a stay, it is neither a non-Canadian tax nor the
    reason for a wrong HST, GST or QST, at the rate in force (Toronto's 8.5% to 31 July 2026, 6% after), and the
    voucher sends the room and that tax as the taxable amount. On a bill that is no stay it is said as before."""
    from ap_coder.erp import jde_voucher
    from tests.erp.test_e1_readiness import invoice, prototype

    wrong = {"TAX_CALC_MISMATCH", "TAX_BASE_MISMATCH", "TAX_NON_CANADIAN"}
    room = 438.0

    def toronto(mat: float, rate: float, hst_base: float, hst: float, day: str, vendor: str = "Spadina Grand Hotel",
                desc: str = "Room, 2 nights") -> dict:  # fmt: skip
        return doc([line(1, room, "6431", ["HST"], desc=desc)],
                   [tl("OTHER", "ON", rate, room, mat), tl("HST", "ON", 0.13, hst_base, hst)], prov="ON",
                   vendor_name=vendor, invoice_date=day)  # fmt: skip

    # 8.5% of 438.00 = 37.23; HST 13% of 475.23 = 61.78. From 1 August 2026, 6%: 26.28; 13% of 464.28 = 60.36
    for hst_base in (room, 475.23):
        assert not _codes(toronto(37.23, 0.085, hst_base, 61.78, "2026-03-10"), reference) & wrong, hst_base
    assert not _codes(toronto(26.28, 0.06, room, 60.36, "2026-09-15"), reference) & wrong
    assert "TAX_CALC_MISMATCH" in _codes(toronto(37.23, 0.085, room, 63.4, "2026-03-10"), reference)  # (no base)
    assert "TAX_NON_CANADIAN" in _codes(toronto(37.23, 0.085, room, 61.78, "2026-03-10", "Front Desk Consulting Inc",
                                                "Advisory services, March"), reference)  # fmt: skip
    # Montreal: 3.5% of 296.00 = 10.36; GST 5% of 306.36 = 15.32, QST 9.975% of 306.36 = 30.56
    for base in (296.0, 306.36):
        montreal = doc([line(1, 296.0, "6431", ["GST", "QST"], desc="Chambre, 1 nuit")],
                       [tl("OTHER", "QC", 0.035, 296.0, 10.36), tl("GST", "", 0.05, base, 15.32),
                        tl("QST", "QC", 0.09975, base, 30.56)], prov="QC", vendor_name="Hotel Place Jacques",
                       invoice_date="2026-05-20", qst_registration_number="1234567890TQ0001")  # fmt: skip
        assert not _codes(montreal, reference) & wrong, base
    final = invoice([line(1, room, "6431", ["HST"], desc="Room, 2 nights")],
                    [tl("OTHER", "ON", 0.085, room, 37.23), tl("HST", "ON", 0.13, room, 61.78)], prov="ON",
                    vendor_name="Spadina Grand Hotel", invoice_date="2026-03-10")  # fmt: skip
    v = jde_voucher._prepare(final, prototype(), "10023")
    assert (v.atxa, v.stam, v.rate_said, v.codes) == (47523, 6178, "", [])


def test_halifaxs_marketing_levy_on_a_stay_is_a_lodging_tax_in_the_hsts_base_not_a_foreign_one(reference):
    """B-3365 (T-32): Halifax's marketing levy, 3% of the room from 1 October 2023 (By-law M-400) with the HST charged
    on the room and the levy, was said as a non-Canadian tax on a Halifax hotel bill. It is a lodging tax now, at its
    rate from its start, in the HST's base; before its start, or on a bill that is no stay, it is said as before."""
    wrong = {"TAX_CALC_MISMATCH", "TAX_BASE_MISMATCH", "TAX_NON_CANADIAN"}

    def halifax(day: str, hst: float, desc: str = "Room, 3 nights", vendor: str = "Harbourfront Inn") -> dict:
        # room 516.00, levy 3% 15.48, HST on 531.48 (14% from 1 April 2025: 74.41; 15% before: 79.72)
        rate = 0.14 if day >= "2025-04-01" else 0.15
        return doc([line(1, 516.0, "6431", ["HST"], desc=desc)],
                   [tl("OTHER", "NS", 0.03, 516.0, 15.48), tl("HST", "NS", rate, 531.48, hst)], prov="NS",
                   vendor_name=vendor, invoice_date=day)  # fmt: skip

    assert not _codes(halifax("2026-02-12", 74.41), reference) & wrong
    assert not _codes(halifax("2024-06-05", 79.72), reference) & wrong
    assert "TAX_NON_CANADIAN" in _codes(halifax("2023-08-14", 79.72), reference)  # (before 1 October 2023)
    assert "TAX_NON_CANADIAN" in _codes(halifax("2026-02-12", 74.41, "Advisory services, January", "Front Desk "
                                                "Consulting Inc"), reference)  # fmt: skip


def test_a_quebec_stay_worded_in_french_or_shaped_as_one_has_its_tax_on_lodging_taken_as_such(reference):
    """B-3331 (T-29): Quebec's tax on lodging was taken for what it is only on a bill saying hotel, inn, lodge, "N
    nights" or "room charge": a French folio ("Chambre - 2 nuits", "Nuitées (2)") from a hotel whose name has none of
    those words got the GST and QST charged said wrong, with a corrected invoice to ask for, and a foreign tax. A stay
    is now known by its French words too, and by its shape: an OTHER tax at a lodging tax's rate in its province and
    dates whose own taxable amount is one set of the bill's lines is that tax, whatever the words. A bill that is no
    stay keeps its warning."""
    from ap_coder.coding.tax import _STAY

    wrong = {"TAX_CALC_MISMATCH", "TAX_BASE_MISMATCH", "TAX_NON_CANADIAN"}

    # 3.5% of 312.00 = 10.92; GST 5% of 416.92 (the lines and that tax) = 20.85, QST 9.975% = 41.59
    def folio(vendor: str, room: str, base: float = 312.0, rate: float = 0.035, tax: float = 10.92) -> dict:
        lines = [line(1, 312.0, "6431", ["GST", "QST"], desc=room),
                 line(2, 64.0, "6510", ["GST", "QST"], desc="Souper"),
                 line(3, 30.0, "6440", ["GST", "QST"], desc="Stationnement")]  # fmt: skip
        return doc(lines, [tl("OTHER", "QC", rate, base, tax), tl("GST", "", 0.05, 416.92, 20.85),
                           tl("QST", "QC", 0.09975, 416.92, 41.59)], prov="QC", vendor_name=vendor,
                   invoice_date="2026-06-14", qst_registration_number="1234567890TQ0001")  # fmt: skip

    for room in ("Chambre - 2 nuits", "Nuitées (2)", "NUITEES", "Séjour du 12 au 14 juin", "Unité 1412"):
        assert not _codes(folio("Le Castel Saint-Denis", room), reference) & wrong, room
        assert bool(_STAY.search(room)) is (room != "Unité 1412"), room  # (the last by its shape alone)
    # (no taxable amount of its own to tell its lines, nor a stay's words; another rate: a foreign tax, as before)
    assert "TAX_NON_CANADIAN" in _codes(folio("Le Castel Saint-Denis", "Unité 1412", base=0.0), reference)
    assert "TAX_NON_CANADIAN" in _codes(folio("Le Castel Saint-Denis", "Unité 1412", rate=0.04, tax=12.48), reference)
    assert not _STAY.search("Chambre de commerce du Québec, cotisation annuelle")


def test_a_retail_sales_tax_on_premiums_is_only_on_the_premiums_lines(reference):
    """B-3207 (T-26): a PST at Ontario's 8% is a premium's retail sales tax only when the lines it is charged on are
    insurance (each says so, or the supplier is an insurer) and carry no GST or HST (insurance is exempt from them).
    Office chairs with a shipping insurance line, or a line taxed with both the HST and 8%, are said as before; a
    broker's premium and policy fee with the 8%, beside its own fee with the HST, are not."""

    def codes(lines: list, taxes: list, vendor: str) -> set:
        return _codes(doc(lines, taxes, prov="ON", vendor_name=vendor), reference)

    chairs = [line(1, 1150.0, "6010", ["PST"], desc="Office chairs"),
              line(2, 30.0, "6010", ["PST"], desc="Shipping insurance")]  # fmt: skip
    # (not quiet: the premium tax's shape is a warning to confirm, B-3239)
    assert "TAX_PREMIUM_TO_CONFIRM" in codes(chairs, [tl("PST", "ON", 0.08, 1180.0, 94.4)], "Lakeshore Office Supply")
    both = [line(1, 2600.0, "6620", ["HST", "PST"], desc="Commercial property insurance")]
    taxes = [tl("HST", "ON", 0.13, 2600.0, 338.0), tl("PST", "ON", 0.08, 2600.0, 208.0)]
    assert "TAX_TYPE_NOT_LEVIED" in codes(both, taxes, "Harbour Mutual Insurance")
    broker = [
        line(1, 3400.0, "6620", ["PST"], desc="Commercial property insurance"),
        line(2, 50.0, "6620", ["PST"], desc="Policy fee"),
        line(3, 120.0, "6620", ["HST"], desc="Broker fee"),
    ]
    taxes = [tl("PST", "ON", 0.08, 3450.0, 276.0), tl("HST", "ON", 0.13, 120.0, 15.6)]
    assert not codes(broker, taxes, "Avalon Brokers Ltd") & {"TAX_TYPE_NOT_LEVIED", "TAX_REGIME_MISMATCH"}


def test_an_other_tax_named_bc_on_a_supply_elsewhere_is_still_a_foreign_tax(reference):
    """B-3150's MRDT is BC's tax on accommodation in BC: an OTHER tax line named BC on a supply in another province
    is said as a foreign tax, as before."""
    room = 380.0
    nl = doc([line(1, room, "6431", ["OTHER"])], [tl("OTHER", "BC", 0.03, room, 11.4)], prov="NL")
    assert "TAX_NON_CANADIAN" in _codes(nl, reference)


def test_the_review_screens_tax_check_shows_a_premium_tax_to_confirm_as_the_checks_say_it(reference):
    """B-3253 (T-26): a PST at Ontario's premium rate on lines with no HST, on a bill whose words don't say insurance,
    is a warning to confirm (TAX_PREMIUM_TO_CONFIRM, never "not levied"), but the review screen's Tax check still
    marked it wrong as "not levied". It now shows no mark and the premium rate, to confirm; a bill that says insurance
    is right at that rate, and the same 8% beside the HST is still wrong, not levied."""
    from ap_coder.web.invoice_totals import tax_check

    def row(vendor: str, desc: str, taxes: list[str], extra: list) -> dict:
        bill = doc([line(1, 2950.0, "6620", taxes, desc=desc)], [tl("PST", "ON", 0.08, 2950.0, 236.0), *extra],
                   prov="ON", vendor_name=vendor, invoice_date="2026-07-06")  # fmt: skip
        return next(r for r in tax_check(InvoiceCoding.model_validate(bill), reference) if r["tax"] == "PST")

    plain = row("Birchmount Risk Partners Ltd", "Annual account services", ["PST"], [])
    assert plain["rate_ok"] is None and plain["official"].startswith("8.000%") and "confirm" in plain["official"]
    said = row("Birchmount Risk Partners Ltd", "Commercial general liability 2026-27", ["PST"], [])
    assert (said["rate_ok"], said["official"]) == (True, "8.000%")
    beside = row("Tamarack Supply", "Shelving", ["HST", "PST"], [tl("HST", "ON", 0.13, 2950.0, 383.5)])
    assert (beside["rate_ok"], beside["official"]) == (False, "not levied")


@pytest.mark.parametrize(("amount", "ship_to", "supplier", "code"), [
    (12000.0, "BC", "BC", "TAXES_TOGETHER"), (11000.0, "SK", "SK", "TAXES_TOGETHER"),
    (14975.0, "QC", "QC", "TAXES_TOGETHER"), (12000.0, "", "", "TAXES_TOGETHER"),  # no province read
    (11000.0, "AB", "SK", "TAXES_TOGETHER"),  # the taxes of another province than the place of supply's
    (12000.0, "BC", "OUTSIDE_CANADA", "TAX_NON_CANADIAN"),  # a US supplier's own sales tax, at the same rate
    (8250.0, "BC", "BC", "TAX_NON_CANADIAN"), (11999.0, "BC", "BC", "TAX_NON_CANADIAN"),
])  # fmt: skip
def test_the_gst_and_the_provinces_tax_in_one_amount_are_said_as_that_not_as_a_foreign_tax(
    amount, ship_to, supplier, code, reference
):
    """One tax line of no type for "GST/PST 12,000.00" on 100,000.00 in BC was said as "non-Canadian tax (e.g. US sales
    tax) ... not recoverable": a person told so gave up the GST in it. When it is to the cent the two taxes together,
    the finding says so, with what each comes to, and always takes a person (B-3870)."""
    from ap_coder.capture.supplier import touchless_gates

    invoice = doc([line(1, 100000.0)], [tl("OTHER", "", amount / 100000, 100000.0, amount)])
    invoice.update(ship_to_province=ship_to, supplier_province=supplier)
    findings = check_taxes(InvoiceCoding.model_validate(invoice), reference.tax, None)
    found = [f for f in findings if f.code in ("TAXES_TOGETHER", "TAX_NON_CANADIAN", "NO_TAX_CHARGED")]
    assert [(f.code, f.severity) for f in found] == [(code, "warning")]
    if code == "TAXES_TOGETHER":
        assert "GST 5,000.00" in found[0].message and f"{amount - 5000:,.2f}" in found[0].message
        assert touchless_gates([{"code": code, "severity": "warning"}])


@pytest.mark.parametrize(("base", "amount", "ship_to", "supplier", "named"), [
    (40.0, 6.0, "NB", "NB", ""), (-40.0, -6.0, "NL", "NL", ""), (56.95, 8.54, "PE", "PE", ""),
    (20.0, 3.0, "NB", "NB", ""),  # both come to 3.00: the place of supply's
    (40.0, 6.0, "", "", ""), (40.0, 6.0, "BC", "", ""),
    (40.0, 5.99, "QC", "QC", "Quebec's GST and QST"), (20.0, 3.0, "QC", "QC", "Quebec's GST and QST"),
    (200.0, 24.0, "AB", "MB", "Manitoba's GST and RST"), (200.0, 24.0, "BC", "MB", "British Columbia's GST and PST"),
    # half a cent, rounded up (B-3898): 15% of 3.10 is 0.465, the 0.47 charged; 5% of 42.30 is 2.115
    (3.1, 0.47, "NB", "NB", ""), (-4.1, -0.62, "NL", "NL", ""), (42.3, 6.34, "QC", "QC", "GST 2.12 and QST 4.22"),
])  # fmt: skip
def test_an_hst_in_one_amount_is_not_said_to_be_the_gst_and_the_qst(base, amount, ship_to, supplier, named, reference):
    """B-3886: "Tax 6.00" on 40.00 in New Brunswick is the HST at 15%, but within a cent of Quebec's 14.975%: a person
    was told to enter a GST of 2.00 and a QST of 4.00. The HST that fits as well or better is not said to be the two;
    and the two are named as the supplier's province has them when they are not the place of supply's."""
    invoice = doc([line(1, base)], [tl("OTHER", "", round(amount / base, 5), base, amount)])
    invoice.update(ship_to_province=ship_to, supplier_province=supplier)
    findings = check_taxes(InvoiceCoding.model_validate(invoice), reference.tax, None)
    said = [f.message for f in findings if f.code == "TAXES_TOGETHER"]
    assert [named in m for m in said] == ([True] if named else [])
    assert ("TAX_NON_CANADIAN" in {f.code for f in findings}) == (not named)
