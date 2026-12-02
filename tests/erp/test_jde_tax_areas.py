"""The tax area must fit the tax on the pay item (``erp/jde_tax_areas.py``, ``jde_voucher``): each case over both
outputs (the keying sheet, ``jde_keying.vouchers``, and the batch files, ``jde_zfiles.voucher_rows``) to the cent.
Every company, supplier and tax area here is made up; the rates are the law's (T-01, T-05, T-07, T-08, T-14). How E1
holds an area's taxes: J-04, J-05, J-39."""

import re
from types import SimpleNamespace

import pytest

from ap_coder.erp import jde, jde_keying, jde_prototype, jde_settings, jde_voucher, jde_zfiles
from tests.erp.test_jde_gl_mode import coded, doc, line, tl

SUPPLIER = "10023"


def company(**kw):
    """Tax amounts on the pay item, company 00001, a made-up tax map."""
    given = {"amount_mode": jde_settings.AMOUNT_TAX, "company": "00001", "default_bu": "HQ", **kw}
    js = jde_settings.JdeSettings(**given)
    area = jde_settings.TaxArea
    js.tax_map.update(AB=area("ZGST", "V"), ON=area("ZONH", "V"), NB=area("ZNBH", "V"), NS=area("ZNSH", "V"),
                      BC=area("ZBCGP", "C"), QC=area("ZQCGQ", "V"))  # fmt: skip
    return js


def prototype(**kw):
    """The prototype: code V everywhere, one GST-only area (ZGST) shared by AB, BC, SK, MB, QC and the territories."""
    js = jde_prototype.prototype_settings(jde_settings.JdeSettings(company="00001", default_bu="HQ", **kw))
    for province, row in js.tax_map.items():
        if row.tax_area == jde_prototype.PROTOTYPE_GST_AREA:
            js.tax_map[province] = jde_settings.TaxArea("ZGST", "V")
    return js


def rows(inv, settings):
    return jde_zfiles.voucher_rows(inv, SUPPLIER, settings)


def held(inv, settings):
    return jde.validate([inv], settings, lambda f: SUPPLIER).get(1, [])


def keyed(inv, settings):
    ready, not_ready = jde_keying.vouchers([inv], settings, lambda f: SUPPLIER)
    assert not_ready == [], not_ready[0].why
    return ready[0]


def not_keyed(inv, settings):
    ready, not_ready = jde_keying.vouchers([inv], settings, lambda f: SUPPLIER)
    assert ready == []
    return not_ready[0].why


def z(header):
    return tuple(header.get(c) for c in ("VLAG", "VLATXA", "VLATXN", "VLSTAM"))


def sent(inv, settings):
    """(code, area, Z amounts, Σ VNAA) of a voucher sent as one pay item, not held."""
    (header,), dist, _ = rows(inv, settings)
    assert held(inv, settings) == []
    return header["VLEXR1"], header["VLTXA1"], z(header), sum(r["VNAA"] for r in dist)


def bc_gst_only_exempt():
    """A BC supply charged the GST only, every line exempt from the PST."""
    return coded(doc([line(1, 920.0, taxes=["GST"], exempt=["PST"])], [tl("GST", "", 0.05, 920.0, 46.0)],
                     prov="BC"))  # fmt: skip


# --- The GST alone on an area that holds no PST keeps the map's code ------------------------------------------------


def test_a_gst_only_invoice_on_the_prototypes_gst_only_area_keeps_code_v_with_the_gst_on_the_pay_item():
    """On the prototype's shared GST-only area there is no PST for JD Edwards to split the tax amount into, so
    the map's code V is kept with the GST on the pay item, not switched to the exempt code with the GST on a G/L line
    of its own (B-922's switch is for an area that holds the PST, B-3128)."""
    inv = bc_gst_only_exempt()
    js = prototype()
    assert sent(inv, js) == ("V", "ZGST", (None, 92000, 0, 4600), 92000)  # (VLAG blank: ATXA + ATXN + STAM)
    voucher = keyed(inv, js)
    assert (voucher.tax_code, voucher.tax_area, voucher.tax, voucher.taxable) == ("V", "ZGST", 46.0, 920.0)
    assert [li.amount for li in voucher.lines] == [920.0]
    assert jde_keying._check(voucher) == "920.00 + 46.00 = 966.00: balanced"
    assert not jde_voucher.accrues_use_tax(inv["final_output"], js)
    assert not jde_voucher.self_assessed_pst(inv["final_output"], js)


def test_on_an_area_that_holds_the_pst_the_gst_only_invoice_still_goes_with_the_exempt_code():
    """B-922 (a pin): ZBCGP holds the GST and the PST, so the exempt code, the GST on its own G/L line."""
    inv = bc_gst_only_exempt()
    assert sent(inv, company()) == ("E", "ZBCGP", (None, 0, 96600, 0), 96600)


# --- What an area holds on a day (D-367) ------------------------------------------------------------------------------


def f4008(*rows):
    """JD Edwards' tax areas as loaded (``tax_area_table``): each row (area, effective, expired, rates, VAT Expense
    line or 0)."""
    records = []
    for area, effective, expired, rates, expense in rows:
        record = {"area": area, "effective": effective, "expired": expired}
        for n, rate in enumerate(rates, 1):
            record[f"authority{n}"], record[f"rate{n}"] = f"AUTH{n}", str(rate)
        if expense:
            record[f"vat_expense{expense}"] = "Y"
        records.append(record)
    columns = {f: f for record in records for f in record}
    table, left = jde_settings.tax_area_table(records, columns)
    assert left == 0
    return table


SUITE_F4008 = (
    ("ZGST", "2008-01-01", "", [5], 0),
    ("ZONH", "2010-07-01", "", [13], 0),
    ("ZNBH", "2016-07-01", "", [15], 0),
    ("ZNSH", "2010-07-01", "2025-03-31", [15], 0),
    ("ZNSH", "2025-04-01", "", [14], 0),
    ("ZBCGP", "2013-04-01", "", [5, 7], 0),
    ("ZBCUSE", "2013-04-01", "", [7], 0),
    ("ZQCGQ", "2013-01-01", "", [5, 9.975], 0),
    ("ZGSTNR", "2008-01-01", "", [5, 0, 50], 3),
)


def holds(area, province, on, settings):
    import datetime as dt

    from ap_coder.erp import jde_tax_areas

    found = jde_tax_areas.area_taxes(area, province, dt.date.fromisoformat(on), settings)
    return None if found is None else (found.rates, found.loaded)


@pytest.mark.parametrize(
    ("area", "province", "on", "rates"),
    [("ZGST", "AB", "2026-05-01", {"GST": 5.0}), ("ZONH", "ON", "2026-05-01", {"HST": 13.0}),
     ("ZNSH", "NS", "2025-03-10", {"HST": 15.0}), ("ZNSH", "NS", "2025-04-20", {"HST": 14.0}),
     ("ZBCGP", "BC", "2026-05-01", {"GST": 5.0, "PST": 7.0}), ("ZQCGQ", "QC", "2026-05-01", {"GST": 5.0, "QST": 9.975}),
     ("ZGST", "BC", "2026-05-01", {"GST": 5.0})],
)  # fmt: skip
def test_an_area_holds_the_laws_taxes_of_the_provinces_the_tax_map_gives_it(area, province, on, rates):
    """Without F4008 loaded: the law's rates on the day, of the provinces the map gives the area."""
    assert holds(area, province, on, company()) == (rates, False)


def test_an_area_shared_by_provinces_holds_only_the_tax_they_have_in_common():
    js = prototype()
    for province in ("AB", "BC", "QC", "SK"):
        assert holds("ZGST", province, "2026-05-01", js) == ({"GST": 5.0}, False)
    use = company(pst_use_tax_areas={"BC": "ZBCUSE"})
    assert holds("ZBCUSE", "BC", "2026-05-01", use) == ({"PST": 7.0}, False)
    assert holds("", "BC", "2026-05-01", company()) is None


@pytest.mark.parametrize(
    ("area", "province", "on", "rates"),
    [("ZGST", "AB", "2026-05-01", {"GST": 5.0}), ("ZNSH", "NS", "2025-03-10", {"HST": 15.0}),
     ("ZNSH", "NS", "2025-04-20", {"HST": 14.0}), ("ZBCGP", "BC", "2026-05-01", {"GST": 5.0, "PST": 7.0}),
     ("ZQCGQ", "QC", "2026-05-01", {"GST": 5.0, "QST": 9.975}), ("ZBCUSE", "BC", "2026-05-01", {"PST": 7.0}),
     ("ZGSTNR", "AB", "2026-05-01", {"GST": 5.0}), ("ZONH", "AB", "2026-05-01", {"HST": 13.0})],
)  # fmt: skip
def test_with_f4008_loaded_an_area_holds_its_rates_in_force_each_matched_to_the_laws_tax(area, province, on, rates):
    """The row in force on the day (D-342), each rate line the law's tax of that rate (in the voucher's province
    first, then the map's), a VAT Expense line no tax (J-04, D-343)."""
    js = company()
    js.tax_areas = f4008(*SUITE_F4008)
    assert holds(area, province, on, js) == (rates, True)


def test_a_loaded_area_whose_rate_is_no_tax_of_the_law_or_not_in_force_is_not_guessed():
    js = company()
    js.tax_areas = f4008(("ZODD", "2008-01-01", "", [5, 3], 0), ("ZNSH", "2010-07-01", "2025-03-31", [15], 0))
    assert holds("ZODD", "AB", "2026-05-01", js) is None  # 3%: no tax has it
    assert holds("ZNSH", "NS", "2026-05-01", js) == ({"HST": 14.0}, False)  # none in force: the law's


def test_jd_edwards_tax_areas_as_loaded_are_read_with_the_settings_and_never_saved(tmp_path):
    import json

    from ap_coder.core.store import Store

    store = Store(tmp_path / "a.db")
    store.set_setting(jde_settings.TAX_AREAS_SETTING, json.dumps(f4008(*SUITE_F4008)))
    js = jde_settings.load(store)
    assert set(js.tax_areas) >= {"ZGST", "ZNSH", "ZGSTNR"} and "tax_areas" not in json.loads(js.to_json())
    assert not jde_settings.set_up(js)
    assert jde_settings.from_texts(None, None, "not json").tax_areas == {}
    assert jde_settings.from_texts(None, None, "[1]").tax_areas == {}


# --- G1 (B-3129): the area holds a tax the pay item doesn't carry, or the pay item one the area doesn't hold ------


def qst_kept():
    """GL accounts & tax with the QST kept in the expense (the prototype's, D-210)."""
    from ap_coder.coding.tax import TaxTreatment
    from ap_coder.core.tax_setup import EXPENSE_TO_LINE
    from tests.erp.test_jde_gl_mode import _setup

    setup = _setup()
    setup.treatments["QST"] = TaxTreatment("QST", EXPENSE_TO_LINE, "")
    return setup


def qc_gst_qst(setup=None):
    """Quebec, 1,240.00 + GST 62.00 + QST 123.69."""
    return coded(doc([line(1, 1240.0, taxes=["GST", "QST"])],
                     [tl("GST", "", 0.05, 1240.0, 62.0), tl("QST", "QC", 0.09975, 1240.0, 123.69)], prov="QC",
                     qst_registration_number="1234567890TQ0001"), setup)  # fmt: skip


def bc_gst_pst(setup=None):
    """British Columbia, 1,340.00 + GST 67.00 + PST 93.80."""
    taxes = [tl("GST", "", 0.05, 1340.0, 67.0), tl("PST", "BC", 0.07, 1340.0, 93.8)]
    return coded(doc([line(1, 1340.0, taxes=["GST", "PST"])], taxes, prov="BC"), setup)


def held_for_the_area(inv, settings):
    """Why the voucher is held, on the batch files and the keying sheet alike, with its check code: one to key by
    hand, approved anyway with a reason."""
    from ap_coder.erp import jde_review

    problems = held(inv, settings)
    assert problems and not_keyed(inv, settings) == problems
    codes = {f[1] for f in jde_review.voucher_findings(inv["final_output"], settings, SUPPLIER)}
    assert "TAX_AREA_BY_HAND" in codes and "JDE_TAX_AREA" not in codes, codes
    return " ".join(problems)


def test_a_tax_hold_to_key_by_hand_may_be_approved_anyway_and_the_others_may_not():
    """B-3144: a tax area that doesn't fit the pay item's taxes (B-3129) and a rate before a change (D-371, T-01)
    tell the person to key the voucher by hand: on the review screen they are errors "Approve anyway" covers, with a
    reason, as a holdback keyed by hand is (B-2945), and the batch still holds them. Another area's rate (check the
    ship-to) and two tax areas on one invoice stay errors to fix first."""
    from ap_coder.erp import jde_review
    from ap_coder.web.invoice_findings import is_hard

    def found(inv, settings):
        return {code: SimpleNamespace(severity=sev, code=code) for sev, code, _m, _l in
                jde_review.voucher_findings(inv["final_output"], settings, SUPPLIER)}  # fmt: skip

    two = coded(doc([line(1, 600.0, taxes=["GST"]), line(2, 400.0, taxes=["HST"])],
                    [tl("GST", "", 0.05, 600.0, 30.0), tl("HST", "ON", 0.13, 400.0, 52.0)], prov="AB"))  # fmt: skip
    cases = {"TAX_AREA_BY_HAND": (qc_gst_qst(), prototype()), "TAX_RATE_BY_HAND": (ns_hst("2025-04-09", 0.15),
             company()), "JDE_TAX_RATE": (ab_hst(), company()), "JDE_TAX_AREA": (two, company())}  # fmt: skip
    for code, (inv, js) in cases.items():
        issue = found(inv, js)[code]
        assert issue.severity == "error" and held(inv, js), code
        assert is_hard(issue) == code.startswith("JDE_"), code


def bc_pst_on_some_lines(setup=None):
    """British Columbia: 640.00 with the GST and the PST, 260.00 with the GST alone (exempt from the PST) and 85.00
    exempt from both; GST 45.00 on 900.00, PST 44.80 on 640.00."""
    lines = [line(1, 640.0, taxes=["GST", "PST"]), line(2, 260.0, taxes=["GST"], exempt=["PST"]),
             line(3, 85.0, status="exempt")]  # fmt: skip
    taxes = [tl("GST", "", 0.05, 900.0, 45.0), tl("PST", "BC", 0.07, 640.0, 44.8)]
    return coded(doc(lines, taxes, prov="BC"), setup)


def test_a_pay_item_whose_taxes_do_not_share_its_taxable_amount_is_held_to_key_by_hand():
    """B-3173, J-08, J-39: with a tax amount under V or C, JD Edwards works every tax of the area on the pay item's
    one taxable amount (900.00); the PST is charged on 640.00 of it. Held, as one pay item and with a pay item a line
    alike (the keying sheet keys it as one), saying which tax applies to how much and what to do; the GST-only area
    set or not."""
    for js in (loaded(company()), loaded(company(line_numbering=jde_settings.MATCH_HEADER)),
               loaded(company(gst_only_area="ZGST"))):  # fmt: skip
        said = held_for_the_area(bc_pst_on_some_lines(), js)
        assert "JD Edwards works each of them out on the pay item's one taxable amount, 900.00" in said, said
        assert "the PST is charged on 640.00 of it" in said and "key it by hand" in said, said


def test_the_help_of_a_tax_charged_on_part_of_the_taxable_amount_says_that_case_and_what_to_do():
    """B-3179: B-3173's hold is said as TAX_AREA_BY_HAND (JDE_TAX_AREA in the batch): the help of both named only
    an area holding a tax the voucher doesn't carry or the other way round, and sent the person to a GST-only tax area,
    which never takes a pay item that carries the PST. It names the tax on part of the taxable amount and its remedy."""
    from ap_coder.ops.help import CHECKS

    for code in ("TAX_AREA_BY_HAND", "JDE_TAX_AREA"):
        meaning, action = CHECKS[code].meaning, CHECKS[code].action
        assert "on part of the pay item's taxable amount" in meaning, code
        assert "each set of lines that carry the same taxes" in f"{meaning} {action}", code


def test_a_tax_kept_in_the_expense_or_on_every_line_is_never_held_for_its_taxable_amount():
    """The pilot's GST-only area with the PST in the expense carries the GST alone: never held for the PST's smaller
    taxable amount. An invoice whose two taxes are on every taxed line, an exempt line beside them, is not held
    either: the exempt line is the non-taxable amount."""
    assert sent(bc_pst_on_some_lines(), loaded(prototype()))[:3] == ("V", "ZGST", (None, 90000, 12980, 4500))
    lines = [line(1, 640.0, taxes=["GST", "PST"]), line(2, 85.0, status="exempt")]
    both = coded(doc(lines, [tl("GST", "", 0.05, 640.0, 32.0), tl("PST", "BC", 0.07, 640.0, 44.8)], prov="BC"))
    assert sent(both, loaded(company()))[:3] == ("C", "ZBCGP", (None, 64000, 8500, 7680))


def test_a_hold_to_key_by_hand_never_hides_a_hold_of_the_same_code_that_is_no_such_hold():
    """B-3153: a voucher held both to key by hand (B-3144) and for what "Approve anyway" never covers, under the
    same check code: each is said on the review screen, so the hard one keeps the invoice from being approved.
    Quebec's GST and QST area with a GST line and an Ontario HST line (the area doesn't fit, and two tax areas); and
    Nova Scotia's meals at the rate before the change on a meals area left at that rate (a rate to key by hand, and a
    meals area at another rate than the regular one)."""
    from ap_coder.erp import jde_review
    from ap_coder.web.invoice_findings import is_hard

    def hard(inv, settings):
        found = jde_review.voucher_findings(inv["final_output"], settings, SUPPLIER)
        return {code for sev, code, _m, _l in found if is_hard(SimpleNamespace(severity=sev, code=code))}

    two = coded(doc([line(1, 720.0, taxes=["GST"]), line(2, 280.0, taxes=["HST"])],
                    [tl("GST", "", 0.05, 720.0, 36.0), tl("HST", "ON", 0.13, 280.0, 36.4)], prov="QC"))  # fmt: skip
    assert any("tax area ZQCGQ holds the GST and QST" in p for p in held(two, loaded(company())))
    assert hard(two, loaded(company())) == {"JDE_TAX_AREA"}
    dinner = meals([line(1, 420.0, "6510", taxes=["HST"])], [tl("HST", "NS", 0.15, 420.0, 63.0)], province="NS")
    dinner["final_output"]["invoice_date"] = "2025-04-11"
    stale = ns_meals_areas(("2010-07-01", "", 15))
    assert any("ZNSH's rate until 2025-03-31" in p for p in held(dinner, stale))
    assert hard(dinner, stale) == {"JDE_TAX_RATE"}


def loaded(settings):
    """``settings`` with the made-up areas loaded as JD Edwards' F4008 rows."""
    settings.tax_areas = f4008(*SUITE_F4008)
    return settings


def test_an_area_that_holds_the_qst_is_held_when_the_qst_is_kept_in_the_expense():
    """T-07: QST kept in the expense, area ZQCGQ (GST + QST in F4008): the pay item would carry the GST
    alone on a two-tax area, which JD Edwards shares out between its taxes (J-39). Held, with what to do."""
    said = held_for_the_area(qc_gst_qst(qst_kept()), loaded(company()))
    assert "tax area ZQCGQ holds the GST and QST" in said and "the GST only" in said
    assert "the QST kept in the expense" in said and "Set a GST-only tax area" in said


def test_an_area_that_holds_the_pst_under_code_v_is_held():
    """BC mapped to ZBCGP (GST + PST) with code V, the PST kept in the expense (T-08): held."""
    js = loaded(company())
    js.tax_map["BC"] = jde_settings.TaxArea("ZBCGP", "V")
    said = held_for_the_area(bc_gst_pst(), js)
    assert "tax area ZBCGP holds the GST and PST" in said and "the PST kept in the expense" in said


def test_a_gst_only_invoice_on_an_area_that_holds_the_qst_is_held():
    """QC 1,000.00 + GST 50.00, the QST not due (every line exempt from it), area ZQCGQ: held."""
    inv = coded(doc([line(1, 1000.0, taxes=["GST"], exempt=["QST"])], [tl("GST", "", 0.05, 1000.0, 50.0)],
                    prov="QC", qst_registration_number="1234567890TQ0001"))  # fmt: skip
    said = held_for_the_area(inv, loaded(company()))
    assert "tax area ZQCGQ holds the GST and QST" in said and "is the GST only" in said


def test_without_f4008_a_provinces_own_area_may_be_its_gst_only_one_and_is_not_held():
    """An area the tax map gives Quebec alone may be its GST-only area, with the QST kept in the expense (D-210's
    set-up): without F4008 loaded its QST is only believed held, so nothing is held on it (D-367). Shared by
    provinces, an area holds the GST alone for sure."""
    for inv in (qc_gst_qst(qst_kept()), bc_gst_pst()):
        js = company()
        js.tax_map["BC"] = jde_settings.TaxArea("ZBCGP", "V")
        assert sent(inv, js)[0] == "V"


def test_a_tax_on_the_pay_item_the_area_does_not_hold_is_held():
    """The prototype's GST-only area for QC, the QST made recoverable: the pay item would carry 149.75 on a 5%
    area, the QST taken as its GST. Held."""
    said = held_for_the_area(qc_gst_qst(), prototype())
    assert "tax area ZGST holds the GST only" in said and "QST" in said and "QC" in said


def test_g1_reads_the_areas_from_f4008_when_loaded():
    """With F4008 loaded the area's own rows say what it holds: ZGST loaded as GST + PST is held under V on BC's GST
    alone; loaded as the GST alone, it goes."""
    js = prototype()
    js.tax_areas = f4008(("ZGST", "2008-01-01", "", [5, 7], 0))
    assert "tax area ZGST holds the GST and PST" in held_for_the_area(bc_gst_only_exempt(), js)
    js.tax_areas = f4008(("ZGST", "2008-01-01", "", [5], 0))
    assert sent(bc_gst_only_exempt(), js)[:2] == ("V", "ZGST")


def test_g1_never_holds_codes_b_and_u_nor_an_area_that_fits():
    """B and U: the area's extra tax is the PST JD Edwards accrues (J-33, J-35). The areas that fit go."""
    from tests.erp.test_jde_tax_posting import bc_gst_only, bc_nothing_charged

    assert sent(bc_gst_only(), company())[:2] == ("B", "ZBCGP")
    assert sent(bc_nothing_charged(), company(pst_use_tax_areas={"BC": "ZBCUSE"}))[:2] == ("U", "ZBCUSE")
    assert sent(bc_gst_pst(), company())[:2] == ("C", "ZBCGP")
    assert sent(qc_gst_qst(), company())[:2] == ("V", "ZQCGQ")
    assert sent(qc_gst_qst(qst_kept()), prototype())[:2] == ("V", "ZGST")


# --- The GST-only tax area (gst_only_area): the GST alone on an area that holds more goes there under V --------------


def on_supplier_gst():
    """An Alberta supplier ships to Ontario and charges the GST alone, 1,000.00 + GST 50.00."""
    return coded(doc([line(1, 1000.0, taxes=["GST"])], [tl("GST", "", 0.05, 1000.0, 50.0)], prov="ON",
                     supplier_province="AB"))  # fmt: skip


def test_the_gst_alone_on_an_area_that_holds_the_pst_goes_to_the_gst_only_area_with_code_v():
    """BC, every line PST-exempt, ZBCGP holds the PST: with a GST-only area set, code V there and the GST on the
    pay item, not the exempt code with the GST on a G/L line (B-922)."""
    inv = bc_gst_only_exempt()
    js = company(gst_only_area="ZGST")
    assert sent(inv, js) == ("V", "ZGST", (None, 92000, 0, 4600), 92000)
    voucher = keyed(inv, js)
    assert (voucher.tax_code, voucher.tax_area, voucher.tax, voucher.taxable) == ("V", "ZGST", 46.0, 920.0)
    assert [li.amount for li in voucher.lines] == [920.0]
    assert jde_keying._check(voucher) == "920.00 + 46.00 = 966.00: balanced"


def test_the_gst_alone_on_an_area_g1_would_hold_goes_to_the_gst_only_area():
    """With the setting, the two cases above: the GST alone on ZQCGQ (GST + QST) goes to ZGST under V; the QST kept in
    the expense stays in the G/L lines and the non-taxable amount (D-210)."""
    js = loaded(company(gst_only_area="ZGST"))
    assert sent(qc_gst_qst(qst_kept()), js) == ("V", "ZGST", (None, 124000, 12369, 6200), 136369)
    voucher = keyed(qc_gst_qst(qst_kept()), js)
    assert (voucher.tax_area, voucher.tax, [li.amount for li in voucher.lines]) == ("ZGST", 62.0, [1363.69])
    inv = coded(doc([line(1, 1000.0, taxes=["GST"], exempt=["QST"])], [tl("GST", "", 0.05, 1000.0, 50.0)],
                    prov="QC", qst_registration_number="1234567890TQ0001"))  # fmt: skip
    assert sent(inv, js) == ("V", "ZGST", (None, 100000, 0, 5000), 100000)
    assert held(qc_gst_qst(), loaded(prototype(gst_only_area="ZGST")))  # (the QST recovered: still held)


def test_the_gst_alone_on_an_hst_area_goes_to_the_gst_only_area_with_b2345s_note():
    """T-14: the supply is in Ontario, the GST alone charged: with a GST-only area set it goes there under V,
    and the sheet still says the tax charged is not Ontario's (B-2345)."""
    inv = on_supplier_gst()
    js = company(gst_only_area="ZGST")
    assert sent(inv, js) == ("V", "ZGST", (None, 100000, 0, 5000), 100000)
    voucher = keyed(inv, js)
    assert (voucher.tax_area, voucher.tax, voucher.taxable) == ("ZGST", 50.0, 1000.0)
    said = " ".join(voucher.notes + voucher.warnings)
    assert "a supply in ON, where HST is charged" in said and "GST-only tax area ZGST" in said


def test_the_gst_only_area_never_takes_codes_b_or_u_nor_a_gst_and_pst_charged():
    from tests.erp.test_jde_tax_posting import bc_gst_only, bc_nothing_charged

    js = company(gst_only_area="ZGST", pst_use_tax_areas={"BC": "ZBCUSE"})
    assert sent(bc_gst_only(), js)[:2] == ("B", "ZBCGP")
    assert sent(bc_nothing_charged(), js)[:2] == ("U", "ZBCUSE")
    assert sent(bc_gst_pst(), js)[:2] == ("C", "ZBCGP")
    assert sent(qc_gst_qst(), js)[:2] == ("V", "ZQCGQ")


def test_the_gst_only_area_holds_no_pst_even_when_one_province_alone_goes_to_it():
    """BC mapped alone to the GST-only area: it holds no PST, so the GST alone keeps code V there (B-3128) and code B
    accrues nothing on it (B-2343)."""
    from tests.erp.test_jde_tax_posting import bc_gst_only

    js = company(gst_only_area="ZBCG")
    js.tax_map["BC"] = jde_settings.TaxArea("ZBCG", "V")
    assert sent(bc_gst_only_exempt(), js)[:2] == ("V", "ZBCG")
    js.tax_map["BC"] = jde_settings.TaxArea("ZBCG", "B")
    assert jde_voucher.self_assessed_pst(bc_gst_only()["final_output"], js)


def test_the_gst_only_area_is_cleaned_when_read():
    """Saved settings an older build wrote (none) or written by hand: an area name in capitals, 10 characters."""
    read = jde_settings.JdeSettings.from_json
    assert read(None).gst_only_area == "" and read('{"gst_only_area": ["ZGST"]}').gst_only_area == ""
    assert read('{"gst_only_area": " zgst "}').gst_only_area == "ZGST"
    assert read('{"gst_only_area": "ZGSTLONGER1"}').gst_only_area == "ZGSTLONGER"
    assert read(company(gst_only_area="ZGST").to_json()).gst_only_area == "ZGST"


def test_the_gst_only_area_is_set_on_the_tax_areas_card(client, store):
    from ap_coder.web import core
    from tests.webclient import follow, post

    store.set_setting(core.SHOW_JDE, "1")
    tax_map = jde_settings.load(store).tax_map
    provinces = list(tax_map)
    table = {"province": provinces, "tax_area": [tax_map[p].tax_area for p in provinces],
             "code": [tax_map[p].code for p in provinces], "gst_only_area": " zgst "}  # fmt: skip
    text = follow(client, post(client, "/settings/jde/tax-map", table))
    assert "Tax areas saved." in text and jde_settings.load(store).gst_only_area == "ZGST"
    page = client.get("/settings/jde").text
    assert 'name="gst_only_area"' in page and 'value="ZGST"' in page
    table["gst_only_area"] = ""
    follow(client, post(client, "/settings/jde/tax-map", table))
    assert jde_settings.load(store).gst_only_area == ""


def test_a_gst_only_area_f4008_says_holds_more_is_held_too():
    js = company(gst_only_area="ZBCGP")
    js.tax_areas = f4008(*SUITE_F4008)
    js.tax_map["QC"] = jde_settings.TaxArea("ZQCGQ", "V")
    assert "tax area ZBCGP holds the GST and PST" in held_for_the_area(qc_gst_qst(qst_kept()), js)


def test_a_hold_sends_the_pilot_tester_to_the_gst_only_area_only_when_it_would_take_the_voucher():
    """The words of a hold say what lets the voucher go (B-3136). A pay item of BC's PST alone (no GST charged) under
    code C on ZBCGP is held, as JD Edwards would share it out between the area's taxes (J-39), but a GST-only tax area
    can't take a PST: key it by hand. A GST-only tax area set that F4008 says holds more is the one to change."""
    inv = coded(doc([line(1, 1000.0, taxes=["PST"], exempt=["GST"])], [tl("PST", "BC", 0.07, 1000.0, 70.0)],
                    prov="BC"))  # fmt: skip
    for js in (company(), loaded(company()), loaded(company(gst_only_area="ZGST"))):
        said = held_for_the_area(inv, js)
        assert "tax area ZBCGP holds the GST and PST" in said and "is the PST only" in said
        assert "GST-only" not in said and "key it by hand" in said
    js = loaded(company(gst_only_area="ZBCGP"))
    js.tax_map["QC"] = jde_settings.TaxArea("ZQCGQ", "V")
    said = held_for_the_area(qc_gst_qst(qst_kept()), js)
    assert "the GST-only tax area set in Settings → JD Edwards E1 (ZBCGP) holds more than the GST" in said
    assert "Set a GST-only tax area" not in said


# --- The Service/Tax date beside the tax area (J-63, B-3130) ---------------------------------------------------------


def ns_hst(day, rate):
    """Nova Scotia, 1,260.00 + HST at ``rate``, dated ``day``."""
    tax = round(1260.0 * rate, 2)
    return coded(doc([line(1, 1260.0, taxes=["HST"])], [tl("HST", "NS", rate, 1260.0, tax)], prov="NS",
                     invoice_date=day))  # fmt: skip


def sheet_rows(inv, settings):
    import io

    import openpyxl

    ready, held_back = jde_keying.vouchers([inv], settings, lambda f: SUPPLIER)
    book = openpyxl.load_workbook(io.BytesIO(jde_keying.build_xlsx(ready, held_back)))
    return [row for row in book["Keying sheet"].iter_rows(values_only=True) if any(cell is not None for cell in row)]


def test_the_sheet_says_the_service_tax_date_beside_the_tax_area():
    """T-01, J-63: JD Edwards takes the tax area's rate in force on the Service/Tax date, the G/L date when it is
    left blank: the sheet says the date the batch files send (VLDSVJ, the invoice date), so an invoice of 10 March
    2025 keyed after 1 April is keyed at 15%, not at the 14% of its G/L date."""
    import datetime as dt

    from ap_coder.erp import jde_formats

    inv = ns_hst("2025-03-10", 0.15)
    js = company(gl_date=jde_settings.GL_DATE_EXPORT)
    (header,), _, _ = rows(inv, js)
    assert header["VLDSVJ"] == jde_formats.julian("2025-03-10")
    voucher = keyed(inv, js)
    assert voucher.tax_date == dt.date(2025, 3, 10) and voucher.gl_date != voucher.tax_date
    found = [row for row in sheet_rows(inv, js) if row[0] in ("Tax explanation code", "Service/Tax date")]
    assert [row[:2] for row in found] == [("Tax explanation code", "V"), ("Service/Tax date", dt.datetime(2025, 3, 10))]
    assert found[1][2] == "(the tax area's rate on this date)"
    assert found[0][2:4] == ("Tax rate/area", "ZNSH")


def test_without_a_tax_area_the_service_tax_date_is_said_without_the_rate():
    """With the tax coded to G/L accounts there is no tax area: the date is still the one the batch files send, every
    voucher's fields in the same rows."""
    import datetime as dt

    inv = ns_hst("2025-03-10", 0.15)
    js = company(amount_mode=jde_settings.AMOUNT_GL)
    assert keyed(inv, js).tax_date == dt.date(2025, 3, 10)
    found = [row for row in sheet_rows(inv, js) if row[0] == "Service/Tax date"]
    assert [row[:3] for row in found] == [("Service/Tax date", dt.datetime(2025, 3, 10), None)]


# --- Pins: the cases that are right today, kept so -------------------------------------------------------------------


def both(inv, settings):
    """(code, area, Z amounts, Σ VNAA) from the batch files and (code, area, tax, taxable, G/L lines, check line) from
    the keying sheet, of one voucher."""
    voucher = keyed(inv, settings)
    sheet = (voucher.tax_code, voucher.tax_area, voucher.tax, voucher.taxable, [li.amount for li in voucher.lines],
             jde_keying._check(voucher))  # fmt: skip
    return sent(inv, settings), sheet


def ab(lines, taxes, setup=None):
    return coded(doc(lines, taxes, prov="AB"), setup)


def test_pin_alberta_two_lines_and_the_gst():
    inv = ab([line(1, 730.0, taxes=["GST"]), line(2, 410.0, taxes=["GST"])], [tl("GST", "", 0.05, 1140.0, 57.0)])
    files = ("V", "ZGST", (None, 114000, 0, 5700), 114000)
    assert both(inv, company()) == (
        files,
        ("V", "ZGST", 57.0, 1140.0, [730.0, 410.0], "1,140.00 + 57.00 = 1,197.00: balanced"),
    )


@pytest.mark.parametrize(("day", "rate", "tax"), [("2025-03-10", 0.15, 18900), ("2025-04-20", 0.14, 17640)])
def test_pin_nova_scotia_either_side_of_the_rate_change(day, rate, tax):
    """T-01: 15% until 31 March 2025, 14% from 1 April, each on ZNSH, with F4008's two rows loaded too."""
    for js in (company(), loaded(company())):
        check = f"1,260.00 + {tax / 100:,.2f} = {1260 + tax / 100:,.2f}: balanced"
        files = ("V", "ZNSH", (None, 126000, 0, tax), 126000)
        assert both(ns_hst(day, rate), js) == (files, ("V", "ZNSH", tax / 100, 1260.0, [1260.0], check))


def test_pin_british_columbia_gst_and_pst_under_code_c():
    """J-32: under C the tax amount is the GST and the PST, the G/L lines the goods and the PST (Oracle's C)."""
    for js in (company(), loaded(company())):
        files = ("C", "ZBCGP", (None, 134000, 0, 16080), 143380)
        sheet = ("C", "ZBCGP", 160.8, 1340.0, [1433.8], "1,433.80 + 67.00 = 1,500.80: balanced")
        assert both(bc_gst_pst(), js) == (files, sheet)


def test_pin_the_prototypes_code_b_on_its_gst_only_area():
    """B-2343: B on the shared ZGST accrues nothing: the tax amount the GST, the PST self-assessed from the
    report."""
    from tests.erp.test_jde_tax_posting import bc_gst_only

    js = prototype()
    js.tax_map["BC"] = jde_settings.TaxArea("ZGST", "B")
    files = ("B", "ZGST", (None, 236000, 0, 11800), 236000)
    sheet = ("B", "ZGST", 118.0, 2360.0, [1416.0, 944.0], "2,360.00 + 118.00 = 2,478.00: balanced")
    assert both(bc_gst_only(), js) == (files, sheet)
    assert "book it from AP Coder's Self-assessment report" in keyed(bc_gst_only(), js).notes[-1]


def test_pin_quebec_gst_and_qst_recovered():
    for js in (company(), loaded(company())):
        files = ("V", "ZQCGQ", (None, 124000, 0, 18569), 124000)
        sheet = ("V", "ZQCGQ", 185.69, 1240.0, [1240.0], "1,240.00 + 185.69 = 1,425.69: balanced")
        assert both(qc_gst_qst(), js) == (files, sheet)


def test_pin_the_prototype_keeps_the_qst_in_the_expense_on_its_gst_only_area():
    """D-210: the QST in the G/L line and the non-taxable amount, the GST alone on the pay item."""
    for js in (prototype(), loaded(prototype())):
        inv = qc_gst_qst(qst_kept())
        files = ("V", "ZGST", (None, 124000, 12369, 6200), 136369)
        sheet = ("V", "ZGST", 62.0, 1240.0, [1363.69], "1,363.69 + 62.00 = 1,425.69: balanced")
        assert both(inv, js) == (files, sheet)
        assert any("QST" in n and "123.69" in n for n in keyed(inv, js).notes)


def test_pin_meals_keep_half_the_gst_in_the_expense_on_the_regular_area():
    """T-05, D-90: the tax amount the half claimable, the other half in the meals line and the non-taxable
    amount."""
    from tests.erp.test_jde_gl_mode import _setup

    inv = ab([line(1, 320.0, "6510", taxes=["GST"])], [tl("GST", "", 0.05, 320.0, 16.0)], _setup(meals=("6510",)))
    files = ("V", "ZGST", (None, 32000, 800, 800), 32800)
    assert both(inv, company()) == (files, ("V", "ZGST", 8.0, 320.0, [328.0], "328.00 + 8.00 = 336.00: balanced"))


def test_pin_a_taxed_and_an_exempt_line():
    inv = ab([line(1, 860.0, taxes=["GST"]), line(2, 215.0, status="exempt")], [tl("GST", "", 0.05, 860.0, 43.0)])
    files = ("V", "ZGST", (None, 86000, 21500, 4300), 107500)
    sheet = ("V", "ZGST", 43.0, 860.0, [860.0, 215.0], "1,075.00 + 43.00 = 1,118.00: balanced")
    assert both(inv, company()) == (files, sheet)


def test_pin_the_gst_alone_on_an_area_that_holds_the_pst_without_a_gst_only_area():
    """B-922: the exempt code on ZBCGP, the GST on its own G/L line: the full credit kept."""
    for js in (company(), loaded(company())):
        (code, area, amounts, total), sheet = both(bc_gst_only_exempt(), js)
        assert (code, area, amounts, total) == ("E", "ZBCGP", (None, 0, 96600, 0), 96600)
        assert sheet[:4] == ("E", "ZBCGP", None, None) and sum(sheet[4]) == 966.0


# --- G2 (JDE_TAX_RATE): the tax on the pay item is not its area's rate, but another's -------------------------------


def held_for_the_rate(inv, settings, code="JDE_TAX_RATE"):
    """Why the voucher is held for its tax's rate, on the batch files and the keying sheet alike: JDE_TAX_RATE, or
    ``code``."""
    from ap_coder.erp import jde_review

    problems = held(inv, settings)
    assert problems and not_keyed(inv, settings) == problems
    found = jde_review.voucher_findings(inv["final_output"], settings, SUPPLIER)
    assert [(sev, code) for sev, code, _m, _l in found] == [("error", code)], found
    return " ".join(problems)


def ab_hst(currency="CAD"):
    """An Ontario supplier ships goods to Alberta and charges Ontario's HST, 1,000.00 + 130.00."""
    return coded(doc([line(1, 1000.0, taxes=["HST"])], [tl("HST", "ON", 0.13, 1000.0, 130.0)], prov="AB",
                     supplier_province="ON", currency=currency))  # fmt: skip


def test_a_rate_the_area_had_before_a_change_is_held_with_the_transition_said():
    """T-01: NS on 2025-04-20 charging 15%, ZNSH 14% that day: 15% is ZNSH's own rate until 2025-03-31, lawful
    when the tax was due before the change. Held, with words that say so and what to do (key it by hand with the
    supply's Service/Tax date, J-63), from F4008's two rows when loaded, else from the law's rate table."""
    for js in (company(), loaded(company())):
        said = held_for_the_rate(ns_hst("2025-04-20", 0.15), js, "TAX_RATE_BY_HAND")
        assert "15% was ZNSH's rate until 2025-03-31; on 2025-04-20 it is 14%" in said
        assert "key this voucher by hand with the Service/Tax date of the supply" in said
        assert "otherwise ask the supplier for a corrected invoice" in said


@pytest.mark.parametrize(("province", "was"), [("NS", "2010-06-30"), ("NB", "2016-06-30")])
def test_a_rate_the_area_had_years_ago_is_no_transition_but_another_areas_rate(province, was):
    """T-01's transition (the tax due before a change) is of a change near the invoice date. An Ontario supplier's 13%
    on goods shipped to NS or NB in 2026 is ZONH's rate: held saying so (check the ship-to), not as the
    rate the Atlantic area had until ``was``, with words to key it by hand with a Service/Tax date of then. Without
    F4008 the law's rate table gives each area's history back to 2008 (B-3139)."""
    inv = coded(doc([line(1, 1000.0, taxes=["HST"])], [tl("HST", "ON", 0.13, 1000.0, 130.0)], prov=province,
                    supplier_province="ON"))  # fmt: skip
    said = held_for_the_rate(inv, company())
    assert "that is ZONH's rate (ON)" in said and "Check the ship-to" in said
    assert was not in said and "key this voucher by hand" not in said


@pytest.mark.parametrize("currency", ["CAD", "USD"])
def test_another_provinces_hst_on_a_gst_area_is_held(currency):
    """T-14: 13% on ZGST, AB's 5% area: 13% is ZONH's (ON). An HST charged where it is not payable
    can't be claimed; JD Edwards would post 130.00 at a 5% area. Held, in Canadian dollars and in a foreign
    currency alike."""
    for js in (company(), loaded(company())):
        said = held_for_the_rate(ab_hst(currency), js)
        assert "the tax charged is 13% (130.00 on 1,000.00): that is ZONH's rate (ON), but this voucher's tax area " \
               "ZGST is 5% on 2026-05-01" in said  # fmt: skip
        assert "Check the ship-to, or ask the supplier for a corrected invoice" in said


def test_the_gst_alone_on_an_hst_area_without_a_gst_only_area_is_held():
    """Without the setting: 5% under ZONH (13%) is ZGST's rate (AB). With it, the voucher goes to the GST-only
    area (``test_the_gst_alone_on_an_hst_area_goes_to_the_gst_only_area_with_b2345s_note``)."""
    said = held_for_the_rate(on_supplier_gst(), company())
    assert "the tax charged is 5% (50.00 on 1,000.00): that is ZGST's rate (AB)" in said
    assert "this voucher's tax area ZONH is 13% on 2026-05-01" in said


def test_a_rate_no_area_has_is_a_warning_and_a_note_not_a_hold():
    """A rate that is no area's (6% on AB's 5% area: a part of a tax, an odd rate) may be lawful: said as a warning on
    the review screen and a note on the sheet, the voucher sent as charged."""
    from ap_coder.erp import jde_review

    inv = ab([line(1, 1000.0, taxes=["GST"])], [tl("GST", "", 0.06, 1000.0, 60.0)])
    assert sent(inv, company()) == ("V", "ZGST", (None, 100000, 0, 6000), 100000)
    found = jde_review.voucher_findings(inv["final_output"], company(), SUPPLIER)
    assert [(sev, code) for sev, code, _m, _l in found] == [("warning", "JDE_TAX_AREA_MISMATCH")]
    note = keyed(inv, company()).notes[-1]
    assert note.startswith("The tax on the pay item is 6% (60.00 on 1,000.00), but tax area ZGST is 5% on 2026-05-01")


def test_g2_is_quiet_on_what_is_not_a_rate_of_another_area():
    """Never held: a meals half (the full tax is checked), the QST kept in the expense on a GST-only area, exempt
    lines, codes B and U, a credit, a foreign voucher at its area's rate, and a cent a tax line of rounding."""
    from ap_coder.erp import jde_review
    from tests.erp.test_jde_gl_mode import _setup
    from tests.erp.test_jde_tax_posting import bc_gst_only, bc_nothing_charged

    def quiet(inv, js):
        assert held(inv, js) == [], held(inv, js)
        found = jde_review.voucher_findings(inv["final_output"], js, SUPPLIER)
        assert not {code for _s, code, _m, _l in found} & {"JDE_TAX_RATE", "JDE_TAX_AREA_MISMATCH"}, found

    quiet(ab([line(1, 320.0, "6510", taxes=["GST"])], [tl("GST", "", 0.05, 320.0, 16.0)], _setup(meals=("6510",))),
          company())  # fmt: skip
    quiet(qc_gst_qst(qst_kept()), prototype())
    quiet(ab([line(1, 1000.0, taxes=["GST"]), line(2, 300.0, status="exempt")], [tl("GST", "", 0.05, 1000.0, 50.0)]),
          company())  # fmt: skip
    quiet(bc_gst_only(), company())
    quiet(bc_nothing_charged(), company(pst_use_tax_areas={"BC": "ZBCUSE"}))
    credit = ab([line(1, -1000.0, taxes=["HST"])], [tl("HST", "ON", 0.13, -1000.0, -130.0)])
    assert held(credit, company()) == []  # (B-2345's warning is said of it, as before)
    quiet(coded(doc([line(1, 1000.0, taxes=["HST"])], [tl("HST", "ON", 0.13, 1000.0, 130.0)], currency="USD")),
          company())  # fmt: skip
    quiet(ab([line(1, 1000.0, taxes=["GST"])], [tl("GST", "", 0.05, 1000.0, 50.02)]), company())
    quiet(bc_gst_pst(), loaded(company()))


# --- The meals' tax area (meals_areas): JD Edwards keeps the half from its VAT Expense line (VLNRTA) ------------------


def meals(lines, taxes, province="AB", currency="CAD"):
    """A meals invoice: its lines on 6510, the meals account (T-05, D-90)."""
    from tests.erp.test_jde_gl_mode import _setup

    return coded(doc(lines, taxes, prov=province, currency=currency), _setup(meals=("6510",)))


def nr(**kw):
    """The made-up company, F4008 loaded, its Alberta meals on ZGSTNR (5% + line 3 of 50% VAT Expense)."""
    return loaded(company(meals_areas={"AB": "ZGSTNR"}, **kw))


def nr_sent(inv, settings):
    """(code, area, Z amounts, VLNRTA, VLFNRT, Σ VNAA) of a voucher sent, not held."""
    (header,), dist, _ = rows(inv, settings)
    assert held(inv, settings) == []
    return (header["VLEXR1"], header["VLTXA1"], z(header), header.get("VLNRTA"), header.get("VLFNRT"),
            sum(r["VNAA"] or r["VNACR"] for r in dist))  # fmt: skip


def a_meal():
    return meals([line(1, 320.0, "6510", taxes=["GST"])], [tl("GST", "", 0.05, 320.0, 16.0)])


def test_alberta_meals_go_on_the_meals_area_with_the_full_tax_and_its_half_in_vlnrta():
    """J-37, T-05: code V on ZGSTNR, the tax amount the full 16.00, VLNRTA the half JD Edwards keeps in the
    expense (8.00) from its VAT Expense line; the G/L lines the goods and that half. The sheet: area ZGSTNR, tax
    16.00, the line 328.00, and the half said."""
    assert nr_sent(a_meal(), nr()) == ("V", "ZGSTNR", (None, 32000, 0, 1600), 800, None, 32800)
    voucher = keyed(a_meal(), nr())
    assert (voucher.tax_code, voucher.tax_area, voucher.tax, voucher.taxable) == ("V", "ZGSTNR", 16.0, 320.0)
    assert [li.amount for li in voucher.lines] == [328.0]
    assert jde_keying._check(voucher) == "328.00 + 8.00 = 336.00: balanced"
    said = " ".join(voucher.notes)
    assert "JD Edwards keeps 8.00 (50%) in the expense from ZGSTNR's VAT Expense line; it is inside G/L line 1" in said
    assert "less than the area's rate" not in said


def test_a_meals_invoice_with_another_taxed_line_stays_on_the_regular_area():
    """T-05: only the meals lines' tax is halved, which an area applying its share to the whole tax can't do:
    ZGST, the claimable tax on the pay item (as without the setting)."""
    inv = meals([line(1, 320.0, "6510", taxes=["GST"]), line(2, 100.0, "6010", taxes=["GST"])],
                [tl("GST", "", 0.05, 420.0, 21.0)])  # fmt: skip
    assert nr_sent(inv, nr()) == ("V", "ZGST", (None, 42000, 800, 1300), None, None, 42800)


def test_a_voluntary_tip_is_the_untaxed_part_and_the_half_is_the_foods():
    """T-06: a tip carries no GST: it is the non-taxable amount, the half is the food's tax's."""
    inv = meals([line(1, 320.0, "6510", taxes=["GST"]), line(2, 30.0, "6510", desc="Tip")],
                [tl("GST", "", 0.05, 320.0, 16.0)])  # fmt: skip
    assert nr_sent(inv, nr()) == ("V", "ZGSTNR", (None, 32000, 3000, 1600), 800, None, 35800)
    assert jde_keying._check(keyed(inv, nr())) == "358.00 + 8.00 = 366.00: balanced"


def test_a_taxed_service_charge_is_in_the_half_too():
    """T-05, T-06: a charge the bill imposes is part of the meal's price, taxed and in
    the 50% rule: VLNRTA 9.20, half the whole 18.40 (8.00 + 1.20). Given here as a taxed meals line,
    as it is once the reading takes a gratuity the bill taxes as a taxed line."""
    inv = meals([line(1, 320.0, "6510", taxes=["GST"]), line(2, 48.0, "6510", taxes=["GST"],
                                                              desc="Service charge 15% (party of 12)")],
                [tl("GST", "", 0.05, 368.0, 18.4)])  # fmt: skip
    assert nr_sent(inv, nr()) == ("V", "ZGSTNR", (None, 36800, 0, 1840), 920, None, 37720)


def four_odd_meals():
    """Four meals lines whose GST is an odd number of cents each (0.91, 1.33, 0.47, 1.59): the lines' halves rounded
    up add to 2.17; half the whole 4.30 is 2.15."""
    lines = [line(1, 18.2, "6510", taxes=["GST"]), line(2, 26.6, "6510", taxes=["GST"]),
             line(3, 9.4, "6510", taxes=["GST"]), line(4, 31.8, "6510", taxes=["GST"])]  # fmt: skip
    return meals(lines, [tl("GST", "", 0.05, 86.0, 4.30)])


def test_several_meals_lines_send_the_areas_half_of_the_whole_tax_rounded_once():
    """B-3172, J-04, J-37: JD Edwards multiplies the area's 50% by the pay item's whole tax, 4.30: VLNRTA 2.15, not
    the lines' halves added (2.17), and the G/L lines carry exactly 86.00 + 2.15, the two cents' difference off the
    largest line (32.60 -> 32.58). The keying sheet the same, its note saying what is unknown."""
    inv = four_odd_meals()
    (header,), dist, _ = rows(inv, nr())
    assert held(inv, nr()) == []
    assert (header["VLTXA1"], z(header), header["VLNRTA"]) == ("ZGSTNR", (None, 8600, 0, 430), 215)
    assert [r["VNAA"] for r in dist] == [1866, 2727, 964, 3258]
    voucher = keyed(inv, nr())
    assert [li.amount for li in voucher.lines] == [18.66, 27.27, 9.64, 32.58]
    assert jde_keying._check(voucher) == "88.15 + 2.15 = 90.30: balanced"
    said = " ".join(voucher.notes)
    assert "JD Edwards keeps 2.15 (50%)" in said and "50% of 4.30, the half cent rounded up" in said
    assert "Oracle does not say how JD Edwards rounds it" in said


def test_an_odd_whole_tax_on_the_meals_area_has_its_half_cent_rounded_up_and_a_credit_alike():
    """Three meals lines of 0.73, 1.11 and 0.39 of GST: half of 2.23 is 1.115, sent as 1.12 (the lines' halves add to
    1.13); a credit note of the same lines the same, negative."""
    lines = [line(1, 14.6, "6510", taxes=["GST"]), line(2, 22.2, "6510", taxes=["GST"]),
             line(3, 7.8, "6510", taxes=["GST"])]  # fmt: skip
    inv = meals(lines, [tl("GST", "", 0.05, 44.6, 2.23)])
    assert nr_sent(inv, nr()) == ("V", "ZGSTNR", (None, 4460, 0, 223), 112, None, 4572)
    credit = meals([{**li, "amount": -li["amount"]} for li in lines], [tl("GST", "", 0.05, -44.6, -2.23)])
    assert nr_sent(credit, nr()) == ("V", "ZGSTNR", (None, -4460, 0, -223), -112, None, -4572)


def test_one_pay_item_a_line_keeps_each_pay_items_own_half():
    """With a pay item for each G/L line, JD Edwards takes 50% of each pay item's own tax: each line's half (0.46,
    0.67, 0.24, 0.80), each G/L line its goods and that half."""
    js = nr(line_numbering=jde_settings.MATCH_HEADER)
    headers, dist, _ = rows(four_odd_meals(), js)
    assert [(h["VLSTAM"], h["VLNRTA"]) for h in headers] == [(91, 46), (133, 67), (47, 24), (159, 80)]
    assert [r["VNAA"] for r in dist] == [1866, 2727, 964, 3260]


def test_without_the_setting_or_its_conditions_meals_keep_todays_way():
    """The route is taken only with the setting, F4008 saying the area keeps 50% on one rate line, code V and the
    meals' own tax alone; else today's (D-90): the claimable half as the tax amount, on the regular area."""
    today = ("V", "ZGST", (None, 32000, 800, 800), None, None, 32800)
    assert nr_sent(a_meal(), loaded(company())) == today
    assert nr_sent(a_meal(), company(meals_areas={"AB": "ZGSTNR"})) == today  # (F4008 not loaded: no share read)
    js = nr()
    js.tax_areas = f4008(*SUITE_F4008[:-1], ("ZGSTNR", "2008-01-01", "", [5, 0, 40], 3))
    assert nr_sent(a_meal(), js) == today  # a share that is not the law's 50
    js = nr()
    js.tax_map["AB"] = jde_settings.TaxArea("ZGST", "C")
    assert nr_sent(a_meal(), js)[:2] == ("C", "ZGST")


def test_quebec_meals_never_take_the_meals_area():
    """J-04: JD Edwards books the share of the whole tax against the first authority, so a two-tax area would
    mis-split: Quebec meals (GST and QST) stay on today's way."""
    inv = meals([line(1, 320.0, "6510", taxes=["GST", "QST"])],
                [tl("GST", "", 0.05, 320.0, 16.0), tl("QST", "QC", 0.09975, 320.0, 31.92)], province="QC")  # fmt: skip
    js = nr()
    js.meals_areas["QC"] = "ZGSTNR"
    code, area, amounts, nrta, _f, _total = nr_sent(inv, js)
    assert (code, area, nrta) == ("V", "ZQCGQ", None)


def test_a_foreign_meals_voucher_sends_vlfnrt():
    """J-37: in a foreign currency the share is VLFNRT, VLNRTA left blank as the other domestic amounts are."""
    inv = meals([line(1, 320.0, "6510", taxes=["GST"])], [tl("GST", "", 0.05, 320.0, 16.0)], currency="USD")
    (header,), dist, _ = rows(inv, nr())
    assert held(inv, nr()) == []
    assert (header["VLTXA1"], header["VLCTAM"], header.get("VLFNRT"), header.get("VLNRTA")) == ("ZGSTNR", 1600, 800,
                                                                                               None)  # fmt: skip


def test_the_nrta_columns_are_in_the_batch_files_only_with_the_setting():
    assert "VLNRTA" not in jde_zfiles.header_columns(company())
    columns = jde_zfiles.header_columns(nr())
    assert columns.index("VLNRTA") == columns.index("VLSTAM") + 1 and "VLFNRT" in columns


def test_one_pay_item_a_line_carries_each_lines_half():
    """With a pay item for each G/L line, each takes its line's full tax and its half in VLNRTA."""
    inv = meals([line(1, 320.0, "6510", taxes=["GST"]), line(2, 36.0, "6510", taxes=["GST"], desc="Room charge")],
                [tl("GST", "", 0.05, 356.0, 17.8)])  # fmt: skip
    js = nr(line_numbering=jde_settings.MATCH_HEADER)
    headers, dist, _ = rows(inv, js)
    assert held(inv, js) == []
    assert [(h["VLTXA1"], h["VLATXA"], h["VLATXN"], h["VLSTAM"], h["VLNRTA"]) for h in headers] == [
        ("ZGSTNR", 32000, 0, 1600, 800), ("ZGSTNR", 3600, 0, 180, 90)]  # fmt: skip
    assert [r["VNAA"] for r in dist] == [32800, 3690]


def test_the_meals_areas_are_cleaned_when_read():
    read = jde_settings.JdeSettings.from_json
    assert read(None).meals_areas == {} and read('{"meals_areas": ["ZGSTNR"]}').meals_areas == {}
    assert read('{"meals_areas": {"ab": " zgstnr ", "XX": "ZA", "ON": ""}}').meals_areas == {"AB": "ZGSTNR"}
    assert read(nr().to_json()).meals_areas == {"AB": "ZGSTNR"}


def test_the_meals_areas_are_set_on_the_tax_areas_card(client, store):
    from ap_coder.web import core
    from tests.webclient import follow, post

    store.set_setting(core.SHOW_JDE, "1")
    tax_map = jde_settings.load(store).tax_map
    provinces = list(tax_map)
    meals_provinces = [p for p in jde_settings.PROVINCES if p != "QC"]
    table = {"province": provinces, "tax_area": [tax_map[p].tax_area for p in provinces],
             "code": [tax_map[p].code for p in provinces], "meals_province": meals_provinces,
             "meals_area": [" zgstnr " if p == "AB" else "" for p in meals_provinces]}  # fmt: skip
    assert "Tax areas saved." in follow(client, post(client, "/settings/jde/tax-map", table))
    assert jde_settings.load(store).meals_areas == {"AB": "ZGSTNR"}
    page = client.get("/settings/jde").text
    assert 'name="meals_area" value="ZGSTNR"' in page and 'value="QC"' not in page.split('id="meals-areas"')[1][:3000]


# --- The QST treatment an Admin saved is kept by the department's set-up (T-07) --------------------------------------


def test_use_prototype_keeps_a_qst_treatment_saved_on_the_tax_setup_page(client, store):
    """T-07: whether a company recovers the QST is its registration. The department's set-up (``use_prototype``)
    keeps the QST in the expense only when no one chose it on GL accounts & tax (D-373): a QST-registered company's
    recoverable QST is kept, and its QC invoices on the shared GST-only area are then held until Quebec has an area
    that holds the QST. The sample set-up is no one's choice: the set-up still keeps the QST in the expense."""
    from ap_coder.core.store import load_sample_setup
    from tests.webclient import PAGE, follow

    load_sample_setup(store, cost_centers=False)
    jde_prototype.use_prototype(store)
    assert store.tax_treatments()["QST"].treatment == "expense_to_line"
    gl = store.list_accounts("gl_accounts")[0]["code"]
    form = {f"treatment_{t}": "recoverable" for t in ("GST", "HST", "QST", "PST", "OTHER")}
    form |= {f"gl_{t}": gl for t in ("GST", "HST", "QST", "PST", "OTHER")}
    follow(client, client.post("/accounts/tax", data=form, headers=PAGE))
    jde_prototype.use_prototype(store)
    assert (store.tax_treatments()["QST"].treatment, store.tax_treatments()["QST"].gl_code) == ("recoverable", gl)


def ns_meals_areas(*meals_rows):
    """The made-up company (``company``) with ZNSH's rate change and Nova Scotia's meals on ZNSHNR, loaded as
    ``meals_rows`` (effective, expired, HST rate)."""
    js = company(meals_areas={"NS": "ZNSHNR"})
    js.tax_areas = f4008(*SUITE_F4008, *(("ZNSHNR", start, end, [rate, 0, 50], 3) for start, end, rate in meals_rows))
    return js


def test_a_meals_area_at_another_rate_than_the_regular_area_is_held_not_keyed_on_it():
    """B-3145: a meals area whose row in force on the invoice date is not the regular area's rate (NS's meals area
    left at 15% after ZNSH's change to 14%) would have JD Edwards work the meals' tax out at the old rate: held
    (JDE_TAX_RATE), saying both areas' rates and what to do; brought up to date, it is keyed on it."""
    from ap_coder.erp import jde_review

    inv = meals([line(1, 340.0, "6510", taxes=["HST"])], [tl("HST", "NS", 0.14, 340.0, 47.6)], province="NS")
    inv["final_output"]["invoice_date"] = "2025-06-10"
    stale = ns_meals_areas(("2010-07-01", "", 15))
    said = " ".join(held(inv, stale))
    assert "meals tax area ZNSHNR is 15% on 2025-06-10" in said and "ZNSH is 14%" in said, said
    assert not_keyed(inv, stale) == held(inv, stale)
    found = jde_review.voucher_findings(inv["final_output"], stale, SUPPLIER)
    assert [(sev, code) for sev, code, _m, _l in found] == [("error", "JDE_TAX_RATE")], found
    fresh = ns_meals_areas(("2010-07-01", "2025-03-31", 15), ("2025-04-01", "", 14))
    assert nr_sent(inv, fresh) == ("V", "ZNSHNR", (None, 34000, 0, 4760), 2380, None, 36380)


def test_the_note_of_a_rate_no_area_has_names_the_meals_area_the_voucher_is_keyed_on():
    """B-3145: a meals invoice at a rate no area has (6% on Alberta's 5%) is keyed on the meals area: the note names
    it, not the regular area it is no longer on."""
    inv = meals([line(1, 260.0, "6510", taxes=["GST"])], [tl("GST", "", 0.06, 260.0, 15.6)])
    voucher = keyed(inv, nr())
    assert voucher.tax_area == "ZGSTNR"
    note = next(n for n in voucher.notes if n.startswith("The tax on the pay item is 6%"))
    assert "but tax area ZGSTNR is 5% on 2026-05-01" in note, note


def test_the_tax_areas_card_offers_the_areas_jd_edwards_tax_areas_hold_and_sets_none_alone(client, store):
    """D-383: with JD Edwards' tax areas loaded, the tax areas card offers, one click each into its box, the areas
    that can be each setting: a GST-only area (one 5% line), a province's meals area (its one federal tax at the
    province's rate, 50% on a VAT Expense line, D-343) and a PST use tax area (one line at its PST rate). Nothing is
    set until the person saves; without F4008 loaded nothing is offered."""
    import json

    from ap_coder.web import core

    store.set_setting(core.SHOW_JDE, "1")
    page = client.get("/settings/jde").text
    assert "data-fill-area" not in page
    rows = (*SUITE_F4008, ("ZONHNR", "2010-07-01", "", [13, 0, 50], 3), ("ZSKUSE", "2017-03-23", "", [6], 0))
    store.set_setting(jde_settings.TAX_AREAS_SETTING, json.dumps(f4008(*rows)))
    page = client.get("/settings/jde").text

    def offered(into):
        return re.findall(rf'data-fill-into="{into}" data-fill-area="([A-Z0-9]+)"', page)

    assert offered("gst-only-area") == ["ZGST"]
    assert offered("meals-area-AB") == offered("meals-area-YT") == ["ZGSTNR"]
    assert offered("meals-area-ON") == ["ZONHNR"] and offered("meals-area-NS") == []
    assert offered("use-area-BC") == ["ZBCUSE"] and offered("use-area-SK") == ["ZSKUSE"]
    assert 'id="gst-only-area"' in page and 'id="meals-area-AB"' in page and 'id="use-area-BC"' in page
    js = jde_settings.load(store)
    assert (js.gst_only_area, js.meals_areas, js.pst_use_tax_areas) == ("", {}, {})  # (nothing set alone)


def test_the_tax_areas_card_of_a_table_of_5000_areas_is_worked_out_in_well_under_a_second(client, store):
    """B-3159: the tax areas card's offers (D-383) were worked out area by area, the law's taxes of every province
    again for each province asked of each area: Settings → JD Edwards E1 took some 5 s to open with 5,000 areas
    loaded. Each area is worked out once now: a made-up table of 5,000 areas of the shapes a table has (one GST
    line, a province's HST, GST and PST, a meals area with its VAT Expense line, a use tax area, rates no tax has)
    opens in about 0.3 s, bounded at 1.5 s for a slow machine, and offers what the small table does."""
    import json
    import time

    from ap_coder.web import core

    shapes = ([5], [13], [15], [14], [5, 7], [7], [6], [5, 9.975], [5, 0, 50], [13, 0, 50], [8], [5, 6])
    rows = [(f"Z{n:04d}", "2008-01-01", "", shapes[n % len(shapes)], 3 if len(shapes[n % len(shapes)]) == 3 else 0)
            for n in range(5000)]  # fmt: skip
    store.set_setting(core.SHOW_JDE, "1")
    store.set_setting(jde_settings.TAX_AREAS_SETTING, json.dumps(f4008(*rows)))
    client.get("/settings/jde")  # (the page's templates read once)
    started = time.perf_counter()
    page = client.get("/settings/jde").text
    took = time.perf_counter() - started
    print(f"\nSettings → JD Edwards E1 with 5,000 tax areas loaded: {took:.2f} s")
    assert took < 1.5
    offered = re.findall(r'data-fill-into="gst-only-area" data-fill-area="([A-Z0-9]+)"', page)
    assert offered == [area for area, _e, _x, rates, _v in rows if rates == [5]]


def test_the_hold_of_a_meals_area_at_another_rate_says_which_area_is_out_of_date():
    """B-3161: a meals area and the regular area of different rates on the invoice date held the voucher saying to
    bring the meals area up to date, whichever was behind. It now says which is out of date by the law's rate on that
    day (Nova Scotia's HST, 14% from 2025-04-01): the meals area left at 15%, or the regular area left at 15% beside a
    meals area brought to 14%."""
    inv = meals([line(1, 520.0, "6510", taxes=["HST"])], [tl("HST", "NS", 0.14, 520.0, 72.8)], province="NS")
    inv["final_output"]["invoice_date"] = "2025-08-12"
    said = " ".join(held(inv, ns_meals_areas(("2010-07-01", "", 15))))
    assert "ZNSHNR is out of date (the law's rate is 14%)" in said and "Have ZNSHNR's rate brought up" in said, said
    js = company(meals_areas={"NS": "ZNSHNR"})
    rows = [r for r in SUITE_F4008 if r[0] != "ZNSH"]
    js.tax_areas = f4008(*rows, ("ZNSH", "2010-07-01", "", [15], 0), ("ZNSHNR", "2025-04-01", "", [14, 0, 50], 3))
    said = " ".join(held(inv, js))
    assert "ZNSH is out of date (the law's rate is 14%)" in said and "Have ZNSH's rate brought up" in said, said


def test_the_hold_of_an_out_of_date_regular_area_beside_a_meals_area_never_says_to_take_the_meals_area_out():
    """B-3166: with the regular area left at the rate before a change (ZNSH at 15% after Nova Scotia's HST went to
    14% on 2025-04-01) and the meals area right, the hold said to bring ZNSH up to date or take the meals area out of
    Settings; taken out, the voucher went on ZNSH at 15% with no hold. The hold now says only to bring ZNSH up to date
    and load the tax areas again, after which the voucher is keyed on the meals area at 14%. A meals area left behind
    is still offered to be taken out, and taken out the voucher goes on the regular area."""
    inv = meals([line(1, 460.0, "6510", taxes=["HST"])], [tl("HST", "NS", 0.14, 460.0, 64.4)], province="NS")
    inv["final_output"]["invoice_date"] = "2025-09-15"
    others = [r for r in SUITE_F4008 if r[0] != "ZNSH"]
    behind = company(meals_areas={"NS": "ZNSHNR"})
    behind.tax_areas = f4008(*others, ("ZNSH", "2010-07-01", "", [15], 0), ("ZNSHNR", "2025-04-01", "", [14, 0, 50], 3))
    said = " ".join(held(inv, behind))
    assert "ZNSH is out of date (the law's rate is 14%)" in said and "loaded again" in said, said
    assert "take ZNSHNR out" not in said and "Settings" not in said, said
    behind.tax_areas = f4008(*SUITE_F4008, ("ZNSHNR", "2025-04-01", "", [14, 0, 50], 3))  # (the advice followed)
    assert nr_sent(inv, behind) == ("V", "ZNSHNR", (None, 46000, 0, 6440), 3220, None, 49220)
    stale = ns_meals_areas(("2010-07-01", "", 15))
    said = " ".join(held(inv, stale))
    assert "ZNSHNR is out of date" in said and "or take ZNSHNR out of Settings → JD Edwards E1 → tax areas" in said
    stale.meals_areas = {}  # (the meals area taken out)
    assert sent(inv, stale)[:3] == ("V", "ZNSH", (None, 46000, 3220, 3220))


def test_the_areas_offered_are_the_same_whatever_the_hash_seed_when_two_taxes_share_a_rate():
    """B-3167: Saskatchewan's GST and PST were both 5% from 2008 to 2017-03-22 (T-02), so which tax a 5% line was read
    as hung on a set's order, and an area of one 5% line was offered as SK's PST use tax area under one hash seed
    and not under another. A rate two taxes of a province share is read as the first of them in ``ORDER``, the GST:
    the same offers under every seed."""
    import json
    import os
    import subprocess
    import sys
    from pathlib import Path

    code = ("import datetime as dt, json\nfrom ap_coder.erp import jde_tax_areas\n"
            "from tests.erp.test_jde_tax_areas import company, f4008\njs = company()\n"
            "js.tax_areas = f4008(('ZGST', '2008-01-01', '', [5], 0), ('ZGSTNR', '2008-01-01', '', [5, 0, 50], 3))\n"
            "print(json.dumps(jde_tax_areas.offered_areas(js, dt.date(2010, 7, 1)), sort_keys=True))")  # fmt: skip
    root = str(Path(__file__).resolve().parents[2])
    said = []
    for seed in ("0", "1"):
        env = {**os.environ, "PYTHONPATH": root, "PYTHONHASHSEED": seed}
        done = subprocess.run([sys.executable, "-c", code], env=env, cwd=root, capture_output=True, text=True,
                              timeout=120, check=True)  # fmt: skip
        said.append(json.loads(done.stdout))
    assert said[0] == said[1], said
    assert said[0]["use"] == {} and said[0]["meals"]["SK"] == ["ZGSTNR"] and said[0]["gst_only"] == ["ZGST"], said
