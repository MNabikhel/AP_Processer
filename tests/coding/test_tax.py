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


def test_tax_lines_must_add_to_tax_total(reference):
    gt = _gt(QC)
    gt["tax_total"] = 300.00
    assert "TAX_LINES_TOTAL_MISMATCH" in _codes(gt, reference)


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


def test_an_other_tax_named_bc_on_a_supply_elsewhere_is_still_a_foreign_tax(reference):
    """B-3150's MRDT is BC's tax on accommodation in BC: an OTHER tax line named BC on a supply in another province
    is said as a foreign tax, as before."""
    room = 380.0
    nl = doc([line(1, room, "6431", ["OTHER"])], [tl("OTHER", "BC", 0.03, room, 11.4)], prov="NL")
    assert "TAX_NON_CANADIAN" in _codes(nl, reference)
