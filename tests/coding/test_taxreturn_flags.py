"""The sales-tax reports of the fourth bug sweep: tax charged in error flagged on the claim (B-925), the
self-assessment tile without what JD Edwards accrues (B-928)."""

import datetime as dt

from ap_coder.ai.pipeline import finalise_coding
from ap_coder.coding import taxreturn
from ap_coder.core.config import Settings
from ap_coder.core.schema import InvoiceCoding
from ap_coder.core.store import Store, load_sample_setup
from ap_coder.erp import jde_settings
from tests.erp.test_jde_gl_mode import doc, line, tl


def _store(tmp_path):
    store = Store(tmp_path / "t.db")
    load_sample_setup(store)
    return store


def _approve(store, tmp_path, d, fmt="csv", open_issues=None):
    out, rep = finalise_coding(InvoiceCoding.model_validate(d), store.reference_data(), Settings(), store=store)
    i = store.add_invoice(tmp_path / f"{d['invoice_number']}.pdf", out, rep.to_dict())
    store.approve_invoice(i, out, "Jane", open_issues=open_issues)
    if fmt:
        store.create_export_batch([i], fmt)
    return i, rep


def test_tax_charged_in_error_is_a_claim_to_check(tmp_path):
    store = _store(tmp_path)
    ns = doc(
        [line(1, 1000.0, taxes=["HST"], cc="CC400")],
        [tl("HST", "NS", 0.15, 1000.0, 150.0)],
        prov="NS",
        invoice_date="2025-06-10",
        invoice_number="NS-1",
    )  # fmt: skip  (14% then)
    ab = doc(
        [line(1, 1000.0, taxes=["HST"], cc="CC400")],
        [tl("HST", "ON", 0.13, 1000.0, 130.0)],
        prov="AB",
        invoice_date="2025-06-11",
        invoice_number="AB-1",
    )  # fmt: skip  (HST where GST applies)
    ok = doc([line(1, 1000.0, taxes=["HST"], cc="CC400")], [tl("HST", "ON", 0.13, 1000.0, 130.0)],
             invoice_date="2025-06-12", invoice_number="ON-1")  # fmt: skip
    _approve(store, tmp_path, ns)
    _approve(store, tmp_path, ab)
    _approve(store, tmp_path, ok)
    report = taxreturn.build(store, dt.date(2025, 4, 1), dt.date(2025, 6, 30))
    issues = {c.invoice_number: c.issues for c in report.claims}
    assert taxreturn.WRONG_RATE in issues["NS-1"]
    assert taxreturn.NOT_PAYABLE in issues["AB-1"]
    assert not issues["ON-1"]
    assert {c.invoice_number for c in report.at_risk()} == {"NS-1", "AB-1"}
    assert "ETA s.232" in taxreturn.WRONG_RATE and "recover the excess" in taxreturn.WRONG_RATE
    assert b"wrong rate" in taxreturn.to_csv(report)


def test_tax_charged_below_the_rate_is_never_claimed_at_the_rate_in_force(tmp_path):
    """B-2610: HST charged at 13% on a Nova Scotia supply (14% in force) was flagged "Tax charged at the wrong rate:
    recover the excess from the vendor ..., claim only the right rate": there is no excess, and the claim at 14% is
    more than the tax paid. Only the tax charged may be claimed (ETA s.169), never more."""
    store = _store(tmp_path)
    under = doc([line(1, 1000.0, taxes=["HST"], cc="CC400")], [tl("HST", "NS", 0.13, 1000.0, 130.0)], prov="NS",
                invoice_date="2025-06-10", invoice_number="NS-2")  # fmt: skip
    _approve(store, tmp_path, under)
    report = taxreturn.build(store, dt.date(2025, 4, 1), dt.date(2025, 6, 30))
    (claim,) = report.claims
    assert claim.amount == 130.0 and taxreturn.WRONG_RATE in claim.issues
    assert "claim only the right rate" not in taxreturn.WRONG_RATE
    assert "never more than was charged" in taxreturn.WRONG_RATE


def test_a_finding_fixed_before_approval_is_no_risk(tmp_path):
    # Read at 15% (the finding stored when it was read), the reviewer corrected the rate to 14% and approved with
    # nothing left open: the approval's open issues are what counts.
    store = _store(tmp_path)
    d = doc([line(1, 1000.0, taxes=["HST"], cc="CC400")], [tl("HST", "NS", 0.15, 1000.0, 150.0)], prov="NS",
            invoice_date="2025-06-10", invoice_number="NS-2")  # fmt: skip
    out, rep = finalise_coding(InvoiceCoding.model_validate(d), store.reference_data(), Settings(), store=store)
    i = store.add_invoice(tmp_path / "ns2.pdf", out, rep.to_dict())
    fixed = {**out, "tax_lines": [{**out["tax_lines"][0], "rate": 0.14, "tax_amount": 140.0}], "tax_total": 140.0,
             "grand_total": 1140.0}  # fmt: skip
    store.approve_invoice(i, fixed, "Jane")
    report = taxreturn.build(store, dt.date(2025, 4, 1), dt.date(2025, 6, 30))
    assert report.at_risk() == []
    # Approved with the finding still open: flagged
    j, _ = _approve(store, tmp_path, {**d, "invoice_number": "NS-3"},
                    open_issues=[{"code": "TAX_RATE_NONSTANDARD", "severity": "warning", "line": None}])  # fmt: skip
    report = taxreturn.build(store, dt.date(2025, 4, 1), dt.date(2025, 6, 30))
    assert [c.invoice_id for c in report.at_risk()] == [j]


def test_the_jd_edwards_accrual_note_names_its_tax_explanation_code_not_code_b():
    """The Self-assessment report's note on a PST JD Edwards accrues said "(code B)": the use-tax code U accrues it too
    (a PST owed and not charged: T-09, docs/TAX_LAW_FACTS.md), so the note names the voucher's tax explanation code."""
    for note in (taxreturn.JDE_ACCRUES, taxreturn.JDE_WILL_ACCRUE):
        assert "(its tax explanation code)" in note and "code B" not in note
    assert taxreturn.JDE_ACCRUES == ("JD Edwards accrues this one (its tax explanation code): don't book it again "
                                     "from this report")  # fmt: skip


def test_the_self_assessment_tile_leaves_out_what_jd_edwards_accrues(tmp_path):
    from ap_coder.web.pages.sales_tax import self_tiles

    store = _store(tmp_path)
    # code B: E1 accrues the PST
    jde_settings.save(store, jde_settings.JdeSettings(amount_mode=jde_settings.AMOUNT_TAX))
    bc = dict(prov="BC", supplier_province="AB", invoice_date="2026-09-10")
    _approve(store, tmp_path, doc([line(1, 1000.0, taxes=["GST"], cc="CC400")], [tl("GST", "", 0.05, 1000.0, 50.0)],
                                  invoice_number="B-1", **bc), fmt="jde")  # fmt: skip
    _approve(
        store,
        tmp_path,
        doc(
            [line(1, 500.0, taxes=["GST"], cc="CC400")], [tl("GST", "", 0.05, 500.0, 25.0)], invoice_number="B-2", **bc
        ),
        fmt=None,
    )  # fmt: skip  (approved, not exported yet)
    items = taxreturn.self_assessment(store, dt.date(2026, 7, 1), dt.date(2026, 9, 30))
    notes = {s.invoice_number: s.note for s in items}
    assert notes["B-1"] == taxreturn.JDE_ACCRUES
    assert notes["B-2"] == taxreturn.JDE_WILL_ACCRUE  # JD Edwards in use, the mode accrues it: said before export
    assert self_tiles(items) == []  # neither is to book from the report
    # The tax coded to G/L accounts: E1 will accrue nothing, the report has the one not exported yet to book
    jde_settings.save(store, jde_settings.JdeSettings(amount_mode=jde_settings.AMOUNT_GL))
    items = taxreturn.self_assessment(store, dt.date(2026, 7, 1), dt.date(2026, 9, 30))
    assert {s.invoice_number: s.note for s in items}["B-2"] == ""  # not exported yet: to book from the report


def test_the_self_assessment_report_lists_a_pst_jd_edwards_would_accrue_none_of_under_a_code_that_is_not_b(tmp_path):
    """JD Edwards accrues a PST owed and not charged itself only under a code beginning B (J-06, J-33). With Settings'
    code for a self-assessed PST V or C such a voucher is held, saying to key it by hand and book the PST from the
    Self-assessment report (B-3578); but the report went by that setting: of the same invoice it said "JD Edwards will
    accrue this one once exported ...: don't book it from this report", and its tile left it out, so followed, the PST
    was booked nowhere. The report goes by the code's letter: the invoice is listed to book, exported or not; under B,
    as before (B-3613).

    820.00 supplied in BC by an Alberta supplier, the GST 41.00 alone charged: BC's PST at 7%, 57.40."""
    from ap_coder.erp import jde
    from ap_coder.web.pages.sales_tax import self_tiles

    bc = dict(prov="BC", supplier_province="AB", invoice_date="2026-09-10")
    taxed = ([line(1, 820.0, taxes=["GST"], cc="CC400")], [tl("GST", "", 0.05, 820.0, 41.0)])
    to_book = [("PST BC", "57.40 CAD", "1 invoice, estimate")]
    for setting, note, tiles in (("V", "", to_book), ("C", "", to_book), ("B", taxreturn.JDE_WILL_ACCRUE, [])):
        folder = tmp_path / f"code {setting}"
        folder.mkdir()
        store = _store(folder)
        js = jde_settings.JdeSettings(amount_mode=jde_settings.AMOUNT_TAX, company="00001", default_bu="HQ")
        js.self_assessed_code = setting
        jde_settings.save(store, js)
        i, _rep = _approve(store, folder, doc(*taxed, invoice_number="K-1", **bc), fmt=None)
        inv = store.invoice_columns(("id", "final_output"), ids=[i])[0]
        held = jde.validate([inv], jde_settings.load(store), lambda f: "10023").get(i, [])
        assert [w.rsplit(", or ", 1)[-1] for w in held] == (
            [] if setting == "B" else ["key the voucher by hand and book the PST from the Self-assessment report"]
        ), setting
        items = taxreturn.self_assessment(store, dt.date(2026, 7, 1), dt.date(2026, 9, 30))
        assert [(s.invoice_number, s.estimate, s.note) for s in items] == [("K-1", 57.4, note)], setting
        assert self_tiles(items) == tiles, setting
        if setting == "V":  # (one exported under V by an earlier version: JD Edwards accrued none, so it is to book)
            store.create_export_batch([i], "jde")
            items = taxreturn.self_assessment(store, dt.date(2026, 7, 1), dt.date(2026, 9, 30))
            assert [s.note for s in items] == [""] and self_tiles(items) == to_book


def test_the_itc_report_claims_what_the_voucher_on_a_meals_tax_area_has_jd_edwards_recover(tmp_path):
    """B-3244: on a meals tax area JD Edwards keeps 50% of the pay item's whole tax, rounded once (J-04, B-3172); the
    ITC report added each meals line's half, a cent or two less to claim than JD Edwards books as recoverable, with
    two or more meals lines. Exported to JD Edwards (or to be), such an invoice's claim is the voucher's: the whole
    tax less the share the area keeps, never more than half (T-05). On the regular area, the lines' halves as
    before."""
    import json

    from tests.erp.test_jde_tax_areas import f4008

    store = _store(tmp_path)
    js = jde_settings.JdeSettings(amount_mode=jde_settings.AMOUNT_TAX, company="00001", default_bu="HQ")
    js.tax_map["AB"] = jde_settings.TaxArea("ZGST", "V")
    jde_settings.save(store, js)
    store.set_setting(
        jde_settings.TAX_AREAS_SETTING,
        json.dumps(f4008(("ZGST", "2008-01-01", "", [5], 0), ("ZGSTNR", "2008-01-01", "", [5, 0, 50], 3))),
    )
    meals = dict(invoice_date="2026-09-10", vendor_name="Bistro", ship_to_province="AB")
    _approve(
        store,
        tmp_path,
        doc(
            [line(n, 12.10, "6320", ["GST"], cc="CC400", desc="Lunch") for n in range(1, 4)],
            [tl("GST", "", 0.05, 36.30, 1.82)],
            invoice_number="M-1",
            **meals,
        ),
        fmt="jde",
    )
    _approve(
        store,
        tmp_path,
        doc(
            [
                line(1, 23.30, "6320", ["GST"], cc="CC400", desc="Dinner"),
                line(2, 45.50, "6320", ["GST"], cc="CC400", desc="Dinner"),
            ],
            [tl("GST", "", 0.05, 68.80, 3.44)],
            invoice_number="M-2",
            **meals,
        ),
        fmt=None,
    )

    def claimed():
        report = taxreturn.build(store, dt.date(2026, 7, 1), dt.date(2026, 9, 30))
        return {c.invoice_number: (c.amount, c.meals) for c in report.claims}

    assert claimed() == {"M-1": (0.90, 0.92), "M-2": (1.71, 1.73)}  # (the lines' halves: on the regular area)
    js.meals_areas = {"AB": "ZGSTNR"}
    jde_settings.save(store, js)
    # (JD Edwards keeps 0.91 of 1.82 and 1.72 of 3.44: half the whole tax, the half cent up)
    assert claimed() == {"M-1": (0.91, 0.91), "M-2": (1.72, 1.72)}


def test_the_itc_report_on_a_meals_tax_area_claims_what_the_batch_files_pay_items_have_jd_edwards_recover(tmp_path):
    """B-3335: with a pay item a G/L line (Settings' line numbering on Match header), the batch files have JD Edwards
    keep the meals area's share of each pay item's own tax (J-04, B-3172), a cent or two more than the share of the
    one pay item's whole tax that B-3244 had the ITC report take. The report follows what was sent: the batch files'
    pay items for an invoice exported in a batch of them with a pay item a line, the one pay item otherwise (the
    keying sheet, the line numbering sequential, not exported yet)."""
    import json

    from ap_coder.erp import jde_zfiles
    from tests.erp.test_jde_tax_areas import f4008

    store = _store(tmp_path)
    js = jde_settings.JdeSettings(amount_mode=jde_settings.AMOUNT_TAX, company="00001", default_bu="HQ",
                                  line_numbering=jde_settings.MATCH_HEADER, meals_areas={"AB": "ZGSTNR"})  # fmt: skip
    js.tax_map["AB"] = jde_settings.TaxArea("ZGST", "V")
    jde_settings.save(store, js)
    store.set_setting(
        jde_settings.TAX_AREAS_SETTING,
        json.dumps(f4008(("ZGST", "2008-01-01", "", [5], 0), ("ZGSTNR", "2008-01-01", "", [5, 0, 50], 3))),
    )
    # Three coffees of 1.40, GST 0.21: the one pay item keeps half of 0.21, 0.11; three pay items of 0.07 keep 0.04
    # each, 0.12
    ids = {}
    for number, fmt in (("C-1", "jde"), ("C-2", "jde_keying"), ("C-3", None)):
        coffees = doc([line(n, 1.40, "6320", ["GST"], cc="CC400", desc="Coffee") for n in range(1, 4)],
                      [tl("GST", "", 0.05, 4.20, 0.21)], invoice_number=number, invoice_date="2026-08-18",
                      vendor_name="Bistro", ship_to_province="AB")  # fmt: skip
        ids[number], _rep = _approve(store, tmp_path, coffees, fmt=fmt)

    def claimed():
        report = taxreturn.build(store, dt.date(2026, 7, 1), dt.date(2026, 9, 30))
        return {c.invoice_number: (c.amount, c.meals) for c in report.claims}

    headers, _dist, _match = jde_zfiles.voucher_rows(store.get_invoice(ids["C-1"]), "10023", jde_settings.load(store))
    assert len(headers) == 3 and sum(int(h["VLNRTA"]) for h in headers) == 12  # (what the files have kept)
    assert claimed() == {"C-1": (0.09, 0.12), "C-2": (0.10, 0.11), "C-3": (0.10, 0.11)}
    js.line_numbering = jde_settings.SEQUENTIAL
    jde_settings.save(store, js)
    assert claimed()["C-1"] == (0.10, 0.11)
