"""JD Edwards fixes of the fourth bug sweep: gross mode held back when E1 would work the tax out wrong (B-921), the
self-assessed code B only when every line owes the PST (B-922), VLATXA summed per tax type (B-923), a guessed due date
not sent (B-924)."""

from ap_coder.core.store._base import _due
from ap_coder.erp import jde, jde_formats, jde_review, jde_settings, jde_voucher, jde_zfiles
from tests.erp.test_jde_gl_mode import coded, doc, line, tl

GROSS, TAX = (
    jde_settings.JdeSettings(amount_mode=jde_settings.AMOUNT_GROSS),
    jde_settings.JdeSettings(amount_mode=jde_settings.AMOUNT_TAX),
)


def held(inv, settings):
    return jde.validate([inv], settings, lambda f: "10023").get(1, [])


def codes(inv, settings):
    return {f[1] for f in jde_review.voucher_findings(inv["final_output"], settings, "10023")}


# --- B-921: gross mode -----------------------------------------------------------------------------------------


def test_gross_mode_holds_back_an_exempt_line_e1_would_tax():
    inv = coded(doc([line(1, 100.0, taxes=["HST"]), line(2, 50.0, exempt=["HST"], status="exempt")],
                    [tl("HST", "ON", 0.13, 100.0, 13.0)]))  # fmt: skip
    assert held(inv, GROSS) and "JDE_GROSS_TAX" in codes(inv, GROSS)
    assert not held(inv, TAX)  # the tax amounts are sent: fine


def test_gross_mode_holds_back_tax_charged_at_another_rate_than_the_area():
    inv = coded(doc([line(1, 100.0, taxes=["GST"])], [tl("GST", "", 0.05, 100.0, 5.0)]))  # GST only in Ontario
    problems = held(inv, GROSS)
    assert problems and "13" in problems[0] and "5.00" in problems[0]


def test_gross_mode_with_the_tax_areas_loaded_holds_a_tax_that_is_not_the_loaded_areas_rate():
    """B-3652: with the gross amount only JD Edwards works the tax out of the gross at the tax area's rates in force
    on the Service/Tax date (J-08, J-63). An Ontario invoice charged the HST at 13%, Ontario on a GST-only area JD
    Edwards' tax areas as loaded hold at 5%, went ready: the rate was taken from the law for the province, not from
    the area. It is held, on the batch files and the keying sheet alike; BC's GST and PST on its own area at 5% + 7%
    still go.

    440.00 + 260.00 = 700.00: the HST 91.00, the gross 791.00, of which 5% is 37.67; BC's GST 35.00 and PST 49.00."""
    from ap_coder.erp import jde_keying
    from tests.erp.test_jde_tax_areas import f4008

    js = jde_settings.JdeSettings(amount_mode=jde_settings.AMOUNT_GROSS)
    js.tax_map.update(ON=jde_settings.TaxArea("ZGST", "V"), BC=jde_settings.TaxArea("ZBCGP", "C"))
    js.tax_areas = f4008(("ZGST", "2008-01-01", "", [5], 0), ("ZBCGP", "2013-04-01", "", [5, 7], 0))
    lines = lambda *t: [line(1, 440.0, taxes=t), line(2, 260.0, taxes=t)]  # noqa: E731
    on = coded(doc(lines("HST"), [tl("HST", "ON", 0.13, 700.0, 91.0)]))
    why = ("with the gross amount only, JD Edwards works out 5% tax for ZGST (37.67), but the invoice charges 91.00. "
           "Check the tax, or ask the pilot tester to code the tax to G/L accounts or send tax amounts (Settings → JD "
           "Edwards E1, Amounts)")  # fmt: skip
    assert held(on, js) == [why]
    ready, not_ready = jde_keying.vouchers([on], js, lambda f: "10023")
    assert ready == [] and not_ready[0].why == [why]
    bc = coded(doc(lines("GST", "PST"), [tl("GST", "", 0.05, 700.0, 35.0), tl("PST", "BC", 0.07, 700.0, 49.0)],
                   prov="BC"))  # fmt: skip
    assert held(bc, js) == []
    js.tax_areas = {}  # not loaded: the province's rates by law, as before
    assert held(on, js) == []


def test_gross_mode_with_the_tax_areas_loaded_leaves_the_areas_pst_out_of_the_gross_under_code_b():
    """B-3652: under code B JD Edwards accrues the tax area's PST on top of the gross, it is not in it (J-33), so
    with JD Edwards' tax areas loaded the check works the tax out of the gross at the area's other rates. A BC invoice
    charging the GST alone, BC on code B on its own area loaded at 5% + 7%, goes ready, on the keying sheet and the
    batch files alike; at the area's 12% it would be held for 90.00 of tax.

    645.00 + 155.00 = 800.00: the GST 40.00, gross 840.00, of which 5% is 40.00 and 12% is 90.00; BC's PST 56.00."""
    from ap_coder.erp import jde_keying
    from tests.erp.test_jde_tax_areas import f4008

    js = jde_settings.JdeSettings(amount_mode=jde_settings.AMOUNT_GROSS)
    js.tax_map["BC"] = jde_settings.TaxArea("ZBCGP", "B")
    js.tax_areas = f4008(("ZBCGP", "2013-04-01", "", [5, 7], 0))
    bc = coded(doc([line(1, 645.0, taxes=["GST"]), line(2, 155.0, taxes=["GST"])], [tl("GST", "", 0.05, 800.0, 40.0)],
                   prov="BC"))  # fmt: skip
    assert held(bc, js) == []
    ready, not_ready = jde_keying.vouchers([bc], js, lambda f: "10023")
    assert [(v.tax_code, v.tax_area, v.tax, v.gross) for v in ready] == [("B", "ZBCGP", 96.0, 840.0)]
    assert not_ready == []
    (header,), _, _ = jde_zfiles.voucher_rows(bc, "10023", js)
    assert (header["VLEXR1"], header["VLTXA1"], header["VLAG"]) == ("B", "ZBCGP", 84000)


def test_gross_mode_still_sends_what_e1_works_out_the_same():
    cases = [
        doc([line(1, 1000.0, taxes=["HST"])], [tl("HST", "ON", 0.13, 1000.0, 130.0)]),
        doc([line(1, 999.99, taxes=["HST"]), line(2, 0.01, taxes=["HST"])], [tl("HST", "ON", 0.13, 1000.0, 130.0)]),
        doc([line(1, 1000.0, taxes=["GST", "PST"])], [tl("GST", "", 0.05, 1000.0, 50.0),
                                                      tl("PST", "BC", 0.07, 1000.0, 70.0)], prov="BC"),
        doc([line(1, 1000.0, taxes=["GST"])], [tl("GST", "", 0.05, 1000.0, 50.0)], prov="BC"),  # code B: GST only
        doc([line(1, 1000.0, taxes=["GST", "QST"])], [tl("GST", "", 0.05, 1000.0, 50.0),
                                                      tl("QST", "QC", 0.09975, 1000.0, 99.75)], prov="QC",
            qst_registration_number="1234567890TQ0001"),
        doc([line(1, -100.0, taxes=["HST"])], [tl("HST", "ON", 0.13, -100.0, -13.0)]),
        doc([line(1, 100.0, status="exempt")], []),  # nothing charged: code E
    ]  # fmt: skip
    for d in cases:
        assert held(coded(d), GROSS) == [], d["line_items"]


# --- B-922: code B -------------------------------------------------------------------------------------------


def test_code_b_only_when_every_line_owes_the_pst():
    due = coded(doc([line(1, 1000.0, taxes=["GST"])], [tl("GST", "", 0.05, 1000.0, 50.0)], prov="BC"))
    assert jde_zfiles.voucher_rows(due, "10023", TAX)[0][0]["VLEXR1"] == "B" and jde_voucher.accrues_use_tax(
        due["final_output"], TAX
    )

    exempt = coded(doc([line(1, 1000.0, taxes=["GST"], exempt=["PST"])], [tl("GST", "", 0.05, 1000.0, 50.0)],
                       prov="BC"))  # fmt: skip
    (header,), dist, _ = jde_zfiles.voucher_rows(
        exempt, "10023", jde_settings.JdeSettings(amount_mode=jde_settings.AMOUNT_TAX, default_bu="HQ")
    )
    assert header["VLEXR1"] == "E" and not jde_voucher.accrues_use_tax(exempt["final_output"], TAX)
    assert sum(r["VNAA"] for r in dist) == 105000  # no tax for E1 to post: the GST is on its own G/L line
    assert held(exempt, jde_settings.JdeSettings(amount_mode=jde_settings.AMOUNT_TAX, default_bu="HQ")) == []

    mixed = coded(doc([line(1, 300.0, taxes=["GST"]), line(2, 700.0, taxes=["GST"], exempt=["PST"])],
                      [tl("GST", "", 0.05, 1000.0, 50.0)], prov="BC"))  # fmt: skip
    problems = held(mixed, TAX)
    assert problems and "PST" in problems[0] and "JDE_TAX_AREA" in codes(mixed, TAX)


# --- B-923: VLATXA ---------------------------------------------------------------------------------------------


def test_taxable_amount_is_the_sum_of_a_tax_printed_twice():
    inv = coded(doc([line(1, 1000.0, taxes=["HST"]), line(2, 200.0, taxes=["HST"], desc="Freight")],
                    [tl("HST", "ON", 0.13, 1000.0, 130.0), tl("HST", "ON", 0.13, 200.0, 26.0)]))  # fmt: skip
    (header,), _, _ = jde_zfiles.voucher_rows(inv, "10023", TAX)
    assert (header["VLATXA"], header["VLATXN"], header["VLSTAM"]) == (120000, 0, 15600)


def test_one_pay_item_a_line_splits_the_taxable_amount_of_the_tax_printed_twice():
    """B-2488: with a pay item for each G/L line, the taxable amount was split over the lines of the tax whose one
    tax line had the largest taxable amount, while VLATXA adds each tax's lines (B-923): the BC PST (goods only)
    printed before the GST (goods, then freight) gave the goods 150.00 taxable on 100.00 (VLATXN -50.00) and the
    freight none, its 3.00 GST on no taxable amount. The tax whose lines add up to the most is split."""
    settings = jde_settings.JdeSettings(amount_mode=jde_settings.AMOUNT_TAX, default_bu="CORP",
                                        line_numbering=jde_settings.MATCH_HEADER)  # fmt: skip
    settings.tax_map["BC"] = jde_settings.TaxArea("BCGSTPST", "C")
    lines = [line(1, 100.0, "6010", ["GST", "PST"]), line(2, 20.0, "6020", ["GST", "PST"]),
             line(3, 60.0, "6030", ["GST"], desc="Freight")]  # fmt: skip
    gst = [tl("GST", "", 0.05, 120.0, 6.0), tl("GST", "", 0.05, 60.0, 3.0)]
    pst = [tl("PST", "BC", 0.07, 120.0, 8.4)]
    for taxes in (pst + gst, gst + pst):
        headers, _, _ = jde_zfiles.voucher_rows(coded(doc(lines, taxes, prov="BC")), "10023", settings)
        assert [(h["VLATXA"], h["VLATXN"]) for h in headers] == [(10000, 0), (2000, 0), (6000, 0)], taxes[0]
        assert [h["VLSTAM"] for h in headers] == [1200, 240, 300]


# --- B-924: VLDDJ ------------------------------------------------------------------------------------------------


def test_a_due_date_only_guessed_is_not_sent():
    d = doc([line(1, 1000.0, taxes=["HST"])], [tl("HST", "ON", 0.13, 1000.0, 130.0)], payment_terms="")
    inv = coded(d)
    inv["due_date"] = _due(inv["final_output"])  # the store's 30 days by default
    (header,), _, _ = jde_zfiles.voucher_rows(inv, "10023", TAX)
    assert inv["due_date"] and header["VLDDJ"] == ""
    due_row = next(
        r for r in jde_review.voucher_view(inv["final_output"], TAX, "10023")["rows"] if r["column"] == "VLDDJ"
    )
    assert due_row["value"].startswith("Not sent")

    net30 = coded({**d, "payment_terms": "Net 30"})
    net30["due_date"] = _due(net30["final_output"])
    assert jde_zfiles.voucher_rows(net30, "10023", TAX)[0][0]["VLDDJ"] == jde_formats.julian("2026-05-31")
    printed = coded({**d, "due_date": "2026-06-15"})
    assert jde_zfiles.voucher_rows(printed, "10023", TAX)[0][0]["VLDDJ"] == jde_formats.julian("2026-06-15")
    credit = coded(doc([line(1, -100.0, taxes=["HST"])], [tl("HST", "ON", 0.13, -100.0, -13.0)]))
    # the invoice date
    assert jde_zfiles.voucher_rows(credit, "10023", TAX)[0][0]["VLDDJ"] == jde_formats.julian("2026-05-01")
