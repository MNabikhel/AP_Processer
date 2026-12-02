"""The tax area must fit the tax on the pay item (``erp/jde_tax_areas.py``, ``jde_voucher``): each case over both
outputs (the keying sheet, ``jde_keying.vouchers``, and the batch files, ``jde_zfiles.voucher_rows``) to the cent.
Every company, supplier and tax area here is made up; the rates are the law's (T-01, T-05, T-07, T-08, T-14). How E1
holds an area's taxes: J-04, J-05, J-39."""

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
    return coded(doc([line(1, 1000.0, taxes=["GST"], exempt=["PST"])], [tl("GST", "", 0.05, 1000.0, 50.0)],
                     prov="BC"))  # fmt: skip


# --- The GST alone on an area that holds no PST keeps the map's code ------------------------------------------------


def test_a_gst_only_invoice_on_the_prototypes_gst_only_area_keeps_code_v_with_the_gst_on_the_pay_item():
    """On the prototype's shared GST-only area there is no PST for JD Edwards to split the tax amount into, so
    the map's code V is kept with the GST on the pay item, not switched to the exempt code with the GST on a G/L line
    of its own (B-922's switch is for an area that holds the PST, B-3128)."""
    inv = bc_gst_only_exempt()
    js = prototype()
    assert sent(inv, js) == ("V", "ZGST", (None, 100000, 0, 5000), 100000)  # (VLAG blank: ATXA + ATXN + STAM)
    voucher = keyed(inv, js)
    assert (voucher.tax_code, voucher.tax_area, voucher.tax, voucher.taxable) == ("V", "ZGST", 50.0, 1000.0)
    assert [li.amount for li in voucher.lines] == [1000.0]
    assert jde_keying._check(voucher) == "1,000.00 + 50.00 = 1,050.00: balanced"
    assert not jde_voucher.accrues_use_tax(inv["final_output"], js)
    assert not jde_voucher.self_assessed_pst(inv["final_output"], js)


def test_on_an_area_that_holds_the_pst_the_gst_only_invoice_still_goes_with_the_exempt_code():
    """B-922 (a pin): ZBCGP holds the GST and the PST, so the exempt code, the GST on its own G/L line."""
    inv = bc_gst_only_exempt()
    assert sent(inv, company()) == ("E", "ZBCGP", (None, 0, 105000, 0), 105000)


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
    """Scenario 6: QC 1,000.00 + GST 50.00 + QST 99.75."""
    return coded(doc([line(1, 1000.0, taxes=["GST", "QST"])],
                     [tl("GST", "", 0.05, 1000.0, 50.0), tl("QST", "QC", 0.09975, 1000.0, 99.75)], prov="QC",
                     qst_registration_number="1234567890TQ0001"), setup)  # fmt: skip


def bc_gst_pst(setup=None):
    """Scenario 4: BC 1,000.00 + GST 50.00 + PST 70.00."""
    taxes = [tl("GST", "", 0.05, 1000.0, 50.0), tl("PST", "BC", 0.07, 1000.0, 70.0)]
    return coded(doc([line(1, 1000.0, taxes=["GST", "PST"])], taxes, prov="BC"), setup)


def held_for_the_area(inv, settings):
    """Why the voucher is held, on the batch files and the keying sheet alike, with its check code."""
    from ap_coder.erp import jde_review

    problems = held(inv, settings)
    assert problems and not_keyed(inv, settings) == problems
    codes = {f[1] for f in jde_review.voucher_findings(inv["final_output"], settings, SUPPLIER)}
    assert "JDE_TAX_AREA" in codes, codes
    return " ".join(problems)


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
    assert sent(inv, js) == ("V", "ZGST", (None, 100000, 0, 5000), 100000)
    voucher = keyed(inv, js)
    assert (voucher.tax_code, voucher.tax_area, voucher.tax, voucher.taxable) == ("V", "ZGST", 50.0, 1000.0)
    assert [li.amount for li in voucher.lines] == [1000.0]
    assert jde_keying._check(voucher) == "1,000.00 + 50.00 = 1,050.00: balanced"


def test_the_gst_alone_on_an_area_g1_would_hold_goes_to_the_gst_only_area():
    """With the setting, the two cases above: the GST alone on ZQCGQ (GST + QST) goes to ZGST under V; the QST kept in
    the expense stays in the G/L lines and the non-taxable amount (D-210)."""
    js = loaded(company(gst_only_area="ZGST"))
    assert sent(qc_gst_qst(qst_kept()), js) == ("V", "ZGST", (None, 100000, 9975, 5000), 109975)
    voucher = keyed(qc_gst_qst(qst_kept()), js)
    assert (voucher.tax_area, voucher.tax, [li.amount for li in voucher.lines]) == ("ZGST", 50.0, [1099.75])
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
    """Scenario 3: NS 1,000.00 + HST at ``rate``, dated ``day``."""
    tax = round(1000.0 * rate, 2)
    return coded(doc([line(1, 1000.0, taxes=["HST"])], [tl("HST", "NS", rate, 1000.0, tax)], prov="NS",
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
    inv = ab([line(1, 600.0, taxes=["GST"]), line(2, 400.0, taxes=["GST"])], [tl("GST", "", 0.05, 1000.0, 50.0)])
    files = ("V", "ZGST", (None, 100000, 0, 5000), 100000)
    assert both(inv, company()) == (
        files,
        ("V", "ZGST", 50.0, 1000.0, [600.0, 400.0], "1,000.00 + 50.00 = 1,050.00: balanced"),
    )


@pytest.mark.parametrize(("day", "rate", "tax"), [("2025-03-10", 0.15, 15000), ("2025-04-20", 0.14, 14000)])
def test_pin_nova_scotia_either_side_of_the_rate_change(day, rate, tax):
    """T-01: 15% until 31 March 2025, 14% from 1 April, each on ZNSH, with F4008's two rows loaded too."""
    for js in (company(), loaded(company())):
        check = f"1,000.00 + {tax / 100:,.2f} = {1000 + tax / 100:,.2f}: balanced"
        files = ("V", "ZNSH", (None, 100000, 0, tax), 100000)
        assert both(ns_hst(day, rate), js) == (files, ("V", "ZNSH", tax / 100, 1000.0, [1000.0], check))


def test_pin_british_columbia_gst_and_pst_under_code_c():
    """J-32: under C the tax amount is the GST and the PST, the G/L lines the goods and the PST (Oracle's C)."""
    for js in (company(), loaded(company())):
        files = ("C", "ZBCGP", (None, 100000, 0, 12000), 107000)
        sheet = ("C", "ZBCGP", 120.0, 1000.0, [1070.0], "1,070.00 + 50.00 = 1,120.00: balanced")
        assert both(bc_gst_pst(), js) == (files, sheet)


def test_pin_the_prototypes_code_b_on_its_gst_only_area():
    """B-2343: B on the shared ZGST accrues nothing: the tax amount the GST, the PST self-assessed from the
    report."""
    from tests.erp.test_jde_tax_posting import bc_gst_only

    js = prototype()
    js.tax_map["BC"] = jde_settings.TaxArea("ZGST", "B")
    files = ("B", "ZGST", (None, 400000, 0, 20000), 400000)
    sheet = ("B", "ZGST", 200.0, 4000.0, [2400.0, 1600.0], "4,000.00 + 200.00 = 4,200.00: balanced")
    assert both(bc_gst_only(), js) == (files, sheet)
    assert "book it from AP Coder's Self-assessment report" in keyed(bc_gst_only(), js).notes[-1]


def test_pin_quebec_gst_and_qst_recovered():
    for js in (company(), loaded(company())):
        files = ("V", "ZQCGQ", (None, 100000, 0, 14975), 100000)
        sheet = ("V", "ZQCGQ", 149.75, 1000.0, [1000.0], "1,000.00 + 149.75 = 1,149.75: balanced")
        assert both(qc_gst_qst(), js) == (files, sheet)


def test_pin_the_prototype_keeps_the_qst_in_the_expense_on_its_gst_only_area():
    """D-210: the QST in the G/L line and the non-taxable amount, the GST alone on the pay item."""
    for js in (prototype(), loaded(prototype())):
        inv = qc_gst_qst(qst_kept())
        files = ("V", "ZGST", (None, 100000, 9975, 5000), 109975)
        sheet = ("V", "ZGST", 50.0, 1000.0, [1099.75], "1,099.75 + 50.00 = 1,149.75: balanced")
        assert both(inv, js) == (files, sheet)
        assert any("QST" in n and "99.75" in n for n in keyed(inv, js).notes)


def test_pin_meals_keep_half_the_gst_in_the_expense_on_the_regular_area():
    """T-05, D-90: the tax amount the half claimable, the other half in the meals line and the non-taxable
    amount."""
    from tests.erp.test_jde_gl_mode import _setup

    inv = ab([line(1, 320.0, "6510", taxes=["GST"])], [tl("GST", "", 0.05, 320.0, 16.0)], _setup(meals=("6510",)))
    files = ("V", "ZGST", (None, 32000, 800, 800), 32800)
    assert both(inv, company()) == (files, ("V", "ZGST", 8.0, 320.0, [328.0], "328.00 + 8.00 = 336.00: balanced"))


def test_pin_a_taxed_and_an_exempt_line():
    inv = ab([line(1, 1000.0, taxes=["GST"]), line(2, 300.0, status="exempt")], [tl("GST", "", 0.05, 1000.0, 50.0)])
    files = ("V", "ZGST", (None, 100000, 30000, 5000), 130000)
    sheet = ("V", "ZGST", 50.0, 1000.0, [1000.0, 300.0], "1,300.00 + 50.00 = 1,350.00: balanced")
    assert both(inv, company()) == (files, sheet)


def test_pin_the_gst_alone_on_an_area_that_holds_the_pst_without_a_gst_only_area():
    """B-922: the exempt code on ZBCGP, the GST on its own G/L line: the full credit kept."""
    for js in (company(), loaded(company())):
        (code, area, amounts, total), sheet = both(bc_gst_only_exempt(), js)
        assert (code, area, amounts, total) == ("E", "ZBCGP", (None, 0, 105000, 0), 105000)
        assert sheet[:4] == ("E", "ZBCGP", None, None) and sum(sheet[4]) == 1050.0


# --- G2 (JDE_TAX_RATE): the tax on the pay item is not its area's rate, but another's -------------------------------


def held_for_the_rate(inv, settings):
    """Why the voucher is held for its tax's rate, on the batch files and the keying sheet alike: JDE_TAX_RATE."""
    from ap_coder.erp import jde_review

    problems = held(inv, settings)
    assert problems and not_keyed(inv, settings) == problems
    found = jde_review.voucher_findings(inv["final_output"], settings, SUPPLIER)
    assert [(sev, code) for sev, code, _m, _l in found] == [("error", "JDE_TAX_RATE")], found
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
        said = held_for_the_rate(ns_hst("2025-04-20", 0.15), js)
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
    the 50% rule: VLNRTA 9.44, the sum of each meals line's half (8.00 + 1.44). Given here as a taxed meals line,
    as it is once the reading takes a gratuity the bill taxes as a taxed line."""
    inv = meals([line(1, 320.0, "6510", taxes=["GST"]), line(2, 57.6, "6510", taxes=["GST"],
                                                              desc="Service charge 18% (party of 8)")],
                [tl("GST", "", 0.05, 377.6, 18.88)])  # fmt: skip
    assert nr_sent(inv, nr()) == ("V", "ZGSTNR", (None, 37760, 0, 1888), 944, None, 38704)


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
