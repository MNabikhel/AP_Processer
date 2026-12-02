"""How a voucher whose PST JD Edwards accrues itself is keyed and sent: code B on a tax area that holds the PST (the
tax amount is the GST and the use tax, the gross the goods and the GST, the G/L lines the goods and the use tax:
J-33, J-34, J-08, B-3118) and code U on a PST use tax area (D-362, J-35, J-36), on the keying sheet and on the batch
files alike; the prototype's B on a GST-only area unchanged (B-2343). Every company, supplier and tax area here is
made up; the rates are the law's."""

import pytest

from ap_coder.erp import jde, jde_keying, jde_prototype, jde_settings, jde_voucher, jde_zfiles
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
