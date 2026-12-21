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


def hundreds_of_areas():
    """A made-up F4008 export of 600 tax areas under JD Edwards' own column names, the flag of all five lines with
    them: hundreds of GST-only and Ontario HST areas (the first 30 GST-only ones with two or three dated rows at the
    same rate), 11 areas at 15% (some naming their province in English, French or by its code, some naming none), Nova
    Scotia's with its change to 14% on 2025-04-01 (T-01), the GST and PST areas of BC, MB (8% to 2019-06-30, then 7%),
    SK and QC, a BC area of the GST and 8% (a stay's PST, T-22), a PST use tax area, meals areas keeping 50% on line 3
    marked R (J-04), and an area at half the GST's rate with no mark."""
    out = []

    def row(area, words, rates, start="2013-04-01", end="2040-12-31", marks=()):
        record = {"TATXA1": area, "TATAXA": words, "TAEFTJ": start, "TAEFDJ": end}
        for n in range(1, 6):
            rate = rates[n - 1] if n <= len(rates) else None
            record[f"TATA{n}"], record[f"TATXR{n}"] = (f"AUTH{n}", rate) if rate is not None else (None, None)
            record[f"TATT{n}"] = "R" if n in marks else None
        out.append(record)

    for n in range(330):  # (GST-only areas: the first 30 with rows by date)
        if n < 30:
            row(f"ZG{n:03d}", f"GST only district {n}", [5], "2013-04-01", "2019-12-31")
            row(f"ZG{n:03d}", f"GST only district {n}", [5], "2020-01-01", "2024-12-31" if n % 2 else "2040-12-31")
            if n % 2:
                row(f"ZG{n:03d}", f"GST only district {n}", [5], "2025-01-01", "2040-12-31")
        else:
            row(f"ZG{n:03d}", f"GST only district {n}", [5])
    for n in range(249):
        row(f"ZO{n:03d}", f"Ontario HST zone {n}", [13])
    for area, words in (("ZNB1", "New Brunswick HST"), ("ZNB2", "TVH Nouveau-Brunswick"), ("ZNL1", "NL HST"),
                        ("ZNL2", "Newfoundland and Labrador HST"), ("ZPE1", "Prince Edward Island HST"),
                        ("ZPE2", "TVH Île-du-Prince-Édouard"), ("ZPE3", "PE harmonized"),
                        *((f"ZH{n}", f"Harmonized sales tax {n}") for n in range(4))):  # fmt: skip
        row(area, words, [15], "2016-07-01")
    row("ZNSH", "Nova Scotia HST", [15], "2010-07-01", "2025-03-31")
    row("ZNSH", "Nova Scotia HST", [14], "2025-04-01")
    row("ZBCGP", "British Columbia GST and PST", [5, 7])
    row("ZBCACC", "BC accommodation GST and PST", [5, 8])
    row("ZBCUSE", "BC PST self-assessed", [7])
    row("ZMBGP", "Manitoba GST and RST", [5, 8], "2013-07-01", "2019-06-30")
    row("ZMBGP", "Manitoba GST and RST", [5, 7], "2019-07-01")
    row("ZSKGP", "Saskatchewan GST and PST", [5, 6], "2017-03-23")
    row("ZQCGQ", "Quebec GST and QST", [5, 9.975])
    row("ZGSTNR", "GST meals half not recoverable", [5, 0, 50], marks=(3,))
    row("ZONHNR", "Ontario HST meals", [13, 0, 50], marks=(3,))
    row("ZGSTH", "GST meals half", [2.5])
    assert len({r["TATXA1"] for r in out}) == 600
    return out


def loaded_areas(records):
    """``records`` (F4008's, JD Edwards' column names) as loaded (``tax_area_table``)."""
    from ap_coder.core.headers import match_columns

    columns = match_columns(list(dict.fromkeys(k for r in records for k in r)), jde_settings.TAX_AREA_ALIASES)
    table, left = jde_settings.tax_area_table(records, columns)
    assert left == 0
    return table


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
    """With F4008 loaded the area's own rows say what it holds: ZGST loaded as GST + PST holds BC's PST, so BC's GST
    alone goes with the exempt code, the GST on a G/L line of its own, as on any area that holds the PST (B-922,
    B-3241), not under V (where JD Edwards would share it out); loaded as the GST alone, it goes under V."""
    js = prototype()
    js.tax_areas = f4008(("ZGST", "2008-01-01", "", [5, 7], 0))
    assert sent(bc_gst_only_exempt(), js) == ("E", "ZGST", (None, 0, 96600, 0), 96600)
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
    """The words of a hold say what lets the voucher go (B-3136). A pay item of Quebec's QST alone (no GST charged)
    under code V on ZQCGQ is held, as JD Edwards would share it out between the area's taxes (J-39), but a GST-only
    tax area can't take a QST: key it by hand. (A PST alone under code C goes with the exempt code, B-3201.) A GST-only
    tax area set that F4008 says holds more is the one to change."""
    inv = coded(doc([line(1, 1000.0, taxes=["QST"], exempt=["GST"])], [tl("QST", "QC", 0.09975, 1000.0, 99.75)],
                    prov="QC", qst_registration_number="1234567890TQ0001"))  # fmt: skip
    for js in (company(), loaded(company()), loaded(company(gst_only_area="ZGST"))):
        said = held_for_the_area(inv, js)
        assert "tax area ZQCGQ holds the GST and QST" in said and "is the QST only" in said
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
    """Without the setting: 5% under ZONH (13%) is the HST's federal part alone (B-3196), held to key by hand. With it,
    the voucher goes to the GST-only area
    (``test_the_gst_alone_on_an_hst_area_goes_to_the_gst_only_area_with_b2345s_note``)."""
    said = held_for_the_rate(on_supplier_gst(), company(), "TAX_RATE_BY_HAND")
    assert "the tax charged is 5% (50.00 on 1,000.00), the GST's rate: in ON, where the HST is 13% (ZONH)" in said


def test_under_code_c_a_pay_item_whose_only_tax_is_kept_in_the_expense_goes_with_the_exempt_code():
    """B-3201: under code C only the GST or the HST is recovered (J-32); a PST alone (a BC supplier not registered for
    the GST, 1,240.00 + PST 86.80) on an area that holds the GST and the PST would be shared out between them. As
    under code V (B-2150), it goes with the exempt code, all of it non-taxable, the PST in the G/L lines, on the
    keying sheet and the batch files alike, F4008 loaded or not."""
    inv = coded(doc([line(1, 1240.0, taxes=["PST"])], [tl("PST", "BC", 0.07, 1240.0, 86.80)], prov="BC",
                    gst_hst_registration_number=""))  # fmt: skip
    for js in (company(), loaded(company())):
        assert sent(inv, js) == ("E", "ZBCGP", (None, 0, 132680, 0), 132680)
        voucher = keyed(inv, js)
        assert (voucher.tax_code, voucher.tax, sum(li.amount for li in voucher.lines)) == ("E", None, 1326.80)


def on_books(kind="HST"):
    """B-3196: Ontario, 8 printed manuals 596.00 and a tax of 29.80, 5%: the federal part of the HST alone, its
    provincial part rebated at the point of sale (CRA GI-065), printed as ``kind``."""
    return coded(doc([line(1, 596.0, taxes=[kind], desc="Printed manuals x 8")],
                     [tl(kind, "ON" if kind == "HST" else "", 0.05, 596.0, 29.80)], prov="ON"))  # fmt: skip


@pytest.mark.parametrize("kind", ["HST", "GST"])
def test_a_tax_at_the_gsts_rate_in_an_hst_province_is_the_federal_part_alone(kind):
    """B-3196: a 5% tax in Ontario, however its line is called, is the GST: the HST's federal part alone, as on printed
    books whose provincial part the supplier rebates at the point of sale (T-25). With a GST-only tax area set it
    goes there under code V; without one it is held to key by hand (approved anyway with a reason), its words naming
    the rebate, never an error that can't be approved."""
    js = company(gst_only_area="ZGST")
    assert sent(on_books(kind), js) == ("V", "ZGST", (None, 59600, 0, 2980), 59600)
    for js in (company(), loaded(company())):
        said = held_for_the_rate(on_books(kind), js, "TAX_RATE_BY_HAND")
        assert "the tax charged is 5% (29.80 on 596.00), the GST's rate" in said, said
        assert "rebated at the point of sale" in said and "key this voucher by hand" in said
        assert "if not, check the ship-to" in said


def test_a_meal_taxed_at_the_gsts_rate_in_an_hst_province_stays_on_the_gst_only_area_with_its_half_kept():
    """B-3243: B-3196 moved a 5% tax called HST on Ontario meals to the GST-only area as the HST's federal part alone
    (T-25), and the meals tax area of Ontario (13%, half kept) then took it with nothing said: JD Edwards would work
    13% out on the taxable amount. It stays on the GST-only area, as the same meal with its tax called GST does: half
    its tax claimed, the other half in the G/L line and the non-taxable amount (T-05). A meal at Ontario's 13% still
    goes on the meals area."""
    js = loaded(company(gst_only_area="ZGST", meals_areas={"ON": "ZONHNR"}))
    js.tax_areas.update(f4008(("ZONHNR", "2010-07-01", "", [13, 0, 50], 3)))
    snack = [line(1, 14.60, "6510", taxes=["HST"], desc="Muffins and juice")]
    for kind in ("HST", "GST"):
        inv = meals(snack, [tl(kind, "ON" if kind == "HST" else "", 0.05, 14.60, 0.73)], province="ON")
        assert sent(inv, js) == ("V", "ZGST", (None, 1460, 37, 36), 1497), kind  # (0.73: 0.36 claimed, 0.37 kept)
    full = meals(snack, [tl("HST", "ON", 0.13, 14.60, 1.90)], province="ON")
    (header,), _dist, _ = rows(full, js)
    assert (header["VLTXA1"], header["VLSTAM"], header["VLNRTA"]) == ("ZONHNR", 190, 95)


def test_a_tax_rounded_line_by_line_is_the_areas_rate_and_a_few_cents_off_are_said_in_cents():
    """B-3203: six lines of 15,000.30 with the GST worked out on each, 750.02 (750.015 half up), 4,500.12, where 5% of
    90,001.80 is 4,500.09: a cent of rounding a line carrying the tax, so nothing is said. A tax a few cents off its
    area's rate whose percent prints as the area's (10,000.05 on 200,000.00) is said in cents, not as "5%, but tax
    area ZGST is 5%"."""
    from ap_coder.erp import jde_review

    by_line = ab([line(n, 15000.30, taxes=["GST"]) for n in range(1, 7)], [tl("GST", "", 0.05, 90001.80, 4500.12)])
    assert sent(by_line, company()) == ("V", "ZGST", (None, 9000180, 0, 450012), 9000180)
    assert jde_review.voucher_findings(by_line["final_output"], company(), SUPPLIER) == []
    off = ab([line(1, 200000.0, taxes=["GST"])], [tl("GST", "", 0.05, 200000.0, 10000.05)])
    note = keyed(off, company()).notes[-1]
    assert note.startswith("The tax on the pay item, 10,000.05 on 200,000.00, is 0.05 more than tax area ZGST's 5% "
                           "(10,000.00) on 2026-05-01"), note  # fmt: skip


def test_a_yen_tax_a_few_yen_off_its_areas_rate_is_said_in_yen():
    """B-3208: a yen voucher's tax a few yen off its area's rate (150,004 on 3,000,000 in Alberta, where 5% is 150,000)
    is said in yen, as the voucher holds them in hundredths."""
    inv = coded(doc([line(1, 3000000.0, taxes=["GST"])], [tl("GST", "", 0.05, 3000000.0, 150004.0)], prov="AB",
                    currency="JPY"))  # fmt: skip
    note = keyed(inv, company(currencies=["JPY"])).notes[-1]
    assert note.startswith("The tax on the pay item, 150,004 on 3,000,000, is 4 more than tax area ZGST's 5% (150,000) "
                           "on 2026-05-01"), note  # fmt: skip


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


def bc_stay(day: str = "2026-03-12") -> dict:
    """A BC inn's bill for a stay, 2 nights at 186.00: GST 5% 18.60, PST at accommodation's 8% 29.76 (T-22), and a
    municipal and regional district tax of 3%, 11.16, kept in the expense."""
    return coded(doc([line(1, 372.0, "6431", ["GST", "PST"], desc="Room, 2 nights")],
                     [tl("GST", "", 0.05, 372.0, 18.60), tl("PST", "BC", 0.08, 372.0, 29.76),
                      tl("OTHER", "BC", 0.03, 372.0, 11.16)], prov="BC", vendor_name="Cedar Ridge Inn",
                     invoice_date=day))  # fmt: skip


def test_a_lawful_rate_no_area_has_is_held_to_key_by_hand():
    """B-3302: a BC stay under code C on the GST and 7% PST area: the pay item's tax is 13% (48.36 on 372.00), the PST
    at accommodation's lawful 8% (T-22), where JD Edwards works the tax out at the area's 12% (J-38, J-39). It went
    ready with a note; now it is held to key by hand, saying the rate charged, the area's and why it can be right.
    Under code B too; on the pilot's GST-only area (the PST in the expense) nothing is held. A rate the tax check
    calls wrong is still a note (``test_a_rate_no_area_has_is_a_warning_and_a_note_not_a_hold``)."""
    for js in (company(), loaded(company())):
        said = held_for_the_rate(bc_stay(), js, "TAX_RATE_BY_HAND")
        assert said == ("the tax on the pay item is 13% (48.36 on 372.00): the PST at 8% is British Columbia's rate on "
                        "accommodation, besides its general 7%, but tax area ZBCGP is 12% on 2026-03-12, and JD "
                        "Edwards works the tax out at the area's rates. Key this voucher by hand (on a tax area that "
                        "holds these rates, or with the tax as charged where JD Edwards lets it be changed), or ask "
                        "the pilot tester"), said  # fmt: skip
    code_b = company()
    code_b.tax_map["BC"] = jde_settings.TaxArea("ZBCGP", "B")
    assert any(p.startswith("the tax on the pay item is 13% (48.36 on 372.00): the PST at 8%")
               for p in held(bc_stay(), code_b))  # fmt: skip
    simple = keyed(bc_stay(), prototype())
    assert (simple.tax_area, simple.tax) == ("ZGST", 18.60) and not any("13%" in n for n in simple.notes)


def test_a_bc_stay_at_8_percent_is_held_naming_the_one_loaded_area_of_the_gst_and_8_percent_to_key_it_on():
    """B-3371: with an area of the GST and 8% loaded beside BC's GST and 7% PST area (a stay's PST, T-22), the fill
    never takes it for BC's own row, and a BC stay charged the PST at 8% is still held to key by hand (B-3302), its
    words (on the keying sheet's Not ready list too) now naming that area to key it on when it is the only loaded area
    of those rates in force that day and its description names BC or a stay. Two such areas, or one whose description
    names neither: the words stay as they were."""
    import datetime as dt

    from ap_coder.erp import jde_tax_areas

    js = loaded(company())
    js.tax_areas.update(f4008(("ZBCACC", "2013-04-01", "", [5, 8], 0)))
    js.tax_areas["ZBCACC"]["description"] = "Hotel rooms GST and PST"
    js.tax_areas["ZBCGP"]["description"] = "British Columbia GST and PST"
    assert jde_tax_areas.province_offers(js, dt.date(2026, 3, 12))["BC"] == ["ZBCGP"]
    simple = prototype()
    simple.tax_areas = js.tax_areas
    assert jde_tax_areas.filled_from_jde(simple, False, dt.date(2026, 3, 12)).tax_map["BC"] == "ZBCGP"
    said = held_for_the_rate(bc_stay(), js, "TAX_RATE_BY_HAND")
    assert said == ("the tax on the pay item is 13% (48.36 on 372.00): the PST at 8% is British Columbia's rate on "
                    "accommodation, besides its general 7%, but tax area ZBCGP is 12% on 2026-03-12, and JD Edwards "
                    "works the tax out at the area's rates. Key this voucher by hand on tax area ZBCACC (Hotel rooms "
                    "GST and PST), the one of JD Edwards' tax areas as loaded at these rates, or ask the pilot "
                    "tester"), said  # fmt: skip
    js.tax_areas["ZBCACC"]["description"] = "GST and PST 13"
    assert "on tax area ZBCACC" not in held_for_the_rate(bc_stay(), js, "TAX_RATE_BY_HAND")
    js.tax_areas["ZBCACC"]["description"] = "BC GST PST 8"
    assert "on tax area ZBCACC (BC GST PST 8)" in held_for_the_rate(bc_stay(), js, "TAX_RATE_BY_HAND")
    js.tax_areas.update(f4008(("ZBCAC2", "2013-04-01", "", [5, 8], 0)))
    js.tax_areas["ZBCAC2"]["description"] = "BC lodging"
    assert "Key this voucher by hand (on a tax area that holds these rates" in held_for_the_rate(
        bc_stay(), js, "TAX_RATE_BY_HAND")  # fmt: skip


def test_manitobas_area_is_read_at_the_row_in_force_on_the_invoice_date_before_and_after_the_2019_change():
    """B-3371 (T-02): Manitoba's RST went from 8% to 7% on 2019-07-01. An area loaded with a row of the GST and 8% to
    2019-06-30 and one of the GST and 7% from 2019-07-01: an invoice dated before the change is checked at 8% and goes
    on it, one dated after at 7%; one at 8% after the change is not the area's rate. An area left at 8% with no later
    row is held after the change (B-3329: a rate no tax has that day)."""
    js = loaded(company())
    js.tax_map["MB"] = jde_settings.TaxArea("ZMBGP", "C")
    js.tax_areas.update(f4008(("ZMBGP", "2013-07-01", "2019-06-30", [5, 8], 0), ("ZMBGP", "2019-07-01", "", [5, 7], 0)))

    def mb(day, rate):
        return coded(doc([line(1, 610.0, taxes=["GST", "PST"])], [tl("GST", "", 0.05, 610.0, 30.5),
                     tl("PST", "MB", rate, 610.0, round(610 * rate, 2))], prov="MB", invoice_date=day))  # fmt: skip

    assert sent(mb("2019-05-20", 0.08), js)[:3] == ("C", "ZMBGP", (None, 61000, 0, 7930))
    assert sent(mb("2019-08-20", 0.07), js)[:3] == ("C", "ZMBGP", (None, 61000, 0, 7320))
    assert held(mb("2019-08-20", 0.08), js)
    js.tax_areas["ZMBGP"] = f4008(("ZMBGP", "2013-07-01", "", [5, 8], 0))["ZMBGP"]
    assert sent(mb("2019-05-20", 0.08), js)[:3] == ("C", "ZMBGP", (None, 61000, 0, 7930))
    said = " ".join(held(mb("2019-08-20", 0.07), js))
    assert "tax area ZMBGP adds up to 13% in JD Edwards' tax areas as loaded, a rate no tax has on 2019-08-20" in said


def test_an_area_jd_edwards_has_with_no_row_on_the_invoice_date_is_held_to_key_by_hand():
    """B-3305 (J-75): with JD Edwards' tax areas loaded, a Nova Scotia invoice (640.00, HST 14% 89.60) on the tax
    map's ZNSH went ready on the law's rates when ZNSH has no row in force on the invoice date: JD Edwards would not
    take it. Held to key by hand, saying so, and Settings' tax areas card says a voucher on it is held; with no tax
    areas loaded nothing changes. (An area JD Edwards does not have at all is a set-up step to fix:
    ``test_an_area_jd_edwards_does_not_have_is_fixed_in_settings_not_keyed_by_hand``.)"""
    from ap_coder.erp import jde_review, jde_tax_areas

    inv = coded(doc([line(1, 640.0, taxes=["HST"])], [tl("HST", "NS", 0.14, 640.0, 89.60)], prov="NS",
                    invoice_date="2026-05-14"))  # fmt: skip
    assert sent(inv, company())[:2] == ("V", "ZNSH")
    later = loaded(company())
    later.tax_areas.update(f4008(("ZNSH", "2026-06-01", "", [14], 0)))
    said = held_for_the_area(inv, later)
    assert said == ("tax area ZNSH (NS, Settings → JD Edwards E1 → tax areas) has no row in force on 2026-05-14 in JD "
                    "Edwards' tax areas as loaded, so JD Edwards would not take it. Give NS one of JD Edwards' tax "
                    "areas in Settings (or load the tax areas again), or key it by hand"), said  # fmt: skip
    found = jde_review.voucher_findings(inv["final_output"], later, SUPPLIER)
    assert [code for _s, code, _m, _l in found] == ["TAX_AREA_BY_HAND"], found
    gone = loaded(company())
    gone.tax_areas.pop("ZNSH")
    card = jde_tax_areas.areas_compared(gone.tax_areas, gone)
    assert any(c.startswith("NS: the tax area ZNSH in Settings is not one of JD Edwards' tax areas") for c in card)


def test_an_area_jd_edwards_does_not_have_is_fixed_in_settings_not_keyed_by_hand():
    """B-3332: on the first day with JD Edwards' tax areas loaded, every voucher on a tax map's area JD Edwards does
    not have was held to key by hand (TAX_AREA_BY_HAND, B-3305), its words "or key it by hand": approved anyway and
    keyed, then the map put right, it went out again. Such an area is a set-up step: an error to fix first, never
    approved anyway (JDE_TAX_AREA), its words, its help and the tax areas card saying what to do in order."""
    from ap_coder.erp import jde_review, jde_tax_areas
    from ap_coder.ops.help import CHECKS

    inv = coded(doc([line(1, 1250.0, taxes=["HST"])], [tl("HST", "NS", 0.14, 1250.0, 175.0)], prov="NS",
                    invoice_date="2026-09-03"))  # fmt: skip
    gone = loaded(company())
    gone.tax_areas.pop("ZNSH")
    said = " ".join(held(inv, gone))
    assert said == ("tax area ZNSH (NS, Settings → JD Edwards E1 → tax areas) is not one of JD Edwards' tax areas as "
                    "loaded, so JD Edwards would not take it. Fix the tax areas first: Settings → JD Edwards E1 → Use "
                    "JD Edwards' tax areas, choose NS's area and code, then Save the tax areas (or ask the pilot "
                    "tester); the invoice then goes as any other"), said  # fmt: skip
    assert not_keyed(inv, gone) == [said]
    found = jde_review.voucher_findings(inv["final_output"], gone, SUPPLIER)
    assert [(s, code) for s, code, _m, _l in found] == [("error", "JDE_TAX_AREA")], found
    assert "by hand" not in found[0][2]
    card = jde_tax_areas.areas_compared(gone.tax_areas, gone)
    assert ("NS: the tax area ZNSH in Settings is not one of JD Edwards' tax areas: a voucher on it is held until NS "
            "is given one of them (Use JD Edwards' tax areas, then Save the tax areas)." in card), card  # fmt: skip
    help_ = CHECKS["JDE_TAX_AREA"]
    assert "not one of JD Edwards' tax areas as loaded" in help_.meaning, help_.meaning
    steps = ("Use JD Edwards' tax areas", "choose", "Save the tax areas")
    at = [help_.action.find(step) for step in steps]
    assert -1 not in at and at == sorted(at), help_.action
    by_hand = CHECKS["TAX_AREA_BY_HAND"]
    assert "not one of JD Edwards' tax areas" not in by_hand.meaning + by_hand.action, by_hand
    assert "no row in force on the invoice date" in by_hand.meaning, by_hand.meaning


def test_a_gst_only_or_meals_tax_area_jd_edwards_does_not_have_names_its_own_box():
    """B-3361: Settings' GST-only tax area not among JD Edwards' tax areas as loaded, a Quebec invoice of the GST alone
    (moved there, D-368) was told to "choose QC's area and code": QC's box was right, the GST-only one was the one to
    fix. The hold, the card and the help name the GST-only tax area; a meals tax area JD Edwards does not have, which
    holds nothing back (the meals' half stays on the G/L lines), is said on the card under its own box too."""
    from ap_coder.erp import jde_tax_areas
    from ap_coder.ops.help import CHECKS
    from tests.erp.test_jde_gl_mode import _setup

    inv = coded(doc([line(1, 640.0, taxes=["GST"], exempt=["QST"])], [tl("GST", "", 0.05, 640.0, 32.0)], prov="QC",
                    qst_registration_number="1234567890TQ0001"))  # fmt: skip
    js = loaded(company(gst_only_area="ZGSTNR"))
    js.tax_areas.pop("ZGSTNR")
    said = " ".join(held(inv, js))
    assert said == ("the GST-only tax area ZGSTNR (the GST alone, Settings → JD Edwards E1 → tax areas) is not one of "
                    "JD Edwards' tax areas as loaded, so JD Edwards would not take it. Fix the tax areas first: "
                    "Settings → JD Edwards E1 → Use JD Edwards' tax areas, choose the GST-only tax area, then Save the "
                    "tax areas (or ask the pilot tester); the invoice then goes as any other"), said  # fmt: skip
    js.meals_areas = {"ON": "ZONX"}
    card = jde_tax_areas.areas_compared(js.tax_areas, js)
    assert ("The GST-only tax area ZGSTNR in Settings is not one of JD Edwards' tax areas: a voucher of the GST alone "
            "on it is held until the GST-only tax area is given one of them (Use JD Edwards' tax areas, then Save the "
            "tax areas)." in card), card  # fmt: skip
    assert ("ON: the meals tax area ZONX in Settings is not one of JD Edwards' tax areas: an invoice all of meals goes "
            "on ON's tax area, the half not claimable on its G/L lines, until the ON meals tax area is given one of "
            "them (Use JD Edwards' tax areas, then Save the tax areas)." in card), card  # fmt: skip
    meals = coded(doc([line(1, 180.0, "6510", taxes=["HST"])], [tl("HST", "ON", 0.13, 180.0, 23.4)], prov="ON"),
                  _setup(meals=("6510",)))  # fmt: skip
    assert held(meals, js) == [] and rows(meals, js)[0][0]["VLTXA1"] == "ZONH"
    assert "the GST-only tax area for the GST alone" in CHECKS["JDE_TAX_AREA"].meaning
    assert "and the GST-only tax area" in CHECKS["JDE_TAX_AREA"].action


def test_the_help_of_a_tax_area_keyed_by_hand_says_an_area_jd_edwards_does_not_have():
    """B-3313: a voucher on a tax area JD Edwards' loaded tax areas don't hold on its date was held (B-3305), but the
    help of its check spoke only of an area that doesn't fit its tax: it says this reason too, and what to do (an
    area JD Edwards does not have at all: JDE_TAX_AREA, B-3332; one with no row on the invoice date:
    TAX_AREA_BY_HAND)."""
    from ap_coder.ops.help import CHECKS

    said = CHECKS["JDE_TAX_AREA"]
    assert "not one of JD Edwards' tax areas as loaded" in said.meaning, said.meaning
    assert "Use JD Edwards' tax areas" in said.action, said.action
    said = CHECKS["TAX_AREA_BY_HAND"]
    assert "no row in force on the invoice date" in said.meaning, said.meaning
    assert "load the tax areas again" in said.action, said.action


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


def test_a_yen_meals_voucher_keeps_a_whole_yen_on_the_sheet_and_the_batch_files_alike():
    """B-3204: in yen, a currency of whole units, the half JD Edwards keeps of a tax of 159 yen is 80 (79.5, the half
    unit away from zero), never 79.50: the G/L line 3,260 (3,180 and 80) and 79 recovered, on the keying sheet as in
    the batch files."""
    inv = meals([line(1, 3180.0, "6510", taxes=["GST"])], [tl("GST", "", 0.05, 3180.0, 159.0)], currency="JPY")
    js = nr(currencies=["JPY"])
    (header,), dist, _ = rows(inv, js)
    assert held(inv, js) == []
    assert (header["VLTXA1"], header["VLCTAM"], header.get("VLFNRT"), [r["VNACR"] for r in dist]) == (
        "ZGSTNR", 159, 80, [3260])  # fmt: skip
    voucher = keyed(inv, js)
    assert ([li.amount for li in voucher.lines], voucher.recovered) == ([3260.0], 79.0)
    assert jde_keying._check(voucher) == "3,260.00 + 79.00 = 3,339.00: balanced"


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


def test_an_area_at_half_the_gsts_rate_with_no_vat_expense_line_is_never_a_meals_or_provinces_area():
    """B-3372 (J-04, D-343, D-372): an area of one line at 2.5%, half the GST's rate, with no line marked VAT Expense
    (a company's own way to recover half the GST on meals) is never offered or put in for a province's row, the
    GST-only or a meals box. Typed into Alberta's meals box, the card now says it is not a meals tax area and the
    meals go as without one (on ZGST, the claimable half 8.00 as the tax on 320.00); typed into Alberta's row, the
    voucher is held saying what the area is and to give Alberta its own area, not to bring its rate up to date."""
    import datetime as dt

    from ap_coder.erp import jde_tax_areas

    def with_half():
        js = nr()
        js.tax_areas.update(f4008(("ZGSTH", "2008-01-01", "", [2.5], 0)))
        return js

    js, on = with_half(), dt.date(2026, 5, 1)
    offers = jde_tax_areas.offered_areas(js, on)
    every = [a for areas in jde_tax_areas.province_offers(js, on).values() for a in areas]
    assert "ZGSTH" not in [*every, *offers["gst_only"], *(a for areas in offers["meals"].values() for a in areas)]
    simple = prototype()
    simple.tax_areas = js.tax_areas
    fill = jde_tax_areas.filled_from_jde(simple, False, on)
    assert "ZGSTH" not in [*fill.tax_map.values(), fill.gst_only, *fill.meals.values()]

    js.meals_areas = {"AB": "ZGSTH"}
    assert sent(a_meal(), js)[:3] == ("V", "ZGST", (None, 32000, 800, 800))
    said = jde_tax_areas.areas_compared(js.tax_areas, js, on=on)
    assert ("AB: the meals tax area ZGSTH holds 2.5% in JD Edwards' tax areas, half the GST's 5%, with no line marked "
            "VAT Expense: it is not a meals tax area (one rate line and a VAT Expense line of 50%), so AB's meals go "
            "on AB's own tax area with the half not claimable on the G/L lines.") in said, said  # fmt: skip

    js = with_half()
    js.tax_map["AB"] = jde_settings.TaxArea("ZGSTH", "V")
    inv = coded(doc([line(1, 410.0, taxes=["GST"])], [tl("GST", "", 0.05, 410.0, 20.5)], prov="AB"))
    said = " ".join(held(inv, js))
    assert said == ("tax area ZGSTH holds 2.5% in JD Edwards' tax areas as loaded, half the GST's 5% on 2026-05-01, "
                    "with no line marked VAT Expense (a way to recover half the GST on meals): it is not AB's own tax "
                    "area, and JD Edwards would work out 10.25 of tax on 410.00, not 20.50. Give AB its own tax area "
                    "in Settings → JD Edwards E1 → tax areas, or key it by hand"), said  # fmt: skip
    assert held(a_meal(), js)
    said = jde_tax_areas.areas_compared(js.tax_areas, js, on=on)
    assert ("AB: the tax area ZGSTH holds half the GST's rate with no line marked VAT Expense (a way to recover half "
            "the GST on meals): it is not AB's own tax area, and a voucher on it is held.") in said  # fmt: skip


def test_an_area_at_half_the_gsts_rate_is_said_as_such_under_every_code_and_in_the_gst_only_box():
    """B-3423: B-3372's words for an area at half the GST's rate with no VAT Expense line (not the province's own area,
    give it its own) were used only when one tax was worked out: typed in BC's row under code B (the PST accrued) or C
    (the GST and PST charged), and typed in the GST-only box for an Ontario invoice (the HST's federal part), the hold
    still said to bring the area's rate up to date in JD Edwards, which would break the meals set-up it is; in the
    GST-only box for a BC invoice it named BC's own area. The words are now the same whatever the code and the box,
    the box named, the figures the taxes worked out: on 760.00, 2.5% is 19.00, 5% 38.00, 12% 91.20. The tax areas
    card says it of the GST-only box too."""
    import datetime as dt

    from ap_coder.erp import jde_tax_areas
    from tests.erp.test_jde_tax_posting import bc_gst_only

    def with_half(**boxes):
        js = nr()
        js.tax_areas.update(f4008(("ZGSTH", "2008-01-01", "", [2.5], 0)))
        js.tax_map.update(boxes)
        return js

    def said(inv, js):
        return " ".join(held(inv, js))

    half = ("tax area ZGSTH holds 2.5% in JD Edwards' tax areas as loaded, half the GST's 5% on 2026-05-01, with no "
            "line marked VAT Expense (a way to recover half the GST on meals): it is not ")  # fmt: skip
    bc_row = ("BC's own tax area, and JD Edwards would work out 19.00 of tax on 760.00, not 91.20, the GST and PST at "
              "12%. Give BC its own tax area in Settings → JD Edwards E1 → tax areas, or key it by hand")  # fmt: skip
    gst_pst = coded(doc([line(1, 760.0, taxes=["GST", "PST"])], [tl("GST", "", 0.05, 760.0, 38.0),
                    tl("PST", "BC", 0.07, 760.0, 53.2)], prov="BC"))  # fmt: skip
    assert said(bc_gst_only((760.0,)), with_half(BC=jde_settings.TaxArea("ZGSTH", "B"))) == half + bc_row
    assert said(gst_pst, with_half(BC=jde_settings.TaxArea("ZGSTH", "C"))) == half + bc_row

    box = ("a GST-only tax area, and JD Edwards would work out 19.00 of tax on 760.00, not 38.00. Give the GST-only "
           "tax area in Settings → JD Edwards E1 → tax areas an area of the GST alone at its rate, or key it by "
           "hand")  # fmt: skip
    js = with_half()
    js.gst_only_area = "ZGSTH"
    exempt = coded(doc([line(1, 760.0, taxes=["GST"], exempt=["PST"])], [tl("GST", "", 0.05, 760.0, 38.0)], prov="BC"))
    federal = coded(doc([line(1, 760.0, taxes=["GST"])], [tl("GST", "", 0.05, 760.0, 38.0)], prov="ON"))
    assert said(exempt, js) == half + box
    assert said(federal, js) == half + box
    card = jde_tax_areas.areas_compared(js.tax_areas, js, on=dt.date(2026, 5, 1))
    assert ("The GST-only tax area ZGSTH holds half the GST's rate with no line marked VAT Expense (a way to recover "
            "half the GST on meals): it is not a GST-only tax area, and a voucher on it is held.") in card, (
        card)  # fmt: skip

    js = with_half(AB=jde_settings.TaxArea("ZGSTH", "V"))  # (one tax worked out: B-3372's words, as they were)
    inv = coded(doc([line(1, 760.0, taxes=["GST"])], [tl("GST", "", 0.05, 760.0, 38.0)], prov="AB"))
    assert said(inv, js) == half + ("AB's own tax area, and JD Edwards would work out 19.00 of tax on 760.00, not "
                                    "38.00. Give AB its own tax area in Settings → JD Edwards E1 → tax areas, or key "
                                    "it by hand")  # fmt: skip


def test_the_tax_areas_card_says_a_thing_of_an_area_once_naming_the_provinces_whose_rows_hold_it():
    """B-3447: the tax areas card said what it found of an area once for each province's row holding it: one GST-only
    area in eight rows at half the GST's rate gave eight "adds up to 2.5%" lines and eight "holds half the GST's rate"
    lines, and missing from JD Edwards' tax areas, eight "not one of JD Edwards' tax areas" lines. Each is now said
    once, naming the rows in the card's order and, where they differ, each row's taxes; an area in one row keeps its
    own sentence."""
    import datetime as dt

    from ap_coder.erp import jde_tax_areas

    on = dt.date(2026, 9, 14)
    js = prototype()
    js.tax_areas = f4008(*[r for r in SUITE_F4008 if r[0] != "ZGST"], ("ZGST", "2008-01-01", "", [2.5], 0))
    js.tax_map["ON"] = jde_settings.TaxArea("ZONH", "V")
    rows = "AB, BC, MB, NT, NU, QC, SK and YT"
    said = [line for line in jde_tax_areas.areas_compared(js.tax_areas, js, on=on) if "ZGST" in line or "ON" in line]
    assert said == [
        f"{rows}: the tax area ZGST adds up to 2.5% in JD Edwards, and their taxes to 5% (AB, NT, NU and YT), 12% "
        "(BC and MB), 14.975% (QC) and 11% (SK).",
        f"{rows}: the tax area ZGST holds half the GST's rate with no line marked VAT Expense (a way to recover half "
        "the GST on meals): it is not their own tax area, and a voucher on it is held.",
    ], said

    js.tax_areas = f4008(*[r for r in SUITE_F4008 if r[0] != "ZGST"])
    js.tax_map.update(BC=jde_settings.TaxArea("ZBCGP", "C"), QC=jde_settings.TaxArea("ZQCGQ", "V"))
    js.tax_map.update(MB=jde_settings.TaxArea("ZMBX", "V"))
    said = jde_tax_areas.areas_compared(js.tax_areas, js, on=on)
    assert said[:2] == [
        "AB, NT, NU, SK and YT: the tax area ZGST in Settings is not one of JD Edwards' tax areas: a voucher on it is "
        "held until each is given one of them (Use JD Edwards' tax areas, then Save the tax areas).",
        "MB: the tax area ZMBX in Settings is not one of JD Edwards' tax areas: a voucher on it is held until MB is "
        "given one of them (Use JD Edwards' tax areas, then Save the tax areas).",
    ], said
    js.tax_areas["ZGST"] = f4008(("ZGST", "2008-01-01", "", [11], 0))["ZGST"]  # (SK's 11%: AB's and three more 5%)
    assert [line for line in jde_tax_areas.areas_compared(js.tax_areas, js, on=on) if "ZGST" in line] == [
        "AB, NT, NU and YT: the tax area ZGST adds up to 11% in JD Edwards, and their taxes to 5%."
    ]
    js.tax_areas["ZGST"] = f4008(("ZGST", "2008-01-01", "", [5], 0))["ZGST"]  # (in one row: its own sentence)
    assert [line for line in jde_tax_areas.areas_compared(js.tax_areas, js, on=on) if "ZGST" in line] == [
        "SK: the tax area ZGST adds up to 5% in JD Edwards, and SK's taxes to 11%."
    ]


def test_a_vat_expense_mark_on_line_1_or_2_or_of_another_value_is_said_and_a_voucher_on_the_area_is_held():
    """B-3373 (J-04, J-80): JD Edwards lets only lines 3 to 5 of a tax area be marked VAT Expense, and Oracle does not
    say what a mark on line 1 or 2 would mean. The flag columns of all five lines are now taken (TT1 to TT5 and the
    grid's titles; asked for by the import spec, its blank template and the build sheet). An area marked on line 1
    or 2, or with a mark other than R, Y, 1 or blank, was read as a full tax (lines 1 and 2 were never read); now it is
    said as one AP Coder can't read, never offered, and a voucher on it is held to key by hand. Lines 3 to 5 marked R
    are read as before."""
    import datetime as dt

    from ap_coder.bench import jde_exports
    from ap_coder.erp import import_specs, jde_tax_areas

    def area(code, rates, marks):
        record = {"TATXA1": code, "TATAXA": f"Made-up {code}", "TAEFTJ": "2013-04-01", "TAEFDJ": "2040-12-31"}
        for n in range(1, 6):
            record[f"TATXR{n}"] = rates[n - 1] if n <= len(rates) else None
            record[f"TATT{n}"] = marks.get(n)
        return record

    on = dt.date(2026, 5, 1)
    table = loaded_areas([area("ZGST", [5], {}), area("ZGSTNR", [5, 0, 50], {3: "R"}), area("ZONE", [5], {1: "R"}),
                          area("ZTWO", [5, 50], {2: "Y"}), area("ZODD", [5, 0, 50], {3: "X"})])  # fmt: skip
    assert [jde_settings.area_in_force(table[a], on).get("unread") for a in ("ZGST", "ZGSTNR")] == [None, None]
    assert [jde_settings.area_in_force(table[a], on)["unread"] for a in ("ZONE", "ZTWO", "ZODD")] == [
        [[1, "R"]], [[2, "Y"]], [[3, "X"]]]  # fmt: skip
    js = company()
    js.tax_areas = {**f4008(*SUITE_F4008), **table}
    assert jde_tax_areas.area_taxes("ZONE", "AB", on, js) is None
    offered = [a for areas in jde_tax_areas.province_offers(js, on).values() for a in areas]
    assert "ZONE" not in offered and "ZTWO" not in offered and "ZGST" in offered
    said = jde_tax_areas.areas_compared(js.tax_areas, js, on=on)
    assert ("ZODD, ZONE, ZTWO: a line of each is marked VAT Expense where AP Coder can't read it (line 1 or 2, which "
            "JD Edwards lets only lines 3 to 5 be, or a mark other than R, Y, 1 or blank): a voucher on any of them "
            "is held to key by hand.") in said, said  # fmt: skip

    js.tax_map["AB"] = jde_settings.TaxArea("ZONE", "V")
    inv = coded(doc([line(1, 410.0, taxes=["GST"])], [tl("GST", "", 0.05, 410.0, 20.5)], prov="AB"))
    assert " ".join(held(inv, js)) == (
        "tax area ZONE has line 1 marked VAT Expense (R) in JD Edwards' tax areas as loaded: JD Edwards lets only "
        "lines 3 to 5 be so marked, and what a mark there means can't be told, so the tax JD Edwards would work out "
        "on it can't be checked. Have the area looked at in JD Edwards (P4008) and the tax areas loaded again, or key "
        "it by hand")  # fmt: skip
    js.tax_map["AB"] = jde_settings.TaxArea("ZODD", "V")
    assert "has line 3 marked VAT Expense with X in JD Edwards' tax areas as loaded, not R, Y, 1 or blank" in " ".join(
        held(inv, js))  # fmt: skip

    spec = {c.field: c.header for c in import_specs.SPECS["tax_areas"].columns}
    assert [spec[f"vat_expense{n}"] for n in range(1, 6)] == [f"VAT Expense {n}" for n in range(1, 6)]
    assert [f for f, _t in jde_exports.BUILD_SHEET["tax_areas"] if f.startswith("TATT")] == [
        f"TATT{n}" for n in range(1, 6)]  # fmt: skip


def test_a_tax_a_cent_off_the_areas_rate_is_said_on_the_keying_sheet_as_one_jd_edwards_may_warn_of():
    """B-3374 (J-81): JD Edwards' tax rules (P0022) warn, or refuse, when a voucher's tax amount is not the area's
    rate of the taxable amount beyond their tolerance. A supplier's GST rounded a cent over the area's (61.74 on
    1,234.50 at 5%, 61.73) is within the cent a tax line AP Coder allows for rounding (B-3203), so it went ready with
    nothing said; the keying sheet now says JD Edwards may warn, with both figures. At the area's rate to the cent,
    nothing is said; the batch files are unchanged."""
    off = coded(doc([line(1, 1234.5, taxes=["GST"])], [tl("GST", "", 0.05, 1234.5, 61.74)], prov="AB"))
    exact = coded(doc([line(1, 1234.5, taxes=["GST"])], [tl("GST", "", 0.05, 1234.5, 61.73)], prov="AB"))
    for js in (prototype(), loaded(company())):
        notes = keyed(off, js).notes
        assert ("JD Edwards may warn that the tax is not the area's: 61.74 against 61.73 (tax area ZGST at 5% of "
                "1,234.50). The tax keyed is the GST the supplier charged; how far it may differ before JD Edwards "
                "warns or refuses is set in its tax rules (P0022): if it refuses, ask the pilot tester.") in notes, (
            notes)  # fmt: skip
        assert not any("may warn that the tax" in n for n in keyed(exact, js).notes)
        assert sent(off, js)[:3] == ("V", "ZGST", (None, 123450, 0, 6174))


def test_a_gst_and_pst_each_at_its_rate_to_the_cent_is_not_said_as_a_tax_jd_edwards_may_warn_of():
    """B-3376 (J-81): on an area of two rate lines, the GST and the PST each worked out and rounded at its own rate
    (0.70 and 0.98 on 13.95, 1.68) were said as a tax JD Edwards may warn of "against 1.67", the two rates added
    up and rounded once: about one BC invoice in four whose taxes are both right to the cent. Each line rounded at its
    own rate is as much the area's tax as the rates added up, so nothing is said; a tax that is neither (1.69: the GST
    0.71) still is."""
    js = loaded(company())

    def bc(gst):
        return coded(doc([line(1, 13.95, taxes=["GST", "PST"])], [tl("GST", "", 0.05, 13.95, gst),
                     tl("PST", "BC", 0.07, 13.95, 0.98)], prov="BC"))  # fmt: skip

    assert not any("may warn that the tax" in n for n in keyed(bc(0.70), js).notes), keyed(bc(0.70), js).notes
    assert any(n.startswith("JD Edwards may warn that the tax is not the area's: 1.69 against 1.67 (tax area ZBCGP at "
                            "12% of 13.95)") for n in keyed(bc(0.71), js).notes), keyed(bc(0.71), js).notes  # fmt: skip


def test_the_note_that_jd_edwards_may_warn_names_the_tax_keyed_and_the_areas_own_on_every_code_and_on_meals():
    """B-3421: B-3374's note that JD Edwards may warn of a tax not the area's named the tax charged and the rate of
    the taxes charged, taken before the meals' half came off and before code B's accrued PST went in: on a meal with
    no meals area it named a tax in no cell (the meals note above it already says the tax keyed is below the area's
    rate), and under code B the GST alone at 5% beside a Tax cell of the GST and PST. It now names the tax keyed and
    what JD Edwards works out on the area's whole rate, and is silent where the meals note says why. On 618.42
    taxable: 5% is 30.921 (30.92), 7% is 43.2894 (43.29), 12% is 74.2104 (74.21)."""
    from tests.erp.test_jde_tax_posting import bc_nothing_charged

    def warned(inv, js):
        said = [n for n in keyed(inv, js).notes if n.startswith("JD Edwards may warn that the tax is not the area's")]
        assert len(said) < 2, said
        return said[0].split(". The tax keyed")[0].split(": ", 1)[1] if said else None

    def ab(gst):
        return coded(doc([line(1, 618.42, taxes=["GST"])], [tl("GST", "", 0.05, 618.42, gst)], prov="AB"))

    def bc(gst, pst=None):
        taxes = [tl("GST", "", 0.05, 618.42, gst)] + ([tl("PST", "BC", 0.07, 618.42, pst)] if pst else [])
        return coded(doc([line(1, 618.42, taxes=["GST", "PST"] if pst else ["GST"])], taxes, prov="BC"))

    def meal(gst):
        return meals([line(1, 618.42, "6510", taxes=["GST"])], [tl("GST", "", 0.05, 618.42, gst)])

    js = loaded(company())
    assert warned(ab(30.93), js) == "30.93 against 30.92 (tax area ZGST at 5% of 618.42)"  # V
    assert warned(ab(30.91), js) == "30.91 against 30.92 (tax area ZGST at 5% of 618.42)"
    assert warned(ab(30.92), js) is None
    assert warned(bc(30.92, 43.30), js) == "74.22 against 74.21 (tax area ZBCGP at 12% of 618.42)"  # C
    assert warned(bc(30.92, 43.28), js) == "74.20 against 74.21 (tax area ZBCGP at 12% of 618.42)"
    assert warned(bc(30.92, 43.29), js) is None

    code_b = loaded(company())
    code_b.tax_map["BC"] = jde_settings.TaxArea("ZBCGP", "B")
    over = keyed(bc(30.93), code_b)
    assert (over.tax_code, over.tax) == ("B", 74.22)  # (the GST 30.93 and the PST accrued, 43.29)
    assert warned(bc(30.93), code_b) == "74.22 against 74.21 (tax area ZBCGP at 12% of 618.42)"
    assert warned(bc(30.91), code_b) == "74.20 against 74.21 (tax area ZBCGP at 12% of 618.42)"
    assert warned(bc(30.92), code_b) is None

    use = loaded(company(pst_use_tax_areas={"BC": "ZBCUSE"}))
    assert keyed(bc_nothing_charged((618.42,)), use).tax_code == "U"
    assert warned(bc_nothing_charged((618.42,)), use) is None  # (JD Edwards works the PST out itself)

    for gst in (30.93, 30.91, 30.92):  # no meals area: the meals note says the tax keyed is below the area's rate
        notes = keyed(meal(gst), js).notes
        assert any(n.startswith("Meals: half the tax on meals") for n in notes), notes
        assert warned(meal(gst), js) is None
    assert warned(meal(30.93), nr()) == "30.93 against 30.92 (tax area ZGSTNR at 5% of 618.42)"  # (all the tax)
    assert warned(meal(30.92), nr()) is None


def test_the_note_that_jd_edwards_may_warn_says_what_the_tax_keyed_holds_under_each_code():
    """B-3449: the note that JD Edwards may warn of a tax not the area's (B-3374, B-3421) ended "The tax keyed is the
    supplier's" under every code, though under code B the figure keyed holds the PST accrued beside the supplier's
    GST. It now says what the figure holds: the taxes the supplier charged that are keyed (the GST alone when its PST
    is kept in the expense), and under B the supplier's tax and the PST accrued, each with its amount. On 847.30
    taxable: 5% is 42.365 (42.37), 7% is 59.311 (59.31), 12% is 101.676 (101.68)."""

    def ending(inv, js):
        (said,) = [n for n in keyed(inv, js).notes if n.startswith("JD Edwards may warn that the tax is not the area")]
        return said.split(". The tax keyed is ", 1)[1].split(";")[0]

    def bc(gst, pst=None):
        taxes = [tl("GST", "", 0.05, 847.30, gst)] + ([tl("PST", "BC", 0.07, 847.30, pst)] if pst else [])
        return coded(doc([line(1, 847.30, taxes=["GST", "PST"] if pst else ["GST"])], taxes, prov="BC"))

    ab = coded(doc([line(1, 847.30, taxes=["GST"])], [tl("GST", "", 0.05, 847.30, 42.38)], prov="AB"))
    assert ending(ab, loaded(company())) == "the GST the supplier charged"  # V
    assert ending(bc(42.37, 59.32), loaded(company())) == "the GST and PST the supplier charged"  # C
    simple = prototype()
    simple.tax_areas = f4008(*SUITE_F4008)
    assert keyed(bc(42.38, 59.31), simple).tax_code == "V"  # (its PST in the expense: D-210)
    assert ending(bc(42.38, 59.31), simple) == "the GST the supplier charged"

    code_b = loaded(company())
    code_b.tax_map["BC"] = jde_settings.TaxArea("ZBCGP", "B")
    voucher = keyed(bc(42.38), code_b)
    assert (voucher.tax_code, voucher.tax, voucher.accrued) == ("B", 101.69, 59.31)
    assert ending(bc(42.38), code_b) == "the 42.38 of GST the supplier charged and the 59.31 of BC PST accrued"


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


def test_the_tax_areas_card_of_a_table_of_5000_areas_is_worked_out_in_well_under_a_second(client, store, monkeypatch):
    """B-3159: the tax areas card's offers (D-383) were worked out area by area, the law's taxes of every province
    again for each province asked of each area: Settings → JD Edwards E1 took some 5 s to open with 5,000 areas
    loaded. Each area is worked out once now: a made-up table of 5,000 areas of the shapes a table has (one GST
    line, a province's HST, GST and PST, a meals area with its VAT Expense line, a use tax area, rates no tax has)
    opens in about 0.3 s, bounded at 1.5 s for a slow machine, and offers what the small table does. The time worked,
    not the clock's: beside other work the page waited its turn and failed, the app's work the same (B-4351)."""
    import json
    import time

    from ap_coder.erp import jde_tax_areas
    from ap_coder.web import core

    shapes = ([5], [13], [15], [14], [5, 7], [7], [6], [5, 9.975], [5, 0, 50], [13, 0, 50], [8], [5, 6])
    rows = [(f"Z{n:04d}", "2008-01-01", "", shapes[n % len(shapes)], 3 if len(shapes[n % len(shapes)]) == 3 else 0)
            for n in range(5000)]  # fmt: skip
    store.set_setting(core.SHOW_JDE, "1")
    store.set_setting(jde_settings.TAX_AREAS_SETTING, json.dumps(f4008(*rows)))
    client.get("/settings/jde")  # (the page's templates read once)
    laws, law_of = [], jde_tax_areas._laws
    monkeypatch.setattr(jde_tax_areas, "_laws", lambda *args: laws.append(1) or law_of(*args))
    started = time.process_time()  # (every thread's: the page is made on one of the app's)
    page = client.get("/settings/jde").text
    took = time.process_time() - started
    print(f"\nSettings → JD Edwards E1 with 5,000 tax areas loaded: {took:.2f} s")
    assert took < 1.5 and 0 < len(laws) < 10  # (the law's taxes, once for all the areas)
    offered = re.findall(r'data-fill-into="gst-only-area" data-fill-area="([A-Z0-9]+)"', page)
    fits = [area for area, _e, _x, rates, _v in rows if rates == [5]]
    assert offered == fits[:8] and f"and {len(fits) - 8} more fit" in page  # (B-3370: a few buttons a box)


def test_the_tax_areas_card_works_out_each_area_once_and_each_province_name_once_however_many_areas(
    client, store, monkeypatch
):
    """B-3531: the card sorting its offers by what each area's description names (D-398, B-3459) folded every
    province's names in English and French again for each area it asked about, some 20 times an area, and read each
    area's dates twice (once for the GST-only, meals and use boxes, again for the provinces' rows): Settings →
    JD Edwards E1 with 5,000 areas loaded took 2.6 times as long as before. The names are folded once a run and each
    area's dates read once a page: the work counted on 500 and on 5,000 made-up areas grows with the areas alone."""
    import json

    from ap_coder.erp import jde_tax_areas
    from ap_coder.web import core

    folded, dated = [], []
    plain, in_force = jde_tax_areas._plain, jde_tax_areas.area_in_force
    monkeypatch.setattr(jde_tax_areas, "_plain", lambda text: folded.append(text) or plain(text))
    monkeypatch.setattr(jde_tax_areas, "area_in_force", lambda row, on: dated.append(row) or in_force(row, on))
    shapes = ([5], [13], [15], [5, 7], [5, 9.975], [13, 0, 50], [6])
    store.set_setting(core.SHOW_JDE, "1")
    counted = {}
    for size in (500, 5000):
        rows = [(f"Y{n:04d}", "2009-02-01", "", shapes[n % len(shapes)], 3 if len(shapes[n % len(shapes)]) == 3 else 0)
                for n in range(size)]  # fmt: skip
        store.set_setting(jde_settings.TAX_AREAS_SETTING, json.dumps(f4008(*rows)))
        client.get("/settings/jde")  # (whatever is worked out once a run)
        folded.clear(), dated.clear()
        assert client.get("/settings/jde").status_code == 200
        counted[size] = len(folded)
        assert len(dated) == size  # (each area's row in force on the day, once)
    assert counted[500] and counted[5000] - counted[500] <= 2 * 4500, counted


def test_six_hundred_tax_areas_offer_a_few_buttons_a_box_and_card_8_lists_them_a_page_at_a_time(client, store):
    """B-3370: with hundreds of tax areas loaded (a made-up table of 600: hundreds of GST-only and Ontario areas)
    Settings → JD Edwards E1 drew every area that fits beside each box, 330 buttons beside Alberta's alone, and the
    fill's "left" lines listed them all. Each box now shows the first eight with how many more fit (typed in the box),
    the fill names eight and counts the rest, and card 8 of JD Edwards files lists the areas loaded, 100 a page."""
    import datetime as dt
    import json

    from ap_coder.erp import jde_tax_areas
    from ap_coder.web import core

    table = loaded_areas(hundreds_of_areas())
    store.set_setting(core.SHOW_JDE, "1")
    store.set_setting(jde_settings.TAX_AREAS_SETTING, json.dumps(table))
    page = client.get("/settings/jde").text
    boxes = re.findall(r'data-fill-into="([a-zA-Z0-9-]+)" data-fill-area=', page)
    assert max(boxes.count(box) for box in set(boxes)) == 8 and len(boxes) < 100, len(boxes)
    assert re.findall(r'data-fill-into="area-AB" data-fill-area="([A-Z0-9]+)"', page) == [
        f"ZG{n:03d}" for n in range(8)]  # fmt: skip
    assert "and 322 more fit: type one in the box" in page and "and 241 more fit: type one in the box" in page
    assert len(page) < 150_000, len(page)

    js = jde_settings.load(store)
    left = jde_tax_areas.filled_from_jde(js, False, dt.date(2026, 9, 14)).left
    ab = next(line for line in left if line.startswith("AB:"))
    assert ab == ("AB: 330 areas fit (ZG000, ZG001, ZG002, ZG003, ZG004, ZG005, ZG006, ZG007 and 322 more), so none "
                  "was put in: choose one (one click beside it, or type it)."), ab  # fmt: skip

    page = client.get("/jde-files").text
    listed = re.findall(r'<li class="area-row"><b>([A-Z0-9]+)</b>', page)
    assert len(listed) == 100 and listed[0] == "ZBCACC", listed[:3]
    assert 'href="/jde-files?areas_page=2#areas-table"' in page and "1 to 100 of 600" in page
    page = client.get("/jde-files?areas_page=6").text
    listed = re.findall(r'<li class="area-row"><b>([A-Z0-9]+)</b>', page)
    assert len(listed) == 100 and listed[-1] == "ZSKGP" and "501 to 600 of 600" in page
    page = client.get("/jde-files?areas_page=4").text
    assert ("<b>ZMBGP</b> Manitoba GST and RST · 5% + 8% from 2013-07-01 to 2019-06-30; 5% + 7% from 2019-07-01 to "
            "2040-12-31") in page  # fmt: skip
    assert "<b>ZGSTNR</b> GST meals half not recoverable · 5% (50% of it kept in the expense) from 2013-04-01" in page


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


# --- "Use JD Edwards' tax areas": the card filled from F4008, shown before it is saved -------------------------------


def own_areas(*more):
    """The made-up company's tax areas as loaded, BC's two described by its name (a GST and PST area and a use tax
    area of 7%, which MB's rates have too)."""
    table = f4008(*SUITE_F4008, ("ZONHNR", "2010-07-01", "", [13, 0, 50], 3), *more)
    table["ZBCGP"]["description"] = "British Columbia GST and PST"
    table["ZBCUSE"]["description"] = "BC PST self-assessed"
    return table


def test_jd_edwards_tax_areas_fill_each_box_one_area_fits_and_leave_the_rest_said():
    """D-387: each province whose taxes one area alone holds at their rates takes it; an area of a PST that fits BC's
    and MB's 7% alike goes to the one its description names, the other left and said; a province no area fits is left
    and said. The GST-only, meals and use tax areas are filled when one area fits. Each change is said, was and now. The
    codes are offered, never set: C beside a GST and PST area (J-31), V beside the others, Quebec's only with its QST
    recovered (J-07)."""
    import datetime as dt

    from ap_coder.erp import jde_tax_areas

    js = prototype()
    js.tax_areas = own_areas()
    fill = jde_tax_areas.filled_from_jde(js, False, dt.date(2026, 9, 14))
    assert {p: fill.tax_map[p] for p in ("AB", "BC", "MB", "SK", "ON", "NS", "NB", "QC", "YT")} == {
        "AB": "ZGST", "BC": "ZBCGP", "MB": "ZGST", "SK": "ZGST", "ON": "ZONH", "NS": "ZNSH", "NB": "ZNBH",
        "QC": "ZQCGQ", "YT": "ZGST"}  # fmt: skip
    assert (fill.gst_only, fill.meals["AB"], fill.meals["ON"], fill.use) == ("ZGST", "ZGSTNR", "ZONHNR",
                                                                           {"BC": "ZBCUSE"})  # fmt: skip
    assert "BC: ZGST → ZBCGP" in fill.changed and "ON: ONHST → ZONH" in fill.changed
    assert (
        "GST-only tax area: (blank) → ZGST" in fill.changed and "BC PST use tax area: (blank) → ZBCUSE" in fill.changed
    )
    assert "MB: ZBCGP fits the taxes by its rates, but its description names BC: not put in here." in fill.left
    assert "No area of JD Edwards' tax areas holds the taxes of SK alone at their rates: left as it is." in fill.left
    assert (fill.codes["BC"], fill.codes["AB"], fill.codes["ON"], "QC" in fill.codes) == ("C", "V", "V", False)
    assert jde_tax_areas.filled_from_jde(js, True, dt.date(2026, 9, 14)).codes["QC"] == "V"
    assert js.tax_map["BC"] == jde_settings.TaxArea("ZGST", "V")  # (nothing set)

    js.tax_areas = own_areas(("ZGST2", "2008-01-01", "", [5], 0))
    js.tax_areas["ZBCGP"]["description"] = "GST and PST"
    fill = jde_tax_areas.filled_from_jde(js, False, dt.date(2026, 9, 14))
    assert (fill.tax_map["AB"], fill.tax_map["BC"], fill.gst_only) == ("ZGST", "ZGST", "")
    assert "AB: ZGST, ZGST2 all fit, so none was put in: choose one (one click beside it)." in fill.left
    assert ("ZBCGP fits the taxes of BC and MB alike by its rates, and its description names neither: put it in the "
            "one it is for (one click beside it).") in fill.left  # fmt: skip
    assert fill.offers["BC"] == fill.offers["MB"] == ["ZBCGP"]


def test_the_fill_says_quebec_is_held_on_its_gst_and_qst_area_while_the_qst_is_kept_and_no_gst_only_area_is_chosen():
    """B-3575: "Use JD Edwards' tax areas" gives Quebec the area that holds the GST and the QST. With the QST kept in
    the expense, a Quebec voucher's tax amount under code V is the GST alone, held on that area until a GST-only tax
    area is chosen (B-3129), yet what the fill leaves for the person said nothing of it when it left that box blank.
    It now says so, with the two ways out: the GST-only tax area box, or the QST set to recoverable. Said only when it
    applies."""
    import datetime as dt

    from ap_coder.erp import jde_tax_areas

    on = dt.date(2026, 9, 14)
    js = prototype()
    js.tax_areas = own_areas(("ZGST2", "2008-01-01", "", [5], 0))
    fill = jde_tax_areas.filled_from_jde(js, False, on)
    assert (fill.tax_map["QC"], fill.gst_only) == ("ZQCGQ", "")
    said = [line for line in fill.left if line.startswith("QC:")]
    assert said == [
        "QC: ZQCGQ holds the GST and the QST, but the QST is kept in the expense (GL accounts & tax), so under code V "
        "a Quebec voucher's tax amount is the GST alone, which JD Edwards would share out between the area's two "
        "taxes: such a voucher is held. Choose the GST-only tax area (one click beside it), or set the QST to "
        "recoverable if it is (GL accounts & tax)."
    ], fill.left

    # (what it says is so: held on the area filled in, not once the GST-only tax area is chosen)
    from ap_coder.coding.tax import TaxTreatment
    from tests.erp.test_jde import _setup

    kept = _setup(QST=TaxTreatment("QST", "expense_to_line", ""))
    voucher = coded(doc([line(1, 640.0, taxes=["GST", "QST"])],
                        [tl("GST", "", 0.05, 640.0, 32.0), tl("QST", "QC", 0.09975, 640.0, 63.84)], prov="QC"),
                    kept)  # fmt: skip
    js.tax_map["QC"] = jde_settings.TaxArea(fill.tax_map["QC"], "V")
    assert any("this voucher's tax amount is the GST only" in p for p in held(voucher, js)), held(voucher, js)
    js.gst_only_area = "ZGST2"
    assert held(voucher, js) == []

    # Not said: one GST-only area fits (put in), the QST recovered, QC's code C, or the area not one of the QST
    js = prototype()
    js.tax_areas = own_areas()
    assert not any(line.startswith("QC:") for line in jde_tax_areas.filled_from_jde(js, False, on).left)
    js.tax_areas = own_areas(("ZGST2", "2008-01-01", "", [5], 0))
    assert not any(line.startswith("QC:") for line in jde_tax_areas.filled_from_jde(js, True, on).left)
    js.tax_map["QC"] = jde_settings.TaxArea("ZGST", "C")
    assert not any(line.startswith("QC:") for line in jde_tax_areas.filled_from_jde(js, False, on).left)

    # No area holds the GST alone: the GST-only tax area can't be chosen from them, and that is said
    js = prototype()
    js.tax_areas = own_areas()
    del js.tax_areas["ZGST"]
    fill = jde_tax_areas.filled_from_jde(js, False, on)
    assert fill.gst_only == "" and fill.tax_map["QC"] == "ZQCGQ"
    assert [line for line in fill.left if line.startswith("QC:")] == [
        "QC: ZQCGQ holds the GST and the QST, but the QST is kept in the expense (GL accounts & tax), so under code V "
        "a Quebec voucher's tax amount is the GST alone, which JD Edwards would share out between the area's two "
        "taxes: such a voucher is held. None of JD Edwards' tax areas as loaded holds the GST alone for the GST-only "
        "tax area: have one set up in JD Edwards and the tax areas loaded again, or set the QST to recoverable if it "
        "is (GL accounts & tax)."
    ], fill.left


def test_many_areas_of_one_provinces_pst_that_fit_another_by_their_rates_are_one_line_of_what_the_fill_leaves():
    """B-3420: B-3370 named a few areas and counted the rest in each list of what the fill leaves but one: an area of
    a PST that also fits another province by its rates was a line each, so a table with an area a job (twenty BC areas
    of the GST and PST, ten of BC's PST alone) left thirty-odd near-identical "MB: ... names BC" lines. They are now
    one line for the taxes and one for the use tax box, eight named and the rest counted; a group of one keeps its own
    sentence."""
    import datetime as dt

    from ap_coder.erp import jde_tax_areas

    jobs = [(f"ZJ{n:03d}", "2013-04-01", "", [5, 7], 0) for n in range(20)]
    uses = [(f"ZU{n:03d}", "2013-04-01", "", [7], 0) for n in range(10)]
    js = prototype()
    js.tax_areas = own_areas(*jobs, *uses)
    for area, *_rest in jobs:
        js.tax_areas[area]["description"] = f"Job {area[2:]} BC GST PST"
    for area, *_rest in uses:
        js.tax_areas[area]["description"] = f"Job {area[2:]} BC PST self-assessed"
    left = jde_tax_areas.filled_from_jde(js, False, dt.date(2026, 9, 14)).left
    names_bc = [said for said in left if said.startswith("MB:") and "name BC" in said]
    assert names_bc == [
        "MB: ZBCGP, ZJ000, ZJ001, ZJ002, ZJ003, ZJ004, ZJ005, ZJ006 and 13 more fit the taxes by their rates, but "
        "their descriptions name BC: not put in here.",
        "MB: ZBCUSE, ZU000, ZU001, ZU002, ZU003, ZU004, ZU005, ZU006 and 3 more fit the PST by their rates, but "
        "their descriptions name BC: not put in here.",
    ], names_bc

    js.tax_areas = own_areas(*jobs[:1])
    js.tax_areas["ZJ000"]["description"] = "Job 000 BC GST PST"
    left = jde_tax_areas.filled_from_jde(js, False, dt.date(2026, 9, 14)).left
    assert ("MB: ZBCGP, ZJ000 fit the taxes by their rates, but their descriptions name BC: not put in here."
            in left)  # fmt: skip
    assert "MB: ZBCUSE fits the PST by its rates, but its description names BC: not put in here." in left


def test_many_areas_that_fit_two_provinces_alike_and_name_neither_are_one_line_of_what_the_fill_leaves():
    """B-3446: B-3420 grouped the areas sorted out to the province their descriptions name, but an area that fits
    BC and MB alike and whose description names neither (or both) was still a line each: thirty unnamed GST and 7% PST
    areas left thirty near-identical lines. They are now one line for each set of provinces and what the descriptions
    name: the count, eight named, where all are listed, and what to do; a group of one keeps its own sentence. What
    is put in is unchanged."""
    import datetime as dt

    from ap_coder.erp import jde_tax_areas

    jobs = [(f"ZK{n:03d}", "2013-04-01", "", [5, 7], 0) for n in range(30)]
    js = prototype()
    js.tax_areas = own_areas(*jobs, ("ZWEST", "2013-04-01", "", [5, 7], 0))
    for area, *_rest in jobs:
        js.tax_areas[area]["description"] = f"Site {area[2:]} GST and PST"
    js.tax_areas["ZWEST"]["description"] = "BC and MB GST and PST"
    fill = jde_tax_areas.filled_from_jde(js, False, dt.date(2026, 9, 14))
    alike = [said for said in fill.left if "alike" in said]
    assert alike == [
        "30 areas fit the taxes of BC and MB alike by their rates (ZK000, ZK001, ZK002, ZK003, ZK004, ZK005, ZK006, "
        "ZK007 and 22 more; all are listed on the JD Edwards files page, under the tax areas loaded), and their "
        "descriptions name neither: put in each province's box the one that is its own (one click beside the box, "
        "or type it).",
        "ZWEST fits the taxes of BC and MB alike by its rates, and its description names both: put it in the one it "
        "is for (one click beside it).",
    ], alike
    assert (fill.tax_map["BC"], fill.tax_map["MB"]) == ("ZBCGP", "ZGST")  # (as before: ZBCGP names BC)


def test_use_jd_edwards_tax_areas_shows_the_boxes_filled_and_saves_only_what_the_person_saves(client, store):
    """D-387: the card's action fills the boxes on the page with what it changes and leaves said, saving nothing; the
    form saved as shown, with the code the person chose, is saved by Save the tax areas (its own rule and request
    check). Without F4008 loaded there is no action."""
    import json

    from ap_coder.bench.load import Forms, form_data
    from ap_coder.web import core
    from tests.webclient import follow, post

    store.set_setting(core.SHOW_JDE, "1")
    assert "Use JD Edwards' tax areas" not in client.get("/settings/jde").text
    store.set_setting(jde_settings.TAX_AREAS_SETTING, json.dumps(own_areas()))
    page = client.get("/settings/jde").text
    assert 'href="/settings/jde?tax_areas=jde#tax-map">Use JD Edwards\' tax areas' in page
    assert re.findall(r'data-fill-into="area-QC" data-fill-area="([A-Z0-9]+)"', page) == ["ZQCGQ"]

    page = client.get("/settings/jde?tax_areas=jde").text
    assert "Filled from JD Edwards' tax areas, not saved yet." in page
    assert "<li>BC: BC-GSTPST → ZBCGP</li>" in page and "<li>AB: AB-GST → ZGST</li>" in page
    assert 'value="ZBCGP" maxlength="10" aria-label="Tax area for British Columbia" id="area-BC"' in page
    assert 'data-fill-into="code-QC"' not in page  # (the QST is not recovered: no code offered for Quebec)
    assert jde_settings.load(store).tax_map["BC"].tax_area == "BC-GSTPST"  # (nothing saved yet)

    parsed = Forms()
    parsed.feed(page)
    owner = next(k for k, f in parsed.forms.items() if f["action"] == "/settings/jde/tax-map")
    form: dict[str, list[str]] = {}
    for name, value in form_data(parsed.fields, owner):
        form.setdefault(name, []).append(value)
    assert form["province"][1] == "BC"
    form["code"][1] = "C"
    assert "Tax areas saved." in follow(client, post(client, "/settings/jde/tax-map", form))
    js = jde_settings.load(store)
    assert (js.tax_map["BC"], js.tax_map["ON"].tax_area, js.gst_only_area, js.pst_use_tax_areas) == (
        jde_settings.TaxArea("ZBCGP", "C"), "ZONH", "ZGST", {"BC": "ZBCUSE"})  # fmt: skip
    assert (
        "Nothing changes: the boxes already hold the areas that fit." in client.get("/settings/jde?tax_areas=jde").text
    )


def test_the_buttons_beside_a_provinces_tax_area_boxes_offer_its_own_areas_never_another_provinces(client, store):
    """The one-click buttons beside a province's tax area box and its PST use box were the areas that fit by their
    rates, in code order: where BC's and MB's PST areas carry the same rates, MB's buttons began with BC's areas (the
    fill's own line said they name BC), and one click and Save put MB's vouchers on BC's area, the same amounts to the
    cent, the wrong tax authority (J-05). Each box's buttons are now its province's own areas first, by the split the
    fill uses, then those naming it with another or none; never one whose description names another province only.
    Typed, such an area is still saved, with a warning line (B-3459)."""
    import html
    import json

    from ap_coder.web import core
    from tests.webclient import follow, post

    table = own_areas(("ZBCJ1", "2019-07-01", "", [5, 7], 0), ("ZMBJ1", "2019-07-01", "", [5, 7], 0),
                      ("ZWEST", "2019-07-01", "", [5, 7], 0), ("ZMBUSE", "2019-07-01", "", [7], 0))  # fmt: skip
    table["ZBCJ1"]["description"] = "BC GST PST job 1"
    table["ZMBJ1"]["description"] = "Manitoba GST RST job 1"
    table["ZWEST"]["description"] = "Western job GST and sales tax"
    table["ZMBUSE"]["description"] = "Manitoba RST self-assessed"
    store.set_setting(core.SHOW_JDE, "1")
    store.set_setting(jde_settings.TAX_AREAS_SETTING, json.dumps(table))
    page = client.get("/settings/jde").text

    def offered(into):
        return re.findall(rf'data-fill-into="{into}" data-fill-area="([A-Z0-9]+)"', page)

    assert offered("area-MB") == ["ZMBJ1", "ZWEST"], offered("area-MB")
    assert offered("area-BC") == ["ZBCGP", "ZBCJ1", "ZWEST"], offered("area-BC")
    assert offered("use-area-MB") == ["ZMBUSE"] and offered("use-area-BC") == ["ZBCUSE"]

    tax_map = jde_settings.load(store).tax_map
    provinces = list(tax_map)
    form = {"province": provinces, "tax_area": [tax_map[p].tax_area for p in provinces],
            "code": [tax_map[p].code for p in provinces], "use_province": ["BC", "MB"],
            "use_area": ["ZBCUSE", "ZBCUSE"]}  # fmt: skip
    form["tax_area"][provinces.index("MB")] = "ZBCJ1"
    said = html.unescape(follow(client, post(client, "/settings/jde/tax-map", form)))
    assert "Tax areas saved." in said
    assert (
        "MB: ZBCJ1's description in JD Edwards' tax areas names BC, not MB: JD Edwards credits the tax to the "
        "area's own authorities, so check it is MB's."
    ) in said, said
    assert "MB PST use tax area: ZBCUSE's description in JD Edwards' tax areas names BC, not MB" in said, said
    assert "BC PST use" not in said and "BC: " not in said
    js = jde_settings.load(store)
    assert (js.tax_map["MB"].tax_area, js.pst_use_tax_areas["MB"]) == ("ZBCJ1", "ZBCUSE")
    said = follow(client, post(client, "/settings/jde/tax-map", form))  # (nothing changed: nothing said again)
    assert "Nothing changed." in said and "names BC" not in said, said


def test_an_area_whose_description_names_both_provinces_it_fits_is_said_to_name_both_not_neither():
    """B-3277, D-387: a GST and 7% PST area described for BC and MB alike goes to neither, and the page says its
    description names both (it named them, so "neither" was untrue)."""
    import datetime as dt

    from ap_coder.erp import jde_tax_areas

    js = prototype()
    js.tax_areas = own_areas()
    js.tax_areas["ZBCGP"]["description"] = "BC and MB GST and PST"
    fill = jde_tax_areas.filled_from_jde(js, False, dt.date(2026, 9, 14))
    assert (fill.tax_map["BC"], fill.tax_map["MB"]) == ("ZGST", "ZGST")
    assert ("ZBCGP fits the taxes of BC and MB alike by its rates, and its description names both: put it in the one "
            "it is for (one click beside it).") in fill.left, fill.left  # fmt: skip


def hst_areas(*more):
    """Made-up tax areas at the HST's rates, three at 15% (one named in English, one in French, one naming none)
    and Nova Scotia's with its change to 14% on 2025-04-01 (T-01), beside the GST-only and the BC areas."""
    rows = [r for r in SUITE_F4008 if r[0] not in ("ZNBH", "ZNSH")]
    table = f4008(*rows, ("ZNBH", "2016-07-01", "", [15], 0), ("ZNLH", "2016-07-01", "", [15], 0),
                  ("ZHST", "2016-07-01", "", [15], 0), ("ZNSH", "2010-07-01", "2025-03-31", [15], 0),
                  ("ZNSH", "2025-04-01", "", [14], 0), *more)  # fmt: skip
    for area, words in (("ZNBH", "New Brunswick HST"), ("ZNLH", "TVH Terre-Neuve-et-Labrador"),
                        ("ZHST", "Harmonized 15"), ("ZNSH", "NOVA SCOTIA HST"),
                        ("ZBCGP", "British Columbia GST and PST"), ("ZBCUSE", "BC PST self-assessed")):  # fmt: skip
        table[area]["description"] = words
    return table


def test_an_hst_area_goes_to_the_province_its_description_names_and_never_to_another():
    """D-398: every area at 15% fits New Brunswick, Newfoundland and Labrador and Prince Edward Island by its rate, so
    with several loaded the fill left all three for the person, and with one it put New Brunswick's area in all
    three. An area at a province's HST rate whose description names exactly one province (its name in English or
    French, or its code as a word) is now offered for that province first and put in when it alone names it; one
    naming no province is offered to all and put in only when it alone fits, as before; one naming another province
    is never put in. Nova Scotia's area follows its rows by date (15% to 2025-03-31, then 14%: T-01). A box already
    holding an area that fits is kept."""
    import datetime as dt

    from ap_coder.erp import jde_tax_areas

    js = prototype()
    js.tax_areas = hst_areas()
    on = dt.date(2026, 9, 14)
    fill = jde_tax_areas.filled_from_jde(js, False, on)
    assert {p: fill.tax_map[p] for p in ("NB", "NL", "PE", "NS")} == {"NB": "ZNBH", "NL": "ZNLH", "PE": "PEHST",
                                                                      "NS": "ZNSH"}  # fmt: skip
    assert "NB: NBHST → ZNBH" in fill.changed and "NL: NLHST → ZNLH" in fill.changed
    assert "NB: ZNBH was put in: its description names NB; ZHST fits by its rates too (one click beside it)." in (
        fill.left)  # fmt: skip
    assert ("PE: ZNBH, ZNLH fit the taxes by their rates, but their descriptions name another province: not put in "
            "here.") in fill.left  # fmt: skip
    assert ("PE: ZHST fits the taxes by its rates and its description names no province: put it in if it is PE's "
            "(one click beside it).") in fill.left, fill.left  # fmt: skip
    offers = jde_tax_areas.province_offers(js, on)
    assert (offers["NB"], offers["PE"], offers["NS"]) == (["ZNBH", "ZHST", "ZNLH"], ["ZHST", "ZNBH", "ZNLH"], ["ZNSH"])
    assert fill.codes["NB"] == "V" and "PE" not in fill.codes  # (the code that fits the area left in the box)

    before = jde_tax_areas.filled_from_jde(js, False, dt.date(2025, 2, 1))  # (Nova Scotia's HST still at 15%)
    assert {p: before.tax_map[p] for p in ("NB", "NL", "NS")} == {"NB": "ZNBH", "NL": "ZNLH", "NS": "ZNSH"}
    assert jde_tax_areas.province_offers(js, dt.date(2025, 2, 1))["NS"] == ["ZNSH", "ZHST", "ZNBH", "ZNLH"]

    js.tax_map["NB"] = jde_settings.TaxArea("ZHST", "V")  # (a box already holding an area that fits: kept)
    fill = jde_tax_areas.filled_from_jde(js, False, on)
    assert fill.tax_map["NB"] == "ZHST" and not [c for c in fill.changed if c.startswith("NB:")]
    assert "NB: ZHST is kept; ZNBH is the area whose description names NB (one click beside it)." in fill.left

    js.tax_areas = hst_areas(("ZNBPE", "2016-07-01", "", [15], 0))
    js.tax_areas["ZNBPE"]["description"] = "HST NB and PE"
    js.tax_map["NB"] = jde_settings.TaxArea("NBHST", "V")
    fill = jde_tax_areas.filled_from_jde(js, False, on)
    assert (fill.tax_map["NB"], fill.tax_map["PE"]) == ("ZNBH", "PEHST")  # (one naming two is not put in alone)
    assert jde_tax_areas.province_offers(js, on)["PE"] == ["ZNBPE", "ZHST", "ZNBH", "ZNLH"]


def test_an_hst_area_named_alone_with_no_other_at_its_rate_is_not_put_in_for_the_other_provinces():
    """D-398: one area at 15%, described for New Brunswick, went into New Brunswick's, Newfoundland and Labrador's and
    Prince Edward Island's boxes alike; now only into New Brunswick's. One area at 15% naming no province still goes
    into all three, as before. An all-capitals description naming ON (as a word: "GST ON MEALS") is not read as
    Ontario."""
    import datetime as dt

    from ap_coder.erp import jde_tax_areas

    js = prototype()
    js.tax_areas = own_areas()
    js.tax_areas["ZNBH"]["description"] = "New Brunswick HST"
    fill = jde_tax_areas.filled_from_jde(js, False, dt.date(2026, 9, 14))
    assert (fill.tax_map["NB"], fill.tax_map["NL"], fill.tax_map["PE"]) == ("ZNBH", "NLHST", "PEHST")
    assert "NL: ZNBH fits the taxes by its rates, but its description names another province: not put in here." in (
        fill.left)  # fmt: skip
    js.tax_areas["ZNBH"]["description"] = "HST 15 PERCENT ON PURCHASES"
    fill = jde_tax_areas.filled_from_jde(js, False, dt.date(2026, 9, 14))
    assert (fill.tax_map["NB"], fill.tax_map["NL"], fill.tax_map["PE"]) == ("ZNBH",) * 3


def test_a_lower_case_word_on_in_an_hst_areas_description_is_not_read_as_ontario():
    """B-3375 (D-398): a province's code names it only written in capitals. An area at 15% described "HST on
    purchases" was read as naming Ontario, so with it the only area at 15% none of New Brunswick, Newfoundland and
    Labrador and Prince Edward Island got it, each told its description names another province; it names none, so it
    goes into all three, as before D-398. "NB HST on purchases" names New Brunswick alone; "Toronto ON" names
    Ontario."""
    import datetime as dt

    from ap_coder.erp import jde_tax_areas

    js = prototype()
    js.tax_areas = own_areas()
    js.tax_areas["ZNBH"]["description"] = "HST on purchases"
    fill = jde_tax_areas.filled_from_jde(js, False, dt.date(2026, 9, 14))
    assert (fill.tax_map["NB"], fill.tax_map["NL"], fill.tax_map["PE"]) == ("ZNBH",) * 3, fill.left
    assert not any("names another province" in said for said in fill.left), fill.left
    js.tax_areas["ZNBH"]["description"] = "NB HST on purchases"
    assert jde_tax_areas._named("ZNBH", js, list(jde_tax_areas.PROVINCES)) == ["NB"]
    fill = jde_tax_areas.filled_from_jde(js, False, dt.date(2026, 9, 14))
    assert (fill.tax_map["NB"], fill.tax_map["NL"], fill.tax_map["PE"]) == ("ZNBH", "NLHST", "PEHST")
    js.tax_areas["ZNBH"]["description"] = "Toronto ON head office"
    assert jde_tax_areas._named("ZNBH", js, list(jde_tax_areas.PROVINCES)) == ["ON"]


def test_the_code_offered_fits_the_area_left_in_the_box_not_the_provinces_taxes():
    """B-3280, D-387: a province's box that keeps a GST-only area (MB's GST and PST area not put in: BC's
    description names it) is offered V, the code that keys that area with the PST in the expense (D-210), not the C
    of a GST and PST area, which would be held (the area holds no PST). Quebec on a GST-only area: V with its QST kept
    in the expense, none with the QST recovered (the area can't take it). An HST province left on a GST-only area: no
    code fits."""

    import datetime as dt

    from ap_coder.erp import jde_tax_areas

    js = prototype()
    js.tax_areas = own_areas()
    del js.tax_areas["ZQCGQ"], js.tax_areas["ZNBH"]
    js.tax_map["PE"] = jde_settings.TaxArea("ZGST", "V")
    fill = jde_tax_areas.filled_from_jde(js, False, dt.date(2026, 9, 14))
    assert (fill.tax_map["MB"], fill.tax_map["SK"], fill.tax_map["QC"], fill.tax_map["PE"]) == ("ZGST",) * 4
    assert (fill.codes["MB"], fill.codes["SK"], fill.codes["QC"], fill.codes["BC"]) == ("V", "V", "V", "C")
    assert "PE" not in fill.codes
    assert "QC" not in jde_tax_areas.filled_from_jde(js, True, dt.date(2026, 9, 14)).codes

    voucher = coded(doc([line(1, 400.0, taxes=["GST", "PST"])],
                        [tl("GST", "", 0.05, 400.0, 20.0), tl("PST", "MB", 0.07, 400.0, 28.0)], prov="MB"))  # fmt: skip
    js.tax_map["MB"] = jde_settings.TaxArea("ZGST", "C")
    assert any("holds the GST only, but this voucher's tax amount has the PST too" in p for p in held(voucher, js))
    js.tax_map["MB"] = jde_settings.TaxArea("ZGST", fill.codes["MB"])
    assert held(voucher, js) == []
