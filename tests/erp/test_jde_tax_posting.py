"""How a voucher whose PST JD Edwards accrues itself is keyed and sent: code B on a tax area that holds the PST (the
tax amount is the GST and the use tax, the gross the goods and the GST, the G/L lines the goods and the use tax:
J-33, J-34, J-08, B-3118) and code U on a PST use tax area (D-362, J-35, J-36), on the keying sheet and on the batch
files alike; the prototype's B on a GST-only area unchanged (B-2343). Every company, supplier and tax area here is
made up; the rates are the law's."""

import datetime as dt
import re

import pytest

from ap_coder.erp import jde, jde_keying, jde_prototype, jde_settings, jde_tax_areas, jde_voucher, jde_zfiles
from tests.erp.test_jde_gl_mode import coded, doc, line, tl

SUPPLIER = "10023"


def company(**kw):
    """Tax amounts on the pay item, company 00001, made-up tax areas."""
    given = {"amount_mode": jde_settings.AMOUNT_TAX, "company": "00001", "default_bu": "HQ", **kw}
    js = jde_settings.JdeSettings(**given)
    js.tax_map.update(AB=jde_settings.TaxArea("ZGST", "V"), ON=jde_settings.TaxArea("ZONH", "V"),
                      BC=jde_settings.TaxArea("ZBCGP", "C"))  # fmt: skip
    return js


def prototype():
    """The prototype: code V everywhere, one GST-only area (ZGST) shared by AB, BC, SK, MB, QC and the territories."""
    js = jde_prototype.prototype_settings(jde_settings.JdeSettings(company="00001", default_bu="HQ"))
    for province, row in js.tax_map.items():
        if row.tax_area == jde_prototype.PROTOTYPE_GST_AREA:
            js.tax_map[province] = jde_settings.TaxArea("ZGST", "V")
    return js


def bc_gst_only(amounts=(1416.0, 944.0)):
    """A BC supply charged the GST only, the PST owed on every line (self-assessed)."""
    lines = [line(n, a, f"60{n}0", ["GST"]) for n, a in enumerate(amounts, 1)]
    sub = round(sum(amounts), 2)
    gst = round(sub * 0.05, 2)
    return coded(doc(lines, [tl("GST", "", 0.05, sub, gst)], prov="BC"))


def rows(inv, settings):
    return jde_zfiles.voucher_rows(inv, SUPPLIER, settings)


def held(inv, settings):
    return jde.validate([inv], settings, lambda f: SUPPLIER).get(1, [])


def keyed(inv, settings):
    ready, not_ready = jde_keying.vouchers([inv], settings, lambda f: SUPPLIER)
    assert not_ready == [], not_ready[0].why
    return ready[0]


def z(header):
    return tuple(header.get(c) for c in ("VLAG", "VLATXA", "VLATXN", "VLSTAM"))


# --- Code B where JD Edwards accrues the PST ------------------------------------------------------------------------


def test_code_b_on_an_area_that_holds_the_pst_sends_the_gst_and_the_use_tax_and_the_gross():
    """B-3118, Oracle's B (J-33, J-34): the tax amount is the GST and the use tax (118.00 + 165.20), the gross the
    goods and the GST (VLAG sent, as the three amounts no longer add up to it: J-08), the G/L lines the goods and the
    use tax."""
    inv = bc_gst_only()
    js = company()
    (header,), dist, _ = rows(inv, js)
    assert (header["VLEXR1"], header["VLTXA1"]) == ("B", "ZBCGP")
    assert z(header) == (247800, 236000, 0, 28320)
    assert [r["VNAA"] for r in dist] == [151512, 101008]  # 1,416 + 99.12 and 944 + 66.08: the use tax by net amount
    assert held(inv, js) == []
    assert jde._gross_of(header, False) == 247800  # the dry run and the API read the gross the supplier is paid
    assert jde_voucher.sent_tax(inv, js, SUPPLIER) == 283.2  # as E1's F0411 STAM holds it (pilot score)
    assert jde_voucher.accrues_use_tax(inv["final_output"], js)


def test_code_b_on_the_keying_sheet_says_the_use_tax_in_the_tax_amount_the_lines_and_the_check_line():
    voucher = keyed(bc_gst_only(), company())
    assert (voucher.tax_code, voucher.tax_area, voucher.gross) == ("B", "ZBCGP", 2478.0)
    assert (voucher.tax, voucher.taxable, voucher.accrued) == (283.2, 2360.0, 165.2)
    assert [li.amount for li in voucher.lines] == [1515.12, 1010.08]
    assert voucher.balanced and jde_keying._check(voucher) == "2,525.20 + 118.00 - 165.20 = 2,478.00: balanced"
    said = " ".join(voucher.notes)
    assert "Code B: JD Edwards accrues 165.20 BC PST (self-assessed)" in said
    assert "it has added the PST itself: don't key it again" in said
    assert "Self-assessment report, which lists it" not in said  # (the GST-only area's note, B-2343)


def test_code_b_with_the_gross_only_sends_the_gross_and_the_use_tax_in_the_lines():
    """With the gross only E1 works the tax out, and puts the use tax on the G/L lines too (J-34)."""
    js = company(amount_mode=jde_settings.AMOUNT_GROSS)
    inv = bc_gst_only()
    (header,), dist, _ = rows(inv, js)
    assert header["VLAG"] == 247800 and not header.get("VLSTAM")
    assert sum(r["VNAA"] for r in dist) == 252520 and held(inv, js) == []


def test_code_b_split_into_a_pay_item_a_line_gives_each_its_share_of_the_use_tax():
    """One pay item per G/L line: each holds AG = ATXA + ATXN + GST, STAM = GST + use tax, its line goods + use tax."""
    js = company(line_numbering=jde_settings.MATCH_HEADER)
    inv = bc_gst_only()
    headers, dist, _ = rows(inv, js)
    assert [z(h) for h in headers] == [(148680, 141600, 0, 16992), (99120, 94400, 0, 11328)]
    assert [r["VNAA"] for r in dist] == [151512, 101008]
    assert held(inv, js) == []


@pytest.mark.parametrize("numbering", [jde_settings.SEQUENTIAL, jde_settings.MATCH_HEADER])
def test_code_b_ties_to_the_cent_on_amounts_that_do_not_split_evenly(numbering):
    """Three lines of 33.33 (99.99): GST 5.00, use tax 7.00 (7% of 99.99, half up) shared 2.33, 2.33, 2.34."""
    js = company(line_numbering=numbering)
    inv = bc_gst_only((33.33, 33.33, 33.33))
    headers, dist, _ = rows(inv, js)
    gross, goods, gst, use = 10499, 9999, 500, 700
    assert sum(h["VLAG"] for h in headers) == gross and sum(h["VLSTAM"] for h in headers) == gst + use
    assert sum(r["VNAA"] for r in dist) == goods + use
    for h in headers:  # B: AG = ATXA + ATXN + the GST, the GST being the tax amount less the use tax
        assert h["VLAG"] - h["VLATXA"] - h["VLATXN"] <= h["VLSTAM"]
    assert sum(h["VLAG"] - h["VLATXA"] - h["VLATXN"] for h in headers) == gst
    assert held(inv, js) == []
    voucher = keyed(inv, js)
    assert voucher.accrued == 7.0 and voucher.balanced


def test_the_use_tax_is_the_self_assessment_reports_base_at_the_laws_rate():
    """One base, two places: the use tax E1 accrues is the PST the Self-assessment report would list (D-64)."""
    from ap_coder.coding.taxreturn import self_assessed_base

    inv = bc_gst_only((1234.56, 765.43))
    final = inv["final_output"]
    base = self_assessed_base(final, final["line_items"], "PST")
    (header,), dist, _ = rows(inv, company())
    assert header["VLSTAM"] - 10000 == round(base * 7)  # GST 100.00; PST 7% of 1,999.99 = 140.00
    assert sum(r["VNAA"] for r in dist) == 199999 + round(base * 7)


def test_the_prototypes_code_b_on_its_gst_only_area_is_unchanged():
    """B on a GST-only area shared by provinces accrues nothing (B-2343): the tax amount the GST, the G/L
    lines the goods, and the note sends AP to the Self-assessment report."""
    js = prototype()
    js.tax_map["BC"] = jde_settings.TaxArea("ZGST", "B")
    inv = bc_gst_only()
    (header,), dist, _ = rows(inv, js)
    assert (header["VLEXR1"], header["VLTXA1"]) == ("B", "ZGST")
    assert z(header) == (None, 236000, 0, 11800) and sum(r["VNAA"] for r in dist) == 236000
    voucher = keyed(inv, js)
    assert (voucher.tax, voucher.accrued) == (118.0, 0.0)
    assert jde_keying._check(voucher) == "2,360.00 + 118.00 = 2,478.00: balanced"
    assert "book it from AP Coder's Self-assessment report" in voucher.notes[-1]
    assert not jde_voucher.accrues_use_tax(inv["final_output"], js)


def test_code_b_on_an_area_with_no_pst_goes_with_some_lines_owing_the_pst_and_some_exempt():
    """B-3198: on the prototype's GST-only area code B has JD Edwards accrue no PST (B-2343), so lines some owing the
    PST and some exempt from it are no reason to hold the voucher: the Self-assessment report works the PST out line
    by line. Goods 1,630.00 owing it, an inspection 370.00 exempt, the GST 100.00 on both: sent as charged, the note
    sending AP to the report for the PST on 1,630.00. On an area that holds the PST, held as before (PST_MIX)."""
    lines = [line(1, 1630.0, "6010", ["GST"]), line(2, 370.0, "6020", ["GST"], exempt=["PST"], desc="Inspection")]
    inv = coded(doc(lines, [tl("GST", "", 0.05, 2000.0, 100.0)], prov="BC", supplier_province="AB"))
    js = prototype()
    (header,), dist, _ = rows(inv, js)
    assert (header["VLEXR1"], header["VLTXA1"]) == ("B", "ZGST") and held(inv, js) == []
    assert z(header) == (None, 200000, 0, 10000) and sum(r["VNAA"] for r in dist) == 200000
    voucher = keyed(inv, js)
    assert "BC PST on 1,630.00" in voucher.notes[-1] and "Self-assessment report" in voucher.notes[-1]
    assert held(inv, company()) == [jde_voucher.PST_MIX]


def test_code_b_whose_pst_is_owed_on_more_than_the_taxable_amount_is_held_to_key_by_hand():
    """B-3191: under code B JD Edwards works the GST and the PST out on the pay item's one taxable amount (J-33). Goods
    2,140.00 with their GST 107.00 and a deposit of 60.00 with none, the PST owed on both: the PST is owed on 2,200.00
    (154.00), JD Edwards would accrue 7% of 2,140.00 (149.80). Held on the batch files and the keying sheet alike,
    both amounts said, keyed by hand on the review screen."""
    from ap_coder.erp import jde_review

    lines = [line(1, 2140.0, "6010", ["GST"]), line(2, 60.0, "6020", exempt=["GST"], desc="Pallet deposit")]
    inv = coded(doc(lines, [tl("GST", "", 0.05, 2140.0, 107.0)], prov="BC", supplier_province="AB"))
    js = company()
    assert jde_voucher.accrues_use_tax(inv["final_output"], js)
    (why,) = held(inv, js)
    assert "2,200.00" in why and "2,140.00" in why and "149.80" in why and "154.00" in why, why
    assert "by hand" in why
    _ready, not_ready = jde_keying.vouchers([inv], js, lambda f: SUPPLIER)
    assert not_ready and not_ready[0].why == [why]
    found = {code for _s, code, _m, _l in jde_review.voucher_findings(inv["final_output"], js, SUPPLIER)}
    assert "TAX_AREA_BY_HAND" in found and "JDE_TAX_AREA" not in found, found
    # every line carrying the GST: the base is the taxable amount, and it goes as before
    whole = coded(doc([line(1, 2140.0, "6010", ["GST"]), line(2, 60.0, "6020", ["GST"])],
                      [tl("GST", "", 0.05, 2200.0, 110.0)], prov="BC", supplier_province="AB"))  # fmt: skip
    assert held(whole, js) == []


def test_code_b_whose_pst_is_owed_on_more_than_the_taxable_amount_says_yen_amounts_in_yen():
    """B-3208: the hold of B-3191 on a yen voucher says its amounts in yen, as the voucher holds them in hundredths:
    goods 31,400 yen with their GST 1,570 and a deposit of 900 with none, the PST owed on 32,300 (2,261), JD Edwards
    accruing 7% of 31,400 (2,198)."""
    lines = [line(1, 31400.0, "6010", ["GST"]), line(2, 900.0, "6020", exempt=["GST"], desc="Pallet deposit")]
    inv = coded(doc(lines, [tl("GST", "", 0.05, 31400.0, 1570.0)], prov="BC", supplier_province="AB", currency="JPY"))
    (why,) = held(inv, company(currencies=["JPY"]))
    assert "taxable amount, 31,400, but the PST is owed on 32,300" in why, why
    assert "accrue 2,198 of PST, not 2,261" in why, why


def test_code_b_is_unchanged_with_the_tax_coded_to_gl_accounts_and_on_a_po_matched_voucher():
    inv = bc_gst_only()
    gl = company(amount_mode=jde_settings.AMOUNT_GL)
    (header,), dist, _ = rows(inv, gl)
    assert header["VLEXR1"] == "E" and sum(r["VNAA"] for r in dist) == 247800
    po = bc_gst_only()
    po["final_output"]["po_number"] = "4500318"
    (header,), dist, _ = rows(po, company(po_matched=True))
    assert header["VLEXR1"] == "B" and header["VLSTAM"] == 11800 and dist == []  # Voucher Match works it out


# --- Code U for a Canadian PST self-assessed -------------------------------------------------------------------------


def bc_nothing_charged(amounts=(2640.0,), exempt=()):
    """A supplier outside Canada ships goods to BC and charges no tax: the PST is owed (self-assessed)."""
    from ap_coder.coding.tax import OUTSIDE_CANADA

    lines = [line(n, a, f"60{n}0", [], exempt=["PST"] if n in exempt else []) for n, a in enumerate(amounts, 1)]
    return coded(doc(lines, [], prov="BC", supplier_province=OUTSIDE_CANADA, gst_hst_registration_number=""))


def with_use_areas(**kw):
    return company(pst_use_tax_areas={"BC": "ZBCUSE"}, **kw)


def test_a_bc_pst_owed_and_not_charged_goes_with_code_u_on_the_use_tax_area_set_for_bc():
    """D-362 (J-35, J-36): the gross is the goods, the taxable amount what the PST is owed on, the tax amount
    the PST JD Edwards accrues, the G/L lines the goods and the PST."""
    inv = bc_nothing_charged()
    js = with_use_areas()
    (header,), dist, _ = rows(inv, js)
    assert (header["VLEXR1"], header["VLTXA1"]) == ("U", "ZBCUSE")
    assert z(header) == (264000, 264000, 0, 18480) and [r["VNAA"] for r in dist] == [282480]
    assert held(inv, js) == [] and jde_voucher.accrues_use_tax(inv["final_output"], js)
    assert jde_voucher.sent_tax(inv, js, SUPPLIER) == 184.8
    voucher = keyed(inv, js)
    assert (voucher.tax_code, voucher.tax_area, voucher.tax, voucher.taxable) == ("U", "ZBCUSE", 184.8, 2640.0)
    assert [li.amount for li in voucher.lines] == [2824.8]
    assert jde_keying._check(voucher) == "2,824.80 + 0.00 - 184.80 = 2,640.00: balanced"
    assert "Code U: JD Edwards accrues 184.80 BC PST (self-assessed)" in " ".join(voucher.notes)


@pytest.mark.parametrize("numbering", [jde_settings.SEQUENTIAL, jde_settings.MATCH_HEADER])
def test_code_u_ties_to_the_cent(numbering):
    """U: AG = ATXA + ATXN, the G/L lines AG + the use tax; 7% of 66.67 (4.67) shared over 33.33 and 33.34."""
    js = with_use_areas(line_numbering=numbering)
    inv = bc_nothing_charged((33.33, 33.34))
    headers, dist, _ = rows(inv, js)
    assert sum(h["VLAG"] for h in headers) == 6667 and sum(h["VLSTAM"] for h in headers) == 467
    assert all(h["VLAG"] == h["VLATXA"] + h["VLATXN"] for h in headers)
    assert sum(r["VNAA"] for r in dist) == 6667 + 467 and held(inv, js) == []


def test_code_u_is_not_taken_without_the_setting_nor_where_it_does_not_fit():
    """Without a use tax area for BC the voucher goes as today, with the exempt code and the goods alone. With
    it: lines all PST-exempt owe nothing (code E); some owing it and some not are held, as for code B (PST_MIX); a
    PO-matched voucher and the tax coded to G/L accounts are keyed as before."""
    inv = bc_nothing_charged()
    (header,), dist, _ = rows(inv, company())
    assert (header["VLEXR1"], header["VLTXA1"]) == ("E", "ZBCGP") and sum(r["VNAA"] for r in dist) == 264000
    assert not jde_voucher.accrues_use_tax(inv["final_output"], company())

    js = with_use_areas()
    none_owed = bc_nothing_charged((1000.0,), exempt=(1,))
    assert rows(none_owed, js)[0][0]["VLEXR1"] == "E"
    mixed = bc_nothing_charged((1000.0, 500.0), exempt=(2,))
    problems = held(mixed, js)
    assert problems and "code U" in problems[0]
    po = bc_nothing_charged()
    po["final_output"]["po_number"] = "4500318"
    assert rows(po, with_use_areas(po_matched=True))[0][0]["VLEXR1"] == "E"
    gl = with_use_areas(amount_mode=jde_settings.AMOUNT_GL)
    assert rows(inv, gl)[0][0]["VLEXR1"] == "E" and not jde_voucher.accrues_use_tax(inv["final_output"], gl)


def test_codes_u_and_s_recover_nothing_and_a_tax_map_row_with_u_is_still_held():
    assert jde_voucher.RECOVERABLE_BY_CODE["U"] == jde_voucher.RECOVERABLE_BY_CODE["S"] == frozenset()
    js = company()
    js.tax_map["BC"] = jde_settings.TaxArea("ZBCGP", "U")  # (only a worksheet or old settings could give it)
    inv = coded(doc([line(1, 1000.0, taxes=["GST", "PST"])],
                    [tl("GST", "", 0.05, 1000.0, 50.0), tl("PST", "BC", 0.07, 1000.0, 70.0)], prov="BC"))  # fmt: skip
    assert held(inv, js) and "is not one AP Coder can balance" in held(inv, js)[0]


def test_the_use_tax_areas_are_cleaned_when_read():
    """Saved settings an older build wrote (none) or written by hand: the PST provinces only, areas in capitals."""
    read = jde_settings.JdeSettings.from_json
    assert read(None).pst_use_tax_areas == {}
    assert read('{"pst_use_tax_areas": ["BC"]}').pst_use_tax_areas == {}
    given = '{"pst_use_tax_areas": {"bc": " zbcuse ", "ON": "ZONH", "SK": "", "MB": "ZMBUSE-LONGER"}}'
    assert read(given).pst_use_tax_areas == {"BC": "ZBCUSE", "MB": "ZMBUSE-LON"}
    js = with_use_areas()
    assert read(js.to_json()).pst_use_tax_areas == {"BC": "ZBCUSE"}


def test_the_self_assessment_report_says_jd_edwards_accrues_a_pst_keyed_with_code_u(tmp_path):
    import datetime as dt

    from ap_coder.coding import taxreturn
    from ap_coder.core.store import Store
    from tests.conftest import SAMPLES

    store = Store(tmp_path / "private" / "ap_coder.db")
    final = bc_nothing_charged()["final_output"]
    pdf = next(SAMPLES.glob("*.pdf"))
    ids = []
    for _ in range(2):
        ids.append(store.add_invoice(pdf, final, {"requires_review": True}))
        store.approve_invoice(ids[-1], final, "Pat Tester")
    store.create_export_batch([ids[0]], jde_keying.FORMAT, actor="Pat Tester")
    day = dt.date.fromisoformat(final["invoice_date"])
    jde_settings.save(store, company())
    assert {s.invoice_id: s.note for s in taxreturn.self_assessment(store, day, day)} == {ids[0]: "", ids[1]: ""}
    jde_settings.save(store, with_use_areas())
    items = {s.invoice_id: s for s in taxreturn.self_assessment(store, day, day)}
    assert (items[ids[0]].note, items[ids[1]].note) == (taxreturn.JDE_ACCRUES, taxreturn.JDE_WILL_ACCRUE)
    assert items[ids[0]].estimate == 184.8  # the tax amount the voucher sends


def test_the_use_tax_areas_are_set_on_the_tax_areas_card(client, store):
    from ap_coder.web import core
    from tests.webclient import follow, post

    store.set_setting(core.SHOW_JDE, "1")
    tax_map = jde_settings.load(store).tax_map
    provinces = list(tax_map)
    table = {"province": provinces, "tax_area": [tax_map[p].tax_area for p in provinces],
             "code": [tax_map[p].code for p in provinces], "use_province": ["BC", "SK", "MB"],
             "use_area": ["zbcuse", "", ""]}  # fmt: skip
    text = follow(client, post(client, "/settings/jde/tax-map", table))
    assert "Tax areas saved." in text and jde_settings.load(store).pst_use_tax_areas == {"BC": "ZBCUSE"}
    page = client.get("/settings/jde").text
    assert 'name="use_area"' in page and 'value="ZBCUSE"' in page and "code U" in page
    table["use_area"] = ["", "", ""]
    follow(client, post(client, "/settings/jde/tax-map", table))
    assert jde_settings.load(store).pst_use_tax_areas == {}


def test_under_the_exempt_code_a_pst_owed_and_not_charged_is_said_on_the_keying_sheet():
    """B-3120: with no use tax area the voucher goes with the exempt code and JD Edwards accrues nothing, but
    the sheet said nothing of the PST owed: AP is now sent to the Self-assessment report, as for B on a GST-only one."""
    inv = bc_nothing_charged()
    voucher = keyed(inv, company())
    assert (voucher.tax_code, voucher.tax, [li.amount for li in voucher.lines]) == ("E", None, [2640.0])
    said = [n for n in voucher.notes if "owed and not charged" in n]
    assert said == ["PST 184.80 is owed and not charged (BC PST on 2,640.00): book it from AP Coder's "
                    "Self-assessment report, which lists it."]  # fmt: skip
    for quiet in (keyed(inv, with_use_areas()), keyed(bc_nothing_charged((1000.0,), exempt=(1,)), company()),
                  keyed(bc_gst_only(), company())):  # fmt: skip
        assert not any("owed and not charged" in n for n in quiet.notes), quiet.notes


@pytest.mark.parametrize(
    ("make", "settings", "said"),
    [(bc_gst_only, company, "distribution 2,525.20 = gross 2,478.00 - tax E1 posts 118.00 + PST E1 accrues 165.20"),
     (bc_nothing_charged, with_use_areas,
      "distribution 2,824.80 = gross 2,640.00 - tax E1 posts 0.00 + PST E1 accrues 184.80")],
)  # fmt: skip
def test_the_batch_readme_balances_a_voucher_whose_pst_jd_edwards_accrues(make, settings, said):
    """B-3122: the dry run's (README's) balance line said "tax E1 posts -47.20" for code B (-184.80 for U): the PST
    E1 accrues is in the G/L lines, not a tax E1 posts less, so it is said on its own."""
    (voucher,) = jde.dry_run([make()], settings(), lambda f: SUPPLIER)["vouchers"]
    assert voucher["balance"].startswith(said), voucher["balance"]


def test_the_self_assessment_report_names_the_use_tax_payable_object_of_aai_pt_when_the_aais_are_loaded(tmp_path):
    """A PST JD Edwards accrues (code U on BC's use tax area) is credited by its post to AAI PT's account, the tax
    area as subsidiary (J-35, J-46; T-13): with the AAIs loaded, the report's note names PT's object, the voucher's
    company's own PT first, else company 00000's (J-45). A note only: nothing is posted, and without a PT nothing
    is added (D-385)."""
    import datetime as dt
    import json

    from ap_coder.coding import taxreturn
    from ap_coder.core.headers import match_columns
    from ap_coder.core.store import Store
    from ap_coder.erp import jde_aai
    from tests.conftest import SAMPLES

    store = Store(tmp_path / "private" / "ap_coder.db")
    final = bc_nothing_charged()["final_output"]
    invoice = store.add_invoice(next(SAMPLES.glob("*.pdf")), final, {"requires_review": True})
    store.approve_invoice(invoice, final, "Pat Tester")
    store.create_export_batch([invoice], jde_keying.FORMAT, actor="Pat Tester")
    day = dt.date.fromisoformat(final["invoice_date"])
    jde_settings.save(store, with_use_areas())

    def note(*rows):
        head = ["KGITEM", "KGCO", "KGOBJ"]
        records = [dict(zip(head, r, strict=True)) for r in rows]
        table, _left = jde_aai.aai_table(records, match_columns(head, jde_aai.AAI_ALIASES))
        store.set_setting(jde_aai.AAI_SETTING, json.dumps(table))
        (item,) = taxreturn.self_assessment(store, day, day)
        return item.note

    assert note(["PC", "00000", "2110"]) == taxreturn.JDE_ACCRUES
    said = note(["PC", "00000", "2110"], ["PT", "00000", "2350"])
    assert said.startswith(taxreturn.JDE_ACCRUES) and "AAI PT of company 00000, object 2350" in said, said
    said = note(["PT", "00000", "2350"], ["PT", "00001", "2365"])
    assert "AAI PT of company 00001, object 2365" in said and "2350" not in said, said


def test_a_use_tax_area_jd_edwards_tax_areas_say_holds_other_than_the_provinces_pst_at_its_rate_is_held():
    """B-3183: code U on Settings' PST use tax area was sent whatever JD Edwards' tax areas as loaded say that area
    holds: one holding the GST alone, or the GST and the PST, went with the PST accrued as its tax amount, so JD
    Edwards would post part or all of it as GST (J-39). With the tax areas loaded, the area must hold the province's
    PST alone at its rate on the invoice date (one not in them holds none), else the voucher is held (JDE_TAX_AREA) on
    the sheet and the batch files alike, to key by hand; not loaded, it goes as before."""
    from tests.erp.test_jde_tax_areas import f4008

    inv = bc_nothing_charged((1250.0, 380.0))  # (dated 2026-05-01: BC's PST is 7%)
    areas = f4008(("ZGST", "2008-01-01", "", [5], 0), ("ZBCGP", "2013-04-01", "", [5, 7], 0),
                  ("ZBCUSE", "2013-04-01", "", [7], 0))  # fmt: skip
    fits = company(pst_use_tax_areas={"BC": "ZBCUSE"}, tax_areas=areas)
    (header,), _, _ = rows(inv, fits)
    assert (header["VLEXR1"], header["VLTXA1"], header["VLSTAM"]) == ("U", "ZBCUSE", 11410)
    assert held(inv, fits) == [] and keyed(inv, fits).tax == 114.1

    for area, said in (("ZGST", "the GST"), ("ZBCGP", "the GST and PST")):
        js = company(pst_use_tax_areas={"BC": area}, tax_areas=areas)
        why = (
            f"tax area {area} holds {said} in JD Edwards' tax areas as loaded, but it is BC's PST use tax area: "
            "JD Edwards would share the PST it accrues out between the area's taxes. Set one that holds BC's PST "
            "alone at its rate (7% on 2026-05-01) in Settings → JD Edwards E1 → tax areas, or key it by hand"
        )
        assert held(inv, js) == [why], area
        assert [held.why for held in jde_keying.vouchers([inv], js, lambda f: SUPPLIER)[1]] == [[why]]
        v = jde_voucher._prepare(inv, js, SUPPLIER)
        assert ("JDE_TAX_AREA", None) in v.codes and why in v.by_hand

    stale = company(pst_use_tax_areas={"BC": "ZBCUSE"}, tax_areas=f4008(("ZBCUSE", "2013-04-01", "", [6], 0)))
    assert "tax area ZBCUSE holds the PST at 6% in JD Edwards' tax areas as loaded" in held(inv, stale)[0]
    missing = company(pst_use_tax_areas={"BC": "ZBCUSE"}, tax_areas=f4008(("ZGST", "2008-01-01", "", [5], 0)))
    assert "tax area ZBCUSE is not in JD Edwards' tax areas as loaded on 2026-05-01" in held(inv, missing)[0]
    assert held(inv, with_use_areas()) == []  # (JD Edwards' tax areas not loaded: as before)


def test_the_tax_areas_card_says_a_use_tax_area_the_voucher_is_held_for():
    """B-3210: Settings' tax areas card (``areas_compared``) said nothing of a PST use tax area JD Edwards' tax
    areas as loaded say holds other than the province's PST alone at its rate, though a voucher on it is held (B-3183).
    The card now says it in the words of the voucher's hold, from the same check; one that fits is not said."""
    from tests.erp.test_jde_tax_areas import f4008

    on = dt.date(2026, 5, 1)  # (BC's PST 7%)
    areas = f4008(("ZGST", "2008-01-01", "", [5], 0), ("ZBCGP", "2013-04-01", "", [5, 7], 0),
                  ("ZBCUSE", "2013-04-01", "", [7], 0), ("ZBCOLD", "2013-04-01", "", [6], 0))  # fmt: skip
    inv = bc_nothing_charged((910.0, 465.0))  # (dated 2026-05-01)
    fits = company(pst_use_tax_areas={"BC": "ZBCUSE"}, tax_areas=areas)
    assert not [s for s in jde_tax_areas.areas_compared(areas, fits, on=on) if "use tax" in s]
    for area, what in (("ZGST", "holds the GST"), ("ZBCGP", "holds the GST and PST"),
                       ("ZBCOLD", "holds the PST at 6%"), ("ZNONE", "is not in JD Edwards' tax areas")):  # fmt: skip
        js = company(pst_use_tax_areas={"BC": area}, tax_areas=areas)
        (why,) = held(inv, js)
        (said,) = [s for s in jde_tax_areas.areas_compared(areas, js, on=on) if "use tax" in s]
        pattern = rf"tax area {area} (.*), but it is BC's PST use tax area: (.*)\. Set .*"
        holds, then = re.fullmatch(pattern, why).groups()
        assert holds.startswith(what), area
        assert said == f"BC: the PST use tax area {area} {holds}: {then}, so a voucher on it is held to key by hand."


def test_code_b_on_an_area_whose_pst_rate_is_not_the_laws_is_held_to_key_by_hand():
    """B-3212: under code B JD Edwards accrues the PST at the tax area's own rate (J-33, J-39), while AP Coder works
    it out at the law's: with the tax areas loaded, an area that holds the PST at another rate on the invoice date is
    held to key by hand (JDE_TAX_AREA), both rates and both accruals said, on the sheet and the batch files alike. At
    the law's rate, or the tax areas not loaded, it goes as before."""
    from tests.erp.test_jde_tax_areas import f4008

    inv = bc_gst_only((1180.0, 620.0))  # (1,800.00, its GST 90.00; BC's PST 7% on 2026-05-01: 126.00)
    stale = company(tax_areas=f4008(("ZBCGP", "2013-04-01", "", [5, 6], 0)))
    why = (
        "tax area ZBCGP holds BC's PST at 6% in JD Edwards' tax areas as loaded, but BC's PST is 7% on 2026-05-01: "
        "under code B JD Edwards would accrue 108.00 of PST, not 126.00. Have the area's rate brought up to date in "
        "JD Edwards and its tax areas loaded again, or key it by hand"
    )
    assert held(inv, stale) == [why]
    assert [h.why for h in jde_keying.vouchers([inv], stale, lambda f: SUPPLIER)[1]] == [[why]]
    v = jde_voucher._prepare(inv, stale, SUPPLIER)
    assert ("JDE_TAX_AREA", None) in v.codes and why in v.by_hand
    for js in (company(tax_areas=f4008(("ZBCGP", "2013-04-01", "", [5, 7], 0))), company()):  # (the law's; not loaded)
        assert held(inv, js) == [] and keyed(inv, js).accrued == 126.0


def test_books_at_the_hsts_federal_part_beside_goods_at_the_hst_are_said_as_one_provinces_hst():
    """B-3218: printed books in Ontario carry the HST's 5% federal part alone, its provincial part rebated at the
    point of sale (T-25). Beside goods at the 13% HST the voucher is two pay items, rightly held, but its words said
    "lines supplied in two provinces" and gave the 5% pay item the 13% HST area (or none). It now says one province's
    HST with and without the rebate, and gives the 5% pay item the GST-only tax area (or one that holds the GST
    alone), whether the 5% is read as the GST or as the HST."""
    from tests.erp.test_jde_gl_mode import coded, doc, line, tl

    for kind in ("GST", "HST"):
        lines = [line(1, 760.0, "6010", ["HST"], desc="Shelving units"),
                 line(2, 186.0, "6020", [kind], desc="Printed reference books")]  # fmt: skip
        taxes = [tl("HST", "ON", 0.13, 760.0, 98.8), tl(kind, "ON" if kind == "HST" else "", 0.05, 186.0, 9.3)]
        inv = coded(doc(lines, taxes, prov="ON"))
        for js, area in ((company(), "one that holds the GST alone"), (company(gst_only_area="ZGST"), "ZGST")):
            (why,) = held(inv, js)
            assert why.startswith(
                "the HST at 13% and its federal part alone at 5% are both charged in Ontario (the provincial part "
                "rebated at the point of sale on some lines, as on printed books): a pay item has one tax area, so "
                "this voucher is two pay items, to key by hand with the G/L lines as coded."
            ), why
            assert "two provinces" not in why
            assert f"tax area {area}, code V, taxable amount 186.00, tax amount 9.30" in why, why
            assert "tax area ZONH, code V, taxable amount 760.00, tax amount 98.80" in why, why


def test_the_gst_of_lines_supplied_in_another_province_beside_ontarios_hst_is_not_said_as_the_rebate():
    """B-3220: an Ontario invoice whose GST line names Alberta (lines supplied there) beside goods at Ontario's 13% HST
    is two provinces, not the point-of-sale rebate (B-3218): it is said as lines supplied in two provinces, the GST's
    pay item on Alberta's own tax area."""
    from tests.erp.test_jde_gl_mode import coded, doc, line, tl

    lines = [line(1, 1640.0, "6010", ["GST"], desc="Site trailer rental, Edmonton"),
             line(2, 530.0, "6010", ["HST"], desc="Office partitions")]  # fmt: skip
    inv = coded(doc(lines, [tl("GST", "AB", 0.05, 1640.0, 82.0), tl("HST", "ON", 0.13, 530.0, 68.9)], prov="ON"))
    for js in (company(), company(gst_only_area="ZGSTNR")):
        (why,) = held(inv, js)
        assert why.startswith("GST 5% and HST 13% are both charged (lines supplied in two provinces)"), why
        assert "rebated" not in why
        assert "Pay item 001: tax area ZGST, code V, taxable amount 1,640.00, tax amount 82.00" in why, why


def test_code_b_follows_what_jd_edwards_tax_areas_say_the_provinces_own_area_holds():
    """B-3185: code B on a tax area the tax map gives BC alone was taken to hold BC's PST whatever JD Edwards' tax
    areas as loaded said: one they say holds the GST alone had the PST accrued into the tax amount and the G/L lines
    (JD Edwards accrues none there, J-33), and the Self-assessment report left it out as JD Edwards'. With the tax
    areas loaded, the area in force on the invoice date decides: holding no PST, the voucher sends the GST alone and
    the goods, and the report lists the PST to book; holding it, JD Edwards accrues it as before. The voucher and the
    report never disagree: JD Edwards accrues it, or the report lists it."""
    from tests.erp.test_jde_tax_areas import f4008

    inv = bc_gst_only((1720.0, 530.0))  # (2,250.00, its GST 112.50, BC's PST owed 157.50)
    final = inv["final_output"]
    gst_alone = company(tax_areas=f4008(("ZBCGP", "2013-04-01", "", [5], 0)))  # (BC's own area: no PST in it)
    (header,), dist, _ = rows(inv, gst_alone)
    assert (header["VLEXR1"], header["VLTXA1"]) == ("B", "ZBCGP")
    assert z(header) == (None, 225000, 0, 11250) and sum(r["VNAA"] for r in dist) == 225000  # (they add up: J-08)
    assert held(inv, gst_alone) == []
    assert not jde_voucher.accrues_use_tax(final, gst_alone) and jde_voucher.self_assessed_pst(final, gst_alone)
    voucher = keyed(inv, gst_alone)
    assert (voucher.tax, voucher.accrued, [li.amount for li in voucher.lines]) == (112.5, 0.0, [1720.0, 530.0])
    said = " ".join(voucher.notes)
    assert "PST to self-assess: BC PST on 2,250.00. Tax area ZBCGP holds no PST" in said
    assert "accrues 157.50" not in said

    for js in (company(tax_areas=f4008(("ZBCGP", "2013-04-01", "", [5, 7], 0))), company()):  # (loaded, or not)
        (header,), dist, _ = rows(inv, js)
        assert z(header) == (236250, 225000, 0, 27000) and sum(r["VNAA"] for r in dist) == 240750
        assert jde_voucher.accrues_use_tax(final, js) and not jde_voucher.self_assessed_pst(final, js)


def test_code_b_on_an_area_with_no_row_in_force_on_the_invoice_date_is_held_to_key_by_hand():
    """B-3241: code B on a tax area JD Edwards' tax areas as loaded have, but with no row in force on the invoice date
    (its only row takes effect later, or ended before), fell back to the tax map's shape and accrued the PST: JD
    Edwards takes the area's rates from the row in force on the Service/Tax date (J-63), so whether it accrues any
    can't be told. Held to key by hand, as a PST use tax area not in force is (B-3183)."""
    from ap_coder.erp import jde_review
    from tests.erp.test_jde_tax_areas import f4008

    inv = bc_gst_only((1380.0, 470.0))  # (dated 2026-05-01)
    for era in (("2026-07-01", ""), ("2013-04-01", "2026-03-31")):
        js = company(tax_areas=f4008(("ZBCGP", *era, [5, 7], 0)))
        (why,) = held(inv, js)
        assert why.startswith("tax area ZBCGP has no row in force on 2026-05-01 in JD Edwards' tax areas"), why
        codes = {f[1] for f in jde_review.voucher_findings(inv["final_output"], js, SUPPLIER)}
        assert "TAX_AREA_BY_HAND" in codes, codes
    js = company(tax_areas=f4008(("ZBCGP", "2026-04-01", "", [5, 7], 0)))  # (in force that day: accrued)
    assert held(inv, js) == [] and jde_voucher.accrues_use_tax(inv["final_output"], js)


def test_an_area_loaded_at_a_rate_no_tax_has_is_held_when_its_total_is_not_the_laws():
    """B-3329: an area of JD Edwards' tax areas as loaded whose row in force holds a rate no tax has that day (a
    province's area left at its rate before a change) can't be read as taxes, so no check held on it: under code B
    AP Coder accrued the PST at the law's rate where JD Edwards accrues at the area's, under V or C the tax charged was
    not the area's. Its total rate is now compared with the law's total of the taxes the code has JD Edwards work out
    on it (the taxes charged, and under B the PST accrued): held to key by hand when they differ, both totals said, on
    the sheet, the batch files and a PO-matched voucher alike; at the law's total, as before."""
    from tests.erp.test_jde_tax_areas import f4008

    bc = bc_gst_only((1180.0, 620.0))  # (1,800.00, its GST 90.00, BC's PST 7% owed on 2026-05-01: 126.00)
    stale = company(tax_areas=f4008(("ZBCGP", "2013-04-01", "", [5, 6.5], 0)))
    why = (
        "tax area ZBCGP adds up to 11.5% in JD Edwards' tax areas as loaded, a rate no tax has on 2026-05-01, but "
        "the GST and PST JD Edwards works out under code B (the PST accrued) add up to 12% that day: it would work out "
        "207.00 of tax on 1,800.00, not 216.00. Have the area's rate brought up to date in JD Edwards and its tax "
        "areas loaded again, or key it by hand"
    )
    assert held(bc, stale) == [why]
    assert [h.why for h in jde_keying.vouchers([bc], stale, lambda f: SUPPLIER)[1]] == [[why]]
    assert why in jde_voucher._prepare(bc, stale, SUPPLIER).by_hand

    mb = coded(doc([line(1, 1640.0, "6010", ["GST"])], [tl("GST", "", 0.05, 1640.0, 82.0)], prov="MB"))
    js = company(tax_areas=f4008(("ZMBGP", "2013-07-01", "", [5, 8], 0)))
    js.tax_map["MB"] = jde_settings.TaxArea("ZMBGP", "C")
    (why,) = held(mb, js)
    assert why.startswith("tax area ZMBGP adds up to 13% in JD Edwards' tax areas as loaded"), why
    assert "add up to 12% that day: it would work out 213.20 of tax on 1,640.00, not 196.80." in why, why

    on = doc([line(1, 1240.0, "6010", ["HST"])], [tl("HST", "ON", 0.13, 1240.0, 161.2)], prov="ON")
    for js, inv in ((company(), coded(on)), (company(po_matched=True), coded({**on, "po_number": "4471"}))):
        js.tax_areas = f4008(("ZONH", "2010-07-01", "", [12], 0))
        (why,) = held(inv, js)
        assert why.startswith(
            "tax area ZONH adds up to 12% in JD Edwards' tax areas as loaded, a rate no tax has on 2026-05-01, but "
            "the HST JD Edwards works out under code V adds up to 13% that day: it would work out 148.80 of tax on "
            "1,240.00, not 161.20."
        ), why

    same = company(tax_areas=f4008(("ZBCGP", "2013-04-01", "", [5, 3.5, 3.5], 0)))  # (12%: the law's total)
    assert held(bc, same) == [] and keyed(bc, same).accrued == 126.0
