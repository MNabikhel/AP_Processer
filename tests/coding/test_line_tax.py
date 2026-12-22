"""A line's tax code (D-64): the codes and their options for the place of supply, the codes printed beside the lines
and the invoice's legend, the solver that finds which lines make a tax add up, pre-filling the codes, and what the
checks, the GL posting, the self-assessment and the exports make of them."""

from __future__ import annotations

import json
import random
import time

import pytest

from ap_coder.coding import line_tax, money
from ap_coder.coding.line_tax import (
    apply_tax_code,
    code_for,
    options,
    parse_code,
    parse_legend,
    prefill,
    read_flags,
    solve,
    tax_code_of,
)
from ap_coder.coding.tax import build_gl_distribution, check_taxes
from ap_coder.coding.taxmath import math_check
from ap_coder.coding.validation import validate_coding
from ap_coder.core.schema import InvoiceCoding, LineItem, TaxLine, build_json_schema
from tests.conftest import SAMPLES


def _line(n: int, amount: float, taxes=(), status: str = "", description: str = "") -> LineItem:
    return LineItem(line_number=n, description=description or f"Item {n}", quantity=1, unit_price=amount,
                    amount=amount, predicted_gl_code="6000", taxes_applied=list(taxes), tax_status=status)  # fmt: skip


def _coding(lines, taxes, province="BC", date="2026-08-21") -> InvoiceCoding:
    subtotal = round(sum(li.amount for li in lines), 2)
    tax_total = round(sum(t.tax_amount for t in taxes), 2)
    return InvoiceCoding(vendor_name="Vendor", invoice_number="1", invoice_date=date, currency="CAD",
                         supplier_province=province, ship_to_province=province, subtotal=subtotal, tax_lines=taxes,
                         tax_total=tax_total, grand_total=round(subtotal + tax_total, 2), confidence_score=1.0,
                         gst_hst_registration_number="123456782RT0001", line_items=lines)  # fmt: skip


def _tax(kind: str, rate: float, taxable: float, amount: float | None = None, province: str = "") -> TaxLine:
    amount = round(taxable * rate, 2) if amount is None else amount
    return TaxLine(tax_type=kind, province=province, rate=rate, taxable_amount=taxable, tax_amount=amount)


def _codes(findings) -> set[str]:
    return {f.code for f in findings}


# --- The code of a line ----------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("taxes", "exempt", "status", "code"),
    [
        (["PST", "GST"], [], "", "GST+PST"), (["HST"], [], "", "HST"), (["QST", "GST"], [], "", "GST+QST"),
        (["OTHER"], [], "", "OTHER"), (["GST", "OTHER"], [], "", "GST+OTHER"), (["GST"], ["PST"], "", "GST~PST"),
        (["PST"], ["GST"], "", "PST~GST"), (["GST"], [], "", "GST"), ([], ["PST"], "", "NONE~PST"),
        ([], [], "exempt", "EXEMPT"), ([], [], "zero_rated", "ZERO"), ([], [], "out_of_scope", "OUT"),
        ([], [], "", "NONE"),
    ],
)  # fmt: skip
def test_a_code_is_the_taxes_charged_and_those_not_due(taxes, exempt, status, code):
    line = _line(1, 10, taxes, status).model_copy(update={"tax_exempt": exempt})
    assert tax_code_of(line) == code == code_for(taxes, status, exempt)
    assert parse_code(code) == (sorted(taxes, key=line_tax.TAX_TYPES.index), exempt, status)
    assert tax_code_of(apply_tax_code(_line(1, 10, ["HST"]), code)) == code
    assert tax_code_of(apply_tax_code({"taxes_applied": ["GST"]}, code)) == code


def test_a_code_that_is_none_changes_nothing():
    assert parse_code("GST+FOO") is None and parse_code("") is None
    assert apply_tax_code(_line(1, 10, ["GST"]), "FOO").taxes_applied == ["GST"]


def test_a_status_means_something_only_without_taxes():
    assert _line(1, 10, ["GST"], "exempt").tax_status == ""  # taxes win: what was charged
    assert _line(1, 10, [], "Zero-rated").tax_status == "zero_rated"
    with pytest.raises(ValueError):
        _line(1, 10, [], "maybe")


def test_the_strict_schema_has_the_status_and_stays_in_its_enum_budget():
    from ap_coder.core import schema

    line = build_json_schema()["properties"]["line_items"]["items"]
    assert line["properties"]["tax_status"]["enum"] == ["", "exempt", "zero_rated", "out_of_scope"]
    assert "tax_status" in line["required"]
    values = [v for prop in _enums(build_json_schema()) for v in prop]
    assert len(values) == schema.FIXED_ENUM_VALUES
    assert sum(len(v) for v in values) == schema.FIXED_ENUM_CHARS


def _enums(node):
    if isinstance(node, dict):
        if "enum" in node:
            yield node["enum"]
        for value in node.values():
            yield from _enums(value)
    elif isinstance(node, list):
        for value in node:
            yield from _enums(value)


def test_an_invoice_stored_before_has_no_status_and_reads_as_before():
    stored = json.loads((SAMPLES / "ground_truth" / "redriver_MB_GST_RST_RRO-55821.json").read_text("utf-8"))
    for li in stored["line_items"]:
        li.pop("tax_status"), li.pop("tax_exempt")
    coding = InvoiceCoding.model_validate(stored)
    # the design service: RST charged on the other lines and not on it: exempt from RST, not RST to self-assess
    assert [tax_code_of(li) for li in coding.line_items] == ["GST+PST", "GST+PST", "GST~PST", "GST+PST"]
    # a tax charged on no line at all is due: the PST an Alberta vendor did not charge in BC is self-assessed
    gst_only = [{**li, "taxes_applied": ["GST"]} for li in stored["line_items"]]
    alberta = InvoiceCoding.model_validate({**stored, "tax_lines": stored["tax_lines"][:1], "line_items": gst_only})
    assert [tax_code_of(li) for li in alberta.line_items] == ["GST", "GST", "GST", "GST"]


# --- The choices where the invoice is supplied ------------------------------------------------------------------------


NO_TAX = ["Zero-rated", "No tax (out of scope)"]
TWO = ["{p} + {q}", "{p} only · {q} exempt", "{p} only · {q} not charged (self-assess)", "{q} only · {p} exempt",
       "Exempt from both"]  # fmt: skip


def _two(q: str) -> list[str]:
    return [label.format(p="GST", q=q) for label in TWO]


@pytest.mark.parametrize(
    ("province", "charged", "labels"),
    [
        ("ON", ["HST"], ["HST", "Exempt"]),
        ("NS", ["HST"], ["HST", "Exempt"]),
        ("BC", ["GST", "PST"], _two("PST")),
        ("SK", ["GST", "PST"], _two("PST")),
        ("MB", ["GST", "PST"], _two("RST")),
        # QST not charged is not "self-assess": a registrant generally owes nothing net (B-718)
        ("QC", ["GST", "QST"], [x.replace("QST not charged (self-assess)", "QST not charged") for x in _two("QST")]),
        ("AB", ["GST"], ["GST", "Exempt"]),
        ("YT", ["GST"], ["GST", "Exempt"]),
        ("NT", [], ["GST", "Exempt"]),
        ("NU", ["GST"], ["GST", "Exempt"]),
        # an out-of-province vendor that charges GST where HST applies: the line can say what was charged
        ("ON", ["GST"], ["HST", "GST only", "Exempt"]),
        # a foreign tax charged: its own choice
        ("AB", ["GST", "OTHER"], ["GST", "Foreign tax", "GST + Foreign tax", "Exempt"]),
        # HST charged in BC (the vendor's province): listed so the line can carry it; the regime check flags it
        ("BC", ["HST"], [*_two("PST")[:4], "HST", "Exempt from both"]),
    ],
)
def test_each_province_offers_its_own_codes(province, charged, labels):
    assert [label for _, label in options(province, charged)] == labels + NO_TAX


def test_a_lines_own_code_is_always_offered():
    got = options("ON", ["HST"], current=["GST+PST", "HST", "EXEMPT"])
    assert got[-1] == ("GST+PST", "GST + PST") and [c for c, _ in got].count("HST") == 1
    assert options("BC", ["GST"], current=["NONE"])[-1] == ("NONE", "No tax charged (self-assess PST)")


def test_an_unknown_province_offers_every_canadian_combination():
    assert [c for c, _ in options("", [])][:4] == ["HST", "GST+PST", "GST+QST", "GST"]


# --- Codes printed beside the lines, and the invoice's legend ---------------------------------------------------------


def test_the_legend_an_invoice_prints():
    legend = parse_legend("Tax codes: G = GST 5%, R = Manitoba RST 7%. Design services are not subject to RST.")
    assert legend == {"G": ("GST",), "R": ("PST",)}
    assert parse_legend("E - Exempt; Z - Zero-rated; T = taxable item") == {"E": "exempt", "Z": "zero_rated",
                                                                            "T": "TAXABLE"}  # fmt: skip
    assert parse_legend("H: HST 13%, P: PST") == {"H": ("HST",), "P": ("PST",)}
    assert parse_legend("Tax code: * = GST/HST applicable") == {"*": ("GST", "HST")}  # the one charged: read_flags
    # Not a legend: words that only look like one
    assert parse_legend("PO: 1234\nRe: your order of May 4\nUnit 9 - 45 Main St") == {}


@pytest.mark.parametrize(
    ("cell", "legend", "charged", "read"),
    [
        ("G R", "MB", ["GST", "PST"], (["GST", "PST"], "")),
        ("G", "MB", ["GST", "PST"], (["GST"], "")),
        ("GR", "MB", ["GST", "PST"], (["GST", "PST"], "")),
        ("GP", "MB", ["GST", "PST"], None),  # P is not one of the invoice's codes: a misread
        ("E", "MB", ["GST", "PST"], ([], "exempt")),  # a status letter needs no legend
        ("GP", None, ["GST", "PST"], (["GST", "PST"], "")),
        ("G, P", None, ["GST", "PST"], (["GST", "PST"], "")),
        ("H", None, ["HST"], (["HST"], "")),
        ("Q", None, ["GST", "QST"], (["QST"], "")),
        ("P", None, ["HST"], None),  # no PST charged: not sure what P means without a legend
        ("*", None, ["GST", "PST"], (["GST", "PST"], "")),  # taxable: the taxes charged
        ("T", None, ["HST"], (["HST"], "")),
        ("Z", None, ["GST"], ([], "zero_rated")),
        ("exempt", None, ["GST"], ([], "exempt")),
        ("Zero-rated", None, ["GST"], ([], "zero_rated")),
        ("HST ON", None, ["HST"], (["HST"], "")),
        ("GST/PST", None, ["GST", "PST"], (["GST", "PST"], "")),
        ("N/T", None, ["GST"], ([], "exempt")),
        ("X", None, ["GST"], None),
        ("12.50", None, ["GST"], None),
    ],
)
def test_a_printed_tax_cell(cell, legend, charged, read):
    codes = parse_legend("Tax codes: G = GST 5%, R = Manitoba RST 7%") if legend == "MB" else None
    assert read_flags(cell, codes, charged) == read


def test_a_gst_hst_legend_or_cell_is_the_federal_tax_the_invoice_charges(reference):
    """B-3835: "GST/HST" names the federal tax, whichever applies where the invoice is supplied (T-38): the GST in
    Alberta, BC or Quebec, the HST in Ontario. A made-up Alberta office supplier prints "* = GST/HST applicable",
    paper and toner starred, a gift card not, GST 5% on 300.00: the starred lines were coded HST, the gift card given
    the GST, and the Tax check said two differences on an invoice that adds up."""
    lines = [_line(1, 200.0, description="Copy paper, 10 cases"), _line(2, 100.0, description="Toner cartridge"),
             _line(3, 50.0, description="Gift card")]  # fmt: skip
    legend = parse_legend("Tax code: * = GST/HST applicable")
    gst = [_tax("GST", 0.05, 300.0)]
    got = prefill(lines, gst, ["*", "*", ""], legend).lines
    assert [tax_code_of(li) for li in got] == ["GST", "GST", "EXEMPT"]
    assert math_check(_coding(got, gst, "AB"), reference.tax)["ok"]
    hst = [_tax("HST", 0.13, 300.0, province="ON")]  # the same legend in Ontario: the HST, as always
    got = prefill(lines, hst, ["*", "*", ""], legend).lines
    assert [tax_code_of(li) for li in got] == ["HST", "HST", "EXEMPT"]
    assert math_check(_coding(got, hst, "ON"), reference.tax)["ok"]
    cells = [("GST/HST", ["GST"], ["GST"]), ("GST/HST", ["GST", "PST"], ["GST"]), ("TPS/TVH", ["GST", "QST"], ["GST"]),
             ("GST/HST", ["HST"], ["HST"]), ("TPS/TVH", ["HST"], ["HST"]),
             ("GST/HST + PST", ["GST", "PST"], ["GST", "PST"])]  # fmt: skip
    for cell, charged, read in cells:
        assert read_flags(cell, None, charged) == (read, ""), cell
    # An invoice that charges both (lines for two provinces): "GST/HST" does not say which, the amounts do. One that
    # charges neither: the HST, not charged, as before: said on the review screen (B-3877)
    assert read_flags("GST/HST", None, ["GST", "HST"]) is None
    assert read_flags("GST/HST", None, ["PST"]) == read_flags("TPS/TVH", None, ["PST"]) == (["HST"], "")
    two = [_tax("GST", 0.05, 1000.0), _tax("HST", 0.13, 500.0, province="ON")]
    got = prefill([_line(1, 1000.0), _line(2, 500.0)], two, ["GST/HST", "GST/HST"]).lines
    assert [tax_code_of(li) for li in got] == ["GST", "HST"]


@pytest.mark.parametrize("legend", [
    "Tax codes: G = GST, P = PST, E = PST exempt",
    "Tax codes: E - PST exempt; T - taxable",
    "Codes: E = GST only (PST exempt)",
    "Tax codes: E = exempt from PST, G = GST",
])  # fmt: skip
def test_a_line_printed_exempt_from_one_tax_only_carries_the_others(legend, reference):
    """B-3838: a made-up Vancouver supplier with a PST number: office chairs 400.00 and consulting services 600.00
    marked "E", its legend saying the E lines are exempt from the PST only. GST 5% on 1,000.00, PST 7% on 400.00: the
    consulting carries the GST and is exempt from the PST (GST~PST). It was coded exempt from every tax, so the Tax
    check said a GST difference on an invoice that adds up."""
    lines = [_line(1, 400.0, description="Office chairs"), _line(2, 600.0, description="Consulting services")]
    taxes = [_tax("GST", 0.05, 1000.0), _tax("PST", 0.07, 400.0, province="BC")]
    got = prefill(lines, taxes, ["", "E"], parse_legend(legend)).lines
    assert [tax_code_of(li) for li in got] == ["GST+PST", "GST~PST"]
    assert math_check(_coding(got, taxes, "BC"), reference.tax)["ok"]
    # printed, so neither an exemption inferred to confirm nor one learned; approved, it is remembered as GST~PST
    assert not line_tax.exemption_to_confirm(got[1]) and not line_tax.tax_learned(got[1])
    assert line_tax.approved_code(got[1]) == "GST~PST"
    # a line the GST is not charged on either: exempt from both, as it always read
    gst_on_chairs = [_tax("GST", 0.05, 400.0), taxes[1]]
    got = prefill(lines, gst_on_chairs, ["", "E"], parse_legend(legend)).lines
    assert [tax_code_of(li) for li in got] == ["GST+PST", "EXEMPT"]
    assert not line_tax.tax_guessed(got[1]) and not line_tax.exemption_to_confirm(got[1])
    assert math_check(_coding(got, gst_on_chairs, "BC"), reference.tax)["ok"]
    # the only tax it names is the only one charged, or it names none charged: exempt from every tax, as before
    assert read_flags("E", parse_legend(legend), ["PST"]) == ([], "exempt")
    assert read_flags("E", parse_legend(legend), ["HST"]) == ([], "exempt")
    assert read_flags("Exempt", None, ["GST", "PST"]) == ([], "exempt")


@pytest.mark.parametrize("cell", ["E", "GE"])
def test_a_one_tax_exemption_printed_by_a_vendor_out_of_the_province_still_needs_a_person(cell, reference):
    """B-3852: a made-up Ontario supplier charging BC PST: office chairs 400.00 and consulting services 600.00
    marked "E" ("E = PST exempt") or "GE", GST 5% on 1,000.00, PST 7% on 400.00. The PST a vendor out of the province
    does not charge on a line is due (B-715), so a person looks (PROVINCIAL_TAX_NOT_CHARGED), as on a line printed "G"
    or "GE" before; the printed PST exemption took that away (and from a "GE" line whose history says the PST is due).
    A line printed exempt from one tax that carries none is Exempt, as it always read."""
    legend = parse_legend("Tax codes: G = GST, P = PST, E = PST exempt")
    lines = [_line(1, 400.0, description="Office chairs"), _line(2, 600.0, description="Consulting services")]
    taxes = [_tax("GST", 0.05, 1000.0), _tax("PST", 0.07, 400.0, province="BC")]
    away = prefill(lines, taxes, ["", cell], legend, vendor_collects={"PST": False}).lines
    assert [tax_code_of(li) for li in away] == ["GST+PST", "GST"]
    coding = _coding(away, taxes, "BC").model_copy(update={"supplier_province": "ON"})
    assert math_check(coding, reference.tax)["ok"]
    assert "PROVINCIAL_TAX_NOT_CHARGED" in _codes(check_taxes(coding, reference.tax))
    # "GE" from a vendor that collects the PST, AP having approved its like line with the PST due: due, as before
    if cell == "GE":
        got = prefill(lines, taxes, ["", cell], legend, learned=["", "GST"], learned_alike=True).lines
        assert [tax_code_of(li) for li in got] == ["GST+PST", "GST"]
    # exempt from the GST only and charged no PST: Exempt, as before, not the PST due
    on_chairs = [_tax("GST", 0.05, 400.0), taxes[1]]
    for printed, said in (("GST exempt", None), ("E", "Tax codes: E = GST/HST exempt")):
        got = prefill(lines, on_chairs, ["", printed], parse_legend(said or ""), vendor_collects={"PST": False}).lines
        assert [tax_code_of(li) for li in got] == ["GST+PST", "EXEMPT"], printed
        assert not line_tax.tax_guessed(got[1]) and not line_tax.exemption_to_confirm(got[1])


def test_a_cell_printed_exempt_from_one_tax_and_zero_rated_reads_as_before(reference):
    """B-3862: a made-up Vancouver grocer: office chairs 200.00, milk 200.00 printed "E Z" (its legend: E = PST
    exempt, Z = zero-rated), paper 100.00; GST and PST on 300.00. The milk read zero-rated and the Tax check passed;
    B-3838 dropped the Z with the PST exemption: the milk became Exempt and, the amounts tied, milk and chairs said
    "check it"."""
    legend = parse_legend("Tax codes: G = GST, P = PST, E = PST exempt, Z = zero-rated")
    lines = [_line(1, 200.0, description="Office chairs"), _line(2, 200.0, description="Milk"),
             _line(3, 100.0, description="Paper")]  # fmt: skip
    taxes = [_tax("GST", 0.05, 300.0), _tax("PST", 0.07, 300.0, province="BC")]
    for cell in ("E Z", "EZ"):
        assert read_flags(cell, legend, ["GST", "PST"]) == ([], "zero_rated"), cell
        got = prefill(lines, taxes, ["", cell, ""], legend).lines
        assert [tax_code_of(li) for li in got] == ["GST+PST", "ZERO", "GST+PST"], cell
        assert not any(line_tax.tax_guessed(li) for li in got), cell
        assert math_check(_coding(got, taxes, "BC"), reference.tax)["ok"]
    assert read_flags("Z E", legend, ["GST", "PST"]) == ([], "exempt")  # the last letter, as it always read


@pytest.mark.parametrize("cell, legend, charged", [
    ("Exonéré de la TPS et de la TVQ", "", ["GST", "QST"]),
    ("X", "Codes de taxe : X = exonéré de la TPS et de la TVQ, T = taxable", ["GST", "QST"]),
    ("exempt from GST and the PST", "", ["GST", "PST"]),
    ("E", "Tax codes: E = GST & PST exempt, T = taxable", ["GST", "QST"]),  # PST, said of the QST in Quebec
])  # fmt: skip
def test_a_line_printed_exempt_from_both_taxes_is_exempt_from_both(cell, legend, charged, reference):
    """B-3862: a line printed exempt from the GST and the provincial tax ("exonéré de la TPS et de la TVQ", or naming
    the PST on a Quebec invoice) read as exempt from the GST only: the amounts tied (chairs and a course 200.00 each,
    both taxes on 300.00), the course could carry the provincial tax, and it and the chairs said "check it" on an
    invoice whose Tax check passed with the course Exempt."""
    province = "QC" if "QST" in charged else "BC"
    codes = parse_legend(legend)
    assert read_flags(cell, codes, charged) == ([], "exempt")
    lines = [_line(1, 200.0, description="Office chairs"), _line(2, 200.0, description="Training course"),
             _line(3, 100.0, description="Paper")]  # fmt: skip
    rate = 0.09975 if province == "QC" else 0.07
    taxes = [_tax("GST", 0.05, 300.0), _tax(charged[1], rate, 300.0, province=province)]
    got = prefill(lines, taxes, ["", cell, ""], codes).lines
    both = "+".join(charged)
    assert [tax_code_of(li) for li in got] == [both, "EXEMPT", both]
    assert not any(line_tax.tax_guessed(li) for li in got)
    assert math_check(_coding(got, taxes, province), reference.tax)["ok"]
    # exempt from the provincial tax alone, in French: still the GST from its amounts (B-3838)
    assert read_flags("Exonéré de la TVQ", None, ["GST", "QST"]) is None


@pytest.mark.parametrize("cells, legend, amounts, bases, codes", [
    # chairs and a course the same amount, the course printed exempt: it stays Exempt, the chairs carry both taxes
    (["", "E", ""], "Tax codes: E = PST exempt", (200.0, 200.0, 100.0), (300.0, 300.0),
     ["GST+PST", "EXEMPT", "GST+PST"]),
    (["", "GST exempt", ""], "", (200.0, 200.0, 100.0), (300.0, 300.0), ["GST+PST", "EXEMPT", "GST+PST"]),
    # a line for nothing, printed exempt
    (["", "E"], "Tax codes: E = PST exempt", (300.0, 0.0), (300.0, 300.0), ["GST+PST", "EXEMPT"]),
])  # fmt: skip
def test_an_invoice_that_adds_up_with_the_plain_reading_keeps_it(cells, legend, amounts, bases, codes, reference):
    """B-3877: a line printed exempt from one tax, read exempt from every tax as before B-3838, on an invoice whose
    taxes then add up, keeps that code, sure: after B-3838 lines of the same amount could trade their taxes, or said
    "check it"."""
    lines = [_line(k, a, description=d) for k, (a, d) in
             enumerate(zip(amounts, ("Office chairs", "Training course", "Paper"), strict=False), 1)]  # fmt: skip
    taxes = [_tax("GST", 0.05, bases[0]), _tax("PST", 0.07, bases[1], province="BC")]
    got = prefill(lines, taxes, cells, parse_legend(legend)).lines
    assert [tax_code_of(li) for li in got] == codes
    assert not any(line_tax.tax_guessed(li) for li in got)
    assert math_check(_coding(got, taxes, "BC"), reference.tax)["ok"]


@pytest.mark.parametrize("cells, legend, amounts, bases", [
    # "GST/HST" says nothing of the PST charged: a starred line may carry it as well as the one with no star
    (["", "*", "*"], "Tax code: * = GST/HST applicable", (100.0, 100.0, 100.0), (300.0, 100.0)),
    # four lines and one guess
    (["GST/HST", "", "GST/HST", "GST/HST"], "", (100.0, 200.0, 300.0, 100.0), (500.0, 200.0)),
    # the PST worked out on a line printed exempt from the GST
    (["T", "E", "T"], "Tax codes: E = GST/HST exempt, T = Taxable", (300.0, 120.0, 200.0), (500.0, 620.0)),
])  # fmt: skip
def test_a_closer_reading_that_is_not_sure_leaves_every_line_to_check(cells, legend, amounts, bases):
    """B-3877: such invoices failed the Tax check before B-3835 and B-3838, so a person looked; read closer they add
    up, with a PST exemption or a PST nothing printed says. Every line says "check it"."""
    lines = [_line(k, a, description=f"Item {k}") for k, a in enumerate(amounts, 1)]
    taxes = [_tax("GST", 0.05, bases[0]), _tax("PST", 0.07, bases[1], province="BC")]
    got = prefill(lines, taxes, cells, parse_legend(legend)).lines
    assert all(line_tax.tax_guessed(li) for li in got)


@pytest.mark.parametrize("province, cells, legend, amounts, gst_on, provincial_on", [
    # the second line printed exempt from the GST only, and no PST or QST on it either: nothing printed says why
    ("BC", ["GST/HST + PST", "GST exempt"], "", (60.0, 2800.0), 60.0, 60.0),
    ("QC", ["TPS/TVH + TVQ", "TPS exonérée"], "", (60.0, 2800.0), 60.0, 60.0),
    # two lines marked the same (exempt from the PST), one with the GST and one without
    ("BC", ["GP", "E", "E"], "Tax codes: G = GST, P = PST, E = PST exempt", (100.0, 50.0, 30.0), 150.0, 100.0),
    # the first line, with nothing printed beside it, carries no QST
    ("QC", ["", "T", "E"], "Codes de taxe : E = TVQ exonérée, T = taxable", (1700.0, 600.0, 900.0), 3200.0, 600.0),
    # the lines the GST applies to are starred: the gift card is not, and is charged it
    ("AB", ["*", "*", ""], "Tax code: * = GST/HST applicable", (200.0, 100.0, 50.0), 350.0, 0.0),
])  # fmt: skip
def test_a_closer_reading_of_a_tax_nothing_printed_explains_leaves_every_line_to_check(
        province, cells, legend, amounts, gst_on, provincial_on):  # fmt: skip
    """B-3890: a tax not charged on a line, or charged on it, that its cell does not say. These failed
    the Tax check before B-3835 and B-3838, so a person looked; read closer they passed with nobody told."""
    lines = [_line(k, a, description=f"Item {k}") for k, a in enumerate(amounts, 1)]
    taxes = [_tax("GST", 0.05, gst_on)]
    if provincial_on:
        kind, rate = ("QST", 0.09975) if province == "QC" else ("PST", 0.07)
        taxes.append(_tax(kind, rate, provincial_on, province=province))
    got = prefill(lines, taxes, cells, parse_legend(legend)).lines
    assert all(line_tax.tax_guessed(li) for li in got)


@pytest.mark.parametrize("cells, legend, amounts, gst_on, pst_on, codes", [
    (["", "E"], "Tax codes: E = PST exempt", (400.0, 600.0), 1000.0, 400.0, ["GST+PST", "GST~PST"]),
    (["*", "*", ""], "Tax code: * = GST/HST applicable", (200.0, 100.0, 50.0), 300.0, 0.0, ["GST", "GST", "EXEMPT"]),
    (["GP", "G", "E"], "Tax codes: G = GST/HST, P = PST, E = exempt", (200.0, 100.0, 50.0), 300.0, 200.0,
     ["GST+PST", "GST~PST", "EXEMPT"]),
])  # fmt: skip
def test_a_closer_reading_the_cells_explain_line_by_line_is_sure(cells, legend, amounts, gst_on, pst_on, codes):
    """The invoices B-3835 and B-3838 are for: what each line carries is what is printed, no line to check."""
    lines = [_line(k, a, description=f"Item {k}") for k, a in enumerate(amounts, 1)]
    taxes = [_tax("GST", 0.05, gst_on), *([_tax("PST", 0.07, pst_on, province="BC")] if pst_on else [])]
    got = prefill(lines, taxes, cells, parse_legend(legend)).lines
    assert [tax_code_of(li) for li in got] == codes
    assert not any(line_tax.tax_guessed(li) for li in got)


@pytest.mark.parametrize("province, cells, legend, amounts, gst, provincial", [
    ("QC", ["T", "T", "E"], "Codes de taxe : T = taxable, E = TPS exonérée", (10.10, 20.30, 15.0), 1.53, 3.03),
    ("QC", ["T", "T", "E"], "Codes de taxe : T = taxable, E = TVQ exonérée", (10.10, 20.30, 15.0), 1.53, 3.03),
    ("MB", ["T", "E", "T", "T", "E"], "Tax codes: T = taxable, E = PST exempt",
     (4118.17, 1850.0, 111.93, 80.52, 120.34), 215.54, 301.75),
    ("MB", ["Taxable", "GST exempt", "Taxable", "Taxable", "GST exempt"], "",
     (4118.17, 1850.0, 111.93, 80.52, 120.34), 215.54, 301.75),
])  # fmt: skip
def test_tax_rounded_line_by_line_adds_up_as_the_plain_reading_has_it(
        province, cells, legend, amounts, gst, provincial):  # fmt: skip
    """B-3918: a line with no tax at all marked exempt from one, the others charged tax rounded line by line (0.51 and
    1.02 on 10.10 and 20.30, where 5% of 30.40 is 1.52). The plain reading makes the tax charged, as the Tax check works
    it out; taken as wrong, the closer one put the GST on the exempt line, or left every line to check."""
    kind, rate = ("QST", 0.09975) if province == "QC" else ("PST", 0.07)
    lines = [_line(k, a, description=f"Item {k}") for k, a in enumerate(amounts, 1)]
    subtotal = round(sum(amounts), 2)  # (what each tax was charged on is not known yet: the whole subtotal)
    taxes = [_tax("GST", round(gst / subtotal, 6), subtotal, gst),
             _tax(kind, round(provincial / subtotal, 6), subtotal, provincial, province)]  # fmt: skip
    got = prefill(lines, taxes, cells, parse_legend(legend), rate_for=lambda t, _p: 0.05 if t == "GST" else rate).lines
    assert [tax_code_of(li) for li in got] == [f"GST+{kind}" if c.startswith("T") else "EXEMPT" for c in cells]
    assert not any(line_tax.tax_guessed(li) for li in got)


def test_a_rate_printed_with_one_decimal_is_not_zero_rated():
    """B-2541: the "0%" at the end of "5.0%" or "13.0%" read as zero-rated, so a legend "G = GST 5.0%" gave every
    line the code ZERO; a rate of 0% or 0.0% still is zero-rated."""
    assert parse_legend("Tax codes: G = GST 5.0%, P = PST 7.0%") == {"G": ("GST",), "P": ("PST",)}
    for cell in ("13.0%", "GST 5.0%", "TPS 5,0 %", "20.0%", "10%"):
        assert read_flags(cell, None, ["HST"]) != ([], "zero_rated"), cell
    assert parse_legend("Tax codes: G = GST 5%, Z = Zero-rated 0%") == {"G": ("GST",), "Z": "zero_rated"}
    for cell in ("0.0%", "0,0 %", "GST 0%", "0 %", "5%,0%", "GST 5%,0%"):
        assert read_flags(cell, None, ["GST"]) == ([], "zero_rated"), cell


def test_codes_at_the_end_of_a_description_with_a_legend():
    legend = parse_legend("Tax codes: G = GST 5%, P = BC PST 7%")
    assert line_tax.codes_in_description("HP 26X toner cartridges (G, P)", legend) == "G, P"
    assert line_tax.codes_in_description("Cable (5 m)", legend) == ""
    assert line_tax.codes_in_description("HP 26X toner cartridges (G, P)", {}) == ""


# --- The solver ------------------------------------------------------------------------------------------------------


def test_every_line_when_they_add_up_to_the_base():
    assert solve([100.0, 50.0], 150.0, 0.05).kind == "all"
    # within a cent a line, and the base's own rounding (half a cent of tax is 10 cents of base at 5%)
    assert solve([100.0, 50.0], 150.09, 0.05).kind == "all"
    assert solve([100.0, 50.0], 150.20, 0.05).kind != "all"


def test_one_set_of_lines_makes_the_tax_add_up():
    """Red River: RST 941.15 at 7% is charged on 13,445.00: the desk, the chairs and the delivery, not the design."""
    got = solve([9200, 3960, 1200, 285], 941.15 / 0.07, 0.07)
    assert got.kind == "unique" and got.lines == {0, 1, 3}


def test_several_sets_the_likeliest_and_its_doubtful_lines():
    # 100 + 50 or 150 alone: leaving the freight out is the likelier
    got = solve([100.0, 50.0, 150.0, 50.0], 300.0, 0.07, ["Chairs", "Desk", "Shelf", "Bottle deposit"])
    assert got.kind == "several" and got.lines == {0, 1, 2} and got.doubt == {1, 3}
    # two lines of the same amount: either could be the exempt one, both are to check
    same = solve([100.0, 100.0, 50.0], 150.0, 0.07)
    assert same.kind == "several" and same.doubt == {0, 1}


def test_no_set_of_lines_makes_it_add_up():
    got = solve([100.0, 50.0], 70.0, 0.05)
    assert got.kind == "none" and got.lines == {0, 1}


def test_a_discount_and_a_credit_line_are_lines_too():
    # 1,000 of goods less a 100 discount, and 200 of exempt freight: GST on 900
    got = solve([1000.0, -100.0, 200.0], 900.0, 0.05, ["Goods", "Discount 10%", "Freight"])
    assert got.kind == "unique" and got.lines == {0, 1}
    credit = solve([-500.0, -120.0, -80.0], -580.0, 0.05)  # a credit note: the same, in the negative
    assert credit.kind == "unique" and credit.lines == {0, 2}


def test_forty_lines_are_solved_quickly_and_more_are_not_searched():
    rng = random.Random(7)
    amounts = [round(rng.uniform(5, 900), 2) for _ in range(40)]
    base = round(sum(amounts) - amounts[5] - amounts[17], 2)
    started = time.perf_counter()
    got = solve(amounts, base, 0.07)
    assert time.perf_counter() - started < 5
    # more than a few ways among 40 lines: no pick presented as a reading, every line carries it and is to check
    assert got.kind in ("unique", "unsure") and (got.kind == "unique" or got.lines == set(range(40)))
    assert got.kind == "unique" or got.doubt == set(range(40))  # (B-706, B-714)
    many = solve([10.0] * 41 + [5.0], 410.0, 0.05)
    assert many.kind == "none" and len(many.lines) == 42


def test_the_tolerance_grows_with_the_lines_and_the_rate():
    assert money.solver_cents(1, 0.05) == 12  # 2 cents, and 10 cents of base for half a cent of GST
    assert money.solver_cents(30, 0.13) == 34  # a cent a line, and 4 cents at 13%
    # Just inside, just outside: 5 lines at 7% allow 5 + 7 = 12 cents
    amounts = [100.0, 200.0, 300.0, 400.0, 57.0]
    assert solve(amounts, 1000.12, 0.07).lines == {0, 1, 2, 3}
    assert solve(amounts, 1000.13, 0.07).kind == "none"


# --- Pre-filling the codes -------------------------------------------------------------------------------------------


def _red_river():
    lines = [_line(1, 9200, description="Sit-stand desk"), _line(2, 3960, description="Task chair"),
             _line(3, 1200, description="Design consultation"),
             _line(4, 285, description="Delivery charge")]  # fmt: skip
    taxes = [_tax("GST", 0.05, 14645), _tax("PST", 0.07, 14645, 941.15, "MB")]
    return lines, taxes


def test_prefill_reads_the_printed_codes_with_the_legend():
    lines, taxes = _red_river()
    legend = parse_legend("Tax codes: G = GST 5%, R = Manitoba RST 7%")
    got = prefill(lines, taxes, ["G R", "G R", "G", "G R"], legend)
    # the design service: RST charged on the others, "G" only on it: exempt from RST (not RST to self-assess)
    assert [tax_code_of(li) for li in got.lines] == ["GST+PST", "GST+PST", "GST~PST", "GST+PST"]
    assert got.how == ["printed"] * 4 and not got.check
    assert [li.taxes_applied for li in lines] == [[], [], [], []]  # the lines given are left as they were


def test_prefill_without_codes_finds_the_lines_that_add_up():
    lines, taxes = _red_river()
    got = prefill(lines, taxes)
    assert [tax_code_of(li) for li in got.lines] == ["GST+PST", "GST+PST", "GST~PST", "GST+PST"]
    # one set of lines, leaving out a line that does not read as untaxed: to check (B-707)
    assert got.how == ["solver"] * 4 and got.check == {2}
    one = prefill([_line(1, 100), _line(2, 50)], [_tax("HST", 0.13, 150)])
    assert one.how == ["all", "all"] and [tax_code_of(li) for li in one.lines] == ["HST", "HST"]


def test_prefill_uses_the_official_rate_where_it_is_supplied():
    """A PST line read at the wrong rate (the rate worked out from rounded amounts): the official one finds the
    base."""
    lines, taxes = _red_river()
    taxes[1] = _tax("PST", 0.0643, 14645, 941.15, "MB")
    got = prefill(lines, taxes, rate_for=lambda kind, province: 0.07 if kind == "PST" else 0.05)
    assert [tax_code_of(li) for li in got.lines] == ["GST+PST", "GST+PST", "GST~PST", "GST+PST"]


def test_prefill_marks_doubtful_lines_to_check():
    lines = [_line(1, 100), _line(2, 100), _line(3, 50)]
    got = prefill(lines, [_tax("GST", 0.05, 250), _tax("PST", 0.07, 150, 10.50, "BC")])
    assert got.check == {0, 1}
    assert all(line_tax.tax_guessed(got.lines[k]) for k in got.check) and not line_tax.tax_guessed(got.lines[2])
    assert tax_code_of(got.lines[2]) == "GST+PST"


def test_prefill_never_overwrites_a_clerks_choice():
    lines, taxes = _red_river()
    lines[3] = _line(4, 285, [], "exempt", "Delivery charge")  # the clerk marked the delivery exempt
    got = prefill(lines, taxes, ["G R", "G R", "G", "G R"], parse_legend("G = GST, R = RST"), keep=[3])
    assert tax_code_of(got.lines[3]) == "EXEMPT" and got.how[3] == "kept"
    # without codes printed: the others are worked out around it (GST then cannot add up: every other line)
    again = prefill(lines, taxes, keep=[3])
    assert tax_code_of(again.lines[3]) == "EXEMPT"


def test_prefill_lines_in_no_tax_charged_and_exempt_only_when_printed():
    lines = [_line(1, 100), _line(2, 40, description="Deposit")]
    got = prefill(lines, [_tax("GST", 0.05, 100)])
    # the vendor charges GST and not on the deposit: the deposit is exempt (not GST to collect)
    assert [tax_code_of(li) for li in got.lines] == ["GST", "EXEMPT"] and not got.check
    printed = prefill(lines, [_tax("GST", 0.05, 100)], ["G", "E"])
    assert [tax_code_of(li) for li in printed.lines] == ["GST", "EXEMPT"]
    nothing = prefill(lines, [])
    assert [tax_code_of(li) for li in nothing.lines] == ["NONE", "NONE"]


def test_prefill_some_codes_printed_the_rest_solved():
    lines = [_line(1, 1000), _line(2, 300, description="Installation"), _line(3, 200, description="Freight")]
    taxes = [_tax("GST", 0.05, 1500), _tax("PST", 0.07, 1000, 70.00, "BC")]
    got = prefill(lines, taxes, ["GP", "", ""])
    assert [tax_code_of(li) for li in got.lines] == ["GST+PST", "GST~PST", "GST~PST"]


def test_prefill_a_foreign_tax():
    lines = [_line(1, 735), _line(2, 3600)]
    got = prefill(lines, [_tax("OTHER", 0.1035, 4335)])
    assert [tax_code_of(li) for li in got.lines] == ["OTHER", "OTHER"]


# --- The checks -------------------------------------------------------------------------------------------------------


def test_a_base_that_does_not_add_up_names_the_line_that_is_the_difference(reference):
    lines = [_line(1, 9200, ["GST", "PST"]), _line(2, 3960, ["GST", "PST"]), _line(3, 1200, ["GST"]),
             _line(4, 285, ["GST", "PST"], description="Delivery charge")]  # fmt: skip
    coding = _coding(lines, [_tax("GST", 0.05, 14645), _tax("PST", 0.07, 13160, 921.20, "MB")], "MB")
    found = [f for f in check_taxes(coding, reference.tax) if f.code == "TAX_BASE_MISMATCH"]
    assert len(found) == 1 and "line 4 (Delivery charge, 285.00) may be exempt from RST" in found[0].message
    # a line left out (RST due, not exempt) whose amount is the difference: it may carry the tax too
    lines[2] = _line(3, 1200, ["GST"], description="Design").model_copy(update={"tax_exempt": []})
    coding = _coding(lines, [_tax("GST", 0.05, 14645), _tax("PST", 0.07, 14645, 1025.15, "MB")], "MB")
    found = [f for f in check_taxes(coding, reference.tax) if f.code == "TAX_BASE_MISMATCH"]
    assert "line 3 (Design, 1,200.00) may carry RST too" in found[0].message
    # the same line marked exempt from RST: the RST charged needs it (EXEMPT_LINE_TAXED), said once
    lines[2] = lines[2].model_copy(update={"tax_exempt": ["PST"]})
    coding = _coding(lines, [_tax("GST", 0.05, 14645), _tax("PST", 0.07, 14645, 1025.15, "MB")], "MB")
    found = check_taxes(coding, reference.tax)
    assert [f.line_number for f in found if f.code == "EXEMPT_LINE_TAXED"] == [3]
    assert "TAX_BASE_MISMATCH" not in _codes(found)


def test_a_tax_on_no_line(reference):
    coding = _coding([_line(1, 100, ["GST"])], [_tax("GST", 0.05, 100), _tax("PST", 0.07, 100, 7.0, "BC")])
    found = check_taxes(coding, reference.tax)
    assert any(f.code == "TAX_NOT_ALLOCATED" and "PST is charged" in f.message for f in found)


def test_lines_marked_with_a_tax_not_charged(reference):
    lines = [_line(1, 100, ["GST"]), _line(2, 50, ["GST", "PST"]), _line(3, 50, ["GST", "PST"])]
    coding = _coding(lines, [_tax("GST", 0.05, 200)])
    found = [f for f in check_taxes(coding, reference.tax) if f.code == "LINE_TAX_NOT_CHARGED"]
    # once, the lines listed (an invoice of before printing "PST 0.00" is one finding, not one a line: B-708)
    assert len(found) == 1 and found[0].message.startswith("lines 2, 3 marked PST, but no PST is charged")
    # the advice keeps the PST in the self-assessment: "not charged (self-assess)", never "exempt" for taxable lines
    assert (
        "choose “GST only · PST not charged (self-assess)” and self-assess it (BC PSTA s.37 and s.49"
        in found[0].message
    )
    assert "if they are exempt, choose “GST only · PST exempt”" in found[0].message
    # said once: the province's own "no PST charged" is not said again
    assert "PROVINCIAL_TAX_NOT_CHARGED" not in _codes(check_taxes(coding, reference.tax))
    unmarked = _coding([_line(1, 200, ["GST"])], [_tax("GST", 0.05, 200)])
    assert "PROVINCIAL_TAX_NOT_CHARGED" in _codes(check_taxes(unmarked, reference.tax))


def test_an_exempt_line_the_tax_adds_up_with(reference):
    lines = [_line(1, 1000, ["GST"]), _line(2, 200, [], "exempt", "Freight")]
    coding = _coding(lines, [_tax("GST", 0.05, 1200)], "AB")
    found = check_taxes(coding, reference.tax)
    taxed = [f for f in found if f.code == "EXEMPT_LINE_TAXED"]
    assert len(taxed) == 1 and taxed[0].line_number == 2 and "TAX_BASE_MISMATCH" not in _codes(found)


def test_every_line_exempt_no_tax_charged_says_so(reference):
    coding = _coding([_line(1, 100, [], "exempt"), _line(2, 50, [], "zero_rated")], [], "BC")
    found = [f for f in check_taxes(coding, reference.tax) if f.code == "NO_TAX_CHARGED"]
    assert len(found) == 1 and "every line is marked exempt, zero-rated or out of scope" in found[0].message


def test_prices_that_include_the_tax_are_said(reference):
    coding = _coding([_line(1, 105.0, ["GST"])], [_tax("GST", 0.05, 100)], "AB")
    coding.subtotal = 100.0
    coding.grand_total = 105.0
    report = validate_coding(coding, reference)
    found = [i for i in report.issues if i.code == "SUBTOTAL_MISMATCH"]
    assert found and "seem to include the tax" in found[0].message


def test_the_findings_have_help_and_the_vendor_is_asked_only_about_a_taxed_exempt_line():
    from ap_coder.coding.vendor_mail import ASKABLE
    from ap_coder.ops.help import CHECKS

    assert {"LINE_TAX_NOT_CHARGED", "EXEMPT_LINE_TAXED"} <= set(CHECKS)
    assert "EXEMPT_LINE_TAXED" in ASKABLE and "LINE_TAX_NOT_CHARGED" not in ASKABLE


# --- The Tax check ---------------------------------------------------------------------------------------------------


def test_the_tax_check_at_the_official_rate_with_the_lines_to_look_at(reference):
    from ap_coder.coding.taxmath import math_check

    lines, _ = _red_river()
    lines = [li.model_copy(update={"taxes_applied": ["GST", "PST"]}) for li in lines]
    coding = _coding(lines, [_tax("GST", 0.05, 14645), _tax("PST", 0.07, 13445, 941.15, "MB")], "MB")
    m = math_check(coding, reference.tax)
    rst = next(r for r in m["rows"] if r.get("tax_type") == "PST")
    assert rst["what"] == "RST" and not rst["ok"] and rst["expected"] == "1,025.15" and rst["diff"] == "-84.00"
    assert rst["named"] == "Line 3 (Design consultation, 1,200.00)" and list(m["marks"]) == [3]
    gst = next(r for r in m["rows"] if r.get("tax_type") == "GST")
    assert gst["ok"] and gst["which"] == "every line" and gst["rate"] == "5%"


def test_the_tax_check_rate_is_the_one_in_force_on_the_invoice_date(reference):
    """Nova Scotia: HST 15% before April 1, 2025, 14% from it: an invoice of March 2025 charged 15% adds up."""
    from ap_coder.coding.taxmath import math_check

    coding = _coding([_line(1, 1000, ["HST"])], [_tax("HST", 0.15, 1000, province="NS")], "NS", date="2025-03-15")
    assert math_check(coding, reference.tax)["ok"]
    later = _coding([_line(1, 1000, ["HST"])], [_tax("HST", 0.15, 1000, province="NS")], "NS", date="2025-06-15")
    # the Tax check works the rate printed (B-705); the rate check says it is not the official one
    row = next(r for r in math_check(later, reference.tax)["rows"] if r.get("tax_type") == "HST")
    assert row["ok"] and row["rate"] == "15%"
    assert "TAX_RATE_NONSTANDARD" in _codes(check_taxes(later, reference.tax))


def test_the_tax_check_qst_is_on_the_price_before_gst(reference):
    from ap_coder.coding.taxmath import math_check

    coding = _coding([_line(1, 1000, ["GST", "QST"])], [_tax("GST", 0.05, 1000), _tax("QST", 0.09975, 1000, 99.75,
                                                                                       "QC")], "QC")  # fmt: skip
    assert math_check(coding, reference.tax)["ok"]


# --- Posting, self-assessment and exports ---------------------------------------------------------------------------


def test_pst_expensed_onto_the_lines_that_carry_it_never_an_exempt_one(reference):
    lines = [_line(1, 1000, ["GST", "PST"]), _line(2, 200, ["GST"], description="Design"), _line(3, 100, [], "exempt")]
    coding = _coding(lines, [_tax("GST", 0.05, 1200), _tax("PST", 0.07, 1000, 70.0, "BC")])
    dist = {e["line_number"]: e["non_recoverable_tax"] for e in build_gl_distribution(coding, reference.tax)
            if e["kind"] == "expense"}  # fmt: skip
    assert dist == {1: 70.0, 2: 0.0, 3: 0.0}
    # a PST charged on no line marked with it: spread over the lines that do not say they carry no tax
    unmarked = _coding([_line(1, 1000, ["GST"]), _line(2, 100, [], "exempt")],
                       [_tax("GST", 0.05, 1000), _tax("PST", 0.07, 1000, 70.0, "BC")])  # fmt: skip
    dist = {e["line_number"]: e["non_recoverable_tax"] for e in build_gl_distribution(unmarked, reference.tax)
            if e["kind"] == "expense"}  # fmt: skip
    assert dist == {1: 70.0, 2: 0.0}


def test_the_self_assessed_base_is_the_lines_marked_taxable_but_not_charged():
    from ap_coder.coding.taxreturn import self_assessed_base

    doc = {"subtotal": 1300.0, "tax_lines": [{"tax_type": "GST", "tax_amount": 65.0}]}
    # line by line: marked PST on an invoice charging none, and a line PST is due on (neither charged nor exempt)
    marked = [{"amount": 1000, "taxes_applied": ["GST", "PST"]}, {"amount": 300, "taxes_applied": ["GST"]}]
    assert self_assessed_base(doc, marked, "PST") == 1300.0
    exempt = [{"amount": 1000, "taxes_applied": ["GST"], "tax_exempt": []},
              {"amount": 300, "taxes_applied": ["GST"], "tax_exempt": ["PST"]}]  # fmt: skip
    assert self_assessed_base(doc, exempt, "PST") == 1000.0
    stated = [{"amount": 1000, "taxes_applied": ["GST"]}, {"amount": 300, "taxes_applied": [], "tax_status": "exempt"}]
    assert self_assessed_base(doc, stated, "PST") == 1000.0
    assert self_assessed_base(doc, [], "PST") == 1300.0
    # PST charged on the other lines and missed on one (marked due): that one line is owed (B-709)
    charged = {"subtotal": 1300.0, "tax_lines": [{"tax_type": "PST", "tax_amount": 70.0}]}
    missed = [{"amount": 1000, "taxes_applied": ["GST", "PST"], "tax_exempt": []},
              {"amount": 300, "taxes_applied": ["GST"], "tax_exempt": []}]  # fmt: skip
    assert self_assessed_base(charged, missed, "PST") == 300.0


def test_the_exports_have_a_tax_code_column():
    from ap_coder.erp import export_layout, exports

    final = json.loads((SAMPLES / "ground_truth" / "redriver_MB_GST_RST_RRO-55821.json").read_text("utf-8"))
    final["line_items"][3]["taxes_applied"], final["line_items"][3]["tax_status"] = [], "exempt"
    rows = exports.line_rows([{"id": 1, "final_output": final}])
    assert [r["tax_code"] for r in rows if r["kind"] == "Expense"] == [
        "GST + RST", "GST + RST", "GST only · RST exempt", "Exempt from both"
    ]  # fmt: skip
    assert all(r["tax_code"] == "" for r in rows if r["kind"] != "Expense")
    assert ("tax_code", "Tax code") in exports.LINE_COLUMNS and "tax_code" in export_layout.FIELDS
    csv_text = exports.build_csv([{"id": 1, "final_output": final}]).decode("utf-8-sig")
    assert "Tax code" in csv_text.splitlines()[0] and ",Exempt from both," in csv_text


# --- The chat model's lines, the audit trail --------------------------------------------------------------------------


def test_the_chat_models_lines_without_taxes_are_worked_out_and_its_own_kept():
    from ap_coder.ai.pipeline import _model_line_taxes

    lines = [_line(1, 9200, description="Desk"), _line(2, 3960, description="Chair"),
             _line(3, 1200, description="Design"), _line(4, 285, description="Delivery")]  # fmt: skip
    coding = _coding(lines, [_tax("GST", 0.05, 14645), _tax("PST", 0.07, 13445, 941.15, "MB")], "MB")
    coding.pst_registration_number = "160482-7"  # a vendor that collects the RST (B-715)
    _model_line_taxes(coding, "")
    assert [tax_code_of(li) for li in coding.line_items] == ["GST+PST", "GST+PST", "GST~PST", "GST+PST"]
    said = _coding([_line(1, 100, ["GST"]), _line(2, 50)], [_tax("GST", 0.05, 100)], "AB")
    _model_line_taxes(said, "")
    # the model said something: kept, the line it left out read as the vendor meant it (exempt)
    assert [tax_code_of(li) for li in said.line_items] == ["GST", "EXEMPT"]


def test_the_audit_trail_says_a_lines_tax_code_changed():
    from ap_coder.core.audit import diff_coding

    ai = {"line_items": [{"line_number": 1, "amount": 100, "taxes_applied": ["GST", "PST"]}]}
    final = {"line_items": [{"line_number": 1, "amount": 100, "taxes_applied": [], "tax_status": "exempt"}]}
    change = next(c for c in diff_coding(ai, final) if c["what"] == "line 1 tax code")
    assert (change["before"], change["after"]) == ("GST + PST", "Exempt")


def test_a_taxable_that_followed_the_lines_names_the_line_instead_of_an_arithmetic_error(reference):
    """The review screen moves a tax line's taxable with the lines marked (B-610), never its amount (B-700): a line
    marked wrongly then shows as taxable × rate ≠ tax. When one line's amount is the difference, that is a warning
    naming the line, not an error in the vendor's arithmetic."""
    lines = [_line(1, 9200, ["GST", "PST"]), _line(2, 3960, ["GST", "PST"]),
             _line(3, 1200, ["GST", "PST"], description="Design"), _line(4, 285, ["GST", "PST"])]  # fmt: skip
    coding = _coding(lines, [_tax("GST", 0.05, 14645), _tax("PST", 0.07, 14645, 941.15, "MB")], "MB")
    found = [f for f in check_taxes(coding, reference.tax) if f.code == "TAX_CALC_MISMATCH"]
    assert len(found) == 1 and found[0].severity == "warning"
    assert "line 3 (Design, 1,200.00) may be exempt from RST" in found[0].message
    wrong = _coding(lines, [_tax("GST", 0.05, 14645), _tax("PST", 0.07, 14645, 900.00, "MB")], "MB")
    assert [f.severity for f in check_taxes(wrong, reference.tax) if f.code == "TAX_CALC_MISMATCH"] == ["error"]


# --- What each tax was charged on, once the lines' codes are settled (B-2225) -----------------------------------------


def _rates_in(province: str):
    official = {"GST": 0.05, ("HST", "ON"): 0.13, ("PST", "BC"): 0.07}
    return lambda tax_type, where: official.get(tax_type) or official.get((tax_type, where or province))


def test_a_tax_charged_on_some_lines_is_charged_on_those_lines_at_the_rate_in_force(reference):
    """B-2225: a reading gives a tax's amount, not what it was charged on. With one line exempt the GST stayed
    "4.286% of the subtotal": TAX_RATE_NONSTANDARD and EXEMPT_LINE_TAXED on an invoice that is right. Once the
    lines' codes are settled, the tax is 5% of the lines that carry it."""
    lines = [_line(1, 1200.0), _line(2, 300.0), _line(3, 250.0, description="Government filing fee (exempt)")]
    read = [_tax("GST", 0.04286, 1750.0, 75.0)]
    coded = prefill(lines, read, rate_for=_rates_in("AB")).lines
    assert [tax_code_of(li) for li in coded] == ["GST", "GST", "EXEMPT"]
    before = _codes(check_taxes(_coding(coded, read, "AB"), reference.tax))
    assert {"TAX_RATE_NONSTANDARD", "EXEMPT_LINE_TAXED"} <= before  # what a person was told
    (gst,) = line_tax.settled_tax_lines(coded, read, _rates_in("AB"))
    assert (gst.rate, gst.taxable_amount, gst.tax_amount) == (0.05, 1500.0, 75.0)
    after = _codes(check_taxes(_coding(coded, [gst], "AB"), reference.tax))
    assert not {"TAX_RATE_NONSTANDARD", "EXEMPT_LINE_TAXED", "TAX_BASE_MISMATCH", "TAX_CALC_MISMATCH"} & after
    # dicts as well as the schema's objects, and the lines marked on the page as those worked out
    marked = [{"amount": 100.0, "taxes_applied": ["GST", "PST"]}, {"amount": 50.0, "taxes_applied": ["GST"]}]
    taxes = [{"tax_type": "GST", "province": "", "rate": 0.05, "taxable_amount": 150.0, "tax_amount": 7.5},
             {"tax_type": "PST", "province": "BC", "rate": 0.04667, "taxable_amount": 150.0,
              "tax_amount": 7.0}]  # fmt: skip
    gst, pst = line_tax.settled_tax_lines(marked, taxes, _rates_in("BC"))
    assert gst == taxes[0] and (pst["rate"], pst["taxable_amount"]) == (0.07, 100.0)


def test_a_tax_at_a_wrong_rate_is_still_said_once_the_lines_codes_are_settled(reference):
    """Not loosened: a tax no set of lines makes at the rate in force keeps the rate the amounts show, and the
    finding. So does one whose marked lines do not make it (the vendor's flags and its tax disagree)."""
    lines = [_line(1, 1200.0), _line(2, 300.0), _line(3, 250.0)]
    read = [_tax("GST", 0.04, 1750.0, 70.0)]  # 4% on everything
    coded = prefill(lines, read, rate_for=_rates_in("AB")).lines
    assert line_tax.settled_tax_lines(coded, read, _rates_in("AB")) == read
    found = {f.code: f.message for f in check_taxes(_coding(coded, read, "AB"), reference.tax)}
    assert found["TAX_RATE_NONSTANDARD"] == "GST rate 4% differs from the official 5% on 2026-08-21"
    marked = [_line(1, 100.0, ["GST"]), _line(2, 200.0, status="exempt")]
    whole = [_tax("GST", 0.05, 300.0, 15.0)]  # the GST is on both lines, whatever the line says
    assert line_tax.settled_tax_lines(marked, whole, _rates_in("AB")) == whole
    assert "EXEMPT_LINE_TAXED" in _codes(check_taxes(_coding(marked, whole, "AB"), reference.tax))


def test_gst_lines_beside_hst_lines_are_not_exempt_from_the_other(reference):
    """B-2226: lines for two provinces. A line that carries the GST is not "HST exempt", nor an HST line "GST
    exempt"; and the tax check says the two provinces once, in place of what the one place of supply would make of
    each tax line."""
    lines = [_line(1, 1000.0), _line(2, 200.0), _line(3, 500.0)]
    read = [_tax("GST", 0.03529, 1700.0, 60.0), _tax("HST", 0.13, 500.0, 65.0, "ON")]
    coded = prefill(lines, read, rate_for=_rates_in("AB")).lines
    assert [tax_code_of(li) for li in coded] == ["GST", "GST", "HST"]
    taxes = line_tax.settled_tax_lines(coded, read, _rates_in("AB"))
    assert [(t.rate, t.taxable_amount) for t in taxes] == [(0.05, 1200.0), (0.13, 500.0)]
    found = [f for f in check_taxes(_coding(coded, taxes, "AB"), reference.tax) if f.code.startswith(("TAX_", "ITC_"))]
    assert [(f.code, f.severity, f.message) for f in found] == [(
        "TAX_TWO_PROVINCES", "warning",
        "this invoice has lines for two provinces: GST 5% on lines 1, 2 (1,200.00) and Ontario HST 13% on line 3 "
        "(500.00). Check that each line's tax code is the tax of where it was supplied",
    )]  # fmt: skip
    # Not two provinces: HST on every line of a supply in Alberta (what it always said), GST and HST on one line,
    # an HST that is no province's rate.
    everywhere = _coding([_line(1, 1000.0, ["HST"])], [_tax("HST", 0.13, 1000.0, province="ON")], "AB")
    assert {"TAX_PROVINCE_DIFFERS", "ITC_AT_RISK"} <= _codes(check_taxes(everywhere, reference.tax))
    both = [_line(1, 1000.0, ["GST", "HST"]), _line(2, 500.0, ["HST"])]
    stacked = _coding(both, [_tax("GST", 0.05, 1000.0), _tax("HST", 0.13, 1500.0, province="ON")], "AB")
    assert "TAX_TWO_PROVINCES" not in _codes(check_taxes(stacked, reference.tax))
    odd = [_line(1, 1000.0, ["GST"]), _line(2, 500.0, ["HST"])]
    wrong = _coding(odd, [_tax("GST", 0.05, 1000.0), _tax("HST", 0.12, 500.0, province="ON")], "AB")
    assert "TAX_TWO_PROVINCES" not in (said := _codes(check_taxes(wrong, reference.tax)))
    assert {"TAX_RATE_NONSTANDARD", "ITC_AT_RISK"} <= said
